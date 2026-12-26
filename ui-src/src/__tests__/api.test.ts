import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest';
import {
  isLoopbackHostname,
  extractTokenFromUrl,
  stripTokenFromUrl,
  parseHttpErrorPayload,
  normalizeRouting,
  normalizeApplyPolicy,
  normalizeWorkspaces,
  TurnoutBridge,
  TurnoutApiError,
} from '../api';
import { McpAppClient } from '../mcpBridge';

interface FakeResponseInit {
  status?: number;
  body?: string;
}

function fakeResponse({ status = 200, body = '' }: FakeResponseInit) {
  const ok = status >= 200 && status < 300;
  return {
    ok,
    status,
    text: async () => body,
    json: async () => JSON.parse(body),
  };
}

interface BrowserOptions {
  href?: string;
  protocol?: string;
  hostname?: string;
  storedToken?: string;
  promptResult?: string | null;
}

function installBrowser(options: BrowserOptions = {}) {
  const storage = new Map<string, string>();
  if (options.storedToken !== undefined) {
    storage.set('turnout_web_token', options.storedToken);
  }
  const replaceState = vi.fn();
  const prompt = vi.fn(() => options.promptResult ?? null);
  const win: Record<string, unknown> = {
    location: {
      href: options.href ?? 'http://127.0.0.1:8765/',
      protocol: options.protocol ?? 'http:',
      hostname: options.hostname ?? '127.0.0.1',
    },
    sessionStorage: {
      getItem: (key: string) => storage.get(key) ?? null,
      setItem: (key: string, value: string) => {
        storage.set(key, value);
      },
      removeItem: (key: string) => {
        storage.delete(key);
      },
    },
    history: { replaceState },
    prompt,
  };
  win.self = win;
  win.top = win; // identical to self => top-level window (not in iframe)
  vi.stubGlobal('window', win);
  return { win, storage, replaceState, prompt };
}

function installFetch(
  handler: (input: string, init?: { method?: string; headers?: Record<string, string>; body?: string }) => unknown,
) {
  const calls: Array<{
    input: string;
    init?: { method?: string; headers?: Record<string, string>; body?: string };
  }> = [];
  const fetchMock = vi.fn(async (input: unknown, init?: { method?: string; headers?: Record<string, string>; body?: string }) => {
    const url = String(input);
    calls.push({ input: url, init });
    const result = await handler(url, init);
    return result as unknown;
  });
  vi.stubGlobal('fetch', fetchMock);
  return { fetchMock, calls };
}

const HEALTH_OK = JSON.stringify({ ok: true, auth_required: false });

const BASE_STATE = {
  config: {
    dispatch_mode: 'manual',
    apply_policy: 'auto_apply',
    routing: { cheap: 'codex', strong: { backend: 'claude', model: '  opus ' } },
    limits: { idle_timeout_sec: 90, default_timeout_sec: 300, max_concurrent_jobs: 'bad', worktree_base: 'invalid' },
    view_mode: 'monitor',
    default_backend: 'codex',
    backends: [],
    secrets: {},
  },
  jobs: [
    { job_id: 'job_1', status: 'completed', backend: 'codex', repo_root: 'repo-a' },
    { job_id: 'job_2', status: 'failed', backend: 'codex', conversation_id: 'conv-2' },
  ],
};

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe('isLoopbackHostname', () => {
  it('accepts loopback forms', () => {
    expect(isLoopbackHostname('127.0.0.1')).toBe(true);
    expect(isLoopbackHostname('localhost')).toBe(true);
    expect(isLoopbackHostname('LOCALHOST')).toBe(true);
    expect(isLoopbackHostname('  localhost  ')).toBe(true);
    expect(isLoopbackHostname('[::1]')).toBe(true);
    expect(isLoopbackHostname('::1')).toBe(true);
  });

  it('rejects non-loopback and empty hostnames', () => {
    expect(isLoopbackHostname('127.0.0.2')).toBe(false);
    expect(isLoopbackHostname('0.0.0.0')).toBe(false);
    expect(isLoopbackHostname('example.com')).toBe(false);
    expect(isLoopbackHostname('localhost.evil.com')).toBe(false);
    expect(isLoopbackHostname('')).toBe(false);
    expect(isLoopbackHostname('::')).toBe(false);
  });
});

