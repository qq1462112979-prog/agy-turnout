import { useMemo, useRef, type ReactNode } from 'react';
import {
  LogDiffViewer,
  type LogDiffViewerProps,
  type ViewerTab,
} from './LogDiffViewer';
import type {
  DiffResponse,
  JobRecord,
  LogEvent,
  SwarmSummary,
  UiStateResponse,
} from '../types';
import {
  type AcceptanceBadge,
  canApplyJob,
  canDiscardJob,
  canUndoJob,
  formatCacheHitRate,
  formatDiffStatCompact,
  formatDuration,
  formatElapsed,
  formatErrorBadge,
  formatShortId,
  formatSwarmIntensity,
  formatTokens,
  formatTps,
  getAcceptanceBadgeClass,
  getAcceptanceBadges,
  getJobCacheHitRate,
  getJobCacheReadTokens,
  getJobNonCacheTokens,
  getStatusMeta,
  getSwarmRiskBadges,
  isPartialSalvageJob,
  isReapplyJob,
} from '../utils/format';

const STALL_THRESHOLD_MS = 45_000;

function mergeJobRiskBadges(jobs: JobRecord[]): AcceptanceBadge[] {
  const seen = new Set<string>();
  const badges: AcceptanceBadge[] = [];
  for (const job of jobs) {
    for (const badge of getAcceptanceBadges(job)) {
      if (seen.has(badge.key)) continue;
      seen.add(badge.key);
      badges.push(badge);
    }
  }
  return badges;
}

export interface ActiveSwarmWave {
  swarmId: string;
  summary?: SwarmSummary;
  jobs: JobRecord[];
  activeCount: number;
  runningCount: number;
  queuedCount: number;
  completedCount: number;
}

export interface MonitorPartition {
  activeSwarms: ActiveSwarmWave[];
  standaloneActiveJobs: JobRecord[];
  actionableJobs: JobRecord[];
  recentFinishedJobs: JobRecord[];
  activeCount: number;
  visibleJobIds: string[];
  defaultFocusJobId: string | null;
}

function isActiveJob(job: JobRecord): boolean {
  return job.status === 'running' || job.status === 'queued';
}

function isActionableJob(job: JobRecord): boolean {
  if (isActiveJob(job)) return false;
  return (
    canApplyJob(job) ||
    job.status === 'failed' ||
    job.status === 'timed_out' ||
    (job.status === 'stopped' && Boolean(job.has_recoverable_changes))
  );
}

function jobRecencyMs(job: JobRecord): number {
  const finished =
    typeof job.finished_at === 'number' && Number.isFinite(job.finished_at) ? job.finished_at : 0;
  const created =
    typeof job.created_at === 'number' && Number.isFinite(job.created_at) ? job.created_at : 0;
  return finished || created;
}

function orderWaveJobs(jobs: JobRecord[]): JobRecord[] {
  const newestFirst = (list: JobRecord[]): JobRecord[] =>
    [...list].sort((a, b) => jobRecencyMs(b) - jobRecencyMs(a));
  return [
    ...newestFirst(jobs.filter((job) => job.status === 'running')),
    ...newestFirst(jobs.filter((job) => job.status === 'queued')),
    ...newestFirst(jobs.filter((job) => job.status !== 'running' && job.status !== 'queued')),
  ];
}

