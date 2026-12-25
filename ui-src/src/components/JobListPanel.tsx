import { useEffect, useLayoutEffect, useRef, useState, type ReactNode } from 'react';
import { OpticalCollapse, OpticalScrollArea } from '../optical/react/index';
import type { JobRecord } from '../types';
import {
  canApplyJob,
  canDiscardJob,
  canUndoJob,
  copyTextSafe,
  formatCacheHitRate,
  formatDiffStatCompact,
  formatDuration,
  formatElapsed,
  formatErrorBadge,
  formatFullTimestamp,
  formatShortId,
  formatTimestamp,
  formatTps,
  getAcceptanceBadgeClass,
  getJobCacheHitRate,
  getJobVerifyBadges,
  getStatusMeta,
  isPartialSalvageJob,
  isReapplyJob,
} from '../utils/format';

export interface JobListPanelProps {
  jobs: JobRecord[];
  totalCount?: number;
  visibleCount?: number;
  expandedJobId?: string | null;
  expandedJobDetail?: JobRecord | null;
  busyJobId: string | null;
  onSelect: (jobId: string) => void;
  onToggleExpand?: (jobId: string) => void;
  renderExpandedBody?: (job: JobRecord) => ReactNode;
  onStop: (jobId: string) => void;
  onApply: (jobId: string, force?: boolean) => void;
  onUndo: (jobId: string) => void;
  onDiscard: (jobId: string) => void;
  onLoadMore?: () => void;
  onResetLimit?: () => void;
  stepSize?: number;
  nowMs?: number;
  emptyMessage?: string;
  onToast?: (type: 'info' | 'success' | 'warning' | 'error', title: string, desc?: string) => void;
}

function formatJobDuration(job: JobRecord): string {
  return job.duration_ms != null ? formatDuration(job.duration_ms) : '—';
}

function jobTimestamp(job: JobRecord): { short: string; full: string } {
  const ts = job.finished_at ?? job.created_at;
  const label = job.finished_at ? '完成于' : '开始于';
  return {
    short: formatTimestamp(ts),
    full: ts ? `${label} ${formatFullTimestamp(ts)}` : '',
  };
}

function jobHeadline(job: JobRecord): string {
  const prompt = (job.prompt_preview || job.prompt || '').replace(/\s+/g, ' ').trim();
  if (prompt) return prompt;
  const raw = (job.summary || '').replace(/\s+/g, ' ').trim();
  if (raw) return raw;
  if (job.status === 'running') return '正在后台执行…';
  if (job.error?.message) return job.error.message;
  return '无摘要输出';
}

interface PrimaryActionSpec {
  label: string;
  variant: 'primary' | 'tonal';
  onClick: () => void;
}

type ActionButtonVariant = 'primary' | 'tonal' | 'ghost';

function actionButtonClass(variant: ActionButtonVariant): string {
  const paddingClass = variant === 'ghost' ? 'px-2.5 py-1' : 'px-3 py-1';
  return `optical-btn-${variant} inline-flex items-center justify-center whitespace-nowrap rounded-full ${paddingClass} text-[11px] leading-tight font-medium cursor-pointer disabled:cursor-not-allowed disabled:opacity-50`;
}

function resolvePrimaryAction(
  job: JobRecord,
  handlers: {
    onStop: (jobId: string) => void;
    onApply: (jobId: string, force?: boolean) => void;
    onUndo: (jobId: string) => void;
  },
): PrimaryActionSpec | null {
  if (job.status === 'running') {
    return {
      label: '停止',
      variant: 'tonal',
      onClick: () => handlers.onStop(job.job_id),
    };
  }
  if (job.has_recoverable_changes) {
    return {
      label: '强制恢复',
      variant: 'primary',
      onClick: () => handlers.onApply(job.job_id, true),
    };
  }
  if (canApplyJob(job)) {
    return {
      label: isReapplyJob(job) ? '重新应用' : isPartialSalvageJob(job) ? '审阅应用' : '应用',
      variant: 'primary',
      onClick: () => handlers.onApply(job.job_id),
    };
  }
  if (canUndoJob(job)) {
    return {
      label: '撤回',
      variant: 'primary',
      onClick: () => handlers.onUndo(job.job_id),
    };
  }
  return null;
}

