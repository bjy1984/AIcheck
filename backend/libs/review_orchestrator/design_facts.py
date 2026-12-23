"""设计节点（4–9）事实；节点11转交独立的施工方案／设计参数比对构建器。

此前节点 4–11 没有任何事实构建器：AC-R04-01 要的 designDocumentSet、AC-R04-02/03 要的
designDocuments.documents 永远为空，规则只能输出证据不足。这里从本节点输入资料的 OCR 结果构建：

- designDocumentSet：目录对照——图纸目录（drawing_catalog）里列出的文件类型 vs 实际上传的类型
  vs 能解析的类型，交给 check_document_set_completeness 做差集；
- designDocuments.documents：每份设计文件的子类型（管道特性表 / 布置图 / 材料表 / 计算书 …）、
  签字角色（OCR signatures + 文本里的"设计/校核/审核/审定/批准：姓名"）、覆盖的管线号
  （文本与表格里出现的、与 project.pipelines 一致的管线号），供 evaluate_design_document_approval
  按三级/四级会签逐份、逐管线判定。

分类只靠文件名与 OCR 标题关键词，认不出的记 design_document_other 并列进 unclassified，
不猜；四级触发的管线参数来自 pipeline_facts（N-02）。
"""

from __future__ import annotations

import math
import re
from copy import deepcopy
from typing import Any

from libs.business_pack import DEFAULT_BUSINESS_PACK_ID, load_business_pack
from libs.regulatory_tables import (
    inspection_level_for_grade,
    medium_hazard_flags,
    pressure_test_ratios,
    volumetric_ndt_ratio,
)
from libs.review_grounding import REGULATION_CODE_RE, regulation_code
from libs.review_input_data import current_selected_parse_results, ocr_parse_usable
from libs.review_orchestrator.certificate_facts import _documents_by_version, _project_record
from libs.review_orchestrator.design_catalog import catalog_completeness
from libs.review_orchestrator.design_judgment import (
    special_requirement_judgment,
    standard_reference_judgment,
)
from libs.review_orchestrator.design_ndt_requirements import (
    design_ndt_requirements,
    method_value_summary,
)
from libs.review_orchestrator.pipeline_facts import build_project_pipelines
from libs.review_orchestrator.pressure_ratio_calculation import (
    pressure_ratio_calculation,
    pressure_ratio_conflict,
)
from libs.review_orchestrator.r11_facts import build_r11_business_facts
from libs.review_orchestrator.record_applicability import leak_test_basis
from libs.standard_timeline import standard_reference_fact

DESIGN_FACT_NODES = frozenset({4, 5, 6, 7, 8, 9, 11})

# 子类型关键词表：先匹配的先赢，顺序按"越具体越靠前"
_DESIGN_TYPE_RULES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("drawing_catalog", ("图纸目录", "文件目录", "设计文件目录", "目录")),
    ("design_specification", ("设计说明", "设计规定", "总说明", "技术规定")),
    ("pipeline_data_sheet", ("管道特性表", "管线特性表", "管道数据表", "管道表")),
    ("pipeline_material_grade_table", ("管道等级表", "材料等级表", "管道材料等级", "等级表")),
    ("pipeline_stress_calculation", ("应力分析", "应力计算", "柔性分析")),
    ("straight_pipe_strength_calculation", ("直管强度计算", "壁厚计算")),
    ("strength_calculation", ("强度计算", "计算书")),
    ("equipment_layout_drawing", ("设备布置图", "设备平面布置")),
    ("pipeline_layout_drawing", ("管道布置图", "管道平面图", "配管平面图", "配管图", "轴测图", "单线图", "布置图")),
    ("pipeline_material_list", ("材料表", "材料清单", "综合材料表", "材料汇总")),
    ("design_change_document", ("设计变更", "变更通知", "修改通知单")),
    ("drawing_review_record", ("图纸会审", "施工图审查", "审图")),
)
_ROLE_LABELS = ("设计", "校核", "审核", "审定", "批准", "专业负责", "项目负责")
_ROLE_RE = re.compile(r"(设计|校核|审核|审定|批准)\s*[人:：]\s*([一-龥]{2,4})")
_LINE_NO_RE = re.compile(r"\b[A-Z]{1,4}-?\d{2,5}(?:-[A-Z0-9]{1,6}){0,3}\b")  # A01-PL-02 这种多段管线号（ECD202）
CALCULATION_TYPES = frozenset({"strength_calculation", "straight_pipe_strength_calculation", "pipeline_stress_calculation"})
_PARAM_RES = {
    "designPressureMPa": re.compile(r"设计压力\s*[:：]?\s*(\d+(?:\.\d+)?)\s*MPa?", re.IGNORECASE),
    "designTemperatureC": re.compile(r"设计温度\s*[:：]?\s*(-?\d+(?:\.\d+)?)\s*[℃C]?"),
    "material": re.compile(r"(?:材质|材料牌号|材料)\s*[:：]\s*([A-Za-z0-9#\-]{2,16})"),
    "specification": re.compile(r"(?:规格|公称直径)\s*[:：]?\s*((?:DN|Φ|φ)?\s*\d+(?:[x×*]\d+(?:\.\d+)?)?)"),
}
_ORG_LABEL_RE = re.compile(r"(原设计单位|设计单位|批准单位|变更单位|审批单位)\s*[:：]\s*([一-龥（）()]{4,40}?(?:公司|院|所|中心))")
_DRAWING_NO_RE = re.compile(r"(?:图号|原图号|图纸编号)\s*[:：]?\s*([A-Za-z0-9][A-Za-z0-9\-/.]{3,30})")
_APPROVAL_RE = re.compile(r"(同意|批准|准予|审批通过)")


def _text_of(item: Any) -> str:
    if isinstance(item, dict):
        return str(item.get("text") or item.get("fieldValue") or item.get("value") or "")
    return str(item or "")


# 文件齐全性按「文件类型」对必备清单，类型表里没有为每种叫法单列一项：图名写「管道强度计算书」的就是
# 管道（直管）强度计算，清单里要的是 straight_pipe_strength_calculation。只在齐全性这一处按别名算，
# 文件本身的 documentType 不动——R06 的计算书审批仍按 strength_calculation 找它。
_SET_MEMBER_ALIASES: tuple[tuple[str, tuple[str, ...], str], ...] = (
    ("strength_calculation", ("管道强度计算", "管线强度计算"), "straight_pipe_strength_calculation"),
)


def set_member_types(design_type: str, name: str) -> list[str]:
    compact = (name or "").replace(" ", "")
    return [design_type, *(alias for source, keywords, alias in _SET_MEMBER_ALIASES
                           if design_type == source and any(keyword in compact for keyword in keywords))]


def classify_design_document(file_name: str, page_text: str) -> str:
    """文件名优先（人起的名字最准），再看首页文本。"""
    for source in (file_name or "", (page_text or "")[:600]):
        compact = source.replace(" ", "")
        for code, keywords in _DESIGN_TYPE_RULES:
            if any(keyword in compact for keyword in keywords):
                return code
    return "design_document_other"


_TITLE_ROLES = ("设计", "校核", "审核", "审定", "批准")
_TITLE_WORDS = frozenset({*_TITLE_ROLES, "专业负责", "项目负责", "日期", "说明", "版次", "比例", "图号", "图名", "专业",
                          "工艺", "阶段", "设计阶段", "施工图", "建设单位", "项目名称", "设计分项"})
_PERSON_NAME_RE = re.compile(r"^[一-龥]{2,4}$")
_BLANK_CELLS = frozenset({"", "-", "--", "—", "——", "/", "／"})


def _cjk_label(text: Any) -> str:
    """图签格子去掉英文栏名、标点和空白：「设计DES.」→「设计」。"""
    return re.sub(r"[A-Za-z0-9.\s·:：'’()（）\-—_/]", "", str(text or ""))


def _page_subset(parse_result: dict[str, Any], pages: set[int]) -> dict[str, Any]:
    """只留某几页的片段、表格、签名、印章；没有页码的文档级字段不分给任何一页。"""
    def on_pages(item: Any) -> bool:
        return isinstance(item, dict) and item.get("pageNo") is not None and int(item.get("pageNo") or 0) in pages

    subset = dict(parse_result)
    for key in ("fragments", "tables", "signatures", "seals", "fields"):
        subset[key] = [item for item in parse_result.get(key) or [] if on_pages(item)]
    return subset


def _table_grid(table: dict[str, Any]) -> tuple[list[dict[str, Any]], dict[tuple[int, int], str]]:
    cells = [cell for cell in table.get("cells") or [] if isinstance(cell, dict)]
    grid: dict[tuple[int, int], str] = {}
    for cell in cells:
        row, col = int(cell.get("row") or 0), int(cell.get("col") or 0)
        for offset in range(max(int(cell.get("colspan") or 1), 1)):
            grid[(row, col + offset)] = str(cell.get("text") or "").strip()
    return cells, grid


