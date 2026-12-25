import type {
  ChangeFingerprint,
  JobRecord,
  JobStatus,
  JobUsage,
  SwarmSummary,
  TurnoutErrorPayload,
} from '../types';

export interface StatusMeta {
  label: string;
  dotClass: string;
  textClass: string;
}

export const STATUS_META: Record<JobStatus, StatusMeta> = {
  queued: { label: '排队中', dotClass: 'bg-status-info', textClass: 'text-status-info' },
  running: { label: '运行中', dotClass: 'bg-status-info', textClass: 'text-status-info' },
  completed: { label: '已完成', dotClass: 'bg-status-success', textClass: 'text-status-success' },
  applied: { label: '已应用', dotClass: 'bg-status-success', textClass: 'text-status-success' },
  reverted: { label: '已撤回', dotClass: 'bg-status-warning', textClass: 'text-status-warning' },
  timed_out: { label: '已超时', dotClass: 'bg-status-warning', textClass: 'text-status-warning' },
  stopped: { label: '已停止', dotClass: 'bg-ink-muted', textClass: 'text-ink-muted' },
  discarded: { label: '已丢弃', dotClass: 'bg-ink-subtle', textClass: 'text-ink-subtle' },
  failed: { label: '失败', dotClass: 'bg-status-danger', textClass: 'text-status-danger' },
};

export function getStatusMeta(status: string): StatusMeta {
  return (
    STATUS_META[status as JobStatus] ?? {
      label: status,
      dotClass: 'bg-ink-muted',
      textClass: 'text-ink-muted',
    }
  );
}

export function formatSwarmIntensity(intensity?: string): string {
  switch (intensity) {
    case 'light':
      return '轻度';
    case 'standard':
      return '标准';
    case 'turbo':
      return '高强';
    case 'off':
    default:
      return '关闭';
  }
}

export function formatDuration(ms?: number | null): string {
  if (ms === null || ms === undefined || !Number.isFinite(ms) || ms < 0) return '—';
  if (ms < 1000) return `${Math.round(ms)}ms`;
  // Round total seconds first so 119.96s becomes "2m 0s" instead of "1m 60s".
  const totalSec = Math.round(ms / 1000);
  if (totalSec < 60) return `${(ms / 1000).toFixed(1)}s`;
  const min = Math.floor(totalSec / 60);
  const rem = totalSec % 60;
  return `${min}m ${rem}s`;
}

export function formatElapsed(createdAtSec?: number | null, nowMs?: number): string {
  if (createdAtSec === null || createdAtSec === undefined || !Number.isFinite(createdAtSec) || createdAtSec <= 0) {
    return '—';
  }
  const elapsedMs = Math.max(0, (nowMs ?? Date.now()) - createdAtSec * 1000);
  const totalSec = Math.floor(elapsedMs / 1000);
  const hours = Math.floor(totalSec / 3600);
  const minutes = Math.floor((totalSec % 3600) / 60);
  const seconds = totalSec % 60;
  if (hours >= 1) {
    return `${hours}:${pad2(minutes)}:${pad2(seconds)}`;
  }
  return `${pad2(minutes)}:${pad2(seconds)}`;
}

export function formatTps(tps?: number | null): string {
  if (tps === null || tps === undefined || !Number.isFinite(tps) || tps <= 0) return '—';
  return `${tps.toFixed(1)} tok/s`;
}

export function formatErrorBadge(
  error?: TurnoutErrorPayload | null,
  errorCode?: string | null,
): string | null {
  const code = error?.code;
  if (code === 'ORPHANED_JOB') return '连接失联';
  if (code === 'SUBAGENT_LIMIT_REACHED') return '额度受限';
  if (code === 'APPLY_CONFLICT') return '合入冲突';
  if (code === 'OUT_OF_SCOPE_EDIT' || errorCode === 'OUT_OF_SCOPE_EDIT') return '越界拦截';
  if (code === 'STATIC_CHECK_FAILED' || errorCode === 'STATIC_CHECK_FAILED') return '体检未过';
  if (code === 'ACCEPTANCE_REVIEW_REQUIRED' || errorCode === 'ACCEPTANCE_REVIEW_REQUIRED') {
    return '待审阅合入';
  }
  if (errorCode === 'monitor_restart') return '监控重启';
  if (errorCode === 'background_wait_grace_exit') return '后台宽限退出';
  if (code === 'TIMEOUT' || errorCode === 'idle' || errorCode === 'max_steps') {
    if (errorCode === 'idle') return '静默超时';
    if (errorCode === 'max_steps') return '步数触顶';
    if (code === 'TIMEOUT') return '执行超时';
  }
  if (code === 'RECURSION_LIMIT') return '递归拦截';
  if (code === 'ADAPTER_ERROR') return '适配器异常';
  return code || null;
}

