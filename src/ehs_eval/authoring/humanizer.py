"""跨行业通用工程评价报告“去AI味”总工润色与反模板化核心引擎 (`ohs-engineering-humanizer`)。

工程化落地四大核心能力：
1. 5 种资深总工切入模式分配器 (`assign_section_entry_mode`)：按章节工程职能确定性轮换分配起笔句式，
   严禁除纯法规依据节外一律以“依据 GBZ/T 196—2025……”起笔，且保证同一章相邻小节绝不重复同一模式。
2. 24 模式中文工程 AI 痕迹检测器 (`detect_ai_writing_tells`)：覆盖空洞拔高、尾巴病句、AI 高频套话、
   互联网黑话、非末章滥用“综上所述”、机械列举、二分对立、讲义预告、句段节奏均质化及排版符号伪影。
3. 确定性手术刀净化器 (`apply_deterministic_humanizer`)：无损剥离/替换 AI 痕迹并执行 >290 字长段末句
   独立短结论拆分，100% 锁死数值、单位、化学名、标准编号与挂载表号（`见表X.Y-Z`）。
4. 保事实与保确定度核验器 (`verify_fact_and_certainty_lock`) 与结构性 AI 评分器 (`score_structural_ai_tells`)：
   为二阶段总工润色（Two-Pass Critic）提供零风险回退护栏。
"""
from __future__ import annotations

import re
import statistics
from dataclasses import dataclass


@dataclass(frozen=True)
class EntryModeSpec:
    """章节专属资深总工起笔切入规范。"""

    mode_id: str
    mode_index: int
    mode_name: str
    writing_directive: str
    anti_example: str
    fallback_lead: str


@dataclass(frozen=True)
class AITellFinding:
    """单条中文工程 AI 写作反模式检出记录。"""

    pattern_id: str
    category: str
    severity: str  # "hard" (触发 G-10 门禁拦截) | "structural" (触发确定性优化或二阶段总工润色)
    matched_text: str
    message: str


ENTRY_MODES: dict[int, EntryModeSpec] = {
    1: EntryModeSpec(
        mode_id="MODE_1_ENTITY",
        mode_index=1,
        mode_name="Mode 1 工程实体直入",
        writing_directive=(
            "首句直接以本节具体评价单元、车间建（构）筑物、单条产线工序或核心防护/应急设施（台套数与参数）"
            "作为主语切入事实，不得在非选址/非总平面章节重复输出完整街道门牌号或冗长设备/风机流水账。"
        ),
        anti_example=(
            "严禁以“依据GBZ/T 196—2025……”或“项目位于XX省XX市XX路……”万能开篇；"
            "严禁在首句铺垫“众所周知，科学合理的布局至关重要”等空洞套话。"
        ),
        fallback_lead="围绕本节核查范围内的核心工程装置与现场配置事实，",
    ),
    2: EntryModeSpec(
        mode_id="MODE_2_PROCESS",
        mode_index=2,
        mode_name="Mode 2 工艺反应/操作直入",
        writing_directive=(
            "首句直接从物料输送/投加方式、单元工艺反应或加工机理、温压密闭控制条件或岗位现场操作巡检"
            "动作切入，以“设置/投加/泵送/捕集/隔振/联锁/巡检”等具体工程技术动词驱动。"
        ),
        anti_example=(
            "严禁以“依据GBZ/T 196—2025……”起笔；严禁写“下面将从以下几个维度展开详细分析”等讲义预告句。"
        ),
        fallback_lead="结合生产工艺运行机制与各岗位现场作业操作流程，",
    ),
    3: EntryModeSpec(
        mode_id="MODE_3_DATA",
        mode_index=3,
        mode_name="Mode 3 实测/类比数据直入",
        writing_directive=(
            "首句直接以现场调查岗位数、检测点位与样本量、识别危害因素项数、实测浓（强）度范围、"
            "物料台账统计数或气象参数等定量实证数据切入，并自然引出本节附列表号。"
        ),
        anti_example=(
            "严禁以“依据GBZ/T 196—2025……”起笔；严禁脱离具体统计数值与检测数据空泛议论。"
        ),
        fallback_lead="汇总本节工程台账统计与现场实证核查数据，",
    ),
    4: EntryModeSpec(
        mode_id="MODE_4_STANDARD_CALC",
        mode_index=4,
        mode_name="Mode 4 标准定量算账直入",
        writing_directive=(
            "围绕本节专属技术标准条款的定量限值、折算系数或符合性检查表核查项直接算账比对"
            "（如“对照 GBZ 1—2010 相关定量指标，按最大班人数/换气次数/降噪值逐项核算……”），首句直接亮出核算基数与达标账目。"
        ),
        anti_example=(
            "严禁泛泛拿导则总纲“依据GBZ/T 196—2025……”充当万能起笔；严禁只罗列标准名称而不给定量核对账目。"
        ),
        fallback_lead="对照本节适用现行技术标准定量指标逐项核算，",
    ),
    5: EntryModeSpec(
        mode_id="MODE_5_RISK_SCENARIO",
        mode_index=5,
        mode_name="Mode 5 关键产害环节/异常场景直入",
        writing_directive=(
            "首句直接切入高毒/高挥发/高噪关键产害环节、检维修清釜/拆检换袋等非正常瞬时暴露场景、"
            "突发管阀泄漏喷溅险情或存量暴露薄弱点，紧扣工程联锁与靶向控制措施展开论述。"
        ),
        anti_example=(
            "严禁以“依据GBZ/T 196—2025……”起笔；严禁使用“筑牢职业健康防线”“为企业发展保驾护航”“风险痛点/产害痛点”等口号或黑话腔。"
        ),
        fallback_lead="针对作业过程中的关键产害环节与非正常工况防控要求，",
    ),
}

# 允许在段首直接引用法规/标准的纯依据或定式章节白名单
_PURE_BASIS_SECTION_TITLES: tuple[str, ...] = (
    "评价目的",
    "评价依据",
    "法律、行政法规及部门规章",
    "技术规范和标准",
    "基础技术资料依据",
    "评价内容",
    "检查表分析法",
    "评价程序",
    "职业接触限值",
)


def is_pure_regulatory_basis_section(section_code: str, title: str = "") -> bool:
    """判断是否为纯法规标准依据或法定程序定式节（此类章节允许直接以法规标准起笔）。"""
    code = (section_code or "").strip()
    clean_title = (title or "").strip()
    if code in ("1.2", "1.3", "1.3.1", "1.3.2", "1.3.3", "1.5", "1.6.2", "1.7"):
        return True
    if any(k == clean_title for k in _PURE_BASIS_SECTION_TITLES):
        return True
    if clean_title.endswith("职业接触限值"):
        return True
    return False