const PROMPT_PREVIEW_MAX_H = 36;
const PROMPT_FULL_MAX_H = 224;

interface AccordionJobCardProps {
  job: JobRecord;
  isExpanded: boolean;
  isBusy: boolean;
  onSelect: (jobId: string) => void;
  onToggleExpand?: (jobId: string) => void;
  renderExpandedBody?: (job: JobRecord) => ReactNode;
  onStop: (jobId: string) => void;
  onApply: (jobId: string, force?: boolean) => void;
  onUndo: (jobId: string) => void;
  onDiscard: (jobId: string) => void;
  nowMs?: number;
  detailedJob?: JobRecord | null;
  onToast?: (type: 'info' | 'success' | 'warning' | 'error', title: string, desc?: string) => void;
}

function AccordionJobCard({
  job,
  isExpanded,
  isBusy,
  onSelect,
  onToggleExpand,
  renderExpandedBody,
  onStop,
  onApply,
  onUndo,
  onDiscard,
  nowMs,
  detailedJob,
  onToast,
}: AccordionJobCardProps) {
  const headerRef = useRef<HTMLDivElement>(null);
  const headerSlotRef = useRef<HTMLSpanElement>(null);
  const dockRef = useRef<HTMLDivElement>(null);
  const promptViewportWrapRef = useRef<HTMLDivElement>(null);
  const promptContentRef = useRef<HTMLDivElement>(null);
  const readyRef = useRef(false);

  const [promptExpanded, setPromptExpanded] = useState(false);
  const [promptAnimate, setPromptAnimate] = useState(false);
  const [promptCopied, setPromptCopied] = useState(false);
  const [promptContentHeight, setPromptContentHeight] = useState(0);

  const resolvedJob =
    isExpanded && detailedJob?.job_id === job.job_id ? { ...job, ...detailedJob } : job;
  const promptText = resolvedJob.prompt || resolvedJob.prompt_preview || resolvedJob.assembled_prompt || '';
  const hasPromptBlock = Boolean(promptText);
  const diffStat = resolvedJob.change_fingerprint
    ? formatDiffStatCompact(resolvedJob.change_fingerprint)
    : '';
  const riskBadges = getJobVerifyBadges(resolvedJob);

  useEffect(() => {
    setPromptExpanded(false);
    setPromptAnimate(false);
    setPromptCopied(false);
  }, [isExpanded, job.job_id]);

  useLayoutEffect(() => {
    const el = promptContentRef.current;
    if (!isExpanded || !hasPromptBlock || !el) {
      setPromptContentHeight(0);
      return;
    }
    const measure = () => {
      setPromptContentHeight(Math.ceil(el.getBoundingClientRect().height));
    };
    measure();
    if (typeof ResizeObserver === 'undefined') return;
    const ro = new ResizeObserver(measure);
    ro.observe(el);
    return () => ro.disconnect();
  }, [isExpanded, hasPromptBlock, promptText, job.job_id]);

  useLayoutEffect(() => {
    if (promptExpanded) return;
    const viewport = promptViewportWrapRef.current?.querySelector<HTMLElement>(
      '.optical-scroll-viewport',
    );
    if (viewport) viewport.scrollTop = 0;
  }, [promptExpanded]);

  const handleCopyPrompt = async () => {
    const ok = await copyTextSafe(promptText);
    if (!ok) {
      onToast?.('warning', '复制失败');
      return;
    }
    setPromptCopied(true);
    onToast?.('success', '已复制任务指令');
    window.setTimeout(() => setPromptCopied(false), 1500);
  };

  const meta = getStatusMeta(job.status);
  const isActiveRun = job.status === 'running';
  const changedCount = job.changed_files?.length ?? 0;
  const taskType = resolvedJob.task_type || job.task_type;
  const ts = jobTimestamp(job);
  const errorBadge = formatErrorBadge(resolvedJob.error, resolvedJob.timeout_reason);
  const errorBadgeClass =
    job.status === 'timed_out' || job.timeout_reason
      ? 'bg-status-warning/10 text-status-warning'
      : 'bg-status-danger/10 text-status-danger';
  const outputTps = job.usage?.output_tps;
  const hasOutputTps = typeof outputTps === 'number' && outputTps > 0;
  const cacheHitRate = getJobCacheHitRate(job);

  const primaryAction = resolvePrimaryAction(job, { onStop, onApply, onUndo });
  const showDiscard = canDiscardJob(job);
  const hasFooterActions = Boolean(primaryAction || showDiscard);

  const primaryBtnClass = actionButtonClass(
    primaryAction?.variant === 'tonal' ? 'tonal' : 'primary',
  );

  useLayoutEffect(() => {
    const dockEl = dockRef.current;
    if (!dockEl) {
      readyRef.current = false;
      return;
    }

    const syncDock = (animate: boolean) => {
      dockEl.setAttribute('data-animate', animate ? 'true' : 'false');
      if (isExpanded) {
        dockEl.style.transform = 'translate3d(0px, 0px, 0px)';
      } else {
        const headerEl = headerRef.current;
        const slotEl = headerSlotRef.current;
        if (headerEl && slotEl) {
          const headerRect = headerEl.getBoundingClientRect();
          const slotRect = slotEl.getBoundingClientRect();
          const style = window.getComputedStyle(dockEl);
          const baseRight = parseFloat(style.right) || 14;
          const baseBottom = parseFloat(style.bottom) || 10;
          const slotRightFromHeader = headerRect.right - slotRect.right;
          const slotBottomFromHeader = headerRect.bottom - slotRect.bottom;
          const dx = Math.round((baseRight - slotRightFromHeader) * 10) / 10;
          const dy = Math.round((baseBottom - slotBottomFromHeader) * 10) / 10;
          dockEl.style.transform = `translate3d(${dx}px, ${dy}px, 0px)`;
        }
      }
      if (!animate) {
        void dockEl.offsetHeight;
        dockEl.setAttribute('data-animate', 'true');
      }
    };

    const shouldAnimate = readyRef.current;
    syncDock(shouldAnimate);
    readyRef.current = true;

    const headerEl = headerRef.current;
    if (!headerEl || typeof ResizeObserver === 'undefined') return;
    const ro = new ResizeObserver(() => {
      if (!isExpanded) {
        syncDock(false);
      }
    });
    ro.observe(headerEl);
    if (headerSlotRef.current) ro.observe(headerSlotRef.current);
    return () => ro.disconnect();
  }, [isExpanded, primaryAction?.label]);

  const hasFullPromptExtras = Boolean(
    (resolvedJob.prompt_files && resolvedJob.prompt_files.length > 0) ||
      resolvedJob.prompt_context ||
      resolvedJob.prompt_verify,
  );

  const measuredPromptH =
    promptContentHeight > 0 ? promptContentHeight : PROMPT_PREVIEW_MAX_H;
  const targetPromptH = promptExpanded
    ? Math.min(measuredPromptH, PROMPT_FULL_MAX_H)
    : Math.min(measuredPromptH, PROMPT_PREVIEW_MAX_H);

  const handleToggle = () => {
    if (onToggleExpand) {
      onToggleExpand(job.job_id);
    } else {
      onSelect(job.job_id);
    }
  };

  return (
    <div
      className={`optical-prism prism-hover relative rounded-opt-lg transition-colors duration-200 ${
        isExpanded || isActiveRun ? 'bg-surface-1 prism-active' : 'bg-surface-1'
      }`}
    >
      <div
        ref={headerRef}
        role="button"
        tabIndex={0}
        aria-expanded={isExpanded}
        onClick={handleToggle}
        onKeyDown={(e) => {
          if (e.target !== e.currentTarget) return;
          if (e.key === 'Enter' || e.key === ' ') {
            e.preventDefault();
            handleToggle();
          }
        }}
        className="cursor-pointer px-3.5 py-2"
      >
        {/* Row 1: Status + Backend + Timestamp + Spatial Dock Anchor + Chevron */}
        <div className="flex items-center justify-between gap-2">
          <div className="flex min-w-0 flex-1 flex-wrap items-center gap-x-1.5 gap-y-0.5">
            <span
              className={`h-2 w-2 shrink-0 rounded-full ${meta.dotClass} ${
                isActiveRun ? 'animate-pulse' : ''
              }`}
              aria-hidden="true"
            />
            <span className={`shrink-0 text-xs font-medium whitespace-nowrap ${meta.textClass}`}>
              {meta.label}
            </span>
            {errorBadge ? (
              <span
                className={`shrink-0 rounded-opt-sm px-1.5 py-0.5 text-[10px] font-medium whitespace-nowrap ${errorBadgeClass}`}
              >
                {errorBadge}
              </span>
            ) : null}
            {riskBadges.map((badge) => (
              <span
                key={badge.key}
                title={badge.title}
                className={`shrink-0 rounded-opt-sm px-1.5 py-0.5 text-[10px] font-medium whitespace-nowrap ${getAcceptanceBadgeClass(badge.tone)}`}
              >
                {badge.label}
              </span>
            ))}
            <span className="rounded-opt-sm bg-surface-2 px-1.5 py-0.5 text-[10px] text-ink-secondary whitespace-nowrap">
              {job.backend}
            </span>
            {job.has_recoverable_changes ? (
              <span
                className="rounded-opt-sm bg-surface-2 px-1.5 py-0.5 text-[10px] font-medium text-ink-secondary whitespace-nowrap"
                title="任务失联但隔离工作树中保留了可恢复改动，可强制恢复合入"
              >
                有可恢复改动
              </span>
            ) : null}
            {ts.short ? (
              <span
                className="optical-tabular text-[10px] text-ink-subtle whitespace-nowrap"
                title={ts.full}
              >
                {ts.short}
              </span>
            ) : null}
            {isActiveRun ? (
              <>
                <span className="optical-tabular text-[10px] text-ink-subtle whitespace-nowrap hidden sm:inline">
                  · {formatElapsed(job.created_at, nowMs)}
                </span>
                {job.steps_count && job.steps_count > 0 ? (
                  <span className="optical-tabular text-[10px] text-ink-subtle whitespace-nowrap">
                    · 第 {job.steps_count} 步
                  </span>
                ) : null}
              </>
            ) : (
              <>
                <span className="optical-tabular text-[10px] text-ink-subtle whitespace-nowrap hidden sm:inline">
                  · {formatJobDuration(job)}
                </span>
                {hasOutputTps ? (
                  <span className="optical-tabular text-[10px] text-ink-subtle whitespace-nowrap hidden sm:inline">
                    · {formatTps(outputTps)}
                  </span>
                ) : null}
                {cacheHitRate !== null ? (
                  <span className="optical-tabular text-[10px] text-ink-subtle whitespace-nowrap hidden sm:inline">
                    · 命中 {formatCacheHitRate(cacheHitRate)}
                  </span>
                ) : null}
              </>
            )}
          </div>

          <div className="flex items-center gap-1.5 shrink-0">
            {primaryAction ? (
              <span
                ref={headerSlotRef}
                aria-hidden="true"
                className={`${primaryBtnClass} invisible pointer-events-none select-none`}
              >
                {primaryAction.label}
              </span>
            ) : null}
            <svg
              width="13"
              height="13"
              viewBox="0 0 12 12"
              fill="none"
              aria-hidden="true"
              style={{ transitionTimingFunction: 'var(--opt-ease)' }}
              className={`text-ink-muted transition-transform duration-200 ${
                isExpanded ? 'rotate-180' : ''
              }`}
            >
              <path
                d="M3 4.5L6 7.5L9 4.5"
                stroke="currentColor"
                strokeWidth="1.4"
                strokeLinecap="round"
                strokeLinejoin="round"
              />
            </svg>
          </div>
        </div>

        {/* Row 2: invariant prompt headline / preview / in-place full prompt + fixed right metadata cluster */}
        <div className="mt-1.5 flex items-start justify-between gap-2">
          {!isExpanded || !hasPromptBlock ? (
            <p
              className="min-w-0 flex-1 pr-2 text-[11px] text-ink-muted leading-[18px] truncate"
              title={jobHeadline(job)}
            >
              {jobHeadline(job)}
            </p>
          ) : (
            <div
              ref={promptViewportWrapRef}
              style={{
                height: `${targetPromptH}px`,
                transition: promptAnimate ? 'height 0.34s var(--opt-ease)' : undefined,
              }}
              className="min-w-0 flex-1 overflow-hidden"
              onClick={promptExpanded ? (e) => e.stopPropagation() : undefined}
            >
              <OpticalScrollArea
                meltSurface={promptExpanded ? 'surface-1' : 'none'}
                meltEdges="both"
                className="h-full"
                viewportClassName={`h-full pr-2 text-[11px] text-ink-muted leading-[18px] ${
                  promptExpanded ? '' : '!overflow-y-hidden'
                }`}
              >
                <div
                  ref={promptContentRef}
                  className={promptExpanded ? 'whitespace-pre-wrap break-words pb-1' : 'whitespace-pre-wrap break-words'}
                >
                  {promptText}
                </div>
              </OpticalScrollArea>
            </div>
          )}
          <div className="flex flex-col items-end gap-1 shrink-0 pt-[1px]">
            <div className="flex items-center gap-1.5">
              {isActiveRun && job.current_activity ? (
                <span
                  className="inline-block max-w-[180px] truncate rounded-opt-sm bg-surface-2 px-1.5 py-0.5 text-[10px] text-ink-muted whitespace-nowrap"
                  title={job.current_activity}
                >
                  {job.current_activity}
                </span>
              ) : null}
              {taskType ? (
                <span className="rounded-opt-sm bg-surface-2 px-1.5 py-0.5 text-[10px] text-ink-secondary whitespace-nowrap">
                  {taskType}
                </span>
              ) : null}
              {diffStat ? (
                <span
                  className="rounded-opt-sm bg-surface-2 px-1.5 py-0.5 text-[10px] text-ink-secondary optical-tabular whitespace-nowrap"
                  title="改动指纹"
                >
                  {diffStat}
                </span>
              ) : changedCount > 0 ? (
                <span className="rounded-opt-sm bg-surface-2 px-1.5 py-0.5 text-[10px] text-ink-secondary optical-tabular whitespace-nowrap">
                  {changedCount} 文件
                </span>
              ) : null}
              <span className="font-mono text-[10px] text-ink-subtle optical-tabular whitespace-nowrap">
                #{formatShortId(job.job_id)}
              </span>
            </div>
            {isExpanded && hasPromptBlock ? (
              <div className="flex items-center gap-1" onClick={(e) => e.stopPropagation()}>
                <button
                  type="button"
                  onClick={handleCopyPrompt}
                  className="optical-btn-ghost rounded-full px-2 py-0.5 text-[10px] whitespace-nowrap cursor-pointer"
                >
                  {promptCopied ? '已复制' : '复制'}
                </button>
                <button
                  type="button"
                  aria-expanded={promptExpanded}
                  onClick={() => {
                    setPromptAnimate(true);
                    setPromptExpanded((prev) => !prev);
                  }}
                  className="optical-btn-ghost rounded-full px-2 py-0.5 text-[10px] whitespace-nowrap cursor-pointer"
                >
                  {promptExpanded ? '收起' : '全文'}
                </button>
              </div>
            ) : null}
          </div>
        </div>

        {/* Row 3: full-prompt supplemental extras (visible only when expanded with prompt & full prompt shown) */}
        <OpticalCollapse open={isExpanded && hasPromptBlock && promptExpanded && hasFullPromptExtras}>
          <div
            className="flex flex-wrap items-center justify-between gap-x-2 gap-y-1 pt-1"
            onClick={(e) => e.stopPropagation()}
          >
            <div className="flex min-w-0 flex-wrap items-center gap-1">
              {resolvedJob.prompt_files && resolvedJob.prompt_files.length > 0
                ? resolvedJob.prompt_files.map((file) => (
                    <span
                      key={file}
                      className="max-w-full truncate rounded-opt-sm bg-surface-2 px-1.5 py-0.5 text-[10px] font-mono text-ink-secondary"
                    >
                      {file}
                    </span>
                  ))
                : null}
              {resolvedJob.prompt_context ? (
                <span className="rounded-opt-sm bg-surface-2 px-1.5 py-0.5 text-[10px] text-ink-secondary">
                  上下文注入
                </span>
              ) : null}
              {resolvedJob.prompt_verify ? (
                <span className="rounded-opt-sm bg-surface-2 px-1.5 py-0.5 text-[10px] text-ink-secondary">
                  验证指令
                </span>
              ) : null}
            </div>
          </div>
        </OpticalCollapse>
      </div>

      {/* Zero-overshoot OpticalCollapse expanded detail body + outer card footer on native bg-surface-1 */}
      {renderExpandedBody ? (
        <OpticalCollapse open={isExpanded}>
          <div className={hasFooterActions ? 'px-2.5' : 'px-2.5 pb-2.5'}>
            {renderExpandedBody(job)}
          </div>
          {hasFooterActions ? (
            <div className="flex items-center justify-end gap-1.5 px-3.5 pt-2.5 pb-2.5">
              {showDiscard ? (
                <button
                  type="button"
                  disabled={isBusy}
                  onClick={(e) => {
                    e.stopPropagation();
                    onDiscard(job.job_id);
                  }}
                  className={actionButtonClass('ghost')}
                >
                  丢弃
                </button>
              ) : null}
              {primaryAction ? (
                <span
                  aria-hidden="true"
                  className={`${primaryBtnClass} invisible pointer-events-none select-none`}
                >
                  {primaryAction.label}
                </span>
              ) : null}
            </div>
          ) : null}
        </OpticalCollapse>
      ) : null}

      {/* Single persistent primary action button gliding continuously between header-right and footer-right */}
      {primaryAction ? (
        <div
          ref={dockRef}
          className="optical-spatial-dock absolute bottom-2.5 right-3.5 z-10"
        >
          <button
            type="button"
            disabled={isBusy}
            onClick={(e) => {
              e.stopPropagation();
              primaryAction.onClick();
            }}
            className={primaryBtnClass}
          >
            {primaryAction.label}
          </button>
        </div>
      ) : null}
    </div>
  );
}

