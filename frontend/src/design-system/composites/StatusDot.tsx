/**
 * EHS Studio 语义状态圆点（支持脉冲呼吸动画）
 */
import { STUDIO_TOKENS, type SemanticTone } from '@/design-system/tokens';
import { cn } from '@/lib/utils';

export interface StatusDotProps {
  tone?: SemanticTone;
  pulse?: boolean;
  className?: string;
}

export function StatusDot({ tone = 'muted', pulse = false, className }: StatusDotProps) {
  const dotColor = STUDIO_TOKENS.semanticTones[tone].dot;

  return (
    <span
      aria-hidden="true"
      className={cn('relative inline-flex h-2 w-2 shrink-0 items-center justify-center', className)}
    >
      {pulse ? (
        <span
          className={cn(
            'absolute inline-flex h-full w-full animate-ping rounded-full opacity-75',
            dotColor,
          )}
        />
      ) : null}
      <span className={cn('relative inline-flex h-2 w-2 rounded-full', dotColor)} />
    </span>
  );
}