# 图签那一行被 OCR 还原成一条文字片段：「图名DWG NAME 管道特性表 设计分项UNIT … 项目名称PROJ. …」。
# 必须后面跟着图签的下一个栏名才认，正文里说到「图名」不算；目录表头「图名 图号 …」也不算。
_TITLE_TEXT_RE = re.compile(
    r"图\s*名\s*(?:DWG\.?\s*NAME\.?)?\s*[:：]?\s*(?!(?:图\s*号|DWG\.?\s*NO|页\s*数|张\s*数|序\s*号))"
    r"(?P<name>[^\n]{1,60}?)\s*(?=设计\s*分项|项目\s*名称|图\s*号|DWG\.?\s*NO|UNIT|PROJ|比\s*例|版\s*次)",
    re.IGNORECASE,
)


def title_block_name(parse_result: dict[str, Any]) -> str:
    """图签「图名」栏的值：整本施工图逐页分类就靠它，页面正文里会提到别的图名。

    先找结构化表格里的「图名」格；表格没有（MinerU 把图签并进了前一页的大表，整份只剩一张表）
    就看文字片段里还原出来的图签行。2026-10-30 生产 ECD202：34 页只有 1 张表，原来每页都找不到图名，
    整本一直按首页认成「图纸目录」，文件齐全性把管道数据表等五类都报成没上传。
    """
    for table in parse_result.get("tables") or []:
        if not isinstance(table, dict):
            continue
        cells, grid = _table_grid(table)
        for cell in cells:
            label = _cjk_label(cell.get("text"))
            if not label.startswith("图名"):
                continue
            if label[2:]:
                return label[2:]
            right = grid.get((int(cell.get("row") or 0), int(cell.get("col") or 0) + max(int(cell.get("colspan") or 1), 1)))
            if _cjk_label(right):
                return _cjk_label(right)
    fragments = list(parse_result.get("fragments") or [])
    for fragment in fragments:
        match = _TITLE_TEXT_RE.search(_text_of(fragment))
        if match and match.group("name").strip(" :：\t"):
            return match.group("name").strip(" :：\t")
    # 图签格子被逐格读成片段时，「图名」单独一段，图名本身隔着几格才出现（中间是「设计阶段」「工程名称」
    # 和工程名）。2026-11-02 生产 GDLNG-002 节点 4：「图名」后第 7 段才是「卸车台配管平面图」，
    # 原来认不出图名、首页前 600 字又全是出图章，整张布置图被当成「其他设计文件」，齐全性报缺布置图。
    for index, fragment in enumerate(fragments):
        if _cjk_label(_text_of(fragment)) != "图名":
            continue
        for following in fragments[index + 1:index + 11]:
            name = _cjk_label(_text_of(following))
            if 4 <= len(name) <= 30 and _DRAWING_NAME_TAIL_RE.search(name) and not _TITLE_FIELD_RE.search(name):
                return name
    return ""


_DRAWING_NAME_TAIL_RE = re.compile(r"(?:图|表|书|目录)$")
_TITLE_FIELD_RE = re.compile(r"阶段|名称|单位|项目|图号|比例|版次")


def title_block_roles(parse_result: dict[str, Any]) -> dict[str, list[str]] | None:
    """图签角色栏对应格子里的人名：{"named": 有名字的角色, "blank": 格子是「-」或空的角色}；一个角色栏都没对上返回 None。

    ECD202 施工图的图签：姓名一行在「版次 日期 说明 设计DES. 校核CHKD. 审核REVD. … 审定APPR.」上面，同一列对齐；
    别的图纸姓名在下面一行或右边一格，按一整行里对上人名最多的方向取。打印的姓名不等于签了字，只说明栏里有人。
    """
    named: set[str] = set()
    blank: set[str] = set()
    for table in parse_result.get("tables") or []:
        if not isinstance(table, dict):
            continue
        cells, grid = _table_grid(table)
        labels = [(int(cell.get("row") or 0), int(cell.get("col") or 0), _cjk_label(cell.get("text"))) for cell in cells]
        labels = [item for item in labels if item[2] in _TITLE_ROLES]
        for row in sorted({item[0] for item in labels}):
            row_labels = [item for item in labels if item[0] == row]
            best: tuple[int, int, int] | None = None
            for d_row, d_col in ((-1, 0), (1, 0), (0, 1)):
                hits = sum(
                    1 for r, c, _ in row_labels
                    if _PERSON_NAME_RE.match(_cjk_label(grid.get((r + d_row, c + d_col))))
                    and _cjk_label(grid.get((r + d_row, c + d_col))) not in _TITLE_WORDS
                )
                if hits and (best is None or hits > best[0]):
                    best = (hits, d_row, d_col)
            if best is None:
                continue
            for r, c, role in row_labels:
                value = grid.get((r + best[1], c + best[2]))
                name = _cjk_label(value)
                if _PERSON_NAME_RE.match(name) and name not in _TITLE_WORDS:
                    named.add(role)
                elif value is not None and value.strip() in _BLANK_CELLS:
                    blank.add(role)
    if not named and not blank:
        named = _fragment_title_block_named_roles(parse_result)
    if not named and not blank:
        return None
    return {"named": sorted(named - blank), "blank": sorted(blank)}


# 栏名被 OCR 读歪时（「设计」读成「攻计」）看同一格里的英文缩写。单独的 REV 是「版次」，不算审核。
_ROLE_ABBREVIATIONS = (
    ("设计", re.compile(r"\b(?:DES|DESIGN(?:ED)?(?!\s*(?:PHASE|STAGE|INST))|PRE'?D|PREP(?:ARED)?|DRAWN)\b", re.IGNORECASE)),
    ("校核", re.compile(r"\b(?:CHKD|CHK|CHECKED)\b", re.IGNORECASE)),
    ("审核", re.compile(r"\b(?:REVD|REVIEWED)\b", re.IGNORECASE)),
)
# 图签里「编制」就是设计栏（GDLNG-002 说明书首页「编制 DESIGN」）
_ROLE_ALIASES = {"编制": "设计"}
_ROLE_CELL_WORDS = sorted({*_TITLE_ROLES, *_ROLE_ALIASES, "专业负责", "项目负责"}, key=len, reverse=True)
# 图签人名的首字。逐格成段的扫描件里，「材质」「序号」「施工单位」这类表头也是两到四个汉字，
# 光看字数会被当成人名（2026-11-02 生产 86 份设计文件试跑）；首字是常见姓、结尾不是字段词才算。
_COMMON_SURNAMES = frozenset(
    "王李张刘陈杨黄赵吴周徐孙马朱胡郭何高林罗郑梁谢宋唐许韩冯邓曹彭曾肖田董袁潘于蒋蔡余杜叶程苏魏吕丁任沈姚卢姜崔钟谭陆汪范金石廖贾"
    "夏韦付方白邹孟熊秦邱江尹薛闫段雷侯龙史陶黎贺顾毛郝龚邵万钱严覃武戴莫孔向汤常温康施文牛樊葛邢安齐易乔伍庞颜倪庄聂章鲁岳翟殷詹申欧"
    "耿关兰焦俞左柳甘祝包宁尚符舒阮柯纪梅童凌毕单季裴霍涂成苗谷盛曲翁冉骆蓝路游辛靳管柴蒙鲍华喻祁蒲房滕屈饶解牟艾尤阳时穆农司卓古吉缪简车项连芦麦褚娄窦戚岑景党宫费卜冷晏席卫米柏宗瞿桂全佟应臧闵苟邬边卞姬师和仇栾隋商刁沙荣巫寇桑郎甄丛仲虞敖巩明佘池查麻苑迟邝"
)
_NOT_NAME_TAIL_RE = re.compile(r"(?:单位|日期|压力|温度|厚度|材质|型号|规格|名称|编号|数量|等级)$")


def _looks_like_person_name(text: str) -> bool:
    name = _cjk_label(text)
    return bool(
        _PERSON_NAME_RE.match(name) and name not in _TITLE_WORDS and name not in _ROLE_ALIASES
        and name[0] in _COMMON_SURNAMES and not _NOT_NAME_TAIL_RE.search(name)
        and not re.search(r"[A-Za-z0-9]", text)
    )