describe('extractTokenFromUrl and stripTokenFromUrl', () => {
  it('extracts token from query and hash for absolute and relative URLs', () => {
    expect(extractTokenFromUrl('http://127.0.0.1:8765/?token=abc123')).toBe('abc123');
    expect(extractTokenFromUrl('/?token=rel-token')).toBe('rel-token');
    expect(extractTokenFromUrl('http://127.0.0.1:8765/#/?token=hash-token')).toBe('hash-token');
    expect(extractTokenFromUrl('http://127.0.0.1:8765/#token=bare')).toBe('bare');
    expect(extractTokenFromUrl('http://127.0.0.1:8765/#/route?x=1&token=trim-me')).toBe('trim-me');
    expect(extractTokenFromUrl('http://127.0.0.1:8765/?token=%20trimmed%20')).toBe('trimmed');
    // Query parameter takes priority over hash token.
    expect(extractTokenFromUrl('http://127.0.0.1/?token=q#/?token=h')).toBe('q');
  });

  it('returns null when token missing, blank, or href empty/invalid', () => {
    expect(extractTokenFromUrl('')).toBeNull();
    expect(extractTokenFromUrl('http://127.0.0.1:8765/')).toBeNull();
    expect(extractTokenFromUrl('http://127.0.0.1:8765/?token=')).toBeNull();
    expect(extractTokenFromUrl('http://127.0.0.1:8765/?token=%20%20')).toBeNull();
    expect(extractTokenFromUrl('http://[invalid')).toBeNull();
  });

  it('strips token from query while preserving other parameters', () => {
    expect(stripTokenFromUrl('http://127.0.0.1:8765/?token=secret&job_id=j1&view=monitor')).toBe(
      'http://127.0.0.1:8765/?job_id=j1&view=monitor',
    );
    expect(stripTokenFromUrl('/?token=secret&foo=bar')).toBe('/?foo=bar');
    expect(stripTokenFromUrl('http://127.0.0.1:8765/?token=secret')).toBe(
      'http://127.0.0.1:8765/',
    );
  });

  it('strips token from hash while preserving hash route and params', () => {
    expect(stripTokenFromUrl('http://127.0.0.1:8765/#/route?token=secret&a=1')).toBe(
      'http://127.0.0.1:8765/#/route?a=1',
    );
    expect(stripTokenFromUrl('http://127.0.0.1:8765/#/route?token=secret')).toBe(
      'http://127.0.0.1:8765/#/route',
    );
    expect(stripTokenFromUrl('http://127.0.0.1:8765/#token=secret')).toBe(
      'http://127.0.0.1:8765/',
    );
  });

  it('returns original href when no token present or parsing fails', () => {
    const href = 'http://127.0.0.1:8765/?job_id=j1#/?tab=logs';
    expect(stripTokenFromUrl(href)).toBe(href);
    expect(stripTokenFromUrl('http://[invalid')).toBe('http://[invalid');
    expect(stripTokenFromUrl('')).toBe('');
  });
});

describe('parseHttpErrorPayload', () => {
  it('handles 401 with default code and message', () => {
    expect(parseHttpErrorPayload(401, '')).toEqual({
      code: 'UNAUTHORIZED',
      message: '缺少或无效的 X-Turnout-Token。',
      details: undefined,
      conflicts: undefined,
    });
  });

  it('parses 409 conflict details JSON body', () => {
    const body = JSON.stringify({
      error: {
        code: 'APPLY_CONFLICT',
        message: '合入冲突',
        details: { conflicts: ['a.ts', 'b.ts'], extra: true },
      },
    });
    const parsed = parseHttpErrorPayload(409, body);
    expect(parsed.code).toBe('APPLY_CONFLICT');
    expect(parsed.message).toBe('合入冲突');
    expect(parsed.details).toEqual({ conflicts: ['a.ts', 'b.ts'], extra: true });
    expect(parsed.conflicts).toEqual(['a.ts', 'b.ts']);
  });

  it('accepts top-level conflicts and object payload overloads', () => {
    const parsed = parseHttpErrorPayload(
      { code: 'CUSTOM', message: 'boom', conflicts: ['x'] },
      500,
    );
    expect(parsed).toEqual({
      code: 'CUSTOM',
      message: 'boom',
      details: undefined,
      conflicts: ['x'],
    });
    const nested = parseHttpErrorPayload({ error: { code: 'E', message: 'nested' } }, 400);
    expect(nested.code).toBe('E');
    expect(nested.message).toBe('nested');
  });

  it('uses non-JSON body text as message and synthesizes HTTP status codes', () => {
    const parsed = parseHttpErrorPayload(502, '  Bad Gateway upstream  ');
    expect(parsed).toEqual({
      code: 'HTTP_502',
      message: 'Bad Gateway upstream',
      details: undefined,
      conflicts: undefined,
    });
    const longBody = 'x'.repeat(300);
    expect(parseHttpErrorPayload(500, longBody).message).toHaveLength(200);
    expect(parseHttpErrorPayload(500, '').message).toBe('HTTP 请求失败（500）');
    expect(parseHttpErrorPayload(500, '')).toMatchObject({ code: 'HTTP_500' });
  });

  it('handles missing status and JSON null payload', () => {
    expect(parseHttpErrorPayload('oops')).toEqual({
      code: 'HTTP_ERROR',
      message: 'oops',
      details: undefined,
      conflicts: undefined,
    });
    expect(parseHttpErrorPayload(JSON.stringify(null), 503)).toMatchObject({
      code: 'HTTP_503',
      message: 'null',
    });
    expect(parseHttpErrorPayload(null, 404)).toMatchObject({
      code: 'HTTP_404',
      message: 'HTTP 请求失败（404）',
    });
  });
});

