import * as React from 'react';
import { AlertTriangle, FolderPlus, Loader2 } from 'lucide-react';
import { toast } from 'sonner';

import { BottomActionBar } from '@/components/shell/BottomActionBar';
import { CommandPalette } from '@/components/shell/CommandPalette';
import { LedgerSheet } from '@/components/shell/LedgerSheet';
import { SourcePreviewSheet } from '@/components/shell/SourcePreviewSheet';
import { StandardInspectorDialog } from '@/components/shell/StandardInspectorDialog';
import { StudioHeader } from '@/components/shell/StudioHeader';
import { UploadDialog } from '@/components/shell/UploadDialog';
import { Stage01Inbox } from '@/components/stages/Stage01Inbox';
import { Stage02Contract } from '@/components/stages/Stage02Contract';
import { Stage03Editorial } from '@/components/stages/Stage03Editorial';
import { Stage04Export } from '@/components/stages/Stage04Export';
import { Button } from '@/components/ui/button';
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog';
import { Toaster } from '@/components/ui/sonner';
import { TooltipProvider } from '@/components/ui/tooltip';
import { ComponentShowcaseDialog } from '@/design-system/ComponentShowcaseDialog';
import * as api from '@/lib/api';
import type {
  Stage1DraftState,
  Stage2DraftState,
  Stage4DraftState,
} from '@/types/props';
import type {
  AgencySignatoryProfile,
  ExpertReviewModifyItem,
  ExportRequest,
  ExportResponse,
  GenerateRequest,
  GenerationProgressResponse,
  ProjectListItem,
  ProjectWorkspaceSummary,
  ReportViewResponse,
  SectionViewItem,
  SourcePreviewTarget,
  StageKey,
} from '@/types/workbench';

const VALID_STAGES: StageKey[] = ['01', '02', '03', '04'];

const STAGE_LABELS: Record<StageKey, string> = {
  '01': '01 收资裁决',
  '02': '02 方案契约',
  '03': '03 纸面精修',
  '04': '04 终审交付',
};

function stableRecordJson<T>(record: Record<string, T>): string {
  const keys = Object.keys(record).sort();
  const ordered: Record<string, T> = {};
  for (const k of keys) {
    ordered[k] = record[k];
  }
  return JSON.stringify(ordered);
}

function cloneStage1Draft(src: Stage1DraftState): Stage1DraftState {
  return {
    conflictSelections: { ...src.conflictSelections },
    ocrOverrides: { ...src.ocrOverrides },
    gapPolicies: { ...src.gapPolicies },
    signer: src.signer,
  };
}

function cloneStage2Draft(src: Stage2DraftState): Stage2DraftState {
  return {
    projectNature: src.projectNature,
    riskLevel: src.riskLevel,
    unitContracts: src.unitContracts.map((u) => ({ ...u })),
    focusHazards: [...src.focusHazards],
    suggestedItems: [...src.suggestedItems],
    filteredItems: [...src.filteredItems],
    signer: src.signer,
  };
}

function cloneStage4Draft(src: Stage4DraftState): Stage4DraftState {
  return {
    ackDesignAdvisories: src.ackDesignAdvisories,
    signer: src.signer,
    agencyProfile: { ...(src.agencyProfile || {}) },
    expertReviewItems: (src.expertReviewItems || []).map((item) => ({ ...item })),
  };
}

function cleanAgencyProfile(
  profile?: AgencySignatoryProfile,
): AgencySignatoryProfile | undefined {
  if (!profile) return undefined;
  const cleaned: AgencySignatoryProfile = {};
  const keys: Array<keyof AgencySignatoryProfile> = [
    'agency_name',
    'agency_qualification_code',
    'report_code',
    'project_leader',
    'report_authors',
    'reviewer_tier1',
    'reviewer_tier2',
    'approver_tier3',
  ];
  let hasAny = false;
  for (const key of keys) {
    const val = profile[key]?.trim();
    if (val) {
      cleaned[key] = val;
      hasAny = true;
    }
  }
  return hasAny ? cleaned : undefined;
}

function cleanExpertReviewItems(
  items?: ExpertReviewModifyItem[],
): ExpertReviewModifyItem[] {
  if (!items || items.length === 0) return [];
  const filtered = items.filter(
    (item) =>
      item.expert_opinion.trim() ||
      item.modification_summary.trim() ||
      item.target_section_or_page.trim(),
  );
  return filtered.map((item, idx) => ({
    seq_no: idx + 1,
    expert_opinion: item.expert_opinion.trim(),
    modification_summary: item.modification_summary.trim(),
    target_section_or_page: item.target_section_or_page.trim(),
  }));
}

function normalizeUnitsForDiff(units: Stage2DraftState['unitContracts']): string {
  return JSON.stringify(
    units.map((u) => ({
      unit_id: u.unit_id,
      in_scope: u.in_scope,
      exclusion_reason: u.in_scope ? '' : u.exclusion_reason || '',
    })),
  );
}

function parseUrlParams(): {
  project: string | null;
  stage: StageKey | null;
  sec: string | null;
} {
  const params = new URLSearchParams(window.location.search);
  const rawProject = params.get('project')?.trim() || null;
  const rawStage = params.get('stage')?.trim() || null;
  const rawSec = params.get('sec')?.trim() || null;
  const stage =
    rawStage && VALID_STAGES.includes(rawStage as StageKey)
      ? (rawStage as StageKey)
      : null;
  return { project: rawProject, stage, sec: rawSec };
}

