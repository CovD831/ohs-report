"""EHS 8步人机协同工作台前后端唯一共享契约模型 (`ehs_eval.web.schemas`)。

所有后端路由 (`app.py`)、状态机 (`workflow_engine.py`) 与前端工作台 (`static/js/*.js`)
必须严格对齐本文件定义的字段名、枚举值与 REST 路由协议：

核心 REST API 协议一览：
- `GET  /api/projects` -> `list[ProjectListItem]`
- `POST /api/projects/upload` (multipart: `files`, optional `project_title`, `project_id`) -> `ProjectWorkspaceSummary`
- `GET  /api/projects/{pid}` -> `ProjectWorkspaceSummary` (含 8步诚实状态 + Gate1/Gate2/Gate3 完整契约与统计快照)
- `POST /api/projects/{pid}/gates/gate1/approve` (`Gate1ApproveRequest`) -> `ProjectWorkspaceSummary`
- `GET  /api/projects/{pid}/gap-letter` -> PlainText / Markdown 下载《企业补充资料沟通单》
- `POST /api/projects/{pid}/gates/gate2/approve` (`Gate2ApproveRequest`) -> `ProjectWorkspaceSummary`
- `POST /api/projects/{pid}/generate` (`GenerateRequest`) -> `GenerationProgressResponse` (若 Gate1/Gate2 未冻结返回 HTTP 409)
- `GET  /api/projects/{pid}/generation-status` -> `GenerationProgressResponse`
- `GET  /api/projects/{pid}/report-view` -> `ReportViewResponse` (含章节树、正文、表格、双色溯源徽标与门禁状态)
- `PUT  /api/projects/{pid}/sections/{sec_code}` (`SectionUpdateRequest`) -> `SectionViewItem`
- `POST /api/projects/{pid}/sections/{sec_code}/rewrite` (`SectionRewriteRequest`) -> `SectionViewItem`
- `POST /api/projects/{pid}/sections/{sec_code}/diff-decision` (`SectionDiffDecisionRequest`) -> `SectionViewItem`
- `POST /api/projects/{pid}/gates/gate3/approve` (`Gate3ApproveRequest`) -> `ProjectWorkspaceSummary`
- `POST /api/projects/{pid}/export` (`ExportRequest`) -> `ExportResponse` (正式备案稿未过 Gate3 返回 HTTP 409)
- `GET  /api/projects/{pid}/download/{artifact_kind}` (`report_docx` | `draft_report_docx` | `gap_md` | `provenance_md` | `review_log_md`) -> FileResponse
- `POST /api/projects/{pid}/flywheel/promote` (`FlywheelPromoteRequest`) -> `dict`
- `GET  /api/projects/{pid}/sources` -> `list[ProjectSourceFileItem]`
- `GET  /api/projects/{pid}/sources/{doc_id}/file` -> `FileResponse` (inline PDF/原件直览)
- `GET  /api/projects/{pid}/sources/{doc_id}/preview` -> `SourcePreviewResponse` (分页文本/表格结构化核对)
"""
from __future__ import annotations

from enum import StrEnum
from typing import Any

from pydantic import BaseModel, Field

from ehs_eval.plugins.protocol import ReportTableData


class GateStatus(StrEnum):
    PENDING = "pending"
    APPROVED = "approved"
    STALE = "stale"
    BLOCKED = "blocked"


class StepStatusKind(StrEnum):
    DONE = "done"  # 已就绪
    ACTION_REQUIRED = "action_required"  # 待人工确认
    BLOCKED_COMPANY = "blocked_company"  # 卡企业收资
    AUDIT_GAP = "audit_gap"  # 合规红灯
    LOCKED = "locked"  # 前置闸口未解锁


class WorkflowStepStatus(BaseModel):
    no: int = Field(ge=1, le=8)
    key: str  # S1_intake .. S8_export
    title: str
    status: StepStatusKind
    status_label: str
    detail: str
    target_view: str = Field(
        default="contract", description="前端点击该步骤跳转的主视图：gate1 | gate2 | ledger | workbench | gate3"
    )


# ==================== 闸口 ①：收资冲突与缺口分流 ====================