export function partitionMonitorJobs(jobs: JobRecord[], swarms: SwarmSummary[]): MonitorPartition {
  const swarmById = new Map<string, SwarmSummary>();
  for (const swarm of swarms ?? []) {
    if (swarm?.swarm_id) swarmById.set(swarm.swarm_id, swarm);
  }

  const swarmJobCounts = new Map<string, number>();
  const jobsBySwarm = new Map<string, JobRecord[]>();
  for (const job of jobs) {
    const sid = typeof job.swarm_id === 'string' ? job.swarm_id.trim() : '';
    if (!sid) continue;
    swarmJobCounts.set(sid, (swarmJobCounts.get(sid) ?? 0) + 1);
    const existing = jobsBySwarm.get(sid);
    if (existing) existing.push(job);
    else jobsBySwarm.set(sid, [job]);
  }

  const shouldGroupSwarm = (sid: string): boolean => {
    if ((swarmJobCounts.get(sid) ?? 0) >= 2) return true;
    const summary = swarmById.get(sid);
    const totalFromSummary =
      typeof summary?.total_jobs === 'number' && Number.isFinite(summary.total_jobs)
        ? summary.total_jobs
        : 0;
    return totalFromSummary > 1;
  };

  const runningJobs: JobRecord[] = [];
  const queuedJobs: JobRecord[] = [];
  for (const job of jobs) {
    if (job.status === 'running') runningJobs.push(job);
    else if (job.status === 'queued') queuedJobs.push(job);
  }
  const activeJobIds = new Set<string>();
  for (const job of runningJobs) activeJobIds.add(job.job_id);
  for (const job of queuedJobs) activeJobIds.add(job.job_id);
  const activeCount = runningJobs.length + queuedJobs.length;

  const activeSwarmIds: string[] = [];
  const seenSwarmIds = new Set<string>();
  for (const job of jobs) {
    if (!activeJobIds.has(job.job_id)) continue;
    const sid = typeof job.swarm_id === 'string' ? job.swarm_id.trim() : '';
    if (!sid || seenSwarmIds.has(sid)) continue;
    if (!jobsBySwarm.has(sid)) continue;
    if (!shouldGroupSwarm(sid)) continue;
    seenSwarmIds.add(sid);
    activeSwarmIds.push(sid);
  }

  const activeSwarmJobIds = new Set<string>();
  const activeSwarms: ActiveSwarmWave[] = activeSwarmIds.map((swarmId) => {
    const ordered = orderWaveJobs(jobsBySwarm.get(swarmId) ?? []);
    let runningCount = 0;
    let queuedCount = 0;
    let completedCount = 0;
    for (const job of ordered) {
      activeSwarmJobIds.add(job.job_id);
      if (job.status === 'running') runningCount += 1;
      else if (job.status === 'queued') queuedCount += 1;
      else if (job.status === 'completed') completedCount += 1;
    }
    return {
      swarmId,
      summary: swarmById.get(swarmId),
      jobs: ordered,
      activeCount: runningCount + queuedCount,
      runningCount,
      queuedCount,
      completedCount,
    };
  });

  const standaloneActiveJobs = [...runningJobs, ...queuedJobs].filter(
    (job) => !activeSwarmJobIds.has(job.job_id),
  );

  const actionableJobs = jobs.filter(
    (job) =>
      !activeJobIds.has(job.job_id) &&
      !activeSwarmJobIds.has(job.job_id) &&
      isActionableJob(job),
  );
  const actionableIds = new Set(actionableJobs.map((job) => job.job_id));

  const recentFinishedJobs = jobs
    .filter(
      (job) =>
        !activeJobIds.has(job.job_id) &&
        !activeSwarmJobIds.has(job.job_id) &&
        !actionableIds.has(job.job_id),
    )
    .sort((a, b) => jobRecencyMs(b) - jobRecencyMs(a))
    .slice(0, 3);

  const visibleJobIds: string[] = [];
  const seenVisible = new Set<string>();
  const pushVisible = (job: JobRecord) => {
    if (seenVisible.has(job.job_id)) return;
    seenVisible.add(job.job_id);
    visibleJobIds.push(job.job_id);
  };
  for (const job of runningJobs) pushVisible(job);
  for (const job of queuedJobs) pushVisible(job);
  for (const wave of activeSwarms) {
    for (const job of wave.jobs) {
      if (!activeJobIds.has(job.job_id)) pushVisible(job);
    }
  }
  for (const job of actionableJobs) pushVisible(job);
  for (const job of recentFinishedJobs) pushVisible(job);

  const defaultFocusJobId =
    runningJobs[0]?.job_id ??
    queuedJobs[0]?.job_id ??
    actionableJobs[0]?.job_id ??
    recentFinishedJobs[0]?.job_id ??
    null;

  return {
    activeSwarms,
    standaloneActiveJobs,
    actionableJobs,
    recentFinishedJobs,
    activeCount,
    visibleJobIds,
    defaultFocusJobId,
  };
}

interface StallTrackEntry {
  signature: string;
  lastProgressMs: number;
}

function normalizeProgressEpochMs(ts: number): number {
  return ts > 1e12 ? ts : ts * 1000;
}

function useJobStallMap(
  jobs: JobRecord[],
  logsByJob: Record<string, { text: string; offset: number; events?: LogEvent[] }>,
  nowMs: number,
): Record<string, number> {
  const trackRef = useRef<Map<string, StallTrackEntry>>(new Map());

  return useMemo(() => {
    const track = trackRef.current;
    const stalled: Record<string, number> = {};
    const runningJobs = jobs.filter((job) => job.status === 'running');
    const runningIds = new Set(runningJobs.map((job) => job.job_id));

    for (const existingId of Array.from(track.keys())) {
      if (!runningIds.has(existingId)) track.delete(existingId);
    }

    for (const job of runningJobs) {
      const log = logsByJob[job.job_id];
      const signature = `${job.steps_count ?? 0}|${job.current_activity ?? ''}|${job.usage?.output_tokens ?? 0}|${job.last_activity_at ?? 0}|${log?.events?.length ?? 0}|${log?.offset ?? 0}`;
      const existing = track.get(job.job_id);
      if (!existing) {
        let initialProgressMs = nowMs;
        const lastActivityAt = job.last_activity_at;
        if (
          typeof lastActivityAt === 'number' &&
          Number.isFinite(lastActivityAt) &&
          lastActivityAt > 0
        ) {
          initialProgressMs = normalizeProgressEpochMs(lastActivityAt);
        } else if (
          (job.steps_count ?? 0) === 0 &&
          typeof job.created_at === 'number' &&
          Number.isFinite(job.created_at) &&
          job.created_at > 0
        ) {
          initialProgressMs = normalizeProgressEpochMs(job.created_at);
        }
        track.set(job.job_id, { signature, lastProgressMs: initialProgressMs });
      } else if (existing.signature !== signature) {
        existing.signature = signature;
        existing.lastProgressMs = nowMs;
      }

      const entry = track.get(job.job_id);
      if (!entry) continue;
      const silentMs = Math.max(0, nowMs - entry.lastProgressMs);
      if (silentMs >= STALL_THRESHOLD_MS) stalled[job.job_id] = silentMs;
    }

    return stalled;
  }, [jobs, logsByJob, nowMs]);
}

