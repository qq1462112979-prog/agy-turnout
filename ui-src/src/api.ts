import { App } from '@modelcontextprotocol/ext-apps';
import type {
  ActionConflictError,
  ApplyPolicy,
  DiffResponse,
  DelegationLevel,
  DispatchMode,
  ModelsResponse,
  SaveSettingsArgs,
  TailChunkResponse,
  UiStateResponse,
  ViewMode,
} from './types';

export interface HostBridgeEvents {
  onHostTheme?: (theme: 'light' | 'dark') => void;
  onToolInput?: (args: Record<string, unknown>) => void;
  onToolResult?: (structured: Record<string, unknown>) => void;
}

export class TurnoutApiError extends Error {
  code: string;
  details?: Record<string, unknown>;
  conflicts?: string[];

  constructor(payload: ActionConflictError) {
    super(payload.message);
    this.name = 'TurnoutApiError';
    this.code = payload.code;
    this.details = payload.details;
    this.conflicts = payload.conflicts;
  }
}

interface RawToolResult {
  isError?: boolean;
  content?: Array<{ type?: string; text?: string }>;
  structuredContent?: Record<string, unknown>;
}

// Standalone preview mock state (only used when opened outside Antigravity iframe)
const MOCK_STATE: UiStateResponse = {
  dispatch_mode: 'auto',
  delegation_level: 'balanced',
  apply_policy: 'review',
  routing: { cheap: 'auto', strong: 'auto', ro: 'auto' },
  view_mode: 'monitor',
  default_backend: 'opencode',
  backends: [
    {
      name: 'opencode',
      type: 'opencode',
      enabled: true,
      available: true,
      resolved_command: 'opencode.exe',
      models: {
        cheap: 'opencode/deepseek-v4.1-flash-free',
        strong: 'opencode/deepseek-v4.1-flash-free',
      },
      mode_options: { standalone: true, thinking: false },
      env_present: {},
      reason: null,
    },
    {
      name: 'dsh',
      type: 'dsh',
      enabled: false,
      available: true,
      resolved_command: 'dsh.cmd',
      models: { cheap: 'deepseek-flash', strong: 'deepseek-v4-pro' },
      mode_options: {
        profile: 'headless',
        permission_mode: 'workspace-write',
        approval_policy: 'never',
        provider: 'deepseek-official',
      },
      env_present: { DEEPSEEK_API_KEY: false },
      reason: '未启用',
    },
  ],
  secrets: {
    DEEPSEEK_API_KEY: { configured: false, source: 'none' },
    OPENCODE_API_KEY: { configured: false, source: 'none' },
  },
  adapter_schemas: {
    opencode: {
      type: 'opencode',
      display_name: 'OpenCode',
      options: [
        { key: 'standalone', label: '独立运行', kind: 'boolean', default: true, hint: '启用 --standalone，避免复用外部守护进程' },
        { key: 'thinking', label: '深度思考', kind: 'boolean', default: false, hint: '启用 --thinking 输出思考链' },
        {
          key: 'agent',
          label: 'Agent 角色',
          kind: 'combobox',
          default: '',
          choices: [
            { value: '', label: '默认' },
            { value: 'build', label: 'build' },
            { value: 'plan', label: 'plan' },
          ],
          placeholder: '默认（或输入自定义角色）',
        },
      ],
      secrets: [{ key: 'OPENCODE_API_KEY', label: 'OpenCode Key', required_for_headless: false }],
    },
    dsh: {
      type: 'dsh',
      display_name: 'DSH',
      options: [
        {
          key: 'permission_mode',
          label: '写入权限',
          kind: 'select',
          default: 'workspace-write',
          choices: [
            { value: 'read-only', label: '只读' },
            { value: 'workspace-write', label: '工作区可写' },
          ],
          hint: '仅对 rw 任务生效；ro 任务始终强制只读',
        },
        {
          key: 'approval_policy',
          label: '审批策略',
          kind: 'select',
          default: 'never',
          choices: [
            { value: 'never', label: '自动免审' },
            { value: 'ask', label: '需要确认' },
          ],
          hint: '无头后台委派建议保持「自动免审」',
        },
        {
          key: 'provider',
          label: '模型提供商',
          kind: 'combobox',
          default: 'deepseek-official',
          choices: [{ value: 'deepseek-official', label: 'deepseek-official' }],
          placeholder: 'deepseek-official',
        },
      ],
      secrets: [
        {
          key: 'DEEPSEEK_API_KEY',
          label: 'DeepSeek Key',
          required_for_headless: true,
          hint: 'DSH 无头模式禁用了网页账号登录，需先在下方「本地密钥保险箱」填入 DEEPSEEK_API_KEY。',
        },
      ],
    },
  },
  secret_specs: [
    { key: 'OPENCODE_API_KEY', label: 'OpenCode Key', required_for_headless: false },
    { key: 'DEEPSEEK_API_KEY', label: 'DeepSeek Key', required_for_headless: true },
  ],
  secret_slots: [],
  supports_secret_slots: true,
  jobs: [
    {
      job_id: 'job_demo_01',
      status: 'completed',
      backend: 'opencode',
      model: 'opencode/deepseek-v4.1-flash-free',
      tier: 'cheap',
      mode: 'rw',
      duration_ms: 42800,
      exit_code: 0,
      use_worktree: true,
      changed_files: ['ui-src/src/components/JobListPanel.tsx'],
      summary: '已完成任务列表与详情操作条组件（严格复用 Optical Lens Token）。',
      usage: {
        input_tokens: 14200,
        output_tokens: 2180,
        reasoning_tokens: 640,
        cache_read_tokens: 8192,
        total_tokens: 17020,
        cost: 0,
      },
    },
  ],
  selected: null,
};
MOCK_STATE.selected = MOCK_STATE.jobs[0] ?? null;

