"""工程核心实体模型：项目性质、选址与环境、建构筑物、产品方案、物料与SDS、工艺工序、设备、公辅工程。

本模块完全独立于报告文种，同时覆盖职业卫生评价（挥发性/粉尘/温压/密闭性）与安全评价（火灾危险性类别/耐火等级/闪点/爆炸极限/最大储量）所需工程字段。
"""
from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, Field

from ehs_eval.domain.provenance import SourceRef, TracedValue


class ProjectNature(StrEnum):
    """建设项目性质（GBZ/T 196—2025 §10.2.3.1 b）。"""

    NEW = "新建"
    EXPANSION = "扩建"
    RECONSTRUCTION = "改建"
    TECH_UPGRADE = "技术改造"
    TECH_INTRO = "技术引进"
    EXISTING_OPERATION = "现有正常生产"  # 专供现状评价报告使用

    @property
    def requires_existing_plant(self) -> bool:
        return self in (
            ProjectNature.EXPANSION,
            ProjectNature.RECONSTRUCTION,
            ProjectNature.TECH_UPGRADE,
            ProjectNature.TECH_INTRO,
        )


class AssetChangeKind(StrEnum):
    """设备或建构筑物在改扩建项目中的权属变化状态。"""

    NEWLY_BUILT = "新建/新购"
    RELIED_EXISTING = "利旧/依托现有"
    RETROFITTED = "改造升级"
    PHASED_OUT = "淘汰拆除"


class EntityScopeRole(StrEnum):
    """实体在本次改扩建/技改评价中的范围角色（用于严格隔离全厂存量背景与本次评价边界）。"""

    IN_PROJECT_SCOPE = "本次评价范围"
    RELIED_EXISTING = "依托现有"
    PLANT_BACKGROUND = "全厂存量背景"


class PhysicalState(StrEnum):
    """物料物理状态（直接决定逸散形态：气体/蒸气 vs 气溶胶/粉尘）。"""

    GAS = "气体"
    LIQUID = "液体"
    SOLID_POWDER = "固态粉体/颗粒"
    SOLID_BULK = "固态块状/片状"
    PASTE_SLURRY = "膏状/浆料"
    UNKNOWN = "未知"


class EnclosureLevel(StrEnum):
    """工艺与设备密闭化、自动化等级。"""

    FULL_CLOSED_DCS = "全密闭自动化(DCS/PLC管道输送)"
    SEMI_CLOSED_LOCAL_EXHAUST = "半密闭配局部排风"
    MANUAL_INTERMITTENT = "间歇人工投料/取样/包装"
    OPEN_OPERATION = "敞口作业"
    UNKNOWN = "待核实"


class SiteEnvironment(BaseModel):
    """选址、四至周边环境及自然气象参数（支撑选址合规与风向布局分析）。"""

    east_adjacent: str | None = None
    south_adjacent: str | None = None
    west_adjacent: str | None = None
    north_adjacent: str | None = None
    sensitive_targets_500m: str | None = Field(
        default=None, description="周边500m内居民区、学校、医院、水源保护区等敏感目标情况"
    )
    spatial_layout_notes: list[str] = Field(
        default_factory=list,
        description="从总平面图或工程描述提取的厂区建构筑物相对方位、分区排布与间距实证说明",
    )
    is_natural_focus_area: bool | None = Field(default=False, description="是否位于自然疫源地")
    dominant_wind_direction: TracedValue[str] = Field(default_factory=TracedValue.pending)
    min_freq_wind_direction: TracedValue[str] = Field(default_factory=TracedValue.pending)
    annual_avg_wind_speed_m_s: TracedValue[float] = Field(default_factory=TracedValue.pending)
    annual_avg_temp_c: TracedValue[float] = Field(default_factory=TracedValue.pending)
    summer_vent_design_temp_c: TracedValue[float] = Field(default_factory=TracedValue.pending)
    winter_vent_design_temp_c: TracedValue[float] = Field(default_factory=TracedValue.pending)
    annual_avg_humidity_pct: TracedValue[float] = Field(default_factory=TracedValue.pending)
    sources: list[SourceRef] = Field(default_factory=list)