describe('normalizeRouting', () => {
  it('returns defaults for invalid input', () => {
    const defaults = {
      cheap: { backend: 'auto', model: '' },
      strong: { backend: 'auto', model: '' },
      ro: { backend: 'follow_cheap', model: '' },
    };
    expect(normalizeRouting(undefined)).toEqual(defaults);
    expect(normalizeRouting(null)).toEqual(defaults);
    expect(normalizeRouting([])).toEqual(defaults);
    expect(normalizeRouting('x')).toEqual(defaults);
  });

  it('normalizes string and object targets with trimming and fallbacks', () => {
    const result = normalizeRouting({
      cheap: '  codex  ',
      strong: { backend: ' claude ', model: ' sonnet ' },
      ro: { model: 'm' },
    });
    expect(result).toEqual({
      cheap: { backend: 'codex', model: '' },
      strong: { backend: 'claude', model: 'sonnet' },
      ro: { backend: 'follow_cheap', model: 'm' },
    });
  });

  it('falls back per field for blank/typed-invalid values', () => {
    const result = normalizeRouting({
      cheap: '   ',
      strong: { backend: 42, model: 7 },
      ro: ['bad'],
    });
    expect(result).toEqual({
      cheap: { backend: 'auto', model: '' },
      strong: { backend: 'auto', model: '' },
      ro: { backend: 'follow_cheap', model: '' },
    });
  });
});

describe('normalizeApplyPolicy', () => {
  it('maps auto variants to auto and everything else to review', () => {
    expect(normalizeApplyPolicy('auto')).toBe('auto');
    expect(normalizeApplyPolicy('auto_apply')).toBe('auto');
    expect(normalizeApplyPolicy('review')).toBe('review');
    expect(normalizeApplyPolicy(undefined)).toBe('review');
    expect(normalizeApplyPolicy('AUTO')).toBe('review');
    expect(normalizeApplyPolicy(null)).toBe('review');
  });
});

describe('normalizeWorkspaces', () => {
  it('returns empty for non-array', () => {
    expect(normalizeWorkspaces(null)).toEqual([]);
    expect(normalizeWorkspaces({})).toEqual([]);
  });

  it('filters invalid entries and normalizes fields', () => {
    const result = normalizeWorkspaces([
      null,
      [],
      { repo_root: '   ' },
      { name: 'no root' },
      { repo_root: '/repo/a', name: 'Alpha', count: 3, last_at: 100 },
      { repo_root: '/repo/b', count: '5', last_at: Number.NaN },
      { repo_root: '/repo/c', name: '   ', count: Number.POSITIVE_INFINITY, last_at: 42 },
    ]);

    expect(result).toEqual([
      { repo_root: '/repo/a', name: 'Alpha', count: 3, last_at: 100 },
      { repo_root: '/repo/b', name: '/repo/b', count: 0, last_at: 0 },
      { repo_root: '/repo/c', name: '/repo/c', count: 0, last_at: 42 },
    ]);
  });
});

