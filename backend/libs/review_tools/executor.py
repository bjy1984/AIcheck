from __future__ import annotations

from collections.abc import Callable
from copy import deepcopy
from datetime import date
from typing import Any
from uuid import uuid4

from libs.raw_vault import (
    RawCapture,
    RawCaptureContext,
    capture_tool_error,
    capture_tool_request,
    capture_tool_result,
)
from libs.review_policies import effective_value

ToolRunner = Callable[[str, dict[str, Any]], dict[str, Any]]


def compile_node_tool_plan(
    pack: dict[str, Any],
    source_rule_id: str,
    *,
    available_tools: set[str],
    require_published: bool = False,
) -> list[dict[str, Any]]:
    binding_set = pack.get("atomicCheckToolBindingSet") or {}
    lifecycle_status = str(binding_set.get("lifecycleStatus") or "draft").lower()
    pilot_rules = {str(item) for item in binding_set.get("pilotRules") or [] if item}
    if require_published and lifecycle_status != "published" and source_rule_id not in pilot_rules:
        raise ValueError(
            "Formal review requires published atomic check tool bindings or an explicitly enabled "
            f"pilot rule; current status is {lifecycle_status}, sourceRuleId is {source_rule_id}."
        )
    bindings = [
        item
        for item in pack.get("atomicCheckToolBindings") or []
        if isinstance(item, dict) and str(item.get("sourceRuleId")) == source_rule_id
    ]
    plan = []
    for binding in bindings:
        tools = [str(item) for item in binding.get("tools") or []]
        missing = [item for item in tools if item not in available_tools]
        plan.append(
            {
                "atomicCheckId": binding.get("atomicCheckId"),
                "sourceRuleId": source_rule_id,
                "requiredFacts": list(binding.get("requiredFacts") or []),
                "tools": tools,
                "parameters": dict(binding.get("parameters") or {}),
                "outputSchema": binding.get("outputSchema"),
                "implementationStatus": binding.get("implementationStatus"),
                "bindingSetVersion": binding_set.get("version"),
                "bindingSetLifecycleStatus": lifecycle_status,
                "pilotRuleEnabled": source_rule_id in pilot_rules,
                "compilable": not missing,
                "missingTools": missing,
            }
        )
    return plan


def execute_node_tool_plan(
    plan: list[dict[str, Any]],
    *,
    tool_runner: ToolRunner,
    facts: dict[str, Any] | None = None,
    tool_arguments: dict[str, dict[str, Any]] | None = None,
    arguments_by_atomic_check: dict[str, dict[str, dict[str, Any]]] | None = None,
    document_version_ids: list[str] | None = None,
    evidence_facts: list[dict[str, Any]] | None = None,
    evidence_refs: list[dict[str, Any]] | None = None,
    raw_capture: RawCapture | None = None,
    raw_context: RawCaptureContext | None = None,
    turn: int | None = None,
) -> dict[str, Any]:
    facts = facts or {}
    tool_arguments = tool_arguments or {}
    arguments_by_atomic_check = arguments_by_atomic_check or {}
    explicit_arguments = resolve_atomic_arguments(plan, tool_arguments, arguments_by_atomic_check)
    document_version_ids = document_version_ids or []
    atomic_results = []
    for item in plan:
        if not item.get("compilable"):
            atomic_results.append(
                {
                    "atomicCheckId": item.get("atomicCheckId"),
                    "result": "evidence_insufficient",
                    "toolResults": [],
                    "warnings": [f"unregistered_tools:{','.join(item.get('missingTools') or [])}"],
                }
            )
            continue
        outputs = []
        online_statuses: list[dict[str, Any]] = []
        online_unresolved: list[dict[str, Any]] = []
        for tool_name in item.get("tools") or []:
            arguments = build_tool_arguments(
                tool_name,
                item,
                facts=facts,
                explicit=explicit_arguments[(str(item.get("atomicCheckId")), tool_name)],
                document_version_ids=document_version_ids,
                evidence_facts=evidence_facts or [],
                evidence_refs=evidence_refs or [],
            )
            if tool_name == "check_standard_version_active" and online_statuses:
                arguments["onlineStatuses"] = online_statuses
            if tool_name == "check_standard_version_active" and online_unresolved:
                arguments["onlineUnresolved"] = online_unresolved
            tool_call_id = f"TOOL-{uuid4().hex[:16].upper()}"
            capture_context = (
                RawCaptureContext(**{**raw_context.__dict__, "turn": turn})
                if raw_context is not None and turn is not None
                else raw_context
            )
            if capture_context is not None:
                capture_tool_request(
                    raw_capture,
                    capture_context,
                    tool_name,
                    arguments,
                    provider_tool_call_id=tool_call_id,
                )
            try:
                output = tool_runner(tool_name, deepcopy(arguments))
            except Exception as exc:
                if capture_context is not None:
                    capture_tool_error(
                        raw_capture,
                        capture_context,
                        tool_name,
                        exc,
                        provider_tool_call_id=tool_call_id,
                    )
                raise
            if capture_context is not None:
                capture_tool_result(
                    raw_capture,
                    capture_context,
                    tool_name,
                    output,
                    provider_tool_call_id=tool_call_id,
                )
            outputs.append(output)
            if tool_name == "lookup_standard_status" and isinstance(output.get("lookups"), list):
                online_statuses = [entry for entry in output["lookups"] if isinstance(entry, dict)]
                online_unresolved = [entry for key in ("unresolved", "skipped") for entry in output.get(key) or [] if isinstance(entry, dict)]
        atomic_results.append(
            {
                "atomicCheckId": item.get("atomicCheckId"),
                "result": aggregate_planned_tool_results(item, outputs),
                **({"resultRole": "evidence_gate"} if is_evidence_gate_plan(item) else {}),
                "toolResults": outputs,
                "warnings": pending_capability_warnings(item) + ([UNGROUNDED_FAILURE_WARNING] if ungrounded_business_failure(outputs) else []),
            }
        )
    downgrade_unsourced_period_pass(plan, atomic_results, facts or {})
    settle_evidence_trace_items(plan, atomic_results)
    return {
        "result": aggregate_atomic_results(atomic_results),
        "atomicResults": atomic_results,
        "summary": summarize(atomic_results),
    }


