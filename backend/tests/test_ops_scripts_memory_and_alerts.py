"""2026-12-22 急件：夜间脚本载整库被 OOM 杀、OCR 停了没人知道、告警只写日志。"""
from __future__ import annotations

import ast
import importlib.util
import io
import json
import pathlib
import urllib.error
from datetime import datetime, timedelta, timezone

import pytest

from libs.db.repository import STATE_COLLECTIONS
from scripts import alert_notify

SCRIPTS = pathlib.Path(__file__).resolve().parents[1] / "scripts"
_SPEC = importlib.util.spec_from_file_location("health_watch_ops", SCRIPTS / "health_watch.py")
health_watch = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(health_watch)

NOW = datetime(2026, 12, 22, 12, 0, 0, tzinfo=timezone(timedelta(hours=8)))
CRON_SCRIPTS = (
    "health_watch.py",
    "write_ops_audit.py",
    "analysis_probe.py",
    "reconcile_orphan_ai_runs.py",
    "reconcile_stalled_agent_executions.py",
    "reconcile_stalled_analysis_runs.py",
    "reconcile_stuck_index_tasks.py",
    "reset_untouched_node_statuses.py",
)


@pytest.mark.parametrize("name", CRON_SCRIPTS)
def test_定时脚本不载整库(name):
    """整库要 5.7 GB，两个撞在一起就触发内核 OOM。load_state 必须写明要哪些集合。"""
    calls = [
        node
        for node in ast.walk(ast.parse((SCRIPTS / name).read_text(encoding="utf-8")))
        if isinstance(node, ast.Call) and getattr(node.func, "id", "") == "load_state"
    ]
    assert calls, "没找到 load_state，这条检查要跟着脚本改"
    for call in calls:
        assert call.args, f"{name} 第 {call.lineno} 行载了整库"
        names = {n.value for n in ast.walk(call) if isinstance(n, ast.Constant) and isinstance(n.value, str)}
        assert names <= set(STATE_COLLECTIONS), f"集合名写错会静默读到空表：{names - set(STATE_COLLECTIONS)}"
    assert set(STATE_COLLECTIONS) >= health_watch.HEALTH_STATE_KEYS


@pytest.mark.parametrize(
    "name",
    ["reconcile_orphan_ai_runs.py", "reconcile_stalled_agent_executions.py", "reconcile_stalled_analysis_runs.py"],
)
def test_收敛器写回的集合都载过(name):
    """只载一部分又去写没载过的集合，会拿空表去比对库里的数据。"""
    sets: dict[str, set[str]] = {"load_state": set(), "flush_state": set()}
    for node in ast.walk(ast.parse((SCRIPTS / name).read_text(encoding="utf-8"))):
        if isinstance(node, ast.Call) and getattr(node.func, "id", "") in sets and node.args:
            sets[node.func.id] |= {n.value for n in ast.walk(node.args[0]) if isinstance(n, ast.Constant)}
    assert sets["flush_state"] and sets["flush_state"] <= sets["load_state"]


def _job(status, hours_ago, **extra):
    at = (NOW - timedelta(hours=hours_ago)).strftime("%Y-%m-%d %H:%M:%S")
    return {"status": status, "updatedAt": at, "provider": "mineru", **extra}


def test_连续三份识别失败就告警():
    failed = {"diagnostics": [{"code": "HTTP_401"}]}
    jobs = [_job("failed", 5, **failed), _job("failed", 29, **failed), _job("failed", 53), _job("success", 90)]
    alerts = health_watch.ocr_result_alerts(jobs, NOW)
    assert len(alerts) == 1 and "3 份" in alerts[0] and "HTTP_401" in alerts[0]
    # 中间有一份成功就是个别坏文件，不报
    assert health_watch.ocr_result_alerts([*jobs[:1], _job("success", 10), *jobs[1:3]], NOW) == []
    assert health_watch.ocr_result_alerts([], NOW) == []


def _raise_http(code):
    def opener(request, timeout=0):
        raise urllib.error.HTTPError(request.full_url, code, "x", {}, io.BytesIO(b""))

    return opener


def test_令牌过期没有资料上传也会告警(monkeypatch):
    monkeypatch.setenv("AICHECK_MINERU_API_KEY", "secret-token")
    alerts = health_watch.mineru_token_alerts([], NOW, opener=_raise_http(401))
    assert len(alerts) == 1 and "令牌" in alerts[0] and "secret-token" not in alerts[0]
    assert health_watch.mineru_token_alerts([], NOW, opener=_raise_http(500)) == []
    # 最近真的识别成功过就不探；但千问兜底的成功不能证明 MinerU 令牌是好的
    ok = _job("success", 1)
    assert health_watch.mineru_token_alerts([ok], NOW, opener=_raise_http(401)) == []
    assert health_watch.mineru_token_alerts([{**ok, "activeProvider": "qwen"}], NOW, opener=_raise_http(401))


class _Reply(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False


def test_群通知_新问题立刻发_同一问题一天一次_恢复发一条(tmp_path):
    sent = []

    def opener(request, timeout=0):
        sent.append(json.loads(request.data.decode())["text"]["content"])
        return _Reply(b'{"errcode": 0}')

    kwargs = {"url": "https://qyapi.weixin.qq.com/x?key=k", "state_path": str(tmp_path / "s.json"), "opener": opener}
    alert_notify.notify(["探针已 53 小时未跑"], NOW, **kwargs)
    alert_notify.notify(["探针已 54 小时未跑"], NOW + timedelta(minutes=10), **kwargs)  # 只是数字变了
    assert len(sent) == 1
    alert_notify.notify(["探针已 54 小时未跑", "令牌已失效"], NOW + timedelta(minutes=20), **kwargs)
    assert len(sent) == 2 and "令牌已失效" in sent[1]
    alert_notify.notify(["探针已 80 小时未跑"], NOW + timedelta(hours=25), **kwargs)
    assert len(sent) == 3
    alert_notify.notify([], NOW + timedelta(hours=26), **kwargs)
    assert "恢复正常" in sent[3]
    alert_notify.notify([], NOW + timedelta(hours=27), **kwargs)
    assert len(sent) == 4


def test_通知没发成功下一轮要重发(tmp_path):
    kwargs = {"url": "https://oapi.dingtalk.com/x", "state_path": str(tmp_path / "s.json")}
    assert "拒绝" in alert_notify.notify(["坏了"], NOW, opener=lambda *_a, **_k: _Reply(b'{"errcode": 310000}'), **kwargs)
    assert alert_notify.notify(["坏了"], NOW, opener=lambda *_a, **_k: _Reply(b'{"errcode": 0}'), **kwargs) == "通知已发送"


def test_飞书用另一种格式():
    assert alert_notify.webhook_payload("https://open.feishu.cn/x", "a") == {"msg_type": "text", "content": {"text": "a"}}
    assert alert_notify.webhook_payload("https://oapi.dingtalk.com/x", "a")["msgtype"] == "text"


def test_一次性秘密接口_网关与部署检查是同一批():
    from apps.api.main import ONE_TIME_SECRET_PATH, app
    from scripts.deployment_report import ONE_TIME_SECRET_ROUTES, iter_effective_routes

    paths = {str(getattr(route, "path", "")) for route in iter_effective_routes(app.routes)}
    matched = {("POST", p) for p in paths if ONE_TIME_SECRET_PATH.fullmatch(p.removeprefix("/api"))}
    assert matched == ONE_TIME_SECRET_ROUTES
