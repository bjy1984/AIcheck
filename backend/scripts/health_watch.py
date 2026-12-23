"""生产巡检：几分钟一次，只报**会咬人**的那几件事。

## 为什么需要它

这轮所有问题都是我主动去查才发现的，而它们的共同点是**不报错**：
OCR 成功但切片空转、向量化配置丢失、报审被永久拦下——
容器是 unless-stopped，进程一直活着，日志干干净净。

灰度期间没人盯着的话，同样的故障会安静地存在很久。

## 判据取自「业务是否在推进」，不是「进程是否活着」

- 待处理任务积压且**长时间没有进展**：队列卡住的典型形态；
- 近一小时任务失败率过高：链路坏了，而不是个别难件；
- 知识文件处于失败态的比例；
- API 健康端点。

每条都给出**当前值和判据**，不合格时写进 /home/dev-bjy/health-alert.log，
并把最近一次结果写到 /home/dev-bjy/health-status.txt（人和脚本都能读）。

只写日志等于没人知道：2026-12 令牌过期让生产 OCR 停了十几天，夜间探针也没跑，
日志里天天有 ⚠，没有人看。配了 AICHECK_ALERT_WEBHOOK_URL（企业微信、钉钉或飞书的
群机器人地址）就同时发到群里：新问题立刻发，同一批问题一天最多一次，恢复时发一条。

## 用法

    */10 * * * * docker exec aicheck-api python3 /app/scripts/health_watch.py
"""

from __future__ import annotations

import json
import os
import re
import sys
import urllib.error
import urllib.request
from datetime import datetime, timedelta
from urllib.parse import urlparse

sys.path.insert(0, "/app")

STATUS_PATH = "/tmp/health-status.txt"
ALERT_PATH = "/tmp/health-alert.log"
# 放宿主机挂载目录：容器重建后还记得发过什么，不会每次部署都重发一遍
NOTIFY_STATE_PATH = "/app/output/ops/health-alert-state.json"
NOTIFY_REPEAT_HOURS = 24
# 只载巡检要看的集合。整库要 5.7 GB，和夜间探针撞在一起会触发内核 OOM（2026-12-22）
HEALTH_STATE_KEYS = {
    "knowledge_sources",
    "knowledge_files",
    "knowledge_tasks",
    "model_call_attempts",
    "ocr_jobs",
}


