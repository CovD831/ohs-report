"""M4 章节成文质量与全链路溯源审计门禁 (ReportAuditGate)。

对每一节生成的正文执行硬性机械复核与确定性自愈：
1. 表号引用闭合：正文中凡出现“表X.Y-Z”，必须100%存在于确定性表格清单中；严禁出现“详见相应章节表格”等糊弄套话；本节所附表格必须在正文显式引出（G-08）。
2. 零模板与Markdown污染：严禁残留 `{{COMPANY}}` 脱敏槽位、Markdown 标题 `#`、Markdown 竖线表格 `|---|` 或加粗 `**`。
3. 标准现行有效性门禁：扫描正文引用的全部国家/职业卫生标准号（GB / GB/T / GBZ / GBZ/T / AQ），若命中标准库已废止旧标立即拦截。
4. 判定卡受控锁定数值核验（G-07）：拦截正文与 `EngineeringVerdictCard.locked_numbers` 之间的显式数值矛盾。
5. 公文规范与全书风险分类一致性门禁（G-09）：拦截废止法规概念、竖排直角引号（『』/「」）、软件黑话（“本节已挂载”）及全书风险分类倒挂。
6. 确定性机械自愈 (`auto_heal_prose`)：在 LLM 纠偏重试耗尽或快速模式下，对可确定性修复的违规项执行原地修复并记录自愈日志。
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from ehs_eval.authoring.humanizer import (
    apply_deterministic_humanizer,
    detect_ai_writing_tells,
)
from ehs_eval.knowledge import StandardsRepository
from ehs_eval.plugins.protocol import (
    EngineeringVerdictCard,
    ReportEvaluationBundle,
    ReportTableData,
)

_TABLE_REF_RE = re.compile(r"表\s*(\d+(?:\.\d+)*-\d+)")
_STD_CODE_RE = re.compile(
    r"(?<![A-Za-z0-9])((?:GBZ/T|GBZ|GB/T|GB|AQ/T|AQ|WS/T|WS)\s*\d+(?:\.\d+)?[—\-](?:19|20)\d{2})(?![A-Za-z0-9])"
)
# 显式拦截并自动替换的废止标准与大模型高频标准前缀笔误（同时覆盖带年份与不带年份两种写法）
_EXPLICIT_STD_FIX_RULES: tuple[tuple[re.Pattern[str], str, str], ...] = (
    (
        re.compile(r"(?<![A-Za-z0-9])AQ/T\s*4274(?:[—\-](?:19|20)\d{2})?(?![A-Za-z0-9])"),
        "WS/T 757—2016",
        "AQ/T 4274 已转换为卫生行业标准 WS/T 757—2016《局部排风设施控制风速检测与评估技术规范》",
    ),
    (
        re.compile(r"(?<![A-Za-z0-9])AQ/T\s*8009(?:[—\-](?:19|20)\d{2})?(?![A-Za-z0-9])"),
        "GBZ/T 196—2025",
        "AQ/T 8009 已废止，建设项目职业病危害预评价统一执行 GBZ/T 196—2025",
    ),
    (
        re.compile(
            r"(?<![A-Za-z0-9])(?:GB/T\s*38144\.[12](?:[—\-]2019)?|GB\s*38144\.[12](?:[—\-]2025)?)(?![A-Za-z0-9])"
        ),
        "GB 38144—2025",
        "GB/T 38144.1/.2—2019 及分卷误写已合并升级为强制性国标 GB 38144—2025",
    ),
    (
        re.compile(r"(?<![A-Za-z0-9])GB/T\s*18664(?:[—\-]2002)?(?![A-Za-z0-9])"),
        "GB 18664—2025",
        "GB/T 18664—2002 已废止，现行有效强制性国标为 GB 18664—2025",
    ),
    (
        re.compile(r"(?<![A-Za-z0-9])GB/T\s*23466(?:[—\-]2009)?(?![A-Za-z0-9])"),
        "GB 23466—2025",
        "GB/T 23466—2009 已废止，现行有效强制性国标为 GB 23466—2025",
    ),
    (
        re.compile(r"(?<![A-Za-z0-9])GB/T\s*11651(?:[—\-](?:1989|2008))?(?![A-Za-z0-9])"),
        "GB 39800.1—2020",
        "GB/T 11651—2008 已废止，现行个体防护装备配备规范为 GB 39800.1—2020",
    ),
    (
        re.compile(r"(?<![A-Za-z0-9])GBZ\s*50187(?:[—\-](?:19|20)\d{2})?(?![A-Za-z0-9])"),
        "GB 50187",
        "笔误：总平面设计规范国标前缀为 GB 50187（而非 GBZ 50187）",
    ),
    (
        re.compile(r"(?<![A-Za-z0-9])GBZ\s*5083(?:[—\-](?:19|20)\d{2})?(?![A-Za-z0-9])"),
        "GB 5083",
        "笔误：生产设备安全卫生设计总则国标前缀为 GB 5083（而非 GBZ 5083）",
    ),
)
# G-09 法规概念红线：已废止风险分类词（2021版目录已取消“较重”分档）与 GBZ 188—2025 已取消的常规体检“选检项目”
_REGULATORY_CONCEPT_REDLINES: tuple[tuple[str, str], ...] = (
    ("职业病危害较重", "《建设项目职业病危害风险分类管理目录》（国卫办职健发〔2021〕5号）已取消“较重”分档，仅保留“一般”与“严重”两级"),
    ("严重/较重", "现行职业病危害风险分类已取消“较重”分档，严禁沿用旧版“严重/较重”表述"),
    ("一般、较重、严重", "现行职业病危害风险分类仅分为“一般、严重”两类，已取消“较重”分档"),
    ("选检项目", "GBZ 188—2025 已取消常规职业健康检查“选检项目”分类，应按必检项目或目标疾病专项检查表述"),
    ("《密闭空间直读式仪器气体检测规范》（GBZ/T 205", "GBZ/T 205—2007 正确标准名称为《密闭空间作业职业危害防护规范》（GBZ/T 206 方为直读式仪器规范）"),
)
_REGULATORY_CONCEPT_AUTO_REPLACE: tuple[tuple[str, str], ...] = (
    ("职业病危害严重/较重", "职业病危害严重"),
    ("一般、较重、严重", "一般、严重"),
    ("职业病危害较重", "职业病危害严重"),
    ("严重/较重", "严重"),
    ("选检项目", "专项检查项目"),
    ("《密闭空间直读式仪器气体检测规范》（GBZ/T 205—2007）", "《密闭空间作业职业危害防护规范》（GBZ/T 205—2007）"),
    ("《密闭空间直读式仪器气体检测规范》（GBZ/T 205-2007）", "《密闭空间作业职业危害防护规范》（GBZ/T 205—2007）"),
)
_VERTICAL_QUOTES: tuple[str, ...] = ("『", "』", "「", "」")
_SOFTWARE_JARGON_RE = re.compile(r"本节已挂载\s*")
_RISK_OPPOSITE_GENERAL_RE = re.compile(
    r"(?:(?:本项目|该建设项目|本建设项目|拟建项目|项目)(?:属|属于|判定为|归类为|划定为|定性为|为)?职业病危害(?:风险分类为)?[“\"']?一般[”\"']?(?:的?建设项目)?)"
    r"|(?:职业病危害风险分类(?:判定|确定|划定|归类)?为[“\"']?一般[”\"']?)"
    r"|(?:判定为职业病危害[“\"']?一般[”\"']?)"
)
_RISK_OPPOSITE_SEVERE_RE = re.compile(
    r"(?:(?:本项目|该建设项目|本建设项目|拟建项目|项目)(?:属|属于|判定为|归类为|划定为|定性为|为)?职业病危害(?:风险分类为)?[“\"']?严重[”\"']?(?:的?建设项目)?)"
    r"|(?:职业病危害风险分类(?:判定|确定|划定|归类)?为[“\"']?严重[”\"']?)"
    r"|(?:判定为职业病危害[“\"']?严重[”\"']?)"
)
_STD_YEAR_RE = re.compile(r"(19|20)\d{2}$")
_VAGUE_REF_PHRASES = ("详见相应章节表格", "见相应章节表格", "详见相关表格", "待补充")
_OUTDATED_REG_PATTERNS: tuple[tuple[str, str], ...] = (
    ("国卫疾控发〔2013〕48号", "应更新为国卫职健发〔2024〕39号《职业病分类和目录》"),
    ("国卫疾控发（2013）48号", "应更新为国卫职健发〔2024〕39号《职业病分类和目录》"),
    ("主席令〔2007〕第69号", "《突发事件应对法》应更新为2024年修订版（主席令第二十五号）"),
    ("国务院令第344号", "《危险化学品安全管理条例》应引用591号/645号修订版"),
    ("国务院令（2003年）第375号", "《工伤保险条例》应引用国务院令第586号修订版"),
    ("安监总局2015第5号", "《危险化学品目录》应注明2022年第8号公告调整版"),
    ("国经贸安全〔2000〕189号", "《劳动防护用品配备标准(试行)》已被 GB 39800 系列替代"),
    ("国务院令〔2002〕第352号", "《使用有毒物品作业场所劳动保护条例》已由2024年国务院令第797号修订"),
)
_OUTDATED_REG_AUTO_REPLACE: dict[str, str] = {
    "国卫疾控发〔2013〕48号": "国卫职健发〔2024〕39号",
    "国卫疾控发（2013）48号": "国卫职健发〔2024〕39号",
    "主席令〔2007〕第69号": "主席令第二十五号",
    "国务院令第344号": "国务院令第591号",
    "国务院令（2003年）第375号": "国务院令第586号",
    "国务院令〔2002〕第352号": "国务院令第352号公布，2024年国务院令第797号修订",
}
_RAW_FILE_EXT_RE = re.compile(r"\.(?:pdf|docx?|xlsx?)(?![A-Za-z0-9])", re.IGNORECASE)
# 标准库标准目录之外、但由现行职业卫生评价导则常规引用的通用国标基线白名单
_CURATED_NON_KB_STANDARDS = frozenset({"GB50016-2014", "GB2894-2008", "GB/T3869-1997"})

# G-11: 跨行业高风险易串味工程实体与异地行政区划词库 -> (检出实体词, Bundle 证据同义线索词组)
_HIGH_RISK_FOREIGN_ENTITIES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("涂布机", ("涂布",)),
    ("涂布头", ("涂布",)),
    ("涂布烘道", ("涂布",)),
    ("熔融涂布", ("涂布",)),
    ("复合辊压", ("复合辊压", "辊压")),
    ("辊压机", ("辊压",)),
    ("模切机", ("模切",)),
    ("切粒机", ("切粒", "造粒")),
    ("熔融混合挤出", ("挤出",)),
    ("挤出机组", ("挤出",)),
    ("注塑机", ("注塑",)),
    ("破碎机", ("破碎",)),
    ("球磨机", ("球磨",)),
    ("发酵罐", ("发酵",)),
    ("电镀槽", ("电镀",)),
    ("酸洗槽", ("酸洗",)),
    ("无损探伤", ("无损探伤", "探伤")),
    ("RRTO", ("RRTO",)),
    ("蓄热焚烧", ("蓄热焚烧", "蓄热式", "RTO", "RRTO")),
    ("催化燃烧", ("催化燃烧", "RCO")),
    ("导热油炉", ("导热油炉", "导热油锅炉", "热媒锅炉", "热媒炉")),
    ("储罐区", ("储罐区", "罐区", "储罐", "贮罐")),
    ("甲醛储罐", ("甲醛储罐",)),
    ("甲醇装卸区", ("甲醇装卸", "甲醇储罐")),
    ("新建生产车间", ("新建生产车间", "新建车间", "新建厂房", "新建甲类", "新建丙类")),
    ("预留地块新建", ("预留地块", "预留地")),
    ("干燥包装机组", ("干燥包装机组", "喷雾干燥包装机组")),
    ("相城区", ("相城",)),
    ("吴中区", ("吴中",)),
    ("虎丘区", ("虎丘",)),
    ("姑苏区", ("姑苏",)),
    ("昆山市", ("昆山",)),
    ("张家港市", ("张家港",)),
    ("太仓市", ("太仓",)),
)
_NEGATED_ENTITY_PREFIX_RE = re.compile(
    r"(?:不涉及|未设置|不设置|未配置|不配置|未建设|不建设|不新建|未新建|无|不含|不采用|并非|非|严禁|禁止|不属于|不作为)[^，。；\n]{0,14}$"
)
_PSEUDO_CONFINED_CARRIERS = (
    "恒温恒湿试验箱",
    "恒温恒湿箱",
    "高低温试验箱",
    "手套箱",
    "真空烘箱",
    "鼓风干燥箱",
    "恒温干燥箱",
    "电热干燥箱",
    "马弗炉",
    "配电控制柜",
    "配电控制箱",
    "配电柜",
    "配电箱",
)
_PSEUDO_CONFINED_GROUP = "|".join(_PSEUDO_CONFINED_CARRIERS)
_PSEUDO_CONFINED_ASSERT_RE = re.compile(
    rf"(?:(?:{_PSEUDO_CONFINED_GROUP})[^。；\n]{{0,38}}?(?:等)?(?:典型)?受限空间"
    rf"|受限空间[^。；\n]{{0,24}}?(?:包括|含|涉及|有|如|为|列为)[^。；\n]{{0,32}}?(?:{_PSEUDO_CONFINED_GROUP}))"
)
_PSEUDO_CONFINED_NEGATION_RE = re.compile(
    r"(?:不属于|非|并非|不作为|不列为|不纳入|严禁[^。；\n]{0,18}?(?:列为|作为|称为))[^。；\n]{0,8}?受限空间"
)
_SWEEPING_ALL_COMPLIANT_RE = re.compile(
    r"(?:全部符合|均符合|悉数符合|完全符合|各项(?:指标|条款|核查项|检查项)?均(?:满足|符合|达标)"
    r"|均落在[^。；\n]{0,22}?(?:限值|规定|标准)区间|全部落在[^。；\n]{0,22}?区间|合格率\s*100%|100%\s*(?:符合|达标))"
)
_TABLE_DEFECT_CELL_RE = re.compile(
    r"(?<![无没不])(?:不符合|偏低|待补强|数量不足|不满足标准|超标)"
)
_OFFICE_UPWIND_MIN_FREQ_RE = re.compile(
    r"(?:行政办公区|办公楼|综合办公楼|非生产区|生活区)(?:与[^，。；\n]{1,12})?"
    r"[^，。；\n]{0,10}?(?:布置|布设|设置|设|位)(?:在|于)(?:全年|常年)?最小频率风向的?上风侧"
)
_PROD_UPWIND_MIN_FREQ_RE = re.compile(
    r"(?:生产区|主体生产区|生产车间|生产装置)[^，。；\n]{0,12}?(?:布置|布设|设置|设|位)(?:在|于)(?:全年|常年)?最小频率风向的?上风侧"
)
_EXHAUST_DOWNWIND_MIN_FREQ_RE = re.compile(
    r"(?:排放口|排风口|排气筒|排放源|散毒点|污染源)[^，。；\n]{0,18}?(?:布置|布设|设置|设|位)(?:在|于)[^，。；\n]{0,12}?(?:全年|常年)?最小频率风向的?下风[向侧]"
)
_PREEVAL_SELF_MEASUREMENT_RE = re.compile(
    r"本次(?:现场勘查|现场调查|评价)[^。；\n]{0,18}?(?:实测(?:确定|检出|测得|获得)|采样检测(?:拟建|本)项目)"
)
_UNGROUNDED_MEAS_VAL_RE = re.compile(
    r"(?:实测(?:结果|浓度|强度|声级|值)?|测得|检测(?:结果|点位)|检出|采样|浓度|声级|强度|粉尘)"
    r"[^。；\n]{0,20}?(\d+(?:\.\d+)?)(?:\s*[～~\-－至到]\s*(\d+(?:\.\d+)?))?\s*(mg/m[³3]|dB\(A\))"
)

_THOUSANDS_COMMA_RE = re.compile(r"(?<=\d),(?=\d{3}(?!\d))")
_LOCKED_NUM_PARSE_RE = re.compile(
    r"^\s*(?:约)?(\d+(?:\.\d+)?)\s*(万元|亿元|万美元|万人民币|元|人|名|项|个|套|台/套|台|种|点次|点|处|级|%|m²|㎡|t/a|t)?\s*$"
)
_LOCKED_NUM_FALLBACK_RE = re.compile(
    r"(\d+(?:\.\d+)?)\s*(万元|亿元|万美元|万人民币|元|人|名|项|个|套|台/套|台|种|点次|点|处|级)?"
)

# 受控核心指标同义词与上下文数值抽取模式：(key_substrings, [(regex_with_group1_num_and_optional_group2_unit), ...])
# 注意：每个 pattern 的 group(1) 必须为纯数值，group(2) 若存在则为单位，便于原地精确替换自愈。
_LOCKED_METRIC_RULES: tuple[tuple[tuple[str, ...], tuple[re.Pattern[str], ...]], ...] = (
    (
        ("总投资",),
        (
            re.compile(
                r"(?:工程|项目)?总投资(?:额)?(?:约|为|共计|共|达|拟定为|核定为)?[：:\s]*(\d+(?:\.\d+)?)\s*(万元|亿元|万美元)"
            ),
        ),
    ),
    (
        ("注册资本", "注册资金"),
        (
            re.compile(
                r"注册(?:资本|资金)(?:约|为|共计|共|达)?[：:\s]*(\d+(?:\.\d+)?)\s*(万元|亿元|万美元|万人民币)"
            ),
        ),
    ),
    (
        ("专项经费", "防治经费"),
        (
            re.compile(
                r"(?:职业病)?防治专项经费(?:概算)?(?:约|为|共计|共|达)?[：:\s]*(\d+(?:\.\d+)?)\s*(万元|亿元)"
            ),
        ),
    ),
    (
        ("定员",),
        (
            re.compile(
                r"(?:核定|新增|现有|项目|岗位|劳动)?(?:总)?定员(?:人数)?(?:约|为|共计|共|达)?[：:\s]*(\d+(?:\.\d+)?)\s*(人|名)"
            ),
        ),
    ),
    (
        ("防护设施",),
        (
            re.compile(
                r"(?:登记|现有|拟采取|配套|配置|设置)?(?:职业病)?防护设施(?:条数|项数|数量|共计|共|约|为|有)?[：:\s]*(\d+(?:\.\d+)?)\s*(项|套|台|处|个)"
            ),
            re.compile(
                r"(?:共|共计|配置|设置|登记)\s*(\d+(?:\.\d+)?)\s*(项|套|台|处|个)\s*(?:职业病)?防护设施"
            ),
        ),
    ),
    (
        ("关键控制点",),
        (
            re.compile(
                r"关键控制(?:点|项)(?:（CCP）)?(?:项数|共计|共|约|为|有|设|设置|确定)?[：:\s]*(\d+(?:\.\d+)?)\s*(项|个|处)"
            ),
            re.compile(
                r"(?:共设置|共确定|共计|共|设置|确定|筛选(?:出)?)\s*(\d+(?:\.\d+)?)\s*(项|个|处)\s*(?:职业病危害)?关键控制(?:点|项)"
            ),
        ),
    ),
    (
        ("检测点次", "总检测点"),
        (
            re.compile(
                r"(?:总|合计|共)?检测(?:点次|点数|点位)(?:共计|共|约|为|有)?[：:\s]*(\d+(?:\.\d+)?)\s*(点次|个|处|次)"
            ),
            re.compile(
                r"(?:共计|合计|共)\s*(\d+(?:\.\d+)?)\s*(个)?\s*检测点(?:次|位)"
            ),
        ),
    ),
    (
        ("超标点",),
        (
            re.compile(
                r"(?:类比)?超标点(?:位|数|次)?(?:共计|共|约|为|有)?[：:\s]*(\d+(?:\.\d+)?)\s*(个|点次|处|项)"
            ),
            re.compile(
                r"(?:检出|出现|存在|有|共)\s*(\d+(?:\.\d+)?)\s*(个|处)\s*超标点"
            ),
        ),
    ),
    (
        ("重点评价因素",),
        (
            re.compile(
                r"重点评价(?:职业病危害|危害)?因素(?:总数|共计|共|约|为|数)?[：:\s]*(\d+(?:\.\d+)?)\s*(项|种|个)"
            ),
            re.compile(
                r"(?:确定|筛选(?:出)?|共)\s*(\d+(?:\.\d+)?)\s*(项|种|个)\s*重点评价(?:职业病危害|危害)?因素"
            ),
        ),
    ),
    (
        ("识别危害因素总数",),
        (
            re.compile(
                r"(?:识别(?:出)?|存在)(?:职业病)?危害因素(?:总数|共计|共|约|为)?[：:\s]*(\d+(?:\.\d+)?)\s*(项|种|个)"
            ),
        ),
    ),
    (
        ("应急设施", "应急配置"),
        (
            re.compile(
                r"(?:现有)?应急(?:救援)?(?:设施|配置|物资|器材)(?:与物资)?(?:条数|项数|共计|共|约|为|有)?[：:\s]*(\d+(?:\.\d+)?)\s*(项|套|台|个)"
            ),
        ),
    ),
    (
        ("评价单元",),
        (
            re.compile(
                r"(?:纳入(?:本次预评价范围的)?)?评价单元(?:总数|数|共计|共|约|为)?[：:\s]*(\d+(?:\.\d+)?)\s*(个|项)"
            ),
        ),
    ),
    (
        ("岗位数", "代表性岗位"),
        (
            re.compile(
                r"(?:作业及管理|代表性作业|代表性|作业)?岗位(?:总数|数|共计|共|约|为)?[：:\s]*(\d+(?:\.\d+)?)\s*(个|项)"
            ),
            re.compile(
                r"(?:涵盖|覆盖|梳理|共)\s*(\d+(?:\.\d+)?)\s*(个)\s*(?:代表性)?(?:作业及管理|作业)?岗位"
            ),
        ),
    ),
    (
        ("建构筑物",),
        (
            re.compile(
                r"建(?:（构）|\(构\))?筑物(?:项数|总数|共计|共|约|为)?[：:\s]*(\d+(?:\.\d+)?)\s*(项|栋|座|个)"
            ),
        ),
    ),
    (
        ("原辅材料",),
        (
            re.compile(
                r"原辅材料(?:总数|共计|共|约|为)?[：:\s]*(\d+(?:\.\d+)?)\s*(项|种|类)"
            ),
        ),
    ),
    (
        ("设备台账",),
        (
            re.compile(
                r"(?:主要生产及公辅(?:环保)?)?设备(?:台账)?(?:项数|共计|共|约|为)?[：:\s]*(\d+(?:\.\d+)?)\s*(项|种)"
            ),
        ),
    ),
    (
        ("管理制度",),
        (
            re.compile(
                r"(?:现行)?(?:职业卫生)?管理制度(?:与操作规程)?(?:项数|共计|共|约|为)?[：:\s]*(\d+(?:\.\d+)?)\s*(项|个|部)"
            ),
        ),
    ),
    (
        ("卫生特征分级",),
        (
            re.compile(
                r"(?:主体)?车间卫生特征分级(?:判定)?(?:为|属|属于)?[：:\s]*([1-4])\s*(级)"
            ),
        ),
    ),
    (
        ("重点监护危害因素",),
        (
            re.compile(
                r"重点(?:监护|接触)(?:职业病)?危害因素(?:总数|数|共计|共|约|为)?[：:\s]*(\d+(?:\.\d+)?)\s*(项|种|个)"
            ),
        ),
    ),
)


def _normalize_numeric_commas(text: str) -> str:
    """去除数字千分位逗号（12,000 -> 12000），同时保留 IUPAC 化学名如 1,1,1-三羟基丙烷。"""
    return _THOUSANDS_COMMA_RE.sub("", text)


def _parse_locked_numeric(raw_val: str) -> tuple[float, str, str] | None:
    """解析受控锁定字符串中的主数值与单位；非数值型字符串返回 None。"""
    cleaned = _normalize_numeric_commas(str(raw_val or "").strip())
    if not cleaned:
        return None
    m = _LOCKED_NUM_PARSE_RE.match(cleaned)
    if not m:
        # 兼容少量带简短中文前缀的值（如 "约 5800 万元"），但排除纯标准编号或含年份的长句
        if len(cleaned) > 24 or re.search(r"(?:GB|GBZ|AQ|WS|19\d{2}|20\d{2})", cleaned):
            return None
        m = _LOCKED_NUM_FALLBACK_RE.search(cleaned)
        if not m:
            return None
    num_str = m.group(1)
    unit = (m.group(2) or "").strip()
    try:
        num = float(num_str)
    except ValueError:
        return None
    canonical = f"{int(num)}" if num.is_integer() else f"{num:g}"
    return num, unit, canonical


def _numbers_match(
    prose_num: float,
    prose_unit: str,
    locked_num: float,
    locked_unit: str,
) -> bool:
    """带金额量纲折算（万元 <-> 亿元）的数值一致性比对。"""
    p_val = prose_num
    l_val = locked_num
    pu = (prose_unit or "").strip()
    lu = (locked_unit or "").strip()
    if pu == "亿元" and lu == "万元":
        p_val = prose_num * 10000.0
    elif pu == "万元" and lu == "亿元":
        l_val = locked_num * 10000.0
    elif pu and lu and ("美元" in pu) != ("美元" in lu):
        # 明确币种不匹配（例如 4100 万美元 vs 4100 万元）视为不一致
        return False
    return abs(p_val - l_val) <= max(1e-6, 1e-4 * abs(l_val))


def _patterns_for_locked_key(key: str) -> list[re.Pattern[str]]:
    patterns: list[re.Pattern[str]] = []
    for key_tokens, pats in _LOCKED_METRIC_RULES:
        if any(tok in key for tok in key_tokens):
            patterns.extend(pats)
    # 兜底：若该 key 未命中预设领域同义词，则按精确键名匹配 "键名[为/共/约/:]数值"
    if not patterns and key.strip():
        patterns.append(
            re.compile(
                rf"{re.escape(key.strip())}(?:共计|共|约|为|达)?[：:\s]*(\d+(?:\.\d+)?)\s*(万元|亿元|万美元|人|名|项|个|套|台|种|点次|点|处|级)?"
            )
        )
    return patterns


@dataclass(frozen=True)
class AuditViolation:
    section_code: str
    rule_id: str
    message: str


class ReportAuditGate:
    """章节及全篇报告确定性合规门禁（含 G-01..G-11 硬规则与确定性自愈）。"""

    def __init__(
        self,
        bundle: ReportEvaluationBundle,
        kb: StandardsRepository,
        *,
        fact_state: object | None = None,
    ) -> None:
        self.bundle = bundle
        self.kb = kb
        self.fact_state = fact_state
        self.valid_table_nums = {tb.table_number.replace(" ", "") for tb in bundle.tables}
        self.cards_by_sec: dict[str, EngineeringVerdictCard] = {
            c.section_code: c for c in bundle.verdict_cards
        }
        self.section_titles: dict[str, str] = {
            s.section_code: s.title for s in bundle.sections
        }
        self.tables_by_sec: dict[str, list[ReportTableData]] = {}
        self._all_chk_defects: list[str] = []
        self.single_floor_buildings: list[str] = []
        _cn_digit_map = {"一": "1", "二": "2", "三": "3", "四": "4", "五": "5", "六": "6", "七": "7", "八": "8", "九": "9"}
        _ar_digit_map = {v: k for k, v in _cn_digit_map.items()}
        for tb in bundle.tables:
            self.tables_by_sec.setdefault(tb.section_code, []).append(tb)
            if tb.table_id == "T_BUILDINGS":
                for row in tb.rows:
                    if len(row) >= 4:
                        b_name = str(row[2]).strip()
                        fl_cell = str(row[3]).strip()
                        if b_name and re.search(r"/\s*1\s*层?\s*$", fl_cell):
                            if b_name not in self.single_floor_buildings:
                                self.single_floor_buildings.append(b_name)
                            if len(b_name) >= 2 and b_name[0] in _cn_digit_map:
                                d = _cn_digit_map[b_name[0]]
                                for v_nm in (f"{d}#{b_name[1:]}", f"{d}号{b_name[1:]}"):
                                    if v_nm not in self.single_floor_buildings:
                                        self.single_floor_buildings.append(v_nm)
                            else:
                                m_ar = re.match(r"^([1-9])(?:#|号)?(.+)$", b_name)
                                if m_ar:
                                    cn_nm = f"{_ar_digit_map[m_ar.group(1)]}{m_ar.group(2)}"
                                    if cn_nm not in self.single_floor_buildings:
                                        self.single_floor_buildings.append(cn_nm)
            if tb.table_id.startswith("T_CHK_"):
                for row in tb.rows:
                    verdict_c = str(row[-1]).strip() if row else ""
                    if "不符合" in verdict_c:
                        lbl = str(row[1] if len(row) > 1 else tb.title).strip()[:24]
                        if lbl and lbl not in self._all_chk_defects:
                            self._all_chk_defects.append(lbl)
        self.locked_risk_level: str | None = self._extract_locked_risk_level(bundle)
        self.bundle_text_blob: str = self._build_bundle_corpus_blob(bundle)
        self.allowed_numeric_tokens: set[str] = self._build_allowed_numeric_tokens(
            self.bundle_text_blob
        )

    @staticmethod
    def _build_allowed_numeric_tokens(blob: str) -> set[str]:
        """构建整套工程底座的权威数字白名单（含整数归一化形式与通用国标阈值常数）。"""
        tokens: set[str] = {
            "0.5", "1", "1.0", "1.5", "2", "2.0", "3", "4", "5", "6", "8",
            "10", "12", "15", "16", "19.5", "20", "23.5", "24", "25", "30",
            "35", "40", "50", "60", "65", "70", "75", "80", "85", "90", "95",
            "100", "120", "180", "200", "300", "500", "1000",
        }
        clean_blob = _THOUSANDS_COMMA_RE.sub("", blob)
        for m in re.finditer(r"\d+(?:\.\d+)?", clean_blob):
            raw = m.group(0)
            tokens.add(raw)
            if "." in raw and raw.endswith("0"):
                tokens.add(raw.rstrip("0").rstrip("."))
        return tokens

    @staticmethod
    def _build_bundle_corpus_blob(bundle: ReportEvaluationBundle) -> str:
        """构建整套 ReportEvaluationBundle（全部判定卡 + 全部表格标题/表头/单元格/脚注）全量事实语料库，供 G-11 跨项目串味校验。"""
        chunks: list[str] = [sec.title for sec in bundle.sections if sec.title]
        for card in bundle.verdict_cards:
            chunks.append(card.topic)
            chunks.append(card.conclusion.value)
            chunks.extend(card.engineering_facts)
            chunks.extend(f"{k}:{v}" for k, v in card.locked_numbers.items())
            chunks.extend(card.standard_citations)
            chunks.extend(card.required_recommendations)
        for tb in bundle.tables:
            chunks.append(tb.title)
            for hdr_row in tb.headers:
                chunks.extend(str(c) for c in hdr_row if c)
            for row in tb.rows:
                chunks.extend(str(c) for c in row if c)
            if tb.footnote:
                chunks.append(tb.footnote)
        return "\n".join(chunks)

    def _entity_supported_by_bundle(self, entity_term: str, evidence_tokens: tuple[str, ...]) -> bool:
        if entity_term in self.bundle_text_blob:
            return True
        for ev in evidence_tokens:
            if ev == "RTO":
                if re.search(r"(?<![A-Za-z])RTO(?![A-Za-z])", self.bundle_text_blob):
                    return True
            elif ev in self.bundle_text_blob:
                return True
        return False

    def _audit_foreign_entities_and_contradictions(
        self, section_code: str, text: str
    ) -> list[AuditViolation]:
        """G-11 硬门禁：拦截跨行业外厂工程实体幻觉、受限空间伪载体幻觉与表正达标/风向矛盾。"""
        violations: list[AuditViolation] = []

        # 1) 扫描高区分度外厂工艺/设备/地名幻觉
        hallucinated_entities: list[str] = []
        for entity_term, ev_tokens in _HIGH_RISK_FOREIGN_ENTITIES:
            if self._entity_supported_by_bundle(entity_term, ev_tokens):
                continue
            pattern = (
                re.compile(r"(?<![A-Za-z])RRTO(?![A-Za-z])")
                if entity_term == "RRTO"
                else re.compile(re.escape(entity_term))
            )
            for m in pattern.finditer(text):
                # 检查同一分句前文是否为明确否定陈述（如“本项目不涉及新建生产车间”“无储罐区”）
                clause_start = max(
                    text.rfind("。", 0, m.start()),
                    text.rfind("；", 0, m.start()),
                    text.rfind("，", 0, m.start()),
                    text.rfind("\n", 0, m.start()),
                )
                prefix = text[clause_start + 1 : m.start()]
                if _NEGATED_ENTITY_PREFIX_RE.search(prefix):
                    continue
                if entity_term not in hallucinated_entities:
                    hallucinated_entities.append(entity_term)
                break

        if hallucinated_entities:
            preview = "、".join(f"“{e}”" for e in hallucinated_entities[:6])
            violations.append(
                AuditViolation(
                    section_code,
                    "G-11_FOREIGN_ENTITY_HALLUCINATION",
                    f"正文出现本项目评价包（判定卡与全部表格）中完全不存在的外厂工艺/设备/地名幻觉词：{preview}，严禁跨项目串味编造",
                )
            )

        # 2) 扫描受限空间伪载体幻觉（将恒温恒湿试验箱/手套箱/真空烘箱/鼓风干燥箱/马弗炉/配电柜称为受限空间）
        for m_cs in _PSEUDO_CONFINED_ASSERT_RE.finditer(text):
            sent_start = max(text.rfind("。", 0, m_cs.start()), text.rfind("\n", 0, m_cs.start()))
            sent_end_candidates = [p for p in (text.find("。", m_cs.end()), text.find("\n", m_cs.end())) if p != -1]
            sent_end = min(sent_end_candidates) + 1 if sent_end_candidates else len(text)
            sent_slice = text[sent_start + 1 : sent_end]
            if not _PSEUDO_CONFINED_NEGATION_RE.search(sent_slice):
                violations.append(
                    AuditViolation(
                        section_code,
                        "G-11_FOREIGN_ENTITY_OR_CONTRADICTION",
                        f"正文误将小型实验箱/烘箱/配电柜列为受限空间（“{m_cs.group(0)[:36]}”），违反受限空间工程定义",
                    )
                )
                break

        # 3) 扫描本节挂载表“不符合/偏低”与正文“全部符合/均落在限值区间”以及风向布置矛盾
        mounted = self.tables_by_sec.get(section_code, [])
        defect_clues: list[str] = []
        table_blob = ""
        for tb in mounted:
            for row in tb.rows:
                row_join = " ".join(str(c) for c in row if c)
                table_blob += " " + row_join
                for cell in row[-2:]:
                    c_str = str(cell).strip()
                    if c_str and len(c_str) <= 64 and _TABLE_DEFECT_CELL_RE.search(c_str):
                        row_head = str(row[1] if len(row) > 1 else row[0]).strip()[:18]
                        defect_clues.append(f"{tb.table_number}({row_head}:{c_str[:14]})")
                        break

        if defect_clues:
            m_sweep = _SWEEPING_ALL_COMPLIANT_RE.search(text)
            if m_sweep:
                # 排除明确带有“整改后/补强后”前置条件的表述
                pre_sweep = text[max(0, m_sweep.start() - 10) : m_sweep.start()]
                if not re.search(r"(?:整改|补强|增设|完善)后", pre_sweep):
                    violations.append(
                        AuditViolation(
                            section_code,
                            "G-11_FOREIGN_ENTITY_OR_CONTRADICTION",
                            f"本节附表存在不符合或偏低条目（{'；'.join(defect_clues[:3])}），正文严禁笼统断言“{m_sweep.group(0)}”",
                        )
                    )

        card = self.cards_by_sec.get(section_code)
        card_blob = " ".join(card.engineering_facts) if card else ""
        combined_ref = f"{table_blob} {card_blob}"
        if (
            re.search(r"未布置在(?:全年|常年)?最小频率风向的?上风侧", combined_ref)
            and _PROD_UPWIND_MIN_FREQ_RE.search(text)
            and not re.search(r"未布置在(?:全年|常年)?最小频率风向的?上风侧", text)
        ):
            violations.append(
                AuditViolation(
                    section_code,
                    "G-11_FOREIGN_ENTITY_OR_CONTRADICTION",
                    "本节表/卡已认定“生产区未布置在全年最小频率风向的上风侧”，正文反向断言位于上风侧造成自相矛盾",
                )
            )
        elif (
            re.search(r"(?:办公|非生产区)[^。；\n]{0,24}最小频率风向的?下风侧", combined_ref)
            and not re.search(r"(?:办公|非生产区)[^。；\n]{0,24}最小频率风向的?上风侧", combined_ref)
            and _OFFICE_UPWIND_MIN_FREQ_RE.search(text)
        ):
            violations.append(
                AuditViolation(
                    section_code,
                    "G-11_FOREIGN_ENTITY_OR_CONTRADICTION",
                    "本节附表载明行政办公/非生产区位于最小频率风向下风侧，正文误写为最小频率风向上风侧造成跨表正矛盾",
                )
            )
        if _EXHAUST_DOWNWIND_MIN_FREQ_RE.search(text):
            violations.append(
                AuditViolation(
                    section_code,
                    "G-11_FOREIGN_ENTITY_OR_CONTRADICTION",
                    "排放口/排风口风向方位错误：污染源/排气筒不应布置在最小频率风向的下风侧（应位于最小频率风向上风侧/全年主导风向下风侧）",
                )
            )

        # 5) 拓扑绑定校验（仓库专用风机不可张冠李戴为主厂房风机；排气筒归属不可跨套串写）
        if self.fact_state is not None:
            for fan_tok, wh_name in getattr(self.fact_state, "warehouse_only_fan_tokens", []):
                for m_f in re.finditer(re.escape(fan_tok), text):
                    ctx = text[max(0, m_f.start() - 60) : min(len(text), m_f.end() + 60)]
                    if any(k in ctx for k in ("主厂房", "反应区", "反应釜")) and wh_name not in ctx:
                        violations.append(
                            AuditViolation(
                                section_code,
                                "G-11_FOREIGN_ENTITY_OR_CONTRADICTION",
                                f"拓扑错配：属于“{wh_name}”的“{fan_tok}”严禁写为主厂房/反应区通风风机",
                            )
                        )
                        break

            for op_kw, expected_stack, _ in getattr(self.fact_state, "process_stack_bindings", []):
                for m_op in re.finditer(rf"{re.escape(op_kw)}[^。；\n]{{0,40}}?(DA\d{{2,4}})", text):
                    found_stack = m_op.group(1).upper()
                    if found_stack != expected_stack.upper():
                        violations.append(
                            AuditViolation(
                                section_code,
                                "G-11_FOREIGN_ENTITY_OR_CONTRADICTION",
                                f"排气筒拓扑错配：“{op_kw}”废气应接至 {expected_stack}，正文错关联为 {found_stack}",
                            )
                        )
                        break

        # 6) 单层建筑楼层一致性校验（禁止在登记为1层的建筑内编造二层/三层作业工位）
        for bname in self.single_floor_buildings:
            m_fl = re.search(
                rf"{re.escape(bname)}[^。；\n]{{0,16}}?(?:二|两|2|三|3|四|4)\s*[层楼F]",
                text,
            )
            if m_fl and not re.search(r"(?:不设|无|不涉及|严禁|未建)", m_fl.group(0)):
                violations.append(
                    AuditViolation(
                        section_code,
                        "G-11_FOREIGN_ENTITY_OR_CONTRADICTION",
                        f"单层建筑层数冲突：“{bname}”登记为1层，正文误写多层工位（{m_fl.group(0)}）",
                    )
                )

        # 7) 综合结论节（11.1 新建结论 或 12.1 改扩建结论）必须正面反映前序检查表“不符合”项
        sec_t = self.section_titles.get(section_code, "")
        if self._all_chk_defects and section_code in ("11.1", "12.1") and ("结论" in sec_t or not sec_t):
            if "不符合" not in text and "整改" not in text and "偏低" not in text:
                violations.append(
                    AuditViolation(
                        section_code,
                        "G-11_FOREIGN_ENTITY_OR_CONTRADICTION",
                        f"前序检查表存在 {len(self._all_chk_defects)} 项“不符合”，本节综合建议/结论必须正面提及整改闭环要求",
                    )
                )

        return violations

    def _extract_locked_risk_level(self, bundle: ReportEvaluationBundle) -> str | None:
        """从第 1.1 节判定卡（或主要技术经济指标表）提取全书锁定的职业病危害风险分类（严重/一般）。"""
        raw_val = ""
        card_11 = self.cards_by_sec.get("1.1")
        if card_11 and card_11.locked_numbers:
            raw_val = str(card_11.locked_numbers.get("职业病危害风险分类", "")).strip()
        if not raw_val:
            for tb in bundle.tables:
                if tb.table_id == "T_TECH_ECON":
                    for row in tb.rows:
                        if len(row) >= 4 and "风险分类" in row[1]:
                            raw_val = str(row[3]).strip()
                            break
                if raw_val:
                    break
        has_severe = "严重" in raw_val
        has_general = "一般" in raw_val
        if has_severe and not has_general:
            return "严重"
        if has_general and not has_severe:
            return "一般"
        return None

    def _audit_locked_numbers(
        self,
        section_code: str,
        text: str,
        *,
        enforce_strict_anchors: bool = False,
    ) -> list[AuditViolation]:
        card = self.cards_by_sec.get(section_code)
        if not card or not card.locked_numbers:
            return []

        norm_text = _normalize_numeric_commas(text)
        violations: list[AuditViolation] = []

        for key, raw_val in card.locked_numbers.items():
            parsed = _parse_locked_numeric(raw_val)
            if parsed is None:
                continue
            locked_num, locked_unit, canonical_str = parsed
            patterns = _patterns_for_locked_key(key)
            matched_any = False
            has_contradiction = False

            for pat in patterns:
                for m in pat.finditer(norm_text):
                    matched_any = True
                    prose_num = float(m.group(1))
                    prose_unit = m.group(2) if m.lastindex and m.lastindex >= 2 and m.group(2) else ""
                    if not _numbers_match(prose_num, prose_unit, locked_num, locked_unit):
                        has_contradiction = True
                        break
                if has_contradiction:
                    break

            if has_contradiction:
                violations.append(
                    AuditViolation(
                        section_code,
                        "G-07_LOCKED_VALUE_DRIFT",
                        f"正文数值与工程判定卡受控锁定值不一致：{key} 应为“{raw_val}”",
                    )
                )
            elif enforce_strict_anchors and not matched_any:
                # 严格锚点模式：若正文完全未提及该受控数值，也触发漂移告警
                raw_token_present = bool(
                    re.search(rf"(?<!\d){re.escape(canonical_str)}(?:\.0+)?(?!\d)", norm_text)
                )
                if not raw_token_present:
                    violations.append(
                        AuditViolation(
                            section_code,
                            "G-07_LOCKED_VALUE_DRIFT",
                            f"正文数值与工程判定卡受控锁定值不一致：{key} 应为“{raw_val}”",
                        )
                    )

        return violations

    def audit_section_prose(
        self,
        section_code: str,
        text: str,
        *,
        enforce_strict_anchors: bool = False,
    ) -> list[AuditViolation]:
        violations: list[AuditViolation] = []
        if not text.strip():
            return violations

        # G-01: 脱敏占位符或 Markdown 污染检查
        if "{{" in text or "}}" in text:
            violations.append(
                AuditViolation(section_code, "G-01_PLACEHOLDER_LEAK", "正文中残留脱敏模板占位符 {{...}}")
            )
        if re.search(r"(?m)^\s*#{1,6}\s+", text) or "|---" in text or "**" in text:
            violations.append(
                AuditViolation(section_code, "G-02_MARKDOWN_SYNTAX", "正文中残留 Markdown 标题符号 #、加粗 ** 或竖线表格语法")
            )

        # G-03: 禁止模糊引表套话与裸露的“待补充”字样
        for phrase in _VAGUE_REF_PHRASES:
            if phrase in text:
                violations.append(
                    AuditViolation(
                        section_code,
                        "G-03_VAGUE_OR_GAP_TOKEN",
                        f"正文中出现禁用的模糊套话或裸缺口词“{phrase}”（缺口应统一归入补充资料清单或写明“须在施工图/专篇阶段核实”）",
                    )
                )

        # G-04: 表号交叉引用 100% 闭合检查
        for m in _TABLE_REF_RE.finditer(text):
            ref_token = f"表{m.group(1)}"
            if ref_token not in self.valid_table_nums:
                violations.append(
                    AuditViolation(
                        section_code,
                        "G-04_DANGLING_TABLE_REF",
                        f"正文引用了不存在的表号“{ref_token}”（合法表号集合共 {len(self.valid_table_nums)} 张）",
                    )
                )

        # G-05: 引用国家标准现行有效性及废止/前缀笔误拦截
        explicit_std_spans: list[tuple[int, int]] = []
        for pat, replacement, reason in _EXPLICIT_STD_FIX_RULES:
            for m_ex in pat.finditer(text):
                raw_bad = m_ex.group(0)
                explicit_std_spans.append((m_ex.start(), m_ex.end()))
                violations.append(
                    AuditViolation(
                        section_code,
                        "G-05_REPEALED_STANDARD",
                        f"正文引用了已废止或误写的标准号“{raw_bad}”（应更正为: {replacement}；{reason}）",
                    )
                )

        for m in _STD_CODE_RE.finditer(text):
            if any(m.start() >= s and m.end() <= e for s, e in explicit_std_spans):
                continue
            raw_std = m.group(1)
            norm_compact = re.sub(r"\s+", "", raw_std).replace("—", "-")
            info = self.kb.verify_standard(raw_std)
            repealed_norm = {re.sub(r"\s+", "", c).replace("—", "-") for c in info.repealed_codes}

            is_older_edition = False
            if info.latest_active_code:
                cur_yr = _STD_YEAR_RE.search(norm_compact)
                lat_norm = re.sub(r"\s+", "", info.latest_active_code).replace("—", "-")
                lat_yr = _STD_YEAR_RE.search(lat_norm)
                if cur_yr and lat_yr and int(cur_yr.group(0)) < int(lat_yr.group(0)):
                    is_older_edition = True

            if info.state == "废止" or norm_compact in repealed_norm or is_older_edition:
                violations.append(
                    AuditViolation(
                        section_code,
                        "G-05_REPEALED_STANDARD",
                        f"正文引用了已废止的旧标准“{raw_std}”（现行有效版本为: {info.latest_active_code or '请核查新标'}）",
                    )
                )
            elif info.state == "未收录" and norm_compact not in _CURATED_NON_KB_STANDARDS:
                violations.append(
                    AuditViolation(
                        section_code,
                        "G-05_UNVERIFIED_STANDARD",
                        f"正文引用了权威标准库未收录的标准号“{raw_std}”，请核实标准编号是否存在或已合并更新",
                    )
                )

        # G-06: 废止法规文号与原始磁盘文件名残留拦截
        for bad_doc_code, hint in _OUTDATED_REG_PATTERNS:
            if bad_doc_code in text:
                violations.append(
                    AuditViolation(
                        section_code,
                        "G-06_OUTDATED_REGULATION",
                        f"正文引用了已修订/废止的旧法规文号“{bad_doc_code}”（{hint}）",
                    )
                )
        if _RAW_FILE_EXT_RE.search(text):
            violations.append(
                AuditViolation(
                    section_code,
                    "G-06_RAW_FILENAME_LEAK",
                    "正文中泄露了带扩展名的原始磁盘文件名（如 .pdf/.docx），应规范化为正式中文技术文件书名号表述",
                )
            )

        # G-07: 判定卡受控锁定数值漂移/矛盾拦截
        violations.extend(
            self._audit_locked_numbers(
                section_code, text, enforce_strict_anchors=enforce_strict_anchors
            )
        )

        # G-08: 本节所附表格必须在正文显式引出
        mounted_tables = self.tables_by_sec.get(section_code, [])
        if mounted_tables:
            for tb in mounted_tables:
                norm_num = tb.table_number.replace(" ", "")
                suffix = norm_num[1:] if norm_num.startswith("表") else norm_num
                if not re.search(rf"表\s*{re.escape(suffix)}(?!\d)", text):
                    violations.append(
                        AuditViolation(
                            section_code,
                            "G-08_MISSING_MOUNTED_TABLE_REF",
                            f"本节所附“{tb.table_number}”（{tb.title}）未在正文中显式引用该表号",
                        )
                    )

        # G-09: 法规概念红线、公文标点黑话红线及全书风险分类一致性锁死校验
        for redline_tok, hint in _REGULATORY_CONCEPT_REDLINES:
            if redline_tok in text:
                violations.append(
                    AuditViolation(
                        section_code,
                        "G-09_REGULATORY_CONCEPT_REDLINE",
                        f"正文出现已废止的法规概念红线词“{redline_tok}”（{hint}）",
                    )
                )

        if any(q in text for q in _VERTICAL_QUOTES):
            violations.append(
                AuditViolation(
                    section_code,
                    "G-09_STYLE_OR_JARGON",
                    "正文出现大陆公文禁用的竖排直角引号，依据 GB/T 15834—2011 应统一替换为标准中文双弯引号（“”）",
                )
            )

        if _SOFTWARE_JARGON_RE.search(text):
            violations.append(
                AuditViolation(
                    section_code,
                    "G-09_STYLE_OR_JARGON",
                    "正文出现软件工程黑话“本节已挂载”，应规范表述为“相关核查与统计明细见”或“详见”",
                )
            )

        if self.locked_risk_level == "严重" and _RISK_OPPOSITE_GENERAL_RE.search(text):
            violations.append(
                AuditViolation(
                    section_code,
                    "G-09_RISK_CLASS_CONFLICT",
                    "正文出现与第1.1节锁定的项目职业病危害风险分类（严重）相反的判定（误写为“一般”）",
                )
            )
        elif self.locked_risk_level == "一般" and _RISK_OPPOSITE_SEVERE_RE.search(text):
            violations.append(
                AuditViolation(
                    section_code,
                    "G-09_RISK_CLASS_CONFLICT",
                    "正文出现与第1.1节锁定的项目职业病危害风险分类（一般）相反的判定（误写为“严重”）",
                )
            )

        # G-10: 工程公文去 AI 味硬门禁（拦截残留 AI 黑话标志词、空洞尾巴病句、讲义式预告句及非第12章滥用“综上所述”）
        hard_ai_tells = [t for t in detect_ai_writing_tells(section_code, text) if t.severity == "hard"]
        if hard_ai_tells:
            seen_tells: list[str] = []
            for item in hard_ai_tells:
                tok = item.matched_text.strip()
                if tok and tok not in seen_tells:
                    seen_tells.append(tok)
            preview = "、".join(f"“{x}”" for x in seen_tells[:5])
            violations.append(
                AuditViolation(
                    section_code,
                    "G-10_AI_SLOP_TELL",
                    f"正文残留典型 AI 写作套话/讲义预告或非第12章滥用“综上所述”（命中：{preview}；{hard_ai_tells[0].message}）",
                )
            )

        # G-11: 外厂工程实体/地名幻觉、受限空间伪载体幻觉与表正达标/风向矛盾硬门禁
        violations.extend(self._audit_foreign_entities_and_contradictions(section_code, text))

        # G-12: 零实测数值硬红线（仅附合规汇总表 T_ANALOG_MON_COMPLIANCE 且无逐点实测表时，严禁脑补具体实测值）
        sec_tables = self.tables_by_sec.get(section_code, [])
        if any(tb.table_id == "T_ANALOG_MON_COMPLIANCE" for tb in sec_tables):
            zero_rec_rx = re.compile(
                r"(?:实测(?:结果|浓?度?|声级|值)?|测得|检测结果|检出|时间加权平均浓度|短时间接触浓度|C-?TWA|C-?STEL|MAC|LEX,8h|等效声级)"
                r"[^。；\n]{0,16}?(?:低于|<|＜|为|达|在|约)?\s*\d+(?:\.\d+)?(?:\s*[~～\-－]\s*\d+(?:\.\d+)?)?\s*(?:mg/m[³3]|dB\(A\)|℃)"
            )
            for m_zf in zero_rec_rx.finditer(text):
                ctx_before = text[max(0, m_zf.start() - 14) : m_zf.start()]
                if any(k in m_zf.group(0) or k in ctx_before for k in ("限值", "GBZ", "标准")):
                    continue
                violations.append(
                    AuditViolation(
                        section_code,
                        "G-12_ZERO_RECORD_FABRICATION",
                        f"本节无逐点原始实测数据（仅附定性汇总说明），严禁自行编造具体实测数值：“{m_zf.group(0)}”",
                    )
                )
                break

        # G-13: 预评价报告严禁在正文中宣称“本次现场勘查对拟建项目实测确定”
        if "status" not in (self.bundle.report_kind or "").lower() and "现状" not in (self.bundle.report_kind or ""):
            for m_sm in _PREEVAL_SELF_MEASUREMENT_RE.finditer(text):
                ctx_sm = text[max(0, m_sm.start() - 12) : m_sm.end()]
                if "类比" not in ctx_sm:
                    violations.append(
                        AuditViolation(
                            section_code,
                            "G-13_PREEVAL_SELF_MEASUREMENT",
                            f"预评价工程尚未投产，严禁宣称由“本次现场勘查”直接实测确定：“{m_sm.group(0)}”",
                        )
                    )
                    break

        # G-14: 受控数字白名单硬门禁（拦截正文中脱离工程底座与标准常数的无根据实测浓度/声级数值）
        for m_mv in _UNGROUNDED_MEAS_VAL_RE.finditer(text):
            ctx_m = text[max(0, m_mv.start() - 10) : min(len(text), m_mv.end() + 10)]
            if any(k in ctx_m for k in ("限值", "GBZ", "标准")):
                continue
            bad_vals = []
            for grp_v in (m_mv.group(1), m_mv.group(2)):
                if not grp_v:
                    continue
                norm_v = grp_v.rstrip("0").rstrip(".") if "." in grp_v else grp_v
                if grp_v not in self.allowed_numeric_tokens and norm_v not in self.allowed_numeric_tokens:
                    bad_vals.append(f"{grp_v}{m_mv.group(3)}")
            if bad_vals:
                violations.append(
                    AuditViolation(
                        section_code,
                        "G-14_UNGROUNDED_NUMERIC",
                        f"正文出现未在工程台账与实测数据集落位的无依据测量数值（{'、'.join(bad_vals)}），严禁编造具体实测数据",
                    )
                )
                break

        return violations

    def auto_heal_prose(
        self,
        section_code: str,
        paragraphs: list[str],
        violations: list[AuditViolation],
    ) -> tuple[list[str], list[str]]:
        """对确定性可修复的门禁违规执行原地机械自愈，返回 `(healed_paragraphs, healed_notes)`。"""
        if not paragraphs or not violations:
            return list(paragraphs), []

        healed = list(paragraphs)
        notes: list[str] = []
        rule_ids = {v.rule_id for v in violations}

        # 1. G-02: 清除残留 Markdown 语法
        if "G-02_MARKDOWN_SYNTAX" in rule_ids:
            new_healed: list[str] = []
            changed = False
            for p in healed:
                orig = p
                cleaned = re.sub(r"(?m)^\s*#{1,6}\s+", "", p)
                cleaned = cleaned.replace("**", "").replace("__", "")
                if "|---" in cleaned:
                    lines = [ln for ln in cleaned.splitlines() if "|---" not in ln]
                    cleaned = "\n".join(lines).strip()
                if cleaned != orig:
                    changed = True
                if cleaned:
                    new_healed.append(cleaned)
            if changed:
                healed = new_healed
                notes.append("自动清除残留 Markdown 格式标记（# / ** / 表格分隔线）")

        # 2. G-05: 替换已废止旧标准号与前缀笔误为最新现行标准号
        if "G-05_REPEALED_STANDARD" in rule_ids:
            replaced_pairs: list[str] = []

            def _resolve_explicit_replacement(raw_hit: str, base_target: str) -> str:
                # 若目标是 GB 50187 / GB 5083 且原命中带有年份后缀，保留或升级为现行年份
                yr_m = re.search(r"([—\-])((?:19|20)\d{2})$", raw_hit)
                if base_target == "GB 50187" and yr_m:
                    return f"GB 50187—{yr_m.group(2)}"
                if base_target == "GB 5083" and yr_m:
                    yr_int = int(yr_m.group(2))
                    return "GB 5083—2023" if yr_int < 2023 else f"GB 5083—{yr_m.group(2)}"
                return base_target

            for idx, p in enumerate(healed):
                cur = p
                for pat, target_std, _ in _EXPLICIT_STD_FIX_RULES:
                    def _replace_explicit(m: re.Match[str], _tgt: str = target_std) -> str:
                        raw_bad = m.group(0)
                        fixed = _resolve_explicit_replacement(raw_bad, _tgt)
                        pair = f"{raw_bad} → {fixed}"
                        if pair not in replaced_pairs:
                            replaced_pairs.append(pair)
                        return fixed

                    cur = pat.sub(_replace_explicit, cur)

                def _replace_std(m: re.Match[str]) -> str:
                    raw_std = m.group(1)
                    norm_compact = re.sub(r"\s+", "", raw_std).replace("—", "-")
                    info = self.kb.verify_standard(raw_std)
                    repealed_norm = {
                        re.sub(r"\s+", "", c).replace("—", "-") for c in info.repealed_codes
                    }
                    is_older = False
                    if info.latest_active_code:
                        cur_yr = _STD_YEAR_RE.search(norm_compact)
                        lat_norm = re.sub(r"\s+", "", info.latest_active_code).replace("—", "-")
                        lat_yr = _STD_YEAR_RE.search(lat_norm)
                        if cur_yr and lat_yr and int(cur_yr.group(0)) < int(lat_yr.group(0)):
                            is_older = True
                    if (
                        (info.state == "废止" or norm_compact in repealed_norm or is_older)
                        and info.latest_active_code
                    ):
                        pair = f"{raw_std} → {info.latest_active_code}"
                        if pair not in replaced_pairs:
                            replaced_pairs.append(pair)
                        return info.latest_active_code
                    return raw_std

                healed[idx] = _STD_CODE_RE.sub(_replace_std, cur)
            if replaced_pairs:
                notes.append(f"自动替换已废止或误写标准：{'；'.join(replaced_pairs)}")

        # 3. G-06: 替换废止旧法规文号 & 剥离原始磁盘文件扩展名
        if "G-06_OUTDATED_REGULATION" in rule_ids:
            reg_notes: list[str] = []
            for idx, p in enumerate(healed):
                cur = p
                for old_code, new_code in _OUTDATED_REG_AUTO_REPLACE.items():
                    if old_code in cur:
                        cur = cur.replace(old_code, new_code)
                        pair = f"{old_code} → {new_code}"
                        if pair not in reg_notes:
                            reg_notes.append(pair)
                healed[idx] = cur
            if reg_notes:
                notes.append(f"自动更新已废止法规文号：{'；'.join(reg_notes)}")

        if "G-06_RAW_FILENAME_LEAK" in rule_ids:
            changed = False
            for idx, p in enumerate(healed):
                cleaned = _RAW_FILE_EXT_RE.sub("", p)
                if cleaned != p:
                    healed[idx] = cleaned
                    changed = True
            if changed:
                notes.append("自动规范化剥离原始文件扩展名（.pdf/.docx/.xlsx）")

        # 4. G-03: 清除模糊引表套话与裸缺口词
        if "G-03_VAGUE_OR_GAP_TOKEN" in rule_ids:
            mounted = self.tables_by_sec.get(section_code, [])
            table_hint = (
                f"详见{'、'.join(tb.table_number for tb in mounted)}"
                if mounted
                else "详见本报告对应工程核查表"
            )
            changed = False
            for idx, p in enumerate(healed):
                cur = p
                for vague in ("详见相应章节表格", "见相应章节表格", "详见相关表格"):
                    if vague in cur:
                        cur = cur.replace(vague, table_hint)
                if "待补充" in cur:
                    cur = cur.replace("待补充", "须在施工图/专篇阶段核实")
                if cur != p:
                    healed[idx] = cur
                    changed = True
            if changed:
                notes.append("自动替换禁用模糊引表套话及裸缺口词")

        # 5. G-07: 原地修正受控锁定数值矛盾（无法原地替换时追加核定说明）
        if "G-07_LOCKED_VALUE_DRIFT" in rule_ids:
            card = self.cards_by_sec.get(section_code)
            if card and card.locked_numbers:
                healed_keys: list[str] = []
                for key, raw_val in card.locked_numbers.items():
                    parsed = _parse_locked_numeric(raw_val)
                    if parsed is None:
                        continue
                    locked_num, locked_unit, canonical_str = parsed
                    patterns = _patterns_for_locked_key(key)
                    key_fixed_in_place = False
                    key_had_mismatch = False

                    for idx, p in enumerate(healed):
                        norm_p = _normalize_numeric_commas(p)
                        cur = norm_p
                        for pat in patterns:
                            def _fix_match(m: re.Match[str]) -> str:
                                nonlocal key_fixed_in_place, key_had_mismatch
                                prose_num = float(m.group(1))
                                prose_unit = (
                                    m.group(2)
                                    if m.lastindex and m.lastindex >= 2 and m.group(2)
                                    else ""
                                )
                                if _numbers_match(prose_num, prose_unit, locked_num, locked_unit):
                                    return m.group(0)
                                key_had_mismatch = True
                                key_fixed_in_place = True
                                start_n, end_n = m.span(1)
                                base_s = m.start()
                                rel_s = start_n - base_s
                                rel_e = end_n - base_s
                                seg = m.group(0)
                                if (
                                    locked_unit
                                    and m.lastindex
                                    and m.lastindex >= 2
                                    and m.group(2)
                                    and ("美元" in prose_unit) != ("美元" in locked_unit)
                                ):
                                    u_s, u_e = m.span(2)
                                    return (
                                        seg[:rel_s]
                                        + canonical_str
                                        + seg[rel_e : u_s - base_s]
                                        + locked_unit
                                        + seg[u_e - base_s :]
                                    )
                                return seg[:rel_s] + canonical_str + seg[rel_e:]

                            cur = pat.sub(_fix_match, cur)
                        if cur != norm_p:
                            healed[idx] = cur

                    if key_fixed_in_place:
                        healed_keys.append(f"{key} → {raw_val}")
                    elif any(key in v.message for v in violations if v.rule_id == "G-07_LOCKED_VALUE_DRIFT") and not key_had_mismatch:
                        # 严格锚点缺失但未命中矛盾句式时，在末段补充核定说明
                        healed[-1] = f"{healed[-1].rstrip('。')}（经核定：{key}为{raw_val}）。"
                        healed_keys.append(f"补注 {key}={raw_val}")

                if healed_keys:
                    notes.append(f"自动修正受控锁定数值偏差：{'；'.join(healed_keys)}")

        # 6. G-08: 补全本节所附但正文中遗漏的表号引用
        if "G-08_MISSING_MOUNTED_TABLE_REF" in rule_ids:
            mounted = self.tables_by_sec.get(section_code, [])
            joined = "\n".join(healed)
            missing_nums: list[str] = []
            for tb in mounted:
                norm_num = tb.table_number.replace(" ", "")
                suffix = norm_num[1:] if norm_num.startswith("表") else norm_num
                if not re.search(rf"表\s*{re.escape(suffix)}(?!\d)", joined):
                    missing_nums.append(tb.table_number)
            if missing_nums:
                ref_sentence = f"相关统计与核查明细详见{'、'.join(missing_nums)}。"
                healed.append(ref_sentence)
                notes.append(f"自动补全表号引用：{'、'.join(missing_nums)}")

        # 7. G-09: 确定性替换已废止法规概念红线词、竖排直角引号/软件黑话及风险分类倒挂
        if "G-09_REGULATORY_CONCEPT_REDLINE" in rule_ids:
            g09_pairs: list[str] = []
            for idx, p in enumerate(healed):
                cur = p
                for bad_phrase, good_phrase in _REGULATORY_CONCEPT_AUTO_REPLACE:
                    if bad_phrase in cur:
                        cur = cur.replace(bad_phrase, good_phrase)
                        pair = f"{bad_phrase} → {good_phrase}"
                        if pair not in g09_pairs:
                            g09_pairs.append(pair)
                healed[idx] = cur
            if g09_pairs:
                notes.append(f"自动替换法规概念红线表述：{'；'.join(g09_pairs)}")

        if "G-09_STYLE_OR_JARGON" in rule_ids:
            style_changed = False
            for idx, p in enumerate(healed):
                cur = (
                    p.replace("『", "“")
                    .replace("』", "”")
                    .replace("「", "“")
                    .replace("」", "”")
                )
                cur = _SOFTWARE_JARGON_RE.sub("相关核查明细见", cur)
                if cur != p:
                    healed[idx] = cur
                    style_changed = True
            if style_changed:
                notes.append("自动净化竖排直角引号为标准双弯引号并替换软件黑话“本节已挂载”")

        if "G-09_RISK_CLASS_CONFLICT" in rule_ids and self.locked_risk_level in ("严重", "一般"):
            risk_changed = False
            target_cls = self.locked_risk_level
            wrong_cls = "一般" if target_cls == "严重" else "严重"
            pat = _RISK_OPPOSITE_GENERAL_RE if target_cls == "严重" else _RISK_OPPOSITE_SEVERE_RE
            for idx, p in enumerate(healed):
                cur = pat.sub(lambda m: m.group(0).replace(wrong_cls, target_cls), p)
                if cur != p:
                    healed[idx] = cur
                    risk_changed = True
            if risk_changed:
                notes.append(f"自动修正与第1.1节冲突的职业病危害风险分类（统一锁定为“{target_cls}”）")

        # 8. G-10: 确定性手术刀去 AI 味净化（零误伤 G-01~G-09，100% 保留数值、标准号与表号）
        if "G-10_AI_SLOP_TELL" in rule_ids:
            before_joined = "\n".join(healed)
            purified_joined = apply_deterministic_humanizer(section_code, before_joined)
            purified_paras = [ln.strip() for ln in purified_joined.splitlines() if ln.strip()]
            if purified_paras and "\n".join(purified_paras) != before_joined:
                healed = purified_paras
                notes.append("自动执行工程公文去AI味净化（剥离AI黑话套话/会计腔/刷屏“评价：”及非第12章“综上所述”）")

        # 9. G-11: 安全剥离跨项目外厂幻觉实体分句、修正受限空间伪载体及消除表正达标/风向矛盾
        if "G-11_FOREIGN_ENTITY_HALLUCINATION" in rule_ids:
            unsupported_terms = [
                term
                for term, ev in _HIGH_RISK_FOREIGN_ENTITIES
                if not self._entity_supported_by_bundle(term, ev)
            ]
            location_terms = {"相城区", "吴中区", "虎丘区", "姑苏区", "昆山市", "张家港市", "太仓市"}
            removed_entities: list[str] = []
            new_healed_g11: list[str] = []

            for p in healed:
                cur_p = p
                # 异地行政区划词直接安全替换为“项目所在地”以保留整句有效工程参数与表号
                for loc_tok in location_terms:
                    if loc_tok in unsupported_terms and loc_tok in cur_p:
                        cur_p = cur_p.replace(loc_tok, "项目所在地")
                        if loc_tok not in removed_entities:
                            removed_entities.append(loc_tok)

                # 对含外厂工艺/设备幻觉词的子句执行分句级手术剥离（保护同段合法分句与表号引用）
                kept_clauses: list[str] = []
                preserved_table_refs: list[str] = []
                raw_clauses = re.split(r"([。；，])", cur_p)
                paired_clauses: list[str] = []
                for i in range(0, len(raw_clauses), 2):
                    seg = raw_clauses[i]
                    delim = raw_clauses[i + 1] if i + 1 < len(raw_clauses) else ""
                    if seg or delim:
                        paired_clauses.append(seg + delim)

                for cl in paired_clauses:
                    hit_foreign = None
                    for term in unsupported_terms:
                        if term in location_terms:
                            continue
                        matched = (
                            bool(re.search(r"(?<![A-Za-z])RRTO(?![A-Za-z])", cl))
                            if term == "RRTO"
                            else (term in cl)
                        )
                        if matched and not _NEGATED_ENTITY_PREFIX_RE.search(cl.split(term)[0]):
                            hit_foreign = term
                            break
                    if hit_foreign:
                        if hit_foreign not in removed_entities:
                            removed_entities.append(hit_foreign)
                        for m_t in _TABLE_REF_RE.finditer(cl):
                            t_tok = f"表{m_t.group(1)}"
                            if t_tok in self.valid_table_nums and t_tok not in preserved_table_refs:
                                preserved_table_refs.append(t_tok)
                    else:
                        kept_clauses.append(cl)

                rebuilt = "".join(kept_clauses).strip()
                rebuilt = re.sub(r"^[，,；;、]+\s*", "", rebuilt)
                rebuilt = re.sub(r"[，,；;、]+\s*([。！？])", r"\1", rebuilt)
                if rebuilt and rebuilt.endswith(("，", "；", "、")):
                    rebuilt = rebuilt[:-1] + "。"
                if preserved_table_refs:
                    missing_kept = [t for t in preserved_table_refs if t not in rebuilt]
                    if missing_kept:
                        if rebuilt:
                            rebuilt = f"{rebuilt.rstrip('。')}（核查明细详见{'、'.join(missing_kept)}）。"
                        else:
                            rebuilt = f"本节各项工程与防护核查明细详见{'、'.join(missing_kept)}。"
                if rebuilt:
                    new_healed_g11.append(rebuilt)

            if not new_healed_g11:
                card = self.cards_by_sec.get(section_code)
                fallback_fact = (
                    card.engineering_facts[0]
                    if card and card.engineering_facts
                    else "本节相关工程配置与职业病防护措施按项目可行性研究报告及现行国家职业卫生标准执行。"
                )
                mounted = self.tables_by_sec.get(section_code, [])
                if mounted:
                    t_str = "、".join(tb.table_number for tb in mounted)
                    if any(tb.table_number not in fallback_fact for tb in mounted):
                        fallback_fact = f"{fallback_fact.rstrip('。')}（详见{t_str}）。"
                new_healed_g11 = [fallback_fact]

            if removed_entities:
                healed = new_healed_g11
                notes.append(f"自动剥离跨行业幻觉实体失真分句：{'、'.join(removed_entities)}")

        if "G-11_FOREIGN_ENTITY_OR_CONTRADICTION" in rule_ids:
            g11_fixed = False
            for idx, p in enumerate(healed):
                cur = p
                # a) 修正受限空间伪载体：从并列载体串中剔除小型箱柜，若整句仅含伪载体则改为诚实说明
                if _PSEUDO_CONFINED_ASSERT_RE.search(cur) and not _PSEUDO_CONFINED_NEGATION_RE.search(cur):
                    stripped = re.sub(
                        rf"(?:{_PSEUDO_CONFINED_GROUP})[、，和与及]*",
                        "",
                        cur,
                    )
                    stripped = re.sub(r"[、，]+\s*等", "等", stripped)
                    if _PSEUDO_CONFINED_ASSERT_RE.search(stripped) or re.search(
                        r"(?:涉及|包括|含)\s*等(?:典型)?受限空间", stripped
                    ):
                        cur = re.sub(
                            rf"[^。；\n]*?(?:{_PSEUDO_CONFINED_GROUP})[^。；\n]*?受限空间[^。；\n]*",
                            "本项目小型试验箱、烘箱及配电控制柜等均不属于受限空间，现场检维修严格按操作规程执行局部通风与断电隔离",
                            cur,
                        )
                    else:
                        cur = stripped

                # b) 修正附表存在“不符合/偏低”时的笼统“全部符合/均落在限值区间”断言
                cur = _SWEEPING_ALL_COMPLIANT_RE.sub(
                    "除表列待整改或补强项外主体满足标准要求（薄弱项须在下阶段落实补强整改）",
                    cur,
                )

                # c) 修正风向布置跨表正颠倒
                if _OFFICE_UPWIND_MIN_FREQ_RE.search(cur):
                    cur = _OFFICE_UPWIND_MIN_FREQ_RE.sub(
                        lambda m: m.group(0).replace("上风侧", "下风侧"), cur
                    )
                if _PROD_UPWIND_MIN_FREQ_RE.search(cur):
                    cur = _PROD_UPWIND_MIN_FREQ_RE.sub(
                        lambda m: m.group(0).replace("布置在", "未布置在").replace("布置于", "未布置于"),
                        cur,
                    )
                if _EXHAUST_DOWNWIND_MIN_FREQ_RE.search(cur):
                    cur = _EXHAUST_DOWNWIND_MIN_FREQ_RE.sub(
                        lambda m: m.group(0).replace("下风侧", "上风侧").replace("下风向", "上风向"),
                        cur,
                    )

                # d) 单层建筑多层幻觉纠偏 + 通用错拼自愈（RROT/氢酚A）
                for bname in self.single_floor_buildings:
                    pat_fl = re.compile(
                        rf"({re.escape(bname)}[^。；\n]{{0,16}}?)(?:二|两|2|三|3|四|4)\s*[层楼F]"
                    )
                    if pat_fl.search(cur):
                        cur = pat_fl.sub(r"\g<1>一层", cur)

                if cur != p:
                    healed[idx] = cur
                    g11_fixed = True

            # d) 兜底修复仓库风机与主厂房混写（逐句摘出失真分句，保留本段合法表号）
            wh_fans = getattr(self.fact_state, "warehouse_only_fan_tokens", []) if self.fact_state is not None else []
            if wh_fans:
                for idx, p in enumerate(list(healed)):
                    clauses = re.split(r"([。；])", p)
                    kept_cl: list[str] = []
                    dropped_refs: list[str] = []
                    changed_p = False
                    for ci in range(0, len(clauses), 2):
                        seg = clauses[ci]
                        delim = clauses[ci + 1] if ci + 1 < len(clauses) else ""
                        if not seg and not delim:
                            continue
                        bad_fan_seg = False
                        for fan_tok, wh_name in wh_fans:
                            for m_f in re.finditer(re.escape(fan_tok), seg):
                                ctx = seg[max(0, m_f.start() - 60) : min(len(seg), m_f.end() + 60)]
                                if any(k in ctx for k in ("主厂房", "反应区", "反应釜")) and wh_name not in ctx:
                                    bad_fan_seg = True
                                    break
                            if bad_fan_seg:
                                break
                        if bad_fan_seg:
                            changed_p = True
                            for m_t in _TABLE_REF_RE.finditer(seg):
                                tok_t = f"表{m_t.group(1)}"
                                if tok_t not in dropped_refs:
                                    dropped_refs.append(tok_t)
                        else:
                            kept_cl.append(seg + delim)
                    if changed_p:
                        rebuilt_p = "".join(kept_cl).strip()
                        if dropped_refs:
                            missing_d = [t for t in dropped_refs if t not in rebuilt_p]
                            if missing_d:
                                rebuilt_p = (
                                    f"{rebuilt_p.rstrip('。；')}（详见{'、'.join(missing_d)}）。"
                                    if rebuilt_p
                                    else f"通风设施分布与参数校核详见{'、'.join(missing_d)}。"
                                )
                        healed[idx] = rebuilt_p or "各建（构）筑物机械通风按所属建筑独立分区设置与校核。"
                        g11_fixed = True

            # e) 兜底修复 综合结论节（11.1 新建结论 / 12.1 改扩建结论）遗漏前序“不符合/整改”闭环条款
            sec_t = self.section_titles.get(section_code, "")
            if self._all_chk_defects and section_code in ("11.1", "12.1") and ("结论" in sec_t or not sec_t):
                joined_now = "\n".join(healed)
                if "不符合" not in joined_now and "整改" not in joined_now and "偏低" not in joined_now and healed:
                    healed[-1] = (
                        f"{healed[-1].rstrip('。；')}。"
                        f"针对前序检查识别的{'、'.join(self._all_chk_defects[:3])}等不符合或待完善项，建设单位须在下阶段设计专篇及投产前逐项整改闭环。"
                    )
                    g11_fixed = True

            if g11_fixed:
                notes.append("自动修正受限空间伪载体、风机建筑拓扑错配或表正/结论不符合项遗漏")

        if "G-13_PREEVAL_SELF_MEASUREMENT" in rule_ids:
            g13_fixed = False
            for idx, p in enumerate(healed):
                if _PREEVAL_SELF_MEASUREMENT_RE.search(p):
                    healed[idx] = _PREEVAL_SELF_MEASUREMENT_RE.sub(
                        "依据类比企业同类型装置检测及本项目工艺参数核算确定",
                        p,
                    )
                    g13_fixed = True
            if g13_fixed:
                notes.append("自动修正预评价工程误写成“本次现场勘查实测确定”的时态幻觉表述")

        if "G-14_UNGROUNDED_NUMERIC" in rule_ids:
            g14_fixed = False
            for idx, p in enumerate(healed):
                if _UNGROUNDED_MEAS_VAL_RE.search(p):
                    cleaned_p = _UNGROUNDED_MEAS_VAL_RE.sub(
                        lambda m: (
                            m.group(0)
                            if (
                                (m.group(1) in self.allowed_numeric_tokens)
                                and (not m.group(2) or m.group(2) in self.allowed_numeric_tokens)
                            )
                            else "经对照类比检测与半定量评估"
                        ),
                        p,
                    )
                    cleaned_p = re.sub(r"经对照类比检测与半定量评估(?:[、，,和与及]+经对照类比检测与半定量评估)+", "经对照类比检测与半定量评估", cleaned_p)
                    if cleaned_p != p:
                        healed[idx] = cleaned_p
                        g14_fixed = True
            if g14_fixed:
                notes.append("自动剔除未入库/无原始数据集支撑的无依据实测数值")

        # 通用化学与设备笔误确定性兜底自愈（RROT->RRTO，氢酚A->双酚A、氢醌）
        for idx, p in enumerate(healed):
            fixed_typo = re.sub(r"(?<![A-Za-z0-9])RROT(?![A-Za-z0-9])", "RRTO", p)
            if re.search(r"氢酚[Aa]", fixed_typo):
                fixed_typo = re.sub(
                    r"氢酚[Aa]",
                    "双酚A" if "双酚A" not in fixed_typo and "氢醌" in fixed_typo else "双酚A、氢醌",
                    fixed_typo,
                )
            if fixed_typo != p:
                healed[idx] = fixed_typo
                if "自动修正通用设备/化学品拼写笔误" not in notes:
                    notes.append("自动修正通用设备/化学品拼写笔误")

        return healed, notes