function formatStallDuration(ms: number): string {
  const totalSec = Math.max(0, Math.floor(ms / 1000));
  if (totalSec < 60) return `${totalSec}s`;
  const minutes = Math.floor(totalSec / 60);
  const seconds = totalSec % 60;
  return `${minutes}m${seconds < 10 ? '0' : ''}${seconds}s`;
}

type MonitorButtonVariant = 'primary' | 'tonal' | 'ghost';

function monitorBtnClass(variant: MonitorButtonVariant): string {
  const padding = variant === 'ghost' ? 'px-2 py-1' : 'px-2.5 py-1';
  return `optical-btn-${variant} inline-flex items-center justify-center whitespace-nowrap rounded-full ${padding} text-[11px] leading-tight font-medium cursor-pointer disabled:cursor-not-allowed disabled:opacity-50`;
}

function formatJobDuration(job: JobRecord): string {
  return job.duration_ms !== null && job.duration_ms !== undefined
    ? formatDuration(job.duration_ms)
    : '—';
}

function laneHeadline(job: JobRecord): string {
  const raw = job.current_activity || job.prompt_preview || job.prompt || job.summary || '';
  const text = raw.replace(/\s+/g, ' ').trim();
  if (text) return text;
  if (isActiveJob(job)) return '正在后台执行…';
  return '无摘要输出';
}

function jobLaneMetrics(job: JobRecord): { text: string; title?: string } {
  const parts: string[] = [];
  const outputTps = job.usage?.output_tps;
  if (typeof outputTps === 'number' && Number.isFinite(outputTps) && outputTps > 0) {
    parts.push(formatTps(outputTps));
  }
  if (job.usage) {
    const nonCache = getJobNonCacheTokens(job.usage);
    const cacheRead = getJobCacheReadTokens(job.usage);
    const cacheHitRate = getJobCacheHitRate(job);
    if (nonCache > 0) parts.push(`非缓存 ${formatTokens(nonCache)}`);
    if (cacheHitRate !== null) parts.push(`命中 ${formatCacheHitRate(cacheHitRate)}`);
    return {
      text: parts.join(' · '),
      title:
        cacheRead > 0
          ? `非缓存 ${formatTokens(nonCache)} · 缓存读 ${formatTokens(cacheRead)} · 总吞吐 ${formatTokens(nonCache + cacheRead)}`
          : undefined,
    };
  }
  return { text: parts.join(' · ') };
}

function waveCountsLabel(wave: ActiveSwarmWave): string {
  const parts: string[] = [];
  if (wave.runningCount > 0) parts.push(`${wave.runningCount} 运行`);
  if (wave.completedCount > 0) parts.push(`${wave.completedCount} 完成`);
  if (wave.queuedCount > 0) parts.push(`${wave.queuedCount} 排队`);
  return parts.join(' · ');
}

function waveTokenTelemetry(wave: ActiveSwarmWave): string | null {
  const summary = wave.summary;
  const fallbackNonCache = wave.jobs.reduce(
    (total, job) => total + getJobNonCacheTokens(job.usage),
    0,
  );
  const fallbackCacheRead = wave.jobs.reduce(
    (total, job) => total + getJobCacheReadTokens(job.usage),
    0,
  );
  const nonCache =
    typeof summary?.non_cache_tokens === 'number' && Number.isFinite(summary.non_cache_tokens)
      ? summary.non_cache_tokens
      : fallbackNonCache;
  const cacheRead =
    typeof summary?.cache_read_tokens === 'number' && Number.isFinite(summary.cache_read_tokens)
      ? summary.cache_read_tokens
      : fallbackCacheRead;
  const parts: string[] = [];
  if (nonCache > 0) parts.push(`非缓存 ${formatTokens(nonCache)}`);
  if (cacheRead > 0) parts.push(`缓存读 ${formatTokens(cacheRead)}`);
  return parts.length > 0 ? parts.join(' · ') : null;
}

