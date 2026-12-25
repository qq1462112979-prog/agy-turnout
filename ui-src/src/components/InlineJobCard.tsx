import { LogDiffViewer, type ViewerTab } from './LogDiffViewer';
import type { DiffResponse, JobRecord, LogEvent } from '../types';
import {
  canApplyJob,
  canDiscardJob,
  canUndoJob,
  formatCacheHitRate,
  formatDiffStatCompact,
  formatDuration,
  formatElapsed,
  formatErrorBadge,
  formatFullTimestamp,
  formatShortId,
  formatTimestamp,
  formatTokens,
  formatTps,
  getAcceptanceBadgeClass,
  getAcceptanceBadges,
  getJobCacheHitRate,
  getJobCacheReadTokens,
  getJobNonCacheTokens,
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
  onRefreshSummary?: () => void;
  summaryLoading?: boolean;
  onToast: (type: 'info' | 'success' | 'warning' | 'error', title: string, desc?: string) => void;
  busy: boolean;
  onStop: (jobId: string) => void;
  onApply: (jobId: string, force?: boolean) => void;
  onUndo: (jobId: string) => void;
  onDiscard: (jobId: string) => void;
  onOpenFullPanel?: () => void;
  nowMs?: number;
  logEvents?: LogEvent[];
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
  onRefreshSummary,
  summaryLoading,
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
          aria-label="正在加载子任务详情"
        >
          <div className="flex items-center justify-between gap-2">
            <span className="min-w-0 truncate text-xs text-ink-muted">正在加载子任务…</span>
            {onOpenFullPanel ? (
              <button
                type="button"
                onClick={onOpenFullPanel}
                className="optical-btn-ghost rounded-full px-2.5 py-0.5 text-[10px] font-medium whitespace-nowrap cursor-pointer shrink-0"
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
        <span className="min-w-0 truncate">未找到该子任务记录</span>
        {onOpenFullPanel ? (
          <button
            type="button"
            onClick={onOpenFullPanel}
            className="optical-btn-ghost rounded-full px-2.5 py-1 text-[11px] font-medium whitespace-nowrap cursor-pointer shrink-0"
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
  const showForceRecover = Boolean(job.has_recoverable_changes) && Boolean(onApply);
  const cacheHitRate = getJobCacheHitRate(job);
  const hasFooterActions = showStop || showApply || showUndo || showDiscard || showForceRecover;
  const changedCount = job.changed_files?.length ?? 0;
  const diffStat = job.change_fingerprint ? formatDiffStatCompact(job.change_fingerprint) : '';
  const riskBadges = getAcceptanceBadges(job);
  const ts = job.finished_at ?? job.created_at;
  const tsShort = formatTimestamp(ts);
  const tsFull = formatFullTimestamp(ts);
  const headline = (job.prompt_preview || job.prompt || '').replace(/\s+/g, ' ').trim();
  const errorBadge = formatErrorBadge(job.error, job.timeout_reason ?? job.error_code);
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
                className={`shrink-0 rounded-opt-sm px-1.5 py-0.5 text-[10px] font-medium whitespace-nowrap ${getAcceptanceBadgeClass(badge.tone)}`}
              >
                {badge.label}
              </span>
            ))}
            <span className="rounded-opt-sm bg-surface-2 px-1.5 py-0.5 text-[10px] font-mono text-ink-secondary whitespace-nowrap">
              {job.backend}
            </span>
            {diffStat ? (
              <span
                className="rounded-opt-sm bg-surface-2 px-1.5 py-0.5 text-[10px] text-ink-secondary optical-tabular whitespace-nowrap"
                title="改动指纹"
              >
                {diffStat}
              </span>
            ) : null}
            {showForceRecover ? (
              <span
                className="rounded-opt-sm bg-surface-2 px-1.5 py-0.5 text-[10px] font-medium text-ink-secondary whitespace-nowrap"
                title="任务失联但隔离工作树中保留了可恢复改动，可强制恢复合入"
              >
                有可恢复改动
              </span>
            ) : null}
            {tsShort ? (
              <span
                className="optical-tabular text-[10px] text-ink-subtle whitespace-nowrap"
                title={tsFull}
              >
                {tsShort}
              </span>
            ) : null}
            <span className="min-w-0 truncate font-mono text-[10px] text-ink-subtle optical-tabular">
              #{formatShortId(job.job_id)}
            </span>
          </div>

          <div className="flex items-center gap-2 shrink-0">
            <span
              className="optical-tabular text-[10px] text-ink-subtle whitespace-nowrap"
              title={jobTokenTitle(job)}
            >
              {isActiveRun ? formatElapsed(job.created_at, nowMs) : formatJobDuration(job)}
              {!isActiveRun && hasOutputTps ? ` · ${formatTps(outputTps)}` : ''}
              {' · '}
              {formatJobTokens(job)}
              {cacheHitRate !== null ? ` · 命中 ${formatCacheHitRate(cacheHitRate)}` : ''}
              {changedCount > 0 && !diffStat ? ` · ${changedCount} 文件` : ''}
            </span>
            {onOpenFullPanel ? (
              <button
                type="button"
                onClick={onOpenFullPanel}
                className="optical-btn-ghost rounded-full px-2.5 py-0.5 text-[10px] font-medium whitespace-nowrap cursor-pointer shrink-0"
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
          onRefreshSummary={onRefreshSummary}
          summaryLoading={summaryLoading}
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
          {showForceRecover ? (
            <button
              type="button"
              disabled={busy}
              onClick={() => onApply(job.job_id, true)}
              className="optical-btn-tonal rounded-full px-3 py-1 text-[11px] font-medium whitespace-nowrap cursor-pointer disabled:opacity-50"
            >
              强制恢复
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
