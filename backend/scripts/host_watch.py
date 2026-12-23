#!/usr/bin/env python3
"""宿主机巡检：盯容器里的巡检盯不到的事。

health_watch.py 跑在 API 容器里，API 挂了它跟着停；磁盘、内存、备份它也看不到。
备份失败、磁盘写满、API 整个掉线都由这里发消息。

整台服务器关机时这里也发不出消息，那要靠机器外面的监控（见 docs/备份与告警.md）。

宿主机只有 Python 3.6，写法见 alert_notify.py 的说明。

    */5 * * * * python3 /home/dev-bjy/AIcheck/backend/scripts/host_watch.py >> /home/dev-bjy/host-watch.log 2>&1
"""

import io
import json
import os
import shutil
import subprocess
import sys
import time
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from alert_notify import alert_key, notify

HOME = os.path.expanduser("~")
HEALTH_URL = "http://127.0.0.1:8081/api/healthz"
SECRETS = os.path.join(HOME, "aicheck-secrets.env")
STATE_PATH = os.path.join(HOME, ".aicheck-host-watch.json")
NOTIFY_STATE_PATH = os.path.join(HOME, ".aicheck-host-watch-notify.json")
HEALTH_LOG = os.path.join(HOME, "health.log")
BACKUP_STATUS = os.path.join(os.getenv("AICHECK_BACKUP_DIR", os.path.join(HOME, "backups")), "last-backup.json")
GIB = 1024.0 ** 3
MIN_FREE_DISK_GIB = 8
MIN_AVAILABLE_MEMORY_GIB = 2
BACKUP_MAX_AGE_HOURS = 26
HEALTH_LOG_MAX_AGE_MINUTES = 35
# 和 docker-compose.deploy.yml 一致，由 tests/test_host_watch.py 核对
EXPECTED_CONTAINERS = (
    "aicheck-api",
    "aicheck-web",
    "aicheck-postgres",
    "aicheck-redis",
    "aicheck-minio",
    "aicheck-ocr-service",
    "aicheck-worker-business",
    "aicheck-worker-cpu-heavy",
    "aicheck-worker-llm",
    "aicheck-worker-ocr-remote",
)


def api_alerts(opener=None):
    try:
        with (opener or urllib.request.urlopen)(HEALTH_URL, timeout=20) as response:
            if 200 <= response.status < 300:
                return []
            return [f"网站打不开（健康检查 HTTP {response.status}）"]
    except Exception as exc:  # noqa: BLE001 -- 任何连不上都算打不开
        return [f"网站打不开（{exc.__class__.__name__}）"]


def container_alerts(running):
    missing = [name for name in EXPECTED_CONTAINERS if name not in running]
    return ["服务没在运行：" + "、".join(missing)] if missing else []


def running_containers():
    return set(subprocess.check_output(["docker", "ps", "--format", "{{.Names}}"], timeout=30).decode("utf-8").split())


def disk_alerts(free_bytes):
    free = free_bytes / GIB
    return [f"磁盘只剩 {free:.1f} GB（低于 {MIN_FREE_DISK_GIB} GB）"] if free < MIN_FREE_DISK_GIB else []


def memory_alerts(meminfo):
    for line in meminfo.splitlines():
        if line.startswith("MemAvailable:"):
            available = int(line.split()[1]) * 1024 / GIB
            if available < MIN_AVAILABLE_MEMORY_GIB:
                return [f"内存只剩 {available:.1f} GB（低于 {MIN_AVAILABLE_MEMORY_GIB} GB）"]
    return []


def backup_alerts(status, now):
    """status 是 backup_production.sh 写的 last-backup.json；没有就是从没成功写过。"""
    if not status:
        return ["数据库备份没有记录——定时备份可能没在跑"]
    alerts = []
    age = (now - float(status.get("epoch") or 0)) / 3600
    if age > BACKUP_MAX_AGE_HOURS:
        alerts.append(f"数据库备份已 {int(age)} 小时没有更新（应每天一次）")
    elif not status.get("ok"):
        reason = status.get("error") or "原因见 backup.log"
        alerts.append(f"最近一次数据库备份失败：{reason}")
    if status.get("offsite") == "failed":
        alerts.append("异地备份失败——机器坏了数据会丢，原因见 backup.log")
    return alerts


def health_log_alerts(modified_at, now):
    minutes = (now - modified_at) / 60
    if minutes > HEALTH_LOG_MAX_AGE_MINUTES:
        return [f"业务巡检已 {int(minutes)} 分钟没有运行（应每 10 分钟一次）"]
    return []


def confirmed(flapping, previous_keys):
    """部署换容器时会短暂不通：连续两轮都不通才算数。"""
    return [item for item in flapping if alert_key(item) in previous_keys]


def read_json(path):
    try:
        with open(path, encoding="utf-8") as handle:
            return json.load(handle)
    except (OSError, ValueError):
        return {}


def webhook_url(path=SECRETS):
    try:
        with open(path, encoding="utf-8") as handle:
            for line in handle:
                if line.startswith("AICHECK_ALERT_WEBHOOK_URL="):
                    return line.split("=", 1)[1].strip()
    except OSError:
        pass
    return ""


def guarded(label, check):
    """一项检查自己坏掉也要报出来，不能拖垮其余几项。"""
    try:
        return check()
    except Exception as exc:  # noqa: BLE001 -- 同上
        return [f"{label}检查无法执行：{exc.__class__.__name__}"]


def read_text(path):
    with open(path, encoding="utf-8") as handle:
        return handle.read()


def main():
    now = time.time()
    flapping = guarded("网站", api_alerts) + guarded("服务", lambda: container_alerts(running_containers()))
    previous = set(read_json(STATE_PATH).get("flapping") or [])
    alerts = confirmed(flapping, previous)
    alerts += guarded("磁盘", lambda: disk_alerts(shutil.disk_usage("/").free))
    alerts += guarded("内存", lambda: memory_alerts(read_text("/proc/meminfo")))
    alerts += guarded("备份", lambda: backup_alerts(read_json(BACKUP_STATUS), now))
    alerts += guarded("业务巡检", lambda: health_log_alerts(os.path.getmtime(HEALTH_LOG), now))
    with open(STATE_PATH, "w", encoding="utf-8") as handle:
        json.dump({"flapping": sorted(alert_key(item) for item in flapping)}, handle)
    summary = "；".join("⚠ " + item for item in alerts) or "✓ 无异常"
    print("[{}] {}".format(time.strftime("%Y-%m-%d %H:%M:%S"), summary))
    url = webhook_url()
    if url:
        print("  " + notify(alerts, None, url=url, state_path=NOTIFY_STATE_PATH, title="AIcheck 服务器"))
    return 1 if alerts else 0


if __name__ == "__main__":
    # cron 环境没有 LANG，3.6 会按 ASCII 输出：一打印中文就中断，告警也发不出去（服务器上实测过）
    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8", line_buffering=True)
    raise SystemExit(main())