export type AcceptanceBadgeTone = 'danger' | 'warning' | 'neutral' | 'success';

export interface AcceptanceBadge {
  key: string;
  label: string;
  tone: AcceptanceBadgeTone | 'error';
  title?: string;
}

export function getAcceptanceBadgeClass(tone: AcceptanceBadgeTone | 'error'): string {
  if (tone === 'danger' || tone === 'error') return 'bg-status-danger/10 text-status-danger';
  if (tone === 'warning') return 'bg-status-warning/10 text-status-warning';
  if (tone === 'success') return 'bg-status-success/10 text-status-success';
  return 'bg-ink-subtle/10 text-ink-muted';
}

export function getAcceptanceBadges(
  job: Pick<
    JobRecord,
    | 'change_fingerprint'
    | 'out_of_scope_files'
    | 'static_check'
    | 'error_code'
    | 'acceptance_report'
    | 'acceptance_risk'
    | 'status'
  >,
): AcceptanceBadge[] {
  const flags = new Set(job.change_fingerprint?.flags ?? []);
  const badges: AcceptanceBadge[] = [];
  const seen = new Set<string>();
  const pushBadge = (badge: AcceptanceBadge) => {
    if (seen.has(badge.key)) return;
    seen.add(badge.key);
    badges.push(badge);
  };
  if (
    flags.has('OUT_OF_SCOPE_EDIT') ||
    (job.out_of_scope_files?.length ?? 0) > 0 ||
    job.error_code === 'OUT_OF_SCOPE_EDIT'
  ) {
    pushBadge({ key: 'OUT_OF_SCOPE_EDIT', label: '越界', tone: 'warning' });
  }
  if (
    flags.has('STATIC_CHECK_FAILED') ||
    (job.static_check != null && !job.static_check.passed) ||
    job.error_code === 'STATIC_CHECK_FAILED'
  ) {
    pushBadge({ key: 'STATIC_CHECK_FAILED', label: '体检未过', tone: 'error' });
  }
  const acceptanceRisk = job.acceptance_risk ?? null;
  if (
    job.error_code === 'ACCEPTANCE_REVIEW_REQUIRED' ||
    (job.status === 'completed' && acceptanceRisk?.requires_review_before_apply === true)
  ) {
    pushBadge({
      key: 'ACCEPTANCE_REVIEW_REQUIRED',
      label: '待审阅合入',
      tone: 'warning',
      title:
        acceptanceRisk?.risk_level === 'high'
          ? '先审后合：高风险变更已暂停合入，请审阅 Diff 与影响面后再应用'
          : '先审后合：已暂停自动合入，请审阅 Diff 与影响面后再应用',
    });
  }
  const verdict = job.acceptance_report?.verdict;
  if (verdict === 'fail') {
    pushBadge({
      key: 'ACCEPTANCE_FAILED',
      label: '业务未达标',
      tone: 'danger',
      title: '独立审查判定业务验收未通过',
    });
  } else if (verdict === 'needs_verify') {
    pushBadge({
      key: 'ACCEPTANCE_NEEDS_VERIFY',
      label: '待实测',
      tone: 'warning',
      title: '存在尚未实测核验的业务验收项',
    });
  } else if (verdict === 'self_reported') {
    pushBadge({
      key: 'ACCEPTANCE_SELF_REPORTED',
      label: '仅自检',
      tone: 'neutral',
      title: '子代理自检通过，尚未经过独立审查核验',
    });
  } else if (verdict === 'pass') {
    pushBadge({
      key: 'ACCEPTANCE_PASSED',
      label: '业务通过',
      tone: 'success',
      title: '独立审查逐条核验通过',
    });
  }
  if (flags.has('TESTS_MODIFIED')) {
    pushBadge({ key: 'TESTS_MODIFIED', label: '改测试', tone: 'warning' });
  }
  if (flags.has('LARGE_DELETION')) {
    pushBadge({ key: 'LARGE_DELETION', label: '大删', tone: 'warning' });
  }
  return badges;
}