def _fragment_label_roles(text: str, bbox: list[float]) -> list[tuple[str, float]]:
    """一个文字片段若是图签栏名格，给出 [(角色, 角色在格内的大致横坐标)]；不是栏名格返回 []。

    格子里的汉字去掉角色词（含「专业负责」「项目负责」）后必须一个不剩：「设计单位」「设计压力」「批准日期」
    是字段名，不是签字栏。
    """
    cjk = re.sub(r"[^一-龥]", "", text)  # 只看汉字：「设计 PRE•D校核」里的「•」不算剩余
    remainder = cjk
    for word in _ROLE_CELL_WORDS:
        remainder = remainder.replace(word, "")
    x0, x1 = float(bbox[0]), float(bbox[2])
    roles: list[tuple[str, float]] = []
    if cjk and not remainder:
        for word in _ROLE_CELL_WORDS:
            index = text.find(word)
            role = _ROLE_ALIASES.get(word, word)
            if index >= 0 and role in _TITLE_ROLES:
                roles.append((role, x0 + (index + len(word) / 2) / max(len(text), 1) * (x1 - x0)))
    elif len(cjk) <= 2 and len(text.strip()) <= 12:  # 只认短格子，「…DESIGN INSTITUTE…」那种整句不算
        for role, pattern in _ROLE_ABBREVIATIONS:
            if pattern.search(text):
                roles.append((role, (x0 + x1) / 2))
                break
    return roles


def _match_title_names(
    labels: list[tuple[str, float, Any]], names: list[tuple[str, Any]], direction: int
) -> dict[str, str]:
    """栏名下方（direction>0）或上方的人名配到各栏；一个人名只配一栏，按横向距离由近到远分，
    免得「校核」「审核」都配到同一个人。"""
    pairs: list[tuple[float, int, int]] = []
    for label_index, (_, x, (_, y0, _, y1)) in enumerate(labels):
        height = max(float(y1) - float(y0), 1.0)
        for name_index, (_, (nx0, ny0, nx1, ny1)) in enumerate(names):
            center_y = (float(ny0) + float(ny1)) / 2
            if direction > 0 and not (float(y1) - 0.3 * height <= center_y <= float(y1) + 2.5 * height):
                continue
            if direction < 0 and not (float(y0) - 2.5 * height <= center_y <= float(y0) + 0.3 * height):
                continue
            dx = abs((float(nx0) + float(nx1)) / 2 - x)
            if dx <= float(nx1) - float(nx0):
                pairs.append((dx, label_index, name_index))
    found: dict[str, str] = {}
    used_labels: set[int] = set()
    used_names: set[int] = set()
    for _, label_index, name_index in sorted(pairs):
        role = labels[label_index][0]
        if label_index in used_labels or name_index in used_names or role in found:
            continue
        used_labels.add(label_index)
        used_names.add(name_index)
        found[role] = names[name_index][0]
    return found


def _fragment_title_block_named_roles(parse_result: dict[str, Any]) -> set[str]:
    """没有结构化表格时，按文字片段坐标认图签：栏名正下方（或正上方）一两行里横向最近的人名。

    2026-11-02 生产 GDLNG-002 节点 4 的 Y-05：MinerU 没出表格，图签逐格成段——「攻计 PRE'D」「校核」「CHKD 审核」
    一行，下一行「胡喜生」「方原欢」「杨道红」逐列对齐。原来一个角色都认不出，单张图纸又没有图签兜底，
    整张图被判「缺签字」。打印的姓名仍只说明栏里有人，不当签字（见 evaluate_design_document_approval）。
    """
    fragments = [
        item for item in parse_result.get("fragments") or []
        if isinstance(item, dict) and isinstance(item.get("bbox"), (list, tuple)) and len(item["bbox"]) == 4
    ]
    named: set[str] = set()
    for page_no in sorted({int(item.get("pageNo") or 1) for item in fragments}):
        page = [item for item in fragments if int(item.get("pageNo") or 1) == page_no]
        labels = [
            (role, x, item["bbox"])
            for item in page
            for role, x in _fragment_label_roles(str(item.get("text") or ""), item["bbox"])
        ]
        names = [
            (_cjk_label(item.get("text")), item["bbox"])
            for item in page
            if _looks_like_person_name(str(item.get("text") or ""))
        ]
        if not labels or not names:
            continue

        below, above = _match_title_names(labels, names, 1), _match_title_names(labels, names, -1)
        named.update(below if len(below) >= len(above) else above)
    return named


def classify_design_page(page: dict[str, Any]) -> str | None:
    """一页的设计文件子类型，只认图签「图名」；没有图名返回 None（续页，跟前一页）。"""
    name = title_block_name(page)
    return classify_design_document(name, "") if name else None


def _first_page_text(parse_result: dict[str, Any]) -> str:
    fragments = [item for item in parse_result.get("fragments") or [] if isinstance(item, dict)]
    first = [item for item in fragments if int(item.get("pageNo") or 1) == 1] or fragments
    return "\n".join(_text_of(item) for item in first[:80])


def _all_text(parse_result: dict[str, Any]) -> str:
    parts = [_text_of(item) for item in parse_result.get("fragments") or [] if isinstance(item, dict)]
    parts.extend(_text_of(item) for item in parse_result.get("fields") or [] if isinstance(item, dict))
    for table in parse_result.get("tables") or []:
        if not isinstance(table, dict):
            continue
        for row in table.get("normalizedRows") or table.get("rows") or []:
            if isinstance(row, dict):
                parts.append(" ".join(str(value) for value in row.values() if value not in (None, "")))
    return "\n".join(parts)


def signature_roles(parse_result: dict[str, Any]) -> list[str]:
    """OCR 结构化 signatures 的 role 优先；没有就从文本里认"角色：姓名"。"""
    roles: list[str] = []
    for signature in parse_result.get("signatures") or []:
        if isinstance(signature, dict):
            role = str(signature.get("role") or signature.get("signatureRole") or "").strip()
            if role and (signature.get("name") or signature.get("text") or signature.get("present", True)):
                roles.append(role)
    for field in parse_result.get("fields") or []:
        if isinstance(field, dict):
            name = str(field.get("fieldName") or field.get("fieldCode") or "")
            value = str(field.get("fieldValue") or "").strip()
            for label in _ROLE_LABELS:
                if label in name and value:
                    roles.append(label)
    for match in _ROLE_RE.finditer(_all_text(parse_result)):
        roles.append(match.group(1))
    return list(dict.fromkeys(role for role in roles if role))


def covered_pipeline_ids(parse_result: dict[str, Any], known_pipeline_ids: set[str]) -> list[str]:
    """文档里出现且属于本工程管线表的管线号；没有管线表时退回文本里像管线号的编号。"""
    text = _all_text(parse_result)
    found = list(dict.fromkeys(match.group(0) for match in _LINE_NO_RE.finditer(text)))
    if known_pipeline_ids:
        return [item for item in found if item in known_pipeline_ids]
    return found


def catalog_listed_types(parse_result: dict[str, Any]) -> list[str]:
    """图纸目录逐行分类：每行的文件名 → 子类型。"""
    names: list[str] = []
    for table in parse_result.get("tables") or []:
        if not isinstance(table, dict):
            continue
        for row in table.get("normalizedRows") or table.get("rows") or []:
            if isinstance(row, dict):
                names.append(" ".join(str(value) for value in row.values() if value not in (None, "")))
    if not names:
        names = [line for line in _all_text(parse_result).split("\n") if line.strip()]
    listed = [classify_design_document(name, "") for name in names]
    return list(dict.fromkeys(item for item in listed if item not in ("design_document_other", "drawing_catalog")))


