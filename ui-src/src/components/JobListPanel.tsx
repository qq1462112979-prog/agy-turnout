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
  selectedJobId: string | null;
  busyJobId: string | null;
  onSelect: (jobId: string) => void;
  onStop: (jobId: string) => void;
  onApply: (jobId: string) => void;
  onUndo: (jobId: string) => void;
  onDiscard: (jobId: string) => void;
}

function getTotalTokens(job: JobRecord): number | null {
  const usage = job.usage;
  if (!usage) {
    return null;
  }
  if (typeof usage.total_tokens === 'number') {
    return usage.total_tokens;
  }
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

function hasJobActions(job: JobRecord): boolean {
  return (
    job.status === 'running' ||
    canApplyJob(job) ||
    canUndoJob(job) ||
    canDiscardJob(job)
  );
}

export function JobListPanel({
  jobs,
  selectedJobId,
  busyJobId,
  onSelect,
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

  const renderActions = (job: JobRecord) => {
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
            className="optical-btn-tonal whitespace-nowrap rounded-full px-2.5 py-1 text-xs disabled:cursor-not-allowed disabled:opacity-50"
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
            className="optical-btn-primary whitespace-nowrap rounded-full px-2.5 py-1 text-xs disabled:cursor-not-allowed disabled:opacity-50"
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
            className="optical-btn-tonal whitespace-nowrap rounded-full px-2.5 py-1 text-xs disabled:cursor-not-allowed disabled:opacity-50"
          >
            撤销
          </button>
        ) : null}
        {canDiscardJob(job) ? (
          <button
            type="button"
            disabled={isBusy}
            onClick={(e) => {
              e.stopPropagation();
              onDiscard(job.job_id);
            }}
            className="optical-btn-ghost whitespace-nowrap rounded-full px-2.5 py-1 text-xs disabled:cursor-not-allowed disabled:opacity-50"
          >
            丢弃
          </button>
        ) : null}
      </>
    );
  };

  return (
    <>
      {/* 窄侧边栏：紧凑单列任务卡片 */}
      <div className="flex flex-col gap-2 sm:hidden">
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
              className={`optical-prism prism-hover cursor-pointer rounded-opt-md p-3 transition-colors ${
                isSelected ? 'bg-surface-2 prism-active' : 'bg-surface-1'
              }`}
            >
              <div className="flex items-center justify-between gap-2">
                <div className="flex min-w-0 items-center gap-1.5">
                  <span
                    className={`h-2 w-2 shrink-0 rounded-full ${meta.dotClass}`}
                    aria-hidden="true"
                  />
                  <span
                    className={`truncate text-xs font-medium ${meta.textClass}`}
                  >
                    {meta.label}
                  </span>
                  <span className="optical-tabular truncate text-[11px] text-ink-muted">
                    {formatShortId(job.job_id)}
                  </span>
                </div>
                <span className="optical-tabular shrink-0 text-[11px] text-ink-muted">
                  {changedCount} 文件
                </span>
              </div>

              <div className="mt-2 flex flex-wrap items-center gap-1.5">
                <span className="rounded-opt-sm bg-surface-3 px-1.5 py-0.5 text-[11px] text-ink-secondary">
                  {job.backend}
                </span>
                {job.mode ? (
                  <span className="rounded-opt-sm bg-surface-3 px-1.5 py-0.5 text-[11px] text-ink-secondary">
                    {job.mode}
                  </span>
                ) : null}
              </div>

              <div className="mt-2 flex items-center gap-3 text-[11px] text-ink-muted">
                <span>
                  耗时{' '}
                  <span className="optical-tabular text-ink-secondary">
                    {formatJobDuration(job)}
                  </span>
                </span>
                <span>
                  Token{' '}
                  <span className="optical-tabular text-ink-secondary">
                    {formatJobTokens(job)}
                  </span>
                </span>
              </div>

              {hasJobActions(job) ? (
                <div className="mt-3 flex flex-wrap items-center gap-1.5">
                  {renderActions(job)}
                </div>
              ) : null}
            </div>
          );
        })}
      </div>

      {/* 宽视图：无外框齐平画布表 */}
      <div className="hidden sm:block">
        <table className="optical-table w-full">
          <thead>
            <tr className="border-y border-divider text-left text-[11px] text-ink-muted">
              <th className="px-2 py-2 font-medium">任务</th>
              <th className="px-2 py-2 font-medium">后端与模式</th>
              <th className="px-2 py-2 font-medium">耗时与 Token</th>
              <th className="px-2 py-2 text-right font-medium">操作</th>
            </tr>
          </thead>
          <tbody>
            {jobs.map((job) => {
              const meta = getStatusMeta(job.status);
              const isSelected = selectedJobId === job.job_id;
              const changedCount = job.changed_files?.length ?? 0;

              return (
                <tr
                  key={job.job_id}
                  onClick={() => onSelect(job.job_id)}
                  className={`cursor-pointer border-b border-divider transition-colors ${
                    isSelected ? 'bg-surface-2' : 'hover:bg-surface-1'
                  }`}
                >
                  <td className="px-2 py-2.5">
                    <div className="flex items-center gap-1.5">
                      <span
                        className={`h-2 w-2 shrink-0 rounded-full ${meta.dotClass}`}
                        aria-hidden="true"
                      />
                      <span
                        className={`text-xs font-medium ${meta.textClass}`}
                      >
                        {meta.label}
                      </span>
                      <span className="optical-tabular text-[11px] text-ink-muted">
                        {formatShortId(job.job_id)}
                      </span>
                    </div>
                    <div className="mt-1 text-[11px] text-ink-subtle">
                      <span className="optical-tabular">{changedCount}</span>{' '}
                      变更文件
                    </div>
                  </td>

                  <td className="px-2 py-2.5">
                    <div className="flex flex-wrap items-center gap-1.5">
                      <span className="rounded-opt-sm bg-surface-3 px-1.5 py-0.5 text-[11px] text-ink-secondary">
                        {job.backend}
                      </span>
                      {job.mode ? (
                        <span className="rounded-opt-sm bg-surface-3 px-1.5 py-0.5 text-[11px] text-ink-secondary">
                          {job.mode}
                        </span>
                      ) : null}
                    </div>
                  </td>

                  <td className="px-2 py-2.5">
                    <div className="optical-tabular text-xs text-ink-secondary">
                      {formatJobDuration(job)}
                    </div>
                    <div className="optical-tabular mt-1 text-[11px] text-ink-muted">
                      {formatJobTokens(job)}
                    </div>
                  </td>

                  <td className="px-2 py-2.5">
                    <div className="flex flex-wrap items-center justify-end gap-1.5">
                      {renderActions(job)}
                    </div>
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
    </>
  );
}