def check() -> tuple[list[str], list[str]]:
    from libs.contracts.responses import SERVER_TZ
    from libs.db.repository import load_state, repo

    load_state(set(HEALTH_STATE_KEYS))
    # 时间口径必须和库里一致：记录写的是 SERVER_TZ（Asia/Shanghai），
    # 容器跑的是 UTC。拿 UTC 去比会得到**负数**的「多久没动」，
    # 于是「长时间无进展」这条告警永远不触发——
    # 0819 实测 -469 分钟。不会报警的监控比没有监控更糟。
    now = datetime.now(SERVER_TZ)
    alerts: list[str] = []
    facts: list[str] = []

    # 项目资料不再做切片/向量化（被审对象，不是检索语料）——索引健康
    # 只对标准库有意义，把项目文件算进来会永远告警。
    project_sources = {
        str(s.get("id"))
        for s in repo.state.get("knowledge_sources", [])
        if isinstance(s, dict) and str(s.get("sourceType") or "") in {"project-file", "project_file"}
    }
    kfs = [
        item
        for item in repo.state.get("knowledge_files", [])
        if isinstance(item, dict) and str(item.get("sourceId") or "") not in project_sources
    ]
    pending = [k for k in kfs if str(k.get("vectorStatus")) in {"待向量化", "向量化中"}]
    failed = [k for k in kfs if str(k.get("vectorStatus")) == "向量化失败"]
    # 只看向量化状态会漏掉一大半积压：卡在切片前的文件 vectorStatus 还是「未向量化」，
    # 巡检从来看不见它们（2026-08-29 审计：67 份未切片文件对巡检完全隐形）。
    # 索引未完成 = 切片或向量化任一没到终点，这才是用户感受到的「传了没用」。
    incomplete = [
        k
        for k in kfs
        if not (
            str(k.get("sliceStatus") or "") == "已切片"
            and str(k.get("vectorStatus") or "") == "已向量化"
            and int(k.get("vectorCount") or 0) > 0
        )
    ]
    facts.append(
        f"知识文件 {len(kfs)}：索引未完成 {len(incomplete)}（其中待向量化 {len(pending)}、失败 {len(failed)}）"
    )
    if kfs and len(incomplete) / len(kfs) > 0.40:
        alerts.append(
            f"索引未完成率 {len(incomplete)}/{len(kfs)} = {len(incomplete) / len(kfs):.0%}"
            "（判据：40%）——大量资料传了但检索用不上，报审会被卡住"
        )

    # 积压本身不是问题，**长时间不动**才是。用最近更新时间判断有没有进展。
    if pending:
        newest = max(str(k.get("updatedAt") or "") for k in pending)
        stalled_since = str(newest)[:19]
        try:
            moved_at = datetime.fromisoformat(stalled_since).replace(tzinfo=SERVER_TZ)
            idle_minutes = (now - moved_at).total_seconds() / 60
        except ValueError:
            idle_minutes = 0
        facts.append(f"最近一次处理进展：{stalled_since}（{idle_minutes:.0f} 分钟前）")
        if idle_minutes > 30:
            alerts.append(
                f"向量化队列 {len(pending)} 份待处理，但已 {idle_minutes:.0f} 分钟没有进展"
                "（判据：30 分钟）——worker 可能挂了或队列卡住"
            )

    if kfs and len(failed) / len(kfs) > 0.25:
        alerts.append(
            f"知识文件失败率 {len(failed)}/{len(kfs)} = {len(failed) / len(kfs):.0%}"
            "（判据：25%）——多半是链路坏了，不是个别难件"
        )

    tasks = [item for item in repo.state.get("knowledge_tasks", []) if isinstance(item, dict)]
    hour_ago = (now - timedelta(hours=1)).strftime("%Y-%m-%d %H:%M:%S")
    recent = [t for t in tasks if str(t.get("updatedAt") or "") >= hour_ago]
    recent_failed = [t for t in recent if str(t.get("status")) == "失败"]
    if recent:
        facts.append(f"近一小时任务 {len(recent)}：失败 {len(recent_failed)}")
        if len(recent_failed) / len(recent) > 0.5:
            alerts.append(
                f"近一小时任务失败率 {len(recent_failed)}/{len(recent)}（判据：50%）"
            )

    try:
        with urllib.request.urlopen("http://127.0.0.1:8000/healthz", timeout=15) as response:
            healthy = 200 <= response.status < 300
    except Exception as exc:  # noqa: BLE001 -- report per-item/probe failure without abandoning the audit batch
        healthy = False
        facts.append(f"健康端点异常：{exc.__class__.__name__}")
    if not healthy:
        alerts.append("API /healthz 不可用")
    else:
        facts.append("API /healthz 正常")

    # 当日 LLM 成本：按 model_call_attempts 的 costNormalized.total 汇总。
    # 供应商故障引发的重试风暴或 prompt 膨胀都会先体现在这里；
    # 超阈值只告警不熔断——审批型业务宁可花钱也不能静默停摆。
    import os as _os

    today = now.strftime("%Y-%m-%d")
    attempts_today = [
        item
        for item in repo.state.get("model_call_attempts", [])
        if isinstance(item, dict) and str(item.get("createdAt") or "").startswith(today)
    ]
    cost_today = sum(
        float((item.get("costNormalized") or {}).get("total") or 0)
        for item in attempts_today
    )
    cost_limit = float(_os.getenv("AICHECK_LLM_DAILY_COST_ALERT_CNY", "50"))
    facts.append(f"当日 LLM 调用 {len(attempts_today)} 次，成本 ¥{cost_today:.2f}")
    if cost_today > cost_limit:
        alerts.append(
            f"当日 LLM 成本 ¥{cost_today:.2f} 超过告警线 ¥{cost_limit:.0f}"
            "（AICHECK_LLM_DAILY_COST_ALERT_CNY）——检查是否有重试风暴或 prompt 膨胀"
        )

    # 模型这条路通不通。2026-09-10 生产的密钥失效，AI 审查、一键分析、文件分类
    # 全停，最后一次成功是前一天 04:11——**没有任何一项巡检会发现**，是查别的事
    # 撞上的。一键分析探针刻意不烧 LLM，熔断器只计 5xx/429/超时（401 不该退避，
    # 退避也修不好一把错的密钥），于是密钥失效正好落在所有监控的缝里。
    alerts_before = len(alerts)
    alerts.extend(model_reachability_alerts(repo.state.get("model_call_attempts") or [], now))
    if len(alerts) == alerts_before:
        facts.append("模型可达")

    ocr_jobs = [item for item in repo.state.get("ocr_jobs", []) if isinstance(item, dict)]
    alerts_before = len(alerts)
    alerts.extend(ocr_result_alerts(ocr_jobs, now))
    alerts.extend(mineru_token_alerts(ocr_jobs, now))
    if len(alerts) == alerts_before:
        facts.append("文字识别正常")

    # 夜间探针（六角色写审计 + 一键分析可用性）必须**新鲜且全绿**。
    # 探针只在夜里跑，坏了没人看日志等于没跑；状态文件在宿主机挂载目录，
    # 跨部署持久，文件缺失本身就是异常（要么探针从没跑过，要么写不进去）。
    for label, path in (
        ("写审计探针", "/app/output/ops/last-write-probe.json"),
        ("一键分析探针", "/app/output/ops/last-analysis-probe.json"),
        ("安全攻击面探针", "/app/output/ops/last-security-probe.json"),
    ):
        probe_alert = probe_status_alert(label, path, now)
        if probe_alert:
            alerts.append(probe_alert)
        else:
            facts.append(f"{label}：新鲜且全绿")

    return alerts, facts


