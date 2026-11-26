"""统一企业与工程数字底座聚合根 (CanonicalProjectGraph — SSOT)。

核心能力：
1. 汇聚一个建设项目/用人单位的全量结构化工程事实与证据锚点，完全独立于具体报告章节。
2. 内置确定性图谱自洽审计 (`audit_integrity`)：
   - 核查评价单元与岗位、产线、设备的归属引用是否全部闭合（防止出现孤儿岗位或遗漏单元）；
   - 核查项目总定员与各岗位定员加和是否自洽（彻底消灭“正文写63人、表里加起来48人”）；
   - 统计核心溯源字段覆盖率与结构化信息缺口清单。
"""
from __future__ import annotations

from pydantic import BaseModel, Field

from ehs_eval.domain.engineering import (
    BuildingFacility,
    EquipmentAsset,
    MaterialItem,
    ProcessLine,
    ProductItem,
    ProjectNature,
    PublicUtilityItem,
    SiteEnvironment,
)
from ehs_eval.domain.enterprise import EnterpriseProfile
from ehs_eval.domain.monitoring import AnalogousBenchmark, HealthExamSummary, MonitoringDataset
from ehs_eval.domain.provenance import InformationGap, SourceDocumentManifest, SourceRef, TracedValue
from ehs_eval.domain.workforce_controls import (
    AuxiliaryFacility,
    EmergencyConfig,
    PPEConfig,
    ProtectionFacility,
    WorkforcePost,
    WorkShift,
)


class EvaluationUnit(BaseModel):
    """评价单元定义（连接物理建筑空间、工艺装置与作业岗位的顶层索引容器）。"""

    unit_id: str = Field(..., description="规范单元ID，如 'U01_RESIN_PROD'")
    seq_no: int = Field(ge=1)
    name: str = Field(..., description="评价单元标准名称，如 '生产车间（不饱和聚酯树脂装置）'")
    unit_category: str = Field(default="主体生产单元", description="主体生产单元 / 储运单元 / 公用辅助单元")
    included_buildings: list[str] = Field(default_factory=list)
    included_subsystems: list[str] = Field(default_factory=list)
    is_in_scope: bool = Field(default=True, description="是否纳入本次评价范围")
    exclusion_or_boundary_note: str | None = Field(
        default=None, description="若不纳入或依托现有外网（如市政天然气管道），须显式说明边界理由"
    )
    sources: list[SourceRef] = Field(default_factory=list)


class IntegrityIssue(BaseModel):
    """底座图谱自洽性核查告警项。"""

    code: str
    severity: str = Field(pattern="^(error|warning)$")
    message: str
    related_ids: list[str] = Field(default_factory=list)


class IntegrityAuditReport(BaseModel):
    """底座图谱完整性与守恒审计结果。"""

    is_clean: bool
    issues: list[IntegrityIssue] = Field(default_factory=list)
    declared_headcount: int | None = None
    summed_post_headcount: int = 0
    in_scope_unit_count: int = 0
    covered_unit_count: int = 0
    gap_count: int = 0


