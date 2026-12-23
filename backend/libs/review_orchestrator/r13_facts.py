from __future__ import annotations

import re
from typing import Any

from libs.review_input_data import latest_usable_selected_parses
from libs.review_orchestrator.r12_agent import extract_component_items, stable_payload_hash

R13_NODE_ID = 13


def build_r13_business_facts(state: dict[str, Any], review_run: dict[str, Any]) -> dict[str, Any]:
    design_items = extract_component_items(
        state,
        review_run,
        id_namespace="R13",
        include_certificate_items=False,
        design_only=True,
    )
    supervision_certificates: list[dict[str, Any]] = []
    type_test_reports: list[dict[str, Any]] = []
    requested = {str(item) for item in review_run.get("inputDocumentVersionIds") or []}
    for parse_result in latest_usable_selected_parses(state, review_run, requested):
        document_kind = _r13_document_kind(state, parse_result)
        if document_kind == "manufacturing_supervision_certificate":
            supervision_certificates.extend(_extract_supervision_certificates(state, parse_result))
        elif document_kind == "type_test_report":
            type_test_reports.extend(_extract_type_test_reports(state, parse_result))

    supervision_certificates = _unique_records(supervision_certificates, "certificateId")
    type_test_reports = _unique_records(type_test_reports, "scopeItemId")
    evidence_refs = _unique_evidence_refs(
        [
            *[item.get("evidence") for item in design_items],
            *[item.get("evidence") for item in supervision_certificates],
            *[item.get("evidence") for item in type_test_reports],
        ]
    )
    claimed_facts = []
    for fact_type, records, value_keys in (
        ("design_item", design_items, ("componentType", "specification")),
        ("supervision_certificate", supervision_certificates, ("certificateNo", "productName")),
        ("type_test_report", type_test_reports, ("reportNo", "productName")),
    ):
        for index, item in enumerate(records, 1):
            evidence = item.get("evidence") if isinstance(item.get("evidence"), dict) else {}
            evidence_id = evidence.get("evidenceRefId") or evidence.get("id")
            claimed_facts.append(
                {
                    "factId": f"r13-{fact_type}-{index}",
                    "value": next((item.get(key) for key in value_keys if _present(item.get(key))), None),
                    "documentVersionId": item.get("documentVersionId"),
                    "evidenceRefIds": [evidence_id] if evidence_id else [],
                    "confidence": evidence.get("confidence"),
                    "conflicted": bool(item.get("conflicted")),
                }
            )

    return {
        "r13": {
            "designItems": design_items,
            "supervisionCertificates": supervision_certificates,
            "typeTestReports": type_test_reports,
        },
        "judgment": {"claimedFacts": claimed_facts, "evidenceRefs": evidence_refs},
        "evidence": {
            "pageNo": [item.get("pageNo") for item in evidence_refs],
            "bboxOrQuotedText": [item.get("bbox") or item.get("quotedText") for item in evidence_refs],
            "ocrConfidence": [item.get("confidence") for item in evidence_refs],
            "conflictStatus": "no_conflict_detected" if claimed_facts and not any(item.get("conflicted") for item in claimed_facts) else "unknown",
        },
    }