def _job_time(job: dict, now: datetime) -> datetime | None:
    try:
        return datetime.strptime(str(job.get("updatedAt") or "")[:19], "%Y-%m-%d %H:%M:%S").replace(
            tzinfo=now.tzinfo
        )
    except ValueError:
        return None


def ocr_result_alerts(jobs: list, now: datetime, *, days: int = 7, streak: int = 3) -> list[str]:
    """最近几份资料的文字识别**连续**失败就报。

    看连续、不看比例：个别坏文件失败是正常的，最近每一份都失败才是链路坏了。
    资料少的时候一天只有一两份，按小时算比例永远凑不够数，所以往回看几天。
    """
    finished = []
    for job in jobs:
        at = _job_time(job, now)
        if at is None or (now - at).total_seconds() > days * 86400:
            continue
        if str(job.get("status")) in {"success", "failed"}:
            finished.append((at, job))
    finished.sort(key=lambda item: item[0], reverse=True)
    failed = 0
    for _, job in finished:
        if str(job.get("status")) != "failed":
            break
        failed += 1
    if failed < streak:
        return []
    diagnostics = finished[0][1].get("diagnostics") or []
    code = next((str(d.get("code")) for d in diagnostics if isinstance(d, dict) and d.get("code")), "未知")
    return [f"文字识别（OCR）最近 {failed} 份全部失败（最新错误 {code}）——新上传的资料都识别不了"]


def mineru_token_alerts(jobs: list, now: datetime, *, opener=None) -> list[str]:
    """MinerU 令牌还能不能用。

    令牌会过期（2026-10-28、2026-12-11 各一次），过期时每份资料都识别失败。现在会自动
    改走千问，资料照样能识别，但按页收费、表格还原也不如 MinerU，所以仍要有人去换令牌。
    最近 6 小时有 MinerU 真的识别成功过就不用探。查一个不存在的任务不收费、不上传任何东西。
    """
    for job in jobs:
        at = _job_time(job, now)
        if (
            at is not None
            and (now - at).total_seconds() <= 6 * 3600
            and str(job.get("status")) == "success"
            and job.get("provider") == "mineru"
            and job.get("activeProvider") != "qwen"
        ):
            return []
    try:
        from libs.integrations.mineru_client import load_mineru_config

        config = load_mineru_config(validate=False)
    except Exception as exc:  # noqa: BLE001 -- 一项检查坏掉不能拖垮整批巡检
        return [f"MinerU 配置读取失败：{exc.__class__.__name__}"]
    if not config.api_key:
        return ["MinerU 令牌没有配置——资料无法识别"]
    request = urllib.request.Request(
        f"{config.base_url}/api/v4/extract/task/aicheck-token-check",
        headers={"Authorization": f"Bearer {config.api_key}"},
    )
    try:
        with (opener or urllib.request.urlopen)(request, timeout=20):
            return []
    except urllib.error.HTTPError as exc:
        if exc.code in {401, 403}:
            return [f"MinerU 令牌已失效（HTTP {exc.code}）——要去 MinerU 控制台重新签发并更新到服务器，重试修不好"]
        return []  # 其他状态说明服务有回应；真连不上由上面的识别结果来报
    except Exception:  # noqa: BLE001 -- 一时连不上不算令牌失效，别误报
        return []