def build_design_business_facts(
    state: dict[str, Any],
    review_run: dict[str, Any],
    *,
    known_pipeline_ids: set[str] | None = None,
) -> dict[str, Any]:
    if review_run.get("nodeId") == 11:
        return build_r11_business_facts(state, review_run)
    project_id = str(review_run.get("projectId") or "")
    versions = _documents_by_version(state, project_id)
    pipelines = build_project_pipelines(state, project_id,
                                       review_run=review_run if "documentScopeSnapshot" in review_run else None)
    if known_pipeline_ids is None:
        known_pipeline_ids = {str(item.get("pipelineId")) for item in pipelines if item.get("pipelineId")}
    texts: dict[str, str] = {}
    parse_by_version: dict[str, dict[str, Any]] = {}
    documents: list[dict[str, Any]] = []
    uploaded: list[str] = []
    parseable: list[str] = []
    catalog: list[str] = []
    unclassified: list[dict[str, Any]] = []
    for parse_result in current_selected_parse_results(
        state, {}, context={"reviewRun": review_run}, include_unusable=True,
    ):
        version_id = str(parse_result.get("documentVersionId") or "")
        if not version_id or version_id not in versions:
            continue
        document = versions.get(version_id) or {}
        file_name = str(document.get("fileName") or parse_result.get("fileName") or "")
        design_type = classify_design_document(file_name, _first_page_text(parse_result))
        if design_type == "design_document_other":
            # 首页前 600 字认不出（扫描图首页先是出图专用章的文字）时，再按图签「图名」认一次
            design_type = classify_design_page(parse_result) or design_type
        parsed_ok = ocr_parse_usable(parse_result)
        if parsed_ok:
            texts[version_id] = _all_text(parse_result)
            parse_by_version[version_id] = parse_result
        sections = bundled_design_sections(parse_result) if parsed_ok else {}
        if sections:
            # 整本施工图（目录、说明、特性表、布置图、材料表、计算书合订成一个 PDF）：按页分成几份设计文件。
            # 2026-10-29 生产 ECD202 节点 4：整本按首页认成「图纸目录」，签字检查找不到要核的文件，只能证据不足。
            for section_type, section_pages in sections.items():
                page = _page_subset(parse_result, set(section_pages))
                member_types = set_member_types(section_type, title_block_name(_page_subset(parse_result, {section_pages[0]})))
                uploaded.extend(member_types)
                parseable.extend(member_types)
                if section_type == "drawing_catalog":
                    catalog.extend(catalog_listed_types(page))
                documents.append(_design_document_entry(
                    document, parse_result, version_id, file_name, section_type, page,
                    known_pipeline_ids, section_pages=section_pages,
                ))
            continue
        member_types = set_member_types(design_type, file_name)
        uploaded.extend(member_types)
        if parsed_ok:
            parseable.extend(member_types)
        if parsed_ok and design_type == "drawing_catalog":
            catalog.extend(catalog_listed_types(parse_result))
        if design_type == "design_document_other":
            unclassified.append({"documentVersionId": version_id, "fileName": file_name})
        roles = signature_roles(parse_result) if parsed_ok else []
        page_no = int((next((item for item in parse_result.get("fragments") or [] if isinstance(item, dict)), {}) or {}).get("pageNo") or 1)
        documents.append(
            {
                "documentId": str(document.get("id") or parse_result.get("documentId") or version_id),
                "documentVersionId": version_id,
                "documentType": design_type,
                "materialTypeCode": document.get("materialTypeCode"),
                "fileName": file_name,
                "bodyUploaded": True,
                "parsed": parsed_ok,
                "signatureRoles": roles,
                # 单张图纸也看图签：原来只有整本拆出的文件才有，没读到签字记录就直接判「缺签字」
                "titleBlockRoles": title_block_roles(parse_result) if parsed_ok else None,
                "sealTexts": [item for item in _seal_texts(parse_result) if item.strip()] if parsed_ok else [],
                "coveredPipelineIds": covered_pipeline_ids(parse_result, known_pipeline_ids or set()) if parsed_ok else [],
                "evidenceRefs": [{"documentVersionId": version_id, "pageNo": page_no, "quotedText": file_name}],
            }
        )
    content_keys = {str(version.get("id") or ""): str(version.get("hash") or version.get("id") or "")
                    for version in state.get("versions") or [] if isinstance(version, dict) and version.get("id")}
    facts = {
        "designDocumentSet": {
            "catalogListedDocumentTypes": list(dict.fromkeys(catalog)),
            # 目录逐份对页数（design_catalog）：缺几页、缺的是哪几份；读不出目录为 None
            "catalogCompleteness": catalog_completeness(list(parse_by_version.values()), content_keys),
            "uploadedDocumentTypes": list(dict.fromkeys(uploaded)),
            "parseableDocumentTypes": list(dict.fromkeys(parseable)),
            "unclassified": unclassified,
        },
        "designDocuments": {"documents": documents, "documentCount": len(documents)},
        "calculationDocuments": calculation_documents(documents, texts, pipelines),
        "designChanges": design_changes(documents, parse_by_version, texts, _project_record(state, project_id)),
        # N-16/N-17：设计说明 / 设计规定的四领域要求；没有设计说明时退回全部设计文件正文
        "designSpecialRequirements": design_special_requirements(
            "\n".join(texts[str(item["documentVersionId"])] for item in documents
                      if item.get("documentType") == "design_specification"
                      and str(item["documentVersionId"]) in texts)
            or "\n".join(texts.values()),
            pipelines,
            source={"documentVersionIds": [str(item["documentVersionId"]) for item in documents
                                           if item.get("documentType") == "design_specification"
                                           and str(item["documentVersionId"]) in texts],
                    # 一份设计文件都没认出来（6B15AE 节点 9 只挂了焊接工艺卡）：没写要求不能怪设计
                    "designDocumentIdentified": any(item.get("documentType") != "design_document_other"
                                                    and str(item["documentVersionId"]) in texts for item in documents)},
        ),
        "fixedClauses": {"designSpecialRequirementRules": frozen_special_requirement_rules(review_run.get("businessPackId"))},
        "drawingReviewWitness": drawing_review_witness(documents, texts, _project_record(state, project_id)),
        "design": design_standard_references(texts, str(_project_record(state, project_id).get("constructionStart") or "")[:10] or None),
        "standardCatalog": {"versionStatus": design_standard_references(texts, None)["versionStatus"]},
    }
    # 事实登记（design_judgment）：节点 8 标准引用、节点 9 专项要求；别的设计节点的业务工具还有假的不符合，先不登记。
    if parse_by_version and review_run.get("nodeId") == 8:
        facts["judgment"] = standard_reference_judgment(parse_by_version, versions)
    elif parse_by_version and review_run.get("nodeId") == 9:
        facts["judgment"] = special_requirement_judgment(parse_by_version, versions, facts["designSpecialRequirements"].get("domains") or {})
    return facts


def bundled_design_sections(parse_result: dict[str, Any]) -> dict[str, list[int]]:
    """多页 PDF 里认出两种以上设计文件时，{子类型: 页码}；认不出的页不归任何一份。只有一种就返回空，照整份处理。"""
    pages = sorted({int(item.get("pageNo") or 1) for item in parse_result.get("fragments") or [] if isinstance(item, dict)})
    if len(pages) < 2:
        return {}
    sections: dict[str, list[int]] = {}
    current = classify_design_document("", _first_page_text(parse_result))
    for page_no in pages:
        # 没有图名的页（说明书续页、读不出图签的轴测图）跟前一页；正文里提到的别的图名不算，免得把普通文件拆开
        current = classify_design_page(_page_subset(parse_result, {page_no})) or current
        if current != "design_document_other":
            sections.setdefault(current, []).append(page_no)
    return sections if len(sections) >= 2 else {}


def _design_document_entry(
    document: dict[str, Any],
    parse_result: dict[str, Any],
    version_id: str,
    file_name: str,
    design_type: str,
    page: dict[str, Any],
    known_pipeline_ids: set[str] | None,
    *,
    section_pages: list[int],
) -> dict[str, Any]:
    """整本施工图里的一份：签字、印章、管线只看这几页；图签上打印的姓名另记，不当签字。"""
    base_id = str(document.get("id") or parse_result.get("documentId") or version_id)
    return {
        "documentId": f"{base_id}#{design_type}",
        "documentVersionId": version_id,
        "documentType": design_type,
        "materialTypeCode": document.get("materialTypeCode"),
        "fileName": file_name,
        "pageNos": section_pages,
        "bodyUploaded": True,
        "parsed": True,
        "signatureRoles": signature_roles(page),
        "titleBlockRoles": title_block_roles(page),
        "sealTexts": [item for item in _seal_texts(page) if item.strip()],
        "coveredPipelineIds": covered_pipeline_ids(page, known_pipeline_ids or set()),
        "evidenceRefs": [{"documentVersionId": version_id, "pageNo": section_pages[0],
                          "quotedText": f"{file_name} 第 {section_pages[0]}–{section_pages[-1]} 页"}],
    }


def _seal_texts(parse_result: dict[str, Any]) -> list[str]:
    return [
        " ".join(str(seal.get(key) or "") for key in ("sealName", "name", "text", "ownerName"))
        for seal in parse_result.get("seals") or []
        if isinstance(seal, dict)
    ]


def parameter_comparisons(text: str, pipeline: dict[str, Any] | None) -> list[dict[str, Any]]:
    """计算书正文里的设计参数 vs 管道特性表（覆盖管线）的设计参数；两边都有值才比。"""
    if not pipeline:
        return []
    comparisons: list[dict[str, Any]] = []
    for code, pattern in _PARAM_RES.items():
        match = pattern.search(text or "")
        design_value = pipeline.get(code)
        if not match or design_value in (None, ""):
            continue
        document_value = match.group(1).replace(" ", "")
        if code in ("designPressureMPa", "designTemperatureC"):
            comparisons.append({"code": code, "documentValue": document_value, "designValue": design_value, "tolerance": 0.01 if code == "designPressureMPa" else 1})
        else:
            comparisons.append({"code": code, "documentValue": document_value, "designValue": design_value, "normalizer": "text"})
    return comparisons


def _design_org_name(project: dict[str, Any]) -> str:
    for key in ("designOrgName", "designOrganizationName", "designUnitName", "designUnit"):
        value = str(project.get(key) or "").strip()
        if value:
            return value
    return ""


