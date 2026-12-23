"""节点 3 的 ndtAgencies：核准证 × 检测方案编制单位 × 设计要求的检测方法。

2026-12-23 审计：判定工具读 ndtAgencies.agencies[]，全系统却没有一处写它（证书事实写的是 ndtAgency），
节点 3 给一张完美的核准证也只会是证据不足；测试手工塞了 ndtAgencies，所以一直是绿的。
只用本节点审查范围内的资料：没交检测方案就没有编制单位，设计没写检测比例就没有要求的方法——留空，由工具报证据不足。
"""
from __future__ import annotations

import re
from typing import Any

from libs.review_input_data import latest_usable_selected_parses
from libs.review_orchestrator.approval_certificate import _ORG_TEXT, approval_scope_codes
from libs.review_orchestrator.certificate_facts import (
    _confidence_unavailable,
    _documents_by_version,
    _evidence,
    _registry_corroboration,
    _registry_name_key,
)
from libs.review_orchestrator.design_facts import classify_design_document
from libs.review_orchestrator.design_ndt_requirements import design_ndt_requirements

_PLAN_TITLE_RE = re.compile(r"(?:无损检测|射线检测|探伤|检测)[^\n，。]{0,12}(?:施工)?方案")
_COVER_ORG_RE = re.compile(rf"^\W*({_ORG_TEXT})\W*$")
_LABELED_ORG_RE = re.compile(rf"(?:^|[\s➢•])(?:无损)?(?:检测|编制)(?:单位|机构)\s*[:：]\s*({_ORG_TEXT})", re.MULTILINE)
# 设计写的方法代号 → TSG Z7002 核准项目的写法
_METHOD_ALIASES = {"PAUT": "PA"}
_DESIGN_TYPES = frozenset({"design_document", "construction_drawing", "design_description"})


def _lines(parse_result: dict[str, Any]) -> list[tuple[Any, str]]:
    output = []
    for fragment in parse_result.get("fragments") or []:
        if isinstance(fragment, dict):
            output.extend((fragment.get("pageNo"), line) for line in str(fragment.get("text") or "").splitlines() if line.strip())
    return output


def plan_organizations(parse_result: dict[str, Any], file_name: str) -> list[dict[str, Any]]:
    """检测方案的编制单位：封面上单独成行的单位名，加上写明「检测单位：」的那一处。不是检测方案就为空。"""
    lines = _lines(parse_result)
    cover: list[tuple[Any, str]] = []
    for page, line in lines[:40]:
        if (page or 1) != 1 or re.sub(r"\W", "", line) == "目录":
            break
        cover.append((page, line))
    if not _PLAN_TITLE_RE.search(file_name) and not any(_PLAN_TITLE_RE.search(line) for _, line in cover):
        return []
    hits = [(page, match.group(1), line.strip()) for page, line in cover if (match := _COVER_ORG_RE.match(line))]
    hits += [(page, match.group(1), line.strip()) for page, line in lines if (match := _LABELED_ORG_RE.search(line))]
    unique: dict[str, dict[str, Any]] = {}
    for page, name, quoted in hits:
        unique.setdefault(_registry_name_key(name), {"value": name, "pageNo": page or 1, "quotedText": quoted})
    return list(unique.values())


def design_methods(parse_result: dict[str, Any]) -> dict[str, list[dict[str, Any]]]:
    """设计写明检测比例的方法 → 出处。只被提到、没有比例的不算要求。"""
    sources = [(item.get("pageNo"), str(item.get("text") or "")) for item in parse_result.get("fragments") or [] if isinstance(item, dict)]
    for table in parse_result.get("tables") or []:
        if isinstance(table, dict):
            sources += [(table.get("pageNo"), " ".join(str(value) for value in row.values() if value not in (None, "")))
                        for row in table.get("normalizedRows") or [] if isinstance(row, dict)]
    output: dict[str, list[dict[str, Any]]] = {}
    for page, text in sources:
        for row in design_ndt_requirements(text)["methodRequirements"]:
            if row.get("coveragePercent"):
                method = _METHOD_ALIASES.get(row["method"], row["method"])
                output.setdefault(method, []).append({"pageNo": page, "quotedText": _around(row["quotedText"], row["method"])})
    return output


def _around(text: str, method: str) -> str:
    position = max(text.upper().find(method), 0)
    return text[max(0, position - 60): position + 60].strip()


