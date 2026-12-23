"""「没对上」和「没交」要分开（2026-12-23 审计，P-2026-7F7270 节点 16）。"""
from __future__ import annotations

import pytest

from libs.review_orchestrator.r12_agent import extract_component_items
from libs.review_orchestrator.r13_facts import _common_document_fields
from libs.review_tools.r13_tools import evaluate_r13_type_test_coverage
from libs.review_tools.r14_tools import evaluate_r14_component_design_match
from libs.review_tools.r15_tools import evaluate_r15_manufacturing_license_coverage
from libs.review_tools.r16_tools import (
    evaluate_r16_quality_certificate_batch_coverage,
    evaluate_r16_quality_certificate_content,
    evaluate_r16_quality_certificate_design_match,
    evaluate_r16_quality_certificate_results,
)
from libs.review_tools.r17_tools import evaluate_r17_arrival_acceptance_batch_coverage
from libs.review_tools.r18_tools import evaluate_r18_material_test_results_and_traceability
from libs.review_tools.record_matching import (
    absence_proven,
    compatible_name,
    same_spec,
)

PIPE = {"componentItemId": "C1", "productName": "无缝钢管", "specification": "ø57×4.0", "materialGrade": "20", "standardRef": "GB/T 8163-2018"}
OTHER = {"certificateId": "Q9", "productName": "无缝钢管", "specification": "108*6", "materialGrade": "20"}
UNREADABLE = {"certificateId": "Q1", "materialGrade": "20"}
R16_TOOLS = [evaluate_r16_quality_certificate_batch_coverage, evaluate_r16_quality_certificate_content,
             evaluate_r16_quality_certificate_design_match, evaluate_r16_quality_certificate_results]


@pytest.mark.parametrize(("left", "right", "same"), [
    ("ø57×4.0", "57*4", True), ("$\\phi 57\\times 4.0$", "Φ57x4.0mm", True), ("DN50", "dn 50", True),
    ("57×4.0", "57×40", False), ("57×3.5", "57×4.0", False), ("", "", False), (None, "57*4", False)])
def test_specification_wording_is_normalised_but_decimals_count(left, right, same):
    assert same_spec(left, right) is same


def test_product_names_match_only_when_one_contains_the_other():
    assert compatible_name("无缝钢管", "输送流体用无缝钢管")
    assert not compatible_name("无缝钢管", "对焊法兰") and not compatible_name("管", "无缝钢管")


@pytest.mark.parametrize("tool", R16_TOOLS)
@pytest.mark.parametrize(("certificates", "expected"), [([], "evidence_insufficient"), ([UNREADABLE], "evidence_insufficient"),
                                                        ([OTHER, UNREADABLE], "evidence_insufficient"), ([OTHER], "failed")])
def test_r16_only_fails_when_every_certificate_is_readable_and_none_covers_the_item(tool, certificates, expected):
    assert tool({"designItems": [PIPE], "qualityCertificates": certificates})["result"] == expected


def test_r16_matches_the_certificate_despite_different_wording():
    certificate = {"certificateId": "Q2", "productName": "输送流体用无缝钢管", "specification": "57*4", "materialGrade": "20",
                   "standardRef": "GB/T 8163-2018"}
    row = evaluate_r16_quality_certificate_design_match({"designItems": [PIPE], "qualityCertificates": [OTHER, certificate]})["designMatchMatrix"][0]
    assert row["certificateId"] == "Q2" and row["mismatchedFields"] == []
    wrong_grade = evaluate_r16_quality_certificate_design_match({"designItems": [PIPE], "qualityCertificates": [{**certificate, "materialGrade": "Q235B"}]})
    assert wrong_grade["result"] == "failed", "对上了但材质不同，照旧不符合"


@pytest.mark.parametrize(("tool", "item", "key"), [
    (evaluate_r17_arrival_acceptance_batch_coverage, PIPE, "acceptanceRecords"),
    (evaluate_r18_material_test_results_and_traceability, {**PIPE, "requiresMaterialRetest": True}, "retestReports")])
def test_other_material_nodes_follow_the_same_rule(tool, item, key):
    assert tool({"designItems": [item], key: []})["result"] == "evidence_insufficient"
    assert tool({"designItems": [item], key: [OTHER]})["result"] == "failed"


