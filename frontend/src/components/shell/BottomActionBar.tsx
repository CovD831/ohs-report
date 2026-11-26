import {
  ArrowRight,
  CheckCircle2,
  Download,
  FileDown,
  Loader2,
  RotateCcw,
  ShieldCheck,
} from 'lucide-react';
import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import {
  Tooltip,
  TooltipContent,
  TooltipTrigger,
} from '@/components/ui/tooltip';
import * as api from '@/lib/api';
import { cn } from '@/lib/utils';
import type { BottomActionBarProps } from '@/types/props';

export function BottomActionBar({
  activeStage,
  summary,
  stage1Draft,
  stage2Draft,
  stage4Draft,
  isCurrentStageDirty,
  onDiscardCurrentStageDraft,
  onStage1SignerChange,
  onStage2SignerChange,
  onStage4SignerChange,
  onApproveGate1,
  onApproveGate2,
  onApproveGate3,
  onExportFormalDocx,
  submitting,
}: BottomActionBarProps) {
  if (activeStage === '03' || !summary) {
    return null;
  }

  const dirtyControls = isCurrentStageDirty ? (
    <div className="flex items-center gap-1.5 shrink-0">
      <Badge variant="amber" className="text-[10.5px] gap-1 py-0.5 px-1.5">
        <span className="w-1.5 h-1.5 rounded-full bg-amber-500" aria-hidden="true" />
        未保存更改
      </Badge>
      {onDiscardCurrentStageDraft ? (
        <Button
          type="button"
          variant="ghost"
          size="xs"
          disabled={submitting}
          onClick={onDiscardCurrentStageDraft}
          className="text-muted-foreground hover:text-foreground gap-1 px-2"
        >
          <RotateCcw className="w-3 h-3" strokeWidth={1.75} />
          放弃修改
        </Button>
      ) : null}
    </div>
  ) : null;

  if (activeStage === '01') {
    const conflictsCount = summary.gate1.conflicts.length;
    const ocrCount = summary.gate1.ocr_checks.length;
    const blockedGapCount = summary.gate1.gap_decisions.filter(
      (g) => (stage1Draft.gapPolicies[g.gap_id] ?? g.policy) === 'block_company',
    ).length;
    const adviceGapCount = summary.gate1.gap_decisions.length - blockedGapCount;
    const isApproved = summary.gate1.status === 'approved';
    const disabledReason =
      blockedGapCount > 0
        ? `当前有 ${blockedGapCount} 项资料缺口设为“阻断成文”，请先导出沟通单催收补齐，或改选“标注建议值放行”`
        : !stage1Draft.signer.trim()
          ? '请先填写签认评价师姓名'
          : null;

    return (
      <footer className="fixed bottom-0 inset-x-0 h-12 z-30 bg-card/95 backdrop-blur supports-[backdrop-filter]:bg-card/85 border-t border-border px-5 flex items-center justify-between gap-4">
        <div className="flex items-center gap-2 min-w-0 text-xs text-muted-foreground tabular-nums">
          <span
            className={cn(
              'w-1.5 h-1.5 rounded-full shrink-0',
              blockedGapCount > 0
                ? 'bg-rose-500'
                : isApproved
                  ? 'bg-emerald-500'
                  : 'bg-blue-600 dark:bg-blue-400',
            )}
          />
          {blockedGapCount > 0 ? (
            <span className="truncate text-rose-700 dark:text-rose-300 font-medium">
              存在 {blockedGapCount} 项阻断型资料缺口 · 需企业补充资料后解锁闸口①
            </span>
          ) : (
            <span className="truncate">
              跨文件冲突 {conflictsCount} 项 · 核验项 {ocrCount} 项 · 转专篇放行 {adviceGapCount} 项
              {isApproved && summary.gate1.approved_by
                ? `（已由 ${summary.gate1.approved_by} 签认）`
                : ''}
            </span>
          )}
        </div>

        <div className="flex items-center gap-2.5 shrink-0">
          {dirtyControls}
          {blockedGapCount > 0 && (
            <Button type="button" variant="outline" size="xs" asChild className="gap-1.5">
              <a
                href={api.getGapLetterUrl(summary.project_id)}
                target="_blank"
                rel="noreferrer"
                download
              >
                <FileDown
                  className="w-3.5 h-3.5 text-rose-600 dark:text-rose-400"
                  strokeWidth={1.75}
                />
                <span>导出补充资料沟通单 (.md)</span>
              </a>
            </Button>
          )}

          <div className="flex items-center gap-1.5">
            <label
              htmlFor="gate1-signer-input"
              className="text-xs text-muted-foreground hidden md:inline shrink-0"
            >
              签认人
            </label>
            <Input
              id="gate1-signer-input"
              value={stage1Draft.signer}
              onChange={(e) => onStage1SignerChange(e.target.value)}
              placeholder="评价师姓名"
              className="h-7 w-36 text-xs"
            />
          </div>

          <Tooltip>
            <TooltipTrigger asChild>
              <span className="inline-flex">
                <Button
                  type="button"
                  size="sm"
                  disabled={submitting || blockedGapCount > 0 || !stage1Draft.signer.trim()}
                  onClick={() => void onApproveGate1()}
                  className="gap-1.5"
                >
                  {submitting ? (
                    <Loader2 className="w-3.5 h-3.5 animate-spin" />
                  ) : isApproved ? (
                    <CheckCircle2 className="w-3.5 h-3.5" strokeWidth={1.75} />
                  ) : (
                    <ArrowRight className="w-3.5 h-3.5" strokeWidth={1.75} />
                  )}
                  <span>
                    {isApproved ? '更新收资裁决' : '确认收资裁决 · 解锁 02 方案契约'}
                  </span>
                </Button>
              </span>
            </TooltipTrigger>
            {disabledReason && (
              <TooltipContent side="top" align="end" className="max-w-xs text-xs">
                {disabledReason}
              </TooltipContent>
            )}
          </Tooltip>
        </div>
      </footer>
    );
  }

  if (activeStage === '02') {
    const inScopeCount = stage2Draft.unitContracts.filter((u) => u.in_scope).length;
    const totalUnits = stage2Draft.unitContracts.length;
    const focusCount = stage2Draft.focusHazards.length;
    const chapterCount = stage2Draft.projectNature === '新建' ? 11 : 12;
    const isApproved = summary.gate2.status === 'approved';
    const disabledReason =
      inScopeCount === 0
        ? '请至少勾选 1 个纳入评价范围的评价单元'
        : !stage2Draft.signer.trim()
          ? '请先填写方案签认人姓名'
          : null;

    return (
      <footer className="fixed bottom-0 inset-x-0 h-12 z-30 bg-card/95 backdrop-blur supports-[backdrop-filter]:bg-card/85 border-t border-border px-5 flex items-center justify-between gap-4">
        <div className="flex items-center gap-2 min-w-0 text-xs text-muted-foreground tabular-nums">
          <span
            className={cn(
              'w-1.5 h-1.5 rounded-full shrink-0',
              inScopeCount === 0
                ? 'bg-rose-500'
                : isApproved
                  ? 'bg-emerald-500'
                  : 'bg-blue-600 dark:bg-blue-400',
            )}
          />
          <span className="truncate">
            纳入评价单元 <strong className="font-medium text-foreground">{inScopeCount}</strong>/
            {totalUnits} 个
            {' · '}重点评价因子{' '}
            <strong className="font-medium text-foreground">{focusCount}</strong> 项
            {' · '}
            <strong className="font-medium text-foreground">{chapterCount}章</strong>体例
          </span>
        </div>

        <div className="flex items-center gap-2.5 shrink-0">
          {dirtyControls}
          <div className="flex items-center gap-1.5">
            <label
              htmlFor="gate2-signer-input"
              className="text-xs text-muted-foreground hidden md:inline shrink-0"
            >
              签认人
            </label>
            <Input
              id="gate2-signer-input"
              value={stage2Draft.signer}
              onChange={(e) => onStage2SignerChange(e.target.value)}
              placeholder="评价师姓名"
              className="h-7 w-36 text-xs"
            />
          </div>

          <Tooltip>
            <TooltipTrigger asChild>
              <span className="inline-flex">
                <Button
                  type="button"
                  size="sm"
                  disabled={submitting || inScopeCount === 0 || !stage2Draft.signer.trim()}
                  onClick={() => void onApproveGate2()}
                  className="gap-1.5"
                >
                  {submitting ? (
                    <Loader2 className="w-3.5 h-3.5 animate-spin" />
                  ) : isApproved ? (
                    <CheckCircle2 className="w-3.5 h-3.5" strokeWidth={1.75} />
                  ) : (
                    <ArrowRight className="w-3.5 h-3.5" strokeWidth={1.75} />
                  )}
                  <span>
                    {isApproved ? '更新方案契约' : '冻结评价方案契约 · 进入 03 纸面精修'}
                  </span>
                </Button>
              </span>
            </TooltipTrigger>
            {disabledReason && (
              <TooltipContent side="top" align="end" className="max-w-xs text-xs">
                {disabledReason}
              </TooltipContent>
            )}
          </Tooltip>
        </div>
      </footer>
    );
  }

  // Stage 04
  const auditPassed = summary.gate3.audit_gate_passed;
  const violationCount = summary.gate3.remaining_violation_count;
  const advisoryCount = summary.gate3.design_advisories.length;
  const gate3Approved = summary.gate3.status === 'approved';
  const ackReady = advisoryCount === 0 || stage4Draft.ackDesignAdvisories;

  const approveDisabledReason = !auditPassed
    ? `AuditGate 仍有 ${violationCount} 项阻断违例，请先返回 03 纸面精修消缺`
    : !ackReady
      ? '请先在页面中勾选确认已逐项复核设计建议值'
      : !stage4Draft.signer.trim()
        ? '请先填写技术负责人签认姓名'
        : null;

  return (
    <footer className="fixed bottom-0 inset-x-0 h-12 z-30 bg-card/95 backdrop-blur supports-[backdrop-filter]:bg-card/85 border-t border-border px-5 flex items-center justify-between gap-4">
      <div className="flex items-center gap-2 min-w-0 text-xs text-muted-foreground tabular-nums">
        <span
          className={cn(
            'w-1.5 h-1.5 rounded-full shrink-0',
            !auditPassed ? 'bg-rose-500' : gate3Approved ? 'bg-emerald-500' : 'bg-amber-500',
          )}
        />
        <span className="truncate">
          AuditGate：
          {auditPassed ? (
            <strong className="font-medium text-emerald-700 dark:text-emerald-400">
              门禁全部通过
            </strong>
          ) : (
            <strong className="font-medium text-rose-700 dark:text-rose-400">
              剩余 {violationCount} 项违例
            </strong>
          )}
          {' · '}
          {advisoryCount > 0 ? (
            <span>
              设计建议值 {advisoryCount} 项（
              {stage4Draft.ackDesignAdvisories ? '已复核确认' : '待勾选复核'}）
            </span>
          ) : (
            <span>无待转设计专篇建议值</span>
          )}
        </span>
      </div>

      <div className="flex items-center gap-2.5 shrink-0">
        {dirtyControls}
        <div className="flex items-center gap-1.5">
          <label
            htmlFor="gate3-signer-input"
            className="text-xs text-muted-foreground hidden md:inline shrink-0"
          >
            技术负责人
          </label>
          <Input
            id="gate3-signer-input"
            value={stage4Draft.signer}
            onChange={(e) => onStage4SignerChange(e.target.value)}
            placeholder="终审签发人"
            className="h-7 w-36 text-xs"
          />
        </div>

        {!gate3Approved && (
          <Tooltip>
            <TooltipTrigger asChild>
              <span className="inline-flex">
                <Button
                  type="button"
                  variant="outline"
                  size="sm"
                  disabled={
                    submitting || !auditPassed || !ackReady || !stage4Draft.signer.trim()
                  }
                  onClick={() => void onApproveGate3()}
                  className="gap-1.5"
                >
                  {submitting ? (
                    <Loader2 className="w-3.5 h-3.5 animate-spin" />
                  ) : (
                    <ShieldCheck
                      className="w-3.5 h-3.5 text-emerald-600 dark:text-emerald-400"
                      strokeWidth={1.75}
                    />
                  )}
                  <span>签署终审放行 (Gate 3)</span>
                </Button>
              </span>
            </TooltipTrigger>
            {approveDisabledReason && (
              <TooltipContent side="top" align="end" className="max-w-xs text-xs">
                {approveDisabledReason}
              </TooltipContent>
            )}
          </Tooltip>
        )}

        <Tooltip>
          <TooltipTrigger asChild>
            <span className="inline-flex">
              <Button
                type="button"
                size="sm"
                disabled={submitting || !gate3Approved}
                onClick={() => void onExportFormalDocx()}
                className="gap-1.5"
              >
                {submitting ? (
                  <Loader2 className="w-3.5 h-3.5 animate-spin" />
                ) : (
                  <Download className="w-3.5 h-3.5" strokeWidth={1.75} />
                )}
                <span>导出正式备案报告 (.docx)</span>
              </Button>
            </span>
          </TooltipTrigger>
          {!gate3Approved && (
            <TooltipContent side="top" align="end" className="max-w-xs text-xs">
              正式备案版导出需先完成 Gate 3 终审签发（可在页面中导出带水印草稿预览）
            </TooltipContent>
          )}
        </Tooltip>
      </div>
    </footer>
  );
}
