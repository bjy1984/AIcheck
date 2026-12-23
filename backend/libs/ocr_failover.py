"""Durable provider selection for an OCR job; callers hold the job execution lock."""
import os
import re
from datetime import UTC, datetime
from pathlib import PurePosixPath
from typing import Any


class MinerUPendingTimeout(RuntimeError):
    code = "MINERU_PENDING_TIMEOUT"
    retryable = False


class MinerUStalled(MinerUPendingTimeout):
    code = "MINERU_NO_PROGRESS"


# 令牌失效时 MinerU 的回法：HTTP 401/403，或正文里的 A0202（令牌错误）、A0211（令牌过期）。
# 重试同一把令牌没有用，只能换令牌——换之前先改走千问，别让所有资料都识别失败
# （2026-10-28、2026-12-11 两次令牌过期，生产 OCR 全部失败且没人知道）。
AUTH_FAILURE_CODES = frozenset({"HTTP_401", "HTTP_403", "A0202", "A0211"})
REASON_PENDING_TIMEOUT = "MINERU_PENDING_TIMEOUT"
REASON_STALLED = "MINERU_NO_PROGRESS"
REASON_AUTH_FAILED = "MINERU_AUTH_FAILED"
REASON_QUOTA = "MINERU_DAILY_QUOTA_EXHAUSTED"
REASON_PAGE_LIMIT = "MINERU_PAGE_LIMIT_EXCEEDED"
REASON_TOO_LARGE = "MINERU_FILE_TOO_LARGE"
REASON_EMPTY = "MINERU_EMPTY_FILE"
REASON_FORMAT = "MINERU_FORMAT_UNSUPPORTED"
REASON_ENCRYPTED = "MINERU_FILE_ENCRYPTED"
REASON_UNREADABLE = "MINERU_FILE_UNREADABLE"
REASON_PARSE_FAILED = "MINERU_PARSE_FAILED"
REASON_UNAVAILABLE = "MINERU_SERVICE_UNAVAILABLE"

# MinerU 的错误码 → 固定的原因代码。负数错误码过不了 safe_reason 的字符规则，以前全存成空白，
# 所以 2026-10-29 那 26 笔「解析失败」事后查不出原因。
_CODE_REASONS = {
    **dict.fromkeys(AUTH_FAILURE_CODES, REASON_AUTH_FAILED),
    "-60018": REASON_QUOTA,
    "-60002": REASON_FORMAT, "-60004": REASON_EMPTY, "-60005": REASON_TOO_LARGE, "-60006": REASON_PAGE_LIMIT,
    "-60003": REASON_UNREADABLE, "-60011": REASON_UNREADABLE, "-60021": REASON_UNREADABLE,
    "-60010": REASON_PARSE_FAILED, "-60015": REASON_PARSE_FAILED, "-60016": REASON_PARSE_FAILED,
    "-60017": REASON_PARSE_FAILED, "-60020": REASON_PARSE_FAILED,
    "-60007": REASON_UNAVAILABLE, "-60009": "MINERU_QUEUE_FULL", "-10001": REASON_UNAVAILABLE,
    "HTTP_429": "MINERU_RATE_LIMITED",
}
# 任务失败时 MinerU 只给一句话。原话可能带签名网址或令牌，不能入库，只归类成固定代码。
_MESSAGE_REASONS = (
    (re.compile(r"encrypt|password|加密|密码", re.IGNORECASE), REASON_ENCRYPTED),
    (re.compile(r"pages?\b.{0,30}(?:exceed|limit)|(?:exceed|limit).{0,30}\bpages?\b|页数", re.IGNORECASE), REASON_PAGE_LIMIT),
    (re.compile(r"(?:file|size).{0,20}(?:too large|exceed)|文件(?:大小|过大)", re.IGNORECASE), REASON_TOO_LARGE),
    (re.compile(r"daily|quota|额度|每日", re.IGNORECASE), REASON_QUOTA),
    (re.compile(r"empty file|空文件", re.IGNORECASE), REASON_EMPTY),
    (re.compile(r"unsupported|不支持", re.IGNORECASE), REASON_FORMAT),
    (re.compile(r"corrupt|damaged|broken|cannot (?:open|read)|failed to (?:open|read)|损坏|读取失败", re.IGNORECASE), REASON_UNREADABLE),
)
# 千问也救不了的：两家都只收 200 页；空文件、加密文件换谁都读不出来。
_NO_PROVIDER_CAN_HELP = frozenset({REASON_PAGE_LIMIT, REASON_EMPTY, REASON_ENCRYPTED})
_QWEN_SUFFIXES = frozenset({"pdf", "png", "jpg", "jpeg", "webp", "bmp", "tiff", "tif", "doc", "docx", "xls", "xlsx", "ppt", "pptx"})
# MinerU 交回来的结果包坏了，也算 MinerU 的故障；原文件丢了、存储写不进去则不是。
_BROKEN_RESULT_PREFIXES = ("MINERU_ZIP_", "MINERU_JSON_", "MINERU_PAGE_LAYOUT_", "MINERU_ARTIFACT_AMBIGUOUS", "MINERU_RESULT_URL_")


# 给上传的人看的原因分类。只分「他能做什么」不同的几种，文字由前端写。
_USER_CATEGORIES = {
    REASON_PAGE_LIMIT: "page_limit", "DOCUMENT_PAGE_LIMIT_EXCEEDED": "page_limit",
    REASON_ENCRYPTED: "encrypted", REASON_EMPTY: "empty",
    REASON_FORMAT: "format", "QWEN_SOURCE_FORMAT_UNSUPPORTED": "format",
    "MINERU_SOURCE_MISSING": "source_missing", "QWEN_SOURCE_MISSING": "source_missing",
    REASON_UNREADABLE: "unreadable",
}


