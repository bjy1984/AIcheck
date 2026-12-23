"""设计元件与资料记录（质保书、出厂报告、验收记录、复验报告）怎么对应，以及对不上时能不能说「缺」。

2026-12-23 审计：7F7270 节点 16 交了 21 页质量证明书，系统却判「缺少质量证明书」不符合——
证书的品名、规格没抽出来，或「ø57×4.0」与「57*4」写法不同，程序把「没对上」当成了「没交」。
口径：只有手上的每一份记录都读得出身份、而且都明确不是这个元件，才能说确实没有（不符合）；
一份都没读到，或有记录读不出身份，只能判证据不足。
"""
from __future__ import annotations

import re
import unicodedata
from typing import Any

_TRACE_FIELDS = ("batchNo", "heatNo", "serialNo")
_NAME_FIELDS = ("productName", "componentType")
_LINE_FIELDS = ("lineNo", "pipelineId")


def _first(record: dict[str, Any], *keys: str) -> Any:
    return next((record[key] for key in keys if record.get(key) not in (None, "", [], {})), None)


def spec_key(value: Any) -> str:
    """规格归一：「$\\phi 57\\times 4.0$」「Φ57×4.0」「57*4mm」是同一个规格；小数点保留（57×4.0 ≠ 57×40）。"""
    text = unicodedata.normalize("NFKC", str(value or "")).lower()
    text = re.sub(r"\\(?:var)?phi|[$øφ∅⌀]", "", text)
    text = re.sub(r"\\times|[×✕*]", "x", text)
    text = re.sub(r"\s|mm", "", text)
    return re.sub(r"\d+\.\d+", lambda match: match.group(0).rstrip("0").rstrip("."), text)


def same_spec(left: Any, right: Any) -> bool:
    return bool(spec_key(left)) and spec_key(left) == spec_key(right)


def _name_key(value: Any) -> str:
    return re.sub(r"[^a-z0-9一-鿿]", "", unicodedata.normalize("NFKC", str(value or "")).lower())


def compatible_name(left: Any, right: Any) -> bool:
    """「无缝钢管」与「输送流体用无缝钢管」指同一种产品；毫无包含关系的不算。"""
    first, second = _name_key(left), _name_key(right)
    return min(len(first), len(second)) >= 2 and (first in second or second in first)


def definitely_different(item: dict[str, Any], record: dict[str, Any]) -> bool:
    """两边都写明了批号／炉号／编号、管线号或规格，而且不同，才算「明确不是这个元件的记录」。"""
    for fields in ((field,) for field in _TRACE_FIELDS):
        left, right = _first(item, *fields), _first(record, *fields)
        if left is not None and right is not None:
            return _name_key(left) != _name_key(right)
    left, right = _first(item, *_LINE_FIELDS), _first(record, *_LINE_FIELDS)
    if left is not None and right is not None and _name_key(left) != _name_key(right):
        return True
    left, right = item.get("specification"), record.get("specification")
    return bool(spec_key(left)) and bool(spec_key(right)) and spec_key(left) != spec_key(right)


def absence_proven(item: dict[str, Any], records: list[dict[str, Any]]) -> bool:
    """手上的记录足以说明「确实没有这一份」吗？没有任何记录时不能——可能没交，也可能没识别出来。"""
    return bool(records) and all(definitely_different(item, record) for record in records)