def test_absence_needs_a_readable_difference():
    assert not absence_proven(PIPE, [{"productName": "钢管"}])
    assert absence_proven({**PIPE, "batchNo": "A1"}, [{"batchNo": "B2"}])


def test_title_block_and_section_rows_are_not_materials():
    rows = [{"序号": "一", "材料名称": "管材"}, {"材料名称": "无缝钢管ø57×4.0", "数量": "9", "单位": "m"},
            {"材料": "材料表", "材料名称": "审核", "图号或标准号": "某人"}, {"材料名称": "日期", "图号": "RGG-02"}]
    state = {"ocr_parse_results": [{"id": "P1", "documentVersionId": "V1", "status": "success", "fragments": [],
                                    "tables": [{"tableId": "T1", "pageNo": 4, "title": "材料表", "normalizedRows": rows}]}],
             "versions": [{"id": "V1", "documentId": "D1"}], "documents": [{"id": "D1", "fileName": "设计说明书.pdf"}]}
    items = extract_component_items(state, {"inputDocumentVersionIds": ["V1"]}, include_certificate_items=False)
    assert [item["componentType"] for item in items] == ["无缝钢管ø57×4.0"]


def test_column_titles_are_not_certificate_identity():
    parse = {"documentVersionId": "V1", "fields": [{"fieldCode": "certificateNo", "fieldValue": "Serial No."}],
             "fragments": [{"pageNo": 1, "text": "产品名称 技术标准 GB/T8163-2018 交货状态 热轧\n序号 规格 批号 炉号 牌号 件数 支数 重量(t)"}]}
    common, _ = _common_document_fields({}, parse)
    assert not any(common.get(key) for key in ("certificateNo", "productName", "batchNo"))


SAW = {"componentItemId": "I-SAW", "componentType": "埋弧焊钢管", "manufacturerName": "甲制造有限公司", "material": "L360",
       "manufacturingProcess": "埋弧焊", "nominalDiameterMM": 500, "nominalPressureMPa": 10}
BOLT = {"componentItemId": "I-BOLT", "componentType": "高强螺栓", "specification": "M24", "batchNo": "B-14", "material": "35CrMo", "standardRef": "GB/T 901"}
VALVE = {"componentItemId": "I-R15-VALVE", "componentType": "金属阀门", "manufacturerName": "ACME Valve GmbH", "manufacturingCountry": "Germany",
         "requiresManufacturingLicense": True, "requiresTypeTest": True, "requiresManufacturingSupervision": False}


def test_node_13_says_missing_only_when_some_report_was_read():
    none_read = evaluate_r13_type_test_coverage({"designItems": [SAW], "typeTestReports": []})
    others = evaluate_r13_type_test_coverage({"designItems": [SAW], "typeTestReports": [
        {"reportNo": "TR-9", "productName": "金属阀门", "manufacturerName": "乙阀门有限公司", "testOrganization": "某检测院", "conclusion": "合格"}]})
    assert (none_read["result"], others["result"]) == ("evidence_insufficient", "failed")


def test_node_14_report_that_cannot_be_matched_is_not_called_missing():
    unreadable = evaluate_r14_component_design_match({"designItems": [BOLT], "factoryInspectionReports": [{"reportId": "F1", "conclusion": "合格"}]})
    another = evaluate_r14_component_design_match({"designItems": [BOLT], "factoryInspectionReports": [
        {"reportId": "F2", "productName": "高强螺栓", "specification": "M30", "batchNo": "B-99", "conclusion": "合格"}]})
    assert (unreadable["result"], another["result"]) == ("evidence_insufficient", "failed")


def test_node_15_license_without_a_readable_holder_is_not_a_missing_license():
    run = lambda *candidates: evaluate_r15_manufacturing_license_coverage(
        {"designItems": [VALVE], "licenseCandidates": list(candidates), "registryVerifications": []})["result"]
    assert run() == "evidence_insufficient"
    assert run({"candidateId": "L1", "licenseNo": "TS2710X001"}) == "evidence_insufficient"
    assert run({"candidateId": "L2", "licenseNo": "TS2710X002", "organizationName": "丙钢管有限公司"}) == "failed"
