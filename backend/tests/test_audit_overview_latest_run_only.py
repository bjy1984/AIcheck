"""监检总览：每个节点只展开最新一次审查，结果和完整展开一样（2026-12-23 审计第 4 批 P1-3）。

ECD202 有 345 次历史审查，总览原来逐次完整复制，单独请求也要 5–7 秒，
而页面只显示每个节点最新一次的状态和结论。
"""

from __future__ import annotations

from typing import Any

import pytest

from apps.api import routes
from libs.db.repository import repo
from libs.review_orchestrator.execution import review_run_view
from libs.review_orchestrator.overview_projection import AI_RUN_FIELDS, REVIEW_RUN_FIELDS

PROJECT_ID = "P-2026-HDCP-001"
NODE_ID = 24
HEAVY = {"promptAudit": {"messages": ["x" * 2000]}, "findingDrafts": [{"id": "F-1", "title": "长"}]}


def _review_run(suffix: str, created_at: str, status: str, **extra: Any) -> dict[str, Any]:
    return {
        "id": f"RRUN-OV-{suffix}", "reviewRunId": f"RRUN-OV-{suffix}", "aiRunId": f"AIRUN-OV-{suffix}",
        "projectId": PROJECT_ID, "nodeId": NODE_ID, "status": status, "createdAt": created_at, **HEAVY, **extra,
    }


def _ai_run(suffix: str, created_at: str, status: str, **extra: Any) -> dict[str, Any]:
    return {
        "id": f"AIRUN-OV-{suffix}", "reviewRunId": f"RRUN-OV-{suffix}", "projectId": PROJECT_ID, "nodeId": NODE_ID,
        "status": status, "createdAt": created_at, **HEAVY, **extra,
    }


def _outcome(suffix: str, result: str) -> dict[str, Any]:
    return {
        "id": f"RCR-OV-{suffix}", "reviewRunId": f"RRUN-OV-{suffix}", "projectId": PROJECT_ID, "nodeId": NODE_ID,
        "ruleCode": "R24", "atomicCheckResults": [{"atomicCheckId": "AC-R24-01", "result": result}],
    }


@pytest.fixture
def runs(monkeypatch):
    def install(ai_runs: list[dict[str, Any]], review_runs: list[dict[str, Any]], checks: list[dict[str, Any]]) -> None:
        for key, items in (("ai_runs", ai_runs), ("review_runs", review_runs), ("rule_check_results", checks)):
            monkeypatch.setitem(repo.state, key, items)
        # 示范数据里这个节点已有人工意见，结论一律显示「通过」，会盖住要比的 AI 结论
        monkeypatch.setitem(repo.state, "review_opinions", [])

    return install


CASES = {
    "两次都跑完": (
        [_ai_run("A", "2026-12-01 08:00:00", "完成"), _ai_run("B", "2026-12-02 08:00:00", "待人工确认")],
        [
            _review_run("A", "2026-12-01 08:00:00", "completed"),
            _review_run("B", "2026-12-02 08:00:00", "waiting_human_review"),
        ],
        [_outcome("A", "passed"), _outcome("B", "failed")],
    ),
    "审查已失败但AI记录还停在推理中": (
        [_ai_run("A", "2026-12-01 08:00:00", "推理中")],
        [_review_run("A", "2026-12-01 08:00:00", "failed", failureReason="资料超出上下文")],
        [],
    ),
    "排队太久没人执行": (
        [_ai_run("A", "2026-01-01 08:00:00", "推理中")],
        [_review_run("A", "2026-01-01 08:00:00", "queued")],
        [],
    ),
    "最新一次审查不是AI记录关联的那次": (
        [_ai_run("A", "2026-12-01 08:00:00", "完成")],
        [
            _review_run("A", "2026-12-01 08:00:00", "waiting_human_review"),
            _review_run("Z", "2026-12-03 08:00:00", "failed"),
        ],
        [_outcome("A", "evidence_insufficient")],
    ),
    "只做过缺项预审": (
        [_ai_run("A", "2026-12-01 08:00:00", "完成", reviewMode="gap_precheck", advisoryOnly=True)], [], [],
    ),
    "没审过": ([], [], []),
}


