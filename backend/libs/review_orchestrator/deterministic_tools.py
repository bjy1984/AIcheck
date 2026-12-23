from __future__ import annotations

import re
import unicodedata
from collections.abc import Callable
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any

from libs.contracts.responses import business_today
from libs.review_orchestrator import welder_coverage

RESULT_SCHEMA = "deterministic-tool-result-v1"


DETERMINISTIC_TOOL_DESCRIPTORS: list[dict[str, Any]] = [
    {
        "name": "check_all_equal",
        "capability": "比较多个证据来源的标准化值是否一致。",
        "inputSchema": {
            "values": [{"source": "string", "value": "any"}],
            "normalizer": "string?",
            "requiredCount": "integer?",
        },
        "outputSchema": RESULT_SCHEMA,
    },
    {
        "name": "check_date_covers",
        "capability": "判断证照或报告有效期是否覆盖指定业务周期。",
        "inputSchema": {
            "validFrom": "date?",
            "validUntil": "date",
            "periodStart": "date",
            "periodEnd": "date",
        },
        "outputSchema": RESULT_SCHEMA,
    },
    {
        "name": "check_certificate_validity",
        "capability": (
            "证照/人员资格证有效性核验：有效期是否覆盖业务期间（缺业务期间时按当日判断）、"
            "持证主体是否与项目责任单位一致、许可/合格范围是否覆盖要求、关键字段是否齐全。"
            "输入来自 certificateFacts（certificate_facts 构建），任一必核字段缺失即证据不足，永不自动判通过。"
        ),
        "inputSchema": {
            "certificateType": "string",
            "certificates": [
                {
                    "holder": "string?",
                    "certificateNo": "string?",
                    "issuer": "string?",
                    "validFrom": "date?",
                    "validUntil": "date?",
                    "scopes": ["string"],
                    "evidence": [{"documentVersionId": "string", "pageNo": "integer?", "quotedText": "string?"}],
                }
            ],
            "periodStart": "date?",
            "periodEnd": "date?",
            "referenceDate": "date?",
            "referenceDateSource": "string?",
            "expectedHolder": "string?",
            "requiredScopes": ["string"],
        },
        "outputSchema": RESULT_SCHEMA,
    },
    {
        "name": "check_design_license_scope",
        "capability": "按照设计许可级别规则判断许可范围是否覆盖项目管道级别。",
        "inputSchema": {"licenseScopes": ["string"], "requiredPipelineGrades": ["string"]},
        "outputSchema": RESULT_SCHEMA,
    },
    {
        "name": "decode_welder_qualification",
        "capability": "解析焊工资格作业项目代号，输出焊接方法、材料、位置、厚度和管径覆盖。",
        "inputSchema": {"qualificationCodes": ["string"]},
        "outputSchema": RESULT_SCHEMA,
    },
    {
        "name": "check_welder_work_coverage",
        "capability": "判断焊工资格项目是否覆盖实际焊接方法、材料类别、位置、壁厚和管径。",
        "inputSchema": {"qualificationCodes": ["string"], "workItems": ["object"]},
        "outputSchema": RESULT_SCHEMA,
    },
    {
        "name": "check_pressure_gauge_requirements",
        "capability": "检查耐压试验压力表数量、检定有效期、精度、量程、表盘直径记录和最高点安装。",
        "inputSchema": {
            "gauges": ["object"],
            "maxTestPressure": "number",
            "testDate": "date",
            "medium": "string",
            "mediumTemperature": "number",
            "ambientTemperature": "number",
        },
        "outputSchema": RESULT_SCHEMA,
    },
    {
        "name": "check_pressure_test_parameters",
        "capability": "检查液压或气压试验的最低/最高压力、温度许用应力比、保压、气压分级升压和结果。",
        "inputSchema": {
            "method": "liquid|gas",
            "designPressure": "number",
            "testPressure": "number",
            "holdMinutes": "number",
            "testResult": "string",
            "allowableStressAtTestTemperature": "number?",
            "allowableStressAtDesignTemperature": "number?",
            "maximumAllowableTestPressure": "number",
            "pneumaticYieldLimitPressure": "number?",
            "pressureSteps": ["object?"],
        },
        "outputSchema": RESULT_SCHEMA,
    },
    {
        "name": "check_pressure_test_report_consistency",
        "capability": "核对耐压试验报告、试验方案和现场记录的关键参数及结论。",
        "inputSchema": {"report": "object", "observed": "object", "tolerance": "number?"},
        "outputSchema": RESULT_SCHEMA,
    },
    {
        "name": "validate_evidence_grounding",
        "capability": "校验结论事实是否具有页码、坐标、原文和足够置信度的证据引用。",
        "inputSchema": {"facts": ["object"], "evidenceRefs": ["object"], "minConfidence": "number?"},
        "outputSchema": "evidence-gate-result-v1",
    },
]


DETERMINISTIC_TOOL_NAMES = {item["name"] for item in DETERMINISTIC_TOOL_DESCRIPTORS}