_PERIOD_TOOLS = frozenset({"check_date_covers", "check_certificate_validity"})


def downgrade_unsourced_period_pass(plan: list[dict[str, Any]], atomic_results: list[dict[str, Any]],
                                    facts: dict[str, Any]) -> None:
    """施工期只录在项目信息里、本节点资料没有出处时（certificate_facts 标 periodUnsourced），
    用它核的有效期项不能判符合，降为证据不足；判出的不符合照旧（2026-11-03 用户定）。"""
    period = nested_dict(nested_dict(facts, "certificateFacts"), "period")
    if not period.get("periodUnsourced"):
        return
    period_items = {str(item.get("atomicCheckId")) for item in plan if set(item.get("tools") or []) & _PERIOD_TOOLS}
    for item in atomic_results:
        if str(item.get("atomicCheckId")) in period_items and item.get("result") == "passed":
            item["result"] = "evidence_insufficient"
            item["warnings"] = [*(item.get("warnings") or []), "construction_period_not_in_node_documents"]


_EVIDENCE_TRACE_TOOLS = frozenset({"locate_evidence_fragment", "validate_evidence_grounding"})


def settle_evidence_trace_items(plan: list[dict[str, Any]], atomic_results: list[dict[str, Any]]) -> None:
    """只做证据追溯的原子项（如 AC-R01-05，工具只有定位＋锚定）不自己下业务结论。

    它通过只说明「事实都有页码引文」；同节点别的项还没定（证据不足/需人工）时，
    追溯项判符合就是替它们放行（2026-11-03 ECD202 节点 1：03 缺施工期出处，05 却判了符合）。
    """
    tools_by_id = {str(item.get("atomicCheckId")): set(item.get("tools") or []) for item in plan}
    trace_ids = {identity for identity, tools in tools_by_id.items() if tools and tools <= _EVIDENCE_TRACE_TOOLS}
    # 已判不符合也算「定了」：追溯项核的是证据能否落地，ECD202 节点 9 的标准答案 01 不符合、02 照样符合
    unsettled = [item["atomicCheckId"] for item in atomic_results
                 if str(item.get("atomicCheckId")) not in trace_ids
                 and item.get("result") in {"evidence_insufficient", "human_review_required", "execution_error"}]
    if not unsettled:
        return
    for item in atomic_results:
        # 已标 evidence_gate 的门本来就不算业务结论，它的 passed 是给别处读的门状态，不动
        if (str(item.get("atomicCheckId")) in trace_ids and item.get("result") == "passed"
                and item.get("resultRole") != "evidence_gate"):
            item["result"] = "evidence_insufficient"
            item["warnings"] = [*(item.get("warnings") or []), "evidence_trace_waits_for:" + ",".join(map(str, unsettled))]


def resolve_atomic_arguments(
    plan: list[dict[str, Any]],
    common: dict[str, dict[str, Any]],
    scoped: dict[str, dict[str, dict[str, Any]]],
) -> dict[tuple[str, str], dict[str, Any]]:
    """Validate the complete batch before any tool runs; rule parameters are fixed."""
    identities = [str(item.get("atomicCheckId")) for item in plan]
    if len(set(identities)) != len(identities):
        raise ValueError("duplicate_atomic_check_id")
    if set(scoped) - set(identities):
        raise ValueError("unknown_atomic_check_arguments")
    resolved = {}
    for item in plan:
        identity = str(item.get("atomicCheckId"))
        tools = item.get("tools") or []
        overrides = scoped.get(identity, {})
        if not isinstance(overrides, dict):
            raise TypeError("atomic_check_arguments_must_be_object")
        if set(overrides) - set(tools):
            raise ValueError("atomic_check_tool_not_bound")
        for tool in tools:
            shared = common.get(tool, {})
            specific = overrides.get(tool, {})
            if not isinstance(shared, dict) or not isinstance(specific, dict):
                raise TypeError("tool_arguments_must_be_object")
            explicit = {**shared, **specific}
            for key, value in (item.get("parameters") or {}).items():
                if key in explicit and explicit[key] != value:
                    raise ValueError(f"fixed_rule_parameter_override:{identity}:{key}")
            resolved[(identity, tool)] = deepcopy(explicit)
    return resolved


