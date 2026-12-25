import { useEffect, useMemo, useRef, useState } from 'react';
import { OpticalCollapse, OpticalScrollArea } from '../optical/react/index';
import type { DiffResponse, JobActivity, JobRecord, LogEvent } from '../types';
import { parseUnifiedDiff, type FileChangeKind, type ParsedFileDiff } from '../utils/diff';
import {
  type AcceptanceBadgeTone,
  canApplyJob,
  canDiscardJob,
  canUndoJob,
  copyTextSafe,
  formatDuration,
  formatElapsed,
  formatErrorBadge,
  formatFullTimestamp,
  formatShortId,
  formatStaticIssueKind,
  formatTimestamp,
  formatTokens,
  formatTps,
  getAcceptanceBadgeClass,
  getStatusMeta,
  isPartialSalvageJob,
  isReapplyJob,
} from '../utils/format';

export type ViewerTab = 'summary' | 'logs' | 'diff';

export interface LogDiffViewerProps {
  job: JobRecord | null;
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
  embedded?: boolean;
  busy?: boolean;
  onStop?: (jobId: string) => void;
  onApply?: (jobId: string, force?: boolean) => void;
  onUndo?: (jobId: string) => void;
  onDiscard?: (jobId: string) => void;
  nowMs?: number;
  logEvents?: LogEvent[];
}

const RAW_LOG_VISIBLE_LINES = 400;
const TIMELINE_PAGE_SIZE = 200;
const PIN_TOP_THRESHOLD_PX = 24;
const TOOLBAR_BUTTON_CLASS =
  'optical-btn-ghost inline-flex items-center justify-center rounded-full px-2 py-1 text-[11px] whitespace-nowrap cursor-pointer disabled:opacity-40 disabled:cursor-not-allowed';

type HeaderButtonVariant = 'primary' | 'tonal' | 'ghost';

function headerButtonClass(variant: HeaderButtonVariant): string {
  const padding = variant === 'ghost' ? 'px-2' : 'px-2.5';
  return `optical-btn-${variant} inline-flex items-center justify-center whitespace-nowrap rounded-full ${padding} py-1 text-[11px] leading-tight font-medium cursor-pointer disabled:opacity-40 disabled:cursor-not-allowed`;
}

type AcceptanceRowStatus = 'pass' | 'fail' | 'unverified';

const ACCEPTANCE_STATUS_META: Record<AcceptanceRowStatus, { label: string; tone: AcceptanceBadgeTone }> = {
  pass: { label: '通过', tone: 'success' },
  fail: { label: '未达标', tone: 'danger' },
  unverified: { label: '待实测', tone: 'warning' },
};

const ACCEPTANCE_VERDICT_META: Record<string, { label: string; tone: AcceptanceBadgeTone }> = {
  pass: { label: '业务通过', tone: 'success' },
  fail: { label: '业务未达标', tone: 'danger' },
  needs_verify: { label: '待实测', tone: 'warning' },
  self_reported: { label: '仅自检', tone: 'neutral' },
};

const EVENT_KIND_META: Record<string, { label: string; textCls: string }> = {
  step: { label: '步骤', textCls: 'text-status-info' },
  tool: { label: '工具', textCls: 'text-accent-fg' },
  thinking: { label: '思考', textCls: 'text-ink-muted' },
  text: { label: '输出', textCls: 'text-ink-primary' },
  error: { label: '错误', textCls: 'text-status-danger' },
  status: { label: '状态', textCls: 'text-ink-muted' },
};

function summarizeEventTokens(
  tokens: { input?: number; output?: number; reasoning?: number } | null | undefined,
): string {
  if (!tokens || typeof tokens !== 'object') return '';
  const parts: string[] = [];
  if (typeof tokens.input === 'number' && Number.isFinite(tokens.input)) {
    parts.push(`↑${formatTokens(tokens.input)}`);
  }
  if (typeof tokens.output === 'number' && Number.isFinite(tokens.output)) {
    parts.push(`↓${formatTokens(tokens.output)}`);
  }
  if (typeof tokens.reasoning === 'number' && Number.isFinite(tokens.reasoning)) {
    parts.push(`思考 ${formatTokens(tokens.reasoning)}`);
  }
  return parts.join(' · ');
}

function sliceRecentLogLines(text: string, maxLines: number): { content: string; hidden: boolean } {
  if (!text || maxLines <= 0) return { content: text || '', hidden: false };
  let breaks = 0;
  let scan = text.length;
  while (scan > 0) {
    const prev = text.lastIndexOf('\n', scan - 1);
    if (prev < 0) return { content: text, hidden: false };
    breaks += 1;
    if (breaks >= maxLines) {
      return { content: text.slice(prev + 1), hidden: true };
    }
    scan = prev;
  }
  return { content: text, hidden: false };
}

function isEventObject(value: unknown): value is LogEvent {
  return Boolean(value && typeof value === 'object');
}

function activityToLogEvent(act: JobActivity, index: number): LogEvent {
  const rawTs = typeof act.ts === 'number' && Number.isFinite(act.ts) ? act.ts : null;
  return {
    index,
    kind: typeof act.kind === 'string' && act.kind ? act.kind : 'status',
    title: typeof act.title === 'string' ? act.title : '',
    detail: typeof act.detail === 'string' ? act.detail : '',
    step: typeof act.step === 'number' && Number.isFinite(act.step) ? act.step : null,
    timestamp_ms:
      rawTs === null ? null : rawTs < 1e11 ? Math.round(rawTs * 1000) : Math.round(rawTs),
    tokens: null,
  };
}

function eventDedupKey(ev: LogEvent): string {
  return `${ev.step ?? ''}|${ev.kind}|${(typeof ev.title === 'string' ? ev.title : '').trim()}|${(typeof ev.detail === 'string' ? ev.detail : '').trim()}`;
}

function mergeConvergedTimeline(
  logEvents: LogEvent[] | undefined,
  recentActivities: JobActivity[] | undefined,
  isActiveJob: boolean,
): LogEvent[] {
  const events = (logEvents ?? []).filter(isEventObject);
  const activities = (recentActivities ?? []).filter(
    (act): act is JobActivity => Boolean(act && typeof act === 'object'),
  );
  if (events.length === 0) {
    return activities.map((act, idx) => activityToLogEvent(act, idx));
  }
  if (!isActiveJob || activities.length === 0) return events;

  let maxStep: number | null = null;
  let maxTs: number | null = null;
  for (const ev of events) {
    const step = typeof ev.step === 'number' && Number.isFinite(ev.step) ? ev.step : null;
    if (step !== null) maxStep = maxStep === null ? step : Math.max(maxStep, step);
    const ts =
      typeof ev.timestamp_ms === 'number' && Number.isFinite(ev.timestamp_ms)
        ? ev.timestamp_ms
        : null;
    if (ts !== null) maxTs = maxTs === null ? ts : Math.max(maxTs, ts);
  }

  const seen = new Set<string>();
  const dedupWindow = Math.max(40, activities.length * 2);
  for (let i = Math.max(0, events.length - dedupWindow); i < events.length; i += 1) {
    const ev = events[i];
    if (ev) seen.add(eventDedupKey(ev));
  }
  const appended: LogEvent[] = [];
  activities.forEach((act, idx) => {
    const cand = activityToLogEvent(act, -(idx + 1));
    const key = eventDedupKey(cand);
    if (seen.has(key)) return;
    const candStep = cand.step ?? null;
    const candTs = cand.timestamp_ms ?? null;
    const newerStep = candStep !== null && (maxStep === null || candStep > maxStep);
    const newerTs = candTs !== null && maxTs !== null && candTs > maxTs;
    if (newerStep || newerTs) {
      seen.add(key);
      appended.push(cand);
    }
  });
  return appended.length > 0 ? [...events, ...appended] : events;
}

function orderEventsByNewestStep(events: LogEvent[]): LogEvent[] {
  if (events.length <= 1) return [...events];
  const groups: LogEvent[][] = [];
  let currentStep: number | null = null;
  for (const ev of events) {
    const step = typeof ev.step === 'number' && Number.isFinite(ev.step) ? ev.step : null;
    if (step !== null && groups.length > 0 && currentStep === step) {
      const lastGroup = groups[groups.length - 1];
      if (lastGroup) lastGroup.push(ev);
    } else {
      groups.push([ev]);
    }
    currentStep = step;
  }
  const ordered: LogEvent[] = [];
  for (let i = groups.length - 1; i >= 0; i -= 1) {
    const group = groups[i];
    if (group) ordered.push(...group);
  }
  return ordered;
}

