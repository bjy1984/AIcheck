from __future__ import annotations

import re
from collections.abc import Callable
from decimal import Decimal
from typing import Any

from libs.review_orchestrator.deterministic_tools import (
    check,
    decimal,
    normalize_value,
    parse_date,
    result,
)
from libs.review_tools.installation_domain_rules import (
    evaluate_r10_comparison_table,
    evaluate_r10_compliance_declaration,
    evaluate_r10_standard_adoption,
    evaluate_r43_material_certificate,
    evaluate_r44_coating_construction,
    evaluate_r46_cathodic_protection,
    evaluate_r47_static_grounding,
    evaluate_r48_weld_layout,
    evaluate_r49_crossing_construction,
    evaluate_r50_sleeve_insulation,
    evaluate_r52_prefabrication,
    evaluate_r53_equipment_connection,
    evaluate_r53_installation_connections,
    evaluate_r54_compensator,
    evaluate_r55_supports,
    evaluate_r56_accessory_documents,
    evaluate_r56_accessory_installation,
    evaluate_r57_safety_valve_calibration,
    evaluate_r58_emergency_valve_test,
)
from libs.review_tools.leak_test_rules import (
    evaluate_r64_alternative_test,
    evaluate_r66_leak_test_conditions,
    evaluate_r67_leak_test_method,
)
from libs.review_tools.r11_approval import evaluate_r11_approval
from libs.review_tools.r11_parameters import evaluate_r11_project_parameters
from libs.review_tools.r11_process_standards import evaluate_r11_process_standards
from libs.review_tools.r13_tools import (
    classify_r13_component_requirements,
    evaluate_r13_supervision_certificate_completeness,
    evaluate_r13_type_test_coverage,
)
from libs.review_tools.r14_tools import (
    classify_r14_component_applicability,
    evaluate_r14_component_design_match,
    evaluate_r14_pressure_compatibility,
    evaluate_r14_special_report_coverage,
    resolve_r14_required_inspection_items,
)
from libs.review_tools.r15_tools import (
    classify_r15_foreign_manufacturing_applicability,
    classify_r15_regulatory_requirements,
    evaluate_r15_manufacturing_inspection_route,
    evaluate_r15_manufacturing_license_coverage,
    evaluate_r15_type_test_coverage,
)
from libs.review_tools.r16_tools import (
    evaluate_r16_batch_traceability,
    evaluate_r16_quality_certificate_batch_coverage,
    evaluate_r16_quality_certificate_content,
    evaluate_r16_quality_certificate_design_match,
    evaluate_r16_quality_certificate_form_and_seals,
    evaluate_r16_quality_certificate_results,
    resolve_r16_product_standard_profile,
)
from libs.review_tools.r17_tools import (
    evaluate_r17_acceptance_procedure,
    evaluate_r17_arrival_acceptance_batch_coverage,
    evaluate_r17_nonconformance_control,
    evaluate_r17_sampling_witness_chain,
    resolve_r17_sampling_retest_requirement,
)
from libs.review_tools.r18_tools import (
    classify_r18_material_test_applicability,
    evaluate_r18_material_ndt_report_completeness,
    evaluate_r18_material_report_approval_procedure,
    evaluate_r18_material_retest_report_completeness,
    evaluate_r18_material_test_results_and_traceability,
    resolve_r18_material_test_requirement_profile,
)
from libs.review_tools.r19_tools import validate_r19_semantic_judgment
from libs.review_tools.r20_r23_tools import (
    classify_r20_new_material_applicability,
    evaluate_r20_new_material_procedure,
    evaluate_r21_mark_transfer,
    evaluate_r22_material_substitution,
    evaluate_r23_valve_sampling,
    evaluate_r23_valve_test_records,
    resolve_r23_valve_test_basis,
)
from libs.review_tools.r24_r34_tools import (
    check_wps_pqr_coverage as check_r25_wps_pqr_coverage,
)
from libs.review_tools.r24_r34_tools import (
    evaluate_heat_treatment as evaluate_r32_r34_heat_treatment,
)
from libs.review_tools.r24_r34_tools import (
    evaluate_heat_treatment_instruments as evaluate_r33_heat_treatment_instruments,
)
from libs.review_tools.r24_r34_tools import (
    evaluate_pipe_fit_up as evaluate_r28_pipe_fit_up,
)
from libs.review_tools.r24_r34_tools import (
    evaluate_weld_appearance as evaluate_r30_weld_appearance,
)
from libs.review_tools.r24_r34_tools import (
    evaluate_weld_repair as evaluate_r31_weld_repair,
)
from libs.review_tools.r24_r34_tools import (
    evaluate_welding_consumable as evaluate_r26_welding_consumable,
)
from libs.review_tools.r24_r34_tools import (
    evaluate_welding_consumable_control as evaluate_r27_welding_consumable_control,
)
from libs.review_tools.r24_r34_tools import (
    evaluate_welding_process as evaluate_r29_welding_process,
)
from libs.review_tools.r24_r34_tools import (
    resolve_pwht_applicability,
)
from libs.review_tools.r35_tools import evaluate_ndt_quality_system
from libs.review_tools.r36_tools import evaluate_r36_ndt_plan
from libs.review_tools.r37_closure import evaluate_r37_defect_closure
from libs.review_tools.r37_progressive import evaluate_r37_progressive_inspection
from libs.review_tools.r37_reinspection import evaluate_r37_reinspection
from libs.review_tools.r37_tools import evaluate_ndt_nonconformance
from libs.review_tools.r39_approval import evaluate_r39_approval_chain
from libs.review_tools.r39_content import evaluate_r39_document_content
from libs.review_tools.r39_inventory_consistency import evaluate_r39_inventory_consistency
from libs.review_tools.r39_pt import evaluate_r39_pt_emulsifier_application
from libs.review_tools.r39_reference import evaluate_r39_procedure_reference
from libs.review_tools.r39_tools import evaluate_r39_first_use_validation
from libs.review_tools.r40_conclusions import evaluate_r40_conclusions
from libs.review_tools.r40_parameters import evaluate_r40_parameters
from libs.review_tools.r40_records import evaluate_r40_records
from libs.review_tools.r45_holiday_test import evaluate_r45_holiday_test
from libs.review_tools.r63_stress_analysis import evaluate_r63_stress_analysis
from libs.review_tools.r68_blowing_cleaning import evaluate_r68_blowing_cleaning

COMMON_TOOL_NAMES = (
    "check_required",
    "check_scope_coverage",
    "check_cross_document_match",
    "check_signature_completeness",
    "check_numeric_range",
    "check_conditional_requirement",
    "check_sampling_requirement",
    "check_document_set_completeness",
    "check_standard_version_active",
    "check_traceability",
)

DOMAIN_TOOL_NAMES = (
    "check_license_registry_match",
    "classify_r13_component_requirements",
    "classify_r14_component_applicability",
    "classify_r15_foreign_manufacturing_applicability",
    "classify_r15_regulatory_requirements",
    "classify_r18_material_test_applicability",
    "check_ndt_personnel_coverage",
    "check_installation_license_scope",
    "check_wps_pqr_coverage",
    "decode_ndt_approval_item_codes",
    "evaluate_calculation_document_consistency",
    "evaluate_alternative_standard",
    "evaluate_blowing_cleaning",
    "evaluate_component_manufacturer_scope",
    "evaluate_r11_project_parameters",
    "evaluate_r11_process_standards",
    "evaluate_r45_holiday_test",
    "evaluate_r64_alternative_test",
    "evaluate_r66_leak_test_conditions",
    "evaluate_r67_leak_test_method",
    "evaluate_r63_stress_analysis",
    "evaluate_r68_blowing_cleaning",
    "evaluate_r10_standard_adoption",
    "evaluate_r10_compliance_declaration",
    "evaluate_r10_comparison_table",
    "evaluate_r56_accessory_documents",
    "evaluate_r56_accessory_installation",
    "evaluate_r57_safety_valve_calibration",
    "evaluate_r58_emergency_valve_test",
    "evaluate_r43_material_certificate",
    "evaluate_r44_coating_construction",
    "evaluate_r46_cathodic_protection",
    "evaluate_r47_static_grounding",
    "evaluate_r48_weld_layout",
    "evaluate_r49_crossing_construction",
    "evaluate_r50_sleeve_insulation",
    "evaluate_r52_prefabrication",
    "evaluate_r53_installation_connections",
    "evaluate_r53_equipment_connection",
    "evaluate_r54_compensator",
    "evaluate_r55_supports",
    "evaluate_construction_plan",
    "evaluate_corrosion_protection",
    "evaluate_design_approval_level",
    "evaluate_design_document_approval",
    "evaluate_design_change_approval",
    "evaluate_design_special_requirements",
    "evaluate_drawing_review_witness",
    "evaluate_heat_treatment",
    "evaluate_heat_treatment_instruments",
    "evaluate_installation_license_scope",
    "evaluate_leak_test",
    "evaluate_material_component",
    "evaluate_ndt_nonconformance",
    "evaluate_ndt_organization_scope",
    "evaluate_ndt_agencies",
    "evaluate_ndt_process",
    "evaluate_r40_parameters",
    "evaluate_r40_conclusions",
    "evaluate_ndt_quality_system",
    "evaluate_r36_ndt_plan",
    "evaluate_r39_first_use_validation",
    "evaluate_r39_approval_chain",
    "evaluate_r39_procedure_reference",
    "evaluate_r39_document_content",
    "evaluate_r39_inventory_consistency",
    "evaluate_r39_pt_emulsifier_application",
    "evaluate_r37_reinspection",
    "evaluate_r37_progressive_inspection",
    "evaluate_r37_defect_closure",
    "evaluate_pipe_fit_up",
    "evaluate_pipeline_installation",
    "evaluate_pressure_test",
    "evaluate_r13_supervision_certificate_completeness",
    "evaluate_r13_type_test_coverage",
    "evaluate_r14_component_design_match",
    "evaluate_r14_pressure_compatibility",
    "evaluate_r14_special_report_coverage",
    "resolve_r14_required_inspection_items",
    "evaluate_r15_manufacturing_inspection_route",
    "evaluate_r15_manufacturing_license_coverage",
    "evaluate_r15_type_test_coverage",
    "evaluate_r16_batch_traceability",
    "evaluate_r16_quality_certificate_batch_coverage",
    "evaluate_r16_quality_certificate_content",
    "evaluate_r16_quality_certificate_design_match",
    "evaluate_r16_quality_certificate_form_and_seals",
    "evaluate_r16_quality_certificate_results",
    "resolve_r16_product_standard_profile",
    "evaluate_r17_acceptance_procedure",
    "evaluate_r17_arrival_acceptance_batch_coverage",
    "evaluate_r17_nonconformance_control",
    "evaluate_r17_sampling_witness_chain",
    "resolve_r17_sampling_retest_requirement",
    "evaluate_r18_material_ndt_report_completeness",
    "evaluate_r18_material_report_approval_procedure",
    "evaluate_r18_material_retest_report_completeness",
    "evaluate_r18_material_test_results_and_traceability",
    "resolve_r18_material_test_requirement_profile",
    "validate_r19_semantic_judgment",
    "classify_r20_new_material_applicability",
    "evaluate_r20_new_material_procedure",
    "evaluate_r21_mark_transfer",
    "evaluate_r22_material_substitution",
    "resolve_r23_valve_test_basis",
    "resolve_pwht_applicability",
    "evaluate_r23_valve_sampling",
    "evaluate_r23_valve_test_records",
    "evaluate_rt_film",
    "evaluate_safety_accessory",
    "evaluate_stress_analysis",
    "evaluate_valve_test",
    "evaluate_weld_appearance",
    "evaluate_weld_repair",
    "evaluate_welding_consumable",
    "evaluate_welding_consumable_control",
    "evaluate_welding_process",
    "verify_design_license_seals",
)


