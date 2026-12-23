"""宿主机巡检：API 挂掉、备份失败、磁盘写满都要有人收到消息（2026-12-22 审计）。"""

from __future__ import annotations

import ast
import os
import subprocess
import sys
from pathlib import Path

import pytest

from scripts import host_watch
from scripts.compose_drift_check import (
    INTENTIONALLY_ABSENT,
    SERVICE_TO_CONTAINER,
    declared_services,
    gateway_exemption,
    temporal_exemption,
)

NOW = 1_800_000_000.0
HOUR = 3600
SCRIPTS = Path(host_watch.__file__).parent


def test_盯的容器和部署声明一致():
    exempt = set(INTENTIONALLY_ABSENT)
    if gateway_exemption():
        exempt.add("litellm-service")
    if temporal_exemption():
        exempt |= {"temporal-service", "temporal-ui", "temporal-admin-tools", "temporal-postgres"}
    declared = {SERVICE_TO_CONTAINER.get(name, f"aicheck-{name}") for name in declared_services() if name not in exempt}
    assert set(host_watch.EXPECTED_CONTAINERS) == declared


def test_缺哪个容器就说哪个():
    running = set(host_watch.EXPECTED_CONTAINERS)
    assert host_watch.container_alerts(running) == []
    assert "aicheck-api" in host_watch.container_alerts(running - {"aicheck-api"})[0]


@pytest.mark.parametrize("status, expected", [
    ({"epoch": NOW - 2 * HOUR, "ok": True, "offsite": "ok"}, []),
    ({"epoch": NOW - 2 * HOUR, "ok": True, "offsite": "unset"}, []),
    ({}, ["没有记录"]),
    ({"epoch": NOW - 30 * HOUR, "ok": True, "offsite": "ok"}, ["30 小时"]),
    ({"epoch": NOW - HOUR, "ok": False, "error": "pg_dump 失败", "offsite": "unset"}, ["pg_dump 失败"]),
    ({"epoch": NOW - HOUR, "ok": True, "offsite": "failed"}, ["异地备份失败"]),
])
def test_备份状态(status, expected):
    alerts = host_watch.backup_alerts(status, NOW)
    assert len(alerts) == len(expected)
    assert all(text in alert for text, alert in zip(expected, alerts, strict=True))


def test_磁盘内存和巡检停摆():
    gib = 1024 ** 3
    assert host_watch.disk_alerts(12 * gib) == [] and host_watch.disk_alerts(5 * gib)
    assert host_watch.memory_alerts("MemTotal: 1 kB\nMemAvailable: 9000000 kB\n") == []
    assert host_watch.memory_alerts("MemAvailable: 900000 kB\n")
    assert host_watch.health_log_alerts(NOW - 600, NOW) == [] and host_watch.health_log_alerts(NOW - HOUR, NOW)


def test_网站连不上会报_部署换容器的短暂中断不报():
    def refuse(*_args, **_kwargs):
        raise ConnectionRefusedError

    down = host_watch.api_alerts(refuse)
    assert down
    assert host_watch.confirmed(down, set()) == [], "第一轮先记下"
    assert host_watch.confirmed(down, {host_watch.alert_key(down[0])}) == down, "连续两轮才报"


def test_一项检查坏掉不拖垮其余():
    def broken():
        raise OSError

    assert host_watch.guarded("磁盘", broken) == ["磁盘检查无法执行：OSError"]


@pytest.mark.parametrize("name", ["host_watch.py", "alert_notify.py"])
def test_宿主机的Python36能跑(name):
    """服务器宿主机是 3.6：语法按 3.6 解析，且不能用 3.7 才有的东西。"""
    source = (SCRIPTS / name).read_text(encoding="utf-8")
    ast.parse(source, feature_version=(3, 6))
    code = source.split('"""', 2)[2]
    for banned in ("from __future__ import annotations", "fromisoformat", "capture_output", "text=True"):
        assert banned not in code, banned


def test_排程环境没有中文编码也跑得完(tmp_path):
    env = {"HOME": str(tmp_path), "PATH": os.environ["PATH"], "PYTHONIOENCODING": "ascii"}
    result = subprocess.run([sys.executable, str(SCRIPTS / "host_watch.py")], env=env, capture_output=True, check=False)
    assert b"Traceback" not in result.stderr, result.stderr.decode("utf-8", "replace")[-500:]
    assert "备份" in result.stdout.decode("utf-8")