function LiveActivityHeader({ job, nowMs }: { job: JobRecord; nowMs?: number }) {
  const meta = getStatusMeta(job.status);
  return (
    <div className="flex flex-wrap items-center justify-between gap-2">
      <div className="flex items-center gap-2 min-w-0">
        <span
          className={`h-2 w-2 shrink-0 rounded-full ${meta.dotClass} animate-pulse`}
          aria-hidden="true"
        />
        <span
          className="text-xs font-medium text-ink-primary truncate"
          title={job.current_activity || undefined}
        >
          {job.current_activity || '正在初始化外部子代理…'}
        </span>
      </div>
      <div className="flex items-center gap-2 shrink-0 text-[11px] text-ink-muted optical-tabular">
        <span className="font-mono">{formatElapsed(job.created_at, nowMs)}</span>
        {typeof job.steps_count === 'number' && job.steps_count > 0 ? (
          <span className="rounded-opt-sm bg-surface-3 px-1.5 py-0.5 text-[10px] text-ink-secondary">
            第 {job.steps_count} 步
          </span>
        ) : null}
      </div>
    </div>
  );
}

const COLLAPSE_LIMIT_BY_KIND: Record<string, number> = {
  thinking: 200,
  tool: 400,
  wait: 400,
  status: 400,
  step: 400,
  error: 800,
  text: 1500,
};
const DEFAULT_COLLAPSE_LIMIT = 600;

function ActivityEventRow({
  event,
  embedded,
  compact = false,
}: {
  event: LogEvent;
  embedded: boolean;
  compact?: boolean;
}) {
  const [expanded, setExpanded] = useState(false);
  const kind = typeof event?.kind === 'string' && event.kind ? event.kind : 'status';
  const title = typeof event?.title === 'string' ? event.title : '';
  const detail = typeof event?.detail === 'string' ? event.detail : '';
  const step = typeof event?.step === 'number' && Number.isFinite(event.step) ? event.step : null;
  const meta = EVENT_KIND_META[kind] ?? { label: kind || '状态', textCls: 'text-ink-muted' };
  const surface = embedded ? 'bg-surface-1' : 'bg-surface-2';
  const isError = kind === 'error';
  const isThinking = kind === 'thinking';
  const isTool = kind === 'tool';
  const hasStep = step !== null;
  const pillLabel = kind === 'step' && hasStep ? `第 ${step} 步` : meta.label;
  const pillCls = `shrink-0 rounded-opt-sm bg-surface-3 px-1.5 py-0.5 text-[10px] font-medium whitespace-nowrap optical-tabular ${meta.textCls}`;
  const tokensSummary = summarizeEventTokens(
    event?.tokens && typeof event.tokens === 'object' ? event.tokens : null,
  );
  const rowCls = compact
    ? `flex items-start gap-1.5 rounded-opt-sm px-2 py-1 ${isError ? 'bg-status-danger/10' : surface}`
    : `flex items-start gap-2 rounded-opt-sm px-2.5 py-1.5 ${isError ? 'bg-status-danger/10' : surface}`;
  const toggleCls =
    'optical-btn-ghost ml-1 inline-flex items-center rounded-full px-1.5 py-0.5 text-[10px] font-medium whitespace-nowrap text-status-info cursor-pointer';

  const collapseLimit = COLLAPSE_LIMIT_BY_KIND[kind] ?? DEFAULT_COLLAPSE_LIMIT;
  const thinkingContent = detail || title;
  const thinkingLong = isThinking && thinkingContent.length > collapseLimit;
  const thinkingShown =
    thinkingLong && !expanded ? `${thinkingContent.slice(0, collapseLimit)}…` : thinkingContent;

  const detailLong = !isThinking && detail.length > collapseLimit;
  const shownDetail =
    !isThinking && detailLong && !expanded ? `${detail.slice(0, collapseLimit)}…` : detail;

  return (
    <div className={rowCls}>
      <span className={pillCls}>{pillLabel}</span>
      <div className="min-w-0 flex-1">
        {isThinking ? (
          <div className="text-[11px] text-ink-secondary leading-relaxed whitespace-pre-wrap [overflow-wrap:anywhere]">
            {thinkingShown}
            {thinkingLong ? (
              <button
                type="button"
                onClick={() => setExpanded((prev) => !prev)}
                className={toggleCls}
              >
                {expanded ? '收起' : '展开全部'}
              </button>
            ) : null}
          </div>
        ) : (
          <>
            {title ? (
              <div
                className={`text-[11px] font-medium leading-snug whitespace-pre-wrap [overflow-wrap:anywhere] ${
                  isError ? 'text-status-danger' : 'text-ink-primary'
                }`}
              >
                {title}
              </div>
            ) : null}
            {shownDetail ? (
              <div
                className={`pt-0.5 text-[11px] leading-relaxed whitespace-pre-wrap [overflow-wrap:anywhere] ${
                  isTool
                    ? 'font-mono text-ink-secondary'
                    : isError
                      ? 'text-status-danger'
                      : 'text-ink-secondary'
                }`}
              >
                {shownDetail}
                {detailLong ? (
                  <button
                    type="button"
                    onClick={() => setExpanded((prev) => !prev)}
                    className={toggleCls}
                  >
                    {expanded ? '收起' : '展开全部'}
                  </button>
                ) : null}
              </div>
            ) : null}
          </>
        )}
        {tokensSummary && !compact ? (
          <div className="pt-0.5 font-mono text-[10px] text-ink-muted optical-tabular">
            {tokensSummary}
          </div>
        ) : null}
      </div>
    </div>
  );
}

function renderDiffLine(line: string, idx: number) {
  let cls = 'text-ink-secondary';
  if (line.startsWith('diff --git ') || line.startsWith('index ')) {
    cls = 'text-ink-subtle';
  } else if (line.startsWith('+++') || line.startsWith('---')) {
    cls = 'text-ink-muted font-medium';
  } else if (line.startsWith('@@')) {
    cls = 'text-status-info';
  } else if (line.startsWith('+')) {
    cls = 'text-status-success';
  } else if (line.startsWith('-')) {
    cls = 'text-status-danger';
  }
  return (
    <div key={idx} className={`whitespace-pre-wrap break-all leading-relaxed ${cls}`}>
      {line || ' '}
    </div>
  );
}

function kindLabel(kind: FileChangeKind): { tag: string; cls: string } {
  if (kind === 'added') return { tag: '新增', cls: 'text-status-success' };
  if (kind === 'deleted') return { tag: '删除', cls: 'text-status-danger' };
  return { tag: '修改', cls: 'text-status-info' };
}