class TurnoutBridge {
  private app: App | null = null;
  private connected = false;
  private connectPromise: Promise<void> | null = null;
  private isStandalonePreview = false;

  async connect(events: HostBridgeEvents = {}): Promise<{ standalone: boolean }> {
    if (this.connected) {
      return { standalone: this.isStandalonePreview };
    }
    if (this.connectPromise) {
      await this.connectPromise;
      return { standalone: this.isStandalonePreview };
    }

    this.connectPromise = (async () => {
      const inFrame = typeof window !== 'undefined' && window.parent !== window;
      if (!inFrame) {
        this.isStandalonePreview = true;
        this.connected = true;
        return;
      }

      const app = new App({ name: 'agy-turnout', version: '1.0.0' }, {});
      app.ontoolinput = (input) => {
        const args = (input as { arguments?: Record<string, unknown> } | undefined)?.arguments;
        if (args && typeof args === 'object') {
          events.onToolInput?.(args);
        }
      };
      app.ontoolresult = (result) => {
        const sc = (result as unknown as RawToolResult)?.structuredContent;
        if (sc && typeof sc === 'object') {
          events.onToolResult?.(sc);
        }
      };
      app.onhostcontextchanged = (ctx) => {
        if (ctx.theme === 'light' || ctx.theme === 'dark') {
          events.onHostTheme?.(ctx.theme);
        }
      };

      try {
        await app.connect();
        this.app = app;
        const ctx = app.getHostContext();
        if (ctx?.theme === 'light' || ctx?.theme === 'dark') {
          events.onHostTheme?.(ctx.theme);
        }
      } catch {
        this.isStandalonePreview = true;
      }
      this.connected = true;
    })();

    await this.connectPromise;
    return { standalone: this.isStandalonePreview };
  }

