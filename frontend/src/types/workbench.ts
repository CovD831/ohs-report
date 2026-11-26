/**
 * EHS 8步人机协同工作台 — TypeScript 严格契约定义（1:1 镜像 `ehs_eval.web.schemas`）
 */

export type GateStatus = 'pending' | 'approved' | 'stale' | 'blocked';

export type StepStatusKind =
  | 'done'
  | 'action_required'
  | 'blocked_company'
  | 'audit_gap'
  | 'locked';

export type StageKey = '01' | '02' | '03' | '04';

export interface WorkflowStepStatus {
  no: number;
  key: string;
  title: string;
  status: StepStatusKind;
  status_label: string;
  detail: string;
  target_view: string;
}

export interface SourceConflictCandidate {
  value: unknown;
  display_text: string;
  source_doc: string;
  page_or_loc?: string | null;
  quote_snippet?: string | null;
  doc_id?: string | null;
  source_file_name?: string | null;
  page?: number | null;
  table_index?: number | null;
  row_index?: number | null;
}

export interface SourceConflictItem {
  conflict_id: string;
  field_path: string;
  label: string;
  candidates: SourceConflictCandidate[];
  selected_index: number;
  resolved: boolean;
}

export interface LowConfidenceCheckItem {
  check_id: string;
  field_path: string;
  label: string;
  current_value: string;
  unit?: string | null;
  source_doc: string;
  reason: string;
  confirmed: boolean;
  doc_id?: string | null;
  source_file_name?: string | null;
  page?: number | null;
  table_index?: number | null;
  row_index?: number | null;
}

export interface GapDecisionItem {
  gap_id: string;
  category: string;
  item_title: string;
  reason: string;
  impacted_sections: string[];
  severity: string;
  policy: 'pass_with_advice' | 'block_company';
}

export interface SniffedFileSummary {
  file_name: string;
  detected_category: string;
  detected_label: string;
  has_text_layer: boolean;
  page_or_sheet_count: number;
  confidence_note?: string | null;
  doc_id?: string | null;
  source_file_name?: string | null;
  page?: number | null;
  table_index?: number | null;
  row_index?: number | null;
}

export interface Gate1State {
  status: GateStatus;
  sniffed_files: SniffedFileSummary[];
  verified_counts: Record<string, number>;
  conflicts: SourceConflictItem[];
  ocr_checks: LowConfidenceCheckItem[];
  gap_decisions: GapDecisionItem[];
  approved_by?: string | null;
  approved_at?: string | null;
}

export interface Gate1ApproveRequest {
  conflict_selections: Record<string, number>;
  ocr_overrides: Record<string, string>;
  gap_policies: Record<string, 'pass_with_advice' | 'block_company'>;
  approved_by: string;
}

export interface UnitContractItem {
  unit_id: string;
  seq_no: number;
  name: string;
  unit_category: string;
  in_scope: boolean;
  exclusion_reason?: string | null;
  post_count: number;
  equip_count: number;
  is_orphan_warning: boolean;
}

export interface HazardChipItem {
  name: string;
  category: string;
  cas?: string | null;
  oel_brief?: string | null;
  bucket_reason: string;
  is_highly_toxic: boolean;
}

export interface HazardTriageFunnel {
  focus_hazards: HazardChipItem[];
  filtered_items: HazardChipItem[];
  suggested_items: HazardChipItem[];
}

export interface ApplicableLawItem {
  name: string;
  hierarchy_level: string;
  citation_text: string;
}

export interface ApplicableStandardItem {
  code: string;
  name: string;
  state: string;
}

export interface HiddenHazardRadarItem {
  name: string;
  category: string;
  radar_group: string;
  trigger_evidence: string;
  auto_included?: boolean;
}

export interface AgencySignatoryProfile {
  agency_name?: string;
  agency_qualification_code?: string;
  report_code?: string;
  project_leader?: string;
  report_authors?: string;
  reviewer_tier1?: string;
  reviewer_tier2?: string;
  approver_tier3?: string;
}

