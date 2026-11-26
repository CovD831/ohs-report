/**
 * EHS Studio 实时交互组件库画廊（支持日/夜双主题即时预览与所有核心原语/复合组件演示）
 */
import * as React from 'react';
import { Layers, Palette, ShieldCheck, Sparkles, SlidersHorizontal, FileCheck2 } from 'lucide-react';
import { toast } from 'sonner';

import { STUDIO_TOKENS, type SemanticTone } from '@/design-system/tokens';
import { ThemeToggle, useTheme } from '@/design-system/theme';
import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import { Checkbox } from '@/components/ui/checkbox';
import { Input } from '@/components/ui/input';
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select';
import { Switch } from '@/components/ui/switch';

import { CalloutBanner } from '@/design-system/composites/CalloutBanner';
import { EvidenceChip } from '@/design-system/composites/EvidenceChip';
import { KpiStatCard } from '@/design-system/composites/KpiStatCard';
import { ModalShell } from '@/design-system/composites/ModalShell';
import { SegmentedSwitch } from '@/design-system/composites/SegmentedSwitch';
import { StatusDot } from '@/design-system/composites/StatusDot';
import { SurfaceBody, SurfaceCard, SurfaceHeader } from '@/design-system/composites/SurfaceCard';

export interface ComponentShowcaseDialogProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
}

const BADGE_VARIANTS = [
  { variant: 'default', label: 'default · 主品牌' },
  { variant: 'secondary', label: 'secondary · 次级' },
  { variant: 'outline', label: 'outline · 描边' },
  { variant: 'ink', label: 'ink · 国标权威' },
  { variant: 'amber', label: 'amber · 待复核' },
  { variant: 'emerald', label: 'emerald · 合规通过' },
  { variant: 'rose', label: 'rose · 阻断违例' },
  { variant: 'muted', label: 'muted · 辅助态' },
] as const;

const BUTTON_VARIANTS = [
  { variant: 'default', label: 'Default' },
  { variant: 'secondary', label: 'Secondary' },
  { variant: 'outline', label: 'Outline' },
  { variant: 'ghost', label: 'Ghost' },
  { variant: 'subtle', label: 'Subtle' },
  { variant: 'destructive', label: 'Destructive' },
] as const;