def _extract_supervision_certificates(state: dict[str, Any], parse_result: dict[str, Any]) -> list[dict[str, Any]]:
    common, evidence_items = _common_document_fields(state, parse_result)
    rows = _business_rows(parse_result)
    records = rows or [{}]
    output = []
    for index, row in enumerate(records, 1):
        merged = {**common, **_normalized_business_row(row)}
        certificate_no = _value(
            merged,
            "certificateNo",
            "certificate_no",
            "supervisionCertificateNo",
            "监检证书编号",
            "证书编号",
        )
        product_name = _value(merged, "productName", "product_name", "componentType", "产品名称", "元件名称")
        record_key = {
            "documentVersionId": common["documentVersionId"],
            "certificateNo": certificate_no,
            "productName": product_name,
            "rowIndex": index if rows else None,
        }
        certificate_id = "R13SC-" + stable_payload_hash(record_key)[7:19].upper()
        evidence = _record_evidence(
            evidence_items,
            common["documentVersionId"],
            f"R13EV-{certificate_id.removeprefix('R13SC-')}",
            certificate_no or product_name or "制造监督检验证书",
            row=row if rows else None,
            fallback_page=common.get("pageNo") or 1,
        )
        output.append(
            {
                "certificateId": certificate_id,
                "certificateNo": certificate_no,
                "productName": product_name,
                "componentType": product_name,
                "manufacturerName": _value(merged, "manufacturerName", "manufacturer", "制造单位", "生产单位"),
                "specification": _value(merged, "specification", "specificationScope", "规格", "规格型号"),
                "material": _value(merged, "material", "materialGrade", "材料", "材质", "材料牌号"),
                "manufacturingProcess": _value(merged, "manufacturingProcess", "manufacturing_process", "process", "制造工艺"),
                "structure": _value(merged, "structure", "structureType", "结构", "结构型式"),
                "batchNo": _value(merged, "batchNo", "lotNo", "批号", "批次号", "炉批号"),
                "serialNo": _value(merged, "serialNo", "productSerialNo", "产品编号", "出厂编号", "序列号"),
                "conclusion": _value(merged, "conclusion", "inspectionConclusion", "监检结论", "检验结论"),
                "issueDate": _value(merged, "issueDate", "issue_date", "签发日期", "发证日期"),
                "supervisionOrganization": _value(merged, "supervisionOrganization", "supervision_organization", "inspectionOrganization", "监检机构", "检验机构"),
                "documentVersionId": common["documentVersionId"],
                "documentId": common.get("documentId"),
                "fileName": common.get("fileName"),
                "pageNo": evidence.get("pageNo"),
                "evidence": evidence,
            }
        )
    return output


def _extract_type_test_reports(state: dict[str, Any], parse_result: dict[str, Any]) -> list[dict[str, Any]]:
    common, evidence_items = _common_document_fields(state, parse_result)
    rows = _business_rows(parse_result)
    records = rows or [{}]
    output = []
    for index, row in enumerate(records, 1):
        merged = {**common, **_normalized_business_row(row)}
        report_no = _value(
            merged,
            "reportNo",
            "report_no",
            "certificateNo",
            "certificate_no",
            "型式试验报告编号",
            "型式试验证书编号",
            "报告编号",
            "证书编号",
        )
        product_name = _value(merged, "productName", "product_name", "componentType", "产品名称", "元件名称")
        scope_key = {
            "documentVersionId": common["documentVersionId"],
            "reportNo": report_no,
            "productName": product_name,
            "rowIndex": index if rows else None,
        }
        report_id = "R13TR-" + stable_payload_hash({"documentVersionId": common["documentVersionId"], "reportNo": report_no})[7:19].upper()
        scope_item_id = "R13SCOPE-" + stable_payload_hash(scope_key)[7:19].upper()
        evidence = _record_evidence(
            evidence_items,
            common["documentVersionId"],
            f"R13EV-{scope_item_id.removeprefix('R13SCOPE-')}",
            report_no or product_name or "型式试验",
            row=row if rows else None,
            fallback_page=common.get("pageNo") or 1,
        )
        output.append(
            {
                "reportId": report_id,
                "scopeItemId": scope_item_id,
                "reportNo": report_no,
                "certificateNo": _value(merged, "certificateNo", "certificate_no", "型式试验证书编号", "证书编号"),
                "productName": product_name,
                "componentType": product_name,
                "manufacturerName": _value(merged, "manufacturerName", "manufacturer", "制造单位", "申请单位", "委托单位"),
                "testOrganization": _value(merged, "testOrganization", "test_organization", "testOrg", "型式试验机构", "检验机构", "试验机构"),
                "specification": _value(merged, "specification", "规格", "规格型号"),
                "specificationScope": _value(merged, "specificationScope", "scopeDescription", "覆盖范围", "规格范围"),
                "material": _value(merged, "material", "materialGrade", "材料", "材质", "材料牌号"),
                "structure": _value(merged, "structure", "structureType", "结构", "结构型式"),
                "manufacturingProcess": _value(merged, "manufacturingProcess", "manufacturing_process", "process", "制造工艺", "工艺"),
                "nominalDiameterMinMM": _value(merged, "nominalDiameterMinMM", "nominal_diameter_min_mm", "diameterMinMM", "最小公称直径", "DN下限"),
                "nominalDiameterMaxMM": _value(merged, "nominalDiameterMaxMM", "nominal_diameter_max_mm", "diameterMaxMM", "最大公称直径", "DN上限"),
                "nominalPressureMinMPa": _value(merged, "nominalPressureMinMPa", "nominal_pressure_min_mpa", "pressureMinMPa", "最小公称压力", "PN下限"),
                "nominalPressureMaxMPa": _value(merged, "nominalPressureMaxMPa", "nominal_pressure_max_mpa", "pressureMaxMPa", "最大公称压力", "PN上限"),
                "conclusion": _value(merged, "conclusion", "testConclusion", "型式试验结论", "试验结论", "检验结论"),
                "status": _value(merged, "status", "certificateStatus", "证书状态"),
                "validFrom": _value(merged, "validFrom", "valid_from", "有效期起"),
                "validUntil": _value(merged, "validUntil", "valid_until", "有效期至"),
                "standardRef": _value(merged, "standardRef", "standardNo", "依据标准", "标准编号"),
                "documentVersionId": common["documentVersionId"],
                "documentId": common.get("documentId"),
                "fileName": common.get("fileName"),
                "pageNo": evidence.get("pageNo"),
                "evidence": evidence,
            }
        )
    return output