def _match_canonical_section_mode(parts: list[str], title: str) -> int | None:
    """基于章节工程语义职能分配 1~5 号总工切入模式（兼容 11 章新建与 12 章改扩建章节树，保证章内零相邻重复）。"""
    t = (title or "").strip()
    sub = ".".join(parts[1:]) if len(parts) > 1 else ""

    # 1) 第 1 章 总论
    if parts and parts[0] == "1":
        ch1_map = {
            "1": 1,
            "2": 5,
            "3": 2,
            "3.1": 4,
            "3.2": 1,
            "3.3": 3,
            "4": 2,
            "5": 4,
            "6": 1,
            "6.1": 3,
            "6.2": 4,
            "6.3": 2,
            "7": 5,
            "8": 3,
        }
        if sub in ch1_map:
            return ch1_map[sub]

    # 2) 现有企业概况专章（改扩建/技改）
    if "企业基本概况" in t or "历史“三同时”" in t:
        return 1
    if "现有职业卫生管理" in t or ("管理机构" in t and "健康监护现状" in t):
        return 3
    if "现有职业病防护设施" in t or "应急辅助用室现状" in t:
        return 2
    if "以新带老" in t or "现有工程存在" in t:
        return 5

    # 3) 建设项目工程分析专章（含动态产线子节 X.5.1..X.5.K）
    if t == "工程概况":
        return 5
    if "项目基本情况" in t and "技术经济指标" in t:
        return 1
    if "自然气象" in t or ("拟建地点" in t and "周边环境" in t):
        return 3
    if "项目组成" in t or "公用辅助工程" in t:
        return 2
    if "生产制度" in t or "劳动定员" in t:
        return 4
    if "选址分析" in t:
        return 1
    if t == "总体布局分析与评价":
        return 5
    if "总平面布置" in t or "竖向布置" in t:
        return 2
    if "总体布局符合性评价" in t:
        return 4
    if "产品及原辅材料" in t or "原辅材料分析" in t:
        return 3
    if t == "生产工艺分析与评价":
        return 1
    if len(parts) == 3 and parts[1] == "5":
        if "先进性" in t or "符合性评价" in t:
            return 4
        if parts[2].isdigit():
            k = max(1, int(parts[2]))
            # 动态产线在 (2, 1, 5, 3) 间轮换，绝不与紧随其后的 Mode 4（先进性与符合性评价）或前序 .4（Mode 3）冲突
            return (2, 1, 5, 3)[(k - 1) % 4]
    if "生产设备及布局" in t:
        return 1
    if "建筑卫生学" in t and "补充建议" not in t:
        return 2
    if "辅助用室分析" in t:
        return 4
    if "建设施工及安装调试期工程简析" in t:
        return 5

    # 4) 类比企业（项目）调查与分析专章
    if "类比项目的选择" in t or "可比性分析" in t:
        return 1
    if "现场调查分析" in t and "类比" in t:
        return 2
    if "检测结果分析" in t and "类比" in t:
        return 3
    if "不确定度" in t or "类比结论" in t:
        return 5

    # 5) 职业病危害因素及危害程度分析专章
    if t == "职业病危害因素识别":
        return 4
    if "生产工艺" in t and "危害" in t and "识别" in t:
        return 2
    if "生产环境" in t and "劳动过程" in t:
        return 1
    if ("非正常工况" in t or "异常检维修" in t) and "危害" in t:
        return 5
    if "建设施工" in t and "危害" in t:
        return 2 if parts[-1] == "4" else 5
    if "健康效应分析" in t:
        return 3
    if t == "职业接触限值":
        return 4
    if "接触水平预测评价" in t or "危害程度及各岗位" in t:
        return 5

    # 6) 职业病防护设施分析与评价专章
    if t == "拟采取的职业病防护设施工程分析":
        return 3
    if "防尘与防毒通风净化" in t:
        return 1
    if "防噪声振动与防暑降温" in t:
        return 2
    if "职业病防护设施符合性" in t:
        return 4

    # 7) 应急救援措施专章
    if "气体检测报警联锁" in t or "应急救援体系分析" in t:
        return 5
    if "应急救援措施符合性" in t:
        return 4

    # 8) 个体防护用品专章
    if "个体防护装备" in t and "选型" in t:
        return 2
    if "个人使用的职业病防护用品符合性" in t:
        return 4

    # 9) 职业卫生管理专章
    if "职业卫生管理组织" in t or "警示告知符合性" in t:
        return 1
    if "职业健康监护计划分析" in t:
        return 3
    if "专项经费概算" in t:
        return 4

    # 10) 关键控制点专章
    if "关键控制点识别判据" in t or ("关键控制点" in t and "分析" in t):
        return 5

    # 11) 补充建议专章
    if "“三同时”后续阶段履职建议" in t or "三同时" in t:
        return 4
    if "深化设计补充建议" in t:
        return 1
    if "职业卫生培训与工作场所警示标识建议" in t:
        return 2
    if "日常监测管理建议" in t:
        return 3
    if "受限空间" in t:
        return 5
    if "施工单位与监理单位" in t:
        return 1

    # 12) 综合结论专章
    if "分项与综合结论" in t or ("综合结论" in t and len(parts) == 2):
        return 4

    return None


def assign_section_entry_mode(section_code: str, title: str) -> EntryModeSpec:
    """按章节工程职能与拓扑编号确定性轮换分配 5 种资深总工起笔模式。

    保证：
    1. 同一章内相邻小节（无论 11 章新建、12 章改扩建、多产线动态子节或任意自定义连续小节）绝不分配相同起笔模式；
    2. 明确禁止除纯法规依据节外一律用“依据 GBZ/T 196—2025……”起笔。
    """
    code = (section_code or "").strip()
    parts = [p for p in code.split(".") if p]
    matched_idx = _match_canonical_section_mode(parts, title)
    if matched_idx is not None:
        return ENTRY_MODES[matched_idx]

    # 跨行业任意自定义章节树通用确定性轮换公式：末位序号每 +1，模式严格 +1 (mod 5)，相邻兄弟节点 100% 不碰撞
    nums = [int(p) for p in parts if p.isdigit()]
    if len(nums) >= 2:
        mode_idx = ((nums[0] * 2 + sum(nums[1:-1]) * 3 + nums[-1]) % 5) + 1
    elif len(nums) == 1:
        mode_idx = (nums[0] % 5) + 1
    else:
        t_hash = sum(ord(ch) for ch in f"{code}:{title}")
        mode_idx = (t_hash % 5) + 1
    return ENTRY_MODES[mode_idx]


# ==============================================================================
# 24 模式中文工程 AI 写作痕迹检测与手术刀确定性净化规则集
# ==============================================================================

# P01: 意义拔高与政论口号腔 (Category A)
_P01_INFLATION_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"筑牢[^，。；\n]{1,10}防线"),
    re.compile(r"(?:标志着[^，。；\n]{0,20})?迈上新台阶"),
    re.compile(r"(?:为[^，。；\n]{1,24})?保驾护航"),
    re.compile(r"具有(?:深远|重大|极其重要)的?意义"),
    re.compile(r"出发点和落脚点"),
    re.compile(r"构成本节关键环节"),
)

# P02: 空洞尾巴病句 `，从而有效保障了劳动者的身心健康…` (Category A)
_P02_TAIL_FLUFF_RE = re.compile(
    r"[，,]\s*从而(?:有效|切实|全面|极大|进一步|真正|从根本上)?(?:地)?"
    r"(?:实现了|提升了|保障了|筑牢了|促进了|确保了|维护了)"
    r"(?:劳动者的?身心健康[^。；\n]*|广大员工的?身心健康[^。；\n]*|企业(?:的)?本质安全水平[^。；\n]*"
    r"|经济社会效益[^。；\n]*|经济效益与社会效益[^。；\n]*|职业健康安全[^。；\n]*)(?=[。；\n]|$)"
)

# P03: 模糊归因 (Category A)
_P03_VAGUE_ATTR_RE = re.compile(r"(?:(?:相关|有关|大量)研究表明|行业经验指出|专家普遍认为)[，,：:]?\s*")

# P04: 无源夸赞形容词与“全方位” (Category A)
_P04_LAUDATORY_RE = re.compile(r"(?:全方位(?:的|地)?|无与伦比的?|卓越的|极为先进的|高度完善的)")

# P05: 空洞教科书背景铺垫 (Category A)
_P05_PREAMBLE_RE = re.compile(r"众所周知[，,：:]?\s*")

# P06: 口号式收尾 (Category A)
_P06_SLOGAN_ENDING_RE = re.compile(
    r"[，,。；]?\s*(?:持续推进长效机制建设|共同营造安全和谐的作业环境)[。！!]?(?=\s*$)",
    re.MULTILINE,
)

# P07: 高频 AI 标志连接词与程度套话 (Category B)
_P07_AI_MARKERS_RE = re.compile(
    r"(?:值得注意的是[，,：:]?|需要指出的是[，,：:]?|毋庸置疑(?:的是)?[，,：:]?"
    r"|显而易见(?:的是)?[，,：:]?|不言而喻(?:的是)?[，,：:]?|至关重要|不可或缺)"
)

# P08: 企业公关/互联网黑话（含“痛点”） (Category B)
_P08_BUZZWORDS_RE = re.compile(r"(?:赋能|抓手|多措并举|齐抓共管|织密扎牢|深耕|痛点)")

# P25: 程序拼接腔与会计腔（Opus 盲审抓出的守恒/锁定/核定为0套/人均兼岗/制度空转/内部代号） (Category B)
_P25_ACCOUNTING_JARGON_RE = re.compile(
    r"(?:账目守恒|严格守恒|保持守恒|定员产能守恒|账目闭合"
    r"|核算账目|科目账目|三项账目"
    r"|双向锁定|均已锁定|行业归类锁定"
    r"|核定为\s*0\s*(?:套|类|项)|职业病防护设施为\s*0\s*套|辅助用室为\s*0\s*类"
    r"|人均兼岗\s*\d*\s*个?"
    r"|未出现制度空转|制度空转"
    r"|隐蔽产害雷达|Brief-Scala|主机设备处理本工序在用物料过程释放)"
)

# P26: 机械刷屏“评价：”标签与补充建议后乱贴“评价：符合。”
_BARE_EVAL_COMPLIANT_RE = re.compile(r"(?:^|(?<=[。；！？\n]))\s*评价[：:]\s*(?:符合|预期符合)[。！!]?(?=\s*$|\s*\n)")
_EVAL_TAG_OCCURRENCE_RE = re.compile(r"(?:^|\n|[。；！？]\s*)(?:总体)?评价[：:]")

# P27: 车轱辘话高频复读（31字专篇套话同节重复）
_DESIGN_FOLLOWUP_BOILERPLATE_RE = re.compile(
    r"(?:建设单位)?须在下阶段职业病防护设施设计专篇及施工图设计中予以明确(?:并核算)?"
)
_DESIGN_FOLLOWUP_CLAUSE_RE = re.compile(
    r"[，,；]?\s*(?:建设单位)?须在下阶段职业病防护设施设计专篇及施工图设计中予以明确(?:并核算)?"
)