# 走 frozen_domain_checks 的工具 → 事实里的 (命名空间, 键)。工具要的是顶层的
# projectId / scope / domains / standardRules，事实构建把它们放在 facts[ns][key] 下。
# 2026-09-10 生产干跑抓到：这批工具一个都没接线，收到的只有 binding.parameters，
# 于是不论事实建得多好，一律回 *_scope_missing——判据冻结了、事实建了、工具会判，
# 唯独中间这根线没接。R11/R35~R40/R45/R64~R67 早有各自的特例，这批当时漏了。
FROZEN_DOMAIN_INPUTS: dict[str, tuple[str, str]] = {
    "evaluate_r10_standard_adoption": ("r10", "alternativeStandardAdoption"),
    "evaluate_r10_compliance_declaration": ("r10", "complianceDeclaration"),
    "evaluate_r10_comparison_table": ("r10", "comparisonTableCoverage"),
    "evaluate_r43_material_certificate": ("r43", "materialCertificate"),
    "evaluate_r44_coating_construction": ("r44", "coatingConstruction"),
    "evaluate_r46_cathodic_protection": ("r46", "cathodicProtection"),
    "evaluate_r47_static_grounding": ("r47", "staticGrounding"),
    "evaluate_r48_weld_layout": ("r48", "weldLayout"),
    "evaluate_r49_crossing_construction": ("r49", "crossingConstruction"),
    "evaluate_r50_sleeve_insulation": ("r50", "sleeveInsulation"),
    "evaluate_r52_prefabrication": ("r52", "prefabrication"),
    "evaluate_r53_installation_connections": ("r53", "installationConnections"),
    "evaluate_r53_equipment_connection": ("r53", "equipmentConnection"),
    "evaluate_r54_compensator": ("r54", "compensator"),
    "evaluate_r55_supports": ("r55", "supports"),
    "evaluate_r56_accessory_documents": ("r56", "safetyAccessoryDocuments"),
    "evaluate_r56_accessory_installation": ("r56", "safetyAccessoryInstallation"),
    "evaluate_r57_safety_valve_calibration": ("r57", "safetyValveCalibration"),
    "evaluate_r58_emergency_valve_test": ("r58", "emergencyValveTest"),
    "evaluate_r63_stress_analysis": ("r63", "stressAnalysis"),
    "evaluate_r68_blowing_cleaning": ("r68", "blowingCleaning"),
}


