"""2026-12-23 审计第 3 批 P0 / P1 的回归用例。

- 退回补正、保存结论可以引用整份资料；「满足要求」和报告仍要能定位到页码的证据
- 「保存并退回补正」要么都成、要么都不写
- 先提交到资料池、后关联节点的资料也能退回
- 新项目不带演示用的初始状态
- 建设方能拿到签发报告的正式文件；网关转发 exports
- 四处原来没有测试看着的保护
"""

from __future__ import annotations

import sys
from copy import deepcopy
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from apps.api.main import app
from libs import notifications
from libs.business_pack import build_project_tree, load_business_pack
from libs.db.repository import repo
from libs.material_targeting import review_points_for_project
from libs.report_exports import downloadable_report_export_id
from libs.review_orchestrator.deterministic_tools import check_certificate_validity
from libs.review_selection import returnable_submission, validate_evidence_selection

BACKEND_ROOT = Path(__file__).resolve().parents[1]
PROJECT = "P-2026-HDCP-001"
NODE = 24
INSPECTION = {"X-Role": "inspection", "X-User-Id": "USER-INSPECTION-001"}
OWNER = {"X-Role": "owner", "X-User-Id": "USER-OWNER-001"}
NODE_URL = f"/api/projects/{PROJECT}/inspection/nodes/{NODE}"
client = TestClient(app)


@pytest.fixture(autouse=True)
def _demo_state():
    repo.reset()
    repo.postgres_enabled = False
    repo.sync_postgres = None
    repo.postgres_dsn = None
    repo.sqlite_enabled = False
    repo.sqlite_path = None
    yield
    repo.reset()


def ok(response) -> dict:
    payload = response.json()
    assert payload["code"] == 0, payload
    return payload["data"]


def refused(response) -> dict:
    payload = response.json()
    assert payload["code"] != 0, payload
    return payload


def _link(link_id: str, **extra) -> dict:
    return {
        "id": link_id,
        "projectId": PROJECT,
        "nodeId": NODE,
        "documentId": "DOC-20260625-001",
        "documentVersionId": "DV-20260625-001-V2",
        "fileName": "焊工资格证.pdf",
        "manualStatus": "confirmed",
        "supportStatus": "supported",
        "confidence": 0.96,
        **extra,
    }


def located_links() -> list[str]:
    """节点每个必传要点各一条能定位到页码的已确认证据。"""
    points = [
        point
        for point in review_points_for_project(repo, repo.require_project(PROJECT), node_id=NODE)
        if point.get("requiredType") != "可选"
    ]
    rows = [
        _link(
            f"NEL-B3-{index}",
            reviewPointId=point["id"],
            materialTypeCode=point.get("materialTypeCode"),
            pageNo=1,
            bbox=[10, 20, 180, 42],
            fieldName="证书编号",
            quotedText="TEST-0001",
        )
        for index, point in enumerate(points)
    ]
    repo.state["node_evidence_links"].extend(rows)
    return [row["id"] for row in rows]


def whole_file_link(link_id: str = "NEL-B3-WHOLE", **extra) -> str:
    """人工挂载的整份资料：没有页码，也没有框选。"""
    repo.state["node_evidence_links"].append(
        _link(link_id, source="manual_binding", fileName="整份挂载.pdf", pageNo=None, bbox=None, **extra)
    )
    return link_id


def submitted_binding(binding_id: str, document_id: str, **submission) -> dict:
    binding = {
        "id": binding_id,
        "projectId": PROJECT,
        "nodeId": NODE,
        "documentId": document_id,
        "fileName": f"{document_id}.pdf",
        "bindingStatus": "已提交",
    }
    repo.state["bindings"].append(binding)
    repo.state["submissions"].append(
        {
            "submissionId": f"SUB-{binding_id}",
            "projectId": PROJECT,
            "bindingIds": [],
            "submittedAt": "2026-12-01 10:00:00",
            **submission,
        }
    )
    return binding