export function getSwarmRiskBadges(
  swarm: Pick<
    SwarmSummary,
    | 'risk_flags'
    | 'out_of_scope_count'
    | 'static_check_failed_count'
    | 'acceptance_failed_count'
    | 'acceptance_needs_verify_count'
  >,
): AcceptanceBadge[] {
  const flags = new Set(swarm.risk_flags ?? []);
  const badges: AcceptanceBadge[] = [];
  const seen = new Set<string>();
  const pushBadge = (badge: AcceptanceBadge) => {
    if (seen.has(badge.key)) return;
    seen.add(badge.key);
    badges.push(badge);
  };
  if (flags.has('OUT_OF_SCOPE_EDIT') || (swarm.out_of_scope_count ?? 0) > 0) {
    pushBadge({ key: 'OUT_OF_SCOPE_EDIT', label: '越界', tone: 'warning' });
  }
  if (flags.has('STATIC_CHECK_FAILED') || (swarm.static_check_failed_count ?? 0) > 0) {
    pushBadge({ key: 'STATIC_CHECK_FAILED', label: '体检未过', tone: 'error' });
  }
  const acceptanceFailedCount = swarm.acceptance_failed_count ?? 0;
  if (flags.has('ACCEPTANCE_FAILED') || acceptanceFailedCount > 0) {
    pushBadge({
      key: 'ACCEPTANCE_FAILED',
      label: acceptanceFailedCount > 0 ? `业务未达标 ×${acceptanceFailedCount}` : '业务未达标',
      tone: 'danger',
      title: '存在业务验收未达标的子任务',
    });
  }
  const acceptanceNeedsVerifyCount = swarm.acceptance_needs_verify_count ?? 0;
  if (flags.has('ACCEPTANCE_NEEDS_VERIFY') || acceptanceNeedsVerifyCount > 0) {
    pushBadge({
      key: 'ACCEPTANCE_NEEDS_VERIFY',
      label: acceptanceNeedsVerifyCount > 0 ? `待实测 ×${acceptanceNeedsVerifyCount}` : '待实测',
      tone: 'warning',
      title: '存在待实测确认的子任务',
    });
  }
  if (flags.has('TESTS_MODIFIED')) {
    pushBadge({ key: 'TESTS_MODIFIED', label: '改测试', tone: 'warning' });
  }
  if (flags.has('LARGE_DELETION')) {
    pushBadge({ key: 'LARGE_DELETION', label: '大删', tone: 'warning' });
  }
  return badges;
}

export function formatDiffStatCompact(fp?: ChangeFingerprint | null): string {
  if (!fp || fp.files_changed <= 0) return '';
  return `+${fp.total_added}/-${fp.total_deleted} · ${fp.files_changed}文件`;
}

export function formatStaticIssueKind(kind: string): string {
  if (kind === 'conflict_marker') return '冲突标记';
  if (kind === 'python_syntax') return 'Py语法';
  if (kind === 'json_syntax') return 'JSON语法';
  return kind;
}

export function formatTokens(n?: number | null): string {
  if (n === null || n === undefined || Number.isNaN(n)) return '0';
  if (n >= 1_000_000) return `${(n / 1_000_000).toFixed(2)}M`;
  if (n >= 1_000) return `${(n / 1_000).toFixed(1)}k`;
  return String(Math.round(n));
}

export function getJobNonCacheTokens(usage?: JobUsage | null): number {
  if (typeof usage?.total_tokens === 'number' && Number.isFinite(usage.total_tokens)) {
    return Math.max(0, usage.total_tokens);
  }
  return (
    (usage?.input_tokens ?? 0) +
    (usage?.output_tokens ?? 0) +
    (usage?.reasoning_tokens ?? 0)
  );
}

export function getJobCacheReadTokens(usage?: JobUsage | null): number {
  return Math.max(0, usage?.cache_read_tokens ?? 0);
}

interface UsageWithCacheHitRate extends JobUsage {
  cache_hit_rate?: number | null;
}

export function getJobCacheHitRate(job?: { usage?: JobUsage | null } | null): number | null {
  const usage = job?.usage as UsageWithCacheHitRate | null | undefined;
  if (!usage) return null;
  if (
    typeof usage.cache_hit_rate === 'number' &&
    Number.isFinite(usage.cache_hit_rate) &&
    usage.cache_hit_rate >= 0
  ) {
    return Math.min(1, usage.cache_hit_rate);
  }
  const cacheRead = getJobCacheReadTokens(usage);
  const nonCache = getJobNonCacheTokens(usage);
  const denom = nonCache + cacheRead;
  if (denom <= 0) return null;
  return cacheRead / denom;
}

