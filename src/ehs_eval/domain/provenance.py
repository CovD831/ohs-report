"""全链路数据溯源、置信状态与信息缺口契约 (Provenance & Gap Contract)。

设计目标：
1. 任何进入报告的关键数值与事实都必须能回答「值是什么、单位是什么、从哪份原始资料第几页/哪张表来、还是由哪条公式算出」。
2. 明确区分「已核实真值」、「确定性派生值」、「企业待补充资料缺口」、「本项目不适用」、「现行标准无分级」，
   严禁再用裸字符串 `"待补充"`、`"/"`、`""` 混装不同语义。
"""
from __future__ import annotations

from enum import StrEnum
from typing import Generic, TypeVar

from pydantic import BaseModel, Field, model_validator

T = TypeVar("T")


class FactStatus(StrEnum):
    """单一事实源状态枚举。"""

    VERIFIED = "verified"                      # 原始材料或权威标准直接取证核实
    DERIVED = "derived"                        # 由已核实数据经确定性算式/规则推导
    PENDING_SUPPLEMENT = "pending_supplement"  # 企业原始资料缺失，需列入补充资料清单
    NOT_APPLICABLE = "not_applicable"          # 依项目性质或工艺特征本项不适用（如新建项目无原有工程）
    UNDETERMINED_BY_STD = "undetermined_by_std"  # 现行国家标准未规定限值或分级（非企业缺资料）


class CollectionCategory(StrEnum):
    """对齐《职业卫生预评价/安全评价资料收集单》的 19 类标准收资分类。"""

    C01_APPROVAL_LICENSE = "C01_立项批文与营业执照"
    C02_FEASIBILITY_OVERVIEW = "C02_可研或初设项目概况"
    C03_EXISTING_PROJECT = "C03_原有项目情况及历史评价"
    C04_PUBLIC_UTILITIES = "C04_公用辅助工程参数"
    C05_SITE_LAYOUT_BUILDINGS = "C05_总平面布置与建构筑物"
    C06_EQUIPMENT_LIST = "C06_生产及公辅设备清单"
    C07_PROCESS_DESCRIPTION = "C07_生产工艺流程与操作说明"
    C08_RAW_MATERIALS_MSDS = "C08_原辅材料清单及SDS"
    C09_PRODUCTS_CAPACITY = "C09_产品方案及年产量"
    C10_WORKFORCE_SHIFTS = "C10_劳动组织与岗位定员班制"
    C11_AUXILIARY_ROOMS = "C11_辅助用室配置"
    C12_VENTILATION_LIGHTING = "C12_采光照明与通风空调设计"
    C13_PROTECTION_FACILITIES = "C13_职业病及安全防护设施参数"
    C14_PPE_ALLOCATION = "C14_个体防护用品配备清单"
    C15_EMERGENCY_RESCUE = "C15_应急救援设施预案与物资"
    C16_MANAGEMENT_FUNDS = "C16_管理机构制度与防治经费"
    C17_MONITORING_REPORT = "C17_类比或现场检测报告"
    C18_HEALTH_SURVEILLANCE = "C18_职业健康检查报告"
    C19_OTHER_TECH_DOCS = "C19_其他技术资料(环评/纪要等)"


class ExtractorKind(StrEnum):
    """数据提取器来源类型。"""

    DOC_PARSER = "doc_parser"          # 结构化文档/表格确定性解析
    VISION_OCR = "vision_ocr"          # 扫描件多模态/OCR识别
    LLM_STRUCTURED = "llm_structured"  # 强模型受控 Schema 抽取
    DOMAIN_ENGINE = "domain_engine"    # 确定性业务规则/公式计算
    STANDARD_KB = "standard_kb"        # 权威标准数据库精确检索
    HUMAN_VERIFIED = "human_verified"  # 评价工程师人工录入/确认


class SourceRef(BaseModel):
    """精确到文档、页码、表格单元格或标准条款的证据锚点。"""

    doc_id: str = Field(..., description="来源文档唯一标识或标准编号")
    doc_name: str = Field(..., description="来源文件名称或标准全称")
    category: CollectionCategory | None = Field(default=None, description="所属收资清单类别")
    page: int | None = Field(default=None, ge=1, description="PDF/文档页码（从1起算）")
    section_or_clause: str | None = Field(default=None, description="原文档章节号或国家标准条款号")
    table_index: int | None = Field(default=None, ge=0, description="文档内表格序号")
    row_index: int | None = Field(default=None, ge=0, description="表格内行号")
    quote_snippet: str | None = Field(default=None, max_length=500, description="原文摘录片段")
    extractor: ExtractorKind = Field(default=ExtractorKind.DOC_PARSER, description="提取方式")