def written() -> dict[str, object]:
    return {
        "opinions": len(repo.state["review_opinions"]),
        "rectifications": len(repo.state["rectifications"]),
        "todos": len(repo.state["todos"]),
        "messages": len(repo.state["messages"]),
        "status": repo.node(PROJECT, NODE)["status"],
    }


# ---- P0-1：引用整份资料 ----


def test_opinion_can_cite_a_whole_file() -> None:
    whole = whole_file_link()
    saved = ok(
        client.post(
            f"{NODE_URL}/review-opinions",
            headers=INSPECTION,
            json={"result": "需补正", "opinion": "证书过期，请更换。", "evidenceLinkIds": [whole]},
        )
    )
    assert saved["opinion"]["evidenceLinkIds"] == [whole]
    assert saved["opinion"]["evidenceValidation"]["wholeFileEvidenceLinkIds"] == [whole]
    assert saved["nextStatus"] == "需补正"


def test_satisfied_needs_a_located_citation_not_only_a_whole_file() -> None:
    located = located_links()
    whole = whole_file_link()
    body = {"result": "满足要求", "opinion": "资料齐全。"}

    only_whole = refused(
        client.post(f"{NODE_URL}/review-opinions", headers=INSPECTION, json={**body, "evidenceLinkIds": [whole]})
    )
    assert "页码" in only_whole["message"]

    # 页面默认把已确认的证据全部勾上：两种混在一起必须能存
    mixed = ok(
        client.post(
            f"{NODE_URL}/review-opinions", headers=INSPECTION, json={**body, "evidenceLinkIds": [*located, whole]}
        )
    )
    assert mixed["opinion"]["evidenceLinkIds"] == [*located, whole]


def test_report_quotes_only_located_evidence() -> None:
    located = located_links()
    whole = whole_file_link()
    ok(
        client.post(
            f"{NODE_URL}/review-opinions",
            headers=INSPECTION,
            json={"result": "满足要求", "opinion": "资料齐全。", "evidenceLinkIds": [whole, *located]},
        )
    )
    report = ok(client.post(f"{NODE_URL}/report-review", headers=INSPECTION, json={}))["report"]
    assert report["evidenceScope"]["evidenceLinkIds"] == located
    assert report["evidenceValidation"]["passed"] is True
    assert report["evidenceValidation"]["sourceValidation"]["wholeFileEvidenceLinkIds"] == [whole]


def test_unconfirmed_citation_is_refused_and_names_the_file() -> None:
    repo.state["node_evidence_links"].append(_link("NEL-B3-PENDING", manualStatus="pending", fileName="没确认的.pdf"))
    payload = refused(
        client.post(
            f"{NODE_URL}/review-opinions",
            headers=INSPECTION,
            json={"result": "需补正", "opinion": "请补正。", "evidenceLinkIds": ["NEL-B3-PENDING"]},
        )
    )
    assert "《没确认的.pdf》" in payload["message"]


def test_whole_file_is_not_citable_unless_asked() -> None:
    scope = {"allowedEvidenceIds": [], "confirmedCount": 0}
    links = [_link("NEL-X", pageNo=None, bbox=None)]
    strict = validate_evidence_selection(["NEL-X"], scope=scope, node_links=links)
    assert strict["passed"] is False
    assert validate_evidence_selection(["NEL-X"], scope=scope, node_links=links, allow_whole_file=True)["passed"]
    # 明确标了不能作正式证据的，整份引用也不行
    blocked = [_link("NEL-X", pageNo=None, bbox=None, formalEvidenceEligible=False)]
    assert not validate_evidence_selection(["NEL-X"], scope=scope, node_links=blocked, allow_whole_file=True)["passed"]


# ---- P0-1：保存并退回一次完成 ----


