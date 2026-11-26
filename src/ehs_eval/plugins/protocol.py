"""多报告文种插件协议与确定性章节判定卡契约 (ReportPlugin Protocol)。

核心架构角色：
`CanonicalProjectGraph` (报告无关底座) + `StandardsRepository` (权威标准库)
    ──[ ReportPlugin (如 OHSPreEvalPlugin / OHSStatusEvalPlugin / SafetyPreEvalPlugin) ]──▶
`SectionPlan` (动态章节树 + 确定性标准表格 + 结构化 EngineeringVerdictCard 判定卡)
    ──[ Authoring & Audit Gate ]──▶
最终规范报告 (.docx) + 《企业待补充资料清单》 + 《全链路溯源审计档案》
"""
from __future__ import annotations

from enum import StrEnum
from typing import Protocol

from pydantic import BaseModel, Field

from ehs_eval.domain.project_graph import CanonicalProjectGraph
from ehs_eval.domain.provenance import SourceRef
from ehs_eval.knowledge.repository import StandardsRepository


class ReportKind(StrEnum):
    """系统支持及预留扩展的报告品种。"""

    OHS_PRE_EVAL = "ohs_pre_eval"            # 建设项目职业病危害预评价报告 (GBZ/T 196—2025)
    OHS_CONTROL_EVAL = "ohs_control_eval"    # 建设项目职业病危害控制效果评价报告 (GBZ/T 197)
    OHS_STATUS_EVAL = "ohs_status_eval"      # 用人单位职业病危害现状评价报告
    SAFETY_PRE_EVAL = "safety_pre_eval"      # 建设项目安全预评价报告 (AQ 8001 / AQ 8002)
    SAFETY_STATUS_EVAL = "safety_status_eval"  # 安全现状评价报告 (AQ 8001 / AQ 8003)


class VerdictConclusion(StrEnum):
    """确定性工程与法规合规判定结论枚举（严禁大模型自由更改结论方向！）。"""

    COMPLIANT = "符合"                        # 实测或设计参数明确满足标准条款
    EXPECTED_COMPLIANT = "预期符合"            # 预评价中基于类比与拟采取措施预测符合
    BASICALLY_COMPLIANT = "基本符合"           # 个别次要项待完善，主体满足要求
    NON_COMPLIANT = "不符合"                  # 超标或违反强制性条款，须提整改/补充设计措施
    INSUFFICIENT_DATA = "须在职业病防护设施设计专篇阶段核实确定"  # 可研阶段施工图参数待深化，进入补充清单
    NOT_APPLICABLE = "不适用"


class ReportTableData(BaseModel):
    """由确定性引擎生成的规范报告表格（不经 LLM 拼表，100% 保证行列与合计准确）。"""

    table_id: str
    section_code: str
    table_number: str = Field(..., description="连续编排的规范表号，如 '表3.4-1'")
    title: str
    headers: list[list[str]] = Field(
        ..., description="支持单层或双层表头（外层列表为表头行，内层为列标题）"
    )
    rows: list[list[str]] = Field(default_factory=list)
    footnote: str | None = None
    prefer_landscape: bool = Field(
        default=False, description="列数较多或字段密集的宽表是否自动切换 A4 横向分节排版"
    )
    sources: list[SourceRef] = Field(default_factory=list)
    data_origin: str = Field(
        default="deterministic_derived",
        description="数据来源分类：source_extracted | kb_matched | deterministic_derived | template_fallback",
    )
    origin_label: str = Field(
        default="确定性推导",
        description="面向评审界面的数据来源中文标签：原件提取 / 标准库匹配 / 确定性推导 / 工程参考模板",
    )


class EngineeringVerdictCard(BaseModel):
    """由 L3 确定性专业算子生成、喂给 L4 强模型撰写器的『工程判定卡』。

    撰写器只能基于本判定卡中的 `locked_numbers`、`standard_citations` 和 `conclusion` 组织工程分析语言，
    不得擅自修改判定方向、增删数字或引用未登记标准。
    """

    card_id: str
    section_code: str
    topic: str
    conclusion: VerdictConclusion
    engineering_facts: list[str] = Field(
        default_factory=list, description="已核实的工艺、设备、物料、空间或检测事实摘要"
    )
    locked_numbers: dict[str, str] = Field(
        default_factory=dict, description="本节锁定的受控数值字典（键为语义名，值为带单位字符串）"
    )
    standard_citations: list[str] = Field(
        default_factory=list, description="经现行有效性核验的标准全称及条款号列表"
    )
    required_recommendations: list[str] = Field(
        default_factory=list, description="若存在风险或缺失，必须在补充措施节闭环提出的工程建议"
    )
    sources: list[SourceRef] = Field(default_factory=list)


class SectionDefinition(BaseModel):
    """报告章节节点定义（支持按项目性质与产线数量动态展开三级子节）。"""

    section_code: str = Field(..., description="如 '1'、'1.1'、'3.5.1'")
    title: str
    level: int = Field(ge=1, le=4)
    authoring_mode: str = Field(
        default="llm_guided",
        pattern="^(deterministic_prose|llm_guided|container_only)$",
        description="成文方式：纯模板确定性装配 / 判定卡引导强模型撰写 / 仅章标题容器",
    )
    standard_basis_clause: str | None = Field(
        default=None, description="对应导则条款号，如 'GBZ/T 196—2025 §10.2.3.5'"
    )
    target_chars_range: tuple[int, int] = Field(
        default=(260, 480),
        description="对标真实备案稿长短分化节奏的目标字数区间（检查表导语精炼、核心工艺与管理详写）",
    )
    render_flowchart: str | None = Field(
        default=None,
        description="可选挂载公文程序框图类型：eval_procedure / qc_procedure",
    )


class ReportEvaluationBundle(BaseModel):
    """某报告插件对 `CanonicalProjectGraph` 执行完确定性计算后的全套输出包。"""

    report_kind: ReportKind
    guide_standard: str
    sections: list[SectionDefinition]
    tables: list[ReportTableData]
    verdict_cards: list[EngineeringVerdictCard]


class ReportPlugin(Protocol):
    """报告类型插件统一协议。"""

    report_kind: ReportKind
    guide_standard: str

    def build_section_tree(self, graph: CanonicalProjectGraph) -> list[SectionDefinition]:
        """根据项目特征（如新建 vs 改扩建、产线数量）生成适用的规范章节树。"""
        ...

    def evaluate(
        self, graph: CanonicalProjectGraph, kb: StandardsRepository
    ) -> ReportEvaluationBundle:
        """运行确定性专业算子，产出全部规范表格与章节判定卡。"""
        ...
