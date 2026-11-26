# EHS Studio Design System (`@/design-system`)

EHS Quiet Regulatory Studio 统一组件库与日夜双主题设计规范（`v2.4.0`）。面向高密度职业卫生评价报告编制、合规审查与证据溯源工作台，提供完整的语义令牌、防溢出安全原语和标准化领域复合组件。

## 架构分层

```text
frontend/src/
├── index.css                             # Light / Dark CSS 变量真源（--background, --card, --popover, --border...）
├── components/ui/                        # 23 个原子 Radix UI 原语（全量适配语义令牌与防溢出）
└── design-system/
    ├── tokens.ts                         # 尺寸阶梯、圆角与 5 级合规语义映射（STUDIO_TOKENS）
    ├── theme.tsx                         # 日夜双主题上下文（ThemeProvider / useTheme / ThemeToggle）
    ├── composites/                       # 7 大标准化业务复合组件
    │   ├── StatusDot.tsx                 # 语义状态圆点（支持脉冲动画）
    │   ├── SurfaceCard.tsx               # 表面容器卡片族（SurfaceCard / SurfaceHeader / SurfaceBody）
    │   ├── KpiStatCard.tsx               # 高密度等宽数字 KPI 指标卡
    │   ├── CalloutBanner.tsx             # 4 级语义合规提示横幅（info / warn / danger / success）
    │   ├── ModalShell.tsx                # 固定页眉 + 原生滚动主体 + 固定页脚模态壳体
    │   ├── EvidenceChip.tsx              # 工程原件 & 国标溯源胶囊（悬停速览 + 一键穿透直览）
    │   └── SegmentedSwitch.tsx           # 标准化分段胶囊切换器
    ├── ComponentShowcaseDialog.tsx       # 实时交互组件库画廊（内置日夜切换即时演示）
    ├── index.ts                          # 统一桶导出入口
    └── README.md                         # 本规范文档
```

## 核心工程铁律

### 1. 全量语义令牌（禁止硬编码亮色类名）
- 所有表面、浮层、边框、文字均使用语义类：`bg-background`、`bg-card`、`bg-popover`、`bg-muted`、`border-border`、`border-input`、`text-foreground`、`text-muted-foreground`、`focus:bg-accent`。
- 语义徽标（`Badge` 的 `ink` / `amber` / `emerald` / `rose`）与提示横幅（`CalloutBanner`）均已同时校准 Light 与 Dark 对比度。
- `Toaster`（`sonner.tsx`）自动订阅 `useTheme()`，全局通知随日夜模式同步切换。

### 2. 防溢出与视口碰撞安全
- **`ScrollArea` (`scroll-area.tsx`)**：`ScrollAreaPrimitive.Viewport` 强制携带 `max-h-[inherit]`，确保 `<ScrollArea className="max-h-...">` 永远正常内部滚动而非撑破裁切。
- **`Dialog` (`dialog.tsx`)**：`DialogContent` 默认携带 `max-h-[88vh] overflow-y-auto`。复杂长表单/详情弹窗推荐使用 `ModalShell`，以 `flex-1 min-h-0 overflow-y-auto overscroll-contain` 提供固定页眉/页脚与原生顺滑滚动体验。
- **`Popover` / `HoverCard` / `DropdownMenu`**：默认设置 `collisionPadding={12}` 及 `max-h-[min(440px,var(--radix-popper-available-height,440px))] overflow-y-auto`，避免高浮层在视口边缘被截断。

## 快速使用示例

```tsx
import {
  Badge,
  Button,
  CalloutBanner,
  EvidenceChip,
  KpiStatCard,
  ModalShell,
  SegmentedSwitch,
  StatusDot,
  SurfaceBody,
  SurfaceCard,
  SurfaceHeader,
  ThemeToggle,
} from '@/design-system';
```

### 模态框推荐写法（`ModalShell`）

```tsx
<ModalShell
  open={open}
  onOpenChange={setOpen}
  maxWidthClassName="sm:max-w-[720px]"
  title="危害因素限值复核"
  description="依据 GBZ 2.1-2019 核对接触限值与防护设施"
  footer={<Button size="sm" onClick={() => setOpen(false)}>关闭</Button>}
>
  <div className="p-5 space-y-4">{/* 超长内容自动顺滑滚动 */}</div>
</ModalShell>
```

### 溯源胶囊推荐写法（`EvidenceChip`）

```tsx
<EvidenceChip
  label="GBZ 2.1-2019"
  subLabel="表1"
  quoteExcerpt="苯：PC-TWA 6 mg/m³，PC-STEL 10 mg/m³。"
  onInspectStandard={(query) => openStandardDrawer(query)}
/>
```

## 实时组件画廊

可通过 `<ComponentShowcaseDialog open={open} onOpenChange={setOpen} />` 随时在工作台内唤起交互式设计系统预览与日夜主题对比验证。