def build_tool_arguments(
    tool_name: str,
    binding: dict[str, Any],
    *,
    facts: dict[str, Any],
    explicit: dict[str, Any],
    document_version_ids: list[str],
    evidence_facts: list[dict[str, Any]],
    evidence_refs: list[dict[str, Any]],
) -> dict[str, Any]:
    arguments = {**dict(binding.get("parameters") or {}), **explicit}
    if tool_name == "evaluate_r37_defect_closure":
        for key in ("projectId", "organizationId", "applicability", "progressiveInventory", "progressiveEvents", "inspectionBatches", "inspectionBatchMembers", "progressiveReports", "caseInventory", "originalInspections", "dispositions", "reinspections", "closureLinks"):
            arguments.setdefault(key, deepcopy(nested_dict(facts, "r37").get(key)))
    if tool_name == "evaluate_r37_progressive_inspection" and "event" not in arguments:
        for key in ("projectId", "organizationId", "progressiveInventory", "progressiveEvents", "inspectionBatches", "inspectionBatchMembers", "progressiveReports"):
            arguments.setdefault(key, deepcopy(nested_dict(facts, "r37").get(key)))
    if tool_name == "evaluate_r37_reinspection" and "case" not in arguments:
        for key in ("projectId", "organizationId", "applicability", "caseInventory", "originalInspections", "dispositions", "reinspections"):
            arguments.setdefault(key, deepcopy(nested_dict(facts, "r37").get(key)))
    if tool_name == "evaluate_ndt_nonconformance":
        for key in ("projectId", "organizationId", "applicability", "procedure", "caseInventory", "commissions", "notices", "feedback"):
            arguments.setdefault(key, deepcopy(nested_dict(facts, "r37").get(key)))
    if tool_name == "evaluate_r11_project_parameters":
        for key, value in nested_dict(nested_dict(facts, "r11"), "projectParameters").items():
            arguments.setdefault(key, deepcopy(value))
    leak_inputs = {"evaluate_r64_alternative_test": ("r64", "alternativeTest"),
                   "evaluate_r66_leak_test_conditions": ("r66", "leakTestConditions"),
                   "evaluate_r67_leak_test_method": ("r67", "leakTestMethod")}
    if tool_name in leak_inputs:
        namespace, fact_key = leak_inputs[tool_name]
        for key, value in nested_dict(nested_dict(facts, namespace), fact_key).items():
            arguments.setdefault(key, deepcopy(value))
    if tool_name in FROZEN_DOMAIN_INPUTS:
        namespace, fact_key = FROZEN_DOMAIN_INPUTS[tool_name]
        for key, value in nested_dict(nested_dict(facts, namespace), fact_key).items():
            arguments.setdefault(key, deepcopy(value))
    if tool_name == "evaluate_r45_holiday_test":
        for key, value in nested_dict(nested_dict(facts, "r45"), "holidayTest").items():
            arguments.setdefault(key, deepcopy(value))
    if tool_name == "evaluate_r11_process_standards":
        for key, value in nested_dict(nested_dict(facts, "r11"), "processStandards").items():
            arguments.setdefault(key, deepcopy(value))
    if tool_name == "evaluate_construction_plan" and arguments.get("profile") == "construction_plan_approval":
        for key, value in nested_dict(nested_dict(facts, "r11"), "approval").items():
            arguments.setdefault(key, deepcopy(value))
    if tool_name == "evaluate_ndt_process" and arguments.get("profile") == "ndt_record_report":
        for key, value in nested_dict(nested_dict(facts, "r40"), "recordReportCorrespondence").items():
            arguments.setdefault(key, deepcopy(value))
    if tool_name == "evaluate_r40_conclusions":
        for key, value in nested_dict(nested_dict(facts, "r40"), "recordReportCorrespondence").items():
            arguments.setdefault(key, deepcopy(value))
    if tool_name == "evaluate_r40_parameters":
        for key, value in nested_dict(nested_dict(facts, "r40"), "parameterComparison").items():
            arguments.setdefault(key, deepcopy(value))
    r39_inputs = {"evaluate_r39_procedure_reference": "procedureReference", "evaluate_r39_first_use_validation": "firstUseValidation", "evaluate_r39_approval_chain": "approvalChain", "evaluate_r39_document_content": "documentContent"}
    r39_inputs["evaluate_r39_pt_emulsifier_application"] = "ptEmulsifierApplication"
    r39_inputs["evaluate_r39_inventory_consistency"] = "inventoryConsistency"
    if tool_name in r39_inputs:
        for key, value in nested_dict(nested_dict(facts, "r39"), r39_inputs[tool_name]).items():
            arguments.setdefault(key, deepcopy(value))
    if tool_name == "evaluate_r36_ndt_plan":
        for key in ("projectId", "applicability", "plan", "requirements", "standardRequirements"):
            arguments.setdefault(key, deepcopy(nested_dict(facts, "r36").get(key)))
    if tool_name == "evaluate_ndt_quality_system":
        r35 = nested_dict(facts, "r35")
        for key in ("projectId", "organizationId", "activityDate", "applicability", "manual", "controlledForms",
                    "appointments", "implementationRecords", "equipmentIds", "equipmentEvidenceRefs", "calibrationReports"):
            arguments.setdefault(key, deepcopy(r35.get(key)))
    if tool_name in {
        "get_document_ocr_result",
        "extract_document_fields",
        "extract_table_records",
        "recognize_signatures_and_seals",
        "locate_evidence_fragment",
        "extract_welder_certificate",
    }:
        arguments.setdefault("documentVersionIds", document_version_ids)
    if tool_name == "validate_evidence_grounding":
        if arguments.get("profile") == "construction_plan_approval":
            scoped = nested_dict(nested_dict(nested_dict(facts, "r11"), "approval"), "sourceJudgment")
            if scoped:
                evidence_facts = scoped.get("claimedFacts") or []
                evidence_refs = scoped.get("evidenceRefs") or []
        arguments.setdefault("facts", evidence_facts)
        arguments.setdefault("evidenceRefs", evidence_refs)
        return arguments
    if tool_name == "check_document_set_completeness":
        document_set = nested_dict(facts, "designDocumentSet")
        arguments.setdefault("catalogListedDocumentTypes", document_set.get("catalogListedDocumentTypes") or [])
        arguments.setdefault("uploadedDocumentTypes", document_set.get("uploadedDocumentTypes") or [])
        arguments.setdefault("parseableDocumentTypes", document_set.get("parseableDocumentTypes") or [])
        arguments.setdefault("unclassifiedDocumentCount", len(document_set.get("unclassified") or []))
        arguments.setdefault("catalogCompleteness", document_set.get("catalogCompleteness"))
    if tool_name == "evaluate_design_document_approval":
        document_container = "calculationDocuments" if str(arguments.get("argumentProfile") or "").startswith("r06_") else "designDocuments"
        arguments.setdefault("documents", nested_dict(facts, document_container).get("documents") or [])
        arguments.setdefault("pipelines", project_pipeline_facts(facts))
    if tool_name == "evaluate_calculation_document_consistency":
        arguments.setdefault("documents", nested_dict(facts, "calculationDocuments").get("documents") or [])
    if tool_name in {"evaluate_design_change_approval", "verify_design_license_seals"}:
        changes = nested_dict(facts, "designChanges") or nested_dict(facts, "designChange")
        arguments.setdefault("hasDesignChanges", changes.get("hasDesignChanges"))
        arguments.setdefault("documents", changes.get("documents") or [])
        if tool_name == "evaluate_design_change_approval":
            arguments.setdefault("pipelines", project_pipeline_facts(facts))
    if tool_name == "check_standard_version_active":
        design = nested_dict(facts, "design")
        arguments.setdefault("standardReferences", list_value(design.get("standardReferences")))
        arguments.setdefault("reviewDate", design.get("reviewDate") or nested_dict(facts, "project").get("constructionStart"))
        # 院级口径开关（libs/review_policies）：本院没选就用平台默认，再没有用代码默认
        arguments.setdefault("notYetEffectivePolicy", effective_value("standard_not_yet_effective_on_review_date"))
    if tool_name == "lookup_standard_status" and not arguments.get("standardRef"):
        # 计划里的这一步原来不带标准号，一律 VALIDATION_ERROR。现在把时间线没收录的编号交给它批量核。
        design = nested_dict(facts, "design")
        arguments.setdefault("standardRefs", [str(item.get("standardRef")) for item in list_value(design.get("standardReferences"))
                                              if isinstance(item, dict) and item.get("requiresOnlineLookup") and item.get("standardRef")])
        arguments.setdefault("reviewDate", design.get("reviewDate") or nested_dict(facts, "project").get("constructionStart"))
    if tool_name == "evaluate_drawing_review_witness":
        arguments.setdefault("witness", nested_dict(facts, "drawingReviewWitness"))
    if tool_name == "evaluate_design_special_requirements":
        arguments.setdefault("reviewDate", nested_dict(facts, "design").get("reviewDate") or nested_dict(facts, "project").get("constructionStart"))
        special = nested_dict(facts, "designSpecialRequirements")
        fixed_clauses = nested_dict(facts, "fixedClauses")
        arguments.setdefault("requirements", special.get("domains") or {})
        arguments.setdefault("misappliedStandards", special.get("misappliedStandards") or [])
        arguments.setdefault(
            "standardRules",
            fixed_clauses.get("designSpecialRequirementRules") or {},
        )
    if tool_name in {"check_license_registry_match", "evaluate_component_manufacturer_scope"}:
        arguments.setdefault("licenseCandidates", list_fact(facts, "manufacturerLicenseCandidates"))
        arguments.setdefault("registryVerifications", list_fact(facts, "manualRegistryVerifications"))
        if tool_name == "evaluate_component_manufacturer_scope":
            arguments.setdefault("componentItems", list_fact(facts, "componentItems"))
    if tool_name in {
        "classify_r13_component_requirements",
        "evaluate_r13_supervision_certificate_completeness",
        "evaluate_r13_type_test_coverage",
    }:
        r13 = nested_dict(facts, "r13")
        arguments.setdefault("designItems", list_value(r13.get("designItems")))
        if tool_name == "evaluate_r13_supervision_certificate_completeness":
            arguments.setdefault("supervisionCertificates", list_value(r13.get("supervisionCertificates")))
        elif tool_name == "evaluate_r13_type_test_coverage":
            arguments.setdefault("typeTestReports", list_value(r13.get("typeTestReports")))
    if tool_name in {
        "classify_r14_component_applicability",
        "evaluate_r14_component_design_match",
        "resolve_r14_required_inspection_items",
        "evaluate_r14_special_report_coverage",
        "evaluate_r14_pressure_compatibility",
    }:
        r14 = nested_dict(facts, "r14")
        if tool_name in {"resolve_r14_required_inspection_items", "evaluate_r14_special_report_coverage"} and "productInspectionRules" not in explicit:
            arguments["productInspectionRules"] = r14.get("productInspectionRules") or arguments.get("productInspectionRules") or {}
        arguments.setdefault("designItems", list_value(r14.get("designItems")))
        if tool_name in {"evaluate_r14_component_design_match", "evaluate_r14_pressure_compatibility"}:
            arguments.setdefault("factoryInspectionReports", list_value(r14.get("factoryInspectionReports")))
        if tool_name in {"evaluate_r14_special_report_coverage", "evaluate_r14_pressure_compatibility"}:
            arguments.setdefault("specialInspectionReports", list_value(r14.get("specialInspectionReports")))
        if tool_name == "evaluate_r14_pressure_compatibility":
            arguments.setdefault("pipelineCharacteristics", list_value(r14.get("pipelineCharacteristics")))
    if tool_name in {
        "classify_r15_foreign_manufacturing_applicability",
        "classify_r15_regulatory_requirements",
        "evaluate_r15_manufacturing_license_coverage",
        "evaluate_r15_type_test_coverage",
        "evaluate_r15_manufacturing_inspection_route",
    }:
        r15 = nested_dict(facts, "r15")
        arguments.setdefault("designItems", list_value(r15.get("designItems")))
        if tool_name == "evaluate_r15_manufacturing_license_coverage":
            arguments.setdefault("licenseCandidates", list_value(r15.get("manufacturingLicenseCandidates")))
            arguments.setdefault("registryVerifications", list_value(r15.get("manualRegistryVerifications")))
        elif tool_name == "evaluate_r15_type_test_coverage":
            arguments.setdefault("typeTestReports", list_value(r15.get("typeTestReports")))
        elif tool_name == "evaluate_r15_manufacturing_inspection_route":
            arguments.setdefault("supervisionCertificates", list_value(r15.get("supervisionCertificates")))
            arguments.setdefault("arrivalInspectionRecords", list_value(r15.get("arrivalInspectionRecords")))
            arguments.setdefault(
                "completeMachineInspectionRecords",
                list_value(r15.get("completeMachineInspectionRecords")),
            )
    if tool_name in {
        "resolve_r16_product_standard_profile",
        "evaluate_r16_quality_certificate_batch_coverage",
        "evaluate_r16_quality_certificate_form_and_seals",
        "evaluate_r16_quality_certificate_design_match",
        "evaluate_r16_quality_certificate_content",
        "evaluate_r16_quality_certificate_results",
        "evaluate_r16_batch_traceability",
    }:
        r16 = nested_dict(facts, "r16")
        arguments.setdefault("designItems", list_value(r16.get("designItems")))
        arguments.setdefault("qualityCertificates", list_value(r16.get("qualityCertificates")))
    if tool_name in {
        "evaluate_r17_arrival_acceptance_batch_coverage",
        "evaluate_r17_acceptance_procedure",
        "resolve_r17_sampling_retest_requirement",
        "evaluate_r17_sampling_witness_chain",
        "evaluate_r17_nonconformance_control",
    }:
        r17 = nested_dict(facts, "r17")
        arguments.setdefault("designItems", list_value(r17.get("designItems")))
        arguments.setdefault("acceptanceRecords", list_value(r17.get("acceptanceRecords")))
        arguments.setdefault("witnessRecords", list_value(r17.get("witnessRecords")))
        arguments.setdefault("samplingRetestReports", list_value(r17.get("samplingRetestReports")))
        arguments.setdefault("samplingRules", list_value(r17.get("samplingRules")))
    if tool_name in {
        "classify_r18_material_test_applicability",
        "resolve_r18_material_test_requirement_profile",
        "evaluate_r18_material_retest_report_completeness",
        "evaluate_r18_material_ndt_report_completeness",
        "evaluate_r18_material_report_approval_procedure",
        "evaluate_r18_material_test_results_and_traceability",
    }:
        r18 = nested_dict(facts, "r18")
        arguments.setdefault("designItems", list_value(r18.get("designItems")))
        arguments.setdefault("retestReports", list_value(r18.get("retestReports")))
        arguments.setdefault("materialNdtReports", list_value(r18.get("materialNdtReports")))
    if tool_name in {
        "classify_r20_new_material_applicability",
        "evaluate_r20_new_material_procedure",
    }:
        r20 = nested_dict(facts, "r20")
        arguments.setdefault("designItems", list_value(r20.get("designItems")))
        arguments.setdefault("typeTestReports", list_value(r20.get("typeTestReports")))
        arguments.setdefault("technicalReviewApprovals", list_value(r20.get("technicalReviewApprovals")))
        arguments.setdefault("materialDataDocuments", list_value(r20.get("materialDataDocuments")))
    if tool_name == "evaluate_r21_mark_transfer":
        r21 = nested_dict(facts, "r21")
        arguments.setdefault("markTransferOccurred", r21.get("markTransferOccurred"))
        arguments.setdefault("transferRecords", list_value(r21.get("transferRecords")))
        arguments.setdefault("materialInventory", list_value(r21.get("materialInventory")))
    if tool_name == "evaluate_r22_material_substitution":
        r22 = nested_dict(facts, "r22")
        arguments.setdefault("materialSubstitutionOccurred", r22.get("materialSubstitutionOccurred"))
        arguments.setdefault("substitutionRecords", list_value(r22.get("substitutionRecords")))
        arguments.setdefault("actualMaterialUsage", list_value(r22.get("actualMaterialUsage")))
    if tool_name in {
        "resolve_r23_valve_test_basis",
        "evaluate_r23_valve_sampling",
        "evaluate_r23_valve_test_records",
    }:
        r23 = nested_dict(facts, "r23")
        arguments.setdefault("designStandardRefs", list_value(r23.get("designStandardRefs")))
        arguments.setdefault("contractStandardRefs", list_value(r23.get("contractStandardRefs")))
        arguments.setdefault("designAndContractBasisChecked", r23.get("designAndContractBasisChecked"))
        arguments.setdefault("testLots", list_value(r23.get("testLots")))
        arguments.setdefault("constructionRecords", list_value(r23.get("constructionRecords")))
        arguments.setdefault("testRecords", list_value(r23.get("testRecords")))
        arguments.setdefault(
            "standardRequirementProfiles",
            r23.get("standardRequirementProfiles")
            if isinstance(r23.get("standardRequirementProfiles"), dict)
            else {},
        )
    r24_r34_tool_nodes = {
        "decode_welder_qualification": ("r24",),
        "check_welder_work_coverage": ("r24",),
        "check_wps_pqr_coverage": ("r25",),
        "evaluate_welding_consumable": ("r26",),
        "evaluate_welding_consumable_control": ("r27",),
        "evaluate_pipe_fit_up": ("r28",),
        "evaluate_welding_process": ("r29",),
        "evaluate_weld_appearance": ("r30",),
        "evaluate_weld_repair": ("r31",),
        "resolve_pwht_applicability": ("r32", "r33", "r34"),
        "evaluate_heat_treatment": ("r32", "r34"),
        "evaluate_heat_treatment_instruments": ("r33",),
    }
    if tool_name in r24_r34_tool_nodes:
        for node_key in r24_r34_tool_nodes[tool_name]:
            node_facts = nested_dict(facts, node_key)
            if not node_facts:
                continue
            for key, value in node_facts.items():
                arguments.setdefault(key, value)
            break
    profile = str(arguments.get("argumentProfile") or "")
    if tool_name == "check_all_equal" and profile == "r01_design_org_identity":
        arguments.setdefault(
            "values",
            [
                {"source": "designLicense.holderName", "value": read_fact(facts, "designLicense.holderName")},
                {"source": "designDocument.titleBlockOrganization", "value": read_fact(facts, "designDocument.titleBlockOrganization")},
                {"source": "designDocument.designSealOrganization", "value": read_fact(facts, "designDocument.designSealOrganization")},
            ],
        )
    if tool_name == "check_certificate_validity":
        cert_facts = nested_dict(facts, "certificateFacts")
        period = nested_dict(cert_facts, "period")
        arguments.setdefault("certificateType", cert_facts.get("certificateType"))
        arguments.setdefault("certificates", list(cert_facts.get("certificates") or []))
        arguments.setdefault("periodStart", period.get("periodStart") or read_fact(facts, "project.constructionStart"))
        arguments.setdefault("periodEnd", period.get("periodEnd") or read_fact(facts, "project.plannedConstructionEnd"))
        arguments.setdefault("referenceDate", period.get("referenceDate"))
        arguments.setdefault("referenceDateSource", period.get("referenceDateSource"))
        arguments.setdefault("expiredWithoutPeriodPolicy", effective_value("certificate_expired_without_construction_period"))
        arguments.setdefault("expectedHolder", cert_facts.get("expectedHolder"))
        if profile in {
            "r01_design_license_period",
            "r01_certificate_validity",
            "r02_installation_license_period",
            "r02_certificate_validity",
        }:
            arguments.setdefault("requiredScopes", list_fact(facts, "project.pipelineGrades"))
        arguments.setdefault("requiredScopes", [])
    if tool_name == "check_design_license_scope":
        arguments.setdefault("licenseScopes", list_fact(facts, "designLicense.scopeCodes"))
        grade_path = "designDocument.pipelineGrades" if profile == "r01_design_scope_documents" else "project.pipelineGrades"
        arguments.setdefault("requiredPipelineGrades", list_fact(facts, grade_path))
    if tool_name == "check_installation_license_scope":
        arguments.setdefault("licenseScopes", list_fact(facts, "installationLicense.scopeCodes"))
        arguments.setdefault("requiredPipelineGrades", list_fact(facts, "project.pipelineGrades"))
    if tool_name == "check_date_covers" and profile in {"r01_design_license_period", "r02_installation_license_period"}:
        license_path = "designLicense" if profile.startswith("r01_") else "installationLicense"
        arguments.setdefault("validFrom", read_fact(facts, f"{license_path}.validFrom"))
        arguments.setdefault("validUntil", read_fact(facts, f"{license_path}.validUntil"))
        arguments.setdefault("periodStart", read_fact(facts, "project.constructionStart"))
        period_candidates = [read_fact(facts, "project.plannedConstructionEnd"), read_fact(facts, "project.constructionEnd")]
        if profile == "r01_design_license_period":
            period_candidates.extend(
                [
                    read_fact(facts, "project.actualConstructionEnd"),
                    read_fact(facts, "project.changeClarificationEnd"),
                ]
            )
        arguments.setdefault("periodEnd", latest_date_value(period_candidates))
    if tool_name == "decode_ndt_approval_item_codes":
        agencies = ndt_agency_facts(facts)
        arguments.setdefault(
            "approvalItemCodes",
            list(dict.fromkeys(code for agency in agencies for code in list_value(agency.get("approvalItemCodes")))),
        )
    if tool_name == "evaluate_ndt_agencies":
        arguments.setdefault("agencies", ndt_agency_facts(facts))
    arguments.setdefault("facts", facts)
    if tool_name == "check_required":
        arguments.setdefault("requiredFields", binding.get("requiredFacts") or [])
    return arguments