class SourceConflictCandidate(BaseModel):
    value: Any
    display_text: str
    source_doc: str
    page_or_loc: str | None = None
    quote_snippet: str | None = None
    doc_id: str | None = None
    source_file_name: str | None = None
    page: int | None = None
    table_index: int | None = None
    row_index: int | None = None


class SourceConflictItem(BaseModel):
    conflict_id: str
    field_path: str
    label: str
    candidates: list[SourceConflictCandidate]
    selected_index: int = 0
    resolved: bool = False


class LowConfidenceCheckItem(BaseModel):
    check_id: str
    field_path: str
    label: str
    current_value: str
    unit: str | None = None
    source_doc: str
    reason: str
    confirmed: bool = False
    doc_id: str | None = None
    source_file_name: str | None = None
    page: int | None = None
    table_index: int | None = None
    row_index: int | None = None


class GapDecisionItem(BaseModel):
    gap_id: str
    category: str
    item_title: str
    reason: str
    impacted_sections: list[str] = Field(default_factory=list)
    severity: str = "major"
    policy: str = Field(
        default="pass_with_advice",
        pattern="^(pass_with_advice|block_company)$",
        description="pass_with_advice=标注建议值转专篇核实放行；block_company=阻断成文并导出催收单",
    )


class SniffedFileSummary(BaseModel):
    file_name: str
    detected_category: str
    detected_label: str
    has_text_layer: bool = True
    page_or_sheet_count: int = 0
    confidence_note: str | None = None
    doc_id: str | None = None
    source_file_name: str | None = None
    page: int | None = None
    table_index: int | None = None
    row_index: int | None = None


class Gate1State(BaseModel):
    status: GateStatus = GateStatus.PENDING
    sniffed_files: list[SniffedFileSummary] = Field(default_factory=list)
    verified_counts: dict[str, int] = Field(default_factory=dict)
    conflicts: list[SourceConflictItem] = Field(default_factory=list)
    ocr_checks: list[LowConfidenceCheckItem] = Field(default_factory=list)
    gap_decisions: list[GapDecisionItem] = Field(default_factory=list)
    approved_by: str | None = None
    approved_at: str | None = None


class Gate1ApproveRequest(BaseModel):
    conflict_selections: dict[str, int] = Field(default_factory=dict, description="conflict_id -> selected_index")
    ocr_overrides: dict[str, str] = Field(default_factory=dict, description="check_id -> confirmed_value")
    gap_policies: dict[str, str] = Field(default_factory=dict, description="gap_id -> pass_with_advice | block_company")
    approved_by: str = Field(default="注册职业卫生评价师", min_length=1)


# ==================== 闸口 ②：评价方案与三色危害识别总契约 ====================


class UnitContractItem(BaseModel):
    unit_id: str
    seq_no: int
    name: str
    unit_category: str
    in_scope: bool = True
    exclusion_reason: str | None = None
    post_count: int = 0
    equip_count: int = 0
    is_orphan_warning: bool = False


class HazardChipItem(BaseModel):
    name: str
    category: str = "化学有害因素"
    cas: str | None = None
    oel_brief: str | None = None
    bucket_reason: str = ""
    is_highly_toxic: bool = False


class HazardTriageFunnel(BaseModel):
    focus_hazards: list[HazardChipItem] = Field(default_factory=list)
    filtered_items: list[HazardChipItem] = Field(default_factory=list)
    suggested_items: list[HazardChipItem] = Field(default_factory=list)


class HiddenHazardRadarItem(BaseModel):
    name: str
    category: str
    radar_group: str
    trigger_evidence: str
    auto_included: bool = True


class Gate2State(BaseModel):
    status: GateStatus = GateStatus.PENDING
    project_nature: str
    industry_code: str
    industry_name: str
    risk_level: str
    chapter_count: int = 12
    hygiene_grade: str = "2级"
    hygiene_grade_reason: str = ""
    risk_level_basis: str = ""
    analogous_target: str = "同行业同类生产装置"
    unit_contracts: list[UnitContractItem] = Field(default_factory=list)
    hazard_funnel: HazardTriageFunnel = Field(default_factory=HazardTriageFunnel)
    hidden_hazard_radar: list[HiddenHazardRadarItem] = Field(default_factory=list)
    ccp_preview: list[dict[str, str]] = Field(default_factory=list)
    applicable_laws_count: int = 0
    applicable_standards_count: int = 0
    applicable_laws: list[dict[str, str]] = Field(default_factory=list)
    applicable_standards: list[dict[str, str]] = Field(default_factory=list)
    approved_by: str | None = None
    approved_at: str | None = None
    contract_fingerprint: str | None = None


