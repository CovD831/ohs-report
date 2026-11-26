import * as React from 'react';
import {
  AlertTriangle,
  ArrowUpRight,
  BookOpenCheck,
  Building2,
  CheckCircle2,
  ChevronDown,
  ChevronUp,
  ClipboardCheck,
  Clock,
  Download,
  Eye,
  FileCheck2,
  FileSpreadsheet,
  FileText,
  History,
  Loader2,
  Plus,
  RefreshCw,
  ShieldAlert,
  ShieldCheck,
  Sparkles,
  Trash2,
} from 'lucide-react';
import { toast } from 'sonner';

import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import { Checkbox } from '@/components/ui/checkbox';
import {
  Collapsible,
  CollapsibleContent,
  CollapsibleTrigger,
} from '@/components/ui/collapsible';
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog';
import { Input } from '@/components/ui/input';
import { Skeleton } from '@/components/ui/skeleton';
import { Textarea } from '@/components/ui/textarea';
import {
  KpiStatCard,
  SurfaceBody,
  SurfaceCard,
  SurfaceHeader,
} from '@/design-system';
import * as api from '@/lib/api';
import { cleanDisplayText, cn } from '@/lib/utils';
import type { Stage04ExportProps } from '@/types/props';
import type {
  AgencySignatoryProfile,
  ExpertReviewModifyItem,
  ProjectWorkspaceSummary,
} from '@/types/workbench';

interface DeliverableDescriptor {
  kind: 'report_docx' | 'draft_report_docx' | 'provenance_md' | 'gap_md' | 'review_log_md';
  title: string;
  subtitle: string;
  ext: string;
  isMarkdown?: boolean;
  optionalUntilGenerated?: boolean;
}

const DELIVERABLES: DeliverableDescriptor[] = [
  {
    kind: 'report_docx',
    title: '正式报告 Word',
    subtitle: '含三线工程附表与公文排版样式',
    ext: '.docx',
  },
  {
    kind: 'draft_report_docx',
    title: '带水印预览草稿 Word',
    subtitle: '供内部会审预审使用（含草稿水印）',
    ext: '.docx',
    optionalUntilGenerated: true,
  },
  {
    kind: 'provenance_md',
    title: '全链路溯源底稿',
    subtitle: '锁闭数值、原件定位与国标引用清单',
    ext: '.md',
    isMarkdown: true,
  },
  {
    kind: 'gap_md',
    title: '补充资料沟通单',
    subtitle: '企业待补收资清单与影响章节说明',
    ext: '.md',
    isMarkdown: true,
  },
  {
    kind: 'review_log_md',
    title: '三级审签留痕日志',
    subtitle: 'Gate 1~3 签批与人工修订审计日志',
    ext: '.md',
    isMarkdown: true,
  },
];

function inferSectionCodeFromViolation(
  violation: string,
  fallbackSections: Array<{ section_code: string; audit_violations: string[] }>,
): string {
  const knownCodes = new Set(fallbackSections.map((s) => s.section_code));

  // 1. Exact explicit markers: §6.1.1, § 6.1.1, [章节 6.1.1], 章节 6.1.1
  const explicitMatch = violation.match(/(?:§\s*|\[?章节\s*)(\d+(?:\.\d+)*)\]?/);
  if (explicitMatch?.[1]) {
    const candidate = explicitMatch[1];
    if (knownCodes.size === 0 || knownCodes.has(candidate)) {
      return candidate;
    }
  }

  // 2. Match against section's own audit_violations array directly
  const exactOwner = fallbackSections.find((s) =>
    s.audit_violations.some(
      (av) => av === violation || violation.includes(av) || av.includes(violation),
    ),
  );
  if (exactOwner) return exactOwner.section_code;

  // 3. Match leading prefix [6.1.1] only if it's a known section code (never standard codes like GBZ 2.1—2019)
  const prefixMatch = violation.match(/^\[(\d+(?:\.\d+)*)\]/);
  if (prefixMatch?.[1] && knownCodes.has(prefixMatch[1])) {
    return prefixMatch[1];
  }

  const firstAlertSection = fallbackSections.find((s) => s.audit_violations.length > 0);
  if (firstAlertSection) return firstAlertSection.section_code;

  return fallbackSections[0]?.section_code || '1.1';
}

function extractSectionCodeFromLocator(
  locator: string | null | undefined,
  knownCodes: Set<string>,
): string | null {
  if (!locator) return null;
  const cleaned = cleanDisplayText(locator).trim();
  if (!cleaned) return null;

  // Explicit markers like "章节 6.1.1", "正文 6.1.1", "§ 6.1.1", "§6.1.1", "第 6.1.1 节"
  const explicit = cleaned.match(/(?:章节|正文|§|第)\s*(\d+(?:\.\d+)*)(?:\s*节)?/);
  if (explicit?.[1]) {
    return explicit[1];
  }

  // Pure section code like "6.1.1"
  const standalone = cleaned.match(/^(\d+(?:\.\d+)+)$/);
  if (standalone?.[1] && (knownCodes.size === 0 || knownCodes.has(standalone[1]))) {
    return standalone[1];
  }

  return null;
}

function readRecordField(record: Record<string, unknown>, keys: string[]): string {
  for (const key of keys) {
    const val = record[key];
    if (typeof val === 'string' && val.trim()) return val.trim();
  }
  return '';
}

