import { useCallback, useEffect, useRef, useState } from 'react';
import { turnoutApi } from '../api';
import type { ViewerTab } from '../components/LogDiffViewer';
import type { OpticalToastType } from '../optical/core/optical-engine';
import type { DiffResponse, JobRecord, LogEvent, ViewMode } from '../types';
import { isActiveJobStatus, isTerminalJobStatus } from '../utils/scope';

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

type UseJobDetailsParams = {
  activeInspectedJob: JobRecord | null;
  activeLogJobId: string | null;
  isInlineMode: boolean;
  monitorSelectedJob: JobRecord | null;
  pinMonitorJob: (jobId: string) => void;
  pushToast: (type: OpticalToastType, title: string, description?: string) => void;
  refreshState: (overrideJobId?: string | null, silent?: boolean) => Promise<void>;
  viewMode: ViewMode | undefined;
};

export function useJobDetails({
  activeInspectedJob,
  activeLogJobId,
  isInlineMode,
  monitorSelectedJob,
  pinMonitorJob,
  pushToast,
  refreshState,
  viewMode,
}: UseJobDetailsParams) {
  const [viewerTab, setViewerTab] = useState<ViewerTab>('summary');

  // Per-job caches so collapsing accordion cards keep stable content mid-close (zero jump)
  const [logsByJob, setLogsByJob] = useState<Record<string, LogCacheEntry>>({});
  const [logLoadingId, setLogLoadingId] = useState<string | null>(null);
  const [diffsByJob, setDiffsByJob] = useState<Record<string, DiffResponse>>({});
  const [diffLoadingId, setDiffLoadingId] = useState<string | null>(null);
  const [summaryLoading, setSummaryLoading] = useState(false);

  const logsByJobRef = useRef(logsByJob);
  const logQueuesRef = useRef<Record<string, Promise<void>>>({});
  const logSeqRef = useRef(0);
  const logAppliedSeqRef = useRef<Record<string, number>>({});
  const logInFlightRef = useRef<Record<string, boolean>>({});
  const logPendingFollowupRef = useRef<Record<string, boolean>>({});
  const loadLogsRef = useRef<(jobId: string, reset: boolean) => Promise<void>>(async () => {});
  const activeLogJobIdRef = useRef<string | null>(null);
  const manualTabJobIdRef = useRef<string | null>(null);

  logsByJobRef.current = logsByJob;
  activeLogJobIdRef.current = activeLogJobId;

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
      if (!isInlineMode && viewMode === 'monitor' && activeInspectedJob?.job_id) {
        pinMonitorJob(activeInspectedJob.job_id);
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
      pinMonitorJob,
      viewMode,
    ],
  );

  // Smart default tab per followed job in Monitor View (preserve manual choices on same job)
  useEffect(() => {
    if (isInlineMode) return;
    if (viewMode !== 'monitor' || !monitorSelectedJob) return;
    const jid = monitorSelectedJob.job_id;
    if (manualTabJobIdRef.current === jid) return;
    manualTabJobIdRef.current = null;
    const targetTab: ViewerTab = monitorSelectedJob.status === 'running' ? 'logs' : 'summary';
    setViewerTab(targetTab);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [isInlineMode, viewMode, monitorSelectedJob?.job_id]);

  return {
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
  };
}