def calculation_documents(documents: list[dict[str, Any]], texts: dict[str, str], pipelines: list[dict[str, Any]]) -> dict[str, Any]:
    """N-10/N-11：计算书按覆盖管线与设计参数比对；覆盖管线集 ⊇ 需计算管线集（GC1/GCD）作 coverage。"""
    by_id = {str(item.get("pipelineId")): item for item in pipelines if item.get("pipelineId")}
    output: list[dict[str, Any]] = []
    covered_all: set[str] = set()
    for document in documents:
        if document.get("documentType") not in CALCULATION_TYPES:
            continue
        text = texts.get(str(document.get("documentVersionId")), "")
        covered = [item for item in document.get("coveredPipelineIds") or []]
        covered_all.update(covered)
        first = by_id.get(covered[0]) if covered else (pipelines[0] if len(pipelines) == 1 else None)
        output.append({**document, "parameterComparisons": parameter_comparisons(text, first)})
    required = [str(item.get("pipelineId")) for item in pipelines if str(item.get("pipelineGrade") or "").upper() in {"GC1", "GCD"}]
    return {
        "documents": output,
        "documentCount": len(output),
        "requiredPipelineIds": required,
        "coveredPipelineIds": sorted(covered_all),
        "uncoveredRequiredPipelineIds": [item for item in required if item not in covered_all],
    }


def design_changes(documents: list[dict[str, Any]], parse_results: dict[str, dict[str, Any]], texts: dict[str, str], project: dict[str, Any]) -> dict[str, Any]:
    """N-12/N-13：设计变更单的书面批准、原设计单位、签字级别、引用原图号是否在设计集合里。"""
    change_docs = [item for item in documents if item.get("documentType") == "design_change_document"]
    all_design_text = "\n".join(texts.get(str(item.get("documentVersionId")), "") for item in documents if item.get("documentType") != "design_change_document")
    design_org = _design_org_name(project)
    output: list[dict[str, Any]] = []
    for document in change_docs:
        version_id = str(document.get("documentVersionId"))
        text = texts.get(version_id, "")
        parse_result = parse_results.get(version_id, {})
        labeled = {label: name for label, name in _ORG_LABEL_RE.findall(text)}
        seals = _seal_texts(parse_result)
        roles = document.get("signatureRoles") or []
        drawing_nos = list(dict.fromkeys(_DRAWING_NO_RE.findall(text)))
        changed_type = classify_design_document("", text.replace("设计变更", "").replace("变更通知", ""))
        output.append(
            {
                **document,
                "changedDocumentType": changed_type if changed_type != "design_change_document" else "design_document_other",
                "writtenApproval": bool(_APPROVAL_RE.search(text)) and (bool({"批准", "审定", "审核"} & set(roles)) or bool(seals)),
                "originalDesignOrganizationName": labeled.get("原设计单位") or design_org or None,
                "approvingOrganizationName": labeled.get("批准单位") or labeled.get("审批单位") or labeled.get("变更单位") or labeled.get("设计单位") or next((seal for seal in seals if "公司" in seal or "院" in seal), None),
                "designLicenseSeal": any("设计许可" in seal or "许可印章" in seal for seal in seals),
                "referencedDrawingNos": drawing_nos,
                "referencedDrawingsFound": [no for no in drawing_nos if no in all_design_text],
                "referencedDrawingsMissing": [no for no in drawing_nos if no not in all_design_text],
            }
        )
    return {"hasDesignChanges": bool(change_docs), "documents": output, "documentCount": len(output)}


# ── N-16/N-17：设计文件上注明的无损检测 / 防腐 / 耐压试验 / 泄漏试验要求 ──────────────
_CORROSION_RE = re.compile(r"(防腐|涂层|涂料|油漆|环氧|喷砂|除锈|镀锌|保温)")
_COATING_CRITERIA_RE = re.compile(r"(涂层厚度\s*[:：]?\s*(?:不小于|≥|>=)?\s*\d+\s*(?:μm|um|微米)|附着力[^\n。；;]{0,20}|除锈等级\s*[:：]?\s*Sa\s*\d(?:\.\d)?)")
_PRESSURE_METHOD_RE = re.compile(r"(液压试验|水压试验|气压试验|气液组合|耐压试验|压力试验)")
# 「屈服强度极限时试验压力为 X MPa」里也含「试验压力…MPa」，不加断言会被当成本次试验压力，
# 再与倍率对不上就误报矛盾——与此前泄漏、气密压力被误读是同一类。
_TEST_PRESSURE_RE = re.compile(r"(?<!泄漏)(?<!气密性)(?<!气密)(?<!屈服强度极限时)(?<!屈服极限时)(?:试验压力|耐压试验压力)\s*[:：]?\s*(?:为|取)?\s*(\d+(?:\.\d+)?)\s*MPa", re.IGNORECASE)
_TEST_RATIO_RE = re.compile(r"(?<!泄漏)(?<!气密性)(?<!气密)(?:试验压力|耐压试验压力)[^\n。；;]{0,20}?(\d(?:\.\d+)?)\s*倍")
_PRESSURE_CRITERIA_RE = re.compile(r"(无泄漏|无渗漏|无变形|无异常|保压\s*\d+\s*(?:min|分钟)|压力(?:无|不)下降)")
# 8.6.1.4 e) 2）的第二个上限要用「屈服强度极限时的试验压力」。设计文件写明这个值时才算得出，
# 写不出就得判证据不足——不能因为 1.33 倍那一条通过就放行。
_YIELD_LIMIT_PRESSURE_RE = re.compile(
    r"(?:屈服强度极限|屈服极限|达到屈服强度)[^\n。；;]{0,24}?(\d+(?:\.\d+)?)\s*MPa")
# 8.6.1.3 b) 2)：设计温度高于试验温度时，试验压力按公式(54) pT = 1.5·p·S1/S2 计算。
# 修正只会**抬高**要求，所以"不满足 1.5 倍"在任何修正下仍是不符合；但"满足 1.5 倍"
# 在修正未算清前不能宣布符合——那正是把局部评估当成完整结论。
_TEST_TEMPERATURE_RE = re.compile(r"试验温度\s*[:：]?\s*(-?\d+(?:\.\d+)?)\s*[℃C]?")
_ALLOWABLE_STRESS_RATIO_RE = re.compile(r"S\s*1\s*/\s*S\s*2\s*[:：=]?\s*(\d+(?:\.\d+)?)")
# 8.6.1.3 d)：超过屈服强度或 1.5 倍组成件额定值时，准许把试验压力降到不超过者的最大值。
# 例外只会**降低**要求，所以"满足 1.5 倍"仍然成立；但"不满足"在例外成立时不能直接判不符合。
_PRESSURE_REDUCTION_EXCEPTION_RE = re.compile(
    r"(?:按|依据|根据)?\s*8\.6\.1\.3\s*d\)|降低(?:试验|耐压试验)压力[^\n。；;]{0,24}?(?:屈服强度|额定值)")
# 8.6.1.2.5 试验用压力表
_GAUGE_ACCURACY_RE = re.compile(r"压力表[^\n。；;]{0,20}?精度[^\n。；;]{0,8}?(\d(?:\.\d+)?)\s*级")
_GAUGE_COUNT_RE = re.compile(r"压力表[^\n。；;]{0,16}?(?:不(?:应|得)少于|至少)\s*(\d+)\s*(?:块|只|个)")
# 8.6.1.1.6 真空或外压管道
_VACUUM_PIPE_RE = re.compile(r"(真空管道|外压管道|真空或外压)")

_LEAK_METHOD_RE = re.compile(r"(泄漏试验|气密性试验|气密试验|泄漏性试验|真空试验|卤素|氦)")
_LEAK_PRESSURE_RE = re.compile(r"(?:泄漏试验压力|气密性?试验压力|泄漏性试验压力)\s*[:：]?\s*(?:为|取)?\s*(\d+(?:\.\d+)?)\s*MPa", re.IGNORECASE)
_LEAK_CRITERIA_RE = re.compile(r"(无泄漏|发泡剂|皂液|压力降\s*[^\n。；;]{0,15}|保压\s*\d+\s*(?:min|分钟))")

_STD_ID_FIXES = {"GB/T": "GBT", "GB": "GB", "NB/T": "NBT", "JB/T": "JBT", "HG/T": "HGT", "SY/T": "SYT", "SH/T": "SHT", "TSG": "TSG"}


