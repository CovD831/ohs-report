import * as React from 'react';
import { diffChars } from 'diff';
import {
  AlertTriangle,
  ArrowRight,
  BookOpenCheck,
  Check,
  CheckCircle2,
  ChevronDown,
  ChevronLeft,
  ChevronRight,
  ChevronUp,
  ClipboardCheck,
  Edit3,
  ExternalLink,
  FileSearch,
  FileText,
  GitCompareArrows,
  Image as ImageIcon,
  Loader2,
  Lock,
  PanelLeft,
  PanelRight,
  RotateCcw,
  Save,
  Search,
  ShieldAlert,
  ShieldCheck,
  Sparkles,
  Wrench,
  X,
} from 'lucide-react';
import { toast } from 'sonner';

import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import {
  Collapsible,
  CollapsibleContent,
  CollapsibleTrigger,
} from '@/components/ui/collapsible';
import { Input } from '@/components/ui/input';
import { Popover, PopoverContent, PopoverTrigger } from '@/components/ui/popover';
import { Progress } from '@/components/ui/progress';
import {
  ResizableHandle,
  ResizablePanel,
  ResizablePanelGroup,
} from '@/components/ui/resizable';
import { ScrollArea } from '@/components/ui/scroll-area';
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select';
import { Skeleton } from '@/components/ui/skeleton';
import { Switch } from '@/components/ui/switch';
import { Tabs, TabsList, TabsTrigger } from '@/components/ui/tabs';
import { Textarea } from '@/components/ui/textarea';
import { Tooltip, TooltipContent, TooltipTrigger } from '@/components/ui/tooltip';
import { CalloutBanner } from '@/design-system';
import * as api from '@/lib/api';
import { cleanDisplayText, cn } from '@/lib/utils';
import type { Stage03EditorialProps } from '@/types/props';
import type {
  GenerateRequest,
  ProjectEvidenceDetailResponse,
  ProvenanceBadge,
  ReportTableData,
  SectionViewItem,
  SourcePreviewTarget,
} from '@/types/workbench';

type OutlineFilter = 'all' | 'diff' | 'stale' | 'locked' | 'alert';

const PRESET_REWRITE_INSTRUCTIONS = [
  '精炼表述并强化工程控制风速与联锁要求',
  '核对并强化 GBZ 188 监护衔接逻辑',
  '按监管评审口径增强结论严谨性与规范引用',
  '压缩冗余措辞，突出关键控制点与个体防护匹配',
];

// Matches standard codes (GBZ/T 196-2007, GBZ 2.1—2019, GB 50016-2014, etc.) or table refs (表3.1-1)
const CITATION_REGEX =
  /((?:GBZ\/T|GBZ|GB\/T|GB|WS\/T|AQ\/T|AQ)\s*\d+(?:\.\d+)?[—\-](?:19|20)\d{2})|(表\s*\d+(?:\.\d+)?-\d+)/g;

const STANDARD_CHECK_REGEX =
  /(?:GBZ\/T|GBZ|GB\/T|GB|WS\/T|AQ\/T|AQ)\s*\d+(?:\.\d+)?[—\-](?:19|20)\d{2}/;

const FILE_EXT_REGEX = /\.(?:pdf|docx?|xlsx?|csv|png|jpe?g|webp|txt|md)$/i;

const STANDARD_SOURCE_DOC_REGEX =
  /(?:GBZ\/T|GBZ|GB\/T|GB|AQ\/T|AQ|WS\/T|WS)\s*\d+|《.*(?:标准|规范|导则|目录|条例|法)》/;

const STANDARD_CODE_EXTRACT_REGEX =
  /(?:GBZ\/T|GBZ|GB\/T|GB|AQ\/T|AQ|WS\/T|WS)\s*\d+(?:\.\d+)?(?:[—\-](?:19|20)\d{2})?/;

function getStandardQueryFromSourceDoc(docName: string): string | null {
  const trimmed = (docName || '').trim();
  if (!trimmed || FILE_EXT_REGEX.test(trimmed)) return null;
  if (!STANDARD_SOURCE_DOC_REGEX.test(trimmed)) return null;
  const codeMatch = trimmed.match(STANDARD_CODE_EXTRACT_REGEX);
  if (codeMatch?.[0]) return codeMatch[0].trim();
  const titleMatch = trimmed.match(/《([^》]+)》/);
  if (titleMatch?.[1]) return titleMatch[1].trim();
  return cleanDisplayText(trimmed);
}

function renderInteractiveParagraph(
  text: string,
  onInspectStandard: (query: string) => void,
  onScrollToTable: (tableId: string) => void,
): React.ReactNode[] {
  const nodes: React.ReactNode[] = [];
  let lastIndex = 0;
  CITATION_REGEX.lastIndex = 0;
  let match: RegExpExecArray | null;

  while ((match = CITATION_REGEX.exec(text)) !== null) {
    if (match.index > lastIndex) {
      nodes.push(text.slice(lastIndex, match.index));
    }
    const stdCode = match[1];
    const tableRef = match[2];
    const key = `${match.index}-${match[0]}`;

    if (stdCode) {
      nodes.push(
        <button
          key={key}
          type="button"
          onClick={() => onInspectStandard(stdCode.trim())}
          className="inline font-sans text-[0.92em] text-blue-700 dark:text-blue-400 underline decoration-blue-300 dark:decoration-blue-500/60 underline-offset-2 hover:bg-blue-50/80 dark:hover:bg-blue-950/50 hover:text-blue-800 dark:hover:text-blue-300 rounded px-0.5 transition-colors cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
        >
          {stdCode}
        </button>,
      );
    } else if (tableRef) {
      const normalizedTableId = tableRef.replace(/^表\s*/, '').trim();
      nodes.push(
        <button
          key={key}
          type="button"
          onClick={() => onScrollToTable(normalizedTableId)}
          className="inline font-sans text-[0.92em] text-foreground underline decoration-muted-foreground/60 decoration-dotted underline-offset-2 hover:bg-muted rounded px-0.5 transition-colors cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
        >
          {tableRef}
        </button>,
      );
    }
    lastIndex = match.index + match[0].length;
  }

  if (lastIndex < text.length) {
    nodes.push(text.slice(lastIndex));
  }
  return nodes;
}

interface DiffSegment {
  value: string;
  added?: boolean;
  removed?: boolean;
}

function buildDiffParagraphs(before: string[], after: string[]): DiffSegment[][] {
  const parts = diffChars(before.join('\n\n'), after.join('\n\n'));
  const paragraphs: DiffSegment[][] = [[]];

  for (const part of parts) {
    const chunks = part.value.split(/\n\n+/);
    chunks.forEach((chunk, idx) => {
      if (idx > 0) {
        paragraphs.push([]);
      }
      if (chunk.length > 0) {
        paragraphs[paragraphs.length - 1].push({
          value: chunk,
          added: part.added,
          removed: part.removed,
        });
      }
    });
  }

  return paragraphs.filter((p) => p.length > 0);
}

function getSectionDotClass(sec: SectionViewItem): string {
  if (sec.audit_violations.length > 0) return 'bg-rose-600 dark:bg-rose-500';
  if (sec.pending_diff) return 'bg-violet-600 dark:bg-violet-400';
  if (sec.is_stale) return 'bg-amber-500';
  if (sec.human_locked) return 'bg-blue-600 dark:bg-blue-400';
  if (sec.is_generated) return 'bg-emerald-600 dark:bg-emerald-500';
  return 'bg-zinc-300 dark:bg-zinc-600';
}

function isStandardBadge(b: ProvenanceBadge): boolean {
  return Boolean(b.standard_code) || STANDARD_CHECK_REGEX.test(b.label);
}

function getStandardBadgeMeta(state?: string | null): {
  variant: 'ink' | 'rose' | 'amber';
  label: string;
} {
  if (state && /废止|作废|淘汰/.test(state)) {
    return { variant: 'rose', label: '废止标准' };
  }
  if (state && /未收录/.test(state)) {
    return { variant: 'amber', label: '库未收录' };
  }
  return { variant: 'ink', label: '现行有效标准' };
}

function getOriginBadgeVariant(
  originLabel?: string | null,
  dataOrigin?: string | null,
): 'ink' | 'emerald' | 'amber' | 'muted' {
  const combined = `${originLabel || ''} ${dataOrigin || ''}`;
  if (combined.includes('确定性推导') || combined.includes('derived')) return 'emerald';
  if (combined.includes('工程参考模板') || combined.includes('template') || combined.includes('reference')) {
    return 'amber';
  }
  if (
    combined.includes('原件提取') ||
    combined.includes('标准库匹配') ||
    combined.includes('source') ||
    combined.includes('standard')
  ) {
    return 'ink';
  }
  return 'muted';
}

function formatLockedValue(val: unknown): string {
  if (val == null) return '—';
  if (typeof val === 'string') return val;
  if (typeof val === 'number' || typeof val === 'boolean') return String(val);
  try {
    return JSON.stringify(val);
  } catch {
    return String(val);
  }
}

function isLockedValuePresentInText(val: unknown, bodyText: string): boolean {
  if (!bodyText || val == null) return false;
  const str = formatLockedValue(val).trim();
  if (!str) return false;
  if (bodyText.includes(str)) return true;

  // Normalize thousands separators / spaces for numeric checks
  const normalizedBody = bodyText.replace(/,/g, '').replace(/\s+/g, '');
  const normalizedVal = str.replace(/,/g, '').replace(/\s+/g, '');
  if (normalizedVal && normalizedBody.includes(normalizedVal)) return true;

  // Extract pure numeric core if string contains unit (e.g. "4100万美元" or "85 dB(A)")
  const numMatch = normalizedVal.match(/\d+(?:\.\d+)?/);
  if (numMatch && numMatch[0].length >= 2) {
    return normalizedBody.includes(numMatch[0]);
  }
  return false;
}

function getAuthoringModeMeta(mode: string): {
  label: string;
  variant: 'emerald' | 'ink' | 'muted';
} {
  if (mode === 'deterministic_prose') {
    return { label: '确定性模板直出', variant: 'emerald' };
  }
  if (mode === 'llm_controlled') {
    return { label: '判定卡受控成文', variant: 'ink' };
  }
  return { label: mode || '受控成文', variant: 'muted' };
}

const LARGE_TABLE_PAGE_SIZE = 25;

function describeRenderFlowchart(rawKey: string, secTitle?: string): {
  diagramTitle: string;
  specBadge: string;
} {
  const key = rawKey.trim();
  if (key === 'eval_procedure') {
    return {
      diagramTitle: '建设项目职业病危害预评价工作程序图（GBZ/T 196—2025 附录B）',
      specBadge: '工作程序框图',
    };
  }
  if (key === 'qc_procedure') {
    return {
      diagramTitle: '职业病危害预评价全过程三级质量控制流程图（GBZ 331—2024）',
      specBadge: '三级质控框图',
    };
  }
  if (key === 'wind_rose') {
    return {
      diagramTitle: '建设项目区域 16 方位全年及夏季风向玫瑰示意图（GBZ 1—2010）',
      specBadge: '16 方位风玫瑰图',
    };
  }
  if (key === 'plant_zonation') {
    return {
      diagramTitle: '厂区总平面功能分区及 CCP / 气体报警 / 应急冲淋洗眼布置示意图',
      specBadge: '总平面功能分区图',
    };
  }
  if (key.startsWith('process_line:')) {
    const rawLineToken = key.slice('process_line:'.length).trim();
    const fallbackTitle = (secTitle || '').replace(/(?:生产)?工艺流程(?:分析)?$/, '').trim();
    const displayLine =
      rawLineToken && !/^\d+$/.test(rawLineToken) ? rawLineToken : fallbackTitle;
    return {
      diagramTitle: displayLine
        ? `「${displayLine}」生产工艺流程及产尘、产毒、噪声节点与防护去向标注图`
        : '生产工艺流程及产尘、产毒、噪声节点与防护去向标注图',
      specBadge: '工艺产害标注图',
    };
  }
  return {
    diagramTitle: `公文工程附图（${key}）`,
    specBadge: '公文矢量工程图',
  };
}