def test_save_and_return_writes_opinion_and_correction_together() -> None:
    whole = whole_file_link()
    submitted_binding("BIND-B3-1", "DOC-B3-1", bindingIds=["BIND-B3-1"])
    before = written()
    result = ok(
        client.post(
            f"{NODE_URL}/actions/return-correction",
            headers=INSPECTION,
            json={
                "mode": "return_correction",
                "opinion": "证书过期，请更换。",
                "reason": "证书过期，请更换。",
                "bindingIds": ["BIND-B3-1"],
                "evidenceLinkIds": [whole],
            },
        )
    )
    after = written()
    assert after["opinions"] == before["opinions"] + 1
    assert after["rectifications"] == before["rectifications"] + 1
    assert result["opinion"]["evidenceLinkIds"] == [whole]
    # 与「保存结论」存的是同一种记录，后面生成报告、看留痕时字段不缺
    assert {"readinessSnapshot", "evidenceValidation", "businessRuleVersion", "overriddenFromAi"} <= set(
        result["opinion"]
    )
    assert repo.node(PROJECT, NODE)["status"] == "需补正"


@pytest.mark.parametrize(
    "broken",
    [
        {"evidenceLinkIds": ["NEL-NOT-THERE"]},
        {"bindingIds": ["BIND-NOT-THERE"]},
        {"bindingIds": []},
        {"reason": ""},
    ],
)
def test_refused_save_and_return_writes_nothing(broken: dict) -> None:
    submitted_binding("BIND-B3-1", "DOC-B3-1", bindingIds=["BIND-B3-1"])
    before = written()
    refused(
        client.post(
            f"{NODE_URL}/actions/return-correction",
            headers=INSPECTION,
            json={
                "mode": "return_correction",
                "opinion": "证书过期。",
                "reason": "证书过期。",
                "bindingIds": ["BIND-B3-1"],
                "evidenceLinkIds": [],
                **broken,
            },
        )
    )
    assert written() == before


# ---- P1-6：先提交、后关联 ----


def test_file_submitted_to_the_pool_before_linking_can_be_returned() -> None:
    submitted_binding("BIND-B3-POOL", "DOC-B3-POOL", documentIds=["DOC-B3-POOL"], submissionType="project")
    result = ok(
        client.post(
            f"{NODE_URL}/actions/return-correction",
            headers=INSPECTION,
            json={"reason": "请更换。", "bindingIds": ["BIND-B3-POOL"], "evidenceLinkIds": []},
        )
    )
    rectification = repo.find_one("rectifications", result["rectification"]["id"])
    assert rectification["submissionId"] == "SUB-BIND-B3-POOL"
    assert repo.find_one("bindings", "BIND-B3-POOL")["bindingStatus"] == "需补正"


def test_files_from_two_submissions_can_be_returned_together() -> None:
    submitted_binding("BIND-B3-1", "DOC-B3-1", bindingIds=["BIND-B3-1"], submittedAt="2026-12-01 10:00:00")
    submitted_binding("BIND-B3-2", "DOC-B3-2", bindingIds=["BIND-B3-2"], submittedAt="2026-12-05 10:00:00")
    result = ok(
        client.post(
            f"{NODE_URL}/actions/return-correction",
            headers=INSPECTION,
            json={"reason": "请更换。", "bindingIds": ["BIND-B3-1", "BIND-B3-2"], "evidenceLinkIds": []},
        )
    )
    assert repo.find_one("rectifications", result["rectification"]["id"])["submissionId"] == "SUB-BIND-B3-2"


def test_withdrawn_submission_is_still_not_returnable() -> None:
    submitted_binding("BIND-B3-1", "DOC-B3-1", bindingIds=["BIND-B3-1"], withdrawnBindingIds=["BIND-B3-1"])
    payload = refused(
        client.post(
            f"{NODE_URL}/actions/return-correction",
            headers=INSPECTION,
            json={"reason": "请更换。", "bindingIds": ["BIND-B3-1"], "evidenceLinkIds": []},
        )
    )
    assert "撤回" in payload["message"]


def test_returnable_submission_ignores_other_projects_and_allows_unrecorded() -> None:
    binding = {"id": "B-1", "documentId": "D-1"}
    other = [{"submissionId": "S-OTHER", "projectId": "P-OTHER", "bindingIds": ["B-1"], "submittedAt": "2026-01-01"}]
    assert returnable_submission(other, "P-1", [binding], document_ids_of=lambda _item: {"D-1"}) == (None, [])