function buildStandbyRecap(jobs: JobRecord[], swarms: SwarmSummary[]): string | null {
  if (jobs.length === 0) return null;
  const finished = jobs.filter((job) => !isActiveJob(job));
  const pool = finished.length > 0 ? finished : jobs;
  const sorted = [...pool].sort((a, b) => jobRecencyMs(b) - jobRecencyMs(a));
  const mostRecent = sorted[0];
  if (!mostRecent) return null;

  const recentSwarmId =
    typeof mostRecent.swarm_id === 'string' ? mostRecent.swarm_id.trim() : '';
  if (recentSwarmId) {
    const summary = (swarms ?? []).find((swarm) => swarm.swarm_id === recentSwarmId);
    if (summary) {
      const swarmJobs = jobs.filter((job) => {
        const sid = typeof job.swarm_id === 'string' ? job.swarm_id.trim() : '';
        return sid === recentSwarmId;
      });
      const totalJobs =
        typeof summary.total_jobs === 'number' &&
        Number.isFinite(summary.total_jobs) &&
        summary.total_jobs > 0
          ? summary.total_jobs
          : swarmJobs.length;
      const nonCache =
        typeof summary.non_cache_tokens === 'number' && Number.isFinite(summary.non_cache_tokens)
          ? summary.non_cache_tokens
          : swarmJobs.reduce((total, job) => total + getJobNonCacheTokens(job.usage), 0);
      const cacheRead =
        typeof summary.cache_read_tokens === 'number' && Number.isFinite(summary.cache_read_tokens)
          ? summary.cache_read_tokens
          : swarmJobs.reduce((total, job) => total + getJobCacheReadTokens(job.usage), 0);
      const parts = [`最近一波 Swarm #${formatShortId(recentSwarmId)}`, `${totalJobs} 任务`];
      if (nonCache > 0) parts.push(`非缓存 ${formatTokens(nonCache)}`);
      if (cacheRead > 0) parts.push(`缓存读 ${formatTokens(cacheRead)}`);
      return parts.join(' · ');
    }
  }

  const recent = sorted.slice(0, 3);
  if (recent.length === 0) return null;
  const parts = [`近期 ${recent.length} 条完成`];

  const tpsValues = recent
    .map((job) => job.usage?.output_tps)
    .filter(
      (value): value is number => typeof value === 'number' && Number.isFinite(value) && value > 0,
    );
  if (tpsValues.length > 0) {
    const avgTps = tpsValues.reduce((total, value) => total + value, 0) / tpsValues.length;
    if (Number.isFinite(avgTps) && avgTps > 0) parts.push(`平均速度 ${formatTps(avgTps)}`);
  } else {
    let tokens = 0;
    let durationMs = 0;
    for (const job of recent) {
      if (job.usage) {
        const output =
          typeof job.usage.output_tokens === 'number' && Number.isFinite(job.usage.output_tokens)
            ? job.usage.output_tokens
            : 0;
        const reasoning =
          typeof job.usage.reasoning_tokens === 'number' &&
          Number.isFinite(job.usage.reasoning_tokens)
            ? job.usage.reasoning_tokens
            : 0;
        tokens += output + reasoning;
      }
      if (
        typeof job.duration_ms === 'number' &&
        Number.isFinite(job.duration_ms) &&
        job.duration_ms > 0
      ) {
        durationMs += job.duration_ms;
      }
    }
    if (tokens > 0 && durationMs > 0) {
      const avgTps = tokens / (durationMs / 1000);
      if (Number.isFinite(avgTps) && avgTps > 0) parts.push(`平均速度 ${formatTps(avgTps)}`);
    }
  }

  let cacheRead = 0;
  let nonCache = 0;
  for (const job of recent) {
    cacheRead += getJobCacheReadTokens(job.usage);
    nonCache += getJobNonCacheTokens(job.usage);
  }
  const denominator = cacheRead + nonCache;
  if (denominator > 0) {
    const hitRate = cacheRead / denominator;
    if (Number.isFinite(hitRate)) parts.push(`缓存命中 ${formatCacheHitRate(hitRate)}`);
  }
  return parts.join(' · ');
}

interface MonitorActionHandlers {
  onStop: (jobId: string) => void;
  onApply: (jobId: string, force?: boolean) => void;
  onUndo: (jobId: string) => void;
  onDiscard: (jobId: string) => void;
}

function MonitorQuickActions({
  job,
  busy,
  handlers,
  includeDiscard = true,
}: {
  job: JobRecord;
  busy: boolean;
  handlers: MonitorActionHandlers;
  includeDiscard?: boolean;
}) {
  const active = isActiveJob(job);
  const applyLabel = isReapplyJob(job)
    ? '重新应用'
    : isPartialSalvageJob(job)
      ? '审阅应用'
      : '应用';

  return (
    <>
      {active ? (
        <button
          type="button"
          disabled={busy}
          onClick={(e) => {
            e.stopPropagation();
            handlers.onStop(job.job_id);
          }}
          className={monitorBtnClass('tonal')}
        >
          {job.status === 'queued' ? '取消排队' : '停止'}
        </button>
      ) : null}
      {job.has_recoverable_changes ? (
        <button
          type="button"
          disabled={busy}
          onClick={(e) => {
            e.stopPropagation();
            handlers.onApply(job.job_id, true);
          }}
          className={monitorBtnClass('tonal')}
        >
          强制恢复
        </button>
      ) : null}
      {canApplyJob(job) ? (
        <button
          type="button"
          disabled={busy}
          onClick={(e) => {
            e.stopPropagation();
            handlers.onApply(job.job_id);
          }}
          className={monitorBtnClass('primary')}
        >
          {applyLabel}
        </button>
      ) : null}
      {canUndoJob(job) ? (
        <button
          type="button"
          disabled={busy}
          onClick={(e) => {
            e.stopPropagation();
            handlers.onUndo(job.job_id);
          }}
          className={monitorBtnClass('primary')}
        >
          撤回
        </button>
      ) : null}
      {includeDiscard && canDiscardJob(job) ? (
        <button
          type="button"
          disabled={busy}
          onClick={(e) => {
            e.stopPropagation();
            handlers.onDiscard(job.job_id);
          }}
          className={monitorBtnClass('ghost')}
        >
          丢弃
        </button>
      ) : null}
    </>
  );
}

