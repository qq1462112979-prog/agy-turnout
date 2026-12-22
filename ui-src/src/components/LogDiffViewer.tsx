import { useEffect, useMemo, useRef, useState } from 'react';
import { OpticalCollapse, OpticalScrollArea } from '../optical/react/index';
import type { DiffResponse, JobRecord, LogEvent } from '../types';
import { parseUnifiedDiff, type FileChangeKind, type ParsedFileDiff } from '../utils/diff';
import {
  canApplyJob,
  canDiscardJob,
  canUndoJob,
  copyTextSafe,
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
const TIMELINE_PAGE_SIZE = 100;
const STICK_TO_BOTTOM_THRESHOLD_PX = 48;

type HeaderButtonVariant = 'primary' | 'tonal' | 'ghost';

function headerButtonClass(variant: HeaderButtonVariant): string {
  const padding = variant === 'ghost' ? 'px-2' : 'px-2.5';
  return `optical-btn-${variant} inline-flex items-center justify-center whitespace-nowrap rounded-full ${padding} py-1 text-[11px] leading-tight font-medium cursor-pointer disabled:opacity-40 disabled:cursor-not-allowed`;
}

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

function ActivityEventRow({ event, embedded }: { event: LogEvent; embedded: boolean }) {
  const [thinkingExpanded, setThinkingExpanded] = useState(false);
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
  const tokensSummary = summarizeEventTokens(event?.tokens && typeof event.tokens === 'object' ? event.tokens : null);

  if (isThinking) {
    const content = detail || title;
    const isLong = content.length > 160;
    const shown = isLong && !thinkingExpanded ? `${content.slice(0, 160)}…` : content;
    return (
      <div className={`flex items-start gap-2 rounded-opt-sm px-2.5 py-1.5 ${surface}`}>
        <span className={pillCls}>{pillLabel}</span>
        <div className="min-w-0 flex-1">
          <div className="text-[11px] text-ink-secondary leading-relaxed whitespace-pre-wrap break-words">
            {shown}
            {isLong ? (
              <button
                type="button"
                onClick={() => setThinkingExpanded((prev) => !prev)}
                className="ml-1 text-[10px] font-medium text-status-info hover:underline cursor-pointer"
              >
                {thinkingExpanded ? '收起' : '展开'}
              </button>
            ) : null}
          </div>
        </div>
      </div>
    );
  }

  return (
    <div
      className={`flex items-start gap-2 rounded-opt-sm px-2.5 py-1.5 ${
        isError ? 'bg-status-danger/10' : surface
      }`}
    >
      <span className={pillCls}>{pillLabel}</span>
      <div className="min-w-0 flex-1">
        {title ? (
          <div
            className={`text-[11px] font-medium leading-snug whitespace-pre-wrap break-words ${
              isError ? 'text-status-danger' : 'text-ink-primary'
            }`}
          >
            {title}
          </div>
        ) : null}
        {detail ? (
          <div
            className={`pt-0.5 text-[11px] leading-relaxed whitespace-pre-wrap break-words ${
              isTool ? 'font-mono text-ink-secondary' : isError ? 'text-status-danger' : 'text-ink-secondary'
            }`}
          >
            {detail}
          </div>
        ) : null}
        {tokensSummary ? (
          <div className="pt-0.5 font-mono text-[10px] text-ink-muted optical-tabular">{tokensSummary}</div>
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
  const [showRawLogs, setShowRawLogs] = useState(false);
  const [showAllRawLogs, setShowAllRawLogs] = useState(false);
  const [timelineLimit, setTimelineLimit] = useState(TIMELINE_PAGE_SIZE);
  const [promptExpanded, setPromptExpanded] = useState(false);
  const [promptMode, setPromptMode] = useState<'business' | 'assembled'>('business');
  const fileRailRef = useRef<HTMLDivElement | null>(null);
  const logsScrollRef = useRef<HTMLDivElement | null>(null);
  const shouldAutoFollowRef = useRef(true);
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
    setShowRawLogs(false);
    setShowAllRawLogs(false);
    setTimelineLimit(TIMELINE_PAGE_SIZE);
    setPromptExpanded(false);
    setPromptMode('business');
    shouldAutoFollowRef.current = true;
  }, [job?.job_id]);

  useEffect(() => {
    if (activeTab === 'logs') shouldAutoFollowRef.current = true;
  }, [activeTab]);

  useEffect(() => {
    shouldAutoFollowRef.current = true;
  }, [showRawLogs]);

  useEffect(() => {
    if (activeTab !== 'logs') return;
    if (!job || (job.status !== 'running' && job.status !== 'queued')) return;
    const viewport = logsScrollRef.current?.querySelector<HTMLElement>('.optical-scroll-viewport');
    if (!viewport) return;
    const handleScroll = () => {
      const distanceToBottom = viewport.scrollHeight - viewport.scrollTop - viewport.clientHeight;
      shouldAutoFollowRef.current = distanceToBottom <= STICK_TO_BOTTOM_THRESHOLD_PX;
    };
    viewport.addEventListener('scroll', handleScroll, { passive: true });
    if (shouldAutoFollowRef.current) {
      viewport.scrollTop = viewport.scrollHeight;
    }
    return () => viewport.removeEventListener('scroll', handleScroll);
  }, [
    activeTab,
    job,
    job?.job_id,
    job?.status,
    job?.recent_activities,
    showRawLogs,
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

  const rawLogTail = useMemo(
    () => sliceRecentLogLines(logText || '', RAW_LOG_VISIBLE_LINES),
    [logText],
  );

  const visibleDiffFiles = useMemo<ParsedFileDiff[]>(() => {
    if (selectedFile === '__all__') return parsedDiff.files;
    const hit = parsedDiff.files.find((f) => f.path === selectedFile);
    return hit ? [hit] : parsedDiff.files;
  }, [parsedDiff.files, selectedFile]);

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

  const handleCopy = async () => {
    const payload =
      activeTab === 'logs'
        ? logText
        : activeTab === 'diff'
          ? selectedFile === '__all__'
            ? (diffData?.diff ?? '')
            : (visibleDiffFiles.map((f) => f.lines.join('\n')).join('\n') || diffData?.diff || '')
          : job?.summary ?? '';
    if (!payload) return;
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
  const errorBadge = formatErrorBadge(job.error, job.timeout_reason);
  const showUsageGrid = Boolean(usage) || (job.duration_ms !== null && job.duration_ms !== undefined);
  const recentActivities = (job.recent_activities ?? [])
    .filter((act) => Boolean(act && typeof act === 'object'))
    .slice(-8)
    .reverse();
  const timelineEvents: LogEvent[] =
    logEvents && logEvents.length > 0
      ? logEvents.filter(isEventObject)
      : isActiveJob && job.recent_activities && job.recent_activities.length > 0
        ? job.recent_activities
            .filter((act) => Boolean(act && typeof act === 'object'))
            .map((act, idx) => ({
              index: idx,
              kind: typeof act.kind === 'string' ? act.kind : 'status',
              title: typeof act.title === 'string' ? act.title : '',
              detail: typeof act.detail === 'string' ? act.detail : '',
              step: typeof act.step === 'number' ? act.step : null,
              timestamp_ms: typeof act.ts === 'number' ? act.ts : null,
              tokens: null,
            }))
        : [];
  const visibleTimelineEvents =
    timelineEvents.length > timelineLimit ? timelineEvents.slice(-timelineLimit) : timelineEvents;
  const hiddenTimelineCount = timelineEvents.length - visibleTimelineEvents.length;
  const timelineSliceOffset = hiddenTimelineCount;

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
  const codeHeight = embedded
    ? expandedCode
      ? 'h-[480px]'
      : 'h-72'
    : expandedCode
      ? 'h-[580px]'
      : 'h-80 sm:h-96';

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
            <span>变更 Diff</span>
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
          {activeTab === 'logs' || activeTab === 'diff' ? (
            <button
              type="button"
              onClick={() => setExpandedCode((prev) => !prev)}
              className="optical-btn-ghost rounded-full px-2 py-1 text-[11px] min-w-[54px] whitespace-nowrap cursor-pointer"
            >
              {expandedCode ? '收起高度' : '展开高度'}
            </button>
          ) : null}
          {activeTab === 'logs' ? (
            <>
              <button
                type="button"
                aria-pressed={showRawLogs}
                title="显示或隐藏原始 NDJSON 日志"
                onClick={() => setShowRawLogs((prev) => !prev)}
                className={`rounded-full px-2 py-1 text-[11px] whitespace-nowrap cursor-pointer ${
                  showRawLogs ? 'optical-btn-tonal font-medium' : 'optical-btn-ghost'
                }`}
              >
                原始日志
              </button>
              <button
                type="button"
                onClick={onRefreshLogs}
                disabled={logLoading}
                className="optical-btn-ghost rounded-full px-2 py-1 text-[11px] whitespace-nowrap cursor-pointer"
              >
                {logLoading ? '拉取中' : '刷新'}
              </button>
            </>
          ) : null}
          {activeTab === 'diff' ? (
            <button
              type="button"
              onClick={onRefreshDiff}
              disabled={diffLoading}
              className="optical-btn-ghost rounded-full px-2 py-1 text-[11px] whitespace-nowrap cursor-pointer"
            >
              {diffLoading ? '计算中' : '刷新'}
            </button>
          ) : null}
          <button
            type="button"
            onClick={handleCopy}
            className="optical-btn-ghost rounded-full px-2 py-1 text-[11px] min-w-[44px] whitespace-nowrap cursor-pointer"
          >
            {copied ? '已复制' : '复制'}
          </button>
        </div>
      </div>

      {/* Smooth Measured-Height Morph across Summary / Diff / Logs tabs (Zero-CLS) */}
      <OpticalCollapse open contentKey={`${job.job_id}:${activeTab}`}>
        {activeTab === 'summary' ? (
          <div className="px-3.5 pt-1.5 pb-3.5">
            {/* Collapsible task prompt block (Monitor mode only; embedded accordion renders it in-place in header) */}
            {!embedded && hasPromptBlock ? (
              <div className={`rounded-opt-md ${chipSurface} px-3 py-2`}>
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
                className={`${!embedded && hasPromptBlock ? 'pt-2' : ''} text-[10px] font-mono text-ink-subtle truncate`}
              >
                {job.model}
              </div>
            ) : null}

            {/* Execution summary area: live status while active, error banner + summary when settled */}
            <div className="pt-3">
              {isActiveJob ? (
                <div className={`rounded-opt-md ${chipSurface} px-3 py-2.5`}>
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
                  {recentActivities.length > 0 ? (
                    <div className="pt-2 space-y-1">
                      {recentActivities.map((act, idx) => (
                        <div
                          key={`${act.step ?? 'x'}-${idx}`}
                          className="flex items-start gap-2 text-[11px] leading-snug"
                        >
                          <span className="shrink-0 rounded-opt-sm bg-surface-3 px-1.5 py-0.5 text-[10px] font-mono text-ink-muted optical-tabular">
                            {act.step !== null && act.step !== undefined ? `#${act.step}` : '活动'}
                          </span>
                          <div className="min-w-0 flex-1">
                            <div
                              className="text-ink-secondary truncate"
                              title={typeof act.title === 'string' ? act.title : undefined}
                            >
                              {typeof act.title === 'string' ? act.title : ''}
                            </div>
                            {typeof act.detail === 'string' && act.detail ? (
                              <div className="text-[10px] font-mono text-ink-subtle truncate" title={act.detail}>
                                {act.detail}
                              </div>
                            ) : null}
                          </div>
                        </div>
                      ))}
                    </div>
                  ) : null}
                </div>
              ) : (
                <div className="space-y-2">
                  {errorBadge || job.error || job.warning ? (
                    <div className={`rounded-opt-md ${chipSurface} p-3 space-y-1`}>
                      {errorBadge || job.error ? (
                        <div className="flex flex-wrap items-center gap-1.5">
                          {errorBadge ? (
                            <span className="rounded-opt-sm bg-surface-3 px-1.5 py-0.5 text-[10px] font-medium text-status-danger">
                              {errorBadge}
                            </span>
                          ) : null}
                          {job.error?.code ? (
                            <span className="text-[11px] font-mono text-status-danger">{job.error.code}</span>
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
                    </div>
                  ) : null}

                  <div className="space-y-1">
                    <div className="text-[11px] font-medium text-ink-muted">执行摘要</div>
                    <p className="text-xs text-ink-primary leading-relaxed whitespace-pre-wrap break-words">
                      {job.summary || '暂无摘要输出，可切至「执行过程」查看过程。'}
                    </p>
                  </div>
                </div>
              )}
            </div>

            {showUsageGrid ? (
              <div className="grid grid-cols-2 sm:grid-cols-3 gap-2 pt-3">
                <div className={`rounded-opt-sm ${chipSurface} px-2.5 py-1.5`}>
                  <div className="text-[10px] text-ink-muted">输入</div>
                  <div className="text-xs font-medium text-ink-primary optical-tabular">
                    {formatTokens(usage?.input_tokens)}
                  </div>
                </div>
                <div className={`rounded-opt-sm ${chipSurface} px-2.5 py-1.5`}>
                  <div className="text-[10px] text-ink-muted">输出</div>
                  <div className="text-xs font-medium text-ink-primary optical-tabular">
                    {formatTokens(usage?.output_tokens)}
                  </div>
                </div>
                <div className={`rounded-opt-sm ${chipSurface} px-2.5 py-1.5`}>
                  <div className="text-[10px] text-ink-muted">思考</div>
                  <div className="text-xs font-medium text-ink-primary optical-tabular">
                    {formatTokens(usage?.reasoning_tokens)}
                  </div>
                </div>
                <div className={`rounded-opt-sm ${chipSurface} px-2.5 py-1.5`}>
                  <div className="text-[10px] text-ink-muted">缓存命中</div>
                  <div className="text-xs font-medium text-accent-fg optical-tabular">
                    {formatTokens(usage?.cache_read_tokens)}
                  </div>
                </div>
                <div className={`rounded-opt-sm ${chipSurface} px-2.5 py-1.5`}>
                  <div className="text-[10px] text-ink-muted">总耗时</div>
                  <div className="text-xs font-medium text-ink-primary optical-tabular">
                    {formatDuration(job.duration_ms)}
                  </div>
                </div>
                <div
                  className={`rounded-opt-sm ${chipSurface} px-2.5 py-1.5`}
                  title="结算均速 = (输出 + 思考) / 总耗时"
                >
                  <div className="text-[10px] text-ink-muted">均速</div>
                  <div className="text-xs font-medium text-ink-primary optical-tabular">
                    {formatTps(usage?.output_tps)}
                  </div>
                </div>
              </div>
            ) : null}

            {fileList.length > 0 ? (
              <div className="space-y-1.5 pt-3">
                <div className="flex items-center justify-between gap-2">
                  <span className="text-[11px] font-medium text-ink-muted">变更文件</span>
                  {parsedDiff.totalAdded > 0 || parsedDiff.totalDeleted > 0 ? (
                    <span className="text-[11px] font-mono optical-tabular flex items-center gap-1.5">
                      <span className="text-status-success">+{parsedDiff.totalAdded}</span>
                      <span className="text-status-danger">-{parsedDiff.totalDeleted}</span>
                    </span>
                  ) : null}
                </div>

                <div className={`rounded-opt-md ${chipSurface} divide-y divide-divider overflow-hidden`}>
                  {fileList.map((filePath) => {
                    const stats = parsedDiff.byPath[filePath];
                    const kind = stats ? kindLabel(stats.kind) : null;
                    return (
                      <button
                        key={filePath}
                        type="button"
                        onClick={() => handleJumpToFile(filePath)}
                        className="w-full flex items-center justify-between gap-2 px-2.5 py-1.5 text-left hover:bg-surface-hover transition-colors cursor-pointer"
                        title={`查看 ${filePath} 差异`}
                      >
                        <div className="flex items-center gap-1.5 min-w-0">
                          {kind ? (
                            <span className={`text-[10px] font-medium shrink-0 ${kind.cls}`}>
                              {kind.tag}
                            </span>
                          ) : null}
                          <span className="text-[11px] font-mono text-ink-secondary truncate">
                            {filePath}
                          </span>
                        </div>

                        <div className="flex items-center gap-2 shrink-0">
                          {stats ? (
                            <>
                              <span className="text-[10px] font-mono optical-tabular whitespace-nowrap">
                                <span className="text-status-success">+{stats.added}</span>{' '}
                                <span className="text-status-danger">-{stats.deleted}</span>
                              </span>
                              <ChangeMagnitudeBar added={stats.added} deleted={stats.deleted} />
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
                </div>
              </div>
            ) : null}
          </div>
        ) : null}

        {activeTab === 'logs' ? (
          <div ref={logsScrollRef}>
            {showRawLogs ? (
              <OpticalScrollArea
                meltSurface={meltSurface}
                className={`${codeHeight} transition-[height] duration-300`}
                viewportClassName={`${codeHeight} transition-[height] duration-300 px-3.5 py-2.5 font-mono text-[11px] text-ink-secondary leading-relaxed`}
              >
                {logText ? (
                  <>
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
                  <div className="text-ink-muted py-6 text-center">
                    {logLoading ? '正在加载日志流…' : '暂无日志输出'}
                  </div>
                )}
              </OpticalScrollArea>
            ) : (
              <OpticalScrollArea
                meltSurface={meltSurface}
                className={`${codeHeight} transition-[height] duration-300`}
                viewportClassName={`${codeHeight} transition-[height] duration-300 px-3.5 py-2.5 text-[11px]`}
              >
                {timelineEvents.length > 0 ? (
                  <div className="space-y-1.5 pb-1">
                    {hiddenTimelineCount > 0 ? (
                      <div className="flex justify-center pb-1">
                        <button
                          type="button"
                          onClick={() => {
                            shouldAutoFollowRef.current = false;
                            setTimelineLimit((prev) => prev + TIMELINE_PAGE_SIZE);
                          }}
                          className="optical-btn-ghost rounded-full px-2.5 py-1 text-[10px] whitespace-nowrap cursor-pointer"
                        >
                          显示更早的 {Math.min(TIMELINE_PAGE_SIZE, hiddenTimelineCount)} 条（剩余 {hiddenTimelineCount} 条更早）
                        </button>
                      </div>
                    ) : null}
                    {visibleTimelineEvents.map((ev, idx) => {
                      const absoluteIdx = timelineSliceOffset + idx;
                      return (
                        <ActivityEventRow
                          key={`${ev.index ?? absoluteIdx}-${absoluteIdx}`}
                          event={ev}
                          embedded={embedded}
                        />
                      );
                    })}
                  </div>
                ) : (
                  <div className="text-ink-muted py-6 text-center font-sans text-xs">
                    {logLoading ? '正在加载执行过程…' : '暂无执行过程事件'}
                  </div>
                )}
              </OpticalScrollArea>
            )}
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

                {parsedDiff.files.map((file) => {
                  const isActive = selectedFile === file.path;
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
                      }`}
                    >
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
                    return (
                      <div key={file.path} className={`rounded-opt-md ${chipSurface} overflow-hidden`}>
                        <div
                          className={`sticky top-0 z-10 flex items-center justify-between gap-2 px-2.5 py-1.5 ${fileHeaderSurface} border-b border-divider font-sans`}
                        >
                          <div className="flex items-center gap-1.5 min-w-0">
                            <span className={`text-[10px] font-medium shrink-0 ${kind.cls}`}>
                              {kind.tag}
                            </span>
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
