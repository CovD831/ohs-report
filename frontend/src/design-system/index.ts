/**
 * EHS Studio 统一设计系统（@ehs/ui）— 单一入口桶导出
 *
 * 包含：
 * 1. 设计令牌（STUDIO_TOKENS / SemanticTone）
 * 2. 日夜双主题引擎（ThemeProvider / useTheme / ThemeToggle）
 * 3. 7 大领域复合组件（StatusDot / SurfaceCard / KpiStatCard / CalloutBanner / ModalShell / EvidenceChip / SegmentedSwitch）
 * 4. 实时交互组件库画廊（ComponentShowcaseDialog）
 * 5. 23 个原子 Radix UI 原语（全量支持 Light / Dark 语义令牌与防溢出保护）
 */

// 1. Design Tokens & Theme Engine
export * from './tokens';
export * from './theme';

// 2. Standardized Domain Composites
export * from './composites/StatusDot';
export * from './composites/SurfaceCard';
export * from './composites/KpiStatCard';
export * from './composites/CalloutBanner';
export * from './composites/ModalShell';
export * from './composites/EvidenceChip';
export * from './composites/SegmentedSwitch';

// 3. Interactive Component Showcase
export * from './ComponentShowcaseDialog';

// 4. All 23 Atomic Radix UI Primitives
export * from '@/components/ui/badge';
export * from '@/components/ui/button';
export * from '@/components/ui/checkbox';
export * from '@/components/ui/collapsible';
export * from '@/components/ui/command';
export * from '@/components/ui/dialog';
export * from '@/components/ui/dropdown-menu';
export * from '@/components/ui/hover-card';
export * from '@/components/ui/input';
export * from '@/components/ui/popover';
export * from '@/components/ui/progress';
export * from '@/components/ui/resizable';
export * from '@/components/ui/scroll-area';
export * from '@/components/ui/select';
export * from '@/components/ui/separator';
export * from '@/components/ui/sheet';
export * from '@/components/ui/skeleton';
export * from '@/components/ui/sonner';
export * from '@/components/ui/switch';
export * from '@/components/ui/table';
export * from '@/components/ui/tabs';
export * from '@/components/ui/textarea';
export * from '@/components/ui/tooltip';