function MonitorActiveRow({
  job,
  isSelected,
  stalledMs,
  nowMs,
  busyJobId,
  onSelect,
  handlers,
}: {
  job: JobRecord;
  isSelected: boolean;
  stalledMs?: number;
  nowMs: number;
  busyJobId: string | null;
  onSelect: (jobId: string) => void;
  handlers: MonitorActionHandlers;
}) {
  const meta = getStatusMeta(job.status);
  const active = isActiveJob(job);
  const stalled =
    job.status === 'running' && stalledMs !== undefined && stalledMs >= STALL_THRESHOLD_MS;
  const headline = laneHeadline(job);
  const metrics = jobLaneMetrics(job);
  const busy = busyJobId === job.job_id;
  const diffStat = job.change_fingerprint ? formatDiffStatCompact(job.change_fingerprint) : '';
  const riskBadges = getAcceptanceBadges(job);

  return (
    <div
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
      className="optical-luma-item min-w-0 cursor-pointer px-3 py-2 space-y-1"
    >
      <div className="flex min-w-0 flex-wrap items-center justify-between gap-x-2 gap-y-1">
        <div className="flex min-w-0 flex-1 flex-wrap items-center gap-1.5">
          <span
            className={`h-2 w-2 shrink-0 rounded-full ${
              stalled ? 'bg-status-warning' : meta.dotClass
            } ${active ? 'animate-pulse' : ''}`}
            aria-hidden="true"
          />
          <span className={`shrink-0 text-xs font-medium whitespace-nowrap ${meta.textClass}`}>
            {meta.label}
          </span>
          {job.task_type ? (
            <span className="shrink-0 rounded-full bg-surface-3 px-1.5 py-0.5 text-[10px] text-ink-muted whitespace-nowrap">
              {job.task_type}
            </span>
          ) : null}
          <span className="shrink-0 rounded-full bg-surface-3 px-1.5 py-0.5 text-[10px] text-ink-secondary whitespace-nowrap">
            {job.backend}
          </span>
          {riskBadges.map((badge) => (
            <span
              key={badge.key}
              className={`shrink-0 rounded-full px-1.5 py-0.5 text-[10px] font-medium whitespace-nowrap ${getAcceptanceBadgeClass(badge.tone)}`}
            >
              {badge.label}
            </span>
          ))}
          {diffStat ? (
            <span className="shrink-0 rounded-full bg-surface-3 px-1.5 py-0.5 text-[10px] text-ink-secondary optical-tabular whitespace-nowrap">
              {diffStat}
            </span>
          ) : null}
          <span className="min-w-0 truncate font-mono text-[10px] text-ink-subtle optical-tabular">
            #{formatShortId(job.job_id)}
          </span>
        </div>

        <div className="flex min-w-0 max-w-full flex-wrap items-center justify-end gap-1.5">
          <span className="shrink-0 optical-tabular text-[10px] text-ink-subtle whitespace-nowrap">
            {active ? formatElapsed(job.created_at, nowMs) : formatJobDuration(job)}
          </span>
          {active && typeof job.steps_count === 'number' && job.steps_count > 0 ? (
            <span className="shrink-0 optical-tabular text-[10px] text-ink-subtle whitespace-nowrap">
              第 {job.steps_count} 步
            </span>
          ) : null}
          {stalled && stalledMs !== undefined ? (
            <span
              className="shrink-0 optical-tabular text-[10px] font-medium text-status-warning whitespace-nowrap"
              title="超过 45 秒无新步骤或输出推进，建议查看执行过程或考虑停止"
            >
              静默 {formatStallDuration(stalledMs)}
            </span>
          ) : null}
          {isSelected ? (
            <span className="shrink-0 text-[10px] text-ink-subtle whitespace-nowrap">检视中</span>
          ) : (
            <MonitorQuickActions job={job} busy={busy} handlers={handlers} />
          )}
        </div>
      </div>

      <div className="flex min-w-0 items-center justify-between gap-2 text-[11px]">
        <span
          className={`min-w-0 flex-1 truncate ${active ? 'text-ink-primary' : 'text-ink-muted'}`}
          title={headline}
        >
          {headline}
        </span>
        {metrics.text ? (
          <span
            className="min-w-0 max-w-[55%] shrink truncate text-right optical-tabular text-[10px] text-ink-subtle"
            title={metrics.title}
          >
            {metrics.text}
          </span>
        ) : null}
      </div>
    </div>
  );
}