# ---- P0-2：签发的报告能下载 ----


def _signed_report(**extra) -> dict:
    return {"id": "RPT-B3", "projectId": PROJECT, "status": "已签发", "revision": 4, **extra}


def test_only_the_current_signed_version_is_offered_for_download() -> None:
    def export(export_id: str, revision: int, **extra) -> dict:
        return {"id": export_id, "reportId": "RPT-B3", "reportRevision": revision, "status": "可下载",
                "downloadUrl": "minio://exports/x.pdf", "finishedAt": f"2026-12-0{revision}", **extra}

    state = {"export_tasks": [export("OLD", 3), export("NOW", 4)], "archive_items": []}
    assert downloadable_report_export_id(state, _signed_report()) == "NOW"
    assert downloadable_report_export_id(state, _signed_report(status="复核完成")) is None
    assert downloadable_report_export_id({"export_tasks": [export("OLD", 3)]}, _signed_report()) is None
    archived = {"export_tasks": [export("NOW", 4)], "archive_items": [{"reportId": "RPT-B3", "exportId": "NOW"}]}
    assert downloadable_report_export_id(archived, _signed_report(status="已归档", revision=5)) == "NOW"


def test_owner_downloads_the_signed_report_and_the_archived_file(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("AICHECK_LOCAL_EXPORT_ROOT", str(tmp_path))
    located = located_links()
    ok(
        client.post(
            f"{NODE_URL}/review-opinions",
            headers=INSPECTION,
            json={"result": "满足要求", "opinion": "资料齐全。", "evidenceLinkIds": located},
        )
    )
    report_id = ok(client.post(f"{NODE_URL}/report-review", headers=INSPECTION, json={}))["report"]["id"]
    url = f"/api/projects/{PROJECT}/reports/{report_id}"

    def etag() -> dict[str, str]:
        return {**INSPECTION, "If-Match": ok(client.get(url, headers=INSPECTION))["report"]["etag"]}

    for status in ("复核完成", "已签发"):
        ok(client.patch(url, headers=etag(), json={"status": status, "remark": "测试"}))
    assert ok(client.get(url, headers=OWNER))["downloadExportId"] is None, "还没导出就没有文件可下"
    export_id = ok(client.post(f"{url}/export", headers=INSPECTION, json={"format": "pdf"}))["exportId"]

    assert ok(client.get(url, headers=OWNER))["downloadExportId"] == export_id
    signed = ok(client.get(f"/api/downloads/{export_id}/signed-url", headers=OWNER))
    assert signed["fileName"].endswith(".pdf")
    assert client.get(signed["url"], headers=OWNER).content.startswith(b"%PDF")

    ok(client.post(f"{url}/archive", headers=etag(), json={"archiveNote": "测试"}))
    item = next(row for row in repo.state["archive_items"] if row.get("reportId") == report_id)
    signed = ok(client.get(f"/api/downloads/{item['id']}/signed-url", headers=OWNER))
    assert client.get(signed["url"], headers=OWNER).content.startswith(b"%PDF")


def test_gateway_forwards_signed_export_addresses() -> None:
    conf = (BACKEND_ROOT / "deploy" / "nginx-default.conf").read_text(encoding="utf-8")
    assert "location ~ ^/(documents|exports)/ {" in conf


# ---- P1-4：新项目的初始状态 ----


@pytest.mark.parametrize("pack_id", ["engineering_inspection_v1", "device_inspection_v1", "compliance_audit_v1"])
def test_new_project_starts_with_every_node_untouched(pack_id: str) -> None:
    nodes = build_project_tree("P-NEW", load_business_pack(pack_id))
    assert {node["status"] for node in nodes} == {"待提交"}
    assert {node["fileCount"] for node in nodes} == {0}
    assert {node["requiredProgress"]["done"] for node in nodes} == {0}


def test_status_reset_touches_only_nodes_nobody_worked_on() -> None:
    sys.path.insert(0, str(BACKEND_ROOT))
    from scripts.reset_untouched_node_statuses import skip_reason, untouched_demo_status_nodes

    assert skip_reason({"name": "某某管道工程", "status": "草稿/立项中"}) is None
    assert skip_reason({"name": "写操作审计-勿动-1", "status": "草稿/立项中"}) == "夜间探针的项目"
    assert skip_reason({"name": "某某管道工程", "status": "已归档"}) == "已归档"
    assert skip_reason(None) == "没有项目记录"

    pack = load_business_pack("engineering_inspection_v1")
    nodes = [
        node for project in ("P-A", "P-B") for node in build_project_tree(project, pack, demo=True)
    ]
    state = {"tree_nodes": nodes}
    assert sorted((row["projectId"], row["nodeId"]) for row in untouched_demo_status_nodes(state)) == [
        ("P-A", 16), ("P-A", 24), ("P-A", 40), ("P-B", 16), ("P-B", 24), ("P-B", 40),
    ]
    by_key = {(node["projectId"], node["nodeId"]): node for node in nodes}
    by_key[("P-A", 16)]["revision"] = 2  # 状态真的变过
    state["bindings"] = [{"projectId": "P-A", "nodeId": 24}]
    state["submissions"] = [{"projectId": "P-A", "nodeIds": [40]}]
    assert {row["projectId"] for row in untouched_demo_status_nodes(state)} == {"P-B"}
    assert len(untouched_demo_status_nodes(state, "P-A")) == 0


# ---- P1-7：四处保护 ----


def _drop_one_required(evidence_ids: list[str]) -> list[str]:
    assert len(evidence_ids) > 1
    dropped = evidence_ids[-1]
    repo.state["node_evidence_links"][:] = [
        row for row in repo.state["node_evidence_links"] if row.get("id") != dropped
    ]
    return evidence_ids[:-1]


def test_satisfied_is_refused_while_required_material_is_missing() -> None:
    evidence = _drop_one_required(located_links())
    before = written()
    payload = refused(
        client.post(
            f"{NODE_URL}/review-opinions",
            headers=INSPECTION,
            json={"result": "满足要求", "opinion": "资料齐全。", "evidenceLinkIds": evidence},
        )
    )
    assert payload["data"]["evidenceValidation"]["passed"] is True, "拦下来的必须是缺资料，不是证据引用"
    assert payload["data"]["evidenceReadiness"]["readyForAiFormal"] is False
    assert written() == before


def test_accepting_a_finding_as_satisfied_is_refused_while_material_is_missing() -> None:
    evidence = _drop_one_required(located_links())
    finding = ok(
        client.post(
            "/api/review/findings",
            headers=INSPECTION,
            json={"projectId": PROJECT, "nodeId": NODE, "source": "human", "title": "核对结果",
                  "description": "已核对。", "evidenceLinkIds": evidence},
        )
    )["finding"]
    payload = refused(
        client.post(
            f"/api/review/findings/{finding['id']}/accept",
            headers=INSPECTION,
            json={"result": "满足要求", "opinion": "资料齐全。", "evidenceLinkIds": evidence},
        )
    )
    assert payload["data"]["evidenceValidation"]["passed"] is True
    assert payload["data"]["evidenceReadiness"]["readyForAiFormal"] is False
    assert repo.find_one("review_findings", finding["id"])["status"] != "accepted"


def test_report_with_broken_evidence_cannot_be_archived(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("AICHECK_LOCAL_EXPORT_ROOT", str(tmp_path))
    evidence = located_links()
    report = {
        "id": "RPT-B3",
        "projectId": PROJECT,
        "title": "测试报告",
        "reportNo": "B3-001",
        "versionNo": "V1",
        "status": "已签发",
        "scope": "currentNode",
        "nodeIds": [NODE],
        "revision": 1,
        "generatedAt": "2026-12-01 10:00:00",
        "generatedByName": "测试监检",
        "evidenceScope": {"evidenceLinkIds": evidence, "evidenceLinks": [{"id": item} for item in evidence]},
        "sections": [{"key": "s1", "title": "结论", "content": "符合。", "evidenceLinkIds": evidence[:1]}],
    }
    repo.state["reports"].insert(0, deepcopy(report))
    url = f"/api/projects/{PROJECT}/reports/RPT-B3"
    ok(client.post(f"{url}/export", headers=INSPECTION, json={"format": "pdf"}))
    # 导出之后正文引用了范围外的证据
    repo.find_one("reports", "RPT-B3")["sections"][0]["evidenceLinkIds"] = ["EV-NOT-IN-SCOPE"]
    detail = ok(client.get(url, headers=INSPECTION))
    assert detail["evidenceValidation"]["passed"] is False
    refused(
        client.post(
            f"{url}/archive",
            headers={**INSPECTION, "If-Match": detail["report"]["etag"]},
            json={"archiveNote": "测试"},
        )
    )
    assert repo.find_one("reports", "RPT-B3")["status"] == "已签发"
    assert not [row for row in repo.state["archive_items"] if row.get("reportId") == "RPT-B3"]


@pytest.mark.parametrize(
    ("valid_until", "expected"), [("2026-06-30", "passed"), ("2026-06-29", "failed"), ("2026-07-01", "passed")]
)
def test_certificate_expiring_on_the_last_day_still_covers_it(valid_until: str, expected: str) -> None:
    result = check_certificate_validity(
        {
            "certificates": [{"certificateNo": "TEST-1", "validFrom": "2022-07-01", "validUntil": valid_until}],
            "periodStart": "2026-01-01",
            "periodEnd": "2026-06-30",
        }
    )
    assert result["result"] == expected


# ---- P2：结论下了，补正事项跟着关 ----


def _return_node_24() -> str:
    submitted_binding("BIND-B3-1", "DOC-B3-1", bindingIds=["BIND-B3-1"])
    result = ok(
        client.post(
            f"{NODE_URL}/actions/return-correction",
            headers=INSPECTION,
            json={
                "mode": "return_correction",
                "opinion": "证书过期，请更换。",
                "reason": "证书过期，请更换。",
                "bindingIds": ["BIND-B3-1"],
            },
        )
    )
    return result["rectification"]["id"]


def _open_correction_todos() -> list[dict]:
    return [
        item
        for item in repo.state["todos"]
        if item.get("projectId") == PROJECT
        and item.get("kind") == "rectification"
        and item.get("nodeId") == NODE
        and item.get("status") == notifications.PENDING
    ]


def _still_says_open() -> bool:
    return "RECTIFICATION_OPEN" in client.get(f"{NODE_URL}/audit-workspace", headers=INSPECTION).text


def test_satisfied_closes_the_corrections_of_that_node() -> None:
    evidence = located_links()
    rectification_id = _return_node_24()
    other = {**deepcopy(repo.find_one("rectifications", rectification_id)), "id": "REC-OTHER-NODE", "nodeId": 25}
    repo.state["rectifications"].append(other)
    assert _still_says_open() and _open_correction_todos()

    ok(
        client.post(
            f"{NODE_URL}/review-opinions",
            headers=INSPECTION,
            json={"result": "满足要求", "opinion": "资料齐全。", "evidenceLinkIds": evidence},
        )
    )
    closed = repo.find_one("rectifications", rectification_id)
    assert closed["status"] == "已关闭" and closed["closedAt"]
    assert not _still_says_open()
    assert not _open_correction_todos(), "单子关了，施工方不该还挂着这条待办"
    assert repo.find_one("rectifications", "REC-OTHER-NODE")["status"] == "待反馈", "别的节点不受影响"


@pytest.mark.parametrize("result", ["需补正", "证据不足"])
def test_unsettled_conclusions_leave_the_correction_open(result: str) -> None:
    rectification_id = _return_node_24()
    ok(
        client.post(
            f"{NODE_URL}/review-opinions",
            headers=INSPECTION,
            json={"result": result, "opinion": "还差资料。", "evidenceLinkIds": []},
        )
    )
    assert repo.find_one("rectifications", rectification_id)["status"] == "待反馈"
    assert _open_correction_todos()
