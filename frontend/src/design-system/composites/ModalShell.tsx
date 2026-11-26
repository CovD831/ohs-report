/**
 * EHS Studio 标准化模态框壳体（固定页眉 + 原生顺滑滚动主体 + 固定页脚，彻底规避滚动裁切陷阱）
 */
import * as React from 'react';
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogTitle,
} from '@/components/ui/dialog';
import { cn } from '@/lib/utils';

export interface ModalShellProps {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  title: React.ReactNode;
  description?: React.ReactNode;
  icon?: React.ReactNode;
  headerActions?: React.ReactNode;
  maxWidthClassName?: string;
  subHeader?: React.ReactNode;
  footer?: React.ReactNode;
  children: React.ReactNode;
}

export function ModalShell({
  open,
  onOpenChange,
  title,
  description,
  icon,
  headerActions,
  maxWidthClassName,
  subHeader,
  footer,
  children,
}: ModalShellProps) {
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent
        className={cn(
          'p-0 gap-0 max-h-[82vh] flex flex-col overflow-hidden bg-card dark:bg-zinc-900 text-card-foreground dark:text-zinc-100 border-border',
          maxWidthClassName,
        )}
      >
        <div className="shrink-0 flex items-start justify-between gap-3 border-b border-border px-5 py-3.5 pr-12">
          <div className="flex min-w-0 flex-1 items-start gap-2.5">
            {icon ? (
              <span className="mt-0.5 inline-flex h-7 w-7 shrink-0 items-center justify-center rounded-md border border-border bg-muted/60 text-primary">
                {icon}
              </span>
            ) : null}
            <div className="min-w-0 flex-1 space-y-0.5">
              <DialogTitle className="leading-snug">{title}</DialogTitle>
              {description ? (
                <DialogDescription>{description}</DialogDescription>
              ) : (
                <DialogDescription className="sr-only">模态对话框内容</DialogDescription>
              )}
            </div>
          </div>
          {headerActions ? <div className="shrink-0">{headerActions}</div> : null}
        </div>

        {subHeader ? (
          <div className="shrink-0 border-b border-border/80 bg-muted/40 px-5 py-2.5">
            {subHeader}
          </div>
        ) : null}

        <div className="flex-1 min-h-0 overflow-y-auto overscroll-contain">{children}</div>

        {footer ? (
          <div className="shrink-0 flex items-center justify-end gap-2 border-t border-border bg-muted/30 px-5 py-3">
            {footer}
          </div>
        ) : null}
      </DialogContent>
    </Dialog>
  );
}
