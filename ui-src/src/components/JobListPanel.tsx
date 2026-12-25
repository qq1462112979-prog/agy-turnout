import { useEffect, useLayoutEffect, useRef, useState, type ReactNode } from 'react';
import { OpticalCollapse, OpticalScrollArea } from '../optical/react/index';
import type { JobRecord, SwarmSummary } from '../types';
import {
  type AcceptanceBadge,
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

export interface JobListPanelProps {
  jobs: JobRecord[];
  totalCount?: number;
  visibleCount?: number;
  mode: 'accordion' | 'compact';
  selectedJobId: string | null;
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
  onToast?: (type: 'info' | 'success' | 'warning' | 'error', title: string, desc?: string) => void;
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

interface PrimaryActionSpec {
  label: string;
  variant: 'primary' | 'tonal';
  onClick: () => void;
}

type ActionButtonVariant = 'primary' | 'tonal' | 'ghost';
type JobListLayout = 'accordion' | 'compact';

function actionButtonClass(variant: ActionButtonVariant, mode: JobListLayout): string {
  const paddingClass =
    mode === 'accordion'
      ? variant === 'ghost'
        ? 'px-2.5 py-1'
        : 'px-3 py-1'
      : variant === 'ghost'
        ? 'px-2 py-1'
        : 'px-2.5 py-1';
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
  const riskBadges = getAcceptanceBadges(resolvedJob);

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
  const isActiveRun = job.status === 'running' || job.status === 'queued';
  const changedCount = job.changed_files?.length ?? 0;
  const taskType = resolvedJob.task_type || job.task_type;
  const ts = jobTimestamp(job);
  const errorBadge = formatErrorBadge(
    resolvedJob.error,
    resolvedJob.timeout_reason ?? resolvedJob.error_code,
  );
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
    'accordion',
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
                  className={actionButtonClass('ghost', 'accordion')}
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

type SwarmBatchAction = 'stop' | 'apply' | 'undo' | 'discard';

interface SwarmBatchCardProps {
  swarmId: string;
  summary?: SwarmSummary;
  jobs: JobRecord[];
  mode: 'accordion' | 'compact';
  selectedJobId?: string | null;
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

function resolveSwarmBadge(
  jobs: JobRecord[],
  summary: SwarmSummary | undefined,
): { label: 'Swarm' | 'Swarming'; textClass: string } {
  const counts: Record<string, number> = {};
  for (const job of jobs) {
    counts[job.status] = (counts[job.status] ?? 0) + 1;
  }
  if (Object.keys(counts).length === 0 && summary?.counts && typeof summary.counts === 'object') {
    for (const [status, count] of Object.entries(summary.counts)) {
      if (typeof count === 'number' && count > 0) counts[status] = count;
    }
  }
  const hasAny = (...statuses: string[]) =>
    statuses.some((status) => (counts[status] ?? 0) > 0);
  if (hasAny('running', 'queued')) return { label: 'Swarming', textClass: getStatusMeta('running').textClass };
  if (hasAny('failed')) return { label: 'Swarm', textClass: getStatusMeta('failed').textClass };
  if (hasAny('timed_out', 'reverted')) return { label: 'Swarm', textClass: getStatusMeta('timed_out').textClass };
  if (hasAny('completed', 'applied')) return { label: 'Swarm', textClass: getStatusMeta('applied').textClass };
  return { label: 'Swarm', textClass: getStatusMeta('stopped').textClass };
}

function SwarmBatchCard({
  swarmId,
  summary,
  jobs,
  mode,
  selectedJobId,
  busy,
  onSwarmAction,
  children,
}: SwarmBatchCardProps) {
  const isCompact = mode === 'compact';
  const containsSelected = Boolean(
    selectedJobId && jobs.some((job) => job.job_id === selectedJobId),
  );
  const [open, setOpen] = useState<boolean>(() =>
    jobs.some((job) => job.status === 'running' || job.status === 'queued'),
  );

  const statusSummary = buildSwarmStatusSummary(summary, jobs);
  const swarmBadge = resolveSwarmBadge(jobs, summary);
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
  const swarmRiskBadges = summary ? getSwarmRiskBadges(summary) : mergeJobRiskBadges(jobs);
  const fallbackAdded = jobs.reduce(
    (total, job) => total + (job.change_fingerprint?.total_added ?? 0),
    0,
  );
  const fallbackDeleted = jobs.reduce(
    (total, job) => total + (job.change_fingerprint?.total_deleted ?? 0),
    0,
  );
  const totalAdded =
    typeof summary?.total_added === 'number' && Number.isFinite(summary.total_added)
      ? summary.total_added
      : fallbackAdded;
  const totalDeleted =
    typeof summary?.total_deleted === 'number' && Number.isFinite(summary.total_deleted)
      ? summary.total_deleted
      : fallbackDeleted;
  const swarmChangedFiles =
    typeof summary?.changed_files_count === 'number' && summary.changed_files_count > 0
      ? summary.changed_files_count
      : 0;

  const actions: Array<{ key: SwarmBatchAction; label: string; variant: ActionButtonVariant }> = [];
  if (summary?.can_stop) {
    actions.push({ key: 'stop', label: '整批停止', variant: 'tonal' });
  }
  if (summary?.can_apply && jobs.some(canApplyJob)) {
    actions.push({ key: 'apply', label: '整批合入', variant: 'primary' });
  }
  if (summary?.can_undo) {
    actions.push({ key: 'undo', label: '整批撤回', variant: 'primary' });
  }
  if (summary?.can_discard) {
    actions.push({ key: 'discard', label: '整批丢弃', variant: 'ghost' });
  }

  const isActive =
    jobs.some((job) => job.status === 'running' || job.status === 'queued') ||
    ((summary as (SwarmSummary & { running?: number }) | undefined)?.running ?? 0) > 0;
  const headerSelected = isCompact && !open && containsSelected;

  return (
    <div
      className={
        isCompact
          ? 'bg-surface-1'
          : `optical-prism prism-hover ${isActive && !open ? 'prism-active' : ''} rounded-opt-lg bg-surface-2`
      }
    >
      <div
        role="button"
        tabIndex={0}
        aria-expanded={open}
        data-selected={isCompact ? (headerSelected ? 'true' : 'false') : undefined}
        onClick={() => setOpen((prev) => !prev)}
        onKeyDown={(e) => {
          if (e.target !== e.currentTarget) return;
          if (e.key === 'Enter' || e.key === ' ') {
            e.preventDefault();
            setOpen((prev) => !prev);
          }
        }}
        className={`${isCompact ? 'optical-luma-item ' : ''}cursor-pointer space-y-1.5 ${
          mode === 'accordion' ? 'px-3.5 py-2.5' : 'px-3 py-2.5'
        }`}
      >
        <div className="flex items-center justify-between gap-2">
          <div className="flex min-w-0 flex-wrap items-center gap-1.5">
            <span className={`text-xs font-semibold tracking-tight whitespace-nowrap ${swarmBadge.textClass}`}>
              {swarmBadge.label}
            </span>
            <span className="font-mono text-[10px] text-ink-subtle optical-tabular whitespace-nowrap">
              #{formatShortId(swarmId)}
            </span>
            {statusSummary ? (
              <span className="text-[11px] text-ink-secondary whitespace-nowrap">
                {statusSummary}
              </span>
            ) : null}
            {swarmRiskBadges.map((badge) => (
              <span
                key={badge.key}
                className={`shrink-0 rounded-opt-sm px-1.5 py-0.5 text-[10px] font-medium whitespace-nowrap ${getAcceptanceBadgeClass(badge.tone)}`}
              >
                {badge.label}
              </span>
            ))}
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
                className={actionButtonClass(action.variant, mode)}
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
          {totalAdded > 0 || totalDeleted > 0 ? (
            <span className="optical-tabular whitespace-nowrap">
              · <span className="text-status-success">+{totalAdded}</span>/
              <span className="text-status-danger">-{totalDeleted}</span>
              {swarmChangedFiles > 0 ? ` · ${swarmChangedFiles}文件` : ''}
            </span>
          ) : null}
        </div>
      </div>
      <OpticalCollapse open={open}>
        {isCompact ? (
          <div className="border-t border-divider pl-3">
            <div className="border-l border-divider divide-y divide-divider">{children}</div>
          </div>
        ) : (
          <div className="px-2.5 pb-2.5 space-y-2">{children}</div>
        )}
      </OpticalCollapse>
    </div>
  );
}

export type JobListEntry =
  | { kind: 'job'; job: JobRecord }
  | { kind: 'swarm'; swarmId: string; summary?: SwarmSummary; jobs: JobRecord[] };

export function groupJobEntries(jobs: JobRecord[], swarms?: SwarmSummary[]): JobListEntry[] {
  const swarmById = new Map<string, SwarmSummary>();
  for (const swarm of swarms ?? []) {
    if (swarm?.swarm_id) swarmById.set(swarm.swarm_id, swarm);
  }
  const swarmJobCounts = new Map<string, number>();
  for (const job of jobs) {
    const sid = typeof job.swarm_id === 'string' ? job.swarm_id.trim() : '';
    if (sid) swarmJobCounts.set(sid, (swarmJobCounts.get(sid) ?? 0) + 1);
  }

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
  return entries;
}

export function JobListPanel({
  jobs,
  totalCount,
  visibleCount,
  mode,
  selectedJobId,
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
  swarms,
  busySwarmId,
  onSwarmAction,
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
            className={actionButtonClass('tonal', mode)}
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
            className={actionButtonClass('tonal', mode)}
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
            className={actionButtonClass('primary', mode)}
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
            className={actionButtonClass('primary', mode)}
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
            className={actionButtonClass('ghost', mode)}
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

  const entries = groupJobEntries(jobs, swarms);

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
      detailedJob={expandedJobDetail}
      onToast={onToast}
    />
  );

  const renderCompactRow = (job: JobRecord) => {
    const meta = getStatusMeta(job.status);
    const isSelected = selectedJobId === job.job_id;
    const isActiveRun = job.status === 'running' || job.status === 'queued';
    const changedCount = job.changed_files?.length ?? 0;
    const diffStat = job.change_fingerprint ? formatDiffStatCompact(job.change_fingerprint) : '';
    const riskBadges = getAcceptanceBadges(job);
    const ts = jobTimestamp(job);
    const errorBadge = formatErrorBadge(job.error, job.timeout_reason ?? job.error_code);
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
                    className={actionButtonClass('tonal', 'compact')}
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
            {diffStat ? ` · ${diffStat}` : changedCount > 0 ? ` · ${changedCount} 文件` : ''}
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
              selectedJobId={selectedJobId}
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
              selectedJobId={selectedJobId}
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
