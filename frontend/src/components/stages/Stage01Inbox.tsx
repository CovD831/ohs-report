import { useCallback, useState, type KeyboardEvent, type ReactNode } from 'react';
import {
  AlertTriangle,
  Check,
  CheckCircle2,
  ClipboardList,
  Copy,
  Download,
  ExternalLink,
  FileSearch,
  FileText,
  Loader2,
  Quote,
  RefreshCw,
  ScanLine,
} from 'lucide-react';
import { toast } from 'sonner';
import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import {
  HoverCard,
  HoverCardContent,
  HoverCardTrigger,
} from '@/components/ui/hover-card';
import { Input } from '@/components/ui/input';
import {
  Popover,
  PopoverContent,
  PopoverTrigger,
} from '@/components/ui/popover';
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select';
import { Skeleton } from '@/components/ui/skeleton';
import { CalloutBanner, ModalShell } from '@/design-system';
import * as api from '@/lib/api';
import { cleanCategoryLabel, cleanDisplayText, cn } from '@/lib/utils';
import type { Stage01InboxProps } from '@/types/props';
import type { SourcePreviewTarget } from '@/types/workbench';

type SniffedFileItem = Stage01InboxProps['summary']['gate1']['sniffed_files'][number];

const FALLBACK_CATEGORY_MAP: Record<string, string> = {
  C01: '立项备案与营业执照',
  C02: '可研与工程技术方案',
  C03: '现有项目现状评价',
  C17: '职业病危害检测报告',
  C18: '职业健康检查总结',
  C19: '其他技术资料',
};

function formatChineseDocCategory(
  detectedLabel?: string | null,
  detectedCategory?: string | null,
): string {
  const raw = detectedLabel?.trim() || detectedCategory?.trim() || '';
  if (!raw) return '工程资料';
  const cleaned = cleanCategoryLabel(raw).replace(/^C\d+\s*/, '').trim();
  if (/^[A-Za-z\s]+$/.test(cleaned)) {
    const codePrefix = raw.match(/^(C\d+)/)?.[1];
    if (codePrefix && FALLBACK_CATEGORY_MAP[codePrefix]) {
      return FALLBACK_CATEGORY_MAP[codePrefix];
    }
    return '企业收资文件';
  }
  return cleaned || '工程资料';
}

function parsePageFromLocator(loc?: string | null): number | null {
  if (!loc) return null;
  const m = loc.match(/(?:第\s*(\d+)\s*页|[Pp]\.?\s*(\d+))/);
  const raw = m?.[1] || m?.[2];
  if (!raw) return null;
  const parsed = Number.parseInt(raw, 10);
  return Number.isFinite(parsed) && parsed > 0 ? parsed : null;
}

function renderInlineBold(text: string): ReactNode {
  const parts = text.split(/(\*\*[^*]+\*\*)/g);
  return parts.map((part, idx) => {
    if (part.startsWith('**') && part.endsWith('**') && part.length > 4) {
      return (
        <strong key={idx} className="font-semibold text-foreground">
          {part.slice(2, -2)}
        </strong>
      );
    }
    return <span key={idx}>{part}</span>;
  });
}