def dispatch_deterministic_tool(tool_name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    handlers: dict[str, Callable[[dict[str, Any]], dict[str, Any]]] = {
        "check_all_equal": check_all_equal,
        "check_date_covers": check_date_covers,
        "check_certificate_validity": check_certificate_validity,
        "check_design_license_scope": check_design_license_scope,
        "decode_welder_qualification": decode_welder_qualification,
        "check_welder_work_coverage": check_welder_work_coverage,
        "check_pressure_gauge_requirements": check_pressure_gauge_requirements,
        "check_pressure_test_parameters": check_pressure_test_parameters,
        "check_pressure_test_report_consistency": check_pressure_test_report_consistency,
        "validate_evidence_grounding": validate_evidence_grounding,
    }
    return handlers[tool_name](arguments)


def check_all_equal(arguments: dict[str, Any]) -> dict[str, Any]:
    values = [item for item in arguments.get("values") or [] if isinstance(item, dict)]
    normalizer = str(arguments.get("normalizer") or "text")
    usable = [item for item in values if item.get("value") not in {None, ""}]
    try:
        required_count = int(arguments.get("requiredCount") or 2)
    except (TypeError, ValueError):
        required_count = 2
    if len(usable) < max(2, required_count):
        # 一致性核对至少要两个值。只拿到一个时说明另一侧的事实没抽出来——
        # 报「证据不足」而不说少了谁，监检没法知道该去补哪份资料。
        return result(
            "check_all_equal",
            "evidence_insufficient",
            facts={
                "values": usable,
                "reason": "fewer_than_two_comparable_values",
                "suppliedSources": [str(item.get("source") or "") for item in values],
                "missingSources": [str(item.get("source") or "") for item in values if item.get("value") in {None, ""}],
            },
            checks=[],
        )
    normalized = [normalize_value(item.get("value"), normalizer) for item in usable]
    passed = len(set(normalized)) == 1
    return result(
        "check_all_equal",
        "passed" if passed else "failed",
        facts={"values": usable, "normalizedValues": normalized},
        checks=[check("all_values_equal", passed, normalized[0], sorted(set(normalized)))],
    )


def check_date_covers(arguments: dict[str, Any]) -> dict[str, Any]:
    parsed = {key: parse_date(arguments.get(key)) for key in ("validFrom", "validUntil", "periodStart", "periodEnd")}
    required = ("validUntil", "periodStart", "periodEnd")
    if any(parsed[key] is None for key in required):
        # periodStart/periodEnd 来自项目的施工起止日期——生产里所有项目都是空的
        # （2026-09-11 实测）。不说缺哪一个，界面上就只有「证据不足」。
        return result(
            "check_date_covers",
            "evidence_insufficient",
            facts={
                **{key: value.isoformat() if value else None for key, value in parsed.items()},
                "reason": "_and_".join(key for key in required if parsed[key] is None) + "_missing",
            },
            checks=[],
        )
    starts_before = parsed["validFrom"] is None or parsed["validFrom"] <= parsed["periodStart"]
    ends_after = parsed["validUntil"] >= parsed["periodEnd"]
    output = result(
        "check_date_covers",
        "passed" if starts_before and ends_after else "failed",
        facts={key: value.isoformat() if value else None for key, value in parsed.items()},
        checks=[
            check("valid_from_covers_period_start", starts_before, parsed["validFrom"], parsed["periodStart"]),
            check("valid_until_covers_period_end", ends_after, parsed["validUntil"], parsed["periodEnd"]),
        ],
    )
    if output["result"] == "failed" and arguments.get("failureAction"):
        output["recommendedActions"] = [
            {
                "action": str(arguments["failureAction"]),
                "externalDocumentCreated": False,
            }
        ]
    return output


#: 证照核验失败时，按这个优先级把「哪条检查没过」翻成原子项的不通过原因。
#: 2026-09-13 线上审计：节点 1 的设计单位许可证只有 GB1/GB2/GC1、工程要 GC2，
#: 当时证照工具按代码完全相等误判 failed；界面又写了「缺少施工起止日期」。原因来自
#: `_outcome_reason`，它只认带 facts.reason 的工具，而本工具从来不报 reason，
#: 于是排在前面的日期工具赢了。监检第一眼读到的是错的那句。
_CERTIFICATE_FAILURE_REASONS: tuple[tuple[str, str], ...] = (
    ("holder_matches_registry", "certificate_holder_registry_mismatch"),
    ("holder_matches_project", "certificate_holder_project_mismatch"),
    ("scope_covers_required", "certificate_scope_not_covered"),
    ("valid_until_covers_period_end", "certificate_expires_before_period_end"),
    ("valid_from_covers_period_start", "certificate_issued_after_period_start"),
    ("not_expired_on_reference_date", "certificate_expired_on_reference_date"),
    ("valid_until_present", "certificate_valid_until_missing"),
    ("holder_present", "certificate_holder_missing"),
    ("scope_present", "certificate_scope_missing"),
)


def _certificate_failure_reason(checks: list[dict[str, Any]]) -> str:
    """没过的那条检查是什么，就报什么原因；一条都没挂就不报。"""
    failed = {str(item.get("code") or "").rsplit(":", 1)[-1] for item in checks if item.get("passed") is False}
    return next((reason for suffix, reason in _CERTIFICATE_FAILURE_REASONS if suffix in failed), "")


def check_certificate_validity(arguments: dict[str, Any]) -> dict[str, Any]:
    """证照/资格证有效性的确定性核验。

    - 有效期：有业务期间时要求 validFrom <= periodStart 且 validUntil >= periodEnd；
      项目没填施工起止时按 referenceDate（默认当日）判断是否已过期，并记 warning；
    - 主体一致：给了 expectedHolder 才比（去空白、去括号差异）；
    - 范围覆盖：给了 requiredScopes 才比；设计许可按已冻结的级别覆盖规则核验；
    - 一张证缺 validUntil → 该证 evidence_insufficient；没有任何证 → evidence_insufficient。
    多张证时：任一 failed → failed；否则任一 insufficient → evidence_insufficient；否则 passed。
    """
    scope_profile = str(arguments.get("scopeProfile") or "design-license-scope-cn-v1")
    if scope_profile not in {"design-license-scope-cn-v1", "design-license-scope-cn-v2"}:
        return result(
            "check_certificate_validity", "evidence_insufficient",
            facts={"reason": "unsupported_scope_profile", "scopeProfile": scope_profile},
            checks=[], rule_version="certificate-validity-cn-v2",
        )
    certificates = [item for item in arguments.get("certificates") or [] if isinstance(item, dict)]
    period_start = parse_date(arguments.get("periodStart"))
    period_end = parse_date(arguments.get("periodEnd"))
    reference = parse_date(arguments.get("referenceDate")) or business_today()
    # 没有施工期、又没有调用方指定的核验日期时，才是拿「今天」兜底
    reference_is_fallback = period_end is None and (
        not arguments.get("referenceDate") or arguments.get("referenceDateSource") == "business_today"
    )
    expired_without_period_policy = str(arguments.get("expiredWithoutPeriodPolicy") or "evidence_insufficient")
    if expired_without_period_policy not in {"evidence_insufficient", "human_review_required", "failed"}:
        expired_without_period_policy = "evidence_insufficient"
    expected_holder = _norm_holder(arguments.get("expectedHolder"))
    required_scopes = {normalize_grade(item) for item in arguments.get("requiredScopes") or [] if item}
    warnings: list[str] = []
    if period_end is None:
        warnings.append("construction_period_missing_using_reference_date")
    per_certificate: list[dict[str, Any]] = []
    checks: list[dict[str, Any]] = []
    statuses: list[str] = []
    for index, cert in enumerate(certificates):
        label = str(cert.get("certificateNo") or cert.get("holder") or cert.get("fileName") or f"#{index + 1}")
        cert_checks: list[dict[str, Any]] = []
        status = "passed"
        valid_until = parse_date(cert.get("validUntil"))
        valid_from = parse_date(cert.get("validFrom"))
        if valid_until is None:
            status = "evidence_insufficient"
            cert_checks.append(check(f"{label}:valid_until_present", False, None, "present"))
        elif valid_from is not None and valid_until < valid_from:
            # 截止早于起始是读错了（2026-09-25：储磊资格证读成 2023-11-01 至 2021-11-30），
            # 拿读错的日期判「已过期」就是把 OCR 错误说成不符合。交人工，不判日期覆盖。
            status = "evidence_insufficient"
            cert_checks.append(
                check(f"{label}:validity_dates_consistent", False, valid_until.isoformat(), f">= {valid_from.isoformat()}")
            )
        else:
            end_target = period_end or reference
            covers_end = valid_until >= end_target
            cert_checks.append(
                check(f"{label}:valid_until_covers_period_end" if period_end else f"{label}:not_expired_on_reference_date",
                      covers_end, valid_until.isoformat(), end_target.isoformat())
            )
            if not covers_end:
                # 没有施工期时只能拿「今天」兜底：今天过期不等于施工期间无效，交人工而不判不符合
                # （2026-09-25 业务确认：ECD202 未填施工期，任志国资格证按当日判成了不符合）。
                # 调用方明确给了核验日期（独立核验服务）照常判。
                # 怎么判是院级口径开关（libs/review_policies，certificate_expired_without_construction_period），
                # 默认证据不足；选项里没有「符合」。
                status = expired_without_period_policy if reference_is_fallback else "failed"
            if period_start is not None and valid_from is not None:
                covers_start = valid_from <= period_start
                cert_checks.append(check(f"{label}:valid_from_covers_period_start", covers_start, valid_from.isoformat(), period_start.isoformat()))
                if not covers_start:
                    status = "failed"
        if expected_holder:
            actual_holder = _norm_holder(cert.get("holder"))
            if not actual_holder:
                cert_checks.append(check(f"{label}:holder_present", False, None, "present"))
                if status == "passed":
                    status = "evidence_insufficient"
            else:
                same = actual_holder == expected_holder or actual_holder in expected_holder or expected_holder in actual_holder
                cert_checks.append(check(f"{label}:holder_matches_project", same, cert.get("holder"), arguments.get("expectedHolder")))
                if not same:
                    status = "failed"
        accepted_scopes: dict[str, frozenset[str]] = {}
        if required_scopes:
            scopes = {normalize_grade(item) for item in cert.get("scopes") or [] if item}
            certificate_type = str(cert.get("certificateType") or arguments.get("certificateType") or "")
            accepted_scopes = {
                grade: _design_license_accepted_scopes(grade, scope_profile) if certificate_type == "design_license" else frozenset({grade})
                for grade in required_scopes
            }
            missing = sorted(grade for grade, accepted in accepted_scopes.items() if not scopes.intersection(accepted))
            if not scopes:
                cert_checks.append(check(f"{label}:scope_present", False, None, sorted(required_scopes)))
                if status == "passed":
                    status = "evidence_insufficient"
            else:
                cert_checks.append(check(f"{label}:scope_covers_required", not missing, sorted(scopes), sorted(required_scopes)))
                if missing:
                    status = "failed"
        # 人证不符不能判「核验通过」：check_certificate_validity 只看有效期与范围，
        # 平台按证件号查到的是另一个人时它照样给通过——界面上就出现「与平台登记不一致」
        # 配「核验通过」的自相矛盾（2026-09-13 用户截图）。这是判定问题，不是显示问题。
        verification = cert.get("platformVerification") if isinstance(cert.get("platformVerification"), dict) else {}
        if cert.get("holderFieldRejected"):
            if status == "passed":
                status = "evidence_insufficient"
            cert_checks.append(check(f"{label}:holder_ocr_reliable", False, cert.get("holderFieldRejected"), "单位名称"))
        if verification.get("outcome") == "verified_mismatch":
            status = "evidence_insufficient"
            # 单位证书走的是 r12_registry，登记名字段叫 registryOrganizationName；
            # 只读 registryHolder 的话，界面上「与平台登记一致」这条的实际值是空的
            # ——看起来像「平台查不到」，其实是「平台登记的是另一家单位」
            # （2026-09-13 线上审计：P-2026-ECD202 节点 3 的 TS7310417-2026）。
            registry_holder = verification.get("registryHolder") or verification.get("registryOrganizationName")
            cert_checks.append(
                check(f"{label}:holder_matches_registry", False, registry_holder, cert.get("holder"))
            )
        for field in ("certificateNo", "issuer"):
            if not cert.get(field):
                warnings.append(f"{field}_missing:{label}")
        checks.extend(cert_checks)
        statuses.append(status)
        per_certificate.append(
            {
                "label": label,
                "certificateType": cert.get("certificateType") or arguments.get("certificateType"),
                "holder": cert.get("holder"),
                "certificateNo": cert.get("certificateNo"),
                "issuer": cert.get("issuer"),
                "validFrom": valid_from.isoformat() if valid_from else None,
                "validUntil": valid_until.isoformat() if valid_until else None,
                "scopes": list(cert.get("scopes") or []),
                "acceptedScopesByRequired": {grade: sorted(accepted) for grade, accepted in accepted_scopes.items()},
                "result": status,
                "checks": cert_checks,
                # 公示平台查了没有、查到没有——原来只留在事实里，界面上完全看不到
                # （2026-09-12 用户实测反馈）。核验卡要显示它，所以带出来。
                "platformVerification": cert.get("platformVerification"),
                "evidenceRefs": list(cert.get("evidence") or []),
            }
        )
    if not certificates:
        overall = "evidence_insufficient"
        warnings.append("no_certificate_extracted")
    elif "failed" in statuses:
        overall = "failed"
    elif "evidence_insufficient" in statuses:
        overall = "evidence_insufficient"
    elif "human_review_required" in statuses:
        # 院级口径选「需人工确认」时会出现；原来没有这一档，会落到「符合」
        overall = "human_review_required"
    else:
        overall = "passed"
    output = result(
        "check_certificate_validity",
        overall,
        facts={
            "certificateType": arguments.get("certificateType"),
            "certificateCount": len(certificates),
            # 原子项的「为什么不是通过」要说中的是这一条，不是别的工具顺手报的那句。
            **({"reason": _certificate_failure_reason(checks)} if _certificate_failure_reason(checks) else {}),
            "periodStart": period_start.isoformat() if period_start else None,
            "periodEnd": period_end.isoformat() if period_end else None,
            "referenceDate": reference.isoformat(),
            "expectedHolder": arguments.get("expectedHolder"),
            "requiredScopes": sorted(required_scopes),
            "scopeProfile": scope_profile,
            "certificates": per_certificate,
            **({"policyApplied": {"certificate_expired_without_construction_period": expired_without_period_policy}}
               if reference_is_fallback else {}),
        },
        checks=checks,
        rule_version="certificate-validity-cn-v3" if scope_profile == "design-license-scope-cn-v2" else "certificate-validity-cn-v2",
    )
    if warnings:
        output["warnings"] = list(dict.fromkeys(warnings))
    return output


def _norm_holder(value: Any) -> str:
    text = str(value or "")
    text = re.sub(r"[\s（）()·•\-—–]", "", text)
    return text.strip().lower()


def check_design_license_scope(arguments: dict[str, Any]) -> dict[str, Any]:
    scope_profile = str(arguments.get("scopeProfile") or "design-license-scope-cn-v1")
    if scope_profile not in {"design-license-scope-cn-v1", "design-license-scope-cn-v2"}:
        return result(
            "check_design_license_scope", "evidence_insufficient",
            facts={"reason": "unsupported_scope_profile", "scopeProfile": scope_profile},
            checks=[], rule_version="design-license-scope-cn-v1",
        )
    scopes = {normalize_grade(item) for item in arguments.get("licenseScopes") or [] if item}
    required = {normalize_grade(item) for item in arguments.get("requiredPipelineGrades") or [] if item}
    if not scopes or not required:
        # 说清楚缺哪一半。不说的话界面上只剩「证据不足」三个字：
        # 2026-09-11 全节点扫描，192 项证据不足里 94 项是这种一声不吭的 checkCount=0。
        missing = [name for name, present in (("license_scopes", scopes), ("required_pipeline_grades", required)) if not present]
        return result(
            "check_design_license_scope",
            "evidence_insufficient",
            facts={
                "licenseScopes": sorted(scopes),
                "requiredPipelineGrades": sorted(required),
                "scopeProfile": scope_profile,
                "reason": "_and_".join(missing) + "_missing",
            },
            checks=[],
            rule_version=scope_profile,
        )
    checks = []
    for grade in sorted(required):
        allowed = _design_license_accepted_scopes(grade, scope_profile)
        checks.append(check(f"scope_covers_{grade}", bool(scopes & allowed), sorted(scopes), sorted(allowed)))
    passed = all(item["passed"] for item in checks)
    return result(
        "check_design_license_scope",
        "passed" if passed else "failed",
        facts={"licenseScopes": sorted(scopes), "requiredPipelineGrades": sorted(required), "scopeProfile": scope_profile},
        checks=checks,
        rule_version=scope_profile,
    )


def _design_license_accepted_scopes(required_grade: str, scope_profile: str) -> frozenset[str]:
    """按 R01 冻结版本解释许可范围；v2 加入 GCD 对 GC2 的覆盖。

    市监总局 2021 年许可目录「注一」明确 GC1、GCD 覆盖 GC2：
    https://www.samr.gov.cn/tzsbj/dtzb/gzdt/art/2021/art_ab36c6d55fde4d7daf8264578997607e.html
    """
    if required_grade != "GC2":
        return frozenset({required_grade})
    accepted = {"GC1", "GC2"}
    if scope_profile == "design-license-scope-cn-v2":
        accepted.add("GCD")
    return frozenset(accepted)


def decode_welder_qualification(arguments: dict[str, Any]) -> dict[str, Any]:
    codes = [str(item).strip() for item in arguments.get("qualificationCodes") or [] if str(item).strip()]
    decoded = [decode_welder_code(item) for item in codes]
    valid = [item for item in decoded if item.get("parseStatus") == "parsed"]
    rule_version, _ = welder_rule_version(arguments)
    return result(
        "decode_welder_qualification",
        "passed" if codes and len(valid) == len(codes) else "evidence_insufficient",
        facts={"qualificationCodes": codes, "decodedItems": decoded},
        checks=[check("all_codes_decoded", bool(codes) and len(valid) == len(codes), len(valid), len(codes))],
        rule_version=rule_version,
    )


def check_welder_work_coverage(arguments: dict[str, Any]) -> dict[str, Any]:
    rule_version, _ = welder_rule_version(arguments)
    certificates = [item for item in arguments.get("certificates") or [] if isinstance(item, dict)]
    codes = [str(code) for code in arguments.get("qualificationCodes") or []]
    decoded = [decode_welder_code(code) for code in codes] if not certificates else []
    for certificate in certificates:
        for code in certificate.get("qualificationCodes") or certificate.get("qualifiedItems") or []:
            if isinstance(code, dict):
                continue
            item = decode_welder_code(str(code))
            item["certificateNo"] = certificate.get("welderCertificateNo") or certificate.get("certificateNo")
            item["welderName"] = certificate.get("welderName") or certificate.get("name")
            decoded.append(item)
    decoded.extend(item for item in arguments.get("qualifiedItems") or [] if isinstance(item, dict))
    decoded.extend(item for certificate in certificates for item in certificate.get("qualifiedItems") or [] if isinstance(item, dict))
    qualifications = [item for item in decoded if item.get("parseStatus", "parsed") == "parsed"]
    work_items = [item for item in arguments.get("workItems") or [] if isinstance(item, dict)]
    if not qualifications or not work_items:
        # 说清楚缺哪边。原来这里不给 reason，界面上只剩「证据不足」三个字，
        # 2026-09-11 归因时 130 项里有 85 项就是这么变成无法归因的。
        missing = []
        if not qualifications:
            missing.append("welder_qualifications")
        if not work_items:
            missing.append("welding_work_records")
        return result(
            "check_welder_work_coverage",
            "evidence_insufficient",
            facts={"qualifications": qualifications, "workItems": work_items, "reason": "_and_".join(missing) + "_missing"},
            checks=[],
            rule_version=rule_version,
        )
    work_checks = []
    certificate_failed = False
    certificate_incomplete = False
    work_date = parse_date(arguments.get("workDate") or arguments.get("reviewDate"))
    for index, certificate in enumerate(certificates, 1):
        valid_until = parse_date(certificate.get("validUntil"))
        valid_from = parse_date(certificate.get("validFrom"))
        identity = certificate.get("personIdentityMatched")
        source_verified = certificate.get("originalSeen") is True or certificate.get("verifiedCopy") is True
        if work_date is None or valid_until is None or identity is None or not source_verified:
            certificate_incomplete = True
        if work_date and (valid_until and valid_until < work_date or valid_from and valid_from > work_date) or identity is False:
            certificate_failed = True
        work_checks.extend(
            [
                check(f"certificate_{index}_valid_on_work_date", work_date is not None and valid_until is not None and (valid_from is None or valid_from <= work_date) and valid_until >= work_date, {"validFrom": valid_from, "validUntil": valid_until}, work_date),
                check(f"certificate_{index}_person_identity_matches", identity is True, identity, True),
                check(f"certificate_{index}_original_or_verified_copy", source_verified, source_verified, True),
            ]
        )
    undecidable_work: list[int] = []
    coverage_checks: list[dict[str, Any]] = []
    for index, work in enumerate(work_items, 1):
        outcomes = [qualification_coverage_outcome(item, work, rule_version=rule_version) for item in qualifications]
        matched = [item for item, outcome in zip(qualifications, outcomes, strict=True) if outcome == welder_coverage.COVERED]
        # 一道焊口只要有一张证明确覆盖就算覆盖；一张都不覆盖、却有证「说不准」时，
        # 说不准——把牌号认不出来当成焊工超范围作业，是在冤枉人。
        if not matched and welder_coverage.UNDECIDABLE in outcomes:
            undecidable_work.append(index)
            continue
        coverage_checks.append(check(f"work_item_{index}_covered", bool(matched), work, [item.get("code") for item in matched]))
    work_checks.extend(coverage_checks)
    coverage_passed = all(item["passed"] for item in coverage_checks)
    status = (
        "failed"
        if certificate_failed or not coverage_passed
        else "evidence_insufficient"
        if certificate_incomplete or undecidable_work
        else "passed"
    )
    return result(
        "check_welder_work_coverage",
        status,
        facts={
            "qualifications": qualifications,
            "workItems": work_items,
            "certificates": certificates,
            "undecidableWorkItems": undecidable_work,
            "reason": "work_item_coverage_undecidable" if undecidable_work and not certificate_failed else None,
        },
        checks=work_checks,
        rule_version=rule_version,
    )


def check_pressure_gauge_requirements(arguments: dict[str, Any]) -> dict[str, Any]:
    gauges = [item for item in arguments.get("gauges") or [] if isinstance(item, dict)]
    max_pressure = decimal(arguments.get("maxTestPressure"))
    test_date = parse_date(arguments.get("testDate"))
    medium = str(arguments.get("medium") or "").strip()
    medium_temperature = decimal(arguments.get("mediumTemperature"))
    ambient_temperature = decimal(arguments.get("ambientTemperature"))
    if (
        max_pressure is None
        or max_pressure <= 0
        or test_date is None
        or not gauges
        or not medium
        or medium_temperature is None
        or ambient_temperature is None
    ):
        return result("check_pressure_gauge_requirements", "evidence_insufficient", facts=arguments, checks=[])
    checks = [
        check("gauge_count_at_least_two", len(gauges) >= 2, len(gauges), 2),
        check("at_least_one_gauge_at_highest_point", any(item.get("atHighestPoint") is True for item in gauges), [item.get("atHighestPoint") for item in gauges], True),
        check("test_medium_present", bool(medium), medium, "required"),
        check("medium_temperature_present", medium_temperature is not None, medium_temperature, "required"),
        check("ambient_temperature_present", ambient_temperature is not None, ambient_temperature, "required"),
    ]
    allowed_media = {normalize_value(item, "text") for item in arguments.get("allowedMedia") or [] if item}
    if allowed_media:
        checks.append(check("test_medium_allowed", normalize_value(medium, "text") in allowed_media, medium, sorted(allowed_media)))
    min_medium_temperature = decimal(arguments.get("minMediumTemperature"))
    if min_medium_temperature is not None:
        checks.append(check("medium_temperature_minimum", medium_temperature >= min_medium_temperature, medium_temperature, min_medium_temperature))
    min_ambient_temperature = decimal(arguments.get("minAmbientTemperature"))
    if min_ambient_temperature is not None:
        checks.append(check("ambient_temperature_minimum", ambient_temperature >= min_ambient_temperature, ambient_temperature, min_ambient_temperature))
    for index, gauge in enumerate(gauges, 1):
        valid_until = parse_date(gauge.get("validUntil"))
        accuracy = decimal(gauge.get("accuracyClass"))
        range_max = decimal(gauge.get("rangeMax"))
        dial_diameter = decimal(gauge.get("dialDiameter"))
        ratio = range_max / max_pressure if range_max is not None else None
        checks.extend(
            [
                check(f"gauge_{index}_calibration_valid", valid_until is not None and valid_until >= test_date, valid_until, test_date),
                check(f"gauge_{index}_accuracy", accuracy is not None and accuracy <= Decimal("1.6"), accuracy, "<=1.6"),
                check(f"gauge_{index}_dial_diameter_recorded", dial_diameter is not None and dial_diameter > 0, dial_diameter, "recorded_positive_value"),
                check(
                    f"gauge_{index}_range_ratio",
                    ratio is not None and Decimal("1.5") <= ratio <= Decimal(2),
                    ratio,
                    "1.5..2.0",
                ),
            ]
        )
    # 栏位没读到（actual 为 None）只能说证据不足；只有读到了而且不合要求才是不符合
    unread = [item for item in checks if not item["passed"] and item["actual"] is None]
    if any(item.get("atHighestPoint") is None for item in gauges) and not any(item.get("atHighestPoint") is True for item in gauges):
        unread.extend(item for item in checks if item["code"] == "at_least_one_gauge_at_highest_point")
    violated = [item for item in checks if not item["passed"] and item not in unread]
    return result(
        "check_pressure_gauge_requirements",
        "failed" if violated else "evidence_insufficient" if unread else "passed",
        facts={
            "gauges": gauges,
            "maxTestPressure": max_pressure,
            "testDate": test_date,
            "medium": medium,
            "mediumTemperature": medium_temperature,
            "ambientTemperature": ambient_temperature,
        },
        checks=checks,
        rule_version="pressure-gauge-requirements-v1",
    )


def check_pressure_test_parameters(arguments: dict[str, Any]) -> dict[str, Any]:
    method = str(arguments.get("method") or "").strip().lower()
    design_pressure = decimal(arguments.get("designPressure"))
    test_pressure = decimal(arguments.get("testPressure"))
    hold_minutes = decimal(arguments.get("holdMinutes"))
    test_result = str(arguments.get("testResult") or "").strip().lower()
    maximum_allowable = decimal(arguments.get("maximumAllowableTestPressure"))
    if (
        method not in {"liquid", "gas"}
        or None in {design_pressure, test_pressure, hold_minutes, maximum_allowable}
        or design_pressure <= 0
        or test_pressure <= 0
        or maximum_allowable <= 0
        or not test_result
    ):
        return result("check_pressure_test_parameters", "evidence_insufficient", facts=arguments, checks=[])
    checks = [check("test_pressure_within_component_limit", test_pressure <= maximum_allowable, test_pressure, maximum_allowable)]
    if method == "liquid":
        stress_at_test = decimal(arguments.get("allowableStressAtTestTemperature"))
        stress_at_design = decimal(arguments.get("allowableStressAtDesignTemperature"))
        if stress_at_test is None or stress_at_design is None or stress_at_test <= 0 or stress_at_design <= 0:
            return result(
                "check_pressure_test_parameters",
                "evidence_insufficient",
                facts=arguments,
                checks=[],
                rule_version="pressure-test-parameters-gbt20801-v2",
            )
        required_pressure = Decimal("1.5") * design_pressure * stress_at_test / stress_at_design
        checks.append(check("liquid_minimum_test_pressure", test_pressure >= required_pressure, test_pressure, required_pressure))
    else:
        yield_limit_pressure = decimal(arguments.get("pneumaticYieldLimitPressure"))
        pressure_steps = [item for item in arguments.get("pressureSteps") or [] if isinstance(item, dict)]
        if yield_limit_pressure is None or yield_limit_pressure <= 0 or not pressure_steps:
            return result(
                "check_pressure_test_parameters",
                "evidence_insufficient",
                facts=arguments,
                checks=[],
                rule_version="pressure-test-parameters-gbt20801-v2",
            )
        upper_limit = min(design_pressure * Decimal("1.33"), yield_limit_pressure, maximum_allowable)
        checks.extend(
            [
                check("gas_minimum_test_pressure", test_pressure >= design_pressure * Decimal("1.1"), test_pressure, design_pressure * Decimal("1.1")),
                check("gas_maximum_test_pressure", test_pressure <= upper_limit, test_pressure, upper_limit),
                *pneumatic_step_checks(pressure_steps, test_pressure),
            ]
        )
    checks.extend(
        [
            check("pressure_hold_at_least_10_minutes", hold_minutes >= Decimal(10), hold_minutes, 10),
            check("test_result_accepted", test_result in {"passed", "qualified", "合格", "无泄漏", "no_leak"}, test_result, "accepted"),
        ]
    )
    return result(
        "check_pressure_test_parameters",
        "passed" if all(item["passed"] for item in checks) else "failed",
        facts={
            "method": method,
            "designPressure": design_pressure,
            "testPressure": test_pressure,
            "holdMinutes": hold_minutes,
            "testResult": test_result,
        },
        checks=checks,
        rule_version="pressure-test-parameters-gbt20801-v2",
    )


def pneumatic_step_checks(steps: list[dict[str, Any]], test_pressure: Decimal) -> list[dict[str, Any]]:
    parsed = [(decimal(item.get("pressure")), decimal(item.get("holdMinutes"))) for item in steps]
    if any(pressure is None or hold is None for pressure, hold in parsed):
        return [check("gas_pressure_steps_complete", False, steps, "pressure+holdMinutes")]
    pressures = [pressure for pressure, _ in parsed]
    checks = [
        check("gas_first_step_50_percent", abs(pressures[0] - test_pressure * Decimal("0.5")) <= test_pressure * Decimal("0.01"), pressures[0], test_pressure * Decimal("0.5")),
        check("gas_first_step_hold_at_least_3_minutes", parsed[0][1] >= Decimal(3), parsed[0][1], 3),
        check("gas_last_step_reaches_test_pressure", abs(pressures[-1] - test_pressure) <= test_pressure * Decimal("0.001"), pressures[-1], test_pressure),
    ]
    for index, ((previous, _), (current, hold)) in enumerate(zip(parsed, parsed[1:]), 2):
        increment = (current - previous) / test_pressure
        checks.extend(
            [
                check(f"gas_step_{index}_increasing", current > previous, current, f">{previous}"),
                check(f"gas_step_{index}_increment_at_most_10_percent", increment <= Decimal("0.101"), increment, "<=0.10"),
                check(f"gas_step_{index}_hold_at_least_3_minutes", hold >= Decimal(3), hold, 3),
            ]
        )
    return checks


def check_pressure_test_report_consistency(arguments: dict[str, Any]) -> dict[str, Any]:
    report = arguments.get("report") if isinstance(arguments.get("report"), dict) else {}
    observed = arguments.get("observed") if isinstance(arguments.get("observed"), dict) else {}
    tolerance = decimal(arguments.get("tolerance")) or Decimal("0.001")
    required_fields = ("standardRef", "method", "testPressure", "holdMinutes", "testResult")
    if any(report.get(key) in {None, ""} for key in required_fields):
        return result(
            "check_pressure_test_report_consistency",
            "evidence_insufficient",
            facts={"report": report, "observed": observed},
            checks=[],
        )
    checks = [check("report_standard_present", bool(str(report.get("standardRef")).strip()), report.get("standardRef"), "required")]
    normalized_result = normalize_value(report.get("testResult"), "text")
    checks.append(
        check(
            "report_result_accepted",
            normalized_result in {"passed", "qualified", "合格", "无泄漏", "no_leak"},
            normalized_result,
            "accepted",
        )
    )
    for key in ("method", "testPressure", "holdMinutes", "testResult"):
        if observed.get(key) in {None, ""}:
            continue
        if key in {"testPressure", "holdMinutes"}:
            left, right = decimal(report.get(key)), decimal(observed.get(key))
            equal = left is not None and right is not None and abs(left - right) <= tolerance
        else:
            left, right = normalize_value(report.get(key), "text"), normalize_value(observed.get(key), "text")
            equal = left == right
        checks.append(check(f"report_{key}_matches", equal, left, right))
    return result(
        "check_pressure_test_report_consistency",
        "passed" if all(item["passed"] for item in checks) else "failed",
        facts={"report": report, "observed": observed, "tolerance": tolerance},
        checks=checks,
        rule_version="pressure-test-report-consistency-v1",
    )


_CORROBORATION_BASES = frozenset({"platform_registry_match", "consistent_locations"})


def _corroboration_basis(fact: dict[str, Any]) -> str | None:
    corroboration = fact.get("corroboration")
    if not isinstance(corroboration, dict):
        return None
    basis = corroboration.get("basis")
    if basis == "consistent_locations" and int(corroboration.get("locationCount") or 0) < 2:
        return None
    return basis if basis in _CORROBORATION_BASES else None


def validate_evidence_grounding(arguments: dict[str, Any]) -> dict[str, Any]:
    facts = [item for item in arguments.get("facts") or [] if isinstance(item, dict)]
    refs = [item for item in arguments.get("evidenceRefs") or [] if isinstance(item, dict)]
    minimum = decimal(arguments.get("minConfidence")) or Decimal("0.75")
    ref_ids = {str(item.get("evidenceRefId") or item.get("id")) for item in refs if item.get("evidenceRefId") or item.get("id")}
    checks = []
    unscored: list[int] = []
    corroborated_facts: list[int] = []
    for index, fact in enumerate(facts, 1):
        fact_refs = {str(item) for item in fact.get("evidenceRefIds") or []}
        confidence = decimal(fact.get("confidence"))
        located = bool(fact_refs) and fact_refs <= ref_ids
        locator_complete = all(
            item.get("pageNo") is not None and (item.get("bbox") is not None or item.get("quotedText"))
            for item in refs
            if str(item.get("evidenceRefId") or item.get("id")) in fact_refs
        )
        # 「引擎不报置信度」不等于「置信度低」（口径见 libs/field_confidence.field_review_status）。
        # MinerU 的 VLM 通道逐片不给分，适配层写 0.0 并标 provider_confidence_unavailable；
        # 生产 59% 的字段走这条通道。原来这里拿 0.0 去比 0.75，一整份读对了的许可证
        # 每个事实都判「置信度不够」，证书节点从结构上就不可能通过。
        # 现在：没分的事实不按低分判掉，也不冒充有分——位置齐、引文在，就交人工判断。
        confidence_unavailable = bool(fact.get("confidenceUnavailable"))
        # 2026-11-03「有佐证才放行」：没分但有独立佐证（与平台登记值一致 / 多处读到同值）的事实
        # 不再交人工。佐证由事实构建方给（certificate_facts），门只认这两种依据。
        corroborated = confidence_unavailable and _corroboration_basis(fact) is not None
        if corroborated:
            corroborated_facts.append(index)
        elif confidence_unavailable:
            unscored.append(index)
        checks.extend(
            [
                check(f"fact_{index}_references_exist", located, sorted(fact_refs), sorted(ref_ids)),
                check(f"fact_{index}_locator_complete", located and locator_complete, fact_refs, "page+bbox|quotedText"),
                check(
                    f"fact_{index}_confidence",
                    confidence_unavailable or (confidence is not None and confidence >= minimum),
                    "unscored" if confidence_unavailable else confidence,
                    minimum,
                ),
                check(f"fact_{index}_not_conflicted", not bool(fact.get("conflicted")), fact.get("conflicted"), False),
            ]
        )
    if not facts or not refs or not all(item["passed"] for item in checks):
        status = "evidence_insufficient"
    elif unscored:
        status = "human_review_required"
    else:
        status = "passed"
    output = result(
        "validate_evidence_grounding",
        status,
        facts={
            "factCount": len(facts),
            "evidenceRefCount": len(refs),
            "minConfidence": minimum,
            "unscoredFacts": unscored,
            "corroboratedFacts": corroborated_facts,
            **({"reason": "provider_confidence_unavailable"} if status == "human_review_required" else {}),
        },
        checks=checks,
        output_schema="evidence-gate-result-v1",
    )
    # 每条事实连同它引用的证据回传：界面要把通过/不通过/需人工的依据都列出来，
    # 不只是没分的那几条。证据只带定位与引文（文件、页、引文、来源、分数），不带整段 OCR。
    refs_by_id = {str(item.get("evidenceRefId") or item.get("id")): item for item in refs}
    output["claimedFacts"] = [
        {
            **{key: fact.get(key) for key in ("factId", "label", "value", "documentVersionId", "factPath", "fields", "platformVerified") if key in fact},
            "scored": index not in unscored,
            **({"corroboration": fact["corroboration"]} if index in corroborated_facts else {}),
            "evidence": [
                {
                    "evidenceRefId": ref_id,
                    "documentVersionId": ref.get("documentVersionId"),
                    "documentId": ref.get("documentId"),
                    "fileName": ref.get("fileName"),
                    "pageNo": ref.get("pageNo"),
                    "quotedText": ref.get("quotedText"),
                    "source": ref.get("source"),
                    "confidence": ref.get("confidence"),
                    "confidenceUnavailable": bool(ref.get("confidenceUnavailable")),
                    "humanCorrected": bool(ref.get("humanCorrected")),
                }
                for ref_id in (str(item) for item in fact.get("evidenceRefIds") or [])
                for ref in (refs_by_id.get(ref_id),)
                if ref is not None
            ],
        }
        for index, fact in enumerate(facts, 1)
    ]
    return output


def decode_welder_code(code: str) -> dict[str, Any]:
    normalized = normalize_roman(unicodedata.normalize("NFKC", code)).replace("—", "-").replace("－", "-")
    parts = normalized.split("-")
    if len(parts) < 4 or "/" not in parts[3]:
        return {"code": code, "parseStatus": "unsupported", "reason": "unrecognized_code_shape"}
    thickness_code, diameter_code = parts[3].split("/", 1)
    thickness_value = decimal(re.sub(r"[^0-9.]", "", thickness_code))
    diameter_value = decimal(re.sub(r"[^0-9.]", "", diameter_code))
    if thickness_value is None or thickness_value <= 0 or diameter_value is None or diameter_value <= 0:
        return {"code": code, "parseStatus": "unsupported", "reason": "coverage_code_not_in_profile"}
    thickness = (Decimal(0), thickness_value * 2 if thickness_value < 12 else None)
    diameter = (
        diameter_value
        if diameter_value < 25
        else Decimal(25)
        if diameter_value < 76
        else Decimal(76),
        None,
    )
    position_raw = parts[2].upper()
    # (K) = 带衬垫（A4.2.5）。原来它留在位置串里，welding_position_code 会把
    # "6G(K)" 碾成 "6GK"，覆盖表查不到 → 带衬垫的证书一律判成不覆盖。
    backing = "(K)" in position_raw or "（K）" in position_raw
    decoded = {
        "code": code,
        "parseStatus": "parsed",
        "weldingMethod": parts[0].upper(),
        "materialCategory": parts[1].upper(),
        "position": position_raw.replace("(K)", "").replace("（K）", ""),
        "backing": backing,
        "thicknessMin": thickness[0],
        "thicknessMax": thickness[1],
        "diameterMin": diameter[0],
        "diameterMax": diameter[1],
        "fillerMetal": parts[4].upper() if len(parts) > 4 else None,
        "processFactors": [factor.upper() for item in parts[5:] for factor in item.split("/") if factor],
    }
    # 光看形状不够：OCR 会把 GTAW 读成 CTAF、Fef3J 读成 FefBJ，形状完好、内容全错。
    unknown = welder_coverage.unknown_code_segments(decoded)
    if unknown:
        decoded["parseStatus"] = "unsupported"
        decoded["reason"] = "code_segments_not_in_profile"
        decoded["unknownSegments"] = unknown
    return decoded


def qualification_covers_work(qualification: dict[str, Any], work: dict[str, Any], *, rule_version: str = welder_coverage.RULE_VERSION_2026) -> bool:
    """布尔视图：只有明确覆盖才算覆盖（说不准按不覆盖处理）。调用方要区分三态用下面那个。"""
    return qualification_coverage_outcome(qualification, work, rule_version=rule_version) == welder_coverage.COVERED


def qualification_coverage_outcome(qualification: dict[str, Any], work: dict[str, Any], *, rule_version: str = welder_coverage.RULE_VERSION_2026) -> str:
    qualification_certificate = normalize_value(qualification.get("certificateNo"), "text")
    work_certificate = normalize_value(work.get("welderCertificateNo") or work.get("certificateNo"), "text")
    # 人证不对号：这张证不是拿来比这道焊口的，不是「超范围」。
    if work_certificate and qualification_certificate and work_certificate != qualification_certificate:
        return welder_coverage.NOT_COVERED
    qualification_name = normalize_value(qualification.get("welderName"), "text")
    work_name = normalize_value(work.get("welderName"), "text")
    if work_name and qualification_name and work_name != qualification_name:
        return welder_coverage.NOT_COVERED
    if welding_method_code(qualification.get("weldingMethod")) != welding_method_code(work.get("weldingMethod")):
        return welder_coverage.NOT_COVERED
    profile = welder_coverage.profile_for_rule_version(rule_version)
    qualified_material = normalize_roman(str(qualification.get("materialCategory") or "")).upper()
    actual_material = normalize_roman(str(work.get("materialCategory") or material_category_for_grade(work.get("materialGrade")) or "")).upper()
    thickness = decimal(work.get("thickness"))
    diameter = decimal(work.get("diameter"))
    outcomes = [
        welder_coverage.material_covered(qualified_material, actual_material, profile),
        welder_coverage.position_covered(
            welding_position_code(qualification.get("position")),
            welding_position_code(work.get("position")),
            profile,
        ),
        welder_coverage.backing_covered(qualification.get("backing"), work.get("backing")),
        welder_coverage.filler_covered(
            normalize_value(qualification.get("fillerMetal"), "text").upper(),
            normalize_value(work.get("fillerMetal"), "text").upper(),
            profile,
        )
        if work.get("fillerMetal")
        else welder_coverage.COVERED,
        welder_coverage.process_factors_covered(
            {normalize_value(item, "text").upper() for item in qualification.get("processFactors") or []},
            {normalize_value(item, "text").upper() for item in work.get("processFactors") or []},
            qualified_material,
            profile,
        ),
    ]
    # 厚度、外径缺一个就量不了——这是资料没写，不是焊工超范围。
    if thickness is None or diameter is None:
        outcomes.append(welder_coverage.UNDECIDABLE)
    else:
        outcomes.append(
            welder_coverage.COVERED
            if within(thickness, decimal(qualification.get("thicknessMin")), decimal(qualification.get("thicknessMax")))
            and within(diameter, decimal(qualification.get("diameterMin")), decimal(qualification.get("diameterMax")))
            else welder_coverage.NOT_COVERED
        )
    return welder_coverage.combine(outcomes)


_ROMAN_CATEGORY_ASCII = {"FeⅠ": "FeI", "FeⅡ": "FeII", "FeⅢ": "FeIII", "FeⅣ": "FeIV"}


def material_category_for_grade(value: Any) -> str | None:
    """牌号 → 焊工证母材类别。先查 TSG Z6002-2026 表 A-2（regulatory_tables，OCR 预填待核），查不到再用旧的小表。"""
    from libs.regulatory_tables import welder_material_category

    category = welder_material_category(str(value or ""))
    if category:
        return _ROMAN_CATEGORY_ASCII.get(category, category)
    grade = re.sub(r"[^A-Z0-9]", "", str(value or "").upper())
    if grade in {"20", "10", "Q235B", "Q235C", "Q235D", "Q245R"}:
        return "FeI"
    if grade in {"16MN", "Q345R", "Q345B", "Q345C", "Q345D", "L245", "L290", "L360"}:
        return "FeII"
    return None


def welding_method_code(value: Any) -> str:
    text = normalize_value(value, "text").upper()
    aliases = {
        "钨极氩弧焊": "GTAW", "氩弧焊": "GTAW", "TIG": "GTAW",
        "焊条电弧焊": "SMAW", "手工电弧焊": "SMAW",
        "熔化极气体保护焊": "GMAW", "气体保护焊": "GMAW", "MIG": "GMAW", "MAG": "GMAW",
        # 2026 版把 GMAW（实心）与 FCAW（药芯）拆成两个方法代号，变更方法须重考。
        "药芯焊丝电弧焊": "FCAW", "药芯焊丝气体保护焊": "FCAW", "药芯焊丝气保焊": "FCAW", "药芯焊": "FCAW",
        "埋弧焊": "SAW", "等离子弧焊": "PAW",
    }
    return aliases.get(text, re.sub(r"[^A-Z0-9]", "", text))


def welding_position_code(value: Any) -> str:
    text = normalize_value(value, "text").upper()
    aliases = {
        "平焊": "1G", "横焊": "2G", "立焊": "3G", "仰焊": "4G",
        "水平固定": "5G", "45°固定": "6G", "45度固定": "6G", "全位置": "6G",
    }
    return aliases.get(text, re.sub(r"[^A-Z0-9]", "", text))


def welder_rule_version(arguments: dict[str, Any]) -> tuple[str, str | None]:
    """按施焊/审查日期选覆盖表版本。

    TSG Z6002-2026 自 2026-08-01 施行、2010 版同日废止；市监特设发〔2026〕85 号：
    有效期内的旧证继续有效，但**覆盖范围按新细则执行**——所以选版看的是作业日期，
    不是证书签发日期。

    2026-09-11 之前这里有一道 `ruleProfile2026Verified` 闸门，8 月 1 日后一律返回
    证据不足，节点 24/29 的焊工判定因此停用了四十天（生产实测 130 项证据不足里
    36 项出自这道闸门）。现在 2026 覆盖表已实装（welder_coverage），闸门撤销。
    """
    review_date = parse_date(arguments.get("reviewDate") or arguments.get("workDate")) or business_today()
    if review_date >= date(2026, 8, 1):
        return welder_coverage.RULE_VERSION_2026, None
    return welder_coverage.RULE_VERSION_2010, None


def within(value: Decimal, minimum: Decimal | None, maximum: Decimal | None) -> bool:
    return (minimum is None or value >= minimum) and (maximum is None or value <= maximum)


def normalize_value(value: Any, mode: str) -> str:
    text = unicodedata.normalize("NFKC", str(value or "")).strip().lower()
    if mode == "organization_name":
        return re.sub(r"[\s·,，。()（）\-]", "", text)
    return re.sub(r"\s+", " ", text)


def normalize_grade(value: Any) -> str:
    return re.sub(r"[^A-Z0-9]", "", str(value or "").upper())


def normalize_roman(value: str) -> str:
    return value.translate(str.maketrans({"Ⅰ": "I", "Ⅱ": "II", "Ⅲ": "III", "Ⅳ": "IV", "Ⅴ": "V", "Ⅵ": "VI"}))


def parse_date(value: Any) -> date | None:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = str(value or "").strip().replace("年", "-").replace("月", "-").replace("日", "").replace(".", "-").replace("/", "-")
    try:
        return date.fromisoformat(text)
    except ValueError:
        pass
    # 中文日期常不补零（2028-1-17）；fromisoformat 不认，这里补上
    match = re.fullmatch(r"\s*(\d{4})-(\d{1,2})-(\d{1,2})\s*", text)
    if not match:
        return None
    try:
        return date(int(match.group(1)), int(match.group(2)), int(match.group(3)))
    except ValueError:
        return None


def decimal(value: Any) -> Decimal | None:
    if value is None or value == "":
        return None
    try:
        return Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None


def check(code: str, passed: bool, actual: Any, expected: Any) -> dict[str, Any]:
    item = {"code": code, "passed": bool(passed), "actual": json_value(actual), "expected": json_value(expected)}
    # 业务口径：字段缺失（事实没抽到）不是「不符合」，而是「证据不足」。
    # expected == "present" 的检查项是存在性检查；未通过即为缺失，标记供聚合层区分。
    if not passed and expected == "present":
        item["missing"] = True
    return item


def result(
    tool_name: str,
    status: str,
    *,
    facts: dict[str, Any],
    checks: list[dict[str, Any]],
    rule_version: str = "common-deterministic-rules-v1",
    output_schema: str = RESULT_SCHEMA,
) -> dict[str, Any]:
    return {
        "toolName": tool_name,
        "toolVersion": "1.0.0",
        "outputSchema": output_schema,
        "status": "succeeded",
        "result": status,
        "ruleVersion": rule_version,
        "facts": json_value(facts),
        "checks": json_value(checks),
        "summary": {
            "checkCount": len(checks),
            "passedCount": sum(1 for item in checks if item.get("passed")),
            "failedCount": sum(1 for item in checks if not item.get("passed")),
        },
    }


def json_value(value: Any) -> Any:
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    if isinstance(value, dict):
        return {key: json_value(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [json_value(item) for item in value]
    return value
