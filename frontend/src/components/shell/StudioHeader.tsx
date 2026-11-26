import {
  Blocks,
  Check,
  ChevronDown,
  Plus,
  Search,
  ShieldCheck,
  Table2,
} from 'lucide-react';
import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from '@/components/ui/dropdown-menu';
import {
  Tooltip,
  TooltipContent,
  TooltipTrigger,
} from '@/components/ui/tooltip';
import { ThemeToggle } from '@/design-system/theme';
import { cn } from '@/lib/utils';
import type { StudioHeaderProps } from '@/types/props';
import type { GateStatus, StageKey, StepStatusKind } from '@/types/workbench';

const STAGES: Array<{ key: StageKey; label: string; shortcut: string }> = [
  { key: '01', label: '01 收资裁决', shortcut: 'Alt+1' },
  { key: '02', label: '02 方案契约', shortcut: 'Alt+2' },
  { key: '03', label: '03 纸面精修', shortcut: 'Alt+3' },
  { key: '04', label: '04 终审交付', shortcut: 'Alt+4' },
];

function gateDotClass(status?: GateStatus): string {
  switch (status) {
    case 'approved':
      return 'bg-emerald-500';
    case 'stale':
      return 'bg-amber-500';
    case 'blocked':
      return 'bg-rose-500';
    default:
      return 'bg-zinc-300 dark:bg-zinc-600';
  }
}

function gateStatusLabel(status?: GateStatus): string {
  switch (status) {
    case 'approved':
      return '已签认';
    case 'stale':
      return '待复核更新';
    case 'blocked':
      return '存在阻断项';
    default:
      return '待处理';
  }
}