class BuildingFacility(BaseModel):
    """建（构）筑物及功能分区条目（同时支撑建筑卫生学 GBZ 1 与防火间距 GB 50016）。"""

    building_id: str
    name: str
    functional_zone: str = Field(default="生产区", description="生产区 / 仓储罐区 / 公辅区 / 行政办公区")
    change_kind: AssetChangeKind = AssetChangeKind.NEWLY_BUILT
    scope_role: EntityScopeRole = Field(default=EntityScopeRole.IN_PROJECT_SCOPE, description="本次评价范围 / 依托现有 / 全厂存量背景")
    structure_type: str | None = Field(default=None, description="框架 / 钢结构 / 排架 / 钢筋混凝土")
    floors: int | str | None = None
    height_m: float | None = None
    footprint_area_m2: float | None = Field(default=None, ge=0)
    gross_floor_area_m2: float | None = Field(default=None, ge=0)
    fire_hazard_class: str | None = Field(default=None, description="火灾危险性类别：甲/乙/丙/丁/戊类")
    fire_resistance_grade: str | None = Field(default=None, description="耐火等级：一级/二级/三级")
    layout_by_floor: str | None = Field(default=None, description="各层主要布置装置或功能间说明")
    ventilation_and_lighting: str | None = Field(default=None, description="自然采光与全面/屋顶通风配置")
    sources: list[SourceRef] = Field(default_factory=list)


class ProductItem(BaseModel):
    """产品、副产品或中间品产能方案。"""

    name: str
    specification: str | None = None
    capacity_before: float | None = Field(default=None, description="改扩建前产能")
    capacity_delta: float | None = Field(default=None, description="本次新增或核减产能")
    capacity_after: float | None = Field(default=None, description="建成后全厂产能")
    unit: str = Field(default="t/a")
    packaging_and_storage: str | None = None
    sources: list[SourceRef] = Field(default_factory=list)


class MaterialItem(BaseModel):
    """原辅材料、催化剂、溶剂、公辅药剂及对应理化/毒理/燃爆属性。"""

    material_id: str
    name: str = Field(..., description="物料名称（企业原始台账名称）")
    canonical_chemical_names: list[str] = Field(
        default_factory=list, description="拆解出的规范化学组分名（用于精确匹配 OEL/GHS，混合物可多项）"
    )
    cas_numbers: list[str] = Field(default_factory=list)
    role: str = Field(default="原辅料", description="原料 / 辅料 / 催化剂 / 溶剂 / 中间体 / 公辅药剂 / 三废产物")
    physical_state: PhysicalState = PhysicalState.UNKNOWN
    composition_pct: str | None = Field(default=None, description="有效组分及含量，如 '苯乙烯≥99.5%'")
    annual_usage: TracedValue[float] = Field(default_factory=TracedValue.pending)
    max_storage_amount: TracedValue[float] = Field(
        default_factory=TracedValue.pending, description="最大现场在线/储存量（支撑安评重大危险源辨识）"
    )
    packaging_and_transport: str | None = Field(default=None, description="槽车管道 / 吨桶 / 25kg袋装等")
    storage_location: str | None = None
    storage_building_id: str | None = Field(default=None, description="显式绑定的储存建（构）筑物或罐区 ID")
    is_lab_reagent_only: bool = Field(default=False, description="是否仅为化验室/质检室瓶装小用量试剂")
    scope_role: EntityScopeRole = Field(default=EntityScopeRole.IN_PROJECT_SCOPE, description="本次评价范围 / 依托现有 / 全厂存量背景")
    used_in_units: list[str] = Field(default_factory=list, description="使用该物料的评价单元或工序ID")
    # 理化与安全特性（可由 SDS 提取或知识库回填）
    boiling_point_c: float | None = None
    flash_point_c: float | None = None
    explosion_limit_pct: str | None = None
    volatility_note: str | None = None
    sources: list[SourceRef] = Field(default_factory=list)


