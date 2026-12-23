"""Durable provider selection for an OCR job; callers hold the job execution lock."""
import os
from datetime import UTC, datetime
from typing import Any


class MinerUPendingTimeout(RuntimeError):
    code = "MINERU_PENDING_TIMEOUT"
    retryable = False


# 令牌失效时 MinerU 的回法：HTTP 401/403，或正文里的 A0202（令牌错误）、A0211（令牌过期）。
# 重试同一把令牌没有用，只能换令牌——换之前先改走千问，别让所有资料都识别失败
# （2026-10-28、2026-12-11 两次令牌过期，生产 OCR 全部失败且没人知道）。
AUTH_FAILURE_CODES = frozenset({"HTTP_401", "HTTP_403", "A0202", "A0211"})
REASON_PENDING_TIMEOUT = "MINERU_PENDING_TIMEOUT"
REASON_AUTH_FAILED = "MINERU_AUTH_FAILED"


def is_auth_failure(exc: BaseException) -> bool:
    return str(getattr(exc, "code", "") or "") in AUTH_FAILURE_CODES


def pending_timeout_seconds() -> float:
    try:
        return max(0, float(os.getenv("AICHECK_MINERU_PENDING_TIMEOUT_SECONDS", "60")))
    except ValueError:
        return 60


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