def alert_key(alert: str) -> str:
    """去掉数字再比：「已 53 小时未跑」和「已 54 小时未跑」是同一件事。"""
    return re.sub(r"\d+(?:\.\d+)?", "#", alert)


def webhook_payload(url: str, text: str) -> dict:
    """企业微信、钉钉同一种格式；飞书不同。"""
    host = urlparse(url).hostname or ""
    if host.endswith(("feishu.cn", "larksuite.com")):
        return {"msg_type": "text", "content": {"text": text}}
    return {"msgtype": "text", "text": {"content": text}}


def notify(alerts: list[str], now: datetime, *, url: str, state_path: str, opener=None) -> str:
    """有新问题、满一天还没好、或全部恢复时发一条到群里。返回做了什么，不返回地址（地址里有密钥）。"""
    try:
        with open(state_path, encoding="utf-8") as handle:
            state = json.load(handle)
    except (OSError, ValueError):
        state = {}
    previous = set(state.get("keys") or [])
    current = {alert_key(item) for item in alerts}
    try:
        sent_at = datetime.fromisoformat(str(state.get("sentAt") or ""))
        stale = (now - sent_at).total_seconds() >= NOTIFY_REPEAT_HOURS * 3600
    except (TypeError, ValueError):
        stale = True
    if not current and not previous:
        return "无需通知"
    if current and not (current - previous) and not stale:
        return "已通知过"
    if current:
        text = "AIcheck 生产告警\n" + "\n".join(f"• {item}" for item in alerts)
    else:
        text = "AIcheck 生产已恢复正常"
    body = json.dumps(webhook_payload(url, text), ensure_ascii=False).encode()
    request = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json"})
    try:
        with (opener or urllib.request.urlopen)(request, timeout=15) as response:
            reply = json.loads(response.read().decode() or "{}")
    except Exception as exc:  # noqa: BLE001 -- 发不出去只记一行，下一轮再试
        return f"通知发送失败：{exc.__class__.__name__}"
    code = reply.get("errcode", reply.get("code", 0)) if isinstance(reply, dict) else 0
    if code not in (0, None):
        return f"通知被群机器人拒绝：{code}"
    # 发成功才记：没发出去就当没通知过，下一轮重发
    try:
        with open(state_path, "w", encoding="utf-8") as handle:
            json.dump({"keys": sorted(current), "sentAt": now.isoformat()}, handle, ensure_ascii=False)
    except OSError as exc:
        return f"通知已发送，状态没记下来：{exc.__class__.__name__}"
    return "通知已发送"


def recent_model_success(attempts: list, now: datetime, hours: float = 6.0) -> bool:
    """最近有没有一次真的成功调用。

    有真实流量成功过，就不必再发探测请求——**真实流量本身就是最好的探针**，
    而且不花钱。只在安静的时候才去探，那也正是故障最容易没人发现的时候。
    """
    from libs.contracts.responses import SERVER_TZ

    for row in attempts:
        if not isinstance(row, dict) or row.get("status") != "success":
            continue
        try:
            at = datetime.strptime(str(row.get("createdAt") or ""), "%Y-%m-%d %H:%M:%S").replace(tzinfo=SERVER_TZ)
        except ValueError:
            continue
        if (now - at).total_seconds() <= hours * 3600:
            return True
    return False