def standard_ref_id(code: str) -> str:
    """"GB/T 20801.1-2025" → "STD-GBT-20801.1-2025"，与规则包 standardRef 同一写法。"""
    text = regulation_code(code).upper().replace("—", "-").replace("–", "-")
    match = re.match(r"([A-Z]+(?:/T)?)\s*([A-Z0-9.\-]+)", text)
    if not match:
        return f"STD-{re.sub(r'[^A-Z0-9.]+', '-', text)}"
    prefix = _STD_ID_FIXES.get(match.group(1), match.group(1).replace("/", ""))
    return f"STD-{prefix}-{match.group(2)}"


def _domain(specified: bool, requirements: dict[str, Any], standard_refs: list[str], source: dict[str, Any]) -> dict[str, Any]:
    return {"specified": specified, "requirements": {key: value for key, value in requirements.items() if value not in (None, "")}, "standardRefs": standard_refs, "source": source}


# 一份设计说明里常常写了多条管线各自的耐压试验。此前整段文本只取第一处匹配，
# 于是 PL-1 的液压 1.5MPa 被当成整个工程的数据，PL-2 那条低于下限的气压试验完全不可见。
# 这里按句切开、逐条抽取，能归到具体管线就带上管线号。
_PRESSURE_SENTENCE_SPLIT_RE = re.compile(r"[。；;\n]")
_PIPELINE_REF_RE = re.compile(r"(?:管道|管线|管段)\s*([A-Za-z0-9][A-Za-z0-9\-_/]{0,23})")


def pressure_test_statements(text: str) -> list[dict[str, Any]]:
    """把文本里每一条耐压试验陈述单独取出来；不做跨句合并，也不猜归属。"""
    statements: list[dict[str, Any]] = []
    for sentence in _PRESSURE_SENTENCE_SPLIT_RE.split(text or ""):
        if not sentence.strip():
            continue
        method = _PRESSURE_METHOD_RE.search(sentence)
        pressure = _TEST_PRESSURE_RE.search(sentence)
        ratio = _TEST_RATIO_RE.search(sentence)
        if not (method or pressure or ratio):
            continue
        if method and method.group(1) in {"耐压试验", "压力试验"} and not (pressure or ratio):
            continue
        reference = _PIPELINE_REF_RE.search(sentence)
        statements.append({
            "objectRef": reference.group(1) if reference else None,
            "method": method.group(1) if method else None,
            "testPressureMPa": float(pressure.group(1)) if pressure else None,
            "testPressureRatio": float(ratio.group(1)) if ratio else None,
            "sourceText": sentence.strip(),
        })
    return statements