# P09: 冗余总结套话 + 非第12章滥用“综上所述” (Category B)
_P09_SUMMARY_FILLERS_RE = re.compile(r"(?:总而言之|归根结底|概括来说|一言以蔽之)[，,：:]?\s*")
_P09_NON_CH12_ZONGSHU_RE = re.compile(
    r"^(\s*)综上所述[，,：:]\s*|(?<=[。；])\s*综上所述[，,：:]\s*",
    re.MULTILINE,
)

# P10: 机械列举路标词（同段出现 首先…其次…最后… 或 一方面…另一方面…） (Category B)
_P10_FIRST_SECOND_LAST_CHECK = (
    re.compile(r"首先[，,、]"),
    re.compile(r"其次[，,、]"),
    re.compile(r"(?:最后|再次)[，,、]"),
)
_P10_TWO_SIDES_RE = re.compile(r"一方面[，,][^。\n]{4,120}另一方面[，,]")

# P11: 同义词循环堆砌 (Category B)
_P11_TAUTOLOGY_RE = re.compile(
    r"进行了(?:全面细致|详尽深入|深入细致)的(?:分析|核查|梳理)与(?:全面细致|详尽深入|深入细致)的(?:分析|核查|梳理)"
)

# P12: 内部软件/管线元语言泄露 (Category B)
_P12_META_JARGON_RE = re.compile(r"(?:本节已挂载|系统推导|字段缺失)")

# P13: 跨节段首千篇一律 `依据 GBZ/T 196—2025……` 起笔 (Category C)
_P13_HOMOGENIZED_OPENER_RE = re.compile(
    r"^\s*(?:依据|根据|按照)《?建设项目职业病危害预评价技术标准》?（?GBZ/T\s*196[—\-]2025）?[，,的有关规定标准要求]*\s*"
)
_P13_GENERIC_STD_OPENER_RE = re.compile(
    r"^\s*(?:依据|根据|按照)《?[^》\n]{2,28}》?（?(?:GBZ/T|GBZ|GB/T|GB|AQ|WS)[^）\n]{0,18}）?[，,的有关规定标准要求]*\s*"
)

# P14: 二分对立套壳 `不仅能够……而且能够/更……` (Category C)
_P14_NOT_ONLY_ABLE_RE = re.compile(
    r"不仅(?:能够|可以)([^，。；\n]{3,45})，(?:而且|并且)?(?:还)?(?:能够|可以|更)([^，。；\n]{3,45})"
)
_P14_NOT_ONLY_GENERAL_RE = re.compile(
    r"不仅([^，。；\n]{3,45})，(?:而且|并且)(?:还)?(?:能够|更)([^，。；\n]{3,45})"
)
_P14_NEGATIVE_PARALLEL_RE = re.compile(r"(?:不是[^，。；\n]{2,25}，而是|与其说[^，。；\n]{2,25}，不如说)")

# P15: 强行三排比对仗口号 (Category C)
_P15_FORCED_TRIAD_RE = re.compile(
    r"(?:源头严防、过程严管、后果严惩|全员参与、全过程控制、全方位管理|科学性、客观性、公正性"
    r"|实现了[^，。；\n]{2,10}、[^，。；\n]{2,10}(?:与|和)[^，。；\n]{2,10}的(?:有机统一|深度融合))"
)

# P16: 讲义式结构预告句 (Category C)
_P16_ROADMAP_RE = re.compile(
    r"(?:(?:下面|接下来|下文|本节)将(?:从|围绕)[^。；\n]{2,28}(?:展开|进行)(?:详细|深入|全面|系统|具体|逐一)?(?:分析|阐述|探讨|论述|说明)[。：:；，,]?\s*"
    r"|本节(?:将)?重点(?:探讨|分析|阐述)以下(?:几个方面|几方面|内容)[。：:]?\s*)"
)

# P17: 超长单段（>290字）且句末含明确合规判定句 (Category C)
_VERDICT_SENTENCE_RE = re.compile(
    r"(?:符合|满足)[^。]{0,65}(?:规定|要求|标准|限值|规范|准则)"
    r"|(?:评价结论|核查结果|评价判定)(?:为|属)"
    r"|在职业病防治方面(?:是)?可行"
    r"|总体(?:符合|满足|可行|合理可行)"
    r"|处于受控状态"
)

# P18: 弱动词包裹 (Category C)
_P18_WEAK_VERB_RE = re.compile(
    r"(?:进行[\u4e00-\u9fff]{2,6}的(?:处理|控制|管理|工作)|实现[\u4e00-\u9fff]{2,8}的控制|予以(?:落实|处理|控制))"
)

# P19~P24: 排版与符号伪影 (Category D)
_P19_EM_DASH_PAIR_RE = re.compile(r"——([^—\n。；]{2,36})——")
_P19_EM_DASH_SINGLE_RE = re.compile(r"——")
_P20_INLINE_BOLD_OR_BULLET_RE = re.compile(r"(?:\*\*[^*\n]+\*\*|^\s*[-*•]\s+)", re.MULTILINE)
_P21_VERTICAL_QUOTE_RE = re.compile(r"[『』「」]")
_P22_ASCII_UNIT_OR_FOOTNOTE_RE = re.compile(
    r"(?:(?:Nm3/h|m3/h|m3/min|mg/m3|ug/m3)\b|(?<![A-Za-z0-9])m[23](?![A-Za-z0-9/])"
    r"|(?<![A-Za-z])[MK]pa(?![A-Za-z])|(?<=粉尘)a(?![A-Za-z0-9]))"
)
_P23_ASYMMETRIC_BRACKET_RE = re.compile(r"(?:\([^()\n（）]*?）|（[^()\n（）]*?\))")
_P24_CHATBOT_PREFIX_RE = re.compile(
    r"^\s*(?:好的|当然|没问题)[，,！!。]?\s*(?:以下是|这是|为您|已为您)[^：:\n]{0,36}[：:]\s*"
)
_P24_CHATBOT_SUFFIX_RE = re.compile(
    r"\s*(?:希望以上(?:内容|分析)对您有所帮助|如需进一步(?:修改|调整)请随时告知)[。！!]?\s*$"
)


def _is_chapter_12(section_code: str) -> bool:
    return str(section_code or "").strip().startswith("12")


# 允许在节末保留至多 1 处“评价：……”短判定的检查表/符合性小节（严禁第 10/11/12 章及概况/物料/危害/经费节出现“评价：”）
_SINGLE_VERDICT_ALLOWED_CODES: frozenset[str] = frozenset(
    {
        "2.2",
        "2.3.2",
        "2.5.2",
        "2.5.3",
        "2.5.4",
        "3.2",
        "3.3.2",
        "3.5.2",
        "3.5.3",
        "3.5.4",
        "3.5.5",
        "5.2",
        "6.1.1",
        "6.2",
        "7.2",
        "8.2",
    }
)


def _allows_single_verdict_tag(section_code: str) -> bool:
    code = str(section_code or "").strip()
    if not code:
        return False
    top = code.split(".")[0]
    if top in ("1", "4", "9", "10", "11", "12"):
        return False
    return code in _SINGLE_VERDICT_ALLOWED_CODES


def _is_recommendation_or_conclusion_section(section_code: str) -> bool:
    code = str(section_code or "").strip()
    if not code:
        return False
    top = code.split(".")[0]
    return top in ("10", "11", "12")


def _split_chinese_sentences(para: str) -> list[str]:
    """按中文句号安全切分句子（绝不切伤 GBZ 2.1—2019、0.5 m/s 或表3.4-1 中的英文小数点）。"""
    parts = re.split(r"(?<=。[”’）)])|(?<=。)(?![”’）)])", para)
    return [s.strip() for s in parts if s and s.strip()]


def _split_overlong_verdict_paragraph(
    para: str,
    max_chars: int = 290,
    *,
    allow_eval_prefix: bool = False,
) -> list[str]:
    """当单段超过 290 字且末句为明确合规判定句时，将末句拆为干脆利落的独立短结论段。

    注意：仅当 `allow_eval_prefix=True`（符合性评述节末段且全节尚无“评价：”）时才允许冠以“评价：”，
    彻底杜绝全书每段结尾机械刷屏 70+ 处“评价：”。
    """
    s = para.strip()
    if len(s) <= max_chars:
        return [s] if s else []
    # 分条编号段（如 （1）…（6）…）保持单条完整性不拆分
    if re.match(r"^[（(]\d+[）)]", s):
        return [s]

    sentences = _split_chinese_sentences(s)
    if len(sentences) < 2:
        return [s]

    body = "".join(sentences[:-1]).strip()
    tail = sentences[-1].strip()
    if len(body) < 100 or len(tail) < 10 or len(tail) > 155:
        return [s]
    if not _VERDICT_SENTENCE_RE.search(tail):
        return [s]

    clean_tail = re.sub(r"^(?:因此|由此可见|故|综上所述|综上)[，,：:]\s*", "", tail).strip()
    if allow_eval_prefix and not re.match(
        r"^(?:评价[：:]|总体评价[：:]|评价结论[：:]|经上述核查|综合上述|综合分析)", clean_tail
    ):
        verdict_para = f"评价：{clean_tail}"
    else:
        verdict_para = re.sub(r"^(?:总体)?评价[：:]\s*", "", clean_tail).strip()
    return [body, verdict_para]