class EquipmentAsset(BaseModel):
    """主要生产及公用辅助设备台账条目。"""

    equipment_id: str
    unit_id: str | None = Field(default=None, description="归属评价单元ID")
    building_id: str | None = Field(default=None, description="显式绑定的所属建（构）筑物 ID")
    scope_role: EntityScopeRole = Field(default=EntityScopeRole.IN_PROJECT_SCOPE, description="本次评价范围 / 依托现有 / 全厂存量背景")
    workshop_or_line: str | None = None
    tag_no: str | None = Field(default=None, description="设备位号，如 R-101")
    name: str
    specification: str | None = None
    construction_material: str | None = Field(default=None, description="材质，如 316L不锈钢 / 碳钢衬氟")
    quantity_total: int = Field(default=1, ge=0)
    change_kind: AssetChangeKind = AssetChangeKind.NEWLY_BUILT
    operating_temp_c: str | None = Field(default=None, description="操作温度范围，如 '190~240℃'")
    operating_pressure_mpa: str | None = Field(default=None, description="操作压力，如 '常压' 或 '0.6 MPa'")
    enclosure_level: EnclosureLevel = EnclosureLevel.UNKNOWN
    involved_media: list[str] = Field(default_factory=list, description="设备内涉及物料/介质")
    noise_or_physical_note: str | None = Field(default=None, description="高噪声/高温/辐射源强特征")
    is_special_equipment: bool = Field(
        default=False, description="是否属特种设备（压力容器/压力管道/锅炉/起重机械，打通安评）"
    )
    sources: list[SourceRef] = Field(default_factory=list)


class ProcessStep(BaseModel):
    """工艺流程中的单个工序节点（打通『工序 × 设备 × 物料 × 操作方式 → 危害因素』因果链的核心！）。"""

    step_id: str
    seq_no: int = Field(ge=1)
    name: str = Field(..., description="工序名称，如 '投料升温'、'缩聚反应'、'兑稀过滤'、'灌装包装'")
    description: str = Field(..., description="工艺操作过程与反应原理简述")
    reaction_equation_or_mechanism: str | None = None
    operating_conditions: str | None = Field(default=None, description="关键温压/真空/搅拌转速条件")
    equipment_names: list[str] = Field(default_factory=list)
    input_materials: list[str] = Field(default_factory=list)
    intermediate_or_byproducts: list[str] = Field(
        default_factory=list, description="反应生成物、裂解气或副产物（防漏识非原料类危害如一氧化碳/氟化氢）"
    )
    worker_operation_mode: str | None = Field(
        default=None, description="DCS远程监控 / 人工拆袋投料 / 密闭泵送巡检 / 取样化验 / 自动灌装封口"
    )
    enclosure_level: EnclosureLevel = EnclosureLevel.UNKNOWN
    building_id: str | None = Field(default=None, description="显式绑定的所属车间/建筑物 ID")
    exhaust_stack_id: str | None = Field(default=None, description="显式绑定的排放排气筒编号，如 DA011")
    pressure_regime: str | None = Field(default=None, description="工序分阶段压力状态，如 抽真空反应/氮气破真空出料微正压")
    feeding_mode: str | None = Field(default=None, description="物料投加方式，如 铁桶人工开盖电子秤称量/密闭泵送")
    cleaning_params: str | None = Field(default=None, description="设备/釜清洗介质单次用量与更换周期")
    explicit_hazards_from_source: list[str] = Field(
        default_factory=list, description="原始资料已明示的本工序危害因素（将与确定性引擎推导结果交叉复核）"
    )
    sources: list[SourceRef] = Field(default_factory=list)


class ProcessLine(BaseModel):
    """一条完整生产工艺线（如『不饱和聚酯树脂生产线』、『无水氟化氢装置』）。"""

    line_id: str
    unit_id: str | None = None
    building_ids: list[str] = Field(default_factory=list, description="该工艺线实际布置所在的建（构）筑物 ID 列表")
    scope_role: EntityScopeRole = Field(default=EntityScopeRole.IN_PROJECT_SCOPE, description="本次评价范围 / 依托现有 / 全厂存量背景")
    name: str
    process_overview: str
    steps: list[ProcessStep] = Field(default_factory=list)
    sources: list[SourceRef] = Field(default_factory=list)


class PublicUtilityItem(BaseModel):
    """公用及辅助工程子系统（给排水/供配电/供热锅炉/制冷空压/制氮/RTO焚烧/污水站/危废库）。"""

    utility_id: str
    system_type: str = Field(..., description="如 '供配电'、'供热(导热油锅炉)'、'空压制氮'、'废气RTO焚烧'")
    description: str
    change_kind: AssetChangeKind = AssetChangeKind.RELIED_EXISTING
    key_parameters: str | None = Field(default=None, description="装机容量/蒸发量/风量/处理能力等关键参数")
    involved_chemicals_or_fuels: list[str] = Field(
        default_factory=list, description="涉及燃料或药剂（如天然气、酸碱药剂、导热油、蓄电池硫酸）"
    )
    sources: list[SourceRef] = Field(default_factory=list)
