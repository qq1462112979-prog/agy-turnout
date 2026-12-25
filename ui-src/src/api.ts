import { App } from '@modelcontextprotocol/ext-apps';
import type {
  ActionConflictError,
  ApplyPolicy,
  ConversationSummary,
  DiffResponse,
  DispatchMode,
  ModelsResponse,
  RouteTarget,
  RoutingConfig,
  SaveSettingsArgs,
  SetModesPayload,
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

export function normalizeApplyPolicy(raw: unknown): ApplyPolicy {
  return raw === 'auto' || raw === 'auto_apply' ? 'auto' : 'review';
}

export type TransportMode = 'mcp' | 'http' | 'mock';

const WEB_TOKEN_STORAGE_KEY = 'turnout_web_token';
const WEB_HEALTH_TIMEOUT_MS = 1500;
const URL_PARSE_BASE = 'http://127.0.0.1';

export function isLoopbackHostname(hostname: string): boolean {
  const cleaned = (hostname || '').trim().toLowerCase().replace(/^\[|\]$/g, '');
  return cleaned === '127.0.0.1' || cleaned === 'localhost' || cleaned === '::1';
}

function parseTokenFromHref(href: string): { url: URL; token: string | null; isAbsolute: boolean } | null {
  if (typeof href !== 'string' || !href) {
    return null;
  }
  const isAbsolute = /^[a-z][a-z0-9+.-]*:/i.test(href);
  try {
    const url = isAbsolute ? new URL(href) : new URL(href, URL_PARSE_BASE);
    let token = url.searchParams.get('token');
    if (!token) {
      const rawHash = url.hash.startsWith('#') ? url.hash.slice(1) : url.hash;
      if (rawHash) {
        const queryIndex = rawHash.indexOf('?');
        const paramPart = queryIndex >= 0 ? rawHash.slice(queryIndex + 1) : rawHash;
        const hashParams = new URLSearchParams(paramPart);
        token = hashParams.get('token');
      }
    }
    const cleaned = typeof token === 'string' && token.trim() ? token.trim() : null;
    return { url, token: cleaned, isAbsolute };
  } catch {
    return null;
  }
}

export function extractTokenFromUrl(href: string): string | null {
  return parseTokenFromHref(href)?.token ?? null;
}

export function stripTokenFromUrl(href: string): string {
  const parsed = parseTokenFromHref(href);
  if (!parsed) {
    return href;
  }
  const { url, isAbsolute } = parsed;
  let changed = false;
  if (url.searchParams.has('token')) {
    url.searchParams.delete('token');
    changed = true;
  }
  const rawHash = url.hash.startsWith('#') ? url.hash.slice(1) : url.hash;
  if (rawHash) {
    const queryIndex = rawHash.indexOf('?');
    const prefix = queryIndex >= 0 ? rawHash.slice(0, queryIndex) : '';
    const paramPart = queryIndex >= 0 ? rawHash.slice(queryIndex + 1) : rawHash;
    const hashParams = new URLSearchParams(paramPart);
    if (hashParams.has('token')) {
      hashParams.delete('token');
      changed = true;
      const remaining = hashParams.toString();
      let nextHash = '';
      if (prefix && remaining) {
        nextHash = `${prefix}?${remaining}`;
      } else if (prefix) {
        nextHash = prefix;
      } else {
        nextHash = remaining;
      }
      url.hash = nextHash ? `#${nextHash}` : '';
    }
  }
  if (!changed) {
    return href;
  }
  if (isAbsolute) {
    return url.toString();
  }
  return `${url.pathname}${url.search}${url.hash}`;
}

export function parseHttpErrorPayload(status: number, rawBody: string): ActionConflictError;
export function parseHttpErrorPayload(payload: unknown, status?: number): ActionConflictError;
export function parseHttpErrorPayload(arg1: unknown, arg2?: unknown): ActionConflictError {
  let status: number | undefined;
  let payload: unknown;
  let rawText: string | undefined;
  if (typeof arg1 === 'number') {
    status = arg1;
    if (typeof arg2 === 'string') {
      rawText = arg2;
    } else {
      payload = arg2;
    }
  } else if (typeof arg1 === 'string') {
    rawText = arg1;
    if (typeof arg2 === 'number') {
      status = arg2;
    }
  } else {
    payload = arg1;
    if (typeof arg2 === 'number') {
      status = arg2;
    }
  }
  if (rawText !== undefined) {
    try {
      payload = JSON.parse(rawText);
    } catch {
      payload = undefined;
    }
  }
  const root = isPlainObject(payload) ? payload : {};
  const errObj = isPlainObject(root.error) ? root.error : root;
  let code = typeof errObj.code === 'string' && errObj.code ? errObj.code : '';
  if (!code) {
    code = status === 401 ? 'UNAUTHORIZED' : status ? `HTTP_${status}` : 'HTTP_ERROR';
  }
  let message = typeof errObj.message === 'string' && errObj.message ? errObj.message : '';
  if (!message) {
    if (status === 401) {
      message = '缺少或无效的 X-Turnout-Token。';
    } else if (typeof rawText === 'string' && rawText.trim()) {
      message = rawText.trim().slice(0, 200);
    } else if (status) {
      message = `HTTP 请求失败（${status}）`;
    } else {
      message = 'HTTP 请求失败';
    }
  }
  const details = isPlainObject(errObj.details) ? errObj.details : undefined;
  const conflicts = Array.isArray(errObj.conflicts)
    ? (errObj.conflicts as string[])
    : details && Array.isArray(details.conflicts)
      ? (details.conflicts as string[])
      : undefined;
  return { code, message, details, conflicts };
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
  apply_policy: 'review',
  routing: {
    cheap: { backend: 'auto', model: '' },
    strong: { backend: 'auto', model: '' },
    ro: { backend: 'follow_cheap', model: '' },
  },
  limits: {
    idle_timeout_sec: 90,
    default_timeout_sec: 300,
    max_steps: 0,
    max_concurrent_jobs: 3,
    headless_preamble: true,
    worktree_base: 'workspace',
  },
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

export class TurnoutBridge {
  private app: App | null = null;
  private connected = false;
  private connectPromise: Promise<void> | null = null;
  private isStandalonePreview = false;
  private hostSurface: HostSurface = 'unknown';
  private transportMode: TransportMode = 'mock';
  private webToken: string | null = null;
  private webTokenLoaded = false;
  private webAuthRequired = false;

  constructor() {
    this.adoptTokenFromLocation();
  }

  getTransportMode(): TransportMode {
    return this.transportMode;
  }

  setWebToken(token: string): void {
    const cleaned = (token || '').trim();
    this.webTokenLoaded = true;
    this.webToken = cleaned || null;
    try {
      if (typeof window !== 'undefined' && window.sessionStorage) {
        if (cleaned) {
          window.sessionStorage.setItem(WEB_TOKEN_STORAGE_KEY, cleaned);
        } else {
          window.sessionStorage.removeItem(WEB_TOKEN_STORAGE_KEY);
        }
      }
    } catch {
      // Ignore storage access failures (private mode / sandboxed contexts).
    }
  }

  private getWebToken(): string | null {
    if (!this.webTokenLoaded) {
      this.webTokenLoaded = true;
      let stored: string | null = null;
      try {
        if (typeof window !== 'undefined' && window.sessionStorage) {
          stored = window.sessionStorage.getItem(WEB_TOKEN_STORAGE_KEY);
        }
      } catch {
        stored = null;
      }
      this.webToken = typeof stored === 'string' && stored.trim() ? stored.trim() : null;
    }
    return this.webToken;
  }

  private adoptTokenFromLocation(): void {
    if (typeof window === 'undefined' || !window.location) {
      return;
    }
    const href = window.location.href;
    if (typeof href !== 'string' || !href) {
      return;
    }
    const token = extractTokenFromUrl(href);
    if (!token) {
      return;
    }
    this.setWebToken(token);
    const stripped = stripTokenFromUrl(href);
    if (stripped && stripped !== href) {
      try {
        if (window.history && typeof window.history.replaceState === 'function') {
          window.history.replaceState(null, '', stripped);
        }
      } catch {
        // Ignore history replacement failures.
      }
    }
  }

  private isLoopbackHttpOrigin(): boolean {
    if (typeof window === 'undefined' || !window.location) {
      return false;
    }
    const { protocol, hostname } = window.location;
    if (protocol !== 'http:' && protocol !== 'https:') {
      return false;
    }
    return isLoopbackHostname(hostname);
  }

  private promptForWebToken(): string | null {
    if (typeof window === 'undefined' || typeof window.prompt !== 'function') {
      return null;
    }
    let entered: string | null = null;
    try {
      entered = window.prompt('请输入本地 Web 桥接的 X-Turnout-Token：');
    } catch {
      entered = null;
    }
    const cleaned = typeof entered === 'string' ? entered.trim() : '';
    if (!cleaned) {
      return null;
    }
    this.setWebToken(cleaned);
    return cleaned;
  }

  private async probeHttpBridge(): Promise<boolean> {
    if (!this.isLoopbackHttpOrigin()) {
      return false;
    }
    if (typeof fetch !== 'function') {
      return false;
    }
    let controller: AbortController | null = null;
    let timer: ReturnType<typeof setTimeout> | undefined;
    try {
      controller = typeof AbortController !== 'undefined' ? new AbortController() : null;
      if (controller) {
        timer = setTimeout(() => controller?.abort(), WEB_HEALTH_TIMEOUT_MS);
      }
      const headers: Record<string, string> = { Accept: 'application/json' };
      const token = this.getWebToken();
      if (token) {
        headers['X-Turnout-Token'] = token;
      }
      const res = await fetch('/api/health', {
        method: 'GET',
        headers,
        cache: 'no-store',
        credentials: 'same-origin',
        signal: controller?.signal,
      });
      if (!res.ok) {
        return false;
      }
      const payload = (await res.json()) as unknown;
      if (!isPlainObject(payload) || payload.ok !== true) {
        return false;
      }
      this.webAuthRequired = payload.auth_required === true;
      return true;
    } catch {
      return false;
    } finally {
      if (timer !== undefined) {
        clearTimeout(timer);
      }
    }
  }

  private enableHttpMode(): void {
    this.transportMode = 'http';
    this.app = null;
    this.isStandalonePreview = false;
    this.hostSurface = 'panel';
    this.connected = true;
  }

  private enableMockMode(): void {
    this.transportMode = 'mock';
    this.app = null;
    this.isStandalonePreview = true;
    this.hostSurface = 'panel';
    this.connected = true;
  }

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
    this.adoptTokenFromLocation();
    const inFrame = typeof window !== 'undefined' && window.self !== window.top;
    if (!inFrame) {
      if (await this.probeHttpBridge()) {
        this.enableHttpMode();
      } else {
        this.enableMockMode();
      }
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
      if (this.isLoopbackHttpOrigin()) {
        if (await this.probeHttpBridge()) {
          this.enableHttpMode();
        } else {
          this.enableMockMode();
        }
        return;
      }
      const reason = err instanceof Error && err.message ? err.message : '无法连接宿主';
      throw new TurnoutApiError({
        code: 'HOST_CONNECT_FAILED',
        message: `宿主连接失败：${reason}`,
      });
    }

    this.app = app;
    this.connected = true;
    this.transportMode = 'mcp';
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

  private async ensureConnected(): Promise<void> {
    if (!this.connected) {
      await this.connect();
    }
  }

  private async rawHttpFetch(
    path: string,
    method: 'GET' | 'POST',
    body: unknown,
    token: string | null,
  ): Promise<Response> {
    if (typeof fetch !== 'function') {
      throw new TurnoutApiError({
        code: 'HTTP_UNAVAILABLE',
        message: '当前环境不支持 fetch，无法连接本地 Web 桥接。',
      });
    }
    const headers: Record<string, string> = { Accept: 'application/json' };
    if (token) {
      headers['X-Turnout-Token'] = token;
    }
    let payload: string | undefined;
    if (body !== undefined) {
      headers['Content-Type'] = 'application/json';
      payload = JSON.stringify(body);
    }
    await requestSemaphore.acquire();
    let timer: ReturnType<typeof setTimeout> | undefined;
    try {
      const controller = typeof AbortController !== 'undefined' ? new AbortController() : null;
      if (controller) {
        timer = setTimeout(() => controller.abort(), REQUEST_TIMEOUT_MS);
      }
      try {
        return await fetch(path, {
          method,
          headers,
          body: payload,
          cache: 'no-store',
          credentials: 'same-origin',
          signal: controller?.signal,
        });
      } catch (err) {
        const errName =
          err && typeof err === 'object' && 'name' in err
            ? String((err as { name?: unknown }).name ?? '')
            : '';
        if (errName === 'AbortError') {
          throw new TurnoutApiError({
            code: 'TOOL_TIMEOUT',
            message: `Web 桥接请求超时（${REQUEST_TIMEOUT_MS}ms）：${path}`,
          });
        }
        const reason = err instanceof Error && err.message ? err.message : String(err);
        throw new TurnoutApiError({
          code: 'HTTP_ERROR',
          message: `无法连接本地 Web 桥接：${reason}`,
        });
      }
    } finally {
      if (timer !== undefined) {
        clearTimeout(timer);
      }
      requestSemaphore.release();
    }
  }

  private async httpRequest<T>(
    path: string,
    options: { method?: 'GET' | 'POST'; body?: unknown } = {},
  ): Promise<T> {
    const method = options.method ?? 'GET';
    let token = this.getWebToken();
    if (this.webAuthRequired && !token) {
      token = this.promptForWebToken();
      if (!token) {
        throw new TurnoutApiError({
          code: 'UNAUTHORIZED',
          message: 'Web 桥接需要 X-Turnout-Token：未提供访问令牌或已取消输入。',
        });
      }
    }
    let response = await this.rawHttpFetch(path, method, options.body, token);
    if (response.status === 401) {
      await response.text();
      const prompted = this.promptForWebToken();
      if (!prompted) {
        throw new TurnoutApiError({
          code: 'UNAUTHORIZED',
          message: 'Web 桥接鉴权失败：缺少有效的 X-Turnout-Token，未提供或已取消输入。',
        });
      }
      token = prompted;
      response = await this.rawHttpFetch(path, method, options.body, token);
    }
    const text = await response.text();
    if (!response.ok) {
      throw new TurnoutApiError(parseHttpErrorPayload(response.status, text));
    }
    if (!text.trim()) {
      return {} as T;
    }
    try {
      return JSON.parse(text) as T;
    } catch {
      throw new TurnoutApiError({
        code: 'INVALID_RESPONSE',
        message: 'Web 桥接返回了无效的 JSON。',
      });
    }
  }

  private adaptHttpState(
    raw: Record<string, unknown>,
    jobId?: string,
    conversationId?: string | null,
  ): UiStateResponse {
    const config = isPlainObject(raw.config) ? raw.config : raw;
    const rawJobs = Array.isArray(raw.jobs)
      ? raw.jobs
      : Array.isArray(config.jobs)
        ? config.jobs
        : [];
    const jobs = rawJobs as UiStateResponse['jobs'];
    let selected: UiStateResponse['selected'] = isPlainObject(raw.selected)
      ? (raw.selected as unknown as UiStateResponse['selected'])
      : null;
    if (!selected) {
      if (jobId) {
        selected = jobs.find((job) => job.job_id === jobId) ?? null;
      }
      if (!selected && typeof conversationId === 'string' && conversationId) {
        selected = jobs.find((job) => job.conversation_id === conversationId) ?? null;
      }
      if (!selected) {
        selected = jobs[0] ?? null;
      }
    }
    const cfgConv =
      typeof config.active_conversation_id === 'string' ? config.active_conversation_id : null;
    const activeConv =
      (typeof conversationId === 'string' && conversationId) ||
      cfgConv ||
      (typeof selected?.conversation_id === 'string' ? selected.conversation_id : null);
    const state = {
      ...(config as unknown as UiStateResponse),
      jobs,
      selected,
      supports_secret_slots: config.supports_secret_slots !== false,
      host_conversation_id:
        typeof config.host_conversation_id === 'string' ? config.host_conversation_id : null,
      active_conversation_id: activeConv,
      active_repo_root:
        typeof config.active_repo_root === 'string' && config.active_repo_root.trim()
          ? config.active_repo_root
          : selected?.repo_root ?? selected?.cwd ?? null,
    } as UiStateResponse;
    if (typeof state.server_now !== 'number' || !Number.isFinite(state.server_now)) {
      state.server_now = Date.now() / 1000;
    }
    return state;
  }

  private normalizeUiState(res: UiStateResponse): UiStateResponse {
    if (res.dispatch_mode !== 'manual') {
      res.dispatch_mode = 'auto';
    }
    res.apply_policy = normalizeApplyPolicy(res.apply_policy);
    res.routing = normalizeRouting(res.routing);
    if (!res.limits) {
      res.limits = {
        idle_timeout_sec: 90,
        default_timeout_sec: 300,
        max_steps: 0,
        max_concurrent_jobs: 3,
        headless_preamble: true,
        worktree_base: 'workspace',
      };
    } else {
      if (typeof res.limits.headless_preamble !== 'boolean') {
        res.limits.headless_preamble = true;
      }
      if (
        typeof res.limits.max_concurrent_jobs !== 'number' ||
        !Number.isFinite(res.limits.max_concurrent_jobs)
      ) {
        res.limits.max_concurrent_jobs = 3;
      }
      if (res.limits.worktree_base !== 'workspace' && res.limits.worktree_base !== 'head') {
        res.limits.worktree_base = 'workspace';
      }
    }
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

  private async callTool<T>(name: string, args: Record<string, unknown> = {}): Promise<T> {
    if (!this.connected) {
      await this.connect();
    }
    if (this.transportMode === 'mock' || this.isStandalonePreview) {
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
      if (typeof args.apply_policy === 'string') {
        MOCK_STATE.apply_policy = normalizeApplyPolicy(args.apply_policy);
      }
      if (typeof args.default_backend === 'string' && args.default_backend.trim()) {
        MOCK_STATE.default_backend = args.default_backend.trim();
      }
      return {
        dispatch_mode: MOCK_STATE.dispatch_mode,
        apply_policy: MOCK_STATE.apply_policy ?? 'review',
        default_backend: MOCK_STATE.default_backend,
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
          max_concurrent_jobs: 3,
          headless_preamble: true,
          worktree_base: 'workspace',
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
        if (typeof incoming.max_concurrent_jobs === 'number') {
          limits.max_concurrent_jobs = incoming.max_concurrent_jobs;
        }
        if (typeof incoming.headless_preamble === 'boolean') {
          limits.headless_preamble = incoming.headless_preamble;
        }
        if (incoming.worktree_base === 'workspace' || incoming.worktree_base === 'head') {
          limits.worktree_base = incoming.worktree_base;
        }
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
      return {
        saved: true,
        default_backend: MOCK_STATE.default_backend,
        routing: MOCK_STATE.routing,
        limits: MOCK_STATE.limits,
      } as T;
    }
    return { ok: true } as T;
  }

  async getState(jobId?: string, conversationId?: string | null): Promise<UiStateResponse> {
    await this.ensureConnected();
    if (this.transportMode === 'http') {
      const params = new URLSearchParams();
      if (jobId) {
        params.set('job_id', jobId);
      }
      if (typeof conversationId === 'string' && conversationId) {
        params.set('conversation_id', conversationId);
      }
      const qs = params.toString();
      const raw = await this.httpRequest<Record<string, unknown>>(
        `/api/state${qs ? `?${qs}` : ''}`,
      );
      return this.normalizeUiState(this.adaptHttpState(raw, jobId, conversationId));
    }
    const args: Record<string, unknown> = {};
    if (jobId) {
      args.job_id = jobId;
    }
    if (typeof conversationId === 'string' && conversationId) {
      args.conversation_id = conversationId;
    }
    const res = await this.callTool<UiStateResponse>('turnout_ui_state', args);
    return this.normalizeUiState(res);
  }

  async tailLog(jobId: string, offset = 0, limitBytes = 65536): Promise<TailChunkResponse> {
    await this.ensureConnected();
    if (this.transportMode === 'http') {
      const params = new URLSearchParams({
        offset: String(offset),
        limit_bytes: String(limitBytes),
      });
      return this.httpRequest<TailChunkResponse>(
        `/api/jobs/${encodeURIComponent(jobId)}/log?${params.toString()}`,
      );
    }
    return this.callTool<TailChunkResponse>('turnout_ui_tail', {
      job_id: jobId,
      offset,
      limit_bytes: limitBytes,
    });
  }

  async getDiff(jobId: string): Promise<DiffResponse> {
    await this.ensureConnected();
    if (this.transportMode === 'http') {
      return this.httpRequest<DiffResponse>(`/api/jobs/${encodeURIComponent(jobId)}/diff`);
    }
    return this.callTool<DiffResponse>('turnout_ui_diff', { job_id: jobId });
  }

  async stopJob(jobId: string): Promise<Record<string, unknown>> {
    await this.ensureConnected();
    if (this.transportMode === 'http') {
      return this.httpRequest<Record<string, unknown>>(
        `/api/jobs/${encodeURIComponent(jobId)}/stop`,
        { method: 'POST', body: {} },
      );
    }
    return this.callTool('turnout_ui_stop', { job_id: jobId });
  }

  async applyJob(jobId: string, force = false): Promise<Record<string, unknown>> {
    await this.ensureConnected();
    if (this.transportMode === 'http') {
      return this.httpRequest<Record<string, unknown>>(
        `/api/jobs/${encodeURIComponent(jobId)}/apply`,
        { method: 'POST', body: { force } },
      );
    }
    return this.callTool('turnout_ui_apply', { job_id: jobId, force });
  }

  async undoJob(jobId: string, force = false): Promise<Record<string, unknown>> {
    await this.ensureConnected();
    if (this.transportMode === 'http') {
      return this.httpRequest<Record<string, unknown>>(
        `/api/jobs/${encodeURIComponent(jobId)}/undo`,
        { method: 'POST', body: { force } },
      );
    }
    return this.callTool('turnout_ui_undo', { job_id: jobId, force });
  }

  async discardJob(jobId: string): Promise<Record<string, unknown>> {
    await this.ensureConnected();
    if (this.transportMode === 'http') {
      return this.httpRequest<Record<string, unknown>>(
        `/api/jobs/${encodeURIComponent(jobId)}/discard`,
        { method: 'POST', body: {} },
      );
    }
    return this.callTool('turnout_ui_discard', { job_id: jobId });
  }

  async setModes(
    params: SetModesPayload,
  ): Promise<{
    dispatch_mode: DispatchMode;
    apply_policy: ApplyPolicy;
    default_backend?: string;
    view_mode: ViewMode;
  }> {
    await this.ensureConnected();
    if (this.transportMode === 'http') {
      return this.httpRequest('/api/modes', { method: 'POST', body: params });
    }
    return this.callTool('turnout_ui_set_modes', params as Record<string, unknown>);
  }

  async listModels(backend: string): Promise<ModelsResponse> {
    await this.ensureConnected();
    if (this.transportMode === 'http') {
      const params = new URLSearchParams({ backend });
      return this.httpRequest<ModelsResponse>(`/api/models?${params.toString()}`);
    }
    return this.callTool<ModelsResponse>('turnout_ui_models', { backend });
  }

  async saveSettings(args: SaveSettingsArgs): Promise<Record<string, unknown>> {
    await this.ensureConnected();
    if (this.transportMode === 'http') {
      return this.httpRequest<Record<string, unknown>>('/api/config/settings', {
        method: 'POST',
        body: args,
      });
    }
    return this.callTool('turnout_ui_save_settings', args as Record<string, unknown>);
  }
}

export const turnoutApi = new TurnoutBridge();
