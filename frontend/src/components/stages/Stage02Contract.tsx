import { useMemo, useState } from 'react';
import {
  AlertTriangle,
  BookOpen,
  BookOpenCheck,
  CheckCircle2,
  ChevronDown,
  ChevronUp,
  Info,
  Plus,
  Radar,
  Scale,
  Search,
  ShieldAlert,
} from 'lucide-react';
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
  ResizableHandle,
  ResizablePanel,
  ResizablePanelGroup,
} from '@/components/ui/resizable';
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select';
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from '@/components/ui/table';
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/tabs';
import {
  Tooltip,
  TooltipContent,
  TooltipTrigger,
} from '@/components/ui/tooltip';
import { SurfaceBody, SurfaceCard, SurfaceHeader } from '@/design-system';
import { cn } from '@/lib/utils';
import type { Stage02ContractProps } from '@/types/props';
import type { HazardChipItem, HiddenHazardRadarItem } from '@/types/workbench';

type HazardBucket = 'focus' | 'suggested' | 'filtered';
type CategoryFilter = 'all' | 'chem' | 'dust' | 'phys';

const PROJECT_NATURE_OPTIONS = ['新建', '扩建', '改建', '技术改造'];

const RISK_LEVEL_OPTIONS: Array<{ value: string; label: string }> = [
  { value: '严重', label: '职业病危害严重' },
  { value: '较重', label: '职业病危害较重' },
  { value: '一般', label: '职业病危害一般' },
];

function normalizeRiskValue(raw: string): string {
  if (raw.includes('一般')) return '一般';
  if (raw.includes('较重')) return '较重';
  return '严重';
}

function matchesCategory(category: string, filter: CategoryFilter): boolean {
  if (filter === 'all') return true;
  const c = category.toLowerCase();
  if (filter === 'chem') {
    return c.includes('化学') || c.includes('毒') || c.includes('chem');
  }
  if (filter === 'dust') {
    return c.includes('粉尘') || c.includes('尘') || c.includes('dust');
  }
  return (
    c.includes('物理') ||
    c.includes('噪声') ||
    c.includes('高温') ||
    c.includes('辐射') ||
    c.includes('phys')
  );
}

