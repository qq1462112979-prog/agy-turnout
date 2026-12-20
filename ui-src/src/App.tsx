import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { turnoutApi, TurnoutApiError } from './api';
import { ConflictDialog, type ConflictDialogState } from './components/ConflictDialog';
import { JobListPanel } from './components/JobListPanel';
import { LogDiffViewer, type ViewerTab } from './components/LogDiffViewer';
import { SettingsDrawer } from './components/SettingsDrawer';
import {
  createToastStackController,
  type OpticalToastController,
  type OpticalToastType,
} from './optical/core/optical-engine';
import { OpticalSegmentedControl, useOpticalConfig } from './optical/react/index';
import type {
  DiffResponse,
  DispatchMode,
  SaveSettingsArgs,
  UiStateResponse,
  ViewMode,
} from './types';
import { formatTokens } from './utils/format';

const DISPATCH_OPTIONS = [
  { value: 'auto', label: '自动委派' },
  { value: 'manual', label: '手动确认' },
] as const;

const VIEW_OPTIONS = [
  { value: 'minimal', label: '精简' },
  { value: 'monitor', label: '监控' },
] as const;

export function App() {
  const { updateConfig } = useOpticalConfig();
  const [state, setState] = useState<UiStateResponse | null>(null);
  const [standalonePreview, setStandalonePreview] = useState(false);
  const [loading, setLoading] = useState(true);
  const [selectedJobId, setSelectedJobId] = useState<string | null>(null);
  const [viewerTab, setViewerTab] = useState<ViewerTab>('summary');
  const [settingsOpen, setSettingsOpen] = useState(false);

  const [logText, setLogText] = useState('');
  const [logOffset, setLogOffset] = useState(0);
  const [logLoading, setLogLoading] = useState(false);

  const [diffData, setDiffData] = useState<DiffResponse | null>(null);
  const [diffLoading, setDiffLoading] = useState(false);

  const [modelChoices, setModelChoices] = useState<Record<string, string[]>>({});
  const [modelsLoading, setModelsLoading] = useState(false);
  const [savingSettings, setSavingSettings] = useState(false);
  const [busyJobId, setBusyJobId] = useState<string | null>(null);

  const [conflictDialog, setConflictDialog] = useState<ConflictDialogState | null>(null);
  const [conflictBusy, setConflictBusy] = useState(false);

  const toastHostRef = useRef<HTMLDivElement | null>(null);
  const toastCtrlRef = useRef<OpticalToastController | null>(null);
  const selectedIdRef = useRef<string | null>(null);
  const userTouchedThemeRef = useRef(false);

  selectedIdRef.current = selectedJobId;

  useEffect(() => {
    const el = toastHostRef.current;
    if (!el) return;
    const ctrl = createToastStackController(el, {
      maxVisible: 3,
      defaultTtlMs: 3600,
      closeLabel: '关闭通知',
      regionLabel: '状态通知',
    });
    toastCtrlRef.current = ctrl;
    return () => {
      ctrl.destroy();
      toastCtrlRef.current = null;
    };
  }, []);

  const pushToast = useCallback(
    (type: OpticalToastType, title: string, description?: string) => {
      toastCtrlRef.current?.push({ type, title, description });
    },
    []
  );

  const refreshState = useCallback(
    async (overrideJobId?: string | null, silent = false) => {
      if (!silent) setLoading((prev) => prev);
      try {
        const targetId = overrideJobId !== undefined ? overrideJobId : selectedIdRef.current;
        const next = await turnoutApi.getState(targetId ?? undefined);
        setState(next);
        if (!targetId && next.selected?.job_id) {
          setSelectedJobId(next.selected.job_id);
        } else if (targetId && !next.jobs.some((j) => j.job_id === targetId)) {
          setSelectedJobId(next.jobs[0]?.job_id ?? null);
        }
      } catch (err) {
        if (!silent) {
          pushToast('error', '刷新状态失败', err instanceof Error ? err.message : String(err));
        }
      } finally {
        setLoading(false);
      }
    },
    [pushToast]
  );

  // Connect MCP Apps bridge & sync host theme
  useEffect(() => {
    let active = true;
    void (async () => {
      const info = await turnoutApi.connect({
        onHostTheme: (theme) => {
          if (!userTouchedThemeRef.current) {
            updateConfig({ theme: theme === 'light' ? 'white' : 'oled' });
          }
        },
        onToolResult: () => {
          void refreshState(undefined, true);
        },
      });
      if (!active) return;
      setStandalonePreview(info.standalone);
      await refreshState(undefined, false);
    })();
    return () => {
      active = false;
    };
  }, [refreshState, updateConfig]);

  const selectedJob = useMemo(() => {
    if (!state) return null;
    if (selectedJobId) {
      if (state.selected && state.selected.job_id === selectedJobId) {
        return state.selected;
      }
      return state.jobs.find((j) => j.job_id === selectedJobId) ?? state.selected;
    }
    return state.selected ?? state.jobs[0] ?? null;
  }, [state, selectedJobId]);

  const hasRunningJobs = useMemo(
    () => Boolean(state?.jobs.some((j) => j.status === 'running' || j.status === 'queued')),
    [state]
  );

  // Poll state only when jobs are active (zero-cost idle)
  useEffect(() => {
    if (!hasRunningJobs) return;
    const timer = window.setInterval(() => {
      void refreshState(undefined, true);
    }, 2500);
    return () => window.clearInterval(timer);
  }, [hasRunningJobs, refreshState]);

  const loadLogs = useCallback(
    async (jobId: string, reset: boolean) => {
      setLogLoading(true);
      try {
        const res = await turnoutApi.tailLog(jobId, reset ? 0 : logOffset);
        if (reset) {
          setLogText(res.chunk || '');
        } else if (res.chunk) {
          setLogText((prev) => prev + res.chunk);
        }
        setLogOffset(res.next_offset);
      } catch (err) {
        pushToast('error', '读取日志失败', err instanceof Error ? err.message : String(err));
      } finally {
        setLogLoading(false);
      }
    },
    [logOffset, pushToast]
  );

  const loadDiff = useCallback(
    async (jobId: string) => {
      setDiffLoading(true);
      try {
        const res = await turnoutApi.getDiff(jobId);
        setDiffData(res);
      } catch (err) {
        pushToast('error', '读取 Diff 失败', err instanceof Error ? err.message : String(err));
      } finally {
        setDiffLoading(false);
      }
    },
    [pushToast]
  );

  // Reset log & diff cache when switching selected job
  useEffect(() => {
    setLogText('');
    setLogOffset(0);
    setDiffData(null);
    if (!selectedJob?.job_id) return;
    if (viewerTab === 'logs') {
      void loadLogs(selectedJob.job_id, true);
    } else if (viewerTab === 'diff') {
      void loadDiff(selectedJob.job_id);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [selectedJob?.job_id]);

  // Load tab payload lazily on tab switch
  const handleTabChange = useCallback(
    (tab: ViewerTab) => {
      setViewerTab(tab);
      if (!selectedJob?.job_id) return;
      if (tab === 'logs' && logOffset === 0 && !logText) {
        void loadLogs(selectedJob.job_id, true);
      } else if (tab === 'diff' && !diffData) {
        void loadDiff(selectedJob.job_id);
      }
    },
    [diffData, loadDiff, loadLogs, logOffset, logText, selectedJob?.job_id]
  );

  // Incremental log streaming while viewing logs of a running job
  useEffect(() => {
    if (viewerTab !== 'logs' || !selectedJob) return;
    if (selectedJob.status !== 'running' && selectedJob.status !== 'queued') return;
    const timer = window.setInterval(() => {
      void loadLogs(selectedJob.job_id, false);
    }, 2000);
    return () => window.clearInterval(timer);
  }, [loadLogs, selectedJob, viewerTab]);

  const handleSetModes = useCallback(
    async (params: { dispatch_mode?: DispatchMode; view_mode?: ViewMode }) => {
      try {
        const res = await turnoutApi.setModes(params);
        setState((prev) =>
          prev
            ? { ...prev, dispatch_mode: res.dispatch_mode, view_mode: res.view_mode }
            : prev
        );
        pushToast('success', '模式已更新');
      } catch (err) {
        pushToast('error', '切换模式失败', err instanceof Error ? err.message : String(err));
      }
    },
    [pushToast]
  );

  const handleRefreshModels = useCallback(
    async (backend: string) => {
      setModelsLoading(true);
      try {
        const res = await turnoutApi.listModels(backend);
        setModelChoices((prev) => ({ ...prev, [backend]: res.models }));
        if (res.secrets) {
          setState((prev) => (prev ? { ...prev, secrets: res.secrets! } : prev));
        }
        pushToast(
          'success',
          `已刷新 ${backend} 模型`,
          res.models.length > 0 ? `发现 ${res.models.length} 个可用模型` : res.note ?? '无新增模型'
        );
      } catch (err) {
        pushToast('error', '刷新模型失败', err instanceof Error ? err.message : String(err));
      } finally {
        setModelsLoading(false);
      }
    },
    [pushToast]
  );

  const handleSaveSettings = useCallback(
    async (args: SaveSettingsArgs) => {
      setSavingSettings(true);
      try {
        await turnoutApi.saveSettings(args);
        await refreshState(undefined, true);
        if (args.clear_secret_key) {
          pushToast('info', '已清除本地密钥', args.clear_secret_key);
        } else if (args.secret_key) {
          pushToast('success', '已安全写入本地保险箱', args.secret_key);
        } else {
          pushToast('success', '后端设置已保存');
        }
      } catch (err) {
        pushToast('error', '保存设置失败', err instanceof Error ? err.message : String(err));
        throw err;
      } finally {
        setSavingSettings(false);
      }
    },
    [pushToast, refreshState]
  );

  const handleStopJob = useCallback(
    async (jobId: string) => {
      setBusyJobId(jobId);
      try {
        await turnoutApi.stopJob(jobId);
        pushToast('info', '已停止后台任务');
        await refreshState(jobId, true);
      } catch (err) {
        pushToast('error', '停止失败', err instanceof Error ? err.message : String(err));
      } finally {
        setBusyJobId(null);
      }
    },
    [pushToast, refreshState]
  );

  const handleApplyJob = useCallback(
    async (jobId: string, force = false) => {
      setBusyJobId(jobId);
      try {
        await turnoutApi.applyJob(jobId, force);
        setConflictDialog(null);
        pushToast('success', '已应用变更到主工作区', '已自动创建 SHA-256 快照支持随时撤销');
        await refreshState(jobId, true);
      } catch (err) {
        if (err instanceof TurnoutApiError && err.code.includes('CONFLICT') && !force) {
          setConflictDialog({
            action: 'apply',
            jobId,
            message: err.message,
            conflicts: err.conflicts ?? [],
          });
        } else {
          pushToast('error', '应用变更失败', err instanceof Error ? err.message : String(err));
        }
      } finally {
        setBusyJobId(null);
      }
    },
    [pushToast, refreshState]
  );

  const handleUndoJob = useCallback(
    async (jobId: string, force = false) => {
      setBusyJobId(jobId);
      try {
        await turnoutApi.undoJob(jobId, force);
        setConflictDialog(null);
        pushToast('success', '已撤销并恢复主工作区');
        await refreshState(jobId, true);
      } catch (err) {
        if (err instanceof TurnoutApiError && err.code.includes('CONFLICT') && !force) {
          setConflictDialog({
            action: 'undo',
            jobId,
            message: err.message,
            conflicts: err.conflicts ?? [],
          });
        } else {
          pushToast('error', '撤销失败', err instanceof Error ? err.message : String(err));
        }
      } finally {
        setBusyJobId(null);
      }
    },
    [pushToast, refreshState]
  );

  const handleDiscardJob = useCallback(
    async (jobId: string) => {
      setBusyJobId(jobId);
      try {
        await turnoutApi.discardJob(jobId);
        pushToast('info', '已丢弃工作树变更');
        await refreshState(jobId, true);
      } catch (err) {
        pushToast('error', '丢弃失败', err instanceof Error ? err.message : String(err));
      } finally {
        setBusyJobId(null);
      }
    },
    [pushToast, refreshState]
  );

  const handleConfirmForce = useCallback(async () => {
    if (!conflictDialog) return;
    setConflictBusy(true);
    try {
      if (conflictDialog.action === 'apply') {
        await handleApplyJob(conflictDialog.jobId, true);
      } else {
        await handleUndoJob(conflictDialog.jobId, true);
      }
    } finally {
      setConflictBusy(false);
    }
  }, [conflictDialog, handleApplyJob, handleUndoJob]);

  const readyBackends = useMemo(
    () => (state?.backends ?? []).filter((b) => b.enabled && b.available),
    [state]
  );

  const totalOffloadedTokens = useMemo(() => {
    if (!state?.jobs.length) return 0;
    return state.jobs.reduce((acc, job) => acc + (job.usage?.total_tokens ?? 0), 0);
  }, [state]);

  const activeBackendLabel = useMemo(() => {
    if (!readyBackends.length) return '未就绪';
    const def = state?.default_backend;
    const picked = readyBackends.find((b) => b.name === def) ?? readyBackends[0];
    return picked ? `${picked.name} · ${picked.models.cheap || '默认模型'}` : '未就绪';
  }, [readyBackends, state?.default_backend]);

  return (
    <div className="min-h-screen bg-canvas text-ink-primary">
      <div id="optical-viewport" className="min-h-screen flex flex-col">
        {/* Compact Sticky Optical Flat Nav (44px, narrow-pane safe) */}
        <header className="optical-flat-nav sticky top-0 z-50 px-3 sm:px-5 h-11 flex items-center justify-between gap-2">
          <div className="flex items-center gap-2 min-w-0">
            <span
              className={`w-2 h-2 rounded-full shrink-0 ${
                hasRunningJobs
                  ? 'bg-status-info'
                  : readyBackends.length > 0
                    ? 'bg-status-success'
                    : 'bg-status-warning'
              }`}
            />
            <span className="text-xs font-semibold tracking-tight text-ink-primary whitespace-nowrap">
              Turnout
            </span>
            <span className="hidden xs:inline text-[11px] font-mono text-ink-muted truncate">
              {standalonePreview ? '预览样板' : activeBackendLabel}
            </span>
          </div>

          <div className="flex items-center gap-1.5 shrink-0">
            <button
              type="button"
              onClick={() => void refreshState(undefined, false)}
              className="optical-btn-ghost rounded-full px-2.5 py-1 text-xs font-medium whitespace-nowrap cursor-pointer"
            >
              刷新
            </button>
            <button
              type="button"
              onClick={() => {
                userTouchedThemeRef.current = true;
                setSettingsOpen(true);
              }}
              className="optical-btn-tonal rounded-full px-3 py-1 text-xs font-medium whitespace-nowrap cursor-pointer"
            >
              配置
            </button>
          </div>
        </header>

        {/* Main Workspace */}
        <main className="flex-1 w-full max-w-7xl mx-auto p-3 sm:p-5 space-y-3 sm:space-y-4">
          {loading && !state ? (
            <div className="rounded-opt-lg bg-surface-1 p-4 space-y-2.5">
              <div className="optical-shimmer h-4 w-1/3 rounded-opt-sm" />
              <div className="optical-shimmer h-10 w-full rounded-opt-md" />
              <div className="optical-shimmer h-28 w-full rounded-opt-md" />
            </div>
          ) : state ? (
            <>
              {/* Control & Telemetry Strip */}
              <section className="optical-prism prism-hover rounded-opt-lg bg-surface-1 p-3 space-y-3">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="space-y-0.5 min-w-0">
                    <div className="text-[11px] font-mono uppercase tracking-wider text-ink-muted">
                      ZERO-TOKEN DELEGATION
                    </div>
                    <div className="text-xs text-ink-secondary truncate" title={activeBackendLabel}>
                      {activeBackendLabel}
                    </div>
                  </div>
                  <div className="flex items-center gap-3 shrink-0">
                    <div className="text-right">
                      <div className="text-[10px] text-ink-muted">任务数</div>
                      <div className="text-xs font-semibold text-ink-primary optical-tabular">
                        {state.jobs.length}
                      </div>
                    </div>
                    <div className="text-right">
                      <div className="text-[10px] text-ink-muted">外包 Token</div>
                      <div className="text-xs font-semibold text-accent-fg optical-tabular">
                        {formatTokens(totalOffloadedTokens)}
                      </div>
                    </div>
                  </div>
                </div>

                <div className="flex flex-wrap items-center gap-2 pt-2 border-t border-divider">
                  <OpticalSegmentedControl
                    ariaLabel="委派模式"
                    options={DISPATCH_OPTIONS}
                    value={state.dispatch_mode}
                    onChange={(v) => void handleSetModes({ dispatch_mode: v })}
                  />
                  <OpticalSegmentedControl
                    ariaLabel="面板视图"
                    options={VIEW_OPTIONS}
                    value={state.view_mode}
                    onChange={(v) => void handleSetModes({ view_mode: v })}
                  />
                </div>
              </section>

              {/* Responsive Layout: stacked in narrow aux_pane, 2-col in wide view */}
              <div
                className={
                  state.view_mode === 'monitor'
                    ? 'grid grid-cols-1 lg:grid-cols-12 gap-3 sm:gap-4 items-start'
                    : 'space-y-3'
                }
              >
                <div className={state.view_mode === 'monitor' ? 'lg:col-span-5 space-y-2' : 'space-y-2'}>
                  <div className="flex items-center justify-between px-0.5">
                    <h2 className="text-xs font-medium text-ink-muted">
                      后台任务队列（<span className="optical-tabular">{state.jobs.length}</span>）
                    </h2>
                    {hasRunningJobs ? (
                      <span className="inline-flex items-center gap-1.5 text-[11px] text-status-info">
                        <span className="w-1.5 h-1.5 rounded-full bg-status-info" />
                        实时轮询中
                      </span>
                    ) : null}
                  </div>
                  <JobListPanel
                    jobs={state.view_mode === 'minimal' ? state.jobs.slice(0, 5) : state.jobs}
                    selectedJobId={selectedJob?.job_id ?? null}
                    busyJobId={busyJobId}
                    onSelect={(id) => {
                      setSelectedJobId(id);
                      void refreshState(id, true);
                    }}
                    onStop={(id) => void handleStopJob(id)}
                    onApply={(id) => void handleApplyJob(id, false)}
                    onUndo={(id) => void handleUndoJob(id, false)}
                    onDiscard={(id) => void handleDiscardJob(id)}
                  />
                </div>

                {state.view_mode === 'monitor' || selectedJob ? (
                  <div className={state.view_mode === 'monitor' ? 'lg:col-span-7' : ''}>
                    <LogDiffViewer
                      job={selectedJob}
                      activeTab={viewerTab}
                      onTabChange={handleTabChange}
                      logText={logText}
                      logLoading={logLoading}
                      diffData={diffData}
                      diffLoading={diffLoading}
                      onRefreshLogs={() => {
                        if (selectedJob) void loadLogs(selectedJob.job_id, false);
                      }}
                      onRefreshDiff={() => {
                        if (selectedJob) void loadDiff(selectedJob.job_id);
                      }}
                      onToast={pushToast}
                    />
                  </div>
                ) : null}
              </div>
            </>
          ) : null}
        </main>
      </div>

      {/* Slide-over Settings & 4D Optical Theme Drawer */}
      <SettingsDrawer
        open={settingsOpen}
        onClose={() => setSettingsOpen(false)}
        dispatchMode={state?.dispatch_mode ?? 'auto'}
        viewMode={state?.view_mode ?? 'minimal'}
        defaultBackend={state?.default_backend ?? 'auto'}
        backends={state?.backends ?? []}
        secrets={state?.secrets ?? {}}
        adapterSchemas={state?.adapter_schemas ?? {}}
        secretSpecs={state?.secret_specs ?? []}
        modelChoices={modelChoices}
        modelsLoading={modelsLoading}
        saving={savingSettings}
        onSetModes={(p) => void handleSetModes(p)}
        onRefreshModels={(b) => void handleRefreshModels(b)}
        onSaveSettings={handleSaveSettings}
      />

      {/* Conflict Confirmation Glass Dialog */}
      <ConflictDialog
        dialog={conflictDialog}
        busy={conflictBusy}
        onCancel={() => setConflictDialog(null)}
        onConfirmForce={() => void handleConfirmForce()}
      />

      {/* Incremental Toast Stack (kept outside #optical-viewport for zero Backdrop Root snap) */}
      <div ref={toastHostRef} className="optical-toast-stack" />
    </div>
  );
}
