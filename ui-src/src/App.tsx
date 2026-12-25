import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { turnoutApi, TurnoutApiError, type HostSurface } from './api';
import {
  ConflictDialog,
  type ConflictDialogState,
  type ForceDialogReason,
} from './components/ConflictDialog';
import { InlineJobCard } from './components/InlineJobCard';
import { JobListPanel, groupJobEntries } from './components/JobListPanel';
import { LogDiffViewer, type ViewerTab } from './components/LogDiffViewer';
import { MonitorView, partitionMonitorJobs } from './components/MonitorView';
import { SettingsDrawer, tierFromLevel } from './components/SettingsDrawer';
import { TurnoutLogo } from './components/TurnoutLogo';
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
  AcceptancePolicy,
  ApplyPolicy,
  ConversationSummary,
  DelegationLevel,
  DiffResponse,
  DispatchMode,
  JobRecord,
  LogEvent,
  SaveSettingsArgs,
  StaticCheckIssue,
  UiStateResponse,
  ViewMode,
  WorkspaceSummary,
} from './types';
import {
  formatTokens,
  getJobCacheReadTokens,
  getJobNonCacheTokens,
} from './utils/format';

const VIEW_OPTIONS = [
  { value: 'minimal', label: '任务' },
  { value: 'monitor', label: '监控' },
] as const;

type JobScope = 'conversation' | 'workspace' | 'all';

const SCOPE_OPTIONS = [
  { value: 'conversation', label: '当前对话' },
  { value: 'workspace', label: '当前项目' },
  { value: 'all', label: '全部' },
] as const;

const SCOPE_PICKER_WIDTH_CLASS = 'w-[192px] min-w-0 overflow-hidden';

const ACCEPTANCE_POLICY_LABELS: Record<AcceptancePolicy, string> = {
  auto: '智能',
  fast: '极速',
  standard: '常规',
  strict: '严格',
};

function normalizePathKey(p?: string | null): string {
  return (p ?? '').trim().replace(/\\/g, '/').replace(/\/+$/, '').toLowerCase();
}

function shortConvId(id: string): string {
  return `#${id.slice(0, 8)}`;
}

function asStringArray(value: unknown): string[] {
  if (!Array.isArray(value)) return [];
  return value.filter((item): item is string => typeof item === 'string');
}

function asStaticIssues(value: unknown): StaticCheckIssue[] {
  if (!Array.isArray(value)) return [];
  return value.filter((item): item is StaticCheckIssue => {
    if (!item || typeof item !== 'object') return false;
    const record = item as Record<string, unknown>;
    return (
      typeof record.path === 'string' &&
      typeof record.kind === 'string' &&
      typeof record.line === 'number' &&
      typeof record.message === 'string'
    );
  });
}

function repoBaseName(p?: string | null): string {
  const normalized = (p ?? '').trim().replace(/\\/g, '/').replace(/\/+$/, '');
  if (!normalized) return '';
  const segments = normalized.split('/');
  return segments[segments.length - 1] || normalized;
}

function buildConversationOptions(
  conversations: ConversationSummary[] | undefined,
  jobs: JobRecord[] | undefined,
): ConversationSummary[] {
  if (Array.isArray(conversations) && conversations.length > 0) {
    return conversations;
  }
  const byConv = new Map<string, ConversationSummary>();
  for (const job of jobs ?? []) {
    const cid = job.conversation_id;
    if (typeof cid !== 'string' || !cid.trim()) continue;
    const key = cid.trim();
    const createdAt = job.created_at ?? 0;
    const root = job.repo_root || job.cwd || null;
    const existing = byConv.get(key);
    if (existing) {
      existing.count += 1;
      if (createdAt > existing.last_at) existing.last_at = createdAt;
      if (!existing.repo_root && root) existing.repo_root = root;
      if (!existing.workspace_root && root) existing.workspace_root = root;
    } else {
      byConv.set(key, {
        conversation_id: key,
        count: 1,
        last_at: createdAt,
        repo_root: root,
        workspace_root: root,
        title_hint: null,
        title: null,
      });
    }
  }
  return Array.from(byConv.values()).sort((a, b) => b.last_at - a.last_at);
}