export function Stage02Contract({
  summary,
  draft,
  onChangeDraft,
  onInspectStandard,
  onOpenSourcePreview: _onOpenSourcePreview,
}: Stage02ContractProps) {
  const [searchQuery, setSearchQuery] = useState('');
  const [catFilter, setCatFilter] = useState<CategoryFilter>('all');
  const [newHazardName, setNewHazardName] = useState('');
  const [ccpOpen, setCcpOpen] = useState(false);
  const [radarOpen, setRadarOpen] = useState(true);
  const [basisDialogOpen, setBasisDialogOpen] = useState(false);
  const [basisTab, setBasisTab] = useState<'laws' | 'standards'>('laws');
  const [openHazardKey, setOpenHazardKey] = useState<string | null>(null);
  const [hygienePopoverOpen, setHygienePopoverOpen] = useState(false);

  const g2 = summary.gate2;
  const applicableLaws = g2.applicable_laws ?? [];
  const applicableStandards = g2.applicable_standards ?? [];
  const hiddenHazardRadar = g2.hidden_hazard_radar ?? [];
  const dynamicChapterCount = draft.projectNature === '新建' ? 11 : 12;
  const inScopeCount = draft.unitContracts.filter((u) => u.in_scope).length;

  const focusNameSet = useMemo(
    () => new Set(draft.focusHazards.map((h) => h.name.trim())),
    [draft.focusHazards],
  );

  const groupedRadar = useMemo(() => {
    const groups = new Map<string, HiddenHazardRadarItem[]>();
    for (const item of hiddenHazardRadar) {
      const key = item.radar_group?.trim() || '其他隐蔽产害源';
      const arr = groups.get(key) ?? [];
      arr.push(item);
      groups.set(key, arr);
    }
    return Array.from(groups.entries());
  }, [hiddenHazardRadar]);

  const includedRadarCount = useMemo(
    () => hiddenHazardRadar.filter((item) => focusNameSet.has(item.name.trim())).length,
    [hiddenHazardRadar, focusNameSet],
  );
  const pendingRadarCount = hiddenHazardRadar.length - includedRadarCount;

  const natureOptions = useMemo(() => {
    if (
      draft.projectNature &&
      !PROJECT_NATURE_OPTIONS.includes(draft.projectNature)
    ) {
      return [draft.projectNature, ...PROJECT_NATURE_OPTIONS];
    }
    return PROJECT_NATURE_OPTIONS;
  }, [draft.projectNature]);

  function filterList(items: HazardChipItem[]): HazardChipItem[] {
    const q = searchQuery.trim().toLowerCase();
    return items.filter((h) => {
      if (!matchesCategory(h.category, catFilter)) return false;
      if (!q) return true;
      return (
        h.name.toLowerCase().includes(q) ||
        (h.cas ?? '').toLowerCase().includes(q) ||
        h.category.toLowerCase().includes(q) ||
        (h.oel_brief ?? '').toLowerCase().includes(q)
      );
    });
  }

  const visibleFocus = useMemo(
    () => filterList(draft.focusHazards),
    [draft.focusHazards, searchQuery, catFilter],
  );
  const visibleSuggested = useMemo(
    () => filterList(draft.suggestedItems),
    [draft.suggestedItems, searchQuery, catFilter],
  );
  const visibleFiltered = useMemo(
    () => filterList(draft.filteredItems),
    [draft.filteredItems, searchQuery, catFilter],
  );

  function moveHazard(item: HazardChipItem, target: HazardBucket) {
    setOpenHazardKey(null);
    onChangeDraft((prev) => {
      const nextFocus = prev.focusHazards.filter((h) => h.name !== item.name);
      const nextSuggested = prev.suggestedItems.filter((h) => h.name !== item.name);
      const nextFiltered = prev.filteredItems.filter((h) => h.name !== item.name);
      if (target === 'focus') {
        nextFocus.push(item);
      } else if (target === 'suggested') {
        nextSuggested.push(item);
      } else {
        nextFiltered.push(item);
      }
      return {
        ...prev,
        focusHazards: nextFocus,
        suggestedItems: nextSuggested,
        filteredItems: nextFiltered,
      };
    });
  }

  function handleAddManualHazard() {
    const trimmed = newHazardName.trim();
    if (!trimmed) return;

    const existing =
      draft.focusHazards.find((h) => h.name === trimmed) ||
      draft.suggestedItems.find((h) => h.name === trimmed) ||
      draft.filteredItems.find((h) => h.name === trimmed);

    if (existing) {
      moveHazard(existing, 'focus');
      setNewHazardName('');
      return;
    }

    const inferredCat = trimmed.includes('尘')
      ? '粉尘'
      : trimmed.includes('噪声') ||
          trimmed.includes('高温') ||
          trimmed.includes('工频') ||
          trimmed.includes('紫外') ||
          trimmed.includes('振动')
        ? '物理因素'
        : '化学有害因素';

    const created: HazardChipItem = {
      name: trimmed,
      category: inferredCat,
      cas: null,
      oel_brief: null,
      bucket_reason: '评价师人工增补纳入重点评价',
      is_highly_toxic: false,
    };

    onChangeDraft((prev) => ({
      ...prev,
      focusHazards: [...prev.focusHazards, created],
    }));
    setNewHazardName('');
  }

  function includeRadarHazard(item: HiddenHazardRadarItem) {
    const trimmed = item.name.trim();
    if (!trimmed) return;
    onChangeDraft((prev) => {
      if (prev.focusHazards.some((h) => h.name.trim() === trimmed)) {
        return prev;
      }
      const existing =
        prev.suggestedItems.find((h) => h.name.trim() === trimmed) ||
        prev.filteredItems.find((h) => h.name.trim() === trimmed);
      const nextSuggested = prev.suggestedItems.filter((h) => h.name.trim() !== trimmed);
      const nextFiltered = prev.filteredItems.filter((h) => h.name.trim() !== trimmed);
      const toAdd: HazardChipItem = existing ?? {
        name: trimmed,
        category: item.category || '化学有害因素',
        cas: null,
        oel_brief: null,
        bucket_reason: `隐蔽产害源防漏雷达（${item.radar_group}）：${item.trigger_evidence}`,
        is_highly_toxic: false,
      };
      return {
        ...prev,
        focusHazards: [...prev.focusHazards, toAdd],
        suggestedItems: nextSuggested,
        filteredItems: nextFiltered,
      };
    });
  }

  function includeAllPendingRadar() {
    if (pendingRadarCount <= 0) return;
    onChangeDraft((prev) => {
      const existingFocus = new Set(prev.focusHazards.map((h) => h.name.trim()));
      const additions: HazardChipItem[] = [];
      const toRemove = new Set<string>();

      for (const item of hiddenHazardRadar) {
        const trimmed = item.name.trim();
        if (!trimmed || existingFocus.has(trimmed)) continue;
        existingFocus.add(trimmed);
        toRemove.add(trimmed);
        const existing =
          prev.suggestedItems.find((h) => h.name.trim() === trimmed) ||
          prev.filteredItems.find((h) => h.name.trim() === trimmed);
        additions.push(
          existing ?? {
            name: trimmed,
            category: item.category || '化学有害因素',
            cas: null,
            oel_brief: null,
            bucket_reason: `隐蔽产害源防漏雷达（${item.radar_group}）：${item.trigger_evidence}`,
            is_highly_toxic: false,
          },
        );
      }

      if (additions.length === 0) return prev;
      return {
        ...prev,
        focusHazards: [...prev.focusHazards, ...additions],
        suggestedItems: prev.suggestedItems.filter((h) => !toRemove.has(h.name.trim())),
        filteredItems: prev.filteredItems.filter((h) => !toRemove.has(h.name.trim())),
      };
    });
  }

  function toggleUnitInScope(unitId: string, checked: boolean) {
    onChangeDraft((prev) => ({
      ...prev,
      unitContracts: prev.unitContracts.map((u) =>
        u.unit_id === unitId ? { ...u, in_scope: checked } : u,
      ),
    }));
  }

  function updateUnitExclusionReason(unitId: string, reason: string) {
    onChangeDraft((prev) => ({
      ...prev,
      unitContracts: prev.unitContracts.map((u) =>
        u.unit_id === unitId ? { ...u, exclusion_reason: reason } : u,
      ),
    }));
  }

  function renderHazardPill(h: HazardChipItem, bucket: HazardBucket) {
    const cardKey = `${bucket}-${h.name}`;
    const onPillClick = () => {
      if (bucket === 'focus') {
        moveHazard(h, 'filtered');
      } else {
        moveHazard(h, 'focus');
      }
    };

    const pillClass =
      bucket === 'focus'
        ? 'border-blue-200/90 dark:border-blue-800/70 bg-blue-50/70 dark:bg-blue-950/45 text-blue-950 dark:text-blue-100 hover:bg-blue-100/75 dark:hover:bg-blue-900/50 hover:border-blue-300 dark:hover:border-blue-700'
        : bucket === 'suggested'
          ? 'border-border bg-muted/60 text-foreground/85 hover:bg-accent hover:border-muted-foreground/40'
          : 'border-border/70 bg-card text-muted-foreground line-through hover:text-foreground hover:no-underline hover:border-muted-foreground/40';

    return (
      <HoverCard
        key={cardKey}
        open={openHazardKey === cardKey}
        onOpenChange={(nextOpen) => setOpenHazardKey(nextOpen ? cardKey : null)}
        openDelay={120}
        closeDelay={120}
      >
        <HoverCardTrigger asChild>
          <button
            type="button"
            onClick={onPillClick}
            className={cn(
              'h-7 px-2.5 rounded border inline-flex items-center gap-1.5 text-xs font-medium transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-1',
              pillClass,
            )}
          >
            {bucket === 'focus' && (
              <span
                className={cn(
                  'w-1.5 h-1.5 rounded-full shrink-0',
                  h.is_highly_toxic ? 'bg-rose-500' : 'bg-blue-600 dark:bg-blue-400',
                )}
              />
            )}
            <span>{h.name}</span>
          </button>
        </HoverCardTrigger>
        <HoverCardContent
          align="start"
          className="w-80 p-3.5 text-xs space-y-2.5 bg-popover text-popover-foreground border-border shadow-md"
        >
          <div className="flex items-start justify-between gap-2">
            <div className="space-y-1">
              <div className="text-[13px] font-semibold text-popover-foreground">{h.name}</div>
              <div className="flex flex-wrap items-center gap-1.5">
                <Badge variant="muted" className="text-[10px] font-normal">
                  {h.category}
                </Badge>
                {h.is_highly_toxic && (
                  <Badge variant="rose" className="text-[10px]">
                    高毒物品
                  </Badge>
                )}
              </div>
            </div>
            {h.cas && (
              <span className="font-mono text-[11px] text-muted-foreground tabular-nums shrink-0">
                CAS {h.cas}
              </span>
            )}
          </div>

          <div className="space-y-1.5 rounded-md bg-muted/50 border border-border/70 px-2.5 py-2">
            <div className="flex items-start justify-between gap-2">
              <span className="text-muted-foreground shrink-0">OEL 限值摘要</span>
              <span className="font-mono text-foreground text-right tabular-nums">
                {h.oel_brief || '详见 GBZ 2.1 / GBZ 2.2'}
              </span>
            </div>
            <div className="pt-1 border-t border-border/60">
              <span className="text-muted-foreground block mb-0.5">识别依据</span>
              <p className="text-foreground/85 leading-relaxed">
                {h.bucket_reason || '依据原辅料组分与工艺环节推导'}
              </p>
            </div>
          </div>

          <div className="flex items-center gap-1.5">
            <Button
              type="button"
              size="xs"
              variant={bucket === 'focus' ? 'default' : 'outline'}
              className="flex-1 text-[11px]"
              onClick={() => moveHazard(h, 'focus')}
            >
              重点评价
            </Button>
            <Button
              type="button"
              size="xs"
              variant={bucket === 'suggested' ? 'secondary' : 'outline'}
              className="flex-1 text-[11px]"
              onClick={() => moveHazard(h, 'suggested')}
            >
              仅识别
            </Button>
            <Button
              type="button"
              size="xs"
              variant={bucket === 'filtered' ? 'secondary' : 'outline'}
              className="flex-1 text-[11px]"
              onClick={() => moveHazard(h, 'filtered')}
            >
              排除
            </Button>
          </div>

          <Button
            type="button"
            variant="subtle"
            size="xs"
            className="w-full justify-between text-blue-700 dark:text-blue-300 hover:text-blue-800 dark:hover:text-blue-200"
            onClick={() => {
              setOpenHazardKey(null);
              onInspectStandard(h.name);
            }}
          >
            <span className="inline-flex items-center gap-1.5">
              <BookOpen className="w-3.5 h-3.5" strokeWidth={1.75} />
              <span>查阅 GBZ 2.1 / GBZ 188 权威卡片 →</span>
            </span>
          </Button>
        </HoverCardContent>
      </HoverCard>
    );
  }

  return (
    <div className="h-[calc(100vh-96px)] flex flex-col overflow-hidden bg-background">
      {/* Top Contract Strip */}
      <div className="px-5 py-2.5 bg-card border-b border-border flex flex-wrap items-center justify-between gap-3 shrink-0">
        <div className="flex flex-wrap items-center gap-2.5">
          <Badge variant="ink" className="h-7 px-2.5 text-xs font-medium gap-1.5">
            <span className="font-mono tabular-nums">{g2.industry_code}</span>
            <span>·</span>
            <span>{g2.industry_name}</span>
          </Badge>

          <div className="flex items-center gap-1.5">
            <span className="text-xs text-muted-foreground">建设性质</span>
            <Select
              value={draft.projectNature}
              onValueChange={(val) =>
                onChangeDraft((prev) => ({ ...prev, projectNature: val }))
              }
            >
              <SelectTrigger aria-label="建设性质" className="h-8 w-[124px] text-xs">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                {natureOptions.map((opt) => (
                  <SelectItem key={opt} value={opt} className="text-xs">
                    {opt}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </div>

          <div className="flex items-center gap-1.5">
            <span className="text-xs text-muted-foreground">风险分类</span>
            <Select
              value={normalizeRiskValue(draft.riskLevel)}
              onValueChange={(val) =>
                onChangeDraft((prev) => ({ ...prev, riskLevel: val }))
              }
            >
              <SelectTrigger aria-label="风险分类" className="h-8 w-[168px] text-xs">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                {RISK_LEVEL_OPTIONS.map((opt) => (
                  <SelectItem key={opt.value} value={opt.value} className="text-xs">
                    {opt.label}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
            <Popover>
              <PopoverTrigger asChild>
                <button
                  type="button"
                  aria-label="查看风险分类判定依据"
                  className="inline-flex items-center justify-center h-7 w-7 rounded border border-border bg-card text-muted-foreground hover:border-blue-400/70 hover:bg-blue-50/50 dark:hover:bg-blue-950/40 hover:text-blue-700 dark:hover:text-blue-300 transition-colors cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
                >
                  <Info className="w-3.5 h-3.5" strokeWidth={1.75} />
                </button>
              </PopoverTrigger>
              <PopoverContent
                align="start"
                className="w-80 p-3.5 text-xs space-y-2 bg-popover text-popover-foreground border-border"
              >
                <div className="flex items-center justify-between gap-2">
                  <span className="font-semibold text-popover-foreground">
                    职业病危害风险分类依据
                  </span>
                  <Badge variant="ink" className="font-mono text-[10px]">
                    {g2.industry_code}
                  </Badge>
                </div>
                <p className="text-muted-foreground leading-relaxed">
                  {g2.risk_level_basis ||
                    `依据《建设项目职业病危害风险分类管理目录》（国卫办职健发〔2021〕5号），结合国民经济行业分类 ${g2.industry_code}（${g2.industry_name}）判定为「${g2.risk_level}」。`}
                </p>
              </PopoverContent>
            </Popover>
          </div>
        </div>

        <div className="flex flex-wrap items-center gap-2 text-xs text-muted-foreground tabular-nums">
          <Badge variant="muted" className="h-6 px-2 text-[11px] font-medium">
            {dynamicChapterCount} 章结构
          </Badge>

          <Popover open={hygienePopoverOpen} onOpenChange={setHygienePopoverOpen}>
            <PopoverTrigger asChild>
              <button
                type="button"
                className="inline-flex items-center gap-1 h-6 px-2 rounded border border-border bg-card text-[11px] font-medium text-foreground/85 hover:border-blue-400/70 hover:bg-blue-50/50 dark:hover:bg-blue-950/40 hover:text-blue-700 dark:hover:text-blue-300 transition-colors cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
              >
                <span>卫生特征 {g2.hygiene_grade}</span>
              </button>
            </PopoverTrigger>
            <PopoverContent
              align="end"
              className="w-80 p-3.5 text-xs space-y-2.5 bg-popover text-popover-foreground border-border"
            >
              <div className="flex items-center justify-between gap-2">
                <span className="font-semibold text-popover-foreground">
                  车间卫生特征分级依据（{g2.hygiene_grade}）
                </span>
                <Badge variant="muted" className="font-mono text-[10px]">
                  GBZ 1—2010
                </Badge>
              </div>
              <p className="text-muted-foreground leading-relaxed">
                {g2.hygiene_grade_reason ||
                  '依据 GBZ 1—2010 表4，综合重点评价化学毒物毒性级别、粉尘与物理因素特征自动分级。'}
              </p>
              <Button
                type="button"
                variant="subtle"
                size="xs"
                className="w-full justify-between text-blue-700 dark:text-blue-300"
                onClick={() => {
                  setHygienePopoverOpen(false);
                  onInspectStandard('GBZ 1—2010');
                }}
              >
                <span className="inline-flex items-center gap-1.5">
                  <BookOpenCheck className="w-3.5 h-3.5" strokeWidth={1.75} />
                  查阅 GBZ 1—2010 标准卡片 →
                </span>
              </Button>
            </PopoverContent>
          </Popover>

          <button
            type="button"
            onClick={() => {
              setBasisTab('laws');
              setBasisDialogOpen(true);
            }}
            className="inline-flex items-center gap-1.5 h-6 px-2.5 rounded border border-border bg-card text-[11px] text-muted-foreground hover:border-blue-400/70 hover:bg-blue-50/50 dark:hover:bg-blue-950/40 hover:text-blue-700 dark:hover:text-blue-300 transition-colors cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
          >
            <Scale
              className="w-3 h-3 text-blue-600 dark:text-blue-400 shrink-0"
              strokeWidth={1.75}
            />
            <span>
              法规{' '}
              <strong className="font-semibold text-foreground">
                {g2.applicable_laws_count}
              </strong>{' '}
              项 · 标准{' '}
              <strong className="font-semibold text-foreground">
                {g2.applicable_standards_count}
              </strong>{' '}
              项
            </span>
          </button>
        </div>
      </div>

      {/* Main Split Workspace */}
      <ResizablePanelGroup
        direction="horizontal"
        autoSaveId="ehs-stage02-panels"
        className="flex-1 min-h-0"
      >
        {/* Left Panel: Evaluation Unit Scope Contract */}
        <ResizablePanel defaultSize={42} minSize={28}>
          <div className="h-full flex flex-col bg-card">
            <div className="px-4 py-2.5 border-b border-border flex items-center justify-between gap-2 shrink-0">
              <h2 className="text-xs font-semibold text-foreground">评价单元范围契约</h2>
              <span className="text-xs text-muted-foreground tabular-nums">
                纳入 <strong className="text-foreground">{inScopeCount}</strong>/
                {draft.unitContracts.length} 个单元
              </span>
            </div>

            <div className="flex-1 min-h-0 overflow-y-auto overscroll-contain">
              <Table>
                <TableHeader className="bg-muted/60 sticky top-0 z-10">
                  <TableRow>
                    <TableHead className="w-11 text-center text-xs">纳入</TableHead>
                    <TableHead className="text-xs">评价单元</TableHead>
                    <TableHead className="w-14 text-right text-xs">岗位</TableHead>
                    <TableHead className="w-14 text-right text-xs">设备</TableHead>
                  </TableRow>
                </TableHeader>
                <TableBody>
                  {draft.unitContracts.map((u) => (
                    <TableRow
                      key={u.unit_id}
                      className={cn(!u.in_scope && 'bg-muted/40')}
                    >
                      <TableCell className="text-center align-top pt-3">
                        <Checkbox
                          checked={u.in_scope}
                          onCheckedChange={(checked) =>
                            toggleUnitInScope(u.unit_id, checked === true)
                          }
                          aria-label={`纳入 ${u.name}`}
                        />
                      </TableCell>
                      <TableCell className="py-2.5 space-y-1.5">
                        <div className="flex flex-wrap items-center gap-1.5">
                          <span
                            className={cn(
                              'text-xs font-medium',
                              u.in_scope
                                ? 'text-foreground'
                                : 'text-muted-foreground line-through',
                            )}
                          >
                            {u.name}
                          </span>
                          <Badge
                            variant="muted"
                            className="text-[10px] font-normal px-1.5 py-0 h-4"
                          >
                            {u.unit_category}
                          </Badge>
                          {u.is_orphan_warning && u.in_scope && (
                            <Tooltip>
                              <TooltipTrigger asChild>
                                <span className="inline-flex items-center text-amber-600 dark:text-amber-400">
                                  <AlertTriangle className="w-3.5 h-3.5" strokeWidth={1.75} />
                                </span>
                              </TooltipTrigger>
                              <TooltipContent side="right" className="text-xs max-w-xs">
                                该单元暂未挂载岗位、设备或工艺线，请核实是否需保留在评价范围内
                              </TooltipContent>
                            </Tooltip>
                          )}
                        </div>

                        {!u.in_scope && (
                          <Input
                            value={u.exclusion_reason ?? ''}
                            onChange={(e) =>
                              updateUnitExclusionReason(u.unit_id, e.target.value)
                            }
                            placeholder="填写不纳入本次预评价范围的依据（如：现有已建/外委）"
                            className="h-7 text-xs bg-card"
                          />
                        )}
                      </TableCell>
                      <TableCell className="text-right align-top pt-3 text-xs tabular-nums text-muted-foreground">
                        {u.post_count}
                      </TableCell>
                      <TableCell className="text-right align-top pt-3 text-xs tabular-nums text-muted-foreground">
                        {u.equip_count}
                      </TableCell>
                    </TableRow>
                  ))}
                </TableBody>
              </Table>
            </div>
          </div>
        </ResizablePanel>

        <ResizableHandle withHandle />

        {/* Right Panel: Hazard Triage Matrix */}
        <ResizablePanel defaultSize={58} minSize={35}>
          <div className="h-full flex flex-col bg-background">
            <div className="px-4 py-2.5 bg-card border-b border-border space-y-2.5 shrink-0">
              <div className="flex items-center justify-between gap-2">
                <h2 className="text-xs font-semibold text-foreground">
                  职业病危害因素分诊矩阵
                </h2>
                <span className="text-[11px] text-muted-foreground">
                  点击因子切换分诊 · 悬停查看 CAS / OEL / 国标卡片
                </span>
              </div>

              <div className="flex flex-wrap items-center justify-between gap-2">
                <div className="flex flex-wrap items-center gap-2">
                  <div className="relative">
                    <Search
                      className="w-3.5 h-3.5 text-muted-foreground absolute left-2.5 top-1/2 -translate-y-1/2 pointer-events-none"
                      strokeWidth={1.75}
                    />
                    <Input
                      value={searchQuery}
                      onChange={(e) => setSearchQuery(e.target.value)}
                      placeholder="筛选名称 / CAS..."
                      className="h-8 w-40 pl-8 text-xs"
                    />
                  </div>

                  <Tabs
                    value={catFilter}
                    onValueChange={(v) => setCatFilter(v as CategoryFilter)}
                  >
                    <TabsList className="h-8">
                      <TabsTrigger value="all" className="text-xs px-2.5">
                        全部
                      </TabsTrigger>
                      <TabsTrigger value="chem" className="text-xs px-2.5">
                        化学
                      </TabsTrigger>
                      <TabsTrigger value="dust" className="text-xs px-2.5">
                        粉尘
                      </TabsTrigger>
                      <TabsTrigger value="phys" className="text-xs px-2.5">
                        物理
                      </TabsTrigger>
                    </TabsList>
                  </Tabs>
                </div>

                <div className="flex items-center gap-1.5">
                  <Input
                    value={newHazardName}
                    onChange={(e) => setNewHazardName(e.target.value)}
                    onKeyDown={(e) => {
                      if (e.key === 'Enter') {
                        e.preventDefault();
                        handleAddManualHazard();
                      }
                    }}
                    placeholder="增补危害因素..."
                    className="h-8 w-40 text-xs"
                  />
                  <Button
                    type="button"
                    variant="outline"
                    size="sm"
                    onClick={handleAddManualHazard}
                    disabled={!newHazardName.trim()}
                    className="gap-1 shrink-0"
                  >
                    <Plus className="w-3.5 h-3.5" strokeWidth={1.75} />
                    <span>增补</span>
                  </Button>
                </div>
              </div>
            </div>

            <div className="flex-1 min-h-0 overflow-y-auto overscroll-contain">
              <div className="p-4 space-y-3.5">
                {/* 7-Source Hidden Hazard Radar Card */}
                {hiddenHazardRadar.length > 0 && (
                  <SurfaceCard className="overflow-hidden border-blue-200/80 dark:border-blue-900/70">
                    <SurfaceHeader
                      icon={
                        <Radar
                          className="w-4 h-4 text-blue-600 dark:text-blue-400"
                          strokeWidth={1.75}
                        />
                      }
                      title="隐蔽产害源防漏雷达（热裂解 / 混合物穿透 / 公辅污水 / 电焊检维修 / 2024新目录工效学）"
                      subtitle="基于原辅料括号组分、工艺热加工裂解、公辅三废及检维修工种自动反演易漏危害源"
                      badge={
                        <Badge
                          variant={pendingRadarCount > 0 ? 'amber' : 'emerald'}
                          className="text-[10px] tabular-nums"
                        >
                          检出 {hiddenHazardRadar.length} 项 · 已纳入 {includedRadarCount} 项
                        </Badge>
                      }
                      actions={
                        <>
                          {pendingRadarCount > 0 && (
                            <Button
                              type="button"
                              variant="outline"
                              size="xs"
                              onClick={includeAllPendingRadar}
                              className="gap-1 border-blue-300 dark:border-blue-700/80 text-blue-700 dark:text-blue-300 hover:bg-blue-50/70 dark:hover:bg-blue-950/45"
                            >
                              <Plus className="w-3 h-3" strokeWidth={2} />
                              <span>全部纳入 ({pendingRadarCount})</span>
                            </Button>
                          )}
                          <Button
                            type="button"
                            variant="ghost"
                            size="xs"
                            onClick={() => setRadarOpen((o) => !o)}
                            className="text-muted-foreground"
                          >
                            {radarOpen ? (
                              <>
                                <span>收起</span>
                                <ChevronUp className="w-3.5 h-3.5" strokeWidth={1.75} />
                              </>
                            ) : (
                              <>
                                <span>展开</span>
                                <ChevronDown className="w-3.5 h-3.5" strokeWidth={1.75} />
                              </>
                            )}
                          </Button>
                        </>
                      }
                      className="bg-blue-50/35 dark:bg-blue-950/20"
                    />

                    {radarOpen && (
                      <SurfaceBody className="p-3.5 space-y-3">
                        {groupedRadar.map(([groupName, items]) => (
                          <div
                            key={groupName}
                            className="rounded-md border border-border/80 bg-background/60 overflow-hidden"
                          >
                            <div className="px-3 py-1.5 bg-muted/50 border-b border-border/70 flex items-center justify-between gap-2">
                              <div className="flex items-center gap-1.5 min-w-0">
                                <Badge
                                  variant={
                                    groupName.includes('工效学') ? 'amber' : 'ink'
                                  }
                                  className="text-[10px]"
                                >
                                  {groupName}
                                </Badge>
                              </div>
                              <span className="font-mono text-[10.5px] text-muted-foreground tabular-nums shrink-0">
                                {items.length} 项
                              </span>
                            </div>
                            <div className="divide-y divide-border/60">
                              {items.map((item, idx) => {
                                const isIncluded = focusNameSet.has(item.name.trim());
                                return (
                                  <div
                                    key={`${groupName}-${item.name}-${idx}`}
                                    className="px-3 py-2 flex flex-col sm:flex-row sm:items-center justify-between gap-2 bg-card/70 hover:bg-muted/35 transition-colors"
                                  >
                                    <div className="min-w-0 space-y-0.5">
                                      <div className="flex flex-wrap items-center gap-1.5">
                                        <button
                                          type="button"
                                          onClick={() => onInspectStandard(item.name)}
                                          title={`点击查阅 ${item.name} 的 GBZ 2.1 / GBZ 188 国标限值`}
                                          className="inline-flex items-center gap-1 text-xs font-semibold text-blue-700 dark:text-blue-400 hover:underline cursor-pointer rounded focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
                                        >
                                          <BookOpen
                                            className="w-3 h-3 shrink-0"
                                            strokeWidth={1.75}
                                          />
                                          <span>{item.name}</span>
                                        </button>
                                        <Badge
                                          variant="muted"
                                          className="text-[10px] font-normal"
                                        >
                                          {item.category}
                                        </Badge>
                                      </div>
                                      <p className="text-[11.5px] text-muted-foreground leading-relaxed break-words">
                                        {item.trigger_evidence}
                                      </p>
                                    </div>

                                    <div className="shrink-0">
                                      {isIncluded ? (
                                        <Badge
                                          variant="emerald"
                                          className="text-[10.5px] gap-1"
                                        >
                                          <CheckCircle2
                                            className="w-3 h-3"
                                            strokeWidth={2}
                                          />
                                          <span>已纳入重点评价</span>
                                        </Badge>
                                      ) : (
                                        <Button
                                          type="button"
                                          variant="outline"
                                          size="xs"
                                          onClick={() => includeRadarHazard(item)}
                                          className="gap-1 border-blue-200 dark:border-blue-800/70 text-blue-700 dark:text-blue-300 hover:bg-blue-50/70 dark:hover:bg-blue-950/45"
                                        >
                                          <Plus className="w-3 h-3" strokeWidth={2} />
                                          <span>纳入重点评价</span>
                                        </Button>
                                      )}
                                    </div>
                                  </div>
                                );
                              })}
                            </div>
                          </div>
                        ))}
                      </SurfaceBody>
                    )}
                  </SurfaceCard>
                )}

                {/* Bucket 1: Focus Hazards */}
                <section className="rounded-lg border border-border bg-card p-3.5 space-y-2.5">
                  <div className="flex items-center justify-between gap-2">
                    <div className="flex items-center gap-2">
                      <span className="w-1.5 h-1.5 rounded-full bg-blue-600 dark:bg-blue-400" />
                      <h3 className="text-xs font-semibold text-foreground">
                        重点评价因子
                      </h3>
                      <Badge variant="ink" className="text-[10px] tabular-nums">
                        {visibleFocus.length}
                      </Badge>
                    </div>
                    <span className="text-[11px] text-muted-foreground">
                      纳入全书定量预测、防护设防与职业健康监护
                    </span>
                  </div>
                  {visibleFocus.length === 0 ? (
                    <p className="text-xs text-muted-foreground py-2">
                      当前筛选条件下无重点评价因子
                    </p>
                  ) : (
                    <div className="flex flex-wrap gap-1.5">
                      {visibleFocus.map((h) => renderHazardPill(h, 'focus'))}
                    </div>
                  )}
                </section>

                {/* Bucket 2: Suggested / Low Risk */}
                <section className="rounded-lg border border-border bg-card p-3.5 space-y-2.5">
                  <div className="flex items-center justify-between gap-2">
                    <div className="flex items-center gap-2">
                      <span className="w-1.5 h-1.5 rounded-full bg-zinc-400 dark:bg-zinc-500" />
                      <h3 className="text-xs font-semibold text-foreground/85">
                        仅识别不检测 / 低风险关注
                      </h3>
                      <Badge variant="muted" className="text-[10px] tabular-nums">
                        {visibleSuggested.length}
                      </Badge>
                    </div>
                    <span className="text-[11px] text-muted-foreground">
                      点击可升级纳入重点评价
                    </span>
                  </div>
                  {visibleSuggested.length === 0 ? (
                    <p className="text-xs text-muted-foreground py-1.5">无匹配因子</p>
                  ) : (
                    <div className="flex flex-wrap gap-1.5">
                      {visibleSuggested.map((h) => renderHazardPill(h, 'suggested'))}
                    </div>
                  )}
                </section>

                {/* Bucket 3: Filtered / Excluded */}
                <section className="rounded-lg border border-border bg-card p-3.5 space-y-2.5">
                  <div className="flex items-center justify-between gap-2">
                    <div className="flex items-center gap-2">
                      <span className="w-1.5 h-1.5 rounded-full bg-zinc-300 dark:bg-zinc-600" />
                      <h3 className="text-xs font-semibold text-muted-foreground">
                        已排除项
                      </h3>
                      <Badge variant="muted" className="text-[10px] tabular-nums">
                        {visibleFiltered.length}
                      </Badge>
                    </div>
                    <span className="text-[11px] text-muted-foreground">
                      点击可恢复至重点评价
                    </span>
                  </div>
                  {visibleFiltered.length === 0 ? (
                    <p className="text-xs text-muted-foreground py-1.5">无已排除因子</p>
                  ) : (
                    <div className="flex flex-wrap gap-1.5">
                      {visibleFiltered.map((h) => renderHazardPill(h, 'filtered'))}
                    </div>
                  )}
                </section>
              </div>
            </div>
          </div>
        </ResizablePanel>
      </ResizablePanelGroup>

      {/* Bottom Collapsible CCP Preview Strip */}
      <Collapsible
        open={ccpOpen}
        onOpenChange={setCcpOpen}
        className="border-t border-border bg-card shrink-0"
      >
        <CollapsibleTrigger asChild>
          <button
            type="button"
            className="w-full h-9 px-5 flex items-center justify-between text-xs text-foreground/85 hover:bg-accent/50 transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-ring"
          >
            <span className="inline-flex items-center gap-2 font-medium text-foreground">
              <ShieldAlert
                className="w-3.5 h-3.5 text-blue-600 dark:text-blue-400"
                strokeWidth={1.75}
              />
              <span>关键控制点（CCP）工程防护矩阵预览</span>
              <Badge variant="muted" className="text-[10px] tabular-nums">
                {g2.ccp_preview.length} 项
              </Badge>
            </span>
            <span className="inline-flex items-center gap-1 text-muted-foreground">
              <span>{ccpOpen ? '收起预览' : '展开预览'}</span>
              {ccpOpen ? (
                <ChevronDown className="w-3.5 h-3.5" strokeWidth={1.75} />
              ) : (
                <ChevronUp className="w-3.5 h-3.5" strokeWidth={1.75} />
              )}
            </span>
          </button>
        </CollapsibleTrigger>

        <CollapsibleContent>
          <div className="table-scroll-shadow overflow-x-auto max-h-52 border-t border-border">
            <Table>
              <TableHeader className="bg-muted/60 sticky top-0 z-10">
                <TableRow>
                  <TableHead className="w-10 text-xs text-center">#</TableHead>
                  <TableHead className="text-xs min-w-[150px]">
                    关键控制岗位/区域
                  </TableHead>
                  <TableHead className="text-xs min-w-[140px]">
                    密闭与接触方式
                  </TableHead>
                  <TableHead className="text-xs min-w-[120px]">
                    关键危害因素
                  </TableHead>
                  <TableHead className="text-xs min-w-[150px]">纳入判据</TableHead>
                  <TableHead className="text-xs min-w-[220px]">
                    工程与管理控制措施
                  </TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {g2.ccp_preview.length === 0 ? (
                  <TableRow>
                    <TableCell
                      colSpan={6}
                      className="py-6 text-center text-xs text-muted-foreground"
                    >
                      暂无预生成的关键控制点（CCP）记录
                    </TableCell>
                  </TableRow>
                ) : (
                  g2.ccp_preview.map((row, idx) => (
                    <TableRow key={`${row.seq_no ?? idx}-${idx}`}>
                      <TableCell className="text-xs text-center font-mono tabular-nums text-muted-foreground">
                        {row.seq_no || idx + 1}
                      </TableCell>
                      <TableCell className="text-xs font-medium text-foreground">
                        {row.unit_and_posts || '—'}
                      </TableCell>
                      <TableCell className="text-xs text-muted-foreground">
                        {row.enclosure_and_mode || '—'}
                      </TableCell>
                      <TableCell className="text-xs font-medium text-blue-700 dark:text-blue-400">
                        {row.factor_name || '—'}
                      </TableCell>
                      <TableCell className="text-xs text-muted-foreground">
                        {row.trigger_reason || '—'}
                      </TableCell>
                      <TableCell className="text-xs text-foreground/85 leading-relaxed">
                        {row.controls || '—'}
                      </TableCell>
                    </TableRow>
                  ))
                )}
              </TableBody>
            </Table>
          </div>
        </CollapsibleContent>
      </Collapsible>

      {/* Applicable Laws, Standards & Classification Basis Dialog */}
      <Dialog open={basisDialogOpen} onOpenChange={setBasisDialogOpen}>
        <DialogContent className="sm:max-w-[740px] max-h-[86vh] flex flex-col p-0 gap-0 overflow-hidden bg-card text-card-foreground border-border rounded-lg">
          <DialogHeader className="shrink-0 px-5 py-3.5 border-b border-border bg-muted/40 space-y-1 text-left">
            <div className="flex items-center gap-2 pr-6">
              <Scale
                className="h-4 w-4 text-blue-600 dark:text-blue-400 shrink-0"
                strokeWidth={1.75}
              />
              <DialogTitle className="text-[14px] font-semibold text-foreground">
                适用法律法规、现行标准及分级判定依据
              </DialogTitle>
            </div>
            <DialogDescription className="text-xs text-muted-foreground">
              依据项目行业分类（{g2.industry_code} {g2.industry_name}）与重点评价危害因素自动匹配
            </DialogDescription>
          </DialogHeader>

          {/* Classification & Hygiene Basis Summary Strip */}
          {g2.risk_level_basis || g2.hygiene_grade_reason ? (
            <div className="shrink-0 px-5 py-3 border-b border-border bg-muted/25 grid grid-cols-1 sm:grid-cols-2 gap-3 text-xs">
              <div className="rounded-md border border-border/80 bg-card px-3 py-2 space-y-1">
                <div className="flex items-center justify-between gap-2">
                  <span className="font-semibold text-foreground">风险分类依据</span>
                  <Badge variant="ink" className="text-[10px]">
                    {g2.risk_level}
                  </Badge>
                </div>
                <p className="text-[11.5px] text-muted-foreground leading-relaxed">
                  {g2.risk_level_basis || '依据行业目录自动判定'}
                </p>
              </div>
              <div className="rounded-md border border-border/80 bg-card px-3 py-2 space-y-1">
                <div className="flex items-center justify-between gap-2">
                  <span className="font-semibold text-foreground">卫生特征分级依据</span>
                  <Badge variant="outline" className="text-[10px]">
                    {g2.hygiene_grade}
                  </Badge>
                </div>
                <p className="text-[11.5px] text-muted-foreground leading-relaxed">
                  {g2.hygiene_grade_reason || '依据 GBZ 1—2010 自动判定'}
                </p>
              </div>
            </div>
          ) : null}

          <Tabs
            value={basisTab}
            onValueChange={(v) => setBasisTab(v as 'laws' | 'standards')}
            className="flex-1 min-h-0 flex flex-col"
          >
            <div className="shrink-0 px-5 pt-2.5 pb-2 border-b border-border bg-card flex flex-wrap items-center justify-between gap-2">
              <TabsList className="h-8 bg-muted/80 p-0.5">
                <TabsTrigger value="laws" className="h-7 px-3 text-xs tabular-nums">
                  法律法规 ({applicableLaws.length || g2.applicable_laws_count})
                </TabsTrigger>
                <TabsTrigger value="standards" className="h-7 px-3 text-xs tabular-nums">
                  国家与行业标准 ({applicableStandards.length || g2.applicable_standards_count})
                </TabsTrigger>
              </TabsList>
              <span className="text-[11px] text-muted-foreground">
                点击任意标准行可查阅现行国标权威卡片
              </span>
            </div>

            <div className="flex-1 min-h-0 overflow-y-auto overscroll-contain">
              <TabsContent value="laws" className="m-0 p-4">
                {applicableLaws.length === 0 ? (
                  <div className="rounded-md border border-border bg-muted/40 p-6 text-center text-xs text-muted-foreground">
                    已匹配 {g2.applicable_laws_count} 项适用法律法规（完整明细将在后端刷新契约后展示）。
                  </div>
                ) : (
                  <div className="rounded-lg border border-border divide-y divide-border/60 bg-card">
                    {applicableLaws.map((law, idx) => (
                      <div
                        key={`${law.name}-${idx}`}
                        className="px-3.5 py-2.5 flex items-start justify-between gap-3 text-xs"
                      >
                        <div className="space-y-0.5 min-w-0">
                          <div className="flex flex-wrap items-center gap-1.5">
                            <Badge variant="muted" className="text-[10px] font-normal">
                              {law.hierarchy_level || '法规规章'}
                            </Badge>
                            <span className="font-medium text-foreground break-words">
                              {law.name}
                            </span>
                          </div>
                          {law.citation_text ? (
                            <p className="text-[11.5px] text-muted-foreground leading-relaxed break-words">
                              {law.citation_text}
                            </p>
                          ) : null}
                        </div>
                        <span className="font-mono text-[11px] text-muted-foreground tabular-nums shrink-0">
                          #{idx + 1}
                        </span>
                      </div>
                    ))}
                  </div>
                )}
              </TabsContent>

              <TabsContent value="standards" className="m-0 p-4">
                {applicableStandards.length === 0 ? (
                  <div className="rounded-md border border-border bg-muted/40 p-6 text-center text-xs text-muted-foreground">
                    已匹配 {g2.applicable_standards_count} 项适用标准（完整明细将在后端刷新契约后展示）。
                  </div>
                ) : (
                  <div className="rounded-lg border border-border divide-y divide-border/60 bg-card">
                    {applicableStandards.map((std, idx) => {
                      const isObsolete = /废止|作废/.test(std.state || '');
                      const isMissing = /未收录/.test(std.state || '');
                      return (
                        <button
                          key={`${std.code}-${idx}`}
                          type="button"
                          onClick={() => {
                            setBasisDialogOpen(false);
                            onInspectStandard(std.code);
                          }}
                          className="w-full px-3.5 py-2.5 text-left flex items-center justify-between gap-3 text-xs hover:bg-blue-50/40 dark:hover:bg-blue-950/35 transition-colors cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-ring"
                        >
                          <div className="flex flex-wrap items-center gap-2 min-w-0">
                            <span className="font-mono font-semibold text-blue-700 dark:text-blue-400 shrink-0">
                              {std.code}
                            </span>
                            <span className="text-foreground/90 truncate">{std.name}</span>
                          </div>
                          <div className="flex items-center gap-2 shrink-0">
                            <Badge
                              variant={isObsolete ? 'rose' : isMissing ? 'amber' : 'emerald'}
                              className="text-[10px]"
                            >
                              {std.state || '现行'}
                            </Badge>
                            <BookOpenCheck
                              className="w-3.5 h-3.5 text-blue-600 dark:text-blue-400"
                              strokeWidth={1.75}
                            />
                          </div>
                        </button>
                      );
                    })}
                  </div>
                )}
              </TabsContent>
            </div>
          </Tabs>

          <div className="shrink-0 px-5 py-2.5 border-t border-border bg-muted/40 flex items-center justify-end">
            <Button variant="outline" size="xs" onClick={() => setBasisDialogOpen(false)}>
              关闭
            </Button>
          </div>
        </DialogContent>
      </Dialog>
    </div>
  );
}
