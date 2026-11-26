"""职业病危害检测数据、类比工程可比性画像与职业健康监护结果模型。

关键解耦设计：
通过 `DatasetRole` 区分「类比项目检测（预评价核心）」、「现有厂区基线检测」、「本项目现场实测（现状/控效评价核心）」
与「历年日常定期检测（现状评价 3 年动态追踪）」，使预评价与现状评价共享完全一致的测量与限值判定算子。
"""
from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, Field

from ehs_eval.domain.provenance import SourceRef, TracedValue


class DatasetRole(StrEnum):
    """监测或体检数据集在评价报告中的证据角色。"""

    ANALOGOUS_PROJECT = "analogous_project"          # 类比企业/项目检测（预评价核心依据）
    EXISTING_PLANT_BASELINE = "existing_baseline"    # 本企业原有项目现状检测（改扩建背景依据）
    CURRENT_SITE_MEASUREMENT = "current_site"        # 本项目现场采样实测（现状评价/控效评价核心依据）
    HISTORICAL_ROUTINE_3Y = "historical_routine_3y"  # 近3年日常定期检测（现状评价趋势依据）


class AnalogousBenchmark(BaseModel):
    """预评价类比企业/项目概况与多维可比性对照原始事实。"""

    analogous_company_name: TracedValue[str]
    analogous_project_name: TracedValue[str] = Field(default_factory=TracedValue.pending)
    relation_to_target: str = Field(
        default="本企业原有同类生产装置", description="如 '本企业一车间同工艺产线' 或 '同地区同行业外部企业'"
    )
    testing_agency: str | None = None
    testing_report_code: str | None = None
    testing_date: str | None = None
    # 可比性对照核心维度（无数据时保持 None，严禁拿检测行数充当原料数或人数！）
    location_and_climate: str | None = None
    products_and_scale: str | None = None
    raw_materials_summary: str | None = None
    process_and_equipment_summary: str | None = None
    automation_and_enclosure: str | None = None
    workforce_and_shifts: str | None = None
    protection_facilities_summary: str | None = None
    emergency_facilities_summary: str | None = None
    occupational_mgmt_summary: str | None = None
    workday_survey_rows: list[list[str]] = Field(
        default_factory=list,
        description="类比企业真实工作日写实表行（[序号, 车间/区域, 岗位/工种, 人数, 班制, 作业内容与方式, 接触危害因素, 接触时间/频次, 体力劳动强度]）",
    )
    analogous_hazards_text: str | None = Field(
        default=None,
        description="类比企业自身特征危害因素及实测区间说明",
    )
    emergency_and_vent_summary: str | None = Field(
        default=None,
        description="类比企业洗眼器、SCBA呼吸器及车间实配风机风量等客观调查摘要",
    )
    sources: list[SourceRef] = Field(default_factory=list)


class MonitoringRecord(BaseModel):
    """单条工作场所化学毒物、粉尘或物理因素检测结果记录。"""

    record_id: str
    unit_name: str | None = None
    workshop_or_area: str
    sampling_point: str | None = None
    post_name: str
    sampling_date: str | None = Field(default=None, description="采样/测量日期")
    factor_name_raw: str = Field(..., description="报告原始记录的危害因素名称")
    factor_name_canonical: str | None = Field(default=None, description="对齐标准库后的规范危害因素名称")
    free_sio2_pct: float | None = Field(
        default=None, ge=0, le=100, description="若为粉尘，对应的游离二氧化硅质量分数(%)"
    )
    exposure_hours_per_day: float | None = Field(default=None, ge=0, le=24)
    exposure_time_rate_pct: float | None = Field(
        default=None, ge=0, le=100, description="高温作业接触时间率(%)"
    )
    laeq_text: str | None = Field(
        default=None, description="噪声场所实测等效声级 LAeq,T 读数或均值说明"
    )
    sample_count: int | None = Field(default=None, ge=1)
    metric_type: str = Field(
        default="C-TWA", description="测量指标类型：C-TWA / C-STEL / MAC / LEX,8h / LEX,40h / WBGT / 电场强度"
    )
    raw_result_text: str = Field(..., description="原始结果字符串，如 '<0.3'、'1.2~3.5'、'81.4'")
    numeric_max: float | None = Field(
        default=None, description="用于与限值比对的最大检出数值；若低于检出限则为检出限阈值"
    )
    is_below_lod: bool = Field(default=False, description="是否小于检出限 (<LOD)")
    unit: str = Field(default="mg/m³", description="如 'mg/m³'、'dB(A)'、'℃'、'kV/m'")
    source_judgment: str | None = Field(default=None, description="原检测报告给出的合格/超标判定")
    sources: list[SourceRef] = Field(default_factory=list)


class MonitoringDataset(BaseModel):
    """一组完整来源的检测数据集。"""

    dataset_id: str
    role: DatasetRole
    title: str
    testing_agency: str | None = None
    report_code: str | None = None
    test_dates: str | None = None
    records: list[MonitoringRecord] = Field(default_factory=list)
    sources: list[SourceRef] = Field(default_factory=list)


class HealthExamFactorGroup(BaseModel):
    """按岗位或危害因素分组的体检统计明细。"""

    exam_category: str = Field(default="在岗期间", description="上岗前 / 在岗期间 / 离岗时")
    target_factors: str
    planned_count: int | None = Field(default=None, ge=0)
    examined_count: int = Field(..., ge=0)
    suspected_disease_count: int = Field(default=0, ge=0)
    contraindication_count: int = Field(default=0, ge=0)
    reexam_or_abnormal_note: str | None = None


class HealthExamSummary(BaseModel):
    """职业健康检查汇总结果（支持类比体检报告与现状评价历年体检报告）。"""

    exam_id: str
    role: DatasetRole = DatasetRole.ANALOGOUS_PROJECT
    medical_institution: str | None = None
    report_code: str | None = None
    exam_year_or_date: str | None = None
    total_planned: int | None = Field(default=None, ge=0)
    total_examined: int = Field(..., ge=0)
    suspected_occupational_disease_count: int = Field(default=0, ge=0)
    contraindication_count: int = Field(default=0, ge=0)
    disposition_note: str | None = Field(
        default=None, description="复查、职业禁忌证调离岗位及随访处置闭环说明"
    )
    groups: list[HealthExamFactorGroup] = Field(default_factory=list)
    sources: list[SourceRef] = Field(default_factory=list)