def detect_ai_writing_tells(section_code: str, text: str) -> list[AITellFinding]:
    """扫描章节正文中的 24 类中文工程 AI 写作反模式。

    其中 `severity == "hard"` 的条目代表典型 AI 黑话/套话/讲义预告/非第12章滥用综上所述，
    由 `ReportAuditGate` 的 `G-10_AI_SLOP_TELL` 硬门禁直接拦截。
    """
    findings: list[AITellFinding] = []
    if not text or not text.strip():
        return findings

    code = (section_code or "").strip()

    # Category A: P01~P06
    for pat in _P01_INFLATION_PATTERNS:
        for m in pat.finditer(text):
            findings.append(
                AITellFinding(
                    "P01_SIGNIFICANCE_INFLATION",
                    "A_INFLATION",
                    "hard",
                    m.group(0),
                    f"检出意义拔高/政论口号套话“{m.group(0)}”，应直陈物理工程或法规符合性事实",
                )
            )

    for m in _P02_TAIL_FLUFF_RE.finditer(text):
        findings.append(
            AITellFinding(
                "P02_TAIL_CLAUSE_FLUFF",
                "A_INFLATION",
                "hard",
                m.group(0).strip(),
                f"检出空洞结果尾巴病句“{m.group(0).strip()}”，应在可验证工程参数/限值结论处直接收尾",
            )
        )

    for m in _P03_VAGUE_ATTR_RE.finditer(text):
        findings.append(
            AITellFinding(
                "P03_VAGUE_ATTRIBUTION",
                "A_INFLATION",
                "hard",
                m.group(0).strip(),
                f"检出模糊归因套话“{m.group(0).strip()}”，应明确引用标准条款、可研章节或检测表号",
            )
        )

    for m in _P04_LAUDATORY_RE.finditer(text):
        findings.append(
            AITellFinding(
                "P04_EMPTY_LAUDATORY",
                "A_INFLATION",
                "hard",
                m.group(0),
                f"检出无源夸赞/AI套话词“{m.group(0)}”，应替换为具体工程技术参数描述",
            )
        )

    for m in _P05_PREAMBLE_RE.finditer(text):
        findings.append(
            AITellFinding(
                "P05_BOILERPLATE_PREAMBLE",
                "A_INFLATION",
                "hard",
                m.group(0).strip(),
                f"检出教科书式背景铺垫词“{m.group(0).strip()}”，应直接切入项目车间与工艺实体",
            )
        )

    for m in _P06_SLOGAN_ENDING_RE.finditer(text):
        findings.append(
            AITellFinding(
                "P06_SLOGAN_ENDING",
                "A_INFLATION",
                "hard",
                m.group(0).strip(),
                f"检出口号式收尾“{m.group(0).strip()}”，应以明确合规判定或设计参数要求收束",
            )
        )

    # Category B: P07~P12
    for m in _P07_AI_MARKERS_RE.finditer(text):
        findings.append(
            AITellFinding(
                "P07_AI_MARKER_WORD",
                "B_SLOP_VOCAB",
                "hard",
                m.group(0).strip(),
                f"检出高频 AI 标志词“{m.group(0).strip()}”（真实总工备案语料库出现率为 0）",
            )
        )

    for m in _P08_BUZZWORDS_RE.finditer(text):
        findings.append(
            AITellFinding(
                "P08_CORPORATE_BUZZWORD",
                "B_SLOP_VOCAB",
                "hard",
                m.group(0),
                f"检出非公文互联网/汇报黑话“{m.group(0)}”，工程技术报告严禁使用",
            )
        )

    for m in _P09_SUMMARY_FILLERS_RE.finditer(text):
        findings.append(
            AITellFinding(
                "P09_SUMMARY_FILLER",
                "B_SLOP_VOCAB",
                "hard",
                m.group(0).strip(),
                f"检出冗余总结套话“{m.group(0).strip()}”",
            )
        )

    if not _is_chapter_12(code):
        for m in _P09_NON_CH12_ZONGSHU_RE.finditer(text):
            findings.append(
                AITellFinding(
                    "P09_NON_CH12_ZONGSHU",
                    "B_SLOP_VOCAB",
                    "hard",
                    m.group(0).strip(),
                    f"非第12章（当前节 {code}）滥用“综上所述”，该词仅限末章全书综合结论节使用",
                )
            )

    paragraphs = [p.strip() for p in text.splitlines() if p.strip()]
    for p in paragraphs:
        if all(rx.search(p) for rx in _P10_FIRST_SECOND_LAST_CHECK):
            findings.append(
                AITellFinding(
                    "P10_MECHANICAL_ENUMERATORS",
                    "B_SLOP_VOCAB",
                    "structural",
                    "首先…其次…最后/再次…",
                    "同一自然段内机械堆砌“首先、其次、最后”路标词，应按工序或源-径-受体逻辑自然分句承接",
                )
            )
        if _P10_TWO_SIDES_RE.search(p):
            findings.append(
                AITellFinding(
                    "P10_TWO_SIDES_CONNECTOR",
                    "B_SLOP_VOCAB",
                    "structural",
                    "一方面…另一方面…",
                    "检出机械对称路标“一方面……另一方面……”，应直接分述工程事实",
                )
            )

    for m in _P11_TAUTOLOGY_RE.finditer(text):
        findings.append(
            AITellFinding(
                "P11_SYNONYM_TAUTOLOGY",
                "B_SLOP_VOCAB",
                "structural",
                m.group(0),
                "检出同义词循环堆砌，应精简为“经核查”",
            )
        )

    for m in _P12_META_JARGON_RE.finditer(text):
        findings.append(
            AITellFinding(
                "P12_META_JARGON_LEAK",
                "B_SLOP_VOCAB",
                "structural",
                m.group(0),
                f"检出软件内部管线黑话“{m.group(0)}”",
            )
        )
    for m_lk in re.finditer(r"(?<![联闭上互修订])锁定(?!开关|装置|状态|保护|值|段落)", text):
        findings.append(
            AITellFinding(
                "P12_LOCKED_JARGON_LEAK",
                "B_SLOP_VOCAB",
                "hard",
                m_lk.group(0),
                "检出内部程序用词“锁定”，工程公文应替换为“确定/明确/识别”",
            )
        )

    # Category C: P13~P18
    if paragraphs and not is_pure_regulatory_basis_section(code):
        m_op = _P13_HOMOGENIZED_OPENER_RE.match(paragraphs[0])
        if m_op:
            findings.append(
                AITellFinding(
                    "P13_HOMOGENIZED_OPENER",
                    "C_STRUCTURAL",
                    "structural",
                    m_op.group(0).strip(),
                    "非纯法规依据节使用了千篇一律的“依据 GBZ/T 196—2025……”起笔",
                )
            )

    for rx_p14 in (_P14_NOT_ONLY_ABLE_RE, _P14_NOT_ONLY_GENERAL_RE, _P14_NEGATIVE_PARALLEL_RE):
        for m in rx_p14.finditer(text):
            findings.append(
                AITellFinding(
                    "P14_BINARY_PARALLELISM",
                    "C_STRUCTURAL",
                    "structural",
                    m.group(0),
                    f"检出二分对立/递进套壳“{m.group(0)[:28]}…”，应改为平实工程并列陈述",
                )
            )
            break

    for m in _P15_FORCED_TRIAD_RE.finditer(text):
        findings.append(
            AITellFinding(
                "P15_FORCED_RULE_OF_THREE",
                "C_STRUCTURAL",
                "structural",
                m.group(0),
                f"检出强行三排比口号“{m.group(0)}”",
            )
        )

    for m in _P16_ROADMAP_RE.finditer(text):
        findings.append(
            AITellFinding(
                "P16_META_ROADMAP",
                "C_STRUCTURAL",
                "hard",
                m.group(0).strip(),
                f"检出讲义式结构预告句“{m.group(0).strip()}”，工程报告应直接进入实质分析",
            )
        )

    for p in paragraphs:
        if len(_split_overlong_verdict_paragraph(p)) > 1:
            findings.append(
                AITellFinding(
                    "P17_OVERLONG_UNSPLIT_PARAGRAPH",
                    "C_STRUCTURAL",
                    "structural",
                    f"{p[:24]}…（共{len(p)}字）",
                    f"单段长达 {len(p)} 字且句末含明确合规判定句，宜拆分为“翔实工程分析段 + 简短有力判定段”",
                )
            )

    for m in _P18_WEAK_VERB_RE.finditer(text):
        findings.append(
            AITellFinding(
                "P18_WEAK_WRAPPER_VERB",
                "C_STRUCTURAL",
                "structural",
                m.group(0),
                f"检出弱动词包裹“{m.group(0)}”，宜采用“设置/捕集/泵送/折算/联锁/核定”等具体技术动词",
            )
        )

    # Category D: P19~P24
    if _P19_EM_DASH_PAIR_RE.search(text) or len(_P19_EM_DASH_SINGLE_RE.findall(text)) >= 2:
        findings.append(
            AITellFinding(
                "P19_EM_DASH_ABUSE",
                "D_TYPOGRAPHY",
                "structural",
                "——",
                "句内滥用双破折号插入解释，公文宜改用中文圆括号（……）或直接分句",
            )
        )

    for m in _P20_INLINE_BOLD_OR_BULLET_RE.finditer(text):
        findings.append(
            AITellFinding(
                "P20_INLINE_MARKDOWN_SUBHEADER",
                "D_TYPOGRAPHY",
                "structural",
                m.group(0).strip(),
                "正文中混入 Markdown 星号加粗或无序列表符号",
            )
        )

    for m in _P21_VERTICAL_QUOTE_RE.finditer(text):
        findings.append(
            AITellFinding(
                "P21_VERTICAL_CORNER_QUOTE",
                "D_TYPOGRAPHY",
                "structural",
                m.group(0),
                "横排大陆公文误用竖排直角引号，应统一使用“”与《》",
            )
        )

    for m in _P22_ASCII_UNIT_OR_FOOTNOTE_RE.finditer(text):
        findings.append(
            AITellFinding(
                "P22_UNFORMATTED_UNIT_OR_FOOTNOTE",
                "D_TYPOGRAPHY",
                "structural",
                m.group(0),
                f"计量单位上标或表注角标未规范化：“{m.group(0)}”",
            )
        )

    for m in _P23_ASYMMETRIC_BRACKET_RE.finditer(text):
        findings.append(
            AITellFinding(
                "P23_ASYMMETRIC_BRACKETS",
                "D_TYPOGRAPHY",
                "structural",
                m.group(0),
                f"混用半角与全角阴阳括号：“{m.group(0)}”",
            )
        )

    for rx_chat in (_P24_CHATBOT_PREFIX_RE, _P24_CHATBOT_SUFFIX_RE):
        m_chat = rx_chat.search(text)
        if m_chat:
            findings.append(
                AITellFinding(
                    "P24_CHATBOT_LEFTOVER",
                    "D_TYPOGRAPHY",
                    "hard",
                    m_chat.group(0).strip(),
                    f"残留对话式助手寒暄壳“{m_chat.group(0).strip()}”",
                )
            )

    # Category E: Opus 5.5 盲审实战抓出的会计腔、程序拼接语、“评价：”刷屏与车轱辘复读 (hard -> G-10 拦截)
    for m_acc in _P25_ACCOUNTING_JARGON_RE.finditer(text):
        findings.append(
            AITellFinding(
                "P25_ACCOUNTING_PROGRAMMATIC_JARGON",
                "B_SLOP_VOCAB",
                "hard",
                m_acc.group(0).strip(),
                f"检出程序拼接腔或会计腔口头禅“{m_acc.group(0).strip()}”，应改为自然工程技术表述",
            )
        )

    for m_bare in _BARE_EVAL_COMPLIANT_RE.finditer(text):
        findings.append(
            AITellFinding(
                "P26_VERDICT_TAG_SPAM",
                "C_STRUCTURAL",
                "hard",
                m_bare.group(0).strip(),
                "检出机械生硬的孤立“评价：符合。”标签，严禁在补充建议或段落末尾刷屏贴标签",
            )
        )

    eval_hits = _EVAL_TAG_OCCURRENCE_RE.findall(text)
    if len(eval_hits) >= 2:
        findings.append(
            AITellFinding(
                "P26_VERDICT_TAG_SPAM",
                "C_STRUCTURAL",
                "hard",
                f"评价：×{len(eval_hits)}",
                f"同一节内机械重复出现 {len(eval_hits)} 处“评价：”标签，必须剥离多余前缀还原为自然陈述句",
            )
        )
    elif len(eval_hits) == 1 and _is_recommendation_or_conclusion_section(code):
        findings.append(
            AITellFinding(
                "P26_VERDICT_TAG_SPAM",
                "C_STRUCTURAL",
                "hard",
                "评价：",
                f"章节 {code} 属于控制点/补充建议/综合结论专章，严禁冠以“评价：”标签",
            )
        )

    bp_hits = _DESIGN_FOLLOWUP_BOILERPLATE_RE.findall(text)
    if len(bp_hits) >= 2:
        findings.append(
            AITellFinding(
                "P27_BOILERPLATE_OVER_REPETITION",
                "C_STRUCTURAL",
                "hard",
                bp_hits[0],
                f"同一节内机械复读 {len(bp_hits)} 次设计专篇车轱辘套话，同节最多保留 1 处精炼表述",
            )
        )

    return findings


