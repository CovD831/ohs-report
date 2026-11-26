/**
 * EHS Studio 标准化分段切换胶囊（支持紧凑/常规双尺寸与图标/徽标插槽）
 */
import * as React from 'react';
import { cn } from '@/lib/utils';

export interface SegmentedOption<T extends string = string> {
  value: T;
  label: React.ReactNode;
  icon?: React.ReactNode;
  badge?: React.ReactNode;
  disabled?: boolean;
}

export interface SegmentedSwitchProps<T extends string = string> {
  options: readonly SegmentedOption<T>[];
  value: T;
  onValueChange: (value: T) => void;
  size?: 'xs' | 'sm';
  className?: string;
  ariaLabel?: string;
}

export function SegmentedSwitch<T extends string = string>({
  options,
  value,
  onValueChange,
  size = 'sm',
  className,
  ariaLabel,
}: SegmentedSwitchProps<T>) {
  return (
    <div
      role="radiogroup"
      aria-label={ariaLabel}
      className={cn(
        'inline-flex items-center rounded-md border border-border/80 bg-muted p-0.5 text-muted-foreground',
        size === 'xs' ? 'h-7' : 'h-8',
        className,
      )}
    >
      {options.map((opt) => {
        const active = opt.value === value;
        return (
          <button
            key={opt.value}
            type="button"
            role="radio"
            aria-checked={active}
            disabled={opt.disabled}
            onClick={() => onValueChange(opt.value)}
            className={cn(
              'inline-flex h-full items-center justify-center gap-1.5 whitespace-nowrap rounded-[5px] font-medium transition-all select-none',
              'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring disabled:pointer-events-none disabled:opacity-50',
              size === 'xs' ? 'px-2 text-[11.5px]' : 'px-2.5 text-xs',
              active
                ? 'bg-card text-foreground shadow-sm'
                : 'text-muted-foreground hover:text-foreground',
            )}
          >
            {opt.icon ? <span className="shrink-0">{opt.icon}</span> : null}
            <span>{opt.label}</span>
            {opt.badge ? <span className="shrink-0">{opt.badge}</span> : null}
          </button>
        );
      })}
    </div>
  );
}