export interface ExpertReviewModifyItem {
  seq_no?: number;
  expert_opinion: string;
  modification_summary: string;
  target_section_or_page: string;
}

export interface Gate2State {
  status: GateStatus;
  project_nature: string;
  industry_code: string;
  industry_name: string;
  risk_level: string;
  risk_level_basis?: string;
  chapter_count: number;
  hygiene_grade: string;
  hygiene_grade_reason?: string;
  analogous_target: string;
  unit_contracts: UnitContractItem[];
  hazard_funnel: HazardTriageFunnel;
  hidden_hazard_radar?: HiddenHazardRadarItem[];
  ccp_preview: Record<string, string>[];
  applicable_laws_count: number;
  applicable_standards_count: number;
  applicable_laws?: ApplicableLawItem[];
  applicable_standards?: ApplicableStandardItem[];
  approved_by?: string | null;
  approved_at?: string | null;
  contract_fingerprint?: string | null;
}

export interface Gate2ApproveRequest {
  project_nature?: string | null;
  risk_level?: string | null;
  unit_updates: Array<{
    unit_id: string;
    in_scope: boolean;
    exclusion_reason?: string | null;
  }>;
  focus_hazard_names: string[];
  excluded_hazard_names: string[];
  approved_by: string;
}

export interface ProvenanceBadge {
  badge_id: string;
  basis_type: 'standard_or_source' | 'design_advice';
  label: string;
  detail: string;
  source_locator?: string | null;
  quote_excerpt?: string | null;
  standard_code?: string | null;
  standard_state?: string | null;
  doc_id?: string | null;
  source_file_name?: string | null;
  page?: number | null;
  table_index?: number | null;
  row_index?: number | null;
}

export interface SourceRefItem {
  doc_name: string;
  doc_category?: string;
  page?: number | null;
  section_or_clause?: string | null;
  table_index?: number | null;
  row_index?: number | null;
  quote_snippet?: string | null;
  extraction_method?: string;
  confidence?: number;
}

export interface ReportTableData {
  table_id: string;
  table_number: string;
  title: string;
  headers: string[][];
  rows: string[][];
  footnote?: string | null;
  prefer_landscape?: boolean;
  data_origin?: string;
  origin_label?: string;
  sources?: SourceRefItem[];
}

export interface VerdictCardData {
  section_code: string;
  topic: string;
  conclusion: string;
  engineering_facts: string[];
  locked_numbers: Record<string, unknown>;
  standard_citations: string[];
  required_recommendations: string[];
}

export interface SectionDiffSnapshot {
  before_paragraphs: string[];
  after_paragraphs: string[];
  instruction: string;
  created_at: string;
  model_used: string;
  auto_healed_notes?: string[];
}

export interface SectionViewItem {
  section_code: string;
  title: string;
  level: number;
  authoring_mode: string;
  paragraphs: string[];
  mounted_tables: ReportTableData[];
  render_flowchart?: string | null;
  model_used: string;
  char_count: number;
  is_generated: boolean;
  is_stale: boolean;
  human_locked: boolean;
  last_edited_by?: string | null;
  audit_violations: string[];
  provenance_badges: ProvenanceBadge[];
  verdict_card?: VerdictCardData | null;
  pending_diff?: SectionDiffSnapshot | null;
  auto_healed_notes?: string[];
}

export interface ReportViewResponse {
  project_id: string;
  project_title: string;
  company_name: string;
  guide_standard: string;
  total_chars: number;
  total_tables: number;
  generated_sections_count: number;
  stale_sections_count: number;
  human_locked_count: number;
  audit_passed: boolean;
  sections: SectionViewItem[];
}

export interface GenerateRequest {
  mode: 'all' | 'stale_or_missing' | 'deterministic_only' | 'selected';
  use_llm: boolean;
  model?: string;
  section_codes?: string[] | null;
}

export interface GenerationProgressResponse {
  project_id: string;
  is_running: boolean;
  total_target: number;
  completed_count: number;
  current_section?: string | null;
  mode: string;
  error?: string | null;
  finished_at?: string | null;
}