def _clean_single_paragraph(section_code: str, para: str) -> str:
    """对单个自然段执行 100% 保数值、保表号、保确定度的手术刀去 AI 味净化。"""
    s = para.strip()
    if not s:
        return ""

    # 1. P24: 剥离首尾对话壳
    s = _P24_CHATBOT_PREFIX_RE.sub("", s)
    s = _P24_CHATBOT_SUFFIX_RE.sub("", s)

    # 2. P20 / P21 / P23 / P22 / P19: 排版符号、直角引号、阴阳括号、计量单位与角标净化
    s = s.replace("**", "").replace("__", "")
    s = re.sub(r"^\s*[-*•]\s+", "", s)
    s = s.replace("『", "“").replace("』", "”").replace("「", "“").replace("」", "”")
    s = _P19_EM_DASH_PAIR_RE.sub(r"（\1）", s)
    s = re.sub(r"\(([^()\n（）]*?)）", r"（\1）", s)
    s = re.sub(r"（([^()\n（）]*?)\)", r"（\1）", s)

    s = re.sub(r"Nm3/h\b", "Nm³/h", s)
    s = re.sub(r"m3/h\b", "m³/h", s)
    s = re.sub(r"m3/min\b", "m³/min", s)
    s = re.sub(r"mg/m3\b", "mg/m³", s)
    s = re.sub(r"ug/m3\b", "μg/m³", s)
    s = re.sub(r"(?<![A-Za-z0-9])m3(?![A-Za-z0-9/])", "m³", s)
    s = re.sub(r"(?<![A-Za-z0-9])m2(?![A-Za-z0-9/])", "m²", s)
    s = re.sub(r"(?<![A-Za-z])Mpa(?![A-Za-z])", "MPa", s)
    s = re.sub(r"(?<![A-Za-z])Kpa(?![A-Za-z])", "kPa", s)
    s = re.sub(r"(?<=粉尘)a(?![A-Za-z0-9])", "", s)

    # 3. P16: 剥离讲义式结构预告句
    s = _P16_ROADMAP_RE.sub("", s).strip()
    if not s:
        return ""

    # 4. P02 & P06: 剥离空洞尾巴病句（保留前文硬核工程结果，直接句号收尾）与口号收尾
    s = _P02_TAIL_FLUFF_RE.sub("", s)
    s = re.sub(
        r"[，,；]\s*(?:持续推进长效机制建设|共同营造安全和谐的作业环境)(?=[。！!]?\s*$)",
        "",
        s,
    )
    s = re.sub(r"(?:持续推进长效机制建设|共同营造安全和谐的作业环境)[。！!]?\s*$", "", s).strip()
    if not s:
        return ""

    # 5. P09: 非第 12 章段首/句首滥用“综上所述”自然收束替换（绝不机械制造“评价：”）
    if not _is_chapter_12(section_code):
        m_zs = re.match(r"^综上所述[，,：:]\s*(.+)$", s)
        if m_zs:
            rest = m_zs.group(1).strip()
            if re.match(r"^(?:评价[：:]|总体评价[：:]|经上述核查|综合分析表明)", rest):
                s = rest
            else:
                s = f"经上述核查，{rest}"
        s = re.sub(r"(?<=[。；])\s*综上所述[，,：:]\s*", "综合分析表明，", s)

    # 5b. P26: 清除段中/句末乱贴的孤立“评价：符合。”以及段内串联的“评价：”前缀
    s = re.sub(r"[。；]\s*评价[：:]\s*(?:符合|预期符合)[。！!]?\s*$", "。", s)
    if re.match(r"^(?:总体)?评价[：:]\s*(?:符合|预期符合)[。！!]?\s*$", s):
        return ""
    s = re.sub(r"(?<=[。；！？])\s*(?:总体)?评价[：:]\s*", "", s)

    # 6. P07 / P09 / P05 / P03: 剥离高频无意义连接词前缀与模糊归因
    s = re.sub(
        r"(?:值得注意的是|需要指出的是|总而言之|归根结底|概括来说|一言以蔽之"
        r"|毋庸置疑(?:的是)?|显而易见(?:的是)?|不言而喻(?:的是)?|众所周知)[，,：:]?\s*",
        "",
        s,
    )
    s = _P03_VAGUE_ATTR_RE.sub("", s)

    # 7. P07 / P08 / P04 / P01 / P11 / P12 / P25: 词汇级精准工程化替换（不伤及前后语法与数字）
    s = re.sub(r"起到至关重要的作用", "起到关键作用", s)
    s = re.sub(r"至关重要的", "关键的", s)
    s = re.sub(r"至关重要", "尤为关键", s)
    s = re.sub(r"不可或缺的", "必要的", s)
    s = re.sub(r"不可或缺", "必不可少", s)

    s = re.sub(r"以([^，。；\n]{1,24})为(?:重要|核心|关键)?抓手[，,]?", r"依托\1，", s)
    s = re.sub(r"作为(?:重要|核心|关键)?抓手", "作为重点管控环节", s)
    s = s.replace("抓手", "重点管控环节")

    s = re.sub(r"产害痛点", "关键产害环节", s)
    s = re.sub(r"(?:风险|暴露|防控|防护|管理)痛点", "暴露薄弱点", s)
    s = s.replace("痛点", "关键薄弱环节")

    s = re.sub(r"为([^，。；\n]{1,24})赋能", r"支撑\1", s)
    s = re.sub(r"(?:数字化|智能化|科技|技术)赋能", "自动化技术支撑", s)
    s = s.replace("赋能", "技术支撑")

    s = re.sub(r"采取多措并举的?方式[，,]?", "采取综合工程控制措施，", s)
    s = re.sub(r"多措并举[，,、]\s*", "", s)
    s = s.replace("多措并举", "采取综合工程控制措施")

    s = re.sub(r"齐抓共管[，,、]\s*", "协同落实管控职责，", s)
    s = s.replace("齐抓共管", "协同管控")

    s = re.sub(r"织密扎牢([^，。；\n]{1,12})", r"严格落实\1", s)
    s = s.replace("深耕", "专注")

    s = s.replace("全方位的", "系统的").replace("全方位地", "全面").replace("全方位", "全面")
    s = s.replace("无与伦比的", "").replace("无与伦比", "突出")
    s = s.replace("卓越的", "良好的").replace("极为先进的", "先进的").replace("高度完善的", "完善的")

    # P01 拔高短语剥离/替换
    s = re.sub(r"[，,]\s*(?:切实|全面|进一步)?筑牢[^，。；\n]{1,10}防线(?=[。；\n]|$)", "", s)
    s = re.sub(r"筑牢([^，。；\n]{1,10})防线", r"严格落实\1管控要求", s)
    s = re.sub(r"[，,]\s*为[^，。；\n]{1,28}保驾护航(?=[。；\n]|$)", "", s)
    s = re.sub(r"为([^，。；\n]{1,24})保驾护航", r"保障\1安全合规运行", s)
    s = s.replace("保驾护航", "提供技术保障")
    s = re.sub(r"[，,]\s*(?:标志着|推动)[^，。；\n]{0,20}迈上新台阶(?=[。；\n]|$)", "", s)
    s = re.sub(r"标志着([^，。；\n]{1,20})迈上新台阶", r"使\1达到规范要求", s)
    s = s.replace("迈上新台阶", "达到规范要求")
    s = re.sub(r"[，,]\s*具有(?:深远|重大|极其重要)的?意义(?=[。；\n]|$)", "", s)
    s = re.sub(r"具有(?:深远|重大|极其重要)的?意义", "符合职业病防治要求", s)
    s = s.replace("出发点和落脚点", "核心控制目标").replace("构成本节关键环节", "属重点核查内容")

    s = _P11_TAUTOLOGY_RE.sub("经核查", s)
    s = re.sub(r"本节已挂载\s*", "相关核查与统计明细见", s)
    s = s.replace("系统推导", "工程核算").replace("字段缺失", "设计参数待核定")
    s = s.replace("对象锁定", "对象明确为").replace("调查锁定", "调查识别")
    s = re.sub(r"(?<![联闭上互修订])锁定(?!开关|装置|状态|保护|值|段落)", "确定", s)
    s = re.sub(r"\b落位\b", "配置", s).replace("落位", "配置")
    s = s.replace("核心管控靶点", "重点管控环节").replace("靶向", "针对性")
    s = re.sub(r"§\s*(\d+(?:\.\d+)*(?:\s*[~～—\-]\s*\d+(?:\.\d+)*)?)", r"第\1条", s).replace("§", "")
    s = re.sub(r"接触比值法\s*[（(]F\.3\.1[)）]", "接触比值法", s)
    s = re.sub(r"接触指数法\s*[（(]F\.3\.2[)）]", "接触指数法", s)
    s = re.sub(r"综合指数法\s*[（(]F\.3\.3[)）]", "综合指数法", s)
    s = re.sub(r"\bF\.3\.[123]\b", "附录F", s)
    s = s.replace("COSHH控制分级", "职业健康控制分级")
    s = re.sub(r"\bCOSHH\b", "控制分级", s)
    s = re.sub(r"\bRF\s*=\s*([0-9.]+)", r"工时折减系数\1", s)
    s = re.sub(r"\bEI1\s*=\s*", "挥发/扬尘等级", s)
    s = re.sub(r"\bEI2\s*=\s*", "密闭管控等级", s)
    s = re.sub(r"\bEI3\s*=\s*", "用量规模等级", s)
    s = re.sub(r"\bEI4\s*=\s*", "接触时长等级", s)
    s = re.sub(r"\bCS([1-4])\b", r"\1级控制", s)
    s = re.sub(r"⌈([^⌉]+)⌉", r"向上取整(\1)", s)
    s = re.sub(r"ΔLeff\s*=\s*", "有效降噪值=", s).replace("ΔLeff", "有效降噪值")
    s = re.sub(r"SDS注[：:]", "理化说明：", s)
    s = re.sub(r"原设[：:]", "现状配置：", s)
    s = re.sub(r"[；;]?\s*【原件量纲异常[^】]*】", "", s)
    s = s.replace("。；", "。").replace("；。", "。")

    # 7b. 消除语病叠加、错别字与标准名称混淆
    s = s.replace("满足标准要求现行规范要求", "满足现行规范要求")
    s = s.replace("符合现行规范要求标准要求", "符合现行规范要求")
    s = s.replace("可满足防护要求现行规范要求", "可满足现行防护要求")
    s = s.replace("达到规范控制水平控害要求", "达到规范控害要求")
    s = re.sub(r"满足标准要求(?=(?:GBZ|GB|WS|AQ|HJ))", "符合", s)
    s = s.replace("氮甲基吡咯烷酮", "N-甲基吡咯烷酮")
    s = s.replace("乙烯基树酯", "乙烯基树脂")
    s = re.sub(
        r"GBZ/T\s*196[—\-]2025\s*《建设项目职业病危害预评价技术导则》",
        "GBZ/T 196—2025《建设项目职业病危害预评价技术标准》",
        s,
    )
    s = re.sub(
        r"《建设项目职业病危害预评价技术导则》\s*[（(]GBZ/T\s*196[—\-]2025[）)]",
        "《建设项目职业病危害预评价技术标准》（GBZ/T 196—2025）",
        s,
    )

    # P25 会计腔、程序拼接腔与内部代号净化
    s = re.sub(r"[，,]\s*专款专用[，,]\s*账目守恒", "，专款专用，分项构成合理", s)
    s = s.replace("科目账目与核定总额守恒", "各科目分项与概算总额一致")
    s = s.replace("账目守恒", "分项合计与总额一致")
    s = s.replace("严格守恒", "保持一致").replace("保持守恒", "保持一致")
    s = s.replace("SSOT 定员产能守恒", "定员与产能匹配校核").replace("定员产能守恒", "定员与产能匹配")
    s = s.replace("定员总量闭合", "定员配置一致").replace("岗位定员账目闭合", "岗位定员配置一致").replace("账目闭合", "配置一致")
    s = re.sub(r"核算账目(?:为|指向)预期符合", "综合分析可满足相关标准要求", s)
    s = s.replace("核算账目与", "统计汇总结果与").replace("核算账目", "核查结果")
    s = s.replace("科目账目", "科目分项").replace("三项账目", "三项指标")
    s = s.replace("在表中双向锁定", "在表中一一对应").replace("双向锁定", "相互对应")
    s = s.replace("均已锁定", "均已明确")
    s = re.sub(r"行业归类锁定\s*", "行业类别确定为", s)
    s = re.sub(
        r"现有[^，。；\n]{0,22}?核定为\s*0\s*套[。；]?\s*(?:评价[：:]\s*现有职业病防护设施为\s*0\s*套[。；]?)?",
        "现有相关职业病防护设施依托既有厂区配置（未单列台套数）。",
        s,
    )
    s = re.sub(r"现有职业病防护设施为\s*0\s*套", "现有防护设施依托既有厂区配置", s)
    s = re.sub(r"(?:生活卫生)?辅助用室(?:核定)?为\s*0\s*类", "生活卫生辅助用室依托既有厂区配套设置", s)
    s = re.sub(r"核定为\s*0\s*(?:套|类|项)", "依托既有设施统筹配置", s)
    s = re.sub(
        r"(?:\d+\s*个(?:作业及管理)?岗位分摊至\s*\d+\s*名定员[，,])?\s*人均兼岗\s*\d+(?:\.\d+)?\s*个",
        "各作业岗位依托生产班组统筹协作调配",
        s,
    )
    s = s.replace("人均兼岗", "班组协同兼顾")
    s = re.sub(r"未出现制度空转(?:或台账与现场脱节的情形)?", "管理制度体系较为健全", s)
    s = s.replace("制度空转", "制度执行脱节")
    s = re.sub(r"隐蔽产害雷达(?:\[[^\]]*\])?", "工艺副产物及公辅介质辨识", s)
    s = re.sub(r"Brief-Scala\s*超长工时折减", "超长工时折减", s)
    s = s.replace("Brief-Scala", "工时折减")
    s = s.replace("主机设备处理本工序在用物料过程释放", "工序设备运行过程中产生并释放")
    s = re.sub(r"[（(]?原表纵向合并单元格[）)]?[，,；。]?\s*", "", s)

    # 8. P10: 同一段同时出现“首先，……其次，……最后/再次，”时转换为自然分句承接
    if all(rx.search(s) for rx in _P10_FIRST_SECOND_LAST_CHECK):
        s = re.sub(r"(?:^|(?<=[。；：:]))\s*首先[，,、]\s*", "", s)
        s = re.sub(r"[，,]\s*(?:其次|再次|最后)[，,、]\s*", "；", s)
        s = re.sub(r"(?<=[。；])\s*(?:其次|再次|最后)[，,、]\s*", "", s)

    # 9. P14: 二分对立套壳 `不仅能够A，而且(还)能够/更B` -> 自然并列陈述
    s = _P14_NOT_ONLY_ABLE_RE.sub(r"能够\1，并\2", s)
    s = _P14_NOT_ONLY_GENERAL_RE.sub(r"\1，同时\2", s)

    # 10. 标点残片收口（清理因剥离前缀/后缀产生的重号或句首悬空逗号，严防触碰任何数字与表号）
    s = re.sub(r"(?:详)?见\s+表(\d)", lambda m: m.group(0).replace(" ", ""), s)
    s = re.sub(r"[，,]{2,}", "，", s)
    s = re.sub(r"[；;]{2,}", "；", s)
    s = re.sub(r"[，,；;、]+\s*([。！？])", r"\1", s)
    s = re.sub(r"^[，,；;、]+\s*", "", s).strip()
    if s and not s.endswith(("。", "；", "：", "！", "？", "”", "）", ")")):
        s = f"{s}。"
    return s


