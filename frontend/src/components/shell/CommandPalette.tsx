import { useMemo } from 'react';
import {
  Blocks,
  BookOpen,
  Check,
  FileText,
  FlaskConical,
  FolderKanban,
  Layers,
  Lock,
  Moon,
  Sun,
  Table2,
  Type,
  Upload,
} from 'lucide-react';
import {
  CommandDialog,
  CommandEmpty,
  CommandGroup,
  CommandInput,
  CommandItem,
  CommandList,
  CommandSeparator,
  CommandShortcut,
} from '@/components/ui/command';
import { useTheme } from '@/design-system/theme';
import { cn } from '@/lib/utils';
import type { CommandPaletteProps } from '@/types/props';
import type { HazardChipItem, StageKey } from '@/types/workbench';

const WORKFLOW_STAGES: Array<{ key: StageKey; title: string; shortcut: string }> = [
  { key: '01', title: '01 收资裁决', shortcut: 'Alt+1' },
  { key: '02', title: '02 方案契约', shortcut: 'Alt+2' },
  { key: '03', title: '03 纸面精修', shortcut: 'Alt+3' },
  { key: '04', title: '04 终审交付', shortcut: 'Alt+4' },
];

const QUICK_STANDARDS: Array<{ code: string; title: string }> = [
  { code: 'GBZ/T 196—2025', title: '建设项目职业病危害预评价技术导则' },
  { code: 'GBZ 1—2010', title: '工业企业设计卫生标准' },
  { code: 'GBZ 2.1—2019', title: '工作场所有害因素职业接触限值 · 化学有害因素' },
  { code: 'GBZ 188—2025', title: '职业健康监护技术规范' },
];