class Gate2ApproveRequest(BaseModel):
    project_nature: str | None = None
    risk_level: str | None = None
    unit_updates: list[dict[str, Any]] = Field(
        default_factory=list,
        description="[{unit_id, in_scope, exclusion_reason}]",
    )
    focus_hazard_names: list[str] | None = Field(
        default=None,
        description="评价师最终锁定进入重点评价的危害因素名称列表（传入空列表将清空，省略则保持原值）",
    )
    excluded_hazard_names: list[str] = Field(
        default_factory=list,
        description="评价师明确排除/移出重点评价的名称列表",
    )
    approved_by: str = Field(default="注册职业卫生评价师", min_length=1)


# ==================== S7 三栏审阅工作台与双色溯源徽标 ====================


class ProvenanceBadge(BaseModel):
    badge_id: str
    basis_type: str = Field(
        pattern="^(standard_or_source|design_advice)$",
        description="standard_or_source=墨蓝硬依据(原件/国标)；design_advice=琥珀色设计建议/待专篇核实",
    )
    label: str
    detail: str
    source_locator: str | None = None
    quote_excerpt: str | None = None
    standard_code: str | None = None
    standard_state: str | None = None
    doc_id: str | None = None
    source_file_name: str | None = None
    page: int | None = None
    table_index: int | None = None
    row_index: int | None = None


class SectionDiffSnapshot(BaseModel):
    before_paragraphs: list[str] = Field(default_factory=list)
    after_paragraphs: list[str] = Field(default_factory=list)
    instruction: str = ""
    created_at: str = ""
    model_used: str = ""
    auto_healed_notes: list[str] = Field(default_factory=list)


class SectionDiffDecisionRequest(BaseModel):
    decision: str = Field(..., pattern="^(accept|revert)$")
    reviewer: str = Field(default="注册职业卫生评价师", min_length=1)


class SectionViewItem(BaseModel):
    section_code: str
    title: str
    level: int
    authoring_mode: str
    paragraphs: list[str] = Field(default_factory=list)
    mounted_tables: list[ReportTableData] = Field(default_factory=list)
    render_flowchart: str | None = None
    model_used: str = "pending"
    char_count: int = 0
    is_generated: bool = False
    is_stale: bool = False
    human_locked: bool = False
    last_edited_by: str | None = None
    audit_violations: list[str] = Field(default_factory=list)
    provenance_badges: list[ProvenanceBadge] = Field(default_factory=list)
    verdict_card: dict[str, Any] | None = None
    pending_diff: SectionDiffSnapshot | None = None
    auto_healed_notes: list[str] = Field(default_factory=list)


class ReportViewResponse(BaseModel):
    project_id: str
    project_title: str
    company_name: str
    guide_standard: str
    total_chars: int = 0
    total_tables: int = 0
    generated_sections_count: int = 0
    stale_sections_count: int = 0
    human_locked_count: int = 0
    audit_passed: bool = True
    sections: list[SectionViewItem] = Field(default_factory=list)


class GenerateRequest(BaseModel):
    mode: str = Field(
        default="stale_or_missing",
        pattern="^(all|stale_or_missing|deterministic_only|selected)$",
    )
    use_llm: bool = True
    model: str = "glm-5.4"
    section_codes: list[str] | None = None


class GenerationProgressResponse(BaseModel):
    project_id: str
    is_running: bool = False
    total_target: int = 0
    completed_count: int = 0
    current_section: str | None = None
    mode: str = "idle"
    error: str | None = None
    finished_at: str | None = None


class SectionUpdateRequest(BaseModel):
    paragraphs: list[str]
    edited_by: str = Field(default="注册职业卫生评价师")
    review_note: str | None = None