function GapLetterPreviewBody({ markdown }: { markdown: string }) {
  const lines = markdown.replace(/\r\n/g, '\n').split('\n');
  const blocks: ReactNode[] = [];
  let idx = 0;

  while (idx < lines.length) {
    const rawLine = lines[idx];
    const line = rawLine.trim();

    if (!line) {
      idx += 1;
      continue;
    }

    if (line.startsWith('### ')) {
      blocks.push(
        <h4 key={idx} className="text-xs font-semibold text-foreground pt-2">
          {renderInlineBold(line.slice(4))}
        </h4>,
      );
      idx += 1;
      continue;
    }

    if (line.startsWith('## ')) {
      blocks.push(
        <h3
          key={idx}
          className="text-[13px] font-semibold text-foreground pt-3 pb-1 border-b border-border/70"
        >
          {renderInlineBold(line.slice(3))}
        </h3>,
      );
      idx += 1;
      continue;
    }

    if (line.startsWith('# ')) {
      blocks.push(
        <h2 key={idx} className="text-[15px] font-semibold text-foreground pb-1">
          {renderInlineBold(line.slice(2))}
        </h2>,
      );
      idx += 1;
      continue;
    }

    if (line.startsWith('|') && line.endsWith('|')) {
      const tableLines: string[] = [];
      while (idx < lines.length && lines[idx].trim().startsWith('|')) {
        tableLines.push(lines[idx].trim());
        idx += 1;
      }
      const parsedRows = tableLines
        .filter((tl) => !/^\|[\s:|-]+\|$/.test(tl))
        .map((tl) =>
          tl
            .slice(1, -1)
            .split('|')
            .map((cell) => cell.trim()),
        );
      if (parsedRows.length > 0) {
        const [head, ...body] = parsedRows;
        blocks.push(
          <div key={`tbl-${idx}`} className="table-scroll-shadow overflow-x-auto my-2">
            <table className="w-full border-collapse border-t-2 border-b-2 border-zinc-700 dark:border-zinc-300 text-xs">
              <thead className="bg-muted/70 border-b border-border">
                <tr>
                  {head.map((cell, cIdx) => (
                    <th
                      key={cIdx}
                      className="px-2.5 py-1.5 text-left font-semibold text-foreground whitespace-nowrap"
                    >
                      {renderInlineBold(cell)}
                    </th>
                  ))}
                </tr>
              </thead>
              <tbody className="divide-y divide-border/60">
                {body.map((row, rIdx) => (
                  <tr key={rIdx} className="hover:bg-muted/40">
                    {row.map((cell, cIdx) => (
                      <td
                        key={cIdx}
                        className="px-2.5 py-1.5 text-foreground/90 align-top tabular-nums"
                      >
                        {renderInlineBold(cell || '—')}
                      </td>
                    ))}
                  </tr>
                ))}
              </tbody>
            </table>
          </div>,
        );
      }
      continue;
    }

    if (line.startsWith('>')) {
      const quoteLines: string[] = [];
      while (idx < lines.length && lines[idx].trim().startsWith('>')) {
        quoteLines.push(lines[idx].trim().replace(/^>\s?/, ''));
        idx += 1;
      }
      blocks.push(
        <blockquote
          key={`q-${idx}`}
          className="border-l-2 border-blue-400 dark:border-blue-600 bg-muted/40 px-3 py-2 rounded-r text-xs text-muted-foreground space-y-1"
        >
          {quoteLines.map((ql, qIdx) => (
            <p key={qIdx} className="leading-relaxed">
              {renderInlineBold(ql)}
            </p>
          ))}
        </blockquote>,
      );
      continue;
    }

    if (/^([-*]|\d+\.)\s+/.test(line)) {
      const listItems: string[] = [];
      while (idx < lines.length && /^([-*]|\d+\.)\s+/.test(lines[idx].trim())) {
        listItems.push(lines[idx].trim().replace(/^([-*]|\d+\.)\s+/, ''));
        idx += 1;
      }
      blocks.push(
        <ul key={`ul-${idx}`} className="space-y-1 pl-4 list-disc text-xs text-foreground/90">
          {listItems.map((item, lIdx) => (
            <li key={lIdx} className="leading-relaxed">
              {renderInlineBold(item)}
            </li>
          ))}
        </ul>,
      );
      continue;
    }

    blocks.push(
      <p key={idx} className="text-xs text-foreground/90 leading-relaxed">
        {renderInlineBold(line)}
      </p>,
    );
    idx += 1;
  }

  return <div className="space-y-2">{blocks}</div>;
}

function SniffedFileChip({
  file,
  onOpenSourcePreview,
}: {
  file: SniffedFileItem;
  onOpenSourcePreview: (target: SourcePreviewTarget) => void;
}) {
  const [open, setOpen] = useState(false);
  const label = formatChineseDocCategory(file.detected_label, file.detected_category);

  function openPreview() {
    setOpen(false);
    onOpenSourcePreview({
      docId: file.doc_id,
      fileName: file.source_file_name || file.file_name,
      page: file.page || 1,
      tableIndex: file.table_index,
      rowIndex: file.row_index,
      title: label,
    });
  }

  return (
    <HoverCard open={open} onOpenChange={setOpen} openDelay={100} closeDelay={150}>
      <HoverCardTrigger asChild>
        <button
          type="button"
          onClick={openPreview}
          className="inline-flex items-center gap-1.5 h-7 px-2.5 rounded border border-border bg-card text-xs text-foreground hover:border-blue-400/70 hover:bg-blue-50/50 dark:hover:bg-blue-950/40 transition-colors cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-1"
        >
          <span
            className={cn(
              'w-1.5 h-1.5 rounded-full shrink-0',
              file.has_text_layer ? 'bg-emerald-500' : 'bg-amber-500',
            )}
            aria-hidden="true"
          />
          <FileText
            className="w-3.5 h-3.5 text-muted-foreground shrink-0"
            strokeWidth={1.75}
          />
          <span className="font-medium">{label}</span>
          <span className="font-mono text-[11px] text-muted-foreground tabular-nums">
            {file.page_or_sheet_count}p
          </span>
        </button>
      </HoverCardTrigger>
      <HoverCardContent
        side="bottom"
        align="start"
        className="w-80 p-3 space-y-2 bg-popover text-popover-foreground border-border shadow-md"
      >
        <div className="space-y-1">
          <div className="font-medium text-xs text-popover-foreground break-all leading-snug">
            {file.file_name}
          </div>
          <div className="flex flex-wrap items-center gap-1.5 text-[11px] text-muted-foreground">
            <span
              className={cn(
                'w-1.5 h-1.5 rounded-full shrink-0',
                file.has_text_layer ? 'bg-emerald-500' : 'bg-amber-500',
              )}
              aria-hidden="true"
            />
            <span>{file.has_text_layer ? '文字层可读' : '扫描影像件（需关注 OCR 核验）'}</span>
            <span>·</span>
            <span className="tabular-nums">{file.page_or_sheet_count} 页/表</span>
          </div>
        </div>
        {file.confidence_note && (
          <div className="text-[11px] text-muted-foreground pt-1.5 border-t border-border/60 leading-relaxed break-words">
            {file.confidence_note}
          </div>
        )}
        <Button
          type="button"
          variant="outline"
          size="xs"
          onClick={openPreview}
          className="w-full justify-center gap-1.5 text-blue-700 dark:text-blue-300 border-blue-200 dark:border-blue-800/70 hover:bg-blue-50/60 dark:hover:bg-blue-950/40"
        >
          <ExternalLink className="w-3 h-3" strokeWidth={1.75} />
          <span>点击直览原件 →</span>
        </Button>
      </HoverCardContent>
    </HoverCard>
  );
}