BUSINESS_TOOL_CAPABILITIES = {
    "evaluate_r39_inventory_consistency": "核对R39引用、内容、签核和应用清单的文件版本对应关系及有来源的应用映射；清单不一致返回证据不足，不推定技术不符合或真实工程完整。",
    "evaluate_r40_conclusions": "核对同一事件记录与报告原文结论一致性，不重新判定检测标准符合性。",
    "evaluate_r40_parameters": "核对有来源的事件清单中明示参数要求与实测值，不补猜标准限值，不代替整条R40验收。",
    "evaluate_r39_pt_emulsifier_application": "按NB/T47013.5-2015第6.3.2核对指定文件、对象及事件的乳化剂施加方法，禁止刷涂、喷洒仅适用亲水型；不代替全部PT技术要求或整条R39验收。",
    "evaluate_r37_defect_closure": "重新计算完整累进与重检清单，按事件、对象及最新返修轮次核对每个缺陷的结案证据；不接受调用方预先声明通过。",
    "evaluate_r37_progressive_inspection": "R37按明确批次、相同件与焊工及缺陷记录核对累进检查覆盖和升级阶段；覆盖完成不代表缺陷修复或整批验收通过。",
    "evaluate_r37_reinspection": "按明确缺陷与返修轮次核对原检测方法、范围、验收准则及修复后重检结果；独立对象核对不代表批次累进检查完成。",
    "evaluate_r11_project_parameters": "按同一对象逐项比对所选施工方案与设计固定版本的明确参数；单位、对象、原文或要求清单不明时保留不足，不代替施工技术要求验收。",
    "evaluate_r64_alternative_test": "按冻结判据核对替代性试验：液压与气压都不切实际是否有书面依据、敏感性灵敏度是否达标、结论是否合格；不代替对免除前提本身的核验。",
    "evaluate_r66_leak_test_conditions": "按冻结判据核对泄漏试验条件：压力表检定有效期、气密性试验压力是否等于设计压力、超过 1.6MPa 是否取得三方同意；介质与温度只判是否记录。",
    "evaluate_r67_leak_test_method": "按冻结判据核对泄漏试验方法与报告：急性毒性介质的灵敏度门槛、以气密性代替敏感性是否经三方同意、报告项目是否齐全、结论是否合格。",
    "evaluate_r10_standard_adoption": "按冻结判据核对是否采用了其他标准：设计说明书是否载明设计依据与遵循的标准规范、结论是否与 TSG 31-2025 1.9 条一致、站场工艺管道是否用了准许的标准；只判识别这一步，申明与比照表由另两项判定。",
    "evaluate_r10_compliance_declaration": "按冻结判据核对符合性申明与比照表是否存在、是否载于设计文件或工程规定之中；只判有没有，申明内容是否属实需人工核验。",
    "evaluate_r10_comparison_table": "按冻结判据核对比照表覆盖：是否覆盖 TSG 31-2025 附件B 的 15 个行目、每行是否有符合性申明与两栏填写、不符合项是否按 1.9 条办理；每行的技术结论是否成立不在判定范围。",
    "evaluate_r56_accessory_documents": "按冻结判据核对安全附件证明文件：是否经型式试验合格且未超出证书覆盖范围、产品标准是否在附件B内否则是否提供比照表、出厂三类资料是否齐全、质量证明书是否由质量保证工程师签署并注明生产许可证编号、铭牌是否含许可证编号、材料质量证明书是否可追溯。",
    "evaluate_r56_accessory_installation": "按冻结判据核对安全附件现场选用与安装：规格型号是否符合设计、总泄放量是否满足系统、进出口流道面积是否不小于端口、安全阀是否铅直安装且入口压力损失不超过整定压力 3%、爆破片是否无损伤同轴且铭牌可见、紧急切断阀切断型式与安装方位是否正确。",
    "evaluate_r57_safety_valve_calibration": "按冻结判据核对安全阀校验报告：校验周期是否不超过 5 年、校验介质是否与使用介质对应、整定压力是否做满 3 次重复性试验且均合格、密封试验是否合格、在线校验是否有正当理由、报告项目是否齐全并签署。",
    "evaluate_r58_emergency_valve_test": "按冻结判据核对紧急切断阀性能测试：出厂检验项目是否齐全、多功能阀是否逐项试验、质量证明书与铭牌项目是否完整并签章、使用期间定期自行检查是否进行、异常情况是否停用修理或更换。",
    "evaluate_r43_material_certificate": "按冻结判据核对检查合格证和记录：是否审阅合格证、质量证明书与标记、材料与组成件是否为规定等级、是否已经过要求的热处理检查和试验、是否向检验人员提交质量控制执行的证明文件；证书真伪与签署权限属人工核验。",
    "evaluate_r44_coating_construction": "按冻结判据核对防腐、补口、补伤：组对前预制防腐层是否检查、补口补伤是否 100% 漏点检测且无漏点、厚度是否四方位测点并满足设计、粘结力是否检测评定、回填后是否全线破损点定位检测、定向钻穿越段电阻率是否不小于 5000 Ω·m²、质量证明文件是否完整且可追溯。",
    "evaluate_r46_cathodic_protection": "按冻结判据核对阴极保护施工与验收：绝缘装置两侧电阻是否大于 10 MΩ 且测试条件符合、牺牲阳极填包料是否完全包覆、强制电流电源额定参数是否符合设计、通电前电缆是否已正确连接、交接验收六类技术文件是否齐全、安装记录项目是否完整。",
    "evaluate_r47_static_grounding": "按冻结判据核对静电接地：接头跨接电阻是否不大于 0.03Ω、对地电阻是否不大于 100Ω（山区等高土壤电阻率场所 1000Ω）、不锈钢与有色金属管道是否用同材质连接板过渡、安装后是否测试并在超限时调整。",
    "evaluate_r48_weld_layout": "按冻结判据核对焊缝设置：环焊缝间距是否满足壁厚倍数与 DN 门槛下限、距弯管起弯点与支吊架、开孔边缘的净距、焊缝上开孔与十字焊缝是否经无损检测合格、穿越处是否设套管且套管内环焊缝是否 100% 检测。",
    "evaluate_r49_crossing_construction": "按冻结判据核对穿跨越工程施工：穿越道路墙体楼板时是否加设套管或涵洞、套管内是否有焊缝、穿墙套管长度是否覆盖墙厚、穿楼板套管是否高出楼面 50 mm、管道与套管间是否填塞不燃材料、埋地段防腐与回填时序是否正确并留有隐蔽工程记录。",
    "evaluate_r50_sleeve_insulation": "按冻结判据核对套管防腐绝缘：防腐等级是否按土壤腐蚀性确定、穿越道路铁路及变深弯管处是否为特加强级、直埋段是否与地上管道绝缘隔断、钢套管间是否设绝缘支撑且两端以非导电材料密封。",
    "evaluate_r53_installation_connections": "按冻结判据核对布管与连接：是否强力对接、法兰平行度是否不大于 1 mm/200 mm、螺栓孔偏移是否不大于 3 mm、每对法兰是否只用 1 个垫片、GC1 法兰接头是否有经批准的书面程序、螺纹与卡套等其他连接的装配要求。",
    "evaluate_r52_prefabrication": "按冻结判据核对管道现场制作：热切割后是否清除熔渣、标记是否保存或移植、低温钢与不锈钢是否误用硬印、弯管不圆度是否不大于 8%（外压 3%）、褶皱高度与波浪间距、板焊管筒节长度与纵缝错开、棱角度与直度允差、斜接弯头是否全焊透。",
    "evaluate_r53_equipment_connection": "按冻结判据核对管道与设备的连接：是否在设备定位并紧固地脚螺栓后连接、动设备接口的平行度同心度是否在表 41 允许偏差内、最终连接时位移值是否小于 0.02／0.05 mm、试压吹扫合格后是否做复位检查。",
    "evaluate_r54_compensator": "按冻结判据核对补偿装置安装：导流标志是否与介质流向一致、是否用膨胀节变形弥补安装偏差、吊装是否作用在波纹管上、导向与固定支架安装完毕前是否做了压力试验、运输固定装置是否在正确时机拆除。",
    "evaluate_r55_supports": "按冻结判据核对支吊架：制作是否符合设计与产品文件、全焊透焊缝抽检是否不少于 20% 且长度不小于 200 mm、吊杆是否垂直、固定支架是否在预拉伸前固定、无补偿直管段是否只设一个固定支架、弹簧临时固定件拆除时机、滑动面是否卡涩。",
    "evaluate_r63_stress_analysis": "按冻结判据核对管道系统柔性（应力）分析报告：分析范围是否覆盖申请免除压力试验的全部系统、位移应力范围是否在限值内、当量循环次数超过 10^6 时是否另做疲劳分析、结论是否合格；8.6.1.7 要求三项前置同时满足，这里只核该声明，a) c) 两项本身由 R35／R36 与 R64／R67 判定。",
    "evaluate_r68_blowing_cleaning": "按冻结判据核对管道清理、吹扫和清洗：方案是否在安装前提出、吹洗方法是否按口径与介质选定、仪表阀门是否拆除或旁路、奥氏体不锈钢水冲洗氯离子是否不超过 50 mg/L、空气吹扫压力是否不超过设计压力、蒸汽吹扫顺序与临时管道措施、化学清洗防护与废液处理、吹洗后是否封闭防再污染。",
    "evaluate_r45_holiday_test": "按规则包冻结的判据核对防腐层电火花检测：仪器检定是否在有效期内、补口补伤是否 100% 漏点检测、发现漏点是否修补复检合格、报告项目是否齐全；该记没记判不符合，适用性不明保留证据不足。",
    "evaluate_r11_process_standards": "按规则包冻结的判据逐域核对所选施工方案里的焊接与试验内容是否满足施工标准：该写没写判不符合，写了但低于标准判不符合，适用性不明保留证据不足；判据与限值全部取自冻结规则，工具不自行推导。",
    "evaluate_r39_procedure_reference": "比对所选指导书引用的规程编号与版本；有来源的完整文件对清单按组核对并列出漏查项，不代替方法技术要求及整条规则验收。",
    "evaluate_r39_document_content": "按NB/T47013.1-2015第7.2.2/7.2.3核对规程或指导书必备内容；有来源的完整文件清单逐份核对并列漏查项，漏读与明确缺项分开，不代替技术参数或整条R39验收。",
    "evaluate_r39_approval_chain": "按有来源的质量体系要求核对文件同版本同审批周期的签批、授权、先后与人员分离；具来源的完整周期清单逐项核对并列漏查项，不默认角色或等级，不代替整条R39验收。",
    "evaluate_r39_first_use_validation": "按指导书版本、对象及事件核对首次应用验证；具来源的完整应用清单逐项执行并列出漏查事件，不代替验证有效性、技术符合性或整条R39。",
    "evaluate_r36_ndt_plan": "R36逐对象比对带证据的明确检测要求与方案方法、百分比、时机和验收级别，核对审批及人员设备准备事实；不自动生成标准限值或见证事实。",
    "evaluate_ndt_nonconformance": "R37核对明确的问题清单、处理程序、委托单、通知及反馈见证，按工程、机构、问题、对象与返修轮次匹配；不从文件存在推定处理完成。",
    "evaluate_ndt_quality_system": "核对R35结构化现场体系实施记录、项目和机构匹配及实际设备检定日期覆盖；仅有文件或通用规则参数不能判定符合。证据原文支持性另由证据门禁核验。",
    "check_license_registry_match": (
        "核对制造许可证 OCR 候选与人工官网核验记录；官网未查到、信息不一致或证照非有效状态时判定不符合，未完成核验时返回证据不足。"
    ),
    "check_installation_license_scope": (
        "按照GC1、GC2、GCD和A级锅炉安装资质的固定覆盖关系，判断安装许可证是否覆盖项目管道等级。"
    ),
    "classify_r20_new_material_applicability": (
        "按TSG 31-2025第2.1.3条区分非新材料、未列入任何专用材料标准的新材料，以及已列入其他专用材料标准的新材料；分类事实不足时停止自动判定。"
    ),
    "evaluate_r20_new_material_procedure": (
        "逐项核验新材料元件或安全附件的型式试验覆盖；对未列入任何专用材料标准的材料核验技术评审及批准手续，对已列入其他专用材料标准的材料核验必要性能数据。"
    ),
    "evaluate_r21_mark_transfer": (
        "核验材料标志移植记录、原标志至移植标志的追溯链、特殊材料种类抽查覆盖，以及硬印和色标方法限制；未发生标志移植时返回不适用。"
    ),
    "evaluate_r22_material_substitution": (
        "仅对实际实施的材料代用核验原设计单位书面批准、批准时间、代用范围及实际使用一致性；仅有未实施建议时返回不适用。"
    ),
    "resolve_r23_valve_test_basis": (
        "按设计文件、供货合同、缺省GB/T 13927-2022的优先级确定阀门试验依据，并识别设计与合同冲突或不支持的标准。"
    ),
    "evaluate_r23_valve_sampling": (
        "按GB/T 20801.1-2025第7.2.4条计算GC1、GC2、GC3阀门检验数量，核验工厂逐台见证豁免条件及抽样不合格后的整批处置。"
    ),
    "evaluate_r23_valve_test_records": (
        "逐台核验阀门施工记录和耐压试验报告的依据标准、壳体及密封试验介质、压力、保压时间、程序、泄漏与结论；规范参数未冻结时返回证据不足。"
    ),
    "check_wps_pqr_coverage": (
        "核验WPS/PQR审批与对应关系、WPS参数是否位于PQR评定范围内，并逐管线核验实际方法、材料和壁厚及施焊参数覆盖。"
    ),
    "evaluate_welding_consumable": (
        "按设计牌号规格、产品标准限值、MTC化学及力学实测数据、实物批号和超库存期复验记录审核焊材；缺少已冻结产品标准限值时返回证据不足。"
    ),
    "evaluate_welding_consumable_control": (
        "联查焊材验收、保管温湿度、烘干保温、领用、使用与回收记录，识别混用、过期及批号追溯中断。"
    ),
    "evaluate_pipe_fit_up": (
        "按材料类别和壁厚计算错边量限值，核验组对间隙、坡口角度及禁止强行组对要求。"
    ),
    "evaluate_welding_process": (
        "核验施焊记录参数与焊缝标识追溯，并要求R24焊工资格覆盖和R25 WPS/PQR覆盖结果同时成立。"
    ),
    "evaluate_weld_appearance": (
        "按GB/T 20801.1-2025表43的检验等级、接头类型和壁厚核验裂纹、未熔合、气孔夹渣、咬边和余高；宽度仅按设计/WPS明确限值判断。"
    ),
    "evaluate_weld_repair": (
        "核验返修申请、原因与返修工艺、同一部位超过2次的专项措施及技术负责人批准、返修后同方法复检和必要的重新热处理。"
    ),
    "resolve_pwht_applicability": (
        "按材料组、控制厚度、强度和接头例外统一解析焊后热处理适用性，为R32至R34生成稳定适用性键和表36规则档案。"
    ),
    "evaluate_heat_treatment": (
        "分别审核R32热处理工艺卡和R34曲线/报告/硬度：复用统一适用性规则，核验审批、评定依据、温度速率及材料条件化硬度限值。"
    ),
    "evaluate_heat_treatment_instruments": (
        "核验热电偶、温控仪和自动记录仪的校准证书有效性及测温点布置图。"
    ),
    "classify_r13_component_requirements": (
        "依据TSG D7006-2020第1.2.1条、附件A1.2和市场监管总局2021年第41号公告附件1注三、注四，"
        "逐项判定设计材料表中的压力管道元件是否触发制造监检、型式试验及监检粒度；未知类别返回证据不足。"
    ),
    "decode_ndt_approval_item_codes": (
        "按照TSG Z7002-2022附件A表A-1解码检测机构核准项目代码；未知代码返回证据不足。"
    ),
    "evaluate_ndt_agencies": (
        "按检测机构分别核验核准证与检测方案机构名称、核准项目代码的方法覆盖和施工计划工期有效期。"
    ),
    "evaluate_calculation_document_consistency": (
        "逐份核验强度计算书和管道应力计算书本体、覆盖管线及其与设计文件的结构化参数比较结果。"
    ),
    "evaluate_design_document_approval": (
        "逐份核验主要设计文件本体和签字角色，并根据文件覆盖的管道级别、设计压力和设计温度，"
        "确定执行三级或四级批准程序。"
    ),
    "evaluate_design_change_approval": (
        "逐份核验设计变更书面批准文件的原设计单位批准、文件本体及按受影响设计文件和管道条件确定的三级或四级签字。"
    ),
    "evaluate_design_special_requirements": (
        "核验设计说明是否对无损检测、防腐、耐压试验和泄漏试验规定了具体要求，并按冻结标准规则逐领域判断符合性。"
    ),
    "evaluate_drawing_review_witness": (
        "核验施工图审查见证材料：文件类型属于认定口径、文件中的工程名称与本工程一致、审查日期早于开工、图纸版本与当前施工图一致、签章存在。"
    ),
    "evaluate_r13_supervision_certificate_completeness": (
        "对需制造监检的埋弧焊钢管、聚乙烯管和指定元件组合装置，按批次或台件核对制造监督检验证书是否齐全、合格且可追溯。"
    ),
    "evaluate_r13_type_test_coverage": (
        "逐项核对型式试验证书或报告的产品类别、制造单位、材料、结构、制造工艺及规格/压力范围是否覆盖设计材料表中的实际元件。"
    ),
    "classify_r14_component_applicability": (
        "逐项确认管道组成件是否不需要制造许可、制造监检和型式试验；任一要求无法分类时返回证据不足，并将需许可或监检/型式试验的元件分别路由至R12或R13。"
    ),
    "evaluate_r14_component_design_match": (
        "按元件类型、规格、批号和管线号关联出厂检验报告，逐项核对元件等级、材质及报告结论是否符合设计材料表。"
    ),
    "resolve_r14_required_inspection_items": (
        "根据设计文件明确要求和已冻结的具体产品标准规则，逐项确定光谱、硬度、金相、无损检测和耐压试验等必检项目；规则未覆盖时禁止推断。"
    ),
    "evaluate_r14_special_report_coverage": (
        "按元件、规格和批号核对必需的光谱、硬度、金相、无损检测及耐压试验报告是否齐全、关联正确且结论合格。"
    ),
    "evaluate_r14_pressure_compatibility": (
        "按管线号关联材料表、管道特性表、出厂检验报告和专项报告，判断元件额定压力等级是否覆盖管线要求；不支持的Class换算返回证据不足。"
    ),
    "classify_r15_foreign_manufacturing_applicability": (
        "仅依据制造国家、制造地点或明确的境外制造结构化事实，逐项判定R15适用性；不得以境外材料牌号替代境外制造事实。"
    ),
    "classify_r15_regulatory_requirements": (
        "依据TSG 31-2025第1.10、2.2.1.5条和TSG D7006-2020附件D D2.4.1，逐项分类制造许可、型式试验和制造监检要求；无法分类时返回证据不足。"
    ),
    "evaluate_r15_manufacturing_license_coverage": (
        "对需要制造许可的境外制造元件逐项核对制造单位、官网人工核验状态和许可范围，确认相应制造许可覆盖工程实际产品。"
    ),
    "evaluate_r15_type_test_coverage": (
        "对有型式试验要求的境外制造元件逐项核对制造单位、产品类别、材料、结构、制造工艺及规格/压力范围。"
    ),
    "evaluate_r15_manufacturing_inspection_route": (
        "对需要制造监检的境外制造元件，按境外完成制造监检、到岸检验或随锅炉/压力容器整机检验三条路径核验证书或检验记录。"
    ),
    "resolve_r16_product_standard_profile": (
        "按设计文件中的产品执行标准，将元件路由到已冻结的GB/T产品标准规则；标准未建模时返回证据不足，禁止由模型猜测。"
    ),
    "evaluate_r16_quality_certificate_batch_coverage": (
        "按产品、规格、炉批号或产品编号逐项核验本工程到货元件是否具有唯一对应的产品质量证明文件。"
    ),
    "evaluate_r16_quality_certificate_form_and_seals": (
        "识别质量证明文件为原件或复印件；原件核验制造单位质量检验章，复印件核验经营单位公章和经办负责人章。"
    ),
    "evaluate_r16_quality_certificate_design_match": (
        "逐批核对质量证明文件中的制造单位、产品、规格、材质、执行标准和交货状态与设计材料表及订货要求。"
    ),
    "evaluate_r16_quality_certificate_content": (
        "依据已冻结的具体产品标准和设计特殊要求，核验质量证明文件必需字段、出厂检验项目及合格结论是否齐全。"
    ),
    "evaluate_r16_quality_certificate_results": (
        "仅使用结构化验收限值核验质量证明文件中的化学、力学及专项检验数值；限值未冻结时返回证据不足。"
    ),
    "evaluate_r16_batch_traceability": (
        "核验设计材料表、产品质量证明文件和实物标识的炉号、批号或产品编号形成同一追溯链。"
    ),
    "evaluate_r17_arrival_acceptance_batch_coverage": (
        "按产品、规格、炉批号或产品编号核验每批到货元件是否存在唯一对应的验收记录。"
    ),
    "evaluate_r17_acceptance_procedure": (
        "核验到货验收是否执行质量证明、身份标识、外观、尺寸和结论记录等质量体系步骤，并具有验收签字。"
    ),
    "resolve_r17_sampling_retest_requirement": (
        "根据设计明确要求或冻结的抽样规则逐批确定是否需要抽样复验；触发条件不明时返回证据不足。"
    ),
    "evaluate_r17_sampling_witness_chain": (
        "对需要抽样复验的批次核对取样见证记录、见证角色、样品编号和复验报告的连续证据链。"
    ),
    "evaluate_r17_nonconformance_control": (
        "对验收不合格批次核验隔离、处置和放行批准记录，防止未受控材料投入使用。"
    ),
    "classify_r18_material_test_applicability": (
        "逐批识别材料复验和材料本体无损检测是否适用；R18仅在规则或设计明确要求进行时进入报告审查。"
    ),
    "resolve_r18_material_test_requirement_profile": (
        "将适用批次绑定到具体产品标准、复验项目、材料无损检测方法和结构化验收限值，规则不完整时禁止判定符合。"
    ),
    "evaluate_r18_material_retest_report_completeness": (
        "对需要材料复验的批次核验复验报告是否存在，并覆盖规则要求的全部复验项目。"
    ),
    "evaluate_r18_material_ndt_report_completeness": (
        "对需要材料本体无损检测的批次核验专用检测报告是否存在，并覆盖要求的检测方法。"
    ),
    "evaluate_r18_material_report_approval_procedure": (
        "核验材料复验及材料无损检测报告的批准程序和试验、审核、批准等签字角色。"
    ),
    "evaluate_r18_material_test_results_and_traceability": (
        "核验复验/NDT报告结论、结构化数值限值以及材料批号—样品号—报告号追溯链。"
    ),
    "validate_r19_semantic_judgment": (
        "校验R19由LLM形成的逐原子项语义判断是否符合输出Schema，是否引用已登记的EvidenceRef和固定ClauseRef；"
        "本Tool只校验判断记录，不生成或改写业务结论。"
    ),
    "verify_design_license_seals": (
        "依据TSG 31-2025第3.1.2条，逐份核验重新出具的管道图纸目录和管道布置图上的压力管道设计许可印章。"
    ),
}