def nested_dict(value: dict[str, Any], key: str) -> dict[str, Any]:
    nested = value.get(key)
    return nested if isinstance(nested, dict) else {}


def read_fact(value: dict[str, Any], path: str) -> Any:
    current: Any = value
    for part in path.split("."):
        if not isinstance(current, dict):
            return None
        current = current.get(part)
    return current


def list_value(value: Any) -> list[Any]:
    return list(value) if isinstance(value, (list, tuple, set)) else []


def list_fact(value: dict[str, Any], path: str) -> list[Any]:
    return list_value(read_fact(value, path))


def latest_date_value(values: list[Any]) -> Any:
    parsed: list[tuple[date, Any]] = []
    for value in values:
        if not value:
            continue
        try:
            parsed.append((date.fromisoformat(str(value)[:10]), value))
        except ValueError:
            continue
    return max(parsed, key=lambda item: item[0])[1] if parsed else None


def ndt_agency_facts(facts: dict[str, Any]) -> list[dict[str, Any]]:
    container = facts.get("ndtAgencies")
    if isinstance(container, dict):
        agencies = container.get("agencies")
    else:
        agencies = container
    if isinstance(agencies, list):
        return [item for item in agencies if isinstance(item, dict)]
    legacy_license = nested_dict(facts, "ndtLicense")
    legacy_org = nested_dict(facts, "ndtOrganization")
    legacy_plan = nested_dict(facts, "ndtPlan")
    design = nested_dict(facts, "design")
    project = nested_dict(facts, "project")
    if not any((legacy_license, legacy_org, legacy_plan)):
        return []
    return [
        {
            "agencyId": str(legacy_org.get("id") or legacy_license.get("number") or "NDT-AGENCY-1"),
            "licenseOrganizationName": legacy_org.get("name") or legacy_license.get("organizationName"),
            "planOrganizationName": legacy_plan.get("organizationName"),
            "approvalItemCodes": legacy_license.get("approvalItemCodes") or legacy_license.get("methodCodes") or [],
            "requiredMethods": design.get("requiredNdtMethods") or [],
            "validFrom": legacy_license.get("validFrom"),
            "validUntil": legacy_license.get("validUntil"),
            "periodStart": project.get("constructionStart"),
            "plannedPeriodEnd": project.get("plannedConstructionEnd") or project.get("constructionEnd"),
        }
    ]


