import { useLayoutEffect, useRef, useState, type ReactNode } from 'react';
import { OpticalCollapse } from '../optical/react/index';
import type { JobRecord, SwarmSummary } from '../types';
import {
  canApplyJob,
  canDiscardJob,
  canUndoJob,
  formatCacheHitRate,
  formatDuration,
  formatElapsed,
  formatErrorBadge,
  formatFullTimestamp,
  formatShortId,
  formatTimestamp,
  formatTokens,
  formatTps,
  getJobCacheHitRate,
  getJobCacheReadTokens,
  getJobNonCacheTokens,
  getStatusMeta,
  isPartialSalvageJob,
  isReapplyJob,
} from '../utils/format';

export interface JobListPanelProps {
  jobs: JobRecord[];
  totalCount?: number;
  mode: 'accordion' | 'compact';
  selectedJobId: string | null;
  expandedJobId?: string | null;
  busyJobId: string | null;
  onSelect: (jobId: string) => void;
  onToggleExpand?: (jobId: string) => void;
  renderExpandedBody?: (job: JobRecord) => ReactNode;
  onStop: (jobId: string) => void;
  onApply: (jobId: string, force?: boolean) => void;
  onUndo: (jobId: string) => void;
  onDiscard: (jobId: string) => void;
  swarms?: SwarmSummary[];
  busySwarmId?: string | null;
  onSwarmAction?: (
    swarmId: string,
    action: 'stop' | 'apply' | 'undo' | 'discard',
    force?: boolean,
  ) => void;
  onLoadMore?: () => void;
  onResetLimit?: () => void;
  stepSize?: number;
  nowMs?: number;
  emptyMessage?: string;
}

function formatJobDuration(job: JobRecord): string {
  return job.duration_ms != null ? formatDuration(job.duration_ms) : '—';
}

function formatJobTokens(job: JobRecord): string {
  if (!job.usage) return '—';
  return formatTokens(getJobNonCacheTokens(job.usage));
}

function jobTokenTitle(job: JobRecord): string | undefined {
  const cacheRead = getJobCacheReadTokens(job.usage);
  if (cacheRead <= 0) return undefined;
  const nonCache = getJobNonCacheTokens(job.usage);
  return `非缓存 ${formatTokens(nonCache)} · 缓存读 ${formatTokens(cacheRead)} · 总吞吐 ${formatTokens(nonCache + cacheRead)}`;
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
  if (job.status === 'running' || job.status === 'queued') return '正在后台执行…';
  if (job.error?.message) return job.error.message;
  return '无摘要输出';
}

interface PrimaryActionSpec {
  label: string;
  variant: 'primary' | 'tonal';
  onClick: () => void;
}

