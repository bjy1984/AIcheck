"""节点 3 从资料到结论整条走一遍：不手塞 ndtAgencies（2026-12-23 审计：手塞的测试一直绿，生产永远证据不足）。"""
from __future__ import annotations

import copy
import re
from pathlib import Path

import pytest

from apps.ocr_service.service import extract_qualification_certificate_fields
from libs.business_pack import load_business_pack
from libs.review_orchestrator.approval_certificate import approval_certificate_values
from libs.review_orchestrator.certificate_facts import merge_certificate_facts
from libs.review_orchestrator.deterministic_tools import (
    check_pressure_gauge_requirements,
)
from libs.review_orchestrator.ndt_agency_facts import plan_organizations
from libs.review_orchestrator.runtime_tools import (
    dispatch_runtime_tool,
    runtime_tool_catalog,
)
from libs.review_tools.executor import (
    _SUPPORT_TOOLS,
    compile_node_tool_plan,
    execute_node_tool_plan,
)

ORG, OTHER = "甲乙工程检验检测有限公司", "丙丁检测科技股份有限公司"


def _parse(version: str, pages: dict[int, list[str]], **extra) -> dict:
    return {"id": f"P-{version}", "documentVersionId": version, "status": "success", "tables": [], "fields": [], **extra,
            "fragments": [{"pageNo": page, "text": text, "confidence": 0.98} for page, lines in pages.items() for text in lines]}


def _qualification(version: str = "V-CERT", org: str = ORG, number: str = "TS7399999-2030", scope: str = "1、CG-常规检测；", until: str = "2030年12月10日") -> dict:
    """资质合订本：营业执照、核准证、级别评定证书；字段是旧规则抽错的样子。"""
    return _parse(version, {
        1: ["营业执照", f"名称 {org}", "国家市场监督管理总局"],
        2: ["特种设备检验检测机构核准证", "(无损检测机构)", f"编号：{number}", f"机构名称：{org}",
            "经审查，获准从事下列项目的特种设备检测工作：", scope, "3、AE-声发射检测。", "审批机关：国家市场监督管理总局",
            f"有效期至：{until}", "发证机关：", "发证日期：2022年08月19日"],
        3: ["特种设备无损检测机构级别评定证书", "依据《特种设备无损检测机构级别评定准则》评定，你单位被评定为 A 级机构。",
            "有效期：自2023年12月10日至2026年12月09日"],
        4: ["核准项目代码 核准项目", "CG 常规检测", "MFL 漏磁内检测", "TC 电梯检测"],
    }, documentType="qualification_certificate", fields=[
        {"fieldCode": "organization_name", "fieldName": "单位名称", "fieldValue": "被评定为 A 级机构。", "pageNo": 3, "confidence": 0.98},
        {"fieldCode": "issuer", "fieldName": "发证机关", "fieldValue": "发证日期：2022年08月19日", "pageNo": 2, "confidence": 0.98}])


DESIGN = _parse("V-DESIGN", {1: ["安装设计说明"], 32: ["PL-01 Φ89x3.0 GC2 水 0.413 RT10% III级 √"]})
PLAN = _parse("V-PLAN", {1: ["无损检测施工方案", "编制：某某", ORG, "第1页共28页"], 5: ["按照戊己科技有限公司的《射线检测操作规程》执行。"]})
FILES = {"V-DESIGN": ("施工图.pdf", "design_document"), "V-PLAN": ("射线检测施工方案.pdf", "ndt_report")}


def _review(parses: list[dict], expected: str = ORG) -> tuple[dict, dict[str, str]]:
    names = {parse["documentVersionId"]: FILES.get(parse["documentVersionId"], ("公司资质.pdf", "ndt_org_certificate")) for parse in parses}
    state = {"projects": [{"id": "P", "ndtOrgName": expected, "constructionStart": "2026-03-25", "plannedConstructionEnd": "2026-06-30"}],
             "documents": [{"id": f"D-{v}", "projectId": "P", "fileName": name, "materialTypeCode": code, "currentVersionId": v} for v, (name, code) in names.items()],
             "versions": [{"id": v, "documentId": f"D-{v}"} for v in names], "ocr_parse_results": copy.deepcopy(parses)}
    run = {"id": "R", "projectId": "P", "nodeId": 3, "inputDocumentVersionIds": list(names), "replay": True}
    facts = merge_certificate_facts(state, run, {})
    plan = compile_node_tool_plan(load_business_pack("engineering_inspection_v1"), "R03", available_tools={item["name"] for item in runtime_tool_catalog()})
    judgment = facts["judgment"]
    outcome = execute_node_tool_plan(plan, facts=facts, evidence_facts=judgment["claimedFacts"], evidence_refs=judgment["evidenceRefs"],
                                     tool_runner=lambda name, arguments: dispatch_runtime_tool({}, name, arguments))
    return facts, {item["atomicCheckId"][-2:]: item["result"] for item in outcome["atomicResults"]}


def test_a_complete_submission_reaches_passed_on_every_item():
    facts, results = _review([_qualification(), DESIGN, PLAN])
    certificate = facts["certificateFacts"]["certificates"][0]
    assert (certificate["holder"], certificate["issuer"], certificate["scopes"]) == (ORG, "国家市场监督管理总局", ["CG", "AE"])
    assert {item["pageNo"] for item in certificate["evidence"]} == {2}, "证据只能指核准证那一页"
    assert results == {"01": "passed", "02": "passed", "03": "passed", "04": "passed"}