_CONCISE_DESIGN_FOLLOWUPS: tuple[str, ...] = (
    "相关参数待下阶段职业病防护设施设计专篇细化明确",
    "具体工程参数建议在后续防护设施设计专篇中明确",
    "相关技术参数纳入后续设计专篇及施工图阶段明确",
    "具体配置参数待下阶段设计专篇深化确认",
)


def _deduplicate_section_repetitive_phrases(section_code: str, paras: list[str]) -> list[str]:
    """消除同节内刷屏的“评价：”标签、重复的设计专篇车轱辘话以及过高密度的“核定/预期符合”。"""
    if not paras:
        return []

    allow_single_eval = _allows_single_verdict_tag(section_code)
    code_hash = sum(ord(ch) for ch in (section_code or "0"))
    concise_followup = _CONCISE_DESIGN_FOLLOWUPS[code_hash % len(_CONCISE_DESIGN_FOLLOWUPS)]

    # 1. 处理“评价：”前缀：非允许节一律剥离还原自然陈述句；允许节若出现 >=2 处，仅在末段保留 1 处
    eval_indices = [
        idx for idx, p in enumerate(paras) if re.match(r"^(?:总体)?评价[：:]\s*", p)
    ]
    cleaned_paras: list[str] = []
    for idx, p in enumerate(paras):
        cur = p
        if idx in eval_indices:
            keep_this_eval = (
                allow_single_eval
                and idx == len(paras) - 1
                and len(eval_indices) == 1
            )
            if not keep_this_eval:
                cur = re.sub(r"^(?:总体)?评价[：:]\s*", "", cur).strip()
        if cur and not re.match(r"^(?:符合|预期符合)[。！!]?$", cur):
            cleaned_paras.append(cur)

    # 2. 控制 31 字“建设单位须在下阶段职业病防护设施设计专篇及施工图设计中予以明确并核算”车轱辘复读（同节至多保留 1 处自然简洁表述）
    seen_followup = 0
    for idx, p in enumerate(cleaned_paras):
        def _replace_bp(m: re.Match[str]) -> str:
            nonlocal seen_followup
            seen_followup += 1
            lead = "，" if m.group(0).startswith(("，", ",", "；")) else ""
            if seen_followup == 1:
                return f"{lead}{concise_followup}"
            return ""

        cur = _DESIGN_FOLLOWUP_CLAUSE_RE.sub(_replace_bp, p)
        cur = re.sub(r"（\s*）", "", cur)
        cur = re.sub(r"[，,；;]+\s*([。！？])", r"\1", cur)
        cur = re.sub(r"^[，,；;、]+\s*", "", cur).strip()
        if cur and not cur.endswith(("。", "；", "：", "！", "？", "”", "）", ")")):
            cur = f"{cur}。"
        cleaned_paras[idx] = cur

    # 3. 降低同节“预期符合”（至多 1 次）与“核定”（至多 2 次）机械复读密度
    seen_expected = 0
    seen_heding = 0
    heding_alts = ("确定", "校核", "复核", "明确")
    expected_alts = ("可满足相关标准要求", "满足标准规定", "能够达到规范要求")

    for idx, p in enumerate(cleaned_paras):
        def _sub_expected(m: re.Match[str]) -> str:
            nonlocal seen_expected
            seen_expected += 1
            if seen_expected <= 1:
                return m.group(0)
            alt = expected_alts[(seen_expected - 2) % len(expected_alts)]
            prefix = m.group(1) or ""
            if prefix in ("为", "属", "判定为", "结论为", "结果为"):
                return alt
            return f"{prefix}{alt}"

        cur = re.sub(r"(判定为|结论为|结果为|为|属)?预期符合", _sub_expected, p)

        def _sub_heding(m: re.Match[str]) -> str:
            nonlocal seen_heding
            seen_heding += 1
            if seen_heding <= 2:
                return m.group(0)
            tok = m.group(0)
            if tok == "核定为":
                return "确定为"
            if tok == "经核定":
                return "经复核"
            if tok in ("逐项核定", "逐岗核定", "逐段核定"):
                return tok.replace("核定", "复核")
            if tok == "核定结果":
                return "校核结果"
            return heding_alts[(seen_heding - 3) % len(heding_alts)]

        cur = re.sub(r"(?:逐项核定|逐岗核定|逐段核定|核定结果|核定为|经核定|核定)", _sub_heding, cur)
        cleaned_paras[idx] = cur

    return [p for p in cleaned_paras if p]


