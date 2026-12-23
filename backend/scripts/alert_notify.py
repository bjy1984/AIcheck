"""把告警发到群里。容器内的 health_watch 和宿主机上的 host_watch 共用。

宿主机只有 Python 3.6：这里不能用 3.7 以后的写法（from __future__ import annotations、
datetime.fromisoformat、list[str] 标注都不行）。
"""

import json
import re
import time
import urllib.request
from urllib.parse import urlparse

NOTIFY_REPEAT_HOURS = 24


def alert_key(alert):
    """去掉数字再比：「已 53 小时未跑」和「已 54 小时未跑」是同一件事。"""
    return re.sub(r"\d+(?:\.\d+)?", "#", alert)


def webhook_payload(url, text):
    """企业微信、钉钉同一种格式；飞书不同。"""
    host = urlparse(url).hostname or ""
    if host.endswith(("feishu.cn", "larksuite.com")):
        return {"msg_type": "text", "content": {"text": text}}
    return {"msgtype": "text", "text": {"content": text}}


def notify(alerts, now, *, url, state_path, opener=None, title="AIcheck 生产"):
    """有新问题、满一天还没好、或全部恢复时发一条到群里。返回做了什么，不返回地址（地址里有密钥）。"""
    try:
        with open(state_path, encoding="utf-8") as handle:
            state = json.load(handle)
    except (OSError, ValueError):
        state = {}
    stamp = now.timestamp() if now is not None else time.time()
    previous = set(state.get("keys") or [])
    current = {alert_key(item) for item in alerts}
    try:
        stale = stamp - float(state["sentEpoch"]) >= NOTIFY_REPEAT_HOURS * 3600
    except (KeyError, TypeError, ValueError):
        stale = True
    if not current and not previous:
        return "无需通知"
    if current and not (current - previous) and not stale:
        return "已通知过"
    if current:
        text = title + "告警\n" + "\n".join("• " + item for item in alerts)
    else:
        text = title + "已恢复正常"
    body = json.dumps(webhook_payload(url, text), ensure_ascii=False).encode("utf-8")
    request = urllib.request.Request(url, data=body, headers={"Content-Type": "application/json"})
    try:
        with (opener or urllib.request.urlopen)(request, timeout=15) as response:
            reply = json.loads(response.read().decode("utf-8") or "{}")
    except Exception as exc:  # noqa: BLE001 -- 发不出去只记一行，下一轮再试
        return "通知发送失败：" + exc.__class__.__name__
    code = reply.get("errcode", reply.get("code", 0)) if isinstance(reply, dict) else 0
    if code not in (0, None):
        return "通知被群机器人拒绝：" + str(code)
    # 发成功才记：没发出去就当没通知过，下一轮重发
    try:
        with open(state_path, "w", encoding="utf-8") as handle:
            json.dump({"keys": sorted(current), "sentEpoch": stamp}, handle, ensure_ascii=False)
    except OSError as exc:
        return "通知已发送，状态没记下来：" + exc.__class__.__name__
    return "通知已发送"