def build_ndt_agency_facts(state: dict[str, Any], review_run: dict[str, Any], certificate_facts: dict[str, Any]) -> dict[str, Any]:
    """{"ndtAgencies": {"agencies": [...]}, "judgment": {...}}；没有核准证时为空。"""
    container = certificate_facts.get("certificateFacts") or {}
    certificates = [item for item in [*(container.get("certificates") or []), *(container.get("otherAgencyCertificates") or [])]
                    if isinstance(item, dict)]
    if not certificates:
        return {}
    period = container.get("period") or {}
    requested = {str(item) for item in review_run.get("inputDocumentVersionIds") or [] if item}
    documents = _documents_by_version(state, str(review_run.get("projectId") or ""))
    registry_names = {_registry_name_key((item.get("platformVerification") or {}).get("registryOrganizationName"))
                      for item in certificates if (item.get("platformVerification") or {}).get("outcome") == "verified_match"} - {""}
    certificate_versions = {str(item.get("documentVersionId") or "") for item in certificates}
    organizations: dict[str, dict[str, Any]] = {}
    methods: dict[str, list[dict[str, Any]]] = {}
    claimed: list[dict[str, Any]] = []
    refs: list[dict[str, Any]] = []

    def claim(fact_id: str, label: str, value: Any, evidence: list[dict[str, Any]], extra: dict[str, Any]) -> None:
        refs.extend(evidence)
        scores = [item["confidence"] for item in evidence if item.get("confidence") is not None]
        claimed.append({"factId": fact_id, "label": label, "value": value, "documentVersionId": evidence[0]["documentVersionId"],
                        "evidenceRefIds": [item["evidenceRefId"] for item in evidence], "confidence": min(scores) if scores else None,
                        "confidenceUnavailable": all(item.get("confidenceUnavailable") for item in evidence), "conflicted": False,
                        "fields": [], **extra})

    for parse_result in latest_usable_selected_parses(state, review_run, requested):
        version_id = str(parse_result.get("documentVersionId") or "")
        document = documents.get(version_id)
        if not document or version_id in certificate_versions:
            continue
        file_name = str(document.get("fileName") or "")
        unavailable = _confidence_unavailable(parse_result)

        def located(item: dict[str, Any], *, _parse=parse_result, _version=version_id, _file=file_name, _unscored=unavailable) -> dict[str, Any]:
            scores = [fragment.get("confidence") for fragment in _parse.get("fragments") or [] if isinstance(fragment, dict)
                      and fragment.get("pageNo") == item["pageNo"] and item["quotedText"][:20] in str(fragment.get("text") or "")]
            return _evidence(_version, _file, item["pageNo"], None, item["quotedText"], confidence=scores[0] if scores else 0.0,
                             confidence_unavailable=_unscored)

        found = plan_organizations(parse_result, file_name)
        if found:
            for item in found:
                organizations.setdefault(_registry_name_key(item["value"]), {"value": item["value"], "evidence": located(item)})
            continue
        first_page = "\n".join(line for page, line in _lines(parse_result)[:80] if (page or 1) == 1)
        if (str(document.get("materialTypeCode") or "") in _DESIGN_TYPES
                or classify_design_document(file_name, first_page) != "design_document_other"):
            for method, hits in design_methods(parse_result).items():
                methods.setdefault(method, []).extend(located(item) for item in hits)
    plan = list(organizations.values())
    # 方案里写了两个不同的单位名时不替人挑：留空交人工
    plan_name = plan[0]["value"] if len(plan) == 1 else None
    if plan_name:
        claim("ndt-plan-organization", "检测方案编制单位", plan_name, [plan[0]["evidence"]], _registry_corroboration(plan_name, registry_names))
    for method, evidence in sorted(methods.items()):
        places = {(item["documentVersionId"], item["pageNo"]) for item in evidence}
        extra = {"corroboration": {"basis": "consistent_locations", "locationCount": len(places)}} if len(places) >= 2 else {}
        claim(f"design-ndt-method-{method}", "设计要求的检测方法", method, evidence[:3], extra)
    # 交了几家的核准证、方案只由其中一家编制时，只核那一家
    matching = [item for item in certificates if plan_name and _registry_name_key(item.get("holder")) == _registry_name_key(plan_name)]
    matching = matching or container.get("certificates") or []
    agencies = [{
        "agencyId": str(item.get("certificateNo") or item.get("holder") or f"NDT-AGENCY-{index}"),
        "licenseOrganizationName": item.get("holder"),
        "planOrganizationName": plan_name,
        "planOrganizationCandidates": [entry["value"] for entry in plan],
        "approvalItemCodes": list(dict.fromkeys(code for scope in item.get("scopes") or [] for code in approval_scope_codes(scope))),
        "requiredMethods": sorted(methods),
        "validFrom": item.get("validFrom"),
        "validUntil": item.get("validUntil"),
        "periodStart": period.get("periodStart"),
        "plannedPeriodEnd": period.get("periodEnd"),
    } for index, item in enumerate(matching, 1)]
    return {"ndtAgencies": {"agencies": agencies}, "judgment": {"claimedFacts": claimed, "evidenceRefs": refs}}