function stepDotClass(status?: StepStatusKind): string {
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

export function StudioHeader({
  projects,
  activeProjectId,
  summary,
  activeStage,
  dirtyByStage,
  onSelectProject,
  onSelectStage,
  onOpenUpload,
  onOpenCommandPalette,
  onOpenLedger,
  onOpenShowcase,
}: StudioHeaderProps) {
  const activeProject = projects.find((p) => p.project_id === activeProjectId) ?? null;
  const projectDisplayName =
    summary?.project_title || activeProject?.project_title || '选择评价项目';

  const g1 = summary?.gate1;
  const unresolvedConflicts = g1 ? g1.conflicts.filter((c) => !c.resolved).length : 0;
  const unconfirmedOcr = g1 ? g1.ocr_checks.filter((c) => !c.confirmed).length : 0;
  const blockedGaps = g1
    ? g1.gap_decisions.filter((g) => g.policy === 'block_company').length
    : 0;
  const stage1UnresolvedCount = !g1
    ? 0
    : g1.status === 'approved'
      ? blockedGaps
      : unresolvedConflicts + unconfirmedOcr + blockedGaps;

  const authoringStep = summary?.steps.find((s) => s.key === 'S7_authoring');

  function getStageIndicator(stage: StageKey): { dotClass: string; statusText: string } {
    if (!summary) {
      return { dotClass: 'bg-zinc-300 dark:bg-zinc-600', statusText: '未加载项目' };
    }
    if (stage === '01') {
      return {
        dotClass: gateDotClass(summary.gate1.status),
        statusText: gateStatusLabel(summary.gate1.status),
      };
    }
    if (stage === '02') {
      return {
        dotClass: gateDotClass(summary.gate2.status),
        statusText: gateStatusLabel(summary.gate2.status),
      };
    }
    if (stage === '03') {
      return {
        dotClass: stepDotClass(authoringStep?.status),
        statusText: authoringStep?.status_label || '待撰写',
      };
    }
    return {
      dotClass: gateDotClass(summary.gate3.status),
      statusText: gateStatusLabel(summary.gate3.status),
    };
  }

  return (
    <header className="fixed top-0 inset-x-0 h-12 border-b border-border bg-card/95 backdrop-blur supports-[backdrop-filter]:bg-card/85 z-40 px-4 grid grid-cols-[1fr_auto_1fr] items-center gap-3">
      {/* Left: Brand Emblem + Project Switcher + Upload */}
      <div className="flex items-center gap-2 min-w-0">
        <Tooltip>
          <TooltipTrigger asChild>
            <div
              className="w-[26px] h-[26px] shrink-0 rounded-md bg-foreground text-background flex items-center justify-center shadow-xs select-none"
              aria-label="EHS 职业卫生评价工作台"
            >
              <ShieldCheck className="w-3.5 h-3.5" strokeWidth={1.75} />
            </div>
          </TooltipTrigger>
          <TooltipContent side="bottom" align="start" className="text-xs">
            EHS 职业病危害预评价工作台 · GBZ/T 196—2025
          </TooltipContent>
        </Tooltip>

        <DropdownMenu>
          <DropdownMenuTrigger asChild>
            <button
              type="button"
              className="max-w-[clamp(140px,18vw,240px)] min-w-0 inline-flex items-center justify-between gap-1.5 h-7 px-2 rounded-md border border-transparent hover:border-border hover:bg-accent text-xs font-medium text-foreground transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-1"
              aria-label="切换评价项目"
            >
              <span className="truncate">{projectDisplayName}</span>
              <ChevronDown
                className="w-3.5 h-3.5 shrink-0 text-muted-foreground"
                strokeWidth={1.75}
              />
            </button>
          </DropdownMenuTrigger>
          <DropdownMenuContent align="start" className="w-[348px] p-1">
            <DropdownMenuLabel className="flex items-center justify-between text-[11px] font-medium text-muted-foreground px-2 py-1.5">
              <span>评价项目工作区</span>
              <span className="tabular-nums">{projects.length} 项</span>
            </DropdownMenuLabel>
            <DropdownMenuSeparator />
            {projects.length === 0 ? (
              <div className="px-2.5 py-4 text-center text-xs text-muted-foreground">
                暂无已建档项目，点击右侧“上传”创建
              </div>
            ) : (
              projects.map((p) => {
                const isSelected = p.project_id === activeProjectId;
                return (
                  <DropdownMenuItem
                    key={p.project_id}
                    onSelect={() => onSelectProject(p.project_id)}
                    className={cn(
                      'flex flex-col items-stretch gap-1 px-2 py-2 cursor-pointer rounded-md',
                      isSelected && 'bg-accent',
                    )}
                  >
                    <div className="flex items-center gap-1.5 min-w-0">
                      <Check
                        className={cn(
                          'w-3.5 h-3.5 shrink-0 text-blue-600 dark:text-blue-400',
                          isSelected ? 'opacity-100' : 'opacity-0',
                        )}
                        strokeWidth={2}
                      />
                      <span className="truncate text-xs font-medium text-foreground flex-1">
                        {p.project_title}
                      </span>
                      <Badge
                        variant="muted"
                        className="text-[10px] px-1.5 py-0 h-4 shrink-0 font-normal"
                      >
                        {p.project_nature}
                      </Badge>
                    </div>
                    <div className="pl-5 flex items-center justify-between gap-2 text-[11px] text-muted-foreground">
                      <div className="flex items-center gap-2 min-w-0">
                        <span
                          className="inline-flex items-center gap-1 shrink-0"
                          title={`闸口① ${gateStatusLabel(p.gate1_status)} / 闸口② ${gateStatusLabel(p.gate2_status)} / 闸口③ ${gateStatusLabel(p.gate3_status)}`}
                        >
                          <span
                            className={cn('w-1.5 h-1.5 rounded-full', gateDotClass(p.gate1_status))}
                          />
                          <span
                            className={cn('w-1.5 h-1.5 rounded-full', gateDotClass(p.gate2_status))}
                          />
                          <span
                            className={cn('w-1.5 h-1.5 rounded-full', gateDotClass(p.gate3_status))}
                          />
                        </span>
                        <span className="truncate">{p.company_name}</span>
                      </div>
                      <span className="shrink-0 font-mono text-[10px] tabular-nums text-muted-foreground">
                        {p.generated_progress}
                      </span>
                    </div>
                  </DropdownMenuItem>
                );
              })
            )}
          </DropdownMenuContent>
        </DropdownMenu>

        <Button
          type="button"
          variant="outline"
          size="xs"
          onClick={onOpenUpload}
          className="shrink-0 gap-1"
        >
          <Plus className="w-3.5 h-3.5" strokeWidth={1.75} />
          <span>上传</span>
        </Button>
      </div>

      {/* Center: 4-Stage Segmented Control */}
      <nav
        role="tablist"
        aria-label="职业卫生评价工作流阶段"
        className="inline-flex items-center rounded-md bg-muted/80 p-0.5 border border-border/80"
      >
        {STAGES.map((st) => {
          const isActive = activeStage === st.key;
          const indicator = getStageIndicator(st.key);
          const showUnresolved = st.key === '01' && stage1UnresolvedCount > 0;
          const isDirty = Boolean(dirtyByStage?.[st.key]);
          return (
            <Tooltip key={st.key}>
              <TooltipTrigger asChild>
                <button
                  type="button"
                  role="tab"
                  aria-selected={isActive}
                  onClick={() => onSelectStage(st.key)}
                  className={cn(
                    'inline-flex items-center gap-1.5 h-7 px-2.5 rounded-[5px] text-xs font-medium whitespace-nowrap transition-all focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-1',
                    isActive
                      ? 'bg-card text-foreground shadow-sm'
                      : 'text-muted-foreground hover:text-foreground',
                  )}
                >
                  <span
                    className={cn('w-1.5 h-1.5 rounded-full shrink-0', indicator.dotClass)}
                    aria-hidden="true"
                  />
                  <span>{st.label}</span>
                  {isDirty && (
                    <span
                      className="w-1.5 h-1.5 rounded-full bg-amber-500 ring-2 ring-amber-200/90 dark:ring-amber-900/80 shrink-0"
                      aria-label="有未提交的本地修改"
                    />
                  )}
                  {showUnresolved && (
                    <span
                      className={cn(
                        'inline-flex items-center justify-center min-w-[16px] h-4 px-1 rounded text-[10px] font-medium tabular-nums',
                        blockedGaps > 0
                          ? 'bg-rose-100 text-rose-700 dark:bg-rose-950/70 dark:text-rose-300'
                          : 'bg-amber-100 text-amber-800 dark:bg-amber-950/70 dark:text-amber-300',
                      )}
                    >
                      {stage1UnresolvedCount}
                    </span>
                  )}
                </button>
              </TooltipTrigger>
              <TooltipContent side="bottom" className="flex items-center gap-2 text-xs">
                <span>
                  {st.label} · {indicator.statusText}
                </span>
                {isDirty && (
                  <span className="inline-flex items-center gap-1 text-amber-400 font-medium">
                    <span className="w-1.5 h-1.5 rounded-full bg-amber-400" aria-hidden="true" />
                    有未提交的本地修改
                  </span>
                )}
                <kbd className="rounded border border-zinc-700 bg-zinc-800 px-1 py-0 text-[10px] font-mono text-zinc-200">
                  {st.shortcut}
                </kbd>
              </TooltipContent>
            </Tooltip>
          );
        })}
      </nav>

      {/* Right: Command Palette + Design System Showcase + Animated ThemeToggle + Engineering Ledger */}
      <div className="flex items-center justify-end gap-1.5 min-w-0">
        <button
          type="button"
          onClick={onOpenCommandPalette}
          className="inline-flex items-center gap-1.5 h-7 px-2.5 rounded-md border border-border bg-muted/60 text-xs text-muted-foreground hover:text-foreground hover:bg-accent transition-colors shrink-0 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-1"
          aria-label="打开全局快速跳转面板"
        >
          <Search className="w-3.5 h-3.5 shrink-0" strokeWidth={1.75} />
          <span className="hidden lg:inline">快速跳转</span>
          <kbd className="ml-0.5 inline-flex items-center rounded border border-border bg-card px-1 py-0 text-[10px] font-mono text-muted-foreground">
            ⌘K
          </kbd>
        </button>

        <Tooltip>
          <TooltipTrigger asChild>
            <Button
              type="button"
              variant="outline"
              size="xs"
              onClick={() => onOpenShowcase?.()}
              className="shrink-0 gap-1.5 px-2"
              aria-label="打开 EHS 统一组件库规范"
            >
              <Blocks className="w-3.5 h-3.5 text-muted-foreground" strokeWidth={1.75} />
              <span className="hidden xl:inline">组件库</span>
            </Button>
          </TooltipTrigger>
          <TooltipContent side="bottom" className="text-xs">
            EHS 统一组件库规范
          </TooltipContent>
        </Tooltip>

        <ThemeToggle className="shrink-0" />

        <Button
          type="button"
          variant="outline"
          size="xs"
          onClick={onOpenLedger}
          className="shrink-0 gap-1.5"
        >
          <Table2 className="w-3.5 h-3.5 text-muted-foreground" strokeWidth={1.75} />
          <span>工程台账</span>
        </Button>
      </div>
    </header>
  );
}
