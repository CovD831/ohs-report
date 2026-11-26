import { useState } from 'react';
import {
  Activity,
  ArrowUpRight,
  Building2,
  ClipboardList,
  Cog,
  FileSearch,
  FlaskConical,
  MapPin,
  Users,
  Wallet,
} from 'lucide-react';
import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import {
  Sheet,
  SheetContent,
  SheetDescription,
  SheetHeader,
  SheetTitle,
} from '@/components/ui/sheet';
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from '@/components/ui/table';
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/tabs';
import { cleanDisplayText, cn } from '@/lib/utils';
import type { LedgerSheetProps } from '@/types/props';
import type { StageKey, StepStatusKind, WorkflowStepStatus } from '@/types/workbench';

interface MaterialRow {
  material_name?: string;
  state?: string;
  annual_usage?: string;
  max_storage?: string;
  cas?: string;
}

interface EquipmentRow {
  unit?: string;
  equipment_name?: string;
  spec?: string;
  quantity?: number | string;
  source?: string;
}

interface WorkforcePostRow {
  unit?: string;
  post_name?: string;
  headcount?: number | string;
  shift?: string;
}

interface MonitoringRow {
  hazard_name?: string;
  count?: number | string;
  result?: string;
  oel?: string;
  conclusion?: string;
}

interface HealthExamRow {
  source?: string;
  name?: string;
  count?: number | string;
  conclusion?: string;
}

function asArray<T>(val: unknown): T[] {
  return Array.isArray(val) ? (val as T[]) : [];
}

function stepBadgeVariant(
  status: StepStatusKind,
): 'emerald' | 'amber' | 'rose' | 'muted' {
  switch (status) {
    case 'done':
      return 'emerald';
    case 'action_required':
      return 'amber';
    case 'blocked_company':
    case 'audit_gap':
      return 'rose';
    default:
      return 'muted';
  }
}

function stepDotClass(status: StepStatusKind): string {
  switch (status) {
    case 'done':
      return 'bg-emerald-500';
    case 'action_required':
      return 'bg-amber-500';
    case 'blocked_company':
    case 'audit_gap':
      return 'bg-rose-500';
    default:
      return 'bg-zinc-300 dark:bg-zinc-600';
  }
}

function conclusionVariant(text?: string): 'rose' | 'emerald' | 'muted' {
  if (!text) return 'muted';
  if (text.includes('超标') || text.includes('不符合')) return 'rose';
  if (text.includes('符合') || text.includes('达标') || text.includes('未检出')) return 'emerald';
  return 'muted';
}