  private async callTool<T>(name: string, args: Record<string, unknown> = {}): Promise<T> {
    if (!this.connected) {
      await this.connect();
    }
    if (this.isStandalonePreview || !this.app) {
      return this.mockCall<T>(name, args);
    }
    const raw = (await this.app.callServerTool({
      name,
      arguments: args,
    })) as unknown as RawToolResult;

    const sc = raw?.structuredContent ?? {};
    if (raw?.isError) {
      const errObj = (sc.error as Record<string, unknown> | undefined) ?? {};
      const details = (errObj.details as Record<string, unknown> | undefined) ?? undefined;
      const conflicts = Array.isArray(details?.conflicts)
        ? (details.conflicts as string[])
        : undefined;
      const fallbackText =
        raw.content?.map((c) => c.text ?? '').join('\n').trim() || '调用失败';
      throw new TurnoutApiError({
        code: String(errObj.code ?? 'TOOL_ERROR'),
        message: String(errObj.message ?? fallbackText),
        details,
        conflicts,
      });
    }
    return sc as T;
  }

  private mockCall<T>(name: string, args: Record<string, unknown>): T {
    if (name === 'turnout_ui_state') {
      const jobId = typeof args.job_id === 'string' ? args.job_id : null;
      const selected =
        (jobId ? MOCK_STATE.jobs.find((j) => j.job_id === jobId) : MOCK_STATE.jobs[0]) ?? null;
      return { ...MOCK_STATE, selected } as T;
    }
    if (name === 'turnout_ui_set_modes') {
      if (args.dispatch_mode === 'auto' || args.dispatch_mode === 'manual') {
        MOCK_STATE.dispatch_mode = args.dispatch_mode;
      }
      if (args.view_mode === 'minimal' || args.view_mode === 'monitor') {
        MOCK_STATE.view_mode = args.view_mode;
      }
      if (
        args.delegation_level === 'conservative' ||
        args.delegation_level === 'balanced' ||
        args.delegation_level === 'aggressive' ||
        args.delegation_level === 'max'
      ) {
        MOCK_STATE.delegation_level = args.delegation_level;
      }
      if (args.apply_policy === 'review' || args.apply_policy === 'auto_apply') {
        MOCK_STATE.apply_policy = args.apply_policy;
      }
      return {
        dispatch_mode: MOCK_STATE.dispatch_mode,
        delegation_level: MOCK_STATE.delegation_level ?? 'balanced',
        apply_policy: MOCK_STATE.apply_policy ?? 'review',
        view_mode: MOCK_STATE.view_mode,
      } as T;
    }
    if (name === 'turnout_ui_tail') {
      return {
        job_id: String(args.job_id ?? 'job_demo_01'),
        offset: 0,
        next_offset: 128,
        size: 128,
        eof: true,
        chunk: '[demo] 离线预览模式：打开 Antigravity 插件面板即可连接实时后端任务日志。\n',
        status: 'completed',
      } as T;
    }
    if (name === 'turnout_ui_diff') {
      return {
        job_id: String(args.job_id ?? 'job_demo_01'),
        changed_files: ['ui-src/src/components/JobListPanel.tsx'],
        diff: '--- a/ui-src/src/components/JobListPanel.tsx\n+++ b/ui-src/src/components/JobListPanel.tsx\n@@ -1,2 +1,3 @@\n+export function JobListPanel() {}\n',
        truncated: false,
        worktree_active: true,
      } as T;
    }
    if (name === 'turnout_ui_models') {
      return {
        backend: String(args.backend ?? 'opencode'),
        models: ['opencode/deepseek-v4.1-flash-free', 'opencode/glm-4.7-free'],
        source: 'mock',
        secrets: MOCK_STATE.secrets,
        secret_slots: MOCK_STATE.secret_slots ?? [],
      } as T;
    }
    if (name === 'turnout_ui_save_settings') {
      if (typeof args.default_backend === 'string') {
        MOCK_STATE.default_backend = args.default_backend;
      }
      if (args.routing && typeof args.routing === 'object') {
        const routing = (MOCK_STATE.routing ??= { cheap: 'auto', strong: 'auto', ro: 'auto' });
        const incoming = args.routing as Record<string, unknown>;
        if (typeof incoming.cheap === 'string') routing.cheap = incoming.cheap;
        if (typeof incoming.strong === 'string') routing.strong = incoming.strong;
        if (typeof incoming.ro === 'string') routing.ro = incoming.ro;
      }
      const slots = (MOCK_STATE.secret_slots ??= []);
      if (args.secret_action === 'add' && typeof args.secret_key === 'string') {
        const envKey = args.secret_key.trim().toUpperCase();
        const scope = typeof args.secret_backend === 'string' && args.secret_backend ? args.secret_backend : '*';
        slots.forEach((s) => {
          if (s.backend === scope && s.env_key === envKey) s.active = false;
        });
        slots.push({
          id: `sec_${Math.random().toString(16).slice(2, 10)}`,
          backend: scope,
          env_key: envKey,
          label: typeof args.secret_label === 'string' && args.secret_label.trim() ? args.secret_label.trim() : '默认',
          active: true,
          configured: true,
          source: 'vault',
        });
      } else if (args.secret_action === 'activate' && typeof args.secret_id === 'string') {
        const target = slots.find((s) => s.id === args.secret_id);
        if (target) {
          slots.forEach((s) => {
            if (s.backend === target.backend && s.env_key === target.env_key) {
              s.active = s.id === target.id;
            }
          });
        }
      } else if (args.secret_action === 'delete' && typeof args.secret_id === 'string') {
        const idx = slots.findIndex((s) => s.id === args.secret_id);
        if (idx >= 0) slots.splice(idx, 1);
      }
      return { saved: true, routing: MOCK_STATE.routing } as T;
    }
    return { ok: true } as T;
  }