@pytest.mark.parametrize(("parses", "item", "expected"), [
    ([_qualification(), DESIGN], "01", "evidence_insufficient"),
    ([_qualification(), PLAN], "02", "evidence_insufficient"),
    ([_qualification(org=OTHER), DESIGN, PLAN], "01", "failed"),
    ([_qualification(scope="1、TOFD-衍射时差法超声检测；"), DESIGN, PLAN], "02", "failed"),
    ([_qualification(until="2026年05月01日"), DESIGN, PLAN], "03", "failed"),
])
def test_missing_documents_are_insufficient_and_real_violations_fail(parses, item, expected):
    holder = OTHER if parses[0]["fragments"][1]["text"].endswith(OTHER) else ORG
    assert _review(parses, holder)[1][item] == expected


def test_an_extra_agency_certificate_does_not_fail_the_right_one():
    facts, results = _review([_qualification(), _qualification("V-OTHER", OTHER, "TS7388888-2030"), DESIGN, PLAN])
    assert set(results.values()) == {"passed"}
    assert [item["holder"] for item in facts["certificateFacts"]["otherAgencyCertificates"]] == [OTHER]


def test_a_plan_naming_two_organizations_is_left_to_a_person():
    plan = _parse("V-PLAN", {1: ["检测施工方案", OTHER], 3: ["检测单位：丙丁检测科技有限公司"]})
    assert len(plan_organizations(plan, "检测方案.pdf")) == 2
    assert _review([_qualification(org=OTHER), DESIGN, plan], OTHER)[1]["01"] == "evidence_insufficient"


def test_single_markdown_fragment_ignores_markup_and_other_certificates():
    body = "\n\n".join(item["text"] for item in _qualification()["fragments"] if item["pageNo"] in (1, 2, 3))
    body = body.replace("(无损检测机构)", "![](images/abc.jpg)\n<table><tr><td>核准</td></tr></table>").replace("3、AE", "![](images/x.jpg)\n3、AE")
    values = approval_certificate_values({"fragments": [{"pageNo": 1, "text": body}]})
    assert values["scopes"]["value"] == ["CG", "AE"] and values["holder"]["value"] == ORG


def test_ocr_fields_come_from_labels_not_from_sentences_or_the_next_line():
    result = {**_qualification(), "fields": []}
    extract_qualification_certificate_fields(result)
    fields = {item["fieldCode"]: item.get("fieldValue") or item.get("value") for item in result["fields"]}
    assert fields["organization_name"] == ORG and fields["issuer"] == "国家市场监督管理总局"
    assert fields["license_scope"] == "CG-常规检测；AE-声发射检测"
    # 发证机关只有印章、读不到字：留空，不拿下一行的日期凑
    blank = _parse("V", {1: ["特种设备生产许可证", "许可证编号：TS3899999-2030", "单位名称：某某安装有限公司", "有效期至：2030年1月1日", "发证机关：", "发证日期：2026年1月2日"]})
    extract_qualification_certificate_fields(blank)
    assert "issuer" not in {item["fieldCode"] for item in blank["fields"]}


def test_unread_gauge_columns_are_not_a_violation():
    base = {"maxTestPressure": 1.0, "testDate": "2026-04-02", "medium": "洁净水", "mediumTemperature": 20, "ambientTemperature": 20}
    gauge = {"validUntil": "2026-12-31", "accuracyClass": 1.6, "rangeMax": 1.6, "dialDiameter": 100, "atHighestPoint": True}
    assert check_pressure_gauge_requirements({**base, "gauges": [gauge, gauge]})["result"] == "passed"
    assert check_pressure_gauge_requirements({**base, "gauges": [gauge, {**gauge, "accuracyClass": None}]})["result"] == "evidence_insufficient"
    assert check_pressure_gauge_requirements({**base, "gauges": [gauge, {**gauge, "accuracyClass": 2.5, "rangeMax": None}]})["result"] == "failed"


# 已启用、但没有程序写入事实的规则。新规则不许悄悄加进来——要么接上资料，要么在这里写明原因。
UNWIRED_ENABLED_RULES = {
    "R19",  # 走专用代理 r19_agent.py，自己读资料，不经过事实包
    # 生产没有一份带压力表、保压时间、许用应力的试压记录可对照，接线要等真实样本；在那之前是证据不足
    "R60", "R61", "R62",
}
# 这几个文件里的 pressureTest 说的是设计要求的门类，不是试压记录
DESIGN_DOMAIN_FILES = {"design_facts.py", "design_judgment.py", "jev_fact_check.py"}


def test_every_enabled_rule_has_a_program_that_writes_its_facts():
    pack = load_business_pack("engineering_inspection_v1")
    enabled = set(pack["atomicCheckToolBindingSet"]["pilotRules"])
    root = Path(__file__).resolve().parents[1] / "libs"
    sources = {path.name: path.read_text(encoding="utf-8") for path in (root / "review_orchestrator").glob("*.py")}

    def written(name: str) -> bool:
        return any(re.search(rf"[\"']{re.escape(name)}[\"']", text) for file, text in sources.items()
                   if not (name == "pressureTest" and file in DESIGN_DOMAIN_FILES))

    shared = {"judgment", "evidence", "reviewDate", "project", "design"}
    unwired = set()
    for binding in pack["atomicCheckToolBindings"]:
        roots = {str(path).split(".")[0].split("[")[0] for path in binding.get("requiredFacts") or []} - shared
        if (binding["sourceRuleId"] in enabled and set(binding["tools"]) - set(_SUPPORT_TOOLS) and roots
                and not any(written(name) for name in roots)):
            unwired.add(binding["sourceRuleId"])
    assert unwired == UNWIRED_ENABLED_RULES