def project_pipeline_facts(facts: dict[str, Any]) -> list[dict[str, Any]]:
    project = nested_dict(facts, "project")
    pipelines = project.get("pipelines") if isinstance(project.get("pipelines"), list) else []
    if pipelines:
        return [item for item in pipelines if isinstance(item, dict)]
    if not project.get("pipelineGrade"):
        return []
    design_parameters = project.get("designParameters") if isinstance(project.get("designParameters"), dict) else {}
    return [
        {
            "pipelineId": str(project.get("pipelineId") or "PROJECT-PIPELINE"),
            "pipelineGrade": project.get("pipelineGrade"),
            "designPressureMPa": design_parameters.get("designPressureMPa", design_parameters.get("designPressure")),
            "designTemperatureC": design_parameters.get("designTemperatureC", design_parameters.get("designTemperature")),
        }
    ]


UNGROUNDED_FAILURE_WARNING = "business_failed_without_grounded_facts"


def ungrounded_business_failure(outputs: list[dict[str, Any]]) -> bool:
    """业务工具判了 failed，而锚定门一条事实都没有（factCount 为 0）。"""
    gates = [item for item in outputs if str(item.get("toolName")) == "validate_evidence_grounding"
             and str(item.get("result")) in {"evidence_insufficient", "failed"}]
    business_failed = any(str(item.get("result")) == "failed" for item in outputs
                          if item.get("result") and str(item.get("toolName")) != "validate_evidence_grounding")
    return bool(gates) and business_failed and all(_grounded_fact_count(item) == 0 for item in gates)


