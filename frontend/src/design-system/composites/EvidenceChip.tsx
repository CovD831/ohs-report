/**
 * EHS Studio 工程证据与国标溯源胶囊（支持自动识别标准/原件、悬停速览与一键穿透直览）
 */
import * as React from 'react';
import { ArrowRight, BookOpen, CheckCircle2, FileText } from 'lucide-react';
import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import { HoverCard, HoverCardContent, HoverCardTrigger } from '@/components/ui/hover-card';
import { cn } from '@/lib/utils';

export interface EvidenceChipProps {
  label: string;
  subLabel?: string | null;
  kind?: 'auto' | 'file' | 'standard';
  hasTextLayer?: boolean;
  quoteExcerpt?: string | null;
  confidenceNote?: string | null;
  fullFileName?: string | null;
  onOpenFile?: () => void;
  onInspectStandard?: (stdQuery: string) => void;
  size?: 'xs' | 'sm';
  className?: string;
}

const FILE_EXT_RE = /\.(pdf|docx?|xlsx?|csv|zip|png|jpe?g|webp)$/i;
const STANDARD_RE = /(?:^(?:GBZ|GB|AQ|WS|HJ|HG|SH)|《.*(?:标准|规范|导则|目录|条例|法)》)/;

export function EvidenceChip({
  label,
  subLabel,
  kind = 'auto',
  hasTextLayer,
  quoteExcerpt,
  confidenceNote,
  fullFileName,
  onOpenFile,
  onInspectStandard,
  size = 'sm',
  className,
}: EvidenceChipProps) {
  const [hoverOpen, setHoverOpen] = React.useState(false);

  const isStandard =
    kind === 'standard' ||
    (kind !== 'file' && !FILE_EXT_RE.test(fullFileName || label) && STANDARD_RE.test(label));

  const cleanStdQuery = React.useMemo(
    () => label.replace(/^[《「【]+|[》」】]+$/g, '').trim(),
    [label],
  );

  const canAct = isStandard ? Boolean(onInspectStandard) : Boolean(onOpenFile);
  const hasPopoverDetails = Boolean(fullFileName || quoteExcerpt || confidenceNote);

  const handleAction = React.useCallback(
    (e: React.MouseEvent<HTMLButtonElement>) => {
      e.stopPropagation();
      setHoverOpen(false);
      if (isStandard) {
        onInspectStandard?.(cleanStdQuery);
      } else {
        onOpenFile?.();
      }
    },
    [cleanStdQuery, isStandard, onInspectStandard, onOpenFile],
  );

  const chipButton = (
    <button
      type="button"
      onClick={handleAction}
      className={cn(
        'inline-flex max-w-full items-center rounded border font-medium transition-colors select-none',
        'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring focus-visible:ring-offset-1 focus-visible:ring-offset-background',
        size === 'xs' ? 'h-5 gap-1 px-1.5 text-[11px]' : 'h-6 gap-1.5 px-2 text-xs',
        isStandard
          ? 'border-blue-200/90 bg-blue-50/75 text-blue-700 hover:bg-blue-100/80 dark:border-blue-800/70 dark:bg-blue-950/55 dark:text-blue-300 dark:hover:bg-blue-900/60'
          : 'border-border bg-muted/70 text-foreground hover:bg-accent dark:bg-muted/50',
        canAct ? 'cursor-pointer' : 'cursor-default',
        className,
      )}
    >
      {isStandard ? (
        <BookOpen className={cn('shrink-0', size === 'xs' ? 'h-3 w-3' : 'h-3.5 w-3.5')} />
      ) : (
        <FileText
          className={cn(
            'shrink-0 text-muted-foreground',
            size === 'xs' ? 'h-3 w-3' : 'h-3.5 w-3.5',
          )}
        />
      )}
      <span className="truncate">{label}</span>
      {subLabel ? (
        <span className="shrink-0 font-mono text-[10.5px] text-muted-foreground">{subLabel}</span>
      ) : null}
      {hasTextLayer ? (
        <span
          title="已解析全文文本层"
          className="h-1.5 w-1.5 shrink-0 rounded-full bg-emerald-500"
        />
      ) : null}
    </button>
  );

  if (!hasPopoverDetails) {
    return chipButton;
  }

  return (
    <HoverCard open={hoverOpen} onOpenChange={setHoverOpen} openDelay={120} closeDelay={150}>
      <HoverCardTrigger asChild>{chipButton}</HoverCardTrigger>
      <HoverCardContent className="w-80 space-y-2.5">
        <div className="flex items-start justify-between gap-2">
          <div className="flex min-w-0 items-center gap-1.5">
            {isStandard ? (
              <BookOpen className="h-3.5 w-3.5 shrink-0 text-primary" />
            ) : (
              <FileText className="h-3.5 w-3.5 shrink-0 text-primary" />
            )}
            <Badge variant={isStandard ? 'ink' : 'muted'}>
              {isStandard ? '现行国标规范' : '工程溯源原件'}
            </Badge>
          </div>
          {hasTextLayer ? (
            <Badge variant="emerald" className="shrink-0">
              <CheckCircle2 className="h-2.5 w-2.5" />
              文本层
            </Badge>
          ) : null}
        </div>

        <div className="space-y-0.5">
          <div className="break-all text-xs font-semibold leading-snug text-foreground">
            {fullFileName || label}
          </div>
          {subLabel ? (
            <div className="font-mono text-[11px] text-muted-foreground">{subLabel}</div>
          ) : null}
        </div>

        {confidenceNote ? (
          <div className="rounded-md border border-border/80 bg-muted/50 px-2.5 py-1.5 text-[11.5px] leading-relaxed text-muted-foreground">
            {confidenceNote}
          </div>
        ) : null}

        {quoteExcerpt ? (
          <blockquote className="border-l-2 border-primary/50 pl-2.5 text-[11.5px] leading-relaxed text-muted-foreground">
            {quoteExcerpt}
          </blockquote>
        ) : null}

        {canAct ? (
          <Button
            type="button"
            variant="outline"
            size="xs"
            className="w-full justify-between text-primary border-primary/30 hover:bg-primary/10 hover:text-primary"
            onClick={handleAction}
          >
            <span>{isStandard ? '查阅现行国标卡片 →' : '点击直览原件 →'}</span>
            <ArrowRight className="h-3.5 w-3.5" />
          </Button>
        ) : null}
      </HoverCardContent>
    </HoverCard>
  );
}
