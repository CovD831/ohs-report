/**
 * 跨模块组件精确 Props 契约（确保并行构建 Shell / Stage01-02 / Stage03-04 / App 零类型偏差）
 */

import type {
  AgencySignatoryProfile,
  ExpertReviewModifyItem,
  ExportResponse,
  GenerateRequest,
  GenerationProgressResponse,
  HazardChipItem,
  ProjectListItem,
  ProjectWorkspaceSummary,
  ReportViewResponse,
  SectionViewItem,
  SourcePreviewTarget,
  StageKey,
  UnitContractItem,
} from '@/types/workbench';

export interface Stage1DraftState {
  conflictSelections: Record<string, number>;
  ocrOverrides: Record<string, string>;
  gapPolicies: Record<string, 'pass_with_advice' | 'block_company'>;
  signer: string;
}

export interface Stage2DraftState {
  projectNature: string;
  riskLevel: string;
  unitContracts: UnitContractItem[];
  focusHazards: HazardChipItem[];
  suggestedItems: HazardChipItem[];
  filteredItems: HazardChipItem[];
  signer: string;
}

export interface Stage4DraftState {
  ackDesignAdvisories: boolean;
  signer: string;
  agencyProfile: AgencySignatoryProfile;
  expertReviewItems: ExpertReviewModifyItem[];
}

export interface StudioHeaderProps {
  projects: ProjectListItem[];
  activeProjectId: string | null;
  summary: ProjectWorkspaceSummary | null;
  activeStage: StageKey;
  dirtyByStage?: Record<StageKey, boolean>;
  onSelectProject: (projectId: string) => void;
  onSelectStage: (stage: StageKey) => void;
  onOpenUpload: () => void;
  onOpenCommandPalette: () => void;
  onOpenLedger: () => void;
  onOpenShowcase?: () => void;
}

export interface BottomActionBarProps {
  activeStage: StageKey;
  summary: ProjectWorkspaceSummary | null;
  reportView: ReportViewResponse | null;
  stage1Draft: Stage1DraftState;
  stage2Draft: Stage2DraftState;
  stage4Draft: Stage4DraftState;
  isCurrentStageDirty?: boolean;
  onDiscardCurrentStageDraft?: () => void;
  onStage1SignerChange: (val: string) => void;
  onStage2SignerChange: (val: string) => void;
  onStage4SignerChange: (val: string) => void;
  onApproveGate1: () => Promise<void>;
  onApproveGate2: () => Promise<void>;
  onApproveGate3: () => Promise<void>;
  onExportFormalDocx: () => Promise<void>;
  submitting: boolean;
}

export interface CommandPaletteProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  projects: ProjectListItem[];
  activeProjectId: string | null;
  summary: ProjectWorkspaceSummary | null;
  reportView: ReportViewResponse | null;
  paperFont: 'serif' | 'sans';
  onSelectProject: (projectId: string) => void;
  onSelectStage: (stage: StageKey) => void;
  onJumpSection: (sectionCode: string) => void;
  onInspectStandard: (query: string) => void;
  onOpenUpload: () => void;
  onOpenLedger: () => void;
  onTogglePaperFont: () => void;
  onOpenShowcase?: () => void;
}

export interface UploadDialogProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  onUploaded: (newSummary: ProjectWorkspaceSummary) => Promise<void>;
}

export interface LedgerSheetProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  summary: ProjectWorkspaceSummary | null;
  onNavigateStage: (stage: StageKey) => void;
  onOpenSourcePreview: (target: SourcePreviewTarget) => void;
}

export interface StandardInspectorDialogProps {
  query: string | null;
  projectId?: string | null;
  sectionCode?: string | null;
  onClose: () => void;
  onOpenSourcePreview?: (target: SourcePreviewTarget) => void;
}

export interface SourcePreviewSheetProps {
  projectId: string | null;
  target: SourcePreviewTarget | null;
  onClose: () => void;
}

export interface Stage01InboxProps {
  summary: ProjectWorkspaceSummary;
  draft: Stage1DraftState;
  onChangeDraft: (updater: (prev: Stage1DraftState) => Stage1DraftState) => void;
  onOpenSourcePreview: (target: SourcePreviewTarget) => void;
  onJumpSection?: (sectionCode: string) => void;
}

export interface Stage02ContractProps {
  summary: ProjectWorkspaceSummary;
  draft: Stage2DraftState;
  onChangeDraft: (updater: (prev: Stage2DraftState) => Stage2DraftState) => void;
  onInspectStandard: (query: string) => void;
  onOpenSourcePreview: (target: SourcePreviewTarget) => void;
}

export interface Stage03EditorialProps {
  projectId: string;
  summary: ProjectWorkspaceSummary;
  reportView: ReportViewResponse | null;
  activeSectionCode: string | null;
  paperFont: 'serif' | 'sans';
  generationProgress: GenerationProgressResponse | null;
  onSelectSection: (sectionCode: string) => void;
  onTogglePaperFont: (font: 'serif' | 'sans') => void;
  onNavigateStage: (stage: StageKey) => void;
  onStartGeneration: (req: GenerateRequest) => Promise<void>;
  onSectionMutated: (updatedSection: SectionViewItem) => Promise<void>;
  onInspectStandard: (query: string) => void;
  onOpenSourcePreview: (target: SourcePreviewTarget) => void;
  onEditorDirtyChange?: (dirty: boolean) => void;
}

export interface Stage04ExportProps {
  projectId: string;
  summary: ProjectWorkspaceSummary;
  reportView: ReportViewResponse | null;
  draft: Stage4DraftState;
  lastExport: ExportResponse | null;
  submitting: boolean;
  onChangeDraft: (updater: (prev: Stage4DraftState) => Stage4DraftState) => void;
  onJumpSection: (sectionCode: string) => void;
  onInspectStandard: (query: string) => void;
  onApproveGate3: () => Promise<void>;
  onExport: (
    allowDraftWatermark: boolean,
    options?: {
      agencyProfile?: AgencySignatoryProfile;
      expertReviewItems?: ExpertReviewModifyItem[];
    },
  ) => Promise<void>;
}
