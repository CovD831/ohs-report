import * as React from 'react';
import {
  AlertCircle,
  BookOpenCheck,
  Database,
  FileSearch,
  RefreshCw,
  ShieldAlert,
  ShieldCheck,
  Stethoscope,
} from 'lucide-react';

import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog';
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
import { cleanDisplayText, cn } from '@/lib/utils';
import type { StandardInspectorDialogProps } from '@/types/props';
import type {
  ProjectEvidenceDetailResponse,
  StandardInspectionResponse,
} from '@/types/workbench';

const EVIDENCE_SENTINEL = '__evidence__';

function isObsoleteStatus(status: string | undefined | null): boolean {
  if (!status) return false;
  return /废止|作废|已替代|替代|obsolete|invalid/i.test(status);
}

export function StandardInspectorDialog({
  query,
  projectId,
  sectionCode,
  onClose,
  onOpenSourcePreview,
}: StandardInspectorDialogProps) {
  const isEvidenceOnly = query === EVIDENCE_SENTINEL;
  const open = Boolean(query);

  const [activeTab, setActiveTab] = React.useState<'standard' | 'evidence'>(
    isEvidenceOnly ? 'evidence' : 'standard',
  );
  const [scopeAllSections, setScopeAllSections] = React.useState(false);

  const [stdLoading, setStdLoading] = React.useState(false);
  const [stdError, setStdError] = React.useState<string | null>(null);
  const [stdData, setStdData] = React.useState<StandardInspectionResponse | null>(null);

  const [evLoading, setEvLoading] = React.useState(false);
  const [evError, setEvError] = React.useState<string | null>(null);
  const [evData, setEvData] = React.useState<ProjectEvidenceDetailResponse | null>(null);

  React.useEffect(() => {
    if (!query) return;
    setActiveTab(query === EVIDENCE_SENTINEL ? 'evidence' : 'standard');
    setScopeAllSections(false);
  }, [query]);

  const fetchStandard = React.useCallback(async (q: string) => {
    setStdLoading(true);
    setStdError(null);
    try {
      const res = await api.inspectStandardOrHazard(q);
      setStdData(res);
    } catch (err) {
      setStdError(err instanceof Error ? err.message : '权威标准库查询失败');
      setStdData(null);
    } finally {
      setStdLoading(false);
    }
  }, []);

  const fetchEvidence = React.useCallback(
    async (pid: string, sec?: string) => {
      setEvLoading(true);
      setEvError(null);
      try {
        const res = await api.getProjectEvidence(pid, sec);
        setEvData(res);
      } catch (err) {
        setEvError(err instanceof Error ? err.message : '项目原件溯源台账加载失败');
        setEvData(null);
      } finally {
        setEvLoading(false);
      }
    },
    [],
  );

  React.useEffect(() => {
    if (!query || query === EVIDENCE_SENTINEL) {
      setStdData(null);
      setStdError(null);
      setStdLoading(false);
      return;
    }
    void fetchStandard(query);
  }, [query, fetchStandard]);

  React.useEffect(() => {
    if (!open || !projectId) {
      setEvData(null);
      setEvError(null);
      return;
    }
    if (activeTab === 'evidence' || isEvidenceOnly) {
      const targetSec = scopeAllSections ? undefined : sectionCode || undefined;
      void fetchEvidence(projectId, targetSec);
    }
  }, [open, projectId, activeTab, isEvidenceOnly, scopeAllSections, sectionCode, fetchEvidence]);

  const hasStandardContent = Boolean(
    stdData &&
      (stdData.standard ||
        (stdData.oel_matches && stdData.oel_matches.length > 0) ||
        stdData.surveillance),
  );

  return (
    <Dialog open={open} onOpenChange={(nextOpen) => !nextOpen && onClose()}>
      <DialogContent className="sm:max-w-[700px] max-h-[86vh] flex flex-col p-0 gap-0 overflow-hidden bg-card text-card-foreground border-border rounded-lg">
        <DialogHeader className="shrink-0 px-5 py-3.5 border-b border-border bg-muted/40 space-y-1 text-left">
          <div className="flex items-center gap-2 pr-6 min-w-0">
            {isEvidenceOnly ? (
              <FileSearch
                className="h-4 w-4 text-blue-600 dark:text-blue-400 shrink-0"
                strokeWidth={1.75}
              />
            ) : (
              <BookOpenCheck
                className="h-4 w-4 text-blue-600 dark:text-blue-400 shrink-0"
                strokeWidth={1.75}
              />
            )}
            <DialogTitle className="text-[14px] font-semibold text-foreground truncate">
              {isEvidenceOnly ? (
                <span>
                  项目原件溯源台账
                  {sectionCode ? (
                    <span className="ml-2 font-mono text-xs font-medium text-muted-foreground">
                      § {sectionCode}
                    </span>
                  ) : null}
                </span>
              ) : (
                <span className="font-mono">{query}</span>
              )}
            </DialogTitle>
          </div>
          <DialogDescription className="text-xs text-muted-foreground">
            {isEvidenceOnly
              ? '核查企业原始申报文件、定位页码及提取摘录凭证'
              : '现行国家职业卫生标准、GBZ 2.1/2.2 接触限值与 GBZ 188—2025 监护规范实时核验'}
          </DialogDescription>
        </DialogHeader>

        <Tabs
          value={activeTab}
          onValueChange={(val) => setActiveTab(val as 'standard' | 'evidence')}
          className="flex-1 min-h-0 flex flex-col"
        >
          {projectId && !isEvidenceOnly ? (
            <div className="shrink-0 px-5 py-2.5 border-b border-border bg-card flex items-center justify-between">
              <TabsList className="h-8 bg-muted/80 p-0.5">
                <TabsTrigger value="standard" className="h-7 px-3 text-xs">
                  国标与限值核验
                </TabsTrigger>
                <TabsTrigger value="evidence" className="h-7 px-3 text-xs">
                  项目原件溯源台账
                  {sectionCode ? (
                    <span className="ml-1 font-mono text-[11px] text-muted-foreground">
                      §{sectionCode}
                    </span>
                  ) : null}
                </TabsTrigger>
              </TabsList>
            </div>
          ) : null}

          <div className="flex-1 min-h-0 overflow-y-auto overscroll-contain">
            <TabsContent value="standard" className="m-0 px-5 py-4 space-y-4">
              {stdLoading ? (
                <div className="space-y-4">
                  <div className="rounded-lg border border-border p-4 space-y-2.5">
                    <div className="flex items-center gap-2">
                      <Skeleton className="h-5 w-36" />
                      <Skeleton className="h-5 w-16" />
                    </div>
                    <Skeleton className="h-4 w-3/4" />
                    <Skeleton className="h-16 w-full" />
                  </div>
                  <div className="rounded-lg border border-border p-4 space-y-2">
                    <Skeleton className="h-4 w-48" />
                    <Skeleton className="h-8 w-full" />
                    <Skeleton className="h-8 w-full" />
                  </div>
                </div>
              ) : stdError ? (
                <div className="rounded-lg border border-rose-200 dark:border-rose-800/60 bg-rose-50/70 dark:bg-rose-950/35 p-4 flex items-start justify-between gap-3">
                  <div className="flex items-start gap-2.5 min-w-0">
                    <AlertCircle
                      className="h-4 w-4 text-rose-600 dark:text-rose-400 mt-0.5 shrink-0"
                      strokeWidth={1.75}
                    />
                    <div className="space-y-1 min-w-0">
                      <p className="text-xs font-medium text-rose-900 dark:text-rose-200">
                        标准库核验请求失败
                      </p>
                      <p className="text-xs text-rose-700 dark:text-rose-300 break-words">
                        {stdError}
                      </p>
                    </div>
                  </div>
                  {query && !isEvidenceOnly ? (
                    <Button
                      variant="outline"
                      size="xs"
                      onClick={() => void fetchStandard(query)}
                      className="shrink-0"
                    >
                      <RefreshCw className="h-3 w-3" />
                      重试
                    </Button>
                  ) : null}
                </div>
              ) : !hasStandardContent ? (
                <div className="rounded-lg border border-border bg-muted/40 p-6 text-center space-y-2.5">
                  <p className="text-xs font-medium text-foreground">
                    权威标准库中未检索到与 “{query}” 精确匹配的国标条文或限值记录
                  </p>
                  <p className="text-xs text-muted-foreground">
                    该词条可能为项目原件字段、工程参数或自定义工艺术语。
                  </p>
                  {projectId ? (
                    <Button
                      variant="outline"
                      size="xs"
                      onClick={() => setActiveTab('evidence')}
                    >
                      <FileSearch className="h-3.5 w-3.5" />
                      切换至项目原件溯源台账
                    </Button>
                  ) : null}
                </div>
              ) : (
                <>
                  {/* 1. 现行国标核验卡片 */}
                  {stdData?.standard ? (
                    <section className="rounded-lg border border-border bg-card overflow-hidden">
                      <div className="px-4 py-3 border-b border-border/60 bg-muted/40 flex flex-wrap items-center justify-between gap-2">
                        <div className="flex flex-wrap items-center gap-2 min-w-0">
                          {isObsoleteStatus(stdData.standard.status) ? (
                            <ShieldAlert
                              className="h-4 w-4 text-rose-600 dark:text-rose-400 shrink-0"
                              strokeWidth={1.75}
                            />
                          ) : (
                            <ShieldCheck
                              className="h-4 w-4 text-emerald-600 dark:text-emerald-400 shrink-0"
                              strokeWidth={1.75}
                            />
                          )}
                          <span className="font-mono text-[13.5px] font-semibold text-foreground break-all">
                            {stdData.standard.code}
                          </span>
                          <Badge
                            variant={isObsoleteStatus(stdData.standard.status) ? 'rose' : 'emerald'}
                          >
                            {isObsoleteStatus(stdData.standard.status) ? '废止' : '现行有效'}
                          </Badge>
                          {stdData.standard.category ? (
                            <Badge variant="muted">
                              {cleanDisplayText(stdData.standard.category)}
                            </Badge>
                          ) : null}
                        </div>
                        {stdData.standard.effective_date ? (
                          <span className="text-[11px] font-mono tabular-nums text-muted-foreground shrink-0">
                            实施日期：{stdData.standard.effective_date}
                          </span>
                        ) : null}
                      </div>
                      <div className="p-4 space-y-3">
                        <p className="text-[13.5px] font-medium text-foreground leading-snug break-words">
                          {stdData.standard.title}
                        </p>
                        {stdData.standard.summary ? (
                          <div className="rounded-md border border-border/80 bg-muted/50 px-3.5 py-2.5 text-xs leading-relaxed text-foreground/85 break-words whitespace-pre-wrap">
                            {stdData.standard.summary}
                          </div>
                        ) : null}
                      </div>
                    </section>
                  ) : null}

                  {/* 2. GBZ 2.1 / 2.2 职业接触限值表 */}
                  {stdData?.oel_matches && stdData.oel_matches.length > 0 ? (
                    <section className="space-y-2">
                      <div className="flex items-center justify-between gap-2">
                        <h3 className="text-xs font-semibold text-foreground">
                          GBZ 2.1 / 2.2 职业接触限值（OEL）
                        </h3>
                        <Badge variant="muted" className="tabular-nums">
                          {stdData.oel_matches.length} 条匹配
                        </Badge>
                      </div>
                      <div className="table-scroll-shadow overflow-x-auto rounded-md border border-border">
                        <Table className="text-xs">
                          <TableHeader className="bg-muted/60 sticky top-0 z-10">
                            <TableRow className="border-border hover:bg-transparent">
                              <TableHead className="h-8 px-2.5 whitespace-nowrap font-semibold text-muted-foreground">
                                危害因素
                              </TableHead>
                              <TableHead className="h-8 px-2.5 whitespace-nowrap font-semibold text-muted-foreground">
                                CAS
                              </TableHead>
                              <TableHead className="h-8 px-2.5 whitespace-nowrap font-semibold text-muted-foreground text-right">
                                MAC
                              </TableHead>
                              <TableHead className="h-8 px-2.5 whitespace-nowrap font-semibold text-muted-foreground text-right">
                                PC-TWA
                              </TableHead>
                              <TableHead className="h-8 px-2.5 whitespace-nowrap font-semibold text-muted-foreground text-right">
                                PC-STEL
                              </TableHead>
                              <TableHead className="h-8 px-2.5 whitespace-nowrap font-semibold text-muted-foreground">
                                临界不良健康效应
                              </TableHead>
                            </TableRow>
                          </TableHeader>
                          <TableBody>
                            {stdData.oel_matches.map((row, idx) => (
                              <TableRow
                                key={`${row.name}-${row.cas || idx}`}
                                className="border-border/60"
                              >
                                <TableCell className="py-2 px-2.5 font-medium text-foreground whitespace-nowrap">
                                  {row.name}
                                  {row.remark ? (
                                    <span className="ml-1.5 text-[11px] font-normal text-muted-foreground">
                                      ({row.remark})
                                    </span>
                                  ) : null}
                                </TableCell>
                                <TableCell className="py-2 px-2.5 font-mono tabular-nums text-muted-foreground whitespace-nowrap">
                                  {row.cas || '—'}
                                </TableCell>
                                <TableCell className="py-2 px-2.5 font-mono tabular-nums text-right text-foreground/90 whitespace-nowrap">
                                  {row.mac || '—'}
                                </TableCell>
                                <TableCell className="py-2 px-2.5 font-mono tabular-nums text-right text-foreground/90 whitespace-nowrap">
                                  {row.pc_twa || '—'}
                                </TableCell>
                                <TableCell className="py-2 px-2.5 font-mono tabular-nums text-right text-foreground/90 whitespace-nowrap">
                                  {row.pc_stel || '—'}
                                </TableCell>
                                <TableCell className="py-2 px-2.5 text-muted-foreground min-w-[150px] break-words">
                                  {row.critical_effect || '—'}
                                </TableCell>
                              </TableRow>
                            ))}
                          </TableBody>
                        </Table>
                      </div>
                    </section>
                  ) : null}

                  {/* 3. GBZ 188—2025 职业健康监护规范卡片 */}
                  {stdData?.surveillance ? (
                    <section className="rounded-lg border border-border bg-card overflow-hidden">
                      <div className="px-4 py-2.5 border-b border-border/60 bg-muted/40 flex items-center justify-between gap-2">
                        <div className="flex items-center gap-2 min-w-0">
                          <Stethoscope
                            className="h-3.5 w-3.5 text-blue-600 dark:text-blue-400 shrink-0"
                            strokeWidth={1.75}
                          />
                          <h3 className="text-xs font-semibold text-foreground truncate">
                            GBZ 188—2025 职业健康监护规范
                          </h3>
                        </div>
                        <Badge variant="ink" className="shrink-0">
                          {stdData.surveillance.hazard_name}
                        </Badge>
                      </div>
                      <dl className="divide-y divide-border/60 text-xs">
                        <div className="px-4 py-2.5 grid grid-cols-[104px_minmax(0,1fr)] gap-3">
                          <dt className="text-muted-foreground font-medium">体检周期</dt>
                          <dd className="text-foreground font-medium tabular-nums break-words whitespace-pre-wrap">
                            {stdData.surveillance.cycle || '按 GBZ 188—2025 规定执行'}
                          </dd>
                        </div>
                        <div className="px-4 py-2.5 grid grid-cols-[104px_minmax(0,1fr)] gap-3">
                          <dt className="text-muted-foreground font-medium">上岗前检查项目</dt>
                          <dd className="text-foreground/90 leading-relaxed break-words whitespace-pre-wrap">
                            {stdData.surveillance.pre_job_items || '—'}
                          </dd>
                        </div>
                        <div className="px-4 py-2.5 grid grid-cols-[104px_minmax(0,1fr)] gap-3">
                          <dt className="text-muted-foreground font-medium">在岗期间必检项目</dt>
                          <dd className="text-foreground/90 leading-relaxed break-words whitespace-pre-wrap">
                            {stdData.surveillance.on_job_items || '—'}
                          </dd>
                        </div>
                        <div className="px-4 py-2.5 grid grid-cols-[104px_minmax(0,1fr)] gap-3 bg-amber-50/40 dark:bg-amber-950/30">
                          <dt className="text-amber-800 dark:text-amber-300 font-medium">
                            职业禁忌证
                          </dt>
                          <dd className="text-foreground/90 leading-relaxed break-words whitespace-pre-wrap">
                            {stdData.surveillance.contraindications || '—'}
                          </dd>
                        </div>
                      </dl>
                    </section>
                  ) : null}
                </>
              )}
            </TabsContent>

            {projectId ? (
              <TabsContent value="evidence" className="m-0 px-5 py-4 space-y-3">
                <div className="flex items-center justify-between gap-2">
                  <div className="flex items-center gap-2 text-xs text-muted-foreground">
                    <span>当前范围：</span>
                    <Badge variant="muted" className="font-mono">
                      {!scopeAllSections && sectionCode
                        ? `§ ${sectionCode} 相关原件凭证`
                        : '全项目原件台账'}
                    </Badge>
                  </div>
                  {sectionCode ? (
                    <Button
                      variant="ghost"
                      size="xs"
                      onClick={() => setScopeAllSections((prev) => !prev)}
                    >
                      {scopeAllSections ? `仅看 §${sectionCode}` : '查看全项目凭证'}
                    </Button>
                  ) : null}
                </div>

                {evLoading ? (
                  <div className="space-y-2.5">
                    <Skeleton className="h-16 w-full" />
                    <Skeleton className="h-16 w-full" />
                    <Skeleton className="h-16 w-full" />
                  </div>
                ) : evError ? (
                  <div className="rounded-lg border border-rose-200 dark:border-rose-800/60 bg-rose-50/70 dark:bg-rose-950/35 p-3.5 text-xs text-rose-800 dark:text-rose-200 flex items-center justify-between gap-2">
                    <span className="break-words">{evError}</span>
                    <Button
                      variant="outline"
                      size="xs"
                      onClick={() =>
                        void fetchEvidence(
                          projectId,
                          scopeAllSections ? undefined : sectionCode || undefined,
                        )
                      }
                      className="shrink-0"
                    >
                      重试
                    </Button>
                  </div>
                ) : !evData || evData.items.length === 0 ? (
                  <div className="rounded-lg border border-border bg-muted/40 p-6 text-center text-xs text-muted-foreground">
                    暂无匹配的原始文件溯源条目。
                  </div>
                ) : (
                  <div className="rounded-lg border border-border divide-y divide-border/60 bg-card">
                    {evData.items.map((item, idx) => (
                      <div key={`${item.field_label}-${idx}`} className="p-3.5 space-y-1.5">
                        <div className="flex flex-wrap items-center justify-between gap-2">
                          <span className="text-xs font-medium text-foreground/85">
                            {item.field_label}
                          </span>
                          <div className="flex items-center gap-1.5">
                            {onOpenSourcePreview ? (
                              <button
                                type="button"
                                onClick={() => {
                                  onClose();
                                  onOpenSourcePreview({
                                    docId: item.doc_id,
                                    fileName: item.doc_name,
                                    page: item.page,
                                    tableIndex: item.table_index,
                                    rowIndex: item.row_index,
                                    quote: item.quote_snippet || item.display_value,
                                    title: item.field_label,
                                  });
                                }}
                                className="inline-flex items-center gap-1.5 rounded border border-border bg-card px-2 py-0.5 text-[11px] text-foreground/85 hover:border-blue-400/70 hover:bg-blue-50/50 dark:hover:bg-blue-950/40 hover:text-blue-700 dark:hover:text-blue-300 transition-colors cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
                              >
                                <span className="truncate max-w-[180px]">
                                  {cleanDisplayText(item.doc_name)}
                                </span>
                                <span className="font-mono text-[10.5px] text-blue-700 dark:text-blue-400">
                                  {item.locator}
                                </span>
                              </button>
                            ) : (
                              <>
                                <span className="text-[11px] text-muted-foreground">
                                  {cleanDisplayText(item.doc_name)}
                                </span>
                                <Badge variant="ink" className="font-mono text-[10.5px]">
                                  {item.locator}
                                </Badge>
                              </>
                            )}
                          </div>
                        </div>
                        <p className="text-[13px] font-medium text-foreground tabular-nums break-words">
                          {item.display_value}
                        </p>
                        {item.quote_snippet ? (
                          <blockquote
                            className={cn(
                              'border-l-2 border-blue-300 dark:border-blue-700 bg-muted/50 pl-2.5 pr-2 py-1.5',
                              'text-[11.5px] leading-relaxed text-muted-foreground rounded-r break-words whitespace-pre-wrap',
                            )}
                          >
                            {item.quote_snippet}
                          </blockquote>
                        ) : null}
                      </div>
                    ))}
                  </div>
                )}
              </TabsContent>
            ) : null}
          </div>
        </Tabs>

        <div className="shrink-0 px-5 py-2.5 border-t border-border bg-muted/40 flex items-center justify-between gap-3">
          <div className="flex items-center gap-1.5 text-[11px] text-muted-foreground min-w-0">
            <Database
              className="h-3.5 w-3.5 text-muted-foreground shrink-0"
              strokeWidth={1.75}
            />
            <span className="truncate">数据实时取自 standards_kb.sqlite 只读权威标准库</span>
          </div>
          <Button variant="outline" size="xs" onClick={onClose} className="shrink-0">
            关闭
          </Button>
        </div>
      </DialogContent>
    </Dialog>
  );
}
