"""监检下结论、退回补正时引用的证据和退回的资料，能不能用。

## 整份资料也可以引用（2026-12-23 审计第 3 批 P0-1）

施工方人工挂载的整份资料，监检确认后没有页码和框选位置。原来所有引用都要求能定位到页，
页面又会把已确认的证据全部自动勾上，于是「保存结论」「退回补正」被拒：生产 213 个可退回的
节点里 92 个必然失败。

口径（2026-12-23）：
- 审查意见和退回补正可以引用已确认的整份资料；
- 「满足要求」和正式报告仍然至少要有一条能定位到页码的证据，整份资料单独不够。

## 退回时对应哪一次提交（同批 P1-6）

原来要求本次退回的全部挂载都在**同一条**提交记录里。两种正常情况因此退不回去：
先提交到资料池、后来才挂到节点的资料（那条记录只有 documentIds，没有 bindingIds），
以及分两次提交到同一个节点的资料。现在逐份找它自己最近的一次提交。资料状态是「已提交」
但完全查不到记录的（早期导入的数据），照样可以退回，只是补正单上不带提交编号。
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from libs.material_targeting import evidence_link_is_locatable


def confirmed_whole_file_links(links: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """已确认、可作正式证据，但没有页码或框选位置的链接（多半是人工挂载的整份资料）。"""
    return [
        link
        for link in links
        if str(link.get("manualStatus") or "").lower() == "confirmed"
        and link.get("formalEvidenceEligible", True) is not False
        and link.get("documentVersionId")
        and link.get("id")
        and not evidence_link_is_locatable(link)
    ]


def _invalid_message(invalid: list[str], links: list[dict[str, Any]]) -> str:
    names = {str(link.get("id") or ""): str(link.get("fileName") or "") for link in links}
    files = list(dict.fromkeys(names[item] for item in invalid if names.get(item)))
    listed = "、".join(f"《{name}》" for name in files[:3])
    more = f"等 {len(files)} 份" if len(files) > 3 else ""
    subject = f"（{listed}{more}）" if listed else ""
    return f"有 {len(invalid)} 条引用不能用{subject}：还没确认，或不属于当前节点。请取消勾选，或先确认这条证据。"


def validate_evidence_selection(
    requested: list[str],
    *,
    scope: dict[str, Any],
    node_links: list[dict[str, Any]],
    require_non_empty: bool = False,
    allow_whole_file: bool = False,
) -> dict[str, Any]:
    """逐条核对引用。require_non_empty 要求的是「能定位到页码」的证据，整份资料不算数。"""
    allowed = set(scope["allowedEvidenceIds"])
    whole_file = {str(link["id"]) for link in confirmed_whole_file_links(node_links)} if allow_whole_file else set()
    invalid = [item for item in requested if item not in allowed and item not in whole_file]
    accepted = [item for item in requested if item in allowed or item in whole_file]
    locatable = [item for item in accepted if item in allowed]
    missing_required_selection = require_non_empty and not locatable
    if missing_required_selection:
        message = (
            "只引用了整份资料。还需要至少一条能定位到页码的已确认证据。"
            if accepted
            else "请选择当前节点已确认的证据。"
        )
    elif invalid:
        message = _invalid_message(invalid, node_links)
    else:
        message = "证据引用校验通过。"
    return {
        "schemaVersion": "node-evidence-selection-validation-v1",
        "passed": not invalid and not missing_required_selection,
        "acceptedEvidenceLinkIds": accepted,
        "locatableEvidenceLinkIds": locatable,
        "wholeFileEvidenceLinkIds": [item for item in accepted if item in whole_file and item not in allowed],
        "invalidEvidenceLinkIds": invalid,
        "requiresEvidenceSelection": missing_required_selection,
        "availableEvidenceLinkIds": scope["allowedEvidenceIds"],
        "confirmedNodeEvidenceCount": scope["confirmedCount"],
        "message": message,
    }


def returnable_submission(
    submissions: list[dict[str, Any]],
    project_id: str,
    bindings: list[dict[str, Any]],
    *,
    document_ids_of: Callable[[dict[str, Any]], set[str]],
) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
    """逐份资料找它最近一次有效提交；返回（其中最近的一条提交，已经撤回、不能退回的挂载）。"""
    ordered = sorted(
        (item for item in submissions if item.get("projectId") == project_id),
        key=lambda item: str(item.get("submittedAt") or ""),
        reverse=True,
    )
    found: list[dict[str, Any]] = []
    withdrawn: list[dict[str, Any]] = []
    for binding in bindings:
        binding_id = str(binding.get("id") or "")
        document_id = str(binding.get("documentId") or "")
        own = [item for item in ordered if binding_id in {str(value) for value in item.get("bindingIds") or []}]
        if own:
            # 挂载自己有提交记录时只认它自己的；都撤回了就是没有可退回的提交
            live = [item for item in own if binding_id not in {str(v) for v in item.get("withdrawnBindingIds") or []}]
            if live:
                found.append(live[0])
            else:
                withdrawn.append(binding)
            continue
        by_document = next((item for item in ordered if document_id and document_id in document_ids_of(item)), None)
        if by_document is not None:
            found.append(by_document)
    latest = max(found, key=lambda item: str(item.get("submittedAt") or ""), default=None)
    return latest, withdrawn