export function Stage01Inbox({
  summary,
  draft,
  onChangeDraft,
  onOpenSourcePreview,
  onJumpSection,
}: Stage01InboxProps) {
  const { sniffed_files, verified_counts, conflicts, ocr_checks, gap_decisions } =
    summary.gate1;

  const [gapModalOpen, setGapModalOpen] = useState(false);
  const [gapLoading, setGapLoading] = useState(false);
  const [gapError, setGapError] = useState<string | null>(null);
  const [gapMarkdown, setGapMarkdown] = useState('');
  const [gapCopied, setGapCopied] = useState(false);
  const [gapViewMode, setGapViewMode] = useState<'formatted' | 'raw'>('formatted');

  const isAllClear =
    conflicts.length === 0 && ocr_checks.length === 0 && gap_decisions.length === 0;

  const blockingGapCount = gap_decisions.filter(
    (g) => (draft.gapPolicies[g.gap_id] ?? g.policy) === 'block_company',
  ).length;

  const loadGapLetter = useCallback(async () => {
    setGapLoading(true);
    setGapError(null);
    try {
      const md = await api.fetchGapLetterMarkdown(summary.project_id);
      setGapMarkdown(md);
    } catch (err) {
      setGapError(
        err instanceof Error ? err.message : '加载企业补充资料沟通单失败',
      );
    } finally {
      setGapLoading(false);
    }
  }, [summary.project_id]);

  const handleOpenGapModal = useCallback(() => {
    setGapModalOpen(true);
    setGapCopied(false);
    void loadGapLetter();
  }, [loadGapLetter]);

  const handleCopyGapLetter = useCallback(async () => {
    if (!gapMarkdown) return;
    try {
      if (navigator.clipboard && navigator.clipboard.writeText) {
        await navigator.clipboard.writeText(gapMarkdown);
      } else {
        const ta = document.createElement('textarea');
        ta.value = gapMarkdown;
        ta.style.position = 'fixed';
        ta.style.opacity = '0';
        document.body.appendChild(ta);
        ta.select();
        document.execCommand('copy');
        document.body.removeChild(ta);
      }
      setGapCopied(true);
      toast.success('已复制追资沟通单全文，可直接粘贴至微信或邮件发送甲方');
      window.setTimeout(() => setGapCopied(false), 2000);
    } catch {
      toast.error('剪贴板复制失败，请切换至原文手动复制或直接下载 .md 文件');
    }
  }, [gapMarkdown]);

  function selectConflictCandidate(conflictId: string, candidateIndex: number) {
    onChangeDraft((prev) => ({
      ...prev,
      conflictSelections: {
        ...prev.conflictSelections,
        [conflictId]: candidateIndex,
      },
    }));
  }

  function handleConflictKeyDown(
    e: KeyboardEvent<HTMLDivElement>,
    conflictId: string,
    candidateCount: number,
  ) {
    const tag = (e.target as HTMLElement | null)?.tagName;
    if (tag === 'INPUT' || tag === 'TEXTAREA') return;
    if (/^[1-9]$/.test(e.key)) {
      const idx = Number(e.key) - 1;
      if (idx >= 0 && idx < candidateCount) {
        e.preventDefault();
        selectConflictCandidate(conflictId, idx);
      }
    }
  }

  function updateOcrOverride(checkId: string, value: string) {
    onChangeDraft((prev) => ({
      ...prev,
      ocrOverrides: {
        ...prev.ocrOverrides,
        [checkId]: value,
      },
    }));
  }

  function updateGapPolicy(
    gapId: string,
    policy: 'pass_with_advice' | 'block_company',
  ) {
    onChangeDraft((prev) => ({
      ...prev,
      gapPolicies: {
        ...prev.gapPolicies,
        [gapId]: policy,
      },
    }));
  }

  const verifiedSummaryCards = [
    {
      label: '原辅料',
      value: verified_counts['原辅材料'] ?? verified_counts['原辅料'] ?? 0,
    },
    {
      label: '主要设备',
      value: verified_counts['主要设备'] ?? 0,
    },
    {
      label: '评价单元',
      value: verified_counts['评价单元'] ?? 0,
    },
    {
      label: '检测数据',
      value: verified_counts['类比检测点次'] ?? verified_counts['检测数据'] ?? 0,
    },
  ];

  return (
    <div className="max-w-5xl mx-auto px-6 pt-6 pb-20 space-y-6">
      {/* Compact Document Strip */}
      <section aria-label="已收资文件嗅探清单" className="space-y-2.5">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-2">
            <FileSearch className="w-4 h-4 text-muted-foreground" strokeWidth={1.75} />
            <h2 className="text-xs font-semibold text-foreground tracking-wide">
              收资文件嗅探清单
            </h2>
            <Badge variant="muted" className="text-[11px] tabular-nums">
              {sniffed_files.length} 份文件
            </Badge>
          </div>
          <div className="flex flex-wrap items-center gap-3 text-xs text-muted-foreground tabular-nums">
            {verifiedSummaryCards.map((item) => (
              <span key={item.label}>
                {item.label}{' '}
                <strong className="font-medium text-foreground">{item.value}</strong>
              </span>
            ))}
            {gap_decisions.length === 0 && (
              <Button
                type="button"
                variant="outline"
                size="xs"
                onClick={handleOpenGapModal}
                className="gap-1.5 text-blue-700 dark:text-blue-300 border-blue-200 dark:border-blue-800/70 hover:bg-blue-50/60 dark:hover:bg-blue-950/40"
              >
                <ClipboardList className="w-3.5 h-3.5" strokeWidth={1.75} />
                <span>甲方追资沟通单</span>
              </Button>
            )}
          </div>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          {sniffed_files.length === 0 ? (
            <div className="text-xs text-muted-foreground py-2">
              暂无嗅探到的原始收资文件
            </div>
          ) : (
            sniffed_files.map((f, idx) => (
              <SniffedFileChip
                key={`${f.file_name}-${idx}`}
                file={f}
                onOpenSourcePreview={onOpenSourcePreview}
              />
            ))
          )}
        </div>
      </section>

      {/* Main Hairline Inbox Card */}
      {isAllClear ? (
        <section className="bg-card border border-border rounded-lg shadow-sm p-8 text-center space-y-5">
          <div className="w-10 h-10 rounded-full bg-emerald-50 dark:bg-emerald-950/40 border border-emerald-200 dark:border-emerald-800/60 text-emerald-600 dark:text-emerald-400 mx-auto flex items-center justify-center">
            <CheckCircle2 className="w-5 h-5" strokeWidth={1.75} />
          </div>
          <div className="space-y-1">
            <h3 className="text-sm font-semibold text-foreground">
              收资底座交叉核验全部通过
            </h3>
            <p className="text-xs text-muted-foreground max-w-md mx-auto leading-relaxed">
              当前项目无跨文件参数冲突、无低置信度扫描待确认项，亦无待处理的缺失资料缺口，可在底部栏直接签认解锁「02 方案契约」。
            </p>
          </div>
          <div className="grid grid-cols-2 sm:grid-cols-4 gap-3 max-w-xl mx-auto pt-1">
            {verifiedSummaryCards.map((item) => (
              <div
                key={item.label}
                className="rounded-md border border-border/80 bg-muted/40 px-3 py-2.5 text-center"
              >
                <div className="text-[11px] text-muted-foreground">{item.label}</div>
                <div className="text-lg font-semibold text-foreground tabular-nums mt-0.5">
                  {item.value}
                </div>
              </div>
            ))}
          </div>
        </section>
      ) : (
        <section
          aria-label="收资裁决待办收件箱"
          className="bg-card border border-border rounded-lg divide-y divide-border/60 shadow-sm overflow-hidden"
        >
          {/* 1. Cross-File Conflicts */}
          {conflicts.length > 0 && (
            <div className="divide-y divide-border/60">
              <div className="px-4 py-2.5 bg-muted/40 flex items-center justify-between gap-2">
                <div className="flex items-center gap-2">
                  <span className="w-1.5 h-1.5 rounded-full bg-blue-600 dark:bg-blue-400" />
                  <h3 className="text-xs font-semibold text-foreground">
                    跨文件参数冲突裁决
                  </h3>
                  <Badge variant="ink" className="text-[10px] tabular-nums">
                    {conflicts.length} 项
                  </Badge>
                </div>
                <span className="text-[11px] text-muted-foreground hidden sm:inline">
                  聚焦冲突行后可按{' '}
                  <kbd className="font-mono px-1 rounded border border-border bg-card text-foreground">
                    1
                  </kbd>{' '}
                  /{' '}
                  <kbd className="font-mono px-1 rounded border border-border bg-card text-foreground">
                    2
                  </kbd>{' '}
                  快速择优
                </span>
              </div>

              {conflicts.map((c) => {
                const selectedIndex =
                  draft.conflictSelections[c.conflict_id] ?? c.selected_index ?? 0;
                return (
                  <div
                    key={c.conflict_id}
                    tabIndex={0}
                    onKeyDown={(e) =>
                      handleConflictKeyDown(e, c.conflict_id, c.candidates.length)
                    }
                    className="px-4 py-3.5 space-y-2.5 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-ring"
                  >
                    <div className="flex items-center justify-between gap-2">
                      <span className="text-[13px] font-medium text-foreground">
                        {cleanDisplayText(c.label)}
                      </span>
                      <Badge
                        variant={c.resolved ? 'emerald' : 'ink'}
                        className="text-[10px]"
                      >
                        {c.resolved ? '已裁定基准值' : '请择优锁定基准值'}
                      </Badge>
                    </div>

                    <div
                      role="radiogroup"
                      aria-label={c.label}
                      className="grid grid-cols-1 md:grid-cols-2 gap-2.5"
                    >
                      {c.candidates.map((cand, idx) => {
                        const isSelected = selectedIndex === idx;
                        return (
                          <div
                            key={`${c.conflict_id}-${idx}`}
                            role="radio"
                            aria-checked={isSelected}
                            tabIndex={0}
                            onClick={() => selectConflictCandidate(c.conflict_id, idx)}
                            onKeyDown={(e) => {
                              if (e.key === 'Enter' || e.key === ' ') {
                                e.preventDefault();
                                selectConflictCandidate(c.conflict_id, idx);
                              }
                            }}
                            className={cn(
                              'rounded-md border px-3 py-2.5 cursor-pointer transition-all text-left space-y-1.5 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring',
                              isSelected
                                ? 'border-blue-600 dark:border-blue-500 bg-blue-50/40 dark:bg-blue-950/35 ring-1 ring-blue-600/15 dark:ring-blue-500/25'
                                : 'border-border bg-card hover:border-muted-foreground/40 hover:bg-accent/40',
                            )}
                          >
                            <div className="flex items-start justify-between gap-2">
                              <div className="flex items-center gap-2 min-w-0">
                                <span
                                  className={cn(
                                    'inline-flex items-center justify-center w-4 h-4 rounded text-[10px] font-mono tabular-nums shrink-0 border',
                                    isSelected
                                      ? 'bg-blue-600 dark:bg-blue-500 text-white border-blue-600 dark:border-blue-500'
                                      : 'bg-muted text-muted-foreground border-border',
                                  )}
                                >
                                  {idx + 1}
                                </span>
                                <span className="text-[13px] font-semibold text-foreground tabular-nums break-words">
                                  {cand.display_text}
                                </span>
                              </div>
                              {isSelected && (
                                <Check
                                  className="w-4 h-4 text-blue-600 dark:text-blue-400 shrink-0 mt-0.5"
                                  strokeWidth={2}
                                />
                              )}
                            </div>

                            <div className="flex items-center justify-between gap-2 pl-6 text-[11px] text-muted-foreground">
                              <button
                                type="button"
                                onClick={(e) => {
                                  e.stopPropagation();
                                  onOpenSourcePreview({
                                    docId: cand.doc_id,
                                    fileName: cand.source_file_name || cand.source_doc,
                                    page: cand.page ?? parsePageFromLocator(cand.page_or_loc),
                                    tableIndex: cand.table_index,
                                    rowIndex: cand.row_index,
                                    quote: cand.quote_snippet || cand.display_text,
                                    title: cleanDisplayText(c.label),
                                  });
                                }}
                                className="inline-flex items-center gap-1 min-w-0 max-w-full rounded border border-border bg-card px-1.5 py-0.5 text-[11px] text-foreground/80 hover:border-blue-400/70 hover:bg-blue-50/50 dark:hover:bg-blue-950/40 hover:text-blue-700 dark:hover:text-blue-300 transition-colors cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
                              >
                                <FileText
                                  className="w-3 h-3 shrink-0 text-blue-600 dark:text-blue-400"
                                  strokeWidth={1.75}
                                />
                                <span className="truncate">
                                  {cleanDisplayText(cand.source_doc)}
                                  {cand.page_or_loc ? ` · ${cand.page_or_loc}` : ''}
                                </span>
                              </button>

                              {cand.quote_snippet && (
                                <Popover>
                                  <PopoverTrigger asChild>
                                    <button
                                      type="button"
                                      onClick={(e) => e.stopPropagation()}
                                      className="inline-flex items-center gap-1 text-[11px] text-blue-600 dark:text-blue-400 hover:text-blue-700 dark:hover:text-blue-300 shrink-0 rounded px-1 py-0.5 hover:bg-blue-50 dark:hover:bg-blue-950/40 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
                                    >
                                      <Quote className="w-3 h-3" strokeWidth={1.75} />
                                      <span>原件摘录</span>
                                    </button>
                                  </PopoverTrigger>
                                  <PopoverContent
                                    align="end"
                                    className="w-80 p-3 text-xs space-y-2 bg-popover text-popover-foreground border-border"
                                    onClick={(e) => e.stopPropagation()}
                                  >
                                    <div className="font-medium text-popover-foreground">
                                      {cleanDisplayText(cand.source_doc)}
                                      {cand.page_or_loc ? `（${cand.page_or_loc}）` : ''}
                                    </div>
                                    <p className="text-muted-foreground leading-relaxed bg-muted/50 border border-border/80 rounded p-2">
                                      {cand.quote_snippet}
                                    </p>
                                    <Button
                                      type="button"
                                      variant="outline"
                                      size="xs"
                                      className="w-full justify-center text-blue-700 dark:text-blue-300 border-blue-200 dark:border-blue-800/70 hover:bg-blue-50/60 dark:hover:bg-blue-950/40"
                                      onClick={() =>
                                        onOpenSourcePreview({
                                          docId: cand.doc_id,
                                          fileName: cand.source_file_name || cand.source_doc,
                                          page:
                                            cand.page ?? parsePageFromLocator(cand.page_or_loc),
                                          tableIndex: cand.table_index,
                                          rowIndex: cand.row_index,
                                          quote: cand.quote_snippet || cand.display_text,
                                          title: cleanDisplayText(c.label),
                                        })
                                      }
                                    >
                                      <ExternalLink className="w-3 h-3" strokeWidth={1.75} />
                                      直览原件对应页码核验
                                    </Button>
                                  </PopoverContent>
                                </Popover>
                              )}
                            </div>
                          </div>
                        );
                      })}
                    </div>
                  </div>
                );
              })}
            </div>
          )}

          {/* 2. Low-Confidence / OCR Checks */}
          {ocr_checks.length > 0 && (
            <div className="divide-y divide-border/60">
              <div className="px-4 py-2.5 bg-muted/40 flex items-center gap-2">
                <ScanLine
                  className="w-3.5 h-3.5 text-amber-600 dark:text-amber-400"
                  strokeWidth={1.75}
                />
                <h3 className="text-xs font-semibold text-foreground">
                  低置信度 / 扫描件数值核验
                </h3>
                <Badge variant="amber" className="text-[10px] tabular-nums">
                  {ocr_checks.length} 项
                </Badge>
              </div>

              {ocr_checks.map((chk) => {
                const value = draft.ocrOverrides[chk.check_id] ?? chk.current_value;
                return (
                  <div
                    key={chk.check_id}
                    className="px-4 py-3.5 flex flex-col sm:flex-row sm:items-center justify-between gap-3"
                  >
                    <div className="space-y-1 min-w-0">
                      <div className="flex flex-wrap items-center gap-2">
                        <span className="text-[13px] font-medium text-foreground">
                          {cleanDisplayText(chk.label)}
                        </span>
                        <button
                          type="button"
                          onClick={() =>
                            onOpenSourcePreview({
                              docId: chk.doc_id,
                              fileName: chk.source_file_name || chk.source_doc,
                              page: chk.page,
                              tableIndex: chk.table_index,
                              rowIndex: chk.row_index,
                              quote: chk.current_value,
                              title: cleanDisplayText(chk.label),
                            })
                          }
                          className="inline-flex items-center gap-1 rounded border border-border bg-muted/50 px-1.5 py-0.5 text-[10.5px] text-foreground/85 hover:border-blue-400/70 hover:bg-blue-50/50 dark:hover:bg-blue-950/40 hover:text-blue-700 dark:hover:text-blue-300 transition-colors cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
                        >
                          <FileText
                            className="w-3 h-3 text-blue-600 dark:text-blue-400 shrink-0"
                            strokeWidth={1.75}
                          />
                          <span>{cleanDisplayText(chk.source_doc)}</span>
                          {chk.page ? (
                            <span className="font-mono text-[10px] text-muted-foreground">
                              P{chk.page}
                            </span>
                          ) : null}
                        </button>
                      </div>
                      <p className="text-xs text-muted-foreground leading-relaxed">
                        {chk.reason}
                      </p>
                    </div>

                    <div className="flex items-center gap-2 shrink-0">
                      <Input
                        value={value}
                        onChange={(e) => updateOcrOverride(chk.check_id, e.target.value)}
                        aria-label={chk.label}
                        className="h-8 w-44 tabular-nums text-xs"
                      />
                      {chk.unit && (
                        <span className="text-xs text-muted-foreground shrink-0">
                          {chk.unit}
                        </span>
                      )}
                    </div>
                  </div>
                );
              })}
            </div>
          )}

          {/* 3. Missing Data Gap Triage */}
          {gap_decisions.length > 0 && (
            <div className="divide-y divide-border/60">
              <div className="px-4 py-2.5 bg-muted/40 flex flex-wrap items-center justify-between gap-2">
                <div className="flex items-center gap-2">
                  <AlertTriangle
                    className="w-3.5 h-3.5 text-amber-600 dark:text-amber-400"
                    strokeWidth={1.75}
                  />
                  <h3 className="text-xs font-semibold text-foreground">
                    缺失资料与工程缺口分诊
                  </h3>
                  <Badge variant="amber" className="text-[10px] tabular-nums">
                    {gap_decisions.length} 项
                  </Badge>
                </div>
                <Button
                  type="button"
                  variant="outline"
                  size="xs"
                  onClick={handleOpenGapModal}
                  className="gap-1.5 border-blue-300 dark:border-blue-700/80 bg-blue-50/70 dark:bg-blue-950/45 text-blue-800 dark:text-blue-200 hover:bg-blue-100/80 dark:hover:bg-blue-900/55"
                >
                  <ClipboardList className="w-3.5 h-3.5" strokeWidth={1.75} />
                  <span>生成甲方追资沟通单</span>
                </Button>
              </div>

              {gap_decisions.map((gap) => {
                const policy = draft.gapPolicies[gap.gap_id] ?? gap.policy;
                const isBlocking = policy === 'block_company';
                return (
                  <div
                    key={gap.gap_id}
                    className="px-4 py-3.5 flex flex-col md:flex-row md:items-center justify-between gap-3"
                  >
                    <div className="space-y-1.5 min-w-0">
                      <div className="flex flex-wrap items-center gap-2">
                        <span
                          className={cn(
                            'w-1.5 h-1.5 rounded-full shrink-0',
                            isBlocking ? 'bg-rose-500' : 'bg-amber-500',
                          )}
                        />
                        <span className="text-[13px] font-medium text-foreground">
                          {gap.item_title}
                        </span>
                      </div>
                      <p className="text-xs text-muted-foreground leading-relaxed">
                        {gap.reason}
                      </p>
                      {gap.impacted_sections.length > 0 && (
                        <div className="flex flex-wrap items-center gap-1 pt-0.5">
                          <span className="text-[11px] text-muted-foreground mr-0.5">
                            涉及章节
                          </span>
                          {gap.impacted_sections.map((sec) => {
                            const secCode = sec.replace(/^§/, '');
                            if (onJumpSection) {
                              return (
                                <button
                                  key={sec}
                                  type="button"
                                  onClick={() => onJumpSection(secCode)}
                                  title={`跳转至第 ${secCode} 节`}
                                  className="inline-flex items-center rounded border border-border bg-card px-1.5 py-0 h-4 font-mono text-[10px] font-medium tabular-nums text-muted-foreground hover:border-blue-400/70 hover:bg-blue-50/60 dark:hover:bg-blue-950/40 hover:text-blue-700 dark:hover:text-blue-300 transition-colors cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
                                >
                                  §{secCode}
                                </button>
                              );
                            }
                            return (
                              <Badge
                                key={sec}
                                variant="outline"
                                className="font-mono text-[10px] px-1.5 py-0 h-4 tabular-nums text-muted-foreground"
                              >
                                §{secCode}
                              </Badge>
                            );
                          })}
                        </div>
                      )}
                    </div>

                    <div className="shrink-0">
                      <Select
                        value={policy}
                        onValueChange={(val) =>
                          updateGapPolicy(
                            gap.gap_id,
                            val as 'pass_with_advice' | 'block_company',
                          )
                        }
                      >
                        <SelectTrigger
                          aria-label={`${gap.item_title} 处置策略`}
                          className={cn(
                            'h-8 w-[244px] text-xs',
                            isBlocking
                              ? 'border-rose-300 dark:border-rose-800/70 bg-rose-50/50 dark:bg-rose-950/35 text-rose-800 dark:text-rose-200'
                              : 'border-border bg-card text-foreground',
                          )}
                        >
                          <SelectValue />
                        </SelectTrigger>
                        <SelectContent align="end">
                          <SelectItem value="pass_with_advice" className="text-xs">
                            标注建议值 · 转设计专篇核实放行
                          </SelectItem>
                          <SelectItem value="block_company" className="text-xs">
                            阻断成文 · 催收企业补充资料
                          </SelectItem>
                        </SelectContent>
                      </Select>
                    </div>
                  </div>
                );
              })}
            </div>
          )}
        </section>
      )}

      {/* Structured Client Gap Letter Preview Modal */}
      <ModalShell
        open={gapModalOpen}
        onOpenChange={setGapModalOpen}
        title="建设项目职业病危害预评价待补充/核实技术资料沟通单"
        description={`${summary.project_title}（${summary.company_name}）· 一键复制发微信/邮件或下载标准 Markdown 沟通单`}
        icon={<ClipboardList className="w-4 h-4" strokeWidth={1.75} />}
        maxWidthClassName="sm:max-w-[780px]"
        subHeader={
          <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
            <div className="flex flex-wrap items-center gap-2">
              <Badge variant="amber" className="text-[10.5px] tabular-nums">
                缺口共 {gap_decisions.length} 项
              </Badge>
              {blockingGapCount > 0 ? (
                <Badge variant="rose" className="text-[10.5px] tabular-nums">
                  阻断催收 {blockingGapCount} 项
                </Badge>
              ) : null}
              <span className="text-[11px] text-muted-foreground">
                基于收资核验底座自动结构化生成
              </span>
            </div>
            <div className="flex items-center gap-1.5">
              <div className="inline-flex rounded-md border border-border bg-card p-0.5">
                <button
                  type="button"
                  onClick={() => setGapViewMode('formatted')}
                  className={cn(
                    'px-2 py-0.5 text-[11px] rounded transition-colors cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring',
                    gapViewMode === 'formatted'
                      ? 'bg-foreground text-background font-medium'
                      : 'text-muted-foreground hover:text-foreground',
                  )}
                >
                  公文阅读
                </button>
                <button
                  type="button"
                  onClick={() => setGapViewMode('raw')}
                  className={cn(
                    'px-2 py-0.5 text-[11px] rounded transition-colors cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring',
                    gapViewMode === 'raw'
                      ? 'bg-foreground text-background font-medium'
                      : 'text-muted-foreground hover:text-foreground',
                  )}
                >
                  Markdown 原文
                </button>
              </div>
              <Button
                type="button"
                variant="ghost"
                size="xs"
                disabled={gapLoading}
                onClick={() => void loadGapLetter()}
              >
                {gapLoading ? (
                  <Loader2 className="w-3 h-3 animate-spin" />
                ) : (
                  <RefreshCw className="w-3 h-3" strokeWidth={1.75} />
                )}
                刷新
              </Button>
            </div>
          </div>
        }
        footer={
          <>
            <Button
              type="button"
              variant="default"
              size="xs"
              disabled={gapLoading || !gapMarkdown}
              onClick={() => void handleCopyGapLetter()}
            >
              {gapCopied ? (
                <Check className="w-3.5 h-3.5" strokeWidth={2} />
              ) : (
                <Copy className="w-3.5 h-3.5" strokeWidth={1.75} />
              )}
              <span>{gapCopied ? '已复制全文' : '复制全文发微信/邮件'}</span>
            </Button>
            <Button variant="outline" size="xs" asChild>
              <a href={api.getGapLetterDownloadUrl(summary.project_id)} download>
                <Download className="w-3.5 h-3.5" strokeWidth={1.75} />
                <span>下载 .md 追资单</span>
              </a>
            </Button>
            <Button
              type="button"
              variant="ghost"
              size="xs"
              onClick={() => setGapModalOpen(false)}
            >
              关闭
            </Button>
          </>
        }
      >
        <div className="p-5">
          {gapLoading ? (
            <div className="space-y-2.5">
              <Skeleton className="h-5 w-2/3" />
              <Skeleton className="h-4 w-full" />
              <Skeleton className="h-4 w-11/12" />
              <Skeleton className="h-24 w-full mt-2" />
              <Skeleton className="h-4 w-4/5" />
            </div>
          ) : gapError ? (
            <CalloutBanner
              tone="danger"
              title="加载补充资料沟通单失败"
              actions={
                <Button
                  type="button"
                  variant="outline"
                  size="xs"
                  onClick={() => void loadGapLetter()}
                >
                  <RefreshCw className="w-3 h-3" />
                  重试
                </Button>
              }
            >
              {gapError}
            </CalloutBanner>
          ) : !gapMarkdown ? (
            <div className="py-8 text-center text-xs text-muted-foreground">
              当前暂无补充资料沟通单正文内容
            </div>
          ) : gapViewMode === 'raw' ? (
            <pre className="rounded-md border border-border bg-muted/40 p-4 text-xs leading-relaxed text-foreground whitespace-pre-wrap break-words font-mono">
              {gapMarkdown}
            </pre>
          ) : (
            <div className="rounded-lg border border-border bg-card p-5">
              <GapLetterPreviewBody markdown={gapMarkdown} />
            </div>
          )}
        </div>
      </ModalShell>
    </div>
  );
}