BUSINESS_TOOL_DESCRIPTORS: list[dict[str, Any]] = [
    {
        "name": name,
        "capability": BUSINESS_TOOL_CAPABILITIES.get(
            name,
            "执行结构化、确定性业务规则；事实或规则参数不足时禁止判定符合。",
        ),
        "inputSchema": (
            {
                "licenseCandidates": ["object"],
                "registryVerifications": ["object"],
                "ruleVersion": "string?",
            }
            if name == "check_license_registry_match"
            else {"profile": "string", "projectId": "string?", "scope": "object?", "signatures": ["object?"],
                  "ownerApproval": "object?", "planUsage": "object?", "planUsages": ["object?"], "usageInventory": "object?", "selectionIssues": ["object?"], "facts": "object?", "requiredFields": ["string?"], "ruleChecks": ["object?"]}
            if name == "evaluate_construction_plan"
            else {"projectId": "string", "organizationId": "string", "activityDate": "string",
                  "applicability": "object", "manual": ["object"], "controlledForms": ["object"],
                  "appointments": ["object"], "implementationRecords": ["object"],
                  "equipmentIds": ["string"], "equipmentEvidenceRefs": ["object"], "calibrationReports": ["object"]}
            if name == "evaluate_ndt_quality_system"
            else {"projectId": "string", "applicability": "object", "plan": "object", "requirements": ["object"], "standardRequirements": ["object?"]}
            if name == "evaluate_r36_ndt_plan"
            else {"projectId": "string", "inventory": "object?", "requirements": ["object?"], "values": ["object?"], "selectionIssues": ["object?"]}
            if name == "evaluate_r40_parameters"
            else {"projectId": "string", "inventory": "object?", "records": ["object?"], "reports": ["object?"], "selectionIssues": ["object?"]}
            if name == "evaluate_r40_conclusions"
            else {"projectId": "string", "scope": "object?", "basis": "object?", "application": "object?", "validation": "object?", "inventory": "object?", "applications": ["object?"]}
            if name == "evaluate_r39_first_use_validation"
            else {"projectId": "string", "scope": "object?", "requirements": "object?", "signatureInventory": "object?", "inventory": "object?", "approvalCycles": ["object?"]}
            if name == "evaluate_r39_approval_chain"
            else {"projectId": "string", "scope": "object?", "standardRules": "object?", "domains": ["object?"], "selectionIssues": ["object?"]}
            if name in {"evaluate_r11_process_standards", "evaluate_r45_holiday_test",
                        "evaluate_r64_alternative_test", "evaluate_r66_leak_test_conditions",
                        "evaluate_r67_leak_test_method", "evaluate_r63_stress_analysis",
                        "evaluate_r68_blowing_cleaning",
                        "evaluate_r46_cathodic_protection",
                        "evaluate_r47_static_grounding",
                        "evaluate_r48_weld_layout",
                        "evaluate_r10_standard_adoption",
                        "evaluate_r10_compliance_declaration",
                        "evaluate_r10_comparison_table",
                        "evaluate_r56_accessory_documents",
                        "evaluate_r56_accessory_installation",
                        "evaluate_r57_safety_valve_calibration",
                        "evaluate_r58_emergency_valve_test",
                        "evaluate_r43_material_certificate",
                        "evaluate_r44_coating_construction",
                        "evaluate_r49_crossing_construction",
                        "evaluate_r50_sleeve_insulation",
                        "evaluate_r52_prefabrication",
                        "evaluate_r53_installation_connections",
                        "evaluate_r53_equipment_connection",
                        "evaluate_r54_compensator",
                        "evaluate_r55_supports"}
            else {"projectId": "string", "scope": "object?", "basis": "object?", "parameters": ["object?"], "inventory": "object?", "objectComparisons": ["object?"]}
            if name == "evaluate_r11_project_parameters"
            else {"projectId": "string", "identityMode": "string?", "scope": "object?", "basis": "object?", "instructionReference": "object?", "procedureIdentity": "object?", "inventory": "object?", "referencePairs": ["object?"], "fieldPairs": ["object?"], "selectedDocumentVersionIds": ["string?"], "selectionIssues": ["object?"]}
            if name == "evaluate_r39_procedure_reference"
            else {"projectId": "string", "scope": "object?", "basis": "object?", "contentInventory": "object?", "inventory": "object?", "documents": ["object?"]}
            if name == "evaluate_r39_document_content"
            else {"projectId": "string", "referenceInventory": "object", "documentInventory": "object", "approvalInventory": "object", "applicationInventory": "object", "applicationDocumentLinks": ["object"], "unappliedInstructions": ["object?"]}
            if name == "evaluate_r39_inventory_consistency"
            else {"projectId": "string", "scope": "object", "basis": "object", "process": "object"}
            if name == "evaluate_r39_pt_emulsifier_application"
            else {"projectId": "string", "organizationId": "string", "applicability": "object", "procedure": "object", "caseInventory": "object", "commissions": ["object"], "notices": ["object"], "feedback": ["object"]}
            if name == "evaluate_ndt_nonconformance"
            else {"projectId": "string", "organizationId": "string", "case": "object?", "originalInspection": "object?", "disposition": "object?", "caseInventory": "object?", "originalInspections": ["object?"], "dispositions": ["object?"], "reinspections": ["object"]}
            if name == "evaluate_r37_reinspection"
            else {"projectId": "string", "organizationId": "string", "event": "object?", "batch": "object?", "firstReports": ["object?"], "secondReports": ["object?"], "fullReports": ["object?"], "progressiveInventory": "object?", "progressiveEvents": ["object?"], "inspectionBatches": ["object?"], "inspectionBatchMembers": ["object?"], "progressiveReports": ["object?"]}
            if name == "evaluate_r37_progressive_inspection"
            else {"projectId": "string", "organizationId": "string", "progressiveInventory": "object", "progressiveEvents": ["object"], "inspectionBatches": ["object"], "inspectionBatchMembers": ["object"], "progressiveReports": ["object"], "caseInventory": "object", "originalInspections": ["object"], "dispositions": ["object"], "reinspections": ["object"], "closureLinks": ["object"]}
            if name == "evaluate_r37_defect_closure"
            else {
                "designItems": ["object"],
                "ruleVersion": "string?",
            }
            if name in {
                "classify_r15_foreign_manufacturing_applicability",
                "classify_r15_regulatory_requirements",
            }
            else {
                "designItems": ["object"],
                "licenseCandidates": ["object"],
                "registryVerifications": ["object"],
                "requireRegistryVerification": "boolean?",
                "ruleVersion": "string?",
            }
            if name == "evaluate_r15_manufacturing_license_coverage"
            else {
                "designItems": ["object"],
                "typeTestReports": ["object"],
                "ruleVersion": "string?",
            }
            if name == "evaluate_r15_type_test_coverage"
            else {
                "designItems": ["object"],
                "supervisionCertificates": ["object"],
                "arrivalInspectionRecords": ["object"],
                "completeMachineInspectionRecords": ["object"],
                "ruleVersion": "string?",
            }
            if name == "evaluate_r15_manufacturing_inspection_route"
            else {
                "designItems": ["object"],
                "qualityCertificates": ["object"],
                "ruleVersion": "string?",
            }
            if name in {
                "resolve_r16_product_standard_profile",
                "evaluate_r16_quality_certificate_batch_coverage",
                "evaluate_r16_quality_certificate_design_match",
                "evaluate_r16_quality_certificate_content",
                "evaluate_r16_quality_certificate_results",
                "evaluate_r16_batch_traceability",
            }
            else {
                "qualityCertificates": ["object"],
                "ruleVersion": "string?",
            }
            if name == "evaluate_r16_quality_certificate_form_and_seals"
            else {
                "designItems": ["object"],
                "acceptanceRecords": ["object"],
                "witnessRecords": ["object"],
                "samplingRetestReports": ["object"],
                "samplingRules": "object?",
                "ruleVersion": "string?",
            }
            if name in {
                "evaluate_r17_arrival_acceptance_batch_coverage",
                "evaluate_r17_acceptance_procedure",
                "resolve_r17_sampling_retest_requirement",
                "evaluate_r17_sampling_witness_chain",
                "evaluate_r17_nonconformance_control",
            }
            else {
                "designItems": ["object"],
                "retestReports": ["object"],
                "materialNdtReports": ["object"],
                "ruleVersion": "string?",
            }
            if name in {
                "classify_r18_material_test_applicability",
                "resolve_r18_material_test_requirement_profile",
                "evaluate_r18_material_retest_report_completeness",
                "evaluate_r18_material_ndt_report_completeness",
                "evaluate_r18_material_report_approval_procedure",
                "evaluate_r18_material_test_results_and_traceability",
            }
            else {
                "atomicCheckId": "string",
                "judgment": "object",
                "knownEvidenceRefIds": ["string"],
                "evidenceIndex": "object?",
                "ruleVersion": "string?",
            }
            if name == "validate_r19_semantic_judgment"
            else {
                "designItems": ["object"],
                "typeTestReports": ["object"],
                "technicalReviewApprovals": ["object"],
                "materialDataDocuments": ["object"],
                "ruleVersion": "string?",
            }
            if name in {"classify_r20_new_material_applicability", "evaluate_r20_new_material_procedure"}
            else {
                "markTransferOccurred": "boolean?",
                "transferRecords": ["object"],
                "materialInventory": ["object"],
                "ruleVersion": "string?",
            }
            if name == "evaluate_r21_mark_transfer"
            else {
                "materialSubstitutionOccurred": "boolean?",
                "substitutionRecords": ["object"],
                "actualMaterialUsage": ["object"],
                "ruleVersion": "string?",
            }
            if name == "evaluate_r22_material_substitution"
            else {
                "designStandardRefs": ["string"],
                "contractStandardRefs": ["string"],
                "designAndContractBasisChecked": "boolean?",
                "testLots": ["object"],
                "constructionRecords": ["object"],
                "testRecords": ["object"],
                "standardRequirementProfiles": "object?",
                "ruleVersion": "string?",
            }
            if name in {"resolve_r23_valve_test_basis", "evaluate_r23_valve_sampling", "evaluate_r23_valve_test_records"}
            else {
                "designItems": ["object"],
                "ruleVersion": "string?",
            }
            if name == "classify_r13_component_requirements"
            else {
                "designItems": ["object"],
                "supervisionCertificates": ["object"],
                "ruleVersion": "string?",
            }
            if name == "evaluate_r13_supervision_certificate_completeness"
            else {
                "designItems": ["object"],
                "typeTestReports": ["object"],
                "ruleVersion": "string?",
            }
            if name == "evaluate_r13_type_test_coverage"
            else {
                "designItems": ["object"],
                "ruleVersion": "string?",
            }
            if name == "classify_r14_component_applicability"
            else {
                "designItems": ["object"],
                "factoryInspectionReports": ["object"],
                "ruleVersion": "string?",
            }
            if name == "evaluate_r14_component_design_match"
            else {
                "designItems": ["object"],
                "productInspectionRules": "object",
                "ruleVersion": "string?",
            }
            if name == "resolve_r14_required_inspection_items"
            else {
                "designItems": ["object"],
                "specialInspectionReports": ["object"],
                "productInspectionRules": "object",
                "ruleVersion": "string?",
            }
            if name == "evaluate_r14_special_report_coverage"
            else {
                "designItems": ["object"],
                "pipelineCharacteristics": ["object"],
                "factoryInspectionReports": ["object"],
                "specialInspectionReports": ["object"],
                "ruleVersion": "string?",
            }
            if name == "evaluate_r14_pressure_compatibility"
            else {
                "licenseCandidates": ["object"],
                "registryVerifications": ["object"],
                "componentItems": ["object"],
                "ruleVersion": "string?",
            }
            if name == "evaluate_component_manufacturer_scope"
            else
            {
                "approvalMode": "three_level|four_level_conditional",
                "documents": ["object"],
                "pipelines": ["object"],
                "targetDocumentTypes": ["string"],
                "requiredRoles": ["string"],
                "ruleVersion": "string?",
            }
            if name == "evaluate_design_document_approval"
            else {
                "hasDesignChanges": "boolean",
                "documents": ["object"],
                "pipelines": ["object"],
                "ruleVersion": "string?",
            }
            if name == "evaluate_design_change_approval"
            else {
                "requirements": "object",
                "standardRules": "object",
                "requiredPathsByDomain": "object",
                "domains": ["ndt|corrosion|pressureTest|leakTest"],
                "ruleVersion": "string?",
            }
            if name == "evaluate_design_special_requirements"
            else {
                "witness": "object",
                "acceptedTypes": ["string"],
                "requireSeal": "boolean?",
                "ruleVersion": "string?",
            }
            if name == "evaluate_drawing_review_witness"
            else {
                "hasDesignChanges": "boolean",
                "documents": ["object"],
                "requiredDocumentTypes": ["string"],
                "expectedSealName": "string",
                "ruleVersion": "string?",
            }
            if name == "verify_design_license_seals"
            else {
                "documents": ["object"],
                "targetDocumentTypes": ["string"],
                "ruleVersion": "string?",
            }
            if name == "evaluate_calculation_document_consistency"
            else {
                "agencies": ["object"],
                "evaluationMode": "identity|method_coverage|date_coverage",
                "failureAction": "string?",
                "ruleVersion": "string?",
            }
            if name == "evaluate_ndt_agencies"
            else {
                "approvalItemCodes": ["string"],
                "ruleVersion": "string?",
            }
            if name == "decode_ndt_approval_item_codes"
            else {
                "licenseScopes": ["string"],
                "requiredPipelineGrades": ["string"],
                "ruleVersion": "string?",
            }
            if name == "check_installation_license_scope"
            else {
                "profile": "string?", "projectId": "string?", "inventory": "object?",
                "records": ["object?"], "reports": ["object?"],
                "facts": "object?", "requiredFields": ["string?"], "ruleChecks": ["object?"],
            }
            if name == "evaluate_ndt_process"
            else {
                "facts": "object?",
                "requiredFields": ["string?"],
                "ruleChecks": ["object?"],
                "profile": "string?",
                "applicable": "boolean?",
            }
        ),
        "outputSchema": "deterministic-tool-result-v1",
    }
    for name in (*COMMON_TOOL_NAMES, *DOMAIN_TOOL_NAMES)
]

BUSINESS_TOOL_NAMES = {item["name"] for item in BUSINESS_TOOL_DESCRIPTORS}


PROFILE_BUSINESS_HANDLERS = {("evaluate_ndt_process", "ndt_record_report"): evaluate_r40_records,
                             ("evaluate_construction_plan", "construction_plan_approval"): evaluate_r11_approval}


def profile_business_handler(tool_name: str, profile: Any):
    return PROFILE_BUSINESS_HANDLERS.get((tool_name, profile)) if isinstance(profile, str) else None


