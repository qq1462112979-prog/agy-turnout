import type {
  AdapterOptionSpec,
  AdapterUiSchema,
  ApplyPolicy,
  BackendSummary,
  DispatchMode,
  RouteTarget,
  RoutingConfig,
  SecretSlot,
  SecretSpec,
  SecretStatusItem,
} from '../types';

export const IDLE_TIMEOUT_PRESETS: readonly number[] = [0, 90, 180, 300];
export const HARD_TIMEOUT_PRESETS: readonly number[] = [0, 300, 1800];

export const DEFAULT_MAX_CONCURRENT_JOBS = 3;
export const MIN_MAX_CONCURRENT_JOBS = 1;
export const MAX_MAX_CONCURRENT_JOBS = 10;

export const DISPATCH_MODE_OPTIONS: readonly { value: DispatchMode; label: string }[] = [
  { value: 'auto', label: '自主派发' },
  { value: 'manual', label: '仅手动' },
];

export const DISPATCH_MODE_HELP: Record<DispatchMode, string> = {
  auto: '主控自由读写，仅对高杠杆独立重活自主派发，绝不拦截原生工具',
  manual: '仅在用户明确要求委派时触发',
};

export const APPLY_POLICY_OPTIONS: readonly { value: ApplyPolicy; label: string }[] = [
  { value: 'review', label: '先审后合' },
  { value: 'auto', label: '验证后自动合入' },
];

export const APPLY_POLICY_HELP: Record<ApplyPolicy, string> = {
  review: '默认：保留 Worktree，查看 Diff 与 verify 验证结果后手动合入',
  auto: '无冲突、无越界且 verify 通过时自动快照合入',
};

export function timeoutConflictMessage(idleSec: number, hardSec: number): string | null {
  if (hardSec > 0 && idleSec > hardSec) {
    return `静默超时（${idleSec}s）大于总时长上限（${hardSec}s）：静默超时会被总时长上限截断；请调大总时长上限，或将其设为不限（0）。`;
  }
  return null;
}

export function normalizeRouteTarget(raw: unknown, fallbackBackend: string): RouteTarget {
  if (raw && typeof raw === 'object') {
    const rec = raw as { backend?: unknown; model?: unknown };
    const b = typeof rec.backend === 'string' && rec.backend.trim() ? rec.backend.trim() : fallbackBackend;
    const m = typeof rec.model === 'string' ? rec.model.trim() : '';
    return { backend: b, model: b === 'follow_cheap' ? '' : m };
  }
  if (typeof raw === 'string' && raw.trim()) {
    const b = raw.trim();
    return { backend: b, model: '' };
  }
  return { backend: fallbackBackend, model: '' };
}

export function cloneRouting(routing: RoutingConfig): RoutingConfig {
  return {
    cheap: { backend: routing.cheap.backend, model: routing.cheap.model },
    strong: { backend: routing.strong.backend, model: routing.strong.model },
    ro: { backend: routing.ro.backend, model: routing.ro.model },
  };
}

export function routingEqual(a: RoutingConfig, b: RoutingConfig): boolean {
  return (
    a.cheap.backend === b.cheap.backend &&
    a.cheap.model === b.cheap.model &&
    a.strong.backend === b.strong.backend &&
    a.strong.model === b.strong.model &&
    a.ro.backend === b.ro.backend &&
    a.ro.model === b.ro.model
  );
}

export function errorMessage(err: unknown): string {
  return err instanceof Error ? err.message : String(err);
}

export function sanitizeOptionChoices(raw: unknown): { value: string; label: string }[] {
  if (!Array.isArray(raw)) return [];
  const out: { value: string; label: string }[] = [];
  const seen = new Set<string>();
  for (const item of raw) {
    if (!item || typeof item !== 'object') continue;
    const rec = item as { value?: unknown; label?: unknown };
    if (typeof rec.value !== 'string') continue;
    const value = rec.value;
    if (seen.has(value)) continue;
    seen.add(value);
    const label = typeof rec.label === 'string' && rec.label.trim() ? rec.label : value;
    out.push({ value, label });
  }
  return out;
}

export function sanitizeOptionSpecs(raw: unknown): AdapterOptionSpec[] {
  if (!Array.isArray(raw)) return [];
  const out: AdapterOptionSpec[] = [];
  const seen = new Set<string>();
  for (const item of raw) {
    if (!item || typeof item !== 'object') continue;
    const rec = item as Record<string, unknown>;
    const key = typeof rec.key === 'string' ? rec.key.trim() : '';
    if (!key || seen.has(key)) continue;
    seen.add(key);
    const spec: AdapterOptionSpec = {
      key,
      label: typeof rec.label === 'string' && rec.label.trim() ? rec.label : key,
      kind: typeof rec.kind === 'string' && rec.kind.trim() ? rec.kind : 'text',
    };
    if (Object.prototype.hasOwnProperty.call(rec, 'default')) spec.default = rec.default;
    if (Array.isArray(rec.choices)) spec.choices = sanitizeOptionChoices(rec.choices);
    if (typeof rec.placeholder === 'string') spec.placeholder = rec.placeholder;
    if (typeof rec.hint === 'string') spec.hint = rec.hint;
    out.push(spec);
  }
  return out;
}