  getState(jobId?: string): Promise<UiStateResponse> {
    return this.callTool<UiStateResponse>(
      'turnout_ui_state',
      jobId ? { job_id: jobId } : {}
    );
  }

  tailLog(jobId: string, offset = 0, limitBytes = 65536): Promise<TailChunkResponse> {
    return this.callTool<TailChunkResponse>('turnout_ui_tail', {
      job_id: jobId,
      offset,
      limit_bytes: limitBytes,
    });
  }

  getDiff(jobId: string): Promise<DiffResponse> {
    return this.callTool<DiffResponse>('turnout_ui_diff', { job_id: jobId });
  }

  stopJob(jobId: string): Promise<Record<string, unknown>> {
    return this.callTool('turnout_ui_stop', { job_id: jobId });
  }

  applyJob(jobId: string, force = false): Promise<Record<string, unknown>> {
    return this.callTool('turnout_ui_apply', { job_id: jobId, force });
  }

  undoJob(jobId: string, force = false): Promise<Record<string, unknown>> {
    return this.callTool('turnout_ui_undo', { job_id: jobId, force });
  }

  discardJob(jobId: string): Promise<Record<string, unknown>> {
    return this.callTool('turnout_ui_discard', { job_id: jobId });
  }

  setModes(params: {
    dispatch_mode?: DispatchMode;
    delegation_level?: DelegationLevel;
    apply_policy?: ApplyPolicy;
    view_mode?: ViewMode;
  }): Promise<{
    dispatch_mode: DispatchMode;
    delegation_level?: DelegationLevel;
    apply_policy?: ApplyPolicy;
    view_mode: ViewMode;
  }> {
    return this.callTool('turnout_ui_set_modes', params);
  }

  listModels(backend: string): Promise<ModelsResponse> {
    return this.callTool<ModelsResponse>('turnout_ui_models', { backend });
  }

  saveSettings(args: SaveSettingsArgs): Promise<Record<string, unknown>> {
    return this.callTool('turnout_ui_save_settings', args as Record<string, unknown>);
  }
}

export const turnoutApi = new TurnoutBridge();