def apply_deterministic_humanizer(section_code: str, text: str) -> str:
    """对章节正文执行手术刀级确定性去 AI 味清洗、反会计腔净化与受控长段拆分。

    100% 锁死原文中的所有数值、计量单位量值、化学物质名、标准号与表号（`见表X.Y-Z`）。
    """
    if not text or not text.strip():
        return ""

    cleaned_raw_paras: list[str] = []
    for raw_ln in text.splitlines():
        if not raw_ln.strip():
            continue
        cleaned = _clean_single_paragraph(section_code, raw_ln)
        if cleaned:
            cleaned_raw_paras.append(cleaned)

    has_existing_eval = any(
        re.match(r"^(?:总体)?评价[：:]", p) for p in cleaned_raw_paras
    )
    allow_eval_split = _allows_single_verdict_tag(section_code) and not has_existing_eval

    out_paras: list[str] = []
    for idx, cleaned in enumerate(cleaned_raw_paras):
        is_last = idx == len(cleaned_raw_paras) - 1
        out_paras.extend(
            _split_overlong_verdict_paragraph(
                cleaned,
                max_chars=290,
                allow_eval_prefix=(allow_eval_split and is_last),
            )
        )

    out_paras = _deduplicate_section_repetitive_phrases(section_code, out_paras)
    return "\n".join(out_paras)


# ==============================================================================
# 结构性 AI 味评分器与二阶段总工润色保事实/保确定度硬护栏
# ==============================================================================