function defaultStageForSummary(summary: ProjectWorkspaceSummary): StageKey {
  if (summary.gate1.status !== 'approved') return '01';
  if (summary.gate2.status !== 'approved') return '02';
  return '03';
}

function buildStage1Draft(summary: ProjectWorkspaceSummary): Stage1DraftState {
  const conflictSelections: Record<string, number> = {};
  for (const c of summary.gate1.conflicts) {
    conflictSelections[c.conflict_id] = c.selected_index;
  }
  const ocrOverrides: Record<string, string> = {};
  for (const o of summary.gate1.ocr_checks) {
    ocrOverrides[o.check_id] = o.current_value;
  }
  const gapPolicies: Record<string, 'pass_with_advice' | 'block_company'> = {};
  for (const g of summary.gate1.gap_decisions) {
    gapPolicies[g.gap_id] = g.policy;
  }
  return {
    conflictSelections,
    ocrOverrides,
    gapPolicies,
    signer: summary.gate1.approved_by || '项目负责人',
  };
}

function buildStage2Draft(summary: ProjectWorkspaceSummary): Stage2DraftState {
  return {
    projectNature: summary.gate2.project_nature,
    riskLevel: summary.gate2.risk_level,
    unitContracts: summary.gate2.unit_contracts.map((u) => ({ ...u })),
    focusHazards: [...summary.gate2.hazard_funnel.focus_hazards],
    suggestedItems: [...summary.gate2.hazard_funnel.suggested_items],
    filteredItems: [...summary.gate2.hazard_funnel.filtered_items],
    signer: summary.gate2.approved_by || '技术负责人',
  };
}

function buildStage4Draft(summary: ProjectWorkspaceSummary): Stage4DraftState {
  return {
    ackDesignAdvisories: Boolean(summary.gate3.acknowledge_design_advisories),
    signer: summary.gate3.approved_by || '技术负责人',
    agencyProfile: { ...(summary.gate3.agency_profile || {}) },
    expertReviewItems: (summary.gate3.expert_review_items || []).map((item, idx) => ({
      seq_no: item.seq_no ?? idx + 1,
      expert_opinion: item.expert_opinion || '',
      modification_summary: item.modification_summary || '',
      target_section_or_page: item.target_section_or_page || '',
    })),
  };
}

const EMPTY_STAGE1_DRAFT: Stage1DraftState = {
  conflictSelections: {},
  ocrOverrides: {},
  gapPolicies: {},
  signer: '项目负责人',
};

const EMPTY_STAGE2_DRAFT: Stage2DraftState = {
  projectNature: '扩建',
  riskLevel: '职业病危害严重',
  unitContracts: [],
  focusHazards: [],
  suggestedItems: [],
  filteredItems: [],
  signer: '技术负责人',
};

const EMPTY_STAGE4_DRAFT: Stage4DraftState = {
  ackDesignAdvisories: false,
  signer: '技术负责人',
  agencyProfile: {},
  expertReviewItems: [],
};

