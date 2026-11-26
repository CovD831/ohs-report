import * as React from 'react';
import {
  AlertCircle,
  ChevronLeft,
  ChevronRight,
  ExternalLink,
  FileSearch,
  FileSpreadsheet,
  FileText,
  Image as ImageIcon,
  Loader2,
  Quote,
  RefreshCw,
  RotateCcw,
  ZoomIn,
  ZoomOut,
} from 'lucide-react';

import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select';
import {
  Sheet,
  SheetContent,
  SheetDescription,
  SheetHeader,
  SheetTitle,
} from '@/components/ui/sheet';
import { Skeleton } from '@/components/ui/skeleton';
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from '@/components/ui/table';
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/tabs';
import * as api from '@/lib/api';
import { cleanCategoryLabel, cn } from '@/lib/utils';
import type { SourcePreviewSheetProps } from '@/types/props';
import type {
  ProjectSourceFileItem,
  SourcePreviewResponse,
  SourcePreviewTarget,
} from '@/types/workbench';

function formatBytes(bytes: number): string {
  if (!Number.isFinite(bytes) || bytes <= 0) return '—';
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

function resolveMatchedSource(
  sources: ProjectSourceFileItem[],
  target: SourcePreviewTarget | null,
): ProjectSourceFileItem | null {
  if (!target || sources.length === 0) return null;
  if (target.docId) {
    const exactId = sources.find((s) => s.doc_id === target.docId);
    if (exactId) return exactId;
  }
  const needle = target.fileName?.trim();
  if (needle) {
    const exactName = sources.find(
      (s) => s.file_name === needle || s.display_name === needle,
    );
    if (exactName) return exactName;

    const normalizedNeedle = needle.toLowerCase();
    const fuzzy = sources.find((s) => {
      const fn = s.file_name.toLowerCase();
      const dn = s.display_name.toLowerCase();
      return (
        fn.includes(normalizedNeedle) ||
        normalizedNeedle.includes(fn) ||
        dn.includes(normalizedNeedle) ||
        normalizedNeedle.includes(dn)
      );
    });
    if (fuzzy) return fuzzy;
  }
  return sources[0] ?? null;
}

function escapeRegExp(str: string): string {
  return str.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
}

function renderHighlightedText(text: string, quote?: string | null): React.ReactNode {
  if (!text) return null;
  const rawQuote = quote?.trim();
  if (!rawQuote || rawQuote.length < 2) return text;

  let terms: string[] = [];
  if (text.includes(rawQuote)) {
    terms = [rawQuote];
  } else {
    const parts = rawQuote
      .split(/[\s，。；、,;:()（）【】[\]]+/)
      .map((p) => p.trim())
      .filter((p) => p.length >= 3)
      .slice(0, 6);
    terms = parts.filter((p) => text.includes(p));
  }

  if (terms.length === 0) return text;

  const pattern = new RegExp(`(${terms.map(escapeRegExp).join('|')})`, 'g');
  const segments = text.split(pattern);

  return segments.map((seg, idx) => {
    const isHit = terms.some((t) => t === seg);
    if (isHit) {
      return (
        <mark
          key={idx}
          className="rounded-sm bg-amber-100 dark:bg-amber-500/25 text-amber-950 dark:text-amber-100 ring-1 ring-amber-300/80 dark:ring-amber-500/50 px-0.5 font-medium"
        >
          {seg}
        </mark>
      );
    }
    return <React.Fragment key={idx}>{seg}</React.Fragment>;
  });
}

export function SourcePreviewSheet({
  projectId,
  target,
  onClose,
}: SourcePreviewSheetProps) {
  const open = Boolean(target);

  const [sources, setSources] = React.useState<ProjectSourceFileItem[]>([]);
  const [sourcesLoading, setSourcesLoading] = React.useState(false);
  const [sourcesError, setSourcesError] = React.useState<string | null>(null);

  const [selectedDocId, setSelectedDocId] = React.useState<string | null>(null);
  const [activeTab, setActiveTab] = React.useState<'pdf' | 'extracted'>('pdf');
  const [currentPage, setCurrentPage] = React.useState<number>(1);
  const [tableIndex, setTableIndex] = React.useState<number | null>(null);
  const [rowIndex, setRowIndex] = React.useState<number | null>(null);
  const [activeQuote, setActiveQuote] = React.useState<string | null>(null);
  const [unmatchedHint, setUnmatchedHint] = React.useState<string | null>(null);

  const [previewData, setPreviewData] = React.useState<SourcePreviewResponse | null>(null);
  const [previewLoading, setPreviewLoading] = React.useState(false);
  const [previewError, setPreviewError] = React.useState<string | null>(null);
  const [retryToken, setRetryToken] = React.useState(0);
  const [imageZoom, setImageZoom] = React.useState<number>(100);

  const highlightRowRef = React.useRef<HTMLTableRowElement | null>(null);

  // Load project sources when project changes or sheet opens
  React.useEffect(() => {
    if (!open || !projectId) return;
    let cancelled = false;
    setSourcesLoading(true);
    setSourcesError(null);

    void api
      .listProjectSources(projectId)
      .then((list) => {
        if (cancelled) return;
        setSources(list);
      })
      .catch((err) => {
        if (cancelled) return;
        setSourcesError(err instanceof Error ? err.message : '加载项目原始收资列表失败');
        setSources([]);
      })
      .finally(() => {
        if (!cancelled) setSourcesLoading(false);
      });

    return () => {
      cancelled = true;
    };
  }, [open, projectId]);

  // Synchronize incoming target -> active file, page, table, quote, default tab
  React.useEffect(() => {
    if (!target) return;
    const matched = resolveMatchedSource(sources, target);
    const desiredPage = target.page && target.page > 0 ? target.page : 1;

    setCurrentPage(desiredPage);
    setTableIndex(target.tableIndex ?? null);
    setRowIndex(target.rowIndex ?? null);
    setActiveQuote(target.quote ?? null);

    if (matched) {
      setSelectedDocId(matched.doc_id);
      const requestedName = target.fileName?.trim();
      const isExplicitMismatch = Boolean(
        requestedName &&
          !target.docId &&
          !matched.file_name.toLowerCase().includes(requestedName.toLowerCase()) &&
          !requestedName.toLowerCase().includes(matched.file_name.toLowerCase()) &&
          !matched.display_name.toLowerCase().includes(requestedName.toLowerCase()),
      );
      setUnmatchedHint(isExplicitMismatch ? requestedName || null : null);
      const canInlineMatched = Boolean(
        matched.can_inline_pdf ||
          matched.can_inline_image ||
          matched.mime_type?.startsWith('image/'),
      );
      const preferExtracted =
        !canInlineMatched ||
        (target.tableIndex != null && target.rowIndex != null && !canInlineMatched);
      setActiveTab(preferExtracted ? 'extracted' : 'pdf');
      setImageZoom(100);
    } else if (target.docId) {
      setSelectedDocId(target.docId);
      setUnmatchedHint(null);
    } else {
      setSelectedDocId(null);
      setUnmatchedHint(target.fileName?.trim() || null);
    }
  }, [target, sources]);

  const activeSource = React.useMemo(
    () => sources.find((s) => s.doc_id === selectedDocId) ?? null,
    [sources, selectedDocId],
  );

  // Fetch extracted text & table preview whenever doc / page / coordinates change
  React.useEffect(() => {
    if (!open || !projectId || !selectedDocId) {
      setPreviewData(null);
      setPreviewError(null);
      return;
    }
    let cancelled = false;
    setPreviewLoading(true);
    setPreviewError(null);

    void api
      .getProjectSourcePreview(projectId, selectedDocId, {
        page: currentPage,
        table_index: tableIndex,
        row_index: rowIndex,
        q: activeQuote,
      })
      .then((res) => {
        if (cancelled) return;
        setPreviewData(res);
      })
      .catch((err) => {
        if (cancelled) return;
        setPreviewError(err instanceof Error ? err.message : '加载原件提取文本与表格失败');
        setPreviewData(null);
      })
      .finally(() => {
        if (!cancelled) setPreviewLoading(false);
      });

    return () => {
      cancelled = true;
    };
  }, [open, projectId, selectedDocId, currentPage, tableIndex, rowIndex, activeQuote, retryToken]);

  // Auto-scroll highlighted table row into view when extracted tab is open
  React.useEffect(() => {
    if (activeTab === 'extracted' && highlightRowRef.current) {
      highlightRowRef.current.scrollIntoView({ behavior: 'smooth', block: 'center' });
    }
  }, [activeTab, previewData]);

  const handleSelectFile = (nextDocId: string) => {
    const nextFile = sources.find((s) => s.doc_id === nextDocId) ?? null;
    setSelectedDocId(nextDocId);
    setCurrentPage(1);
    setTableIndex(null);
    setRowIndex(null);
    setActiveQuote(null);
    setUnmatchedHint(null);
    setImageZoom(100);
    if (nextFile) {
      const canInlineNext = Boolean(
        nextFile.can_inline_pdf ||
          nextFile.can_inline_image ||
          nextFile.mime_type?.startsWith('image/'),
      );
      setActiveTab(canInlineNext ? 'pdf' : 'extracted');
    }
  };

  const canInlinePdf = activeSource?.can_inline_pdf ?? previewData?.can_inline_pdf ?? false;
  const effectiveMime = activeSource?.mime_type || previewData?.mime_type || '';
  const canInlineImage = Boolean(
    activeSource?.can_inline_image ||
      previewData?.can_inline_image ||
      effectiveMime.startsWith('image/'),
  );
  const totalPages = Math.max(
    1,
    previewData?.total_pages ?? activeSource?.page_count ?? 1,
  );
  const clampedPage = Math.min(Math.max(1, currentPage), totalPages);
  const fileUrl =
    activeSource?.file_url ||
    previewData?.file_url ||
    (projectId && selectedDocId
      ? api.getProjectSourceFileUrl(projectId, selectedDocId)
      : '');
  const displayName =
    activeSource?.display_name ||
    previewData?.display_name ||
    target?.fileName ||
    '原始收资文件';

  return (
    <Sheet open={open} onOpenChange={(nextOpen) => !nextOpen && onClose()}>
      <SheetContent
        side="right"
        className="sm:max-w-[820px] w-full p-0 flex flex-col gap-0 bg-background text-foreground"
      >
        {/* Top Header + Compact File Switcher */}
        <SheetHeader className="px-5 py-3.5 border-b border-border bg-card shrink-0 text-left space-y-2.5">
          <div className="flex items-start justify-between gap-3 pr-7">
            <div className="min-w-0 space-y-0.5">
              <div className="flex items-center gap-2">
                <FileSearch
                  className="h-4 w-4 text-blue-600 dark:text-blue-400 shrink-0"
                  strokeWidth={1.75}
                />
                <SheetTitle className="text-sm font-semibold text-foreground truncate">
                  {target?.title ? `原件核验 · ${target.title}` : '原始收资文件与页码证据核验'}
                </SheetTitle>
              </div>
              <SheetDescription className="text-xs text-muted-foreground truncate">
                {displayName}
                {activeSource ? (
                  <span className="ml-2 font-mono text-[11px] text-muted-foreground tabular-nums">
                    {cleanCategoryLabel(activeSource.category)} · {formatBytes(activeSource.size_bytes)} ·{' '}
                    {totalPages} 页/表
                  </span>
                ) : null}
              </SheetDescription>
            </div>

            {fileUrl ? (
              <Button variant="outline" size="xs" asChild className="shrink-0">
                <a
                  href={canInlinePdf ? `${fileUrl}#page=${clampedPage}` : fileUrl}
                  target="_blank"
                  rel="noreferrer"
                >
                  <ExternalLink className="h-3.5 w-3.5" strokeWidth={1.75} />
                  新窗口打开原件
                </a>
              </Button>
            ) : null}
          </div>

          {/* Project Source File Switcher */}
          <div className="flex flex-wrap items-center gap-2">
            <span className="text-[11px] text-muted-foreground shrink-0">切换项目原件</span>
            <div className="flex-1 min-w-[220px]">
              <Select
                value={selectedDocId ?? ''}
                onValueChange={handleSelectFile}
                disabled={sourcesLoading || sources.length === 0}
              >
                <SelectTrigger className="h-7 text-xs bg-card">
                  <SelectValue
                    placeholder={
                      sourcesLoading ? '正在加载收资清单...' : '选择项目原始收资文件'
                    }
                  />
                </SelectTrigger>
                <SelectContent>
                  {sources.map((f) => (
                    <SelectItem key={f.doc_id} value={f.doc_id} className="text-xs">
                      <span className="inline-flex items-center gap-2">
                        <span
                          className={cn(
                            'w-1.5 h-1.5 rounded-full shrink-0',
                            f.has_text_layer ? 'bg-emerald-500' : 'bg-amber-500',
                          )}
                        />
                        <span className="truncate max-w-[380px]">{f.display_name}</span>
                        <span className="font-mono text-[10.5px] text-muted-foreground tabular-nums">
                          {f.page_count}p
                        </span>
                      </span>
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </div>
            {activeSource ? (
              <Badge
                variant={activeSource.has_text_layer ? 'emerald' : 'amber'}
                className="text-[10.5px] shrink-0"
              >
                {activeSource.has_text_layer ? '文字层可读' : '影像扫描件'}
              </Badge>
            ) : null}
          </div>

          {unmatchedHint ? (
            <div className="rounded-md border border-amber-200 dark:border-amber-800/60 bg-amber-50/70 dark:bg-amber-950/35 px-2.5 py-1.5 text-[11.5px] text-amber-900 dark:text-amber-200 flex items-center gap-1.5">
              <AlertCircle
                className="h-3.5 w-3.5 text-amber-600 dark:text-amber-400 shrink-0"
                strokeWidth={1.75}
              />
              <span className="truncate">
                未在当前项目原件目录中找到精确匹配文件名「{unmatchedHint}」，请在上方下拉框选择对应文件。
              </span>
            </div>
          ) : null}
        </SheetHeader>

        {/* Dual-Tab Viewer */}
        <Tabs
          value={activeTab}
          onValueChange={(v) => setActiveTab(v as 'pdf' | 'extracted')}
          className="flex-1 min-h-0 flex flex-col"
        >
          {/* Toolbar: Tabs + Page Stepper */}
          <div className="px-5 py-2 border-b border-border bg-card flex flex-wrap items-center justify-between gap-2 shrink-0">
            <TabsList className="h-7 p-0.5 bg-muted/80">
              <TabsTrigger value="pdf" className="h-6 px-2.5 text-xs gap-1.5">
                {canInlineImage ? (
                  <>
                    <ImageIcon className="h-3.5 w-3.5" strokeWidth={1.75} />
                    原件直览 (扫描图纸/图片)
                  </>
                ) : (
                  <>
                    <FileText className="h-3.5 w-3.5" strokeWidth={1.75} />
                    原件直览 (PDF 原页锚定)
                  </>
                )}
              </TabsTrigger>
              <TabsTrigger value="extracted" className="h-6 px-2.5 text-xs gap-1.5">
                <FileSpreadsheet className="h-3.5 w-3.5" strokeWidth={1.75} />
                提取文本与表格核对
              </TabsTrigger>
            </TabsList>

            {/* Page Stepper */}
            <div className="flex items-center gap-1.5">
              <Button
                type="button"
                variant="outline"
                size="icon-sm"
                className="h-7 w-7"
                disabled={clampedPage <= 1 || !selectedDocId}
                onClick={() => setCurrentPage((p) => Math.max(1, p - 1))}
                aria-label="上一页"
              >
                <ChevronLeft className="h-3.5 w-3.5" strokeWidth={1.75} />
              </Button>
              <span className="font-mono text-xs text-foreground/85 tabular-nums px-1.5 select-none">
                第 {clampedPage} / {totalPages} 页
              </span>
              <Button
                type="button"
                variant="outline"
                size="icon-sm"
                className="h-7 w-7"
                disabled={clampedPage >= totalPages || !selectedDocId}
                onClick={() => setCurrentPage((p) => Math.min(totalPages, p + 1))}
                aria-label="下一页"
              >
                <ChevronRight className="h-3.5 w-3.5" strokeWidth={1.75} />
              </Button>
            </div>
          </div>

          {/* Quote Banner when checking a specific snippet */}
          {activeQuote ? (
            <div className="px-5 py-2 border-b border-blue-200/80 dark:border-blue-800/60 bg-blue-50/50 dark:bg-blue-950/35 flex items-start justify-between gap-2 shrink-0">
              <div className="flex items-start gap-2 min-w-0">
                <Quote
                  className="h-3.5 w-3.5 text-blue-600 dark:text-blue-400 mt-0.5 shrink-0"
                  strokeWidth={1.75}
                />
                <p className="text-[11.5px] text-blue-950 dark:text-blue-100 leading-snug line-clamp-2">
                  <span className="font-medium text-blue-800 dark:text-blue-300 mr-1">
                    定位摘录：
                  </span>
                  {activeQuote}
                </p>
              </div>
              {tableIndex != null ? (
                <Badge variant="ink" className="text-[10px] font-mono shrink-0">
                  表 #{tableIndex + 1}
                  {rowIndex != null ? ` · 第 ${rowIndex + 1} 行` : ''}
                </Badge>
              ) : null}
            </div>
          ) : null}

          {sourcesError ? (
            <div className="p-6">
              <div className="rounded-lg border border-rose-200 dark:border-rose-800/60 bg-rose-50/70 dark:bg-rose-950/35 p-4 text-xs text-rose-800 dark:text-rose-200">
                {sourcesError}
              </div>
            </div>
          ) : sourcesLoading && sources.length === 0 ? (
            <div className="flex-1 flex items-center justify-center gap-2 text-xs text-muted-foreground">
              <Loader2 className="h-4 w-4 animate-spin text-blue-600 dark:text-blue-400" />
              <span>正在定位项目原件...</span>
            </div>
          ) : !selectedDocId ? (
            <div className="flex-1 flex items-center justify-center p-8 text-center">
              <div className="space-y-2 max-w-sm">
                <p className="text-xs font-medium text-foreground">当前项目暂无可直览的原件文件</p>
                <p className="text-xs text-muted-foreground">
                  请确认企业收资文件已随项目归档，或在 01 收资裁决阶段上传原始文档。
                </p>
              </div>
            </div>
          ) : (
            <>
              {/* Tab 1: Native PDF Inline Iframe or Zoomable Scanned Image Viewer */}
              <TabsContent
                value="pdf"
                className="flex-1 min-h-0 m-0 flex flex-col data-[state=inactive]:hidden"
              >
                {canInlineImage && fileUrl ? (
                  <div className="flex-1 min-h-0 flex flex-col">
                    <div className="px-4 py-1.5 border-b border-border bg-muted/50 flex items-center justify-between gap-2 shrink-0">
                      <span className="text-[11px] text-muted-foreground">
                        多模态扫描件 / 图纸原图直览 · 支持缩放与滚动核对细节
                      </span>
                      <div className="flex items-center gap-1">
                        <Button
                          type="button"
                          variant="outline"
                          size="icon-sm"
                          className="h-6 w-6"
                          disabled={imageZoom <= 50}
                          onClick={() => setImageZoom((z) => Math.max(50, z - 25))}
                          aria-label="缩小图片"
                        >
                          <ZoomOut className="h-3 w-3" strokeWidth={1.75} />
                        </Button>
                        <span className="font-mono text-[11px] text-foreground/85 tabular-nums w-11 text-center select-none">
                          {imageZoom}%
                        </span>
                        <Button
                          type="button"
                          variant="outline"
                          size="icon-sm"
                          className="h-6 w-6"
                          disabled={imageZoom >= 300}
                          onClick={() => setImageZoom((z) => Math.min(300, z + 25))}
                          aria-label="放大图片"
                        >
                          <ZoomIn className="h-3 w-3" strokeWidth={1.75} />
                        </Button>
                        {imageZoom !== 100 ? (
                          <Button
                            type="button"
                            variant="ghost"
                            size="xs"
                            className="h-6 px-1.5 text-[11px] text-muted-foreground hover:text-foreground"
                            onClick={() => setImageZoom(100)}
                          >
                            <RotateCcw className="h-3 w-3" strokeWidth={1.75} />
                            适应宽度
                          </Button>
                        ) : null}
                      </div>
                    </div>
                    <div className="flex-1 min-h-0 overflow-auto p-5 bg-muted/60">
                      <img
                        src={fileUrl}
                        alt={displayName}
                        style={
                          imageZoom === 100
                            ? undefined
                            : { width: `${imageZoom}%`, maxWidth: 'none' }
                        }
                        className="max-w-full h-auto mx-auto rounded border border-border shadow-sm bg-white"
                      />
                    </div>
                  </div>
                ) : canInlinePdf && fileUrl ? (
                  <iframe
                    key={`${fileUrl}-${clampedPage}`}
                    src={`${fileUrl}#page=${clampedPage}`}
                    className="w-full flex-1 border-0 bg-muted"
                    title={displayName}
                  />
                ) : (
                  <div className="flex-1 flex items-center justify-center p-8">
                    <div className="max-w-md rounded-lg border border-border bg-card p-6 text-center space-y-3 shadow-sm">
                      <FileSpreadsheet
                        className="h-8 w-8 text-muted-foreground mx-auto"
                        strokeWidth={1.5}
                      />
                      <div className="space-y-1">
                        <p className="text-xs font-semibold text-foreground">
                          该格式不支持浏览器内嵌 PDF 直览
                        </p>
                        <p className="text-xs text-muted-foreground leading-relaxed">
                          当前文件（{activeSource?.mime_type || displayName}）为 Office 文档或非 PDF
                          文件，可切换至「提取文本与表格核对」逐行核验，或直接下载打开原件。
                        </p>
                      </div>
                      <div className="flex items-center justify-center gap-2 pt-1">
                        <Button size="xs" onClick={() => setActiveTab('extracted')}>
                          查看提取文本与表格
                        </Button>
                        {fileUrl ? (
                          <Button variant="outline" size="xs" asChild>
                            <a href={fileUrl} target="_blank" rel="noreferrer">
                              <ExternalLink className="h-3.5 w-3.5" />
                              下载原件
                            </a>
                          </Button>
                        ) : null}
                      </div>
                    </div>
                  </div>
                )}
              </TabsContent>

              {/* Tab 2: Extracted Text & Structured Table Verification */}
              <TabsContent
                value="extracted"
                className="flex-1 min-h-0 m-0 flex flex-col data-[state=inactive]:hidden"
              >
                <div className="flex-1 min-h-0 overflow-y-auto overscroll-contain">
                  <div className="p-5 space-y-5">
                    {previewLoading ? (
                      <div className="space-y-3">
                        <Skeleton className="h-5 w-48" />
                        <Skeleton className="h-28 w-full" />
                        <Skeleton className="h-44 w-full" />
                      </div>
                    ) : previewError ? (
                      <div className="rounded-lg border border-rose-200 dark:border-rose-800/60 bg-rose-50/70 dark:bg-rose-950/35 p-4 flex items-center justify-between gap-3">
                        <div className="text-xs text-rose-800 dark:text-rose-200">
                          {previewError}
                        </div>
                        <Button
                          variant="outline"
                          size="xs"
                          onClick={() => setRetryToken((t) => t + 1)}
                        >
                          <RefreshCw className="h-3 w-3" />
                          重试
                        </Button>
                      </div>
                    ) : !previewData ? (
                      <div className="rounded-lg border border-border bg-card p-6 text-center text-xs text-muted-foreground">
                        暂无可展示的提取预览内容。
                      </div>
                    ) : (
                      <>
                        {/* Extracted Table Preview */}
                        {previewData.table_preview &&
                        (previewData.table_preview.headers.length > 0 ||
                          previewData.table_preview.rows.length > 0) ? (
                          <section className="space-y-2">
                            <div className="flex items-center justify-between gap-2">
                              <h3 className="text-xs font-semibold text-foreground">
                                原件提取表格核对
                              </h3>
                              <div className="flex items-center gap-1.5">
                                {previewData.table_preview.highlight_row != null ? (
                                  <Badge variant="amber" className="text-[10.5px] tabular-nums">
                                    锚定第 {previewData.table_preview.highlight_row + 1} 行
                                  </Badge>
                                ) : null}
                                <Badge variant="muted" className="text-[10.5px] tabular-nums">
                                  共 {previewData.table_preview.rows.length} 行
                                </Badge>
                              </div>
                            </div>
                            <div className="rounded-lg border border-border bg-card overflow-hidden">
                              <div className="table-scroll-shadow overflow-x-auto max-h-[360px]">
                                <Table className="text-xs">
                                  {previewData.table_preview.headers.length > 0 ? (
                                    <TableHeader className="bg-muted/60 sticky top-0 z-10">
                                      <TableRow className="border-border">
                                        <TableHead className="w-10 text-center font-mono text-[11px] text-muted-foreground">
                                          #
                                        </TableHead>
                                        {previewData.table_preview.headers.map((h, hIdx) => (
                                          <TableHead
                                            key={hIdx}
                                            className="whitespace-nowrap font-semibold text-foreground"
                                          >
                                            {h || `列 ${hIdx + 1}`}
                                          </TableHead>
                                        ))}
                                      </TableRow>
                                    </TableHeader>
                                  ) : null}
                                  <TableBody>
                                    {previewData.table_preview.rows.map((row, rIdx) => {
                                      const isHighlighted =
                                        previewData.table_preview?.highlight_row === rIdx;
                                      return (
                                        <TableRow
                                          key={rIdx}
                                          ref={isHighlighted ? highlightRowRef : undefined}
                                          className={cn(
                                            'border-border/60',
                                            isHighlighted &&
                                              'bg-amber-50/90 dark:bg-amber-950/40 hover:bg-amber-50 dark:hover:bg-amber-950/50 ring-1 ring-inset ring-amber-300 dark:ring-amber-700/70',
                                          )}
                                        >
                                          <TableCell
                                            className={cn(
                                              'text-center font-mono text-[11px] tabular-nums',
                                              isHighlighted
                                                ? 'text-amber-800 dark:text-amber-300 font-semibold'
                                                : 'text-muted-foreground',
                                            )}
                                          >
                                            {rIdx + 1}
                                          </TableCell>
                                          {row.map((cell, cIdx) => (
                                            <TableCell
                                              key={cIdx}
                                              className="tabular-nums text-foreground/90 align-top max-w-[240px] break-words"
                                            >
                                              {renderHighlightedText(cell || '—', activeQuote)}
                                            </TableCell>
                                          ))}
                                        </TableRow>
                                      );
                                    })}
                                  </TableBody>
                                </Table>
                              </div>
                            </div>
                          </section>
                        ) : null}

                        {/* Extracted Text Content */}
                        <section className="space-y-2">
                          <div className="flex items-center justify-between gap-2">
                            <h3 className="text-xs font-semibold text-foreground">
                              原件提取正文
                              {previewData.page != null ? (
                                <span className="ml-1.5 font-mono text-[11px] font-normal text-muted-foreground tabular-nums">
                                  （第 {previewData.page} 页）
                                </span>
                              ) : null}
                            </h3>
                            <span className="font-mono text-[11px] text-muted-foreground tabular-nums">
                              {previewData.text_content.length.toLocaleString()} 字符
                            </span>
                          </div>
                          {previewData.text_content.trim() ? (
                            <div className="rounded-lg border border-border bg-card p-4 text-xs leading-relaxed text-foreground/90 whitespace-pre-wrap font-sans break-words">
                              {renderHighlightedText(previewData.text_content, activeQuote)}
                            </div>
                          ) : (
                            <div className="rounded-lg border border-border bg-card p-5 text-center text-xs text-muted-foreground">
                              本页未提取到纯文本（可能为纯扫描图片页，请切换至「原件直览」核对原图）。
                            </div>
                          )}
                        </section>
                      </>
                    )}
                  </div>
                </div>
              </TabsContent>
            </>
          )}
        </Tabs>
      </SheetContent>
    </Sheet>
  );
}