export function CommandPalette({
  open,
  onOpenChange,
  projects,
  activeProjectId,
  summary,
  reportView,
  paperFont,
  onSelectProject,
  onSelectStage,
  onJumpSection,
  onInspectStandard,
  onOpenUpload,
  onOpenLedger,
  onTogglePaperFont,
  onOpenShowcase,
}: CommandPaletteProps) {
  const { theme, toggleTheme } = useTheme();

  const allHazards = useMemo<HazardChipItem[]>(() => {
    const funnel = summary?.gate2.hazard_funnel;
    if (!funnel) return [];
    const seen = new Set<string>();
    const list: HazardChipItem[] = [];
    for (const h of [
      ...funnel.focus_hazards,
      ...funnel.suggested_items,
      ...funnel.filtered_items,
    ]) {
      if (!seen.has(h.name)) {
        seen.add(h.name);
        list.push(h);
      }
    }
    return list;
  }, [summary]);

  function runAndClose(action: () => void) {
    onOpenChange(false);
    action();
  }

  const sections = reportView?.sections ?? [];

  return (
    <CommandDialog open={open} onOpenChange={onOpenChange}>
      <CommandInput placeholder="搜索章节、危害因素、现行国标（GBZ）、项目或快捷命令..." />
      <CommandList className="max-h-[420px]">
        <CommandEmpty>未找到匹配的章节、标准或操作。</CommandEmpty>

        <CommandGroup heading="工作流阶段">
          {WORKFLOW_STAGES.map((st) => (
            <CommandItem
              key={st.key}
              value={`阶段 ${st.title} ${st.shortcut}`}
              onSelect={() => runAndClose(() => onSelectStage(st.key))}
            >
              <Layers className="mr-2 w-3.5 h-3.5 text-muted-foreground" strokeWidth={1.75} />
              <span>{st.title}</span>
              <CommandShortcut>{st.shortcut}</CommandShortcut>
            </CommandItem>
          ))}
        </CommandGroup>

        <CommandSeparator />

        <CommandGroup heading="快捷操作">
          <CommandItem
            value="上传新项目收资包 upload pdf docx xlsx zip"
            onSelect={() => runAndClose(onOpenUpload)}
          >
            <Upload className="mr-2 w-3.5 h-3.5 text-muted-foreground" strokeWidth={1.75} />
            <span>上传新项目收资包</span>
          </CommandItem>
          <CommandItem
            value="打开工程底座台账与8步SOP ledger materials equipment"
            onSelect={() => runAndClose(onOpenLedger)}
          >
            <Table2 className="mr-2 w-3.5 h-3.5 text-muted-foreground" strokeWidth={1.75} />
            <span>打开工程底座台账与8步SOP</span>
          </CommandItem>
          <CommandItem
            value="切换日间 夜间 主题模式 theme dark light mode"
            onSelect={() => runAndClose(toggleTheme)}
          >
            {theme === 'dark' ? (
              <Sun className="mr-2 w-3.5 h-3.5 text-amber-400" strokeWidth={1.75} />
            ) : (
              <Moon className="mr-2 w-3.5 h-3.5 text-blue-600" strokeWidth={1.75} />
            )}
            <span className="flex-1">切换日间 / 夜间主题模式</span>
            <span className="text-[11px] text-muted-foreground">
              当前：{theme === 'dark' ? '夜间模式' : '日间模式'}
            </span>
          </CommandItem>
          <CommandItem
            value="打开 EHS 统一组件库与设计规范 design system showcase components ui"
            onSelect={() => runAndClose(() => onOpenShowcase?.())}
          >
            <Blocks className="mr-2 w-3.5 h-3.5 text-muted-foreground" strokeWidth={1.75} />
            <span>打开 EHS 统一组件库与设计规范</span>
          </CommandItem>
          <CommandItem
            value="切换报告公文衬线 现代无衬线 字体 serif sans"
            onSelect={() => runAndClose(onTogglePaperFont)}
          >
            <Type className="mr-2 w-3.5 h-3.5 text-muted-foreground" strokeWidth={1.75} />
            <span className="flex-1">切换报告公文衬线 / 现代无衬线</span>
            <span className="text-[11px] text-muted-foreground">
              当前：{paperFont === 'serif' ? '公文衬线' : '现代无衬线'}
            </span>
          </CommandItem>
        </CommandGroup>

        {sections.length > 0 && (
          <>
            <CommandSeparator />
            <CommandGroup heading="报告章节直达">
              {sections.map((sec) => (
                <CommandItem
                  key={sec.section_code}
                  value={`章节 ${sec.section_code} ${sec.title}`}
                  onSelect={() => runAndClose(() => onJumpSection(sec.section_code))}
                >
                  <FileText
                    className="mr-2 w-3.5 h-3.5 shrink-0 text-muted-foreground"
                    strokeWidth={1.75}
                  />
                  <span className="truncate flex-1">
                    <span className="font-mono text-muted-foreground mr-1.5">
                      § {sec.section_code}
                    </span>
                    <span>{sec.title}</span>
                  </span>
                  <div className="ml-2 flex items-center gap-1.5 shrink-0">
                    {sec.is_stale && (
                      <span className="px-1.5 py-0 rounded bg-amber-50 dark:bg-amber-950/50 text-amber-800 dark:text-amber-300 border border-amber-200 dark:border-amber-800/60 text-[10px]">
                        待刷新
                      </span>
                    )}
                    {sec.human_locked && (
                      <span className="inline-flex items-center gap-0.5 px-1.5 py-0 rounded bg-emerald-50 dark:bg-emerald-950/50 text-emerald-700 dark:text-emerald-300 border border-emerald-200 dark:border-emerald-800/60 text-[10px]">
                        <Lock className="w-2.5 h-2.5" />
                        审定
                      </span>
                    )}
                    <span className="font-mono text-[11px] text-muted-foreground tabular-nums">
                      {sec.char_count}字
                    </span>
                  </div>
                </CommandItem>
              ))}
            </CommandGroup>
          </>
        )}

        <CommandSeparator />

        <CommandGroup heading="职业病危害因素与国标速查">
          {QUICK_STANDARDS.map((std) => (
            <CommandItem
              key={std.code}
              value={`国标 标准 ${std.code} ${std.title}`}
              onSelect={() => runAndClose(() => onInspectStandard(std.code))}
            >
              <BookOpen
                className="mr-2 w-3.5 h-3.5 shrink-0 text-blue-600 dark:text-blue-400"
                strokeWidth={1.75}
              />
              <span className="font-mono text-xs text-blue-700 dark:text-blue-300 mr-2 shrink-0">
                {std.code}
              </span>
              <span className="truncate text-muted-foreground text-xs">{std.title}</span>
            </CommandItem>
          ))}
          {allHazards.map((h) => (
            <CommandItem
              key={h.name}
              value={`危害因素 ${h.name} ${h.category} ${h.cas ?? ''} ${h.oel_brief ?? ''}`}
              onSelect={() => runAndClose(() => onInspectStandard(h.name))}
            >
              <FlaskConical
                className={cn(
                  'mr-2 w-3.5 h-3.5 shrink-0',
                  h.is_highly_toxic
                    ? 'text-rose-600 dark:text-rose-400'
                    : 'text-muted-foreground',
                )}
                strokeWidth={1.75}
              />
              <span className="font-medium text-foreground mr-2">{h.name}</span>
              <span className="text-[11px] text-muted-foreground mr-2">{h.category}</span>
              {h.cas && (
                <span className="font-mono text-[11px] text-muted-foreground tabular-nums ml-auto">
                  CAS {h.cas}
                </span>
              )}
            </CommandItem>
          ))}
        </CommandGroup>

        {projects.length > 0 && (
          <>
            <CommandSeparator />
            <CommandGroup heading="切换评价项目">
              {projects.map((p) => {
                const isCurrent = p.project_id === activeProjectId;
                return (
                  <CommandItem
                    key={p.project_id}
                    value={`项目 ${p.project_title} ${p.company_name} ${p.project_id}`}
                    onSelect={() => runAndClose(() => onSelectProject(p.project_id))}
                  >
                    <FolderKanban
                      className="mr-2 w-3.5 h-3.5 shrink-0 text-muted-foreground"
                      strokeWidth={1.75}
                    />
                    <span className="truncate flex-1">{p.project_title}</span>
                    <span className="text-[11px] text-muted-foreground mr-2 shrink-0">
                      {p.project_nature}
                    </span>
                    {isCurrent && (
                      <Check
                        className="w-3.5 h-3.5 text-blue-600 dark:text-blue-400 shrink-0"
                        strokeWidth={2}
                      />
                    )}
                  </CommandItem>
                );
              })}
            </CommandGroup>
          </>
        )}
      </CommandList>
    </CommandDialog>
  );
}
