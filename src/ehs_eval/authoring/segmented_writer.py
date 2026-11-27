"""M4 分章节受控因果撰写引擎 (SegmentedReportAuthor — V2.1)。

核心升级（对标真实备案稿长短分化节奏与三级子节工程深度）：
1. 按章节树拓扑顺序逐节独立生成，精准遵从每节 `SectionDefinition.target_chars_range`：
   - 符合性检查表导语/评述节（160~300字）：1~2 段精炼总结检查表合规结论，绝不水字数；
   - 中等工程分析节（300~600字）：2~4 段扎实分析选址风向、总图竖向、类比调查、防噪防暑与 PPE 选型；
   - 核心深度专节（600~1100字）：深入展开化学反应原理与逐工序投料/温压/尾气捕集细节、现有管理盘点、全单元产害因果推导及七段式分条法定结论。
2. 完备的确定性法规程序与专项措施装配（1.3.1/1.3.2 现行法规标准全集、1.6.1~1.6.3 评价方法、5.3 三张限值表引述、11.5 受限空间 GB 30871 六步闭环专节、11.6 施工监理单位职责专节）。
3. 每节生成后立即过 `ReportAuditGate` 门禁，确保表号 100% 闭合、零废止旧标、零 Markdown 残留。
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from pydantic import BaseModel, Field

from ehs_eval.authoring.audit_gate import AuditViolation, ReportAuditGate
from ehs_eval.authoring.humanizer import (
    EntryModeSpec,
    apply_deterministic_humanizer,
    assign_section_entry_mode,
    is_pure_regulatory_basis_section,
    score_structural_ai_tells,
    verify_fact_and_certainty_lock,
)
from ehs_eval.domain import CanonicalProjectGraph
from ehs_eval.domain.engineering import AssetChangeKind, ProjectNature
from ehs_eval.flywheel import ExperienceFlywheelRepository, classify_canonical_topic, infer_industry_family
from ehs_eval.knowledge import StandardsRepository
from ehs_eval.llm import LLMClient
from ehs_eval.plugins.ohs_pre_eval.engineering_calculators import format_confined_action_phrase
from ehs_eval.plugins.ohs_pre_eval.graph_sanitizer import sanitize_project_graph
from ehs_eval.plugins.protocol import (
    EngineeringVerdictCard,
    ReportEvaluationBundle,
    ReportTableData,
    SectionDefinition,
    VerdictConclusion,
)

_AUTHOR_SYSTEM_PROMPT = (
    "你是资深国家注册职业卫生评价师与工业安全工程总工，正在依据 GBZ/T 196—2025 撰写正式报送卫健委评审的工程技术评价报告书。\n"
    "写作铁律（总工级“去AI味”与实体防越界公文规范）：\n"
    "1. 具体工程主语前置与技术动词驱动：必须以本项目真实存在的建（构）筑物、生产车间、工艺装置、设备台套、排风罩或监测点位作为句子主语，优先使用“设置、投加、泵送、捕集、折算、联锁、实测、核算、核验、比对、复核”等硬核技术动词；严禁使用“进行……的处理”“实现……的控制”等弱动词包裹，并避免全书高频重复“校核”“预期符合”。\n"
    "2. 反AI套话与反会计腔红线：严禁出现“值得注意的是”“需要指出的是”“总而言之”“归根结底”“毋庸置疑”“显而易见”“不言而喻”“至关重要”“不可或缺”“赋能”“抓手”“痛点”“多措并举”“齐抓共管”“全方位”“保驾护航”“筑牢……防线”“迈上新台阶”“出发点和落脚点”“构成本节关键环节”；严禁使用“账目守恒”“严格守恒”“核算账目”“双向锁定”“均已锁定”“行业归类锁定”“核定为0套”“核定为0类”“人均兼岗”“未出现制度空转”等生硬程序/会计腔；严禁写“下面将从……展开分析”等讲义式预告句；严禁写“……，从而有效保障了劳动者的身心健康”等空洞尾巴病句；非第12章严禁使用“综上所述”；除纯法规依据节外，严禁千篇一律以“依据GBZ/T 196—2025……”起笔，必须严格执行每节指定的专属起笔切入模式！\n"
    "3. 严禁机械刷屏“评价：”标签：常规工程分析节、危害识别节、专项经费节及补充建议节严禁在段末或条末粘贴“评价：……”或“评价：符合。”，直接用平实有力的工程陈述句收束（全书仅限纯符合性检查表总结节末尾可择要使用至多1次，绝不可每段加“评价：”！）。\n"
    "4. 实体边界、表正一致性与确定度100%锁死：严禁编造本项目工程实体白名单之外的外厂工艺、设备、净化设施、储罐或行政区划地名！引用本节表格时必须精确使用给定表号（如“详见表3.4-1”，“见表”之间不留空格），严禁写“详见相应章节表格”或“本节已挂载”；若本节表格存在“不符合”“偏低”或“不足”条目，正文必须如实点出薄弱项，严禁笼统断言“全部符合”或“均落在限值区间”；对尚未核定的设计参数（如“拟设置”），应轮换自然工程表述（如“后续在防护设施设计专篇中明确”“施工图阶段核定具体参数”“纳入专项设计补充风量计算书”“下阶段初步设计复核确定”等，切忌整句机械复读，更严禁篡改为“已实测达标”）；合规判断请结合语境轮换“符合现行规范”“满足标准要求”“达到控害目标”“预期符合”。\n"
    "5. 纯净大陆公文排版与章节边界：只输出自然分段的正文纯文本（每段以换行符分隔），严禁在首行重复打印章节编号或标题；严禁使用 Markdown 符号（#、**、-、竖线表格）或竖排直角引号（『』/「」），统一使用标准双弯引号（“”）与规范计量单位（mg/m³、m³/h、m²、MPa）；严格控制在目标字数区间内。"
)

_HUMANIZER_CRITIC_SYSTEM_PROMPT = (
    "你是主持三级内审的职业卫生评价机构技术总工，负责对初稿执行第二阶段“去AI味”精炼润色。\n"
    "审改铁律：\n"
    "1. 严格按提示词指定的【本节专属总工起笔切入模式】重写段首，彻底消除“依据GBZ/T 196—2025……”同质化起笔、讲义预告句、二分对立套壳（不仅……而且/更……）、强行三排比、“首先/其次/最后”机械路标，以及“账目守恒/双向锁定/人均兼岗/痛点”等会计腔与互联网黑话。\n"
    "2. 采用具体工程实体作主语与硬核技术动词（设置/泵送/捕集/折算/联锁/校核），段落长短自然错落；严禁在每段结尾机械添加“评价：……”标签（尤其补充建议节严禁出现“评价：符合。”）。\n"
    "3. 【100%保事实、保边界与保确定度死命令】：原文中的每一个数值、计量单位、化学物质名、标准编号（如 GBZ 1—2010）和每一个表号引用（见表X.Y-Z）必须100%原样保留，严禁四舍五入、遗漏、增造任何数字与表号，严禁混入白名单外的外厂设备或地名！原文凡属“拟设置/建议核定/设计专篇明确”的预评价审慎表述，严禁篡改为“已实测达标”！\n"
    "4. 仅输出润色后的纯文本正文自然段（换行分隔），严禁输出任何寒暄前缀、修改说明、章节标题或 Markdown 标记。"
)


# ==============================================================================
# 经验飞轮跨项目实体深度掩码器与本项目实体边界白名单生成器（100% 跨行业通用）
# ==============================================================================

_FLYWHEEL_STD_PROTECT_RE = re.compile(
    r"(?:(?:GBZ/T|GBZ|GB/T|GB|AQ/T|AQ|WS/T|WS|HJ|HG/T|SH/T)\s*\d+(?:\.\d+)?(?:[—\-]\d{4})?"
    r"|〔\d{4}〕\d+号)"
)
_FLYWHEEL_HOST_EQUIP_RE = re.compile(
    r"(?:双面高速挤压涂布烘干机|双面涂布机|熔融涂布装置|涂布烘干机|涂布机烘道|涂布烘道|涂布机组|涂布机|涂布头|熔融涂布"
    r"|复合辊压机|复合辊压|辊压机|辊压|模切机|模切|分切机|分条机|压孔机|卷收机"
    r"|熔融混合挤出机组|双螺杆挤出机|单螺杆挤出机|挤出造粒机|挤出机组|挤出机|切粒机|造粒机|注塑机|吹塑机|密炼机|开炼机"
    r"|破碎机|粉碎机|球磨机|砂磨机|棒磨机|压滤干燥设备|板框压滤机|压滤机|离心机"
    r"|发酵罐|种子罐|灭菌柜|冻干机|聚合釜|合成釜|酯化釜|缩聚釜|中和釜|酸解釜|水解釜|溶解釜|氟化反应釜|蒸馏釜|反应釜|搅拌釜"
    r"|干燥包装机组|喷雾干燥机|闪蒸干燥机|流化床干燥机|干燥塔|精馏塔|合成塔|回转窑|煅烧炉"
    r"|电镀槽|酸洗槽|磷化槽|阳极氧化槽|烘道)"
)
_FLYWHEEL_PURIF_EQUIP_RE = re.compile(
    r"(?:蓄热式热力焚烧炉|蓄热式催化燃烧装置|蓄热焚烧炉|蓄热催化燃烧|催化燃烧机组|催化燃烧装置|催化燃烧"
    r"|沸石转轮|分子筛转轮|RRTO|RROT炉|RTO炉|(?<![A-Za-z])RTO(?![A-Za-z])|TO炉"
    r"|导热油炉房|导热油锅炉|导热油炉|热媒锅炉|热媒炉|蒸汽锅炉|废液焚烧炉"
    r"|二级活性炭吸附装置|活性炭吸附装置|袋式除尘器|布袋除尘器|脉冲除尘器|滤筒除尘器|焊烟净化器"
    r"|喷淋洗涤塔|喷淋塔|水洗塔|碱洗塔|酸雾吸收塔|洗涤塔|吸收塔|降膜吸收器)"
)
_FLYWHEEL_PLANT_ZONE_SUFFIXES = frozenset(
    {
        "生产区", "非生产区", "厂区", "老厂区", "新厂区", "现有厂区", "所在厂区", "厂前区",
        "办公区", "行政办公区", "生活区", "仓储区", "库区", "罐区", "储罐区", "原料区", "成品区",
        "装卸区", "公辅区", "辅助区", "实验区", "质检区", "反应区", "聚合区", "涂布区",
        "机加工区", "装配区", "焊接区", "包装区", "分装区", "洁净区", "隔离区", "缓冲区",
        "防爆区", "危险区", "作业区", "工作区", "操作区", "巡检区", "控制区", "监控区",
        "禁区", "盲区", "扇区", "直射区", "呼吸区", "辖区", "园区", "地区", "区域", "围堰区",
        "甲类区", "乙类区", "丙类区", "丁类区", "戊类区", "一区", "二区", "三区", "四区",
    }
)
_FLYWHEEL_PROVINCE_RE = re.compile(
    r"(?:(?:河北|山西|辽宁|吉林|黑龙江|江苏|浙江|安徽|福建|江西|山东|河南|湖北|湖南|广东|海南|四川|贵州|云南|陕西|甘肃|青海|台湾)省"
    r"|(?:内蒙古|广西|西藏|宁夏|新疆)(?:壮族|回族|维吾尔)?自治区"
    r"|(?:北京|天津|上海|重庆)市)"
)
_FLYWHEEL_PARK_OR_ROAD_RE = re.compile(
    r"(?<![本该各在入进出与及和或的])[^\s，。；、：（）()《》“”省市区县镇\[\]]{2,8}?"
    r"(?:经济技术开发区|高新技术产业开发区|高新区|化学工业区|化工园区|新材料产业园|工业园区|产业园区|工业园|产业园|保税区|开发区)"
    r"|(?<![本该各在入进出与及和或的])[^\s，。；、：（）()《》“”省市区县镇\[\]]{2,8}?(?:大道|公路|大街|路|街)\d*号?"
)
_FLYWHEEL_CITY_COUNTY_TOWN_RE = re.compile(
    r"(?<![本该各城上超门乡集重在位于设至由向从与及和或的])[^\s，。；、：（）()《》“”省市区县镇\[\]]{2,5}?(?:自治州|自治县|街道|市|县|镇)(?!政|场|民|售|区管网)"
)
_FLYWHEEL_DISTRICT_CANDIDATE_RE = re.compile(r"[\u4e00-\u9fff]{2,5}区")
_PSEUDO_CONFINED_SPACE_RE = re.compile(
    r"(?:恒温恒湿试验箱|恒温恒湿箱|高低温试验箱|盐雾试验箱|老化试验箱|试验箱"
    r"|手套箱|真空烘箱|鼓风干燥箱|恒温干燥箱|电热干燥箱|干燥箱|烘箱|烤箱|培养箱"
    r"|马弗炉|电阻炉|管式炉"
    r"|配电控制箱|配电控制柜|配电箱|配电柜|控制箱|控制柜|开关柜|接线箱|仪表箱|端子箱"
    r"|工具箱|急救箱|消防箱|留样箱|周转箱|包装箱|纸箱|水箱|冷却水槽|挤出水槽|冲洗水槽)"
)
_VALID_CONFINED_CARRIER_RE = re.compile(
    r"(?:反应釜|聚合釜|合成釜|中和釜|溶解釜|精馏釜|蒸馏釜|搅拌釜|高压釜|水热釜|搪瓷釜"
    r"|储罐|贮罐|计量罐|缓冲罐|中间罐|受槽|接收罐|浓酸罐|混酸罐|母液罐|匀浆罐|发酵罐|种子罐|溶解罐|调配罐|稀释罐"
    r"|稀释槽|调整槽|酸洗槽|碱洗槽|母液槽|地下槽|地槽|循环槽|吸收塔|水洗塔|碱洗塔|喷淋塔|精馏塔|合成塔|干燥塔"
    r"|调节池|生化池|厌氧池|好氧池|事故池|应急池|污水池|集水池|沉淀池|中和池|循环水池|消防水池"
    r"|地坑|地沟|管沟|电缆沟|地下室|地窖|检查井|阀门井|污水井"
    r"|料仓|粉料仓|筒仓|灰斗|袋式除尘器|布袋除尘器|脉冲除尘器|回转窑|炉膛|热媒锅炉|蒸汽锅炉|焚烧炉|RTO|RRTO)"
)


def _mask_foreign_entities_in_flywheel_example(text: str) -> str:
    """将经验飞轮范例中的外厂行政区划地名、具体重型主机/环保装置名及具体数字全部掩码化。

    仅保留句子语法骨架、技术动词衔接与现行国标编号，从源头切断跨项目工艺/地名幻觉传染！
    """
    if not text or not text.strip():
        return ""

    s = text.strip()
    # 1) 替换既有脱敏槽位，避免残留 {{...}} 触发 G-01 或误导模型
    s = s.replace("{{LOCATION}}", "[项目所在地]")
    s = s.replace("{{COMPANY}}", "[建设单位]")
    s = s.replace("{{ANALOG_COMPANY}}", "[类比企业]")
    s = s.replace("{{INSTITUTION}}", "[技术机构]")
    s = re.sub(r"\{\{[A-Za-z0-9_]+\}\}", "[脱敏项]", s)

    # 2) 临时保护国家/行业标准号与法规文号（使用纯字母占位符，严防数字掩码器误伤）
    protected_stds: list[str] = []

    def _idx_to_alpha(n: int) -> str:
        out = ""
        x = n
        while True:
            out = chr(ord("A") + (x % 26)) + out
            x = x // 26 - 1
            if x < 0:
                break
        return out

    def _stash_std(m: re.Match[str]) -> str:
        idx = len(protected_stds)
        protected_stds.append(m.group(0))
        return f"__STDTOK_{_idx_to_alpha(idx)}__"

    s = _FLYWHEEL_STD_PROTECT_RE.sub(_stash_std, s)

    # 3) 掩码具体重型工艺主机与环保净化装置
    s = _FLYWHEEL_PURIF_EQUIP_RE.sub("[净化装置]", s)
    s = _FLYWHEEL_HOST_EQUIP_RE.sub("[主体设备]", s)
    s = re.sub(r"(?:新建生产车间|预留地块新建|新建甲类车间|新建丙类仓库)", "[项目厂房]", s)

    # 4) 掩码省/市/县/镇 -> 开发区/道路 -> 行政区名称 -> [项目所在地]
    s = _FLYWHEEL_PROVINCE_RE.sub("[项目所在地]", s)
    s = _FLYWHEEL_CITY_COUNTY_TOWN_RE.sub("[项目所在地]", s)
    s = _FLYWHEEL_PARK_OR_ROAD_RE.sub("[项目所在地]", s)

    def _mask_district(m: re.Match[str]) -> str:
        tok = m.group(0)
        if tok in _FLYWHEEL_PLANT_ZONE_SUFFIXES:
            return tok
        if any(tok.endswith(z) for z in _FLYWHEEL_PLANT_ZONE_SUFFIXES):
            return tok
        # 提取尾部的 2~3 字行政区名（如“位于相城区” -> “位于[项目所在地]”）
        m_tail = re.match(r"^(.*?[在位于设至由向从与及和或的])([\u4e00-\u9fff]{2,3}区)$", tok)
        if m_tail:
            if m_tail.group(2) in _FLYWHEEL_PLANT_ZONE_SUFFIXES:
                return tok
            return f"{m_tail.group(1)}[项目所在地]"
        if len(tok) <= 4 and not re.search(r"[厂库罐产公活办洁防危作工操控地园辖扇盲射]", tok[:-1]):
            return "[项目所在地]"
        return tok

    s = _FLYWHEEL_DISTRICT_CANDIDATE_RE.sub(_mask_district, s)
    s = re.sub(r"(?:\[项目所在地\][\s、，]*)+", "[项目所在地]", s)

    # 5) 掩码外厂表号、行业代码及全部具体工程数字
    s = re.sub(r"表\s*\d+(?:\.\d+)*-\d+", "表[X.Y-Z]", s)
    s = re.sub(r"(?<![A-Za-z])[A-Z]\d{4}(?![A-Za-z0-9])", "[行业代码]", s)
    s = re.sub(r"\d+(?:\.\d+)?", "[N]", s)
    s = re.sub(r"(?:\[主体设备\][、/]?){2,}", "[主体设备]", s)
    s = re.sub(r"(?:\[净化装置\][、/]?){2,}", "[净化装置]", s)

    # 6) 还原受保护的现行国标编号
    for idx, std_val in enumerate(protected_stds):
        s = s.replace(f"__STDTOK_{_idx_to_alpha(idx)}__", std_val)

    return s


def extract_valid_confined_space_carriers(graph: CanonicalProjectGraph) -> list[str]:
    """委托确定性工程算子 `detect_confined_space_carriers` 提取受限空间载体（单一事实源，含直径/容积阈值过滤）。"""
    from ehs_eval.plugins.ohs_pre_eval.engineering_calculators import detect_confined_space_carriers

    return detect_confined_space_carriers(graph)


class DraftedSection(BaseModel):
    section_code: str
    title: str
    level: int
    authoring_mode: str
    paragraphs: list[str] = Field(default_factory=list)
    mounted_tables: list[ReportTableData] = Field(default_factory=list)
    render_flowchart: str | None = None
    model_used: str = "deterministic"
    retry_count: int = 0
    auto_healed_notes: list[str] = Field(default_factory=list)


class DraftedReportDocument(BaseModel):
    project_id: str
    project_title: str
    company_name: str
    report_kind: str
    guide_standard: str
    sections: list[DraftedSection]
    audit_passed: bool = True
    remaining_violations: list[str] = Field(default_factory=list)
    quality_findings: list[str] = Field(default_factory=list)


_DESIGN_FOLLOWUP_DIV_RE = re.compile(r"待下阶段[^。；\n]{0,20}专篇[^。；\n]{0,12}细化明确")
_BOOK_TITLE_SPAN_RE = re.compile(r"《[^》\n]+》")


def diversify_whole_book_repetitions(drafted_sections: list[DraftedSection]) -> None:
    """全书级机械复读与同质段首确定性去重器（100% 保表号、保数值、保国标、保确定度、防双尾巴语病）。

    对“校核”、“预期符合”、“待下阶段……专篇……细化明确”及跨 3 节以上的重复 14 字起笔，
    超配额部分按确定性同义工程表达轮换与导语前插切分，彻底压低全书 WB-04 复读告警。
    """
    jh_alts = ("核验", "核算", "复核", "比对", "核实")
    yq_alts = ("满足现行标准要求", "符合现行规范要求", "可满足防护要求", "达到规范控制水平")
    df_alts = (
        "后续在防护设施设计专篇中补充完善",
        "下阶段施工图及专项设计时核定具体参数",
        "纳入防护设施专项设计深化落实",
        "在初步设计阶段完成风量与参数确认",
    )

    jh_count = 0
    yq_count = 0
    df_count = 0
    opener_seen: dict[str, int] = {}

    def _replace_outside_book_titles(
        text: str,
        rx: re.Pattern[str],
        counter_box: list[int],
        keep_limit: int,
        alts: tuple[str, ...],
    ) -> str:
        title_spans = [(m.start(), m.end()) for m in _BOOK_TITLE_SPAN_RE.finditer(text)]

        def _repl(m: re.Match[str]) -> str:
            st, ed = m.start(), m.end()
            if any(st >= ts and ed <= te for ts, te in title_spans):
                return m.group(0)
            counter_box[0] += 1
            if counter_box[0] <= keep_limit:
                return m.group(0)
            return alts[(counter_box[0] - keep_limit - 1) % len(alts)]

        return rx.sub(_repl, text)

    jh_box = [jh_count]
    yq_box = [yq_count]
    df_box = [df_count]
    jh_rx = re.compile(r"校核")
    yq_phrase_rx = re.compile(
        r"预期符合(?:国家)?(?:现行)?(?:有关|相关)?(?:职业卫生)?(?:法规|规范|标准)?(?:限值|防护|控害)?要求"
    )
    yq_standalone_rx = re.compile(r"预期符合(?=[，。；、）)]|$)")
    yq_obj_rx = re.compile(r"预期符合")
    yq_verb_alts = ("符合", "可满足", "满足", "可符合")

    for dsec in drafted_sections:
        if not dsec.paragraphs:
            continue
        is_concl = dsec.section_code in ("11.1", "12.1") and "结论" in dsec.title

        # 1) 同质段首前缀破重（仅针对已连续跨 3 个及以上小节的相同 14 字起笔）
        first_p = dsec.paragraphs[0].strip()
        if first_p:
            lead14 = re.sub(r"\s+", "", first_p)[:14]
            if len(lead14) >= 10:
                cnt = opener_seen.get(lead14, 0) + 1
                opener_seen[lead14] = cnt
                if cnt >= 3 and not first_p.startswith(f"围绕{dsec.title}"):
                    clean_first = re.sub(r"^[围绕针对结合]+[^，。；\n]{2,18}[，,]\s*", "", first_p)
                    dsec.paragraphs[0] = f"围绕{dsec.title}，{clean_first or first_p}"

        # 2) 全书级高频套话与动宾词汇配额轮换（100% 跳过《书名/表名》内部及结论节预期符合）
        new_paras: list[str] = []
        for p in dsec.paragraphs:
            cur = _replace_outside_book_titles(p, jh_rx, jh_box, 8, jh_alts)
            if not is_concl:
                cur = _replace_outside_book_titles(cur, yq_phrase_rx, yq_box, 6, yq_alts)
                cur = _replace_outside_book_titles(cur, yq_standalone_rx, yq_box, 6, yq_alts)
                cur = _replace_outside_book_titles(cur, yq_obj_rx, yq_box, 6, yq_verb_alts)
            cur = _replace_outside_book_titles(cur, _DESIGN_FOLLOWUP_DIV_RE, df_box, 3, df_alts)
            new_paras.append(cur)
        dsec.paragraphs = new_paras


@dataclass
class SegmentedReportAuthor:
    kb: StandardsRepository
    flywheel: ExperienceFlywheelRepository | None = None
    llm_client: LLMClient | None = None
    max_gate_retries: int = 2
    enable_humanizer_critic: bool = True
    humanizer_critic_threshold: int = 2
    auditor_client: LLMClient | None = None
    enable_fact_critic: bool = False
    rolling_digest_items: list[str] = field(default_factory=list)

    def draft_report(
        self,
        graph: CanonicalProjectGraph,
        bundle: ReportEvaluationBundle,
        *,
        use_llm: bool = True,
        only_sections: set[str] | None = None,
        bypass_cache: bool = False,
    ) -> DraftedReportDocument:
        """按章节顺序分段生成整本报告（或仅生成指定章节集合用于多模型评测）。"""
        from ehs_eval.authoring.fact_critic import FactAuditCritic, should_fact_audit_section
        from ehs_eval.authoring.quality_gates import (
            ClaimGroundingGate,
            WholeBookConsistencyGate,
            build_book_fact_state,
        )

        graph, _san_notes = sanitize_project_graph(graph, self.kb)
        fact_state = build_book_fact_state(graph, bundle)
        gate = ReportAuditGate(bundle, self.kb, fact_state=fact_state)
        cards_by_sec = {c.section_code: c for c in bundle.verdict_cards}
        tables_by_sec: dict[str, list[ReportTableData]] = {}
        for tb in bundle.tables:
            tables_by_sec.setdefault(tb.section_code, []).append(tb)

        ind_family = infer_industry_family(
            graph.enterprise.industry_name.format_display(""),
            graph.project_title.format_display(""),
        )
        self.rolling_digest_items = []
        drafted_sections: list[DraftedSection] = []
        unresolved_errors: list[str] = []

        for sec in bundle.sections:
            if only_sections is not None and sec.section_code not in only_sections:
                continue

            mounted = tables_by_sec.get(sec.section_code, [])
            if sec.authoring_mode == "container_only":
                drafted_sections.append(
                    DraftedSection(
                        section_code=sec.section_code,
                        title=sec.title,
                        level=sec.level,
                        authoring_mode=sec.authoring_mode,
                        paragraphs=[],
                        mounted_tables=mounted,
                        render_flowchart=sec.render_flowchart,
                        model_used="container",
                    )
                )
                continue

            if sec.authoring_mode == "deterministic_prose":
                card = cards_by_sec.get(sec.section_code)
                paras, used_mode = self._render_deterministic_or_slot_section(
                    sec, graph, bundle, mounted, card
                )
                errs = gate.audit_section_prose(sec.section_code, "\n".join(paras))
                if errs:
                    paras, _ = gate.auto_heal_prose(sec.section_code, paras, errs)
                    errs = gate.audit_section_prose(sec.section_code, "\n".join(paras))
                for e in errs:
                    unresolved_errors.append(f"[{e.section_code}] {e.rule_id}: {e.message}")
                drafted_sections.append(
                    DraftedSection(
                        section_code=sec.section_code,
                        title=sec.title,
                        level=sec.level,
                        authoring_mode=sec.authoring_mode,
                        paragraphs=paras,
                        mounted_tables=mounted,
                        render_flowchart=sec.render_flowchart,
                        model_used=used_mode,
                    )
                )
                continue

            card = cards_by_sec.get(sec.section_code)
            if not use_llm or self.llm_client is None:
                paras = self._render_card_fallback_prose(sec, card, mounted)
                errs = gate.audit_section_prose(sec.section_code, "\n".join(paras))
                if errs:
                    paras, _ = gate.auto_heal_prose(sec.section_code, paras, errs)
                    errs = gate.audit_section_prose(sec.section_code, "\n".join(paras))
                for e in errs:
                    unresolved_errors.append(f"[{e.section_code}] {e.rule_id}: {e.message}")
                drafted_sections.append(
                    DraftedSection(
                        section_code=sec.section_code,
                        title=sec.title,
                        level=sec.level,
                        authoring_mode=sec.authoring_mode,
                        paragraphs=paras,
                        mounted_tables=mounted,
                        render_flowchart=sec.render_flowchart,
                        model_used="deterministic_card_fallback",
                    )
                )
                continue

            paras, model_name, retries, errs, healed_notes = self._draft_section_with_llm(
                sec, graph, card, mounted, ind_family, gate, bypass_cache=bypass_cache, fact_state=fact_state
            )
            if (
                self.enable_fact_critic
                and self.auditor_client is not None
                and should_fact_audit_section(sec.section_code)
                and paras
            ):
                critic_paras, critic_issues, accepted = FactAuditCritic(self.auditor_client).audit_and_revise_section(
                    sec, paras, fact_state, card, mounted
                )
                if accepted:
                    critic_vios = gate.audit_section_prose(sec.section_code, "\n".join(critic_paras))
                    if len(critic_vios) <= len(errs):
                        paras = critic_paras
                        errs = critic_vios
                        healed_notes.append(
                            f"独立审查模型(FactAuditCritic)核查发现并外科修正 {len(critic_issues)} 处事实/拓扑项"
                        )
                    else:
                        healed_notes.append("FactAuditCritic 修订引入新门禁告警，已安全回退一阶段正文")

            for e in errs:
                unresolved_errors.append(f"[{e.section_code}] {e.rule_id}: {e.message}")

            if paras:
                self.rolling_digest_items.append(f"{sec.section_code} {sec.title}: {paras[-1][:70]}")
                self.rolling_digest_items = self.rolling_digest_items[-6:]

            drafted_sections.append(
                DraftedSection(
                    section_code=sec.section_code,
                    title=sec.title,
                    level=sec.level,
                    authoring_mode=sec.authoring_mode,
                    paragraphs=paras,
                    mounted_tables=mounted,
                    render_flowchart=sec.render_flowchart,
                    model_used=model_name,
                    retry_count=retries,
                    auto_healed_notes=healed_notes,
                )
            )

        self._enforce_whole_book_verdict_cap(drafted_sections, max_eval_tags=5)
        if only_sections is None:
            diversify_whole_book_repetitions(drafted_sections)

        doc = DraftedReportDocument(
            project_id=graph.project_id,
            project_title=graph.project_title.format_display("本建设项目"),
            company_name=graph.enterprise.company_name.format_display("建设单位"),
            report_kind=bundle.report_kind.value,
            guide_standard=bundle.guide_standard,
            sections=drafted_sections,
            audit_passed=len(unresolved_errors) == 0,
            remaining_violations=unresolved_errors,
        )
        if only_sections is None:
            q_findings: list[str] = []
            for f in (
                *WholeBookConsistencyGate(doc, bundle, graph).audit(),
                *ClaimGroundingGate(doc, graph).audit(),
            ):
                q_findings.append(f"[{f.gate_layer}/{f.severity.upper()}] {f.rule_id} @ {f.location}: {f.message}")
            if q_findings:
                doc = doc.model_copy(update={"quality_findings": q_findings})
        return doc

    def _draft_section_with_llm(
        self,
        sec: SectionDefinition,
        graph: CanonicalProjectGraph,
        card: EngineeringVerdictCard | None,
        mounted_tables: list[ReportTableData],
        ind_family: str,
        gate: ReportAuditGate,
        *,
        bypass_cache: bool = False,
        fact_state: object | None = None,
    ) -> tuple[list[str], str, int, list[AuditViolation], list[str]]:
        assert self.llm_client is not None
        entry_spec = assign_section_entry_mode(sec.section_code, sec.title)
        base_prompt = self._build_section_prompt(
            sec, graph, card, mounted_tables, ind_family, entry_spec=entry_spec, fact_state=fact_state
        )
        feedback_suffix = ""
        last_paras: list[str] = []
        last_model = "unknown"
        violations: list[AuditViolation] = []

        for attempt in range(self.max_gate_retries + 1):
            full_prompt = base_prompt + feedback_suffix
            resp = self.llm_client.complete_text(
                full_prompt,
                system_prompt=_AUTHOR_SYSTEM_PROMPT,
                bypass_cache=(bypass_cache or attempt > 0),
                write_cache=False,
            )
            last_model = resp.model
            raw_sanitized = self._sanitize_llm_output(resp.content, sec=sec)
            struct_score, struct_reasons = score_structural_ai_tells(
                sec.section_code, raw_sanitized, entry_spec=entry_spec
            )
            purified_text = apply_deterministic_humanizer(sec.section_code, raw_sanitized)
            last_paras = [p.strip() for p in purified_text.splitlines() if p.strip()]
            violations = gate.audit_section_prose(sec.section_code, "\n".join(last_paras))
            if not violations:
                if not resp.from_cache and hasattr(self.llm_client, "cache_text_response"):
                    self.llm_client.cache_text_response(
                        full_prompt,
                        resp,
                        system_prompt=_AUTHOR_SYSTEM_PROMPT,
                    )
                critic_notes: list[str] = []
                if (
                    self.enable_humanizer_critic
                    and last_paras
                    and struct_score >= self.humanizer_critic_threshold
                ):
                    last_paras, last_model, critic_notes = self._run_humanizer_critic_pass(
                        sec=sec,
                        base_paras=last_paras,
                        base_model=last_model,
                        card=card,
                        mounted_tables=mounted_tables,
                        entry_spec=entry_spec,
                        structural_reasons=struct_reasons,
                        gate=gate,
                        bypass_cache=bypass_cache,
                    )
                return last_paras, last_model, attempt, [], critic_notes

            fb_lines = "\n".join(f"- [{v.rule_id}] {v.message}" for v in violations)
            feedback_suffix = (
                f"\n\n【上一版输出未通过合规审计门禁，请严格修正以下问题后重新输出本节纯文本】：\n{fb_lines}"
            )

        healed_notes: list[str] = []
        if violations and last_paras:
            healed_paras, healed_notes = gate.auto_heal_prose(
                sec.section_code, last_paras, violations
            )
            if healed_notes:
                last_paras = healed_paras
                violations = gate.audit_section_prose(sec.section_code, "\n".join(last_paras))

        return last_paras, last_model, self.max_gate_retries, violations, healed_notes

    def _run_humanizer_critic_pass(
        self,
        *,
        sec: SectionDefinition,
        base_paras: list[str],
        base_model: str,
        card: EngineeringVerdictCard | None,
        mounted_tables: list[ReportTableData],
        entry_spec: EntryModeSpec,
        structural_reasons: list[str],
        gate: ReportAuditGate,
        bypass_cache: bool = False,
    ) -> tuple[list[str], str, list[str]]:
        """第二阶段总工润色（Two-Pass Critic）：消除结构性 AI 痕迹并执行 G-01~G-10 + 保事实零风险回退校验。"""
        if self.llm_client is None or not base_paras:
            return base_paras, base_model, []

        orig_joined = "\n".join(base_paras)
        lo, hi = sec.target_chars_range
        locked_desc = (
            "；".join(f"{k}={v}" for k, v in card.locked_numbers.items())
            if card and card.locked_numbers
            else "保留原文全部定量数值与单位"
        )
        table_desc = (
            "、".join(t.table_number for t in mounted_tables)
            if mounted_tables
            else "无（严禁编造任何见表X.Y-Z）"
        )
        reasons_txt = "；".join(structural_reasons) if structural_reasons else "存在模板化对称句式"
        critic_prompt = (
            f"【待审改章节】：{sec.section_code} {sec.title}（目标篇幅 {lo}~{hi} 字）\n"
            f"【本节专属总工起笔切入模式】：{entry_spec.mode_name}\n"
            f"  - 起笔要求：{entry_spec.writing_directive}\n"
            f"  - 严禁反例：{entry_spec.anti_example}\n"
            f"【初稿检出的结构性 AI 痕迹】：{reasons_txt}\n"
            f"【必须 100% 原样锁死的表号引用】：{table_desc}\n"
            f"【必须 100% 原样锁死的核心指标与数值】：{locked_desc}\n\n"
            f"【待润色初稿正文】：\n{orig_joined}\n\n"
            "请在不改变任何数值、计量单位、化学物质名、标准编号、表号引用及“拟设置/设计专篇核定”确定度语气的前提下，"
            "将上述初稿精炼改写为资深职业卫生评价总工手笔的自然分段公文纯文本："
        )

        try:
            resp = self.llm_client.complete_text(
                critic_prompt,
                system_prompt=_HUMANIZER_CRITIC_SYSTEM_PROMPT,
                bypass_cache=bypass_cache,
                write_cache=False,
            )
        except Exception:
            return base_paras, base_model, ["二阶段总工润色请求异常，已安全保留一阶段合规正文"]

        sanitized = self._sanitize_llm_output(resp.content, sec=sec)
        purified = apply_deterministic_humanizer(sec.section_code, sanitized)
        cand_paras = [p.strip() for p in purified.splitlines() if p.strip()]
        if not cand_paras:
            return base_paras, base_model, ["二阶段总工润色返回为空，已安全保留一阶段合规正文"]

        cand_joined = "\n".join(cand_paras)
        if len(cand_joined) < max(50, int(len(orig_joined) * 0.42)):
            return base_paras, base_model, ["二阶段总工润色篇幅异常缩水，已安全保留一阶段合规正文"]

        # 硬核护栏 1：G-01 ~ G-10 全门禁 0 违规校验（含受控锁定数值严格核对）
        cand_vios = gate.audit_section_prose(
            sec.section_code,
            cand_joined,
            enforce_strict_anchors=bool(card and card.locked_numbers),
        )
        if cand_vios:
            first_v = cand_vios[0]
            return (
                base_paras,
                base_model,
                [f"二阶段总工润色触发门禁回退保护（{first_v.rule_id}），已保留一阶段合规正文"],
            )

        # 硬核护栏 2：全量数值、表号、标准号与认知确定度 100% 无损对比
        fact_drifts = verify_fact_and_certainty_lock(orig_joined, cand_joined)
        if fact_drifts:
            return (
                base_paras,
                base_model,
                [f"二阶段总工润色触发保事实回退保护（{fact_drifts[0]}），已保留一阶段合规正文"],
            )

        if not resp.from_cache and hasattr(self.llm_client, "cache_text_response"):
            self.llm_client.cache_text_response(
                critic_prompt,
                resp,
                system_prompt=_HUMANIZER_CRITIC_SYSTEM_PROMPT,
            )
        return cand_paras, resp.model, []

    def _build_section_prompt(
        self,
        sec: SectionDefinition,
        graph: CanonicalProjectGraph,
        card: EngineeringVerdictCard | None,
        mounted_tables: list[ReportTableData],
        ind_family: str,
        *,
        entry_spec: EntryModeSpec | None = None,
        fact_state: object | None = None,
    ) -> str:
        lo, hi = sec.target_chars_range
        is_final_conclusion = (
            sec.section_code in ("11.1", "12.1") and "结论" in sec.title
        )
        if hi <= 320:
            cadence_hint = (
                f"本节为标准检查表/分项评述节，请写 1~2 个精炼紧凑的公文自然段，总字数严格控制在 {lo}~{hi} 字（上限不超过 {hi} 字），"
                "直接点明核查依据、关键符合情况与明确评价结论。"
            )
        elif hi >= 650:
            cadence_hint = (
                f"本节为全书核心深度论述节，请写 4~7 个层次分明的专业自然段"
                + ("（按（1）~（6）分条独立成段）" if is_final_conclusion else "")
                + f"，总字数严格控制在 {lo}~{hi} 字（上限不超过 {hi} 字），充分展开工艺流程细节、产害发生机制与定量证据。"
            )
        else:
            cadence_hint = (
                f"本节请写 2~4 个条理清晰的工程公文自然段，总字数严格控制在 {lo}~{hi} 字（上限不超过 {hi} 字），严禁超幅注水。"
            )

        if entry_spec is None:
            entry_spec = assign_section_entry_mode(sec.section_code, sec.title)

        lines: list[str] = [
            f"【当前撰写章节】：{sec.section_code} {sec.title}",
            f"【导则依据】：{sec.standard_basis_clause or 'GBZ/T 196—2025'}",
            (
                f"【本节专属总工起笔切入模式（严禁跨节同质化起笔）】：{entry_spec.mode_name}\n"
                f"  -> 起笔要求：{entry_spec.writing_directive}\n"
                f"  -> 反例禁令：{entry_spec.anti_example}"
            ),
            (
                f"【篇幅与段落节奏要求】：{cadence_hint}"
                "常规分析自然段中位字数宜控制在 100~160 字，以具体工程实体主语配“设置/投加/泵送/捕集/折算/联锁/核算/核验”等技术动词；严禁每段结尾机械添加“评价：……”标签，亦勿跨节沿用相同车间设备罗列段首及高频套话！"
            ),
            f"【项目全局锚点】：建设单位={graph.enterprise.company_name.format_display('建设单位')} | 项目={graph.project_title.format_display('本建设项目')} | 性质={graph.project_nature.value}",
            self._build_project_entity_boundary_block(graph, sec=sec, fact_state=fact_state),
        ]
        if self.rolling_digest_items:
            lines.append("【前序章节已确立脉络（请保持衔接，切勿重复叙述）】：\n  " + "\n  ".join(self.rolling_digest_items[-4:]))

        if mounted_tables:
            t_desc = "；".join(f"{t.table_number}《{t.title}》（共{len(t.rows)}行）" for t in mounted_tables)
            has_table_defect = any(
                re.search(r"(?<![无没不])(?:不符合|偏低|待补强|数量不足)", str(cell))
                for tb in mounted_tables
                for row in tb.rows
                for cell in row[-2:]
                if len(str(cell)) <= 64
            )
            defect_warn = (
                "\n  -> 【表正一致性强警告】：本节附表中包含“不符合/偏低/待补强”条目，正文必须客观指出该薄弱项并提出补强/整改衔接，严禁笼统断言“全部符合”或“均落在限值区间”！"
                if has_table_defect
                else ""
            )
            lines.append(
                f"【本节紧随正文附列的确定性表格】：{t_desc}。\n"
                "  -> 必须在正文中自然引出上述每一个精确表号（如“详见表X.Y-1”，注意“见表”中间不留空格），绝不写“本节已挂载”，绝不逐行抄录表内明细，绝不引用任何未列出的其他表号。"
                + defect_warn
            )
        else:
            lines.append("【本节无附列表格】：严禁在正文中编造任何“见表X.Y-Z”字样。")

        if card:
            lines.append(f"【本节锁定工程结论方向】：{card.conclusion.value}")
            if card.locked_numbers:
                kv = "；".join(f"{k}={v}" for k, v in card.locked_numbers.items())
                lines.append(f"【本节锁定核心指标（引用时须与之一致）】：{kv}")
            if card.engineering_facts:
                lines.append("【本节已核实工程与检测事实】：\n  - " + "\n  - ".join(f for f in card.engineering_facts if f))
            if card.standard_citations:
                lines.append("【本节适用现行标准】： " + "、".join(card.standard_citations))
            if card.required_recommendations:
                lines.append("【需点明的后续深化事项】： " + "；".join(card.required_recommendations))

        if self.flywheel:
            topic = classify_canonical_topic(sec.title)
            if topic:
                exs = self.flywheel.recall_style_exemplars("ohs_pre_eval", topic, ind_family, limit=2)
                if exs:
                    masked_samples = [
                        self._mask_foreign_entities_in_flywheel_example(e.desensitized_text)
                        for e in exs
                        if e.desensitized_text
                    ]
                    masked_samples = [ms for ms in masked_samples if ms]
                    if masked_samples:
                        sample_txt = "\n  ---\n  ".join(masked_samples)
                        lines.append(
                            "**【飞轮句式仅作行文语感参考，其中[主体设备]等严禁代入！一切事实100%以本项目工程判定卡与下方实体白名单为准！】**\n  "
                            + sample_txt
                        )

        boundary_rule = (
            f"【跨章边界与去AI味禁令】：仅针对“{sec.title}”展开工程论述，正文首行不要重复打印章节标题；"
            "不要在此罗列第1.3节的通用法律法规清单，不要跨章重复背诵其他专章条文；"
            "严禁出现“值得注意的是”“至关重要”“全方位”“赋能”“抓手”“痛点”“多措并举”“账目守恒”“双向锁定”“人均兼岗”“未出现制度空转”“下面将从……展开分析”“……从而有效保障了劳动者的身心健康”等套话；"
            "严禁在补充建议或常规段落末尾机械刷屏“评价：符合。”。"
        )
        if not is_final_conclusion and not sec.section_code.startswith("12"):
            boundary_rule += "本节并非末章综合结论节，严禁使用“综上所述”，亦严禁在节末另起“综合结论：（1）…（6）…”复读上文。"
        lines.append(boundary_rule)
        return "\n\n".join(lines)

    def _render_deterministic_section(
        self,
        sec: SectionDefinition,
        graph: CanonicalProjectGraph,
        bundle: ReportEvaluationBundle,
        mounted_tables: list[ReportTableData],
    ) -> list[str]:
        comp = graph.enterprise.company_name.format_display("建设单位")
        proj = graph.project_title.format_display("本建设项目")
        code = sec.section_code

        if code == "1.2":
            return [
                f"（1）贯彻落实《中华人民共和国职业病防治法》及《建设项目职业病防护设施“三同时”监督管理办法》等国家职业卫生法律、法规、规章和标准，从源头控制和消除“{comp}{proj}”可能产生的职业病危害，防治职业病，保护劳动者健康及相关权益。",
                "（2）识别、分析建设项目在建成投产运行及检维修过程中可能产生的职业病危害因素种类、产生环节、时空分布及预期接触水平，评价拟采取职业病防护设施、应急救援措施、个体防护装备及职业卫生管理措施的符合性与合理性，确定职业病危害风险类别与关键控制点。",
                f"（3）针对可行性研究阶段存在的职业病防护薄弱环节提出切实可行的补充设计建议，为“{comp}”下阶段编制《职业病防护设施设计专篇》以及卫生健康行政主管部门实施职业卫生监督管理提供科学依据。",
            ]

        if code in ("1.3.1", "1.3.2"):
            # 基于项目实际识别结果与定员构成动态判定适用法规与标准（彻底告别全 True 硬编码）
            tbl_blob = " ".join(
                " ".join(cell for row in tb.rows for cell in row)
                for tb in bundle.tables
                if tb.table_id in ("T_HAZARD_DISTRIBUTION", "T_HEALTH_CHEM", "T_HEALTH_PHYS", "T_OEL_CHEM")
            )
            has_ht = ("（高毒）" in tbl_blob or "［高毒］" in tbl_blob) or any(
                "列入《高毒物品目录" in f and "不涉及" not in f
                for c in bundle.verdict_cards
                for f in c.engineering_facts
            )
            has_dust = any(k in tbl_blob for k in ("粉尘", "矽尘", "烟尘", "煤尘", "水泥尘", "炭黑"))
            has_high_temp = "高温" in tbl_blob
            has_noise = "噪声" in tbl_blob or len(graph.equipment) > 0
            card_cit_blob = " ".join(
                cit for c in bundle.verdict_cards for cit in c.standard_citations
            )
            has_toxic = "化学有害因素" in tbl_blob or any(
                k in f"{tbl_blob} {card_cit_blob}" for k in ("GBZ/T 194", "GBZ/T 223", "GB 38144", "GB 2890")
            )
            has_hazchem = has_toxic or "GB 39800.2" in f"{tbl_blob} {card_cit_blob}" or any(
                self.kb.lookup_chemical_safety(m.name).in_hazchem_catalog for m in graph.materials[:25]
            )
            has_female = (
                any((p.headcount_female or 0) > 0 for p in graph.workforce_posts)
                if any(p.headcount_female is not None for p in graph.workforce_posts)
                else True
            )
            loc_str = graph.enterprise.plant_location.format_display("") + comp
            prov = self._infer_province(loc_str)

            if code == "1.3.1":
                regs = self.kb.select_applicable_regulations(
                    has_toxic_chemicals=has_toxic,
                    has_highly_toxic=has_ht,
                    has_hazchem=has_hazchem,
                    has_dust=has_dust,
                    has_high_temp=has_high_temp,
                    has_female_workers=has_female,
                    is_new_or_expansion=True,
                    province=prov,
                )
                norm_regs = [
                    r.citation_text.replace(
                        "国务院令〔2002〕第352号",
                        "国务院令第352号公布，2024年国务院令第797号修订",
                    )
                    for r in regs[:32]
                ]
                return [
                    f"（{idx}）{cit}；" if idx < len(norm_regs) else f"（{idx}）{cit}。"
                    for idx, cit in enumerate(norm_regs, 1)
                ]

            stds = [
                s.replace(
                    "《密闭空间直读式仪器气体检测规范》（GBZ/T 205—2007）",
                    "《密闭空间作业职业危害防护规范》（GBZ/T 205—2007）",
                )
                for s in self.kb.select_applicable_technical_standards(
                    has_toxic_chemicals=has_toxic,
                    has_dust=has_dust,
                    has_noise=has_noise,
                    has_high_temp=has_high_temp,
                    has_hazchem=has_hazchem,
                )
            ]
            return [f"（{idx}）{s}；" if idx < len(stds) else f"（{idx}）{s}。" for idx, s in enumerate(stds, 1)]

        if code == "1.3.3":
            out_items: list[str] = [f"《{comp}{proj}职业病危害预评价委托书》"]
            seen_titles: set[str] = set(out_items)
            app_code = graph.approval_doc_code.value if graph.approval_doc_code.is_present else None
            for doc in graph.source_documents:
                summ = doc.extracted_summary or ""
                cat_v = doc.category.value
                if "备案" in summ:
                    code_suffix = f"（{app_code}）" if app_code else ""
                    formal = f"《{proj}投资项目备案证》{code_suffix}"
                elif "营业执照" in summ:
                    formal = f"《{comp}营业执照》"
                elif "可行性研究" in summ or "项目申请" in summ or "逆向清洗" in summ:
                    formal = f"建设单位提供的《{proj}可行性研究报告（项目申请报告）》及相关工程技术资料"
                elif "现状评价" in summ:
                    formal = f"《{comp}原有项目职业病危害现状评价报告书》"
                elif "检测报告" in summ:
                    formal = f"类比工程《工作场所职业病危害因素检测报告》"
                elif "健康检查" in summ:
                    formal = f"类比企业《在岗期间职业健康检查总结报告书》"
                else:
                    clean_stem = re.sub(r"^\d+[_—\-\s]*", "", doc.file_name.rsplit(".", 1)[0]).strip()
                    formal = f"建设单位提供的《{clean_stem or cat_v}》"
                if formal not in seen_titles:
                    seen_titles.add(formal)
                    out_items.append(formal)
            return [
                f"（{idx}）{item}{'；' if idx < len(out_items) else '。'}"
                for idx, item in enumerate(out_items, 1)
            ]

        if code == "1.5":
            return [
                "依据《建设项目职业病危害预评价技术标准》（GBZ/T 196—2025），本次预评价内容主要包括：建设项目选址、总体布局（总平面布置及竖向布置）、生产工艺和设备布局、建筑卫生学（供暖、通风、空气调节、采光照明、微小气候及建筑材料）、辅助用室及车间卫生特征分级、工作场所职业病危害因素识别与接触水平预测评价、拟采取的职业病防护设施、急性职业损伤应急救援措施、个人使用的职业病防护用品、职业卫生管理措施及职业病防治专项经费概算的分析与评价。",
            ]

        if code == "1.6.1":
            ab = graph.analogous_benchmark
            ab_name = (
                ab.analogous_project_name.format_display(ab.analogous_company_name.format_display("同行业同类生产装置"))
                if ab
                else "同行业同类生产装置"
            )
            return [
                f"类比法是通过对与拟建（改扩建/技改）项目在原辅材料、生产工艺、主要设备、防护措施及管理水平等方面具有相似性的现有工程（本次选取“{ab_name}”）开展职业卫生现场调查、工作日写实及检测数据分析，类推并定量预测本建设项目投产后各作业岗位的职业病危害因素接触水平与防护效果。",
            ]

        if code == "1.6.2":
            return [
                "检查表分析法是依据国家有关职业病防治法律、法规及 GBZ 1—2010、GB/T 16758—2008、GB 5083—2023、GB 39800.1—2020、GBZ/T 225—2010 等技术标准的核心卫生要求，编制系统化的标准符合性检查表，对建设项目选址、总体布局、工艺及设备布局、建筑卫生学、辅助用室、职业病防护设施、应急救援措施、个体防护用品及职业卫生管理逐条核对并判定其符合性。",
            ]

        if code == "1.6.3":
            return [
                "工程分析法与职业健康风险评估法是通过对建设项目工程组成、原辅材料理化毒理特性、化学反应机理、设备密闭化与自动化控制方式及三废治理流程进行系统剖析，结合《工作场所化学有害因素职业健康风险评估技术导则》（GBZ/T 298—2017）危害等级与暴露指数评估模型，定性与半定量识别全流程产害节点并预测无实测类比数据物质的健康风险水平。",
            ]

        if code == "1.7":
            return [
                "本次职业病危害预评价工作严格按照《建设项目职业病危害预评价技术标准》（GBZ/T 196—2025）规定的程序组织实施，全过程划分为准备阶段（接受委托、收集立项可研及设计资料、开展初步现场调查、编制并审核预评价方案）、实施阶段（深入工程分析、类比企业现场职业卫生调查与检测体检资料核验、职业病危害因素识别与风险预测、各项防护措施符合性评价）以及报告编制阶段（汇总分析结论、提出补充设计建议、编制预评价报告书并组织专家评审修改备案）。评价工作程序框图见下图。",
            ]

        if code == "1.8":
            return [
                "为确保评价报告的科学性、真实性与准确性，评价全过程贯彻三级质量控制体系：原始收资与类比检测报告均经合规有效性审查；报告初稿完成后依次经项目负责人自校、评价技术部门专业审核、评价机构技术负责人审定三级把关，并结合建设单位意见及评审专家组技术审查意见闭环修改完善。质量控制程序框图见下图。",
            ]

        # 第 3.9 节：建设施工及安装调试期工程简析（严格区分新建土建厂房 vs 租赁/现有已建厂房内安装改造）
        if code.endswith(".9") and "施工" in sec.title:
            eq_samples = list(dict.fromkeys(e.name for e in graph.equipment if e.name))[:4]
            eq_phrase = "、".join(eq_samples) if eq_samples else "主体生产设备及配套机泵"
            has_new_workshop = self._project_builds_new_civil_workshop(graph)
            bundle_blob = " ".join(
                " ".join(cell for r in tb.rows for cell in r) for tb in bundle.tables
            )
            ndt_clause = "、特种管道焊缝检测（外委专业资质单位实施）" if "无损探伤" not in bundle_blob else "、无损探伤检验（外委专业资质单位实施）"
            if has_new_workshop:
                return [
                    f"建设项目施工与安装工程主要包括新建厂房及基础土建施工、钢结构操作平台搭设、{eq_phrase}等核心设备吊装就位、工艺及公辅管道铺设、设备管线防腐保温、电气自控仪表敷设以及单机试运转与联动试车等环节。",
                    f"土建施工阶段主要涉及混凝土浇筑、钢筋绑扎焊接及工业地坪铺装；机电安装调试阶段以机械化起重吊装、管道焊接连接{ndt_clause}及介质吹扫试压为主，整体施工周期紧凑，作业呈阶段性与流动性特征。",
                ]
            return [
                f"本项目依托已建工业厂房实施设备就位安装与局部配套改造（不涉及大规模新建厂房土建开挖工程），施工安装内容主要包括局部设备基础加固、{eq_phrase}等设备搬入就位、公辅管线与排风风管连接、电气自控敷设及单机/联动调试等环节。",
                "安装与调试阶段主要采取机械化叉运吊装、局部管架焊接组装及通风电气系统联调测试，现场施工周期较短，作业呈阶段性与交叉配合特征。",
            ]

        # 第 5.1.3 节：建设施工期及异常检维修状态识别
        if code.endswith(".1.3") and "施工" in sec.title:
            t_ref = f"（各施工工种接触危害因素汇总见{mounted_tables[0].table_number}）" if mounted_tables else ""
            cs_equips_513 = extract_valid_confined_space_carriers(graph)
            cs_act_513 = (
                f"{'、'.join(cs_equips_513[:6])}等{format_confined_action_phrase(cs_equips_513)}"
                if cs_equips_513
                else "设备密闭拆检与介质清理"
            )
            return [
                f"（1）建设施工与安装调试阶段：土建施工、设备吊装、管道焊接、防腐保温及联动试车过程中，施工人员主要接触水泥粉尘、矽尘、电焊烟尘、锰及其无机化合物、氮氧化物、一氧化碳、臭氧、涂装苯系物及酯类溶剂蒸气、紫外辐射（电焊弧光）、机械与电动工具噪声及夏季露天高温等职业病危害因素{t_ref}。",
                f"（2）异常工况与设备检维修状态：在装置计划停机大修、机泵阀门拆检、{cs_act_513}、过滤袋/滤芯更换以及环保净化单元填料维护等非正常作业期间，若吹扫置换不彻底或局部排风停运，检维修人员易短时间暴露于高浓度残留有机蒸气、酸碱腐蚀介质、电焊烟尘以及受限空间缺氧窒息风险，属于急性职业中毒重点防范环节。",
            ]

        # 第 5.3 节：职业接触限值（挂载三张标准限值表）
        if code.endswith(".3") and sec.title == "职业接触限值":
            t_nums = "、".join(t.table_number for t in mounted_tables)
            return [
                f"依据《工作场所有害因素职业接触限值 第1部分：化学有害因素》（GBZ 2.1—2019，含第1号修改单）及《工作场所有害因素职业接触限值 第2部分：物理因素》（GBZ 2.2—2007），确定本项目重点评价的化学有害因素与粉尘、工作场所噪声及高温作业 WBGT 指数职业接触限值，具体标准值分别见{t_nums}。",
            ]

        # 第 11.1 节：职业卫生“三同时”后续履职建议
        if code.endswith(".1") and "三同时" in sec.title:
            return [
                f"（1）“{comp}”应严格按照《中华人民共和国职业病防治法》及《建设项目职业病防护设施“三同时”监督管理办法》（原安监总局令第90号）及《建设项目职业病危害风险分类管理目录》（国卫办职健发〔2021〕5号）对建设项目分类监管的规定，将本预评价报告作为下阶段工程设计的技术依据并按规定完善备案备查手续。",
                "（2）在初步设计及施工图设计阶段，建设单位必须委托具备相应设计能力的单位编制《建设项目职业病防护设施设计专篇》，全面落实本预评价报告提出的各项工程防护补充建议，经验收评审通过后方可组织职业病防护设施施工。",
                "（3）在项目竣工试运行期间（试运行时间不少于30日，最长不超过180日），建设单位应及时委托具备资质的职业卫生技术服务机构开展工作场所职业病危害控制效果评价，并依法组织职业病防护设施竣工验收，验收合格且向卫生健康主管部门完成职业病危害项目变更申报后方可正式投入生产运行。",
            ]

        # 第 11.4 节：职业健康监护与日常监测建议
        if code.endswith(".4") and "健康监护" in sec.title:
            return [
                "（1）严格执行上岗前、在岗期间、离岗时及应急职业健康检查制度：新增及转岗员工必须100%完成上岗前针对性职业健康检查，严禁安排存在职业禁忌证的劳动者从事其所禁忌的作业；在岗期间严格依据 GBZ 188—2025 规定周期委托具备资质医疗机构体检，对复查及异常人员及时调岗或医学随访，健全一人一档职业健康监护档案。",
                "（2）强化日常监测与定期检测评价：配备便携式有毒气体、VOCs 及声级计等现场日常快检仪器，定期测定局部排风罩罩口风速；正式投产后每年至少委托具备资质机构开展一次全厂职业病危害因素定期检测，每三年开展一次职业病危害现状评价，检测评价结果及时在车间公告栏向全体劳动者公布。",
            ]

        # 第 11.5 节：受限空间与检维修特殊作业专项防护措施（无受限空间载体时不强套 GB 30871 危化特殊作业程序）
        if code.endswith(".5") and "受限空间" in sec.title:
            cs_equips = extract_valid_confined_space_carriers(graph)
            if cs_equips:
                cs_act_115 = format_confined_action_phrase(cs_equips)
                return [
                    (
                        f"本项目涉及{'、'.join(cs_equips)}等受限空间设备或设施，在{cs_act_115}及防腐维护过程中易积聚残留有毒挥发气体、有害粉尘或发生惰性气体置换后缺氧窒息风险。"
                        "建设单位必须严格依据《危险化学品企业特殊作业安全规范》（GB 30871—2022）及《密闭空间作业职业危害防护规范》（GBZ/T 205—2007）建立并执行受限空间作业职业卫生专项管控程序："
                    ),
                    "（1）严格实行作业审批与能量介质物理隔离：进入受限空间作业前必须办理《受限空间安全作业票》，对所有相连通的工艺物料管线、惰性气体管线及热媒管线采取加装盲板或拆除一段管道的方式可靠隔绝，严禁仅以水封或关闭阀门代替盲板，动力电源实施上锁挂牌（LOTO）。",
                    "（2）严格遵循“先通风、再检测、后作业”原则：作业前采取机械强制通风置换；作业前30 min内使用经检定合格的便携式多气体检测仪对不同高度点位测定氧含量、可燃气体及有毒有害气体浓度，确保氧含量稳定在 19.5%~23.5%（体积分数）之间且有毒物质浓度低于 GBZ 2.1—2019 接触限值方可入内；作业期间实施连续动态气体监测，每2 h记录一次，一旦浓度异常立即停止作业撤离。",
                    "（3）落实专人外部监护与正压呼吸防护应急准备：作业外部必须指定经专项培训合格的专职监护人全程值守并保持双向联络畅通，现场就近备妥正压式空气呼吸器（严禁佩戴过滤式防毒面具进入受限空间抢险）、全身式安全带及救生三脚架；一旦发生突发险情，严禁无防护盲目施救。",
                ]
            return [
                "经核查，本项目主体生产与辅助设备不涉及反应釜、储罐、地下污水池等典型人员进入式受限空间载体（实验检验箱、烘箱、小型管道及配电控制柜等均不属于受限空间），日常生产与一般设备维修不按高危受限空间特殊作业管控。",
                "（1）装置停机拆检与滤芯/除尘器清理防护：检维修作业前须切断设备动力电源并执行上锁挂牌（LOTO），开启车间机械排风系统并规范佩戴个体防护装备，严防积尘扬起或局部散热烫伤。",
                "（2）参考密闭空间作业安全底线：若后续涉及委外进入大型管道井、集水井或封闭地沟检修，须参照《密闭空间作业职业危害防护规范》（GBZ/T 205—2007）落实“先通风、再检测、后作业”及外部专人监护要求，严禁盲目进入。",
            ]

        # 第 11.6 节：施工单位及监理单位职业病防治建议
        if code.endswith(".6") and "施工" in sec.title:
            return [
                "（1）明确发包合同职业卫生职责：建设单位应将施工安装承包商纳入全厂统一 EHS 监管体系，在工程承包及监理合同中明确施工期职业病防治责任与专项防护经费；监理单位应将电焊通风、防尘降噪、个人防护佩戴及受限空间审批列为日常安全文明施工旁站监理重点。",
                "（2）落实建筑施工现场防尘防毒防噪防暑措施：打磨切割及拆包拌料优先采用湿式作业与移动式焊烟净化器；设备内防腐刷涂及密闭容器焊接必须配置轴流风机强制排风；合理错峰安排夏季高温时段室外吊装作业并足额供应防暑清凉饮料，督促施工人员规范佩戴焊接面罩、KN95 防尘口罩、有机蒸气半面罩及防噪耳塞，组织接害施工工种开展岗前职业健康检查。",
            ]

        card = next((c for c in bundle.verdict_cards if c.section_code == code), None)
        if card is not None:
            return self._render_card_fallback_prose(sec, card, mounted_tables)

        return [f"本节围绕“{sec.title}”所涉各项技术与管理指标，均严格按照国家现行职业卫生法律法规与技术标准执行。"]

    def _render_deterministic_or_slot_section(
        self,
        sec: SectionDefinition,
        graph: CanonicalProjectGraph,
        bundle: ReportEvaluationBundle,
        mounted_tables: list[ReportTableData],
        card: EngineeringVerdictCard | None,
    ) -> tuple[list[str], str]:
        """区分固定规程模板节(`deterministic_rule`)与工程结构化槽位直出节(`deterministic_slot`)。"""
        code = sec.section_code
        is_fixed_rule_code = (
            code in ("1.2", "1.3.1", "1.3.2", "1.3.3", "1.5", "1.6.1", "1.6.2", "1.6.3", "1.7", "1.8")
            or (code.endswith(".9") and "施工" in sec.title)
            or (code.endswith(".3") and "接触限值" in sec.title)
            or (
                code.endswith((".1", ".4", ".5", ".6"))
                and code.split(".")[0].isdigit()
                and int(code.split(".")[0]) >= 10
                and any(k in sec.title for k in ("三同时", "健康监护", "受限空间", "施工"))
            )
        )
        if is_fixed_rule_code or card is None:
            return self._render_deterministic_section(sec, graph, bundle, mounted_tables), "deterministic_rule"
        return self._render_card_fallback_prose(sec, card, mounted_tables), "deterministic_slot"

    _mask_foreign_entities_in_flywheel_example = staticmethod(_mask_foreign_entities_in_flywheel_example)

    @staticmethod
    def _project_builds_new_civil_workshop(graph: CanonicalProjectGraph) -> bool:
        """通用判定项目是否涉及新建主体生产厂房土建工程（排除租赁厂房与依托现有厂房内技改扩建）。"""
        loc = graph.enterprise.plant_location.format_display("")
        ep = graph.enterprise.existing_plant
        cm_summary = str(
            getattr(ep, "construction_mode_summary", "")
            or getattr(graph.enterprise, "construction_mode_summary", "")
            or ""
        )
        if any(k in cm_summary for k in ("租赁", "现有主厂房", "现有厂房", "不涉及新建", "利旧")):
            if "新建车间" not in cm_summary and "新建厂房" not in cm_summary:
                return False
        if "租赁" in loc or (
            graph.project_nature == ProjectNature.NEW and re.search(r"产业园\d+[幢栋号层]", loc)
        ):
            return False
        workshop_blds = [
            b for b in graph.buildings if any(k in b.name for k in ("车间", "厂房"))
        ]
        if workshop_blds:
            return any(b.change_kind == AssetChangeKind.NEWLY_BUILT for b in workshop_blds)
        return graph.project_nature == ProjectNature.NEW

    @classmethod
    def _build_project_entity_boundary_block(
        cls,
        graph: CanonicalProjectGraph,
        sec: SectionDefinition | None = None,
        fact_state: object | None = None,
    ) -> str:
        """按章节职责切片生成【本项目工程实体、范围角色与显式拓扑边界约束】，避免非工程节反复堆砌厂址/设备/风机。"""
        sec_blob = f"{sec.section_code} {sec.title}" if sec else ""
        is_siting_or_layout = sec is None or any(
            k in sec_blob for k in ("基本情况", "项目概况", "选址", "总平面", "总体布局", "建筑卫生", "厂区布置")
        ) or (sec.section_code in ("1.1", "2.1", "3.1.1", "3.2", "3.3"))
        is_eng_or_control = (
            sec is None
            or (graph.project_nature.requires_existing_plant and sec.section_code.startswith("2."))
            or any(
                k in sec_blob
                for k in (
                    "工程", "现有", "产品", "物料", "工艺", "设备", "危害", "防护", "通风",
                    "应急", "报警", "受限空间", "关键控制点", "以新带老", "类比",
                )
            )
        )

        loc = graph.enterprise.plant_location.format_display(
            graph.enterprise.registered_address.format_display("以立项备案文件地址为准")
        )
        ep = graph.enterprise.existing_plant
        cm_summary = str(
            getattr(ep, "construction_mode_summary", "")
            or getattr(graph.enterprise, "construction_mode_summary", "")
            or ""
        ).strip()
        builds_new_ws = cls._project_builds_new_civil_workshop(graph)
        if cm_summary:
            build_mode_str = cm_summary
            if not builds_new_ws and "严禁" not in build_mode_str:
                build_mode_str += "（不涉及新建主体生产车间土建，严禁编造“预留地块新建生产车间”或“新建厂房混凝土浇筑”！）"
        elif not builds_new_ws:
            relied_blds = [b.name for b in graph.buildings if b.change_kind != AssetChangeKind.NEWLY_BUILT][:5]
            new_aux_blds = [b.name for b in graph.buildings if b.change_kind == AssetChangeKind.NEWLY_BUILT][:4]
            base_desc = (
                f"依托现有已建建筑（{'、'.join(relied_blds)}）实施设备安装/局部加固改造"
                if relied_blds
                else "租赁或依托已建标准工业厂房实施设备安装"
            )
            aux_note = f"（仅配套新建：{'、'.join(new_aux_blds)}）" if new_aux_blds else ""
            build_mode_str = (
                f"{base_desc}{aux_note}，不涉及新建主体生产车间土建工程（严禁编造“预留地块新建生产车间”“商品混凝土浇筑建厂房”！）"
            )
        else:
            new_blds = [b.name for b in graph.buildings if b.change_kind == AssetChangeKind.NEWLY_BUILT][:6]
            build_mode_str = (
                f"新建建（构）筑物：{'、'.join(new_blds)}" if new_blds else f"{graph.project_nature.value}建设"
            )

        # 班制锁定
        if graph.work_shifts:
            shift_items = [f"{ws.name}（{ws.shifts_per_day}班/d，{ws.hours_per_shift:g}h/班）" for ws in graph.work_shifts]
            is_day_only = all(
                ws.shifts_per_day == 1 and "倒" not in ws.name and "夜" not in ws.name
                for ws in graph.work_shifts
            )
            shift_str = "、".join(shift_items)
            if is_day_only:
                shift_str += "（全厂常白班单班运行，严禁编造“倒班作业”“三班倒”“夜间轮班”！）"
        else:
            post_shifts = list(dict.fromkeys(p.shift_name for p in graph.workforce_posts if p.shift_name))
            shift_str = "、".join(post_shifts) if post_shifts else "按核定工作制度执行"
            if post_shifts and all("白班" in s and "倒" not in s for s in post_shifts):
                shift_str += "（严禁编造“倒班作业”！）"

        # 真实产线与工序、设备与拓扑映射
        line_names = [ln.name for ln in graph.process_lines if ln.name]
        step_names = list(
            dict.fromkeys(st.name for ln in graph.process_lines for st in ln.steps if st.name)
        )[:12]
        line_str = "；".join(line_names) if line_names else "以工程判定卡所列工序为准"
        if step_names:
            line_str += f"（真实工序节点：{'→'.join(step_names)}）"

        existing_eq_names = list(
            dict.fromkeys(
                e.name.strip()
                for e in graph.equipment
                if e.name and e.name.strip() and e.change_kind != AssetChangeKind.NEWLY_BUILT
            )
        )
        new_eq_names = list(
            dict.fromkeys(
                e.name.strip()
                for e in graph.equipment
                if e.name and e.name.strip() and e.change_kind == AssetChangeKind.NEWLY_BUILT
            )
        )
        eq_top_all = list(dict.fromkeys(e.name.strip() for e in graph.equipment if e.name and e.name.strip()))[:18]
        if existing_eq_names and new_eq_names:
            eq_str = (
                f"已有/利旧/改造设备（第2章现有概况仅限此列）：{'、'.join(existing_eq_names[:15])}；"
                f"本次新增/拟购设备（严禁写入第2章既有工程现状）：{'、'.join(new_eq_names[:15])}"
            )
        else:
            eq_str = "、".join(eq_top_all) if eq_top_all else "以本节工程判定卡设备台账为准"

        bldg_name_by_id = {b.building_id: b.name for b in graph.buildings if b.building_id}
        env_items: list[str] = []
        seen_env_sigs: set[tuple[str, str]] = set()
        for pf in graph.protection_facilities:
            if pf.name and len(pf.name.strip()) >= 2:
                loc_tag = bldg_name_by_id.get(getattr(pf, "building_id", None) or "") or (pf.served_locations_or_equipment or "").strip()
                sig = (loc_tag[:12], pf.name.strip()[:12])
                if sig in seen_env_sigs:
                    continue
                seen_env_sigs.add(sig)
                pfx = f"[{loc_tag[:16]}]" if loc_tag else ""
                env_items.append(f"{pfx}{pf.name.strip()[:44]}")
                if len(env_items) >= 10:
                    break
        for ut in graph.utilities:
            if any(k in ut.system_type for k in ("废气", "通风", "除尘", "三废", "环保")):
                desc_clean = re.sub(r"\s+", " ", ut.description.strip())[:70]
                env_items.append(f"{ut.system_type}：{desc_clean}")
        env_str = "；".join(dict.fromkeys(env_items)) if env_items else "以工程判定卡核实的排风与净化措施为准"

        # 动态构建显式拓扑映射与三态范围标签（building_id, exhaust_stack_id, pressure_regime/feeding_mode, scope_role, floors）
        topo_lines: list[str] = []
        for b in graph.buildings[:10]:
            role_v = getattr(getattr(b, "scope_role", None), "value", "本次评价范围")
            fl_raw = str(getattr(b, "floors", "") or "").strip()
            fl_tag = f"（登记层数:{fl_raw}）" if fl_raw else ""
            topo_lines.append(f"[{role_v}]{b.name}{fl_tag}")
        stack_bindings = [
            f"{pf.name}→排气筒{pf.exhaust_stack_id}"
            for pf in graph.protection_facilities
            if getattr(pf, "exhaust_stack_id", None)
        ]
        for ln in graph.process_lines:
            for st in ln.steps:
                if getattr(st, "exhaust_stack_id", None):
                    stack_bindings.append(f"{st.name}→排气筒{st.exhaust_stack_id}")
        regime_bindings: list[str] = []
        for ln in graph.process_lines:
            for st in ln.steps:
                parts_r = [
                    x for x in (
                        getattr(st, "pressure_regime", None),
                        getattr(st, "feeding_mode", None),
                        getattr(st, "cleaning_params", None),
                    ) if x
                ]
                if parts_r:
                    b_tag = bldg_name_by_id.get(getattr(st, "building_id", None) or "", "")
                    b_prefix = f"@{b_tag} " if b_tag else ""
                    regime_bindings.append(f"{st.name}({b_prefix}{'；'.join(parts_r)})")

        # 动态计算本项目完全不涉及的跨行业易串味禁词清单
        proj_blob = " ".join(
            [loc, line_str, eq_str, env_str]
            + [e.name for e in graph.equipment if e.name]
            + [b.name for b in graph.buildings if b.name]
            + [m.name for m in graph.materials if m.name]
            + [f"{u.system_type} {u.description}" for u in graph.utilities]
            + [p.name for p in graph.protection_facilities if p.name]
            + [st.description for ln in graph.process_lines for st in ln.steps]
        )
        candidate_foreign_terms = (
            "涂布机", "熔融涂布", "复合辊压", "切粒机", "挤出机", "注塑机",
            "破碎机", "球磨机", "发酵罐", "电镀槽", "酸洗", "干燥包装机组",
            "RRTO", "RTO", "催化燃烧", "导热油炉", "储罐区", "甲醛储罐", "甲醇装卸区",
        )
        absent_terms = [t for t in candidate_foreign_terms if t not in proj_blob]
        has_tank = any(k in proj_blob for k in ("储罐", "贮罐", "罐区"))
        tank_lock = (
            "；本项目无液体储罐区，严禁编造“储罐区/密闭储罐泵送/装卸栈台”" if not has_tank else ""
        )

        # 受限空间载体边界
        cs_carriers = extract_valid_confined_space_carriers(graph)
        if cs_carriers:
            cs_act_bound = format_confined_action_phrase(cs_carriers)
            cs_str = (
                f"仅限 {'、'.join(cs_carriers)}（对应标准作业仅限：{cs_act_bound}）；严禁将恒温恒湿试验箱、手套箱、真空烘箱、鼓风/恒温干燥箱、马弗炉、配电柜编造为受限空间！"
            )
        else:
            cs_str = (
                "本项目未识别出反应釜/储罐/地下池槽等受限空间载体（不涉及受限空间作业），"
                "严禁将恒温恒湿试验箱、手套箱、真空烘箱、干燥箱、马弗炉、配电箱柜编造为受限空间！"
            )

        out_lines: list[str] = ["【本项目工程实体与工艺边界强约束（越界编造即判废稿！）】："]
        if is_siting_or_layout:
            out_lines.append(f"  - 锁定建设厂址：{loc}（仅选址/总图相关章节可引用具体地址，其他章节严禁重复堆砌详细门牌地址！）")
            out_lines.append(f"  - 锁定建设方式：{build_mode_str}")
        else:
            out_lines.append(f"  - 锁定建设方式：{build_mode_str}（本节无需重复完整厂址门牌号）")

        out_lines.append(f"  - 锁定作业班制：{shift_str}")
        if is_eng_or_control:
            out_lines.append(f"  - 真实产线与工序：{line_str}")
            out_lines.append(f"  - 真实主要设备（按利旧/新建严格分区）：{eq_str}{tank_lock}")
            out_lines.append(f"  - 真实环保与通风治理路线：{env_str}")
            if stack_bindings:
                out_lines.append(f"  - 废气→排气筒严格绑定（严禁跨套混连）：{'；'.join(dict.fromkeys(stack_bindings[:8]))}")
            if regime_bindings:
                out_lines.append(f"  - 工序温压与投料方式绑定：{'；'.join(regime_bindings[:6])}")
            if fact_state is not None:
                wh_fans = getattr(fact_state, "warehouse_only_fan_tokens", [])
                if wh_fans:
                    wh_desc = "；".join(f"{f}仅属[{w}]" for f, w in wh_fans[:6])
                    out_lines.append(f"  - 【风机建筑归属硬隔离】{wh_desc}，严禁混写为主厂房或反应区通风设施！")
                stk_b = getattr(fact_state, "process_stack_bindings", [])
                if stk_b:
                    stk_desc = "；".join(f"{op}→{stk}" for op, stk, _ in stk_b[:8])
                    out_lines.append(f"  - 【排气筒专属绑定】{stk_desc}，各工序须分句清晰写明对应排气筒，严禁混同！")
            out_lines.append(f"  - 锁定受限空间载体边界：{cs_str}")
        else:
            out_lines.append(f"  - 本节属规范评估/管理结论专节，围绕本节核心指标展开，勿大段复读无关设备清单与风机参数；{cs_str}")

        if topo_lines and (is_eng_or_control or is_siting_or_layout):
            out_lines.append(f"  - 范围角色及建筑层数绑定（严禁虚构超出登记层数的楼层工位）：{'；'.join(topo_lines)}")

        if fact_state is not None and getattr(fact_state, "non_compliant_topics", None):
            if sec is None or sec.section_code in ("11.1", "12.1") or any(k in sec.title for k in ("结论", "对策", "措施", "建议")):
                nc_list = "；".join(fact_state.non_compliant_topics[:5])
                out_lines.append(
                    f"  - 【前序检查表客观不符合项（本节必须正面提及“不符合/整改”并落实闭环要求，严禁回避）】{nc_list}"
                )

        out_lines.append(f"  - 严禁跨行业串味黑名单（本项目绝不涉及）：{'、'.join(absent_terms[:14])}")
        return "\n".join(out_lines)

    @staticmethod
    def _enforce_whole_book_verdict_cap(
        drafted_sections: list[DraftedSection],
        *,
        max_eval_tags: int = 5,
    ) -> None:
        """全书级“评价：”标签总量硬门禁：仅允许纯符合性检查表总结节保留，且全书任意位置总计严格 ≤ 5 处。"""
        kept_count = 0
        for dsec in drafted_sections:
            if not dsec.paragraphs:
                continue
            is_pure_checklist_summary = (
                "符合性" in dsec.title
                and "建议" not in dsec.title
                and "结论" not in dsec.title
                and not dsec.section_code.startswith(("10.", "11.", "12."))
            )
            allow_here = is_pure_checklist_summary or len(drafted_sections) == 1
            new_paras: list[str] = []
            for idx, p in enumerate(dsec.paragraphs):
                cur = re.sub(r"[。；]\s*(?:总体)?评价[：:]\s*(?:符合|预期符合)[。！!]?\s*$", "。", p)
                if re.match(r"^(?:总体)?评价[：:]\s*(?:符合|预期符合)[。！!]?\s*$", cur):
                    continue
                if re.search(r"(?:总体)?评价[：:]", cur):
                    if (
                        allow_here
                        and idx == len(dsec.paragraphs) - 1
                        and re.match(r"^(?:总体)?评价[：:]\s*", cur)
                        and len(re.findall(r"(?:总体)?评价[：:]", cur)) == 1
                        and kept_count < max_eval_tags
                    ):
                        kept_count += 1
                    else:
                        cur = re.sub(r"(?:总体)?评价[：:]\s*", "", cur).strip()
                if cur:
                    new_paras.append(cur)
            dsec.paragraphs = new_paras

    @staticmethod
    def _render_card_fallback_prose(
        sec: SectionDefinition,
        card: EngineeringVerdictCard | None,
        mounted_tables: list[ReportTableData],
    ) -> list[str]:
        """离线无 API 调用或上游网关临时 503 维护时的确定性公文段落组装器。

        按 5 种 `EntryModeSpec` 差异化塑造段首与自然陈述句收束，全书严格限制“评价：”仅用于纯符合性检查表节（≤5处），
        同时 100% 锁死全部工程事实、数值、标准号与表号引用。
        """
        entry_spec = assign_section_entry_mode(sec.section_code, sec.title)
        paras: list[str] = []
        if card:
            for f in card.engineering_facts:
                if not f or not f.strip():
                    continue
                clean_f = (
                    f.strip()
                    .replace("（企业待补充）", "（待后续设计专篇阶段明确）")
                    .replace("待补充", "待后续设计专篇阶段明确")
                    .replace("『", "“")
                    .replace("』", "”")
                    .replace("「", "“")
                    .replace("」", "”")
                )
                clean_f = re.sub(r"本节已挂载\s*", "相关核查与统计明细见", clean_f)
                clean_f = re.sub(r"见\s+表(\d)", r"见表\1", clean_f)
                clean_f = SegmentedReportAuthor._normalize_cn_typography(clean_f)
                clean_f = apply_deterministic_humanizer(sec.section_code, clean_f)
                for sub_p in clean_f.splitlines():
                    sub_p = sub_p.strip()
                    if sub_p:
                        paras.append(sub_p if sub_p.endswith(("。", "；")) else f"{sub_p}。")

            # 按 EntryModeSpec 差异化重构首段起笔（避免多节均以“相关核查与统计明细见表…”或“依据…”重复起笔）
            if paras and not paras[0].startswith(("（1）", "(1)")):
                m_pure_tbl = re.match(r"^相关核查与统计明细见(.+?)[。；]$", paras[0])
                if m_pure_tbl and len(paras) >= 2:
                    tbl_clause = m_pure_tbl.group(1).strip()
                    paras.pop(0)
                    lead_body = paras[0].rstrip("。；")
                    if entry_spec.mode_index == 1:
                        paras[0] = f"{lead_body}（核查明细详见{tbl_clause}）。"
                    elif entry_spec.mode_index == 2:
                        paras[0] = f"{lead_body}，对应工序与设施核查明细见{tbl_clause}。"
                    elif entry_spec.mode_index == 3:
                        if re.match(r"^(?:共|合计|全项目|最近一期|类比|现场调查|核定)", lead_body):
                            paras[0] = f"{lead_body}（统计数据见{tbl_clause}）。"
                        else:
                            paras[0] = f"汇总本节统计与核查数据（见{tbl_clause}），{lead_body}。"
                    elif entry_spec.mode_index == 4:
                        std_head = (
                            card.standard_citations[0].split("《")[0].strip()
                            if card.standard_citations
                            else ""
                        ) or (card.standard_citations[0] if card.standard_citations else "现行技术标准")
                        paras[0] = f"对照 {std_head} 定量指标逐项核对（详见{tbl_clause}），{lead_body}。"
                    else:
                        paras[0] = f"{lead_body}（专项风险与防控核查表见{tbl_clause}）。"
                elif len(paras) == 1 and paras[0].startswith("相关核查与统计明细见"):
                    m_comb = re.match(r"^相关核查与统计明细见([^，。；]+)[，,]\s*(.+)$", paras[0])
                    if m_comb:
                        tbl_part = m_comb.group(1).strip()
                        rest_part = m_comb.group(2).strip().rstrip("。；")
                        if entry_spec.mode_index == 4 and card.standard_citations:
                            paras[0] = (
                                f"对照 {card.standard_citations[0]} 开展条款符合性逐项核对，"
                                f"{rest_part}（详见{tbl_part}）。"
                            )
                        else:
                            paras[0] = f"{entry_spec.fallback_lead}{rest_part}（详见{tbl_part}）。"

                # 非纯依据节且非 Mode 4 时，消除首段机械的“依据……，”起笔（完整保留标准编号）
                if (
                    not is_pure_regulatory_basis_section(sec.section_code, sec.title)
                    and entry_spec.mode_index != 4
                ):
                    paras[0] = re.sub(
                        r"^(?:依据|根据)([^，。]{3,42})[，,]\s*",
                        rf"{entry_spec.fallback_lead}按\1核查，",
                        paras[0],
                    )

            if card.required_recommendations:
                existing_blob = "\n".join(paras)
                new_recs = [
                    r.strip()
                    for r in card.required_recommendations
                    if r and r.strip() and r.strip()[:16] not in existing_blob
                ]
                if new_recs:
                    rec_line = "；".join(r.rstrip("。；") for r in new_recs[:4])
                    paras.append(f"针对性补充与整改闭环要求：{rec_line}。")

            joined_so_far = "\n".join(paras)
            is_rec_sec = "建议" in sec.title
            already_concluded = (
                is_rec_sec
                or "综合可行性结论" in joined_so_far
                or (sec.section_code in ("11.1", "12.1") and "结论" in sec.title)
            )
            if card.standard_citations and not already_concluded:
                stds_str = "、".join(card.standard_citations[:4])
                is_checklist_sec = "符合性" in sec.title
                verdict_val = card.conclusion.value
                # 若本节附表存在“不符合/偏低”项，兜底结语绝不笼统断言“符合/全部符合”
                has_tbl_defect = any(
                    re.search(r"(?<![无没不])(?:不符合|偏低|待补强|数量不足)", str(cell))
                    for tb in mounted_tables
                    for row in tb.rows
                    for cell in row[-2:]
                    if len(str(cell)) <= 64
                )
                if has_tbl_defect and verdict_val in (
                    VerdictConclusion.COMPLIANT.value,
                    VerdictConclusion.EXPECTED_COMPLIANT.value,
                ):
                    verdict_phrase = "除表列待补强/整改项外主体满足标准要求（薄弱项须按补充建议落实整改）"
                elif not is_checklist_sec and verdict_val == VerdictConclusion.EXPECTED_COMPLIANT.value:
                    verdict_phrase = "可满足相关职业卫生标准要求"
                else:
                    verdict_phrase = verdict_val

                if is_checklist_sec:
                    closing = f"评价：对照 {stds_str} 条款逐项核对，本节符合性判定为{verdict_phrase}。"
                else:
                    m_idx = entry_spec.mode_index
                    if m_idx == 1:
                        closing = f"对照 {stds_str} 校核，本项目{sec.title}工程配置{verdict_phrase}。"
                    elif m_idx == 2:
                        closing = f"结合工艺与作业环节复核，对照 {stds_str} 要求，本节技术方案{verdict_phrase}。"
                    elif m_idx == 3:
                        closing = f"综合上述调查与实测数据分析，对照 {stds_str} 规定，本节核查结果{verdict_phrase}。"
                    elif m_idx == 4:
                        closing = f"按 {stds_str} 定量条款比对，本节相关技术指标{verdict_phrase}。"
                    else:
                        closing = f"落实上述风险管控与深化措施后，对照 {stds_str} 校核结果{verdict_phrase}。"
                paras.append(closing)

        if mounted_tables:
            joined_text = "\n".join(paras)
            missing_t = [t.table_number for t in mounted_tables if t.table_number not in joined_text]
            if missing_t:
                paras.append(f"相关核查与统计明细见{'、'.join(missing_t)}。")
        return paras

    @staticmethod
    def _infer_province(loc_str: str) -> str:
        provinces = (
            ("江苏", ("江苏", "常熟", "苏州", "南京", "无锡", "常州", "南通", "徐州", "扬州", "镇江", "泰州", "盐城", "淮安", "连云港", "宿迁")),
            ("浙江", ("浙江", "杭州", "宁波", "温州", "嘉兴", "湖州", "绍兴", "金华", "衢州", "台州")),
            ("上海", ("上海",)),
            ("广东", ("广东", "广州", "深圳", "珠海", "佛山", "东莞", "中山", "惠州")),
            ("山东", ("山东", "济南", "青岛", "烟台", "淄博", "潍坊")),
            ("安徽", ("安徽", "合肥", "芜湖", "马鞍山", "滁州")),
            ("四川", ("四川", "成都", "绵阳")),
            ("重庆", ("重庆",)),
            ("北京", ("北京",)),
            ("天津", ("天津",)),
            ("河北", ("河北", "石家庄", "唐山", "沧州")),
            ("河南", ("河南", "郑州", "洛阳")),
            ("湖北", ("湖北", "武汉", "宜昌")),
            ("湖南", ("湖南", "长沙", "株洲")),
            ("福建", ("福建", "福州", "厦门", "泉州")),
            ("江西", ("江西", "南昌", "九江")),
            ("辽宁", ("辽宁", "沈阳", "大连")),
            ("陕西", ("陕西", "西安")),
        )
        for prov, kws in provinces:
            if any(k in loc_str for k in kws):
                return prov
        return ""

    @staticmethod
    def _normalize_cn_typography(text: str) -> str:
        """中文正式公文标点与计量单位净化器（严格保护 IUPAC 化学名与千分位数字）。"""
        s = (
            text.replace("『", "“")
            .replace("』", "”")
            .replace("「", "“")
            .replace("」", "”")
        )
        # 1. 软件工程黑话与表号前多余空格清理
        s = re.sub(r"本节已挂载\s*", "相关核查与统计明细见", s)
        s = re.sub(r"(?:详)?见\s+表(\d)", lambda m: m.group(0).replace(" ", ""), s)
        s = re.sub(r"与\s+表(\d)", r"与表\1", s)

        # 2. 中文语境直双引号成对转为中文弯双引号（逐段配对，避免破坏纯英文/非配对符号）
        fixed_lines: list[str] = []
        for ln in s.splitlines():
            if '"' in ln and re.search(r"[\u4e00-\u9fff]", ln):
                parts = ln.split('"')
                if len(parts) >= 3 and len(parts) % 2 == 1:
                    rebuilt: list[str] = [parts[0]]
                    for idx_q in range(1, len(parts)):
                        rebuilt.append("“" if idx_q % 2 == 1 else "”")
                        rebuilt.append(parts[idx_q])
                    ln = "".join(rebuilt)
            fixed_lines.append(ln)
        s = "\n".join(fixed_lines)

        # 3. 中文间半角逗号/分号规范化（严防切伤 1,1,1-三羟基丙烷 / N,N-二甲基苯胺 / 5,000）
        s = re.sub(r"(?<=[\u4e00-\u9fff）》”])\s*,\s*(?=[\u4e00-\u9fff（《“0-9A-Za-z])", "，", s)
        s = re.sub(r"(?<=[\u4e00-\u9fff）》”])\s*;\s*(?=[\u4e00-\u9fff（《“0-9A-Za-z])", "；", s)
        s = re.sub(r"(?<=[\u4e00-\u9fff）》”A-Za-z0-9³²%℃])\s*,\s*(?=[\u4e00-\u9fff（《“])", "，", s)
        s = re.sub(r"(?<=[\u4e00-\u9fff）》”A-Za-z0-9³²%℃])\s*;\s*(?=[\u4e00-\u9fff（《“])", "；", s)

        # 4. 修复阴阳括号：(xxx） 与 （xxx) -> （xxx）
        s = re.sub(r"\(([^()\n（）]*?)）", r"（\1）", s)
        s = re.sub(r"（([^()\n（）]*?)\)", r"（\1）", s)

        # 5. 统一工程计量单位格式
        s = re.sub(r"10\s*4\s*Nm", "10⁴ Nm", s)
        s = re.sub(r"Nm3/h\b", "Nm³/h", s)
        s = re.sub(r"m3/h\b", "m³/h", s)
        s = re.sub(r"m3/min\b", "m³/min", s)
        s = re.sub(r"mg/m3\b", "mg/m³", s)
        s = re.sub(r"(?<![A-Za-z0-9])m3(?![A-Za-z0-9/])", "m³", s)
        s = re.sub(r"(?<![A-Za-z0-9])m2(?![A-Za-z0-9/])", "m²", s)
        s = re.sub(r"(?<![A-Za-z])Mpa(?![A-Za-z])", "MPa", s)
        s = re.sub(r"(?<![A-Za-z])Kpa(?![A-Za-z])", "kPa", s)
        return s

    @classmethod
    def _sanitize_llm_output(
        cls,
        raw: str,
        sec: SectionDefinition | None = None,
    ) -> str:
        s = raw.strip()
        s = re.sub(r"(?m)^\s*#{1,6}\s+", "", s)
        s = s.replace("**", "").replace("__", "")
        s = re.sub(r"(?m)^\s*[-*•]\s+", "", s)

        # 自动剥离首行重复打印的章节标题（如 "3.4 产品及原辅材料分析" 或纯标题行）
        lines = [ln.strip() for ln in s.splitlines()]
        while lines and not lines[0]:
            lines.pop(0)
        if lines:
            first = lines[0]
            strip_first = False
            if sec is not None:
                norm_first = re.sub(r"\s+", "", first)
                norm_code_title = re.sub(r"\s+", "", f"{sec.section_code}{sec.title}")
                norm_title = re.sub(r"\s+", "", sec.title)
                if norm_first in (norm_code_title, norm_title) or (
                    norm_first.startswith(sec.section_code) and len(norm_first) <= len(norm_code_title) + 6
                ):
                    strip_first = True
            if not strip_first and re.match(
                r"^(?:第[一二三四五六七八九十\d]+章|\d+(?:\.\d+)+)\s+[\u4e00-\u9fffA-Za-z0-9（）()、与及和/]{2,36}$",
                first,
            ):
                strip_first = True
            if strip_first and len(lines) > 1:
                lines.pop(0)

        s = "\n".join(lines)
        s = cls._normalize_cn_typography(s)
        return re.sub(r"\n{3,}", "\n\n", s).strip()