def design_special_requirements(text: str, pipelines: list[dict[str, Any]], *, source: dict[str, Any] | None = None) -> dict[str, Any]:
    """从设计说明/设计规定文本抽四领域要求；数值判定（试验压力倍数）在这里算好，规则只比布尔与存在性。"""
    text = text or ""
    standard_refs = list(dict.fromkeys(standard_ref_id(match.group(0)) for match in REGULATION_CODE_RE.finditer(text)))
    source = source or {}
    # This text projection has no per-test pipeline binding. A project maximum
    # is not the design pressure of the tested object, even if all values agree.
    candidate = pipelines[0].get("designPressureMPa") if len(pipelines) == 1 else None
    design_pressure = (float(candidate) if type(candidate) in (int, float)
                       and math.isfinite(candidate) and candidate > 0 else None)
    pressure_scope_issue = ("multiple_pipeline_scope_unresolved" if len(pipelines) > 1
                            else "design_pressure_missing_or_invalid" if design_pressure is None else None)


    ndt_details = design_ndt_requirements(text)
    ndt_methods = ndt_details["methods"]
    coverage_pct = ndt_details["coveragePercent"]
    # 按管线级别推缺省检查等级与体积检测比例（GB/T 20801.1-2025 8.3.1 / 表 42）：取本工程最严的一条
    # GC2 的等级看介质：有毒 → Ⅲ、泄漏危害性 → Ⅱ，都比缺省的 Ⅳ 严。
    # 资料没写毒性/泄漏危害性时不按 Ⅳ 一口咬定——那会把比例要求降下来，
    # 而这正是"标准里有、判定拿不到"最容易出错的地方。
    grade_levels = []
    undetermined: list[str] = []
    for item in pipelines:
        grade = str(item.get("pipelineGrade") or "")
        flags = medium_hazard_flags(
            toxicity=item.get("mediumToxicity"),
            leak_hazard=item.get("leakHazard"),
            medium=item.get("medium"),
            medium_property=item.get("mediumProperty"),
            flash_point_c=item.get("flashPointC"),
        )
        if grade.strip().upper() == "GC2" and not flags["determined"]:
            undetermined.append(item.get("pipelineId") or item.get("lineNo") or "未编号管线")
            continue
        grade_levels.append(inspection_level_for_grade(grade.strip(), toxic=flags["toxic"] is True, leak_hazard=flags["leakHazard"] is True))
    level_rank = {"Ⅰ": 1, "Ⅱ": 2, "Ⅲ": 3, "Ⅳ": 4, "Ⅴ": 5}
    strictest = min((lvl for lvl in grade_levels if lvl), key=lambda lvl: level_rank.get(lvl, 9), default=None)
    required_ratio_pct = volumetric_ndt_ratio(strictest) if not undetermined else None
    required_acceptance = ndt_details["requiredAcceptance"]
    acceptance_ok = ndt_details["acceptanceLevelMeetsRequirement"]
    method_rows = ndt_details["methodRequirements"]
    known_ratios = [row["coveragePercent"] for row in method_rows]
    coverage_ok = all(ratio >= required_ratio_pct for ratio in known_ratios) if required_ratio_pct is not None and known_ratios and all(ratio is not None for ratio in known_ratios) else None
    ndt = _domain(
        bool(ndt_methods and any(row["coveragePercent"] is not None or row["acceptanceLevel"] for row in method_rows)) or bool(re.search(r"无损检测", text) and ndt_methods),
        {
            "method": "、".join(ndt_methods) or None,
            "coverage": method_value_summary(method_rows, "coveragePercent", "%"),
            "coveragePercent": coverage_pct,
            "acceptanceCriteria": method_value_summary(method_rows, "acceptanceLevel", "级"),
            "requiredAcceptanceLevel": required_acceptance.get("level") if required_acceptance else None,
            "requiredAcceptanceTechnique": required_acceptance.get("technique") if required_acceptance else None,
            "acceptanceLevelMeetsRequirement": acceptance_ok,
            "methodRequirements": ndt_details["methodRequirements"],
            "requiredInspectionLevel": strictest,
            "requiredCoveragePercent": required_ratio_pct,
            # 这些 GC2 管线的检查等级取决于介质毒性/泄漏危害性，资料里没写，按缺省 Ⅳ 级算出来的
            # 比例可能偏低——把管线号列出来让人去补，而不是让它悄悄过去
            "inspectionLevelUndeterminedPipelines": undetermined or None,
            "coverageMeetsRequirement": coverage_ok,
        },
        standard_refs,
        source,
    )
    corrosion_methods = list(dict.fromkeys(match.group(1) for match in _CORROSION_RE.finditer(text)))
    coating = _COATING_CRITERIA_RE.search(text)
    corrosion = _domain(bool(corrosion_methods), {"protectionMethod": "、".join(corrosion_methods) or None, "acceptanceCriteria": coating.group(1).strip() if coating else None}, standard_refs, source)

    pressure_method = _PRESSURE_METHOD_RE.search(text)
    test_pressure = _TEST_PRESSURE_RE.search(text)
    ratio = _TEST_RATIO_RE.search(text)
    pressure_criteria = _PRESSURE_CRITERIA_RE.search(text)
    method_text = pressure_method.group(1) if pressure_method else None
    ratios = pressure_test_ratios()  # GB/T 20801.1-2025 8.6.1.3/8.6.1.4：液压 ≥1.5；气压 ≥1.1 且 ≤1.33
    methods = {"hydro" if match.group(1) in {"液压试验", "水压试验"} else match.group(1)
               for match in _PRESSURE_METHOD_RE.finditer(text)
               if match.group(1) not in {"耐压试验", "压力试验"}}
    is_pneumatic = methods == {"气压试验"}
    required_ratio = ratios["pneumatic"] if is_pneumatic else ratios["hydro"] if methods == {"hydro"} else None
    test_pressure_value = float(test_pressure.group(1)) if test_pressure else None
    yield_match = _YIELD_LIMIT_PRESSURE_RE.search(text)
    yield_limit_pressure = float(yield_match.group(1)) if yield_match else None
    yield_factor = ratios.get("pneumaticYieldFactor")
    yield_ceiling = (round(yield_limit_pressure * yield_factor, 6)
                     if is_pneumatic and yield_limit_pressure is not None and yield_factor is not None else None)
    exceeds_yield_ceiling = (test_pressure_value > yield_ceiling
                             if yield_ceiling is not None and test_pressure_value is not None else None)
    ratio_value, meets_ratio, exceeds_max = pressure_ratio_calculation(
        ratio.group(1) if ratio else None, test_pressure.group(1) if test_pressure else None,
        design_pressure, required_ratio, ratios["pneumaticMax"] if is_pneumatic else None)

    # ---- 8.6.1.3 b) 2) 温度修正与 d) 折减例外 -------------------------------------
    # 两者方向相反，各自只能推翻一个方向的结论：
    #   温度修正只会把要求**抬高** → 原本判"不符合"在任何修正下仍不符合；原本判"符合"
    #     在修正算不清前必须退回未决，否则就是拿 1.5 倍这一半冒充完整判定。
    #   折减例外只会把要求**降低** → 原本判"符合"仍符合；原本判"不符合"在例外成立且
    #     屈服强度/额定值取不到时必须退回未决，否则会误判成不符合。
    test_temperature_match = _TEST_TEMPERATURE_RE.search(text)
    test_temperature = float(test_temperature_match.group(1)) if test_temperature_match else None
    # 设计温度与设计压力同一口径：只有单条管线时才认，多条时归属不清，
    # 拿工程级温度去套某一次试验，正是上面注释警告的那类错误。
    temperature_candidate = pipelines[0].get("designTemperatureC") if len(pipelines) == 1 else None
    design_temperature = (float(temperature_candidate)
                          if type(temperature_candidate) in (int, float) and math.isfinite(temperature_candidate)
                          else None)
    stress_ratio_match = _ALLOWABLE_STRESS_RATIO_RE.search(text)
    stress_ratio = float(stress_ratio_match.group(1)) if stress_ratio_match else None
    is_hydro = methods == {"hydro"}
    if design_temperature is None:
        temperature_correction_applies = None
    elif test_temperature is None:
        # 试验温度未写明：无法排除设计温度高于试验温度，故按"可能适用"处理。
        temperature_correction_applies = None
    else:
        temperature_correction_applies = design_temperature > test_temperature
    corrected_ratio = (round(ratios["hydro"] * stress_ratio, 6)
                       if is_hydro and ratios["hydro"] is not None and stress_ratio is not None
                       and temperature_correction_applies is not False else None)
    reduction_exception = bool(_PRESSURE_REDUCTION_EXCEPTION_RE.search(text)) if is_hydro else None

    # 温度修正单独成一条判据，不去改 testPressureMeetsRatio 的含义——那个字段就是
    # 「按基础倍率比出来的结果」。混在一起会让"1.5 倍这一条到底判没判"说不清楚。
    ratio_undecided_reason = None
    temperature_correction_resolved = None
    if is_hydro:
        if temperature_correction_applies is False:
            temperature_correction_resolved = None  # 不适用，由判据的 applicabilityPath 处理
        elif corrected_ratio is not None and ratio_value is not None:
            temperature_correction_resolved = ratio_value >= corrected_ratio
        else:
            ratio_undecided_reason = "hydro_temperature_correction_unresolved"
    # 折减例外方向相反：它只会把要求降低，所以只可能把"不符合"退回未决，
    # 绝不可能把"不符合"变成"符合"，不存在误放行的风险。
    if is_hydro and meets_ratio is False and reduction_exception:
        meets_ratio = None
        ratio_undecided_reason = "hydro_reduction_exception_unresolved"

    gauge_accuracy_match = _GAUGE_ACCURACY_RE.search(text)
    gauge_count_match = _GAUGE_COUNT_RE.search(text)
    gauge_accuracy = float(gauge_accuracy_match.group(1)) if gauge_accuracy_match else None
    gauge_count = int(gauge_count_match.group(1)) if gauge_count_match else None
    vacuum_pipeline = bool(_VACUUM_PIPE_RE.search(text))
    # 多条陈述时不再对外给单一的方法与压力：那等于把某一条管线的数据当成整个工程的。
    statements = pressure_test_statements(text)
    distinct = {(row["method"], row["testPressureMPa"], row["testPressureRatio"]) for row in statements}
    multiple_objects = len(distinct) > 1
    if multiple_objects:
        method_text = "、".join(dict.fromkeys(row["method"] for row in statements if row["method"])) or None
        test_pressure_value = None
        ratio_value = None
        meets_ratio = exceeds_max = exceeds_yield_ceiling = None
        yield_ceiling = None
    object_mapping_resolved = None if multiple_objects else (True if statements else None)
    pressure_test = _domain(
        bool(pressure_method or test_pressure),
        {
            "method": method_text,
            # None = 归属不清（多条陈述各自对应不同对象）；判据把 None 当未决，
            # 不会因为"没写不符合"而放过，也不会拿第一条冒充整个工程。
            "objectMappingResolved": object_mapping_resolved,
            "pressureTestStatements": deepcopy(statements) if multiple_objects else None,
            "testPressure": f"{test_pressure_value}MPa" if test_pressure_value is not None else (f"{ratio.group(1)}倍设计压力" if ratio else None),
            "testPressureMPa": test_pressure_value,
            "testPressureRatio": ratio_value,
            "requiredTestPressureRatio": required_ratio,
            "designPressureScopeIssue": pressure_scope_issue if ratio is None else None,
            "pressureRatioConflict": pressure_ratio_conflict(
                ratio.group(1) if ratio else None, test_pressure.group(1) if test_pressure else None, design_pressure),
            "testPressureMeetsRatio": meets_ratio,
            # 温度修正（公式54）与折减例外（8.6.1.3 d）各自只能推翻一个方向的结论；
            # 退回未决时给出原因，让报告说得清"为什么判不了"，而不是含糊的证据不足。
            "testTemperatureC": test_temperature,
            "hydroTest": is_hydro,
            # None = 判不了（设计温度或 S1/S2 取不到）；判据把 None 当未决，
            # 不会因为基础的 1.5 倍通过就宣布符合。
            "temperatureCorrectionApplies": temperature_correction_applies,
            "temperatureCorrectionResolved": temperature_correction_resolved,
            "allowableStressRatioS1S2": stress_ratio,
            "temperatureCorrectedRatio": corrected_ratio,
            "ratioReductionExceptionDocumented": reduction_exception,
            "ratioUndecidedReason": ratio_undecided_reason,
            # 8.6.1.2.5 试验用压力表：精度不低于 1.6 级、不少于 2 块
            "gaugeAccuracyClass": gauge_accuracy,
            "gaugeAccuracyMeetsRequirement": (gauge_accuracy <= 1.6) if gauge_accuracy is not None else None,
            "gaugeCount": gauge_count,
            "gaugeCountMeetsRequirement": (gauge_count >= 2) if gauge_count is not None else None,
            # 8.6.1.1.6 真空或外压管道：以内外压力差的 1.5 倍且不小于 105 kPa 做内压试验
            "vacuumOrExternalPressurePipeline": vacuum_pipeline,
            # 气压试验有上限：超过 1.33 倍设计压力是不符合，不是"更保险"
            "pneumaticTest": True if is_pneumatic else False if methods == {"hydro"} else None,
            "maxTestPressureRatio": ratios["pneumaticMax"] if is_pneumatic else None,
            "testPressureExceedsMax": exceeds_max,
            # 气压试验的第二个上限（8.6.1.4 e) 2）：屈服强度极限时试验压力的 90%，与 1.33 倍取较小者。
            # 算不出来时保持 None——凭据式判据会把 None 判成证据不足，不会当成"没超过"。
            "yieldLimitPressureMPa": yield_limit_pressure,
            "pneumaticYieldCeilingMPa": yield_ceiling,
            "testPressureExceedsYieldCeiling": exceeds_yield_ceiling,
            "acceptanceCriteria": pressure_criteria.group(1) if pressure_criteria else None,
        },
        standard_refs,
        source,
    )
    leak_method = _LEAK_METHOD_RE.search(text)
    leak_pressure = _LEAK_PRESSURE_RE.search(text)
    leak_criteria = _LEAK_CRITERIA_RE.search(text)
    leak_value = float(leak_pressure.group(1)) if leak_pressure else None
    leak_test = _domain(
        bool(leak_method),
        {
            "method": leak_method.group(1) if leak_method else None,
            "testPressure": f"{leak_value}MPa" if leak_value is not None else None,
            "testPressureMPa": leak_value,
            "designPressureMPa": design_pressure,
            "designPressureScopeIssue": pressure_scope_issue,
            "leakPressureNotBelowDesign": (leak_value >= design_pressure) if leak_value is not None and design_pressure else None,
            "acceptanceCriteria": leak_criteria.group(1) if leak_criteria else None,
        },
        standard_refs,
        source,
    )
    if not leak_test["specified"] and not any(leak_test_basis(item) for item in pipelines):
        # GB/T 20801.1-2025 8.6.2.1.1：只有输送泄漏危害性介质的管道才必须做泄漏试验。资料没写介质有毒／
        # 泄漏危害、特性表也没打 √ 时，设计没提泄漏试验不能算不符合（7F7270 蒸汽管道，特性表气密栏填「/」）。
        leak_test["requiredByMedium"] = None
    return {"domains": {"ndt": ndt, "corrosion": corrosion, "pressureTest": pressure_test, "leakTest": leak_test},
            "standardRefs": standard_refs, "misappliedStandards": misapplied_medium_standards(standard_refs, pipelines)}


