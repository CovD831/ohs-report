/**
 * EHS Studio 语义提示横幅（四级合规提示，日夜双主题校准）
 */
import * as React from 'react';
import { AlertTriangle, CheckCircle2, Info, ShieldAlert } from 'lucide-react';
import { cn } from '@/lib/utils';

export type CalloutTone = 'info' | 'warn' | 'danger' | 'success';

export interface CalloutBannerProps {
  tone?: CalloutTone;
  title?: React.ReactNode;
  children?: React.ReactNode;
  icon?: React.ReactNode;
  actions?: React.ReactNode;
  className?: string;
}

const TONE_STYLES: Record<
  CalloutTone,
  { container: string; iconColor: string; DefaultIcon: React.ComponentType<{ className?: string }> }
> = {
  info: {
    container:
      'border-blue-200/90 bg-blue-50/75 text-blue-950 dark:border-blue-800/70 dark:bg-blue-950/40 dark:text-blue-100',
    iconColor: 'text-blue-600 dark:text-blue-400',
    DefaultIcon: Info,
  },
  warn: {
    container:
      'border-amber-200/90 bg-amber-50/80 text-amber-950 dark:border-amber-800/70 dark:bg-amber-950/40 dark:text-amber-100',
    iconColor: 'text-amber-600 dark:text-amber-400',
    DefaultIcon: AlertTriangle,
  },
  danger: {
    container:
      'border-rose-200/90 bg-rose-50/80 text-rose-950 dark:border-rose-800/70 dark:bg-rose-950/40 dark:text-rose-100',
    iconColor: 'text-rose-600 dark:text-rose-400',
    DefaultIcon: ShieldAlert,
  },
  success: {
    container:
      'border-emerald-200/90 bg-emerald-50/80 text-emerald-950 dark:border-emerald-800/70 dark:bg-emerald-950/40 dark:text-emerald-100',
    iconColor: 'text-emerald-600 dark:text-emerald-400',
    DefaultIcon: CheckCircle2,
  },
};

export function CalloutBanner({
  tone = 'info',
  title,
  children,
  icon,
  actions,
  className,
}: CalloutBannerProps) {
  const { container, iconColor, DefaultIcon } = TONE_STYLES[tone];

  return (
    <div
      role={tone === 'danger' || tone === 'warn' ? 'alert' : 'status'}
      className={cn(
        'flex items-start gap-2.5 rounded-lg border px-3.5 py-2.5 text-xs leading-relaxed',
        container,
        className,
      )}
    >
      <span className={cn('mt-0.5 shrink-0', iconColor)}>
        {icon ?? <DefaultIcon className="h-4 w-4" />}
      </span>
      <div className="min-w-0 flex-1 space-y-0.5">
        {title ? <div className="font-semibold leading-snug">{title}</div> : null}
        {children ? <div className="text-[12px] opacity-90">{children}</div> : null}
      </div>
      {actions ? <div className="flex shrink-0 items-center gap-1.5">{actions}</div> : null}
    </div>
  );
}