def model_reachability_alerts(attempts: list, now: datetime) -> list[str]:
    """安静时探一次；失效/欠费/连不上分开报，因为处置方式完全不同。"""
    if recent_model_success(attempts, now):
        return []
    # 整段都要包住，不能只包 import：读配置、取密钥同样会抛，
    # 而这个函数抛出去会让 main() 把整批巡检降级成一句"巡检脚本自身异常"，
    # 其余十几项检查连跑都不跑——一个检查坏掉不该把监控整个关掉。
    try:
        import urllib.request

        from libs.model_reachability import probe_provider, summarize
        from libs.qwen_runtime import official_api_key, qwen_runtime_config

        def opener(url, data, headers, timeout):
            return urllib.request.urlopen(
                urllib.request.Request(url, data=data, headers=headers), timeout=timeout
            ).read()

        config = qwen_runtime_config()
        result = probe_provider(
            "primary",
            str(config.get("baseUrl") or ""),
            official_api_key(config),
            str((config.get("models") or {}).get("review") or "qwen-plus"),
            opener=opener,
            timeout=20.0,
        )
        outcome = summarize([result])
    except Exception as exc:  # noqa: BLE001 -- 报出来，但不拖垮整批巡检
        return [f"模型可达性检查无法执行：{exc.__class__.__name__}"]
    if outcome["ok"]:
        return []
    hint = {
        "invalid_key": "密钥无效，要在供应商控制台重新签发（退避重试修不好）",
        "no_plan": "套餐未购买或已过期，要去供应商控制台购买/续订（密钥本身是好的，重新签发没用）",
        "no_balance": "账户余额不足，要充值",
        "not_configured": "地址或密钥没配",
    }.get(str(result.get("reason")), "供应商侧不可用或网络不通，先观察")
    return [f"模型调不动（{result.get('reason')}，HTTP {result.get('status')}）——{hint}"]


def probe_status_alert(label: str, path: str, now: datetime) -> str | None:
    """探针状态文件的判定：缺失/过期(26h)/有失败步 → 告警文案，健康 → None。"""
    try:
        with open(path, encoding="utf-8") as handle:
            status = json.load(handle)
    except FileNotFoundError:
        return f"{label}状态文件缺失（{path}）——探针没跑过或写不进去"
    except (OSError, ValueError) as exc:
        return f"{label}状态文件读取失败：{exc.__class__.__name__}"
    try:
        ran_at = datetime.strptime(str(status.get("at") or ""), "%Y-%m-%d %H:%M:%S").replace(
            tzinfo=now.tzinfo
        )
    except ValueError:
        return f"{label}状态文件时间戳不合法：{status.get('at')!r}"
    age_hours = (now - ran_at).total_seconds() / 3600
    if age_hours > 26:
        return f"{label}已 {age_hours:.0f} 小时未跑（判据：26 小时）——定时任务可能没了"
    failed = int(status.get("failed") or 0)
    if failed:
        steps = "、".join(str(s) for s in (status.get("failedSteps") or [])[:3])
        return f"{label}失败 {failed}/{status.get('total')} 步：{steps}"
    return None


def main() -> int:
    from libs.contracts.responses import SERVER_TZ
    from libs.contracts.responses import server_time as _server_time

    stamp = _server_time()
    try:
        alerts, facts = check()
    except Exception as exc:  # noqa: BLE001 -- report per-item/probe failure without abandoning the audit batch
        alerts, facts = [f"巡检脚本自身异常：{exc.__class__.__name__}: {exc}"], []

    lines = [f"[{stamp}]"] + [f"  {item}" for item in facts]
    lines += [f"  ⚠ {item}" for item in alerts] or ["  ✓ 无异常"]
    report = "\n".join(lines)
    print(report)
    with open(STATUS_PATH, "w", encoding="utf-8") as handle:
        handle.write(report + "\n")
    if alerts:
        with open(ALERT_PATH, "a", encoding="utf-8") as handle:
            handle.write(report + "\n")
    webhook = os.getenv("AICHECK_ALERT_WEBHOOK_URL", "").strip()
    if webhook:
        print(f"  {notify(alerts, datetime.now(SERVER_TZ), url=webhook, state_path=NOTIFY_STATE_PATH)}")
    return 1 if alerts else 0


if __name__ == "__main__":
    raise SystemExit(main())
