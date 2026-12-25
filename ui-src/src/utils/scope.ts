import type {
  ApplyPolicy,
  ConversationSummary,
  DispatchMode,
  JobRecord,
  WorkspaceSummary,
} from '../types';

export type JobScope = 'conversation' | 'workspace' | 'all';

export const VIEW_OPTIONS = [
  { value: 'minimal', label: '任务' },
  { value: 'monitor', label: '监控' },
] as const;

export const SCOPE_OPTIONS = [
  { value: 'conversation', label: '当前对话' },
  { value: 'workspace', label: '当前项目' },
  { value: 'all', label: '全部' },
] as const;

export const SCOPE_PICKER_WIDTH_CLASS = 'w-[192px] min-w-0 overflow-hidden';

export const DISPATCH_MODE_LABELS: Record<DispatchMode, string> = {
  auto: '自主派发',
  manual: '仅手动',
};

export const APPLY_POLICY_LABELS: Record<ApplyPolicy, string> = {
  review: '先审后合',
  auto: '验证后自动合入',
};

export function normalizePathKey(p?: string | null): string {
  return (p ?? '').trim().replace(/\\/g, '/').replace(/\/+$/, '').toLowerCase();
}

export function shortConvId(id: string): string {
  return `#${id.slice(0, 8)}`;
}

export function asStringArray(value: unknown): string[] {
  if (!Array.isArray(value)) return [];
  return value.filter((item): item is string => typeof item === 'string');
}

export function repoBaseName(p?: string | null): string {
  const normalized = (p ?? '').trim().replace(/\\/g, '/').replace(/\/+$/, '');
  if (!normalized) return '';
  const segments = normalized.split('/');
  return segments[segments.length - 1] || normalized;
}

export function buildConversationOptions(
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

export function buildWorkspaceOptions(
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

export function findConversationRoot(
  options: ConversationSummary[],
  convId: string | null,
): string | null {
  if (!convId) return null;
  const entry = options.find((c) => c.conversation_id === convId);
  return entry?.workspace_root || entry?.repo_root || null;
}

export function isActiveJobStatus(status: string | null | undefined): boolean {
  return status === 'running';
}

export function isTerminalJobStatus(status: string | null | undefined): boolean {
  return !isActiveJobStatus(status);
}