export function JobListPanel({
  jobs,
  totalCount,
  visibleCount,
  expandedJobId,
  expandedJobDetail,
  busyJobId,
  onSelect,
  onToggleExpand,
  renderExpandedBody,
  onStop,
  onApply,
  onUndo,
  onDiscard,
  onLoadMore,
  onResetLimit,
  stepSize = 10,
  nowMs,
  emptyMessage,
  onToast,
}: JobListPanelProps) {
  if (jobs.length === 0) {
    return (
      <div className="rounded-opt-lg bg-surface-1 p-5 text-center text-xs text-ink-muted">
        {emptyMessage ?? '暂无后台任务，对话触发分发后将自动显示在此处'}
      </div>
    );
  }

  const total = totalCount ?? jobs.length;
  const visible = visibleCount ?? jobs.length;
  const remaining = Math.max(0, total - visible);
  const nextStep = Math.min(stepSize, remaining);

  const renderPaginationFooter = () => {
    if (remaining <= 0 && !onResetLimit) return null;
    return (
      <div className="flex items-center justify-center gap-2 pt-1">
        {remaining > 0 && onLoadMore ? (
          <button
            type="button"
            onClick={onLoadMore}
            className="optical-btn-tonal rounded-full px-3.5 py-1.5 text-xs font-medium whitespace-nowrap cursor-pointer"
          >
            展开更多任务（+{nextStep}，剩余 {remaining}）
          </button>
        ) : null}
        {onResetLimit ? (
          <button
            type="button"
            onClick={onResetLimit}
            className="optical-btn-ghost rounded-full px-3 py-1.5 text-xs font-medium whitespace-nowrap cursor-pointer"
          >
            收起至最近 {stepSize} 条
          </button>
        ) : null}
      </div>
    );
  };

  return (
    <div className="space-y-2.5">
      {jobs.map((job) => (
        <AccordionJobCard
          key={job.job_id}
          job={job}
          isExpanded={expandedJobId === job.job_id}
          isBusy={busyJobId === job.job_id}
          onSelect={onSelect}
          onToggleExpand={onToggleExpand}
          renderExpandedBody={renderExpandedBody}
          onStop={onStop}
          onApply={onApply}
          onUndo={onUndo}
          onDiscard={onDiscard}
          nowMs={nowMs}
          detailedJob={expandedJobDetail}
          onToast={onToast}
        />
      ))}
      {renderPaginationFooter()}
    </div>
  );
}