function buildWorkspaceOptions(
  workspaces: WorkspaceSummary[] | undefined,
  jobs: JobRecord[] | undefined,
  conversations: ConversationSummary[],
): WorkspaceSummary[] {
  if (Array.isArray(workspaces) && workspaces.length > 0) {
    return workspaces;
  }
  const byKey = new Map<string, WorkspaceSummary>();
  const add = (
    rawRoot: string | null | undefined,
    count: number,
    lastAt: number,
    onlyIfMissing = false,
  ) => {
    if (typeof rawRoot !== 'string') return;
    const root = rawRoot.trim();
    if (!root) return;
    const key = normalizePathKey(root);
    if (!key) return;
    const existing = byKey.get(key);
    if (existing) {
      if (onlyIfMissing) return;
      existing.count += count;
      if (lastAt > existing.last_at) existing.last_at = lastAt;
      return;
    }
    byKey.set(key, {
      repo_root: root,
      name: repoBaseName(root) || root,
      count,
      last_at: lastAt,
    });
  };
  for (const job of jobs ?? []) {
    add(job.repo_root || job.cwd, 1, job.created_at ?? 0);
  }
  for (const conv of conversations) {
    add(conv.workspace_root || conv.repo_root, conv.count, conv.last_at, true);
  }
  return Array.from(byKey.values()).sort((a, b) => b.last_at - a.last_at);
}

function findConversationRoot(
  options: ConversationSummary[],
  convId: string | null,
): string | null {
  if (!convId) return null;
  const entry = options.find((c) => c.conversation_id === convId);
  return entry?.workspace_root || entry?.repo_root || null;
}

const PAGE_STEP = 10;
const MAX_LOG_DRAIN_CHUNKS = 16;
const LOG_TAIL_DEFAULT_BYTES = 65536;
const LOG_DRAIN_CHUNK_BYTES = 262144;

type LogCacheEntry = {
  text: string;
  offset: number;
  events?: LogEvent[];
  eof?: boolean;
  terminalSynced?: boolean;
};

function isActiveJobStatus(status: string | null | undefined): boolean {
  return status === 'running' || status === 'queued';
}