export function LedgerSheet({
  open,
  onOpenChange,
  summary,
  onNavigateStage,
  onOpenSourcePreview,
}: LedgerSheetProps) {
  const [activeTab, setActiveTab] = useState('materials');

  const lp = summary?.ledger_preview ?? {};
  const materials = asArray<MaterialRow>(lp.materials);
  const equipment = asArray<EquipmentRow>(lp.equipment);
  const workforcePosts = asArray<WorkforcePostRow>(lp.workforce_posts);
  const monitoring = asArray<MonitoringRow>(lp.monitoring_summary);
  const healthExams = asArray<HealthExamRow>(lp.health_exams);
  const steps = summary?.steps ?? [];
  const reviewRecords = summary?.review_records ?? [];

  function handleStepJump(step: WorkflowStepStatus) {
    const view = step.target_view;
    const stageMap: Record<string, StageKey> = {
      gate1: '01',
      gate2: '02',
      workbench: '03',
      gate3: '04',
    };
    if (view in stageMap) {
      onNavigateStage(stageMap[view]);
      onOpenChange(false);
      return;
    }
    if (view === 'ledger') {
      setActiveTab(step.key === 'S5_analogy' ? 'monitoring' : 'materials');
    }
  }

  return (
    <Sheet open={open} onOpenChange={onOpenChange}>
      <SheetContent
        side="right"
        className="sm:max-w-[640px] w-full p-0 flex flex-col gap-0 bg-background text-foreground"
      >
        <SheetHeader className="px-5 py-4 border-b border-border bg-card shrink-0 text-left space-y-0">
          <div className="flex items-start justify-between gap-2 pr-7">
            <div className="min-w-0">
              <SheetTitle className="text-sm font-semibold text-foreground">
                工程底座台账与 8 步人机协同 SOP
              </SheetTitle>
              <SheetDescription className="text-xs text-muted-foreground mt-0.5 truncate">
                {summary?.project_title || '尚未选择评价项目'}
              </SheetDescription>
            </div>
            {summary && summary.gate1.sniffed_files.length > 0 ? (
              <Button
                type="button"
                variant="outline"
                size="xs"
                className="shrink-0 text-blue-700 dark:text-blue-300 border-blue-200 dark:border-blue-800/70 hover:bg-blue-50/60 dark:hover:bg-blue-950/40"
                onClick={() => {
                  const first = summary.gate1.sniffed_files[0];
                  onOpenChange(false);
                  onOpenSourcePreview({
                    docId: first.doc_id,
                    fileName: first.source_file_name || first.file_name,
                    page: first.page || 1,
                    title: '项目原始收资原件',
                  });
                }}
              >
                <FileSearch className="w-3.5 h-3.5" strokeWidth={1.75} />
                直览原始收资 ({summary.gate1.sniffed_files.length})
              </Button>
            ) : null}
          </div>

          {summary && (
            <div className="mt-3 grid grid-cols-2 gap-x-4 gap-y-2 rounded-md border border-border/80 bg-muted/50 px-3 py-2.5 text-xs">
              <div className="flex items-center gap-1.5 min-w-0">
                <Building2
                  className="w-3.5 h-3.5 shrink-0 text-muted-foreground"
                  strokeWidth={1.75}
                />
                <span className="text-muted-foreground shrink-0">建设单位</span>
                <span className="truncate font-medium text-foreground">
                  {summary.company_name}
                </span>
              </div>
              <div className="flex items-center gap-1.5 min-w-0">
                <MapPin
                  className="w-3.5 h-3.5 shrink-0 text-muted-foreground"
                  strokeWidth={1.75}
                />
                <span className="text-muted-foreground shrink-0">建设地点</span>
                <span className="truncate font-medium text-foreground">
                  {summary.plant_location}
                </span>
              </div>
              <div className="flex items-center gap-1.5 min-w-0">
                <Wallet
                  className="w-3.5 h-3.5 shrink-0 text-muted-foreground"
                  strokeWidth={1.75}
                />
                <span className="text-muted-foreground shrink-0">项目总投资</span>
                <span className="truncate font-medium text-foreground tabular-nums">
                  {summary.total_investment_display}
                </span>
              </div>
              <div className="flex items-center gap-1.5 min-w-0">
                <Users
                  className="w-3.5 h-3.5 shrink-0 text-muted-foreground"
                  strokeWidth={1.75}
                />
                <span className="text-muted-foreground shrink-0">劳动定员</span>
                <span className="truncate font-medium text-foreground tabular-nums">
                  {summary.headcount_display}
                </span>
              </div>
            </div>
          )}
        </SheetHeader>

        <Tabs
          value={activeTab}
          onValueChange={setActiveTab}
          className="flex-1 min-h-0 flex flex-col"
        >
          <div className="px-5 py-2.5 border-b border-border bg-card shrink-0">
            <TabsList className="w-full grid grid-cols-4 h-8">
              <TabsTrigger value="materials" className="text-xs gap-1 px-2">
                <FlaskConical className="w-3.5 h-3.5 hidden sm:inline" strokeWidth={1.75} />
                <span>原辅料台账</span>
                <span className="text-[10px] text-muted-foreground tabular-nums">
                  {materials.length}
                </span>
              </TabsTrigger>
              <TabsTrigger value="equipment" className="text-xs gap-1 px-2">
                <Cog className="w-3.5 h-3.5 hidden sm:inline" strokeWidth={1.75} />
                <span>主要生产设备</span>
                <span className="text-[10px] text-muted-foreground tabular-nums">
                  {equipment.length}
                </span>
              </TabsTrigger>
              <TabsTrigger value="monitoring" className="text-xs gap-1 px-2">
                <Activity className="w-3.5 h-3.5 hidden sm:inline" strokeWidth={1.75} />
                <span>类比/现场检测</span>
                <span className="text-[10px] text-muted-foreground tabular-nums">
                  {monitoring.length}
                </span>
              </TabsTrigger>
              <TabsTrigger value="sop" className="text-xs gap-1 px-2">
                <ClipboardList className="w-3.5 h-3.5 hidden sm:inline" strokeWidth={1.75} />
                <span>8步SOP留痕</span>
              </TabsTrigger>
            </TabsList>
          </div>

          <div className="flex-1 min-h-0 overflow-y-auto overscroll-contain">
            <div className="p-5">
              {/* Materials Tab */}
              <TabsContent value="materials" className="mt-0 space-y-4">
                <div className="rounded-lg border border-border bg-card overflow-hidden">
                  <div className="table-scroll-shadow overflow-x-auto">
                    <Table>
                      <TableHeader className="bg-muted/60 sticky top-0 z-10">
                        <TableRow>
                          <TableHead className="text-xs">原辅材料名称</TableHead>
                          <TableHead className="text-xs w-16">物态</TableHead>
                          <TableHead className="text-xs text-right">年用量</TableHead>
                          <TableHead className="text-xs text-right">最大储量</TableHead>
                          <TableHead className="text-xs">CAS 号</TableHead>
                        </TableRow>
                      </TableHeader>
                      <TableBody>
                        {materials.length === 0 ? (
                          <TableRow>
                            <TableCell
                              colSpan={5}
                              className="py-8 text-center text-xs text-muted-foreground"
                            >
                              暂无已解析的原辅料记录
                            </TableCell>
                          </TableRow>
                        ) : (
                          materials.map((m, idx) => (
                            <TableRow key={`${m.material_name}-${idx}`}>
                              <TableCell className="text-xs font-medium text-foreground">
                                {cleanDisplayText(m.material_name)}
                              </TableCell>
                              <TableCell className="text-xs text-muted-foreground">
                                {cleanDisplayText(m.state)}
                              </TableCell>
                              <TableCell className="text-xs text-right tabular-nums text-foreground/85">
                                {m.annual_usage || '—'}
                              </TableCell>
                              <TableCell className="text-xs text-right tabular-nums text-foreground/85">
                                {m.max_storage || '—'}
                              </TableCell>
                              <TableCell className="text-xs font-mono tabular-nums text-muted-foreground">
                                {m.cas || '—'}
                              </TableCell>
                            </TableRow>
                          ))
                        )}
                      </TableBody>
                    </Table>
                  </div>
                </div>
              </TabsContent>

              {/* Equipment & Workforce Tab */}
              <TabsContent value="equipment" className="mt-0 space-y-4">
                <div className="rounded-lg border border-border bg-card overflow-hidden">
                  <div className="table-scroll-shadow overflow-x-auto">
                    <Table>
                      <TableHeader className="bg-muted/60 sticky top-0 z-10">
                        <TableRow>
                          <TableHead className="text-xs">车间/单元</TableHead>
                          <TableHead className="text-xs">设备名称</TableHead>
                          <TableHead className="text-xs">规格型号</TableHead>
                          <TableHead className="text-xs text-right w-16">数量</TableHead>
                          <TableHead className="text-xs w-20">属性</TableHead>
                        </TableRow>
                      </TableHeader>
                      <TableBody>
                        {equipment.length === 0 ? (
                          <TableRow>
                            <TableCell
                              colSpan={5}
                              className="py-8 text-center text-xs text-muted-foreground"
                            >
                              暂无已解析的主要生产设备记录
                            </TableCell>
                          </TableRow>
                        ) : (
                          equipment.map((eq, idx) => (
                            <TableRow key={`${eq.equipment_name}-${idx}`}>
                              <TableCell className="text-xs text-muted-foreground">
                                {cleanDisplayText(eq.unit)}
                              </TableCell>
                              <TableCell className="text-xs font-medium text-foreground">
                                {cleanDisplayText(eq.equipment_name)}
                              </TableCell>
                              <TableCell className="text-xs text-muted-foreground font-mono">
                                {eq.spec || '—'}
                              </TableCell>
                              <TableCell className="text-xs text-right tabular-nums text-foreground">
                                {eq.quantity ?? '—'}
                              </TableCell>
                              <TableCell className="text-xs">
                                <Badge variant="muted" className="text-[10px] font-normal">
                                  {cleanDisplayText(eq.source)}
                                </Badge>
                              </TableCell>
                            </TableRow>
                          ))
                        )}
                      </TableBody>
                    </Table>
                  </div>
                </div>

                {workforcePosts.length > 0 && (
                  <div className="space-y-2">
                    <h4 className="text-xs font-medium text-muted-foreground px-0.5">
                      作业岗位与定员明细（{workforcePosts.length} 岗）
                    </h4>
                    <div className="rounded-lg border border-border bg-card overflow-hidden">
                      <div className="table-scroll-shadow overflow-x-auto">
                        <Table>
                          <TableHeader className="bg-muted/60 sticky top-0 z-10">
                            <TableRow>
                              <TableHead className="text-xs">部门/车间</TableHead>
                              <TableHead className="text-xs">作业岗位</TableHead>
                              <TableHead className="text-xs text-right w-16">定员</TableHead>
                              <TableHead className="text-xs">工作班制</TableHead>
                            </TableRow>
                          </TableHeader>
                          <TableBody>
                            {workforcePosts.map((p, idx) => (
                              <TableRow key={`${p.post_name}-${idx}`}>
                                <TableCell className="text-xs text-muted-foreground">
                                  {cleanDisplayText(p.unit)}
                                </TableCell>
                                <TableCell className="text-xs font-medium text-foreground">
                                  {cleanDisplayText(p.post_name)}
                                </TableCell>
                                <TableCell className="text-xs text-right tabular-nums text-foreground">
                                  {p.headcount ?? '—'}
                                </TableCell>
                                <TableCell className="text-xs text-muted-foreground">
                                  {cleanDisplayText(p.shift)}
                                </TableCell>
                              </TableRow>
                            ))}
                          </TableBody>
                        </Table>
                      </div>
                    </div>
                  </div>
                )}
              </TabsContent>

              {/* Monitoring & Health Exams Tab */}
              <TabsContent value="monitoring" className="mt-0 space-y-4">
                <div className="rounded-lg border border-border bg-card overflow-hidden">
                  <div className="table-scroll-shadow overflow-x-auto">
                    <Table>
                      <TableHeader className="bg-muted/60 sticky top-0 z-10">
                        <TableRow>
                          <TableHead className="text-xs">危害因素</TableHead>
                          <TableHead className="text-xs text-right w-16">点数</TableHead>
                          <TableHead className="text-xs">检测结果范围</TableHead>
                          <TableHead className="text-xs">接触限值</TableHead>
                          <TableHead className="text-xs w-20">结论</TableHead>
                        </TableRow>
                      </TableHeader>
                      <TableBody>
                        {monitoring.length === 0 ? (
                          <TableRow>
                            <TableCell
                              colSpan={5}
                              className="py-8 text-center text-xs text-muted-foreground"
                            >
                              暂无类比或现场检测统计数据
                            </TableCell>
                          </TableRow>
                        ) : (
                          monitoring.map((m, idx) => (
                            <TableRow key={`${m.hazard_name}-${idx}`}>
                              <TableCell className="text-xs font-medium text-foreground">
                                {cleanDisplayText(m.hazard_name)}
                              </TableCell>
                              <TableCell className="text-xs text-right tabular-nums text-foreground/85">
                                {m.count ?? '—'}
                              </TableCell>
                              <TableCell className="text-xs font-mono tabular-nums text-foreground/85">
                                {m.result || '—'}
                              </TableCell>
                              <TableCell className="text-xs font-mono tabular-nums text-muted-foreground">
                                {m.oel || '—'}
                              </TableCell>
                              <TableCell className="text-xs">
                                <Badge
                                  variant={conclusionVariant(m.conclusion)}
                                  className="text-[10px]"
                                >
                                  {m.conclusion || '待核'}
                                </Badge>
                              </TableCell>
                            </TableRow>
                          ))
                        )}
                      </TableBody>
                    </Table>
                  </div>
                </div>

                {healthExams.length > 0 && (
                  <div className="space-y-2">
                    <h4 className="text-xs font-medium text-muted-foreground px-0.5">
                      职业健康监护体检汇总（{healthExams.length} 份）
                    </h4>
                    <div className="rounded-lg border border-border bg-card overflow-hidden">
                      <div className="table-scroll-shadow overflow-x-auto">
                        <Table>
                          <TableHeader className="bg-muted/60 sticky top-0 z-10">
                            <TableRow>
                              <TableHead className="text-xs w-24">年度/日期</TableHead>
                              <TableHead className="text-xs">体检机构</TableHead>
                              <TableHead className="text-xs text-right w-16">实检</TableHead>
                              <TableHead className="text-xs">结论摘要</TableHead>
                            </TableRow>
                          </TableHeader>
                          <TableBody>
                            {healthExams.map((ex, idx) => (
                              <TableRow key={`${ex.source}-${idx}`}>
                                <TableCell className="text-xs font-mono tabular-nums text-muted-foreground">
                                  {ex.source || '—'}
                                </TableCell>
                                <TableCell className="text-xs text-foreground">
                                  {cleanDisplayText(ex.name)}
                                </TableCell>
                                <TableCell className="text-xs text-right tabular-nums text-foreground">
                                  {ex.count ?? '—'}
                                </TableCell>
                                <TableCell className="text-xs text-muted-foreground">
                                  {ex.conclusion || '—'}
                                </TableCell>
                              </TableRow>
                            ))}
                          </TableBody>
                        </Table>
                      </div>
                    </div>
                  </div>
                )}
              </TabsContent>

              {/* 8-Step SOP & Audit Trail Tab */}
              <TabsContent value="sop" className="mt-0 space-y-5">
                <div className="space-y-2">
                  <div className="flex items-center justify-between text-xs text-muted-foreground">
                    <span>点击任意步骤即可直达对应操作阶段</span>
                    <span className="tabular-nums">共 {steps.length} 步</span>
                  </div>
                  <div className="space-y-2">
                    {steps.map((st) => (
                      <button
                        key={st.key}
                        type="button"
                        onClick={() => handleStepJump(st)}
                        className="w-full text-left rounded-lg border border-border bg-card hover:border-muted-foreground/40 hover:bg-accent/50 p-3 transition-colors flex items-start justify-between gap-3 group focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
                      >
                        <div className="flex items-start gap-2.5 min-w-0">
                          <span className="mt-0.5 inline-flex items-center justify-center w-6 h-6 rounded bg-muted border border-border/80 font-mono text-[11px] font-medium text-foreground tabular-nums shrink-0">
                            {String(st.no).padStart(2, '0')}
                          </span>
                          <div className="min-w-0">
                            <div className="flex items-center gap-2">
                              <span
                                className={cn(
                                  'w-1.5 h-1.5 rounded-full shrink-0',
                                  stepDotClass(st.status),
                                )}
                              />
                              <span className="text-xs font-semibold text-foreground">
                                {st.title}
                              </span>
                            </div>
                            <p className="text-xs text-muted-foreground mt-1 leading-relaxed">
                              {st.detail}
                            </p>
                          </div>
                        </div>
                        <div className="flex items-center gap-1.5 shrink-0">
                          <Badge variant={stepBadgeVariant(st.status)} className="text-[10px]">
                            {st.status_label}
                          </Badge>
                          <ArrowUpRight
                            className="w-3.5 h-3.5 text-muted-foreground group-hover:text-foreground transition-colors"
                            strokeWidth={1.75}
                          />
                        </div>
                      </button>
                    ))}
                  </div>
                </div>

                {reviewRecords.length > 0 && (
                  <div className="space-y-2">
                    <h4 className="text-xs font-medium text-muted-foreground px-0.5">
                      三级审签与操作留痕（最近 {reviewRecords.length} 条）
                    </h4>
                    <div className="rounded-lg border border-border bg-card divide-y divide-border/60">
                      {[...reviewRecords].reverse().map((rec, idx) => {
                        const time = String(
                          rec.timestamp || rec.created_at || rec.at || '—',
                        );
                        const actor = String(
                          rec.actor || rec.approved_by || rec.edited_by || '评价师',
                        );
                        const action = String(
                          rec.action || rec.stage || rec.event || '审签留痕',
                        );
                        const note = String(rec.note || rec.detail || rec.summary || '');
                        return (
                          <div key={idx} className="px-3.5 py-2.5 text-xs space-y-1">
                            <div className="flex items-center justify-between gap-2">
                              <div className="flex items-center gap-2 min-w-0">
                                <span className="font-medium text-foreground">{action}</span>
                                <Badge variant="muted" className="text-[10px] font-normal">
                                  {actor}
                                </Badge>
                              </div>
                              <span className="font-mono text-[11px] text-muted-foreground tabular-nums shrink-0">
                                {time}
                              </span>
                            </div>
                            {note && (
                              <p className="text-muted-foreground leading-relaxed">{note}</p>
                            )}
                          </div>
                        );
                      })}
                    </div>
                  </div>
                )}
              </TabsContent>
            </div>
          </div>
        </Tabs>
      </SheetContent>
    </Sheet>
  );
}