function normalizeReviewPath(path: string): string {
  return path.replace(/\\/g, '/').replace(/^\.\//, '');
}

function sortOutOfScopeFirst<T extends { path: string }>(
  files: T[],
  outOfScope: Set<string>,
): T[] {
  return [...files].sort((a, b) => {
    const aOut = outOfScope.has(normalizeReviewPath(a.path)) ? 1 : 0;
    const bOut = outOfScope.has(normalizeReviewPath(b.path)) ? 1 : 0;
    return bOut - aOut;
  });
}

function ChangeMagnitudeBar({ added, deleted }: { added: number; deleted: number }) {
  const total = added + deleted;
  if (total <= 0) return null;
  const blocks = 5;
  const activeCount = Math.min(blocks, Math.max(1, Math.ceil(Math.log2(total + 1))));
  const addBlocks =
    added === 0 ? 0 : deleted === 0 ? activeCount : Math.max(1, Math.round((added / total) * activeCount));
  const delBlocks = Math.max(0, activeCount - addBlocks);

  return (
    <span className="inline-flex items-center gap-0.5 shrink-0" aria-hidden="true">
      {Array.from({ length: blocks }).map((_, idx) => {
        const cls =
          idx < addBlocks
            ? 'bg-status-success'
            : idx < addBlocks + delBlocks
              ? 'bg-status-danger'
              : 'bg-surface-3';
        return <span key={idx} className={`h-1.5 w-1.5 rounded-[1px] ${cls}`} />;
      })}
    </span>
  );
}

export function LogDiffViewer({
  job,
  activeTab,
  onTabChange,
  logText,
  logLoading,
  diffData,
  diffLoading,
  onRefreshLogs,
  onRefreshDiff,
  onRefreshSummary,
  summaryLoading = false,
  onToast,
  embedded = false,
  busy = false,
  onStop,
  onApply,
  onUndo,
  onDiscard,
  nowMs,
  logEvents,
}: LogDiffViewerProps) {
  const [copied, setCopied] = useState(false);
  const [expandedCode, setExpandedCode] = useState(false);
  const [selectedFile, setSelectedFile] = useState<string>('__all__');
  const [showAllRawLogs, setShowAllRawLogs] = useState(false);
  const [timelineLimit, setTimelineLimit] = useState(TIMELINE_PAGE_SIZE);
  const [promptExpanded, setPromptExpanded] = useState(false);
  const [promptMode, setPromptMode] = useState<'business' | 'assembled'>('business');
  const fileRailRef = useRef<HTMLDivElement | null>(null);
  const logsScrollRef = useRef<HTMLDivElement | null>(null);
  const pinnedTopRef = useRef(true);
  const copyResetTimerRef = useRef<number | null>(null);

  const clearCopyResetTimer = () => {
    if (copyResetTimerRef.current !== null) {
      window.clearTimeout(copyResetTimerRef.current);
      copyResetTimerRef.current = null;
    }
  };

  useEffect(() => {
    clearCopyResetTimer();
    setCopied(false);
    setSelectedFile('__all__');
    setShowAllRawLogs(false);
    setTimelineLimit(TIMELINE_PAGE_SIZE);
    setPromptExpanded(false);
    setPromptMode('business');
    pinnedTopRef.current = true;
  }, [job?.job_id]);

  useEffect(() => {
    pinnedTopRef.current = true;
    if (activeTab !== 'logs') return;
    const viewport = logsScrollRef.current?.querySelector<HTMLElement>('.optical-scroll-viewport');
    if (viewport) viewport.scrollTop = 0;
  }, [job?.job_id, activeTab]);

  useEffect(() => {
    if (activeTab !== 'logs') return;
    const viewport = logsScrollRef.current?.querySelector<HTMLElement>('.optical-scroll-viewport');
    if (!viewport) return;
    const handleScroll = () => {
      pinnedTopRef.current = viewport.scrollTop <= PIN_TOP_THRESHOLD_PX;
    };
    viewport.addEventListener('scroll', handleScroll, { passive: true });
    return () => viewport.removeEventListener('scroll', handleScroll);
  }, [activeTab, job?.job_id, logText, logEvents]);

  useEffect(() => {
    if (activeTab !== 'logs') return;
    if (!job || (job.status !== 'running' && job.status !== 'queued')) return;
    const viewport = logsScrollRef.current?.querySelector<HTMLElement>('.optical-scroll-viewport');
    if (!viewport) return;
    if (pinnedTopRef.current) {
      viewport.scrollTop = 0;
    }
  }, [
    activeTab,
    job,
    job?.job_id,
    job?.status,
    job?.recent_activities,
    logText,
    logEvents,
  ]);

  useEffect(
    () => () => {
      if (copyResetTimerRef.current !== null) {
        window.clearTimeout(copyResetTimerRef.current);
        copyResetTimerRef.current = null;
      }
    },
    [],
  );

  const parsedDiff = useMemo(
    () => parseUnifiedDiff(diffData?.diff ?? '', diffData?.changed_files ?? job?.changed_files),
    [diffData?.diff, diffData?.changed_files, job?.changed_files],
  );

  const outOfScopeSet = useMemo(
    () =>
      new Set(
        (Array.isArray(job?.out_of_scope_files) ? job.out_of_scope_files : [])
          .filter((filePath): filePath is string => typeof filePath === 'string')
          .map(normalizeReviewPath)
          .filter(Boolean),
      ),
    [job?.out_of_scope_files],
  );

  const orderedParsedFiles = useMemo(
    () => sortOutOfScopeFirst(parsedDiff.files, outOfScopeSet),
    [parsedDiff.files, outOfScopeSet],
  );

  const rawLogTail = useMemo(
    () => sliceRecentLogLines(logText || '', RAW_LOG_VISIBLE_LINES),
    [logText],
  );

  const visibleDiffFiles = useMemo<ParsedFileDiff[]>(() => {
    if (selectedFile === '__all__') return orderedParsedFiles;
    const hit = orderedParsedFiles.find((f) => f.path === selectedFile);
    return hit ? [hit] : orderedParsedFiles;
  }, [orderedParsedFiles, selectedFile]);

  const hasFileRail = activeTab === 'diff' && parsedDiff.files.length > 0;

  useEffect(() => {
    if (!hasFileRail) return;
    const el = fileRailRef.current;
    if (!el) return;
    const handleWheel = (event: WheelEvent) => {
      if (el.scrollWidth <= el.clientWidth) return;
      if (Math.abs(event.deltaY) > Math.abs(event.deltaX)) {
        event.preventDefault();
        el.scrollLeft += event.deltaY;
      }
    };
    el.addEventListener('wheel', handleWheel, { passive: false });
    return () => el.removeEventListener('wheel', handleWheel);
  }, [hasFileRail, job?.job_id]);

  const getCopyPayload = (): string =>
    activeTab === 'logs'
      ? logText
      : activeTab === 'diff'
        ? selectedFile === '__all__'
          ? (diffData?.diff ?? '')
          : (visibleDiffFiles.map((f) => f.lines.join('\n')).join('\n') || diffData?.diff || '')
        : job?.summary ?? '';

  const handleCopy = async () => {
    const payload = getCopyPayload();
    if (!payload || !payload.trim()) return;
    const ok = await copyTextSafe(payload);
    if (ok) {
      clearCopyResetTimer();
      setCopied(true);
      onToast('success', '已复制到剪贴板');
      copyResetTimerRef.current = window.setTimeout(() => {
        copyResetTimerRef.current = null;
        setCopied(false);
      }, 1600);
    } else {
      onToast('warning', '当前沙盒限制剪贴板写入', '请手动选中文本复制');
    }
  };

  const handleJumpToFile = (filePath: string) => {
    setSelectedFile(filePath);
    onTabChange('diff');
  };

  if (!job) {
    return (
      <div className="rounded-opt-lg bg-surface-1 p-5 text-center space-y-1.5">
        <p className="text-xs font-medium text-ink-secondary">尚未选中任务</p>
        <p className="text-[11px] text-ink-muted">在下方任务队列中选择任意任务查看详情</p>
      </div>
    );
  }

  const fileList = diffData?.changed_files?.length ? diffData.changed_files : (job.changed_files ?? []);
  const changedCount = Math.max(fileList.length, parsedDiff.files.length);
  const outOfScopeFiles = (Array.isArray(job.out_of_scope_files) ? job.out_of_scope_files : []).filter(
    (filePath): filePath is string => typeof filePath === 'string',
  );
  const staticCheck = job.static_check ?? null;
  const staticCheckIssues = Array.isArray(staticCheck?.issues) ? staticCheck.issues : [];
  const staticCheckFailed = Boolean(staticCheck && staticCheck.passed === false);
  const fingerprintByPath = new Map<
    string,
    { path: string; op: string; added: number; deleted: number; binary?: boolean }
  >();
  const fingerprintFiles = Array.isArray(job.change_fingerprint?.files)
    ? job.change_fingerprint.files
    : [];
  for (const file of fingerprintFiles) {
    if (!file || typeof file !== 'object' || typeof file.path !== 'string') continue;
    fingerprintByPath.set(file.path, file);
    fingerprintByPath.set(normalizeReviewPath(file.path), file);
  }
  const sortedFileList = [...fileList].sort((a, b) => {
    const aOut = outOfScopeSet.has(normalizeReviewPath(a)) ? 1 : 0;
    const bOut = outOfScopeSet.has(normalizeReviewPath(b)) ? 1 : 0;
    return bOut - aOut;
  });
  const summaryAdded =
    parsedDiff.totalAdded > 0 ? parsedDiff.totalAdded : (job.change_fingerprint?.total_added ?? 0);
  const summaryDeleted =
    parsedDiff.totalDeleted > 0
      ? parsedDiff.totalDeleted
      : (job.change_fingerprint?.total_deleted ?? 0);
  const usage = job.usage;
  const meta = getStatusMeta(job.status);
  const showStop = (job.status === 'running' || job.status === 'queued') && Boolean(onStop);
  const showApply = canApplyJob(job) && Boolean(onApply);
  const showForceRecover = !showApply && Boolean(job.has_recoverable_changes) && Boolean(onApply);
  const applyLabel = isReapplyJob(job) ? '重新应用' : isPartialSalvageJob(job) ? '审阅应用' : '应用';
  const showUndo = canUndoJob(job) && Boolean(onUndo);
  const showDiscard = canDiscardJob(job) && Boolean(onDiscard);
  const hasFooterActions = showStop || showApply || showForceRecover || showUndo || showDiscard;
  const isActiveJob = job.status === 'running' || job.status === 'queued';
  const hasPromptBlock = Boolean(job.prompt || job.assembled_prompt || job.prompt_preview);
  const hasAssembledPrompt = Boolean(job.prompt && job.assembled_prompt);
  const activePromptText =
    promptMode === 'assembled' && job.assembled_prompt
      ? job.assembled_prompt
      : job.prompt || job.assembled_prompt || job.prompt_preview || '';
  const previewPrompt = activePromptText;
  const errorBadge = formatErrorBadge(job.error, job.timeout_reason ?? job.error_code);
  const errorCode = job.error?.code ?? job.error_code ?? null;
  const errorCodeIsWarning =
    errorCode === 'OUT_OF_SCOPE_EDIT' ||
    errorCode === 'ACCEPTANCE_REVIEW_REQUIRED' ||
    job.static_check_override === true;
  const acceptanceRisk = job.acceptance_risk ?? null;
  const showAcceptanceRiskBanner = Boolean(
    acceptanceRisk &&
      (job.error_code === 'ACCEPTANCE_REVIEW_REQUIRED' || acceptanceRisk.risk_level === 'high'),
  );
  const acceptanceRiskReasons =
    showAcceptanceRiskBanner && Array.isArray(acceptanceRisk?.reasons)
      ? acceptanceRisk.reasons.filter(
          (reason): reason is string => typeof reason === 'string' && reason.trim().length > 0,
        )
      : [];
  const acceptanceRiskCoreCount =
    typeof acceptanceRisk?.core_files_count === 'number' &&
    Number.isFinite(acceptanceRisk.core_files_count) &&
    acceptanceRisk.core_files_count > 0
      ? acceptanceRisk.core_files_count
      : 0;
  const acceptanceRiskImpactCount =
    typeof acceptanceRisk?.impact_files_count === 'number' &&
    Number.isFinite(acceptanceRisk.impact_files_count) &&
    acceptanceRisk.impact_files_count > 0
      ? acceptanceRisk.impact_files_count
      : 0;
  const acceptanceRiskLevelLabel =
    acceptanceRisk?.risk_level === 'high'
      ? '高风险'
      : acceptanceRisk?.risk_level === 'medium'
        ? '中风险'
        : acceptanceRisk?.risk_level === 'low'
          ? '低风险'
          : String(acceptanceRisk?.risk_level ?? '风险');
  const showReviewCallout = Boolean(
    errorBadge || job.error || job.warning || errorCode || outOfScopeFiles.length > 0 || staticCheckFailed,
  );
  const acceptanceReport = job.acceptance_report ?? null;
  const reportItems = Array.isArray(acceptanceReport?.items) ? acceptanceReport.items : [];
  const reportBlockers = Array.isArray(acceptanceReport?.blockers)
    ? acceptanceReport.blockers.filter((b): b is string => typeof b === 'string' && b.trim().length > 0)
    : [];
  const promptCriteria = Array.isArray(job.prompt_criteria)
    ? job.prompt_criteria.filter((c): c is string => typeof c === 'string' && c.trim().length > 0)
    : [];
  const acceptanceRows: Array<{
    key: string;
    index: number;
    criterion: string;
    status: AcceptanceRowStatus;
    evidence: string;
  }> =
    reportItems.length > 0
      ? reportItems
          .filter((item) => Boolean(item && typeof item === 'object'))
          .map((item, idx) => ({
            key: `report-${idx}-${item.index ?? idx}`,
            index: typeof item.index === 'number' && Number.isFinite(item.index) ? item.index : idx + 1,
            criterion: typeof item.criterion === 'string' ? item.criterion : '',
            status: item.status === 'pass' || item.status === 'fail' ? item.status : 'unverified',
            evidence: typeof item.evidence === 'string' ? item.evidence : '',
          }))
      : promptCriteria.map((criterion, idx) => ({
          key: `prompt-${idx}`,
          index: idx + 1,
          criterion,
          status: 'unverified' as const,
          evidence: '',
        }));
  const hasAcceptanceChecklist = Boolean(acceptanceReport) || promptCriteria.length > 0;
  const acceptanceSourceLabel = acceptanceReport
    ? acceptanceReport.source === 'independent_review'
      ? '独立审查核验'
      : '子代理自检 · 未独立复核'
    : '待核验';
  const acceptanceVerdict =
    acceptanceReport && typeof acceptanceReport.verdict === 'string'
      ? (ACCEPTANCE_VERDICT_META[acceptanceReport.verdict] ?? null)
      : null;
  const reviewJobId =
    (acceptanceReport &&
    typeof acceptanceReport.review_job_id === 'string' &&
    acceptanceReport.review_job_id
      ? acceptanceReport.review_job_id
      : null) ||
    (typeof job.review_job_id === 'string' && job.review_job_id ? job.review_job_id : null);
  const impactMap = job.impact_map ?? null;
  const impactedFiles = Array.isArray(impactMap?.impacted_files)
    ? impactMap.impacted_files.filter((file) => Boolean(file && typeof file === 'object'))
    : [];
  const hasImpactMap = impactedFiles.length > 0;
  const totalImpactedFiles =
    typeof impactMap?.total_impacted_files === 'number' && Number.isFinite(impactMap.total_impacted_files)
      ? impactMap.total_impacted_files
      : impactedFiles.length;
  const truncatedImpacted =
    typeof impactMap?.truncated === 'number' && Number.isFinite(impactMap.truncated)
      ? impactMap.truncated
      : 0;
  const showUsageGrid = Boolean(usage) || (job.duration_ms !== null && job.duration_ms !== undefined);
  const rawRecentActivities = (job.recent_activities ?? []).filter(
    (act): act is JobActivity => Boolean(act && typeof act === 'object'),
  );
  const summaryActivityEvents = orderEventsByNewestStep(
    rawRecentActivities.slice(-8).map((act, idx) => activityToLogEvent(act, idx)),
  );
  const timelineEvents = mergeConvergedTimeline(logEvents, rawRecentActivities, isActiveJob);
  const visibleTimelineEvents =
    timelineEvents.length > timelineLimit ? timelineEvents.slice(-timelineLimit) : timelineEvents;
  const hiddenTimelineCount = timelineEvents.length - visibleTimelineEvents.length;
  const orderedTimelineEvents = orderEventsByNewestStep(visibleTimelineEvents);
  const showRawFallback =
    !logLoading && orderedTimelineEvents.length === 0 && logText.trim().length > 0;
  const copyPayload = getCopyPayload();
  const canCopy = copyPayload.trim().length > 0;
  const isRefreshing =
    activeTab === 'summary' ? summaryLoading : activeTab === 'diff' ? diffLoading : logLoading;
  const refreshDisabled = activeTab === 'summary' && !onRefreshSummary;
  const handleRefreshActive = () => {
    if (isRefreshing) return;
    if (activeTab === 'summary') onRefreshSummary?.();
    else if (activeTab === 'diff') onRefreshDiff();
    else onRefreshLogs();
  };

  const handleCopyPrompt = async () => {
    if (!activePromptText) return;
    const ok = await copyTextSafe(activePromptText);
    if (ok) {
      onToast('success', '已复制任务指令');
    } else {
      onToast('warning', '当前沙盒限制剪贴板写入', '请手动选中文本复制');
    }
  };

  const ts = job.finished_at ?? job.created_at;
  const tsShort = formatTimestamp(ts);
  const tsFull = ts ? `${job.finished_at ? '完成于' : '开始于'} ${formatFullTimestamp(ts)}` : '';

  const chipSurface = embedded ? 'bg-surface-1' : 'bg-surface-2';
  const fileHeaderSurface = embedded ? 'bg-surface-1' : 'bg-surface-2';
  const meltSurface = embedded ? 'surface-2' : 'surface-1';
  const summaryMeltSurface = embedded ? 'surface-2' : 'surface-1';
  const codeHeight = embedded
    ? expandedCode
      ? 'h-[540px]'
      : 'h-[320px]'
    : expandedCode
      ? 'h-[600px]'
      : 'h-[360px] sm:h-[400px]';

  return (
    <section
      className={
        embedded
          ? 'rounded-opt-md bg-surface-2 overflow-hidden'
          : 'rounded-opt-lg bg-surface-1 overflow-hidden'
      }
      onClick={(e) => {
        if (embedded) e.stopPropagation();
      }}
    >
      {/* Standalone monitor header showing which job is being inspected */}
      {!embedded ? (
        <div className="flex flex-wrap items-center justify-between gap-2 px-3.5 pt-3 pb-1">
          <div className="flex items-center gap-2 min-w-0">
            <span
              className={`h-2 w-2 shrink-0 rounded-full ${meta.dotClass} ${
                job.status === 'running' || job.status === 'queued' ? 'animate-pulse' : ''
              }`}
              aria-hidden="true"
            />
            <span className={`text-xs font-medium whitespace-nowrap ${meta.textClass}`}>{meta.label}</span>
            <span className="rounded-opt-sm bg-surface-2 px-1.5 py-0.5 text-[10px] text-ink-secondary whitespace-nowrap">
              {job.backend}
            </span>
            {tsShort ? (
              <span className="optical-tabular text-[11px] text-ink-subtle whitespace-nowrap" title={tsFull}>
                {tsShort}
              </span>
            ) : null}
            <span className="font-mono text-[11px] text-ink-muted optical-tabular truncate">
              #{formatShortId(job.job_id)}
            </span>
          </div>

          {hasFooterActions ? (
            <div className="flex flex-wrap items-center gap-1.5 shrink-0">
              {showDiscard ? (
                <button
                  type="button"
                  disabled={busy}
                  onClick={() => onDiscard?.(job.job_id)}
                  className={headerButtonClass('ghost')}
                >
                  丢弃
                </button>
              ) : null}
              {showStop ? (
                <button
                  type="button"
                  disabled={busy}
                  onClick={() => onStop?.(job.job_id)}
                  className={headerButtonClass('tonal')}
                >
                  {job.status === 'queued' ? '取消排队' : '停止'}
                </button>
              ) : null}
              {showApply ? (
                <button
                  type="button"
                  disabled={busy}
                  onClick={() => onApply?.(job.job_id)}
                  className={headerButtonClass('primary')}
                >
                  {applyLabel}
                </button>
              ) : null}
              {showForceRecover ? (
                <button
                  type="button"
                  disabled={busy}
                  onClick={() => onApply?.(job.job_id, true)}
                  className={headerButtonClass('tonal')}
                >
                  强制恢复
                </button>
              ) : null}
              {showUndo ? (
                <button
                  type="button"
                  disabled={busy}
                  onClick={() => onUndo?.(job.job_id)}
                  className={headerButtonClass('primary')}
                >
                  撤回
                </button>
              ) : null}
            </div>
          ) : null}
        </div>
      ) : null}

      {/* Borderless flat file-tab bar */}
      <div className="flex items-center justify-between gap-2 px-3 pt-2 pb-1.5">
        <div
          className="optical-scroll-viewport flex items-center gap-1 min-w-0 overflow-x-auto"
          role="tablist"
          aria-label="任务详情视图"
        >
          <button
            type="button"
            role="tab"
            aria-selected={activeTab === 'summary'}
            data-active={activeTab === 'summary' ? 'true' : 'false'}
            onClick={() => onTabChange('summary')}
            className="optical-file-tab px-2.5 py-1 text-xs font-medium whitespace-nowrap cursor-pointer"
          >
            摘要
          </button>
          <button
            type="button"
            role="tab"
            aria-selected={activeTab === 'diff'}
            data-active={activeTab === 'diff' ? 'true' : 'false'}
            onClick={() => onTabChange('diff')}
            className="optical-file-tab px-2.5 py-1 text-xs font-medium whitespace-nowrap cursor-pointer inline-flex items-center gap-1.5"
          >
            <span className="tracking-wide">DIFF</span>
            {changedCount > 0 ? (
              <span
                className={`rounded-full ${chipSurface} px-1.5 py-0.5 text-[10px] text-ink-secondary optical-tabular`}
              >
                {changedCount}
              </span>
            ) : null}
          </button>
          <button
            type="button"
            role="tab"
            aria-selected={activeTab === 'logs'}
            data-active={activeTab === 'logs' ? 'true' : 'false'}
            onClick={() => onTabChange('logs')}
            className="optical-file-tab px-2.5 py-1 text-xs font-medium whitespace-nowrap cursor-pointer"
          >
            执行过程
          </button>
        </div>

        <div className="flex items-center gap-1 shrink-0">
          <button
            type="button"
            onClick={() => setExpandedCode((prev) => !prev)}
            className={TOOLBAR_BUTTON_CLASS}
          >
            {expandedCode ? '收起高度' : '展开高度'}
          </button>
          <button
            type="button"
            onClick={handleRefreshActive}
            disabled={refreshDisabled}
            className={TOOLBAR_BUTTON_CLASS}
          >
            刷新
          </button>
          <button
            type="button"
            onClick={handleCopy}
            disabled={!canCopy}
            className={TOOLBAR_BUTTON_CLASS}
          >
            {copied ? '已复制' : '复制'}
          </button>
        </div>
      </div>

      {/* Smooth Measured-Height Morph across Summary / Diff / Logs tabs (Zero-CLS) */}
      <OpticalCollapse open contentKey={`${job.job_id}:${activeTab}`}>
        {activeTab === 'summary' ? (
          <div className={`flex flex-col ${codeHeight} px-3.5 pt-1.5 pb-3 transition-[height] duration-300 overflow-hidden`}>
            {/* Collapsible task prompt block (Monitor mode only; embedded accordion renders it in-place in header) */}
            {!embedded && hasPromptBlock ? (
              <div className={`shrink-0 rounded-opt-md ${chipSurface} px-3 py-2`}>
                <div className="flex flex-wrap items-center justify-between gap-1.5">
                  <div className="flex items-center gap-1.5 min-w-0">
                    <span className="text-[11px] font-medium text-ink-muted">任务指令</span>
                    {job.task_type ? (
                      <span className="rounded-opt-sm bg-surface-3 px-1.5 py-0.5 text-[10px] text-ink-secondary whitespace-nowrap">
                        {job.task_type}
                      </span>
                    ) : null}
                  </div>
                  <div className="flex items-center gap-1 shrink-0">
                    {promptExpanded && hasAssembledPrompt ? (
                      <div className="inline-flex items-center rounded-full bg-surface-3 p-0.5">
                        <button
                          type="button"
                          aria-pressed={promptMode === 'business'}
                          onClick={() => setPromptMode('business')}
                          className={`rounded-full px-1.5 py-0.5 text-[10px] whitespace-nowrap cursor-pointer transition-colors ${
                            promptMode === 'business'
                              ? 'bg-surface-1 text-ink-primary font-medium'
                              : 'text-ink-muted hover:text-ink-primary'
                          }`}
                        >
                          业务目标
                        </button>
                        <button
                          type="button"
                          aria-pressed={promptMode === 'assembled'}
                          onClick={() => setPromptMode('assembled')}
                          className={`rounded-full px-1.5 py-0.5 text-[10px] whitespace-nowrap cursor-pointer transition-colors ${
                            promptMode === 'assembled'
                              ? 'bg-surface-1 text-ink-primary font-medium'
                              : 'text-ink-muted hover:text-ink-primary'
                          }`}
                        >
                          完整注入
                        </button>
                      </div>
                    ) : null}
                    <button
                      type="button"
                      onClick={() => void handleCopyPrompt()}
                      className="optical-btn-ghost rounded-full px-2 py-0.5 text-[10px] whitespace-nowrap cursor-pointer"
                    >
                      复制
                    </button>
                    <button
                      type="button"
                      aria-expanded={promptExpanded}
                      onClick={() => setPromptExpanded((prev) => !prev)}
                      className="optical-btn-ghost rounded-full px-2 py-0.5 text-[10px] whitespace-nowrap cursor-pointer"
                    >
                      {promptExpanded ? '收起' : '展开全文'}
                    </button>
                  </div>
                </div>

                {!promptExpanded ? (
                  <div className="pt-1 text-xs text-ink-primary leading-snug line-clamp-2 break-words">
                    {previewPrompt}
                  </div>
                ) : null}

                <OpticalCollapse open={promptExpanded}>
                  <div className="pt-2">
                    {job.prompt_files && job.prompt_files.length > 0 ? (
                      <div className="flex flex-wrap items-center gap-1">
                        <span className="text-[10px] text-ink-muted">关联文件</span>
                        {job.prompt_files.map((filePath) => (
                          <span
                            key={filePath}
                            className="max-w-full truncate rounded-opt-sm bg-surface-3 px-1.5 py-0.5 text-[10px] font-mono text-ink-secondary"
                            title={filePath}
                          >
                            {filePath}
                          </span>
                        ))}
                      </div>
                    ) : null}
                    {promptMode === 'business' && (job.prompt_context || job.prompt_verify) ? (
                      <div className="flex flex-wrap items-center gap-1 pt-1">
                        {job.prompt_context ? (
                          <span className="rounded-opt-sm bg-surface-3 px-1.5 py-0.5 text-[10px] text-ink-secondary">
                            上下文注入
                          </span>
                        ) : null}
                        {job.prompt_verify ? (
                          <span className="rounded-opt-sm bg-surface-3 px-1.5 py-0.5 text-[10px] text-ink-secondary">
                            验证指令
                          </span>
                        ) : null}
                      </div>
                    ) : null}
                    <div
                      className={
                        (job.prompt_files && job.prompt_files.length > 0) ||
                        (promptMode === 'business' && (job.prompt_context || job.prompt_verify))
                          ? 'pt-1.5'
                          : ''
                      }
                    >
                      <OpticalScrollArea
                        meltSurface={embedded ? 'surface-1' : 'surface-2'}
                        className="max-h-56 rounded-opt-sm bg-surface-3/40"
                        viewportClassName="max-h-56 px-2.5 py-2 text-[11px] text-ink-primary leading-relaxed"
                      >
                        <div className="whitespace-pre-wrap break-words">{activePromptText}</div>
                      </OpticalScrollArea>
                    </div>
                  </div>
                </OpticalCollapse>
              </div>
            ) : null}

            {job.model ? (
              <div
                className={`shrink-0 ${!embedded && hasPromptBlock ? 'pt-2' : ''} text-[10px] font-mono text-ink-subtle truncate`}
              >
                {job.model}
              </div>
            ) : null}

            {showAcceptanceRiskBanner ? (
              <div
                className={`shrink-0 mt-2.5 rounded-opt-md border border-status-warning/30 bg-status-warning/10 px-3 py-2 space-y-1 min-w-0`}
              >
                <div className="flex flex-wrap items-center gap-1.5 min-w-0">
                  <span className="text-[11px] font-medium text-status-warning whitespace-nowrap">
                    先审后合 · {acceptanceRiskLevelLabel}待审阅
                  </span>
                  {acceptanceRiskCoreCount > 0 ? (
                    <span className="rounded-opt-sm bg-surface-2 px-1.5 py-0.5 text-[10px] text-ink-secondary whitespace-nowrap optical-tabular">
                      核心文件 {acceptanceRiskCoreCount}
                    </span>
                  ) : null}
                  {acceptanceRiskImpactCount > 0 ? (
                    <span className="rounded-opt-sm bg-surface-2 px-1.5 py-0.5 text-[10px] text-ink-secondary whitespace-nowrap optical-tabular">
                      影响文件 {acceptanceRiskImpactCount}
                    </span>
                  ) : null}
                </div>
                {acceptanceRiskReasons.length > 0 ? (
                  <ul className="space-y-0.5 min-w-0">
                    {acceptanceRiskReasons.map((reason, idx) => (
                      <li
                        key={`${idx}-${reason}`}
                        className="min-w-0 text-[10px] text-ink-secondary leading-relaxed break-words"
                      >
                        · {reason}
                      </li>
                    ))}
                  </ul>
                ) : null}
                <p className="text-[10px] text-ink-muted leading-relaxed">
                  请先切至「DIFF」审阅改动与影响面，确认无误后点击「应用」合入。
                </p>
              </div>
            ) : null}

            {showReviewCallout ? (
              <div
                className={`shrink-0 mt-2.5 rounded-opt-md ${chipSurface} p-3 space-y-1.5 max-h-24 overflow-y-auto`}
              >
                {errorBadge || job.error || errorCode ? (
                  <div className="flex flex-wrap items-center gap-1.5">
                    {errorBadge ? (
                      <span
                        className={`rounded-opt-sm px-1.5 py-0.5 text-[10px] font-medium ${
                          errorCodeIsWarning
                            ? 'bg-status-warning/10 text-status-warning'
                            : 'bg-status-danger/10 text-status-danger'
                        }`}
                      >
                        {errorBadge}
                      </span>
                    ) : null}
                    {errorCode ? (
                      <span
                        className={`text-[11px] font-mono ${
                          errorCodeIsWarning ? 'text-status-warning' : 'text-status-danger'
                        }`}
                      >
                        {errorCode}
                      </span>
                    ) : null}
                  </div>
                ) : null}
                {job.error?.message ? (
                  <p className="text-xs text-ink-primary leading-relaxed whitespace-pre-wrap break-words">
                    {job.error.message}
                  </p>
                ) : null}
                {job.warning ? (
                  <p className="text-xs text-status-warning leading-relaxed whitespace-pre-wrap break-words">
                    {job.warning}
                  </p>
                ) : null}
                {outOfScopeFiles.length > 0 ? (
                  <div className="rounded-opt-sm border border-status-warning/30 bg-status-warning/10 px-2 py-1.5 space-y-1">
                    <div className="flex flex-wrap items-center gap-1.5">
                      <span className="text-[11px] font-medium text-status-warning">
                        越界文件（{outOfScopeFiles.length}）
                      </span>
                      {job.out_of_scope_override ? (
                        <span
                          className="rounded-opt-sm bg-surface-2 px-1.5 py-0.5 text-[10px] font-medium text-ink-secondary whitespace-nowrap"
                          title="越界改动已强制放行"
                        >
                          已放行
                        </span>
                      ) : null}
                    </div>
                    <div className="flex flex-wrap gap-1">
                      {outOfScopeFiles.map((filePath) => (
                        <span
                          key={filePath}
                          className="max-w-full truncate rounded-opt-sm bg-surface-2 px-1.5 py-0.5 font-mono text-[10px] text-status-warning"
                          title={filePath}
                        >
                          {filePath}
                        </span>
                      ))}
                    </div>
                  </div>
                ) : null}
                {staticCheck && staticCheckFailed ? (
                  <div className="rounded-opt-sm border border-status-danger/30 bg-status-danger/10 px-2 py-1.5 space-y-1">
                    <div className="flex flex-wrap items-center gap-1.5">
                      <span className="text-[11px] font-medium text-status-danger">
                        静态体检未通过
                      </span>
                      {job.static_check_override ? (
                        <span
                          className="rounded-opt-sm bg-surface-2 px-1.5 py-0.5 text-[10px] font-medium text-ink-secondary whitespace-nowrap"
                          title="静态体检问题已强制放行"
                        >
                          已放行
                        </span>
                      ) : null}
                      <span className="text-[10px] text-ink-subtle optical-tabular whitespace-nowrap">
                        已检 {staticCheck.checked_files ?? 0} 文件
                      </span>
                    </div>
                    {staticCheckIssues.length > 0 ? (
                      <ul className="space-y-0.5">
                        {staticCheckIssues.map((issue, idx) => (
                          <li
                            key={`${issue.path}:${issue.line}:${issue.kind}:${idx}`}
                            className="font-mono text-[10px] leading-relaxed text-ink-primary break-all"
                          >
                            <span className="text-ink-secondary">
                              {issue.path}:{issue.line}
                            </span>
                            {' · '}[{formatStaticIssueKind(issue.kind)}] {issue.message}
                          </li>
                        ))}
                        {(staticCheck.truncated_issues ?? 0) > 0 ? (
                          <li className="text-[10px] text-ink-muted">
                            …另有 {staticCheck.truncated_issues} 条未展示
                          </li>
                        ) : null}
                      </ul>
                    ) : (
                      <p className="text-[11px] text-ink-secondary leading-relaxed">
                        静态体检未通过，请查看详情或修复后重试
                      </p>
                    )}
                  </div>
                ) : null}
              </div>
            ) : null}

            {hasAcceptanceChecklist || hasImpactMap ? (
              <div className="shrink-0 mt-2.5 max-h-56 overflow-y-auto space-y-2 pr-0.5 min-w-0">
                {hasAcceptanceChecklist ? (
                  <div className={`rounded-opt-md ${chipSurface} p-3 space-y-2 min-w-0`}>
                    <div className="flex flex-wrap items-center justify-between gap-1.5 min-w-0">
                      <div className="flex flex-wrap items-center gap-1.5 min-w-0">
                        <span className="text-[11px] font-medium text-ink-primary">业务验收清单</span>
                        <span className="rounded-opt-sm bg-surface-3 px-1.5 py-0.5 text-[10px] text-ink-secondary whitespace-nowrap">
                          {acceptanceSourceLabel}
                        </span>
                        {reviewJobId ? (
                          <span
                            className="font-mono text-[10px] text-ink-muted optical-tabular whitespace-nowrap"
                            title={reviewJobId}
                          >
                            审查 #{reviewJobId.slice(-8)}
                          </span>
                        ) : null}
                      </div>
                      {acceptanceVerdict ? (
                        <span
                          className={`shrink-0 rounded-opt-sm px-1.5 py-0.5 text-[10px] font-medium whitespace-nowrap ${getAcceptanceBadgeClass(acceptanceVerdict.tone)}`}
                        >
                          {acceptanceVerdict.label}
                        </span>
                      ) : null}
                    </div>

                    {acceptanceRows.length > 0 ? (
                      <ul className="space-y-1 min-w-0">
                        {acceptanceRows.map((row) => {
                          const statusMeta = ACCEPTANCE_STATUS_META[row.status];
                          return (
                            <li key={row.key} className="flex items-start gap-1.5 min-w-0">
                              <span className="shrink-0 font-mono text-[10px] text-ink-muted optical-tabular">
                                #{row.index}
                              </span>
                              <span
                                className={`shrink-0 rounded-opt-sm px-1.5 py-0.5 text-[10px] font-medium whitespace-nowrap ${getAcceptanceBadgeClass(statusMeta.tone)}`}
                              >
                                {statusMeta.label}
                              </span>
                              <div className="min-w-0 flex-1">
                                <div className="min-w-0 text-[11px] text-ink-primary leading-snug break-words">
                                  {row.criterion || '—'}
                                </div>
                                {row.evidence ? (
                                  <div className="min-w-0 pt-0.5 text-[10px] text-ink-secondary leading-relaxed break-words">
                                    {row.evidence}
                                  </div>
                                ) : null}
                              </div>
                            </li>
                          );
                        })}
                      </ul>
                    ) : reportBlockers.length === 0 ? (
                      <p className="text-[11px] text-ink-muted">暂无验收条目</p>
                    ) : null}

                    {reportBlockers.length > 0 ? (
                      <div className="rounded-opt-sm border border-status-danger/30 bg-status-danger/10 px-2 py-1.5 space-y-1 min-w-0">
                        <div className="text-[11px] font-medium text-status-danger">
                          阻断项（{reportBlockers.length}）
                        </div>
                        <ul className="space-y-0.5 min-w-0">
                          {reportBlockers.map((blocker, idx) => (
                            <li
                              key={`${idx}-${blocker}`}
                              className="min-w-0 text-[10px] text-ink-primary leading-relaxed break-words"
                            >
                              {blocker}
                            </li>
                          ))}
                        </ul>
                      </div>
                    ) : null}
                  </div>
                ) : null}

                {hasImpactMap ? (
                  <div className={`rounded-opt-md ${chipSurface} px-3 py-2 space-y-1.5 min-w-0`}>
                    <div className="flex flex-wrap items-center justify-between gap-1.5 min-w-0">
                      <span className="text-[11px] font-medium text-ink-primary">
                        受影响外部文件（{totalImpactedFiles}）
                      </span>
                      {truncatedImpacted > 0 ? (
                        <span className="text-[10px] text-ink-muted whitespace-nowrap">
                          +{truncatedImpacted} 未展开
                        </span>
                      ) : null}
                    </div>
                    <ul className="space-y-1 min-w-0">
                      {impactedFiles.map((file, idx) => {
                        const symbols = Array.isArray(file.symbols)
                          ? file.symbols.filter(
                              (s): s is string => typeof s === 'string' && s.length > 0,
                            )
                          : [];
                        const symbolsSummary = symbols.slice(0, 4).join(', ');
                        const hits =
                          typeof file.hits === 'number' && Number.isFinite(file.hits) ? file.hits : 0;
                        const filePath = typeof file.path === 'string' ? file.path : '';
                        return (
                          <li
                            key={`${filePath}-${idx}`}
                            className="flex items-center justify-between gap-2 min-w-0"
                          >
                            <span
                              className="min-w-0 truncate font-mono text-[10px] text-ink-secondary"
                              title={filePath}
                            >
                              {filePath}
                            </span>
                            <span className="flex items-center gap-1.5 shrink-0 min-w-0">
                              {symbolsSummary ? (
                                <span
                                  className="max-w-[180px] truncate font-mono text-[10px] text-ink-muted"
                                  title={symbols.join(', ')}
                                >
                                  {symbolsSummary}
                                </span>
                              ) : null}
                              <span className="shrink-0 text-[10px] text-ink-muted optical-tabular whitespace-nowrap">
                                {hits}处
                              </span>
                            </span>
                          </li>
                        );
                      })}
                    </ul>
                  </div>
                ) : null}
              </div>
            ) : null}

            {/* Execution summary area: live status while active, summary when settled */}
            <div className="min-h-0 flex-1 flex flex-col pt-2.5">
              {isActiveJob ? (
                <OpticalScrollArea
                  meltSurface={summaryMeltSurface}
                  meltEdges="both"
                  className="min-h-0 flex-1"
                  viewportClassName="h-full pr-2 pb-1"
                >
                  <div className={`min-w-0 rounded-opt-md ${chipSurface} px-3 py-2.5`}>
                    <LiveActivityHeader job={job} nowMs={nowMs} />
                    {summaryActivityEvents.length > 0 ? (
                      <div className="min-w-0 pt-2 space-y-1">
                        {summaryActivityEvents.map((ev, idx) => (
                          <ActivityEventRow
                            key={`${ev.index ?? idx}-${ev.kind}-${ev.step ?? 'x'}-${ev.timestamp_ms ?? idx}`}
                            event={ev}
                            embedded={embedded}
                            compact
                          />
                        ))}
                      </div>
                    ) : null}
                  </div>
                </OpticalScrollArea>
              ) : (
                <>
                  <div className="shrink-0 text-[11px] font-medium text-ink-muted mb-1">执行摘要</div>
                  <OpticalScrollArea
                    meltSurface={summaryMeltSurface}
                    meltEdges="both"
                    className="min-h-0 flex-1"
                    viewportClassName="h-full pr-2 pb-1"
                  >
                    <p className="text-xs text-ink-primary leading-relaxed whitespace-pre-wrap break-words">
                      {job.summary || '暂无摘要输出，可切至「执行过程」查看过程。'}
                    </p>
                  </OpticalScrollArea>
                </>
              )}
            </div>

            {showUsageGrid ? (
              <div className="shrink-0 grid grid-cols-3 gap-2 pt-3">
                <div className={`rounded-opt-sm ${chipSurface} px-2.5 py-1.5 min-w-0`}>
                  <div className="text-[10px] text-ink-muted truncate">输入</div>
                  <div className="text-xs font-medium text-ink-primary optical-tabular truncate">
                    {formatTokens(usage?.input_tokens)}
                  </div>
                </div>
                <div className={`rounded-opt-sm ${chipSurface} px-2.5 py-1.5 min-w-0`}>
                  <div className="text-[10px] text-ink-muted truncate">输出</div>
                  <div className="text-xs font-medium text-ink-primary optical-tabular truncate">
                    {formatTokens(usage?.output_tokens)}
                  </div>
                </div>
                <div className={`rounded-opt-sm ${chipSurface} px-2.5 py-1.5 min-w-0`}>
                  <div className="text-[10px] text-ink-muted truncate">思考</div>
                  <div className="text-xs font-medium text-ink-primary optical-tabular truncate">
                    {formatTokens(usage?.reasoning_tokens)}
                  </div>
                </div>
                <div className={`rounded-opt-sm ${chipSurface} px-2.5 py-1.5 min-w-0`}>
                  <div className="text-[10px] text-ink-muted truncate">缓存命中</div>
                  <div className="text-xs font-medium text-accent-fg optical-tabular truncate">
                    {formatTokens(usage?.cache_read_tokens)}
                  </div>
                </div>
                <div className={`rounded-opt-sm ${chipSurface} px-2.5 py-1.5 min-w-0`}>
                  <div className="text-[10px] text-ink-muted truncate">总耗时</div>
                  <div className="text-xs font-medium text-ink-primary optical-tabular truncate">
                    {formatDuration(job.duration_ms)}
                  </div>
                </div>
                <div
                  className={`rounded-opt-sm ${chipSurface} px-2.5 py-1.5 min-w-0`}
                  title="结算均速 = (输出 + 思考) / 总耗时"
                >
                  <div className="text-[10px] text-ink-muted truncate">均速</div>
                  <div className="text-xs font-medium text-ink-primary optical-tabular truncate">
                    {formatTps(usage?.output_tps)}
                  </div>
                </div>
              </div>
            ) : null}

            {sortedFileList.length > 0 ? (
              <div className="shrink-0 pt-2.5 space-y-1">
                <div className="flex items-center justify-between gap-2">
                  <span className="text-[11px] font-medium text-ink-muted">变更文件</span>
                  {summaryAdded > 0 || summaryDeleted > 0 ? (
                    <span className="text-[11px] font-mono optical-tabular flex items-center gap-1.5">
                      <span className="text-status-success">+{summaryAdded}</span>
                      <span className="text-status-danger">-{summaryDeleted}</span>
                    </span>
                  ) : null}
                </div>

                <OpticalScrollArea
                  meltSurface={embedded ? 'surface-1' : 'surface-2'}
                  className={`rounded-opt-md ${chipSurface} overflow-hidden`}
                  viewportClassName={`${expandedCode ? 'max-h-[140px]' : 'max-h-[82px]'} divide-y divide-divider`}
                >
                  {sortedFileList.map((filePath) => {
                    const stats = parsedDiff.byPath[filePath];
                    const fpFile =
                      fingerprintByPath.get(filePath) ?? fingerprintByPath.get(normalizeReviewPath(filePath));
                    const kind = stats ? kindLabel(stats.kind) : null;
                    const isOutOfScope = outOfScopeSet.has(normalizeReviewPath(filePath));
                    const resolvedAdded = fpFile ? fpFile.added : stats ? stats.added : null;
                    const resolvedDeleted = fpFile ? fpFile.deleted : stats ? stats.deleted : null;
                    return (
                      <button
                        key={filePath}
                        type="button"
                        onClick={() => handleJumpToFile(filePath)}
                        className={`relative w-full flex items-center justify-between gap-2 px-2.5 py-1.5 text-left hover:bg-surface-hover transition-colors cursor-pointer ${
                          isOutOfScope ? 'bg-status-warning/5' : ''
                        }`}
                        title={`查看 ${filePath} 差异`}
                      >
                        {isOutOfScope ? (
                          <span
                            className="absolute inset-y-0 left-0 w-0.5 bg-status-warning"
                            aria-hidden="true"
                          />
                        ) : null}
                        <div className="flex items-center gap-1.5 min-w-0">
                          {kind ? (
                            <span className={`text-[10px] font-medium shrink-0 ${kind.cls}`}>
                              {kind.tag}
                            </span>
                          ) : null}
                          {isOutOfScope ? (
                            <span className="shrink-0 rounded-opt-sm bg-status-warning/10 px-1.5 py-0.5 text-[10px] font-medium text-status-warning whitespace-nowrap">
                              越界
                            </span>
                          ) : null}
                          <span className="text-[11px] font-mono text-ink-secondary truncate">
                            {filePath}
                          </span>
                        </div>

                        <div className="flex items-center gap-2 shrink-0">
                          {resolvedAdded !== null && resolvedDeleted !== null ? (
                            <>
                              <span className="text-[10px] font-mono optical-tabular whitespace-nowrap">
                                <span className="text-status-success">+{resolvedAdded}</span>{' '}
                                <span className="text-status-danger">-{resolvedDeleted}</span>
                              </span>
                              <ChangeMagnitudeBar
                                added={resolvedAdded}
                                deleted={resolvedDeleted}
                              />
                            </>
                          ) : diffLoading ? (
                            <span className="text-[10px] text-ink-subtle">统计中…</span>
                          ) : (
                            <span className="text-[10px] text-ink-subtle">→</span>
                          )}
                        </div>
                      </button>
                    );
                  })}
                </OpticalScrollArea>
              </div>
            ) : null}
          </div>
        ) : null}

        {activeTab === 'logs' ? (
          <div ref={logsScrollRef}>
            <OpticalScrollArea
              meltSurface={meltSurface}
              className={`${codeHeight} transition-[height] duration-300`}
              viewportClassName={`${codeHeight} transition-[height] duration-300 px-3.5 py-2.5 text-[11px] ${
                showRawFallback ? 'font-mono text-ink-secondary leading-relaxed' : ''
              }`}
            >
              {isActiveJob ? (
                <div className={`mb-2 rounded-opt-md ${chipSurface} px-2.5 py-2 font-sans`}>
                  <LiveActivityHeader job={job} nowMs={nowMs} />
                </div>
              ) : null}
              {orderedTimelineEvents.length > 0 ? (
                <div className="min-w-0 space-y-1.5 pb-4">
                  {orderedTimelineEvents.map((ev, orderedIdx) => (
                    <ActivityEventRow
                      key={`${ev.index ?? orderedIdx}-${ev.kind}-${ev.step ?? 'x'}-${ev.timestamp_ms ?? orderedIdx}`}
                      event={ev}
                      embedded={embedded}
                    />
                  ))}
                  {hiddenTimelineCount > 0 ? (
                    <div className="flex justify-center pt-1">
                      <button
                        type="button"
                        onClick={() => {
                          setTimelineLimit((prev) => prev + TIMELINE_PAGE_SIZE);
                        }}
                        className="optical-btn-ghost rounded-full px-2.5 py-1 text-[10px] whitespace-nowrap cursor-pointer"
                      >
                        显示更早的 {Math.min(TIMELINE_PAGE_SIZE, hiddenTimelineCount)} 条（剩余 {hiddenTimelineCount} 条更早）
                      </button>
                    </div>
                  ) : null}
                </div>
              ) : showRawFallback ? (
                <>
                  <div className="font-sans text-[11px] text-ink-subtle mb-2">
                    未解析到结构化步骤，以下为原始输出
                  </div>
                  {rawLogTail.hidden ? (
                    <div className="pb-2 flex flex-wrap items-center justify-between gap-2 font-sans text-[10px] text-ink-muted">
                      <span>
                        {showAllRawLogs
                          ? '已显示全部原始日志'
                          : `仅显示最近 ${RAW_LOG_VISIBLE_LINES} 行原始日志`}
                      </span>
                      <button
                        type="button"
                        onClick={() => setShowAllRawLogs((prev) => !prev)}
                        className="optical-btn-ghost rounded-full px-2 py-0.5 text-[10px] whitespace-nowrap cursor-pointer"
                      >
                        {showAllRawLogs ? `仅看最近 ${RAW_LOG_VISIBLE_LINES} 行` : '显示全部原始日志'}
                      </button>
                    </div>
                  ) : null}
                  <pre className="whitespace-pre-wrap break-all m-0">
                    {showAllRawLogs ? logText : rawLogTail.content}
                  </pre>
                </>
              ) : (
                <div className="text-ink-muted py-6 text-center font-sans text-xs">
                  {logLoading ? '正在加载执行过程…' : '暂无执行过程事件'}
                </div>
              )}
            </OpticalScrollArea>
          </div>
        ) : null}

        {activeTab === 'diff' ? (
          <div className="space-y-2 pb-2">
            {parsedDiff.files.length > 0 ? (
              <div
                ref={fileRailRef}
                className="optical-scroll-viewport flex items-center gap-1.5 px-3 overflow-x-auto"
                aria-label="按文件筛选 Diff"
              >
                <button
                  type="button"
                  onClick={() => setSelectedFile('__all__')}
                  className={`rounded-full px-2.5 py-1 text-[11px] font-medium whitespace-nowrap shrink-0 cursor-pointer transition-colors inline-flex items-center gap-1.5 ${
                    selectedFile === '__all__' ? 'optical-btn-primary' : 'optical-btn-ghost'
                  }`}
                >
                  <span>全部 ({parsedDiff.files.length})</span>
                  <span className="font-mono text-[10px] optical-tabular opacity-85">
                    +{parsedDiff.totalAdded} -{parsedDiff.totalDeleted}
                  </span>
                </button>

                {orderedParsedFiles.map((file) => {
                  const isActive = selectedFile === file.path;
                  const isOutOfScope = outOfScopeSet.has(normalizeReviewPath(file.path));
                  return (
                    <button
                      key={file.path}
                      type="button"
                      onClick={() => setSelectedFile(isActive ? '__all__' : file.path)}
                      title={file.path}
                      className={`rounded-full px-2.5 py-1 text-[11px] whitespace-nowrap shrink-0 cursor-pointer transition-colors inline-flex items-center gap-1.5 ${
                        isActive
                          ? 'optical-btn-primary font-medium'
                          : 'optical-btn-ghost text-ink-secondary hover:text-ink-primary'
                      } ${isOutOfScope ? 'ring-1 ring-inset ring-status-warning/50' : ''}`}
                    >
                      {isOutOfScope ? (
                        <span
                          className={`rounded-full px-1 py-0.5 text-[9px] font-medium leading-none whitespace-nowrap ${
                            isActive
                              ? 'bg-status-warning/20 text-inherit'
                              : 'bg-status-warning/15 text-status-warning'
                          }`}
                        >
                          越界
                        </span>
                      ) : null}
                      <span className="font-mono">{file.basename}</span>
                      <span className="font-mono text-[10px] optical-tabular">
                        <span className={isActive ? '' : 'text-status-success'}>+{file.added}</span>{' '}
                        <span className={isActive ? '' : 'text-status-danger'}>-{file.deleted}</span>
                      </span>
                    </button>
                  );
                })}
              </div>
            ) : null}

            <OpticalScrollArea
              meltSurface={meltSurface}
              className={`${codeHeight} transition-[height] duration-300`}
              viewportClassName={`${codeHeight} transition-[height] duration-300 px-3.5 py-1.5 font-mono text-[11px]`}
            >
              {diffLoading && !diffData ? (
                <div className="space-y-2 py-2">
                  <div className="optical-shimmer h-3.5 w-2/3 rounded-opt-sm" />
                  <div className="optical-shimmer h-3.5 w-full rounded-opt-sm" />
                  <div className="optical-shimmer h-3.5 w-4/5 rounded-opt-sm" />
                </div>
              ) : visibleDiffFiles.length > 0 ? (
                <div className="space-y-3 pb-2">
                  {diffData?.truncated || parsedDiff.truncated ? (
                    <div className={`rounded-opt-sm ${chipSurface} px-2.5 py-1.5 text-[11px] text-status-warning font-sans`}>
                      差异内容较长，已截断展示。
                    </div>
                  ) : null}

                  {visibleDiffFiles.map((file) => {
                    const kind = kindLabel(file.kind);
                    const isOutOfScope = outOfScopeSet.has(normalizeReviewPath(file.path));
                    return (
                      <div
                        key={file.path}
                        className={`rounded-opt-md ${chipSurface} overflow-hidden ${
                          isOutOfScope ? 'ring-1 ring-inset ring-status-warning/40' : ''
                        }`}
                      >
                        <div
                          className={`relative sticky top-0 z-10 flex items-center justify-between gap-2 px-2.5 py-1.5 ${fileHeaderSurface} border-b border-divider font-sans`}
                        >
                          {isOutOfScope ? (
                            <span
                              className="absolute inset-y-0 left-0 w-0.5 bg-status-warning"
                              aria-hidden="true"
                            />
                          ) : null}
                          <div className="flex items-center gap-1.5 min-w-0">
                            <span className={`text-[10px] font-medium shrink-0 ${kind.cls}`}>
                              {kind.tag}
                            </span>
                            {isOutOfScope ? (
                              <span className="shrink-0 rounded-opt-sm border border-status-warning/40 bg-status-warning/15 px-1.5 py-0.5 text-[10px] font-medium text-status-warning whitespace-nowrap">
                                越界
                              </span>
                            ) : null}
                            <span className="font-mono text-[11px] text-ink-primary truncate" title={file.path}>
                              {file.path}
                            </span>
                          </div>
                          <div className="flex items-center gap-2 shrink-0">
                            <span className="font-mono text-[10px] optical-tabular whitespace-nowrap">
                              <span className="text-status-success">+{file.added}</span>{' '}
                              <span className="text-status-danger">-{file.deleted}</span>
                            </span>
                            <ChangeMagnitudeBar added={file.added} deleted={file.deleted} />
                          </div>
                        </div>

                        <div className="px-2.5 py-2">{file.lines.map(renderDiffLine)}</div>
                      </div>
                    );
                  })}
                </div>
              ) : (
                <div className="text-ink-muted py-6 text-center font-sans text-xs">
                  当前任务无工作树代码变更（只读模式或已丢弃）。
                </div>
              )}
            </OpticalScrollArea>
          </div>
        ) : null}
      </OpticalCollapse>

    </section>
  );
}