def dispatch_business_tool(tool_name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    if handler := profile_business_handler(tool_name, arguments.get("profile")):
        return handler(arguments)
    dedicated_r24_r34_tools = {
        "evaluate_welding_consumable",
        "evaluate_welding_consumable_control",
        "evaluate_pipe_fit_up",
        "evaluate_welding_process",
        "evaluate_weld_appearance",
        "evaluate_weld_repair",
        "resolve_pwht_applicability",
        "evaluate_heat_treatment",
        "evaluate_heat_treatment_instruments",
    }
    # 保留历史显式规则档案调用兼容性；正式R24-R34绑定不再使用该入口。
    if tool_name in dedicated_r24_r34_tools and arguments.get("requiredFields") and arguments.get("ruleChecks"):
        return evaluate_rule_profile(tool_name, arguments)
    if tool_name == "check_wps_pqr_coverage" and arguments.get("qualifiedRanges") and not arguments.get("wpsItems"):
        return check_wps_pqr_coverage(arguments)
    handlers: dict[str, Callable[[dict[str, Any]], dict[str, Any]]] = {
        "evaluate_r40_parameters": evaluate_r40_parameters,
        "evaluate_r40_conclusions": evaluate_r40_conclusions,
        "evaluate_r11_project_parameters": evaluate_r11_project_parameters,
        "evaluate_r11_process_standards": evaluate_r11_process_standards,
        "evaluate_r45_holiday_test": evaluate_r45_holiday_test,
        "evaluate_r64_alternative_test": evaluate_r64_alternative_test,
        "evaluate_r66_leak_test_conditions": evaluate_r66_leak_test_conditions,
        "evaluate_r67_leak_test_method": evaluate_r67_leak_test_method,
        "evaluate_r63_stress_analysis": evaluate_r63_stress_analysis,
        "evaluate_r68_blowing_cleaning": evaluate_r68_blowing_cleaning,
        "evaluate_r46_cathodic_protection": evaluate_r46_cathodic_protection,
        "evaluate_r47_static_grounding": evaluate_r47_static_grounding,
        "evaluate_r48_weld_layout": evaluate_r48_weld_layout,
        "evaluate_r10_standard_adoption": evaluate_r10_standard_adoption,
        "evaluate_r10_compliance_declaration": evaluate_r10_compliance_declaration,
        "evaluate_r10_comparison_table": evaluate_r10_comparison_table,
        "evaluate_r56_accessory_documents": evaluate_r56_accessory_documents,
        "evaluate_r56_accessory_installation": evaluate_r56_accessory_installation,
        "evaluate_r57_safety_valve_calibration": evaluate_r57_safety_valve_calibration,
        "evaluate_r58_emergency_valve_test": evaluate_r58_emergency_valve_test,
        "evaluate_r43_material_certificate": evaluate_r43_material_certificate,
        "evaluate_r44_coating_construction": evaluate_r44_coating_construction,
        "evaluate_r49_crossing_construction": evaluate_r49_crossing_construction,
        "evaluate_r50_sleeve_insulation": evaluate_r50_sleeve_insulation,
        "evaluate_r52_prefabrication": evaluate_r52_prefabrication,
        "evaluate_r53_installation_connections": evaluate_r53_installation_connections,
        "evaluate_r53_equipment_connection": evaluate_r53_equipment_connection,
        "evaluate_r54_compensator": evaluate_r54_compensator,
        "evaluate_r55_supports": evaluate_r55_supports,
        "evaluate_ndt_quality_system": evaluate_ndt_quality_system,
        "evaluate_r36_ndt_plan": evaluate_r36_ndt_plan,
        "evaluate_r39_first_use_validation": evaluate_r39_first_use_validation,
        "evaluate_r39_approval_chain": evaluate_r39_approval_chain,
        "evaluate_r39_procedure_reference": evaluate_r39_procedure_reference,
        "evaluate_r39_document_content": evaluate_r39_document_content,
        "evaluate_r39_inventory_consistency": evaluate_r39_inventory_consistency,
        "evaluate_r39_pt_emulsifier_application": evaluate_r39_pt_emulsifier_application,
        "evaluate_ndt_nonconformance": evaluate_ndt_nonconformance,
        "evaluate_r37_reinspection": evaluate_r37_reinspection,
        "evaluate_r37_progressive_inspection": evaluate_r37_progressive_inspection,
        "evaluate_r37_defect_closure": evaluate_r37_defect_closure,
        "check_license_registry_match": check_license_registry_match,
        "classify_r13_component_requirements": classify_r13_component_requirements,
        "classify_r14_component_applicability": classify_r14_component_applicability,
        "classify_r15_foreign_manufacturing_applicability": classify_r15_foreign_manufacturing_applicability,
        "classify_r15_regulatory_requirements": classify_r15_regulatory_requirements,
        "classify_r18_material_test_applicability": classify_r18_material_test_applicability,
        "validate_r19_semantic_judgment": validate_r19_semantic_judgment,
        "classify_r20_new_material_applicability": classify_r20_new_material_applicability,
        "evaluate_r20_new_material_procedure": evaluate_r20_new_material_procedure,
        "evaluate_r21_mark_transfer": evaluate_r21_mark_transfer,
        "evaluate_r22_material_substitution": evaluate_r22_material_substitution,
        "resolve_r23_valve_test_basis": resolve_r23_valve_test_basis,
        "evaluate_r23_valve_sampling": evaluate_r23_valve_sampling,
        "evaluate_r23_valve_test_records": evaluate_r23_valve_test_records,
        "check_required": check_required,
        "check_scope_coverage": check_scope_coverage,
        "check_cross_document_match": check_cross_document_match,
        "check_signature_completeness": check_signature_completeness,
        "check_numeric_range": check_numeric_range,
        "check_conditional_requirement": check_conditional_requirement,
        "check_sampling_requirement": check_sampling_requirement,
        "check_document_set_completeness": check_document_set_completeness,
        "check_standard_version_active": check_standard_version_active,
        "check_traceability": check_traceability,
        "check_ndt_personnel_coverage": check_ndt_personnel_coverage,
        "check_installation_license_scope": check_installation_license_scope,
        "check_wps_pqr_coverage": check_r25_wps_pqr_coverage,
        "decode_ndt_approval_item_codes": decode_ndt_approval_item_codes,
        "evaluate_installation_license_scope": evaluate_installation_license_scope,
        "evaluate_ndt_organization_scope": evaluate_ndt_organization_scope,
        "evaluate_ndt_agencies": evaluate_ndt_agencies,
        "evaluate_design_approval_level": evaluate_design_approval_level,
        "evaluate_design_document_approval": evaluate_design_document_approval,
        "evaluate_design_change_approval": evaluate_design_change_approval,
        "evaluate_design_special_requirements": evaluate_design_special_requirements,
        "evaluate_drawing_review_witness": evaluate_drawing_review_witness,
        "evaluate_calculation_document_consistency": evaluate_calculation_document_consistency,
        "evaluate_component_manufacturer_scope": evaluate_component_manufacturer_scope,
        "evaluate_rt_film": evaluate_rt_film,
        "evaluate_pressure_test": evaluate_pressure_test,
        "evaluate_r13_supervision_certificate_completeness": evaluate_r13_supervision_certificate_completeness,
        "evaluate_r13_type_test_coverage": evaluate_r13_type_test_coverage,
        "evaluate_r14_component_design_match": evaluate_r14_component_design_match,
        "evaluate_r14_pressure_compatibility": evaluate_r14_pressure_compatibility,
        "evaluate_r14_special_report_coverage": evaluate_r14_special_report_coverage,
        "resolve_r14_required_inspection_items": resolve_r14_required_inspection_items,
        "evaluate_r15_manufacturing_inspection_route": evaluate_r15_manufacturing_inspection_route,
        "evaluate_r15_manufacturing_license_coverage": evaluate_r15_manufacturing_license_coverage,
        "evaluate_r15_type_test_coverage": evaluate_r15_type_test_coverage,
        "evaluate_r16_batch_traceability": evaluate_r16_batch_traceability,
        "evaluate_r16_quality_certificate_batch_coverage": evaluate_r16_quality_certificate_batch_coverage,
        "evaluate_r16_quality_certificate_content": evaluate_r16_quality_certificate_content,
        "evaluate_r16_quality_certificate_design_match": evaluate_r16_quality_certificate_design_match,
        "evaluate_r16_quality_certificate_form_and_seals": evaluate_r16_quality_certificate_form_and_seals,
        "evaluate_r16_quality_certificate_results": evaluate_r16_quality_certificate_results,
        "resolve_r16_product_standard_profile": resolve_r16_product_standard_profile,
        "evaluate_r17_acceptance_procedure": evaluate_r17_acceptance_procedure,
        "evaluate_r17_arrival_acceptance_batch_coverage": evaluate_r17_arrival_acceptance_batch_coverage,
        "evaluate_r17_nonconformance_control": evaluate_r17_nonconformance_control,
        "evaluate_r17_sampling_witness_chain": evaluate_r17_sampling_witness_chain,
        "resolve_r17_sampling_retest_requirement": resolve_r17_sampling_retest_requirement,
        "evaluate_r18_material_ndt_report_completeness": evaluate_r18_material_ndt_report_completeness,
        "evaluate_r18_material_report_approval_procedure": evaluate_r18_material_report_approval_procedure,
        "evaluate_r18_material_retest_report_completeness": evaluate_r18_material_retest_report_completeness,
        "evaluate_r18_material_test_results_and_traceability": evaluate_r18_material_test_results_and_traceability,
        "resolve_r18_material_test_requirement_profile": resolve_r18_material_test_requirement_profile,
        "evaluate_valve_test": evaluate_valve_test,
        "evaluate_welding_consumable": evaluate_r26_welding_consumable,
        "evaluate_welding_consumable_control": evaluate_r27_welding_consumable_control,
        "evaluate_pipe_fit_up": evaluate_r28_pipe_fit_up,
        "evaluate_welding_process": evaluate_r29_welding_process,
        "evaluate_weld_appearance": evaluate_r30_weld_appearance,
        "evaluate_weld_repair": evaluate_r31_weld_repair,
        "resolve_pwht_applicability": resolve_pwht_applicability,
        "evaluate_heat_treatment": evaluate_r32_r34_heat_treatment,
        "evaluate_heat_treatment_instruments": evaluate_r33_heat_treatment_instruments,
        "verify_design_license_seals": verify_design_license_seals,
    }
    handler = handlers.get(tool_name)
    if handler:
        return handler(arguments)
    return evaluate_rule_profile(tool_name, arguments)


def check_required(arguments: dict[str, Any]) -> dict[str, Any]:
    facts = fact_container(arguments)
    required_fields = string_list(arguments.get("requiredFields"))
    if not required_fields:
        return insufficient("check_required", arguments, "requiredFields_not_configured")
    checks = [
        check(f"required_{safe_code(path)}", is_present(read_path(facts, path)), read_path(facts, path), "present")
        for path in required_fields
    ]
    return checked_result("check_required", facts, checks)


def check_scope_coverage(arguments: dict[str, Any]) -> dict[str, Any]:
    granted = normalized_set(arguments.get("grantedScopes") or arguments.get("actualScopes"))
    required = normalized_set(arguments.get("requiredScopes"))
    coverage_map = {
        normalize_value(key, "text"): normalized_set(value)
        for key, value in dict_value(arguments.get("coverageMap")).items()
    }
    if not granted or not required:
        return insufficient("check_scope_coverage", arguments, "scope_facts_missing")
    checks = []
    for scope in sorted(required):
        accepted = {scope} | coverage_map.get(scope, set())
        checks.append(check(f"scope_{safe_code(scope)}", bool(granted & accepted), sorted(granted), sorted(accepted)))
    return checked_result("check_scope_coverage", {"grantedScopes": sorted(granted), "requiredScopes": sorted(required)}, checks)


def check_license_registry_match(arguments: dict[str, Any]) -> dict[str, Any]:
    candidates = list_of_dicts(arguments.get("licenseCandidates"))
    verifications = list_of_dicts(arguments.get("registryVerifications"))
    if not candidates:
        return insufficient("check_license_registry_match", arguments, "manufacturing_license_candidates_missing")
    by_candidate = {
        str(item.get("candidateId")): item
        for item in verifications
        if item.get("candidateId")
    }
    checks: list[dict[str, Any]] = []
    incomplete = False
    failed = False
    for candidate in candidates:
        candidate_id = str(candidate.get("candidateId") or "")
        verification = by_candidate.get(candidate_id)
        if not verification:
            incomplete = True
            checks.append(check(f"registry_{safe_code(candidate_id)}_completed", False, None, "manual_registry_verification"))
            continue
        outcome = str(verification.get("outcome") or "")
        if outcome == "unable_to_verify":
            incomplete = True
            checks.append(check(f"registry_{safe_code(candidate_id)}_completed", False, outcome, "verified_match"))
            continue
        if outcome in {"not_found", "verified_mismatch"}:
            failed = True
            checks.append(check(f"registry_{safe_code(candidate_id)}_found_and_matched", False, outcome, "verified_match"))
            continue
        correction_reason = str(verification.get("correctionReason") or "").strip()
        license_matches = _license_no(verification.get("registryLicenseNo")) == _license_no(candidate.get("licenseNo"))
        organization_matches = _organization(verification.get("registryOrganizationName")) == _organization(
            candidate.get("organizationName")
        )
        identity_passed = (license_matches and organization_matches) or bool(correction_reason)
        registry_active = str(verification.get("registryStatus") or "unknown") == "active"
        failed = failed or not identity_passed or not registry_active
        checks.extend(
            [
                check(
                    f"registry_{safe_code(candidate_id)}_identity",
                    identity_passed,
                    {
                        "registryLicenseNo": verification.get("registryLicenseNo"),
                        "registryOrganizationName": verification.get("registryOrganizationName"),
                        "correctionReason": correction_reason or None,
                    },
                    {"licenseNo": candidate.get("licenseNo"), "organizationName": candidate.get("organizationName")},
                ),
                check(
                    f"registry_{safe_code(candidate_id)}_active",
                    registry_active,
                    verification.get("registryStatus"),
                    "active",
                ),
            ]
        )
    output_result = "failed" if failed else "evidence_insufficient" if incomplete else "passed"
    return result(
        "check_license_registry_match",
        output_result,
        facts={"licenseCandidates": candidates, "registryVerifications": verifications},
        checks=checks,
        rule_version=rule_version(arguments),
    )


def evaluate_component_manufacturer_scope(arguments: dict[str, Any]) -> dict[str, Any]:
    candidates = list_of_dicts(arguments.get("licenseCandidates"))
    verifications = list_of_dicts(arguments.get("registryVerifications"))
    component_items = list_of_dicts(arguments.get("componentItems"))
    if not component_items:
        return insufficient("evaluate_component_manufacturer_scope", arguments, "project_component_items_missing")
    by_candidate = {
        str(item.get("candidateId")): item
        for item in verifications
        if item.get("candidateId") and item.get("outcome") == "verified_match"
    }
    verified_licenses = [
        {
            "candidate": candidate,
            "verification": by_candidate[str(candidate.get("candidateId"))],
        }
        for candidate in candidates
        if str(candidate.get("candidateId")) in by_candidate
    ]
    if not verified_licenses:
        return insufficient("evaluate_component_manufacturer_scope", arguments, "verified_manufacturing_licenses_missing")
    checks: list[dict[str, Any]] = []
    matrix: list[dict[str, Any]] = []
    incomplete = False
    failed = False
    for item in component_items:
        item_id = str(item.get("componentItemId") or f"item-{len(matrix) + 1}")
        manufacturer = _organization(item.get("manufacturerName"))
        component_type = str(item.get("componentType") or "").strip()
        required_scope = _component_scope_category(component_type)
        if not manufacturer or not required_scope:
            incomplete = True
            checks.append(
                check(
                    f"component_{safe_code(item_id)}_classifiable",
                    False,
                    {"manufacturerName": item.get("manufacturerName"), "componentType": component_type},
                    "manufacturer_and_supported_component_type",
                )
            )
            matrix.append({**item, "result": "evidence_insufficient", "reason": "component_mapping_missing"})
            continue
        matched = [
            license_item
            for license_item in verified_licenses
            if _organization(license_item["verification"].get("registryOrganizationName")) == manufacturer
        ]
        if not matched:
            failed = True
            checks.append(check(f"component_{safe_code(item_id)}_manufacturer_license", False, manufacturer, "verified_license"))
            matrix.append({**item, "requiredScopeCategory": required_scope, "result": "failed", "reason": "manufacturer_license_not_verified"})
            continue
        scopes = [str(entry["verification"].get("registryScopeRaw") or "") for entry in matched]
        covered = any(_scope_covers_component(scope, required_scope) for scope in scopes)
        failed = failed or not covered
        checks.append(
            check(
                f"component_{safe_code(item_id)}_scope",
                covered,
                scopes,
                required_scope,
            )
        )
        matrix.append(
            {
                **item,
                "requiredScopeCategory": required_scope,
                "matchedLicenseCandidateIds": [entry["candidate"].get("candidateId") for entry in matched],
                "registryScopes": scopes,
                "result": "passed" if covered else "failed",
            }
        )
    output_result = "failed" if failed else "evidence_insufficient" if incomplete else "passed"
    return result(
        "evaluate_component_manufacturer_scope",
        output_result,
        facts={"componentCoverageMatrix": matrix},
        checks=checks,
        rule_version=rule_version(arguments),
    )


def check_cross_document_match(arguments: dict[str, Any]) -> dict[str, Any]:
    comparisons = list_of_dicts(arguments.get("comparisons"))
    if not comparisons:
        return insufficient("check_cross_document_match", arguments, "comparisons_missing")
    checks = []
    for index, item in enumerate(comparisons, 1):
        values = [value for value in item.get("values") or [] if value not in {None, ""}]
        mode = str(item.get("normalizer") or "text")
        tolerance = decimal(item.get("tolerance"))
        if len(values) < int(item.get("requiredCount") or 2):
            checks.append(check(f"comparison_{index}_has_values", False, len(values), item.get("requiredCount") or 2))
            continue
        if tolerance is not None:
            numbers = [decimal(value) for value in values]
            passed = all(value is not None for value in numbers) and max(numbers) - min(numbers) <= tolerance
            actual: Any = numbers
        else:
            actual = [normalize_value(value, mode) for value in values]
            passed = len(set(actual)) == 1
        checks.append(check(str(item.get("code") or f"comparison_{index}"), passed, actual, "all_equal"))
    return checked_result("check_cross_document_match", {"comparisons": comparisons}, checks)


def check_signature_completeness(arguments: dict[str, Any]) -> dict[str, Any]:
    actual = normalized_set(arguments.get("actualRoles") or arguments.get("signatureRoles"))
    required = normalized_set(arguments.get("requiredRoles"))
    if not required:
        return insufficient("check_signature_completeness", arguments, "required_signature_roles_missing")
    checks = [check(f"signature_{safe_code(role)}", role in actual, sorted(actual), role) for role in sorted(required)]
    return checked_result("check_signature_completeness", {"actualRoles": sorted(actual), "requiredRoles": sorted(required)}, checks)


def check_numeric_range(arguments: dict[str, Any]) -> dict[str, Any]:
    ranges = list_of_dicts(arguments.get("ranges") or arguments.get("checks"))
    if not ranges:
        return insufficient("check_numeric_range", arguments, "numeric_ranges_missing")
    checks = []
    for index, item in enumerate(ranges, 1):
        value = decimal(item.get("value"))
        minimum = decimal(item.get("min"))
        maximum = decimal(item.get("max"))
        if value is None or minimum is None and maximum is None:
            checks.append(check(str(item.get("code") or f"range_{index}"), False, value, "configured_range"))
            continue
        min_ok = minimum is None or (value >= minimum if item.get("includeMin", True) else value > minimum)
        max_ok = maximum is None or (value <= maximum if item.get("includeMax", True) else value < maximum)
        checks.append(check(str(item.get("code") or f"range_{index}"), min_ok and max_ok, value, {"min": minimum, "max": maximum}))
    return checked_result("check_numeric_range", {"ranges": ranges}, checks)


def check_conditional_requirement(arguments: dict[str, Any]) -> dict[str, Any]:
    if "condition" not in arguments:
        return insufficient("check_conditional_requirement", arguments, "condition_missing")
    condition = arguments.get("condition")
    if not isinstance(condition, bool):
        return insufficient("check_conditional_requirement", arguments, "condition_not_boolean")
    if not condition:
        return result("check_conditional_requirement", "not_applicable", facts=arguments, checks=[])
    facts = fact_container(arguments)
    required_fields = string_list(arguments.get("requiredFields"))
    if not required_fields:
        return insufficient("check_conditional_requirement", arguments, "conditional_required_fields_missing")
    checks = [check(f"required_{safe_code(path)}", is_present(read_path(facts, path)), read_path(facts, path), "present") for path in required_fields]
    return checked_result("check_conditional_requirement", facts, checks)


def check_sampling_requirement(arguments: dict[str, Any]) -> dict[str, Any]:
    population = integer(arguments.get("populationCount"))
    sampled = integer(arguments.get("sampledCount"))
    ratio = decimal(arguments.get("requiredRatio"))
    minimum = integer(arguments.get("minimumCount"))
    if population is None or sampled is None or population < 0 or sampled < 0 or ratio is None and minimum is None:
        return insufficient("check_sampling_requirement", arguments, "sampling_parameters_missing")
    required_by_ratio = ceiling(Decimal(population) * ratio) if ratio is not None else 0
    required_count = max(required_by_ratio, minimum or 0)
    checks = [
        check("sample_not_larger_than_population", sampled <= population, sampled, population),
        check("sample_count_satisfies_requirement", sampled >= required_count, sampled, required_count),
    ]
    if arguments.get("selectedIds") is not None:
        selected = string_list(arguments.get("selectedIds"))
        checks.append(check("selected_ids_match_sample_count", len(set(selected)) == sampled, len(set(selected)), sampled))
    return checked_result("check_sampling_requirement", {**arguments, "requiredCount": required_count}, checks)


def check_document_set_completeness(arguments: dict[str, Any]) -> dict[str, Any]:
    required = normalized_set(arguments.get("requiredDocumentTypes"))
    uploaded = normalized_set(arguments.get("uploadedDocumentTypes"))
    parseable = normalized_set(arguments.get("parseableDocumentTypes") or arguments.get("uploadedDocumentTypes"))
    if not required:
        return insufficient("check_document_set_completeness", arguments, "required_document_types_missing")
    # 有认不出是什么的设计文件（扫描件、照片）时，清单里缺的类型可能就在它们里面：只能说证据不足，不能说没传。
    unclassified = integer(arguments.get("unclassifiedDocumentCount")) or 0
    if not uploaded and not unclassified:
        # 一份设计文件都没有：说不上「缺哪几类」，和其余 68 条规则空输入的口径一样报证据不足。
        # 只缺一部分时照旧判缺（10-30 口径：没有锚定事实的不符合交人工，不藏违规）。
        return insufficient("check_document_set_completeness", arguments, "no_design_documents_uploaded")
    checks = []
    for document_type in sorted(required):
        checks.append(check(f"uploaded_{safe_code(document_type)}", document_type in uploaded, sorted(uploaded), document_type))
        checks.append(check(f"parseable_{safe_code(document_type)}", document_type in parseable, sorted(parseable), document_type))
    if unclassified:
        for item in checks:
            if not item["passed"]:
                item["missing"] = True
                item["reason"] = "unclassified_documents_may_contain_it"
    # 设计单位自己的图纸目录写了每份文件几页：交的页数少于目录合计就是缺页。
    # 缺资料按证据不足（missing），不判不符合；缺哪几份、各少几页写进 actual 交监检去要。
    catalog = arguments.get("catalogCompleteness") if isinstance(arguments.get("catalogCompleteness"), dict) else None
    if catalog:
        short = catalog.get("shortDocuments") or []
        item = check("catalog_pages_submitted", not catalog.get("missingPageCount"),
                     {"submittedPageCount": catalog.get("submittedPageCount"), "unplacedPageCount": catalog.get("unplacedPageCount"),
                      "shortDocuments": short},
                     {"catalogDocumentNo": catalog.get("catalogDocumentNo"), "catalogPageTotal": catalog.get("catalogPageTotal")})
        if not item["passed"]:
            item.update({"missing": True, "reason": "catalog_pages_not_all_submitted"})
        checks.append(item)
    return checked_result(
        "check_document_set_completeness",
        {"requiredDocumentTypes": sorted(required), "uploadedDocumentTypes": sorted(uploaded), "parseableDocumentTypes": sorted(parseable),
         **({"catalogCompleteness": catalog} if catalog else {})},
        checks,
    )


_ONLINE_STATUS_BY_VERDICT = {
    "current": ("active", "current", "现行（官方平台）"),
    "superseded": ("withdrawn", "withdrawn", "已废止（官方平台）"),
    "not_yet_effective": ("active", "not_yet_effective", "尚未实施（官方平台）"),
}


def with_online_statuses(references: list[dict[str, Any]], online: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """把官方平台核到的状态补进时间线没收录（unknown）的引用；时间线已有的以时间线为准。"""
    by_ref = {str(item.get("standardRef")): item for item in online if item.get("standardRef") and item.get("verdict") in _ONLINE_STATUS_BY_VERDICT}
    merged = []
    for reference in references:
        found = by_ref.get(str(reference.get("standardRef")))
        if found is None or reference.get("status") != "unknown":
            merged.append(reference)
            continue
        status, timeline_status, label = _ONLINE_STATUS_BY_VERDICT[found["verdict"]]
        merged.append({**reference, "status": status, "timelineStatus": timeline_status, "timelineLabel": label,
                       "effectiveFrom": found.get("effectiveFrom"), "withdrawnOn": found.get("withdrawnOn"),
                       "replacedBy": found.get("replacedBy"), "verified": True, "requiresOnlineLookup": False,
                       "statusSource": found.get("source") or "std.samr.gov.cn"})
    return merged


def check_standard_version_active(arguments: dict[str, Any]) -> dict[str, Any]:
    references = list_of_dicts(arguments.get("standardReferences"))
    review_date = parse_date(arguments.get("reviewDate"))
    if not references or review_date is None:
        return insufficient("check_standard_version_active", arguments, "standard_version_facts_missing")
    references = with_online_statuses(references, list_of_dicts(arguments.get("onlineStatuses")))
    not_yet_effective_policy = "failed" if arguments.get("notYetEffectivePolicy") == "failed" else "human_review_required"
    unresolved_reasons = {str(item.get("standardRef")): str(item.get("reason") or "") for item in list_of_dicts(arguments.get("onlineUnresolved"))}
    checks = []
    for index, item in enumerate(references, 1):
        effective = parse_date(item.get("effectiveFrom"))
        withdrawn = parse_date(item.get("withdrawnOn"))
        status = normalize_value(item.get("status"), "text")
        active_status = status not in {"withdrawn", "废止", "obsolete", "replaced"}
        active_period = (effective is None or effective <= review_date) and (withdrawn is None or review_date < withdrawn)
        # 时间线没收录、官网也没核到（平台断线、没收录该类标准、引用没写年份）：不知道是不是现行，
        # 不能因为「不在废止名单里」就算有效。只有日期已经证明不在有效期内的才判不符合。
        unverified = active_status and active_period and (status == "unknown" or (not status and effective is None and withdrawn is None))
        entry = check(str(item.get("standardRef") or f"standard_{index}"), active_status and active_period and not unverified, item, review_date)
        not_yet_effective = (active_status and (withdrawn is None or review_date < withdrawn)
                             and effective is not None and review_date < effective)
        if unverified:
            entry["humanReview"] = True
            entry["reason"] = unresolved_reasons.get(str(item.get("standardRef"))) or "standard_status_unverified"
        # 院级口径（libs/review_policies，standard_not_yet_effective_on_review_date）选「不符合」时按审查日现行版本判
        elif not_yet_effective and not_yet_effective_policy == "failed":
            entry["reason"] = "not_yet_effective_on_review_date"
        elif not_yet_effective:
            # 已发布、审查日还没实施：设计提前采用新版不是用了作废标准，算不算有效版本由人定（用户 2026-10-29）。
            # GDLNG 设计 2021.3 引用 GB/T 20801.1~.6-2020（2021-06-01 实施），按施工日判不符合是误判。
            entry["humanReview"] = True
            entry["reason"] = "not_yet_effective_on_review_date"
        checks.append(entry)
    facts = {"standardReferences": references, "reviewDate": review_date,
             "policyApplied": {"standard_not_yet_effective_on_review_date": not_yet_effective_policy}}
    pending = [item for item in checks if item.get("humanReview")]
    if pending and all(item.get("passed") or item.get("humanReview") for item in checks):
        output = result("check_standard_version_active", "human_review_required", facts={"input": facts}, checks=checks,
                        rule_version=rule_version(facts))
        early = [str(item.get("code")) for item in pending if item.get("reason") == "not_yet_effective_on_review_date"]
        unverified_codes = [str(item.get("code")) for item in pending if item.get("reason") != "not_yet_effective_on_review_date"]
        if unverified_codes:
            output["facts"]["reason"] = "standard_status_unverified"
        output["warnings"] = [f"{label}:" + ",".join(codes) for label, codes in (
            ("standard_not_yet_effective_on_review_date", early), ("standard_status_unverified", unverified_codes)) if codes]
        return output
    return checked_result("check_standard_version_active", facts, checks)


def check_traceability(arguments: dict[str, Any]) -> dict[str, Any]:
    items = list_of_dicts(arguments.get("items"))
    if not items:
        return insufficient("check_traceability", arguments, "traceability_items_missing")
    checks = []
    for index, item in enumerate(items, 1):
        original = item.get("originalMark")
        transferred = item.get("transferredMark")
        batch = item.get("batchNo")
        record = item.get("transferRecord") or item.get("record")
        checks.extend(
            [
                check(f"item_{index}_original_mark", is_present(original), original, "present"),
                check(f"item_{index}_transferred_mark", is_present(transferred), transferred, "present"),
                check(f"item_{index}_batch", is_present(batch), batch, "present"),
                check(f"item_{index}_record", is_present(record), record, "present"),
            ]
        )
        if isinstance(record, dict) and record.get("batchNo") is not None:
            checks.append(check(f"item_{index}_batch_matches", normalize_value(batch, "text") == normalize_value(record.get("batchNo"), "text"), batch, record.get("batchNo")))
    return checked_result("check_traceability", {"items": items}, checks)


def check_ndt_personnel_coverage(arguments: dict[str, Any]) -> dict[str, Any]:
    personnel = list_of_dicts(arguments.get("personnel"))
    work_items = list_of_dicts(arguments.get("workItems"))
    if not personnel or not work_items:
        return insufficient("check_ndt_personnel_coverage", arguments, "personnel_or_work_items_missing")
    checks = []
    for index, work in enumerate(work_items, 1):
        method = normalize_value(work.get("method"), "text")
        required_level = integer(work.get("requiredLevel")) or 1
        matched = [
            person
            for person in personnel
            if person_is_current(person, arguments.get("workDate"))
            and method in normalized_set(person.get("methods"))
            and (integer(person.get("level")) or 0) >= required_level
        ]
        checks.append(check(f"work_{index}_covered", bool(matched), [item.get("personId") for item in matched], {"method": method, "level": required_level}))
    return checked_result("check_ndt_personnel_coverage", {"personnel": personnel, "workItems": work_items}, checks)


def check_wps_pqr_coverage(arguments: dict[str, Any]) -> dict[str, Any]:
    pqr = list_of_dicts(arguments.get("qualifiedRanges") or arguments.get("pqrItems"))
    work_items = list_of_dicts(arguments.get("workItems"))
    if not pqr or not work_items:
        return insufficient("check_wps_pqr_coverage", arguments, "pqr_or_work_items_missing")
    checks = []
    for index, work in enumerate(work_items, 1):
        matched = [item for item in pqr if coverage_item_matches(item, work)]
        checks.append(check(f"work_{index}_covered", bool(matched), work, [item.get("id") for item in matched]))
    return checked_result("check_wps_pqr_coverage", {"qualifiedRanges": pqr, "workItems": work_items}, checks)


def check_installation_license_scope(arguments: dict[str, Any]) -> dict[str, Any]:
    scopes = normalized_set(arguments.get("licenseScopes"))
    grades = normalized_set(arguments.get("requiredPipelineGrades"))
    if not scopes or not grades:
        return insufficient("check_installation_license_scope", arguments, "license_scope_facts_missing")
    coverage = {
        "gc1": {"gc1"},
        "gc2": {"gc1", "gc2", "gcd"},
        "gcd": {"gcd", "a级锅炉安装资质"},
    }
    checks = [
        check(
            f"grade_{safe_code(grade)}",
            bool(scopes & coverage.get(grade, {grade})),
            sorted(scopes),
            sorted(coverage.get(grade, {grade})),
        )
        for grade in sorted(grades)
    ]
    return checked_result(
        "check_installation_license_scope",
        {"licenseScopes": sorted(scopes), "requiredPipelineGrades": sorted(grades)},
        checks,
        "installation-license-scope-cn-v2",
    )


NDT_APPROVAL_CODE_METHODS: dict[str, set[str]] = {
    "CG": {"RT", "UT", "MT", "PT"},
    "ECT": {"ECT"},
    "AE": {"AE"},
    "TOFD": {"TOFD"},
    "PA": {"PA"},
    "MFL": {"MFL"},
    "TC": {"TC"},
    "FD1": {"FD1"},
    "FD2": {"FD2"},
}


def decode_ndt_approval_item_codes(arguments: dict[str, Any]) -> dict[str, Any]:
    codes = unique_upper(arguments.get("approvalItemCodes"))
    if not codes:
        return insufficient("decode_ndt_approval_item_codes", arguments, "approval_item_codes_missing")
    unknown = [code for code in codes if code not in NDT_APPROVAL_CODE_METHODS]
    decoded = sorted({method for code in codes for method in NDT_APPROVAL_CODE_METHODS.get(code, set())})
    output = result(
        "decode_ndt_approval_item_codes",
        "evidence_insufficient" if unknown else "passed",
        facts={"approvalItemCodes": codes, "decodedMethods": decoded, "unknownCodes": unknown},
        checks=[check("all_approval_codes_decoded", not unknown, unknown, [])],
        rule_version=str(arguments.get("ruleVersion") or "ndt-approval-code-tsg-z7002-2022-v1"),
    )
    if unknown:
        output["warnings"] = ["unknown_ndt_approval_item_codes"]
    return output


def evaluate_ndt_agencies(arguments: dict[str, Any]) -> dict[str, Any]:
    agencies = list_of_dicts(arguments.get("agencies"))
    mode = str(arguments.get("evaluationMode") or "").strip()
    if not agencies:
        return insufficient("evaluate_ndt_agencies", arguments, "ndt_agencies_missing")
    if mode not in {"identity", "method_coverage", "date_coverage"}:
        return insufficient("evaluate_ndt_agencies", arguments, "ndt_evaluation_mode_unsupported")

    checks: list[dict[str, Any]] = []
    agency_results: list[dict[str, Any]] = []
    recommended_actions: list[dict[str, Any]] = []
    for index, agency in enumerate(agencies, 1):
        agency_id = str(agency.get("agencyId") or "").strip()
        if not agency_id:
            return insufficient("evaluate_ndt_agencies", arguments, "ndt_agency_id_missing")
        item_checks: list[dict[str, Any]] = []
        item_facts: dict[str, Any] = {"agencyId": agency_id}
        if mode == "identity":
            license_name = agency.get("licenseOrganizationName")
            plan_name = agency.get("planOrganizationName")
            if not license_name or not plan_name:
                return insufficient("evaluate_ndt_agencies", arguments, "ndt_organization_names_missing")
            normalized_license = normalize_value(license_name, "organization_name")
            normalized_plan = normalize_value(plan_name, "organization_name")
            item_checks.append(check(f"agency_{index}_organization_name", normalized_license == normalized_plan, license_name, plan_name))
            item_facts.update({"licenseOrganizationName": license_name, "planOrganizationName": plan_name})
        elif mode == "method_coverage":
            codes = unique_upper(agency.get("approvalItemCodes"))
            required = set(unique_upper(agency.get("requiredMethods")))
            if not codes or not required:
                return insufficient("evaluate_ndt_agencies", arguments, "ndt_codes_or_required_methods_missing")
            unknown = [code for code in codes if code not in NDT_APPROVAL_CODE_METHODS]
            if unknown:
                return insufficient("evaluate_ndt_agencies", arguments, "unknown_ndt_approval_item_codes")
            decoded = {method for code in codes for method in NDT_APPROVAL_CODE_METHODS[code]}
            for method in sorted(required):
                item_checks.append(check(f"agency_{index}_method_{safe_code(method)}", method in decoded, sorted(decoded), method))
            item_facts.update({"approvalItemCodes": codes, "decodedMethods": sorted(decoded), "requiredMethods": sorted(required)})
        else:
            valid_from = parse_date(agency.get("validFrom"))
            valid_until = parse_date(agency.get("validUntil"))
            period_start = parse_date(agency.get("periodStart"))
            period_end = parse_date(agency.get("plannedPeriodEnd"))
            if valid_until is None or period_start is None or period_end is None:
                return insufficient("evaluate_ndt_agencies", arguments, "ndt_license_or_planned_period_dates_missing")
            starts_before = valid_from is None or valid_from <= period_start
            ends_after = valid_until >= period_end
            item_checks.extend(
                [
                    check(f"agency_{index}_valid_from", starts_before, valid_from, period_start),
                    check(f"agency_{index}_valid_until", ends_after, valid_until, period_end),
                ]
            )
            item_facts.update(
                {
                    "validFrom": valid_from,
                    "validUntil": valid_until,
                    "periodStart": period_start,
                    "plannedPeriodEnd": period_end,
                }
            )
            if not starts_before or not ends_after:
                recommended_actions.append(
                    {
                        "agencyId": agency_id,
                        "action": str(arguments.get("failureAction") or "CONTACT_NOTICE_REQUIRED"),
                        "externalDocumentCreated": False,
                    }
                )
        checks.extend(item_checks)
        agency_results.append(
            {
                **item_facts,
                "result": "passed" if all(item.get("passed") for item in item_checks) else "failed",
            }
        )

    output = result(
        "evaluate_ndt_agencies",
        "passed" if checks and all(item.get("passed") for item in checks) else "failed",
        facts={"evaluationMode": mode, "agencyCount": len(agencies)},
        checks=checks,
        rule_version=str(arguments.get("ruleVersion") or "ndt-agency-tsg-z7002-2022-v1"),
    )
    output["agencyResults"] = agency_results
    output["recommendedActions"] = recommended_actions
    return output


def evaluate_installation_license_scope(arguments: dict[str, Any]) -> dict[str, Any]:
    scopes = normalized_set(arguments.get("licenseScopes"))
    grades = normalized_set(arguments.get("requiredPipelineGrades"))
    if not scopes or not grades:
        return insufficient("evaluate_installation_license_scope", arguments, "license_scope_facts_missing")
    aliases = {"gc1": {"gc1"}, "gc2": {"gc1", "gc2", "gcd"}, "gcd": {"gcd", "a级锅炉安装资质"}}
    checks = [check(f"grade_{safe_code(grade)}", bool(scopes & aliases.get(grade, {grade})), sorted(scopes), sorted(aliases.get(grade, {grade}))) for grade in sorted(grades)]
    dates = date_coverage_checks(arguments)
    if dates is None:
        return insufficient("evaluate_installation_license_scope", arguments, "license_or_construction_dates_missing")
    return checked_result("evaluate_installation_license_scope", arguments, [*checks, *dates], "installation-license-scope-cn-v1")


def evaluate_ndt_organization_scope(arguments: dict[str, Any]) -> dict[str, Any]:
    license_name = arguments.get("licenseOrganizationName")
    plan_name = arguments.get("planOrganizationName")
    methods = normalized_set(arguments.get("licensedMethods"))
    required = normalized_set(arguments.get("requiredMethods"))
    if not license_name or not plan_name or not methods or not required:
        return insufficient("evaluate_ndt_organization_scope", arguments, "ndt_organization_facts_missing")
    checks = [
        check("organization_name_matches", normalize_value(license_name, "organization_name") == normalize_value(plan_name, "organization_name"), license_name, plan_name),
        *[check(f"method_{safe_code(method)}", method in methods, sorted(methods), method) for method in sorted(required)],
    ]
    dates = date_coverage_checks(arguments)
    if dates is None:
        return insufficient("evaluate_ndt_organization_scope", arguments, "license_or_construction_dates_missing")
    return checked_result("evaluate_ndt_organization_scope", arguments, [*checks, *dates], "ndt-organization-scope-cn-v1")


def evaluate_design_approval_level(arguments: dict[str, Any]) -> dict[str, Any]:
    documents = list_of_dicts(arguments.get("documents"))
    if not documents:
        return insufficient("evaluate_design_approval_level", arguments, "design_documents_missing")
    checks = []
    for index, document in enumerate(documents, 1):
        actual = normalized_set(document.get("signatureRoles"))
        required = normalized_set(document.get("requiredRoles") or arguments.get("requiredRoles"))
        if not required:
            return insufficient("evaluate_design_approval_level", arguments, "required_signature_roles_missing")
        for role in sorted(required):
            checks.append(check(f"document_{index}_{safe_code(role)}", role in actual, sorted(actual), role))
        if document.get("bodyUploaded") is not None:
            checks.append(check(f"document_{index}_body_uploaded", document.get("bodyUploaded") is True, document.get("bodyUploaded"), True))
    return checked_result("evaluate_design_approval_level", {"documents": documents}, checks)


def evaluate_calculation_document_consistency(arguments: dict[str, Any]) -> dict[str, Any]:
    documents = list_of_dicts(arguments.get("documents"))
    target_types = normalized_set(arguments.get("targetDocumentTypes"))
    if not documents or not target_types:
        return insufficient("evaluate_calculation_document_consistency", arguments, "calculation_documents_or_types_missing")
    selected = [item for item in documents if normalize_value(item.get("documentType"), "text") in target_types]
    if not selected:
        return insufficient("evaluate_calculation_document_consistency", arguments, "target_calculation_documents_missing")

    checks: list[dict[str, Any]] = []
    document_results: list[dict[str, Any]] = []
    for index, document in enumerate(selected, 1):
        document_id = str(document.get("documentId") or "").strip()
        comparisons = list_of_dicts(document.get("parameterComparisons"))
        covered_ids = string_list(document.get("coveredPipelineIds"))
        if not document_id or "bodyUploaded" not in document or not covered_ids or not comparisons:
            return insufficient(
                "evaluate_calculation_document_consistency",
                arguments,
                "calculation_identity_body_coverage_or_comparisons_missing",
            )
        item_checks = [
            check(f"document_{index}_body_uploaded", document.get("bodyUploaded") is True, document.get("bodyUploaded"), True),
            check(f"document_{index}_covered_pipeline", bool(covered_ids), covered_ids, "non_empty"),
        ]
        for comparison_index, comparison in enumerate(comparisons, 1):
            actual = comparison.get("documentValue")
            expected = comparison.get("designValue")
            if actual is None or expected is None:
                return insufficient("evaluate_calculation_document_consistency", arguments, "calculation_parameter_value_missing")
            tolerance = decimal(comparison.get("tolerance"))
            if tolerance is not None:
                actual_number = decimal(actual)
                expected_number = decimal(expected)
                if actual_number is None or expected_number is None:
                    return insufficient("evaluate_calculation_document_consistency", arguments, "calculation_numeric_parameter_invalid")
                passed = abs(actual_number - expected_number) <= tolerance
            else:
                normalizer = str(comparison.get("normalizer") or "text")
                passed = normalize_value(actual, normalizer) == normalize_value(expected, normalizer)
            code = safe_code(comparison.get("code") or f"parameter_{comparison_index}")
            item_checks.append(check(f"document_{index}_{code}", passed, actual, expected))
        checks.extend(item_checks)
        document_results.append(
            {
                "documentId": document_id,
                "documentType": document.get("documentType"),
                "coveredPipelineIds": covered_ids,
                "result": "passed" if all(item.get("passed") for item in item_checks) else "failed",
            }
        )
    output = result(
        "evaluate_calculation_document_consistency",
        "passed" if checks and all(item.get("passed") for item in checks) else "failed",
        facts={"documentCount": len(selected)},
        checks=checks,
        rule_version=str(arguments.get("ruleVersion") or "r06-calculation-consistency-v1"),
    )
    output["documentResults"] = document_results
    return output


FOUR_LEVEL_DESIGN_DOCUMENT_TYPES = {
    "pipeline_material_grade_table",
    "pipeline_stress_calculation",
    "equipment_layout_drawing",
    "pipeline_layout_drawing",
}


def evaluate_design_change_approval(arguments: dict[str, Any]) -> dict[str, Any]:
    has_changes = arguments.get("hasDesignChanges")
    if not isinstance(has_changes, bool):
        return insufficient("evaluate_design_change_approval", arguments, "design_change_applicability_missing")
    if not has_changes:
        return result(
            "evaluate_design_change_approval",
            "not_applicable",
            facts={"hasDesignChanges": False},
            checks=[],
            rule_version=str(arguments.get("ruleVersion") or "r07-design-change-approval-tsg31-2025-v1"),
        )
    documents = list_of_dicts(arguments.get("documents"))
    pipelines = list_of_dicts(arguments.get("pipelines"))
    if not documents:
        return insufficient("evaluate_design_change_approval", arguments, "design_change_documents_missing")
    pipeline_by_id = {str(item.get("pipelineId")): item for item in pipelines if item.get("pipelineId")}

    checks: list[dict[str, Any]] = []
    document_results: list[dict[str, Any]] = []
    for index, document in enumerate(documents, 1):
        document_id = str(document.get("documentId") or "").strip()
        document_type = normalize_value(document.get("documentType"), "text")
        approval_type = normalize_value(document.get("changedDocumentType") or document.get("documentType"), "text")
        if not document_id or not document_type or "bodyUploaded" not in document or "writtenApproval" not in document:
            return insufficient("evaluate_design_change_approval", arguments, "design_change_identity_body_or_approval_missing")
        actual_role_list = unique_normalized(document.get("signatureRoles"))
        if not actual_role_list:
            return insufficient("evaluate_design_change_approval", arguments, "design_change_signature_roles_missing")
        original_org = document.get("originalDesignOrganizationName")
        approving_org = document.get("approvingOrganizationName")
        if not original_org or not approving_org:
            return insufficient("evaluate_design_change_approval", arguments, "design_change_organization_names_missing")

        required_level = 3
        trigger_codes: list[str] = []
        if approval_type in FOUR_LEVEL_DESIGN_DOCUMENT_TYPES:
            covered_ids = string_list(document.get("coveredPipelineIds"))
            if covered_ids:
                covered = [pipeline_by_id[item] for item in covered_ids if item in pipeline_by_id]
                if len(covered) != len(set(covered_ids)):
                    return insufficient("evaluate_design_change_approval", arguments, "design_change_covered_pipeline_not_found")
            elif len(pipelines) == 1:
                covered = pipelines
            else:
                return insufficient("evaluate_design_change_approval", arguments, "design_change_pipeline_link_missing")
            for pipeline in covered:
                trigger = design_four_level_trigger(pipeline)
                if trigger is None:
                    return insufficient("evaluate_design_change_approval", arguments, "design_change_pipeline_parameters_missing")
                if trigger:
                    trigger_codes.append(trigger)
            if trigger_codes:
                required_level = 4

        required_roles = ["设计", "校核", "审核"] + (["审定"] if required_level == 4 else [])
        actual_roles = set(actual_role_list)
        item_checks = [
            check(f"document_{index}_body_uploaded", document.get("bodyUploaded") is True, document.get("bodyUploaded"), True),
            check(f"document_{index}_written_approval", document.get("writtenApproval") is True, document.get("writtenApproval"), True),
            check(
                f"document_{index}_original_design_organization",
                normalize_value(approving_org, "organization_name") == normalize_value(original_org, "organization_name"),
                approving_org,
                original_org,
            ),
            *[
                check(f"document_{index}_{safe_code(role)}", role in actual_roles, actual_role_list, role)
                for role in required_roles
            ],
        ]
        checks.extend(item_checks)
        document_results.append(
            {
                "documentId": document_id,
                "documentType": document.get("documentType"),
                "changedDocumentType": document.get("changedDocumentType"),
                "requiredApprovalLevel": required_level,
                "requiredRoles": required_roles,
                "actualRoles": actual_role_list,
                "triggerCodes": sorted(set(trigger_codes)),
                "result": "passed" if all(item.get("passed") for item in item_checks) else "failed",
            }
        )
    output = result(
        "evaluate_design_change_approval",
        "passed" if checks and all(item.get("passed") for item in checks) else "failed",
        facts={"hasDesignChanges": True, "documentCount": len(documents)},
        checks=checks,
        rule_version=str(arguments.get("ruleVersion") or "r07-design-change-approval-tsg31-2025-v1"),
    )
    output["documentResults"] = document_results
    return output


def verify_design_license_seals(arguments: dict[str, Any]) -> dict[str, Any]:
    has_changes = arguments.get("hasDesignChanges")
    if not isinstance(has_changes, bool):
        return insufficient("verify_design_license_seals", arguments, "design_change_applicability_missing")
    if not has_changes:
        return result("verify_design_license_seals", "not_applicable", facts={"hasDesignChanges": False}, checks=[])
    documents = list_of_dicts(arguments.get("documents"))
    required_types = normalized_set(arguments.get("requiredDocumentTypes"))
    expected_name = str(arguments.get("expectedSealName") or "").strip()
    if not documents or not required_types or not expected_name:
        return insufficient("verify_design_license_seals", arguments, "seal_documents_or_policy_missing")
    selected = [item for item in documents if normalize_value(item.get("documentType"), "text") in required_types]
    if not selected:
        return result(
            "verify_design_license_seals",
            "not_applicable",
            facts={"requiredDocumentTypes": sorted(required_types), "matchedDocumentCount": 0},
            checks=[],
            rule_version=str(arguments.get("ruleVersion") or "r07-design-license-seal-tsg31-2025-3.1.2-v1"),
        )

    checks: list[dict[str, Any]] = []
    document_results: list[dict[str, Any]] = []
    for index, document in enumerate(selected, 1):
        document_id = str(document.get("documentId") or "").strip()
        seal = dict_value(document.get("designLicenseSeal"))
        if not document_id or "present" not in seal:
            return insufficient("verify_design_license_seals", arguments, "seal_presence_fact_missing")
        item_checks = [check(f"document_{index}_seal_present", seal.get("present") is True, seal.get("present"), True)]
        if seal.get("present") is True:
            original_org = document.get("originalDesignOrganizationName")
            seal_name = seal.get("sealName")
            seal_org = seal.get("organizationName")
            impression_type = normalize_value(seal.get("impressionType"), "text")
            if not original_org or not seal_name or not seal_org or not impression_type:
                return insufficient("verify_design_license_seals", arguments, "seal_identity_or_impression_missing")
            item_checks.extend(
                [
                    check(f"document_{index}_seal_name", normalize_value(seal_name, "text") == normalize_value(expected_name, "text"), seal_name, expected_name),
                    check(
                        f"document_{index}_seal_organization",
                        normalize_value(seal_org, "organization_name") == normalize_value(original_org, "organization_name"),
                        seal_org,
                        original_org,
                    ),
                    check(f"document_{index}_seal_original", impression_type == "original", impression_type, "original"),
                    check(f"document_{index}_not_as_built_drawing", document.get("isAsBuiltDrawing") is not True, document.get("isAsBuiltDrawing"), False),
                ]
            )
            expected_license = document.get("expectedDesignLicenseNumber")
            if expected_license:
                item_checks.append(
                    check(
                        f"document_{index}_seal_license_number",
                        normalize_value(seal.get("licenseNumber"), "text") == normalize_value(expected_license, "text"),
                        seal.get("licenseNumber"),
                        expected_license,
                    )
                )
        checks.extend(item_checks)
        document_results.append(
            {
                "documentId": document_id,
                "documentType": document.get("documentType"),
                "sealRequired": True,
                "result": "passed" if all(item.get("passed") for item in item_checks) else "failed",
            }
        )
    output = result(
        "verify_design_license_seals",
        "passed" if checks and all(item.get("passed") for item in checks) else "failed",
        facts={"requiredDocumentTypes": sorted(required_types), "matchedDocumentCount": len(selected)},
        checks=checks,
        rule_version=str(arguments.get("ruleVersion") or "r07-design-license-seal-tsg31-2025-3.1.2-v1"),
    )
    output["documentResults"] = document_results
    return output


DRAWING_REVIEW_WITNESS_TYPES = {"review_approval_certificate", "review_opinion", "design_reply", "owner_filing_receipt"}


def evaluate_drawing_review_witness(arguments: dict[str, Any]) -> dict[str, Any]:
    """R05（N-09）：施工图审查见证材料。口径（N-08 默认）：审图机构合格书 / 审查意见书 + 设计回复 / 建设单位备案回执。"""
    witness = dict_value(arguments.get("witness"))
    accepted = normalized_set(arguments.get("acceptedTypes")) or {normalize_value(item, "text") for item in DRAWING_REVIEW_WITNESS_TYPES}
    require_seal = arguments.get("requireSeal", True) is not False
    document = dict_value(witness.get("document"))
    if not document or not document.get("documentId"):
        return insufficient("evaluate_drawing_review_witness", arguments, "drawing_review_witness_document_missing")
    witness_types = {normalize_value(item, "text") for item in string_list(witness.get("witnessTypes"))}
    issuer = dict_value(witness.get("issuer"))
    signatures = dict_value(witness.get("signatures"))
    checks = [
        check("witness_type_accepted", bool(witness_types & accepted), sorted(witness_types), sorted(accepted)),
        check("body_uploaded", document.get("bodyUploaded") is True, document.get("bodyUploaded"), True),
    ]
    # 审查意见书必须配设计回复才算完整见证
    if "review_opinion" in witness_types and "review_approval_certificate" not in witness_types and "owner_filing_receipt" not in witness_types:
        checks.append(check("design_reply_present", "design_reply" in witness_types, sorted(witness_types), "design_reply"))
    project_match = issuer.get("projectNameMatches")
    if project_match is None:
        return insufficient("evaluate_drawing_review_witness", arguments, "witness_project_name_missing")
    checks.append(check("project_name_matches", project_match is True, issuer.get("projectNameInDocument"), issuer.get("expectedProjectName")))
    before = witness.get("reviewBeforeConstruction")
    if before is None:
        return insufficient("evaluate_drawing_review_witness", arguments, "review_date_or_construction_start_missing")
    checks.append(check("review_before_construction", before is True, witness.get("reviewDate"), witness.get("constructionStart")))
    consistent = witness.get("drawingVersionConsistent")
    if consistent is not None:
        checks.append(check("drawing_version_consistent", consistent is True, witness.get("drawingVersions"), witness.get("currentDrawingVersions")))
    if require_seal:
        checks.append(check("seal_or_signature_present", bool(signatures.get("sealPresent")) or bool(signatures.get("roles")), signatures, "present"))
    return checked_result(
        "evaluate_drawing_review_witness",
        {"witness": witness, "acceptedTypes": sorted(accepted)},
        checks,
        str(arguments.get("ruleVersion") or "r05-drawing-review-witness-v1"),
    )


_STANDARD_ID_RE = re.compile(r"^STD-(?P<family>[A-Z]+)-(?P<number>\d+(?:\.\d+)*)(?:-(?P<year>\d{4}))?$")
_STANDARD_FAMILIES = {"GBT": "GB/T", "NBT": "NB/T", "HGT": "HG/T", "SHT": "SH/T", "JBT": "JB/T"}


def standard_code_from_id(standard_id: str) -> str | None:
    """业务包里的标准标识（STD-GBT-20801.1-2025、STD-TSG-31-2025）→ 编号（GB/T 20801.1-2025、TSG 31-2025）。"""
    match = _STANDARD_ID_RE.match(str(standard_id or "").strip())
    if match is None:
        return None
    family = _STANDARD_FAMILIES.get(match.group("family"), match.group("family"))
    year = match.group("year")
    return f"{family} {match.group('number')}-{year}" if year else f"{family} {match.group('number')}"


def standard_not_yet_effective(standard_id: str, review_date: Any) -> bool:
    """这条规则依据的标准在审查日是否还没实施（时间线里查得到才算；查不到按现行，保持原有口径）。"""
    from libs.standard_timeline import STATUS_NOT_YET, timeline_status

    code = standard_code_from_id(standard_id)
    return bool(code) and timeline_status(code, review_date).get("status") == STATUS_NOT_YET


def evaluate_design_special_requirements(arguments: dict[str, Any]) -> dict[str, Any]:
    review_date = parse_date(arguments.get("reviewDate"))
    requirements = dict_value(arguments.get("requirements"))
    standard_rules = dict_value(arguments.get("standardRules"))
    required_paths_by_domain = dict_value(arguments.get("requiredPathsByDomain"))
    domains = string_list(arguments.get("domains"))
    if not requirements or not standard_rules or not required_paths_by_domain or not domains:
        return insufficient(
            "evaluate_design_special_requirements",
            arguments,
            "design_special_requirement_profile_missing",
        )

    checks: list[dict[str, Any]] = []
    domain_results: list[dict[str, Any]] = []
    for domain_name in domains:
        domain = dict_value(requirements.get(domain_name))
        if not domain or not isinstance(domain.get("specified"), bool):
            return insufficient(
                "evaluate_design_special_requirements",
                arguments,
                f"{domain_name}_requirement_fact_missing",
            )
        required_paths = string_list(required_paths_by_domain.get(domain_name))
        rule_container = standard_rules.get(domain_name)
        rules = list_of_dicts(rule_container.get("checks")) if isinstance(rule_container, dict) else list_of_dicts(rule_container)
        if not required_paths or not rules:
            return insufficient(
                "evaluate_design_special_requirements",
                arguments,
                f"{domain_name}_required_paths_or_standard_rules_missing",
            )

        domain_checks = [
            check(
                f"{safe_code(domain_name)}_specified",
                domain.get("specified") is True,
                domain.get("specified"),
                True,
            )
        ]
        # 「没写要求」要能怪到设计头上才算不符合：认出了设计文件，且这项要求确实必须有。
        # 泄漏试验只对泄漏危害性介质必须做，介质危害性资料没写时（requiredByMedium 为 None）先判证据不足。
        unattributable = dict_value(domain.get("source")).get("designDocumentIdentified") is False
        if domain.get("specified") is False and (unattributable or ("requiredByMedium" in domain and domain["requiredByMedium"] is None)):
            domain_checks[0]["missing"] = True
        missing_paths: list[str] = []
        for path in required_paths:
            actual = read_path(domain, path)
            present = is_present(actual)
            if not present:
                missing_paths.append(path)
            domain_checks.append(check(f"{safe_code(domain_name)}_{safe_code(path)}", present, actual, "present"))

        referenced_standards = set(string_list(domain.get("standardRefs")))
        standard_checks: list[dict[str, Any]] = []
        violations: list[str] = []
        unresolved_rules: list[str] = []
        not_applicable_rules: list[str] = []
        for index, rule in enumerate(rules, 1):
            actual_path = str(rule.get("actualPath") or "").strip()
            standard_ref = str(rule.get("standardRef") or "").strip()
            operator = str(rule.get("operator") or "").strip()
            if not actual_path or not standard_ref or not operator:
                return insufficient(
                    "evaluate_design_special_requirements",
                    arguments,
                    f"{domain_name}_standard_rule_{index}_invalid",
                )
            if review_date is not None and standard_ref not in referenced_standards and standard_not_yet_effective(standard_ref, review_date):
                # 2021 年的设计不可能引用 2025 版标准：审查日还没实施、设计也没采用的标准，不拿来要求设计（GDLNG 节点 9）。
                not_applicable_rules.append(str(rule.get("code") or f"rule_{index}"))
                continue
            if "applicabilityPath" in rule:
                applicability_path = rule["applicabilityPath"]
                if not isinstance(applicability_path, str) or not applicability_path.strip():
                    return insufficient("evaluate_design_special_requirements", arguments, f"{domain_name}_rule_applicability_invalid")
                applicable = read_path(domain, applicability_path)
                rule_id = str(rule.get("code") or f"rule_{index}")
                if applicable is False:
                    not_applicable_rules.append(rule_id)
                    continue
                if applicable is not True:
                    unresolved_rules.append(rule_id)
                    continue
            actual = read_path(domain, actual_path)
            # Derived comparisons require known inputs. Unknown hazard/acceptance data
            # must not become a failed boolean comparison or a permissive default.
            if operator == "equals" and isinstance(rule.get("expected"), bool) and actual is None:
                unresolved_rules.append(str(rule.get("code") or f"rule_{index}"))
                continue
            reference_check = check(
                f"{safe_code(domain_name)}_standard_ref_{index}",
                standard_ref in referenced_standards,
                sorted(referenced_standards),
                standard_ref,
            )
            if unattributable and not reference_check.get("passed"):
                reference_check["missing"] = True
                unresolved_rules.append(str(rule.get("code") or f"rule_{index}"))
            evaluated = evaluate_rule_check(
                {
                    **rule,
                    "actual": read_path(domain, actual_path),
                    "code": f"{safe_code(domain_name)}_{rule.get('code') or index}",
                }
            )
            if evaluated is None:
                return insufficient(
                    "evaluate_design_special_requirements",
                    arguments,
                    f"{domain_name}_standard_rule_{index}_unsupported",
                )
            if not evaluated.get("passed") and actual is None:
                # 事实里没有这个值只说明没抽到（照片读不全、表格没解析），不等于设计没写：证据不足，不算不过。
                evaluated["missing"] = True
                unresolved_rules.append(str(rule.get("code") or f"rule_{index}"))
            standard_checks.extend([reference_check, evaluated])
            if not reference_check.get("passed") and not reference_check.get("missing"):
                violations.append(f"standard_not_referenced:{standard_ref}")
            if not evaluated.get("passed") and not evaluated.get("missing"):
                violations.append(str(rule.get("code") or f"rule_{index}"))

        checks.extend([*domain_checks, *standard_checks])
        # 设计没有这项要求（specified 不是 True）才是实质不合规；必备字段没抽到是证据不足。
        completeness_passed = bool(domain_checks[0].get("passed") or domain_checks[0].get("missing"))
        missing_required = [item for item in domain_checks if not item.get("passed")]
        compliance_passed = all(item.get("passed") or item.get("missing") for item in standard_checks)
        domain_result = "failed" if not completeness_passed or not compliance_passed else (
            "evidence_insufficient" if unresolved_rules or missing_required else "passed"
        )
        domain_results.append(
            {
                "domain": domain_name,
                "specified": domain.get("specified"),
                "completenessResult": "failed" if not completeness_passed else "evidence_insufficient" if missing_required else "passed",
                "standardComplianceResult": ("failed" if not compliance_passed else
                    "evidence_insufficient" if unresolved_rules else "passed"),
                "unresolvedRules": unresolved_rules,
                "notApplicableRules": not_applicable_rules,
                "missingPaths": missing_paths,
                "violations": violations,
                "standardRefs": sorted(referenced_standards),
                "result": domain_result,
            }
        )

    # 引用了只适用于别种介质的标准当依据（ECD202：氢用管道标准用作甲醇管道的检验、试压依据）——
    # 介质都读得出才会进来（design_facts.misapplied_medium_standards），是实质不合规
    misapplied = list_of_dicts(arguments.get("misappliedStandards"))
    if misapplied:
        checks.append(check("standard_scope_matches_project_medium", False,
                            [{"standardRef": item.get("standardRef"), "projectMedia": item.get("projectMedia")} for item in misapplied],
                            [{"standardRef": item.get("standardRef"), "requiredMedium": item.get("requiredMedium")} for item in misapplied]))
        domain_results.append({"domain": "standardApplicability", "result": "failed",
                               "violations": [f"standard_medium_mismatch:{item.get('standardRef')}" for item in misapplied]})
    statuses = {item["result"] for item in domain_results}
    overall = "failed" if "failed" in statuses else (
        "evidence_insufficient" if "evidence_insufficient" in statuses else "passed"
    )
    output = result(
        "evaluate_design_special_requirements",
        overall,
        facts={"domains": domains},
        checks=checks,
        rule_version=str(arguments.get("ruleVersion") or "r09-design-special-requirements-v2"),
    )
    output["domainResults"] = domain_results
    return output


def evaluate_design_document_approval(arguments: dict[str, Any]) -> dict[str, Any]:
    """Evaluate R04 approval signatures per document and per covered pipeline."""
    mode = str(arguments.get("approvalMode") or "").strip()
    documents = list_of_dicts(arguments.get("documents"))
    target_types = normalized_set(arguments.get("targetDocumentTypes"))
    required_role_list = unique_normalized(arguments.get("requiredRoles"))
    required_roles = set(required_role_list)
    if mode not in {"three_level", "four_level_conditional"}:
        return insufficient("evaluate_design_document_approval", arguments, "approval_mode_unsupported")
    if not documents:
        return insufficient("evaluate_design_document_approval", arguments, "design_documents_missing")
    if not target_types or not required_roles:
        return insufficient("evaluate_design_document_approval", arguments, "approval_rule_parameters_missing")

    selected = [item for item in documents if normalize_value(item.get("documentType"), "text") in target_types]
    if not selected:
        return insufficient("evaluate_design_document_approval", arguments, "target_design_documents_missing")
    for document in selected:
        if not document.get("documentId") or "bodyUploaded" not in document or not isinstance(document.get("signatureRoles"), list):
            return insufficient("evaluate_design_document_approval", arguments, "document_identity_body_or_signatures_missing")

    pipelines = list_of_dicts(arguments.get("pipelines"))
    pipeline_by_id = {str(item.get("pipelineId")): item for item in pipelines if item.get("pipelineId")}
    if mode == "four_level_conditional" and not pipelines:
        return insufficient("evaluate_design_document_approval", arguments, "pipeline_design_parameters_missing")

    checks: list[dict[str, Any]] = []
    document_results: list[dict[str, Any]] = []
    applicable_document_count = 0
    for index, document in enumerate(selected, 1):
        trigger_codes: list[str] = []
        if mode == "four_level_conditional":
            covered_ids = string_list(document.get("coveredPipelineIds"))
            if covered_ids:
                covered = [pipeline_by_id[item] for item in covered_ids if item in pipeline_by_id]
                if len(covered) != len(set(covered_ids)):
                    return insufficient("evaluate_design_document_approval", arguments, "covered_pipeline_not_found")
            elif len(pipelines) == 1:
                covered = pipelines
            elif all(design_four_level_trigger(item) == "" for item in pipelines):
                # 文件没挂到具体管线，但工程里没有任何一条会触发四级签字（参数齐全且全不触发）：
                # 它属于哪一条都不影响结论。ECD202 的「管道材料等级代号说明」没有管线号，工程 10 条管线全是 GC2。
                continue
            else:
                return insufficient("evaluate_design_document_approval", arguments, "document_pipeline_link_missing")
            for pipeline in covered:
                trigger = design_four_level_trigger(pipeline)
                if trigger is None:
                    return insufficient("evaluate_design_document_approval", arguments, "pipeline_grade_pressure_or_temperature_missing")
                if trigger:
                    trigger_codes.append(trigger)
            if not trigger_codes:
                continue

        applicable_document_count += 1
        actual_role_list = unique_normalized(document.get("signatureRoles"))
        actual_roles = set(actual_role_list)
        body_check = check(
            f"document_{index}_body_uploaded",
            document.get("bodyUploaded") is True,
            document.get("bodyUploaded"),
            True,
        )
        role_checks = [
            check(f"document_{index}_{safe_code(role)}", role in actual_roles, actual_role_list, role)
            for role in required_role_list
        ]
        checks.extend([body_check, *role_checks])
        missing_roles = [role for role in required_role_list if role not in actual_roles]
        document_result = "passed" if body_check["passed"] and not missing_roles else "failed"
        title_block: dict[str, Any] = {}
        if "titleBlockRoles" in document and body_check["passed"] and missing_roles:
            # 整本施工图里拆出的文件（design_facts）：没有签字记录的角色看图签那一格——
            # 「-」或空着是看得见的缺签；只有打印的姓名证明不了签过字，交人；那一格没读到就是证据不足。
            title_block = dict(document.get("titleBlockRoles") or {})
            blank = [role for role in missing_roles if role in set(title_block.get("blank") or [])]
            named = [role for role in missing_roles if role in set(title_block.get("named") or [])]
            unknown = [role for role in missing_roles if role not in blank and role not in named]
            document_result = (
                "failed" if blank else "evidence_insufficient" if unknown else "human_review_required"
            )
            title_block = {"blankRoles": blank, "printedNameOnlyRoles": named, "unreadRoles": unknown}
        document_results.append(
            {
                "documentId": document.get("documentId"),
                "documentType": document.get("documentType"),
                "requiredApprovalLevel": 3 if mode == "three_level" else 4,
                "triggerCodes": sorted(set(trigger_codes)),
                "requiredRoles": required_role_list,
                "actualRoles": actual_role_list,
                "missingRoles": missing_roles,
                "bodyUploaded": document.get("bodyUploaded"),
                "result": document_result,
                **({"titleBlock": title_block} if title_block else {}),
                "evidenceRefs": list(document.get("evidenceRefs") or []),
            }
        )

    if mode == "four_level_conditional" and applicable_document_count == 0:
        output = result(
            "evaluate_design_document_approval",
            "not_applicable",
            facts={"documents": selected, "pipelines": pipelines, "approvalMode": mode},
            checks=[],
            rule_version=rule_version(arguments),
        )
        output["documentResults"] = []
        return output

    outcomes = {item["result"] for item in document_results}
    overall = next(
        (status for status in ("failed", "evidence_insufficient", "human_review_required") if status in outcomes),
        "passed" if checks and all(item.get("passed") for item in checks) else "failed",
    )
    output = result(
        "evaluate_design_document_approval",
        overall,
        facts={"documents": selected, "pipelines": pipelines, "approvalMode": mode},
        checks=checks,
        rule_version=rule_version(arguments),
    )
    output["documentResults"] = document_results
    return output


def design_four_level_trigger(pipeline: dict[str, Any]) -> str | None:
    grade = normalize_value(pipeline.get("pipelineGrade"), "text")
    if not grade:
        return None
    if grade == "gc1":
        return "GC1_PIPELINE"
    if grade != "gcd":
        return ""
    pressure = decimal(pipeline.get("designPressureMPa"))
    if pressure is None:
        return None
    if pressure >= Decimal("16.7"):
        return "GCD_PRESSURE_GTE_16_7"
    if pressure < Decimal("4.0"):
        return ""
    temperature = decimal(pipeline.get("designTemperatureC"))
    if temperature is None:
        return None
    if temperature >= Decimal(570):
        return "GCD_PRESSURE_GTE_4_AND_TEMPERATURE_GTE_570"
    return ""


def evaluate_rt_film(arguments: dict[str, Any]) -> dict[str, Any]:
    films = list_of_dicts(arguments.get("films"))
    report_weld_ids = set(string_list(arguments.get("reportWeldIds")))
    if not films:
        return insufficient("evaluate_rt_film", arguments, "film_inventory_missing")
    checks = []
    for index, film in enumerate(films, 1):
        weld_id = str(film.get("weldId") or "")
        checks.extend(
            [
                check(f"film_{index}_weld_id", bool(weld_id), weld_id, "present"),
                check(f"film_{index}_image_quality", film.get("imageQualityAccepted") is True, film.get("imageQualityAccepted"), True),
            ]
        )
        if report_weld_ids:
            checks.append(check(f"film_{index}_report_link", weld_id in report_weld_ids, weld_id, sorted(report_weld_ids)))
    sample_args = arguments.get("sampling")
    if isinstance(sample_args, dict):
        sample_result = check_sampling_requirement(sample_args)
        if sample_result.get("result") == "evidence_insufficient":
            return insufficient("evaluate_rt_film", arguments, "sampling_parameters_incomplete")
        checks.extend(sample_result.get("checks") or [])
    return checked_result("evaluate_rt_film", {"films": films, "reportWeldIds": sorted(report_weld_ids)}, checks)


def evaluate_pressure_test(arguments: dict[str, Any]) -> dict[str, Any]:
    required = ["timing", "medium", "pressurizationRate", "instrumentRequirements", "safetyMeasures", "acceptanceCriteria"]
    facts = fact_container(arguments)
    checks = [check(f"plan_{safe_code(path)}", is_present(read_path(facts, path)), read_path(facts, path), "present") for path in required]
    roles = normalized_set(arguments.get("signatureRoles") or facts.get("signatureRoles"))
    required_roles = normalized_set(arguments.get("requiredRoles"))
    if not required_roles:
        return insufficient("evaluate_pressure_test", arguments, "pressure_plan_required_roles_missing")
    checks.extend(check(f"signature_{safe_code(role)}", role in roles, sorted(roles), role) for role in sorted(required_roles))
    return checked_result("evaluate_pressure_test", arguments, checks)


def evaluate_valve_test(arguments: dict[str, Any]) -> dict[str, Any]:
    grade = normalize_value(arguments.get("pipelineGrade"), "text")
    population = integer(arguments.get("lotSize"))
    tested = integer(arguments.get("testedCount"))
    if not grade or population is None or tested is None:
        return insufficient("evaluate_valve_test", arguments, "valve_sampling_facts_missing")
    if arguments.get("factoryWitnessExemption") is True:
        exemption_checks = [
            check("factory_test_each_valve", arguments.get("factoryTestedEach") is True, arguments.get("factoryTestedEach"), True),
            check("owner_approved_exemption", arguments.get("ownerApprovedExemption") is True, arguments.get("ownerApprovedExemption"), True),
            check("factory_records_traceable", arguments.get("factoryRecordsTraceable") is True, arguments.get("factoryRecordsTraceable"), True),
        ]
        return checked_result("evaluate_valve_test", arguments, exemption_checks, "valve-test-gbt20801-v1")
    ratios = {"gc1": Decimal(1), "gc2": Decimal("0.10"), "gc3": Decimal("0.05")}
    ratio = ratios.get(grade)
    if ratio is None:
        return insufficient("evaluate_valve_test", arguments, "unsupported_pipeline_grade")
    sampling = check_sampling_requirement({"populationCount": population, "sampledCount": tested, "requiredRatio": ratio, "minimumCount": 1})
    checks = list(sampling.get("checks") or [])
    required_records = ["testProcedure", "testPressure", "holdMinutes", "testResult", "standardRef"]
    checks.extend(check(f"valve_{safe_code(path)}", is_present(arguments.get(path)), arguments.get(path), "present") for path in required_records)
    accepted = normalize_value(arguments.get("testResult"), "text") in {"passed", "qualified", "合格", "无泄漏", "no_leak"}
    checks.append(check("valve_test_result_accepted", accepted, arguments.get("testResult"), "accepted"))
    return checked_result("evaluate_valve_test", arguments, checks, "valve-test-gbt20801-v1")


def evaluate_rule_profile(tool_name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    if arguments.get("applicable") is False:
        return result(tool_name, "not_applicable", facts=arguments, checks=[], rule_version=rule_version(arguments))
    if arguments.get("applicable") not in {None, True, False}:
        return insufficient(tool_name, arguments, "applicability_not_boolean")
    facts = fact_container(arguments)
    required_fields = string_list(arguments.get("requiredFields"))
    rule_checks = list_of_dicts(arguments.get("ruleChecks"))
    if not required_fields:
        return insufficient(tool_name, arguments, "requiredFields_not_configured")
    if not rule_checks:
        return insufficient(tool_name, arguments, "ruleChecks_not_configured")
    checks = [check(f"required_{safe_code(path)}", is_present(read_path(facts, path)), read_path(facts, path), "present") for path in required_fields]
    for index, spec in enumerate(rule_checks, 1):
        evaluated = evaluate_rule_check(spec)
        if evaluated is None:
            return insufficient(tool_name, arguments, f"unsupported_rule_check_{index}")
        checks.append(evaluated)
    return checked_result(tool_name, facts, checks, rule_version(arguments))


def evaluate_rule_check(spec: dict[str, Any]) -> dict[str, Any] | None:
    operator = str(spec.get("operator") or "").strip()
    actual = spec.get("actual")
    expected = spec.get("expected")
    if operator == "present":
        passed = is_present(actual)
    elif operator == "equals":
        passed = normalize_value(actual, str(spec.get("normalizer") or "text")) == normalize_value(expected, str(spec.get("normalizer") or "text"))
    elif operator in {"gte", "lte", "gt", "lt"}:
        left, right = decimal(actual), decimal(expected)
        if left is None or right is None:
            passed = False
        else:
            passed = {"gte": left >= right, "lte": left <= right, "gt": left > right, "lt": left < right}[operator]
    elif operator == "contains_all":
        passed = normalized_set(actual) >= normalized_set(expected)
    elif operator == "accepted":
        passed = normalize_value(actual, "text") in normalized_set(expected or ["passed", "qualified", "合格"])
    else:
        return None
    return check(str(spec.get("code") or "rule_check"), passed, actual, expected)


def checked_result(tool_name: str, facts: Any, checks: list[dict[str, Any]], version: str | None = None) -> dict[str, Any]:
    if not checks:
        return insufficient(tool_name, facts, "checks_empty")
    failures = [item for item in checks if not item.get("passed")]
    if not failures:
        return result(tool_name, "passed", facts={"input": facts}, checks=checks, rule_version=version or rule_version(dict_value(facts)))
    # 全部失败项均为「字段缺失」时按证据不足处理；存在实质不合规（有值但不满足）才判 failed。
    if all(item.get("missing") for item in failures):
        output = result(
            tool_name,
            "evidence_insufficient",
            facts={"input": facts},
            checks=checks,
            rule_version=version or rule_version(dict_value(facts)),
        )
        output["warnings"] = ["required_facts_missing:" + ",".join(str(item.get("code")) for item in failures)]
        return output
    return result(tool_name, "failed", facts={"input": facts}, checks=checks, rule_version=version or rule_version(dict_value(facts)))


def insufficient(tool_name: str, arguments: Any, reason: str) -> dict[str, Any]:
    output = result(tool_name, "evidence_insufficient", facts={"input": arguments, "reason": reason}, checks=[], rule_version=rule_version(dict_value(arguments)))
    output["warnings"] = [reason]
    return output


def rule_version(arguments: dict[str, Any]) -> str:
    return str(arguments.get("ruleVersion") or arguments.get("profile") or "business-rule-profile-v1")


def fact_container(arguments: dict[str, Any]) -> dict[str, Any]:
    return arguments.get("facts") if isinstance(arguments.get("facts"), dict) else arguments


def read_path(value: dict[str, Any], path: str) -> Any:
    current: Any = value
    for part in path.split("."):
        if not isinstance(current, dict) or part not in current:
            return None
        current = current[part]
    return current


def is_present(value: Any) -> bool:
    if value is None or value == "":
        return False
    if isinstance(value, (list, tuple, set, dict)):
        return bool(value)
    return True


def string_list(value: Any) -> list[str]:
    if not isinstance(value, (list, tuple, set)):
        return []
    return [str(item) for item in value if item not in {None, ""}]


def unique_normalized(value: Any) -> list[str]:
    output: list[str] = []
    for item in string_list(value):
        normalized = normalize_value(item, "text")
        if normalized and normalized not in output:
            output.append(normalized)
    return output


def unique_upper(value: Any) -> list[str]:
    output: list[str] = []
    for item in string_list(value):
        normalized = str(item).strip().upper()
        if normalized and normalized not in output:
            output.append(normalized)
    return output


def list_of_dicts(value: Any) -> list[dict[str, Any]]:
    if not isinstance(value, list):
        return []
    return [item for item in value if isinstance(item, dict)]


def dict_value(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def normalized_set(value: Any) -> set[str]:
    values = value if isinstance(value, (list, tuple, set)) else []
    return {normalize_value(item, "text") for item in values if item not in {None, ""}}


def integer(value: Any) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def ceiling(value: Decimal) -> int:
    return int(value.to_integral_value(rounding="ROUND_CEILING"))


def safe_code(value: Any) -> str:
    text = normalize_value(value, "text")
    return "".join(character if character.isalnum() else "_" for character in text).strip("_") or "item"


def _license_no(value: Any) -> str:
    return "".join(character for character in str(value or "").upper() if character.isalnum())


def _organization(value: Any) -> str:
    normalized = normalize_value(value, "organization_name")
    for suffix in ("有限责任公司", "股份有限公司", "有限公司"):
        if normalized.endswith(suffix):
            normalized = normalized[: -len(suffix)]
            break
    return normalized


def _component_scope_category(component_type: str) -> str | None:
    normalized = normalize_value(component_type, "text")
    if not normalized:
        return None
    if any(token in normalized for token in ("安全阀", "爆破片", "紧急切断阀", "安全附件")):
        return "safety_accessory"
    if "阀" in normalized:
        return "valve"
    if "法兰" in normalized:
        return "forged_flange"
    if any(token in normalized for token in ("无缝钢管", "无缝管")):
        return "seamless_steel_pipe"
    if any(token in normalized for token in ("焊接钢管", "焊管", "螺旋焊管", "直缝钢管")):
        return "welded_steel_pipe"
    if any(token in normalized for token in ("弯头", "三通", "四通", "异径", "管帽", "管件", "接头")):
        return "welded_pipe_fitting" if "焊" in normalized else "pipe_fitting"
    return None


def _scope_covers_component(scope: str, required_scope: str) -> bool:
    normalized = normalize_value(scope, "text")
    aliases = {
        "seamless_steel_pipe": ("无缝钢管", "无缝管"),
        "welded_steel_pipe": ("焊接钢管", "焊管", "螺旋缝埋弧焊钢管", "直缝埋弧焊钢管"),
        "pipe_fitting": ("管件制造", "非焊接管件", "锻制管件", "无缝管件"),
        "welded_pipe_fitting": ("焊接管件", "有缝管件"),
        "forged_flange": ("锻制法兰", "法兰制造", "钢制锻造法兰"),
        "valve": ("阀门制造", "压力管道阀门"),
        "safety_accessory": ("安全附件制造", "安全阀制造", "爆破片装置", "紧急切断阀"),
    }
    return any(alias in normalized for alias in aliases.get(required_scope, ()))


def date_coverage_checks(arguments: dict[str, Any]) -> list[dict[str, Any]] | None:
    valid_from = parse_date(arguments.get("validFrom"))
    valid_until = parse_date(arguments.get("validUntil"))
    period_start = parse_date(arguments.get("periodStart"))
    planned_end = parse_date(arguments.get("plannedPeriodEnd") or arguments.get("periodEnd"))
    actual_end = parse_date(arguments.get("actualPeriodEnd"))
    if valid_until is None or period_start is None or planned_end is None:
        return None
    period_end = max(item for item in (planned_end, actual_end) if item is not None)
    return [
        check("valid_from_covers_period_start", valid_from is None or valid_from <= period_start, valid_from, period_start),
        check("valid_until_covers_later_construction_end", valid_until >= period_end, valid_until, period_end),
    ]


def person_is_current(person: dict[str, Any], work_date: Any) -> bool:
    date = parse_date(work_date)
    valid_until = parse_date(person.get("validUntil"))
    registered = person.get("registered")
    return date is not None and valid_until is not None and valid_until >= date and registered is True


def coverage_item_matches(qualification: dict[str, Any], work: dict[str, Any]) -> bool:
    for field in ("method", "materialCategory", "position", "fillerMetal"):
        expected = work.get(field)
        if expected not in {None, ""} and normalize_value(qualification.get(field), "text") != normalize_value(expected, "text"):
            return False
    thickness = decimal(work.get("thickness"))
    diameter = decimal(work.get("diameter"))
    if thickness is None or diameter is None:
        return False
    thickness_min, thickness_max = decimal(qualification.get("thicknessMin")), decimal(qualification.get("thicknessMax"))
    diameter_min, diameter_max = decimal(qualification.get("diameterMin")), decimal(qualification.get("diameterMax"))
    if None in {thickness_min, thickness_max, diameter_min}:
        return False
    return thickness_min <= thickness <= thickness_max and diameter >= diameter_min and (diameter_max is None or diameter <= diameter_max)
