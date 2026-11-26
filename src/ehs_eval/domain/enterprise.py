"""企业主体、工商属性与既有厂区职业卫生/安全现状模型。"""
from __future__ import annotations

from pydantic import BaseModel, Field

from ehs_eval.domain.provenance import SourceRef, TracedValue


class ManagementSystemItem(BaseModel):
    """职业卫生或安全生产管理制度/规程条目。"""

    category: str = Field(..., description="制度类别，如 '危害告知'、'日常监测'、'防护用品管理'")
    document_title: str = Field(..., description="企业实际制定的制度名称")
    is_established: bool = True
    execution_summary: str | None = None
    sources: list[SourceRef] = Field(default_factory=list)


class ExistingPlantState(BaseModel):
    """改扩建/技改项目依托的现有企业概况（新建项目标记为不适用或置空）。"""

    established_year: str | None = None
    existing_products_summary: str | None = None
    existing_headcount_total: TracedValue[int] = Field(default_factory=TracedValue.pending)
    existing_exposed_headcount: TracedValue[int] = Field(default_factory=TracedValue.pending)
    management_org_name: str | None = Field(default=None, description="现有安环/职业卫生管理机构名称")
    dedicated_staff_count: TracedValue[int] = Field(default_factory=TracedValue.pending)
    management_rules: list[ManagementSystemItem] = Field(default_factory=list)
    three_simultaneities_history: str | None = Field(
        default=None, description="历次项目职业病防护/安全设施'三同时'履行及备案历史"
    )
    occupational_disease_history: str = Field(
        default="建厂至今未发生疑似职业病、职业病及急性职业中毒事故",
        description="历年职业病或生产安全事故发生情况",
    )
    existing_issues_and_rectification: list[str] = Field(
        default_factory=list,
        description="原有项目现状评价识别出的存量问题及本次以新带老整改衔接（如某配电房照度不足）",
    )
    non_compliance_findings: list[str] = Field(
        default_factory=list,
        description="原有项目现状评价明确判定的不符合项或基本符合带缺陷项（如最小风频上风侧未满足、未签医疗救援协议、淋浴器数量或照度不足）",
    )
    retrofitting_measures: list[str] = Field(
        default_factory=list,
        description="本次改扩建/技改可研明确的真实'以新带老'工程改造措施（如取消人工装载机改行车自动取料、既有主厂房局部加固等）",
    )
    construction_mode_summary: str | None = Field(
        default=None,
        description="建设与厂房利用方式摘要（如在现有主厂房内新增生产设备并实施局部结构加固，不新建生产车间）",
    )
    relied_capacity_margins: list[str] = Field(
        default_factory=list,
        description="依托现有环保/通风设施的设计风量、已用风量与本项目新增需用风量余量核算数据",
    )
    auxiliary_rooms_summary: str | None = Field(
        default=None,
        description="现有企业浴室、更衣室、盥洗室、休息室等卫生辅助用室实际配置情况说明",
    )
    existing_equipment_summary: str | None = Field(
        default=None,
        description="现有全厂生产及公辅设备台账规模说明",
    )
    sources: list[SourceRef] = Field(default_factory=list)


class EnterpriseProfile(BaseModel):
    """用人单位/建设单位核心实体画像。"""

    company_name: TracedValue[str]
    short_name: str | None = None
    unified_social_credit_code: TracedValue[str] = Field(default_factory=TracedValue.pending)
    legal_representative: TracedValue[str] = Field(default_factory=TracedValue.pending)
    registered_capital: TracedValue[str] = Field(default_factory=TracedValue.pending)
    founded_date: TracedValue[str] = Field(default_factory=TracedValue.pending)
    investor_or_group: TracedValue[str] = Field(default_factory=TracedValue.pending)
    registered_address: TracedValue[str] = Field(default_factory=TracedValue.pending)
    plant_location: TracedValue[str] = Field(default_factory=TracedValue.pending)
    industry_code: TracedValue[str] = Field(
        default_factory=TracedValue.pending, description="国民经济行业代码，如 C2651"
    )
    industry_name: TracedValue[str] = Field(
        default_factory=TracedValue.pending, description="国民经济行业名称"
    )
    risk_level: TracedValue[str] = Field(
        default_factory=TracedValue.pending, description="职业病危害风险分类：严重 / 较重 / 一般"
    )
    construction_mode_summary: str | None = Field(
        default=None,
        description="项目厂房建设与利用方式说明（如租赁现有已建工业厂房实施设备安装，不涉及新建土建厂房）",
    )
    auxiliary_rooms_note: str | None = Field(
        default=None,
        description="厂区卫生辅助用室配置现状及待增设项客观说明（如未设员工浴室需增设）",
    )
    existing_plant: ExistingPlantState | None = Field(
        default=None, description="改扩建/技改项目必填；纯新建项目为 None"
    )