# 文档级「身份」字段不该是表头或整张表：按标签截文字时，表头那一行「证书编号」后面
# 截到的是其余栏目名（2026-09-23 本地快照 R16：证书编号＝「监督检验证书编号 产品质量证明书编号」，
# 生产厂家＝整张核查记录表），合并时还会压过表格行里正确的值。
_IDENTITY_KEYS = frozenset({
    "certificateNo", "certificate_no", "reportNo", "report_no", "productName", "product_name", "componentType",
    "manufacturerName", "manufacturer", "testOrganization", "batchNo", "batch_no", "serialNo", "specification",
    "specificationScope", "materialGrade", "material",
})
_COLUMN_WORDS = re.compile(r"编号|名称|规格|材质|厂家|批号|标准|炉号|牌号|件数|支数|重量|交货状态|抗拉强度|屈服强度|伸长率|尺寸公差")
_MARKUP = re.compile(r"</?\w+[^>]*>")


_NUMBER_KEYS = frozenset({"certificateNo", "certificate_no", "reportNo", "report_no", "batchNo", "batch_no", "serialNo"})


def _first_cell(value: Any, *, number: bool) -> str | None:
    """HTML 表格片段里常藏着真值（「</td><td>ST2026051706G002</td>…」）：取第一个非空单元格。

    只救编号类（要带数字、只含编号字符）：名称类分不清是值还是栏目名（「公称压力」），宁可不要。
    """
    text = str(value or "")
    if not number or not _MARKUP.search(text):
        return None
    cells = [cell.strip() for cell in _MARKUP.split(text) if cell.strip()]
    first = cells[0] if cells else ""
    if not first or len(first) > 60 or _COLUMN_WORDS.search(first):
        return None
    return first if re.search(r"\d", first) and re.fullmatch(r"[A-Za-z0-9\-—/.]+", first) else None


_OTHER_PARTY = re.compile(r"(?:需方|收货|订货|购货|使用|建设|施工|监理|检验|检测)(?:单位|方)?\s*[:：]")
_MANUFACTURER_KEYS = frozenset({"manufacturerName", "manufacturer"})


def _looks_like_table_text(value: Any) -> bool:
    text = str(value or "")
    return bool(_MARKUP.search(text)) or len(_COLUMN_WORDS.findall(text)) >= 2