interface MountedReportTableProps {
  tbl: ReportTableData;
  onInspectStandard: (query: string) => void;
  onOpenSourcePreview: (target: SourcePreviewTarget) => void;
}

function MountedReportTable({
  tbl,
  onInspectStandard,
  onOpenSourcePreview,
}: MountedReportTableProps) {
  const [tableFilter, setTableFilter] = React.useState('');
  const [expanded, setExpanded] = React.useState(false);

  const tableNum = (tbl.table_number || tbl.table_id).replace(/^表\s*/, '').trim();
  const headerRows: string[][] =
    Array.isArray(tbl.headers) && tbl.headers.length > 0
      ? Array.isArray(tbl.headers[0])
        ? tbl.headers
        : [tbl.headers as unknown as string[]]
      : [];
  const colCount = Math.max(
    1,
    headerRows[headerRows.length - 1]?.length ||
      headerRows[0]?.length ||
      tbl.rows[0]?.length ||
      1,
  );
  const isAdvisoryFootnote = Boolean(
    tbl.footnote && /参考|建议|设计|模板|专篇/.test(tbl.footnote),
  );
  const tableSources = tbl.sources ?? [];
  const isLargeTable = tbl.rows.length > LARGE_TABLE_PAGE_SIZE;

  const filteredRows = React.useMemo(() => {
    const q = tableFilter.trim().toLowerCase();
    if (!isLargeTable || !q) return tbl.rows;
    return tbl.rows.filter((row) =>
      row.some((cell) => (cell || '').toLowerCase().includes(q)),
    );
  }, [tbl.rows, tableFilter, isLargeTable]);

  const canFold = filteredRows.length > LARGE_TABLE_PAGE_SIZE;
  const visibleRows = React.useMemo(() => {
    if (!isLargeTable || expanded || !canFold) return filteredRows;
    return filteredRows.slice(0, LARGE_TABLE_PAGE_SIZE);
  }, [isLargeTable, expanded, canFold, filteredRows]);

  return (
    <section
      id={`report-table-${tableNum}`}
      className="my-5 scroll-mt-16 space-y-2"
    >
      <div
        className={cn(
          'flex flex-wrap items-center gap-2 font-sans',
          isLargeTable ? 'justify-between' : 'justify-center',
        )}
      >
        <div className="flex flex-wrap items-center gap-2 min-w-0">
          <span className="text-[13px] font-semibold text-foreground">
            表{tableNum} {tbl.title}
          </span>
          {tbl.origin_label ? (
            <Badge
              variant={getOriginBadgeVariant(tbl.origin_label, tbl.data_origin)}
              className="text-[10px]"
            >
              {tbl.origin_label}
            </Badge>
          ) : null}
          {isLargeTable ? (
            <Badge variant="muted" className="text-[10px] font-mono tabular-nums">
              {tableFilter.trim()
                ? `匹配 ${filteredRows.length} / ${tbl.rows.length} 行`
                : `共 ${tbl.rows.length} 行`}
            </Badge>
          ) : null}
        </div>

        {isLargeTable ? (
          <div className="flex flex-wrap items-center gap-1.5 shrink-0">
            <div className="relative">
              <Search
                className="w-3 h-3 text-muted-foreground absolute left-2 top-1/2 -translate-y-1/2 pointer-events-none"
                strokeWidth={1.75}
              />
              <Input
                value={tableFilter}
                onChange={(e) => {
                  setTableFilter(e.target.value);
                  setExpanded(false);
                }}
                placeholder="搜索物料/设备/车间/介质..."
                aria-label={`筛选表${tableNum}内容`}
                className="h-7 w-48 pl-7 pr-6 text-[11.5px] bg-card"
              />
              {tableFilter ? (
                <button
                  type="button"
                  onClick={() => setTableFilter('')}
                  aria-label="清除表内筛选"
                  className="absolute right-1.5 top-1/2 -translate-y-1/2 text-muted-foreground hover:text-foreground cursor-pointer rounded focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
                >
                  <X className="w-3 h-3" strokeWidth={1.75} />
                </button>
              ) : null}
            </div>
            {canFold ? (
              <Button
                type="button"
                variant="outline"
                size="xs"
                onClick={() => setExpanded((prev) => !prev)}
                className="gap-1 text-[11px]"
              >
                {expanded ? (
                  <>
                    <ChevronUp className="w-3 h-3" strokeWidth={1.75} />
                    <span>收起至前 {LARGE_TABLE_PAGE_SIZE} 行</span>
                  </>
                ) : (
                  <>
                    <ChevronDown className="w-3 h-3" strokeWidth={1.75} />
                    <span>展开全部 {filteredRows.length} 行</span>
                  </>
                )}
              </Button>
            ) : null}
          </div>
        ) : null}
      </div>

      <div className="table-scroll-shadow overflow-x-auto">
        <table className="w-full border-collapse border-t-2 border-b-2 border-zinc-800 dark:border-zinc-300 text-xs font-sans">
          {headerRows.length > 0 ? (
            <thead className="sticky top-0 z-10 bg-zinc-50 dark:bg-zinc-900/80 border-b border-zinc-400 dark:border-zinc-500">
              {headerRows.map((hRow, hrIdx) => (
                <tr
                  key={hrIdx}
                  className={cn(
                    hrIdx < headerRows.length - 1 && 'border-b border-border',
                  )}
                >
                  {hRow.map((head, hIdx) => (
                    <th
                      key={hIdx}
                      className="px-2.5 py-2 text-left font-semibold text-zinc-900 dark:text-zinc-100 whitespace-nowrap"
                    >
                      {head}
                    </th>
                  ))}
                </tr>
              ))}
            </thead>
          ) : null}
          <tbody>
            {visibleRows.length === 0 ? (
              <tr>
                <td
                  colSpan={colCount}
                  className="px-2.5 py-4 text-center text-muted-foreground"
                >
                  {tableFilter.trim() ? (
                    <div className="inline-flex items-center gap-2">
                      <span>未找到包含「{tableFilter.trim()}」的台账行</span>
                      <button
                        type="button"
                        onClick={() => setTableFilter('')}
                        className="text-blue-700 dark:text-blue-400 hover:underline cursor-pointer"
                      >
                        清除筛选
                      </button>
                    </div>
                  ) : (
                    '暂无数据行'
                  )}
                </td>
              </tr>
            ) : (
              visibleRows.map((row, rIdx) => (
                <tr
                  key={rIdx}
                  className="border-b border-border/60 last:border-b-0 hover:bg-muted/50"
                >
                  {row.map((cell, cIdx) => (
                    <td
                      key={cIdx}
                      className="px-2.5 py-1.5 text-zinc-700 dark:text-zinc-300 align-top tabular-nums"
                    >
                      {cell || '—'}
                    </td>
                  ))}
                </tr>
              ))
            )}
          </tbody>
        </table>
      </div>

      {isLargeTable && canFold ? (
        <div className="flex items-center justify-center pt-0.5 font-sans">
          <button
            type="button"
            onClick={() => setExpanded((prev) => !prev)}
            className="w-full py-1.5 px-3 rounded-md border border-dashed border-border bg-muted/35 hover:bg-muted/70 text-xs font-medium text-foreground/85 hover:text-foreground inline-flex items-center justify-center gap-1.5 transition-colors cursor-pointer tabular-nums focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
          >
            {expanded ? (
              <>
                <ChevronUp className="w-3.5 h-3.5 text-muted-foreground" strokeWidth={1.75} />
                <span>收起至前 {LARGE_TABLE_PAGE_SIZE} 行（共 {filteredRows.length} 行台账）</span>
              </>
            ) : (
              <>
                <ChevronDown className="w-3.5 h-3.5 text-blue-600 dark:text-blue-400" strokeWidth={1.75} />
                <span>
                  展开全部 {filteredRows.length} 行台账（当前展示前 {LARGE_TABLE_PAGE_SIZE} 行）
                </span>
              </>
            )}
          </button>
        </div>
      ) : null}

      {tbl.footnote ? (
        <p
          className={cn(
            'text-[11.5px] font-sans leading-relaxed rounded px-2.5 py-1.5',
            isAdvisoryFootnote
              ? 'bg-amber-50/70 border border-amber-200/80 text-amber-900 dark:bg-amber-950/30 dark:border-amber-800/60 dark:text-amber-200'
              : 'text-muted-foreground px-0 py-0',
          )}
        >
          {tbl.footnote}
        </p>
      ) : null}

      {tableSources.length > 0 ? (
        <div className="flex flex-wrap items-center gap-1.5 pt-0.5 font-sans">
          <span className="text-[10.5px] text-muted-foreground">数据来源</span>
          {tableSources.map((src, sIdx) => {
            const standardQuery = getStandardQueryFromSourceDoc(src.doc_name);
            return (
              <button
                key={`${src.doc_name}-${sIdx}`}
                type="button"
                onClick={() => {
                  if (standardQuery) {
                    onInspectStandard(standardQuery);
                  } else {
                    onOpenSourcePreview({
                      fileName: src.doc_name,
                      page: src.page,
                      tableIndex: src.table_index,
                      rowIndex: src.row_index,
                      quote: src.quote_snippet,
                      title: `表${tableNum} ${tbl.title}`,
                    });
                  }
                }}
                className="inline-flex items-center gap-1 rounded border border-border bg-card px-2 py-0.5 text-[10.5px] text-muted-foreground hover:border-blue-300 dark:hover:border-blue-700 hover:bg-blue-50/50 dark:hover:bg-blue-950/40 hover:text-blue-700 dark:hover:text-blue-300 transition-colors cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
              >
                {standardQuery ? (
                  <BookOpenCheck
                    className="w-3 h-3 text-blue-600 dark:text-blue-400 shrink-0"
                    strokeWidth={1.75}
                  />
                ) : (
                  <FileText
                    className="w-3 h-3 text-blue-600 dark:text-blue-400 shrink-0"
                    strokeWidth={1.75}
                  />
                )}
                <span className="truncate max-w-[180px]">
                  {cleanDisplayText(src.doc_name)}
                </span>
                {!standardQuery && src.page ? (
                  <span className="font-mono text-[10px] text-muted-foreground/80 tabular-nums">
                    P{src.page}
                  </span>
                ) : null}
              </button>
            );
          })}
        </div>
      ) : null}
    </section>
  );
}