describe('TurnoutBridge HTTP transport', () => {
  beforeEach(() => {
    vi.unstubAllGlobals();
  });

  it('detects HTTP bridge via /api/health on loopback and enters http mode', async () => {
    installBrowser();
    const { calls } = installFetch(() => fakeResponse({ status: 200, body: HEALTH_OK }));
    const bridge = new TurnoutBridge();

    const result = await bridge.connect();
    expect(result).toEqual({ standalone: false, surface: 'panel' });
    expect(bridge.getTransportMode()).toBe('http');
    expect(calls).toHaveLength(1);
    expect(calls[0]?.input).toBe('/api/health');
    expect(calls[0]?.init?.method).toBe('GET');
    expect(calls[0]?.init?.headers).toEqual({ Accept: 'application/json' });
  });

  it('falls back to mock mode when health is unavailable or payload invalid', async () => {
    installBrowser();
    installFetch(() => fakeResponse({ status: 404, body: '' }));
    const bridgeA = new TurnoutBridge();
    expect(await bridgeA.connect()).toEqual({ standalone: true, surface: 'panel' });
    expect(bridgeA.getTransportMode()).toBe('mock');

    installFetch(() => fakeResponse({ status: 200, body: JSON.stringify({ ok: false }) }));
    const bridgeB = new TurnoutBridge();
    expect((await bridgeB.connect()).standalone).toBe(true);
    expect(bridgeB.getTransportMode()).toBe('mock');
  });

  it('does not probe HTTP bridge on non-loopback host', async () => {
    installBrowser({ hostname: 'example.com', href: 'http://example.com/' });
    const { calls } = installFetch(() => fakeResponse({ status: 200, body: HEALTH_OK }));
    const bridge = new TurnoutBridge();
    const result = await bridge.connect();
    expect(result.standalone).toBe(true);
    expect(bridge.getTransportMode()).toBe('mock');
    expect(calls).toHaveLength(0);
  });

  it('adopts token from URL, strips it from history, and attaches X-Turnout-Token', async () => {
    const { replaceState, storage } = installBrowser({
      href: 'http://127.0.0.1:8765/?token=url-secret&job_id=j9#/?tab=diff&token=hash',
    });
    const { calls } = installFetch(() => fakeResponse({ status: 200, body: HEALTH_OK }));
    const bridge = new TurnoutBridge();

    expect(storage.get('turnout_web_token')).toBe('url-secret');
    expect(replaceState).toHaveBeenCalledTimes(1);
    const stripped = replaceState.mock.calls[0]?.[2] as string;
    expect(stripped).not.toContain('url-secret');
    expect(stripped).toContain('job_id=j9');

    await bridge.connect();
    expect(calls[0]?.init?.headers?.['X-Turnout-Token']).toBe('url-secret');
  });

  it('uses token stored in sessionStorage for health probe and API calls', async () => {
    installBrowser({ storedToken: 'stored-token' });
    const { calls } = installFetch((url) => {
      if (url === '/api/health') {
        return fakeResponse({ status: 200, body: HEALTH_OK });
      }
      return fakeResponse({
        status: 200,
        body: JSON.stringify({ backend: 'codex', models: ['m1'], source: 'cli' }),
      });
    });
    const bridge = new TurnoutBridge();
    await bridge.connect();
    const models = await bridge.listModels('codex');

    expect(models).toEqual({ backend: 'codex', models: ['m1'], source: 'cli' });
    expect(calls[0]?.init?.headers?.['X-Turnout-Token']).toBe('stored-token');
    expect(calls[1]?.input).toBe('/api/models?backend=codex');
    expect(calls[1]?.init?.headers?.['X-Turnout-Token']).toBe('stored-token');
    expect(calls[1]?.init?.method).toBe('GET');
  });

  it('getState adapts and normalizes HTTP state payload with query params', async () => {
    installBrowser();
    const { calls } = installFetch((url) => {
      if (url === '/api/health') {
        return fakeResponse({ status: 200, body: HEALTH_OK });
      }
      return fakeResponse({ status: 200, body: JSON.stringify(BASE_STATE) });
    });
    const bridge = new TurnoutBridge();
    const state = await bridge.getState('job_2', 'conv 2');

    expect(calls[1]?.input).toBe('/api/state?job_id=job_2&conversation_id=conv+2');
    expect(state.dispatch_mode).toBe('manual');
    expect(state.apply_policy).toBe('auto');
    expect(state.routing).toEqual({
      cheap: { backend: 'codex', model: '' },
      strong: { backend: 'claude', model: 'opus' },
      ro: { backend: 'follow_cheap', model: '' },
    });
    expect(state.limits).toEqual({
      idle_timeout_sec: 90,
      default_timeout_sec: 300,
      max_concurrent_jobs: 3,
      worktree_base: 'workspace',
      headless_preamble: true,
    });
    expect(state.selected?.job_id).toBe('job_2');
    expect(state.active_conversation_id).toBe('conv 2');
    expect(state.supports_secret_slots).toBe(true);
    expect(typeof state.server_now).toBe('number');
  });

  it('getState defaults invalid dispatch_mode and selects matching conversation job', async () => {
    installBrowser();
    const raw = {
      ...BASE_STATE,
      config: { ...BASE_STATE.config, dispatch_mode: 'weird' },
    };
    installFetch((url) => {
      if (url === '/api/health') {
        return fakeResponse({ status: 200, body: HEALTH_OK });
      }
      return fakeResponse({ status: 200, body: JSON.stringify(raw) });
    });
    const bridge = new TurnoutBridge();
    const state = await bridge.getState(undefined, 'conv-2');
    expect(state.dispatch_mode).toBe('auto');
    expect(state.selected?.job_id).toBe('job_2');
  });

  it('applyJob sends POST with force body and Content-Type header', async () => {
    installBrowser();
    const { calls } = installFetch((url) => {
      if (url === '/api/health') {
        return fakeResponse({ status: 200, body: HEALTH_OK });
      }
      return fakeResponse({ status: 200, body: JSON.stringify({ applied: true }) });
    });
    const bridge = new TurnoutBridge();
    const result = await bridge.applyJob('job_1', true);

    expect(result).toEqual({ applied: true });
    expect(calls[1]?.input).toBe('/api/jobs/job_1/apply');
    expect(calls[1]?.init?.method).toBe('POST');
    expect(calls[1]?.init?.body).toBe(JSON.stringify({ force: true }));
    expect(calls[1]?.init?.headers?.['Content-Type']).toBe('application/json');
  });

  it('applyJob surfaces 409 conflict error as TurnoutApiError', async () => {
    installBrowser();
    installFetch((url) => {
      if (url === '/api/health') {
        return fakeResponse({ status: 200, body: HEALTH_OK });
      }
      return fakeResponse({
        status: 409,
        body: JSON.stringify({
          error: {
            code: 'APPLY_CONFLICT',
            message: '工作区存在未提交修改',
            details: { conflicts: ['a.ts'] },
          },
        }),
      });
    });
    const bridge = new TurnoutBridge();
    await expect(bridge.applyJob('job_1')).rejects.toMatchObject({
      name: 'TurnoutApiError',
      code: 'APPLY_CONFLICT',
      message: '工作区存在未提交修改',
      conflicts: ['a.ts'],
    });
  });

  it('prompts for token on 401, retries with new token, and persists it', async () => {
    const { prompt, storage } = installBrowser({ promptResult: 'fresh-token' });
    let stateCalls = 0;
    const { calls } = installFetch((url, init) => {
      if (url === '/api/health') {
        return fakeResponse({ status: 200, body: HEALTH_OK });
      }
      stateCalls += 1;
      if (init?.headers?.['X-Turnout-Token'] === 'fresh-token') {
        return fakeResponse({ status: 200, body: JSON.stringify(BASE_STATE) });
      }
      return fakeResponse({ status: 401, body: '' });
    });
    const bridge = new TurnoutBridge();
    const state = await bridge.getState();

    expect(prompt).toHaveBeenCalledTimes(1);
    expect(stateCalls).toBe(2);
    expect(storage.get('turnout_web_token')).toBe('fresh-token');
    expect(calls.filter((c) => c.input === '/api/state')).toHaveLength(2);
    expect(calls[2]?.init?.headers?.['X-Turnout-Token']).toBe('fresh-token');
    expect(state.selected?.job_id).toBe('job_1');
  });

  it('throws UNAUTHORIZED when 401 prompt is cancelled', async () => {
    const { prompt } = installBrowser({ promptResult: null });
    installFetch((url) => {
      if (url === '/api/health') {
        return fakeResponse({ status: 200, body: HEALTH_OK });
      }
      return fakeResponse({ status: 401, body: 'denied' });
    });
    const bridge = new TurnoutBridge();
    await expect(bridge.getState()).rejects.toBeInstanceOf(TurnoutApiError);
    await bridge.connect().catch(() => undefined);
    await expect(bridge.getState()).rejects.toMatchObject({ code: 'UNAUTHORIZED' });
    expect(prompt).toHaveBeenCalled();
  });

  it('prompts before first request when health reports auth_required', async () => {
    const { prompt } = installBrowser({ promptResult: 'needed-token' });
    const { calls } = installFetch((url, init) => {
      if (url === '/api/health') {
        return fakeResponse({
          status: 200,
          body: JSON.stringify({ ok: true, auth_required: true }),
        });
      }
      expect(init?.headers?.['X-Turnout-Token']).toBe('needed-token');
      return fakeResponse({ status: 200, body: JSON.stringify(BASE_STATE) });
    });
    const bridge = new TurnoutBridge();
    await bridge.connect();
    await bridge.getState();

    expect(prompt).toHaveBeenCalledTimes(1);
    expect(calls).toHaveLength(2);
    expect(calls[0]?.init?.headers?.['X-Turnout-Token']).toBeUndefined();
  });

  it('throws UNAUTHORIZED without fetching state when auth_required and prompt cancelled', async () => {
    const { prompt } = installBrowser({ promptResult: '   ' });
    const { calls } = installFetch((url) => {
      if (url === '/api/health') {
        return fakeResponse({
          status: 200,
          body: JSON.stringify({ ok: true, auth_required: true }),
        });
      }
      return fakeResponse({ status: 200, body: JSON.stringify(BASE_STATE) });
    });
    const bridge = new TurnoutBridge();
    await bridge.connect();
    await expect(bridge.getState()).rejects.toMatchObject({
      code: 'UNAUTHORIZED',
      message: expect.stringContaining('X-Turnout-Token'),
    });
    expect(prompt).toHaveBeenCalledTimes(1);
    expect(calls).toHaveLength(1);
  });

  it('throws INVALID_RESPONSE when response body is not valid JSON', async () => {
    installBrowser();
    installFetch((url) => {
      if (url === '/api/health') {
        return fakeResponse({ status: 200, body: HEALTH_OK });
      }
      return fakeResponse({ status: 200, body: 'not-json' });
    });
    const bridge = new TurnoutBridge();
    await expect(bridge.listModels('codex')).rejects.toMatchObject({
      code: 'INVALID_RESPONSE',
    });
  });

  it('throws HTTP_ERROR when fetch rejects', async () => {
    installBrowser();
    vi.stubGlobal(
      'fetch',
      vi.fn(async (input: unknown) => {
        if (String(input) === '/api/health') {
          return fakeResponse({ status: 200, body: HEALTH_OK });
        }
        throw new Error('connection refused');
      }),
    );
    const bridge = new TurnoutBridge();
    await bridge.connect();
    await expect(bridge.listModels('codex')).rejects.toMatchObject({
      code: 'HTTP_ERROR',
      message: '无法连接本地 Web 桥接：connection refused',
    });
  });
});

