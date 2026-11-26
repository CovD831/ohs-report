"""劳动组织、岗位暴露时空、职业病/安全防护设施、个体防护装备(PPE)、应急救援与辅助用室模型。"""
from __future__ import annotations

from pydantic import BaseModel, Field

from ehs_eval.domain.engineering import AssetChangeKind, EntityScopeRole
from ehs_eval.domain.provenance import SourceRef


class WorkShift(BaseModel):
    """生产班制与工作时间制度（直接决定 OEL 折算系数与等效声级 LEX,8h / LEX,40h 计算）。"""

    shift_id: str
    name: str = Field(..., description="如 '四班三倒'、'三班两倒'、'常白班'")
    hours_per_shift: float = Field(default=8.0, gt=0, le=24)
    shifts_per_day: int = Field(default=1, ge=1, le=4)
    days_per_week: float = Field(default=5.0, gt=0, le=7)
    hours_per_week: float = Field(default=40.0, gt=0, le=168)
    annual_work_days: int | None = Field(default=None, ge=1, le=366)
    sources: list[SourceRef] = Field(default_factory=list)


class WorkforcePost(BaseModel):
    """具体作业岗位定员及暴露时空台账（支撑『单元×工序×岗位×接触方式×人数×时间』核心矩阵）。"""

    post_id: str
    unit_id: str = Field(..., description="所属评价单元ID")
    scope_role: EntityScopeRole = Field(default=EntityScopeRole.IN_PROJECT_SCOPE, description="本次评价范围 / 依托现有 / 全厂存量背景")
    department_or_workshop: str = Field(..., description="所属部门/车间/课室")
    post_name: str = Field(..., description="岗位/工种名称，如 '反应班操作工'、'分析化验员'、'修护电工'")
    headcount_total: int = Field(..., ge=0, description="该岗位总人数")
    headcount_female: int | None = Field(default=None, ge=0, description="其中女工人数")
    is_outsourced: bool = Field(default=False, description="是否为外委/劳务派遣岗位")
    shift_name: str | None = Field(default=None, description="执行班制名称")
    work_locations: list[str] = Field(default_factory=list, description="主要作业场所/巡检点位")
    involved_steps: list[str] = Field(default_factory=list, description="参与的工序名称列表")
    operation_mode: str | None = Field(default=None, description="作业方式，如 '计量、投料、巡检'")
    exposure_duration_desc: str | None = Field(
        default=None, description="单班接触时长或频次描述，如 '每班累计2h'、'巡检每2h一次每次15min'"
    )
    exposure_hours_per_shift: float | None = Field(default=None, ge=0, le=24)
    declared_hazards: list[str] = Field(
        default_factory=list, description="原始台账声明的接触危害因素列表"
    )
    sources: list[SourceRef] = Field(default_factory=list)


class ProtectionFacility(BaseModel):
    """工程防护设施配置条目（防尘、防毒、通风排毒、防噪减振、防暑隔热、防辐射、防爆泄压）。"""

    facility_id: str
    unit_id: str | None = None
    building_id: str | None = Field(default=None, description="显式绑定的所属建（构）筑物 ID（严防仓库风机误归主厂房）")
    exhaust_stack_id: str | None = Field(default=None, description="显式绑定的排气筒编号，如 DA001/DA011")
    scope_role: EntityScopeRole = Field(default=EntityScopeRole.IN_PROJECT_SCOPE, description="本次评价范围 / 依托现有 / 全厂存量背景")
    category: str = Field(..., description="防毒通风 / 防尘除尘 / 防噪减振 / 防暑降温 / 事故通风 / 防火防爆")
    name: str = Field(..., description="设施名称，如 '投料口伞形局部排风罩+活性炭吸附+RTO'")
    served_locations_or_equipment: str = Field(..., description="服务车间、工序或设备位号")
    target_hazards: list[str] = Field(default_factory=list)
    technical_params: str | None = Field(
        default=None, description="设计或实测技术参数（风量 m³/h、控制风速 m/s、换气次数 次/h、降噪量 dB）"
    )
    quantity: int | str | None = None
    change_kind: AssetChangeKind = AssetChangeKind.NEWLY_BUILT
    measured_performance: str | None = Field(
        default=None, description="类比实测或现状实测运行效果（如 '实测罩口风速 0.65 m/s，运行正常'）"
    )
    sources: list[SourceRef] = Field(default_factory=list)


class PPEConfig(BaseModel):
    """个体防护用品（PPE）配备计划或现状核查条目。"""

    unit_id: str | None = None
    workshop_or_post: str = Field(..., description="配备车间或岗位")
    target_hazards: list[str] = Field(default_factory=list)
    ppe_category: str | None = Field(default=None, description="呼吸防护 / 听力防护 / 眼面防护 / 躯体手足防护")
    item_name: str = Field(..., description="防护用品名称，如 '自吸过滤式防毒半面罩'")
    model_or_spec: str | None = Field(
        default=None, description="型号规格或过滤等级，如 '3M 6200 + 6001有机蒸气滤毒盒'、'SNR 29dB耳塞'"
    )
    standard_code: str | None = None
    issue_quantity_and_cycle: str | None = Field(default=None, description="配发数量与更换周期")
    sources: list[SourceRef] = Field(default_factory=list)


class EmergencyConfig(BaseModel):
    """应急救援设施、有毒/可燃气体报警仪、冲淋洗眼器与急救物资配置条目。"""

    category: str = Field(
        ..., description="有毒可燃气体报警 / 冲淋洗眼器 / 事故排风联锁 / 呼吸与防化救援装备 / 急救药箱 / 应急预案"
    )
    item_name: str
    location: str | None = None
    specification_or_medium: str | None = Field(
        default=None, description="探测气体介质、报警设定值、服务半径或装备规格"
    )
    quantity: int | str | None = None
    interlock_note: str | None = Field(default=None, description="声光报警及与事故风机联锁说明")
    change_kind: AssetChangeKind = AssetChangeKind.RELIED_EXISTING
    sources: list[SourceRef] = Field(default_factory=list)


class AuxiliaryFacility(BaseModel):
    """辅助用室配置（按 GBZ 1 车间卫生特征 1~4 级核查浴室、更衣室、盥洗室、厕所、休息室）。"""

    workshop_or_zone: str
    hygiene_feature_grade: str | None = Field(default=None, description="车间卫生特征分级：1级 / 2级 / 3级 / 4级")
    room_type: str = Field(..., description="浴室 / 存衣更衣室 / 盥洗室 / 厕所 / 休息室 / 妇女卫生室 / 食堂")
    location_and_layout: str | None = None
    capacity_or_quantity: str | None = None
    change_kind: AssetChangeKind = AssetChangeKind.RELIED_EXISTING
    sources: list[SourceRef] = Field(default_factory=list)