# 只适用于特定介质的标准。GB/T 20801.5-2025 是《压力管道规范 工业管道 第5部分：氢用管道》
# （官方平台核实，2026-05-01 实施；2020 版第 5 部分是「检验与试验」，号相同、对象不同）。
# ECD202 设计说明 4.3/4.4.1 把它当成甲醇等有机液体管道的检验、试压依据（标准答案判不符合）。
_MEDIUM_SPECIFIC_STANDARDS = {
    "STD-GBT-20801.5-2025": {"title": "压力管道规范 工业管道 第5部分：氢用管道", "medium": "氢"},
}
_HYDROGEN_RE = re.compile(r"氢气|液氢|含氢|^氢$|^H\s*[2₂]$", re.IGNORECASE)


def _pipeline_media(pipeline: dict[str, Any]) -> list[str]:
    """一条管线读到的介质；行间冲突被置空时取冲突各方的值（都不是氢才算不是氢）。"""
    if pipeline.get("medium"):
        return [str(pipeline["medium"]).strip()]
    return [str(item.get("value")).strip() for conflict in pipeline.get("fieldConflicts") or []
            if conflict.get("field") == "medium" for item in conflict.get("sources") or [] if item.get("value")]


def misapplied_medium_standards(standard_refs: list[str], pipelines: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """设计引用了只适用于某种介质的标准，而本工程每条管线的介质都读得出、且都不是那种介质。

    有一条管线介质读不出就不下结论（可能就是氢）；只说「引用对象不符」，不替设计挑该引哪一本。
    """
    findings = []
    for ref in standard_refs:
        spec = _MEDIUM_SPECIFIC_STANDARDS.get(ref)
        if not spec or not pipelines:
            continue
        media = [_pipeline_media(item) for item in pipelines]
        if any(not values for values in media):
            continue
        flat = sorted({value for values in media for value in values})
        if not any(_HYDROGEN_RE.search(value) for value in flat):
            findings.append({"standardRef": ref, "title": spec["title"], "requiredMedium": spec["medium"], "projectMedia": flat})
    return findings


def frozen_special_requirement_rules(business_pack_id: str | None = None) -> dict[str, Any]:
    """规则包 CLAUSE-PKG-R09 里冻结的 designSpecialRequirementRules（N-16）。"""
    pack = load_business_pack(str(business_pack_id or DEFAULT_BUSINESS_PACK_ID))
    for package in pack.get("standardClausePackages") or []:
        if isinstance(package, dict) and str(package.get("sourceRuleId") or "") == "R09":
            rules = package.get("designSpecialRequirementRules")
            return dict(rules) if isinstance(rules, dict) else {}
    return {}


# ── N-08/N-09：施工图审查见证材料 ─────────────────────────────────────────────
_WITNESS_TYPE_RULES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("review_approval_certificate", ("审查合格书", "审查合格证", "施工图审查合格", "审图合格")),
    ("owner_filing_receipt", ("备案回执", "备案表", "备案证明")),
    ("design_reply", ("设计回复", "回复意见", "修改回复", "答复")),
    ("review_opinion", ("审查意见", "审图意见", "审查报告", "图纸会审")),
)
_REVIEW_DATE_RE = re.compile(r"(?:审查日期|审图日期|审查完成日期|日期)\s*[:：]?\s*(\d{4})[-./年](\d{1,2})[-./月](\d{1,2})")
_ANY_DATE_RE = re.compile(r"(\d{4})[-./年](\d{1,2})[-./月](\d{1,2})")
_PROJECT_NAME_RE = re.compile(r"(?:工程名称|项目名称)\s*[:：]\s*([^\n，,。；;]{4,60})")
_ISSUER_RE = re.compile(r"(?:审查机构|审图机构|出具单位|审查单位)\s*[:：]\s*([一-龥（）()]{4,40}?(?:公司|院|所|中心|站))")
_VERSION_RE = re.compile(r"(?:版次|版本|版号)\s*[:：]?\s*([A-Za-z0-9.]{1,6})")


def _date_from(text: str, pattern: re.Pattern[str]) -> str | None:
    match = pattern.search(text or "")
    if not match:
        return None
    return f"{match.group(1)}-{int(match.group(2)):02d}-{int(match.group(3)):02d}"


def drawing_review_witness(documents: list[dict[str, Any]], texts: dict[str, str], project: dict[str, Any]) -> dict[str, Any]:
    """见证材料事实：类型口径、工程名称一致、审查日期早于开工、图纸版本一致、签章存在。缺的字段留 None 让规则判证据不足。"""
    candidates = []
    for document in documents:
        text = texts.get(str(document.get("documentVersionId")), "")
        head = f"{document.get('fileName') or ''}\n{text[:800]}".replace(" ", "")
        types = [code for code, keywords in _WITNESS_TYPE_RULES if any(keyword in head for keyword in keywords)]
        if document.get("documentType") == "drawing_review_record" and not types:
            types = ["review_opinion"]
        if types:
            candidates.append((document, text, types))
    if not candidates:
        return {"document": None, "witnessTypes": [], "issuer": {}, "signatures": {}, "candidateCount": 0}
    document, text, types = candidates[0]
    all_types = list(dict.fromkeys(code for _, _, codes in candidates for code in codes))
    project_name = str(project.get("name") or project.get("projectName") or "").strip()
    name_in_doc = (_PROJECT_NAME_RE.search(text) or [None, None])[1]
    name_in_doc = name_in_doc.strip() if isinstance(name_in_doc, str) else None
    matches = None
    if project_name and name_in_doc:
        matches = _normalize_name(name_in_doc) == _normalize_name(project_name) or _normalize_name(project_name) in _normalize_name(name_in_doc)
    elif project_name and project_name.replace(" ", "") in text.replace(" ", ""):
        name_in_doc, matches = project_name, True
    review_date = _date_from(text, _REVIEW_DATE_RE) or _date_from(text, _ANY_DATE_RE)
    construction_start = str(project.get("constructionStart") or "").strip()[:10] or None
    before = (review_date <= construction_start) if review_date and construction_start else None
    versions = list(dict.fromkeys(match.group(1) for match in _VERSION_RE.finditer(text)))
    current_versions = list(
        dict.fromkeys(
            match.group(1)
            for item in documents
            if item.get("documentType") not in ("drawing_review_record", "design_document_other")
            for match in _VERSION_RE.finditer(texts.get(str(item.get("documentVersionId")), ""))
        )
    )
    consistent = (set(versions) <= set(current_versions)) if versions and current_versions else None
    issuer_match = _ISSUER_RE.search(text)
    roles = list(document.get("signatureRoles") or [])
    seal_texts = list(document.get("sealTexts") or [])
    return {
        "document": {key: document.get(key) for key in ("documentId", "documentVersionId", "documentType", "fileName", "bodyUploaded", "evidenceRefs")},
        "witnessTypes": all_types,
        "candidateCount": len(candidates),
        "issuer": {
            "name": issuer_match.group(1) if issuer_match else None,
            "projectNameInDocument": name_in_doc,
            "expectedProjectName": project_name or None,
            "projectNameMatches": matches,
        },
        "reviewDate": review_date,
        "constructionStart": construction_start,
        "reviewBeforeConstruction": before,
        "drawingVersions": versions,
        "currentDrawingVersions": current_versions,
        "drawingVersionConsistent": consistent,
        "signatures": {"roles": roles, "sealPresent": bool(seal_texts), "sealTexts": seal_texts},
    }


def _normalize_name(value: str) -> str:
    return re.sub(r"[\s（）()·\-—]", "", value or "")


def design_standard_references(texts: dict[str, str], review_date: str | None) -> dict[str, Any]:
    """N-03：设计文件引用的规范/标准编号 → 本地时间线状态（TSG）；未收录的标为需在线查询。"""
    codes: list[str] = []
    for text in texts.values():
        for match in REGULATION_CODE_RE.finditer(text or ""):
            code = regulation_code(match.group(0))
            if code not in codes:
                codes.append(code)
    references = [standard_reference_fact(code, review_date) for code in codes]
    return {
        "standardReferences": references,
        "reviewDate": review_date,
        "versionStatus": {item["standardRef"]: item["timelineStatus"] for item in references},
        "requiresOnlineLookup": [item["standardRef"] for item in references if item.get("requiresOnlineLookup")],
    }