def recognition_failure_category(diagnostics: Any) -> str:
    """识别失败的原因分类；认不出来的一律算系统这边没完成（service），可以再试。"""
    for item in diagnostics if isinstance(diagnostics, list) else []:
        for key in ("reason", "code", "fallbackReason") if isinstance(item, dict) else ():
            if category := _USER_CATEGORIES.get(str(item.get(key) or "")):
                return category
    return "service"


FALLBACK_MESSAGES = {
    REASON_PENDING_TIMEOUT: "MinerU 排队超时", REASON_STALLED: "MinerU 长时间没有进度", REASON_AUTH_FAILED: "MinerU 令牌失效",
    REASON_QUOTA: "MinerU 每日额度用完", REASON_TOO_LARGE: "文件超过 MinerU 大小上限", REASON_UNAVAILABLE: "MinerU 服务不可用",
    REASON_PARSE_FAILED: "MinerU 解析失败", REASON_UNREADABLE: "MinerU 读不出这份文件",
}


def message_reason(message: object) -> str:
    text = str(message or "")
    return next((reason for pattern, reason in _MESSAGE_REASONS if pattern.search(text)), REASON_PARSE_FAILED)


def failure_reason(exc: BaseException) -> str:
    """这次失败的固定原因代码；认不出来也要留下能查的东西。"""
    if reason := str(getattr(exc, "reason", "") or ""):
        return reason
    code = str(getattr(exc, "code", "") or "")
    if code in _CODE_REASONS:
        return _CODE_REASONS[code]
    if re.fullmatch(r"HTTP_5\d\d", code):
        return REASON_UNAVAILABLE
    if re.fullmatch(r"-?\d{1,8}", code):
        return f"MINERU_CODE_{code.lstrip('-')}"
    return code


def failover_reason(job: dict[str, Any], exc: BaseException, *, retries_left: bool) -> str:
    """该不该改走千问；该就回原因，不该回空串。重试还有机会的先重试。"""
    code = str(getattr(exc, "code", "") or "")
    from_provider = getattr(exc, "from_provider", False) or code.startswith(_BROKEN_RESULT_PREFIXES)
    if job.get("activeProvider") == "qwen" or not from_provider or (retries_left and getattr(exc, "retryable", False)):
        return ""
    reason = failure_reason(exc)
    suffix = PurePosixPath(str(job.get("fileName") or job.get("storageKey") or "")).suffix.lower().lstrip(".")
    return "" if reason in _NO_PROVIDER_CAN_HELP or (suffix and suffix not in _QWEN_SUFFIXES) else reason


def pending_timeout_seconds() -> float:
    try:
        return max(0, float(os.getenv("AICHECK_MINERU_PENDING_TIMEOUT_SECONDS", "60")))
    except ValueError:
        return 60


def stall_timeout_seconds() -> float:
    try:
        return max(0, float(os.getenv("AICHECK_MINERU_STALL_TIMEOUT_SECONDS", "1800")))
    except ValueError:
        return 1800


def provider_stalled(job: dict[str, Any], state: str, progress: Any = None, *, now: datetime | None = None) -> bool:
    """一直「处理中」却没有进度。大文件本来就慢，所以只看页数有没有往前走，不看总时长。"""
    if state not in {"running", "converting"}:
        job.pop("stallWatch", None)
        return False
    current = now or datetime.now(UTC)
    pages = str(progress.get("extracted_pages") or "") if isinstance(progress, dict) else ""
    watch = job.get("stallWatch") if isinstance(job.get("stallWatch"), dict) else {}
    if not watch.get("since") or watch.get("mark") != f"{state}:{pages}":
        job["stallWatch"] = {"since": current.isoformat(), "mark": f"{state}:{pages}"}
        return False
    try:
        since = datetime.fromisoformat(str(watch["since"]))
    except ValueError:
        job.pop("stallWatch", None)
        return False
    return (current - since).total_seconds() >= stall_timeout_seconds()


def observe_provider(job: dict[str, Any], state: str, *, now: datetime | None = None) -> bool:
    """Return whether the current continuous pending interval exhausted its budget."""
    if job.get("activeProvider") == "qwen":
        return True
    if state != "pending":
        job.pop("pendingSince", None)
        return False
    current = now or datetime.now(UTC)
    if not job.get("pendingSince"):
        job["pendingSince"] = current.isoformat()
    try:
        since = datetime.fromisoformat(job["pendingSince"])
        if since.tzinfo is None:
            since = since.replace(tzinfo=UTC)
    except (TypeError, ValueError):
        since = current
        job["pendingSince"] = current.isoformat()
    return (current - since).total_seconds() >= pending_timeout_seconds()


def select_qwen(job: dict[str, Any], *, reason: str = REASON_PENDING_TIMEOUT) -> None:
    if job.get("activeProvider") == "qwen":
        return
    job["activeProvider"] = "qwen"
    job["fallback"] = {
        "from": "mineru", "to": "qwen", "reason": reason,
        "switchedAt": datetime.now(UTC).isoformat(),
        "providerTaskId": job.get("providerTaskId"),
        "localWaitStopped": True, "remoteCancellation": "unsupported",
    }