function MonitorHistoryRow({
  job,
  isSelected,
  isActionable,
  busyJobId,
  onSelect,
  handlers,
}: {
  job: JobRecord;
  isSelected: boolean;
  isActionable: boolean;
  busyJobId: string | null;
  onSelect: (jobId: string) => void;
  handlers: MonitorActionHandlers;
}) {
  const meta = getStatusMeta(job.status);
  const errorBadge = formatErrorBadge(job.error, job.timeout_reason ?? job.error_code);
  const errorBadgeClass =
    job.status === 'timed_out' || job.timeout_reason
      ? 'bg-status-warning/10 text-status-warning'
      : 'bg-status-danger/10 text-status-danger';
  const headline = laneHeadline(job);
  const metrics = jobLaneMetrics(job);
  const busy = busyJobId === job.job_id;
  const diffStat = job.change_fingerprint ? formatDiffStatCompact(job.change_fingerprint) : '';
  const riskBadges = getAcceptanceBadges(job);

  return (
    <div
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
      className="optical-luma-item min-w-0 cursor-pointer px-3 py-2 space-y-1"
    >
      <div className="flex min-w-0 flex-wrap items-center justify-between gap-x-2 gap-y-1">
        <div className="flex min-w-0 flex-1 flex-wrap items-center gap-1.5">
          <span
            className={`h-2 w-2 shrink-0 rounded-full ${meta.dotClass}`}
            aria-hidden="true"
          />
          <span className={`shrink-0 text-xs font-medium whitespace-nowrap ${meta.textClass}`}>
            {meta.label}
          </span>
          {isActionable ? (
            <span className="shrink-0 rounded-full bg-surface-3 px-1.5 py-0.5 text-[10px] text-ink-muted whitespace-nowrap">
              待处理
            </span>
          ) : null}
          {errorBadge ? (
            <span
              className={`shrink-0 rounded-full px-1.5 py-0.5 text-[10px] font-medium whitespace-nowrap ${errorBadgeClass}`}
            >
              {errorBadge}
            </span>
          ) : null}
          {riskBadges.map((badge) => (
            <span
              key={badge.key}
              className={`shrink-0 rounded-full px-1.5 py-0.5 text-[10px] font-medium whitespace-nowrap ${getAcceptanceBadgeClass(badge.tone)}`}
            >
              {badge.label}
            </span>
          ))}
          {job.task_type ? (
            <span className="shrink-0 rounded-full bg-surface-3 px-1.5 py-0.5 text-[10px] text-ink-muted whitespace-nowrap">
              {job.task_type}
            </span>
          ) : null}
          <span className="shrink-0 rounded-full bg-surface-3 px-1.5 py-0.5 text-[10px] text-ink-secondary whitespace-nowrap">
            {job.backend}
          </span>
          {diffStat ? (
            <span className="shrink-0 rounded-full bg-surface-3 px-1.5 py-0.5 text-[10px] text-ink-secondary optical-tabular whitespace-nowrap">
              {diffStat}
            </span>
          ) : null}
          <span className="min-w-0 truncate font-mono text-[10px] text-ink-subtle optical-tabular">
            #{formatShortId(job.job_id)}
          </span>
        </div>

        <div className="flex min-w-0 max-w-full flex-wrap items-center justify-end gap-1.5">
          <span className="shrink-0 optical-tabular text-[10px] text-ink-subtle whitespace-nowrap">
            {formatJobDuration(job)}
          </span>
          {isSelected ? (
            <span className="shrink-0 text-[10px] text-ink-subtle whitespace-nowrap">检视中</span>
          ) : (
            <MonitorQuickActions job={job} busy={busy} handlers={handlers} />
          )}
        </div>
      </div>

      <div className="flex min-w-0 items-center justify-between gap-2 text-[11px]">
        <span className="min-w-0 flex-1 truncate text-ink-muted" title={headline}>
          {headline}
        </span>
        {metrics.text ? (
          <span
            className="min-w-0 max-w-[55%] shrink truncate text-right optical-tabular text-[10px] text-ink-subtle"
            title={metrics.title}
          >
            {metrics.text}
          </span>
        ) : null}
      </div>
    </div>
  );
}

export interface MonitorViewProps {
  jobs: JobRecord[];
  totalScopedCount: number;
  swarms: SwarmSummary[];
  swarmConfig?: UiStateResponse['swarm'];
  limits?: UiStateResponse['limits'];
  selectedJob: JobRecord | null;
  isPinned: boolean;
  viewerTab: ViewerTab;
  onTabChange: (tab: ViewerTab) => void;
  logsByJob: Record<string, { text: string; offset: number; events?: LogEvent[] }>;
  logLoadingId: string | null;
  diffsByJob: Record<string, DiffResponse>;
  diffLoadingId: string | null;
  nowMs: number;
  busyJobId: string | null;
  busySwarmId: string | null;
  scopeFilterBar: ReactNode;
  onSelectJob: (jobId: string) => void;
  onUnpinFollow: () => void;
  onSwitchToTasksView: () => void;
  onRefreshLogs: (jobId: string) => void;
  onRefreshDiff: (jobId: string) => void;
  onRefreshSummary?: () => void;
  summaryLoading?: boolean;
  onToast: LogDiffViewerProps['onToast'];
  onStop: (jobId: string) => void;
  onApply: (jobId: string, force?: boolean) => void;
  onUndo: (jobId: string) => void;
  onDiscard: (jobId: string) => void;
  onSwarmAction: (
    swarmId: string,
    action: 'stop' | 'apply' | 'undo' | 'discard',
    force?: boolean,
  ) => void;
}