export function Stage03Editorial({
  projectId,
  summary,
  reportView,
  activeSectionCode,
  paperFont,
  generationProgress,
  onSelectSection,
  onTogglePaperFont,
  onNavigateStage,
  onStartGeneration,
  onSectionMutated,
  onInspectStandard,
  onOpenSourcePreview,
  onEditorDirtyChange,
}: Stage03EditorialProps) {
  const [outlineOpen, setOutlineOpen] = React.useState(true);
  const [inspectorOpen, setInspectorOpen] = React.useState(true);
  const [outlineFilter, setOutlineFilter] = React.useState<OutlineFilter>('all');
  const [genMode, setGenMode] =
    React.useState<GenerateRequest['mode']>('stale_or_missing');
  const [startingGen, setStartingGen] = React.useState(false);

  // Manual editor state
  const [isEditing, setIsEditing] = React.useState(false);
  const [editText, setEditText] = React.useState('');
  const [editReviewer, setEditReviewer] = React.useState(
    summary.gate2.approved_by || summary.gate1.approved_by || '报告编制人',
  );
  const [editNote, setEditNote] = React.useState('');
  const [savingEdit, setSavingEdit] = React.useState(false);

  // AI rewrite + persistent track-changes diff state
  const [rewriteOpen, setRewriteOpen] = React.useState(false);
  const [rewriteInstruction, setRewriteInstruction] = React.useState('');
  const [rewriteUseLlm, setRewriteUseLlm] = React.useState(true);
  const [rewriting, setRewriting] = React.useState(false);
  const [showDiff, setShowDiff] = React.useState(true);
  const [decidingDiff, setDecidingDiff] = React.useState<'accept' | 'revert' | null>(null);

  // Right inspector provenance state
  const [expandedQuotes, setExpandedQuotes] = React.useState<Record<string, boolean>>({});
  const [factsOpen, setFactsOpen] = React.useState(false);
  const [evidenceOpen, setEvidenceOpen] = React.useState(false);
  const [evidenceLoading, setEvidenceLoading] = React.useState(false);
  const [sectionEvidence, setSectionEvidence] =
    React.useState<ProjectEvidenceDetailResponse | null>(null);
  const [flywheelRule, setFlywheelRule] = React.useState('');
  const [promotingFlywheel, setPromotingFlywheel] = React.useState(false);
  const [verdictFlash, setVerdictFlash] = React.useState(false);
  const verdictCardRef = React.useRef<HTMLElement | null>(null);
  const verdictFlashTimerRef = React.useRef<number | null>(null);

  const triggerVerdictCardHighlight = React.useCallback(() => {
    verdictCardRef.current?.scrollIntoView({ behavior: 'smooth', block: 'start' });
    setVerdictFlash(true);
    if (verdictFlashTimerRef.current !== null) {
      window.clearTimeout(verdictFlashTimerRef.current);
    }
    verdictFlashTimerRef.current = window.setTimeout(() => {
      setVerdictFlash(false);
      verdictFlashTimerRef.current = null;
    }, 1500);
  }, []);

  React.useEffect(() => {
    return () => {
      if (verdictFlashTimerRef.current !== null) {
        window.clearTimeout(verdictFlashTimerRef.current);
      }
    };
  }, []);

  const sections = reportView?.sections ?? [];
  const sec = React.useMemo(() => {
    if (sections.length === 0) return null;
    return sections.find((s) => s.section_code === activeSectionCode) ?? sections[0];
  }, [sections, activeSectionCode]);

  const secIndex = sec ? sections.findIndex((s) => s.section_code === sec.section_code) : -1;
  const prevSec = secIndex > 0 ? sections[secIndex - 1] : null;
  const nextSec = secIndex >= 0 && secIndex < sections.length - 1 ? sections[secIndex + 1] : null;

  // Reset per-section transient UI state when switching section
  React.useEffect(() => {
    setIsEditing(false);
    setEditText('');
    setEditNote('');
    setShowDiff(true);
    setFactsOpen(false);
    setEvidenceOpen(false);
    setSectionEvidence(null);
    setFlywheelRule('');
  }, [sec?.section_code]);

  // Report inline manual paragraph editor dirty state up to App.tsx
  const currentJoinedParagraphs = React.useMemo(
    () => (sec ? sec.paragraphs.join('\n\n') : ''),
    [sec],
  );
  const isEditorDirty = Boolean(
    isEditing && sec && editText.trim() !== currentJoinedParagraphs.trim(),
  );

  React.useEffect(() => {
    onEditorDirtyChange?.(isEditorDirty);
  }, [isEditorDirty, onEditorDirtyChange]);

  React.useEffect(() => {
    return () => {
      onEditorDirtyChange?.(false);
    };
  }, [onEditorDirtyChange]);

  const gatesUnlocked =
    summary.gate1.status === 'approved' && summary.gate2.status === 'approved';
  const nextBlockedStage = summary.gate1.status !== 'approved' ? '01' : '02';

  const filterCounts = React.useMemo(() => {
    let diff = 0;
    let stale = 0;
    let locked = 0;
    let alert = 0;
    for (const item of sections) {
      if (item.pending_diff) diff += 1;
      if (item.is_stale) stale += 1;
      if (item.human_locked) locked += 1;
      if (item.audit_violations.length > 0) alert += 1;
    }
    return { all: sections.length, diff, stale, locked, alert };
  }, [sections]);

  const filteredSections = React.useMemo(() => {
    return sections.filter((item) => {
      if (outlineFilter === 'diff') return Boolean(item.pending_diff);
      if (outlineFilter === 'stale') return item.is_stale;
      if (outlineFilter === 'locked') return item.human_locked;
      if (outlineFilter === 'alert') return item.audit_violations.length > 0;
      return true;
    });
  }, [sections, outlineFilter]);

  const activeDiff = sec?.pending_diff ?? null;

  const autoHealedNotes = React.useMemo(() => {
    const merged: string[] = [];
    for (const note of sec?.auto_healed_notes ?? []) {
      if (note && !merged.includes(note)) merged.push(note);
    }
    for (const note of sec?.pending_diff?.auto_healed_notes ?? []) {
      if (note && !merged.includes(note)) merged.push(note);
    }
    return merged;
  }, [sec]);

  const diffParagraphs = React.useMemo(() => {
    if (!sec || !activeDiff || !showDiff) return [];
    return buildDiffParagraphs(activeDiff.before_paragraphs, sec.paragraphs);
  }, [sec, activeDiff, showDiff]);

  const standardOrSourceBadges = React.useMemo(
    () => (sec ? sec.provenance_badges.filter((b) => b.basis_type === 'standard_or_source') : []),
    [sec],
  );
  const designAdviceBadges = React.useMemo(
    () => (sec ? sec.provenance_badges.filter((b) => b.basis_type === 'design_advice') : []),
    [sec],
  );

  const handleStartGenerateClick = async () => {
    if (startingGen || generationProgress?.is_running) return;
    setStartingGen(true);
    try {
      await onStartGeneration({
        mode: genMode,
        use_llm: genMode !== 'deterministic_only',
      });
    } finally {
      setStartingGen(false);
    }
  };

  const handleToggleEdit = () => {
    if (!sec) return;
    if (isEditing) {
      setIsEditing(false);
      return;
    }
    setEditText(sec.paragraphs.join('\n\n'));
    setIsEditing(true);
  };

  const handleSaveEdit = async () => {
    if (!sec || savingEdit) return;
    const paragraphs = editText
      .split(/\n{2,}/)
      .map((p) => p.trim())
      .filter(Boolean);
    if (paragraphs.length === 0) {
      toast.error('正文不能为空，请至少保留一段文字');
      return;
    }
    setSavingEdit(true);
    try {
      const updated = await api.updateSection(projectId, sec.section_code, {
        paragraphs,
        edited_by: editReviewer.trim() || '报告编制人',
        review_note: editNote.trim() || undefined,
      });
      await onSectionMutated(updated);
      setIsEditing(false);
      setEditText('');
      toast.success(`§ ${sec.section_code} 已保存并设为人工审定锁定`);
    } catch (err) {
      toast.error(err instanceof Error ? err.message : '保存失败');
    } finally {
      setSavingEdit(false);
    }
  };

  const handleExecuteRewrite = async () => {
    if (!sec || rewriting) return;
    const trimmed = rewriteInstruction.trim();
    if (!trimmed) {
      toast.error('请输入定向改写指令或选择快捷指令');
      return;
    }
    setRewriting(true);
    setRewriteOpen(false);
    try {
      const updated = await api.rewriteSection(projectId, sec.section_code, {
        instruction: trimmed,
        use_llm: rewriteUseLlm,
      });
      setShowDiff(true);
      await onSectionMutated(updated);
      toast.success(`§ ${sec.section_code} 定向改写完成，已持久化修订痕迹对比`);
    } catch (err) {
      toast.error(err instanceof Error ? err.message : 'AI 定向改写失败');
    } finally {
      setRewriting(false);
    }
  };

  const handleAcceptDiff = async () => {
    if (!sec || !activeDiff || decidingDiff) return;
    setDecidingDiff('accept');
    try {
      const updated = await api.decideSectionDiff(projectId, sec.section_code, {
        decision: 'accept',
        reviewer: editReviewer.trim() || '报告编制人',
      });
      await onSectionMutated(updated);
      toast.success(`已采纳 § ${sec.section_code} 改写版本`);
    } catch (err) {
      toast.error(err instanceof Error ? err.message : '采纳改写版本失败');
    } finally {
      setDecidingDiff(null);
    }
  };

  const handleRevertDiff = async () => {
    if (!sec || !activeDiff || decidingDiff) return;
    setDecidingDiff('revert');
    try {
      const reverted = await api.decideSectionDiff(projectId, sec.section_code, {
        decision: 'revert',
        reviewer: editReviewer.trim() || '报告编制人',
      });
      await onSectionMutated(reverted);
      toast.info(`§ ${sec.section_code} 已回退至改写前原稿`);
    } catch (err) {
      toast.error(err instanceof Error ? err.message : '回退原稿失败');
    } finally {
      setDecidingDiff(null);
    }
  };

  const handleScrollToTable = React.useCallback((tableId: string) => {
    const el = document.getElementById(`report-table-${tableId}`);
    if (el) {
      el.scrollIntoView({ behavior: 'smooth', block: 'start' });
    } else {
      toast.info(`未在本节找到 表${tableId}`);
    }
  }, []);

  const handleToggleSectionEvidence = async (nextOpen: boolean) => {
    setEvidenceOpen(nextOpen);
    if (!nextOpen || !sec || sectionEvidence) return;
    setEvidenceLoading(true);
    try {
      const res = await api.getProjectEvidence(projectId, sec.section_code);
      setSectionEvidence(res);
    } catch (err) {
      toast.error(err instanceof Error ? err.message : '加载底座原始凭证失败');
    } finally {
      setEvidenceLoading(false);
    }
  };

  const handlePromoteFlywheel = async () => {
    if (!sec || promotingFlywheel) return;
    setPromotingFlywheel(true);
    try {
      const res = await api.promoteToFlywheel(projectId, {
        section_code: sec.section_code,
        rule_summary: flywheelRule.trim() || undefined,
        approved_by: editReviewer.trim() || '技术负责人',
      });
      setFlywheelRule('');
      toast.success(res.message || `§ ${sec.section_code} 已脱敏沉淀至经验飞轮库`);
    } catch (err) {
      toast.error(err instanceof Error ? err.message : '经验飞轮沉淀失败');
    } finally {
      setPromotingFlywheel(false);
    }
  };

  const genPercent =
    generationProgress && generationProgress.total_target > 0
      ? Math.min(
          100,
          Math.round((generationProgress.completed_count / generationProgress.total_target) * 100),
        )
      : 0;

  return (
    <div className="h-[calc(100vh-48px)] flex flex-col overflow-hidden bg-background">
      <ResizablePanelGroup
        direction="horizontal"
        autoSaveId="ehs-stage03-panels"
        className="flex-1 min-h-0"
      >
        {/* Left Outline Panel */}
        {outlineOpen ? (
          <>
            <ResizablePanel
              id="stage03-outline"
              order={1}
              defaultSize={19}
              minSize={15}
              maxSize={28}
              className="bg-card border-r border-border flex flex-col min-w-0"
            >
              {/* Top Generation / Gate Banner */}
              <div className="p-3 border-b border-border space-y-2">
                {!gatesUnlocked ? (
                  <div className="rounded-md border border-amber-200 bg-amber-50/70 dark:border-amber-800/60 dark:bg-amber-950/35 p-2.5 space-y-2">
                    <div className="flex items-start gap-1.5 text-[11.5px] leading-snug text-amber-900 dark:text-amber-200">
                      <AlertTriangle
                        className="h-3.5 w-3.5 text-amber-600 dark:text-amber-400 mt-0.5 shrink-0"
                        strokeWidth={1.75}
                      />
                      <span>受控成文未解锁：请先完成前置闸口确认</span>
                    </div>
                    <Button
                      variant="outline"
                      size="xs"
                      className="w-full justify-between bg-card border-amber-300 text-amber-900 hover:bg-amber-50 dark:border-amber-700/70 dark:text-amber-200 dark:hover:bg-amber-950/60"
                      onClick={() => onNavigateStage(nextBlockedStage)}
                    >
                      <span>
                        前往 {nextBlockedStage === '01' ? '01 收资裁决' : '02 方案契约'}
                      </span>
                      <ArrowRight className="h-3 w-3" />
                    </Button>
                  </div>
                ) : (
                  <div className="space-y-2">
                    <Select
                      value={genMode}
                      onValueChange={(v) => setGenMode(v as GenerateRequest['mode'])}
                      disabled={Boolean(generationProgress?.is_running)}
                    >
                      <SelectTrigger className="h-7 text-xs bg-card">
                        <SelectValue placeholder="选择受控成文范围" />
                      </SelectTrigger>
                      <SelectContent>
                        <SelectItem value="stale_or_missing" className="text-xs">
                          仅补齐待更新章节
                        </SelectItem>
                        <SelectItem value="all" className="text-xs">
                          全书重生成
                        </SelectItem>
                        <SelectItem value="deterministic_only" className="text-xs">
                          仅刷新确定性图表
                        </SelectItem>
                      </SelectContent>
                    </Select>

                    <Button
                      size="xs"
                      className="w-full"
                      disabled={startingGen || Boolean(generationProgress?.is_running)}
                      onClick={() => void handleStartGenerateClick()}
                    >
                      {startingGen || generationProgress?.is_running ? (
                        <Loader2 className="h-3.5 w-3.5 animate-spin" />
                      ) : (
                        <Sparkles className="h-3.5 w-3.5" strokeWidth={1.75} />
                      )}
                      {generationProgress?.is_running ? '受控成文中...' : '受控成文'}
                    </Button>

                    {generationProgress?.is_running ? (
                      <div className="space-y-1 pt-0.5">
                        <Progress value={genPercent} className="h-1.5" />
                        <div className="flex items-center justify-between text-[11px] text-muted-foreground tabular-nums">
                          <span className="truncate">
                            {generationProgress.current_section
                              ? `正在生成 §${generationProgress.current_section}`
                              : '调度中...'}
                          </span>
                          <span className="shrink-0 ml-1">
                            {generationProgress.completed_count}/{generationProgress.total_target}
                          </span>
                        </div>
                      </div>
                    ) : null}
                  </div>
                )}
              </div>

              {/* Filter Tabs */}
              <div className="px-2.5 py-2 border-b border-border/60 space-y-1.5">
                <Tabs
                  value={outlineFilter === 'diff' ? '' : outlineFilter}
                  onValueChange={(v) => setOutlineFilter(v as OutlineFilter)}
                >
                  <TabsList className="w-full grid grid-cols-4 h-7 p-0.5 bg-muted">
                    <TabsTrigger value="all" className="h-6 px-1 text-[11px]">
                      全部
                    </TabsTrigger>
                    <TabsTrigger value="stale" className="h-6 px-1 text-[11px]">
                      待重刷
                      {filterCounts.stale > 0 ? (
                        <span className="ml-0.5 tabular-nums text-[10px] text-amber-600 dark:text-amber-400">
                          {filterCounts.stale}
                        </span>
                      ) : null}
                    </TabsTrigger>
                    <TabsTrigger value="locked" className="h-6 px-1 text-[11px]">
                      已锁定
                    </TabsTrigger>
                    <TabsTrigger value="alert" className="h-6 px-1 text-[11px]">
                      告警
                      {filterCounts.alert > 0 ? (
                        <span className="ml-0.5 tabular-nums text-[10px] text-rose-600 dark:text-rose-400">
                          {filterCounts.alert}
                        </span>
                      ) : null}
                    </TabsTrigger>
                  </TabsList>
                </Tabs>
                {filterCounts.diff > 0 ? (
                  <button
                    type="button"
                    onClick={() =>
                      setOutlineFilter((prev) => (prev === 'diff' ? 'all' : 'diff'))
                    }
                    className={cn(
                      'w-full h-6 px-2 rounded border text-[11px] font-medium flex items-center justify-between transition-colors cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring',
                      outlineFilter === 'diff'
                        ? 'border-violet-400 bg-violet-100/90 text-violet-900 dark:border-violet-500/70 dark:bg-violet-950/70 dark:text-violet-200'
                        : 'border-violet-200 bg-violet-50/70 text-violet-800 hover:bg-violet-100/70 dark:border-violet-800/60 dark:bg-violet-950/35 dark:text-violet-300 dark:hover:bg-violet-950/60',
                    )}
                  >
                    <span className="inline-flex items-center gap-1.5">
                      <span className="w-1.5 h-1.5 rounded-full bg-violet-600 dark:bg-violet-400 shrink-0" />
                      待审修订
                    </span>
                    <span className="font-mono text-[10.5px] tabular-nums">
                      {filterCounts.diff} 节{outlineFilter === 'diff' ? ' · 已筛选' : ''}
                    </span>
                  </button>
                ) : null}
              </div>

              {/* Outline Tree */}
              <ScrollArea className="flex-1">
                <nav aria-label="报告章节目录" className="p-1.5 space-y-0.5">
                  {filteredSections.length === 0 ? (
                    <div className="py-8 px-3 text-center text-xs text-muted-foreground">
                      当前筛选条件下无章节
                    </div>
                  ) : (
                    filteredSections.map((item) => {
                      const isActive = sec?.section_code === item.section_code;
                      const indentClass =
                        item.level <= 1 ? 'pl-2' : item.level === 2 ? 'pl-4' : 'pl-6';
                      return (
                        <button
                          key={item.section_code}
                          type="button"
                          onClick={() => onSelectSection(item.section_code)}
                          className={cn(
                            'w-full flex items-center gap-1.5 pr-2 py-1.5 rounded-md text-left transition-colors cursor-pointer',
                            'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-1',
                            indentClass,
                            isActive
                              ? 'bg-accent font-medium text-foreground'
                              : 'text-muted-foreground hover:bg-muted/70 hover:text-foreground',
                          )}
                        >
                          <span
                            className={cn(
                              'w-1.5 h-1.5 rounded-full shrink-0',
                              getSectionDotClass(item),
                            )}
                          />
                          <span className="font-mono text-[11px] text-muted-foreground/80 shrink-0 tabular-nums">
                            {item.section_code}
                          </span>
                          <span className="text-xs truncate flex-1">{item.title}</span>
                          {item.pending_diff ? (
                            <span className="inline-flex items-center rounded border border-violet-200 bg-violet-50 dark:border-violet-800/70 dark:bg-violet-950/60 px-1 py-0 text-[9.5px] font-medium text-violet-700 dark:text-violet-300 shrink-0">
                              待审修订
                            </span>
                          ) : null}
                          {item.human_locked ? (
                            <Lock
                              className="h-3 w-3 text-blue-600 dark:text-blue-400 shrink-0"
                              strokeWidth={1.75}
                            />
                          ) : null}
                          <span className="text-[10.5px] font-mono text-muted-foreground/80 tabular-nums shrink-0">
                            {item.char_count}
                          </span>
                        </button>
                      );
                    })
                  )}
                </nav>
              </ScrollArea>
            </ResizablePanel>
            <ResizableHandle withHandle />
          </>
        ) : null}

        {/* Center Editorial A4 Canvas */}
        <ResizablePanel
          id="stage03-canvas"
          order={2}
          defaultSize={58}
          minSize={40}
          className="flex flex-col min-w-0 bg-background"
        >
          {/* Crisp h-10 Top Contextual Bar */}
          <div className="h-10 bg-card border-b border-border px-3 flex items-center justify-between gap-2 shrink-0 overflow-x-auto no-scrollbar">
            {/* Left controls */}
            <div className="flex items-center gap-1.5 min-w-0 shrink-0 whitespace-nowrap">
              <Tooltip>
                <TooltipTrigger asChild>
                  <Button
                    variant="ghost"
                    size="icon-sm"
                    onClick={() => setOutlineOpen((o) => !o)}
                    aria-label={outlineOpen ? '收起章节目录' : '展开章节目录'}
                  >
                    <PanelLeft className="h-4 w-4 text-muted-foreground" strokeWidth={1.75} />
                  </Button>
                </TooltipTrigger>
                <TooltipContent side="bottom">
                  {outlineOpen ? '收起章节目录' : '展开章节目录'}
                </TooltipContent>
              </Tooltip>

              {sec ? (
                <>
                  <span className="font-mono text-xs font-semibold text-foreground shrink-0">
                    § {sec.section_code}
                  </span>
                  <Badge variant="muted" className="font-mono text-[10.5px] hidden sm:inline-flex shrink-0">
                    {sec.model_used === 'glm-5.4' ? 'glm-5.4' : sec.model_used || 'deterministic'}
                  </Badge>
                  <span className="tabular-nums text-xs text-muted-foreground hidden xl:inline shrink-0">
                    {sec.char_count.toLocaleString()} 字 · {sec.mounted_tables.length} 表
                  </span>
                  {sec.render_flowchart?.trim() ? (
                    <Badge variant="ink" className="gap-1 hidden xl:inline-flex shrink-0 text-[10.5px]">
                      <ImageIcon className="h-3 w-3" strokeWidth={1.75} />
                      含附图
                    </Badge>
                  ) : null}
                  {sec.human_locked ? (
                    <Badge variant="ink" className="gap-1 hidden xl:inline-flex shrink-0">
                      <Lock className="h-2.5 w-2.5" strokeWidth={2} />
                      人工锁定
                    </Badge>
                  ) : null}
                  {sec.pending_diff ? (
                    <span className="inline-flex items-center gap-1 rounded border border-violet-200 bg-violet-50 dark:border-violet-800/70 dark:bg-violet-950/60 px-1.5 py-0.5 text-[10.5px] font-medium leading-none text-violet-700 dark:text-violet-300 shrink-0">
                      <span className="w-1.5 h-1.5 rounded-full bg-violet-600 dark:bg-violet-400" />
                      待审修订
                    </span>
                  ) : null}
                  {sec.is_stale ? (
                    <Badge variant="amber" className="hidden xl:inline-flex shrink-0">
                      待重刷
                    </Badge>
                  ) : null}
                  {autoHealedNotes.length > 0 ? (
                    <Popover>
                      <PopoverTrigger asChild>
                        <button
                          type="button"
                          className="hidden 2xl:inline-flex items-center gap-1 rounded border border-emerald-200 bg-emerald-50 dark:border-emerald-800/70 dark:bg-emerald-950/50 px-1.5 py-0.5 text-[10.5px] font-medium leading-none text-emerald-700 dark:text-emerald-300 hover:bg-emerald-100/80 dark:hover:bg-emerald-950/80 transition-colors cursor-pointer shrink-0 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
                        >
                          <ShieldCheck className="h-3 w-3 shrink-0" strokeWidth={1.75} />
                          AuditGate 已自愈修正 {autoHealedNotes.length} 项
                        </button>
                      </PopoverTrigger>
                      <PopoverContent
                        align="start"
                        className="w-[340px] p-3 space-y-2 bg-popover text-popover-foreground border-border shadow-lg"
                      >
                        <div className="flex items-center justify-between gap-2">
                          <span className="text-xs font-semibold text-foreground">
                            AuditGate 自愈修正记录
                          </span>
                          <Badge variant="emerald" className="text-[10px]">
                            共 {autoHealedNotes.length} 项
                          </Badge>
                        </div>
                        <ul className="space-y-1.5 max-h-56 overflow-y-auto">
                          {autoHealedNotes.map((note, idx) => (
                            <li
                              key={idx}
                              className="flex items-start gap-1.5 rounded border border-emerald-200/80 bg-emerald-50/50 dark:border-emerald-800/60 dark:bg-emerald-950/40 px-2 py-1.5 text-[11px] text-emerald-900 dark:text-emerald-200 leading-snug"
                            >
                              <CheckCircle2
                                className="h-3.5 w-3.5 text-emerald-600 dark:text-emerald-400 mt-0.5 shrink-0"
                                strokeWidth={1.75}
                              />
                              <span>{note}</span>
                            </li>
                          ))}
                        </ul>
                      </PopoverContent>
                    </Popover>
                  ) : null}

                  <div className="flex items-center ml-1 border-l border-border pl-1.5">
                    <Tooltip>
                      <TooltipTrigger asChild>
                        <Button
                          variant="ghost"
                          size="icon-sm"
                          disabled={!prevSec}
                          onClick={() => prevSec && onSelectSection(prevSec.section_code)}
                          aria-label="上一节"
                        >
                          <ChevronLeft className="h-3.5 w-3.5" strokeWidth={1.75} />
                        </Button>
                      </TooltipTrigger>
                      <TooltipContent side="bottom">
                        上一节 <kbd className="ml-1 font-mono text-[10px]">[</kbd>
                      </TooltipContent>
                    </Tooltip>
                    <Tooltip>
                      <TooltipTrigger asChild>
                        <Button
                          variant="ghost"
                          size="icon-sm"
                          disabled={!nextSec}
                          onClick={() => nextSec && onSelectSection(nextSec.section_code)}
                          aria-label="下一节"
                        >
                          <ChevronRight className="h-3.5 w-3.5" strokeWidth={1.75} />
                        </Button>
                      </TooltipTrigger>
                      <TooltipContent side="bottom">
                        下一节 <kbd className="ml-1 font-mono text-[10px]">]</kbd>
                      </TooltipContent>
                    </Tooltip>
                  </div>
                </>
              ) : (
                <span className="text-xs text-muted-foreground">未选择章节</span>
              )}
            </div>

            {/* Right controls */}
            <div className="flex items-center gap-1.5 shrink-0">
              <Tabs
                value={paperFont}
                onValueChange={(v) => onTogglePaperFont(v as 'serif' | 'sans')}
              >
                <TabsList className="h-7 p-0.5 bg-muted">
                  <TabsTrigger value="serif" className="h-6 px-2 text-[11px]">
                    公文衬线
                  </TabsTrigger>
                  <TabsTrigger value="sans" className="h-6 px-2 text-[11px]">
                    无衬线
                  </TabsTrigger>
                </TabsList>
              </Tabs>

              <Button
                variant={isEditing ? 'secondary' : 'outline'}
                size="xs"
                disabled={!sec || rewriting}
                onClick={handleToggleEdit}
              >
                <Edit3 className="h-3.5 w-3.5" strokeWidth={1.75} />
                {isEditing ? '退出编辑' : '编辑'}
              </Button>

              <Popover open={rewriteOpen} onOpenChange={setRewriteOpen}>
                <PopoverTrigger asChild>
                  <Button
                    variant="outline"
                    size="xs"
                    disabled={!sec || rewriting}
                  >
                    {rewriting ? (
                      <Loader2 className="h-3.5 w-3.5 animate-spin" />
                    ) : (
                      <Sparkles className="h-3.5 w-3.5 text-blue-600 dark:text-blue-400" strokeWidth={1.75} />
                    )}
                    AI 改写
                  </Button>
                </PopoverTrigger>
                <PopoverContent
                  align="end"
                  className="w-[380px] p-3.5 space-y-3 bg-popover text-popover-foreground border-border shadow-lg"
                >
                  <div className="space-y-0.5">
                    <div className="flex items-center justify-between">
                      <h4 className="text-xs font-semibold text-foreground">
                        AI 定向改写 · § {sec?.section_code}
                      </h4>
                      <Badge variant="ink" className="text-[10px]">
                        自动修订对比
                      </Badge>
                    </div>
                    <p className="text-[11px] text-muted-foreground">
                      保持锁闭数值不变，改写后自动展示行内 Diff 支持一键采纳或回退。
                    </p>
                  </div>

                  <div className="flex flex-wrap gap-1.5">
                    {PRESET_REWRITE_INSTRUCTIONS.map((preset) => (
                      <button
                        key={preset}
                        type="button"
                        onClick={() => setRewriteInstruction(preset)}
                        className={cn(
                          'text-[11px] px-2 py-1 rounded border text-left transition-colors cursor-pointer',
                          'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring',
                          rewriteInstruction === preset
                            ? 'border-blue-300 bg-blue-50 text-blue-800 dark:border-blue-700 dark:bg-blue-950/60 dark:text-blue-200'
                            : 'border-border bg-muted/60 text-foreground/85 hover:bg-muted',
                        )}
                      >
                        {preset}
                      </button>
                    ))}
                  </div>

                  <Textarea
                    rows={3}
                    value={rewriteInstruction}
                    onChange={(e) => setRewriteInstruction(e.target.value)}
                    placeholder="输入针对本节的精修要求，如：补充局部排风罩控制风速要求并强化防护衔接..."
                    className="text-xs resize-none"
                  />

                  <div className="flex items-center justify-between pt-1">
                    <label
                      htmlFor="rewrite-llm-switch"
                      className="flex items-center gap-2 text-xs text-muted-foreground cursor-pointer select-none"
                    >
                      <Switch
                        id="rewrite-llm-switch"
                        checked={rewriteUseLlm}
                        onCheckedChange={setRewriteUseLlm}
                      />
                      <span>启用 GLM-5.4 精修</span>
                    </label>
                    <Button
                      size="xs"
                      disabled={rewriting || !rewriteInstruction.trim()}
                      onClick={() => void handleExecuteRewrite()}
                    >
                      {rewriting ? (
                        <Loader2 className="h-3.5 w-3.5 animate-spin" />
                      ) : (
                        <Sparkles className="h-3.5 w-3.5" strokeWidth={1.75} />
                      )}
                      执行定向改写
                    </Button>
                  </div>
                </PopoverContent>
              </Popover>

              <Tooltip>
                <TooltipTrigger asChild>
                  <Button
                    variant="ghost"
                    size="icon-sm"
                    onClick={() => setInspectorOpen((o) => !o)}
                    aria-label={inspectorOpen ? '收起溯源栏' : '展开溯源栏'}
                  >
                    <PanelRight className="h-4 w-4 text-muted-foreground" strokeWidth={1.75} />
                  </Button>
                </TooltipTrigger>
                <TooltipContent side="bottom">
                  {inspectorOpen ? '收起溯源与合规栏' : '展开溯源与合规栏'}
                </TooltipContent>
              </Tooltip>
            </div>
          </div>

          {/* A4 Paper Viewport */}
          <ScrollArea className="flex-1">
            {!sec ? (
              <div className="max-w-[800px] mx-auto my-12 px-8 py-14 editorial-paper rounded-sm text-center space-y-3">
                <p className="text-sm font-medium text-foreground">尚未加载报告章节</p>
                <p className="text-xs text-muted-foreground">
                  {gatesUnlocked
                    ? '请在左侧点击「受控成文」生成章节内容。'
                    : '请先完成 01 收资裁决与 02 方案契约闸口签批。'}
                </p>
              </div>
            ) : (
              <article className="max-w-[800px] mx-auto my-6 px-10 sm:px-12 py-10 editorial-paper rounded-sm">
                {/* Chapter Heading */}
                <header className="pb-3 mb-5 border-b border-border">
                  <div className="flex items-center justify-between gap-2 text-[11px] font-mono text-muted-foreground mb-1">
                    <span>
                      {reportView?.guide_standard || 'GBZ/T 196—2007'} · § {sec.section_code}
                    </span>
                    {sec.last_edited_by ? (
                      <span className="font-sans text-muted-foreground">
                        最近审校：{sec.last_edited_by}
                      </span>
                    ) : null}
                  </div>
                  <h1 className="text-[19px] font-semibold text-foreground tracking-tight leading-snug">
                    {sec.section_code} {sec.title}
                  </h1>
                </header>

                {/* Persistent Inline Track-Changes Diff Review Banner */}
                {activeDiff && !isEditing ? (
                  <div className="mb-5 rounded-md border border-violet-200 bg-violet-50/50 dark:border-violet-800/60 dark:bg-violet-950/35 px-3.5 py-2.5 flex flex-wrap items-center justify-between gap-2">
                    <div className="flex items-center gap-2 min-w-0">
                      <GitCompareArrows
                        className="h-4 w-4 text-violet-600 dark:text-violet-400 shrink-0"
                        strokeWidth={1.75}
                      />
                      <div className="min-w-0">
                        <div className="flex items-center gap-1.5 flex-wrap">
                          <p className="text-xs font-semibold text-foreground">
                            AI 定向改写修订对比（已持久化保存）
                          </p>
                          {activeDiff.model_used ? (
                            <Badge variant="muted" className="font-mono text-[10px]">
                              {activeDiff.model_used}
                            </Badge>
                          ) : null}
                        </div>
                        <p className="text-[11px] text-muted-foreground truncate max-w-[360px]">
                          指令：{activeDiff.instruction}
                        </p>
                      </div>
                    </div>
                    <div className="flex items-center gap-1.5 flex-wrap">
                      <div className="inline-flex rounded-md border border-border bg-card p-0.5">
                        <button
                          type="button"
                          onClick={() => setShowDiff(true)}
                          className={cn(
                            'px-2 py-0.5 text-[11px] rounded transition-colors cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring',
                            showDiff
                              ? 'bg-foreground text-background font-medium'
                              : 'text-muted-foreground hover:text-foreground',
                          )}
                        >
                          修订痕迹 (Diff)
                        </button>
                        <button
                          type="button"
                          onClick={() => setShowDiff(false)}
                          className={cn(
                            'px-2 py-0.5 text-[11px] rounded transition-colors cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring',
                            !showDiff
                              ? 'bg-foreground text-background font-medium'
                              : 'text-muted-foreground hover:text-foreground',
                          )}
                        >
                          清样预览
                        </button>
                      </div>
                      <Button
                        size="xs"
                        disabled={decidingDiff !== null}
                        onClick={() => void handleAcceptDiff()}
                      >
                        {decidingDiff === 'accept' ? (
                          <Loader2 className="h-3.5 w-3.5 animate-spin" />
                        ) : (
                          <Check className="h-3.5 w-3.5" strokeWidth={2} />
                        )}
                        采纳本版
                      </Button>
                      <Button
                        variant="outline"
                        size="xs"
                        disabled={decidingDiff !== null}
                        onClick={() => void handleRevertDiff()}
                      >
                        {decidingDiff === 'revert' ? (
                          <Loader2 className="h-3.5 w-3.5 animate-spin" />
                        ) : (
                          <RotateCcw className="h-3.5 w-3.5" strokeWidth={1.75} />
                        )}
                        回退原稿
                      </Button>
                    </div>
                  </div>
                ) : null}

                {/* Body Content */}
                {rewriting ? (
                  <div className="space-y-3 py-4">
                    <div className="flex items-center gap-2 text-xs text-blue-700 dark:text-blue-400 mb-2">
                      <Loader2 className="h-3.5 w-3.5 animate-spin" />
                      <span>正在依据定额与指令定向改写本节内容...</span>
                    </div>
                    <Skeleton className="h-4 w-full" />
                    <Skeleton className="h-4 w-11/12" />
                    <Skeleton className="h-4 w-4/5" />
                    <Skeleton className="h-4 w-full mt-4" />
                    <Skeleton className="h-4 w-5/6" />
                  </div>
                ) : isEditing ? (
                  <div className="space-y-3">
                    <div className="text-xs text-muted-foreground">
                      使用空行分隔自然段；保存后本节将自动标记为「人工审定锁定」，后续批量成文不会覆盖。
                    </div>
                    <Textarea
                      value={editText}
                      onChange={(e) => setEditText(e.target.value)}
                      rows={15}
                      className="min-h-[340px] font-sans text-[14px] leading-relaxed bg-card text-foreground"
                    />
                    <div className="flex flex-wrap items-center gap-2 pt-1">
                      <Input
                        value={editReviewer}
                        onChange={(e) => setEditReviewer(e.target.value)}
                        placeholder="审校人姓名"
                        className="h-8 w-36 text-xs"
                        aria-label="审校人姓名"
                      />
                      <Input
                        value={editNote}
                        onChange={(e) => setEditNote(e.target.value)}
                        placeholder="修订说明（可选，记入三级审签留痕）"
                        className="h-8 flex-1 min-w-[180px] text-xs"
                        aria-label="修订说明"
                      />
                      <Button
                        variant="outline"
                        size="sm"
                        disabled={savingEdit}
                        onClick={() => setIsEditing(false)}
                      >
                        取消
                      </Button>
                      <Button
                        size="sm"
                        disabled={savingEdit}
                        onClick={() => void handleSaveEdit()}
                      >
                        {savingEdit ? (
                          <Loader2 className="h-3.5 w-3.5 animate-spin" />
                        ) : (
                          <Save className="h-3.5 w-3.5" strokeWidth={1.75} />
                        )}
                        保存并人工锁定
                      </Button>
                    </div>
                  </div>
                ) : activeDiff && showDiff ? (
                  <div
                    className={
                      paperFont === 'serif' ? 'editorial-prose-serif' : 'editorial-prose-sans'
                    }
                  >
                    {diffParagraphs.map((segs, pIdx) => (
                      <p key={pIdx} className="editorial-paragraph">
                        {segs.map((seg, sIdx) => {
                          if (seg.removed) {
                            return (
                              <del
                                key={sIdx}
                                className="bg-rose-50 text-rose-700 line-through decoration-rose-400 dark:bg-rose-950/60 dark:text-rose-300 dark:decoration-rose-500/80 px-0.5 rounded-sm"
                              >
                                {seg.value}
                              </del>
                            );
                          }
                          if (seg.added) {
                            return (
                              <ins
                                key={sIdx}
                                className="bg-emerald-50 text-emerald-800 no-underline border-b border-emerald-500 dark:bg-emerald-950/60 dark:text-emerald-300 dark:border-emerald-400 px-0.5 rounded-sm"
                              >
                                {seg.value}
                              </ins>
                            );
                          }
                          return <React.Fragment key={sIdx}>{seg.value}</React.Fragment>;
                        })}
                      </p>
                    ))}
                  </div>
                ) : (
                  <div
                    className={
                      paperFont === 'serif' ? 'editorial-prose-serif' : 'editorial-prose-sans'
                    }
                  >
                    {sec.paragraphs.length > 0 ? (
                      sec.paragraphs.map((para, idx) => (
                        <p key={idx} className="editorial-paragraph">
                          {renderInteractiveParagraph(
                            para,
                            onInspectStandard,
                            handleScrollToTable,
                          )}
                        </p>
                      ))
                    ) : sec.mounted_tables.length === 0 ? (
                      <div className="py-10 text-center font-sans text-xs text-muted-foreground">
                        本节尚未生成正文内容，请在左侧执行「受控成文」或点击上方「编辑」手动撰写。
                      </div>
                    ) : null}
                  </div>
                )}

                {/* Embedded 300-DPI Engineering Flowchart / Diagram Readiness Card */}
                {sec.render_flowchart?.trim() ? (() => {
                  const fc = describeRenderFlowchart(sec.render_flowchart, sec.title);
                  return (
                    <div className="mt-5 font-sans">
                      <CalloutBanner
                        tone="info"
                        icon={<ImageIcon className="h-4 w-4" strokeWidth={1.75} />}
                        title="已挂载 300-DPI 公文矢量工程框图 / 工艺产害图（导出 Word 自动内嵌高清图件）"
                        actions={
                          <div className="flex flex-wrap items-center gap-1.5">
                            <Badge variant="ink" className="text-[10px]">
                              {fc.specBadge}
                            </Badge>
                            <Badge variant="outline" className="font-mono text-[10px]">
                              300 DPI
                            </Badge>
                          </div>
                        }
                      >
                        <div className="flex flex-wrap items-center gap-x-2 gap-y-1 pt-0.5">
                          <span className="font-medium text-foreground">{fc.diagramTitle}</span>
                          <span className="font-mono text-[10.5px] text-muted-foreground">
                            [{sec.render_flowchart.trim()}]
                          </span>
                        </div>
                      </CalloutBanner>
                    </div>
                  );
                })() : null}

                {/* Mounted Regulatory Three-Line Tables */}
                {sec.mounted_tables.length > 0 ? (
                  <div className="mt-6 space-y-6">
                    {sec.mounted_tables.map((tbl) => (
                      <MountedReportTable
                        key={`${sec.section_code}-${tbl.table_id}-${tbl.table_number || tbl.table_id}`}
                        tbl={tbl}
                        onInspectStandard={onInspectStandard}
                        onOpenSourcePreview={onOpenSourcePreview}
                      />
                    ))}
                  </div>
                ) : null}
              </article>
            )}
          </ScrollArea>
        </ResizablePanel>

        {/* Right Provenance & Compliance Inspector */}
        {inspectorOpen ? (
          <>
            <ResizableHandle withHandle />
            <ResizablePanel
              id="stage03-inspector"
              order={3}
              defaultSize={23}
              minSize={18}
              maxSize={34}
              className="bg-card border-l border-border flex flex-col min-w-0"
            >
              <div className="h-10 px-3.5 border-b border-border flex items-center justify-between shrink-0">
                <span className="text-xs font-semibold text-foreground">溯源与合规核查</span>
                {sec ? (
                  <span className="font-mono text-[11px] text-muted-foreground tabular-nums">
                    {sec.provenance_badges.length} 条依据
                  </span>
                ) : null}
              </div>

              <ScrollArea className="flex-1">
                {!sec ? (
                  <div className="p-6 text-center text-xs text-muted-foreground">
                    选择章节后展示合规门禁与原件溯源
                  </div>
                ) : (
                  <div className="divide-y divide-border">
                    {/* 0. 本章确定性工程判定卡 (VerdictCard) */}
                    {(() => {
                      const modeMeta = getAuthoringModeMeta(sec.authoring_mode);
                      const vc = sec.verdict_card;
                      const lockedEntries = vc?.locked_numbers
                        ? Object.entries(vc.locked_numbers)
                        : [];
                      const bodyJoined = sec.paragraphs.join('\n');
                      const isUnauthored = !sec.is_generated && sec.paragraphs.length === 0;

                      return (
                        <section
                          ref={verdictCardRef}
                          className={cn(
                            'p-3.5 space-y-2.5 bg-muted/35 transition-all duration-300',
                            verdictFlash &&
                              'ring-2 ring-inset ring-blue-500/70 bg-blue-50/60 dark:bg-blue-950/40',
                          )}
                        >
                          <div className="flex items-center justify-between gap-2">
                            <div className="flex items-center gap-1.5 min-w-0">
                              <ClipboardCheck
                                className="h-3.5 w-3.5 text-blue-600 dark:text-blue-400 shrink-0"
                                strokeWidth={1.75}
                              />
                              <h3 className="text-[11px] font-semibold uppercase tracking-wider text-muted-foreground truncate">
                                本章确定性工程判定卡
                              </h3>
                            </div>
                            <Badge variant={modeMeta.variant} className="text-[10px] shrink-0">
                              {modeMeta.label}
                            </Badge>
                          </div>

                          {vc ? (
                            <div className="space-y-2.5">
                              {vc.conclusion ? (
                                <div className="rounded-md border border-border bg-card px-2.5 py-2 space-y-1">
                                  <div className="flex items-center justify-between gap-1.5">
                                    <span className="text-[10.5px] text-muted-foreground">
                                      工程判定结论
                                    </span>
                                    <Badge
                                      variant={
                                        /不符合|超标|高风险|禁止/.test(vc.conclusion)
                                          ? 'rose'
                                          : /基本符合|建议|关注/.test(vc.conclusion)
                                            ? 'amber'
                                            : 'emerald'
                                      }
                                      className="text-[10px]"
                                    >
                                      {vc.topic || `§${vc.section_code}`}
                                    </Badge>
                                  </div>
                                  <p className="text-[11.5px] font-medium text-foreground leading-snug">
                                    {vc.conclusion}
                                  </p>
                                </div>
                              ) : null}

                              {vc.engineering_facts.length > 0 ? (
                                <Collapsible open={factsOpen} onOpenChange={setFactsOpen}>
                                  <CollapsibleTrigger asChild>
                                    <button
                                      type="button"
                                      className="w-full flex items-center justify-between rounded border border-border bg-card px-2.5 py-1.5 text-[11px] font-medium text-foreground/90 hover:bg-muted/70 transition-colors cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
                                    >
                                      <span>
                                        工程事实约束（{vc.engineering_facts.length} 条）
                                      </span>
                                      {factsOpen ? (
                                        <ChevronUp className="h-3.5 w-3.5 text-muted-foreground" />
                                      ) : (
                                        <ChevronDown className="h-3.5 w-3.5 text-muted-foreground" />
                                      )}
                                    </button>
                                  </CollapsibleTrigger>
                                  <CollapsibleContent className="mt-1.5 space-y-1">
                                    <ul className="rounded border border-border bg-card divide-y divide-border/60">
                                      {vc.engineering_facts.map((fact, fIdx) => (
                                        <li
                                          key={fIdx}
                                          className="px-2.5 py-1.5 text-[11px] text-foreground/85 leading-snug"
                                        >
                                          {fact}
                                        </li>
                                      ))}
                                    </ul>
                                  </CollapsibleContent>
                                </Collapsible>
                              ) : null}

                              {lockedEntries.length > 0 ? (
                                <div className="space-y-1.5">
                                  <div className="flex items-center justify-between">
                                    <span className="text-[10.5px] font-medium text-muted-foreground">
                                      受控锁定数值核对表
                                    </span>
                                    <span className="font-mono text-[10px] text-muted-foreground tabular-nums">
                                      {lockedEntries.length} 项
                                    </span>
                                  </div>
                                  <div className="rounded-md border border-border bg-card divide-y divide-border/60 overflow-hidden">
                                    {lockedEntries.map(([k, v]) => {
                                      const displayVal = formatLockedValue(v);
                                      const matched =
                                        !isUnauthored &&
                                        isLockedValuePresentInText(v, bodyJoined);
                                      return (
                                        <div
                                          key={k}
                                          className="px-2.5 py-1.5 flex items-center justify-between gap-2 text-[11px]"
                                        >
                                          <div className="min-w-0">
                                            <div className="text-muted-foreground truncate">{k}</div>
                                            <div className="font-mono font-medium text-foreground tabular-nums break-all">
                                              {displayVal}
                                            </div>
                                          </div>
                                          {isUnauthored ? (
                                            <Badge variant="muted" className="text-[10px] shrink-0">
                                              待成文
                                            </Badge>
                                          ) : matched ? (
                                            <Badge
                                              variant="emerald"
                                              className="text-[10px] shrink-0"
                                            >
                                              ✓ 正文一致
                                            </Badge>
                                          ) : (
                                            <Badge
                                              variant="amber"
                                              className="text-[10px] shrink-0"
                                            >
                                              待核对
                                            </Badge>
                                          )}
                                        </div>
                                      );
                                    })}
                                  </div>
                                </div>
                              ) : null}
                            </div>
                          ) : (
                            <p className="text-[11px] text-muted-foreground leading-relaxed">
                              本节由确定性工程台账与规范模板直接拼装，关键参数受底座单源约束。
                            </p>
                          )}
                        </section>
                      );
                    })()}

                    {/* 1. 合规门禁 */}
                    <section className="p-3.5 space-y-2">
                      <div className="flex items-center justify-between">
                        <h3 className="text-[11px] font-semibold uppercase tracking-wider text-muted-foreground">
                          合规门禁
                        </h3>
                        {!sec.is_generated && sec.paragraphs.length === 0 ? (
                          <span className="inline-flex items-center gap-1.5 text-xs font-medium text-muted-foreground">
                            <span className="w-1.5 h-1.5 rounded-full bg-zinc-300 dark:bg-zinc-600" />
                            待成文后核查
                          </span>
                        ) : sec.audit_violations.length === 0 ? (
                          <span className="inline-flex items-center gap-1.5 text-xs font-medium text-emerald-700 dark:text-emerald-400">
                            <span className="w-1.5 h-1.5 rounded-full bg-emerald-600 dark:bg-emerald-500" />
                            8道检查通过
                          </span>
                        ) : (
                          <span className="inline-flex items-center gap-1.5 text-xs font-medium text-rose-700 dark:text-rose-400 tabular-nums">
                            <span className="w-1.5 h-1.5 rounded-full bg-rose-600 dark:bg-rose-500" />
                            {sec.audit_violations.length} 项违规
                          </span>
                        )}
                      </div>
                      {!sec.is_generated && sec.paragraphs.length === 0 ? (
                        <p className="text-[11.5px] text-muted-foreground leading-relaxed">
                          本节尚未生成正文，执行受控成文后将自动触发 8 道合规门禁核查。
                        </p>
                      ) : sec.audit_violations.length === 0 ? (
                        <p className="text-[11.5px] text-muted-foreground leading-relaxed">
                          现行标准校验、接触限值一致、数值锁闭、附表引用与脱敏规则均已通过。
                        </p>
                      ) : (
                        <ul className="space-y-1.5">
                          {sec.audit_violations.map((v, idx) => (
                            <li
                              key={idx}
                              className="flex items-start gap-1.5 rounded bg-rose-50/80 border border-rose-200/80 dark:bg-rose-950/40 dark:border-rose-800/60 px-2.5 py-1.5 text-[11.5px] text-rose-800 dark:text-rose-200 leading-snug"
                            >
                              <ShieldAlert
                                className="h-3.5 w-3.5 text-rose-600 dark:text-rose-400 mt-0.5 shrink-0"
                                strokeWidth={1.75}
                              />
                              <span>{v}</span>
                            </li>
                          ))}
                        </ul>
                      )}

                      {autoHealedNotes.length > 0 ? (
                        <Popover>
                          <PopoverTrigger asChild>
                            <button
                              type="button"
                              className="w-full mt-1 flex items-center justify-between gap-2 rounded-md border border-emerald-200 bg-emerald-50/60 dark:border-emerald-800/60 dark:bg-emerald-950/35 px-2.5 py-1.5 text-[11.5px] font-medium text-emerald-800 dark:text-emerald-300 hover:bg-emerald-50 dark:hover:bg-emerald-950/60 transition-colors cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
                            >
                              <span className="inline-flex items-center gap-1.5 min-w-0">
                                <ShieldCheck
                                  className="h-3.5 w-3.5 text-emerald-600 dark:text-emerald-400 shrink-0"
                                  strokeWidth={1.75}
                                />
                                <span className="truncate">
                                  AuditGate 已自愈修正 {autoHealedNotes.length} 项
                                </span>
                              </span>
                              <span className="text-[10.5px] text-emerald-700 dark:text-emerald-400 shrink-0">
                                查看明细
                              </span>
                            </button>
                          </PopoverTrigger>
                          <PopoverContent
                            align="end"
                            side="left"
                            className="w-[340px] p-3 space-y-2 bg-popover text-popover-foreground border-border shadow-lg"
                          >
                            <div className="flex items-center justify-between gap-2">
                              <span className="text-xs font-semibold text-foreground">
                                AuditGate 自愈修正明细
                              </span>
                              <Badge variant="emerald" className="text-[10px]">
                                共 {autoHealedNotes.length} 项
                              </Badge>
                            </div>
                            <p className="text-[11px] text-muted-foreground">
                              受控成文或定向改写触发门禁后，自愈引擎已自动完成以下合规修正：
                            </p>
                            <ul className="space-y-1.5 max-h-60 overflow-y-auto">
                              {autoHealedNotes.map((note, idx) => (
                                <li
                                  key={idx}
                                  className="flex items-start gap-1.5 rounded border border-emerald-200/80 bg-emerald-50/50 dark:border-emerald-800/60 dark:bg-emerald-950/40 px-2 py-1.5 text-[11px] text-emerald-900 dark:text-emerald-200 leading-snug"
                                >
                                  <CheckCircle2
                                    className="h-3.5 w-3.5 text-emerald-600 dark:text-emerald-400 mt-0.5 shrink-0"
                                    strokeWidth={1.75}
                                  />
                                  <span>{note}</span>
                                </li>
                              ))}
                            </ul>
                          </PopoverContent>
                        </Popover>
                      ) : null}
                    </section>

                    {/* 2. 原件与现行国标依据 */}
                    <section className="p-3.5 space-y-2.5">
                      <div className="flex items-center justify-between gap-2">
                        <h3 className="text-[11px] font-semibold uppercase tracking-wider text-muted-foreground">
                          原件与现行国标依据
                        </h3>
                        <span className="text-[11px] font-mono text-muted-foreground tabular-nums">
                          {standardOrSourceBadges.length}
                        </span>
                      </div>

                      {standardOrSourceBadges.length === 0 ? (
                        <p className="text-[11.5px] text-muted-foreground">本节暂无显式标注依据。</p>
                      ) : (
                        <div className="space-y-2">
                          {standardOrSourceBadges.map((badge) => {
                            const isStd = isStandardBadge(badge);
                            const quoteExpanded = Boolean(expandedQuotes[badge.badge_id]);

                            if (isStd) {
                              const stdQuery = badge.standard_code || badge.label;
                              const stdMeta = getStandardBadgeMeta(badge.standard_state);
                              return (
                                <button
                                  key={badge.badge_id}
                                  type="button"
                                  onClick={() => onInspectStandard(stdQuery)}
                                  className="w-full text-left py-2 px-2.5 rounded-md border border-border bg-card hover:border-blue-300 dark:hover:border-blue-700 hover:bg-blue-50/30 dark:hover:bg-blue-950/30 transition-colors space-y-1 cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
                                >
                                  <div className="flex items-center justify-between gap-1.5">
                                    <Badge variant={stdMeta.variant} className="text-[10.5px]">
                                      {stdMeta.label}
                                    </Badge>
                                    <BookOpenCheck
                                      className="h-3.5 w-3.5 text-blue-600 dark:text-blue-400 shrink-0"
                                      strokeWidth={1.75}
                                    />
                                  </div>
                                  <p className="text-xs font-medium text-foreground font-mono">
                                    {badge.standard_code || badge.label}
                                  </p>
                                  {badge.detail ? (
                                    <p className="text-[11.5px] text-muted-foreground leading-snug">
                                      {badge.detail}
                                    </p>
                                  ) : null}
                                </button>
                              );
                            }

                            const canOpenSource = Boolean(
                              badge.doc_id ||
                                badge.source_file_name ||
                                (badge.source_locator &&
                                  !/判定卡|推导|底座台账/.test(badge.source_locator)),
                            );

                            const isVerdictOrDerived = Boolean(
                              !canOpenSource &&
                                badge.source_locator &&
                                /判定卡|推导|底座台账/.test(badge.source_locator),
                            );

                            const handleInternalBadgeClick = () => {
                              if (badge.quote_excerpt) {
                                setExpandedQuotes((prev) => ({
                                  ...prev,
                                  [badge.badge_id]: !prev[badge.badge_id],
                                }));
                              } else {
                                triggerVerdictCardHighlight();
                              }
                            };

                            return (
                              <div
                                key={badge.badge_id}
                                className={cn(
                                  'py-2 px-2.5 rounded-md border border-border bg-muted/40 space-y-1 transition-colors',
                                  canOpenSource &&
                                    'hover:border-blue-300 dark:hover:border-blue-700 hover:bg-blue-50/30 dark:hover:bg-blue-950/30',
                                )}
                              >
                                <div className="flex flex-wrap items-center justify-between gap-1">
                                  {canOpenSource ? (
                                    <button
                                      type="button"
                                      onClick={() =>
                                        onOpenSourcePreview({
                                          docId: badge.doc_id,
                                          fileName:
                                            badge.source_file_name ||
                                            badge.source_locator ||
                                            badge.label,
                                          page: badge.page,
                                          tableIndex: badge.table_index,
                                          rowIndex: badge.row_index,
                                          quote: badge.quote_excerpt || badge.detail,
                                          title: badge.label,
                                        })
                                      }
                                      className="inline-flex items-center gap-1 text-left text-xs font-medium text-blue-700 dark:text-blue-400 hover:underline cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring rounded"
                                    >
                                      <FileText
                                        className="h-3 w-3 shrink-0"
                                        strokeWidth={1.75}
                                      />
                                      <span>{badge.label}</span>
                                    </button>
                                  ) : isVerdictOrDerived || badge.quote_excerpt ? (
                                    <button
                                      type="button"
                                      onClick={handleInternalBadgeClick}
                                      className="inline-flex items-center gap-1 text-left text-xs font-medium text-foreground hover:text-blue-700 dark:hover:text-blue-400 transition-colors cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring rounded"
                                    >
                                      <ClipboardCheck
                                        className="h-3 w-3 text-emerald-600 dark:text-emerald-400 shrink-0"
                                        strokeWidth={1.75}
                                      />
                                      <span>{badge.label}</span>
                                    </button>
                                  ) : (
                                    <span className="text-xs font-medium text-foreground">
                                      {badge.label}
                                    </span>
                                  )}

                                  {badge.source_locator ? (
                                    canOpenSource ? (
                                      <button
                                        type="button"
                                        onClick={() =>
                                          onOpenSourcePreview({
                                            docId: badge.doc_id,
                                            fileName:
                                              badge.source_file_name ||
                                              badge.source_locator ||
                                              badge.label,
                                            page: badge.page,
                                            tableIndex: badge.table_index,
                                            rowIndex: badge.row_index,
                                            quote: badge.quote_excerpt || badge.detail,
                                            title: badge.label,
                                          })
                                        }
                                        className="inline-flex items-center gap-1 rounded border border-border bg-card px-1.5 py-0.5 font-mono text-[10px] text-muted-foreground hover:border-blue-300 dark:hover:border-blue-700 hover:bg-blue-50 dark:hover:bg-blue-950/40 hover:text-blue-700 dark:hover:text-blue-300 transition-colors cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
                                      >
                                        {cleanDisplayText(badge.source_locator)}
                                      </button>
                                    ) : isVerdictOrDerived || badge.quote_excerpt ? (
                                      <button
                                        type="button"
                                        onClick={handleInternalBadgeClick}
                                        title={
                                          badge.quote_excerpt
                                            ? '点击展开/收起依据摘录'
                                            : '点击定位顶部工程判定卡'
                                        }
                                        className="inline-flex items-center gap-1 rounded border border-border bg-card px-1.5 py-0.5 font-mono text-[10px] text-muted-foreground hover:border-emerald-300 dark:hover:border-emerald-700 hover:text-emerald-700 dark:hover:text-emerald-300 transition-colors cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
                                      >
                                        {cleanDisplayText(badge.source_locator)}
                                      </button>
                                    ) : (
                                      <Badge variant="muted" className="font-mono text-[10px]">
                                        {cleanDisplayText(badge.source_locator)}
                                      </Badge>
                                    )
                                  ) : null}
                                </div>
                                {badge.detail ? (
                                  <p className="text-[11.5px] text-muted-foreground leading-snug">
                                    {badge.detail}
                                  </p>
                                ) : null}
                                {badge.quote_excerpt ? (
                                  <div className="pt-0.5">
                                    <button
                                      type="button"
                                      onClick={() =>
                                        setExpandedQuotes((prev) => ({
                                          ...prev,
                                          [badge.badge_id]: !prev[badge.badge_id],
                                        }))
                                      }
                                      className="inline-flex items-center gap-1 text-[11px] text-blue-700 dark:text-blue-400 hover:underline cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring rounded"
                                    >
                                      {quoteExpanded ? (
                                        <>
                                          <ChevronUp className="h-3 w-3" />
                                          收起原件摘录
                                        </>
                                      ) : (
                                        <>
                                          <ChevronDown className="h-3 w-3" />
                                          展开原件摘录
                                        </>
                                      )}
                                    </button>
                                    {quoteExpanded ? (
                                      <blockquote className="mt-1.5 border-l-2 border-blue-300 dark:border-blue-700 bg-card pl-2 pr-1.5 py-1 text-[11px] text-muted-foreground leading-relaxed rounded-r">
                                        {badge.quote_excerpt}
                                      </blockquote>
                                    ) : null}
                                  </div>
                                ) : null}
                              </div>
                            );
                          })}
                        </div>
                      )}

                      {/* Section Base Evidence Collapsible + Dialog Trigger */}
                      <Collapsible
                        open={evidenceOpen}
                        onOpenChange={(open) => void handleToggleSectionEvidence(open)}
                        className="pt-1"
                      >
                        <div className="flex items-center justify-between gap-1">
                          <CollapsibleTrigger asChild>
                            <Button
                              variant="ghost"
                              size="xs"
                              className="h-7 px-2 text-[11.5px] text-blue-700 dark:text-blue-400 hover:text-blue-800 dark:hover:text-blue-300 hover:bg-blue-50/70 dark:hover:bg-blue-950/40"
                            >
                              <FileSearch className="h-3.5 w-3.5" strokeWidth={1.75} />
                              查看本节底座原始凭证
                              {evidenceOpen ? (
                                <ChevronUp className="h-3 w-3" />
                              ) : (
                                <ChevronDown className="h-3 w-3" />
                              )}
                            </Button>
                          </CollapsibleTrigger>
                          <Tooltip>
                            <TooltipTrigger asChild>
                              <Button
                                variant="ghost"
                                size="icon-sm"
                                className="h-6 w-6 text-muted-foreground"
                                onClick={() => onInspectStandard('__evidence__')}
                                aria-label="在弹窗中查看原件溯源台账"
                              >
                                <ExternalLink className="h-3 w-3" strokeWidth={1.75} />
                              </Button>
                            </TooltipTrigger>
                            <TooltipContent side="left">弹窗查看完整原件台账</TooltipContent>
                          </Tooltip>
                        </div>

                        <CollapsibleContent className="mt-2 space-y-1.5">
                          {evidenceLoading ? (
                            <div className="space-y-1.5">
                              <Skeleton className="h-10 w-full" />
                              <Skeleton className="h-10 w-full" />
                            </div>
                          ) : !sectionEvidence || sectionEvidence.items.length === 0 ? (
                            <p className="text-[11px] text-muted-foreground px-2 py-1">
                              本节未关联独立原件字段摘录。
                            </p>
                          ) : (
                            sectionEvidence.items.slice(0, 6).map((item, idx) => (
                              <button
                                key={`${item.field_label}-${idx}`}
                                type="button"
                                onClick={() =>
                                  onOpenSourcePreview({
                                    docId: item.doc_id,
                                    fileName: item.doc_name,
                                    page: item.page,
                                    tableIndex: item.table_index,
                                    rowIndex: item.row_index,
                                    quote: item.quote_snippet || item.display_value,
                                    title: item.field_label,
                                  })
                                }
                                className="w-full text-left rounded border border-border bg-muted/40 hover:border-blue-300 dark:hover:border-blue-700 hover:bg-blue-50/40 dark:hover:bg-blue-950/35 transition-colors cursor-pointer px-2.5 py-1.5 space-y-0.5 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
                              >
                                <div className="flex items-center justify-between gap-1 text-[11px]">
                                  <span className="font-medium text-foreground truncate">
                                    {item.field_label}
                                  </span>
                                  <span className="font-mono text-[10px] text-blue-700 dark:text-blue-400 shrink-0">
                                    {item.locator}
                                  </span>
                                </div>
                                <p className="text-[11.5px] text-foreground tabular-nums">
                                  {item.display_value}
                                </p>
                                {item.quote_snippet ? (
                                  <p className="text-[10.5px] text-muted-foreground line-clamp-2">
                                    {item.quote_snippet}
                                  </p>
                                ) : null}
                              </button>
                            ))
                          )}
                        </CollapsibleContent>
                      </Collapsible>
                    </section>

                    {/* 3. 设计建议 · 转专篇核实 */}
                    <section className="p-3.5 space-y-2.5">
                      <div className="flex items-center justify-between">
                        <h3 className="text-[11px] font-semibold uppercase tracking-wider text-muted-foreground">
                          设计建议 · 转专篇核实
                        </h3>
                        <span className="text-[11px] font-mono text-muted-foreground tabular-nums">
                          {designAdviceBadges.length}
                        </span>
                      </div>
                      {designAdviceBadges.length === 0 ? (
                        <p className="text-[11.5px] text-muted-foreground">
                          本节无待转设计专篇核实事项。
                        </p>
                      ) : (
                        <div className="space-y-2">
                          {designAdviceBadges.map((adv) => (
                            <div
                              key={adv.badge_id}
                              className="py-2 px-2.5 rounded-md border border-amber-200/80 bg-amber-50/40 dark:bg-amber-950/25 dark:border-amber-800/50 space-y-1"
                            >
                              <div className="flex items-center justify-between gap-1.5">
                                <Badge variant="amber" className="text-[10.5px]">
                                  转设计专篇
                                </Badge>
                                {adv.source_locator ? (
                                  <span className="font-mono text-[10px] text-amber-800/80 dark:text-amber-300/90">
                                    {cleanDisplayText(adv.source_locator)}
                                  </span>
                                ) : null}
                              </div>
                              <p className="text-xs font-medium text-foreground">{adv.label}</p>
                              <p className="text-[11.5px] text-muted-foreground leading-snug">
                                {adv.detail}
                              </p>
                            </div>
                          ))}
                        </div>
                      )}
                    </section>

                    {/* 4. 经验飞轮脱敏沉淀 */}
                    <section className="p-3.5 space-y-2.5">
                      <div className="flex items-center gap-1.5">
                        <Wrench className="h-3.5 w-3.5 text-muted-foreground" strokeWidth={1.75} />
                        <h3 className="text-[11px] font-semibold uppercase tracking-wider text-muted-foreground">
                          经验飞轮脱敏沉淀
                        </h3>
                      </div>
                      <p className="text-[11.5px] text-muted-foreground leading-relaxed">
                        将本节优质表达或工程防错规则自动脱敏后沉淀，赋能后续同类项目。
                      </p>
                      <Input
                        value={flywheelRule}
                        onChange={(e) => setFlywheelRule(e.target.value)}
                        placeholder="提炼规范要点或工程规则摘要（可选）"
                        className="h-8 text-xs"
                        aria-label="经验飞轮规则摘要"
                      />
                      <Button
                        variant="outline"
                        size="xs"
                        className="w-full"
                        disabled={promotingFlywheel}
                        onClick={() => void handlePromoteFlywheel()}
                      >
                        {promotingFlywheel ? (
                          <Loader2 className="h-3.5 w-3.5 animate-spin" />
                        ) : (
                          <CheckCircle2
                            className="h-3.5 w-3.5 text-emerald-600 dark:text-emerald-400"
                            strokeWidth={1.75}
                          />
                        )}
                        沉淀为脱敏飞轮范例
                      </Button>
                    </section>
                  </div>
                )}
              </ScrollArea>
            </ResizablePanel>
          </>
        ) : null}
      </ResizablePanelGroup>
    </div>
  );
}