def _grounded_fact_count(gate: dict[str, Any]) -> int | None:
    """锚定门明确报出的事实条数；没报（输出缺 factCount）就是不知道，按有事实处理，保持一票否决。"""
    facts = gate.get("facts")
    if not isinstance(facts, dict) or facts.get("factCount") is None:
        return None
    try:
        return int(facts["factCount"])
    except (TypeError, ValueError):
        return None


def aggregate_tool_results(outputs: list[dict[str, Any]]) -> str:
    """单个原子项内聚合各工具输出。

    优先级（业务口径）：
    1. 证据锚定失效一票否决——grounding 不通过时 passed/failed 均不可靠，降级证据不足；
       例外：锚定门一条事实都没拿到（factCount 为 0）而业务工具判了 failed，改报需人工，违规交给人看；
    2. 已确认的 failed（真实不符合）不被工具执行故障掩盖；
    3. 工具执行故障是系统问题，走独立 execution_error 通道，不伪装成业务结论；
    4. human_review_required 独立保留（证据够但需专业判断 ≠ 证据不足）。
    """
    grounding_outputs = [item for item in outputs if str(item.get("toolName")) == "validate_evidence_grounding"]
    # 锚定门的结果单独拿出来：它只回答「证据能不能落地」，不回答业务对不对。
    # 2026-09-11 之前它只会发 passed / evidence_insufficient；现在引擎没给分时会发
    # human_review_required。这个状态不能混进 business_results——否则会排在业务工具的
    # evidence_insufficient 前面，把「比不了 / 缺日期」的原子项抬成「请人判断」。
    business_results = [
        str(item.get("result"))
        for item in outputs
        if item.get("result") and str(item.get("toolName")) != "validate_evidence_grounding"
    ]
    grounding_failed = any(str(item.get("result")) in {"evidence_insufficient", "failed"} for item in grounding_outputs)
    grounding_unscored = any(str(item.get("result")) == "human_review_required" for item in grounding_outputs)
    execution_failed = any(item.get("status") in {"rejected", "failed", "error"} for item in outputs)
    # 某项检测能力未启用（如印章检测管线全关）时，该维度是「没查」而非「没问题」，
    # 不能让其余工具的 passed 把它盖过去。
    capability_disabled = any(item.get("status") == "capability_disabled" for item in outputs)
    if grounding_failed:
        # 锚定门一事实都没拿到（设计类节点的事实直接从 OCR 文字解析，没登记成带页码引文的 claimedFacts），
        # 它说的是「没东西可核」，不是「核了不通过」。业务工具已经判出不符合时，整项盖成证据不足会把违规藏起来：
        # 改成需人工，把不过的检查项交给人看（用户 2026-10-30）。门拿到了事实却核不过的，照旧一票否决。
        return "human_review_required" if ungrounded_business_failure(outputs) else "evidence_insufficient"
    if "failed" in business_results:
        return "failed"
    if execution_failed:
        return "execution_error"
    if capability_disabled:
        return "evidence_insufficient"
    if "human_review_required" in business_results:
        return "human_review_required"
    if "evidence_insufficient" in business_results:
        return "evidence_insufficient"
    applicable = [item for item in business_results if item != "not_applicable"]
    if business_results and not applicable:
        return "not_applicable"
    if applicable and all(item == "passed" for item in applicable):
        # 业务工具全部通过、证据位置也齐，只是引擎没给分——这一项交人核对引文，
        # 既不冒充通过，也不诬告证据不足。
        return "human_review_required" if grounding_unscored else "passed"
    if not business_results and grounding_outputs:
        # 只有锚定门的原子项（evidence_gate）：门说什么就是什么。
        return "human_review_required" if grounding_unscored else "passed"
    return "evidence_insufficient"