interface IframeMockOptions {
  parentEqualsWindow?: boolean;
  noParent?: boolean;
}

function installIframeWindow(options: IframeMockOptions = {}) {
  const listeners = new Map<string, Set<(event: unknown) => void>>();
  const parent = { postMessage: vi.fn() };
  const win: Record<string, unknown> = {
    addEventListener: (type: string, cb: (event: unknown) => void) => {
      const set = listeners.get(type) ?? new Set<(event: unknown) => void>();
      set.add(cb);
      listeners.set(type, set);
    },
    removeEventListener: (type: string, cb: (event: unknown) => void) => {
      listeners.get(type)?.delete(cb);
    },
  };
  win.self = win;
  if (options.parentEqualsWindow) {
    win.parent = win;
  } else if (options.noParent) {
    win.parent = null;
  } else {
    win.parent = parent;
  }
  vi.stubGlobal('window', win);
  const dispatch = (data: unknown, source?: unknown) => {
    for (const cb of [...(listeners.get('message') ?? [])]) {
      cb(source === undefined ? { data } : { data, source });
    }
  };
  return { win, parent, dispatch, listeners };
}

type HostResponder = (msg: Record<string, unknown>, dispatch: (data: unknown) => void) => void;

function installIframeHost(
  responder?: HostResponder,
  options: IframeMockOptions = {},
) {
  const host = installIframeWindow(options);
  if (responder) {
    host.parent.postMessage.mockImplementation((message: Record<string, unknown>) => {
      responder(message, host.dispatch);
    });
  }
  return host;
}

