import { useState } from 'react';
import { OpticalScrollArea } from '../optical/react/index';
import type { DiffResponse, JobRecord } from '../types';
import { copyTextSafe, formatTokens } from '../utils/format';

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
}

function renderDiffLine(line: string, idx: number) {
  let cls = 'text-ink-secondary';
  if (line.startsWith('+++') || line.startsWith('---')) {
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
}: LogDiffViewerProps) {
  const [copied, setCopied] = useState(false);

  const handleCopy = async () => {
    const payload =
      activeTab === 'logs'
        ? logText
        : activeTab === 'diff'
          ? diffData?.diff ?? ''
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

  if (!job) {
    return (
      <div className="rounded-opt-lg bg-surface-1 p-5 text-center space-y-1.5">
        <p className="text-xs font-medium text-ink-secondary">尚未选中任务</p>
        <p className="text-[11px] text-ink-muted">在上方选择一个后台任务查看摘要、实时日志与代码差异</p>
      </div>
    );
  }

  const changedCount = diffData?.changed_files?.length ?? job.changed_files?.length ?? 0;
  const usage = job.usage;

  return (
    <section className="rounded-opt-lg bg-surface-1 overflow-hidden">
      {/* Flat file-tab bar (strictly no pill-in-pill per Optical Lens AGENTS.md) */}
      <div className="flex items-center justify-between gap-2 px-3 pt-2 border-b border-divider">
        <div className="flex items-center gap-1 min-w-0 overflow-x-auto" role="tablist" aria-label="任务详情视图">
          <button
            type="button"
            role="tab"
            aria-selected={activeTab === 'summary'}
            data-active={activeTab === 'summary' ? 'true' : 'false'}
            onClick={() => onTabChange('summary')}
            className="optical-file-tab px-2.5 py-1.5 text-xs font-medium whitespace-nowrap cursor-pointer"
          >
            摘要
          </button>
          <button
            type="button"
            role="tab"
            aria-selected={activeTab === 'logs'}
            data-active={activeTab === 'logs' ? 'true' : 'false'}
            onClick={() => onTabChange('logs')}
            className="optical-file-tab px-2.5 py-1.5 text-xs font-medium whitespace-nowrap cursor-pointer"
          >
            日志流
          </button>
          <button
            type="button"
            role="tab"
            aria-selected={activeTab === 'diff'}
            data-active={activeTab === 'diff' ? 'true' : 'false'}
            onClick={() => onTabChange('diff')}
            className="optical-file-tab px-2.5 py-1.5 text-xs font-medium whitespace-nowrap cursor-pointer inline-flex items-center gap-1.5"
          >
            <span>变更 Diff</span>
            {changedCount > 0 ? (
              <span className="rounded-full bg-surface-2 px-1.5 py-0.5 text-[10px] text-ink-secondary optical-tabular">
                {changedCount}
              </span>
            ) : null}
          </button>
        </div>

        <div className="flex items-center gap-1 pb-1 shrink-0">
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

      {/* Tab Content */}
      {activeTab === 'summary' ? (
        <div className="p-3.5 space-y-3">
          {job.error ? (
            <div className="rounded-opt-md bg-surface-2 p-3 space-y-1">
              <div className="text-[11px] font-mono text-status-danger">{job.error.code}</div>
              <p className="text-xs text-ink-primary leading-relaxed">{job.error.message}</p>
            </div>
          ) : null}

          {job.warning ? (
            <div className="rounded-opt-md bg-surface-2 p-2.5 text-xs text-status-warning leading-relaxed">
              {job.warning}
            </div>
          ) : null}

          <div className="space-y-1">
            <div className="text-[11px] font-medium text-ink-muted">执行结果摘要</div>
            <p className="text-xs text-ink-primary leading-relaxed whitespace-pre-wrap">
              {job.summary || '任务尚无摘要输出（可切换至「日志流」查看原始过程）。'}
            </p>
          </div>

          {usage ? (
            <div className="grid grid-cols-2 sm:grid-cols-4 gap-2 pt-1">
              <div className="rounded-opt-sm bg-surface-2 px-2.5 py-2">
                <div className="text-[10px] text-ink-muted">输入 Token</div>
                <div className="text-xs font-medium text-ink-primary optical-tabular">
                  {formatTokens(usage.input_tokens)}
                </div>
              </div>
              <div className="rounded-opt-sm bg-surface-2 px-2.5 py-2">
                <div className="text-[10px] text-ink-muted">输出 Token</div>
                <div className="text-xs font-medium text-ink-primary optical-tabular">
                  {formatTokens(usage.output_tokens)}
                </div>
              </div>
              <div className="rounded-opt-sm bg-surface-2 px-2.5 py-2">
                <div className="text-[10px] text-ink-muted">思考 Token</div>
                <div className="text-xs font-medium text-ink-primary optical-tabular">
                  {formatTokens(usage.reasoning_tokens)}
                </div>
              </div>
              <div className="rounded-opt-sm bg-surface-2 px-2.5 py-2">
                <div className="text-[10px] text-ink-muted">缓存命中</div>
                <div className="text-xs font-medium text-accent-fg optical-tabular">
                  {formatTokens(usage.cache_read_tokens)}
                </div>
              </div>
            </div>
          ) : null}

          {(job.changed_files?.length ?? 0) > 0 ? (
            <div className="space-y-1.5 pt-1">
              <div className="text-[11px] font-medium text-ink-muted">变更文件</div>
              <div className="flex flex-wrap gap-1.5">
                {job.changed_files!.map((f) => (
                  <span
                    key={f}
                    className="rounded-opt-sm bg-surface-2 px-2 py-0.5 text-[11px] font-mono text-ink-secondary max-w-full truncate"
                    title={f}
                  >
                    {f}
                  </span>
                ))}
              </div>
            </div>
          ) : null}
        </div>
      ) : null}

      {activeTab === 'logs' ? (
        <OpticalScrollArea
          meltSurface="surface-1"
          className="h-64 sm:h-80"
          viewportClassName="h-64 sm:h-80 p-3 font-mono text-[11px] text-ink-secondary leading-relaxed"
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
        <OpticalScrollArea
          meltSurface="surface-1"
          className="h-64 sm:h-80"
          viewportClassName="h-64 sm:h-80 p-3 font-mono text-[11px]"
        >
          {diffLoading && !diffData ? (
            <div className="space-y-2 py-2">
              <div className="optical-shimmer h-3.5 w-2/3 rounded-opt-sm" />
              <div className="optical-shimmer h-3.5 w-full rounded-opt-sm" />
              <div className="optical-shimmer h-3.5 w-4/5 rounded-opt-sm" />
            </div>
          ) : diffData?.diff ? (
            <div>
              {diffData.truncated ? (
                <div className="mb-2 rounded-opt-sm bg-surface-2 px-2.5 py-1.5 text-[11px] text-status-warning font-sans">
                  差异内容较长，已截断展示。
                </div>
              ) : null}
              {diffData.diff.split('\n').map(renderDiffLine)}
            </div>
          ) : (
            <div className="text-ink-muted py-6 text-center font-sans text-xs">
              当前任务无工作树代码变更（只读模式或已丢弃/未修改文件）。
            </div>
          )}
        </OpticalScrollArea>
      ) : null}
    </section>
  );
}