@pytest.mark.parametrize("name", CASES)
def test_overview_projection_matches_the_full_one(runs, name: str) -> None:
    runs(*CASES[name])
    slim, full = (
        routes.build_inspection_audit_workspace(
            PROJECT_ID, NODE_ID, scope=None, include_content=include_content, role="inspection"
        )
        for include_content in (False, True)
    )
    assert slim["conclusion"] == full["conclusion"]
    assert slim["latestActivityAt"] == full["latestActivityAt"]
    # 来源清单除外：总览不下发，见 _inspection_audit_overview 的 sourceRefs: []
    assert [{**item, "sourceRefs": []} for item in slim["items"]] == [
        {**item, "sourceRefs": []} for item in full["items"]
    ]


def test_cases_cover_the_interesting_states(runs) -> None:
    """对照组：上面几种情况真的走到了不同分支，不是全部「未运行」所以相等。"""
    seen = set()
    for case in CASES.values():
        runs(*case)
        view = routes.build_inspection_audit_workspace(
            PROJECT_ID, NODE_ID, scope=None, include_content=False, role="inspection"
        )
        ai_item = next(item for item in view["items"] if item["key"] == "ai_review")
        seen.add((ai_item["status"], view["conclusion"]["group"]))
    assert {status for status, _ in seen} >= {"completed", "failed", "needs_attention", "not_started"}
    assert {group for _, group in seen} >= {"failed", "not_started"}


def test_overview_never_expands_old_runs(runs, monkeypatch) -> None:
    history = 30
    runs(
        [_ai_run(str(i), f"2026-11-{i + 1:02d} 08:00:00", "完成") for i in range(history)],
        [_review_run(str(i), f"2026-11-{i + 1:02d} 08:00:00", "completed") for i in range(history)],
        [],
    )
    expanded: list[int] = []
    original = routes.safe_ai_run_view
    monkeypatch.setattr(routes, "safe_ai_run_view", lambda run: (expanded.append(len(run)), original(run))[1])
    monkeypatch.setattr(
        routes, "review_run_view", lambda *_a, **_k: pytest.fail("总览不该完整展开审查记录")
    )
    routes.build_inspection_audit_workspace(PROJECT_ID, NODE_ID, scope=None, include_content=False, role="inspection")
    assert len(expanded) == 1, f"30 次历史里展开了 {len(expanded)} 次，应只看最新一次"
    assert expanded[0] <= len(AI_RUN_FIELDS), "只带总览要的字段，不带提示词和草稿"
    assert not {"promptAudit", "findingDrafts"} & {*AI_RUN_FIELDS, *REVIEW_RUN_FIELDS}


def test_full_view_is_unchanged_for_the_node_page() -> None:
    """节点页仍拿完整视图：执行图摘要、条款快照、修订号都在。"""
    view = review_run_view(_review_run("A", "2026-12-01 08:00:00", "completed"))
    assert {"graphSummary", "clausePackageSnapshot", "revision", "etag", "findingDrafts"} <= set(view)
    assert "promptAudit" not in view


def test_only_this_nodes_bindings_are_permission_checked(monkeypatch) -> None:
    """查一次权限要扫全院的挂载；别的节点的挂载不该在这里查（生产上占总览七成时间）。"""
    base = {"projectId": PROJECT_ID, "bindingStatus": "已提交", "documentId": "DOC-X"}
    bindings = [{**base, "id": f"BIND-OV-{index}", "nodeId": index % 69 + 1} for index in range(690)]
    monkeypatch.setitem(repo.state, "bindings", bindings)
    checked: list[int] = []

    def visible(record: dict[str, Any], *_a: Any, **_k: Any) -> bool:
        if str(record.get("id") or "").startswith("BIND-OV-"):
            checked.append(int(record["nodeId"]))
        return record.get("id") != "BIND-OV-23"

    monkeypatch.setattr(routes, "record_visible_for_scope", visible)
    submitted = {item["id"] for item in bindings} - {"BIND-OV-92"}
    view = routes.build_inspection_audit_workspace(
        PROJECT_ID, NODE_ID, scope={NODE_ID}, include_content=True, role="inspection", submitted_binding_ids=submitted
    )
    mine = {item["id"] for item in bindings if item["nodeId"] == NODE_ID}
    assert set(checked) == {NODE_ID}
    assert len(checked) <= len(mine)
    assert {item["id"] for item in view["content"]["submission"]["bindings"]} == mine - {"BIND-OV-23", "BIND-OV-92"}