export function sanitizeSecretSpecs(raw: unknown): SecretSpec[] {
  if (!Array.isArray(raw)) return [];
  const out: SecretSpec[] = [];
  const seen = new Set<string>();
  for (const item of raw) {
    if (!item || typeof item !== 'object') continue;
    const rec = item as Record<string, unknown>;
    const key = typeof rec.key === 'string' ? rec.key.trim() : '';
    if (!key || seen.has(key)) continue;
    seen.add(key);
    const spec: SecretSpec = {
      key,
      label: typeof rec.label === 'string' && rec.label.trim() ? rec.label : key,
    };
    if (typeof rec.required_for_headless === 'boolean') {
      spec.required_for_headless = rec.required_for_headless;
    }
    if (typeof rec.hint === 'string') spec.hint = rec.hint;
    out.push(spec);
  }
  return out;
}

export function sanitizeAdapterSchema(entry: unknown): AdapterUiSchema | null {
  if (!entry || typeof entry !== 'object' || Array.isArray(entry)) return null;
  const rec = entry as Record<string, unknown>;
  const type = typeof rec.type === 'string' ? rec.type : '';
  const displayName =
    typeof rec.display_name === 'string' && rec.display_name.trim() ? rec.display_name : type;
  return {
    type,
    display_name: displayName,
    options: sanitizeOptionSpecs(rec.options),
    secrets: sanitizeSecretSpecs(rec.secrets),
  };
}

export function sanitizeBackends(raw: unknown): BackendSummary[] {
  if (!Array.isArray(raw)) return [];
  const out: BackendSummary[] = [];
  for (const item of raw) {
    if (!item || typeof item !== 'object') continue;
    const rec = item as Partial<BackendSummary>;
    if (typeof rec.name !== 'string' || !rec.name.trim()) continue;
    const modelsRaw =
      rec.models && typeof rec.models === 'object'
        ? (rec.models as unknown as Record<string, unknown>)
        : {};
    const modeOptions =
      rec.mode_options && typeof rec.mode_options === 'object' && !Array.isArray(rec.mode_options)
        ? (rec.mode_options as Record<string, unknown>)
        : {};
    const envPresentRaw =
      rec.env_present && typeof rec.env_present === 'object' && !Array.isArray(rec.env_present)
        ? (rec.env_present as Record<string, unknown>)
        : {};
    const envPresent: Record<string, boolean> = {};
    for (const [key, value] of Object.entries(envPresentRaw)) {
      envPresent[key] = value === true;
    }
    out.push({
      name: rec.name,
      type: typeof rec.type === 'string' ? rec.type : '',
      enabled: rec.enabled === true,
      available: rec.available === true,
      resolved_command: typeof rec.resolved_command === 'string' ? rec.resolved_command : null,
      models: {
        cheap: typeof modelsRaw.cheap === 'string' ? modelsRaw.cheap : '',
        strong: typeof modelsRaw.strong === 'string' ? modelsRaw.strong : '',
      },
      default_model: typeof rec.default_model === 'string' ? rec.default_model : undefined,
      mode_options: modeOptions,
      env_present: envPresent,
      reason: typeof rec.reason === 'string' ? rec.reason : null,
    });
  }
  return out;
}

export function sanitizeSecretsMap(raw: unknown): Record<string, SecretStatusItem> {
  if (!raw || typeof raw !== 'object' || Array.isArray(raw)) return {};
  const out: Record<string, SecretStatusItem> = {};
  for (const [key, value] of Object.entries(raw as Record<string, unknown>)) {
    if (!value || typeof value !== 'object' || Array.isArray(value)) continue;
    const rec = value as Record<string, unknown>;
    out[key] = {
      configured: rec.configured === true,
      source: typeof rec.source === 'string' ? rec.source : 'none',
    };
  }
  return out;
}

export function sanitizeSecretSlots(raw: unknown): SecretSlot[] {
  if (!Array.isArray(raw)) return [];
  const out: SecretSlot[] = [];
  for (const item of raw) {
    if (!item || typeof item !== 'object' || Array.isArray(item)) continue;
    const rec = item as Record<string, unknown>;
    const id = typeof rec.id === 'string' ? rec.id.trim() : '';
    const slotBackend = typeof rec.backend === 'string' ? rec.backend.trim() : '';
    const envKey = typeof rec.env_key === 'string' ? rec.env_key.trim() : '';
    if (!id || !slotBackend || !envKey) continue;
    out.push({
      id,
      backend: slotBackend,
      env_key: envKey,
      label: typeof rec.label === 'string' && rec.label ? rec.label : envKey,
      active: rec.active === true,
      configured: rec.configured === true,
      source: 'vault',
      updated_at: typeof rec.updated_at === 'number' ? rec.updated_at : undefined,
    });
  }
  return out;
}

export function sanitizeModelChoicesMap(raw: unknown): Record<string, string[]> {
  if (!raw || typeof raw !== 'object' || Array.isArray(raw)) return {};
  const out: Record<string, string[]> = {};
  for (const [key, value] of Object.entries(raw as Record<string, unknown>)) {
    if (!Array.isArray(value)) continue;
    const models = value.filter(
      (item): item is string => typeof item === 'string' && item.trim().length > 0,
    );
    out[key] = models;
  }
  return out;
}