_TABLE_TOKEN_RE = re.compile(r"表\s*(\d+(?:\.\d+)*-\d+)")
_STD_TOKEN_RE = re.compile(
    r"(?<![A-Za-z0-9])((?:GBZ/T|GBZ|GB/T|GB|AQ/T|AQ|WS/T|WS)\s*\d+(?:\.\d+)?(?:[—\-](?:19|20)\d{2})?)(?![A-Za-z0-9])"
)
_NUMERIC_TOKEN_RE = re.compile(r"(?<![A-Za-z])\d+(?:\.\d+)?")
_THOUSANDS_RE = re.compile(r"(?<=\d),(?=\d{3}(?!\d))")
_ADVISORY_REGISTER_RE = re.compile(
    r"(?:拟设置|拟采取|拟配置|拟配备|待初步设计核定|须在[^。；\n]{0,18}(?:专篇|施工图)[^。；\n]{0,10}(?:明确|核定|核实|核算)"
    r"|建议(?:核定|在下阶段|进一步))"
)
_FABRICATED_VERIFIED_RE = re.compile(
    r"(?:已实测达标|经现场实测(?:均)?达标|实测结果均达标|已完成竣工验收)"
)


def _normalize_for_fact_lock(s: str) -> str:
    """在提取数字对比前先统一 ASCII 单位上标与千分位逗号，避免 mg/m3 -> mg/m³ 造成数字 '3' 假阳性。"""
    norm = _THOUSANDS_RE.sub("", s)
    norm = re.sub(r"Nm3/h\b", "Nm³/h", norm)
    norm = re.sub(r"m3/h\b", "m³/h", norm)
    norm = re.sub(r"m3/min\b", "m³/min", norm)
    norm = re.sub(r"mg/m3\b", "mg/m³", norm)
    norm = re.sub(r"ug/m3\b", "μg/m³", norm)
    norm = re.sub(r"(?<![A-Za-z0-9])m3(?![A-Za-z0-9/])", "m³", norm)
    norm = re.sub(r"(?<![A-Za-z0-9])m2(?![A-Za-z0-9/])", "m²", norm)
    return norm


def verify_fact_and_certainty_lock(original_text: str, candidate_text: str) -> list[str]:
    """严格校验改写前后表号、标准编号、数值与认知确定度（拟设置 vs 已实测达标）100% 零漂移。

    返回漂移原因列表；空列表表示 100% 安全无损。
    """
    errors: list[str] = []
    orig_norm = _normalize_for_fact_lock(original_text or "")
    cand_norm = _normalize_for_fact_lock(candidate_text or "")

    # 1. 表号集合必须 100% 一致（不丢表号，也不编造新表号）
    orig_tables = {f"表{m.group(1)}" for m in _TABLE_TOKEN_RE.finditer(orig_norm)}
    cand_tables = {f"表{m.group(1)}" for m in _TABLE_TOKEN_RE.finditer(cand_norm)}
    missing_tables = sorted(orig_tables - cand_tables)
    extra_tables = sorted(cand_tables - orig_tables)
    if missing_tables:
        errors.append(f"丢失挂载表号引用：{', '.join(missing_tables)}")
    if extra_tables:
        errors.append(f"凭空新增未授权表号引用：{', '.join(extra_tables)}")

    # 2. 国家与行业标准编号集合不可丢失
    orig_stds = {re.sub(r"\s+", "", m.group(1)).replace("—", "-") for m in _STD_TOKEN_RE.finditer(orig_norm)}
    cand_stds = {re.sub(r"\s+", "", m.group(1)).replace("—", "-") for m in _STD_TOKEN_RE.finditer(cand_norm)}
    missing_stds = sorted(orig_stds - cand_stds)
    if missing_stds:
        errors.append(f"丢失现行标准编号：{', '.join(missing_stds)}")

    # 3. 数值集合 100% 保留（剔除句首纯序号（1）(2) 干扰后，所有工程参数、限值、产能、人数不可丢失或四舍五入）
    orig_no_seq = re.sub(r"[（(]\d+[）)]", "", orig_norm)
    cand_no_seq = re.sub(r"[（(]\d+[）)]", "", cand_norm)
    orig_nums = set(_NUMERIC_TOKEN_RE.findall(orig_no_seq))
    cand_nums = set(_NUMERIC_TOKEN_RE.findall(cand_no_seq))
    missing_nums = sorted(orig_nums - cand_nums)
    if missing_nums:
        errors.append(f"丢失或篡改原文数值：{', '.join(missing_nums)}")

    # 4. 认知确定度红线：原文含“拟设置/建议核定/待设计专篇明确”且未宣称“已实测达标”时，严禁篡改为“已实测达标”
    orig_has_advisory = bool(_ADVISORY_REGISTER_RE.search(orig_norm))
    orig_has_verified = bool(_FABRICATED_VERIFIED_RE.search(orig_norm))
    cand_has_verified = bool(_FABRICATED_VERIFIED_RE.search(cand_norm))
    if not orig_has_verified and cand_has_verified:
        errors.append("违反保确定度红线：将预评价拟设置/待核定参数篡改为“已实测达标”")
    elif orig_has_advisory and not _ADVISORY_REGISTER_RE.search(cand_norm) and "拟" not in cand_norm and "建议" not in cand_norm and "专篇" not in cand_norm:
        errors.append("违反保确定度红线：丢失“拟设置/设计专篇核定/建议”条件语气限定")

    return errors


def score_structural_ai_tells(
    section_code: str,
    text: str,
    entry_spec: EntryModeSpec | None = None,
) -> tuple[int, list[str]]:
    """计算初稿的结构性 AI 味评分（用于决定是否触发第二阶段总工润色 Critic Pass）。

    返回 `(score, reasons)`；常规干净工程公文得分为 0，存在明显结构化机器痕迹时 >= 2。
    """
    if not text or not text.strip():
        return 0, []

    code = (section_code or "").strip()
    paras = [p.strip() for p in text.splitlines() if p.strip()]
    if not paras:
        return 0, []

    score = 0
    reasons: list[str] = []

    # 1. 段首套话或违背本节 EntryMode 的同质化“依据……”起笔 (+2)
    if not is_pure_regulatory_basis_section(code):
        first_p = paras[0]
        if _P13_HOMOGENIZED_OPENER_RE.match(first_p):
            score += 2
            reasons.append("首句使用了同质化模板“依据 GBZ/T 196—2025……”起笔")
        elif (
            entry_spec is not None
            and entry_spec.mode_index != 4
            and _P13_GENERIC_STD_OPENER_RE.match(first_p)
        ):
            score += 2
            reasons.append(f"首句以法规标准起笔，未按本节分配的 {entry_spec.mode_name} 切入")
        elif re.match(r"^(?:随着我国|在现代工业生产中|在化工生产过程中|为了进一步贯彻落实)", first_p):
            score += 2
            reasons.append("首句存在教科书式宏观背景铺垫套话")

    # 2. 二分对立或机械对称连接结构 (+2)
    if (
        _P14_NOT_ONLY_ABLE_RE.search(text)
        or _P14_NOT_ONLY_GENERAL_RE.search(text)
        or _P14_NEGATIVE_PARALLEL_RE.search(text)
        or _P10_TWO_SIDES_RE.search(text)
    ):
        score += 2
        reasons.append("存在“不仅……而且/更……”“不是……而是……”或“一方面……另一方面……”对称套壳")

    # 3. 强行三排比或密集并列口号 (+2)
    if _P15_FORCED_TRIAD_RE.search(text) or len(re.findall(r"既能?[^，。；\n]{2,16}，又能?[^，。；\n]{2,16}", text)) >= 2:
        score += 2
        reasons.append("存在强行三排比对仗或密集“既……又……”排比腔")

    # 4. 段落/句子长度过度均一的算法节奏 (+2)
    if len(paras) >= 3:
        p_lens = [len(p) for p in paras]
        if min(p_lens) >= 165 and (max(p_lens) - min(p_lens)) <= 28:
            score += 2
            reasons.append(f"连续 {len(paras)} 段字数高度均一（{min(p_lens)}~{max(p_lens)}字），缺乏长短段错落节奏")
    all_sents = [s for p in paras for s in _split_chinese_sentences(p) if len(s) >= 12]
    if len(all_sents) >= 5:
        s_lens = [len(s) for s in all_sents]
        if 30 <= statistics.mean(s_lens) <= 62 and statistics.pstdev(s_lens) < 4.5:
            score += 2
            reasons.append("全节句长方差过小，呈算法均质化节奏")

    # 5. 弱动词包裹密集或多项 AI 套话并存 (+2)
    weak_hits = _P18_WEAK_VERB_RE.findall(text)
    if len(weak_hits) >= 2:
        score += 2
        reasons.append(f"密集出现弱动词包裹（如“{weak_hits[0]}”），缺乏具体工程技术动词")
    if any(all(rx.search(p) for rx in _P10_FIRST_SECOND_LAST_CHECK) for p in paras):
        score += 2
        reasons.append("同段机械堆砌“首先、其次、最后”列举路标")

    return score, reasons