def _common_document_fields(
    state: dict[str, Any],
    parse_result: dict[str, Any],
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    version_id = str(parse_result.get("documentVersionId") or "")
    items = [
        item
        for item in [*(parse_result.get("fields") or []), *(parse_result.get("fragments") or [])]
        if isinstance(item, dict)
    ]
    field_values: dict[str, Any] = {}
    for item in items:
        key = str(item.get("fieldCode") or item.get("key") or item.get("name") or "").strip()
        value = item.get("fieldValue") if _present(item.get("fieldValue")) else item.get("value")
        if key and _present(value):
            field_values[key] = _cell_value(value)
    text = "\n".join(_item_text(item) for item in items if _item_text(item))
    common: dict[str, Any] = {
        "documentVersionId": version_id,
        "documentId": parse_result.get("documentId") or document_id_for_version(state, version_id),
        "fileName": _file_name(state, version_id),
        "pageNo": _first_page(items),
        **field_values,
    }
    for labels in (
        ("证书编号", "报告编号", "certificateNo"),
        ("产品名称", "元件名称", "productName"),
        ("制造单位", "生产单位", "manufacturerName"),
        ("型式试验机构", "试验机构", "testOrganization"),
        ("检验结论", "试验结论", "conclusion"),
        ("规格范围", "覆盖范围", "specificationScope"),
        ("批号", "批次号", "batchNo"),
        ("产品编号", "出厂编号", "serialNo"),
    ):
        if not _value(common, labels[-1]):
            common[labels[-1]] = _labeled_value(text, labels[:-1])
    for key in [key for key in common if key in _IDENTITY_KEYS and _looks_like_table_text(common[key])]:
        salvaged = _first_cell(common[key], number=key in _NUMBER_KEYS)
        if salvaged:
            common[key] = salvaged
        else:
            common.pop(key)
    # 英文栏名当成了编号（7F7270 质保书：证书编号＝「Serial No.」）：编号里总要有数字
    for key in [key for key in common if key in _NUMBER_KEYS and not re.search(r"\d", str(common[key] or ""))]:
        common.pop(key)
    # 已落库的旧 OCR 字段里，「生产厂家」有时是需方单位这类别的当事方。
    for key in [key for key in common if key in _MANUFACTURER_KEYS and _OTHER_PARTY.search(str(common[key]))]:
        common.pop(key)
    return common, items


def _r13_document_kind(state: dict[str, Any], parse_result: dict[str, Any]) -> str | None:
    metadata = parse_result.get("metadata") if isinstance(parse_result.get("metadata"), dict) else {}
    version_id = str(parse_result.get("documentVersionId") or "")
    item_text = " ".join(
        _item_text(item)
        for item in [*(parse_result.get("fields") or []), *(parse_result.get("fragments") or [])]
        if isinstance(item, dict) and _item_text(item)
    )
    hints = " ".join(
        str(value or "")
        for value in (
            parse_result.get("profileId"),
            parse_result.get("documentType"),
            metadata.get("detectedProfileId"),
            _file_name(state, version_id),
            item_text[:4000],
        )
    )
    compact = _normalize(hints)
    if any(marker in compact for marker in ("manufacturingsupervisioncertificate", "制造监督检验证书", "压力管道元件制造监督检验证书")):
        return "manufacturing_supervision_certificate"
    if any(marker in compact for marker in ("typetestreport", "型式试验证书", "型式试验报告")):
        return "type_test_report"
    return None


def _business_rows(parse_result: dict[str, Any]) -> list[dict[str, Any]]:
    output: list[dict[str, Any]] = []
    for table in parse_result.get("tables") or []:
        if not isinstance(table, dict):
            continue
        rows = table.get("normalizedRows") or table.get("records") or []
        for row in rows if isinstance(rows, list) else []:
            if not isinstance(row, dict):
                continue
            if _value(row, "productName", "product_name", "componentType", "产品名称", "元件名称", "品名"):
                output.append(row)
    return output


# OCR 表格里的空模板行：「自 年 月至 年 月」「年 月 日」「批准日期」这类占位，
# 去掉数字与年月日之后什么都不剩，当成没抽到，别让它变成一条事实。
_PLACEHOLDER = re.compile(r"^[\s年月日自至（）()：:、,\-—/]*$")


def is_placeholder(value: Any) -> bool:
    text = str(value or "").strip()
    if not text:
        return True
    return bool(_PLACEHOLDER.fullmatch(re.sub(r"\d", "", text)))


# OCR 把表头读坏之后的列名：`BOM A_12`、`0.275`、`LP7103`、`Unnamed: 3`……
# 这些列名对监检没有任何意义（2026-09-13 用户实测节点 26：56 条事实全是这种）。
# 判据：列名里没有中文，且不是已知的业务英文列。
_KNOWN_ASCII_COLUMNS = frozenset({"dn", "pn", "nps", "sch", "id", "od", "no", "qty", "wps", "pqr"})
_HAS_CJK = re.compile(r"[\u4e00-\u9fff]")


def _meaningful_column(key: str) -> bool:
    name = str(key).strip()
    if not name or name in {"bbox", "polygon", "confidence", "pageNo"}:
        return False
    if _HAS_CJK.search(name):
        return True
    return name.lower().replace(" ", "") in _KNOWN_ASCII_COLUMNS


#: 表格抽取器给重名列自动编号：第一列叫 `X`，后面的叫 `X_2`、`X_3`……
_AUTO_NUMBERED_COLUMN = re.compile(r"_\d+$")


def _columns_are_auto_numbered(keys: list[str]) -> bool:
    """这一行的列名是不是「同一个名字自动编号」出来的——那样列名不含任何信息。

    2026-09-13 用户截图：焊接工艺评定 PDF 第 3 页的力学性能表，OCR 把表格标题格
    并进了每一个表头，于是七列全叫 `■拉伸试验 试验报告编号:BA2310077`、`…_2`、`…_3`。
    照「键：值」拼出来就是「■拉伸试验 试验报告编号:BA2310077_4：横截面积( $mm^2$ )」——
    键比值还长，而且七个键说的是同一件事。这种情况只给值。
    """
    if len(keys) < 2:
        return False
    return len({_AUTO_NUMBERED_COLUMN.sub("", key) for key in keys}) == 1


def _row_quote(row: dict[str, Any]) -> str:
    """表格行 → 「键：值 · 键：值」，只保留看得懂的列。

    原来这里是 json.dumps(row)，界面上就是一串
    `{"BOM A_12": "无缝钢管", "0.275": "0.8M"}`（2026-09-13 用户实测截图）。
    引文是给人读的：读不懂的列名不如不写，真要看原样就点开原件。
    """
    usable = [(str(key), str(value).strip()) for key, value in row.items()
              if _meaningful_column(key) and not is_placeholder(value)]
    if usable and not _columns_are_auto_numbered([key for key, _ in usable]):
        return " · ".join(f"{key}：{value}" for key, value in usable)[:800]
    if usable:
        # 列名是自动编号出来的重名列：只给值，值本身才是这一行的内容。
        return " · ".join(value for _, value in usable)[:400]
    # 整行都是认不出的列：给值本身，别把一串坏列名糊到界面上。
    values = [str(value).strip() for value in row.values() if not is_placeholder(value)]
    return " / ".join(values)[:200]


def _record_evidence(
    items: list[dict[str, Any]],
    version_id: str,
    evidence_id: str,
    query: Any,
    *,
    row: dict[str, Any] | None,
    fallback_page: int,
) -> dict[str, Any]:
    normalized_query = _normalize(query)
    ranked = sorted(
        items,
        key=lambda item: (normalized_query in _normalize(_item_text(item)), _confidence(item)),
        reverse=True,
    )
    primary = ranked[0] if ranked else {}
    quoted_text = _row_quote(row) if row else _item_text(primary)
    return {
        "id": evidence_id,
        "evidenceRefId": evidence_id,
        "documentVersionId": version_id,
        "pageNo": primary.get("pageNo") or fallback_page,
        "bbox": primary.get("bbox") or primary.get("polygon") or (row or {}).get("bbox") or (row or {}).get("polygon"),
        "quotedText": quoted_text,
        "confidence": _confidence(primary) or _confidence(row or {}),
    }


def _normalized_business_row(row: dict[str, Any]) -> dict[str, Any]:
    return {str(key): _cell_value(value) for key, value in row.items() if _present(_cell_value(value))}


def _unique_records(items: list[dict[str, Any]], key: str) -> list[dict[str, Any]]:
    output: dict[str, dict[str, Any]] = {}
    for item in items:
        identifier = str(item.get(key) or stable_payload_hash(item))
        output[identifier] = item
    return list(output.values())


def _unique_evidence_refs(items: list[Any]) -> list[dict[str, Any]]:
    output: dict[str, dict[str, Any]] = {}
    for item in items:
        if not isinstance(item, dict):
            continue
        identifier = str(item.get("evidenceRefId") or item.get("id") or "")
        if identifier:
            output[identifier] = item
    return list(output.values())


def _value(values: dict[str, Any], *keys: str) -> Any:
    normalized = {_normalize(key): value for key, value in values.items()}
    for key in keys:
        value = normalized.get(_normalize(key))
        if _present(value):
            return _cell_value(value)
    return None


def _cell_value(value: Any) -> Any:
    if isinstance(value, dict):
        for key in ("value", "fieldValue", "text", "rawValue"):
            if _present(value.get(key)):
                return value[key]
    return value


def _present(value: Any) -> bool:
    if value is None or value == "":
        return False
    if isinstance(value, (list, tuple, set, dict)):
        return bool(value)
    return True


def _labeled_value(text: str, labels: tuple[str, ...]) -> str | None:
    for line in text.splitlines():
        for label in labels:
            # 标签后面要跟冒号、空白、括号或「名称」；「制造单位有责任保证…」是句子，不是标签。
            if not re.search(rf"{re.escape(label)}(?=\s|[：:（(]|名称|全称)", line):
                continue
            value = re.sub(rf"^.*?{re.escape(label)}\s*[：:]?\s*", "", line).strip()
            # 「产品名称（品种） 无缝钢管」「制造单位名称 某公司」：标签后面的限定词和「名称」也是标签。
            value = re.sub(r"^(?:[（(][^）)]{1,6}[）)]|名称|全称)\s*[：:]?\s*", "", value).strip()
            if value and value != line.strip():
                return value[:1000]
    return None


def _item_text(item: dict[str, Any]) -> str:
    return str(item.get("text") or item.get("quotedText") or item.get("fieldValue") or item.get("value") or "").strip()


def _confidence(item: dict[str, Any]) -> float:
    try:
        return round(float(item.get("confidence") or item.get("ocrConfidence") or 0), 4)
    except (TypeError, ValueError):
        return 0.0


def _first_page(items: list[dict[str, Any]]) -> int:
    for item in items:
        try:
            return max(1, int(item.get("pageNo") or 1))
        except (TypeError, ValueError):
            continue
    return 1


def document_id_for_version(state: dict[str, Any], version_id: str) -> str | None:
    """版本 id → 文件 id。

    parse_result 里没有 documentId（只有 documentVersionId），所以事实证据一直缺文件身份，
    界面上只能显示「第 1 页」，点不开也不知道是哪份文件（2026-09-12 用户实测反馈）。
    """
    for item in state.get("versions", []) or []:
        if not isinstance(item, dict):
            continue
        ids = {str(item.get(key) or "") for key in ("id", "versionId", "documentVersionId")}
        if version_id in ids and item.get("documentId"):
            return str(item["documentId"])
    return None


def _file_name(state: dict[str, Any], version_id: str) -> str | None:
    version = next(
        (
            item
            for item in state.get("versions", [])
            if isinstance(item, dict)
            and str(item.get("id") or item.get("versionId") or item.get("documentVersionId") or "") == version_id
        ),
        None,
    )
    if not version:
        return None
    if version.get("fileName"):
        return str(version["fileName"])
    document_id = str(version.get("documentId") or "")
    document = next(
        (
            item
            for item in state.get("documents", [])
            if isinstance(item, dict) and str(item.get("id") or item.get("documentId") or "") == document_id
        ),
        None,
    )
    return str((document or {}).get("fileName") or (document or {}).get("name") or "") or None


def _normalize(value: Any) -> str:
    return re.sub(r"[\s\W_]+", "", str(value or "").lower(), flags=re.UNICODE)