const AGENCY_FIELDS: Array<{
  key: keyof AgencySignatoryProfile;
  label: string;
  placeholder: string;
}> = [
  {
    key: 'agency_name',
    label: '评价机构名称',
    placeholder: '例：XX 职业卫生技术服务有限公司',
  },
  {
    key: 'agency_qualification_code',
    label: '资质证书编号',
    placeholder: '例：（苏）卫职技字（2024）第 001 号',
  },
  {
    key: 'report_code',
    label: '报告书编号',
    placeholder: '例：YP-2026-001',
  },
  {
    key: 'project_leader',
    label: '项目负责人',
    placeholder: '填写项目负责人姓名',
  },
  {
    key: 'report_authors',
    label: '报告编制人',
    placeholder: '多人请以顿号分隔，如：张工、李工',
  },
  {
    key: 'reviewer_tier1',
    label: '一级校核人',
    placeholder: '表文数值与标准效期校核人',
  },
  {
    key: 'reviewer_tier2',
    label: '二级审核人',
    placeholder: '工艺源项与工程深度审核人',
  },
  {
    key: 'approver_tier3',
    label: '三级审定人 / 授权签字人',
    placeholder: '技术负责人 / 授权签字人',
  },
];

function extractJumpableSections(
  target: string,
  knownCodes: Set<string>,
): string[] {
  if (!target.trim()) return [];
  const found: string[] = [];
  const regex = /(?:§\s*|第\s*|章节\s*)(\d+(?:\.\d+)*)/g;
  let m: RegExpExecArray | null;
  while ((m = regex.exec(target)) !== null) {
    const raw = m[1];
    if (!raw) continue;
    let resolved = raw;
    if (knownCodes.size > 0 && !knownCodes.has(raw)) {
      const parts = raw.split('.');
      while (parts.length > 1) {
        parts.pop();
        const parent = parts.join('.');
        if (knownCodes.has(parent)) {
          resolved = parent;
          break;
        }
      }
    }
    if (!found.includes(resolved)) {
      found.push(resolved);
    }
  }
  return found;
}

function buildTypicalExpertTemplates(
  summary: ProjectWorkspaceSummary,
  knownCodes: Set<string>,
): ExpertReviewModifyItem[] {
  const industry = summary.gate2.industry_name || '拟建生产工艺';
  const hygieneGrade = summary.gate2.hygiene_grade || '2级';
  const focusNames = summary.gate2.hazard_funnel.focus_hazards
    .slice(0, 4)
    .map((h) => h.name);
  const hazardSample =
    focusNames.length > 0 ? focusNames.join('、') : '化学毒物、生产性粉尘与噪声';

  const pickCode = (candidates: string[], fallback: string) => {
    for (const c of candidates) {
      if (knownCodes.has(c)) return c;
    }
    return fallback;
  };

  const secHazard = pickCode(['4.2', '4.1', '4'], '4.2');
  const secProtect = pickCode(['6.1', '6.1.1', '6'], '6.1');
  const secAux = pickCode(['7.1', '6.3', '7'], '7.1');

  return [
    {
      seq_no: 1,
      expert_opinion: `结合「${industry}」工艺特点，核实重点与隐蔽职业病危害因素（如 ${hazardSample}）识别完整性，补充理化挥发特征及 GBZ/T 298—2017 半定量风险分级校核依据。`,
      modification_summary: `已核对原辅料组分及热加工/公辅产害节点，完善 ${hazardSample} 的 GBZ 2.1—2019 接触限值、理化参数及 GBZ/T 298—2017 风险分级矩阵与控制带建议。`,
      target_section_or_page: `§${secHazard}`,
    },
    {
      seq_no: 2,
      expert_opinion:
        '复核防尘防毒局部排风罩控制风速（WS/T 757—2016）、车间事故通风 12 次/h 换气风量、有毒气体报警仪预报/警报阈值及安装高度（GBZ/T 223—2009）与洗眼器 15m 服务半径（GB 38144—2025）。',
      modification_summary:
        '已补充各主要车间日常/事故通风定量核算表、报警探测器按相对蒸气密度确定的安装高度及覆盖半径核查，并明确组合式喷淋洗眼器服务半径 R≤15m 与 24h 声光联锁要求。',
      target_section_or_page: `§${secProtect}`,
    },
    {
      seq_no: 3,
      expert_opinion: `核实个体防护过滤件按沸点选型（GB 2890—2022）、护听器 SNR×0.6 有效降噪校核（GB 23466—2025）、车间卫生特征「${hygieneGrade}」辅助用室定员核算及 GBZ 188—2025 最新职业健康检查项目。`,
      modification_summary: `已完善防毒滤毒盒（A/AX/E型）与防尘口罩选型、耳内有效声级与最长巡检时长反算，按车间卫生特征「${hygieneGrade}」核定淋浴/更衣/厕位配置并同步更新 GBZ 188—2025 必检项目与周期。`,
      target_section_or_page: `§${secAux}`,
    },
  ];
}

