import { App } from '@modelcontextprotocol/ext-apps';
import type {
  AcceptancePolicy,
  ActionConflictError,
  ApplyPolicy,
  ConversationSummary,
  DiffResponse,
  DelegationLevel,
  DispatchMode,
  ModelsResponse,
  RouteTarget,
  RoutingConfig,
  SaveSettingsArgs,
  SwarmConfig,
  SwarmIntensity,
  TailChunkResponse,
  UiStateResponse,
  ViewMode,
  WorkspaceSummary,
} from './types';

export function normalizeRouting(raw: unknown): RoutingConfig {
  const src =
    raw && typeof raw === 'object' && !Array.isArray(raw)
      ? (raw as Record<string, unknown>)
      : {};
  const defaults: RoutingConfig = {
    cheap: { backend: 'auto', model: '' },
    strong: { backend: 'auto', model: '' },
    ro: { backend: 'follow_cheap', model: '' },
  };
  const normalizeTarget = (value: unknown, fallback: RouteTarget): RouteTarget => {
    if (typeof value === 'string') {
      const backend = value.trim();
      return backend ? { backend, model: '' } : { ...fallback };
    }
    if (value && typeof value === 'object' && !Array.isArray(value)) {
      const obj = value as Record<string, unknown>;
      const backend =
        typeof obj.backend === 'string' && obj.backend.trim()
          ? obj.backend.trim()
          : fallback.backend;
      const model =
        typeof obj.model === 'string' && obj.model.trim() ? obj.model.trim() : fallback.model;
      return { backend, model };
    }
    return { ...fallback };
  };
  return {
    cheap: normalizeTarget(src.cheap, defaults.cheap),
    strong: normalizeTarget(src.strong, defaults.strong),
    ro: normalizeTarget(src.ro, defaults.ro),
  };
}

const SWARM_INTENSITIES: readonly SwarmIntensity[] = ['off', 'light', 'standard', 'turbo'];
const ACCEPTANCE_POLICIES: readonly AcceptancePolicy[] = ['auto', 'fast', 'standard', 'strict'];

function normalizeAcceptancePolicy(raw: unknown): AcceptancePolicy {
  return typeof raw === 'string' && (ACCEPTANCE_POLICIES as readonly string[]).includes(raw)
    ? (raw as AcceptancePolicy)
    : 'auto';
}

export function normalizeSwarmConfig(raw: unknown): SwarmConfig {
  const defaults: SwarmConfig = {
    intensity: 'off',
    max_concurrency: 4,
    strict_file_lock: true,
  };
  if (!raw || typeof raw !== 'object' || Array.isArray(raw)) {
    return defaults;
  }
  const obj = raw as Record<string, unknown>;
  const intensity =
    typeof obj.intensity === 'string' &&
    (SWARM_INTENSITIES as readonly string[]).includes(obj.intensity)
      ? (obj.intensity as SwarmIntensity)
      : defaults.intensity;
  const maxConcurrency =
    typeof obj.max_concurrency === 'number' &&
    Number.isFinite(obj.max_concurrency) &&
    obj.max_concurrency >= 1 &&
    obj.max_concurrency <= 8
      ? Math.round(obj.max_concurrency)
      : defaults.max_concurrency;
  const strictFileLock =
    typeof obj.strict_file_lock === 'boolean' ? obj.strict_file_lock : defaults.strict_file_lock;
  return {
    intensity,
    max_concurrency: maxConcurrency,
    strict_file_lock: strictFileLock,
  };
}

export type HostSurface = 'panel' | 'inline' | 'unknown';

export interface HostBridgeEvents {
  onHostTheme?: (theme: 'light' | 'dark') => void;
  onHostSurface?: (surface: HostSurface) => void;
  onToolInput?: (args: Record<string, unknown>, surface: HostSurface) => void;
  onToolResult?: (structured: Record<string, unknown>, surface: HostSurface) => void;
}

