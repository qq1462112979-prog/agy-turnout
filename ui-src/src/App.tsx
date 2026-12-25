import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { turnoutApi, type HostSurface } from './api';
import { ConflictDialog } from './components/ConflictDialog';
import { InlineJobCard } from './components/InlineJobCard';
import { JobListPanel } from './components/JobListPanel';
import { LogDiffViewer } from './components/LogDiffViewer';
import { MonitorView, partitionMonitorJobs } from './components/MonitorView';
import { SettingsDrawer } from './components/SettingsDrawer';
import { TurnoutLogo } from './components/TurnoutLogo';
import { useJobActions } from './hooks/useJobActions';
import { useJobDetails } from './hooks/useJobDetails';
import {
  createToastStackController,
  type OpticalToastController,
  type OpticalToastType,
} from './optical/core/optical-engine';
import {
  OpticalCollapse,
  OpticalSegmentedControl,
  OpticalSelect,
  useOpticalConfig,
} from './optical/react/index';
import type {
  ConversationSummary,
  JobRecord,
  UiStateResponse,
  WorkspaceSummary,
} from './types';
import {
  formatTokens,
  getJobCacheReadTokens,
  getJobNonCacheTokens,
} from './utils/format';
import {
  APPLY_POLICY_LABELS,
  DISPATCH_MODE_LABELS,
  SCOPE_OPTIONS,
  SCOPE_PICKER_WIDTH_CLASS,
  VIEW_OPTIONS,
  buildConversationOptions,
  buildWorkspaceOptions,
  findConversationRoot,
  normalizePathKey,
  repoBaseName,
  shortConvId,
  type JobScope,
} from './utils/scope';

const PAGE_STEP = 10;