function resolvePrimaryAction(
  job: JobRecord,
  handlers: {
    onStop: (jobId: string) => void;
    onApply: (jobId: string, force?: boolean) => void;
    onUndo: (jobId: string) => void;
  },
): PrimaryActionSpec | null {
  if (job.status === 'running' || job.status === 'queued') {
    return {
      label: job.status === 'queued' ? '取消排队' : '停止',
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
}: AccordionJobCardProps) {
  const headerRef = useRef<HTMLDivElement>(null);
  const headerSlotRef = useRef<HTMLSpanElement>(null);
  const dockRef = useRef<HTMLDivElement>(null);
  const readyRef = useRef(false);

  const meta = getStatusMeta(job.status);
  const isActiveRun = job.status === 'running' || job.status === 'queued';
  const changedCount = job.changed_files?.length ?? 0;
  const ts = jobTimestamp(job);
  const errorBadge = formatErrorBadge(job.error, job.timeout_reason);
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

  const primaryBtnClass =
    primaryAction?.variant === 'tonal'
      ? 'optical-btn-tonal inline-flex items-center justify-center whitespace-nowrap rounded-full px-3 py-1 text-[11px] leading-tight font-medium'
      : 'optical-btn-primary inline-flex items-center justify-center whitespace-nowrap rounded-full px-3 py-1 text-[11px] leading-tight font-medium';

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
          if (e.key === 'Enter' || e.key === ' ') {
            e.preventDefault();
            handleToggle();
          }
        }}
        className="cursor-pointer px-3.5 py-2.5 space-y-1.5"
      >
        {/* Row 1: Status + Backend + Timestamp + Spatial Dock Anchor + Chevron */}
        <div className="flex items-center justify-between gap-2">
          <div className="flex min-w-0 items-center gap-1.5">
            <span
              className={`h-2 w-2 shrink-0 rounded-full ${meta.dotClass} ${
                isActiveRun ? 'animate-pulse' : ''
              }`}
              aria-hidden="true"
            />
            <span className={`text-xs font-medium whitespace-nowrap ${meta.textClass}`}>
              {meta.label}
            </span>
            {errorBadge ? (
              <span
                className={`rounded-opt-sm px-1.5 py-0.5 text-[10px] font-medium whitespace-nowrap ${errorBadgeClass}`}
              >
                {errorBadge}
              </span>
            ) : null}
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

        {/* Row 2: 1-line task prompt / summary preview + file count & short ID */}
        <div className="flex items-center justify-between gap-2">
          <p className="text-[11px] text-ink-muted truncate min-w-0" title={jobHeadline(job)}>
            {jobHeadline(job)}
          </p>
          <div className="flex items-center gap-1.5 shrink-0">
            {isActiveRun && job.current_activity ? (
              <span
                className="inline-block max-w-[180px] truncate rounded-opt-sm bg-surface-2 px-1.5 py-0.5 text-[10px] text-ink-muted whitespace-nowrap"
                title={job.current_activity}
              >
                {job.current_activity}
              </span>
            ) : null}
            {changedCount > 0 ? (
              <span className="rounded-opt-sm bg-surface-2 px-1.5 py-0.5 text-[10px] text-ink-secondary optical-tabular whitespace-nowrap">
                {changedCount} 文件
              </span>
            ) : null}
            <span className="font-mono text-[10px] text-ink-subtle optical-tabular whitespace-nowrap">
              #{formatShortId(job.job_id)}
            </span>
          </div>
        </div>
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
                  className="optical-btn-ghost inline-flex items-center justify-center whitespace-nowrap rounded-full px-2.5 py-1 text-[11px] leading-tight font-medium cursor-pointer disabled:cursor-not-allowed disabled:opacity-50"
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
            className={`${primaryBtnClass} cursor-pointer disabled:cursor-not-allowed disabled:opacity-50`}
          >
            {primaryAction.label}
          </button>
        </div>
      ) : null}
    </div>
  );
}

type SwarmBatchAction = 'stop' | 'apply' | 'undo' | 'discard';

interface SwarmBatchCardProps {
  swarmId: string;
  summary?: SwarmSummary;
  jobs: JobRecord[];
  mode: 'accordion' | 'compact';
  busy: boolean;
  onSwarmAction?: (
    swarmId: string,
    action: SwarmBatchAction,
    force?: boolean,
  ) => void;
  children: ReactNode;
}

const SWARM_STATUS_ORDER = [
  'running',
  'queued',
  'completed',
  'applied',
  'reverted',
  'failed',
  'timed_out',
  'stopped',
  'discarded',
] as const;

function buildSwarmStatusSummary(
  summary: SwarmSummary | undefined,
  jobs: JobRecord[],
): string {
  const counts: Record<string, number> = {};
  if (summary?.counts && typeof summary.counts === 'object') {
    for (const [key, value] of Object.entries(summary.counts)) {
      if (typeof value === 'number' && value > 0) counts[key] = value;
    }
  }
  if (Object.keys(counts).length === 0) {
    for (const job of jobs) {
      counts[job.status] = (counts[job.status] ?? 0) + 1;
    }
  }
  const ordered = [
    ...SWARM_STATUS_ORDER.filter((status) => (counts[status] ?? 0) > 0),
    ...Object.keys(counts).filter(
      (status) =>
        !(SWARM_STATUS_ORDER as readonly string[]).includes(status) && (counts[status] ?? 0) > 0,
    ),
  ];
  return ordered
    .map((status) => `${getStatusMeta(status).label} ${counts[status]}`)
    .join(' · ');
}

