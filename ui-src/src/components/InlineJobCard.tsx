import { LogDiffViewer, type ViewerTab } from './LogDiffViewer';
import type { DiffResponse, JobRecord, LogEvent } from '../types';
import {
  canApplyJob,
  canDiscardJob,
  canUndoJob,
  formatDuration,
  formatElapsed,
  formatErrorBadge,
  formatFullTimestamp,
  formatShortId,
  formatTimestamp,
  formatTokens,
  formatTps,
  getStatusMeta,
  isPartialSalvageJob,
  isReapplyJob,
} from '../utils/format';

export interface InlineJobCardProps {
  job: JobRecord | null;
  loading: boolean;
  activeTab: ViewerTab;
  onTabChange: (tab: ViewerTab) => void;
  logText: string;
  logLoading: boolean;
  diffData: DiffResponse | null;
  diffLoading: boolean;
  onRefreshLogs: () => void;
  onRefreshDiff: () => void;
  onToast: (type: 'info' | 'success' | 'warning' | 'error', title: string, desc?: string) => void;
  busy: boolean;
  onStop: (jobId: string) => void;
  onApply: (jobId: string) => void;
  onUndo: (jobId: string) => void;
  onDiscard: (jobId: string) => void;
  onOpenFullPanel?: () => void;
  nowMs?: number;
  logEvents?: LogEvent[];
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

export function InlineJobCard({
  job,
  loading,
  activeTab,
  onTabChange,
  logText,
  logLoading,
  diffData,
  diffLoading,
  onRefreshLogs,
  onRefreshDiff,
  onToast,
  busy,
  onStop,
  onApply,
  onUndo,
  onDiscard,
  onOpenFullPanel,
  nowMs,
  logEvents,
}: InlineJobCardProps) {
  if (!job) {
    if (loading) {
      return (
        <div
          className="rounded-opt-lg bg-surface-1 p-3.5 space-y-2"
          aria-busy="true"
          aria-label="正在加载委派任务详情"
        >
          <div className="flex items-center justify-between gap-2">
            <span className="min-w-0 truncate text-xs text-ink-muted">正在加载委派任务…</span>
            {onOpenFullPanel ? (
              <button
                type="button"
                onClick={onOpenFullPanel}
                className="optical-btn-tonal rounded-full px-2.5 py-0.5 text-[10px] font-medium whitespace-nowrap cursor-pointer shrink-0"
              >
                总控面板
              </button>
            ) : null}
          </div>
          <div className="optical-shimmer h-3.5 w-1/2 rounded-opt-sm" />
          <div className="optical-shimmer h-3 w-3/4 rounded-opt-sm" />
        </div>
      );
    }
    return (
      <div className="rounded-opt-lg bg-surface-1 p-3.5 flex items-center justify-between gap-2 text-xs text-ink-muted">
        <span className="min-w-0 truncate">未找到该委派任务记录</span>
        {onOpenFullPanel ? (
          <button
            type="button"
            onClick={onOpenFullPanel}
            className="optical-btn-tonal rounded-full px-2.5 py-1 text-[11px] font-medium whitespace-nowrap cursor-pointer shrink-0"
          >
            总控面板
          </button>
        ) : null}
      </div>
    );
  }

  const meta = getStatusMeta(job.status);
  const isActiveRun = job.status === 'running' || job.status === 'queued';
  const showStop = job.status === 'running' && Boolean(onStop);
  const showApply = canApplyJob(job) && Boolean(onApply);
  const applyLabel = isReapplyJob(job) ? '重新应用' : isPartialSalvageJob(job) ? '审阅应用' : '应用';
  const showUndo = canUndoJob(job) && Boolean(onUndo);
  const showDiscard = canDiscardJob(job) && Boolean(onDiscard);
  const hasFooterActions = showStop || showApply || showUndo || showDiscard;
  const changedCount = job.changed_files?.length ?? 0;
  const ts = job.finished_at ?? job.created_at;
  const tsShort = formatTimestamp(ts);
  const tsFull = formatFullTimestamp(ts);
  const headline = (job.prompt_preview || job.prompt || '').replace(/\s+/g, ' ').trim();
  const errorBadge = formatErrorBadge(job.error, job.timeout_reason);
  const errorBadgeClass =
    job.status === 'timed_out' || job.timeout_reason
      ? 'bg-status-warning/10 text-status-warning'
      : 'bg-status-danger/10 text-status-danger';
  const outputTps = job.usage?.output_tps;
  const hasOutputTps = typeof outputTps === 'number' && outputTps > 0;

  return (
    <section
      className={`optical-prism prism-hover rounded-opt-lg bg-surface-1 overflow-hidden ${
        isActiveRun ? 'prism-active' : ''
      }`}
    >
      <header className="px-3.5 py-2.5 space-y-1.5">
        <div className="flex items-center justify-between gap-2">
          <div className="flex items-center gap-1.5 min-w-0">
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
            <span className="rounded-opt-sm bg-surface-2 px-1.5 py-0.5 text-[10px] font-mono text-ink-secondary whitespace-nowrap">
              {job.backend}
            </span>
            {tsShort ? (
              <span
                className="optical-tabular text-[10px] text-ink-subtle whitespace-nowrap"
                title={tsFull}
              >
                {tsShort}
              </span>
            ) : null}
            <span className="font-mono text-[10px] text-ink-subtle optical-tabular truncate">
              #{formatShortId(job.job_id)}
            </span>
          </div>

          <div className="flex items-center gap-2 shrink-0">
            <span className="optical-tabular text-[10px] text-ink-subtle whitespace-nowrap">
              {isActiveRun ? formatElapsed(job.created_at, nowMs) : formatJobDuration(job)}
              {!isActiveRun && hasOutputTps ? ` · ${formatTps(outputTps)}` : ''}
              {' · '}
              {formatJobTokens(job)}
              {changedCount > 0 ? ` · ${changedCount} 文件` : ''}
            </span>
            {onOpenFullPanel ? (
              <button
                type="button"
                onClick={onOpenFullPanel}
                className="optical-btn-tonal rounded-full px-2.5 py-0.5 text-[10px] font-medium whitespace-nowrap cursor-pointer shrink-0"
              >
                总控面板
              </button>
            ) : null}
          </div>
        </div>

        {headline ? (
          <div className="text-[11px] text-ink-secondary truncate" title={headline}>
            {headline}
          </div>
        ) : null}
      </header>

      <div className={hasFooterActions ? 'px-2.5' : 'px-2.5 pb-2.5'}>
        <LogDiffViewer
          embedded
          job={job}
          activeTab={activeTab}
          onTabChange={onTabChange}
          logText={logText}
          logLoading={logLoading}
          diffData={diffData}
          diffLoading={diffLoading}
          onRefreshLogs={onRefreshLogs}
          onRefreshDiff={onRefreshDiff}
          onToast={onToast}
          busy={busy}
          onStop={onStop}
          onApply={onApply}
          onUndo={onUndo}
          onDiscard={onDiscard}
          nowMs={nowMs}
          logEvents={logEvents}
        />
      </div>

      {hasFooterActions ? (
        <div className="flex items-center justify-end gap-1.5 px-3.5 pt-2.5 pb-2.5">
          {showDiscard ? (
            <button
              type="button"
              disabled={busy}
              onClick={() => onDiscard(job.job_id)}
              className="optical-btn-ghost rounded-full px-2.5 py-1 text-[11px] font-medium whitespace-nowrap cursor-pointer disabled:opacity-50"
            >
              丢弃
            </button>
          ) : null}
          {showStop ? (
            <button
              type="button"
              disabled={busy}
              onClick={() => onStop(job.job_id)}
              className="optical-btn-tonal rounded-full px-3 py-1 text-[11px] font-medium whitespace-nowrap cursor-pointer disabled:opacity-50"
            >
              停止
            </button>
          ) : null}
          {showApply ? (
            <button
              type="button"
              disabled={busy}
              onClick={() => onApply(job.job_id)}
              className="optical-btn-primary rounded-full px-3 py-1 text-[11px] font-medium whitespace-nowrap cursor-pointer disabled:opacity-50"
            >
              {applyLabel}
            </button>
          ) : null}
          {showUndo ? (
            <button
              type="button"
              disabled={busy}
              onClick={() => onUndo(job.job_id)}
              className="optical-btn-primary rounded-full px-3 py-1 text-[11px] font-medium whitespace-nowrap cursor-pointer disabled:opacity-50"
            >
              撤回
            </button>
          ) : null}
        </div>
      ) : null}
    </section>
  );
}