export interface SectionUpdateRequest {
  paragraphs: string[];
  edited_by: string;
  review_note?: string | null;
}

export interface SectionRewriteRequest {
  instruction: string;
  use_llm?: boolean;
  model?: string;
}

export interface Gate3State {
  status: GateStatus;
  audit_gate_passed: boolean;
  remaining_violation_count: number;
  remaining_violations: string[];
  design_advisories: ProvenanceBadge[];
  exceedance_alerts: string[];
  acknowledge_design_advisories: boolean;
  approved_by?: string | null;
  approved_at?: string | null;
  exported_files: Record<string, string>;
  agency_profile?: AgencySignatoryProfile;
  expert_review_items?: ExpertReviewModifyItem[];
}

export interface Gate3ApproveRequest {
  acknowledge_design_advisories: boolean;
  approved_by: string;
}

export interface ExportRequest {
  allow_draft_watermark?: boolean;
  agency_profile?: AgencySignatoryProfile;
  expert_review_items?: ExpertReviewModifyItem[];
}

export interface ExportResponse {
  project_id: string;
  exported_at: string;
  files: Record<string, string>;
  download_urls: Record<string, string>;
}

export interface FlywheelPromoteRequest {
  section_code: string;
  rule_summary?: string | null;
  approved_by: string;
}

export interface ProjectListItem {
  project_id: string;
  project_title: string;
  company_name: string;
  project_nature: string;
  risk_level: string;
  updated_at: string;
  gate1_status: GateStatus;
  gate2_status: GateStatus;
  gate3_status: GateStatus;
  generated_progress: string;
}

export interface ProjectWorkspaceSummary {
  project_id: string;
  project_title: string;
  company_name: string;
  plant_location: string;
  total_investment_display: string;
  headcount_display: string;
  updated_at: string;
  steps: WorkflowStepStatus[];
  gate1: Gate1State;
  gate2: Gate2State;
  gate3: Gate3State;
  ledger_preview: Record<string, unknown>;
  review_records: Array<Record<string, unknown>>;
}

export interface StandardInspectionResponse {
  query: string;
  found: boolean;
  standard?: {
    code: string;
    title: string;
    status: string;
    category?: string | null;
    effective_date?: string | null;
    summary?: string | null;
  } | null;
  oel_matches?: Array<{
    name: string;
    cas?: string | null;
    mac?: string | null;
    pc_twa?: string | null;
    pc_stel?: string | null;
    critical_effect?: string | null;
    remark?: string | null;
  }>;
  surveillance?: {
    hazard_name: string;
    pre_job_items?: string | null;
    on_job_items?: string | null;
    cycle?: string | null;
    contraindications?: string | null;
  } | null;
}

export interface ProjectEvidenceDetailResponse {
  project_id: string;
  section_code?: string | null;
  items: Array<{
    field_label: string;
    display_value: string;
    doc_name: string;
    doc_id?: string | null;
    page?: number | null;
    table_index?: number | null;
    row_index?: number | null;
    locator: string;
    quote_snippet?: string | null;
  }>;
}

export interface ProjectSourceFileItem {
  doc_id: string;
  file_name: string;
  display_name: string;
  category: string;
  mime_type: string;
  size_bytes: number;
  page_count: number;
  has_text_layer: boolean;
  can_inline_pdf: boolean;
  can_inline_image?: boolean;
  file_url: string;
  preview_url: string;
}

export interface SourceTablePreview {
  headers: string[];
  rows: string[][];
  highlight_row?: number | null;
}

export interface SourcePreviewResponse {
  doc_id: string;
  file_name: string;
  display_name: string;
  mime_type: string;
  can_inline_pdf: boolean;
  can_inline_image?: boolean;
  file_url: string;
  page?: number | null;
  total_pages: number;
  text_content: string;
  table_preview?: SourceTablePreview | null;
}

export interface SourcePreviewTarget {
  docId?: string | null;
  fileName?: string | null;
  page?: number | null;
  tableIndex?: number | null;
  rowIndex?: number | null;
  quote?: string | null;
  title?: string;
}
