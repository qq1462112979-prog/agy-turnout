import { useEffect, useMemo, useRef, useState } from 'react';
import { OpticalCollapse, OpticalScrollArea } from '../optical/react/index';
import type { DiffResponse, JobRecord } from '../types';
import { parseUnifiedDiff, type FileChangeKind, type ParsedFileDiff } from '../utils/diff';
import {
  canApplyJob,
  canDiscardJob,
  canUndoJob,
  copyTextSafe,
  formatFullTimestamp,
  formatShortId,
  formatTimestamp,
  formatTokens,
  getStatusMeta,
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
  onApply?: (jobId: string) => void;
  onUndo?: (jobId: string) => void;
  onDiscard?: (jobId: string) => void;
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
}: LogDiffViewerProps) {
  const [copied, setCopied] = useState(false);
  const [expandedCode, setExpandedCode] = useState(false);
  const [selectedFile, setSelectedFile] = useState<string>('__all__');
  const fileRailRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    setSelectedFile('__all__');
  }, [job?.job_id]);

  const parsedDiff = useMemo(
    () => parseUnifiedDiff(diffData?.diff ?? '', diffData?.changed_files ?? job?.changed_files),
    [diffData?.diff, diffData?.changed_files, job?.changed_files],
  );

  const visibleDiffFiles = useMemo<ParsedFileDiff[]>(() => {
    if (selectedFile === '__all__') return parsedDiff.files;
    const hit = parsedDiff.files.find((f) => f.path === selectedFile);
    return hit ? [hit] : parsedDiff.files;
  }, [parsedDiff.files, selectedFile]);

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
      setCopied(true);
      onToast('success', '已复制到剪贴板');
      window.setTimeout(() => setCopied(false), 1600);
    } else {
      onToast('warning', '当前沙盒限制剪贴板写入', '请手动选中文本复制');
    }
  };

  const handleJumpToFile = (filePath: string) => {
    setSelectedFile(filePath);
    onTabChange('diff');
  };

  const handleFileRailWheel = (event: React.WheelEvent<HTMLDivElement>) => {
    const el = fileRailRef.current;
    if (!el || el.scrollWidth <= el.clientWidth) return;
    if (Math.abs(event.deltaY) > Math.abs(event.deltaX)) {
      event.preventDefault();
      el.scrollLeft += event.deltaY;
    }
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
  const showStop = job.status === 'running' && Boolean(onStop);
  const showApply = canApplyJob(job) && Boolean(onApply);
  const applyLabel = isReapplyJob(job) ? '重新应用' : '应用';
  const showUndo = canUndoJob(job) && Boolean(onUndo);
  const showDiscard = canDiscardJob(job) && Boolean(onDiscard);
  const hasFooterActions = showStop || showApply || showUndo || showDiscard;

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
                  className="optical-btn-ghost rounded-full px-2.5 py-1 text-[11px] font-medium whitespace-nowrap cursor-pointer disabled:opacity-50"
                >
                  丢弃
                </button>
              ) : null}
              {showStop ? (
                <button
                  type="button"
                  disabled={busy}
                  onClick={() => onStop?.(job.job_id)}
                  className="optical-btn-tonal rounded-full px-2.5 py-1 text-[11px] font-medium whitespace-nowrap cursor-pointer disabled:opacity-50"
                >
                  停止
                </button>
              ) : null}
              {showApply ? (
                <button
                  type="button"
                  disabled={busy}
                  onClick={() => onApply?.(job.job_id)}
                  className="optical-btn-primary rounded-full px-3 py-1 text-[11px] font-medium whitespace-nowrap cursor-pointer disabled:opacity-50"
                >
                  {applyLabel}
                </button>
              ) : null}
              {showUndo ? (
                <button
                  type="button"
                  disabled={busy}
                  onClick={() => onUndo?.(job.job_id)}
                  className="optical-btn-primary rounded-full px-3 py-1 text-[11px] font-medium whitespace-nowrap cursor-pointer disabled:opacity-50"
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
            日志流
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
            <button
              type="button"
              onClick={onRefreshLogs}
              disabled={logLoading}
              className="optical-btn-ghost rounded-full px-2 py-1 text-[11px] whitespace-nowrap cursor-pointer"
            >
              {logLoading ? '拉取中' : '刷新'}
            </button>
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
          <div className="px-3.5 pt-1.5 pb-3.5 space-y-3">
            {/* Only render prompt/timestamp header in standalone monitor mode; embedded card header already shows them */}
            {!embedded && (job.prompt_preview || job.model) ? (
              <div className={`rounded-opt-md ${chipSurface} px-3 py-2 space-y-1`}>
                {job.prompt_preview ? (
                  <div className="text-xs text-ink-primary leading-snug">{job.prompt_preview}</div>
                ) : null}
                {job.model ? (
                  <div className="text-[10px] font-mono text-ink-subtle truncate">{job.model}</div>
                ) : null}
              </div>
            ) : embedded && job.model ? (
              <div className="text-[10px] font-mono text-ink-subtle truncate">{job.model}</div>
            ) : null}

            {job.error ? (
              <div className={`rounded-opt-md ${chipSurface} p-3 space-y-1`}>
                <div className="text-[11px] font-mono text-status-danger">{job.error.code}</div>
                <p className="text-xs text-ink-primary leading-relaxed">{job.error.message}</p>
              </div>
            ) : null}

            {job.warning ? (
              <div className={`rounded-opt-md ${chipSurface} p-2.5 text-xs text-status-warning leading-relaxed`}>
                {job.warning}
              </div>
            ) : null}

            <div className="space-y-1">
              <div className="text-[11px] font-medium text-ink-muted">执行摘要</div>
              <p className="text-xs text-ink-primary leading-relaxed whitespace-pre-wrap">
                {job.summary || '暂无摘要输出，可切至「日志流」查看过程。'}
              </p>
            </div>

            {usage ? (
              <div className="grid grid-cols-2 sm:grid-cols-4 gap-2 pt-0.5">
                <div className={`rounded-opt-sm ${chipSurface} px-2.5 py-1.5`}>
                  <div className="text-[10px] text-ink-muted">输入</div>
                  <div className="text-xs font-medium text-ink-primary optical-tabular">
                    {formatTokens(usage.input_tokens)}
                  </div>
                </div>
                <div className={`rounded-opt-sm ${chipSurface} px-2.5 py-1.5`}>
                  <div className="text-[10px] text-ink-muted">输出</div>
                  <div className="text-xs font-medium text-ink-primary optical-tabular">
                    {formatTokens(usage.output_tokens)}
                  </div>
                </div>
                <div className={`rounded-opt-sm ${chipSurface} px-2.5 py-1.5`}>
                  <div className="text-[10px] text-ink-muted">思考</div>
                  <div className="text-xs font-medium text-ink-primary optical-tabular">
                    {formatTokens(usage.reasoning_tokens)}
                  </div>
                </div>
                <div className={`rounded-opt-sm ${chipSurface} px-2.5 py-1.5`}>
                  <div className="text-[10px] text-ink-muted">缓存命中</div>
                  <div className="text-xs font-medium text-accent-fg optical-tabular">
                    {formatTokens(usage.cache_read_tokens)}
                  </div>
                </div>
              </div>
            ) : null}

            {fileList.length > 0 ? (
              <div className="space-y-1.5 pt-0.5">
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
          <OpticalScrollArea
            meltSurface={meltSurface}
            className={`${codeHeight} transition-[height] duration-300`}
            viewportClassName={`${codeHeight} transition-[height] duration-300 px-3.5 py-2.5 font-mono text-[11px] text-ink-secondary leading-relaxed`}
          >
            {logText ? (
              <pre className="whitespace-pre-wrap break-all m-0">{logText}</pre>
            ) : (
              <div className="text-ink-muted py-6 text-center">
                {logLoading ? '正在加载日志流…' : '暂无日志输出'}
              </div>
            )}
          </OpticalScrollArea>
        ) : null}

        {activeTab === 'diff' ? (
          <div className="space-y-2 pb-2">
            {parsedDiff.files.length > 0 ? (
              <div
                ref={fileRailRef}
                onWheel={handleFileRailWheel}
                className="optical-scroll-viewport flex items-center gap-1.5 px-3 overflow-x-auto"
                aria-label="按文件筛选 Diff"
              >
                <button
                  type="button"
                  onClick={() => setSelectedFile('__all__')}
                  className={`rounded-full px-2.5 py-1 text-[11px] font-medium whitespace-nowrap shrink-0 cursor-pointer transition-colors inline-flex items-center gap-1.5 ${
                    selectedFile === '__all__' ? 'optical-btn-primary' : 'optical-btn-tonal'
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
                          : `${chipSurface} text-ink-secondary hover:bg-surface-hover hover:text-ink-primary`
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
                  {diffData?.truncated ? (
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

      {/* Unified single action bar when embedded inside minimal accordion card */}
      {embedded && hasFooterActions ? (
        <div className="flex items-center justify-end gap-1.5 px-3.5 py-2.5 border-t border-divider">
          {showDiscard ? (
            <button
              type="button"
              disabled={busy}
              onClick={() => onDiscard?.(job.job_id)}
              className="optical-btn-ghost rounded-full px-2.5 py-1 text-xs font-medium whitespace-nowrap cursor-pointer disabled:opacity-50"
            >
              丢弃
            </button>
          ) : null}
          {showStop ? (
            <button
              type="button"
              disabled={busy}
              onClick={() => onStop?.(job.job_id)}
              className="optical-btn-tonal rounded-full px-3 py-1 text-xs font-medium whitespace-nowrap cursor-pointer disabled:opacity-50"
            >
              停止
            </button>
          ) : null}
          {showApply ? (
            <button
              type="button"
              disabled={busy}
              onClick={() => onApply?.(job.job_id)}
              className="optical-btn-primary rounded-full px-3.5 py-1 text-xs font-medium whitespace-nowrap cursor-pointer disabled:opacity-50"
            >
              {applyLabel}
            </button>
          ) : null}
          {showUndo ? (
            <button
              type="button"
              disabled={busy}
              onClick={() => onUndo?.(job.job_id)}
              className="optical-btn-primary rounded-full px-3.5 py-1 text-xs font-medium whitespace-nowrap cursor-pointer disabled:opacity-50"
            >
              撤回
            </button>
          ) : null}
        </div>
      ) : null}
    </section>
  );
}