function detectHostSurface(ctx: unknown): HostSurface {
  if (!ctx || typeof ctx !== 'object') {
    return 'unknown';
  }
  const maxHeight = (ctx as { containerDimensions?: { maxHeight?: unknown } }).containerDimensions
    ?.maxHeight;
  if (typeof maxHeight === 'number' && maxHeight > 0) {
    return 'inline';
  }
  return 'panel';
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

function normalizeConversations(raw: unknown): ConversationSummary[] {
  if (!Array.isArray(raw)) {
    return [];
  }
  const items: ConversationSummary[] = [];
  for (const entry of raw) {
    if (!entry || typeof entry !== 'object' || Array.isArray(entry)) {
      continue;
    }
    const obj = entry as Record<string, unknown>;
    if (typeof obj.conversation_id !== 'string' || !obj.conversation_id) {
      continue;
    }
    const count = typeof obj.count === 'number' && Number.isFinite(obj.count) ? obj.count : 0;
    const lastAt =
      typeof obj.last_at === 'number' && Number.isFinite(obj.last_at) ? obj.last_at : 0;
    const repoRoot = typeof obj.repo_root === 'string' ? obj.repo_root : null;
    const workspaceRoot =
      typeof obj.workspace_root === 'string' && obj.workspace_root.trim()
        ? obj.workspace_root
        : null;
    const titleHint =
      typeof obj.title_hint === 'string' && obj.title_hint.trim() ? obj.title_hint : null;
    const title =
      typeof obj.title === 'string' && obj.title.trim() ? obj.title.trim() : null;
    items.push({
      conversation_id: obj.conversation_id,
      count,
      last_at: lastAt,
      repo_root: repoRoot,
      workspace_root: workspaceRoot,
      title_hint: titleHint,
      title,
    });
  }
  return items;
}

export function normalizeWorkspaces(raw: unknown): WorkspaceSummary[] {
  if (!Array.isArray(raw)) {
    return [];
  }
  const items: WorkspaceSummary[] = [];
  for (const entry of raw) {
    if (!entry || typeof entry !== 'object' || Array.isArray(entry)) {
      continue;
    }
    const obj = entry as Record<string, unknown>;
    if (typeof obj.repo_root !== 'string' || !obj.repo_root.trim()) {
      continue;
    }
    const count = typeof obj.count === 'number' && Number.isFinite(obj.count) ? obj.count : 0;
    const lastAt =
      typeof obj.last_at === 'number' && Number.isFinite(obj.last_at) ? obj.last_at : 0;
    const name =
      typeof obj.name === 'string' && obj.name.trim() ? obj.name : obj.repo_root;
    items.push({
      repo_root: obj.repo_root,
      name,
      count,
      last_at: lastAt,
    });
  }
  return items;
}

// Standalone preview mock state (only used when opened outside Antigravity iframe)
const MOCK_STATE: UiStateResponse = {
  dispatch_mode: 'auto',
  delegation_level: 'balanced',
  apply_policy: 'review',
  acceptance_policy: 'auto',
  routing: {
    cheap: { backend: 'auto', model: '' },
    strong: { backend: 'auto', model: '' },
    ro: { backend: 'follow_cheap', model: '' },
  },
  limits: { idle_timeout_sec: 90, default_timeout_sec: 300, max_steps: 0, headless_preamble: true },
  swarm: { intensity: 'off', max_concurrency: 4, strict_file_lock: true },
  swarms: [],
  view_mode: 'monitor',
  default_backend: 'demo-cli-a',
  active_conversation_id: 'conv_demo_01',
  conversations: [
    {
      conversation_id: 'conv_demo_01',
      count: 1,
      last_at: Date.now() / 1000,
      repo_root: 'demo-repo',
    },
  ],
  backends: [
    {
      name: 'demo-cli-a',
      type: 'demo-cli',
      enabled: true,
      available: true,
      resolved_command: 'demo-cli-a',
      models: {
        cheap: 'demo-model-a',
        strong: 'demo-model-b',
      },
      default_model: '',
      mode_options: { fast: false, profile: 'default' },
      env_present: { DEMO_CLI_API_KEY: false },
      reason: null,
    },
    {
      name: 'demo-cli-b',
      type: 'demo-cli',
      enabled: false,
      available: true,
      resolved_command: 'demo-cli-b',
      models: { cheap: 'demo-model-c', strong: 'demo-model-d' },
      default_model: '',
      mode_options: { verbose: false, format: 'text' },
      env_present: { DEMO_ALT_API_KEY: false },
      reason: '未启用',
    },
  ],
  secrets: {
    DEMO_CLI_API_KEY: { configured: false, source: 'none' },
    DEMO_ALT_API_KEY: { configured: false, source: 'none' },
  },
  adapter_schemas: {
    'demo-cli-a': {
      type: 'demo-cli',
      display_name: 'Demo CLI A',
      options: [
        { key: 'fast', label: '快速模式', kind: 'boolean', default: false, hint: '示例选项：启用快速模式' },
        {
          key: 'profile',
          label: '运行配置',
          kind: 'combobox',
          default: '',
          choices: [
            { value: '', label: '默认' },
            { value: 'default', label: 'default' },
            { value: 'strict', label: 'strict' },
          ],
          placeholder: '默认（或输入自定义配置）',
        },
      ],
      secrets: [{ key: 'DEMO_CLI_API_KEY', label: 'Demo CLI Key', required_for_headless: false }],
    },
    'demo-cli-b': {
      type: 'demo-cli',
      display_name: 'Demo CLI B',
      options: [
        { key: 'verbose', label: '详细日志', kind: 'boolean', default: false, hint: '示例选项：输出详细日志' },
        {
          key: 'format',
          label: '输出格式',
          kind: 'select',
          default: 'text',
          choices: [
            { value: 'text', label: '文本' },
            { value: 'json', label: 'JSON' },
          ],
          hint: '示例选项：选择输出格式',
        },
      ],
      secrets: [
        {
          key: 'DEMO_ALT_API_KEY',
          label: 'Demo Alt Key',
          required_for_headless: true,
          hint: '示例密钥：请先在下方「本地密钥保险箱」填入 DEMO_ALT_API_KEY。',
        },
      ],
    },
  },
  secret_specs: [
    { key: 'DEMO_CLI_API_KEY', label: 'Demo CLI Key', required_for_headless: false },
    { key: 'DEMO_ALT_API_KEY', label: 'Demo Alt Key', required_for_headless: true },
  ],
  secret_slots: [],
  supports_secret_slots: true,
  jobs: [
    {
      job_id: 'job_demo_01',
      status: 'completed',
      backend: 'demo-cli-a',
      model: 'demo-model-a',
      tier: 'cheap',
      mode: 'rw',
      conversation_id: 'conv_demo_01',
      repo_root: 'demo-repo',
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

export const MAX_CONCURRENT_REQUESTS = 24;
export const REQUEST_TIMEOUT_MS = 30000;

class RequestSemaphore {
  private active = 0;
  private readonly waiters: Array<() => void> = [];

  constructor(private readonly max: number) {}

  async acquire(): Promise<void> {
    if (this.active < this.max) {
      this.active += 1;
      return;
    }
    await new Promise<void>((resolve) => {
      this.waiters.push(resolve);
    });
  }

  release(): void {
    const next = this.waiters.shift();
    if (next) {
      next();
      return;
    }
    if (this.active > 0) {
      this.active -= 1;
    }
  }
}

const requestSemaphore = new RequestSemaphore(MAX_CONCURRENT_REQUESTS);

function isPlainObject(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

class TurnoutBridge {
  private app: App | null = null;
  private connected = false;
  private connectPromise: Promise<void> | null = null;
  private isStandalonePreview = false;
  private hostSurface: HostSurface = 'unknown';

  async connect(
    events: HostBridgeEvents = {},
  ): Promise<{ standalone: boolean; surface: HostSurface }> {
    if (this.connected) {
      return { standalone: this.isStandalonePreview, surface: this.hostSurface };
    }
    if (this.connectPromise) {
      await this.connectPromise;
      return { standalone: this.isStandalonePreview, surface: this.hostSurface };
    }

    const attempt = this.performConnect(events);
    this.connectPromise = attempt;
    try {
      await attempt;
    } catch (err) {
      if (this.connectPromise === attempt) {
        this.connectPromise = null;
      }
      throw err;
    }
    return { standalone: this.isStandalonePreview, surface: this.hostSurface };
  }

  private async performConnect(events: HostBridgeEvents): Promise<void> {
    const inFrame = typeof window !== 'undefined' && window.self !== window.top;
    if (!inFrame) {
      this.isStandalonePreview = true;
      this.hostSurface = 'panel';
      this.connected = true;
      return;
    }
    this.isStandalonePreview = false;

    const app = new App({ name: 'agy-turnout', version: '1.0.0' }, {});
    const resolveSurface = (): HostSurface => {
      if (this.hostSurface !== 'unknown') {
        return this.hostSurface;
      }
      const detected = detectHostSurface(app.getHostContext());
      if (detected !== 'unknown') {
        this.hostSurface = detected;
      }
      return detected;
    };
    app.ontoolinput = (input) => {
      const args = (input as { arguments?: Record<string, unknown> } | undefined)?.arguments;
      if (args && typeof args === 'object') {
        events.onToolInput?.(args, resolveSurface());
      }
    };
    app.ontoolresult = (result) => {
      const sc = (result as unknown as RawToolResult)?.structuredContent;
      if (isPlainObject(sc)) {
        events.onToolResult?.(sc, resolveSurface());
      }
    };
    app.onhostcontextchanged = (ctx) => {
      if (ctx.theme === 'light' || ctx.theme === 'dark') {
        events.onHostTheme?.(ctx.theme);
      }
      const detected = detectHostSurface(ctx);
      if (detected !== 'unknown') {
        this.hostSurface = detected;
        events.onHostSurface?.(detected);
      }
    };

    try {
      await app.connect();
    } catch (err) {
      this.app = null;
      this.connected = false;
      const reason = err instanceof Error && err.message ? err.message : '无法连接宿主';
      throw new TurnoutApiError({
        code: 'HOST_CONNECT_FAILED',
        message: `宿主连接失败：${reason}`,
      });
    }

    this.app = app;
    this.connected = true;
    const ctx = app.getHostContext();
    if (ctx?.theme === 'light' || ctx?.theme === 'dark') {
      events.onHostTheme?.(ctx.theme);
    }
    const detected = detectHostSurface(ctx);
    if (detected !== 'unknown') {
      this.hostSurface = detected;
      events.onHostSurface?.(detected);
    }
  }

  private async callTool<T>(name: string, args: Record<string, unknown> = {}): Promise<T> {
    if (!this.connected) {
      await this.connect();
    }
    if (this.isStandalonePreview) {
      return this.mockCall<T>(name, args);
    }
    const app = this.app;
    if (!app) {
      throw new TurnoutApiError({
        code: 'HOST_CONNECT_FAILED',
        message: '宿主尚未连接，无法调用工具',
      });
    }

    await requestSemaphore.acquire();
    let timer: ReturnType<typeof setTimeout> | undefined;
    try {
      const timeoutPromise = new Promise<never>((_, reject) => {
        timer = setTimeout(() => {
          reject(
            new TurnoutApiError({
              code: 'TOOL_TIMEOUT',
              message: `工具调用超时（${REQUEST_TIMEOUT_MS}ms）：${name}`,
            }),
          );
        }, REQUEST_TIMEOUT_MS);
      });
      const raw = (await Promise.race([
        app.callServerTool({
          name,
          arguments: args,
        }),
        timeoutPromise,
      ])) as unknown as RawToolResult;

      const fallbackText =
        raw?.content?.map((c) => c.text ?? '').join('\n').trim() || '调用失败';

      if (raw?.isError) {
        const scForError = raw.structuredContent;
        const errObj =
          isPlainObject(scForError) && isPlainObject(scForError.error) ? scForError.error : {};
        const details = isPlainObject(errObj.details) ? errObj.details : undefined;
        const conflicts = Array.isArray(details?.conflicts)
          ? (details.conflicts as string[])
          : undefined;
        throw new TurnoutApiError({
          code: typeof errObj.code === 'string' && errObj.code ? errObj.code : 'TOOL_ERROR',
          message:
            typeof errObj.message === 'string' && errObj.message
              ? errObj.message
              : fallbackText,
          details,
          conflicts,
        });
      }

      const sc = raw?.structuredContent;
      if (!isPlainObject(sc)) {
        throw new TurnoutApiError({
          code: 'TOOL_ERROR',
          message: `工具 ${name} 返回了无效的 structuredContent`,
        });
      }
      return sc as T;
    } finally {
      if (timer !== undefined) {
        clearTimeout(timer);
      }
      requestSemaphore.release();
    }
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
      if (
        typeof args.acceptance_policy === 'string' &&
        (ACCEPTANCE_POLICIES as readonly string[]).includes(args.acceptance_policy)
      ) {
        MOCK_STATE.acceptance_policy = args.acceptance_policy as AcceptancePolicy;
      }
      if (
        typeof args.swarm_intensity === 'string' &&
        (SWARM_INTENSITIES as readonly string[]).includes(args.swarm_intensity)
      ) {
        const swarm = (MOCK_STATE.swarm ??= normalizeSwarmConfig(undefined));
        swarm.intensity = args.swarm_intensity as SwarmIntensity;
      }
      return {
        dispatch_mode: MOCK_STATE.dispatch_mode,
        delegation_level: MOCK_STATE.delegation_level ?? 'balanced',
        apply_policy: MOCK_STATE.apply_policy ?? 'review',
        acceptance_policy: normalizeAcceptancePolicy(MOCK_STATE.acceptance_policy),
        view_mode: MOCK_STATE.view_mode,
        ...(MOCK_STATE.swarm ? { swarm_intensity: MOCK_STATE.swarm.intensity } : {}),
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
        backend: String(args.backend ?? 'demo-cli-a'),
        models: ['demo-model-a', 'demo-model-b'],
        source: 'mock',
        secrets: MOCK_STATE.secrets,
        secret_slots: MOCK_STATE.secret_slots ?? [],
      } as T;
    }
    if (name === 'turnout_ui_save_settings') {
      if (typeof args.default_backend === 'string') {
        MOCK_STATE.default_backend = args.default_backend;
      }
      if (typeof args.default_model === 'string') {
        const backendName =
          typeof args.backend === 'string' && args.backend ? args.backend : MOCK_STATE.default_backend;
        const backend = MOCK_STATE.backends.find((b) => b.name === backendName);
        if (backend) backend.default_model = args.default_model;
      }
      if (args.routing && typeof args.routing === 'object') {
        const current = MOCK_STATE.routing ?? normalizeRouting(undefined);
        const incoming = args.routing as Record<string, unknown>;
        MOCK_STATE.routing = normalizeRouting({
          cheap: incoming.cheap ?? current.cheap,
          strong: incoming.strong ?? current.strong,
          ro: incoming.ro ?? current.ro,
        });
      }
      if (args.limits && typeof args.limits === 'object') {
        const limits = (MOCK_STATE.limits ??= {
          idle_timeout_sec: 90,
          default_timeout_sec: 300,
          max_steps: 0,
        });
        const incoming = args.limits as Record<string, unknown>;
        if (typeof incoming.idle_timeout_sec === 'number') {
          limits.idle_timeout_sec = incoming.idle_timeout_sec;
        }
        if (typeof incoming.default_timeout_sec === 'number') {
          limits.default_timeout_sec = incoming.default_timeout_sec;
        }
        if (typeof incoming.max_steps === 'number') {
          limits.max_steps = incoming.max_steps;
        }
      }
      if (args.swarm && typeof args.swarm === 'object') {
        const current = normalizeSwarmConfig(MOCK_STATE.swarm);
        const incoming = args.swarm as Record<string, unknown>;
        MOCK_STATE.swarm = normalizeSwarmConfig({
          intensity: incoming.intensity ?? current.intensity,
          max_concurrency: incoming.max_concurrency ?? current.max_concurrency,
          strict_file_lock: incoming.strict_file_lock ?? current.strict_file_lock,
        });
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
      return { saved: true, routing: MOCK_STATE.routing, swarm: MOCK_STATE.swarm } as T;
    }
    if (name === 'turnout_ui_swarm_action') {
      const swarmId = String(args.swarm_id ?? '');
      const action = String(args.action ?? '');
      const swarms = MOCK_STATE.swarms ?? [];
      const target = swarms.find((s) => s.swarm_id === swarmId) ?? null;
      if (target) {
        if (action === 'stop') target.can_stop = false;
        else if (action === 'apply') { target.can_apply = false; target.can_undo = true; }
        else if (action === 'undo') { target.can_undo = false; target.can_apply = true; }
        else if (action === 'discard') { target.can_stop = false; target.can_apply = false; target.can_undo = false; }
      }
      return { swarm_id: swarmId, action, ok: true, summary: target } as T;
    }
    return { ok: true } as T;
  }

  async getState(jobId?: string, conversationId?: string | null): Promise<UiStateResponse> {
    const args: Record<string, unknown> = {};
    if (jobId) {
      args.job_id = jobId;
    }
    if (typeof conversationId === 'string' && conversationId) {
      args.conversation_id = conversationId;
    }
    const res = await this.callTool<UiStateResponse>('turnout_ui_state', args);
    res.routing = normalizeRouting(res.routing);
    res.acceptance_policy = normalizeAcceptancePolicy(res.acceptance_policy);
    if (!res.limits) {
      res.limits = {
        idle_timeout_sec: 90,
        default_timeout_sec: 300,
        max_steps: 0,
        headless_preamble: true,
      };
    } else if (typeof res.limits.headless_preamble !== 'boolean') {
      res.limits.headless_preamble = true;
    }
    res.swarm = normalizeSwarmConfig(res.swarm);
    res.swarms = Array.isArray(res.swarms) ? res.swarms : [];
    if (res.active_conversation_id !== undefined && typeof res.active_conversation_id !== 'string') {
      res.active_conversation_id = null;
    }
    res.host_conversation_id =
      typeof res.host_conversation_id === 'string' && res.host_conversation_id.trim()
        ? res.host_conversation_id.trim()
        : null;
    res.active_repo_root =
      typeof res.active_repo_root === 'string' && res.active_repo_root.trim()
        ? res.active_repo_root
        : null;
    if (res.conversations !== undefined) {
      res.conversations = normalizeConversations(res.conversations);
    }
    if (res.workspaces !== undefined) {
      res.workspaces = normalizeWorkspaces(res.workspaces);
    }
    return res;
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

  swarmAction(
    swarmId: string,
    action: 'stop' | 'apply' | 'undo' | 'discard',
    force?: boolean,
  ): Promise<Record<string, unknown>> {
    const args: Record<string, unknown> = { swarm_id: swarmId, action };
    if (typeof force === 'boolean') {
      args.force = force;
    }
    return this.callTool('turnout_ui_swarm_action', args);
  }

  setModes(params: {
    dispatch_mode?: DispatchMode;
    delegation_level?: DelegationLevel;
    apply_policy?: ApplyPolicy;
    acceptance_policy?: AcceptancePolicy;
    swarm_intensity?: SwarmIntensity;
    view_mode?: ViewMode;
  }): Promise<{
    dispatch_mode: DispatchMode;
    delegation_level?: DelegationLevel;
    apply_policy?: ApplyPolicy;
    acceptance_policy?: AcceptancePolicy;
    swarm_intensity?: SwarmIntensity;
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