class TracedValue(BaseModel, Generic[T]):
    """带单位、状态与溯源链的受控值容器。"""

    value: T | None = Field(default=None, description="实际结构化数值或文本")
    unit: str | None = Field(default=None, description="规范计量单位，如 '万元'、't/a'、'm²'、'人'")
    status: FactStatus = Field(default=FactStatus.VERIFIED, description="事实置信状态")
    sources: list[SourceRef] = Field(default_factory=list, description="支撑该值的证据锚点列表")
    derivation_formula: str | None = Field(
        default=None, description="若 status=DERIVED，记录确定性算式（如 '46 + 9 + 8 = 63'）"
    )
    note: str | None = Field(default=None, description="补充边界说明")

    @model_validator(mode="after")
    def _check_status_consistency(self) -> TracedValue[T]:
        if self.status == FactStatus.VERIFIED:
            if self.value is None or (isinstance(self.value, str) and not self.value.strip()):
                raise ValueError("status=VERIFIED 时 value 不能为空")
            if not self.sources:
                raise ValueError("status=VERIFIED 时必须至少提供一条 SourceRef 溯源凭证")
        if self.status == FactStatus.DERIVED:
            if self.value is None:
                raise ValueError("status=DERIVED 时 value 不能为空")
            if not self.derivation_formula and not self.sources:
                raise ValueError("status=DERIVED 时必须提供 derivation_formula 或上游 sources")
        return self

    @classmethod
    def verified(
        cls,
        value: T,
        source: SourceRef,
        *,
        unit: str | None = None,
        note: str | None = None,
    ) -> TracedValue[T]:
        return cls(value=value, unit=unit, status=FactStatus.VERIFIED, sources=[source], note=note)

    @classmethod
    def derived(
        cls,
        value: T,
        formula: str,
        *,
        unit: str | None = None,
        sources: list[SourceRef] | None = None,
        note: str | None = None,
    ) -> TracedValue[T]:
        return cls(
            value=value,
            unit=unit,
            status=FactStatus.DERIVED,
            sources=sources or [],
            derivation_formula=formula,
            note=note,
        )

    @classmethod
    def pending(cls, note: str | None = None, *, unit: str | None = None) -> TracedValue[T]:
        return cls(value=None, unit=unit, status=FactStatus.PENDING_SUPPLEMENT, note=note)

    @classmethod
    def not_applicable(cls, reason: str) -> TracedValue[T]:
        return cls(value=None, status=FactStatus.NOT_APPLICABLE, note=reason)

    @property
    def is_present(self) -> bool:
        return self.status in (FactStatus.VERIFIED, FactStatus.DERIVED) and self.value is not None

    def format_display(self, missing_placeholder: str = "（企业待补充）") -> str:
        """面向表格渲染的规范格式化文本。"""
        if self.status == FactStatus.NOT_APPLICABLE:
            return "—"
        if self.status == FactStatus.UNDETERMINED_BY_STD:
            return self.note or "现行标准未定级"
        if not self.is_present:
            return missing_placeholder
        if self.unit:
            return f"{self.value} {self.unit}".strip()
        return str(self.value)


class SourceDocumentManifest(BaseModel):
    """项目接入的原始资料文件登记项（防同名不同厂混淆，强制记录 SHA-256）。"""

    doc_id: str
    file_name: str
    category: CollectionCategory
    sha256: str
    size_bytes: int = Field(ge=0)
    page_count: int | None = None
    has_text_layer: bool = True
    extracted_summary: str | None = None


class InformationGap(BaseModel):
    """结构化资料缺口项（用于自动导出《企业补充资料清单》，替代正文遍地 '待补充'）。"""

    gap_id: str
    category: CollectionCategory
    field_path: str = Field(..., description="对应底座字段路径，如 'site_env.summer_vent_temp_c'")
    item_title: str = Field(..., description="面向企业收资联系人的清晰资料名称")
    reason: str = Field(..., description="缺口原因及对评价结论的影响说明")
    impacted_sections: list[str] = Field(default_factory=list, description="受影响的报告章节编号")
    severity: str = Field(default="major", pattern="^(blocker|major|minor)$")