function isTerminalJobStatus(status: string | null | undefined): boolean {
  return !isActiveJobStatus(status);
}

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
  const [viewerTab, setViewerTab] = useState<ViewerTab>('summary');
  const [settingsOpen, setSettingsOpen] = useState(false);
  const [boundConvId, setBoundConvId] = useState<string | null>(null);
  const [boundRepoRoot, setBoundRepoRoot] = useState<string | null>(null);
  const [selectedConvId, setSelectedConvId] = useState<string | null>(null);
  const [selectedRepoRoot, setSelectedRepoRoot] = useState<string | null>(null);
  const [jobScope, setJobScope] = useState<JobScope>('all');

  const [nowMs, setNowMs] = useState<number>(() => Date.now());

  // Per-job caches so collapsing accordion cards keep stable content mid-close (zero jump)
  const [logsByJob, setLogsByJob] = useState<Record<string, LogCacheEntry>>({});
  const [logLoadingId, setLogLoadingId] = useState<string | null>(null);
  const [diffsByJob, setDiffsByJob] = useState<Record<string, DiffResponse>>({});
  const [diffLoadingId, setDiffLoadingId] = useState<string | null>(null);
  const [summaryLoading, setSummaryLoading] = useState(false);

  const [modelChoices, setModelChoices] = useState<Record<string, string[]>>({});
  const [modelsLoading, setModelsLoading] = useState(false);
  const [savingSettings, setSavingSettings] = useState(false);
  const [busyJobId, setBusyJobId] = useState<string | null>(null);
  const [busySwarmId, setBusySwarmId] = useState<string | null>(null);

  const [conflictDialog, setConflictDialog] = useState<ConflictDialogState | null>(null);
  const [conflictBusy, setConflictBusy] = useState(false);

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
  const logsByJobRef = useRef(logsByJob);
  const serverOffsetMsRef = useRef(0);
  const stateSeqRef = useRef(0);
  const logQueuesRef = useRef<Record<string, Promise<void>>>({});
  const logSeqRef = useRef(0);
  const logAppliedSeqRef = useRef<Record<string, number>>({});
  const logInFlightRef = useRef<Record<string, boolean>>({});
  const logPendingFollowupRef = useRef<Record<string, boolean>>({});
  const loadLogsRef = useRef<(jobId: string, reset: boolean) => Promise<void>>(async () => {});
  const activeLogJobIdRef = useRef<string | null>(null);
  const manualTabJobIdRef = useRef<string | null>(null);

  selectedIdRef.current = selectedJobId;
  inlineJobIdRef.current = inlineJobId;
  boundConvIdRef.current = boundConvId;
  boundRepoRootRef.current = boundRepoRoot;
  selectedConvIdRef.current = selectedConvId;
  selectedRepoRootRef.current = selectedRepoRoot;
  jobScopeRef.current = jobScope;
  logsByJobRef.current = logsByJob;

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
            ? nextJobs.find(
                (j) =>
                  (j.status === 'running' || j.status === 'queued') && !prevKnown.has(j.job_id),
              )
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

  const handleRefreshSummary = useCallback(
    async (overrideJobId?: string | null) => {
      setSummaryLoading(true);
      try {
        await refreshState(overrideJobId, false);
      } finally {
        setSummaryLoading(false);
      }
    },
    [refreshState],
  );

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
    () => partitionMonitorJobs(scopedJobs, state?.swarms ?? []),
    [scopedJobs, state?.swarms],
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

  activeLogJobIdRef.current = inlineJobId ?? activeInspectedJob?.job_id ?? selectedJobId;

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
    () => Boolean((state?.jobs ?? []).some((j) => j.status === 'running' || j.status === 'queued')),
    [state],
  );

  const hasLiveJobs = useMemo(() => {
    if (!state) return false;
    if (state.selected && (state.selected.status === 'running' || state.selected.status === 'queued')) {
      return true;
    }
    return (state.jobs ?? []).some((j) => j.status === 'running' || j.status === 'queued');
  }, [state]);

  const runningCount = useMemo(
    () => (state?.jobs ?? []).filter((j) => j.status === 'running').length,
    [state?.jobs],
  );

  const queuedCount = useMemo(
    () => (state?.jobs ?? []).filter((j) => j.status === 'queued').length,
    [state?.jobs],
  );

  // Shared 1s elapsed clock: only ticks while visible AND at least one job is running/queued.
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

  const loadLogs = useCallback(
    async (jobId: string, reset: boolean) => {
      if (logInFlightRef.current[jobId]) {
        logPendingFollowupRef.current[jobId] = true;
        return;
      }
      logInFlightRef.current[jobId] = true;
      const seq = ++logSeqRef.current;
      const prevQueue = logQueuesRef.current[jobId] ?? Promise.resolve();
      const task = prevQueue
        .catch(() => undefined)
        .then(async () => {
          if (activeLogJobIdRef.current && activeLogJobIdRef.current !== jobId) return;
          setLogLoadingId(jobId);
          try {
            const initialExisting = logsByJobRef.current[jobId];
            let offset = reset ? 0 : (initialExisting?.offset ?? 0);
            let accumText = reset ? '' : (initialExisting?.text ?? '');
            let accumEvents: LogEvent[] | undefined = reset ? undefined : initialExisting?.events;
            let lastStatus: string | null = null;
            let lastEof = initialExisting?.eof ?? true;
            let progressed = false;

            for (let chunkIdx = 0; chunkIdx < MAX_LOG_DRAIN_CHUNKS; chunkIdx += 1) {
              if (activeLogJobIdRef.current && activeLogJobIdRef.current !== jobId) return;
              const res = await turnoutApi.tailLog(
                jobId,
                offset,
                chunkIdx === 0 ? LOG_TAIL_DEFAULT_BYTES : LOG_DRAIN_CHUNK_BYTES,
              );
              // Guard stale/out-of-order responses (e.g. an older reset landing after newer logs).
              if (seq < (logAppliedSeqRef.current[jobId] ?? 0)) return;
              if (activeLogJobIdRef.current && activeLogJobIdRef.current !== jobId) return;
              logAppliedSeqRef.current[jobId] = seq;

              const prevOffset = offset;
              const shrunk = !reset && res.next_offset < prevOffset;
              if (shrunk) {
                accumText = '';
                accumEvents = undefined;
              }
              accumText += res.chunk || '';
              accumEvents = res.events ?? accumEvents;
              const eof = res.eof ?? true;
              lastStatus = res.status ?? null;
              lastEof = eof;
              const nextEntry: LogCacheEntry = {
                text: accumText,
                offset: res.next_offset,
                events: accumEvents,
                eof,
                terminalSynced: isTerminalJobStatus(res.status) && eof,
              };
              const nextMap = { ...logsByJobRef.current, [jobId]: nextEntry };
              logsByJobRef.current = nextMap;
              setLogsByJob(nextMap);

              offset = res.next_offset;
              if (offset > prevOffset) progressed = true;
              if (eof) break;
              // Drain remaining chunks for initial loads / finalized logs (large logs > 64KB),
              // bounded per call so streaming jobs still append incrementally.
              if (!(reset || isTerminalJobStatus(res.status))) break;
              if (offset <= prevOffset) break;
            }

            // Terminal job still not at EOF after the bounded drain: schedule one clean follow-up.
            if (!lastEof && progressed && isTerminalJobStatus(lastStatus)) {
              logPendingFollowupRef.current[jobId] = true;
            }
          } catch (err) {
            if (activeLogJobIdRef.current && activeLogJobIdRef.current !== jobId) return;
            pushToast('error', '读取日志失败', err instanceof Error ? err.message : String(err));
          } finally {
            setLogLoadingId((cur) => (cur === jobId ? null : cur));
          }
        });
      logQueuesRef.current[jobId] = task;
      try {
        await task;
      } finally {
        logInFlightRef.current[jobId] = false;
        if (logPendingFollowupRef.current[jobId]) {
          logPendingFollowupRef.current[jobId] = false;
          window.setTimeout(() => {
            void loadLogsRef.current(jobId, false);
          }, 250);
        }
      }
    },
    [pushToast],
  );
  loadLogsRef.current = loadLogs;

  const loadDiff = useCallback(
    async (jobId: string) => {
      setDiffLoadingId(jobId);
      try {
        const res = await turnoutApi.getDiff(jobId);
        setDiffsByJob((prev) => ({ ...prev, [jobId]: res }));
      } catch (err) {
        pushToast('error', '读取 Diff 失败', err instanceof Error ? err.message : String(err));
      } finally {
        setDiffLoadingId((cur) => (cur === jobId ? null : cur));
      }
    },
    [pushToast],
  );

  // Lazily populate diff when the active inspected job or its live state changes
  useEffect(() => {
    if (!activeInspectedJob?.job_id) return;
    const jid = activeInspectedJob.job_id;
    if (
      (viewerTab === 'diff' || (activeInspectedJob.changed_files?.length ?? 0) > 0) &&
      !diffsByJob[jid]
    ) {
      void loadDiff(jid);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [
    activeInspectedJob?.job_id,
    activeInspectedJob?.status,
    activeInspectedJob?.steps_count,
    activeInspectedJob?.last_activity_at,
    activeInspectedJob?.current_activity,
    activeInspectedJob?.recent_activities?.length,
  ]);

  // Unified log sync + incremental streaming while viewing logs of the active job.
  // - Initial load / large terminal drain: reset on miss, bounded multi-chunk drain.
  // - Active job: 1.6s incremental polling (1 chunk per poll) while visible.
  useEffect(() => {
    const jid = activeInspectedJob?.job_id;
    if (viewerTab !== 'logs' || !jid) return;
    const status = activeInspectedJob.status;
    const cached = logsByJobRef.current[jid];
    if (!cached || isActiveJobStatus(status) || !cached.terminalSynced || cached.eof === false) {
      if (document.visibilityState === 'visible') {
        void loadLogs(jid, !cached);
      }
    }
    if (!isActiveJobStatus(status)) return;
    const sync = () => {
      if (document.visibilityState === 'hidden') return;
      void loadLogs(jid, false);
    };
    const timer = window.setInterval(sync, 1600);
    const onWake = () => {
      sync();
    };
    document.addEventListener('visibilitychange', onWake);
    window.addEventListener('focus', onWake);
    return () => {
      window.clearInterval(timer);
      document.removeEventListener('visibilitychange', onWake);
      window.removeEventListener('focus', onWake);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [
    activeInspectedJob?.job_id,
    activeInspectedJob?.status,
    activeInspectedJob?.steps_count,
    activeInspectedJob?.last_activity_at,
    activeInspectedJob?.current_activity,
    activeInspectedJob?.recent_activities?.length,
    viewerTab,
  ]);

  const handleTabChange = useCallback(
    (tab: ViewerTab) => {
      manualTabJobIdRef.current = activeInspectedJob?.job_id ?? null;
      if (!isInlineMode && state?.view_mode === 'monitor' && activeInspectedJob?.job_id) {
        setMonitorPinnedJobId(activeInspectedJob.job_id);
      }
      setViewerTab(tab);
      if (!activeInspectedJob?.job_id) return;
      const jid = activeInspectedJob.job_id;
      if (tab === 'diff' && !diffsByJob[jid]) {
        void loadDiff(jid);
      }
    },
    [
      activeInspectedJob?.job_id,
      diffsByJob,
      isInlineMode,
      loadDiff,
      state?.view_mode,
    ],
  );

  // Smart default tab per followed job in Monitor View (preserve manual choices on same job)
  useEffect(() => {
    if (isInlineMode) return;
    if (state?.view_mode !== 'monitor' || !monitorSelectedJob) return;
    const jid = monitorSelectedJob.job_id;
    if (manualTabJobIdRef.current === jid) return;
    manualTabJobIdRef.current = null;
    const targetTab: ViewerTab =
      monitorSelectedJob.status === 'running' || monitorSelectedJob.status === 'queued'
        ? 'logs'
        : 'summary';
    setViewerTab(targetTab);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [isInlineMode, state?.view_mode, monitorSelectedJob?.job_id]);

  const handleSetModes = useCallback(
    async (params: {
      dispatch_mode?: DispatchMode;
      delegation_level?: DelegationLevel;
      apply_policy?: ApplyPolicy;
      acceptance_policy?: AcceptancePolicy;
      view_mode?: ViewMode;
    }) => {
      try {
        const res = await turnoutApi.setModes(params);
        setState((prev) =>
          prev
            ? {
                ...prev,
                dispatch_mode: res.dispatch_mode,
                delegation_level: res.delegation_level ?? prev.delegation_level,
                apply_policy: res.apply_policy ?? prev.apply_policy,
                acceptance_policy: res.acceptance_policy ?? prev.acceptance_policy,
                view_mode: res.view_mode,
              }
            : prev,
        );
        if (params.acceptance_policy) {
          pushToast(
            'success',
            `验收策略已设为「${ACCEPTANCE_POLICY_LABELS[params.acceptance_policy]}」`,
          );
        } else if (params.apply_policy) {
          pushToast(
            'success',
            params.apply_policy === 'auto_apply'
              ? '变更合入已设为「自动合入」（先拍快照，可随时撤回）'
              : '变更合入已设为「审阅合入」',
          );
        } else if (params.dispatch_mode === 'manual') {
          pushToast('success', '任务分发已设为「手动」');
        } else if (params.delegation_level) {
          const tier = tierFromLevel(params.delegation_level);
          pushToast('success', `任务分发已设为「${tier.short}」`);
        } else if (params.view_mode) {
          pushToast(
            'success',
            params.view_mode === 'monitor' ? '已切换至监控视图' : '已切换至任务视图',
          );
        } else {
          pushToast('success', '模式已更新');
        }
      } catch (err) {
        pushToast('error', '切换模式失败', err instanceof Error ? err.message : String(err));
      }
    },
    [pushToast],
  );

  const activeTier = tierFromLevel(state?.delegation_level);

  const handleRefreshModels = useCallback(
    async (backend: string) => {
      setModelsLoading(true);
      try {
        const res = await turnoutApi.listModels(backend);
        setModelChoices((prev) => ({ ...prev, [backend]: res.models }));
        if (res.secrets || res.secret_slots) {
          setState((prev) =>
            prev
              ? {
                  ...prev,
                  ...(res.secrets ? { secrets: res.secrets } : {}),
                  ...(res.secret_slots ? { secret_slots: res.secret_slots } : {}),
                }
              : prev,
          );
        }
        pushToast(
          'success',
          `已刷新 ${backend} 模型`,
          res.models.length > 0 ? `发现 ${res.models.length} 个可用模型` : (res.note ?? '无新增模型'),
        );
      } catch (err) {
        pushToast('error', '刷新模型失败', err instanceof Error ? err.message : String(err));
      } finally {
        setModelsLoading(false);
      }
    },
    [pushToast],
  );

  const handleSaveSettings = useCallback(
    async (args: SaveSettingsArgs) => {
      setSavingSettings(true);
      try {
        await turnoutApi.saveSettings(args);
        await refreshState(undefined, true);
        if (args.secret_action === 'add') {
          pushToast('success', '已添加本地密钥', args.secret_key);
        } else if (args.secret_action === 'update') {
          pushToast('success', '已更新本地密钥');
        } else if (args.secret_action === 'activate') {
          pushToast('success', '已切换当前启用密钥');
        } else if (args.secret_action === 'delete') {
          pushToast('info', '已删除本地密钥');
        } else if (args.clear_secret_key) {
          pushToast('info', '已清除本地密钥', args.clear_secret_key);
        } else if (args.secret_key) {
          pushToast('success', '已安全写入本地保险箱', args.secret_key);
        } else {
          pushToast('success', '设置已保存');
        }
      } catch (err) {
        pushToast('error', '保存设置失败', err instanceof Error ? err.message : String(err));
        throw err;
      } finally {
        setSavingSettings(false);
      }
    },
    [pushToast, refreshState],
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
    [pushToast, refreshState],
  );

  const handleApplyJob = useCallback(
    async (jobId: string, force = false) => {
      setBusyJobId(jobId);
      try {
        const wasReverted =
          (state?.jobs ?? []).find((j) => j.job_id === jobId)?.status === 'reverted';
        await turnoutApi.applyJob(jobId, force);
        setConflictDialog(null);
        pushToast(
          'success',
          wasReverted ? '已重新应用变更到工作区' : '已应用变更到主工作区',
          '已创建最新 SHA-256 快照，可随时撤回',
        );
        await refreshState(jobId, true);
      } catch (err) {
        if (err instanceof TurnoutApiError && err.code === 'APPLY_CONFLICT') {
          setConflictDialog({
            action: 'apply',
            jobId,
            reason: 'conflict',
            message: err.message,
            conflicts: err.conflicts ?? [],
          });
        } else if (err instanceof TurnoutApiError && err.code === 'OUT_OF_SCOPE_EDIT') {
          setConflictDialog({
            action: 'apply',
            jobId,
            reason: 'out_of_scope',
            message: err.message,
            conflicts: asStringArray(err.details?.out_of_scope_files),
          });
        } else if (err instanceof TurnoutApiError && err.code === 'STATIC_CHECK_FAILED') {
          setConflictDialog({
            action: 'apply',
            jobId,
            reason: 'static_check',
            message: err.message,
            conflicts: [],
            issues: asStaticIssues(err.details?.issues),
          });
        } else {
          pushToast('error', '应用失败', err instanceof Error ? err.message : String(err));
        }
      } finally {
        setBusyJobId(null);
      }
    },
    [pushToast, refreshState, state?.jobs],
  );

  const handleUndoJob = useCallback(
    async (jobId: string, force = false) => {
      setBusyJobId(jobId);
      try {
        await turnoutApi.undoJob(jobId, force);
        setConflictDialog(null);
        pushToast('success', '已撤回本次应用', '原工作树仍保留，可随时重新应用');
        await refreshState(jobId, true);
      } catch (err) {
        if (err instanceof TurnoutApiError && err.code === 'UNDO_CONFLICT') {
          setConflictDialog({
            action: 'undo',
            jobId,
            message: err.message,
            conflicts: err.conflicts ?? [],
          });
        } else {
          pushToast('error', '撤回失败', err instanceof Error ? err.message : String(err));
        }
      } finally {
        setBusyJobId(null);
      }
    },
    [pushToast, refreshState],
  );

  const handleDiscardJob = useCallback(
    async (jobId: string) => {
      setBusyJobId(jobId);
      try {
        await turnoutApi.discardJob(jobId);
        pushToast('info', '已丢弃隔离工作树');
        await refreshState(jobId, true);
      } catch (err) {
        pushToast('error', '丢弃失败', err instanceof Error ? err.message : String(err));
      } finally {
        setBusyJobId(null);
      }
    },
    [pushToast, refreshState],
  );

  const handleSwarmAction = useCallback(
    async (
      swarmId: string,
      action: 'stop' | 'apply' | 'undo' | 'discard',
      force = false,
    ) => {
      setBusySwarmId(swarmId);
      try {
        await turnoutApi.swarmAction(swarmId, action, force);
        setConflictDialog(null);
        if (action === 'stop') {
          pushToast('info', '已停止蜂群批次', '批次内活动任务已终止');
        } else if (action === 'apply') {
          pushToast('success', '已合入蜂群批次', '已创建最新 SHA-256 快照，可随时整批撤回');
        } else if (action === 'undo') {
          pushToast('success', '已撤回蜂群批次', '原工作树仍保留，可随时重新整批合入');
        } else {
          pushToast('info', '已丢弃蜂群批次隔离工作树');
        }
        await refreshState(undefined, true);
      } catch (err) {
        if (
          action === 'apply' &&
          err instanceof TurnoutApiError &&
          (err.code === 'SWARM_APPLY_CONFLICT' ||
            err.code === 'OUT_OF_SCOPE_EDIT' ||
            err.code === 'STATIC_CHECK_FAILED')
        ) {
          const reason: ForceDialogReason =
            err.code === 'OUT_OF_SCOPE_EDIT'
              ? 'out_of_scope'
              : err.code === 'STATIC_CHECK_FAILED'
                ? 'static_check'
                : 'conflict';
          const outOfScopeFiles = asStringArray(err.details?.out_of_scope_files);
          const conflicts =
            outOfScopeFiles.length > 0
              ? outOfScopeFiles
              : err.conflicts && err.conflicts.length > 0
                ? err.conflicts
                : asStringArray(err.details?.conflicts);
          setConflictDialog({
            action: 'apply',
            jobId: String(err.details?.failed_job_id ?? ''),
            swarmId,
            reason,
            message: err.message,
            conflicts,
            issues: reason === 'static_check' ? asStaticIssues(err.details?.issues) : undefined,
          });
        } else if (err instanceof TurnoutApiError && err.code === 'SWARM_APPLY_CONFLICT') {
          const conflicts = err.conflicts ?? [];
          const conflictDetail =
            conflicts.length > 0
              ? `冲突文件：${conflicts.slice(0, 8).join('、')}${
                  conflicts.length > 8 ? ` 等 ${conflicts.length} 个` : ''
                }`
              : '';
          pushToast(
            'error',
            '蜂群批次合入冲突',
            conflictDetail ? `${err.message}（${conflictDetail}）` : err.message,
          );
        } else {
          const label =
            action === 'stop'
              ? '停止蜂群批次失败'
              : action === 'apply'
                ? '合入蜂群批次失败'
                : action === 'undo'
                  ? '撤回蜂群批次失败'
                  : '丢弃蜂群批次失败';
          pushToast('error', label, err instanceof Error ? err.message : String(err));
        }
      } finally {
        setBusySwarmId(null);
      }
    },
    [pushToast, refreshState],
  );

  const handleConfirmForce = useCallback(async () => {
    if (!conflictDialog) return;
    setConflictBusy(true);
    try {
      if (conflictDialog.swarmId) {
        await handleSwarmAction(conflictDialog.swarmId, conflictDialog.action, true);
      } else if (conflictDialog.action === 'apply') {
        await handleApplyJob(conflictDialog.jobId, true);
      } else {
        await handleUndoJob(conflictDialog.jobId, true);
      }
    } finally {
      setConflictBusy(false);
    }
  }, [conflictDialog, handleApplyJob, handleUndoJob, handleSwarmAction]);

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

  const scopedEntries = useMemo(
    () => groupJobEntries(scopedJobs, state?.swarms),
    [scopedJobs, state?.swarms],
  );

  const visibleEntries = useMemo(
    () => scopedEntries.slice(0, visibleEntryCount),
    [scopedEntries, visibleEntryCount],
  );

  const visibleJobs = useMemo(
    () =>
      visibleEntries.flatMap((entry) =>
        entry.kind === 'job' ? [entry.job] : entry.jobs,
      ),
    [visibleEntries],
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
        {title} · <span className="optical-tabular">{visibleEntries.length}</span> /{' '}
        <span className="optical-tabular">{scopedEntries.length}</span>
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
            busy={Boolean(inlineJob && busyJobId === inlineJob.job_id)}
            onStop={(id) => void handleStopJob(id)}
            onApply={(id, force) => void handleApplyJob(id, force)}
            onUndo={(id) => void handleUndoJob(id, false)}
            onDiscard={(id) => void handleDiscardJob(id)}
            onOpenFullPanel={() => enterFullPanel(inlineJobId)}
          />
        </div>

        <ConflictDialog
          dialog={conflictDialog}
          busy={conflictBusy}
          onCancel={() => setConflictDialog(null)}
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
              status={hasRunningJobs ? 'running' : readyBackends.length > 0 ? 'ready' : 'warning'}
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
              {/* Single-row read-only telemetry cockpit: live status, active policy & scoped usage */}
              <section className="rounded-opt-lg bg-surface-1 px-3.5 py-2.5 flex flex-wrap items-center justify-between gap-x-4 gap-y-1.5">
                <div className="flex items-center flex-wrap gap-2 min-w-0 text-xs">
                  {runningCount > 0 || queuedCount > 0 ? (
                    <span className="inline-flex items-center gap-1.5 text-[11px] font-medium text-status-info whitespace-nowrap">
                      <span className="w-1.5 h-1.5 rounded-full bg-status-info animate-pulse" aria-hidden="true" />
                      运行中 {runningCount}
                      {queuedCount > 0 ? (
                        <span className="font-normal text-ink-muted">· 排队 {queuedCount}</span>
                      ) : null}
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
                    {state.dispatch_mode === 'auto' ? `${activeTier.short}分发` : '手动分发'}
                    <span className="mx-1 text-divider select-none" aria-hidden="true">·</span>
                    {(state.apply_policy ?? 'review') === 'auto_apply' ? '自动合入' : '审阅合入'}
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
                      mode="accordion"
                      jobs={visibleJobs}
                      totalCount={scopedEntries.length}
                      visibleCount={visibleEntries.length}
                      emptyMessage={emptyMessage}
                      stepSize={PAGE_STEP}
                      selectedJobId={selectedJob?.job_id ?? null}
                      expandedJobId={expandedJobId}
                      expandedJobDetail={state.selected}
                      busyJobId={busyJobId}
                      onToast={pushToast}
                      swarms={state.swarms}
                      busySwarmId={busySwarmId}
                      onSwarmAction={(swarmId, action, force) => {
                        void handleSwarmAction(swarmId, action, force);
                      }}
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
                            busy={busyJobId === job.job_id}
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
                        scopedEntries.length > visibleEntryCount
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
                    swarms={state.swarms ?? []}
                    swarmConfig={state.swarm}
                    limits={state.limits}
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
                    busyJobId={busyJobId}
                    busySwarmId={busySwarmId}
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
                    onSwarmAction={(
                      swarmId: string,
                      action: 'stop' | 'apply' | 'undo' | 'discard',
                      force?: boolean,
                    ) => {
                      void handleSwarmAction(swarmId, action, force);
                    }}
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
        swarm={state?.swarm}
        dispatchMode={state?.dispatch_mode}
        delegationLevel={state?.delegation_level}
        applyPolicy={state?.apply_policy}
        acceptancePolicy={state?.acceptance_policy ?? 'auto'}
        modelChoices={modelChoices}
        modelsLoading={modelsLoading}
        saving={savingSettings}
        onRefreshModels={(b) => void handleRefreshModels(b)}
        onSaveSettings={handleSaveSettings}
        onSetModes={handleSetModes}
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
