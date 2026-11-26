/**
 * EHS Studio 统一设计系统（@ehs/ui）— 设计令牌与语义映射唯一真源
 */

export const STUDIO_TOKENS = {
  name: 'EHS Quiet Regulatory Studio Design System',
  version: '2.4.0',
  heights: {
    xs: 'h-6 (24px)',
    sm: 'h-7 (28px)',
    md: 'h-8 (32px)',
    lg: 'h-9 (36px)',
    bar: 'h-12 (48px)',
  },
  radii: {
    pill: 'rounded (4px)',
    control: 'rounded-md (6px)',
    surface: 'rounded-lg (8px)',
  },
  semanticTones: {
    ready: {
      label: '合规通过 / 已就绪',
      dot: 'bg-emerald-500',
      badge: 'emerald',
    },
    warn: {
      label: '设计建议 / 待复核',
      dot: 'bg-amber-500',
      badge: 'amber',
    },
    alert: {
      label: '阻断违例 / 高毒预警',
      dot: 'bg-rose-500',
      badge: 'rose',
    },
    active: {
      label: '权威国标 / 重点评价',
      dot: 'bg-blue-600 dark:bg-blue-400',
      badge: 'ink',
    },
    muted: {
      label: '待生成 / 辅助信息',
      dot: 'bg-zinc-400 dark:bg-zinc-500',
      badge: 'muted',
    },
  },
} as const;

export type SemanticTone = keyof typeof STUDIO_TOKENS.semanticTones;