export function formatCacheHitRate(rate?: number | null): string {
  if (rate === null || rate === undefined || !Number.isFinite(rate) || rate < 0) return '—';
  return `${(Math.min(1, rate) * 100).toFixed(1)}%`;
}

export function formatShortId(jobId: string): string {
  const parts = jobId.split('_');
  const tail = parts[parts.length - 1];
  return tail && tail.length >= 6 ? tail.slice(0, 8) : jobId.slice(0, 12);
}

function pad2(n: number): string {
  return n < 10 ? `0${n}` : String(n);
}

export function formatTimestamp(epochSec?: number | null): string {
  if (epochSec === null || epochSec === undefined || !Number.isFinite(epochSec) || epochSec <= 0) {
    return '';
  }
  const d = new Date(epochSec * 1000);
  if (Number.isNaN(d.getTime())) return '';
  const now = new Date();
  const hhmm = `${pad2(d.getHours())}:${pad2(d.getMinutes())}`;
  const sameYear = d.getFullYear() === now.getFullYear();
  const sameDay = sameYear && d.getMonth() === now.getMonth() && d.getDate() === now.getDate();
  if (sameDay) {
    return `${hhmm}:${pad2(d.getSeconds())}`;
  }
  if (sameYear) {
    return `${pad2(d.getMonth() + 1)}-${pad2(d.getDate())} ${hhmm}`;
  }
  return `${d.getFullYear()}-${pad2(d.getMonth() + 1)}-${pad2(d.getDate())} ${hhmm}`;
}

export function formatFullTimestamp(epochSec?: number | null): string {
  if (epochSec === null || epochSec === undefined || !Number.isFinite(epochSec) || epochSec <= 0) {
    return '';
  }
  const d = new Date(epochSec * 1000);
  if (Number.isNaN(d.getTime())) return '';
  return `${d.getFullYear()}-${pad2(d.getMonth() + 1)}-${pad2(d.getDate())} ${pad2(d.getHours())}:${pad2(d.getMinutes())}:${pad2(d.getSeconds())}`;
}

export function canApplyJob(job: JobRecord): boolean {
  if (job.mode === 'ro') return false;
  const handedOffTo = (job as JobRecord & { worktree_handed_off_to?: string | null })
    .worktree_handed_off_to;
  if (handedOffTo) return false;
  if (
    Array.isArray(job.changed_files) &&
    job.changed_files.length === 0 &&
    !job.partial_changes &&
    !job.has_recoverable_changes
  ) {
    return false;
  }
  if (typeof job.can_apply === 'boolean') return job.can_apply;
  const hasWorktree = Boolean(job.worktree_path || job.use_worktree);
  const hasChanges = (job.changed_files?.length ?? 0) > 0 || Boolean(job.partial_changes);
  return (
    hasWorktree &&
    hasChanges &&
    (job.status === 'completed' ||
      job.status === 'reverted' ||
      job.status === 'timed_out' ||
      job.status === 'stopped')
  );
}

export function isPartialSalvageJob(job: JobRecord): boolean {
  return (job.status === 'timed_out' || job.status === 'stopped') && canApplyJob(job);
}

export function isReapplyJob(job: JobRecord): boolean {
  return job.status === 'reverted' && canApplyJob(job);
}

export function canUndoJob(job: JobRecord): boolean {
  if (job.mode === 'ro') return false;
  if (typeof job.can_undo === 'boolean') return job.can_undo;
  return job.status === 'applied';
}

export function canDiscardJob(job: JobRecord): boolean {
  if (typeof job.can_discard === 'boolean') return job.can_discard;
  const hasWorktree = Boolean(job.worktree_path || job.use_worktree);
  return (
    hasWorktree &&
    ['completed', 'reverted', 'timed_out', 'stopped', 'failed'].includes(job.status)
  );
}

export async function copyTextSafe(text: string): Promise<boolean> {
  try {
    if (navigator.clipboard && window.isSecureContext) {
      await navigator.clipboard.writeText(text);
      return true;
    }
  } catch {
    // Fallback below for restricted iframe sandboxes
  }
  try {
    const ta = document.createElement('textarea');
    ta.value = text;
    ta.style.position = 'fixed';
    ta.style.opacity = '0';
    document.body.appendChild(ta);
    ta.select();
    const ok = document.execCommand('copy');
    document.body.removeChild(ta);
    return ok;
  } catch {
    return false;
  }
}
