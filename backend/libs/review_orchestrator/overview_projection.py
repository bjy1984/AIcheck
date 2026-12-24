"""总览用的审查记录：只取状态、时间和逐项结论，不复制整份记录。

总览一次列出全部节点，每个节点只看最新一次审查；完整展开（review_run_view、
safe_ai_run_view）要复制几百 KB 的提示词、草稿和执行图，总览一个字都不用。
两边的状态改判走同一段代码，不会一边说「执行中」、一边说「未能执行」。
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from libs.review_orchestrator import output_contract
from libs.review_orchestrator.execution import reconcile_abandoned_run

_TIME_FIELDS = (
    "updatedAt",
    "finishedAt",
    "completedAt",
    "feedbackAt",
    "createdAt",
    "submittedAt",
    "generatedAt",
    "boundAt",
    "startedAt",
)
AI_RUN_FIELDS = ("id", "tenantId", "reviewRunId", "status", "reviewMode", "advisoryOnly", "errorMessage", *_TIME_FIELDS)
REVIEW_RUN_FIELDS = (
    "id",
    "reviewRunId",
    "aiRunId",
    "status",
    "failureReason",
    "errorCode",
    "errorMessage",
    *_TIME_FIELDS,
)


def _pick(record: dict[str, Any], fields: tuple[str, ...]) -> dict[str, Any]:
    return {key: record[key] for key in fields if key in record}


def ai_run_overview_view(run: dict[str, Any], view: Callable[[dict[str, Any]], dict[str, Any]]) -> dict[str, Any]:
    """先只留总览要的字段，再走和节点页一样的视图（含按 ReviewRun 实况改判状态）。"""
    return view(_pick(run, AI_RUN_FIELDS))


def review_run_overview_view(run: dict[str, Any], state: dict[str, Any]) -> dict[str, Any]:
    view = _pick(run, REVIEW_RUN_FIELDS)
    outcomes = output_contract.atomic_check_outcomes(output_contract.run_check_records(run, state), run)
    if outcomes:
        view["atomicCheckOutcomes"] = outcomes
    reconcile_abandoned_run(view)
    return view