class SectionRewriteRequest(BaseModel):
    instruction: str = Field(..., min_length=2, description="专家/评价师针对本节的修改指令")
    use_llm: bool = True
    model: str = "glm-5.4"


# ==================== 闸口 ③：导出终审锁与经验飞轮回流 ====================


class AgencySignatoryProfile(BaseModel):
    agency_name: str | None = None
    agency_qualification_code: str | None = None
    report_code: str | None = None
    project_leader: str | None = None
    report_authors: str | None = None
    reviewer_tier1: str | None = None
    reviewer_tier2: str | None = None
    approver_tier3: str | None = None


class ExpertReviewModifyItem(BaseModel):
    seq_no: int | None = None
    expert_opinion: str
    modification_summary: str
    target_section_or_page: str = ""


class Gate3State(BaseModel):
    status: GateStatus = GateStatus.PENDING
    audit_gate_passed: bool = False
    remaining_violation_count: int = 0
    remaining_violations: list[str] = Field(default_factory=list)
    design_advisories: list[ProvenanceBadge] = Field(default_factory=list)
    exceedance_alerts: list[str] = Field(default_factory=list)
    acknowledge_design_advisories: bool = False
    approved_by: str | None = None
    approved_at: str | None = None
    exported_files: dict[str, str] = Field(default_factory=dict)
    agency_profile: AgencySignatoryProfile = Field(default_factory=AgencySignatoryProfile)
    expert_review_items: list[ExpertReviewModifyItem] = Field(default_factory=list)


class Gate3ApproveRequest(BaseModel):
    acknowledge_design_advisories: bool = True
    approved_by: str = Field(default="技术负责人", min_length=1)


class ExportRequest(BaseModel):
    allow_draft_watermark: bool = False
    agency_profile: AgencySignatoryProfile | None = None
    expert_review_items: list[ExpertReviewModifyItem] | None = None


class ExportResponse(BaseModel):
    project_id: str
    exported_at: str
    files: dict[str, str]
    download_urls: dict[str, str]


class FlywheelPromoteRequest(BaseModel):
    section_code: str
    rule_summary: str | None = None
    approved_by: str = Field(default="技术负责人", min_length=1)


# ==================== 项目工作空间总览 ====================


class ProjectListItem(BaseModel):
    project_id: str
    project_title: str
    company_name: str
    project_nature: str
    risk_level: str
    updated_at: str
    gate1_status: GateStatus
    gate2_status: GateStatus
    gate3_status: GateStatus
    generated_progress: str


class ProjectWorkspaceSummary(BaseModel):
    project_id: str
    project_title: str
    company_name: str
    plant_location: str
    total_investment_display: str
    headcount_display: str
    updated_at: str
    steps: list[WorkflowStepStatus]
    gate1: Gate1State
    gate2: Gate2State
    gate3: Gate3State
    ledger_preview: dict[str, Any] = Field(
        default_factory=dict,
        description="折叠备查的工程底座摘要（原辅料前20项、主要设备前20项、检测汇总表等）",
    )
    review_records: list[dict[str, Any]] = Field(default_factory=list)


class StandardInspectionResponse(BaseModel):
    query: str
    found: bool = False
    standard: dict[str, Any] | None = None
    oel_matches: list[dict[str, Any]] = Field(default_factory=list)
    surveillance: dict[str, Any] | None = None


class ProjectEvidenceDetailResponse(BaseModel):
    project_id: str
    section_code: str | None = None
    items: list[dict[str, Any]] = Field(default_factory=list)


class ProjectSourceFileItem(BaseModel):
    doc_id: str
    file_name: str
    display_name: str
    category: str
    mime_type: str
    size_bytes: int
    page_count: int
    has_text_layer: bool
    can_inline_pdf: bool
    can_inline_image: bool = False
    file_url: str
    preview_url: str


class SourcePreviewResponse(BaseModel):
    doc_id: str
    file_name: str
    display_name: str
    mime_type: str
    can_inline_pdf: bool
    can_inline_image: bool = False
    file_url: str
    page: int | None = None
    total_pages: int = 1
    text_content: str = ""
    table_preview: dict[str, Any] | None = None