export function ComponentShowcaseDialog({ open, onOpenChange }: ComponentShowcaseDialogProps) {
  const { theme } = useTheme();
  const [pulseActive, setPulseActive] = React.useState(true);
  const [sampleInput, setSampleInput] = React.useState('苯系物及喷漆房局部排风设施');
  const [sampleStandard, setSampleStandard] = React.useState('gbz-2-1');
  const [strictGate, setStrictGate] = React.useState(true);
  const [includeEvidence, setIncludeEvidence] = React.useState(true);
  const [viewMode, setViewMode] = React.useState<'review' | 'draft' | 'audit'>('review');
  const [densityMode, setDensityMode] = React.useState<'compact' | 'standard'>('compact');

  const tones = Object.entries(STUDIO_TOKENS.semanticTones) as [
    SemanticTone,
    (typeof STUDIO_TOKENS.semanticTones)[SemanticTone],
  ][];

  return (
    <ModalShell
      open={open}
      onOpenChange={onOpenChange}
      maxWidthClassName="sm:max-w-[780px]"
      icon={<Palette className="h-4 w-4" />}
      title={
        <span className="inline-flex flex-wrap items-center gap-2">
          <span>EHS Studio 组件规范与日夜主题画廊</span>
          <Badge variant="ink">v{STUDIO_TOKENS.version}</Badge>
        </span>
      }
      headerActions={<ThemeToggle showLabel />}
      description="统一设计令牌（Semantic Tokens）实时交互验证——点击右上角按钮即可在白昼公文与黑曜夜间模式间无缝切换。"
      subHeader={
        <div className="flex flex-wrap items-center justify-between gap-2 text-xs text-muted-foreground">
          <div className="flex items-center gap-2">
            <StatusDot tone="ready" pulse />
            <span>
              当前主题：<strong className="font-medium text-foreground">{theme === 'dark' ? '夜间模式 (Dark)' : '日间模式 (Light)'}</strong>
            </span>
          </div>
          <div className="flex items-center gap-2 font-mono text-[11px]">
            <span>23 Radix Primitives</span>
            <span>·</span>
            <span>7 Domain Composites</span>
          </div>
        </div>
      }
      footer={
        <>
          <Button
            type="button"
            variant="outline"
            size="sm"
            onClick={() =>
              toast.success('设计系统状态正常', {
                description: `当前已同步 ${theme === 'dark' ? 'Dark' : 'Light'} 语义令牌与 Toast 主题。`,
              })
            }
          >
            测试主题 Toast
          </Button>
          <Button type="button" size="sm" onClick={() => onOpenChange(false)}>
            完成浏览
          </Button>
        </>
      }
    >
      <div className="space-y-6 p-5">
        {/* Section 1: Semantic Color & Status Tokens */}
        <section className="space-y-3">
          <div className="flex items-center justify-between gap-2">
            <div className="flex items-center gap-2">
              <Sparkles className="h-4 w-4 text-primary" />
              <h4 className="text-xs font-semibold tracking-wide text-foreground">
                1. 语义色彩与状态令牌（StatusDot &amp; Badge 8 变体）
              </h4>
            </div>
            <label className="inline-flex cursor-pointer items-center gap-1.5 text-[11.5px] text-muted-foreground">
              <Switch checked={pulseActive} onCheckedChange={setPulseActive} />
              <span>脉冲呼吸</span>
            </label>
          </div>

          <div className="grid grid-cols-1 gap-2 sm:grid-cols-2 lg:grid-cols-3">
            {tones.map(([toneKey, meta]) => (
              <div
                key={toneKey}
                className="flex items-center justify-between gap-2 rounded-md border border-border bg-muted/35 px-3 py-2"
              >
                <div className="flex min-w-0 items-center gap-2">
                  <StatusDot tone={toneKey} pulse={pulseActive && toneKey !== 'muted'} />
                  <span className="truncate text-xs font-medium text-foreground">{meta.label}</span>
                </div>
                <Badge variant={meta.badge}>{toneKey}</Badge>
              </div>
            ))}
          </div>

          <div className="flex flex-wrap items-center gap-2 rounded-md border border-border bg-muted/25 p-3">
            {BADGE_VARIANTS.map((item) => (
              <Badge key={item.variant} variant={item.variant}>
                {item.label}
              </Badge>
            ))}
          </div>
        </section>

        {/* Section 2: Buttons */}
        <section className="space-y-3">
          <div className="flex items-center gap-2">
            <Layers className="h-4 w-4 text-primary" />
            <h4 className="text-xs font-semibold tracking-wide text-foreground">
              2. 按钮族与高密度尺寸体系（6 语义变体 × 3 尺寸）
            </h4>
          </div>

          <div className="space-y-3 rounded-lg border border-border bg-muted/25 p-3.5">
            <div className="flex flex-wrap items-center gap-2">
              {BUTTON_VARIANTS.map((btn) => (
                <Button
                  key={btn.variant}
                  type="button"
                  variant={btn.variant}
                  size="sm"
                  onClick={() => toast.info(`触发按钮变体：${btn.label}`)}
                >
                  {btn.label}
                </Button>
              ))}
            </div>
            <div className="flex flex-wrap items-center gap-2 border-t border-border/70 pt-3">
              <Button type="button" variant="outline" size="xs">
                size=&quot;xs&quot; (28px)
              </Button>
              <Button type="button" variant="outline" size="sm">
                size=&quot;sm&quot; (32px)
              </Button>
              <Button type="button" variant="outline" size="default">
                size=&quot;default&quot; (36px)
              </Button>
              <Button type="button" variant="default" size="sm" disabled>
                Disabled
              </Button>
            </div>
          </div>
        </section>

        {/* Section 3: Form & Selection Primitives */}
        <section className="space-y-3">
          <div className="flex items-center gap-2">
            <SlidersHorizontal className="h-4 w-4 text-primary" />
            <h4 className="text-xs font-semibold tracking-wide text-foreground">
              3. 表单与选择原语（Input / Select / Switch / Checkbox / SegmentedSwitch）
            </h4>
          </div>

          <div className="grid grid-cols-1 gap-3 rounded-lg border border-border bg-muted/25 p-3.5 sm:grid-cols-2">
            <div className="space-y-1.5">
              <label className="text-[11.5px] font-medium text-muted-foreground">
                工程单元 / 危害关键词（Input）
              </label>
              <Input
                value={sampleInput}
                onChange={(e) => setSampleInput(e.target.value)}
                placeholder="输入危害因素或岗位名称..."
              />
            </div>

            <div className="space-y-1.5">
              <label className="text-[11.5px] font-medium text-muted-foreground">
                核心判定标准（Radix Select）
              </label>
              <Select value={sampleStandard} onValueChange={setSampleStandard}>
                <SelectTrigger>
                  <SelectValue placeholder="选择判定标准" />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value="gbz-2-1">GBZ 2.1-2019 化学有害因素限值</SelectItem>
                  <SelectItem value="gbz-2-2">GBZ 2.2-2007 物理因素限值</SelectItem>
                  <SelectItem value="gbz-1">GBZ 1-2010 工业企业设计卫生标准</SelectItem>
                </SelectContent>
              </Select>
            </div>

            <div className="flex flex-wrap items-center gap-4 pt-1">
              <label className="inline-flex cursor-pointer items-center gap-2 text-xs text-foreground">
                <Switch checked={strictGate} onCheckedChange={setStrictGate} />
                <span>强制门禁阻断</span>
              </label>
              <label className="inline-flex cursor-pointer items-center gap-2 text-xs text-foreground">
                <Checkbox
                  checked={includeEvidence}
                  onCheckedChange={(v) => setIncludeEvidence(v === true)}
                />
                <span>附带原件引用锚点</span>
              </label>
            </div>

            <div className="flex flex-wrap items-center justify-between gap-2 pt-1">
              <SegmentedSwitch
                size="sm"
                ariaLabel="视图模式"
                value={viewMode}
                onValueChange={setViewMode}
                options={[
                  { value: 'review', label: '合规审核' },
                  { value: 'draft', label: '公文撰写' },
                  { value: 'audit', label: '终审校对' },
                ]}
              />
              <SegmentedSwitch
                size="xs"
                ariaLabel="密度模式"
                value={densityMode}
                onValueChange={setDensityMode}
                options={[
                  { value: 'compact', label: '紧凑 xs' },
                  { value: 'standard', label: '标准' },
                ]}
              />
            </div>
          </div>
        </section>

        {/* Section 4: Domain Composite Kit */}
        <section className="space-y-3">
          <div className="flex items-center gap-2">
            <ShieldCheck className="h-4 w-4 text-primary" />
            <h4 className="text-xs font-semibold tracking-wide text-foreground">
              4. 职业卫生领域复合组件（EvidenceChip / KpiStatCard / CalloutBanner / SurfaceCard）
            </h4>
          </div>

          {/* EvidenceChip Demo */}
          <div className="space-y-2 rounded-lg border border-border bg-muted/25 p-3.5">
            <div className="text-[11.5px] font-medium text-muted-foreground">
              悬停下方胶囊查看速览卡片，或直接点击胶囊 / 浮窗内按钮触发穿透动作：
            </div>
            <div className="flex flex-wrap items-center gap-2">
              <EvidenceChip
                label="涂装车间工艺设计专篇.pdf"
                subLabel="P.14"
                hasTextLayer
                fullFileName="02_涂装车间工艺设计专篇_2026版.pdf"
                confidenceNote="高置信度溯源 · 已匹配原文 3 处设备排风量参数"
                quoteExcerpt="“喷漆室采用上送下排干式过滤结构，设计面风速 0.45 m/s，排风换气次数 60 次/h。”"
                onOpenFile={() =>
                  toast.success('打开工程原件直览', {
                    description: '定位至：02_涂装车间工艺设计专篇_2026版.pdf 第 14 页',
                  })
                }
              />
              <EvidenceChip
                label="GBZ 2.1-2019"
                subLabel="表1 · 苯"
                fullFileName="GBZ 2.1-2019 工作场所有害因素职业接触限值 第1部分：化学有害因素"
                confidenceNote="现行有效国家职业卫生标准 · 强制性限值条款"
                quoteExcerpt="“苯（CAS 71-43-2）：PC-TWA 6 mg/m³，PC-STEL 10 mg/m³，标注：皮、G1（确认人类致癌物）。”"
                onInspectStandard={(q) =>
                  toast.info('查阅现行国标卡片', {
                    description: `已检索标准条文：${q}`,
                  })
                }
              />
              <EvidenceChip
                size="xs"
                label="《职业病危害因素分类目录》"
                onInspectStandard={(q) => toast.info(`查阅法规目录：${q}`)}
              />
            </div>
          </div>

          {/* KpiStatCard Demo */}
          <div className="grid grid-cols-1 gap-2.5 sm:grid-cols-3">
            <KpiStatCard
              label="识别危害因素总数"
              value={18}
              unit="项"
              badge={<Badge variant="ink">已全量复核</Badge>}
            />
            <KpiStatCard
              label="防护设施合规率"
              value="94.4%"
              badge={<Badge variant="emerald">通过门禁</Badge>}
            />
            <KpiStatCard
              label="高毒阻断违例"
              value={1}
              unit="条待整改"
              badge={<Badge variant="rose">高优先级</Badge>}
            />
          </div>

          {/* CalloutBanner 4 Tones */}
          <div className="grid grid-cols-1 gap-2 sm:grid-cols-2">
            <CalloutBanner tone="info" title="标准依据自动对齐">
              已同步国家卫健委现行 GBZ 系列标准条款与接触限值。
            </CalloutBanner>
            <CalloutBanner tone="success" title="工程底座校验就绪">
              全部 6 份核心工程文件均已提取文本层并建立证据锚点。
            </CalloutBanner>
            <CalloutBanner tone="warn" title="设计建议待专家复核">
              调漆间事故排风换气次数建议由 10 次/h 提升至 ≥12 次/h。
            </CalloutBanner>
            <CalloutBanner tone="danger" title="阻断违例：高毒物料缺联锁">
              剧毒/高毒作业场所须配置独立有毒气体报警与事故排风联锁。
            </CalloutBanner>
          </div>

          {/* SurfaceCard Demo */}
          <SurfaceCard>
            <SurfaceHeader
              icon={<FileCheck2 className="h-4 w-4 text-primary" />}
              title="SurfaceCard 标准化工程信息面板"
              subtitle="统一边框层级、圆角（8px）、页眉动作区与正文字距规范"
              badge={<Badge variant="emerald">Ready</Badge>}
              actions={
                <Button type="button" variant="outline" size="xs">
                  导出清单
                </Button>
              }
            />
            <SurfaceBody className="flex flex-wrap items-center justify-between gap-2 text-xs text-muted-foreground">
              <span>
                所有业务阶段容器均优先组合使用 <code className="rounded bg-muted px-1 py-0.5 font-mono text-foreground">SurfaceCard</code> 与 <code className="rounded bg-muted px-1 py-0.5 font-mono text-foreground">ModalShell</code>，杜绝硬编码亮色背景与弹窗滚动裁切。
              </span>
            </SurfaceBody>
          </SurfaceCard>
        </section>
      </div>
    </ModalShell>
  );
}
