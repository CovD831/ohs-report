/**
 * EHS Studio 高密度核心指标 KPI 卡片（内置等宽数字排版）
 */
import * as React from 'react';
import { cn } from '@/lib/utils';

export interface KpiStatCardProps {
  label: string;
  value: React.ReactNode;
  unit?: string;
  badge?: React.ReactNode;
  className?: string;
}

export function KpiStatCard({ label, value, unit, badge, className }: KpiStatCardProps) {
  return (
    <div
      className={cn(
        'flex flex-col justify-between gap-2 rounded-lg border border-border bg-card px-3.5 py-2.5 text-card-foreground shadow-sm',
        className,
      )}
    >
      <div className="flex items-center justify-between gap-2">
        <span className="truncate text-[11.5px] font-medium text-muted-foreground">{label}</span>
        {badge ? <div className="shrink-0">{badge}</div> : null}
      </div>
      <div className="flex items-baseline gap-1.5 tabular-nums">
        <span className="text-xl font-semibold leading-none tracking-tight text-foreground">
          {value}
        </span>
        {unit ? <span className="text-xs font-normal text-muted-foreground">{unit}</span> : null}
      </div>
    </div>
  );
}