export function Stage04Export({
  projectId,
  summary,
  reportView,
  draft,
  lastExport,
  submitting,
  onChangeDraft,
  onJumpSection,
  onInspectStandard,
  onApproveGate3,
  onExport,
}: Stage04ExportProps) {
  const totalChars = reportView?.total_chars ?? 0;
  const totalTables = reportView?.total_tables ?? 0;
  const generatedCount = reportView?.generated_sections_count ?? 0;
  const totalSections = reportView?.sections.length ?? 0;
  const lockedCount = reportView?.human_locked_count ?? 0;
  const staleCount = reportView?.stale_sections_count ?? 0;

  const knownSectionCodes = React.useMemo(
    () => new Set((reportView?.sections ?? []).map((s) => s.section_code)),
    [reportView?.sections],
  );

  const { gate3 } = summary;
  const auditPassed = gate3.audit_gate_passed && gate3.remaining_violations.length === 0;
  const gate3Approved = gate3.status === 'approved';

  const mergedExportedFiles = React.useMemo(
    () => ({
      ...(gate3.exported_files || {}),
      ...(lastExport?.files || {}),
    }),
    [gate3.exported_files, lastExport?.files],
  );

  const reviewRecords = React.useMemo(
    () => [...(summary.review_records || [])].reverse().slice(0, 10),
    [summary.review_records],
  );

  const [agencyOpen, setAgencyOpen] = React.useState(true);
  const [expertOpen, setExpertOpen] = React.useState(true);

  const agencyProfile = draft.agencyProfile || {};
  const expertReviewItems = draft.expertReviewItems || [];

  const filledAgencyCount = React.useMemo(
    () =>
      AGENCY_FIELDS.filter((f) => Boolean(agencyProfile[f.key]?.trim())).length,
    [agencyProfile],
  );

  const updateAgencyField = (
    key: keyof AgencySignatoryProfile,
    value: string,
  ) => {
    onChangeDraft((prev) => ({
      ...prev,
      agencyProfile: {
        ...(prev.agencyProfile || {}),
        [key]: value,
      },
    }));
  };

  const addExpertReviewRow = () => {
    setExpertOpen(true);
    onChangeDraft((prev) => {
      const list = prev.expertReviewItems || [];
      return {
        ...prev,
        expertReviewItems: [
          ...list,
          {
            seq_no: list.length + 1,
            expert_opinion: '',
            modification_summary: '',
            target_section_or_page: '',
          },
        ],
      };
    });
  };

  const updateExpertReviewRow = (
    index: number,
    field: keyof Omit<ExpertReviewModifyItem, 'seq_no'>,
    value: string,
  ) => {
    onChangeDraft((prev) => ({
      ...prev,
      expertReviewItems: (prev.expertReviewItems || []).map((item, idx) =>
        idx === index ? { ...item, [field]: value } : item,
      ),
    }));
  };

  const removeExpertReviewRow = (index: number) => {
    onChangeDraft((prev) => ({
      ...prev,
      expertReviewItems: (prev.expertReviewItems || [])
        .filter((_, idx) => idx !== index)
        .map((item, idx) => ({ ...item, seq_no: idx + 1 })),
    }));
  };

  const handleFillTypicalTemplates = () => {
    setExpertOpen(true);
    const templates = buildTypicalExpertTemplates(summary, knownSectionCodes);
    onChangeDraft((prev) => {
      const current = prev.expertReviewItems || [];
      const existingOpinions = new Set(
        current.map((item) => item.expert_opinion.trim()),
      );
      const toAppend = templates.filter(
        (t) => !existingOpinions.has(t.expert_opinion.trim()),
      );
      if (toAppend.length === 0) {
        return prev;
      }
      const merged = [...current, ...toAppend].map((item, idx) => ({
        ...item,
        seq_no: idx + 1,
      }));
      return {
        ...prev,
        expertReviewItems: merged,
      };
    });
    toast.success('已填入 3 条结合本案特征的专家预审复核意见模板，可自由编辑或删减');
  };

  // In-app Markdown artifact preview state
  const [mdPreview, setMdPreview] = React.useState<{
    title: string;
    url: string;
    content: string;
    loading: boolean;
    error: string | null;
  } | null>(null);

  const openMarkdownPreview = React.useCallback(async (title: string, url: string) => {
    setMdPreview({ title, url, content: '', loading: true, error: null });
    try {
      const text = await api.fetchArtifactText(url);
      setMdPreview({ title, url, content: text, loading: false, error: null });
    } catch (err) {
      setMdPreview({
        title,
        url,
        content: '',
        loading: false,
        error: err instanceof Error ? err.message : '加载文档预览失败',
      });
    }
  }, []);

  const visibleDeliverables = React.useMemo(
    () =>
      DELIVERABLES.filter((item) => {
        if (!item.optionalUntilGenerated) return true;
        return Boolean(
          mergedExportedFiles[item.kind] || lastExport?.download_urls?.[item.kind],
        );
      }),
    [mergedExportedFiles, lastExport?.download_urls],
  );

  return (
    <div className="min-h-full bg-background">
      <div className="max-w-4xl mx-auto px-6 pt-6 pb-20 space-y-6">
        {/* 1. 4-Card KPI Strip */}
        <section aria-label="成稿核心指标" className="grid grid-cols-2 sm:grid-cols-4 gap-3">
          <KpiStatCard
            label="全书总字数"
            value={totalChars.toLocaleString()}
            unit="字"
          />
          <KpiStatCard
            label="受控工程附表"
            value={totalTables}
            unit="张"
          />
          <KpiStatCard
            label="已就绪章节"
            value={
              <>
                {generatedCount}
                <span className="text-sm font-normal text-muted-foreground">
                  {' '}
                  / {totalSections}
                </span>
              </>
            }
            badge={
              staleCount > 0 ? (
                <Badge variant="amber" className="text-[10px] tabular-nums">
                  {staleCount} 待重刷
                </Badge>
              ) : undefined
            }
          />
          <KpiStatCard
            label="人工审定锁定"
            value={lockedCount}
            unit="节"
          />
        </section>

        {/* 2. AuditGate (G-01..G-08) Card */}
        <section className="rounded-lg border border-border bg-card text-card-foreground overflow-hidden">
          <div className="px-4 py-3 border-b border-border flex items-center justify-between gap-3">
            <div className="flex items-center gap-2">
              {auditPassed ? (
                <ShieldCheck
                  className="h-4 w-4 text-emerald-600 dark:text-emerald-400 shrink-0"
                  strokeWidth={1.75}
                />
              ) : (
                <ShieldAlert
                  className="h-4 w-4 text-rose-600 dark:text-rose-400 shrink-0"
                  strokeWidth={1.75}
                />
              )}
              <h2 className="text-[13.5px] font-semibold text-foreground">
                AuditGate（G-01..G-08）终审合规门禁
              </h2>
            </div>
            {auditPassed ? (
              <Badge variant="emerald">8 道门禁全部通过</Badge>
            ) : (
              <Badge variant="rose" className="tabular-nums">
                存在 {gate3.remaining_violation_count || gate3.remaining_violations.length} 项待整改
              </Badge>
            )}
          </div>

          {auditPassed ? (
            <div className="px-4 py-4 flex items-start gap-3 bg-emerald-50/40 dark:bg-emerald-950/30">
              <CheckCircle2
                className="h-4 w-4 text-emerald-600 dark:text-emerald-400 mt-0.5 shrink-0"
                strokeWidth={1.75}
              />
              <div className="space-y-0.5">
                <p className="text-xs font-medium text-emerald-950 dark:text-emerald-200">
                  确定性合规审计已全部通过，满足正式备案报告签发条件
                </p>
                <p className="text-xs text-emerald-800/85 dark:text-emerald-300/80">
                  已通过现行国标效期核验、GBZ 2.1/2.2 接触限值一致性、锁闭数值防漂移、挂载附表引用完整性、章节齐备性与脱敏校验。
                </p>
              </div>
            </div>
          ) : (
            <div className="divide-y divide-border/60">
              {gate3.remaining_violations.map((v, idx) => {
                const targetSec = inferSectionCodeFromViolation(v, reportView?.sections ?? []);
                return (
                  <button
                    key={idx}
                    type="button"
                    onClick={() => onJumpSection(targetSec)}
                    className="w-full px-4 py-3 text-left flex items-start justify-between gap-3 hover:bg-rose-50/40 dark:hover:bg-rose-950/35 transition-colors cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-ring"
                  >
                    <div className="flex items-start gap-2.5 min-w-0">
                      <span className="w-1.5 h-1.5 rounded-full bg-rose-600 dark:bg-rose-500 mt-1.5 shrink-0" />
                      <span className="text-xs text-foreground leading-relaxed">{v}</span>
                    </div>
                    <span className="inline-flex items-center gap-1 text-xs font-medium text-blue-700 dark:text-blue-400 shrink-0 font-mono">
                      定位 §{targetSec}
                      <ArrowUpRight className="h-3.5 w-3.5" />
                    </span>
                  </button>
                );
              })}
            </div>
          )}
        </section>

        {/* 3. Design Advisories & Exceedance Alerts Review Box */}
        <section className="rounded-lg border border-border bg-card text-card-foreground overflow-hidden">
          <div className="px-4 py-3 border-b border-border flex flex-wrap items-center justify-between gap-2">
            <div className="flex items-center gap-2">
              <AlertTriangle
                className="h-4 w-4 text-amber-600 dark:text-amber-400 shrink-0"
                strokeWidth={1.75}
              />
              <h2 className="text-[13.5px] font-semibold text-foreground">
                设计建议值与超标预警复核
              </h2>
            </div>
            <div className="flex items-center gap-1.5">
              <Badge variant="amber" className="tabular-nums">
                设计建议 {gate3.design_advisories.length} 项
              </Badge>
              {gate3.exceedance_alerts.length > 0 ? (
                <Badge variant="rose" className="tabular-nums">
                  超标预警 {gate3.exceedance_alerts.length} 项
                </Badge>
              ) : null}
            </div>
          </div>

          {/* Exceedance Alerts */}
          {gate3.exceedance_alerts.length > 0 ? (
            <div className="px-4 py-3 bg-rose-50/40 dark:bg-rose-950/30 border-b border-border space-y-1.5">
              <p className="text-[11.5px] font-semibold text-rose-900 dark:text-rose-200">
                类比检测超标 / 高风险预警
              </p>
              <ul className="space-y-1">
                {gate3.exceedance_alerts.map((alert, idx) => (
                  <li
                    key={idx}
                    className="flex items-start gap-2 text-xs text-rose-800 dark:text-rose-300"
                  >
                    <span className="w-1.5 h-1.5 rounded-full bg-rose-600 dark:bg-rose-500 mt-1.5 shrink-0" />
                    <span>{alert}</span>
                  </li>
                ))}
              </ul>
            </div>
          ) : null}

          {/* Design Advisories List */}
          {gate3.design_advisories.length === 0 ? (
            <div className="px-4 py-5 text-xs text-muted-foreground">
              当前报告无待转设计专篇核实的建议参数项。
            </div>
          ) : (
            <div className="max-h-72 overflow-y-auto overscroll-contain divide-y divide-border/60">
              {gate3.design_advisories.map((adv) => {
                const secCode = extractSectionCodeFromLocator(
                  adv.source_locator,
                  knownSectionCodes,
                );
                return (
                  <div
                    key={adv.badge_id}
                    className="px-4 py-3 flex flex-wrap items-start justify-between gap-2 hover:bg-muted/50 transition-colors"
                  >
                    <div className="space-y-1 min-w-0 flex-1">
                      <div className="flex flex-wrap items-center gap-2">
                        <Badge variant="amber" className="text-[10.5px]">
                          转设计专篇
                        </Badge>
                        <span className="text-xs font-medium text-foreground">{adv.label}</span>
                        {adv.source_locator ? (
                          secCode ? (
                            <button
                              type="button"
                              onClick={() => onJumpSection(secCode)}
                              title={`点击跳转至正文 § ${secCode}`}
                              className="inline-flex items-center gap-0.5 rounded border border-border bg-muted/60 px-1.5 py-0.5 font-mono text-[11px] text-blue-700 dark:text-blue-400 hover:border-blue-300 dark:hover:border-blue-700 hover:bg-blue-50/70 dark:hover:bg-blue-950/50 transition-colors cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
                            >
                              <span>{cleanDisplayText(adv.source_locator)}</span>
                              <ArrowUpRight className="h-3 w-3 shrink-0" strokeWidth={1.75} />
                            </button>
                          ) : (
                            <span className="font-mono text-[11px] text-muted-foreground">
                              {cleanDisplayText(adv.source_locator)}
                            </span>
                          )
                        ) : null}
                      </div>
                      <p className="text-xs text-muted-foreground leading-relaxed">{adv.detail}</p>
                    </div>
                    {adv.standard_code ? (
                      <Button
                        variant="ghost"
                        size="xs"
                        className="text-blue-700 dark:text-blue-400 font-mono shrink-0"
                        onClick={() => onInspectStandard(adv.standard_code!)}
                      >
                        <BookOpenCheck className="h-3.5 w-3.5" strokeWidth={1.75} />
                        {adv.standard_code}
                      </Button>
                    ) : null}
                  </div>
                );
              })}
            </div>
          )}

          {/* Mandatory Acknowledgment Checkbox */}
          <div className="px-4 py-3.5 bg-muted/50 border-t border-border flex flex-wrap items-center justify-between gap-3">
            <div className="flex items-start gap-2.5 flex-1 min-w-[260px]">
              <Checkbox
                id="ack-design-advisories"
                checked={draft.ackDesignAdvisories}
                onCheckedChange={(checked) =>
                  onChangeDraft((prev) => ({
                    ...prev,
                    ackDesignAdvisories: checked === true,
                  }))
                }
                className="mt-0.5"
              />
              <label
                htmlFor="ack-design-advisories"
                className="text-xs font-medium text-foreground leading-relaxed cursor-pointer select-none"
              >
                本人作为技术负责人，已逐项复核上述设计建议值与待下阶段专篇核实事项
              </label>
            </div>
            {gate3Approved ? (
              <Badge variant="emerald" className="shrink-0">
                终审已签批 · {gate3.approved_by || '技术负责人'}
              </Badge>
            ) : (
              <Button
                variant="outline"
                size="xs"
                disabled={submitting || !draft.ackDesignAdvisories || !auditPassed}
                onClick={() => void onApproveGate3()}
              >
                {submitting ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : null}
                确认 Gate 3 终审签批
              </Button>
            )}
          </div>
        </section>

        {/* 3b. Agency Qualification & 3-Tier Signatory Profile Card */}
        <Collapsible open={agencyOpen} onOpenChange={setAgencyOpen}>
          <SurfaceCard className="overflow-hidden">
            <SurfaceHeader
              icon={
                <Building2
                  className="h-4 w-4 text-blue-600 dark:text-blue-400"
                  strokeWidth={1.75}
                />
              }
              title="评价机构资质与三级内审签字栏配置"
              subtitle="导出 Word 时自动写入报告封面、资质信息页与扉页三级审签表"
              badge={
                <Badge
                  variant={filledAgencyCount > 0 ? 'ink' : 'muted'}
                  className="text-[10.5px] tabular-nums"
                >
                  已填 {filledAgencyCount} / {AGENCY_FIELDS.length} 项
                </Badge>
              }
              actions={
                <CollapsibleTrigger asChild>
                  <Button
                    type="button"
                    variant="ghost"
                    size="xs"
                    className="text-muted-foreground"
                  >
                    {agencyOpen ? (
                      <>
                        <span>收起</span>
                        <ChevronUp className="h-3.5 w-3.5" strokeWidth={1.75} />
                      </>
                    ) : (
                      <>
                        <span>展开</span>
                        <ChevronDown className="h-3.5 w-3.5" strokeWidth={1.75} />
                      </>
                    )}
                  </Button>
                </CollapsibleTrigger>
              }
            />
            <CollapsibleContent>
              <SurfaceBody className="space-y-3">
                <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
                  {AGENCY_FIELDS.map((field) => {
                    const inputId = `agency-${field.key}`;
                    return (
                      <div key={field.key} className="space-y-1">
                        <label
                          htmlFor={inputId}
                          className="block text-[11.5px] font-medium text-foreground/90"
                        >
                          {field.label}
                        </label>
                        <Input
                          id={inputId}
                          value={agencyProfile[field.key] ?? ''}
                          onChange={(e) =>
                            updateAgencyField(field.key, e.target.value)
                          }
                          placeholder={field.placeholder}
                          className="h-8 text-xs bg-card"
                        />
                      </div>
                    );
                  })}
                </div>
                <p className="text-[11px] text-muted-foreground">
                  提示：留空字段在导出 Word 时保留标准手签空白栏；已填写字段将自动排版写入封面与扉页签字表。
                </p>
              </SurfaceBody>
            </CollapsibleContent>
          </SurfaceCard>
        </Collapsible>

        {/* 3c. Expert Review Feedback -> Modification Summary Table Card */}
        <Collapsible open={expertOpen} onOpenChange={setExpertOpen}>
          <SurfaceCard className="overflow-hidden">
            <SurfaceHeader
              icon={
                <ClipboardCheck
                  className="h-4 w-4 text-blue-600 dark:text-blue-400"
                  strokeWidth={1.75}
                />
              }
              title="专家评审会意见回流 → 自动合订《专家评审意见修改说明对照表》"
              subtitle="逐条登记专家组评审意见与落实情况，导出 .docx 自动附标准四列修改说明对照表"
              badge={
                <Badge
                  variant={expertReviewItems.length > 0 ? 'emerald' : 'muted'}
                  className="text-[10.5px] tabular-nums"
                >
                  {expertReviewItems.length} 条意见
                </Badge>
              }
              actions={
                <>
                  <Button
                    type="button"
                    variant="outline"
                    size="xs"
                    onClick={handleFillTypicalTemplates}
                    className="gap-1 border-blue-200 dark:border-blue-800/70 text-blue-700 dark:text-blue-300 hover:bg-blue-50/60 dark:hover:bg-blue-950/40"
                  >
                    <Sparkles className="h-3 w-3" strokeWidth={1.75} />
                    <span>填入本案典型专家预审意见模板</span>
                  </Button>
                  <Button
                    type="button"
                    variant="outline"
                    size="xs"
                    onClick={addExpertReviewRow}
                    className="gap-1"
                  >
                    <Plus className="h-3 w-3" strokeWidth={2} />
                    <span>新增意见</span>
                  </Button>
                  <CollapsibleTrigger asChild>
                    <Button
                      type="button"
                      variant="ghost"
                      size="xs"
                      className="text-muted-foreground"
                    >
                      {expertOpen ? (
                        <ChevronUp className="h-3.5 w-3.5" strokeWidth={1.75} />
                      ) : (
                        <ChevronDown className="h-3.5 w-3.5" strokeWidth={1.75} />
                      )}
                    </Button>
                  </CollapsibleTrigger>
                </>
              }
            />
            <CollapsibleContent>
              <SurfaceBody className="space-y-3">
                {expertReviewItems.length === 0 ? (
                  <div className="rounded-md border border-dashed border-border bg-muted/30 px-4 py-5 text-center space-y-2">
                    <p className="text-xs text-muted-foreground">
                      尚未录入专家评审会意见。您可点击右上角「填入本案典型专家预审意见模板」快速生成预审复核项，或点击「新增意见」手工录入。
                    </p>
                  </div>
                ) : (
                  <div className="space-y-2.5">
                    {expertReviewItems.map((item, idx) => {
                      const jumpCodes = extractJumpableSections(
                        item.target_section_or_page,
                        knownSectionCodes,
                      );
                      return (
                        <div
                          key={idx}
                          className="rounded-md border border-border bg-muted/25 p-3 space-y-2.5"
                        >
                          <div className="flex flex-wrap items-center justify-between gap-2">
                            <div className="flex flex-wrap items-center gap-1.5">
                              <Badge
                                variant="ink"
                                className="font-mono text-[10.5px] tabular-nums"
                              >
                                意见 #{idx + 1}
                              </Badge>
                              {jumpCodes.map((code) => (
                                <button
                                  key={code}
                                  type="button"
                                  onClick={() => onJumpSection(code)}
                                  title={`跳转至 03 纸面精修 §${code} 改稿`}
                                  className="inline-flex items-center gap-0.5 rounded border border-blue-200 dark:border-blue-800/70 bg-blue-50/70 dark:bg-blue-950/45 px-1.5 py-0.5 font-mono text-[10.5px] text-blue-700 dark:text-blue-300 hover:bg-blue-100/80 dark:hover:bg-blue-900/55 transition-colors cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
                                >
                                  <span>跳至 §{code} 改稿</span>
                                  <ArrowUpRight className="h-3 w-3" strokeWidth={1.75} />
                                </button>
                              ))}
                            </div>
                            <Button
                              type="button"
                              variant="ghost"
                              size="xs"
                              onClick={() => removeExpertReviewRow(idx)}
                              aria-label={`删除第 ${idx + 1} 条专家意见`}
                              className="h-6 px-2 text-muted-foreground hover:text-rose-600 dark:hover:text-rose-400"
                            >
                              <Trash2 className="h-3 w-3" strokeWidth={1.75} />
                              <span>删除</span>
                            </Button>
                          </div>

                          <div className="grid grid-cols-1 md:grid-cols-12 gap-2.5">
                            <div className="md:col-span-5 space-y-1">
                              <label className="block text-[11px] font-medium text-muted-foreground">
                                专家评审意见原文
                              </label>
                              <Textarea
                                rows={2}
                                value={item.expert_opinion}
                                onChange={(e) =>
                                  updateExpertReviewRow(
                                    idx,
                                    'expert_opinion',
                                    e.target.value,
                                  )
                                }
                                placeholder="录入专家组提出的技术审查意见原文..."
                                className="text-xs bg-card resize-y min-h-[60px]"
                              />
                            </div>
                            <div className="md:col-span-5 space-y-1">
                              <label className="block text-[11px] font-medium text-muted-foreground">
                                修改补充落实情况详述
                              </label>
                              <Textarea
                                rows={2}
                                value={item.modification_summary}
                                onChange={(e) =>
                                  updateExpertReviewRow(
                                    idx,
                                    'modification_summary',
                                    e.target.value,
                                  )
                                }
                                placeholder="说明核实依据、补充计算或正文/附表修订结果..."
                                className="text-xs bg-card resize-y min-h-[60px]"
                              />
                            </div>
                            <div className="md:col-span-2 space-y-1">
                              <label className="block text-[11px] font-medium text-muted-foreground">
                                对应章节 / 表号
                              </label>
                              <Input
                                value={item.target_section_or_page}
                                onChange={(e) =>
                                  updateExpertReviewRow(
                                    idx,
                                    'target_section_or_page',
                                    e.target.value,
                                  )
                                }
                                placeholder="如 §6.1.1 / 表7.1-2"
                                className="h-8 text-xs font-mono bg-card"
                              />
                            </div>
                          </div>
                        </div>
                      );
                    })}
                    <div className="flex items-center justify-between pt-1">
                      <span className="text-[11px] text-muted-foreground">
                        点击任意意见行的「跳至 §… 改稿」徽章可直接切回 03 纸面精修对应章节，返回本页后录入内容自动保留。
                      </span>
                      <Button
                        type="button"
                        variant="ghost"
                        size="xs"
                        onClick={() =>
                          onChangeDraft((prev) => ({
                            ...prev,
                            expertReviewItems: [],
                          }))
                        }
                        className="text-muted-foreground hover:text-rose-600 dark:hover:text-rose-400 shrink-0"
                      >
                        清空全部
                      </Button>
                    </div>
                  </div>
                )}
              </SurfaceBody>
            </CollapsibleContent>
          </SurfaceCard>
        </Collapsible>

        {/* 4. Deliverables & Download Card */}
        <section className="rounded-lg border border-border bg-card text-card-foreground overflow-hidden">
          <div className="px-4 py-3.5 border-b border-border flex flex-wrap items-center justify-between gap-3">
            <div className="space-y-0.5">
              <h2 className="text-[13.5px] font-semibold text-foreground">
                正式归档与交付物导出
              </h2>
              <p className="text-xs text-muted-foreground">
                {gate3Approved
                  ? 'Gate 3 已签批生效，可直接生成正式备案 Word 报告及全套留痕底稿。'
                  : '正式无水印报告需完成 Gate 3 签批；未签批前可随时导出带水印预览草稿供会审。'}
              </p>
            </div>
            <div className="flex items-center gap-2 flex-wrap">
              <Button
                variant="outline"
                size="sm"
                disabled={submitting}
                onClick={() =>
                  void onExport(true, {
                    agencyProfile,
                    expertReviewItems,
                  })
                }
              >
                {submitting ? (
                  <Loader2 className="h-3.5 w-3.5 animate-spin" />
                ) : (
                  <FileText className="h-3.5 w-3.5" strokeWidth={1.75} />
                )}
                导出带水印预览草稿 (.docx)
              </Button>
              <Button
                size="sm"
                disabled={submitting || !gate3Approved}
                onClick={() =>
                  void onExport(false, {
                    agencyProfile,
                    expertReviewItems,
                  })
                }
              >
                {submitting ? (
                  <Loader2 className="h-3.5 w-3.5 animate-spin" />
                ) : (
                  <FileCheck2 className="h-3.5 w-3.5" strokeWidth={1.75} />
                )}
                导出正式备案报告 (.docx)
              </Button>
            </div>
          </div>

          <div className="p-4 grid grid-cols-1 sm:grid-cols-2 gap-3">
            {visibleDeliverables.map((item) => {
              const hasFile = Boolean(
                mergedExportedFiles[item.kind] || lastExport?.download_urls?.[item.kind],
              );
              const downloadHref =
                lastExport?.download_urls?.[item.kind] ||
                api.getArtifactDownloadUrl(projectId, item.kind);

              return (
                <div
                  key={item.kind}
                  className={cn(
                    'rounded-md border px-3.5 py-3 flex items-center justify-between gap-3 transition-colors',
                    hasFile
                      ? 'border-border bg-card hover:border-foreground/25'
                      : 'border-border/70 bg-muted/40',
                  )}
                >
                  <div className="flex items-start gap-2.5 min-w-0">
                    <FileSpreadsheet
                      className={cn(
                        'h-4 w-4 mt-0.5 shrink-0',
                        hasFile ? 'text-blue-600 dark:text-blue-400' : 'text-muted-foreground',
                      )}
                      strokeWidth={1.75}
                    />
                    <div className="min-w-0">
                      <div className="flex items-center gap-1.5">
                        <span className="text-xs font-semibold text-foreground truncate">
                          {item.title}
                        </span>
                        <span className="font-mono text-[10.5px] text-muted-foreground">
                          {item.ext}
                        </span>
                      </div>
                      <p className="text-[11.5px] text-muted-foreground truncate mt-0.5">
                        {item.subtitle}
                      </p>
                    </div>
                  </div>

                  {hasFile ? (
                    <div className="flex items-center gap-1.5 shrink-0">
                      {item.isMarkdown ? (
                        <Button
                          type="button"
                          variant="ghost"
                          size="xs"
                          className="text-blue-700 dark:text-blue-400 hover:text-blue-800 dark:hover:text-blue-300 hover:bg-blue-50/60 dark:hover:bg-blue-950/40"
                          onClick={() => void openMarkdownPreview(item.title, downloadHref)}
                        >
                          <Eye className="h-3 w-3" strokeWidth={1.75} />
                          预览内容
                        </Button>
                      ) : null}
                      <Button variant="outline" size="xs" asChild className="shrink-0">
                        <a href={downloadHref} download>
                          <Download className="h-3 w-3" strokeWidth={1.75} />
                          下载
                        </a>
                      </Button>
                    </div>
                  ) : (
                    <Badge variant="muted" className="shrink-0 text-[10.5px]">
                      待导出
                    </Badge>
                  )}
                </div>
              );
            })}
          </div>

          {lastExport?.exported_at ? (
            <div className="px-4 py-2 border-t border-border/60 bg-muted/40 flex items-center gap-1.5 text-[11px] text-muted-foreground tabular-nums">
              <Clock className="h-3 w-3 text-muted-foreground" strokeWidth={1.75} />
              <span>最近导出时间：{lastExport.exported_at}</span>
            </div>
          ) : null}
        </section>

        {/* 5. Recent Review Records Timeline */}
        <section className="rounded-lg border border-border bg-card text-card-foreground overflow-hidden">
          <div className="px-4 py-3 border-b border-border flex items-center justify-between">
            <div className="flex items-center gap-2">
              <History className="h-4 w-4 text-muted-foreground" strokeWidth={1.75} />
              <h2 className="text-[13.5px] font-semibold text-foreground">三级审签留痕日志</h2>
            </div>
            <span className="text-xs font-mono text-muted-foreground tabular-nums">
              共 {summary.review_records.length} 条记录
            </span>
          </div>

          {reviewRecords.length === 0 ? (
            <div className="px-4 py-6 text-center text-xs text-muted-foreground">
              暂无审签留痕记录，完成闸口签批或章节审校后将自动归档。
            </div>
          ) : (
            <ol className="divide-y divide-border/60">
              {reviewRecords.map((rec, idx) => {
                const action =
                  readRecordField(rec, ['action', 'event', 'gate', 'stage', 'type']) || '审签记录';
                const actor = readRecordField(rec, [
                  'actor',
                  'approved_by',
                  'edited_by',
                  'reviewer',
                  'by',
                ]);
                const timestamp = readRecordField(rec, [
                  'timestamp',
                  'created_at',
                  'at',
                  'time',
                ]);
                const note = readRecordField(rec, ['note', 'detail', 'summary', 'message']);
                const secRef = readRecordField(rec, ['section_code']);

                return (
                  <li
                    key={idx}
                    className="px-4 py-2.5 flex flex-wrap items-start justify-between gap-2 text-xs"
                  >
                    <div className="flex items-start gap-2.5 min-w-0 flex-1">
                      <span className="w-1.5 h-1.5 rounded-full bg-muted-foreground/60 mt-1.5 shrink-0" />
                      <div className="space-y-0.5 min-w-0">
                        <div className="flex flex-wrap items-center gap-1.5">
                          <span className="font-medium text-foreground">
                            {cleanDisplayText(action)}
                          </span>
                          {secRef ? (
                            <Badge variant="muted" className="font-mono text-[10px]">
                              § {secRef}
                            </Badge>
                          ) : null}
                          {actor ? (
                            <span className="text-muted-foreground">· {actor}</span>
                          ) : null}
                        </div>
                        {note ? (
                          <p className="text-[11.5px] text-muted-foreground leading-relaxed">
                            {note}
                          </p>
                        ) : null}
                      </div>
                    </div>
                    {timestamp ? (
                      <span className="font-mono text-[11px] text-muted-foreground tabular-nums shrink-0">
                        {timestamp}
                      </span>
                    ) : null}
                  </li>
                );
              })}
            </ol>
          )}
        </section>
      </div>

      {/* In-App Markdown Artifact Preview Dialog */}
      <Dialog
        open={Boolean(mdPreview)}
        onOpenChange={(nextOpen) => !nextOpen && setMdPreview(null)}
      >
        <DialogContent className="sm:max-w-[760px] max-h-[86vh] flex flex-col p-0 gap-0 overflow-hidden bg-card text-card-foreground border-border rounded-lg">
          <DialogHeader className="px-5 py-3.5 border-b border-border bg-muted/50 space-y-1 shrink-0">
            <div className="flex items-center gap-2 pr-6">
              <FileText
                className="h-4 w-4 text-blue-600 dark:text-blue-400 shrink-0"
                strokeWidth={1.75}
              />
              <DialogTitle className="text-[14px] font-semibold text-foreground truncate">
                {mdPreview?.title || '底稿内容预览'}
              </DialogTitle>
            </div>
            <DialogDescription className="text-xs text-muted-foreground">
              工作台内直接审阅导出底稿正文，支持一键下载原始 Markdown 文件
            </DialogDescription>
          </DialogHeader>

          <div className="flex-1 min-h-0 overflow-y-auto overscroll-contain">
            <div className="p-5">
              {mdPreview?.loading ? (
                <div className="space-y-2.5">
                  <Skeleton className="h-5 w-1/3" />
                  <Skeleton className="h-4 w-full" />
                  <Skeleton className="h-4 w-11/12" />
                  <Skeleton className="h-4 w-4/5" />
                  <Skeleton className="h-24 w-full mt-3" />
                </div>
              ) : mdPreview?.error ? (
                <div className="rounded-lg border border-rose-200 bg-rose-50/70 dark:border-rose-800/60 dark:bg-rose-950/40 p-4 flex items-center justify-between gap-3">
                  <span className="text-xs text-rose-800 dark:text-rose-200">
                    {mdPreview.error}
                  </span>
                  <Button
                    variant="outline"
                    size="xs"
                    onClick={() =>
                      mdPreview && void openMarkdownPreview(mdPreview.title, mdPreview.url)
                    }
                  >
                    <RefreshCw className="h-3 w-3" />
                    重试
                  </Button>
                </div>
              ) : (
                <pre className="rounded-md border border-border bg-muted/40 p-4 text-xs leading-relaxed text-foreground whitespace-pre-wrap break-words font-mono">
                  {mdPreview?.content || '（文档内容为空）'}
                </pre>
              )}
            </div>
          </div>

          <div className="px-5 py-2.5 border-t border-border bg-muted/50 flex items-center justify-end gap-2 shrink-0">
            {mdPreview?.url ? (
              <Button variant="outline" size="xs" asChild>
                <a href={mdPreview.url} download>
                  <Download className="h-3.5 w-3.5" strokeWidth={1.75} />
                  下载文件
                </a>
              </Button>
            ) : null}
            <Button variant="default" size="xs" onClick={() => setMdPreview(null)}>
              关闭
            </Button>
          </div>
        </DialogContent>
      </Dialog>
    </div>
  );
}
