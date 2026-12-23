"""《特种设备检验检测机构核准证》一页一页地认：只在核准证自己那一段里取值。

核准证几乎都夹在「公司资质」合订本里，前后是营业执照、级别评定证书、辐射安全许可证、体系认证。
2026-12-23 审计：ECD202 的核准证 OCR 完全读对，抽出来却是「单位名称＝被评定为 A 级机构。」
（下一页级别评定证书的句子）、「发证机关＝发证日期：2022年08月19日」，核准项目 CG/TOFD/AE 没抽到。
"""
from __future__ import annotations

import re
from typing import Any

_TITLE_RE = re.compile(r"^\W*特种设备检验检测机构核准证\W*$", re.MULTILINE)
_ORG_TEXT = r"[一-龥A-Za-z0-9（）()·]{2,50}(?:公司|集团|研究院|研究所|检测院|检验院|检测所|检验所|中心|检测站|检验站|学院|大学)"
_LABELED = {
    "certificateNo": re.compile(r"(?:证书)?编号\s*[:：]?\s*(TS\s*7\d{6}\s*[-—–]\s*\d{4})", re.IGNORECASE),
    "holder": re.compile(rf"(?:机构|单位)名称\s*[:：]?\s*({_ORG_TEXT})"),
    "issuer": re.compile(r"(?:审批|发证|核准|批准|颁发)(?:机关|机构|单位)\s*[:：]?\s*([一-龥（）()]{2,40}(?:总局|局|委员会|厅|政府))"),
    "validUntil": re.compile(r"有效期\s*(?:至|止|到)\s*[:：]?\s*(\d{4}\s*[年.\-/]\s*\d{1,2}\s*[月.\-/]\s*\d{1,2}\s*日?)"),
    "validFrom": re.compile(r"(?:发证|批准|签发)日期\s*[:：]?\s*(\d{4}\s*[年.\-/]\s*\d{1,2}\s*[月.\-/]\s*\d{1,2}\s*日?)"),
}
# 核准项目写在「获准……」之后、「审批机关／发证机关／有效期」之前；证书背面的代码说明表列的是全部代码，不能算
_SCOPE_BLOCK_RE = re.compile(r"获准.*?(?=审批机关|发证机关|有效期|$)", re.DOTALL)
# 整份 MinerU Markdown 里的图片链接和 HTML 表格标签：「.jpg」「<tr>」会被当成核准项目代码
_MARKUP_RE = re.compile(r"!\[[^\]]*\]\([^)]*\)|<[^>]+>")
_SCOPE_CODE_RE = re.compile(r"(?<![A-Za-z0-9])([A-Z]{2,4}[12]?)(?![A-Za-z0-9])")


def approval_scope_codes(value: Any) -> list[str]:
    """「CG-常规检测」「PA、AE、CG、ECT、TOFD、FD2」→ 核准项目代码。"""
    return list(dict.fromkeys(_SCOPE_CODE_RE.findall(str(value or "").upper())))


def approval_certificate_values(parse_result: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """核准证那一页的 {字段: {value, quotedText}}；不是核准证，或标题页上读不到编号与机构名称时为空。"""
    fragments = [item for item in parse_result.get("fragments") or [] if isinstance(item, dict)]
    for fragment in fragments:
        body = str(fragment.get("text") or fragment.get("fullText") or "")
        title = _TITLE_RE.search(body)
        if not title:
            continue
        page = fragment.get("pageNo")
        # 整份文件一个片段（MinerU Markdown）时从标题往下截；逐行片段时取同一页
        section = body[title.start():]
        following = re.search(r"^\W*[^\n]{0,40}(?:证书|许可证|执照)\W*$", section[title.end() - title.start():], re.MULTILINE)
        if following:
            section = section[: title.end() - title.start() + following.start()]
        if section.count("\n") < 3:
            section = "\n".join(str(item.get("text") or item.get("fullText") or "") for item in fragments if item.get("pageNo") == page)
        section = _MARKUP_RE.sub(" ", section)
        values = {key: {"value": match.group(1), "quotedText": match.group(0)}
                  for key, pattern in _LABELED.items() if (match := pattern.search(section))}
        if not {"certificateNo", "holder"} & values.keys():
            continue
        block = _SCOPE_BLOCK_RE.search(section)
        codes = approval_scope_codes(block.group(0)) if block else []
        if codes:
            quoted = next((line.strip() for line in block.group(0).splitlines() if codes[0] in line), codes[0])
            values["scopes"] = {"value": codes, "quotedText": quoted}
        for item in values.values():
            item.update({"pageNo": page, "confidence": fragment.get("confidence")})
        return values
    return {}