function isEditableElement(target: EventTarget | null): boolean {
  if (!(target instanceof HTMLElement)) return false;
  const tag = target.tagName;
  if (tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT') return true;
  if (target.isContentEditable) return true;
  return Boolean(target.closest('[contenteditable="true"]'));
}

export function App() {
  const [projects, setProjects] = React.useState<ProjectListItem[]>([]);
  const [activeProjectId, setActiveProjectId] = React.useState<string | null>(null);
  const [summary, setSummary] = React.useState<ProjectWorkspaceSummary | null>(null);
  const [reportView, setReportView] = React.useState<ReportViewResponse | null>(null);
  const [generationProgress, setGenerationProgress] =
    React.useState<GenerationProgressResponse | null>(null);
  const [lastExport, setLastExport] = React.useState<ExportResponse | null>(null);

  const [activeStage, setActiveStage] = React.useState<StageKey>('01');
  const [activeSectionCode, setActiveSectionCode] = React.useState<string | null>(null);
  const [paperFont, setPaperFont] = React.useState<'serif' | 'sans'>('serif');

  const [stage1Draft, setStage1Draft] = React.useState<Stage1DraftState>(EMPTY_STAGE1_DRAFT);
  const [stage2Draft, setStage2Draft] = React.useState<Stage2DraftState>(EMPTY_STAGE2_DRAFT);
  const [stage4Draft, setStage4Draft] = React.useState<Stage4DraftState>(EMPTY_STAGE4_DRAFT);

  // Baseline snapshots for accurate unsaved-draft dirty tracking
  const [stage1Baseline, setStage1Baseline] =
    React.useState<Stage1DraftState>(EMPTY_STAGE1_DRAFT);
  const [stage2Baseline, setStage2Baseline] =
    React.useState<Stage2DraftState>(EMPTY_STAGE2_DRAFT);
  const [stage4Baseline, setStage4Baseline] =
    React.useState<Stage4DraftState>(EMPTY_STAGE4_DRAFT);
  const [stage3EditorDirty, setStage3EditorDirty] = React.useState(false);

  // Navigation confirmation dialog state when unsaved changes exist
  const [pendingNav, setPendingNav] = React.useState<{
    description: string;
    execute: () => void;
  } | null>(null);

  const [bootLoading, setBootLoading] = React.useState(true);
  const [workspaceLoading, setWorkspaceLoading] = React.useState(false);
  const [submitting, setSubmitting] = React.useState(false);
  const [hydrated, setHydrated] = React.useState(false);

  // Shell overlays
  const [uploadOpen, setUploadOpen] = React.useState(false);
  const [commandOpen, setCommandOpen] = React.useState(false);
  const [ledgerOpen, setLedgerOpen] = React.useState(false);
  const [showcaseOpen, setShowcaseOpen] = React.useState(false);
  const [inspectQuery, setInspectQuery] = React.useState<string | null>(null);
  const [sourcePreviewTarget, setSourcePreviewTarget] =
    React.useState<SourcePreviewTarget | null>(null);

  const loadSeqRef = React.useRef(0);

  const dirtyByStage = React.useMemo<Record<StageKey, boolean>>(() => {
    if (!summary) {
      return { '01': false, '02': false, '03': false, '04': false };
    }
    const dirty01 =
      stableRecordJson(stage1Draft.conflictSelections) !==
        stableRecordJson(stage1Baseline.conflictSelections) ||
      stableRecordJson(stage1Draft.ocrOverrides) !==
        stableRecordJson(stage1Baseline.ocrOverrides) ||
      stableRecordJson(stage1Draft.gapPolicies) !==
        stableRecordJson(stage1Baseline.gapPolicies);

    const dirty02 =
      stage2Draft.projectNature !== stage2Baseline.projectNature ||
      stage2Draft.riskLevel !== stage2Baseline.riskLevel ||
      normalizeUnitsForDiff(stage2Draft.unitContracts) !==
        normalizeUnitsForDiff(stage2Baseline.unitContracts) ||
      JSON.stringify(stage2Draft.focusHazards.map((h) => h.name).sort()) !==
        JSON.stringify(stage2Baseline.focusHazards.map((h) => h.name).sort()) ||
      JSON.stringify(stage2Draft.filteredItems.map((h) => h.name).sort()) !==
        JSON.stringify(stage2Baseline.filteredItems.map((h) => h.name).sort());

    const dirty03 = stage3EditorDirty;

    const dirty04 =
      stage4Draft.ackDesignAdvisories !== Boolean(summary.gate3.acknowledge_design_advisories) ||
      JSON.stringify(cleanAgencyProfile(stage4Draft.agencyProfile) || {}) !==
        JSON.stringify(cleanAgencyProfile(stage4Baseline.agencyProfile) || {}) ||
      JSON.stringify(stage4Draft.expertReviewItems) !==
        JSON.stringify(stage4Baseline.expertReviewItems);

    return {
      '01': dirty01,
      '02': dirty02,
      '03': dirty03,
      '04': dirty04,
    };
  }, [
    summary,
    stage1Draft,
    stage1Baseline,
    stage2Draft,
    stage2Baseline,
    stage3EditorDirty,
    stage4Draft,
    stage4Baseline,
  ]);

  const hasAnyDirty =
    dirtyByStage['01'] || dirtyByStage['02'] || dirtyByStage['03'] || dirtyByStage['04'];

  const dirtyByStageRef = React.useRef(dirtyByStage);
  dirtyByStageRef.current = dirtyByStage;

  // Browser tab close / reload guard when any stage has unsaved changes
  React.useEffect(() => {
    if (!hasAnyDirty) return;
    const handleBeforeUnload = (e: BeforeUnloadEvent) => {
      e.preventDefault();
      e.returnValue = '';
    };
    window.addEventListener('beforeunload', handleBeforeUnload);
    return () => window.removeEventListener('beforeunload', handleBeforeUnload);
  }, [hasAnyDirty]);

  const syncDraftsFromSummary = React.useCallback(
    (
      nextSummary: ProjectWorkspaceSummary,
      options?: { preserveDirty?: boolean; forceResetStages?: StageKey[] },
    ) => {
      const next1 = buildStage1Draft(nextSummary);
      const next2 = buildStage2Draft(nextSummary);
      const next4 = buildStage4Draft(nextSummary);

      setStage1Baseline(cloneStage1Draft(next1));
      setStage2Baseline(cloneStage2Draft(next2));
      setStage4Baseline(cloneStage4Draft(next4));

      const preserve = Boolean(options?.preserveDirty);
      const force = new Set(options?.forceResetStages ?? []);
      const curDirty = dirtyByStageRef.current;

      if (!preserve || force.has('01') || !curDirty['01']) {
        setStage1Draft(cloneStage1Draft(next1));
      }
      if (!preserve || force.has('02') || !curDirty['02']) {
        setStage2Draft(cloneStage2Draft(next2));
      }
      if (!preserve || force.has('04') || !curDirty['04']) {
        setStage4Draft(cloneStage4Draft(next4));
      }
    },
    [],
  );

  const refreshProjectList = React.useCallback(async (): Promise<ProjectListItem[]> => {
    const list = await api.listProjects();
    setProjects(list);
    return list;
  }, []);

  const loadWorkspace = React.useCallback(
    async (
      pid: string,
      options?: { preferredStage?: StageKey | null; preferredSec?: string | null },
    ) => {
      const seq = ++loadSeqRef.current;
      setWorkspaceLoading(true);
      setLastExport(null);
      setSourcePreviewTarget(null);
      try {
        const [ws, rv, gen] = await Promise.all([
          api.getProjectWorkspace(pid),
          api.getReportView(pid).catch(() => null),
          api.getGenerationStatus(pid).catch(() => null),
        ]);
        if (seq !== loadSeqRef.current) return;
        setActiveProjectId(pid);
        setSummary(ws);
        setReportView(rv);
        setGenerationProgress(gen);
        setStage3EditorDirty(false);
        syncDraftsFromSummary(ws);

        const nextStage = options?.preferredStage ?? defaultStageForSummary(ws);
        setActiveStage(nextStage);

        const sections = rv?.sections ?? [];
        if (
          options?.preferredSec &&
          sections.some((s) => s.section_code === options.preferredSec)
        ) {
          setActiveSectionCode(options.preferredSec);
        } else {
          setActiveSectionCode(sections[0]?.section_code ?? null);
        }
      } catch (err) {
        if (seq !== loadSeqRef.current) return;
        toast.error(err instanceof Error ? err.message : '加载项目工作台失败');
      } finally {
        if (seq === loadSeqRef.current) {
          setWorkspaceLoading(false);
        }
      }
    },
    [syncDraftsFromSummary],
  );

  // Initial mount: read URL deep-link (?project=...&stage=...&sec=...) & boot projects
  React.useEffect(() => {
    let cancelled = false;
    (async () => {
      const initial = parseUrlParams();
      try {
        const list = await api.listProjects();
        if (cancelled) return;
        setProjects(list);

        const targetPid =
          (initial.project && list.some((p) => p.project_id === initial.project)
            ? initial.project
            : initial.project || list[0]?.project_id) ?? null;

        if (targetPid) {
          await loadWorkspace(targetPid, {
            preferredStage: initial.stage,
            preferredSec: initial.sec,
          });
        }
      } catch (err) {
        if (!cancelled) {
          toast.error(err instanceof Error ? err.message : '初始化项目列表失败');
        }
      } finally {
        if (!cancelled) {
          setBootLoading(false);
          setHydrated(true);
        }
      }
    })();

    return () => {
      cancelled = true;
    };
  }, [loadWorkspace]);

  // URL Deep-Linking: sync state -> URL query params via replaceState
  React.useEffect(() => {
    if (!hydrated || !activeProjectId) return;
    const params = new URLSearchParams(window.location.search);
    params.set('project', activeProjectId);
    params.set('stage', activeStage);
    if (activeStage === '03' && activeSectionCode) {
      params.set('sec', activeSectionCode);
    } else {
      params.delete('sec');
    }
    const nextSearch = `?${params.toString()}`;
    if (window.location.search !== nextSearch) {
      const nextUrl = `${window.location.pathname}${nextSearch}${window.location.hash}`;
      window.history.replaceState(null, '', nextUrl);
    }
  }, [hydrated, activeProjectId, activeStage, activeSectionCode]);

  // URL Deep-Linking: popstate listener
  React.useEffect(() => {
    const handlePopState = () => {
      const next = parseUrlParams();
      if (next.project && next.project !== activeProjectId) {
        void loadWorkspace(next.project, {
          preferredStage: next.stage,
          preferredSec: next.sec,
        });
        return;
      }
      if (next.stage) {
        setActiveStage(next.stage);
      }
      if (next.sec) {
        setActiveSectionCode(next.sec);
      }
    };
    window.addEventListener('popstate', handlePopState);
    return () => window.removeEventListener('popstate', handlePopState);
  }, [activeProjectId, loadWorkspace]);

  // Global Keyboard Shortcuts: Cmd/Ctrl+K, Alt+1..4, [ / ] in Stage 03
  React.useEffect(() => {
    const handleKeyDown = (e: KeyboardEvent) => {
      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === 'k') {
        e.preventDefault();
        setCommandOpen((open) => !open);
        return;
      }

      if (isEditableElement(e.target)) return;

      if (e.altKey && !e.metaKey && !e.ctrlKey && !e.shiftKey) {
        if (e.key === '1' || e.key === '2' || e.key === '3' || e.key === '4') {
          e.preventDefault();
          const targetStage = `0${e.key}` as StageKey;
          if (activeStage === '03' && targetStage !== '03' && dirtyByStageRef.current['03']) {
            setPendingNav({
              description:
                '当前 03 纸面精修的正文编辑器存在尚未保存的文字修改，切换阶段后未保存内容将被丢弃。',
              execute: () => {
                setStage3EditorDirty(false);
                setActiveStage(targetStage);
              },
            });
          } else {
            setActiveStage(targetStage);
          }
          return;
        }
      }

      if (
        !e.metaKey &&
        !e.ctrlKey &&
        !e.altKey &&
        activeStage === '03' &&
        (e.key === '[' || e.key === ']')
      ) {
        const secs = reportView?.sections ?? [];
        if (secs.length === 0) return;
        const curIdx = secs.findIndex((s) => s.section_code === activeSectionCode);
        const safeIdx = curIdx >= 0 ? curIdx : 0;
        const targetIdx =
          e.key === '['
            ? Math.max(0, safeIdx - 1)
            : Math.min(secs.length - 1, safeIdx + 1);
        if (targetIdx !== safeIdx) {
          e.preventDefault();
          const nextCode = secs[targetIdx].section_code;
          if (dirtyByStageRef.current['03']) {
            setPendingNav({
              description:
                '当前章节的正文编辑器存在尚未保存的文字修改，切换章节后未保存内容将被丢弃。',
              execute: () => {
                setStage3EditorDirty(false);
                setActiveSectionCode(nextCode);
              },
            });
          } else {
            setActiveSectionCode(nextCode);
          }
        }
      }
    };

    window.addEventListener('keydown', handleKeyDown);
    return () => window.removeEventListener('keydown', handleKeyDown);
  }, [activeStage, activeSectionCode, reportView]);

  // Poll generation status every 1200ms while generationProgress?.is_running
  React.useEffect(() => {
    if (!activeProjectId || !generationProgress?.is_running) return;
    let active = true;

    const timer = window.setInterval(() => {
      void (async () => {
        try {
          const status = await api.getGenerationStatus(activeProjectId);
          if (!active) return;
          setGenerationProgress(status);

          if (!status.is_running) {
            window.clearInterval(timer);
            const [ws, rv] = await Promise.all([
              api.getProjectWorkspace(activeProjectId),
              api.getReportView(activeProjectId).catch(() => null),
            ]);
            if (!active) return;
            setSummary(ws);
            setReportView(rv);
            // Poll Protection: never overwrite dirty Stage 01 / 02 / 04 drafts
            syncDraftsFromSummary(ws, { preserveDirty: true });
            if (rv && rv.sections.length > 0) {
              setActiveSectionCode((prev) =>
                prev && rv.sections.some((s) => s.section_code === prev)
                  ? prev
                  : rv.sections[0].section_code,
              );
            }
            void refreshProjectList();

            if (status.error) {
              toast.error(`受控成文异常终止：${status.error}`);
            } else {
              toast.success('受控成文已完成，章节与工程附表已刷新');
            }
          }
        } catch {
          // Transient polling error; keep polling on next tick
        }
      })();
    }, 1200);

    return () => {
      active = false;
      window.clearInterval(timer);
    };
  }, [activeProjectId, generationProgress?.is_running, syncDraftsFromSummary, refreshProjectList]);

  // Handlers (with unsaved-draft navigation guards)
  const handleSelectProject = React.useCallback(
    (pid: string) => {
      if (pid === activeProjectId) return;
      const curDirty = dirtyByStageRef.current;
      const dirtyStageNames = VALID_STAGES.filter((st) => curDirty[st]).map(
        (st) => STAGE_LABELS[st],
      );
      if (dirtyStageNames.length > 0) {
        setPendingNav({
          description: `当前项目在「${dirtyStageNames.join('、')}」存在尚未提交保存的本地修改，切换项目后这些修改将被丢弃。`,
          execute: () => {
            setStage3EditorDirty(false);
            void loadWorkspace(pid);
          },
        });
        return;
      }
      void loadWorkspace(pid);
    },
    [activeProjectId, loadWorkspace],
  );

  const handleSelectStage = React.useCallback(
    (nextStage: StageKey) => {
      if (nextStage === activeStage) return;
      if (activeStage === '03' && dirtyByStageRef.current['03']) {
        setPendingNav({
          description:
            '当前 03 纸面精修的正文编辑器存在尚未保存的文字修改，离开后未保存内容将被丢弃。',
          execute: () => {
            setStage3EditorDirty(false);
            setActiveStage(nextStage);
          },
        });
        return;
      }
      setActiveStage(nextStage);
    },
    [activeStage],
  );

  const handleSelectSection = React.useCallback(
    (sectionCode: string) => {
      if (sectionCode === activeSectionCode) return;
      if (dirtyByStageRef.current['03']) {
        setPendingNav({
          description:
            '当前章节的正文编辑器存在尚未保存的文字修改，切换章节后未保存内容将被丢弃。',
          execute: () => {
            setStage3EditorDirty(false);
            setActiveSectionCode(sectionCode);
          },
        });
        return;
      }
      setActiveSectionCode(sectionCode);
    },
    [activeSectionCode],
  );

  const handleDiscardCurrentStageDraft = React.useCallback(() => {
    if (activeStage === '01') {
      setStage1Draft(cloneStage1Draft(stage1Baseline));
      toast.info('已放弃 01 收资裁决的未保存修改');
    } else if (activeStage === '02') {
      setStage2Draft(cloneStage2Draft(stage2Baseline));
      toast.info('已放弃 02 方案契约的未保存修改');
    } else if (activeStage === '04') {
      setStage4Draft(cloneStage4Draft(stage4Baseline));
      toast.info('已放弃 04 终审交付的未保存修改');
    }
  }, [activeStage, stage1Baseline, stage2Baseline, stage4Baseline]);

  const handleUploaded = React.useCallback(
    async (newSummary: ProjectWorkspaceSummary) => {
      await refreshProjectList();
      await loadWorkspace(newSummary.project_id, { preferredStage: '01' });
      toast.success(`已创建并解析项目「${newSummary.project_title}」`);
    },
    [refreshProjectList, loadWorkspace],
  );

  const handleJumpSection = React.useCallback(
    (sectionCode: string) => {
      if (
        activeStage === '03' &&
        sectionCode !== activeSectionCode &&
        dirtyByStageRef.current['03']
      ) {
        setPendingNav({
          description:
            '当前章节的正文编辑器存在尚未保存的文字修改，跳转章节后未保存内容将被丢弃。',
          execute: () => {
            setStage3EditorDirty(false);
            setActiveStage('03');
            setActiveSectionCode(sectionCode);
          },
        });
        return;
      }
      setActiveStage('03');
      setActiveSectionCode(sectionCode);
    },
    [activeStage, activeSectionCode],
  );

  const handleApproveGate1 = React.useCallback(async () => {
    if (!activeProjectId || submitting) return;
    setSubmitting(true);
    try {
      const updated = await api.approveGate1(activeProjectId, {
        conflict_selections: stage1Draft.conflictSelections,
        ocr_overrides: stage1Draft.ocrOverrides,
        gap_policies: stage1Draft.gapPolicies,
        approved_by: stage1Draft.signer.trim() || '项目负责人',
      });
      setSummary(updated);
      syncDraftsFromSummary(updated, { preserveDirty: true, forceResetStages: ['01'] });
      void refreshProjectList();

      const hasBlockingGap = Object.values(stage1Draft.gapPolicies).includes('block_company');
      if (hasBlockingGap || updated.gate1.status === 'blocked') {
        toast.info('已记录资料缺口阻断项，请导出补充资料沟通单催收企业补充');
      } else {
        setActiveStage('02');
        toast.success('Gate 1 收资裁决已签批，已进入 02 方案契约');
      }
    } catch (err) {
      toast.error(err instanceof Error ? err.message : 'Gate 1 签批失败');
    } finally {
      setSubmitting(false);
    }
  }, [activeProjectId, submitting, stage1Draft, syncDraftsFromSummary, refreshProjectList]);

  const handleApproveGate2 = React.useCallback(async () => {
    if (!activeProjectId || submitting) return;
    setSubmitting(true);
    try {
      const updated = await api.approveGate2(activeProjectId, {
        project_nature: stage2Draft.projectNature,
        risk_level: stage2Draft.riskLevel,
        unit_updates: stage2Draft.unitContracts.map((u) => ({
          unit_id: u.unit_id,
          in_scope: u.in_scope,
          exclusion_reason: u.in_scope ? null : u.exclusion_reason || null,
        })),
        focus_hazard_names: stage2Draft.focusHazards.map((h) => h.name),
        excluded_hazard_names: stage2Draft.filteredItems.map((h) => h.name),
        approved_by: stage2Draft.signer.trim() || '技术负责人',
      });
      setSummary(updated);
      syncDraftsFromSummary(updated, { preserveDirty: true, forceResetStages: ['02'] });
      const rv = await api.getReportView(activeProjectId).catch(() => null);
      if (rv) {
        setReportView(rv);
        if (rv.sections.length > 0) {
          setActiveSectionCode((prev) =>
            prev && rv.sections.some((s) => s.section_code === prev)
              ? prev
              : rv.sections[0].section_code,
          );
        }
      }
      void refreshProjectList();
      setActiveStage('03');
      toast.success('Gate 2 方案契约已签批冻结，已解锁 03 纸面精修');
    } catch (err) {
      toast.error(err instanceof Error ? err.message : 'Gate 2 签批失败');
    } finally {
      setSubmitting(false);
    }
  }, [activeProjectId, submitting, stage2Draft, syncDraftsFromSummary, refreshProjectList]);

  const handleApproveGate3 = React.useCallback(async () => {
    if (!activeProjectId || submitting) return;
    setSubmitting(true);
    try {
      const updated = await api.approveGate3(activeProjectId, {
        acknowledge_design_advisories: stage4Draft.ackDesignAdvisories,
        approved_by: stage4Draft.signer.trim() || '技术负责人',
      });
      setSummary(updated);
      syncDraftsFromSummary(updated, { preserveDirty: true, forceResetStages: ['04'] });
      void refreshProjectList();
      toast.success('Gate 3 终审签批完成，正式备案导出已解锁');
    } catch (err) {
      toast.error(err instanceof Error ? err.message : 'Gate 3 终审签批失败');
    } finally {
      setSubmitting(false);
    }
  }, [activeProjectId, submitting, stage4Draft, syncDraftsFromSummary, refreshProjectList]);

  const handleExport = React.useCallback(
    async (
      allowDraftWatermark: boolean,
      options?: {
        agencyProfile?: AgencySignatoryProfile;
        expertReviewItems?: ExpertReviewModifyItem[];
      },
    ) => {
      if (!activeProjectId || submitting) return;
      setSubmitting(true);
      try {
        const effectiveAgency = cleanAgencyProfile(
          options?.agencyProfile ?? stage4Draft.agencyProfile,
        );
        const effectiveExpertItems = cleanExpertReviewItems(
          options?.expertReviewItems ?? stage4Draft.expertReviewItems,
        );
        const payload: ExportRequest = {
          allow_draft_watermark: allowDraftWatermark,
          ...(effectiveAgency ? { agency_profile: effectiveAgency } : {}),
          ...(effectiveExpertItems.length > 0
            ? { expert_review_items: effectiveExpertItems }
            : {}),
        };
        const res = await api.exportReport(activeProjectId, payload);
        setLastExport(res);
        const ws = await api.getProjectWorkspace(activeProjectId);
        setSummary(ws);
        syncDraftsFromSummary(ws, { preserveDirty: true });
        setStage4Baseline((prev) => ({
          ...prev,
          agencyProfile: { ...(effectiveAgency || prev.agencyProfile) },
          expertReviewItems:
            effectiveExpertItems.length > 0
              ? effectiveExpertItems.map((item) => ({ ...item }))
              : [...stage4Draft.expertReviewItems],
        }));
        void refreshProjectList();
        toast.success(
          allowDraftWatermark
            ? '带水印预览草稿 (.docx) 与辅助底稿已生成'
            : '正式备案报告 (.docx) 与全套溯源底稿已导出',
        );
      } catch (err) {
        toast.error(err instanceof Error ? err.message : '报告导出失败');
      } finally {
        setSubmitting(false);
      }
    },
    [
      activeProjectId,
      submitting,
      stage4Draft.agencyProfile,
      stage4Draft.expertReviewItems,
      syncDraftsFromSummary,
      refreshProjectList,
    ],
  );

  const handleStartGeneration = React.useCallback(
    async (req: GenerateRequest) => {
      if (!activeProjectId) return;
      try {
        const progress = await api.startGeneration(activeProjectId, req);
        setGenerationProgress(progress);
        toast.info('已启动受控成文引擎，正在实时同步进度...');
      } catch (err) {
        toast.error(err instanceof Error ? err.message : '启动受控成文失败');
      }
    },
    [activeProjectId],
  );

  const handleSectionMutated = React.useCallback(
    async (updatedSection: SectionViewItem) => {
      setReportView((prev) => {
        if (!prev) return prev;
        return {
          ...prev,
          sections: prev.sections.map((s) =>
            s.section_code === updatedSection.section_code ? updatedSection : s,
          ),
        };
      });
      if (!activeProjectId) return;
      try {
        const [ws, rv] = await Promise.all([
          api.getProjectWorkspace(activeProjectId),
          api.getReportView(activeProjectId),
        ]);
        setSummary(ws);
        setReportView(rv);
      } catch {
        // Optimistic update already applied
      }
    },
    [activeProjectId],
  );

  return (
    <TooltipProvider delayDuration={200}>
      <div className="min-h-screen h-screen flex flex-col bg-background text-foreground overflow-hidden">
        <StudioHeader
          projects={projects}
          activeProjectId={activeProjectId}
          summary={summary}
          activeStage={activeStage}
          dirtyByStage={dirtyByStage}
          onSelectProject={handleSelectProject}
          onSelectStage={handleSelectStage}
          onOpenUpload={() => setUploadOpen(true)}
          onOpenCommandPalette={() => setCommandOpen(true)}
          onOpenLedger={() => setLedgerOpen(true)}
          onOpenShowcase={() => setShowcaseOpen(true)}
        />

        <main className="pt-12 flex-1 min-h-0 overflow-hidden relative">
          {bootLoading || (workspaceLoading && !summary) ? (
            <div className="h-full flex items-center justify-center gap-2 text-xs text-muted-foreground">
              <Loader2 className="h-4 w-4 animate-spin text-blue-600 dark:text-blue-400" />
              <span>正在加载职业卫生评价工作台...</span>
            </div>
          ) : !summary || !activeProjectId ? (
            <div className="h-full flex items-center justify-center px-6">
              <div className="max-w-md w-full rounded-lg border border-border bg-card text-card-foreground p-8 text-center space-y-4 shadow-sm">
                <div className="mx-auto h-10 w-10 rounded-lg border border-border bg-muted flex items-center justify-center">
                  <FolderPlus className="h-5 w-5 text-blue-600 dark:text-blue-400" strokeWidth={1.75} />
                </div>
                <div className="space-y-1">
                  <h1 className="text-sm font-semibold text-foreground">尚无在编职业卫生评价项目</h1>
                  <p className="text-xs text-muted-foreground leading-relaxed">
                    上传企业立项备案、可研报告、现状评价、原辅料清单等任意格式压缩包或单文件，即可自动完成嗅探建账。
                  </p>
                </div>
                <Button size="sm" onClick={() => setUploadOpen(true)}>
                  上传企业收资并新建项目
                </Button>
              </div>
            </div>
          ) : (
            <>
              {activeStage === '01' ? (
                <div className="h-[calc(100vh-96px)] overflow-y-auto overscroll-contain">
                  <Stage01Inbox
                    summary={summary}
                    draft={stage1Draft}
                    onChangeDraft={setStage1Draft}
                    onOpenSourcePreview={(target) => setSourcePreviewTarget(target)}
                    onJumpSection={handleJumpSection}
                  />
                </div>
              ) : null}

              {activeStage === '02' ? (
                <Stage02Contract
                  summary={summary}
                  draft={stage2Draft}
                  onChangeDraft={setStage2Draft}
                  onInspectStandard={(q) => setInspectQuery(q)}
                  onOpenSourcePreview={(target) => setSourcePreviewTarget(target)}
                />
              ) : null}

              {activeStage === '03' ? (
                <Stage03Editorial
                  key={activeProjectId}
                  projectId={activeProjectId}
                  summary={summary}
                  reportView={reportView}
                  activeSectionCode={activeSectionCode}
                  paperFont={paperFont}
                  generationProgress={generationProgress}
                  onSelectSection={handleSelectSection}
                  onTogglePaperFont={setPaperFont}
                  onNavigateStage={handleSelectStage}
                  onStartGeneration={handleStartGeneration}
                  onSectionMutated={handleSectionMutated}
                  onInspectStandard={(q) => setInspectQuery(q)}
                  onOpenSourcePreview={(target) => setSourcePreviewTarget(target)}
                  onEditorDirtyChange={setStage3EditorDirty}
                />
              ) : null}

              {activeStage === '04' ? (
                <div className="h-[calc(100vh-96px)] overflow-y-auto overscroll-contain bg-background">
                  <Stage04Export
                    projectId={activeProjectId}
                    summary={summary}
                    reportView={reportView}
                    draft={stage4Draft}
                    lastExport={lastExport}
                    submitting={submitting}
                    onChangeDraft={setStage4Draft}
                    onJumpSection={handleJumpSection}
                    onInspectStandard={(q) => setInspectQuery(q)}
                    onApproveGate3={handleApproveGate3}
                    onExport={handleExport}
                  />
                </div>
              ) : null}
            </>
          )}
        </main>

        {summary && activeStage !== '03' ? (
          <BottomActionBar
            activeStage={activeStage}
            summary={summary}
            reportView={reportView}
            stage1Draft={stage1Draft}
            stage2Draft={stage2Draft}
            stage4Draft={stage4Draft}
            isCurrentStageDirty={dirtyByStage[activeStage]}
            onDiscardCurrentStageDraft={handleDiscardCurrentStageDraft}
            onStage1SignerChange={(val) =>
              setStage1Draft((prev) => ({ ...prev, signer: val }))
            }
            onStage2SignerChange={(val) =>
              setStage2Draft((prev) => ({ ...prev, signer: val }))
            }
            onStage4SignerChange={(val) =>
              setStage4Draft((prev) => ({ ...prev, signer: val }))
            }
            onApproveGate1={handleApproveGate1}
            onApproveGate2={handleApproveGate2}
            onApproveGate3={handleApproveGate3}
            onExportFormalDocx={() => handleExport(false)}
            submitting={submitting}
          />
        ) : null}

        {/* Global Overlays */}
        <CommandPalette
          open={commandOpen}
          onOpenChange={setCommandOpen}
          projects={projects}
          activeProjectId={activeProjectId}
          summary={summary}
          reportView={reportView}
          paperFont={paperFont}
          onSelectProject={handleSelectProject}
          onSelectStage={handleSelectStage}
          onJumpSection={handleJumpSection}
          onInspectStandard={(q) => setInspectQuery(q)}
          onOpenUpload={() => setUploadOpen(true)}
          onOpenLedger={() => setLedgerOpen(true)}
          onTogglePaperFont={() =>
            setPaperFont((prev) => (prev === 'serif' ? 'sans' : 'serif'))
          }
          onOpenShowcase={() => setShowcaseOpen(true)}
        />

        <UploadDialog
          open={uploadOpen}
          onOpenChange={setUploadOpen}
          onUploaded={handleUploaded}
        />

        <LedgerSheet
          open={ledgerOpen}
          onOpenChange={setLedgerOpen}
          summary={summary}
          onNavigateStage={handleSelectStage}
          onOpenSourcePreview={(target) => setSourcePreviewTarget(target)}
        />

        <ComponentShowcaseDialog open={showcaseOpen} onOpenChange={setShowcaseOpen} />

        <StandardInspectorDialog
          query={inspectQuery}
          projectId={activeProjectId}
          sectionCode={activeStage === '03' ? activeSectionCode : null}
          onClose={() => setInspectQuery(null)}
          onOpenSourcePreview={(target) => setSourcePreviewTarget(target)}
        />

        <SourcePreviewSheet
          projectId={activeProjectId}
          target={sourcePreviewTarget}
          onClose={() => setSourcePreviewTarget(null)}
        />

        {/* Unsaved Draft Navigation Guard Dialog */}
        <Dialog
          open={Boolean(pendingNav)}
          onOpenChange={(open) => {
            if (!open) setPendingNav(null);
          }}
        >
          <DialogContent className="sm:max-w-[440px] bg-card text-card-foreground border-border">
            <DialogHeader>
              <div className="flex items-center gap-2">
                <div className="h-7 w-7 rounded-md border border-amber-200 bg-amber-50 dark:border-amber-800/70 dark:bg-amber-950/50 flex items-center justify-center shrink-0">
                  <AlertTriangle className="h-4 w-4 text-amber-600 dark:text-amber-400" strokeWidth={1.75} />
                </div>
                <DialogTitle className="text-[15px] font-semibold text-foreground">
                  未保存修改提醒
                </DialogTitle>
              </div>
              <DialogDescription className="text-xs text-muted-foreground leading-relaxed pt-1">
                {pendingNav?.description}
              </DialogDescription>
            </DialogHeader>
            <DialogFooter className="gap-2 sm:gap-2 pt-2">
              <Button
                type="button"
                variant="outline"
                size="sm"
                onClick={() => setPendingNav(null)}
              >
                留在当前页
              </Button>
              <Button
                type="button"
                variant="destructive"
                size="sm"
                onClick={() => {
                  const action = pendingNav?.execute;
                  setPendingNav(null);
                  action?.();
                }}
              >
                继续离开并丢弃未保存内容
              </Button>
            </DialogFooter>
          </DialogContent>
        </Dialog>

        <Toaster position="bottom-right" />
      </div>
    </TooltipProvider>
  );
}

export default App;