export function MonitorView({
  jobs,
  totalScopedCount,
  swarms,
  swarmConfig,
  selectedJob,
  isPinned,
  viewerTab,
  onTabChange,
  logsByJob,
  logLoadingId,
  diffsByJob,
  diffLoadingId,
  nowMs,
  busyJobId,
  busySwarmId,
  scopeFilterBar,
  onSelectJob,
  onUnpinFollow,
  onSwitchToTasksView,
  onRefreshLogs,
  onRefreshDiff,
  onRefreshSummary,
  summaryLoading,
  onToast,
  onStop,
  onApply,
  onUndo,
  onDiscard,
  onSwarmAction,
}: MonitorViewProps) {
  const partition = useMemo(() => partitionMonitorJobs(jobs, swarms), [jobs, swarms]);
  const { activeSwarms, standaloneActiveJobs, actionableJobs, recentFinishedJobs, activeCount } =
    partition;
  const stallMap = useJobStallMap(jobs, logsByJob, nowMs);
  const selectedJobId = selectedJob?.job_id ?? null;

  const handlers: MonitorActionHandlers = { onStop, onApply, onUndo, onDiscard };
  const hasHistory = actionableJobs.length > 0 || recentFinishedJobs.length > 0;
  const visibleCount = actionableJobs.length + recentFinishedJobs.length;

  const viewer = (
    <LogDiffViewer
      job={selectedJob}
      activeTab={viewerTab}
      onTabChange={onTabChange}
      logText={selectedJob ? (logsByJob[selectedJob.job_id]?.text ?? '') : ''}
      logEvents={selectedJob ? logsByJob[selectedJob.job_id]?.events : undefined}
      logLoading={Boolean(selectedJob && logLoadingId === selectedJob.job_id)}
      nowMs={nowMs}
      diffData={selectedJob ? (diffsByJob[selectedJob.job_id] ?? null) : null}
      diffLoading={Boolean(selectedJob && diffLoadingId === selectedJob.job_id)}
      onRefreshLogs={() => {
        if (selectedJob) onRefreshLogs(selectedJob.job_id);
      }}
      onRefreshDiff={() => {
        if (selectedJob) onRefreshDiff(selectedJob.job_id);
      }}
      onRefreshSummary={onRefreshSummary}
      summaryLoading={summaryLoading}
      onToast={onToast}
      busy={Boolean(selectedJob && busyJobId === selectedJob.job_id)}
      onStop={onStop}
      onApply={(id, force) => onApply(id, force)}
      onUndo={onUndo}
      onDiscard={onDiscard}
    />
  );

  const historyList = (
    <div className="optical-luma-list border-t border-b border-divider divide-y divide-divider bg-surface-1">
      {actionableJobs.map((job) => (
        <MonitorHistoryRow
          key={job.job_id}
          job={job}
          isSelected={selectedJobId === job.job_id}
          isActionable
          busyJobId={busyJobId}
          onSelect={onSelectJob}
          handlers={handlers}
        />
      ))}
      {recentFinishedJobs.map((job) => (
        <MonitorHistoryRow
          key={job.job_id}
          job={job}
          isSelected={selectedJobId === job.job_id}
          isActionable={false}
          busyJobId={busyJobId}
          onSelect={onSelectJob}
          handlers={handlers}
        />
      ))}
    </div>
  );

  const showHistorySection = hasHistory || totalScopedCount > activeCount;
  const standbyRecap = activeCount === 0 ? buildStandbyRecap(jobs, swarms ?? []) : null;

  return (
    <div className="space-y-5">
      {activeCount > 0 ? (
        <section className="space-y-2">
          {scopeFilterBar}
          <div className="optical-luma-list border-t border-b border-divider divide-y divide-divider bg-surface-1">
            {activeSwarms.map((wave) => {
              const telemetry = waveTokenTelemetry(wave);
              const swarmRiskBadges = wave.summary
                ? getSwarmRiskBadges(wave.summary)
                : mergeJobRiskBadges(wave.jobs);
              const fallbackAdded = wave.jobs.reduce(
                (total, job) => total + (job.change_fingerprint?.total_added ?? 0),
                0,
              );
              const fallbackDeleted = wave.jobs.reduce(
                (total, job) => total + (job.change_fingerprint?.total_deleted ?? 0),
                0,
              );
              const waveAdded =
                typeof wave.summary?.total_added === 'number' &&
                Number.isFinite(wave.summary.total_added)
                  ? wave.summary.total_added
                  : fallbackAdded;
              const waveDeleted =
                typeof wave.summary?.total_deleted === 'number' &&
                Number.isFinite(wave.summary.total_deleted)
                  ? wave.summary.total_deleted
                  : fallbackDeleted;
              const waveChangedFiles =
                typeof wave.summary?.changed_files_count === 'number' &&
                wave.summary.changed_files_count > 0
                  ? wave.summary.changed_files_count
                  : 0;
              const waveDiffLabel =
                waveAdded > 0 || waveDeleted > 0
                  ? `+${waveAdded}/-${waveDeleted}${waveChangedFiles > 0 ? ` · ${waveChangedFiles}文件` : ''}`
                  : '';
              return (
                <div key={`swarm:${wave.swarmId}`}>
                  <div className="flex min-w-0 flex-wrap items-center justify-between gap-2 bg-surface-2/60 px-3 py-2">
                    <div className="flex min-w-0 flex-1 flex-wrap items-center gap-x-1.5 gap-y-0.5">
                      <span
                        className={`shrink-0 text-xs font-semibold tracking-tight whitespace-nowrap ${getStatusMeta('running').textClass}`}
                      >
                        {wave.runningCount > 0 ? 'Swarming' : 'Swarm'}
                      </span>
                      <span className="shrink-0 font-mono text-[10px] text-ink-subtle optical-tabular whitespace-nowrap">
                        #{formatShortId(wave.swarmId)}
                      </span>
                      <span className="shrink-0 text-[11px] text-ink-secondary whitespace-nowrap">
                        {waveCountsLabel(wave)}
                      </span>
                      {waveDiffLabel ? (
                        <span className="shrink-0 rounded-full bg-surface-3 px-1.5 py-0.5 text-[10px] text-ink-secondary optical-tabular whitespace-nowrap">
                          {waveDiffLabel}
                        </span>
                      ) : null}
                      {swarmRiskBadges.map((badge) => (
                        <span
                          key={badge.key}
                          className={`shrink-0 rounded-full px-1.5 py-0.5 text-[10px] font-medium whitespace-nowrap ${getAcceptanceBadgeClass(badge.tone)}`}
                        >
                          {badge.label}
                        </span>
                      ))}
                      {telemetry ? (
                        <span className="min-w-0 truncate text-[10px] text-ink-subtle optical-tabular">
                          {telemetry}
                        </span>
                      ) : null}
                    </div>
                    <button
                      type="button"
                      disabled={busySwarmId === wave.swarmId}
                      onClick={() => onSwarmAction(wave.swarmId, 'stop')}
                      className={`${monitorBtnClass('tonal')} shrink-0`}
                    >
                      整批停止
                    </button>
                  </div>
                  <div className="border-t border-divider pl-3">
                    <div className="border-l border-divider divide-y divide-divider">
                      {wave.jobs.map((job) => (
                        <MonitorActiveRow
                          key={job.job_id}
                          job={job}
                          isSelected={selectedJobId === job.job_id}
                          stalledMs={stallMap[job.job_id]}
                          nowMs={nowMs}
                          busyJobId={busyJobId}
                          onSelect={onSelectJob}
                          handlers={handlers}
                        />
                      ))}
                    </div>
                  </div>
                </div>
              );
            })}
            {standaloneActiveJobs.map((job) => (
              <MonitorActiveRow
                key={job.job_id}
                job={job}
                isSelected={selectedJobId === job.job_id}
                stalledMs={stallMap[job.job_id]}
                nowMs={nowMs}
                busyJobId={busyJobId}
                onSelect={onSelectJob}
                handlers={handlers}
              />
            ))}
          </div>
        </section>
      ) : (
        <section className="space-y-2">
          {scopeFilterBar}
          <div className="space-y-2 border-t border-b border-divider bg-surface-1 px-3.5 py-3">
            <div className="flex min-w-0 flex-wrap items-center justify-between gap-2">
              <div className="flex min-w-0 flex-1 flex-wrap items-center gap-x-2 gap-y-1">
                <span
                  className="h-2 w-2 shrink-0 rounded-full bg-ink-subtle"
                  aria-hidden="true"
                />
                <span className="shrink-0 text-xs font-medium text-ink-secondary whitespace-nowrap">
                  当前无运行中任务
                </span>
                {swarmConfig ? (
                  <span className="min-w-0 truncate text-[10px] text-ink-subtle optical-tabular">
                    Swarm {formatSwarmIntensity(swarmConfig.intensity)} · 上限{' '}
                    {swarmConfig.max_concurrency} 路
                  </span>
                ) : null}
              </div>
              <button
                type="button"
                onClick={onSwitchToTasksView}
                className={`${monitorBtnClass('ghost')} shrink-0`}
              >
                查看全部任务 →
              </button>
            </div>
            {standbyRecap ? (
              <div className="break-words text-[10px] leading-relaxed text-ink-muted optical-tabular">
                {standbyRecap}
              </div>
            ) : null}
          </div>
        </section>
      )}

      {selectedJob !== null ? (
        <section className="space-y-2">
          <div className="flex min-w-0 flex-wrap items-center justify-between gap-2 px-1">
            <div className="min-w-0 flex-1 truncate text-[11px] font-mono uppercase tracking-wider text-ink-subtle">
              02 / 实时盯盘
            </div>
            {isPinned ? (
              <button
                type="button"
                onClick={onUnpinFollow}
                className={`${monitorBtnClass('ghost')} shrink-0`}
              >
                {activeCount > 0 ? '跟随活跃任务' : '恢复自动跟随'}
              </button>
            ) : null}
          </div>
          {viewer}
        </section>
      ) : null}

      {showHistorySection ? (
        <section className="space-y-2">
          <div className="flex min-w-0 flex-wrap items-center justify-between gap-2 px-1">
            <div className="min-w-0 flex-1 truncate text-[11px] font-mono uppercase tracking-wider text-ink-subtle">
              03 / 待处理与近期完成
            </div>
          </div>
          {hasHistory ? historyList : null}
          <div className="flex min-w-0 flex-wrap items-center justify-end gap-2 px-1">
            {totalScopedCount > visibleCount ? (
              <span className="min-w-0 truncate text-[10px] text-ink-subtle">
                仅显示待处理与最近 3 条
              </span>
            ) : null}
            <button
              type="button"
              onClick={onSwitchToTasksView}
              className={`${monitorBtnClass('ghost')} shrink-0`}
            >
              查看全部任务（共 {totalScopedCount} 条）→
            </button>
          </div>
        </section>
      ) : null}
    </div>
  );
}