export function App() {
  const { updateConfig } = useOpticalConfig();
  const [state, setState] = useState<UiStateResponse | null>(null);
  const [standalonePreview, setStandalonePreview] = useState(false);
  const [loading, setLoading] = useState(true);
  const [hostError, setHostError] = useState<string | null>(null);
  const [selectedJobId, setSelectedJobId] = useState<string | null>(null);
  const [monitorPinnedJobId, setMonitorPinnedJobId] = useState<string | null>(null);
  const [expandedJobId, setExpandedJobId] = useState<string | null>(null);
  const [inlineJobId, setInlineJobId] = useState<string | null>(null);
  const [inlineExpandedToFull, setInlineExpandedToFull] = useState(false);
  const [visibleEntryCount, setVisibleEntryCount] = useState(PAGE_STEP);
  const [settingsOpen, setSettingsOpen] = useState(false);
  const [boundConvId, setBoundConvId] = useState<string | null>(null);
  const [boundRepoRoot, setBoundRepoRoot] = useState<string | null>(null);
  const [selectedConvId, setSelectedConvId] = useState<string | null>(null);
  const [selectedRepoRoot, setSelectedRepoRoot] = useState<string | null>(null);
  const [jobScope, setJobScope] = useState<JobScope>('all');

  const [nowMs, setNowMs] = useState<number>(() => Date.now());

  const toastHostRef = useRef<HTMLDivElement | null>(null);
  const toastCtrlRef = useRef<OpticalToastController | null>(null);
  const selectedIdRef = useRef<string | null>(null);
  const inlineJobIdRef = useRef<string | null>(null);
  const surfaceModeRef = useRef<HostSurface>('unknown');
  const userForcedFullPanelRef = useRef(false);
  const userTouchedThemeRef = useRef(false);
  const userTouchedScopeRef = useRef(false);
  const knownJobIdsRef = useRef<Set<string>>(new Set());
  const boundConvIdRef = useRef<string | null>(null);
  const boundRepoRootRef = useRef<string | null>(null);
  const selectedConvIdRef = useRef<string | null>(null);
  const selectedRepoRootRef = useRef<string | null>(null);
  const jobScopeRef = useRef<JobScope>('all');
  const serverOffsetMsRef = useRef(0);
  const stateSeqRef = useRef(0);

  selectedIdRef.current = selectedJobId;
  inlineJobIdRef.current = inlineJobId;
  boundConvIdRef.current = boundConvId;
  boundRepoRootRef.current = boundRepoRoot;
  selectedConvIdRef.current = selectedConvId;
  selectedRepoRootRef.current = selectedRepoRoot;
  jobScopeRef.current = jobScope;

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
    [],
  );

  const refreshState = useCallback(
    async (overrideJobId?: string | null, silent = false) => {
      const seq = ++stateSeqRef.current;
      if (!silent) setLoading((prev) => prev);
      try {
        const targetId = overrideJobId !== undefined ? overrideJobId : selectedIdRef.current;
        const next = await turnoutApi.getState(targetId ?? undefined, selectedConvIdRef.current);
        if (seq !== stateSeqRef.current) return;
        setHostError(null);
        const nextJobs = Array.isArray(next.jobs) ? next.jobs : [];
        const prevKnown = knownJobIdsRef.current;
        const freshRunning =
          prevKnown.size > 0
            ? nextJobs.find((j) => j.status === 'running' && !prevKnown.has(j.job_id))
            : undefined;
        knownJobIdsRef.current = new Set(nextJobs.map((j) => j.job_id));

        const lockedInlineId = userForcedFullPanelRef.current ? null : inlineJobIdRef.current;
        if (!lockedInlineId && surfaceModeRef.current === 'unknown') {
          surfaceModeRef.current = 'panel';
        }
        if (
          typeof next.server_now === 'number' &&
          Number.isFinite(next.server_now) &&
          next.server_now > 0
        ) {
          serverOffsetMsRef.current = next.server_now * 1000 - Date.now();
        }
        setState({ ...next, jobs: nextJobs });
        const hostCidRaw =
          typeof next.host_conversation_id === 'string' ? next.host_conversation_id.trim() : '';
        const hostCid = hostCidRaw || null;
        if (hostCid && hostCid !== boundConvIdRef.current) {
          boundConvIdRef.current = hostCid;
          setBoundConvId(hostCid);
          selectedConvIdRef.current = null;
          setSelectedConvId(null);
          selectedRepoRootRef.current = null;
          setSelectedRepoRoot(null);
          boundRepoRootRef.current = null;
          setBoundRepoRoot(null);
          if (!userTouchedScopeRef.current) {
            jobScopeRef.current = 'conversation';
            setJobScope('conversation');
          }
        }

        const nextConversations = buildConversationOptions(next.conversations, nextJobs);
        const nextActiveConvId = selectedConvIdRef.current || boundConvIdRef.current || null;
        const nextActiveRepoRoot =
          typeof next.active_repo_root === 'string' && next.active_repo_root.trim()
            ? next.active_repo_root
            : null;
        const nextEffectiveRepoRoot =
          selectedRepoRootRef.current ||
          findConversationRoot(nextConversations, nextActiveConvId) ||
          nextActiveRepoRoot ||
          boundRepoRootRef.current ||
          null;
        const activeScope = jobScopeRef.current;
        const activeRepoKey = nextEffectiveRepoRoot
          ? normalizePathKey(nextEffectiveRepoRoot)
          : '';
        const isInActiveScope = (job: JobRecord): boolean => {
          if (activeScope === 'conversation') {
            return Boolean(nextActiveConvId) && job.conversation_id === nextActiveConvId;
          }
          if (activeScope === 'workspace') {
            if (!activeRepoKey) return false;
            return normalizePathKey(job.repo_root || job.cwd) === activeRepoKey;
          }
          return true;
        };
        const scopedNextJobs = nextJobs.filter(isInActiveScope);

        if (lockedInlineId) {
          setSelectedJobId(lockedInlineId);
        } else if (freshRunning && isInActiveScope(freshRunning)) {
          setSelectedJobId(freshRunning.job_id);
          setExpandedJobId(freshRunning.job_id);
        } else if (
          !targetId &&
          next.selected?.job_id &&
          isInActiveScope(next.selected)
        ) {
          setSelectedJobId(next.selected.job_id);
          setExpandedJobId((prev) => prev ?? next.selected?.job_id ?? null);
        } else if (targetId && !scopedNextJobs.some((j) => j.job_id === targetId)) {
          const fallbackId = scopedNextJobs[0]?.job_id ?? null;
          setSelectedJobId(fallbackId);
          setExpandedJobId(fallbackId);
        }
      } catch (err) {
        if (seq !== stateSeqRef.current) return;
        const msg = err instanceof Error ? err.message : String(err);
        setHostError(msg);
        if (!silent) {
          pushToast('error', '刷新状态失败', msg);
        }
      } finally {
        if (seq === stateSeqRef.current) setLoading(false);
      }
    },
    [pushToast],
  );

  const {
    busyAction,
    conflict,
    setConflict,
    conflictBusy,
    modelChoicesByBackend,
    loadingModelsByBackend,
    savingSettings,
    handleSetModes,
    handleRefreshModels,
    handleSaveSettings,
    handleStopJob,
    handleApplyJob,
    handleUndoJob,
    handleDiscardJob,
    handleConfirmForce,
  } = useJobActions({
    pushToast,
    refreshState,
    setState,
    state,
  });

  const enterFullPanel = useCallback((focusJobId?: string | null) => {
    userForcedFullPanelRef.current = true;
    surfaceModeRef.current = 'panel';
    inlineJobIdRef.current = null;
    setInlineJobId(null);
    setInlineExpandedToFull(true);
    if (focusJobId) {
      setSelectedJobId(focusJobId);
      setExpandedJobId(focusJobId);
    }
  }, []);

  // Connect MCP Apps bridge & sync host theme
  const applySurface = useCallback((surface: HostSurface) => {
    if (surface === 'panel') {
      surfaceModeRef.current = 'panel';
      inlineJobIdRef.current = null;
      setInlineJobId(null);
    } else if (
      surface === 'inline' &&
      !userForcedFullPanelRef.current &&
      surfaceModeRef.current === 'unknown'
    ) {
      surfaceModeRef.current = 'inline';
    }
  }, []);

  const bootstrapHost = useCallback(
    async (isStillActive?: () => boolean) => {
      setLoading(true);
      setHostError(null);
      try {
      const info = await turnoutApi.connect({
        onHostTheme: (theme) => {
          if (!userTouchedThemeRef.current) {
            updateConfig({ theme: theme === 'light' ? 'white' : 'oled' });
          }
        },
        onHostSurface: (surface) => {
          applySurface(surface);
        },
        onToolInput: (args, surface) => {
          if (
            !boundConvIdRef.current &&
            typeof args.conversation_id === 'string' &&
            args.conversation_id.trim()
          ) {
            const cid = args.conversation_id.trim();
            boundConvIdRef.current = cid;
            setBoundConvId(cid);
            if (!userTouchedScopeRef.current) {
              jobScopeRef.current = 'conversation';
              setJobScope('conversation');
            }
          }
          if (typeof args.cwd === 'string' && args.cwd.trim()) {
            const cwd = args.cwd.trim();
            boundRepoRootRef.current = cwd;
            setBoundRepoRoot(cwd);
          }
          applySurface(surface);
          const hasJobId = typeof args.job_id === 'string' && Boolean(args.job_id.trim());
          const hasPrompt = typeof args.prompt === 'string' && Boolean(args.prompt.trim());
          if (!hasJobId && !hasPrompt) {
            if (surfaceModeRef.current === 'panel') {
              inlineJobIdRef.current = null;
              setInlineJobId(null);
            }
          }
          if (hasJobId) {
            const jid = (args.job_id as string).trim();
            if (!userForcedFullPanelRef.current && surfaceModeRef.current === 'inline') {
              setInlineJobId(jid);
            } else {
              setExpandedJobId(jid);
            }
            setSelectedJobId(jid);
            void refreshState(jid, true);
          }
        },
        onToolResult: (structured, surface) => {
          if (!boundConvIdRef.current) {
            const cid =
              (typeof structured.conversation_id === 'string' &&
                structured.conversation_id.trim()) ||
              (typeof structured.active_conversation_id === 'string' &&
                structured.active_conversation_id.trim()) ||
              null;
            if (cid) {
              boundConvIdRef.current = cid;
              setBoundConvId(cid);
              if (!userTouchedScopeRef.current) {
                jobScopeRef.current = 'conversation';
                setJobScope('conversation');
              }
            }
          }
          const rr =
            (typeof structured.repo_root === 'string' && structured.repo_root.trim()) ||
            (typeof structured.cwd === 'string' && structured.cwd.trim()) ||
            null;
          if (rr) {
            boundRepoRootRef.current = rr;
            setBoundRepoRoot(rr);
          }
          applySurface(surface);
          if (Array.isArray(structured.jobs)) {
            if (surfaceModeRef.current === 'panel') {
              inlineJobIdRef.current = null;
              setInlineJobId(null);
            }
            void refreshState(undefined, true);
            return;
          }
          if (typeof structured.job_id === 'string' && structured.job_id.trim()) {
            const jid = structured.job_id.trim();
            if (!userForcedFullPanelRef.current && surfaceModeRef.current === 'inline') {
              setInlineJobId(jid);
            } else {
              setExpandedJobId(jid);
            }
            setSelectedJobId(jid);
            void refreshState(jid, true);
            return;
          }
          void refreshState(undefined, true);
        },
      });
      if (isStillActive && !isStillActive()) return;
      if (info.standalone || info.surface === 'panel') {
        surfaceModeRef.current = 'panel';
        inlineJobIdRef.current = null;
        setInlineJobId(null);
      } else if (
        info.surface === 'inline' &&
        !userForcedFullPanelRef.current &&
        surfaceModeRef.current === 'unknown'
      ) {
        surfaceModeRef.current = 'inline';
      }
      setStandalonePreview(info.standalone);
      await refreshState(undefined, false);
      } catch (err) {
        if (isStillActive && !isStillActive()) return;
        setHostError(err instanceof Error ? err.message : String(err));
        setLoading(false);
      }
    },
    [applySurface, refreshState, updateConfig],
  );

  useEffect(() => {
    let active = true;
    void bootstrapHost(() => active);
    return () => {
      active = false;
    };
  }, [bootstrapHost]);

  const handleRetryConnect = useCallback(() => {
    setHostError(null);
    void bootstrapHost();
  }, [bootstrapHost]);

  const conversationOptions = useMemo<ConversationSummary[]>(
    () => buildConversationOptions(state?.conversations, state?.jobs),
    [state?.conversations, state?.jobs],
  );

  const workspaceOptions = useMemo<WorkspaceSummary[]>(
    () => buildWorkspaceOptions(state?.workspaces, state?.jobs, conversationOptions),
    [state?.workspaces, state?.jobs, conversationOptions],
  );

  const effectiveConvId = selectedConvId || boundConvId || null;
  const effectiveRepoRoot =
    selectedRepoRoot ||
    findConversationRoot(conversationOptions, effectiveConvId) ||
    state?.active_repo_root ||
    boundRepoRoot ||
    null;

  const scopedJobs = useMemo(() => {
    const allJobs = state?.jobs ?? [];
    if (jobScope === 'conversation') {
      if (!effectiveConvId) return [];
      return allJobs.filter((j) => j.conversation_id === effectiveConvId);
    }
    if (jobScope === 'workspace') {
      if (!effectiveRepoRoot) return [];
      const targetKey = normalizePathKey(effectiveRepoRoot);
      if (!targetKey) return [];
      return allJobs.filter((j) => normalizePathKey(j.repo_root || j.cwd) === targetKey);
    }
    return allJobs;
  }, [state?.jobs, jobScope, effectiveConvId, effectiveRepoRoot]);

  useEffect(() => {
    setVisibleEntryCount(PAGE_STEP);
  }, [jobScope, selectedConvId, selectedRepoRoot, boundConvId]);

  const selectedJob = useMemo(() => {
    if (!state) return null;
    if (selectedJobId) {
      const inScoped = scopedJobs.some((j) => j.job_id === selectedJobId);
      if (inScoped) {
        if (state.selected && state.selected.job_id === selectedJobId) {
          return state.selected;
        }
        return scopedJobs.find((j) => j.job_id === selectedJobId) ?? null;
      }
      if (!inlineJobId) {
        return scopedJobs[0] ?? null;
      }
      if (state.selected && state.selected.job_id === selectedJobId) {
        return state.selected;
      }
      return (state.jobs ?? []).find((j) => j.job_id === selectedJobId) ?? state.selected;
    }
    if (!inlineJobId) {
      if (state.selected && scopedJobs.some((j) => j.job_id === state.selected?.job_id)) {
        return state.selected;
      }
      return scopedJobs[0] ?? null;
    }
    return state.selected ?? (state.jobs ?? [])[0] ?? null;
  }, [state, selectedJobId, scopedJobs, inlineJobId]);

  const monitorPartition = useMemo(
    () => partitionMonitorJobs(scopedJobs),
    [scopedJobs],
  );

  const monitorVisibleJobIdSet = useMemo(
    () => new Set<string>(Array.from(monitorPartition.visibleJobIds)),
    [monitorPartition.visibleJobIds],
  );

  const monitorSelectedJob = useMemo(() => {
    if (!state) return null;
    const pinnedVisible =
      monitorPinnedJobId && monitorVisibleJobIdSet.has(monitorPinnedJobId)
        ? monitorPinnedJobId
        : null;
    const targetId = pinnedVisible ?? monitorPartition.defaultFocusJobId;
    if (!targetId) return null;
    if (state.selected && state.selected.job_id === targetId) {
      return state.selected;
    }
    return scopedJobs.find((j) => j.job_id === targetId) ?? null;
  }, [state, monitorPinnedJobId, monitorVisibleJobIdSet, monitorPartition, scopedJobs]);

  const inlineJob = useMemo(() => {
    if (!inlineJobId || !state) return null;
    if (state.selected && state.selected.job_id === inlineJobId) {
      return state.selected;
    }
    return (state.jobs ?? []).find((j) => j.job_id === inlineJobId) ?? null;
  }, [inlineJobId, state]);

  const isInlineMode = Boolean(inlineJobId && !inlineExpandedToFull);

  const activeInspectedJob = isInlineMode
    ? inlineJob
    : state?.view_mode === 'monitor'
      ? monitorSelectedJob
      : selectedJob;

  useEffect(() => {
    if (!monitorPinnedJobId) return;
    if (!monitorVisibleJobIdSet.has(monitorPinnedJobId)) {
      setMonitorPinnedJobId(null);
    }
  }, [monitorPinnedJobId, monitorVisibleJobIdSet]);

  useEffect(() => {
    if (isInlineMode) return;
    if (state?.view_mode !== 'monitor' || !monitorSelectedJob) return;
    const jid = monitorSelectedJob.job_id;
    if (selectedJobId !== jid) {
      setSelectedJobId(jid);
    }
    if (state.selected?.job_id !== jid) {
      void refreshState(jid, true);
    }
  }, [
    isInlineMode,
    state?.view_mode,
    state?.selected?.job_id,
    monitorSelectedJob?.job_id,
    selectedJobId,
    refreshState,
  ]);

  const activeLogJobId = inlineJobId ?? activeInspectedJob?.job_id ?? selectedJobId;

  useEffect(() => {
    if (!state || !selectedJobId) return;
    const allJobs = state.jobs ?? [];
    const inAll = allJobs.some((j) => j.job_id === selectedJobId);
    const inScope = scopedJobs.some((j) => j.job_id === selectedJobId);
    if (inAll && !inScope && !inlineJobId) {
      setSelectedJobId(null);
      setExpandedJobId((prev) =>
        prev && !scopedJobs.some((j) => j.job_id === prev) ? null : prev,
      );
    }
  }, [state, selectedJobId, scopedJobs, inlineJobId]);

  const hasRunningJobs = useMemo(
    () => Boolean((state?.jobs ?? []).some((j) => j.status === 'running')),
    [state],
  );

  const hasLiveJobs = useMemo(() => {
    if (!state) return false;
    if (state.selected?.status === 'running') {
      return true;
    }
    return (state.jobs ?? []).some((j) => j.status === 'running');
  }, [state]);

  const runningCount = useMemo(
    () => (state?.jobs ?? []).filter((j) => j.status === 'running').length,
    [state?.jobs],
  );

  // Shared 1s elapsed clock: only ticks while visible AND at least one job is running.
  useEffect(() => {
    if (!hasLiveJobs) return;
    let timer: number | null = null;
    const stop = () => {
      if (timer !== null) {
        window.clearInterval(timer);
        timer = null;
      }
    };
    const start = () => {
      if (timer !== null) return;
      setNowMs(Date.now() + serverOffsetMsRef.current);
      timer = window.setInterval(() => {
        setNowMs(Date.now() + serverOffsetMsRef.current);
      }, 1000);
    };
    const sync = () => {
      if (document.visibilityState === 'visible') {
        start();
      } else {
        stop();
      }
    };
    sync();
    document.addEventListener('visibilitychange', sync);
    return () => {
      stop();
      document.removeEventListener('visibilitychange', sync);
    };
  }, [hasLiveJobs]);

  // Visibility-aware zero-token background polling:
  // - 1.8s while running/queued; 4.0s while visible & idle; paused when hidden
  useEffect(() => {
    const intervalMs = hasRunningJobs ? 1800 : 4000;
    const poll = () => {
      if (document.visibilityState === 'hidden') return;
      void refreshState(undefined, true);
    };
    const timer = window.setInterval(poll, intervalMs);
    const onWake = () => {
      if (document.visibilityState !== 'hidden') {
        void refreshState(undefined, true);
      }
    };
    document.addEventListener('visibilitychange', onWake);
    window.addEventListener('focus', onWake);
    return () => {
      window.clearInterval(timer);
      document.removeEventListener('visibilitychange', onWake);
      window.removeEventListener('focus', onWake);
    };
  }, [hasRunningJobs, refreshState]);

  const {
    viewerTab,
    handleTabChange,
    logsByJob,
    logLoadingId,
    diffsByJob,
    diffLoadingId,
    summaryLoading,
    handleRefreshSummary,
    loadLogs,
    loadDiff,
  } = useJobDetails({
    activeInspectedJob,
    activeLogJobId,
    isInlineMode,
    monitorSelectedJob,
    pinMonitorJob: setMonitorPinnedJobId,
    pushToast,
    refreshState,
    viewMode: state?.view_mode,
  });

  const readyBackends = useMemo(
    () => (state?.backends ?? []).filter((b) => b.enabled && b.available),
    [state],
  );

  const tokenStats = useMemo(() => {
    let nonCacheTokens = 0;
    let cacheReadTokens = 0;
    let roCount = 0;
    let roTokens = 0;
    let rwCount = 0;
    let rwTokens = 0;
    for (const job of scopedJobs) {
      const nonCache = getJobNonCacheTokens(job.usage);
      nonCacheTokens += nonCache;
      cacheReadTokens += getJobCacheReadTokens(job.usage);
      if (job.mode === 'ro') {
        roCount += 1;
        roTokens += nonCache;
      } else if (job.mode === 'rw') {
        rwCount += 1;
        rwTokens += nonCache;
      }
    }
    const roPct = nonCacheTokens > 0 ? Math.round((roTokens / nonCacheTokens) * 100) : 0;
    const rwPct = nonCacheTokens > 0 ? Math.round((rwTokens / nonCacheTokens) * 100) : 0;
    return { nonCacheTokens, cacheReadTokens, roCount, roTokens, roPct, rwCount, rwTokens, rwPct };
  }, [scopedJobs]);

  const cacheHitPct = useMemo(() => {
    const total = tokenStats.nonCacheTokens + tokenStats.cacheReadTokens;
    if (tokenStats.cacheReadTokens <= 0 || total <= 0) return '0.0';
    return ((tokenStats.cacheReadTokens / total) * 100).toFixed(1);
  }, [tokenStats]);

  const tokenTitle = useMemo(() => {
    const lines = [
      `非缓存 Token（输入+输出+思考）: ${formatTokens(tokenStats.nonCacheTokens)}`,
      `缓存读: ${formatTokens(tokenStats.cacheReadTokens)}`,
      `总吞吐（与宿主监控同口径）: ${formatTokens(tokenStats.nonCacheTokens + tokenStats.cacheReadTokens)}`,
    ];
    if (scopedJobs.length > 0) {
      lines.push(
        `探索 ro (${tokenStats.roCount}): ${formatTokens(tokenStats.roTokens)} (${tokenStats.roPct}%)`,
        `编码 rw (${tokenStats.rwCount}): ${formatTokens(tokenStats.rwTokens)} (${tokenStats.rwPct}%)`,
      );
    }
    return lines.join('\n');
  }, [scopedJobs.length, tokenStats]);

  const visibleJobs = useMemo(
    () => scopedJobs.slice(0, visibleEntryCount),
    [scopedJobs, visibleEntryCount],
  );

  const showConvPicker = jobScope === 'conversation' && conversationOptions.length > 0;
  const showWorkspacePicker = jobScope === 'workspace' && workspaceOptions.length > 0;
  const convSelectOptions = useMemo(
    () =>
      conversationOptions.map((c) => {
        const name =
          c.title?.trim() ||
          repoBaseName(c.repo_root || c.workspace_root) ||
          shortConvId(c.conversation_id);
        return {
          value: c.conversation_id,
          label: `${name} (${c.count})`,
        };
      }),
    [conversationOptions],
  );
  const workspaceSelectOptions = useMemo(
    () =>
      workspaceOptions.map((w) => ({
        value: w.repo_root,
        label: `${w.name} (${w.count})`,
      })),
    [workspaceOptions],
  );
  const selectedWorkspaceValue = useMemo(() => {
    if (!effectiveRepoRoot) return '';
    const targetKey = normalizePathKey(effectiveRepoRoot);
    const match = workspaceOptions.find((w) => normalizePathKey(w.repo_root) === targetKey);
    return match ? match.repo_root : effectiveRepoRoot;
  }, [effectiveRepoRoot, workspaceOptions]);
  const emptyMessage =
    jobScope === 'conversation'
      ? effectiveConvId
        ? '当前对话暂无后台任务'
        : '当前视图未绑定会话，请选择对话或切换至「全部」'
      : jobScope === 'workspace'
        ? effectiveRepoRoot
          ? '当前项目暂无后台任务'
          : '当前对话暂未关联项目目录，请选择项目或切换至「全部」'
        : undefined;

  const scopeFilterBar = (title: string) => (
    <div className="flex flex-wrap items-center justify-between gap-2 px-1">
      <div className="text-[11px] font-mono uppercase tracking-wider text-ink-subtle">
        {title} · <span className="optical-tabular">{visibleJobs.length}</span> /{' '}
        <span className="optical-tabular">{scopedJobs.length}</span>
      </div>
      <div className="flex items-center">
        <OpticalSegmentedControl
          ariaLabel="任务作用域"
          options={SCOPE_OPTIONS}
          value={jobScope}
          onChange={(value) => {
            userTouchedScopeRef.current = true;
            jobScopeRef.current = value;
            setJobScope(value);
          }}
          tabClassName="px-2 py-0.5 text-[10px]"
        />
        <div
          ref={(el) => {
            if (el) el.inert = !showConvPicker;
          }}
          className="optical-collapse-x"
          data-open={showConvPicker ? 'true' : 'false'}
          aria-hidden={!showConvPicker}
        >
          <div className="optical-collapse-x-inner">
            <div className="pl-1.5">
              <OpticalSelect
                ariaLabel="选择对话"
                variant="pill"
                size="xs"
                align="right"
                minMenuWidth={240}
                placeholder="选择对话"
                disabled={!showConvPicker}
                options={convSelectOptions}
                value={effectiveConvId ?? ''}
                triggerClassName={`${SCOPE_PICKER_WIDTH_CLASS} py-1 px-2.5 text-ink-secondary hover:text-ink-primary`}
                onChange={(nextConvId) => {
                  const resolved =
                    !nextConvId || nextConvId === boundConvId ? null : nextConvId;
                  selectedConvIdRef.current = resolved;
                  setSelectedConvId(resolved);
                  selectedRepoRootRef.current = null;
                  setSelectedRepoRoot(null);
                  void refreshState(undefined, true);
                }}
              />
            </div>
          </div>
        </div>
        <div
          ref={(el) => {
            if (el) el.inert = !showWorkspacePicker;
          }}
          className="optical-collapse-x"
          data-open={showWorkspacePicker ? 'true' : 'false'}
          aria-hidden={!showWorkspacePicker}
        >
          <div className="optical-collapse-x-inner">
            <div className="pl-1.5">
              <OpticalSelect
                ariaLabel="选择项目"
                variant="pill"
                size="xs"
                align="right"
                minMenuWidth={240}
                placeholder="选择项目"
                disabled={!showWorkspacePicker}
                options={workspaceSelectOptions}
                value={selectedWorkspaceValue}
                triggerClassName={`${SCOPE_PICKER_WIDTH_CLASS} py-1 px-2.5 text-ink-secondary hover:text-ink-primary`}
                onChange={(nextRepo) => {
                  const resolved = nextRepo || null;
                  selectedRepoRootRef.current = resolved;
                  setSelectedRepoRoot(resolved);
                }}
              />
            </div>
          </div>
        </div>
      </div>
    </div>
  );

  if (inlineJobId && !inlineExpandedToFull) {
    return (
      <div className="bg-canvas text-ink-primary">
        <div id="optical-viewport" className="p-2">
          <InlineJobCard
            job={inlineJob}
            loading={loading}
            activeTab={viewerTab}
            onTabChange={handleTabChange}
            logText={inlineJob ? (logsByJob[inlineJob.job_id]?.text ?? '') : ''}
            logEvents={inlineJob ? logsByJob[inlineJob.job_id]?.events : undefined}
            logLoading={Boolean(inlineJob && logLoadingId === inlineJob.job_id)}
            nowMs={nowMs}
            diffData={inlineJob ? (diffsByJob[inlineJob.job_id] ?? null) : null}
            diffLoading={Boolean(inlineJob && diffLoadingId === inlineJob.job_id)}
            onRefreshLogs={() => {
              if (inlineJob) void loadLogs(inlineJob.job_id, false);
            }}
            onRefreshDiff={() => {
              if (inlineJob) void loadDiff(inlineJob.job_id);
            }}
            onRefreshSummary={() => {
              if (inlineJob) void handleRefreshSummary(inlineJob.job_id);
            }}
            summaryLoading={summaryLoading}
            onToast={pushToast}
            busy={Boolean(inlineJob && busyAction === inlineJob.job_id)}
            onStop={(id) => void handleStopJob(id)}
            onApply={(id, force) => void handleApplyJob(id, force)}
            onUndo={(id) => void handleUndoJob(id, false)}
            onDiscard={(id) => void handleDiscardJob(id)}
            onOpenFullPanel={() => enterFullPanel(inlineJobId)}
          />
        </div>

        <ConflictDialog
          dialog={conflict}
          busy={conflictBusy}
          onCancel={() => setConflict(null)}
          onConfirmForce={() => void handleConfirmForce()}
        />

        <div ref={toastHostRef} className="optical-toast-stack" />
      </div>
    );
  }

  return (
    <div className="min-h-screen bg-canvas text-ink-primary">
      <div id="optical-viewport" className="min-h-screen flex flex-col">
        {/* Compact Sticky Optical Flat Nav (44px): Brand + View Switcher + Refresh + Settings */}
        <header className="optical-flat-nav sticky top-0 z-50 px-3 sm:px-5 h-11 flex items-center justify-between gap-2">
          <div className="flex items-center gap-2 min-w-0">
            <TurnoutLogo
              size={20}
              statusLabel={
                hasRunningJobs
                  ? '有后台任务运行中'
                  : readyBackends.length > 0
                    ? `已就绪 ${readyBackends.length} 个后端`
                    : '未检测到可用后端'
              }
            />
            <span className="text-xs font-semibold tracking-tight text-ink-primary whitespace-nowrap">
              Turnout
            </span>
            {standalonePreview ? (
              <span className="text-[10px] font-mono text-ink-subtle whitespace-nowrap">预览</span>
            ) : null}
          </div>

          <div className="flex items-center gap-1.5 shrink-0">
            {state ? (
              <OpticalSegmentedControl
                ariaLabel="面板视图"
                options={VIEW_OPTIONS}
                value={state.view_mode}
                onChange={(v) => void handleSetModes({ view_mode: v })}
              />
            ) : null}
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
              className="optical-btn-ghost inline-flex h-7 w-7 items-center justify-center rounded-full cursor-pointer"
              aria-label="打开全局配置"
              title="全局配置"
            >
              <svg
                width="15"
                height="15"
                viewBox="0 0 24 24"
                fill="none"
                stroke="currentColor"
                strokeWidth="1.75"
                strokeLinecap="round"
                strokeLinejoin="round"
                aria-hidden="true"
              >
                <path d="M12.22 2h-.44a2 2 0 0 0-2 2v.18a2 2 0 0 1-1 1.73l-.43.25a2 2 0 0 1-2 0l-.15-.08a2 2 0 0 0-2.73.73l-.22.38a2 2 0 0 0 .73 2.73l.15.1a2 2 0 0 1 1 1.72v.51a2 2 0 0 1-1 1.74l-.15.09a2 2 0 0 0-.73 2.73l.22.38a2 2 0 0 0 2.73.73l.15-.08a2 2 0 0 1 2 0l.43.25a2 2 0 0 1 1 1.73V20a2 2 0 0 0 2 2h.44a2 2 0 0 0 2-2v-.18a2 2 0 0 1 1-1.73l.43-.25a2 2 0 0 1 2 0l.15.08a2 2 0 0 0 2.73-.73l.22-.39a2 2 0 0 0-.73-2.73l-.15-.08a2 2 0 0 1-1-1.74v-.5a2 2 0 0 1 1-1.74l.15-.09a2 2 0 0 0 .73-2.73l-.22-.38a2 2 0 0 0-2.73-.73l-.15.08a2 2 0 0 1-2 0l-.43-.25a2 2 0 0 1-1-1.73V4a2 2 0 0 0-2-2z" />
                <circle cx="12" cy="12" r="3" />
              </svg>
            </button>
          </div>
        </header>

        {/* Main Workspace */}
        <main className="flex-1 w-full max-w-7xl mx-auto px-3 py-3 sm:px-5 sm:py-4 space-y-4">
          {loading && !state && !hostError ? (
            <div className="rounded-opt-lg bg-surface-1 p-4 space-y-2.5">
              <div className="optical-shimmer h-4 w-1/3 rounded-opt-sm" />
              <div className="optical-shimmer h-10 w-full rounded-opt-md" />
              <div className="optical-shimmer h-28 w-full rounded-opt-md" />
            </div>
          ) : state ? (
            <>
              {state.stale_process ? (
                <div
                  role="status"
                  className="rounded-opt-lg bg-surface-1 border border-status-warning/30 px-3.5 py-2 flex items-center gap-2 text-xs text-status-warning"
                >
                  <span className="w-1.5 h-1.5 rounded-full bg-status-warning shrink-0" aria-hidden="true" />
                  <span>插件磁盘代码已更新，当前 MCP 进程仍为旧版，请在 Antigravity 中重载 agy-turnout 插件以生效。</span>
                </div>
              ) : null}
              {/* Single-row read-only telemetry cockpit: live status, active policy & scoped usage */}
              <section className="rounded-opt-lg bg-surface-1 px-3.5 py-2.5 flex flex-wrap items-center justify-between gap-x-4 gap-y-1.5">
                <div className="flex items-center flex-wrap gap-2 min-w-0 text-xs">
                  {runningCount > 0 ? (
                    <span className="inline-flex items-center gap-1.5 text-[11px] font-medium text-status-info whitespace-nowrap">
                      <span className="w-1.5 h-1.5 rounded-full bg-status-info animate-pulse" aria-hidden="true" />
                      运行中 {runningCount}
                    </span>
                  ) : readyBackends.length === 0 ? (
                    <span className="inline-flex items-center gap-1.5 text-[11px] text-status-warning whitespace-nowrap">
                      <span className="w-1.5 h-1.5 rounded-full bg-status-warning" aria-hidden="true" />
                      未就绪
                    </span>
                  ) : (
                    <span className="inline-flex items-center gap-1.5 text-[11px] text-ink-muted whitespace-nowrap">
                      <span className="w-1.5 h-1.5 rounded-full bg-ink-subtle" aria-hidden="true" />
                      空闲
                    </span>
                  )}

                  <span className="text-divider select-none" aria-hidden="true">|</span>

                  <span className="text-[11px] text-ink-muted whitespace-nowrap">
                    {DISPATCH_MODE_LABELS[state.dispatch_mode]}
                    <span className="mx-1 text-divider select-none" aria-hidden="true">·</span>
                    {APPLY_POLICY_LABELS[state.apply_policy ?? 'review']}
                  </span>
                </div>

                <div className="flex items-center flex-wrap gap-3 shrink-0 text-[11px] text-ink-muted optical-tabular">
                  <span className="whitespace-nowrap">
                    任务 <strong className="font-semibold text-ink-primary optical-tabular">{scopedJobs.length}</strong>
                    {jobScope === 'conversation' && effectiveConvId ? (
                      <span className="ml-1 font-mono text-[10px] text-ink-subtle">
                        {shortConvId(effectiveConvId)}
                      </span>
                    ) : jobScope === 'workspace' && effectiveRepoRoot ? (
                      <span className="ml-1 font-mono text-[10px] text-ink-subtle">
                        {repoBaseName(effectiveRepoRoot)}
                      </span>
                    ) : null}
                  </span>
                  <span className="whitespace-nowrap" title={tokenTitle}>
                    Token <strong className="font-semibold text-accent-fg optical-tabular">{formatTokens(tokenStats.nonCacheTokens)}</strong>
                    {tokenStats.cacheReadTokens > 0 ? (
                      <>
                        <span className="ml-1 text-ink-subtle optical-tabular whitespace-nowrap">
                          · 缓读 {formatTokens(tokenStats.cacheReadTokens)}
                        </span>
                        <span className="ml-1 text-ink-subtle optical-tabular whitespace-nowrap">
                          · 命中 {cacheHitPct}%
                        </span>
                      </>
                    ) : null}
                  </span>
                </div>
              </section>

              {/* Main View Area with smooth Optical view-mode transition (Minimal Accordion vs Monitor Split) */}
              <OpticalCollapse open contentKey={state.view_mode} slide allowOverflowWhenSettled>
                {state.view_mode === 'minimal' ? (
                  <section className="space-y-2">
                    {scopeFilterBar('任务列表')}

                    <JobListPanel
                      jobs={visibleJobs}
                      totalCount={scopedJobs.length}
                      visibleCount={visibleJobs.length}
                      emptyMessage={emptyMessage}
                      stepSize={PAGE_STEP}
                      expandedJobId={expandedJobId}
                      expandedJobDetail={state.selected}
                      busyJobId={busyAction}
                      onToast={pushToast}
                      nowMs={nowMs}
                      onSelect={(id) => {
                        setSelectedJobId(id);
                        setExpandedJobId(id);
                        void refreshState(id, true);
                      }}
                      onToggleExpand={(id) => {
                        if (expandedJobId === id) {
                          setExpandedJobId(null);
                        } else {
                          setSelectedJobId(id);
                          setExpandedJobId(id);
                          if (state.selected?.job_id !== id) {
                            void refreshState(id, true);
                          }
                        }
                      }}
                      renderExpandedBody={(job) => {
                        const detailedJob =
                          state.selected?.job_id === job.job_id
                            ? { ...job, ...state.selected }
                            : job;
                        return (
                          <LogDiffViewer
                            embedded
                            job={detailedJob}
                            activeTab={viewerTab}
                            onTabChange={handleTabChange}
                            logText={logsByJob[job.job_id]?.text ?? ''}
                            logEvents={logsByJob[job.job_id]?.events}
                            logLoading={logLoadingId === job.job_id}
                            diffData={diffsByJob[job.job_id] ?? null}
                            diffLoading={diffLoadingId === job.job_id}
                            onRefreshLogs={() => void loadLogs(job.job_id, false)}
                            onRefreshDiff={() => void loadDiff(job.job_id)}
                            onRefreshSummary={() => void handleRefreshSummary(job.job_id)}
                            summaryLoading={summaryLoading}
                            onToast={pushToast}
                            busy={busyAction === job.job_id}
                            nowMs={nowMs}
                            onStop={(id) => void handleStopJob(id)}
                            onApply={(id, force?: boolean) => void handleApplyJob(id, force)}
                            onUndo={(id) => void handleUndoJob(id, false)}
                            onDiscard={(id) => void handleDiscardJob(id)}
                          />
                        );
                      }}
                      onStop={(id) => void handleStopJob(id)}
                      onApply={(id, force) => void handleApplyJob(id, force)}
                      onUndo={(id) => void handleUndoJob(id, false)}
                      onDiscard={(id) => void handleDiscardJob(id)}
                      onLoadMore={
                        scopedJobs.length > visibleEntryCount
                          ? () => setVisibleEntryCount((prev) => prev + PAGE_STEP)
                          : undefined
                      }
                      onResetLimit={
                        visibleEntryCount > PAGE_STEP
                          ? () => setVisibleEntryCount(PAGE_STEP)
                          : undefined
                      }
                    />
                  </section>
                ) : (
                  <MonitorView
                    jobs={scopedJobs}
                    totalScopedCount={scopedJobs.length}
                    selectedJob={monitorSelectedJob}
                    isPinned={Boolean(
                      monitorPinnedJobId && monitorSelectedJob?.job_id === monitorPinnedJobId,
                    )}
                    viewerTab={viewerTab}
                    onTabChange={handleTabChange}
                    logsByJob={logsByJob}
                    logLoadingId={logLoadingId}
                    diffsByJob={diffsByJob}
                    diffLoadingId={diffLoadingId}
                    nowMs={nowMs}
                    busyJobId={busyAction}
                    scopeFilterBar={scopeFilterBar(
                      monitorPartition.activeCount > 0 ? '01 / 活跃泳道' : '01 / 待机监控',
                    )}
                    onSelectJob={(id) => {
                      setMonitorPinnedJobId(id);
                      setSelectedJobId(id);
                      void refreshState(id, true);
                    }}
                    onUnpinFollow={() => {
                      setMonitorPinnedJobId(null);
                      const focusId = monitorPartition.defaultFocusJobId;
                      if (focusId) {
                        setSelectedJobId(focusId);
                        void refreshState(focusId, true);
                      }
                    }}
                    onSwitchToTasksView={() => void handleSetModes({ view_mode: 'minimal' })}
                    onRefreshLogs={(jobId?: string) => {
                      const targetId = jobId ?? monitorSelectedJob?.job_id;
                      if (targetId) void loadLogs(targetId, false);
                    }}
                    onRefreshDiff={(jobId?: string) => {
                      const targetId = jobId ?? monitorSelectedJob?.job_id;
                      if (targetId) void loadDiff(targetId);
                    }}
                    onRefreshSummary={() => {
                      void handleRefreshSummary(monitorSelectedJob?.job_id ?? undefined);
                    }}
                    summaryLoading={summaryLoading}
                    onToast={pushToast}
                    onStop={(id) => void handleStopJob(id)}
                    onApply={(id: string, force?: boolean) => void handleApplyJob(id, force)}
                    onUndo={(id: string, force?: boolean) => void handleUndoJob(id, force)}
                    onDiscard={(id) => void handleDiscardJob(id)}
                  />
                )}
              </OpticalCollapse>
            </>
          ) : hostError ? (
            <section className="rounded-opt-lg bg-surface-1 p-4 space-y-3">
              <div className="flex items-center gap-2">
                <span className="w-2 h-2 rounded-full bg-status-danger shrink-0" />
                <span className="text-xs font-semibold tracking-tight text-ink-primary">
                  无法连接 Turnout 宿主
                </span>
              </div>
              <div className="text-xs text-ink-secondary break-words whitespace-pre-wrap">
                {hostError}
              </div>
              <button
                type="button"
                onClick={handleRetryConnect}
                className="optical-btn-tonal rounded-full px-3 py-1 text-xs font-medium whitespace-nowrap cursor-pointer"
              >
                重试连接
              </button>
            </section>
          ) : null}
        </main>
      </div>

      {/* Slide-over Settings & 4D Optical Theme Drawer (Zero duplicated top-bar controls) */}
      <SettingsDrawer
        open={settingsOpen}
        onClose={() => setSettingsOpen(false)}
        defaultBackend={state?.default_backend ?? 'auto'}
        backends={state?.backends ?? []}
        secrets={state?.secrets ?? {}}
        secretSlots={state?.secret_slots ?? []}
        supportsSecretSlots={state?.supports_secret_slots === true}
        adapterSchemas={state?.adapter_schemas ?? {}}
        routing={state?.routing}
        limits={state?.limits}
        dispatchMode={state?.dispatch_mode}
        applyPolicy={state?.apply_policy}
        modelChoices={modelChoicesByBackend}
        modelsLoading={loadingModelsByBackend}
        saving={savingSettings}
        onRefreshModels={(b) => void handleRefreshModels(b)}
        onSaveSettings={handleSaveSettings}
        onSetModes={handleSetModes}
      />

      {/* Conflict Confirmation Glass Dialog */}
      <ConflictDialog
        dialog={conflict}
        busy={conflictBusy}
        onCancel={() => setConflict(null)}
        onConfirmForce={() => void handleConfirmForce()}
      />

      {/* Incremental Toast Stack (kept outside #optical-viewport for zero Backdrop Root snap) */}
      <div ref={toastHostRef} className="optical-toast-stack" />
    </div>
  );
}
