export interface McpAppInfo {
  name: string;
  version: string;
}

export interface McpServerToolCallParams {
  name: string;
  arguments?: Record<string, unknown>;
}

export interface McpAppClientCallbacks {
  ontoolinput?: (params: Record<string, unknown>) => void;
  ontoolresult?: (params: Record<string, unknown>) => void;
  onhostcontextchanged?: (params: Record<string, unknown>) => void;
  onteardown?: () => Promise<void> | void;
}

interface PendingRequest {
  resolve: (value: Record<string, unknown>) => void;
  reject: (reason?: unknown) => void;
  timer: ReturnType<typeof setTimeout>;
}

function isPlainObject(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

function createJsonRpcError(error: unknown): Error {
  const obj = isPlainObject(error) ? error : {};
  const code =
    typeof obj.code === 'number' || typeof obj.code === 'string' ? obj.code : undefined;
  const message =
    typeof obj.message === 'string' && obj.message ? obj.message : 'JSON-RPC request failed';
  const err = new Error(code !== undefined ? `${message} (code ${code})` : message) as Error & {
    code?: number | string;
  };
  if (code !== undefined) {
    err.code = code;
  }
  return err;
}

/**
 * Lightweight zero-dependency MCP Apps (SEP-1865) JSON-RPC 2.0 postMessage client.
 * Speaks the minimal subset used by the Turnout panel over `window.parent`.
 */
export class McpAppClient implements McpAppClientCallbacks {
  ontoolinput?: (params: Record<string, unknown>) => void;
  ontoolresult?: (params: Record<string, unknown>) => void;
  onhostcontextchanged?: (params: Record<string, unknown>) => void;
  onteardown?: () => Promise<void> | void;

  private readonly appInfo: McpAppInfo;
  private readonly capabilities: Record<string, unknown>;
  private hostContext: Record<string, unknown> | undefined;
  private win: Window | null = null;
  private hostWindow: Window | null = null;
  private resizeObserver: ResizeObserver | null = null;
  private lastWidth: number | null = null;
  private lastHeight: number | null = null;
  private nextId = 0;
  private connected = false;
  private closed = false;
  private readonly pending = new Map<string, PendingRequest>();

  constructor(appInfo: McpAppInfo, capabilities: Record<string, unknown> = {}) {
    this.appInfo = appInfo;
    this.capabilities = capabilities;
  }

  async connect(timeoutMs = 15000): Promise<Record<string, unknown>> {
    if (typeof window === 'undefined' || !window.parent || window.parent === window) {
      throw new Error('MCP Apps host unavailable: not running inside a host iframe.');
    }
    if (this.closed) {
      throw new Error('MCP client is closed');
    }
    if (this.connected && this.win) {
      return this.hostContext ?? {};
    }

    this.win = window;
    this.hostWindow = window.parent;
    window.addEventListener('message', this.handleMessage);

    try {
      const result = await this.sendRequest(
        'ui/initialize',
        {
          appCapabilities: this.capabilities,
          appInfo: this.appInfo,
          protocolVersion: '2026-01-26',
        },
        timeoutMs,
      );
      if (isPlainObject(result.hostContext)) {
        this.hostContext = { ...result.hostContext };
      }
      this.connected = true;
      this.post({
        jsonrpc: '2.0',
        method: 'ui/notifications/initialized',
      });
      this.attachResizeObserver();
      return result;
    } catch (err) {
      this.removeMessageListener();
      this.win = null;
      this.hostWindow = null;
      throw err;
    }
  }

  getHostContext(): Record<string, unknown> | undefined {
    return this.hostContext;
  }

  callServerTool(
    params: McpServerToolCallParams,
    timeoutMs = 30000,
  ): Promise<Record<string, unknown>> {
    if (this.closed) {
      return Promise.reject(new Error('MCP client is closed'));
    }
    return this.sendRequest('tools/call', params as unknown as Record<string, unknown>, timeoutMs);
  }

  close(): void {
    if (this.closed) {
      return;
    }
    this.closed = true;
    this.connected = false;
    this.removeMessageListener();
    this.win = null;
    this.hostWindow = null;
    if (this.resizeObserver) {
      try {
        this.resizeObserver.disconnect();
      } catch {
        // Best-effort observer cleanup.
      }
      this.resizeObserver = null;
    }
    for (const [key, pending] of this.pending) {
      clearTimeout(pending.timer);
      pending.reject(new Error('MCP client closed'));
      this.pending.delete(key);
    }
    this.pending.clear();
  }

  private post(message: Record<string, unknown>): void {
    const host = this.hostWindow;
    if (!host) {
      return;
    }
    try {
      host.postMessage(message, '*');
    } catch {
      // Ignore postMessage failures after host teardown.
    }
  }

  private sendRequest(
    method: string,
    params: Record<string, unknown> | undefined,
    timeoutMs: number,
  ): Promise<Record<string, unknown>> {
    return new Promise((resolve, reject) => {
      const host = this.hostWindow;
      if (!host) {
        reject(new Error('MCP client is not connected'));
        return;
      }
      const id = ++this.nextId;
      const key = String(id);
      const timer = setTimeout(() => {
        this.pending.delete(key);
        reject(new Error(`MCP request timed out after ${timeoutMs}ms: ${method}`));
      }, timeoutMs);
      this.pending.set(key, { resolve, reject, timer });
      const message: Record<string, unknown> = { jsonrpc: '2.0', id, method };
      if (params !== undefined) {
        message.params = params;
      }
      try {
        host.postMessage(message, '*');
      } catch (err) {
        clearTimeout(timer);
        this.pending.delete(key);
        reject(err instanceof Error ? err : new Error(String(err)));
      }
    });
  }

  private removeMessageListener(): void {
    const win = this.win;
    if (win && typeof win.removeEventListener === 'function') {
      win.removeEventListener('message', this.handleMessage);
    }
  }

  private readonly handleMessage = (event: MessageEvent): void => {
    if (this.closed) {
      return;
    }
    if (event?.source != null && this.hostWindow && event.source !== this.hostWindow) {
      return;
    }
    const data: unknown = event?.data;
    if (!isPlainObject(data)) {
      return;
    }
    if (data.jsonrpc !== '2.0') {
      return;
    }

    if (typeof data.method === 'string') {
      const params = isPlainObject(data.params) ? data.params : {};
      if (data.id !== undefined && data.id !== null) {
        void this.handleHostRequest(data.method, data.id, params);
      } else {
        this.handleHostNotification(data.method, params);
      }
      return;
    }

    if (data.id !== undefined && data.id !== null) {
      const key = String(data.id);
      const pending = this.pending.get(key);
      if (!pending) {
        return;
      }
      this.pending.delete(key);
      clearTimeout(pending.timer);
      if (data.error !== undefined && data.error !== null) {
        pending.reject(createJsonRpcError(data.error));
        return;
      }
      pending.resolve(isPlainObject(data.result) ? data.result : {});
    }
  };

  private handleHostNotification(method: string, params: Record<string, unknown>): void {
    if (method === 'ui/notifications/tool-input') {
      this.ontoolinput?.(params);
      return;
    }
    if (method === 'ui/notifications/tool-result') {
      this.ontoolresult?.(params);
      return;
    }
    if (method === 'ui/notifications/host-context-changed') {
      this.hostContext = { ...(this.hostContext ?? {}), ...params };
      this.onhostcontextchanged?.(params);
    }
  }

  private async handleHostRequest(
    method: string,
    id: unknown,
    _params: Record<string, unknown>,
  ): Promise<void> {
    if (method === 'ui/resource-teardown') {
      try {
        await this.onteardown?.();
      } catch {
        // Teardown errors must still be acknowledged to the host.
      }
      this.post({ jsonrpc: '2.0', id, result: {} });
      return;
    }
    if (method === 'ping') {
      this.post({ jsonrpc: '2.0', id, result: {} });
      return;
    }
    this.post({
      jsonrpc: '2.0',
      id,
      error: {
        code: -32601,
        message: `Method not found: ${method}`,
      },
    });
  }

  private attachResizeObserver(): void {
    if (this.resizeObserver) {
      return;
    }
    if (
      typeof ResizeObserver === 'undefined' ||
      typeof document === 'undefined' ||
      !document.documentElement
    ) {
      return;
    }
    const target = document.documentElement;
    try {
      this.resizeObserver = new ResizeObserver((entries) => {
        if (this.closed) {
          return;
        }
        const rect = entries[0]?.contentRect ?? target.getBoundingClientRect();
        const width = Math.round(rect.width);
        const height = Math.round(rect.height);
        if (width === this.lastWidth && height === this.lastHeight) {
          return;
        }
        this.lastWidth = width;
        this.lastHeight = height;
        this.post({
          jsonrpc: '2.0',
          method: 'ui/notifications/size-changed',
          params: { width, height },
        });
      });
      this.resizeObserver.observe(target);
    } catch {
      this.resizeObserver = null;
    }
  }
}