class CanonicalProjectGraph(BaseModel):
    """跨报告类型复用的企业与工程数字底座聚合根 (SSOT)。"""

    project_id: str
    project_title: TracedValue[str]
    project_nature: ProjectNature
    approval_doc_code: TracedValue[str] = Field(default_factory=TracedValue.pending)
    total_investment_wan: TracedValue[float] = Field(
        default_factory=TracedValue.pending, description="工程项目总投资（万元）"
    )
    ehs_investment_wan: TracedValue[float] = Field(
        default_factory=TracedValue.pending, description="职业病防治/安全设施专项经费概算（万元）"
    )
    land_area_m2: TracedValue[float] = Field(default_factory=TracedValue.pending)
    gross_floor_area_m2: TracedValue[float] = Field(default_factory=TracedValue.pending)
    project_headcount_total: TracedValue[int] = Field(
        default_factory=TracedValue.pending, description="本项目拟新增或核定总定员（人）"
    )
    project_headcount_female: TracedValue[int] = Field(default_factory=TracedValue.pending)
    construction_period_desc: TracedValue[str] = Field(default_factory=TracedValue.pending)

    enterprise: EnterpriseProfile
    site_env: SiteEnvironment = Field(default_factory=SiteEnvironment)
    evaluation_units: list[EvaluationUnit] = Field(default_factory=list)

    products: list[ProductItem] = Field(default_factory=list)
    buildings: list[BuildingFacility] = Field(default_factory=list)
    process_lines: list[ProcessLine] = Field(default_factory=list)
    equipment: list[EquipmentAsset] = Field(default_factory=list)
    materials: list[MaterialItem] = Field(default_factory=list)
    utilities: list[PublicUtilityItem] = Field(default_factory=list)

    work_shifts: list[WorkShift] = Field(default_factory=list)
    workforce_posts: list[WorkforcePost] = Field(default_factory=list)

    protection_facilities: list[ProtectionFacility] = Field(default_factory=list)
    ppe_configs: list[PPEConfig] = Field(default_factory=list)
    emergency_configs: list[EmergencyConfig] = Field(default_factory=list)
    auxiliary_facilities: list[AuxiliaryFacility] = Field(default_factory=list)

    analogous_benchmark: AnalogousBenchmark | None = None
    monitoring_datasets: list[MonitoringDataset] = Field(default_factory=list)
    health_exams: list[HealthExamSummary] = Field(default_factory=list)

    source_documents: list[SourceDocumentManifest] = Field(default_factory=list)
    information_gaps: list[InformationGap] = Field(default_factory=list)

    # 人机协同闸口 ②（评价方案与危害识别总契约）人工确认覆盖项（默认空列表，100%向后兼容）
    confirmed_focus_hazards: list[str] = Field(
        default_factory=list,
        description="经评价师在闸口②明确锁定或救回/采纳的重点评价职业病危害因素标准名清单",
    )
    excluded_hazards: list[str] = Field(
        default_factory=list,
        description="经评价师在闸口②明确移出重点评价或判定不涉及的因素清单",
    )

    def audit_integrity(self) -> IntegrityAuditReport:
        """执行跨实体关系闭合与定量守恒检查。"""
        issues: list[IntegrityIssue] = []
        valid_unit_ids = {u.unit_id for u in self.evaluation_units}
        in_scope_unit_ids = {u.unit_id for u in self.evaluation_units if u.is_in_scope}

        # 1. 岗位归属单元闭合检查
        post_units_seen: set[str] = set()
        for post in self.workforce_posts:
            if post.unit_id not in valid_unit_ids:
                issues.append(
                    IntegrityIssue(
                        code="ORPHAN_POST_UNIT",
                        severity="error",
                        message=f"岗位 '{post.post_name}' 引用了未定义的评价单元 ID '{post.unit_id}'",
                        related_ids=[post.post_id, post.unit_id],
                    )
                )
            else:
                post_units_seen.add(post.unit_id)

        # 2. 纳入评价范围的单元是否均有产线、设备、岗位、建构筑物或公辅/环保设施覆盖
        line_units = {ln.unit_id for ln in self.process_lines if ln.unit_id}
        equip_units = {eq.unit_id for eq in self.equipment if eq.unit_id}
        prot_direct_units = {pf.unit_id for pf in self.protection_facilities if pf.unit_id}
        aux_linked_units = {
            u.unit_id
            for u in self.evaluation_units
            if u.is_in_scope and self._is_unit_covered_by_buildings_utilities_or_protections(u)
        }
        covered_units = in_scope_unit_ids & (
            post_units_seen | line_units | equip_units | prot_direct_units | aux_linked_units
        )
        uncovered = sorted(in_scope_unit_ids - covered_units)
        for uid in uncovered:
            u_name = next(u.name for u in self.evaluation_units if u.unit_id == uid)
            issues.append(
                IntegrityIssue(
                    code="UNCOVERED_EVALUATION_UNIT",
                    severity="warning",
                    message=f"纳入范围的评价单元 '{u_name}' ({uid}) 尚未关联任何岗位、产线、设备、建构筑物或公辅/防护设施",
                    related_ids=[uid],
                )
            )

        # 3. 定员人数守恒检查（若声明了总定员且存在岗位明细）
        summed_posts = sum(p.headcount_total for p in self.workforce_posts if not p.is_outsourced)
        declared_hc = self.project_headcount_total.value if self.project_headcount_total.is_present else None
        if declared_hc is not None and self.workforce_posts and declared_hc != summed_posts:
            # 改扩建项目常见：岗位表列全厂定员、而 project_headcount_total 填新增定员，需显式提示核对口径
            existing_hc = (
                self.enterprise.existing_plant.existing_headcount_total.value
                if self.enterprise.existing_plant
                and self.enterprise.existing_plant.existing_headcount_total.is_present
                else None
            )
            if existing_hc is None or summed_posts != existing_hc:
                issues.append(
                    IntegrityIssue(
                        code="HEADCOUNT_MISMATCH",
                        severity="warning",
                        message=(
                            f"项目核定总定员 ({declared_hc} 人) 与岗位明细加和 ({summed_posts} 人) 不一致，"
                            "请确认岗位表口径为『新增定员』还是『扩建后全厂定员』"
                        ),
                    )
                )

        # 4. 改扩建性质与现有企业概况自洽检查
        if self.project_nature.requires_existing_plant and self.enterprise.existing_plant is None:
            issues.append(
                IntegrityIssue(
                    code="MISSING_EXISTING_PLANT_FOR_EXPANSION",
                    severity="error",
                    message=f"项目性质为『{self.project_nature.value}』，但缺少 existing_plant 现有企业概况实体",
                )
            )

        has_errors = any(i.severity == "error" for i in issues)
        return IntegrityAuditReport(
            is_clean=not has_errors,
            issues=issues,
            declared_headcount=declared_hc,
            summed_post_headcount=summed_posts,
            in_scope_unit_count=len(in_scope_unit_ids),
            covered_unit_count=len(covered_units),
            gap_count=len(self.information_gaps),
        )

    def _is_unit_covered_by_buildings_utilities_or_protections(self, unit: EvaluationUnit) -> bool:
        """判定评价单元是否已通过关联建构筑物、公用辅助工程或职业病防护设施实现工程覆盖。"""

        def _compact(text: str) -> str:
            return "".join(text.split()).lower()

        # 1) 显式关联了 included_buildings 且能匹配底座建构筑物台账
        if unit.included_buildings and self.buildings:
            for inc in unit.included_buildings:
                inc_c = _compact(inc)
                if not inc_c:
                    continue
                for bld in self.buildings:
                    if inc == bld.building_id:
                        return True
                    bld_c = _compact(bld.name)
                    if bld_c and (inc_c in bld_c or bld_c in inc_c):
                        return True

        # 显式标注『空置/闲置/预留』的孤儿占位单元不通过模糊公辅规则豁免
        if any(vac in unit.name for vac in ("空置", "闲置", "预留")):
            return False

        u_blob = f"{unit.name} {' '.join(unit.included_subsystems)} {' '.join(unit.included_buildings)}"
        aux_storage_env_kws = (
            "公用", "辅助", "公辅", "环保", "三废", "废气", "废水", "污水", "固废", "危废",
            "储", "罐", "仓", "库", "堆场", "装卸", "卸车", "钢瓶", "气瓶", "化验", "实验", "检测", "质检", "分析",
            "配电", "变电", "供水", "给水", "排水", "循环水", "供热", "锅炉", "导热油", "蒸汽",
            "供气", "空压", "制氮", "氮气", "氩气", "供冷", "冷冻", "制冷",
        )
        is_aux_or_storage = unit.unit_category in ("公用辅助单元", "储运单元") or any(
            k in unit.name for k in aux_storage_env_kws
        )
        if not is_aux_or_storage:
            return False

        domain_groups: tuple[tuple[str, ...], ...] = (
            ("给水", "供水", "排水", "雨水", "循环水", "冷却水", "纯水", "软水", "给排水", "水泵房", "消防水池"),
            ("供电", "配电", "变电", "电气", "变压器", "发电机", "UPS", "蓄电池", "应急电源"),
            ("供热", "蒸汽", "锅炉", "导热油", "热媒", "模温", "天然气"),
            ("供气", "空压", "压缩空气", "制氮", "氮气", "液氮", "氩气", "钢瓶", "气瓶", "供冷", "冷冻", "制冷", "冰机", "冰水", "冷水"),
            ("废气", "焚烧", "RTO", "TO炉", "水洗", "碱洗", "喷淋", "吸收塔", "活性炭", "除尘", "集尘", "油雾", "焊烟"),
            ("废水", "污水", "废液", "调节池", "生化", "事故池"),
            ("固废", "危废", "废弃物", "垃圾房", "堆场"),
            ("化验", "分析", "实验", "质检", "检测", "品保", "QC"),
            ("罐", "储", "仓", "库", "装卸", "卸车", "鹤管", "栈台", "集货"),
        )

        # 2) 公辅/储运/环保单元匹配 graph.buildings
        if self.buildings:
            bldg_blob = " ".join(f"{b.name} {b.functional_zone} {b.layout_by_floor or ''}" for b in self.buildings)
            for grp in domain_groups:
                if any(k in u_blob for k in grp) and any(k in bldg_blob for k in grp):
                    return True
            if unit.unit_category == "储运单元" and any(b.functional_zone == "仓储罐区" for b in self.buildings):
                return True
            if unit.unit_category == "公用辅助单元" and any(
                k in unit.name for k in ("公用", "辅助", "公辅")
            ) and any(b.functional_zone == "公辅区" for b in self.buildings):
                return True

        # 3) 公辅/储运/环保单元匹配 graph.utilities
        if self.utilities:
            util_blob = " ".join(
                f"{ut.system_type} {ut.description} {' '.join(ut.involved_chemicals_or_fuels)}"
                for ut in self.utilities
            )
            for grp in domain_groups:
                if any(k in u_blob for k in grp) and any(k in util_blob for k in grp):
                    return True
            if any(
                umb in unit.name
                for umb in ("公用及辅助", "公用辅助", "仓储及公用", "公辅工程", "公用工程", "辅助生产", "辅助工程", "环保工程", "三废")
            ):
                return True

        # 4) 公辅/环保单元匹配 graph.protection_facilities
        if self.protection_facilities:
            prot_blob = " ".join(
                f"{pf.category} {pf.name} {pf.served_locations_or_equipment}"
                for pf in self.protection_facilities
            )
            u_core = unit.name.replace("单元", "").replace("系统", "").replace("装置", "").strip()
            if len(u_core) >= 2 and u_core in prot_blob:
                return True
            env_kws = ("废气", "除尘", "通风", "水洗", "碱洗", "焚烧", "活性炭", "喷淋", "环保", "公用", "辅助")
            if any(k in u_blob for k in env_kws) and any(k in prot_blob for k in env_kws):
                return True

        return False