function initializeResponder(hostContext: Record<string, unknown> = { theme: 'dark' }): HostResponder {
  return (msg, dispatch) => {
    if (msg.method === 'ui/initialize') {
      dispatch({ jsonrpc: '2.0', id: msg.id, result: { hostContext } });
    }
  };
}

describe('McpAppClient', () => {
  it('performs ui/initialize handshake and sends initialized notification', async () => {
    const { parent } = installIframeHost(
      initializeResponder({ theme: 'dark', containerDimensions: { maxHeight: 480 } }),
    );
    const client = new McpAppClient({ name: 'agy-turnout', version: '1.0.0' });

    const result = await client.connect(1000);

    expect(result).toEqual({ hostContext: { theme: 'dark', containerDimensions: { maxHeight: 480 } } });
    expect(client.getHostContext()).toEqual({
      theme: 'dark',
      containerDimensions: { maxHeight: 480 },
    });
    expect(parent.postMessage).toHaveBeenCalledTimes(2);

    const initMsg = parent.postMessage.mock.calls[0]?.[0] as Record<string, unknown> | undefined;
    expect(initMsg).toMatchObject({
      jsonrpc: '2.0',
      method: 'ui/initialize',
      params: {
        appCapabilities: {},
        appInfo: { name: 'agy-turnout', version: '1.0.0' },
        protocolVersion: '2026-01-26',
      },
    });
    expect(typeof initMsg?.id).toBe('number');
    expect(parent.postMessage.mock.calls[0]?.[1]).toBe('*');
    expect(parent.postMessage.mock.calls[1]?.[0]).toEqual({
      jsonrpc: '2.0',
      method: 'ui/notifications/initialized',
    });
    client.close();
  });

  it('rejects when window is missing, parent is missing, or parent equals window', async () => {
    vi.stubGlobal('window', undefined);
    const noWindow = new McpAppClient({ name: 'a', version: '1' });
    await expect(noWindow.connect(10)).rejects.toThrow(/iframe/i);

    installIframeWindow({ parentEqualsWindow: true });
    const sameParent = new McpAppClient({ name: 'a', version: '1' });
    await expect(sameParent.connect(10)).rejects.toThrow(/iframe/i);

    installIframeWindow({ noParent: true });
    const missingParent = new McpAppClient({ name: 'a', version: '1' });
    await expect(missingParent.connect(10)).rejects.toThrow(/iframe/i);
  });

  it('rejects cleanly when ui/initialize times out and cleans up listener', async () => {
    const { listeners } = installIframeHost();
    const client = new McpAppClient({ name: 'a', version: '1' });
    await expect(client.connect(10)).rejects.toThrow(/timed out/i);
    expect(listeners.get('message')?.size ?? 0).toBe(0);
  });

  it('merges host-context-changed into stored host context and notifies callback', async () => {
    const { dispatch } = installIframeHost(
      initializeResponder({ theme: 'dark', layout: 'panel' }),
    );
    const onhostcontextchanged = vi.fn();
    const client = new McpAppClient({ name: 'a', version: '1' });
    client.onhostcontextchanged = onhostcontextchanged;
    await client.connect(1000);

    expect(client.getHostContext()).toEqual({ theme: 'dark', layout: 'panel' });
    dispatch({
      jsonrpc: '2.0',
      method: 'ui/notifications/host-context-changed',
      params: { theme: 'light', extra: true },
    });

    expect(client.getHostContext()).toEqual({ theme: 'light', layout: 'panel', extra: true });
    expect(onhostcontextchanged).toHaveBeenCalledWith({ theme: 'light', extra: true });
    client.close();
  });

  it('dispatches tool-input and tool-result notifications to callbacks', async () => {
    const { dispatch } = installIframeHost(initializeResponder());
    const ontoolinput = vi.fn();
    const ontoolresult = vi.fn();
    const client = new McpAppClient({ name: 'a', version: '1' });
    client.ontoolinput = ontoolinput;
    client.ontoolresult = ontoolresult;
    await client.connect(1000);

    dispatch({
      jsonrpc: '2.0',
      method: 'ui/notifications/tool-input',
      params: { arguments: { job_id: 'job_1' } },
    });
    dispatch({
      jsonrpc: '2.0',
      method: 'ui/notifications/tool-result',
      params: { structuredContent: { ok: true } },
    });

    expect(ontoolinput).toHaveBeenCalledWith({ arguments: { job_id: 'job_1' } });
    expect(ontoolresult).toHaveBeenCalledWith({ structuredContent: { ok: true } });
    client.close();
  });

  it('callServerTool sends tools/call and resolves with result', async () => {
    const { parent } = installIframeHost((msg, dispatch) => {
      if (msg.method === 'ui/initialize') {
        dispatch({ jsonrpc: '2.0', id: msg.id, result: { hostContext: {} } });
        return;
      }
      if (msg.method === 'tools/call') {
        dispatch({
          jsonrpc: '2.0',
          id: msg.id,
          result: { content: [{ type: 'text', text: 'ok' }], structuredContent: { saved: true } },
        });
      }
    });
    const client = new McpAppClient({ name: 'a', version: '1' });
    await client.connect(1000);

    const result = await client.callServerTool(
      { name: 'turnout_ui_save_settings', arguments: { default_backend: 'codex' } },
      1000,
    );

    expect(result).toEqual({
      content: [{ type: 'text', text: 'ok' }],
      structuredContent: { saved: true },
    });
    const callMsg = parent.postMessage.mock.calls
      .map((call) => call[0] as Record<string, unknown>)
      .find((msg) => msg.method === 'tools/call');
    expect(callMsg).toMatchObject({
      jsonrpc: '2.0',
      method: 'tools/call',
      params: { name: 'turnout_ui_save_settings', arguments: { default_backend: 'codex' } },
    });
    client.close();
  });

  it('callServerTool rejects with JSON-RPC error message and code', async () => {
    installIframeHost((msg, dispatch) => {
      if (msg.method === 'ui/initialize') {
        dispatch({ jsonrpc: '2.0', id: msg.id, result: { hostContext: {} } });
        return;
      }
      if (msg.method === 'tools/call') {
        dispatch({
          jsonrpc: '2.0',
          id: msg.id,
          error: { code: -32602, message: 'Invalid params' },
        });
      }
    });
    const client = new McpAppClient({ name: 'a', version: '1' });
    await client.connect(1000);

    await expect(client.callServerTool({ name: 'bad_tool' }, 1000)).rejects.toMatchObject({
      message: 'Invalid params (code -32602)',
      code: -32602,
    });
    client.close();
  });

  it('replies to ui/resource-teardown after awaiting onteardown and answers ping', async () => {
    const { parent, dispatch } = installIframeHost(initializeResponder());
    let releaseTeardown: (() => void) | undefined;
    const onteardown = vi.fn(
      () =>
        new Promise<void>((resolve) => {
          releaseTeardown = resolve;
        }),
    );
    const client = new McpAppClient({ name: 'a', version: '1' });
    client.onteardown = onteardown;
    await client.connect(1000);
    expect(parent.postMessage).toHaveBeenCalledTimes(2);

    dispatch({ jsonrpc: '2.0', id: 'td-1', method: 'ui/resource-teardown', params: {} });
    expect(onteardown).toHaveBeenCalledTimes(1);
    expect(parent.postMessage).toHaveBeenCalledTimes(2);

    releaseTeardown?.();
    await vi.waitFor(() => {
      expect(parent.postMessage.mock.calls.at(-1)?.[0]).toEqual({
        jsonrpc: '2.0',
        id: 'td-1',
        result: {},
      });
    });

    dispatch({ jsonrpc: '2.0', id: 77, method: 'ping' });
    await vi.waitFor(() => {
      expect(parent.postMessage.mock.calls.at(-1)?.[0]).toEqual({
        jsonrpc: '2.0',
        id: 77,
        result: {},
      });
    });
    client.close();
  });

  it('close cleans up listener, rejects pending requests, and ignores later notifications', async () => {
    const { parent, dispatch, listeners } = installIframeHost(initializeResponder());
    const ontoolinput = vi.fn();
    const client = new McpAppClient({ name: 'a', version: '1' });
    client.ontoolinput = ontoolinput;
    await client.connect(1000);

    const pending = client.callServerTool({ name: 'turnout_ui_state' }, 5000);
    expect(parent.postMessage).toHaveBeenCalledTimes(3);
    client.close();
    await expect(pending).rejects.toThrow(/closed/i);
    expect(listeners.get('message')?.size ?? 0).toBe(0);

    dispatch({
      jsonrpc: '2.0',
      method: 'ui/notifications/tool-input',
      params: { arguments: { job_id: 'job_1' } },
    });
    expect(ontoolinput).not.toHaveBeenCalled();
    await expect(client.callServerTool({ name: 'turnout_ui_state' }, 100)).rejects.toThrow(
      /closed/i,
    );
  });

  it('attaches ResizeObserver after connect, sends size-changed, and disconnects on close', async () => {
    let roCallback:
      | ((entries: Array<{ contentRect: { width: number; height: number } }>) => void)
      | undefined;
    const observe = vi.fn();
    const disconnect = vi.fn();
    class FakeResizeObserver {
      constructor(cb: (entries: Array<{ contentRect: { width: number; height: number } }>) => void) {
        roCallback = cb;
      }
      observe = observe;
      disconnect = disconnect;
      unobserve = vi.fn();
    }
    vi.stubGlobal('ResizeObserver', FakeResizeObserver);
    vi.stubGlobal('document', { documentElement: {} });
    const { parent } = installIframeHost(initializeResponder());
    const client = new McpAppClient({ name: 'a', version: '1' });
    await client.connect(1000);

    expect(observe).toHaveBeenCalledTimes(1);
    roCallback?.([{ contentRect: { width: 800.4, height: 600.6 } }]);
    expect(parent.postMessage.mock.calls.at(-1)?.[0]).toEqual({
      jsonrpc: '2.0',
      method: 'ui/notifications/size-changed',
      params: { width: 800, height: 601 },
    });

    client.close();
    expect(disconnect).toHaveBeenCalledTimes(1);
  });

  it('ignores postMessage events from non-host sources', async () => {
    const { parent, dispatch } = installIframeHost(initializeResponder());
    const ontoolinput = vi.fn();
    const client = new McpAppClient({ name: 'a', version: '1' });
    client.ontoolinput = ontoolinput;
    await client.connect(1000);

    const rogueSource = { rogue: true };
    dispatch(
      {
        jsonrpc: '2.0',
        method: 'ui/notifications/tool-input',
        params: { arguments: { job_id: 'spoofed' } },
      },
      rogueSource,
    );
    expect(ontoolinput).not.toHaveBeenCalled();

    const beforePosts = parent.postMessage.mock.calls.length;
    dispatch({ jsonrpc: '2.0', id: 'spoof-ping', method: 'ping' }, rogueSource);
    expect(parent.postMessage).toHaveBeenCalledTimes(beforePosts);

    dispatch(
      {
        jsonrpc: '2.0',
        method: 'ui/notifications/tool-input',
        params: { arguments: { job_id: 'legit' } },
      },
      parent,
    );
    expect(ontoolinput).toHaveBeenCalledWith({ arguments: { job_id: 'legit' } });
    client.close();
  });

  it('replies with JSON-RPC -32601 for unknown host requests carrying an id', async () => {
    const { parent, dispatch } = installIframeHost(initializeResponder());
    const client = new McpAppClient({ name: 'a', version: '1' });
    await client.connect(1000);

    dispatch({ jsonrpc: '2.0', id: 'req-unknown', method: 'ui/future-method', params: {} }, parent);
    await vi.waitFor(() => {
      expect(parent.postMessage.mock.calls.at(-1)?.[0]).toEqual({
        jsonrpc: '2.0',
        id: 'req-unknown',
        error: {
          code: -32601,
          message: 'Method not found: ui/future-method',
        },
      });
    });
    client.close();
  });
});