function SwarmBatchCard({
  swarmId,
  summary,
  jobs,
  mode,
  busy,
  onSwarmAction,
  children,
}: SwarmBatchCardProps) {
  const [open, setOpen] = useState<boolean>(() =>
    jobs.some((job) => job.status === 'running' || job.status === 'queued'),
  );

  const statusSummary = buildSwarmStatusSummary(summary, jobs);
  const fallbackNonCache = jobs.reduce(
    (total, job) => total + getJobNonCacheTokens(job.usage),
    0,
  );
  const fallbackCacheRead = jobs.reduce(
    (total, job) => total + getJobCacheReadTokens(job.usage),
    0,
  );
  const nonCacheTokens =
    typeof summary?.non_cache_tokens === 'number' ? summary.non_cache_tokens : fallbackNonCache;
  const cacheReadTokens =
    typeof summary?.cache_read_tokens === 'number' ? summary.cache_read_tokens : fallbackCacheRead;

  const actions: Array<{ key: SwarmBatchAction; label: string; className: string }> = [];
  if (summary?.can_stop) {
    actions.push({ key: 'stop', label: '整批停止', className: 'optical-btn-tonal' });
  }
  if (summary?.can_apply) {
    actions.push({ key: 'apply', label: '整批合入', className: 'optical-btn-primary' });
  }
  if (summary?.can_undo) {
    actions.push({ key: 'undo', label: '整批撤回', className: 'optical-btn-primary' });
  }
  if (summary?.can_discard) {
    actions.push({ key: 'discard', label: '整批丢弃', className: 'optical-btn-ghost' });
  }

  return (
    <div
      className={`rounded-opt-lg ${
        mode === 'accordion' ? 'bg-surface-2' : 'bg-surface-1'
      }`}
    >
      <div
        role="button"
        tabIndex={0}
        aria-expanded={open}
        onClick={() => setOpen((prev) => !prev)}
        onKeyDown={(e) => {
          if (e.target !== e.currentTarget) return;
          if (e.key === 'Enter' || e.key === ' ') {
            e.preventDefault();
            setOpen((prev) => !prev);
          }
        }}
        className={`cursor-pointer space-y-1.5 ${
          mode === 'accordion' ? 'px-3.5 py-2.5' : 'px-3 py-2.5'
        }`}
      >
        <div className="flex items-center justify-between gap-2">
          <div className="flex min-w-0 flex-wrap items-center gap-1.5">
            <span className="rounded-opt-sm bg-surface-3 px-1.5 py-0.5 text-[10px] font-medium text-accent-fg whitespace-nowrap">
              蜂群批次
            </span>
            <span className="font-mono text-[10px] text-ink-subtle optical-tabular whitespace-nowrap">
              #{formatShortId(swarmId)}
            </span>
            {statusSummary ? (
              <span className="text-[11px] text-ink-secondary whitespace-nowrap">
                {statusSummary}
              </span>
            ) : null}
          </div>
          <div className="flex items-center gap-1.5 shrink-0">
            {actions.map((action) => (
              <button
                key={action.key}
                type="button"
                disabled={busy || !onSwarmAction}
                onClick={(e) => {
                  e.stopPropagation();
                  onSwarmAction?.(swarmId, action.key);
                }}
                className={`${action.className} inline-flex items-center justify-center whitespace-nowrap rounded-full px-2.5 py-0.5 text-[11px] leading-tight font-medium cursor-pointer disabled:cursor-not-allowed disabled:opacity-50`}
              >
                {action.label}
              </button>
            ))}
            <svg
              width="13"
              height="13"
              viewBox="0 0 12 12"
              fill="none"
              aria-hidden="true"
              style={{ transitionTimingFunction: 'var(--opt-ease)' }}
              className={`text-ink-muted transition-transform duration-200 ${
                open ? 'rotate-180' : ''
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
        <div className="flex flex-wrap items-center gap-x-2 gap-y-0.5 text-[10px] text-ink-subtle">
          <span className="optical-tabular whitespace-nowrap">
            非缓存 Token {formatTokens(nonCacheTokens)}
          </span>
          <span className="optical-tabular whitespace-nowrap">
            · 缓存读 {formatTokens(cacheReadTokens)}
          </span>
          <span className="whitespace-nowrap">· {jobs.length} 个任务</span>
        </div>
      </div>
      <OpticalCollapse open={open}>
        <div
          className={
            mode === 'accordion'
              ? 'px-2.5 pb-2.5 space-y-2'
              : 'border-t border-divider divide-y divide-divider'
          }
        >
          {children}
        </div>
      </OpticalCollapse>
    </div>
  );
}

export function JobListPanel({
  jobs,
  totalCount,
  mode,
  selectedJobId,
  expandedJobId,
  busyJobId,
  onSelect,
  onToggleExpand,
  renderExpandedBody,
  onStop,
  onApply,
  onUndo,
  onDiscard,
  swarms,
  busySwarmId,
  onSwarmAction,
  onLoadMore,
  onResetLimit,
  stepSize = 10,
  nowMs,
  emptyMessage,
}: JobListPanelProps) {
  if (jobs.length === 0) {
    return (
      <div className="rounded-opt-lg bg-surface-1 p-5 text-center text-xs text-ink-muted">
        {emptyMessage ?? '暂无后台任务，对话触发委托后将自动显示在此处'}
      </div>
    );
  }

  const total = totalCount ?? jobs.length;
  const remaining = Math.max(0, total - jobs.length);
  const nextStep = Math.min(stepSize, remaining);

  const renderQuickActions = (job: JobRecord, includeDiscard: boolean) => {
    const isBusy = busyJobId === job.job_id;
    const isRunning = job.status === 'running' || job.status === 'queued';
    const applyLabel = isReapplyJob(job) ? '重新应用' : isPartialSalvageJob(job) ? '审阅应用' : '应用';

    return (
      <>
        {isRunning ? (
          <button
            type="button"
            disabled={isBusy}
            onClick={(e) => {
              e.stopPropagation();
              onStop(job.job_id);
            }}
            className="optical-btn-tonal whitespace-nowrap rounded-full px-2.5 py-0.5 text-[11px] font-medium cursor-pointer disabled:cursor-not-allowed disabled:opacity-50"
          >
            {job.status === 'queued' ? '取消排队' : '停止'}
          </button>
        ) : null}
        {job.has_recoverable_changes ? (
          <button
            type="button"
            disabled={isBusy}
            onClick={(e) => {
              e.stopPropagation();
              onApply(job.job_id, true);
            }}
            className="optical-btn-tonal whitespace-nowrap rounded-full px-2.5 py-0.5 text-[11px] font-medium cursor-pointer disabled:cursor-not-allowed disabled:opacity-50"
          >
            强制恢复
          </button>
        ) : null}
        {canApplyJob(job) ? (
          <button
            type="button"
            disabled={isBusy}
            onClick={(e) => {
              e.stopPropagation();
              onApply(job.job_id);
            }}
            className="optical-btn-primary whitespace-nowrap rounded-full px-2.5 py-0.5 text-[11px] font-medium cursor-pointer disabled:cursor-not-allowed disabled:opacity-50"
          >
            {applyLabel}
          </button>
        ) : null}
        {canUndoJob(job) ? (
          <button
            type="button"
            disabled={isBusy}
            onClick={(e) => {
              e.stopPropagation();
              onUndo(job.job_id);
            }}
            className="optical-btn-primary whitespace-nowrap rounded-full px-2.5 py-0.5 text-[11px] font-medium cursor-pointer disabled:cursor-not-allowed disabled:opacity-50"
          >
            撤回
          </button>
        ) : null}
        {includeDiscard && canDiscardJob(job) ? (
          <button
            type="button"
            disabled={isBusy}
            onClick={(e) => {
              e.stopPropagation();
              onDiscard(job.job_id);
            }}
            className="optical-btn-ghost whitespace-nowrap rounded-full px-2 py-0.5 text-[11px] font-medium cursor-pointer disabled:cursor-not-allowed disabled:opacity-50"
          >
            丢弃
          </button>
        ) : null}
      </>
    );
  };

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

  const swarmById = new Map<string, SwarmSummary>();
  for (const swarm of swarms ?? []) {
    if (swarm?.swarm_id) swarmById.set(swarm.swarm_id, swarm);
  }
  const swarmJobCounts = new Map<string, number>();
  for (const job of jobs) {
    const sid = typeof job.swarm_id === 'string' ? job.swarm_id.trim() : '';
    if (sid) swarmJobCounts.set(sid, (swarmJobCounts.get(sid) ?? 0) + 1);
  }

  type JobListEntry =
    | { kind: 'job'; job: JobRecord }
    | { kind: 'swarm'; swarmId: string; summary?: SwarmSummary; jobs: JobRecord[] };

  const entries: JobListEntry[] = [];
  const swarmEntryIndex = new Map<string, number>();
  for (const job of jobs) {
    const sid = typeof job.swarm_id === 'string' ? job.swarm_id.trim() : '';
    const shouldGroup =
      Boolean(sid) && (swarmById.has(sid) || (swarmJobCounts.get(sid) ?? 0) >= 2);
    if (!shouldGroup) {
      entries.push({ kind: 'job', job });
      continue;
    }
    const existingIndex = swarmEntryIndex.get(sid);
    if (existingIndex !== undefined) {
      const existing = entries[existingIndex];
      if (existing && existing.kind === 'swarm') existing.jobs.push(job);
    } else {
      swarmEntryIndex.set(sid, entries.length);
      entries.push({
        kind: 'swarm',
        swarmId: sid,
        summary: swarmById.get(sid),
        jobs: [job],
      });
    }
  }

  const renderAccordionCard = (job: JobRecord) => (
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
    />
  );

  const renderCompactRow = (job: JobRecord) => {
    const meta = getStatusMeta(job.status);
    const isSelected = selectedJobId === job.job_id;
    const isActiveRun = job.status === 'running' || job.status === 'queued';
    const changedCount = job.changed_files?.length ?? 0;
    const ts = jobTimestamp(job);
    const errorBadge = formatErrorBadge(job.error, job.timeout_reason);
    const errorBadgeClass =
      job.status === 'timed_out' || job.timeout_reason
        ? 'bg-status-warning/10 text-status-warning'
        : 'bg-status-danger/10 text-status-danger';
    const outputTps = job.usage?.output_tps;
    const hasOutputTps = typeof outputTps === 'number' && outputTps > 0;
    const cacheHitRate = getJobCacheHitRate(job);

    return (
      <div
        key={job.job_id}
        role="button"
        tabIndex={0}
        aria-pressed={isSelected}
        data-selected={isSelected ? 'true' : 'false'}
        onClick={() => onSelect(job.job_id)}
        onKeyDown={(e) => {
          if (e.target !== e.currentTarget) return;
          if (e.key === 'Enter' || e.key === ' ') {
            e.preventDefault();
            onSelect(job.job_id);
          }
        }}
        className="optical-luma-item cursor-pointer px-3 py-2.5 space-y-1.5"
      >
        <div className="flex items-center justify-between gap-2">
          <div className="flex min-w-0 items-center gap-1.5">
            <span
              className={`h-2 w-2 shrink-0 rounded-full ${meta.dotClass} ${
                isActiveRun ? 'animate-pulse' : ''
              }`}
              aria-hidden="true"
            />
            <span className={`text-xs font-medium whitespace-nowrap ${meta.textClass}`}>
              {meta.label}
            </span>
            {errorBadge ? (
              <span
                className={`rounded-opt-sm px-1.5 py-0.5 text-[10px] font-medium whitespace-nowrap ${errorBadgeClass}`}
              >
                {errorBadge}
              </span>
            ) : null}
            <span className="rounded-opt-sm bg-surface-3 px-1.5 py-0.5 text-[10px] text-ink-secondary whitespace-nowrap">
              {job.backend}
            </span>
            {job.has_recoverable_changes ? (
              <span
                className="rounded-opt-sm bg-surface-3 px-1.5 py-0.5 text-[10px] font-medium text-ink-secondary whitespace-nowrap"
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
            <span className="font-mono text-[10px] text-ink-subtle optical-tabular truncate">
              #{formatShortId(job.job_id)}
            </span>
          </div>
          {/* Hide action buttons on the selected row so they don't duplicate the Live Inspector header */}
          <div className="flex items-center gap-1 shrink-0">
            {isSelected ? (
              <>
                {job.has_recoverable_changes ? (
                  <button
                    type="button"
                    disabled={busyJobId === job.job_id}
                    onClick={(e) => {
                      e.stopPropagation();
                      onApply(job.job_id, true);
                    }}
                    className="optical-btn-tonal whitespace-nowrap rounded-full px-2.5 py-0.5 text-[11px] font-medium cursor-pointer disabled:cursor-not-allowed disabled:opacity-50"
                  >
                    强制恢复
                  </button>
                ) : null}
                <span className="text-[10px] text-ink-subtle whitespace-nowrap">检视中</span>
              </>
            ) : (
              renderQuickActions(job, true)
            )}
          </div>
        </div>

        <div className="flex items-center justify-between gap-2 text-[11px] text-ink-muted">
          <span className="truncate min-w-0" title={jobHeadline(job)}>
            {jobHeadline(job)}
          </span>
          <span
            className="shrink-0 optical-tabular text-[10px] text-ink-subtle whitespace-nowrap"
            title={jobTokenTitle(job)}
          >
            {isActiveRun ? formatElapsed(job.created_at, nowMs) : formatJobDuration(job)}
            {!isActiveRun && hasOutputTps ? ` · ${formatTps(outputTps)}` : ''}
            {' · '}
            {formatJobTokens(job)}
            {cacheHitRate !== null ? ` · 命中 ${formatCacheHitRate(cacheHitRate)}` : ''}
            {changedCount > 0 ? ` · ${changedCount} 文件` : ''}
          </span>
          {isActiveRun && job.steps_count && job.steps_count > 0 ? (
            <span className="shrink-0 optical-tabular text-[10px] text-ink-subtle whitespace-nowrap">
              · 第 {job.steps_count} 步
            </span>
          ) : null}
        </div>
      </div>
    );
  };

  /* Accordion mode (Minimal / Side-pane daily mode) */
  if (mode === 'accordion') {
    return (
      <div className="space-y-2.5">
        {entries.map((entry) => {
          if (entry.kind === 'job') return renderAccordionCard(entry.job);
          return (
            <SwarmBatchCard
              key={`swarm:${entry.swarmId}`}
              swarmId={entry.swarmId}
              summary={entry.summary}
              jobs={entry.jobs}
              mode="accordion"
              busy={busySwarmId === entry.swarmId}
              onSwarmAction={onSwarmAction}
            >
              {entry.jobs.map((job) => renderAccordionCard(job))}
            </SwarmBatchCard>
          );
        })}

        {renderPaginationFooter()}
      </div>
    );
  }

  /* Compact mode (Monitor mode): stepped card list rendered BELOW live inspector */
  return (
    <div className="space-y-2.5">
      <div className="optical-luma-list border-t border-b border-divider divide-y divide-divider">
        {entries.map((entry) => {
          if (entry.kind === 'job') return renderCompactRow(entry.job);
          return (
            <SwarmBatchCard
              key={`swarm:${entry.swarmId}`}
              swarmId={entry.swarmId}
              summary={entry.summary}
              jobs={entry.jobs}
              mode="compact"
              busy={busySwarmId === entry.swarmId}
              onSwarmAction={onSwarmAction}
            >
              {entry.jobs.map((job) => renderCompactRow(job))}
            </SwarmBatchCard>
          );
        })}
      </div>

      {renderPaginationFooter()}
    </div>
  );
}
