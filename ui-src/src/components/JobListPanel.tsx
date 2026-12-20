import type { ReactNode } from 'react';
import { OpticalScrollArea } from '../optical/react/index';
import type { JobRecord } from '../types';
import {
  canApplyJob,
  canDiscardJob,
  canUndoJob,
  formatDuration,
  formatShortId,
  formatTokens,
  getStatusMeta,
} from '../utils/format';

export interface JobListPanelProps {
  jobs: JobRecord[];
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

function summaryPreview(job: JobRecord): string {
  const raw = (job.summary || '').replace(/\s+/g, ' ').trim();
  if (raw) return raw;
  if (job.status === 'running') return '正在后台执行…';
  if (job.error?.message) return job.error.message;
  return '无摘要输出';
}

export function JobListPanel({
  jobs,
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
}: JobListPanelProps) {
  if (jobs.length === 0) {
    return (
      <div className="rounded-opt-lg bg-surface-1 p-5 text-center text-xs text-ink-muted">
        暂无后台任务，对话触发委托后将自动显示在此处
      </div>
    );
  }

  const renderQuickActions = (job: JobRecord, includeDiscard: boolean) => {
    const isBusy = busyJobId === job.job_id;
    const isRunning = job.status === 'running';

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
            应用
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

  /* Accordion mode (Minimal / Side-pane daily mode): compact expandable cards with in-card viewer */
  if (mode === 'accordion') {
    return (
      <div className="space-y-2.5">
        {jobs.map((job) => {
          const meta = getStatusMeta(job.status);
          const isExpanded = expandedJobId === job.job_id;
          const changedCount = job.changed_files?.length ?? 0;

          return (
            <div
              key={job.job_id}
              className={`optical-prism prism-hover rounded-opt-lg transition-colors ${
                isExpanded ? 'bg-surface-1 prism-active' : 'bg-surface-1'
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
                {/* Row 1: Status + Backend + Inline Action + Chevron */}
                <div className="flex items-center justify-between gap-2">
                  <div className="flex min-w-0 items-center gap-1.5">
                    <span
                      className={`h-2 w-2 shrink-0 rounded-full ${meta.dotClass}`}
                      aria-hidden="true"
                    />
                    <span className={`text-xs font-medium whitespace-nowrap ${meta.textClass}`}>
                      {meta.label}
                    </span>
                    <span className="rounded-opt-sm bg-surface-2 px-1.5 py-0.5 text-[10px] text-ink-secondary whitespace-nowrap">
                      {job.backend}
                    </span>
                    <span className="optical-tabular text-[11px] text-ink-subtle whitespace-nowrap">
                      {formatJobDuration(job)}
                    </span>
                    {getTotalTokens(job) != null ? (
                      <span className="optical-tabular text-[11px] text-ink-subtle whitespace-nowrap hidden xs:inline">
                        · {formatJobTokens(job)}
                      </span>
                    ) : null}
                  </div>

                  <div className="flex items-center gap-1.5 shrink-0">
                    {renderQuickActions(job, false)}
                    <svg
                      width="13"
                      height="13"
                      viewBox="0 0 12 12"
                      fill="none"
                      aria-hidden="true"
                      className={`text-ink-muted transition-transform duration-150 ${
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

                {/* Row 2: 1-line summary preview + file count badge */}
                <div className="flex items-center justify-between gap-2">
                  <p className="text-[11px] text-ink-muted truncate min-w-0">
                    {summaryPreview(job)}
                  </p>
                  {changedCount > 0 ? (
                    <span className="shrink-0 rounded-opt-sm bg-surface-2 px-1.5 py-0.5 text-[10px] text-ink-secondary optical-tabular">
                      {changedCount} 文件
                    </span>
                  ) : (
                    <span className="shrink-0 font-mono text-[10px] text-ink-subtle optical-tabular">
                      #{formatShortId(job.job_id)}
                    </span>
                  )}
                </div>
              </div>

              {/* Expanded in-card detail body */}
              {isExpanded && renderExpandedBody ? (
                <div className="px-2.5 pb-2.5">{renderExpandedBody(job)}</div>
              ) : null}
            </div>
          );
        })}
      </div>
    );
  }

  /* Compact mode (Monitor mode): bounded-height scrollable list so the monitor viewer stays visible */
  return (
    <div className="rounded-opt-lg bg-surface-1 overflow-hidden">
      <OpticalScrollArea
        meltSurface="surface-1"
        className="max-h-52 lg:max-h-[460px]"
        viewportClassName="max-h-52 lg:max-h-[460px] divide-y divide-divider"
      >
        {jobs.map((job) => {
          const meta = getStatusMeta(job.status);
          const isSelected = selectedJobId === job.job_id;
          const changedCount = job.changed_files?.length ?? 0;

          return (
            <div
              key={job.job_id}
              role="button"
              tabIndex={0}
              aria-pressed={isSelected}
              onClick={() => onSelect(job.job_id)}
              onKeyDown={(e) => {
                if (e.key === 'Enter' || e.key === ' ') {
                  e.preventDefault();
                  onSelect(job.job_id);
                }
              }}
              className={`cursor-pointer px-3 py-2.5 transition-colors space-y-1 ${
                isSelected ? 'bg-surface-2' : 'hover:bg-surface-hover'
              }`}
            >
              <div className="flex items-center justify-between gap-2">
                <div className="flex min-w-0 items-center gap-1.5">
                  <span
                    className={`h-2 w-2 shrink-0 rounded-full ${meta.dotClass}`}
                    aria-hidden="true"
                  />
                  <span className={`text-xs font-medium whitespace-nowrap ${meta.textClass}`}>
                    {meta.label}
                  </span>
                  <span className="font-mono text-[11px] text-ink-subtle optical-tabular truncate">
                    #{formatShortId(job.job_id)}
                  </span>
                  <span className="rounded-opt-sm bg-surface-3 px-1.5 py-0.5 text-[10px] text-ink-secondary whitespace-nowrap">
                    {job.backend}
                  </span>
                </div>
                <div className="flex items-center gap-1 shrink-0">
                  {renderQuickActions(job, true)}
                </div>
              </div>

              <div className="flex items-center justify-between gap-2 text-[11px] text-ink-muted">
                <span className="truncate min-w-0">{summaryPreview(job)}</span>
                <span className="shrink-0 optical-tabular text-[10px] text-ink-subtle">
                  {formatJobDuration(job)} · {formatJobTokens(job)}
                  {changedCount > 0 ? ` · ${changedCount} 文件` : ''}
                </span>
              </div>
            </div>
          );
        })}
      </OpticalScrollArea>
    </div>
  );
}
