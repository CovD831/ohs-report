"""GBZ/T 196—2025《建设项目职业病危害预评价技术标准》全颗粒度动态章节树构建器 (V2.1)。

核心特性：
1. 严格遵循最新现行标准 GBZ/T 196—2025 第 10.2 节的『12 主章内联体例』（新建项目自动裁剪『第2章 现有企业概况』并连续编排为 1~11 章）。
2. 完整吸收真实备案稿的三级子节工程深度（约 68~74 个章节节点），将选址、总体布局、生产工艺、设备布局、建筑卫生学、辅助用室、防护设施、应急、PPE、管理及专项经费的『工程分析 + 符合性检查表评价』成对内联展开。
3. 针对每条真实生产工艺线（`graph.process_lines`）动态展开独立的三级工艺子节（`3.5.1 ~ 3.5.N`），并为各章节配置贴合真稿分布的差异化目标字数区间（`target_chars_range`）。
"""
from __future__ import annotations

from ehs_eval.domain import CanonicalProjectGraph
from ehs_eval.plugins.protocol import SectionDefinition


def build_pre_eval_sections(graph: CanonicalProjectGraph) -> list[SectionDefinition]:
    """根据项目性质与实际产线数量生成层级完备、编号连续的预评价章节树。"""
    has_existing = graph.project_nature.requires_existing_plant
    secs: list[SectionDefinition] = []

    def add(
        code: str,
        title: str,
        level: int,
        mode: str = "llm_guided",
        clause: str | None = None,
        chars: tuple[int, int] = (280, 500),
        flowchart: str | None = None,
    ) -> None:
        secs.append(
            SectionDefinition(
                section_code=code,
                title=title,
                level=level,
                authoring_mode=mode,
                standard_basis_clause=clause,
                target_chars_range=chars,
                render_flowchart=flowchart,
            )
        )

    # ==================== 第 1 章 总论 ====================
    add("1", "总论", 1, "container_only", "GBZ/T 196—2025 §10.2.1")
    add("1.1", "项目背景与立项由来", 2, "llm_guided", "GBZ/T 196—2025 §10.2.1", (450, 750))
    add("1.2", "评价目的", 2, "deterministic_prose", "GBZ/T 196—2025 §10.2.1")
    add("1.3", "评价依据", 2, "container_only", "GBZ/T 196—2025 §10.2.1")
    add("1.3.1", "法律、行政法规及部门规章", 3, "deterministic_prose", "GBZ/T 196—2025 §10.2.1")
    add("1.3.2", "技术规范和标准", 3, "deterministic_prose", "GBZ/T 196—2025 §10.2.1")
    add("1.3.3", "基础技术资料依据", 3, "deterministic_prose", "GBZ/T 196—2025 §10.2.1")
    add("1.4", "评价范围与评价单元划分", 2, "deterministic_prose", "GBZ/T 196—2025 §10.2.1", (280, 480))
    add("1.5", "评价内容", 2, "deterministic_prose", "GBZ/T 196—2025 §10.2.1")
    add("1.6", "评价方法", 2, "container_only", "GBZ/T 196—2025 §10.2.1")
    add("1.6.1", "类比法", 3, "deterministic_prose", "GBZ/T 196—2025 §10.2.1")
    add("1.6.2", "检查表分析法", 3, "deterministic_prose", "GBZ/T 196—2025 §10.2.1")
    add("1.6.3", "工程分析法与风险评估法", 3, "deterministic_prose", "GBZ/T 196—2025 §10.2.1")
    add("1.7", "评价程序", 2, "deterministic_prose", "GBZ/T 196—2025 §10.2.1", flowchart="eval_procedure")
    add("1.8", "质量控制", 2, "deterministic_prose", "GBZ/T 196—2025 §10.2.1", flowchart="qc_procedure")

    ch = 2
    # ==================== 第 2 章 现有企业概况（改扩建/技改专章） ====================
    if has_existing:
        c_ex = str(ch)
        add(c_ex, "现有企业概况", 1, "container_only", "GBZ/T 196—2025 §10.2.2")
        add(f"{c_ex}.1", "企业基本概况与历史“三同时”履行情况", 2, "llm_guided", "GBZ/T 196—2025 §10.2.2", (420, 700))
        add(f"{c_ex}.2", "现有职业卫生管理机构、制度及健康监护现状", 2, "llm_guided", "GBZ/T 196—2025 §10.2.2", (600, 950))
        add(f"{c_ex}.3", "现有职业病防护设施、个体防护及应急辅助用室现状", 2, "llm_guided", "GBZ/T 196—2025 §10.2.2", (500, 820))
        add(f"{c_ex}.4", "现有工程存在的职业卫生问题及“以新带老”整改衔接", 2, "llm_guided", "GBZ/T 196—2025 §10.2.2", (260, 450))
        ch += 1

    # ==================== 第 3 章 建设项目工程分析 ====================
    c_eng = str(ch)
    add(c_eng, "建设项目工程分析", 1, "container_only", "GBZ/T 196—2025 §10.2.3")
    add(f"{c_eng}.1", "工程概况", 2, "container_only", "GBZ/T 196—2025 §10.2.3.1")
    add(f"{c_eng}.1.1", "项目基本情况与主要技术经济指标", 3, "deterministic_prose", "GBZ/T 196—2025 §10.2.3.1", (320, 520))
    add(f"{c_eng}.1.2", "拟建地点、自然气象条件与周边环境概况", 3, "llm_guided", "GBZ/T 196—2025 §10.2.3.1", (360, 600), flowchart="wind_rose")
    add(f"{c_eng}.1.3", "项目组成、公用辅助工程及依托利旧情况", 3, "deterministic_prose", "GBZ/T 196—2025 §10.2.3.1", (420, 680))
    add(f"{c_eng}.1.4", "生产制度、岗位设置及劳动定员", 3, "deterministic_prose", "GBZ/T 196—2025 §10.2.3.1", (260, 440))

    add(f"{c_eng}.2", "选址分析与评价", 2, "deterministic_prose", "GBZ/T 196—2025 §10.2.3.2", (220, 380))

    add(f"{c_eng}.3", "总体布局分析与评价", 2, "container_only", "GBZ/T 196—2025 §10.2.3.3")
    add(f"{c_eng}.3.1", "总平面布置与竖向布置分析", 3, "llm_guided", "GBZ/T 196—2025 §10.2.3.3", (350, 580), flowchart="plant_zonation")
    add(f"{c_eng}.3.2", "总体布局符合性评价", 3, "deterministic_prose", "GBZ/T 196—2025 §10.2.3.3", (160, 280))

    add(f"{c_eng}.4", "产品及原辅材料分析", 2, "llm_guided", "GBZ/T 196—2025 §10.2.3.4", (420, 680))

    add(f"{c_eng}.5", "生产工艺分析与评价", 2, "container_only", "GBZ/T 196—2025 §10.2.3.5")
    lines = graph.process_lines
    if lines:
        for idx_l, pline in enumerate(lines, 1):
            clean_t = pline.name if pline.name.endswith("分析") or "工艺" in pline.name else f"{pline.name}工艺流程分析"
            add(f"{c_eng}.5.{idx_l}", clean_t, 3, "llm_guided", "GBZ/T 196—2025 §10.2.3.5", (650, 1100), flowchart=f"process_line:{idx_l - 1}")
        eval_sub_idx = len(lines) + 1
    else:
        add(f"{c_eng}.5.1", "主体生产工艺原理与作业流程分析", 3, "llm_guided", "GBZ/T 196—2025 §10.2.3.5", (650, 1050), flowchart="process_line:0")
        eval_sub_idx = 2
    add(f"{c_eng}.5.{eval_sub_idx}", "生产工艺先进性（密闭化、自动化）与符合性评价", 3, "deterministic_prose", "GBZ/T 196—2025 §10.2.3.5", (240, 400))

    add(f"{c_eng}.6", "生产设备及布局分析与评价", 2, "deterministic_prose", "GBZ/T 196—2025 §10.2.3.6", (280, 480))
    add(f"{c_eng}.7", "建筑卫生学分析与评价", 2, "deterministic_prose", "GBZ/T 196—2025 §10.2.3.7", (360, 580))
    add(f"{c_eng}.8", "辅助用室分析与评价", 2, "deterministic_prose", "GBZ/T 196—2025 §10.2.3.8", (280, 460))
    add(f"{c_eng}.9", "建设施工及安装调试期工程简析", 2, "deterministic_prose", "GBZ/T 196—2025 §10.2.3")
    ch += 1

    # ==================== 第 4 章 类比企业（项目）调查与分析 ====================
    c_ana = str(ch)
    add(c_ana, "类比企业（项目）调查与分析", 1, "container_only", "GBZ/T 196—2025 §10.2.4")
    add(f"{c_ana}.1", "类比项目的选择与可比性分析", 2, "deterministic_prose", "GBZ/T 196—2025 §10.2.4", (300, 500))
    add(f"{c_ana}.2", "类比企业职业卫生现场调查分析", 2, "deterministic_prose", "GBZ/T 196—2025 §10.2.4", (420, 680))
    add(f"{c_ana}.3", "类比企业工作场所职业病危害因素检测结果分析", 2, "deterministic_prose", "GBZ/T 196—2025 §10.2.4", (450, 750))
    add(f"{c_ana}.4", "类比企业职业健康监护情况、资料不确定度与类比结论", 2, "deterministic_prose", "GBZ/T 196—2025 §10.2.4", (380, 620))
    ch += 1

    # ==================== 第 5 章 职业病危害因素及危害程度分析 ====================
    c_haz = str(ch)
    add(c_haz, "职业病危害因素及危害程度分析", 1, "container_only", "GBZ/T 196—2025 §10.2.5")
    add(f"{c_haz}.1", "职业病危害因素识别", 2, "container_only", "GBZ/T 196—2025 §10.2.5.1")
    add(f"{c_haz}.1.1", "生产工艺及公用辅助过程职业病危害因素识别", 3, "llm_guided", "GBZ/T 196—2025 §10.2.5.1", (650, 1050))
    add(f"{c_haz}.1.2", "生产环境与劳动过程中的职业病危害因素识别", 3, "llm_guided", "GBZ/T 196—2025 §10.2.5.1", (360, 580))
    add(f"{c_haz}.1.3", "建设施工期及异常检维修状态职业病危害因素识别", 3, "deterministic_prose", "GBZ/T 196—2025 §10.2.5.1")
    add(f"{c_haz}.2", "职业病危害因素健康效应分析", 2, "deterministic_prose", "GBZ/T 196—2025 §10.2.5.2", (260, 440))
    add(f"{c_haz}.3", "职业接触限值", 2, "deterministic_prose", "GBZ/T 196—2025 §10.2.5.2")
    add(f"{c_haz}.4", "职业病危害程度及各岗位接触水平预测评价", 2, "llm_guided", "GBZ/T 196—2025 §10.2.5.3", (580, 920))
    ch += 1

    # ==================== 第 6 章 职业病防护设施分析与评价 ====================
    c_prot = str(ch)
    add(c_prot, "职业病防护设施分析与评价", 1, "container_only", "GBZ/T 196—2025 §10.2.6")
    add(f"{c_prot}.1", "拟采取的职业病防护设施工程分析", 2, "container_only", "GBZ/T 196—2025 §10.2.6")
    add(f"{c_prot}.1.1", "防尘与防毒通风净化工程措施分析", 3, "llm_guided", "GBZ/T 196—2025 §10.2.6", (480, 780))
    add(f"{c_prot}.1.2", "防噪声振动与防暑降温措施分析", 3, "llm_guided", "GBZ/T 196—2025 §10.2.6", (300, 500))
    add(f"{c_prot}.2", "职业病防护设施符合性与合理性评价", 2, "llm_guided", "GBZ/T 196—2025 §10.2.6", (160, 300))
    ch += 1

    # ==================== 第 7 章 应急救援措施的分析与评价 ====================
    c_emg = str(ch)
    add(c_emg, "应急救援措施的分析与评价", 1, "container_only", "GBZ/T 196—2025 §10.2.7")
    add(f"{c_emg}.1", "气体检测报警联锁、冲淋洗眼、事故通风与应急救援体系分析", 2, "llm_guided", "GBZ/T 196—2025 §10.2.7", (460, 760))
    add(f"{c_emg}.2", "应急救援措施符合性与合理性评价", 2, "deterministic_prose", "GBZ/T 196—2025 §10.2.7", (160, 300))
    ch += 1

    # ==================== 第 8 章 个人使用的职业病防护用品的分析与评价 ====================
    c_ppe = str(ch)
    add(c_ppe, "个人使用的职业病防护用品的分析与评价", 1, "container_only", "GBZ/T 196—2025 §10.2.8")
    add(f"{c_ppe}.1", "各接害岗位个体防护装备（PPE）选型与配备分析", 2, "deterministic_prose", "GBZ/T 196—2025 §10.2.8", (340, 560))
    add(f"{c_ppe}.2", "个人使用的职业病防护用品符合性评价", 2, "deterministic_prose", "GBZ/T 196—2025 §10.2.8", (160, 300))
    ch += 1

    # ==================== 第 9 章 职业卫生管理的分析与评价 ====================
    c_mgmt = str(ch)
    add(c_mgmt, "职业卫生管理的分析与评价", 1, "container_only", "GBZ/T 196—2025 §10.2.9")
    add(f"{c_mgmt}.1", "职业卫生管理组织、规章制度与警示告知符合性评价", 2, "deterministic_prose", "GBZ/T 196—2025 §10.2.9", (380, 620))
    add(f"{c_mgmt}.2", "职业健康监护计划分析与评价", 2, "deterministic_prose", "GBZ/T 196—2025 §10.2.9", (280, 460))
    add(f"{c_mgmt}.3", "职业病防治专项经费概算分析与评价", 2, "deterministic_prose", "GBZ/T 196—2025 §10.2.9", (240, 400))
    ch += 1

    # ==================== 第 10 章 职业病危害关键控制点分析 ====================
    c_ccp = str(ch)
    add(c_ccp, "职业病危害关键控制点分析", 1, "container_only", "GBZ/T 196—2025 §10.2.10")
    add(f"{c_ccp}.1", "关键控制点识别判据与针对性工程管理控制要求", 2, "llm_guided", "GBZ/T 196—2025 §10.2.10", (340, 560))
    ch += 1

    # ==================== 第 11 章 职业病防治措施的补充建议 ====================
    c_adv = str(ch)
    add(c_adv, "职业病防治措施的补充建议", 1, "container_only", "GBZ/T 196—2025 §10.2.11")
    add(f"{c_adv}.1", "职业病防护设施“三同时”后续阶段履职建议", 2, "deterministic_prose", "GBZ/T 196—2025 §10.2.11")
    add(f"{c_adv}.2", "工程防护设施与建筑卫生学深化设计补充建议", 2, "deterministic_prose", "GBZ/T 196—2025 §10.2.11", (450, 750))
    add(f"{c_adv}.3", "个体防护、职业卫生培训与工作场所警示标识建议", 2, "deterministic_prose", "GBZ/T 196—2025 §10.2.11", (320, 520))
    add(f"{c_adv}.4", "职业健康监护与工作场所日常监测管理建议", 2, "deterministic_prose", "GBZ/T 196—2025 §10.2.11")
    add(f"{c_adv}.5", "受限空间与检维修特殊作业专项防护措施建议", 2, "deterministic_prose", "GBZ/T 196—2025 §10.2.11")
    add(f"{c_adv}.6", "建设施工期施工单位与监理单位职业病防治建议", 2, "deterministic_prose", "GBZ/T 196—2025 §10.2.11")
    ch += 1

    # ==================== 第 12 章 结论与建议 ====================
    c_con = str(ch)
    add(c_con, "结论与建议", 1, "container_only", "GBZ/T 196—2025 §10.2.12")
    add(f"{c_con}.1", "建设项目职业病危害预评价分项与综合结论", 2, "deterministic_prose", "GBZ/T 196—2025 §10.2.12", (650, 1000))

    return secs