_SUPPORT_TOOLS = {"get_document_ocr_result", "extract_document_fields", "extract_table_records",
                  "locate_evidence_fragment", "validate_evidence_grounding"}


def is_evidence_gate_plan(item: dict[str, Any]) -> bool:
    tools = set(item.get("tools") or [])
    return ((item.get("parameters") or {}).get("resultRole") == "evidence_gate"
            and "validate_evidence_grounding" in tools
            and tools <= {"locate_evidence_fragment", "validate_evidence_grounding"})


def pending_capability_warnings(item: dict[str, Any]) -> list[str]:
    parameters = item.get("parameters") or {}
    if "pendingCapabilities" not in parameters:
        return []
    pending = parameters["pendingCapabilities"]
    if (not isinstance(pending, list) or not pending
            or any(not isinstance(value, str) or not value.strip() for value in pending)):
        return ["invalid_pending_capabilities"]
    return ["pending_capability:" + value for value in pending]


def aggregate_planned_tool_results(item: dict[str, Any], outputs: list[dict[str, Any]]) -> str:
    status = aggregate_tool_results(outputs)
    coverage_warnings = pending_capability_warnings(item)
    if "invalid_pending_capabilities" in coverage_warnings:
        return "evidence_insufficient"
    if coverage_warnings and status in {"passed", "not_applicable"}:
        return "evidence_insufficient"
    decision = (item.get("parameters") or {}).get("decisionTool")
    if decision is None:
        return status
    tools = set(item.get("tools") or [])
    decisions = [output for output in outputs if output.get("toolName") == decision]
    if decision not in tools or len(decisions) != 1 or tools - {decision} - _SUPPORT_TOOLS:
        return "evidence_insufficient"
    # Preserve grounding failures and execution errors. Support-tool success cannot
    # turn a dedicated applicability decision into business compliance.
    if status == "passed" and decisions[0].get("result") == "not_applicable":
        return "not_applicable"
    return status

def aggregate_atomic_results(items: list[dict[str, Any]]) -> str:
    results = [str(item.get("result")) for item in items]
    if "failed" in results:
        return "failed"
    if "execution_error" in results:
        return "execution_error"
    if "human_review_required" in results:
        return "human_review_required"
    if not results or any(item == "evidence_insufficient" for item in results):
        return "evidence_insufficient"
    decisions = [str(item.get("result")) for item in items if item.get("resultRole") != "evidence_gate"]
    if not decisions:
        return "evidence_insufficient"
    applicable = [item for item in decisions if item != "not_applicable"]
    if not applicable:
        return "not_applicable"
    return "passed" if all(item == "passed" for item in applicable) else "evidence_insufficient"


def summarize(items: list[dict[str, Any]]) -> dict[str, int]:
    return {
        "atomicCheckCount": len(items),
        "passedCount": sum(1 for item in items if item.get("result") == "passed"),
        "failedCount": sum(1 for item in items if item.get("result") == "failed"),
        "evidenceInsufficientCount": sum(1 for item in items if item.get("result") == "evidence_insufficient"),
        "notApplicableCount": sum(1 for item in items if item.get("result") == "not_applicable"),
        "humanReviewRequiredCount": sum(1 for item in items if item.get("result") == "human_review_required"),
        "executionErrorCount": sum(1 for item in items if item.get("result") == "execution_error"),
    }
