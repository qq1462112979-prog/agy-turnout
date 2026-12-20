import type { ReactNode } from 'react';
import { OpticalCollapse } from '../optical/react/index';
import type { JobRecord } from '../types';
import {
  canApplyJob,
  canDiscardJob,
  canUndoJob,
  formatDuration,
  formatFullTimestamp,
  formatShortId,
  formatTimestamp,
  formatTokens,
  getStatusMeta,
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
  onApply: (jobId: string) => void;
  onUndo: (jobId: string) => void;
  onDiscard: (jobId: string) => void;
  onLoadMore?: () => void;
  onResetLimit?: () => void;
  stepSize?: number;
}

function getTotalTokens(job: JobRecord): number | null {
  const usage = job.usage;
  if (!usage) return null;
  if (typeof usage.total_tokens === 'number') return usage.total_tokens;
  return (
    (usage.input_tokens ?? 0) +
    (usage.output_tokens ?? 0) +
    (usage.reasoning_tokens ?? 0) +
    (usage.cache_read_tokens ?? 0)
  );
}

function formatJobDuration(job: JobRecord): string {
  return job.duration_ms != null ? formatDuration(job.duration_ms) : '—';
}

function formatJobTokens(job: JobRecord): string {
  const total = getTotalTokens(job);
  return total != null ? formatTokens(total) : '—';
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
  onLoadMore,
  onResetLimit,
  stepSize = 10,
}: JobListPanelProps) {
  if (jobs.length === 0) {
    return (
      <div className="rounded-opt-lg bg-surface-1 p-5 text-center text-xs text-ink-muted">
        暂无后台任务，对话触发委托后将自动显示在此处
      </div>
    );
  }

  const total = totalCount ?? jobs.length;
  const remaining = Math.max(0, total - jobs.length);
  const nextStep = Math.min(stepSize, remaining);

  const renderQuickActions = (job: JobRecord, includeDiscard: boolean) => {
    const isBusy = busyJobId === job.job_id;
    const isRunning = job.status === 'running';
    const applyLabel = isReapplyJob(job) ? '重新应用' : '应用';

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
            停止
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

  /* Accordion mode (Minimal / Side-pane daily mode) */
  if (mode === 'accordion') {
    return (
      <div
        className="optical-luma-cards space-y-2.5"
        data-has-expanded={expandedJobId ? 'true' : 'false'}
      >
        {jobs.map((job) => {
          const meta = getStatusMeta(job.status);
          const isExpanded = expandedJobId === job.job_id;
          const isActiveRun = job.status === 'running' || job.status === 'queued';
          const changedCount = job.changed_files?.length ?? 0;
          const ts = jobTimestamp(job);

          return (
            <div
              key={job.job_id}
              data-focused={isExpanded || isActiveRun ? 'true' : 'false'}
              className={`optical-prism prism-hover rounded-opt-lg transition-colors duration-200 ${
                isExpanded || isActiveRun ? 'bg-surface-1 prism-active' : 'bg-surface-1'
              }`}
            >
              <div
                role="button"
                tabIndex={0}
                aria-expanded={isExpanded}
                onClick={() => {
                  if (onToggleExpand) {
                    onToggleExpand(job.job_id);
                  } else {
                    onSelect(job.job_id);
                  }
                }}
                onKeyDown={(e) => {
                  if (e.key === 'Enter' || e.key === ' ') {
                    e.preventDefault();
                    if (onToggleExpand) {
                      onToggleExpand(job.job_id);
                    } else {
                      onSelect(job.job_id);
                    }
                  }
                }}
                className="cursor-pointer px-3.5 py-2.5 space-y-1.5"
              >
                {/* Row 1: Status + Backend + Timestamp + Collapsed-only Quick Action + Chevron */}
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
                    <span className="rounded-opt-sm bg-surface-2 px-1.5 py-0.5 text-[10px] text-ink-secondary whitespace-nowrap">
                      {job.backend}
                    </span>
                    {ts.short ? (
                      <span
                        className="optical-tabular text-[10px] text-ink-subtle whitespace-nowrap"
                        title={ts.full}
                      >
                        {ts.short}
                      </span>
                    ) : null}
                    <span className="optical-tabular text-[10px] text-ink-subtle whitespace-nowrap hidden sm:inline">
                      · {formatJobDuration(job)}
                    </span>
                  </div>

                  <div className="flex items-center gap-1.5 shrink-0">
                    {/* Only show header quick actions when collapsed; expanded card shows unified footer bar */}
                    {!isExpanded ? renderQuickActions(job, false) : null}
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

              {/* Zero-overshoot OpticalCollapse expanded detail body */}
              {renderExpandedBody ? (
                <OpticalCollapse open={isExpanded}>
                  <div className="px-2.5 pb-2.5">{renderExpandedBody(job)}</div>
                </OpticalCollapse>
              ) : null}
            </div>
          );
        })}

        {renderPaginationFooter()}
      </div>
    );
  }

  /* Compact mode (Monitor mode): stepped card list rendered BELOW live inspector */
  return (
    <div className="space-y-2.5">
      <div className="optical-luma-list rounded-opt-lg bg-surface-1 overflow-hidden divide-y divide-divider">
        {jobs.map((job) => {
          const meta = getStatusMeta(job.status);
          const isSelected = selectedJobId === job.job_id;
          const isActiveRun = job.status === 'running' || job.status === 'queued';
          const changedCount = job.changed_files?.length ?? 0;
          const ts = jobTimestamp(job);

          return (
            <div
              key={job.job_id}
              role="button"
              tabIndex={0}
              aria-pressed={isSelected}
              data-selected={isSelected ? 'true' : 'false'}
              onClick={() => onSelect(job.job_id)}
              onKeyDown={(e) => {
                if (e.key === 'Enter' || e.key === ' ') {
                  e.preventDefault();
                  onSelect(job.job_id);
                }
              }}
              className="optical-luma-item relative cursor-pointer pl-4 pr-3.5 py-2.5 space-y-1.5"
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
                  <span className="rounded-opt-sm bg-surface-3 px-1.5 py-0.5 text-[10px] text-ink-secondary whitespace-nowrap">
                    {job.backend}
                  </span>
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
                    <span className="text-[10px] text-ink-subtle whitespace-nowrap">检视中</span>
                  ) : (
                    renderQuickActions(job, true)
                  )}
                </div>
              </div>

              <div className="flex items-center justify-between gap-2 text-[11px] text-ink-muted">
                <span className="truncate min-w-0" title={jobHeadline(job)}>
                  {jobHeadline(job)}
                </span>
                <span className="shrink-0 optical-tabular text-[10px] text-ink-subtle whitespace-nowrap">
                  {formatJobDuration(job)} · {formatJobTokens(job)}
                  {changedCount > 0 ? ` · ${changedCount} 文件` : ''}
                </span>
              </div>
            </div>
          );
        })}
      </div>

      {renderPaginationFooter()}
    </div>
  );
}
