import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  OpticalCollapse,
  OpticalScrollArea,
  OpticalSegmentedControl,
  useOpticalConfig,
  type OpticalTheme,
} from '../optical/react/index';
import { useOpticalContext } from '../optical/react/OpticalProvider';
import type {
  AcceptancePolicy,
  AdapterOptionSpec,
  AdapterUiSchema,
  ApplyPolicy,
  BackendSummary,
  DelegationLevel,
  DispatchMode,
  LimitsConfig,
  RouteTarget,
  RoutingConfig,
  SaveSettingsArgs,
  SecretSlot,
  SecretSpec,
  SecretStatusItem,
  SwarmConfig,
  SwarmIntensity,
} from '../types';
import { OpticalCombobox, type ComboboxOption } from './OpticalCombobox';

export interface SettingsDrawerProps {
  open: boolean;
  onClose: () => void;
  defaultBackend: string;
  routing?: RoutingConfig;
  limits?: LimitsConfig;
  swarm?: SwarmConfig;
  dispatchMode?: DispatchMode;
  delegationLevel?: DelegationLevel;
  applyPolicy?: ApplyPolicy;
  acceptancePolicy?: AcceptancePolicy;
  backends: BackendSummary[];
  secrets: Record<string, SecretStatusItem>;
  secretSlots?: SecretSlot[];
  supportsSecretSlots?: boolean;
  adapterSchemas?: Record<string, AdapterUiSchema>;
  modelChoices: Record<string, string[]>;
  modelsLoading: boolean;
  saving: boolean;
  onRefreshModels: (backend: string) => void;
  onSaveSettings: (args: SaveSettingsArgs) => Promise<void>;
  onSetModes: (params: {
    dispatch_mode?: DispatchMode;
    delegation_level?: DelegationLevel;
    apply_policy?: ApplyPolicy;
    acceptance_policy?: AcceptancePolicy;
  }) => void | Promise<void>;
}

const IDLE_TIMEOUT_PRESETS: readonly number[] = [0, 90, 180, 300];
const HARD_TIMEOUT_PRESETS: readonly number[] = [0, 300, 1800];

const SWARM_INTENSITY_DEFAULTS: Record<SwarmIntensity, number> = {
  off: 1,
  light: 2,
  standard: 4,
  turbo: 6,
};

const SWARM_INTENSITY_OPTIONS: readonly { value: SwarmIntensity; label: string }[] = [
  { value: 'off', label: '关闭' },
  { value: 'light', label: '轻度' },
  { value: 'standard', label: '标准' },
  { value: 'turbo', label: '高强' },
];

type TierLevel = 'conservative' | 'balanced' | 'max';
type TaskDispatchLevel = 'manual' | TierLevel;

const APPLY_POLICY_OPTIONS: readonly { value: ApplyPolicy; label: string }[] = [
  { value: 'review', label: '审阅合入' },
  { value: 'auto_apply', label: '自动合入' },
];

const APPLY_POLICY_HELP_ITEMS: readonly { value: ApplyPolicy; label: string; desc: string }[] = [
  { value: 'review', label: '审阅合入', desc: '写任务完成后先审阅 Diff，确认后再手动应用' },
  { value: 'auto_apply', label: '自动合入', desc: '写任务完成即先拍快照并自动合入，可随时撤回' },
];

const ACCEPTANCE_POLICY_OPTIONS: readonly { value: AcceptancePolicy; label: string }[] = [
  { value: 'auto', label: '智能' },
  { value: 'fast', label: '极速' },
  { value: 'standard', label: '常规' },
  { value: 'strict', label: '严格' },
];

const ACCEPTANCE_POLICY_HELP_ITEMS: readonly {
  value: AcceptancePolicy;
  label: string;
  desc: string;
}[] = [
  {
    value: 'auto',
    label: '智能',
    desc: '纯脚本按风险自动定档：低风险直过，多核心文件/跨文件影响/含业务标准时暂停合入回传审阅',
  },
  {
    value: 'fast',
    label: '极速',
    desc: '仅执行机械闸门（越界、静态体检、冲突），零额外审阅等待',
  },
  {
    value: 'standard',
    label: '常规',
    desc: '机械闸门放行，业务复审按需后置执行，有快照可随时撤回',
  },
  {
    value: 'strict',
    label: '严格',
    desc: '全部写任务先审后合：暂停自动合入，回传 Diff 与影响面审阅后再应用',
  },
];

export interface DelegationTierMeta {
  level: TierLevel;
  step: number;
  label: string;
  short: string;
  desc: string;
}

const DELEGATION_TIERS: readonly DelegationTierMeta[] = [
  {
    level: 'conservative',
    step: 1,
    label: '辅助',
    short: '辅助',
    desc: '核心源码永不拦截主控；超 3 文件只读/调研自动外包，外包 ≥3 个核心文件弹窗确认',
  },
  {
    level: 'balanced',
    step: 2,
    label: '省流',
    short: '省流',
    desc: '核心重构留给主控；超 2 文件只读与大段单测外包，外包 ≥3 个核心文件弹窗确认',
  },
  {
    level: 'max',
    step: 3,
    label: '极限',
    short: '极限',
    desc: '极限省主控额度：读码与 >30 行改码均强制外包，主控仅保留规划与终验',
  },
];

const TASK_DISPATCH_OPTIONS: readonly { value: TaskDispatchLevel; label: string }[] = [
  { value: 'manual', label: '手动' },
  ...DELEGATION_TIERS.map((tier) => ({
    value: tier.level,
    label: tier.short,
  })),
];

const DISPATCH_HELP_ITEMS: readonly { value: TaskDispatchLevel; label: string; desc: string }[] = [
  { value: 'manual', label: '手动', desc: '仅由主控执行，除非你明确要求外部子代理介入' },
  ...DELEGATION_TIERS.map((tier) => ({
    value: tier.level as TaskDispatchLevel,
    label: tier.label,
    desc: tier.desc,
  })),
];

function normalizeTierLevel(level?: DelegationLevel | string): TierLevel {
  if (level === 'conservative' || level === 'max') return level;
  // Legacy 'aggressive' maps safely to balanced so the segmented control stays valid.
  return 'balanced';
}

export function tierFromLevel(level?: DelegationLevel): DelegationTierMeta {
  const normalized = normalizeTierLevel(level);
  return DELEGATION_TIERS.find((t) => t.level === normalized) ?? DELEGATION_TIERS[1]!;
}

function timeoutConflictMessage(idleSec: number, hardSec: number): string | null {
  if (hardSec > 0 && idleSec > hardSec) {
    return `静默超时（${idleSec}s）大于总时长上限（${hardSec}s）：静默超时会被总时长上限截断；请调大总时长上限，或将其设为不限（0）。`;
  }
  return null;
}

function normalizeRouteTarget(raw: unknown, fallbackBackend: string): RouteTarget {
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

function cloneRouting(routing: RoutingConfig): RoutingConfig {
  return {
    cheap: { backend: routing.cheap.backend, model: routing.cheap.model },
    strong: { backend: routing.strong.backend, model: routing.strong.model },
    ro: { backend: routing.ro.backend, model: routing.ro.model },
  };
}

function routingEqual(a: RoutingConfig, b: RoutingConfig): boolean {
  return (
    a.cheap.backend === b.cheap.backend &&
    a.cheap.model === b.cheap.model &&
    a.strong.backend === b.strong.backend &&
    a.strong.model === b.strong.model &&
    a.ro.backend === b.ro.backend &&
    a.ro.model === b.ro.model
  );
}

function errorMessage(err: unknown): string {
  return err instanceof Error ? err.message : String(err);
}

function sanitizeOptionChoices(raw: unknown): { value: string; label: string }[] {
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

function sanitizeOptionSpecs(raw: unknown): AdapterOptionSpec[] {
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

function sanitizeSecretSpecs(raw: unknown): SecretSpec[] {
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

function sanitizeAdapterSchema(entry: unknown): AdapterUiSchema | null {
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

function sanitizeBackends(raw: unknown): BackendSummary[] {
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
      warm_session_ttl_min:
        typeof rec.warm_session_ttl_min === 'number' && Number.isFinite(rec.warm_session_ttl_min)
          ? rec.warm_session_ttl_min
          : 20,
      mode_options: modeOptions,
      env_present: envPresent,
      reason: typeof rec.reason === 'string' ? rec.reason : null,
    });
  }
  return out;
}

function sanitizeSecretsMap(raw: unknown): Record<string, SecretStatusItem> {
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

function sanitizeSecretSlots(raw: unknown): SecretSlot[] {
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

function sanitizeModelChoicesMap(raw: unknown): Record<string, string[]> {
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

const FOCUSABLE_SELECTOR =
  'a[href], button:not([disabled]), input:not([disabled]):not([type="hidden"]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])';

function getFocusableElements(root: HTMLElement): HTMLElement[] {
  return Array.from(root.querySelectorAll<HTMLElement>(FOCUSABLE_SELECTOR)).filter((el) => {
    if (el.hasAttribute('disabled')) return false;
    if (el.getAttribute('tabindex') === '-1') return false;
    if (el.getAttribute('aria-hidden') === 'true') return false;
    if (el.closest('[aria-hidden="true"]')) return false;
    const style = window.getComputedStyle(el);
    if (style.display === 'none' || style.visibility === 'hidden') return false;
    return true;
  });
}

const THEME_OPTIONS: readonly { value: OpticalTheme; label: string }[] = [
  { value: 'oled', label: '纯黑' },
  { value: 'white', label: '极白' },
  { value: 'deep-cyan', label: '青蓝' },
  { value: 'eclipse-red', label: '绯红' },
];

function SectionBlock(props: { eyebrow: string; right?: React.ReactNode; children: React.ReactNode }) {
  return (
    <section className="space-y-2">
      <div className="flex items-center justify-between gap-2 px-1">
        <div className="text-[11px] font-mono uppercase tracking-wider text-ink-subtle">
          {props.eyebrow}
        </div>
        {props.right}
      </div>
      <div className="rounded-opt-lg bg-surface-1 divide-y divide-divider">{props.children}</div>
    </section>
  );
}

function SwitchRow(props: {
  label: string;
  hint?: string;
  checked: boolean;
  onChange: (next: boolean) => void;
}) {
  const { label, hint, checked, onChange } = props;
  return (
    <div className="flex items-center justify-between gap-3 px-3.5 py-3">
      <div className="min-w-0">
        <div className="text-xs font-medium text-ink-primary truncate">{label}</div>
        {hint ? <div className="text-[11px] text-ink-muted truncate mt-0.5">{hint}</div> : null}
      </div>
      <button
        type="button"
        role="switch"
        aria-checked={checked}
        aria-label={label}
        className="optical-switch shrink-0"
        onClick={() => onChange(!checked)}
      />
    </div>
  );
}

function InlineSegmentedRow<T extends string>(props: {
  label: string;
  hint?: string;
  footerHint?: string;
  options: readonly { value: T; label: string }[];
  value: T;
  onChange: (next: T) => void;
}) {
  const { label, hint, footerHint, options, value, onChange } = props;
  return (
    <div className="px-3.5 py-2.5">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="min-w-0">
          <div className="text-xs font-medium text-ink-primary truncate" title={label}>
            {label}
          </div>
          {hint ? (
            <div className="text-[11px] text-ink-muted truncate mt-0.5" title={hint}>
              {hint}
            </div>
          ) : null}
        </div>
        <div className="shrink-0">
          <OpticalSegmentedControl options={options} value={value} onChange={onChange} ariaLabel={label} />
        </div>
      </div>
      {footerHint ? (
        <div className="mt-1.5 text-[11px] text-ink-muted leading-snug">
          {footerHint}
        </div>
      ) : null}
    </div>
  );
}

export function SettingsDrawer(props: SettingsDrawerProps) {
  const {
    open,
    onClose,
    defaultBackend: rawDefaultBackend,
    routing,
    limits,
    swarm: rawSwarm,
    dispatchMode = 'auto',
    delegationLevel = 'balanced',
    applyPolicy = 'review',
    acceptancePolicy = 'auto',
    backends: rawBackends,
    secrets: rawSecrets,
    secretSlots: rawSecretSlots = [],
    supportsSecretSlots: rawSupportsSecretSlots = false,
    adapterSchemas: rawAdapterSchemas,
    modelChoices: rawModelChoices,
    modelsLoading,
    saving,
    onRefreshModels,
    onSaveSettings,
    onSetModes,
  } = props;

  const optical = useOpticalContext();
  const { config, updateConfig } = useOpticalConfig();
  const dispatchValue: TaskDispatchLevel =
    dispatchMode === 'manual' ? 'manual' : tierFromLevel(delegationLevel).level;
  const activeDispatchDesc =
    DISPATCH_HELP_ITEMS.find((item) => item.value === dispatchValue)?.desc ?? '';
  const acceptancePolicyValue: AcceptancePolicy = ACCEPTANCE_POLICY_OPTIONS.some(
    (item) => item.value === acceptancePolicy,
  )
    ? acceptancePolicy
    : 'auto';
  const activeApplyDesc =
    APPLY_POLICY_HELP_ITEMS.find((item) => item.value === applyPolicy)?.desc ?? '';
  const activeAcceptanceDesc =
    ACCEPTANCE_POLICY_HELP_ITEMS.find((item) => item.value === acceptancePolicyValue)?.desc ?? '';

  const backends = useMemo(() => sanitizeBackends(rawBackends), [rawBackends]);
  const secrets = useMemo(() => sanitizeSecretsMap(rawSecrets), [rawSecrets]);
  const secretSlots = useMemo(() => sanitizeSecretSlots(rawSecretSlots), [rawSecretSlots]);
  const modelChoices = useMemo(() => sanitizeModelChoicesMap(rawModelChoices), [rawModelChoices]);
  const defaultBackend =
    typeof rawDefaultBackend === 'string' && rawDefaultBackend.trim()
      ? rawDefaultBackend.trim()
      : 'auto';
  const supportsSecretSlots = rawSupportsSecretSlots === true;

  const effectiveRouting: RoutingConfig = useMemo(
    () => ({
      cheap: normalizeRouteTarget(routing?.cheap, 'auto'),
      strong: normalizeRouteTarget(routing?.strong, 'auto'),
      ro: normalizeRouteTarget(routing?.ro, 'follow_cheap'),
    }),
    [routing],
  );
  const effectiveRoutingKey = [
    effectiveRouting.cheap.backend,
    effectiveRouting.cheap.model,
    effectiveRouting.strong.backend,
    effectiveRouting.strong.model,
    effectiveRouting.ro.backend,
    effectiveRouting.ro.model,
  ].join('\u0000');

  const effectiveSwarm: SwarmConfig = useMemo(() => {
    const intensity =
      rawSwarm &&
      (rawSwarm.intensity === 'off' ||
        rawSwarm.intensity === 'light' ||
        rawSwarm.intensity === 'standard' ||
        rawSwarm.intensity === 'turbo')
        ? rawSwarm.intensity
        : 'off';
    const maxConcurrency =
      rawSwarm &&
      typeof rawSwarm.max_concurrency === 'number' &&
      Number.isFinite(rawSwarm.max_concurrency) &&
      rawSwarm.max_concurrency >= 1 &&
      rawSwarm.max_concurrency <= 8
        ? Math.round(rawSwarm.max_concurrency)
        : 4;
    const strictFileLock =
      rawSwarm && typeof rawSwarm.strict_file_lock === 'boolean'
        ? rawSwarm.strict_file_lock
        : true;
    return {
      intensity,
      max_concurrency: maxConcurrency,
      strict_file_lock: strictFileLock,
    };
  }, [rawSwarm]);
  const effectiveSwarmKey = [
    effectiveSwarm.intensity,
    String(effectiveSwarm.max_concurrency),
    effectiveSwarm.strict_file_lock ? '1' : '0',
  ].join('\u0000');

  const [activeBackend, setActiveBackend] = useState<string>(
    defaultBackend === 'auto' ? (backends[0]?.name ?? '') : defaultBackend,
  );
  const [enabled, setEnabled] = useState<boolean>(false);
  const [defaultModel, setDefaultModel] = useState<string>('');
  const [optionDraft, setOptionDraft] = useState<Record<string, unknown>>({});
  const [routingDraft, setRoutingDraft] = useState<RoutingConfig>(() => cloneRouting(effectiveRouting));
  const [defaultBackendDraft, setDefaultBackendDraft] = useState<string>(defaultBackend);
  const [routingError, setRoutingError] = useState<string | null>(null);
  const [backendError, setBackendError] = useState<string | null>(null);
  const [swarmDraft, setSwarmDraft] = useState<SwarmConfig>(() => ({ ...effectiveSwarm }));
  const [swarmMaxDraft, setSwarmMaxDraft] = useState<string>(
    String(effectiveSwarm.max_concurrency),
  );
  const [swarmError, setSwarmError] = useState<string | null>(null);

  const persistedIdleTimeout =
    typeof limits?.idle_timeout_sec === 'number' && Number.isFinite(limits.idle_timeout_sec)
      ? limits.idle_timeout_sec
      : 300;
  const persistedHardTimeout =
    typeof limits?.default_timeout_sec === 'number' && Number.isFinite(limits.default_timeout_sec)
      ? limits.default_timeout_sec
      : 0;
  const [idleTimeoutDraft, setIdleTimeoutDraft] = useState<string>(String(persistedIdleTimeout));
  const [hardTimeoutDraft, setHardTimeoutDraft] = useState<string>(String(persistedHardTimeout));
  const [idleTimeoutError, setIdleTimeoutError] = useState<string | null>(null);
  const [hardTimeoutError, setHardTimeoutError] = useState<string | null>(null);

  // Multi-slot + custom env secret management (clean minimal row list)
  const [addingSecret, setAddingSecret] = useState<boolean>(false);
  const [newSecretKey, setNewSecretKey] = useState<string>('');
  const [newSecretLabel, setNewSecretLabel] = useState<string>('');
  const [newSecretValue, setNewSecretValue] = useState<string>('');
  const [editingSlotId, setEditingSlotId] = useState<string | null>(null);
  const [editSlotValue, setEditSlotValue] = useState<string>('');
  const [editSlotLabel, setEditSlotLabel] = useState<string>('');
  const [busySecretId, setBusySecretId] = useState<string | null>(null);
  const [secretError, setSecretError] = useState<string | null>(null);

  const backendRailRef = useRef<HTMLDivElement | null>(null);
  const autoRequestedBackends = useRef<Set<string>>(new Set());
  const drawerRef = useRef<HTMLElement | null>(null);
  const closeButtonRef = useRef<HTMLButtonElement | null>(null);
  const onCloseRef = useRef(onClose);
  onCloseRef.current = onClose;
  const secretBusyRef = useRef(false);
  const routingDirtyRef = useRef<
    Record<'cheap' | 'strong' | 'ro', { backend: boolean; model: boolean }>
  >({
    cheap: { backend: false, model: false },
    strong: { backend: false, model: false },
    ro: { backend: false, model: false },
  });
  const defaultBackendDirtyRef = useRef(false);
  const lastEditingSlotRef = useRef<SecretSlot | null>(null);
  const effectiveRoutingRef = useRef(effectiveRouting);
  effectiveRoutingRef.current = effectiveRouting;

  const backend = backends.find((item) => item.name === activeBackend) ?? null;
  const [warmTtlDraft, setWarmTtlDraft] = useState<string>(() =>
    String(backend?.warm_session_ttl_min ?? 20),
  );
  const [warmTtlError, setWarmTtlError] = useState<string | null>(null);

  const activeSchema: AdapterUiSchema | null = useMemo(() => {
    if (!backend) return null;
    const key = (backend.type || '').trim().toLowerCase();
    if (!key) return null;
    const schemaMap =
      rawAdapterSchemas && typeof rawAdapterSchemas === 'object' && !Array.isArray(rawAdapterSchemas)
        ? (rawAdapterSchemas as Record<string, unknown>)
        : null;
    if (!schemaMap) return null;
    const entry = Object.prototype.hasOwnProperty.call(schemaMap, key) ? schemaMap[key] : undefined;
    return sanitizeAdapterSchema(entry);
  }, [rawAdapterSchemas, backend]);

  const schemaOptions: readonly AdapterOptionSpec[] = useMemo(
    () => (activeSchema && Array.isArray(activeSchema.options) ? activeSchema.options : []),
    [activeSchema],
  );

  const backendSecrets: readonly SecretSpec[] = useMemo(
    () => (activeSchema && Array.isArray(activeSchema.secrets) ? activeSchema.secrets : []),
    [activeSchema],
  );

  const scopedSlots: SecretSlot[] = useMemo(() => {
    if (!backend) return [];
    return secretSlots.filter(
      (slot) => slot.backend === backend.name || slot.backend === '*',
    );
  }, [backend, secretSlots]);

  const secretKeyOptions: ComboboxOption[] = useMemo(() => {
    const out: ComboboxOption[] = [];
    const seen = new Set<string>();
    const pushOpt = (value: string, label: string) => {
      if (typeof value === 'string' && value.trim() && !seen.has(value)) {
        seen.add(value);
        out.push({ value, label: typeof label === 'string' && label ? label : value });
      }
    };
    backendSecrets.forEach((s) => pushOpt(s.key, `${s.label} · ${s.key}`));
    scopedSlots.forEach((s) => pushOpt(s.env_key, s.env_key));
    return out;
  }, [backendSecrets, scopedSlots]);

  const missingRequiredSpec = useMemo(() => {
    const activeSlotKeys = new Set(scopedSlots.filter((s) => s.active).map((s) => s.env_key));
    return (
      backendSecrets.find(
        (spec) =>
          spec.required_for_headless &&
          !activeSlotKeys.has(spec.key) &&
          !secrets[spec.key]?.configured,
      ) ?? null
    );
  }, [backendSecrets, scopedSlots, secrets]);

  const osEnvDetectedKeys = useMemo(() => {
    const vaultKeys = new Set(scopedSlots.map((s) => s.env_key));
    return backendSecrets
      .filter((spec) => !vaultKeys.has(spec.key) && secrets[spec.key]?.source === 'env')
      .map((spec) => spec.key);
  }, [backendSecrets, scopedSlots, secrets]);

  const backendKey = backend
    ? [
        backend.name,
        backend.enabled ? '1' : '0',
        backend.default_model ?? '',
        String(backend.warm_session_ttl_min ?? 20),
        backend.models?.cheap ?? '',
        backend.models?.strong ?? '',
        JSON.stringify(backend.mode_options ?? {}),
      ].join('|')
    : '';

  const activeEditingSlot = scopedSlots.find((s) => s.id === editingSlotId) ?? null;
  if (activeEditingSlot) {
    lastEditingSlotRef.current = activeEditingSlot;
  }
  const renderedEditingSlot = activeEditingSlot ?? lastEditingSlotRef.current;

  const resetSecretDrafts = useCallback(() => {
    setAddingSecret(false);
    setNewSecretKey('');
    setNewSecretLabel('');
    setNewSecretValue('');
    setEditingSlotId(null);
    setEditSlotValue('');
    setEditSlotLabel('');
    setSecretError(null);
    lastEditingSlotRef.current = null;
  }, []);

  useEffect(() => {
    setIdleTimeoutDraft(String(persistedIdleTimeout));
  }, [persistedIdleTimeout]);

  useEffect(() => {
    setHardTimeoutDraft(String(persistedHardTimeout));
  }, [persistedHardTimeout]);

  useEffect(() => {
    optical?.setOverlayOpen(open, 'optical-viewport');
  }, [open, optical]);

  // Drawer focus management: save trigger, focus close button, trap Tab, restore on close.
  useEffect(() => {
    if (!open) return;
    const previous = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    closeButtonRef.current?.focus();
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape' && !event.defaultPrevented) {
        event.preventDefault();
        onCloseRef.current();
        return;
      }
      if (event.key !== 'Tab') return;
      const root = drawerRef.current;
      if (!root) return;
      const focusables = getFocusableElements(root);
      if (focusables.length === 0) {
        event.preventDefault();
        return;
      }
      const active = document.activeElement instanceof HTMLElement ? document.activeElement : null;
      const first = focusables[0];
      const last = focusables[focusables.length - 1];
      if (!first || !last) {
        event.preventDefault();
        return;
      }
      if (event.shiftKey) {
        if (!active || !root.contains(active) || active === first) {
          event.preventDefault();
          last.focus();
        }
      } else if (!active || !root.contains(active) || active === last) {
        event.preventDefault();
        first.focus();
      }
    };
    window.addEventListener('keydown', onKeyDown);
    return () => {
      window.removeEventListener('keydown', onKeyDown);
      if (previous && document.contains(previous)) {
        previous.focus();
      }
    };
  }, [open]);

  // Clear all plaintext secret drafts whenever drawer opens/closes or backend tab changes.
  useEffect(() => {
    resetSecretDrafts();
  }, [open, activeBackend, resetSecretDrafts]);

  // Reset unsaved routing drafts cleanly on open/close/tab switch.
  useEffect(() => {
    routingDirtyRef.current = {
      cheap: { backend: false, model: false },
      strong: { backend: false, model: false },
      ro: { backend: false, model: false },
    };
    defaultBackendDirtyRef.current = false;
    setRoutingDraft(cloneRouting(effectiveRoutingRef.current));
    setDefaultBackendDraft(defaultBackend);
    setRoutingError(null);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open, activeBackend]);

  // Sync swarm drafts with persisted config on open or persisted change.
  useEffect(() => {
    setSwarmDraft({ ...effectiveSwarm });
    setSwarmMaxDraft(String(effectiveSwarm.max_concurrency));
    setSwarmError(null);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open, effectiveSwarmKey]);

  // Reconcile persisted routing updates without clobbering dirty inputs.
  useEffect(() => {
    setRoutingDraft((prev) => {
      const base = effectiveRoutingRef.current;
      const next = cloneRouting(base);
      for (const slot of ['cheap', 'strong', 'ro'] as const) {
        const dirty = routingDirtyRef.current[slot];
        if (open && (dirty.backend || dirty.model)) {
          next[slot] = {
            backend: dirty.backend ? prev[slot].backend : base[slot].backend,
            model: dirty.model ? prev[slot].model : base[slot].model,
          };
        }
      }
      return routingEqual(prev, next) ? prev : next;
    });
    if (!open || !defaultBackendDirtyRef.current) {
      setDefaultBackendDraft(defaultBackend);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [effectiveRoutingKey, defaultBackend]);

  useEffect(() => {
    if (!backend) return;
    setEnabled(backend.enabled);
    setDefaultModel(
      (
        backend.default_model ||
        backend.models?.cheap ||
        backend.models?.strong ||
        ''
      ).trim(),
    );
    const nextDraft: Record<string, unknown> = { ...(backend.mode_options ?? {}) };
    for (const spec of schemaOptions) {
      if (nextDraft[spec.key] === undefined && spec.default !== undefined) {
        nextDraft[spec.key] = spec.default;
      }
    }
    setOptionDraft(nextDraft);
    setWarmTtlDraft(String(backend.warm_session_ttl_min ?? 20));
    setWarmTtlError(null);
    setBackendError(null);
    // Re-hydrate draft only when selected backend or persisted config changes.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [backendKey]);

  useEffect(() => {
    if (!activeBackend && backends.length > 0) {
      setActiveBackend(backends[0]?.name ?? '');
    }
  }, [activeBackend, backends]);

  useEffect(() => {
    if (!open || modelsLoading) return;
    const needed = new Set<string>();
    if (activeBackend) needed.add(activeBackend);
    if (defaultBackend && defaultBackend !== 'auto') needed.add(defaultBackend);
    for (const entry of [effectiveRouting.cheap, effectiveRouting.strong, effectiveRouting.ro]) {
      if (entry.backend && entry.backend !== 'auto' && entry.backend !== 'follow_cheap') {
        needed.add(entry.backend);
      }
    }
    for (const target of needed) {
      if (
        backends.some((b) => b.name === target) &&
        modelChoices[target] === undefined &&
        !autoRequestedBackends.current.has(target)
      ) {
        autoRequestedBackends.current.add(target);
        onRefreshModels(target);
        break;
      }
    }
  }, [
    open,
    activeBackend,
    defaultBackend,
    effectiveRouting,
    backends,
    modelChoices,
    modelsLoading,
    onRefreshModels,
  ]);

  const buildModelOptions = (backendName: string): ComboboxOption[] => {
    const entry = modelChoices[backendName];
    const raw = Array.isArray(entry) ? entry : [];
    const seen = new Set<string>();
    const out: ComboboxOption[] = [];
    for (const item of raw) {
      if (typeof item === 'string' && item && !seen.has(item)) {
        seen.add(item);
        out.push({ value: item, label: item });
      }
    }
    return out;
  };

  const modelComboboxOptions: ComboboxOption[] = useMemo(
    () => buildModelOptions(activeBackend),
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [activeBackend, modelChoices],
  );

  const fallbackBackendName = useMemo(() => {
    const ready = backends.filter((b) => b.enabled && b.available);
    if (defaultBackend && defaultBackend !== 'auto') {
      const match = ready.find((b) => b.name === defaultBackend) ?? backends.find((b) => b.name === defaultBackend);
      if (match) return match.name;
    }
    return ready[0]?.name ?? backends[0]?.name ?? '';
  }, [backends, defaultBackend]);

  const handleOptionChange = (key: string, value: unknown) => {
    setOptionDraft((prev) => ({ ...prev, [key]: value }));
  };

  const handleSaveBackend = async () => {
    if (!backend) return;
    const warmTtlRaw = warmTtlDraft.trim();
    const parsedWarmTtl = /^\d+$/.test(warmTtlRaw) ? Number(warmTtlRaw) : NaN;
    if (!Number.isInteger(parsedWarmTtl) || parsedWarmTtl < 0 || parsedWarmTtl > 1440) {
      setWarmTtlError('请输入 0–1440 之间的整数分钟');
      return;
    }
    setWarmTtlError(null);
    const persisted = backend.mode_options ?? {};
    const modeOptions: Record<string, unknown> = {};
    for (const spec of schemaOptions) {
      const raw = optionDraft[spec.key];
      const normalized =
        spec.kind === 'boolean'
          ? raw === true
          : typeof raw === 'string'
            ? raw.trim()
            : raw;
      const alreadyPersisted = Object.prototype.hasOwnProperty.call(persisted, spec.key);
      if (!alreadyPersisted && normalized === spec.default) {
        continue;
      }
      if (normalized !== undefined) {
        modeOptions[spec.key] = normalized;
      }
    }
    setBackendError(null);
    try {
      await onSaveSettings({
        backend: backend.name,
        enabled,
        default_model: defaultModel.trim(),
        warm_session_ttl_min: parsedWarmTtl,
        ...(Object.keys(modeOptions).length > 0 ? { mode_options: modeOptions } : {}),
      });
    } catch (err) {
      setBackendError(`保存后端设置失败：${errorMessage(err)}`);
    }
  };

  const handleRouteBackendDraftChange = (
    slot: 'cheap' | 'strong' | 'ro',
    nextBackend: string,
  ) => {
    routingDirtyRef.current[slot].backend = true;
    setRoutingError(null);
    setRoutingDraft((prev) => ({
      ...prev,
      [slot]: {
        ...prev[slot],
        backend: typeof nextBackend === 'string' ? nextBackend : '',
      },
    }));
  };

  const commitRouteBackend = async (slot: 'cheap' | 'strong' | 'ro', rawNext: unknown) => {
    const cleaned = typeof rawNext === 'string' ? rawNext.trim() : '';
    const target = cleaned || (slot === 'ro' ? 'follow_cheap' : 'auto');
    const persisted = effectiveRoutingRef.current[slot];
    routingDirtyRef.current[slot].backend = false;
    setRoutingError(null);

    if (target === persisted.backend) {
      setRoutingDraft((prev) => ({
        ...prev,
        [slot]: {
          backend: persisted.backend,
          model: routingDirtyRef.current[slot].model ? prev[slot].model : persisted.model,
        },
      }));
      return;
    }

    routingDirtyRef.current[slot].model = false;
    setRoutingDraft((prev) => ({
      ...prev,
      [slot]: { backend: target, model: '' },
    }));
    if (
      target !== 'auto' &&
      target !== 'follow_cheap' &&
      modelChoices[target] === undefined &&
      !autoRequestedBackends.current.has(target)
    ) {
      autoRequestedBackends.current.add(target);
      onRefreshModels(target);
    }
    try {
      await onSaveSettings({
        routing: {
          [slot]: { backend: target, model: '' },
        },
      });
    } catch (err) {
      routingDirtyRef.current[slot] = { backend: false, model: false };
      setRoutingDraft((prev) => ({
        ...prev,
        [slot]: { backend: persisted.backend, model: persisted.model },
      }));
      setRoutingError(`保存路由失败：${errorMessage(err)}`);
    }
  };

  const handleRouteModelDraftChange = (
    slot: 'cheap' | 'strong' | 'ro',
    nextModel: string,
  ) => {
    routingDirtyRef.current[slot].model = true;
    setRoutingError(null);
    setRoutingDraft((prev) => ({
      ...prev,
      [slot]: {
        ...prev[slot],
        model: typeof nextModel === 'string' ? nextModel : '',
      },
    }));
  };

  const commitRouteModel = async (slot: 'cheap' | 'strong' | 'ro', rawNext: unknown) => {
    const nextModel = typeof rawNext === 'string' ? rawNext.trim() : '';
    const persisted = effectiveRoutingRef.current[slot];
    const currentBackend = routingDraft[slot]?.backend ?? persisted.backend;
    routingDirtyRef.current[slot].model = false;
    setRoutingError(null);
    if (slot === 'ro' && currentBackend === 'follow_cheap') {
      setRoutingDraft((prev) => ({
        ...prev,
        [slot]: { backend: prev[slot].backend, model: persisted.model },
      }));
      return;
    }
    if (nextModel === persisted.model) {
      setRoutingDraft((prev) => ({
        ...prev,
        [slot]: {
          backend: routingDirtyRef.current[slot].backend ? prev[slot].backend : persisted.backend,
          model: persisted.model,
        },
      }));
      return;
    }
    setRoutingDraft((prev) => ({
      ...prev,
      [slot]: {
        backend: routingDirtyRef.current[slot].backend ? prev[slot].backend : persisted.backend,
        model: nextModel,
      },
    }));
    if (slot === 'ro' && persisted.backend === 'follow_cheap') return;
    try {
      await onSaveSettings({
        routing: {
          [slot]: { backend: persisted.backend, model: nextModel },
        },
      });
    } catch (err) {
      routingDirtyRef.current[slot].model = false;
      setRoutingDraft((prev) => ({
        ...prev,
        [slot]: { backend: prev[slot].backend, model: persisted.model },
      }));
      setRoutingError(`保存路由失败：${errorMessage(err)}`);
    }
  };

  const handleDefaultBackendDraftChange = (next: string) => {
    defaultBackendDirtyRef.current = true;
    setRoutingError(null);
    setDefaultBackendDraft(typeof next === 'string' ? next : '');
  };

  const commitDefaultBackend = async (rawNext: unknown) => {
    const target = (typeof rawNext === 'string' ? rawNext.trim() : '') || 'auto';
    defaultBackendDirtyRef.current = false;
    setDefaultBackendDraft(target);
    setRoutingError(null);
    if (target === defaultBackend) return;
    try {
      await onSaveSettings({ default_backend: target });
    } catch (err) {
      defaultBackendDirtyRef.current = false;
      setDefaultBackendDraft(defaultBackend);
      setRoutingError(`保存默认兜底后端失败：${errorMessage(err)}`);
    }
  };

  const persistSwarm = async (next: SwarmConfig) => {
    setSwarmError(null);
    try {
      await onSaveSettings({ swarm: next });
    } catch (err) {
      setSwarmDraft({ ...effectiveSwarm });
      setSwarmMaxDraft(String(effectiveSwarm.max_concurrency));
      setSwarmError(`保存 Swarm 设置失败：${errorMessage(err)}`);
    }
  };

  const handleSwarmIntensityChange = (nextIntensity: SwarmIntensity) => {
    const nextMax = SWARM_INTENSITY_DEFAULTS[nextIntensity];
    const next: SwarmConfig = {
      ...swarmDraft,
      intensity: nextIntensity,
      max_concurrency: nextMax,
    };
    setSwarmDraft(next);
    setSwarmMaxDraft(String(nextMax));
    if (
      nextIntensity === effectiveSwarm.intensity &&
      nextMax === effectiveSwarm.max_concurrency
    ) {
      setSwarmError(null);
      return;
    }
    void persistSwarm(next);
  };

  const commitSwarmMaxConcurrency = async (raw: string) => {
    const trimmed = typeof raw === 'string' ? raw.trim() : '';
    if (!/^\d+$/.test(trimmed)) {
      setSwarmMaxDraft(String(effectiveSwarm.max_concurrency));
      setSwarmError('最大并发需为 1–8 的整数');
      return;
    }
    const parsed = Number(trimmed);
    if (!Number.isSafeInteger(parsed) || parsed < 1 || parsed > 8) {
      setSwarmMaxDraft(String(effectiveSwarm.max_concurrency));
      setSwarmError('最大并发需为 1–8 的整数');
      return;
    }
    if (parsed === effectiveSwarm.max_concurrency && parsed === swarmDraft.max_concurrency) {
      setSwarmMaxDraft(String(parsed));
      setSwarmError(null);
      return;
    }
    const next: SwarmConfig = { ...swarmDraft, max_concurrency: parsed };
    setSwarmDraft(next);
    setSwarmMaxDraft(String(parsed));
    if (parsed === effectiveSwarm.max_concurrency) {
      setSwarmError(null);
      return;
    }
    await persistSwarm(next);
  };

  const handleSwarmStrictLockChange = (nextChecked: boolean) => {
    const next: SwarmConfig = { ...swarmDraft, strict_file_lock: nextChecked };
    setSwarmDraft(next);
    if (nextChecked === effectiveSwarm.strict_file_lock) {
      setSwarmError(null);
      return;
    }
    void persistSwarm(next);
  };

  const parseTimeoutInteger = (raw: string): number | null => {
    const trimmed = typeof raw === 'string' ? raw.trim() : '';
    if (!/^\d+$/.test(trimmed)) return null;
    const parsed = Number(trimmed);
    return Number.isSafeInteger(parsed) ? parsed : null;
  };

  const draftIdleTimeout = parseTimeoutInteger(idleTimeoutDraft) ?? persistedIdleTimeout;
  const draftHardTimeout = parseTimeoutInteger(hardTimeoutDraft) ?? persistedHardTimeout;
  const timeoutConflict = timeoutConflictMessage(draftIdleTimeout, draftHardTimeout);

  const commitIdleTimeout = async (raw: string) => {
    const parsed = parseTimeoutInteger(raw);
    if (parsed === null) {
      setIdleTimeoutError('静音超时需为非负整数秒数');
      setIdleTimeoutDraft(String(persistedIdleTimeout));
      return;
    }
    if (parsed !== 0 && (parsed < 15 || parsed > 600)) {
      setIdleTimeoutError('静音超时需为 0 或 15–600 的整数');
      setIdleTimeoutDraft(String(persistedIdleTimeout));
      return;
    }
    if (parsed === persistedIdleTimeout) {
      setIdleTimeoutDraft(String(persistedIdleTimeout));
      setIdleTimeoutError(null);
      return;
    }
    const conflict = timeoutConflictMessage(parsed, persistedHardTimeout);
    if (conflict) {
      setIdleTimeoutDraft(String(persistedIdleTimeout));
      setIdleTimeoutError(conflict);
      return;
    }
    setIdleTimeoutDraft(String(parsed));
    setIdleTimeoutError(null);
    try {
      await onSaveSettings({ limits: { idle_timeout_sec: parsed } });
    } catch (err) {
      setIdleTimeoutDraft(String(persistedIdleTimeout));
      setIdleTimeoutError(`保存静音超时失败：${errorMessage(err)}`);
    }
  };

  const commitHardTimeout = async (raw: string) => {
    const parsed = parseTimeoutInteger(raw);
    if (parsed === null) {
      setHardTimeoutError('总时长上限需为 0 或 30–3600 的整数');
      setHardTimeoutDraft(String(persistedHardTimeout));
      return;
    }
    if (parsed !== 0 && (parsed < 30 || parsed > 3600)) {
      setHardTimeoutError('总时长上限需为 0 或 30–3600 的整数');
      setHardTimeoutDraft(String(persistedHardTimeout));
      return;
    }
    if (parsed === persistedHardTimeout) {
      setHardTimeoutDraft(String(persistedHardTimeout));
      setHardTimeoutError(null);
      return;
    }
    const conflict = timeoutConflictMessage(persistedIdleTimeout, parsed);
    if (conflict) {
      setHardTimeoutDraft(String(persistedHardTimeout));
      setHardTimeoutError(conflict);
      return;
    }
    setHardTimeoutDraft(String(parsed));
    setHardTimeoutError(null);
    try {
      await onSaveSettings({ limits: { default_timeout_sec: parsed } });
    } catch (err) {
      setHardTimeoutDraft(String(persistedHardTimeout));
      setHardTimeoutError(`保存总时长上限失败：${errorMessage(err)}`);
    }
  };

  const applyIdleTimeoutPreset = async (sec: number) => {
    const conflict = timeoutConflictMessage(sec, persistedHardTimeout);
    if (conflict) {
      setIdleTimeoutDraft(String(persistedIdleTimeout));
      setIdleTimeoutError(conflict);
      return;
    }
    setIdleTimeoutDraft(String(sec));
    setIdleTimeoutError(null);
    if (sec === persistedIdleTimeout) return;
    try {
      await onSaveSettings({ limits: { idle_timeout_sec: sec } });
    } catch (err) {
      setIdleTimeoutDraft(String(persistedIdleTimeout));
      setIdleTimeoutError(`保存静音超时失败：${errorMessage(err)}`);
    }
  };

  const applyHardTimeoutPreset = async (sec: number) => {
    const conflict = timeoutConflictMessage(persistedIdleTimeout, sec);
    if (conflict) {
      setHardTimeoutDraft(String(persistedHardTimeout));
      setHardTimeoutError(conflict);
      return;
    }
    setHardTimeoutDraft(String(sec));
    setHardTimeoutError(null);
    if (sec === persistedHardTimeout) return;
    try {
      await onSaveSettings({ limits: { default_timeout_sec: sec } });
    } catch (err) {
      setHardTimeoutDraft(String(persistedHardTimeout));
      setHardTimeoutError(`保存总时长上限失败：${errorMessage(err)}`);
    }
  };

  const withSecretLock = async (busyId: string, action: () => Promise<void>): Promise<void> => {
    if (secretBusyRef.current) return;
    secretBusyRef.current = true;
    setBusySecretId(busyId);
    setSecretError(null);
    try {
      await action();
    } catch (err) {
      setSecretError(`密钥操作失败：${errorMessage(err)}`);
    } finally {
      secretBusyRef.current = false;
      setBusySecretId(null);
    }
  };

  const handleAddSecretSlot = async () => {
    if (!backend) return;
    const key = newSecretKey.trim().toUpperCase();
    const val = newSecretValue.trim();
    if (!key || !val) return;
    await withSecretLock('__add__', async () => {
      await onSaveSettings({
        secret_action: 'add',
        secret_backend: backend.name,
        secret_key: key,
        secret_label: newSecretLabel.trim() || undefined,
        secret_value: val,
      });
      setNewSecretKey('');
      setNewSecretValue('');
      setNewSecretLabel('');
      setAddingSecret(false);
      setEditingSlotId(null);
      setEditSlotValue('');
      setEditSlotLabel('');
    });
  };

  const handleUpdateSecretSlot = async (slotId: string) => {
    const val = editSlotValue.trim();
    const lbl = editSlotLabel.trim();
    const knownSlot = scopedSlots.find((s) => s.id === slotId) ?? lastEditingSlotRef.current;
    const originalLabel = (knownSlot?.label ?? '').trim();
    const labelChanged = lbl !== originalLabel;
    if (!val && !labelChanged) return;
    await withSecretLock(slotId, async () => {
      await onSaveSettings({
        secret_action: 'update',
        secret_id: slotId,
        ...(val ? { secret_value: val } : {}),
        secret_label: lbl,
      });
      setEditSlotValue('');
      setEditSlotLabel('');
      setEditingSlotId(null);
    });
  };

  const handleActivateSecretSlot = async (slotId: string) => {
    await withSecretLock(slotId, async () => {
      await onSaveSettings({
        secret_action: 'activate',
        secret_id: slotId,
      });
    });
  };

  const handleDeleteSecretSlot = async (slotId: string) => {
    await withSecretLock(slotId, async () => {
      await onSaveSettings({
        secret_action: 'delete',
        secret_id: slotId,
      });
      if (editingSlotId === slotId) {
        setEditingSlotId(null);
        setEditSlotValue('');
        setEditSlotLabel('');
      }
    });
  };

  const handleBackendWheel = (event: React.WheelEvent<HTMLDivElement>) => {
    const el = backendRailRef.current;
    if (!el || el.scrollWidth <= el.clientWidth) return;
    if (Math.abs(event.deltaY) > Math.abs(event.deltaX)) {
      event.preventDefault();
      el.scrollLeft += event.deltaY;
    }
  };

  const renderSchemaOption = (spec: AdapterOptionSpec) => {
    const rawVal = optionDraft[spec.key] ?? spec.default;
    const choices = Array.isArray(spec.choices) ? spec.choices : [];

    if (spec.kind === 'boolean') {
      const checked = rawVal === true;
      return (
        <SwitchRow
          key={spec.key}
          label={spec.label}
          hint={spec.hint}
          checked={checked}
          onChange={(next) => handleOptionChange(spec.key, next)}
        />
      );
    }

    if (spec.kind === 'select' && choices.length > 0 && choices.length <= 3) {
      const strVal =
        typeof rawVal === 'string' && choices.some((choice) => choice.value === rawVal)
          ? rawVal
          : (choices[0]?.value ?? '');
      return (
        <InlineSegmentedRow
          key={spec.key}
          label={spec.label}
          hint={spec.hint}
          options={choices}
          value={strVal}
          onChange={(next) => handleOptionChange(spec.key, next)}
        />
      );
    }

    if (spec.kind === 'combobox') {
      const strVal = typeof rawVal === 'string' ? rawVal : '';
      const opts: ComboboxOption[] = choices.map((c) => ({
        value: c.value,
        label: c.label,
      }));
      return (
        <div key={spec.key} className="flex items-center gap-3 px-3.5 py-2.5">
          <div className="w-[72px] shrink-0">
            <div className="text-xs font-medium text-ink-primary truncate">{spec.label}</div>
          </div>
          <OpticalCombobox
            value={strVal}
            onChange={(next) => handleOptionChange(spec.key, next)}
            options={opts}
            placeholder={spec.placeholder ?? '选择或输入'}
            ariaLabel={spec.label}
          />
        </div>
      );
    }

    const textVal = typeof rawVal === 'string' ? rawVal : '';
    return (
      <div key={spec.key} className="flex items-center gap-3 px-3.5 py-2.5">
        <div className="w-[72px] shrink-0">
          <div className="text-xs font-medium text-ink-primary truncate">{spec.label}</div>
        </div>
        <div className="optical-prism prism-focus-within rounded-opt-md flex-1 min-w-0">
          <input
            type="text"
            value={textVal}
            onChange={(event) => handleOptionChange(spec.key, event.target.value)}
            placeholder={spec.placeholder}
            aria-label={spec.label}
            spellCheck={false}
            className="w-full rounded-opt-md bg-surface-2 px-2.5 py-1.5 text-xs text-ink-primary placeholder:text-ink-subtle focus:bg-surface-3 outline-none transition-colors duration-150"
          />
        </div>
      </div>
    );
  };

  const defaultBackendOptions: ComboboxOption[] = useMemo(
    () => [
      { value: 'auto', label: '自动按优先级' },
      ...backends.map((item) => ({
        value: item.name,
        label: item.enabled && item.available ? item.name : `${item.name}（未启用）`,
      })),
    ],
    [backends],
  );

  const routingBackendOptions: ComboboxOption[] = useMemo(
    () => [
      { value: 'auto', label: '自动' },
      ...backends.map((item) => ({
        value: item.name,
        label: item.enabled && item.available ? item.name : `${item.name}（未启用）`,
      })),
    ],
    [backends],
  );

  const roRoutingBackendOptions: ComboboxOption[] = useMemo(
    () => [
      { value: 'follow_cheap', label: '跟随轻任务' },
      ...routingBackendOptions,
    ],
    [routingBackendOptions],
  );

  const renderedEditingLabel = (renderedEditingSlot?.label ?? '').trim();
  const editSlotLabelChanged = editSlotLabel.trim() !== renderedEditingLabel;
  const canSubmitEditSlot = editSlotValue.trim().length > 0 || editSlotLabelChanged;

  return (
    <>
      <div
        className="optical-backdrop"
        data-open={open ? 'true' : 'false'}
        aria-hidden={!open}
        onClick={onClose}
      />
      <aside
        ref={drawerRef}
        role="dialog"
        aria-modal="true"
        className="optical-drawer optical-prism prism-hover flex flex-col overflow-hidden"
        data-open={open ? 'true' : 'false'}
        aria-hidden={!open}
        aria-label="插件设置"
      >
        <header className="flex items-center justify-between gap-3 border-b border-divider px-4 py-3.5 shrink-0">
          <div className="min-w-0">
            <div className="text-[10px] font-mono uppercase tracking-wider text-ink-subtle">
              TURNOUT CONFIG
            </div>
            <h2 className="text-sm font-medium text-ink-primary mt-0.5">全局配置</h2>
          </div>
          <button
            ref={closeButtonRef}
            type="button"
            className="optical-btn-ghost w-7 h-7 rounded-full flex items-center justify-center text-sm cursor-pointer"
            aria-label="关闭设置"
            onClick={onClose}
          >
            ×
          </button>
        </header>

        <OpticalScrollArea
          meltSurface="surface-2"
          className="flex-1 min-h-0"
          viewportClassName="h-full px-4 py-5 space-y-6"
        >
          {/* 01 // Backend Adapter, Models & Current-Backend Native Secret Table */}
          <SectionBlock eyebrow="01 / 子代理与凭据">
            {backends.length > 0 ? (
              <div className="flex items-center justify-between gap-2 px-3 py-2">
                <div
                  ref={backendRailRef}
                  onWheel={handleBackendWheel}
                  role="tablist"
                  aria-label="编辑目标后端"
                  className="optical-scroll-viewport flex items-center gap-1 min-w-0 flex-1 overflow-x-auto"
                >
                  {backends.map((item) => (
                    <button
                      key={item.name}
                      type="button"
                      role="tab"
                      className="optical-file-tab inline-flex items-center gap-1.5 shrink-0 whitespace-nowrap"
                      aria-selected={item.name === activeBackend}
                      onClick={() => {
                        setActiveBackend(item.name);
                        resetSecretDrafts();
                        routingDirtyRef.current = {
                          cheap: { backend: false, model: false },
                          strong: { backend: false, model: false },
                          ro: { backend: false, model: false },
                        };
                        defaultBackendDirtyRef.current = false;
                        setRoutingDraft(cloneRouting(effectiveRoutingRef.current));
                        setDefaultBackendDraft(defaultBackend);
                        setRoutingError(null);
                        setBackendError(null);
                      }}
                    >
                      <span
                        className={`inline-block h-1.5 w-1.5 rounded-full ${
                          item.enabled && item.available ? 'bg-status-success' : 'bg-ink-subtle'
                        }`}
                        aria-hidden="true"
                      />
                      <span>{item.name}</span>
                    </button>
                  ))}
                </div>
                <button
                  type="button"
                  disabled={modelsLoading || !activeBackend}
                  onClick={() => {
                    if (activeBackend) onRefreshModels(activeBackend);
                  }}
                  className="optical-btn-ghost shrink-0 rounded-full px-2.5 py-1 text-[11px] font-medium min-w-[60px] whitespace-nowrap cursor-pointer disabled:opacity-50"
                >
                  {modelsLoading ? '刷新中…' : '刷新模型'}
                </button>
              </div>
            ) : (
              <div className="px-3.5 py-3 text-xs text-ink-muted">暂无已配置后端</div>
            )}

            {backend ? (
              <OpticalCollapse open contentKey={backend.name} allowOverflowWhenSettled>
                <div className="divide-y divide-divider">
                  <SwitchRow
                    label={`启用 ${activeSchema?.display_name || backend.name}`}
                    hint={backend.available ? `已就绪 · ${backend.type}` : (backend.reason ?? '未检测到 CLI')}
                    checked={enabled}
                    onChange={setEnabled}
                  />

                  <div className="flex items-center gap-3 px-3.5 py-2.5">
                    <div className="w-[72px] shrink-0">
                      <div className="text-xs font-medium text-ink-primary">兜底模型</div>
                      <div className="text-[10px] text-ink-subtle">留空/降级</div>
                    </div>
                    <OpticalCombobox
                      value={defaultModel}
                      onChange={setDefaultModel}
                      options={modelComboboxOptions}
                      placeholder="可选，路由未指定模型或降级时使用"
                      ariaLabel="后端兜底模型"
                      mono
                      loading={modelsLoading}
                      onRefresh={() => onRefreshModels(backend.name)}
                    />
                  </div>

                  <div className="flex items-center justify-between gap-3 px-3.5 py-2.5">
                    <div className="min-w-0">
                      <div className="text-xs font-medium text-ink-primary">缓存软时限</div>
                      {warmTtlError ? (
                        <div
                          role="alert"
                          className="mt-0.5 text-[11px] text-status-danger truncate"
                        >
                          {warmTtlError}
                        </div>
                      ) : (
                        <div className="mt-0.5 text-[11px] text-ink-muted truncate">
                          自动续写旧会话的时间窗；填 0 关闭，默认 20 分钟
                        </div>
                      )}
                    </div>
                    <div className="flex items-center gap-1.5 shrink-0">
                      <div className="optical-prism prism-focus-within rounded-opt-md">
                        <input
                          type="text"
                          inputMode="numeric"
                          pattern="[0-9]*"
                          placeholder="20"
                          value={warmTtlDraft}
                          onChange={(e) => {
                            setWarmTtlDraft(e.target.value);
                            if (warmTtlError) setWarmTtlError(null);
                          }}
                          aria-label="缓存软时限分钟数"
                          className="w-[56px] rounded-opt-md bg-surface-2 px-2 py-1 text-[11px] font-mono optical-tabular text-right text-ink-primary focus:bg-surface-3 outline-none"
                        />
                      </div>
                      <span className="text-[11px] text-ink-muted">分钟</span>
                    </div>
                  </div>

                  {!activeSchema ? (
                    <div className="px-3.5 py-2.5 text-[11px] text-ink-subtle leading-relaxed">
                      未获取到该后端的适配器选项元数据，暂不展示或猜测其私有选项。
                    </div>
                  ) : schemaOptions.length > 0 ? (
                    schemaOptions.map((spec) => renderSchemaOption(spec))
                  ) : (
                    <div className="px-3.5 py-2.5 text-[11px] text-ink-subtle leading-relaxed">
                      该适配器未声明可配置选项。
                    </div>
                  )}

                  {/* Rewritten Local Secret Vault UI: zero duplicate placeholder rows, multi-slot relay + custom env keys */}
                  <div className="px-3.5 py-3">
                    <div className="flex items-center justify-between gap-2">
                      <div className="flex items-center gap-2 min-w-0">
                        <span className="text-xs font-medium text-ink-primary whitespace-nowrap">
                          本地密钥
                        </span>
                        {supportsSecretSlots && scopedSlots.length > 0 ? (
                          <span className="text-[10px] text-ink-subtle optical-tabular whitespace-nowrap">
                            已存 {scopedSlots.length} 把
                          </span>
                        ) : null}
                      </div>
                      {supportsSecretSlots ? (
                        <button
                          type="button"
                          disabled={saving}
                          onClick={() => {
                            if (!addingSecret) {
                              setNewSecretKey(
                                missingRequiredSpec?.key ?? backendSecrets[0]?.key ?? '',
                              );
                              setNewSecretLabel('');
                              setNewSecretValue('');
                              setEditingSlotId(null);
                              setEditSlotValue('');
                              setEditSlotLabel('');
                              setSecretError(null);
                              setAddingSecret(true);
                            } else {
                              resetSecretDrafts();
                            }
                          }}
                          className="optical-btn-ghost rounded-full px-2.5 py-0.5 text-[10px] font-medium whitespace-nowrap cursor-pointer disabled:opacity-50"
                        >
                          {addingSecret ? '收起' : '+ 添加密钥'}
                        </button>
                      ) : null}
                    </div>

                    {secretError ? (
                      <div
                        role="alert"
                        className="mt-2 rounded-opt-md bg-surface-2 px-2.5 py-2 text-[11px] text-status-danger leading-relaxed"
                      >
                        {secretError}
                      </div>
                    ) : null}

                    {!activeSchema ? (
                      <div className="mt-2 rounded-opt-md bg-surface-2 px-2.5 py-2 text-[11px] text-ink-subtle leading-relaxed">
                        未获取到该后端的凭据元数据，无法推断所需环境变量；可手动添加或管理已有密钥槽位。
                      </div>
                    ) : null}

                    {!supportsSecretSlots ? (
                      <div className="mt-2 space-y-1.5">
                        <div className="rounded-opt-md bg-surface-2 px-2.5 py-2 text-[11px] text-status-warning leading-relaxed">
                          后台服务尚未加载新版多密钥模块，请重启 Antigravity 后再管理密钥。
                        </div>
                        {backendSecrets.map((spec) => {
                          const st = secrets[spec.key];
                          const ok = st?.configured === true;
                          return (
                            <div
                              key={spec.key}
                              className="flex items-center justify-between gap-2 rounded-opt-md bg-surface-2 px-2.5 py-2"
                            >
                              <div className="flex items-center gap-2 min-w-0">
                                <span
                                  className={`h-1.5 w-1.5 shrink-0 rounded-full ${
                                    ok ? 'bg-status-success' : 'bg-ink-subtle'
                                  }`}
                                  aria-hidden="true"
                                />
                                <span className="font-mono text-[11px] text-ink-primary truncate">
                                  {spec.key}
                                </span>
                              </div>
                              <span className="text-[10px] text-ink-muted whitespace-nowrap">
                                {ok ? (st?.source === 'vault' ? '本地已存' : '环境变量') : '未配置'}
                              </span>
                            </div>
                          );
                        })}
                      </div>
                    ) : (
                      <>
                        {/* Smooth collapsible Add Secret form (spacing strictly inside so closing never jumps) */}
                        <OpticalCollapse open={addingSecret} allowOverflowWhenSettled>
                          <div className="pt-2.5">
                            <div className="rounded-opt-md bg-surface-2 p-2.5 space-y-2">
                              <div className="flex items-center gap-2">
                                <OpticalCombobox
                                  value={newSecretKey}
                                  onChange={(v) => setNewSecretKey(v.toUpperCase())}
                                  options={secretKeyOptions}
                                  placeholder={
                                    secretKeyOptions.length > 0 ? '选择预设或输入环境变量名' : '输入环境变量名'
                                  }
                                  ariaLabel="凭据环境变量名"
                                  mono
                                />
                                <div className="optical-prism prism-focus-within rounded-opt-md w-[88px] shrink-0">
                                  <input
                                    type="text"
                                    value={newSecretLabel}
                                    onChange={(e) => setNewSecretLabel(e.target.value)}
                                    placeholder="别名(选填)"
                                    aria-label="密钥别名"
                                    maxLength={24}
                                    className="w-full rounded-opt-md bg-surface-3 px-2 py-1.5 text-[11px] text-ink-primary placeholder:text-ink-subtle outline-none"
                                  />
                                </div>
                              </div>
                              <div className="flex items-center gap-2">
                                <div className="optical-prism prism-focus-within rounded-opt-md flex-1 min-w-0">
                                  <input
                                    type="password"
                                    value={newSecretValue}
                                    onChange={(e) => setNewSecretValue(e.target.value)}
                                    onKeyDown={(e) => {
                                      if (e.key === 'Enter' && newSecretKey.trim() && newSecretValue.trim()) {
                                        e.preventDefault();
                                        void handleAddSecretSlot();
                                      }
                                    }}
                                    placeholder="粘贴 API Key（仅存本机，不回显）"
                                    aria-label="粘贴 API Key"
                                    autoComplete="off"
                                    spellCheck={false}
                                    className="w-full rounded-opt-md bg-surface-3 px-2.5 py-1.5 text-xs text-ink-primary placeholder:text-ink-subtle outline-none"
                                  />
                                </div>
                                <button
                                  type="button"
                                  disabled={
                                    saving ||
                                    busySecretId === '__add__' ||
                                    !newSecretKey.trim() ||
                                    !newSecretValue.trim()
                                  }
                                  onClick={() => void handleAddSecretSlot()}
                                  className="optical-btn-primary shrink-0 rounded-full px-3 py-1.5 text-[11px] font-medium whitespace-nowrap cursor-pointer disabled:opacity-50"
                                >
                                  {busySecretId === '__add__' ? '写入中…' : '添加'}
                                </button>
                              </div>
                            </div>
                          </div>
                        </OpticalCollapse>

                        {/* Saved vault slots ONLY (zero duplicate unconfigured placeholder rows) */}
                        <div className="mt-2 space-y-1.5">
                          {scopedSlots.map((slot) => {
                            const isEditing = editingSlotId === slot.id;
                            const isBusy = saving || busySecretId === slot.id;

                            return (
                              <div
                                key={slot.id}
                                className="flex items-center justify-between gap-2 rounded-opt-md bg-surface-2 px-2.5 py-2"
                              >
                                <div className="flex items-center gap-2 min-w-0">
                                  <span
                                    className={`h-1.5 w-1.5 shrink-0 rounded-full ${
                                      slot.active ? 'bg-status-success' : 'bg-ink-subtle'
                                    }`}
                                    title={slot.active ? '当前生效' : '备用'}
                                    aria-hidden="true"
                                  />
                                  <div className="min-w-0 flex items-baseline gap-1.5">
                                    <span className="text-[11px] font-medium text-ink-primary truncate shrink-0 max-w-[84px]">
                                      {slot.label}
                                    </span>
                                    <span
                                      className="font-mono text-[10px] text-ink-muted truncate"
                                      title={slot.env_key}
                                    >
                                      {slot.env_key}
                                    </span>
                                  </div>
                                </div>

                                <div className="flex items-center gap-1 shrink-0">
                                  {!slot.active ? (
                                    <button
                                      type="button"
                                      disabled={isBusy}
                                      onClick={() => void handleActivateSecretSlot(slot.id)}
                                      className="optical-btn-ghost rounded-full px-2 py-0.5 text-[10px] font-medium cursor-pointer disabled:opacity-50"
                                    >
                                      启用
                                    </button>
                                  ) : null}
                                  <button
                                    type="button"
                                    disabled={isBusy}
                                    onClick={() => {
                                      if (isEditing) {
                                        setEditingSlotId(null);
                                        setEditSlotValue('');
                                        setEditSlotLabel('');
                                      } else {
                                        setAddingSecret(false);
                                        setNewSecretKey('');
                                        setNewSecretLabel('');
                                        setNewSecretValue('');
                                        setEditingSlotId(slot.id);
                                        setEditSlotLabel(slot.label);
                                        setEditSlotValue('');
                                        setSecretError(null);
                                      }
                                    }}
                                    className="optical-btn-ghost rounded-full px-2 py-0.5 text-[10px] font-medium cursor-pointer disabled:opacity-50"
                                  >
                                    {isEditing ? '收起' : '更新'}
                                  </button>
                                  <button
                                    type="button"
                                    disabled={isBusy}
                                    onClick={() => void handleDeleteSecretSlot(slot.id)}
                                    title={`删除 ${slot.label}（${slot.env_key}）`}
                                    className="optical-btn-ghost rounded-full px-1.5 py-0.5 text-[10px] text-status-danger cursor-pointer disabled:opacity-50"
                                  >
                                    删除
                                  </button>
                                </div>
                              </div>
                            );
                          })}

                          {scopedSlots.length === 0 && !addingSecret ? (
                            <div className="text-[11px] text-ink-subtle py-1 leading-relaxed">
                              {osEnvDetectedKeys.length > 0
                                ? `已检测到系统环境变量 ${osEnvDetectedKeys.join('、')}；如需多账号接力可点击右上角「+ 添加密钥」`
                                : missingRequiredSpec
                                  ? `${activeSchema?.display_name || backend.name} 无头模式需先点击右上角「+ 添加密钥」配置 ${missingRequiredSpec.label}`
                                  : '暂无本机已存密钥，点击右上角「+ 添加密钥」即可添加'}
                            </div>
                          ) : null}
                        </div>

                        {/* Inline update drawer for a selected slot */}
                        <OpticalCollapse open={Boolean(activeEditingSlot)}>
                          {renderedEditingSlot ? (
                            <div className="pt-2">
                              <div className="rounded-opt-md bg-surface-2 p-2 flex items-center gap-2">
                                <div className="optical-prism prism-focus-within rounded-opt-md w-[80px] shrink-0">
                                  <input
                                    type="text"
                                    value={editSlotLabel}
                                    onChange={(e) => setEditSlotLabel(e.target.value)}
                                    placeholder="别名（留空清除）"
                                    aria-label="更新别名"
                                    maxLength={24}
                                    className="w-full rounded-opt-md bg-surface-3 px-2 py-1.5 text-[11px] text-ink-primary placeholder:text-ink-subtle outline-none"
                                  />
                                </div>
                                <div className="optical-prism prism-focus-within rounded-opt-md flex-1 min-w-0">
                                  <input
                                    type="password"
                                    value={editSlotValue}
                                    onChange={(e) => setEditSlotValue(e.target.value)}
                                    onKeyDown={(e) => {
                                      if (e.key === 'Enter' && canSubmitEditSlot) {
                                        e.preventDefault();
                                        void handleUpdateSecretSlot(renderedEditingSlot.id);
                                      }
                                    }}
                                    placeholder={`新 ${renderedEditingSlot.env_key}（留空仅改别名）`}
                                    aria-label={`更新 ${renderedEditingSlot.env_key}`}
                                    autoComplete="off"
                                    spellCheck={false}
                                    className="w-full rounded-opt-md bg-surface-3 px-2.5 py-1.5 text-xs text-ink-primary placeholder:text-ink-subtle outline-none"
                                  />
                                </div>
                                <button
                                  type="button"
                                  disabled={
                                    saving ||
                                    busySecretId === renderedEditingSlot.id ||
                                    !canSubmitEditSlot
                                  }
                                  onClick={() => void handleUpdateSecretSlot(renderedEditingSlot.id)}
                                  className="optical-btn-primary shrink-0 rounded-full px-3 py-1.5 text-[11px] font-medium whitespace-nowrap cursor-pointer disabled:opacity-50"
                                >
                                  保存
                                </button>
                              </div>
                            </div>
                          ) : null}
                        </OpticalCollapse>
                      </>
                    )}
                  </div>

                  {backendError ? (
                    <div
                      role="alert"
                      className="px-3.5 py-2 text-[11px] text-status-danger leading-relaxed"
                    >
                      {backendError}
                    </div>
                  ) : null}

                  <div className="flex items-center justify-end px-3.5 py-3">
                    <button
                      type="button"
                      className="optical-btn-primary rounded-full px-4 py-1.5 text-xs font-medium min-w-[104px] whitespace-nowrap cursor-pointer disabled:opacity-50"
                      disabled={saving}
                      onClick={() => void handleSaveBackend()}
                    >
                      {saving ? '保存中…' : '保存后端设置'}
                    </button>
                  </div>
                </div>
              </OpticalCollapse>
            ) : null}
          </SectionBlock>

          {/* 02 // Execution Policy */}
          <SectionBlock eyebrow="02 / 执行策略">
            <div>
              <InlineSegmentedRow
                label="任务分发"
                footerHint={activeDispatchDesc}
                options={TASK_DISPATCH_OPTIONS}
                value={dispatchValue}
                onChange={(next) => {
                  if (next === 'manual') {
                    void onSetModes({ dispatch_mode: 'manual' });
                  } else {
                    void onSetModes({ dispatch_mode: 'auto', delegation_level: next });
                  }
                }}
              />

              <div className="border-t border-divider">
                <InlineSegmentedRow
                  label="验收策略"
                  footerHint={activeAcceptanceDesc}
                  options={ACCEPTANCE_POLICY_OPTIONS}
                  value={acceptancePolicyValue}
                  onChange={(next) => {
                    void onSetModes({ acceptance_policy: next });
                  }}
                />
              </div>

              <div className="border-t border-divider">
                <InlineSegmentedRow
                  label="变更合入"
                  footerHint={activeApplyDesc}
                  options={APPLY_POLICY_OPTIONS}
                  value={applyPolicy}
                  onChange={(next) => {
                    void onSetModes({ apply_policy: next });
                  }}
                />
              </div>
            </div>
          </SectionBlock>

          {/* 03 // Task Routing Table & Dual-Clock Watchdog */}
          <SectionBlock eyebrow="03 / 任务路由与超时">
            {(
              [
                { slot: 'cheap', label: '轻任务' },
                { slot: 'strong', label: '重任务' },
                { slot: 'ro', label: '只读调研' },
              ] as const
            ).map(({ slot, label }) => {
              const committedEntry = effectiveRouting[slot];
              const entry = routingDraft[slot] ?? committedEntry;
              const isFollowCheap = slot === 'ro' && entry.backend === 'follow_cheap';
              const modelTargetBackend =
                committedEntry.backend !== 'auto' && committedEntry.backend !== 'follow_cheap'
                  ? committedEntry.backend
                  : fallbackBackendName;
              const slotModelOptions = modelTargetBackend ? buildModelOptions(modelTargetBackend) : [];
              return (
                <div key={slot} className="px-3.5 py-3 space-y-2">
                  <div className="flex items-center gap-3">
                    <div className="w-[76px] shrink-0 text-xs font-medium text-ink-primary">
                      {label}
                    </div>
                    <OpticalCombobox
                      value={entry.backend}
                      onChange={(value) => handleRouteBackendDraftChange(slot, value)}
                      onCommit={(value) => void commitRouteBackend(slot, value)}
                      options={slot === 'ro' ? roRoutingBackendOptions : routingBackendOptions}
                      ariaLabel={`${label}路由后端`}
                    />
                  </div>
                  <OpticalCollapse open={!isFollowCheap} allowOverflowWhenSettled>
                    <div className="flex items-center gap-3">
                      <div className="w-[76px] shrink-0 text-[11px] text-ink-muted">
                        模型
                      </div>
                      <OpticalCombobox
                        value={entry.model}
                        onChange={(value) => handleRouteModelDraftChange(slot, value)}
                        onCommit={(value) => void commitRouteModel(slot, value)}
                        options={slotModelOptions}
                        placeholder={
                          modelTargetBackend
                            ? `跟随 ${modelTargetBackend} 兜底模型`
                            : '选择或输入模型（留空走兜底）'
                        }
                        ariaLabel={`${label}路由模型`}
                        mono
                        loading={modelsLoading}
                        onRefresh={
                          modelTargetBackend ? () => onRefreshModels(modelTargetBackend) : undefined
                        }
                      />
                    </div>
                  </OpticalCollapse>
                </div>
              );
            })}

            <div className="flex items-center gap-3 px-3.5 py-3">
              <div className="w-[76px] shrink-0 text-xs font-medium text-ink-primary">
                兜底代理
              </div>
              <OpticalCombobox
                value={defaultBackendDraft}
                onChange={handleDefaultBackendDraftChange}
                onCommit={(value) => void commitDefaultBackend(value)}
                options={defaultBackendOptions}
                ariaLabel="兜底代理后端"
              />
            </div>

            {routingError ? (
              <div
                role="alert"
                className="px-3.5 py-2 text-[11px] text-status-danger leading-relaxed"
              >
                {routingError}
              </div>
            ) : null}

            <div className="px-3.5 py-2.5">
              <div className="flex items-center justify-between gap-2">
                <div className="min-w-0">
                  <div className="text-xs font-medium text-ink-primary">静音超时</div>
                  <div className="text-[10px] text-ink-subtle truncate">无输出卡死自动回收（0=不限）</div>
                </div>
                <div className="flex items-center gap-1 shrink-0">
                  {IDLE_TIMEOUT_PRESETS.map((sec) => {
                    const active = persistedIdleTimeout === sec;
                    return (
                      <button
                        key={sec}
                        type="button"
                        disabled={saving}
                        onClick={() => void applyIdleTimeoutPreset(sec)}
                        title={sec === 0 ? '0 = 不限（关闭静默看门狗）' : `${sec} 秒`}
                        className={`${
                          active ? 'optical-btn-tonal text-ink-primary' : 'optical-btn-ghost text-ink-muted'
                        } rounded-full px-2 py-0.5 text-[10px] font-mono optical-tabular cursor-pointer disabled:opacity-50`}
                      >
                        {sec === 0 ? '不限' : `${sec}s`}
                      </button>
                    );
                  })}
                  <div className="optical-prism prism-focus-within rounded-opt-md w-[58px] ml-0.5">
                    <input
                      type="text"
                      inputMode="numeric"
                      pattern="[0-9]*"
                      value={idleTimeoutDraft}
                      onChange={(e) => {
                        setIdleTimeoutDraft(e.target.value);
                        if (idleTimeoutError) setIdleTimeoutError(null);
                      }}
                      onBlur={() => void commitIdleTimeout(idleTimeoutDraft)}
                      onKeyDown={(e) => {
                        if (e.key === 'Enter') {
                          e.currentTarget.blur();
                        }
                      }}
                      aria-label="静音超时秒数"
                      className="w-full rounded-opt-md bg-surface-2 px-2 py-1 text-[11px] font-mono optical-tabular text-right text-ink-primary focus:bg-surface-3 outline-none"
                    />
                  </div>
                  <span className="text-[10px] font-mono text-ink-subtle">s</span>
                </div>
              </div>
              {idleTimeoutError ? (
                <div
                  role="alert"
                  className="mt-1.5 text-right text-[10px] text-status-danger leading-relaxed"
                >
                  {idleTimeoutError}
                </div>
              ) : null}
            </div>

            <div className="px-3.5 py-2.5">
              <div className="flex items-center justify-between gap-2">
                <div className="min-w-0">
                  <div className="text-xs font-medium text-ink-primary">总时长上限</div>
                  <div className="text-[10px] text-ink-subtle truncate">单任务限时（0=不限）</div>
                </div>
                <div className="flex items-center gap-1 shrink-0">
                  {HARD_TIMEOUT_PRESETS.map((sec) => {
                    const active = persistedHardTimeout === sec;
                    return (
                      <button
                        key={sec}
                        type="button"
                        disabled={saving}
                        onClick={() => void applyHardTimeoutPreset(sec)}
                        title={sec === 0 ? '0 = 不限（仅静默看门狗）' : `${sec} 秒`}
                        className={`${
                          active ? 'optical-btn-tonal text-ink-primary' : 'optical-btn-ghost text-ink-muted'
                        } rounded-full px-2 py-0.5 text-[10px] font-mono optical-tabular cursor-pointer disabled:opacity-50`}
                      >
                        {sec === 0 ? '不限' : `${sec}s`}
                      </button>
                    );
                  })}
                  <div className="optical-prism prism-focus-within rounded-opt-md w-[58px] ml-0.5">
                    <input
                      type="text"
                      inputMode="numeric"
                      pattern="[0-9]*"
                      value={hardTimeoutDraft}
                      onChange={(e) => {
                        setHardTimeoutDraft(e.target.value);
                        if (hardTimeoutError) setHardTimeoutError(null);
                      }}
                      onBlur={() => void commitHardTimeout(hardTimeoutDraft)}
                      onKeyDown={(e) => {
                        if (e.key === 'Enter') {
                          e.currentTarget.blur();
                        }
                      }}
                      aria-label="总时长上限秒数"
                      className="w-full rounded-opt-md bg-surface-2 px-2 py-1 text-[11px] font-mono optical-tabular text-right text-ink-primary focus:bg-surface-3 outline-none"
                    />
                  </div>
                  <span className="text-[10px] font-mono text-ink-subtle">s</span>
                </div>
              </div>
              {hardTimeoutError ? (
                <div
                  role="alert"
                  className="mt-1.5 text-right text-[10px] text-status-danger leading-relaxed"
                >
                  {hardTimeoutError}
                </div>
              ) : null}
            </div>

            {timeoutConflict ? (
              <div
                role="alert"
                className="px-3.5 py-2.5 text-[11px] text-status-warning leading-relaxed"
              >
                {timeoutConflict}
              </div>
            ) : null}
          </SectionBlock>

          {/* 04 // Swarm Coordination */}
          <SectionBlock eyebrow="04 / Swarm 协同">
            {dispatchMode === 'manual' ? (
              <div className="px-3.5 py-2 text-[11px] text-ink-subtle leading-relaxed">
                当前为手动分发模式，切换至自动档位后 Swarm 协同生效
              </div>
            ) : null}

            <InlineSegmentedRow
              label="Swarm 强度"
              hint="自动分发时并行拆解并执行子任务"
              options={SWARM_INTENSITY_OPTIONS}
              value={swarmDraft.intensity}
              onChange={(next) => handleSwarmIntensityChange(next)}
            />

            <div className="px-3.5 py-2.5">
              <div className="flex items-center justify-between gap-3">
                <div className="min-w-0">
                  <div className="text-xs font-medium text-ink-primary">最大并发</div>
                  <div className="text-[10px] text-ink-subtle truncate">
                    {swarmDraft.intensity === 'off'
                      ? '关闭 Swarm 后可开启并调整（1–8）'
                      : '同时运行的 Swarm 子任务上限（1–8）'}
                  </div>
                </div>
                <div className="flex items-center gap-1.5 shrink-0">
                  <div className="optical-prism prism-focus-within rounded-opt-md w-[52px]">
                    <input
                      type="text"
                      inputMode="numeric"
                      pattern="[0-9]*"
                      value={swarmMaxDraft}
                      disabled={saving || swarmDraft.intensity === 'off'}
                      onChange={(e) => {
                        setSwarmMaxDraft(e.target.value);
                        if (swarmError) setSwarmError(null);
                      }}
                      onBlur={() => void commitSwarmMaxConcurrency(swarmMaxDraft)}
                      onKeyDown={(e) => {
                        if (e.key === 'Enter') {
                          e.currentTarget.blur();
                        }
                      }}
                      aria-label="Swarm 最大并发"
                      className="w-full rounded-opt-md bg-surface-2 px-2 py-1 text-[11px] font-mono optical-tabular text-right text-ink-primary focus:bg-surface-3 outline-none disabled:opacity-50"
                    />
                  </div>
                  <span className="text-[10px] font-mono text-ink-subtle">路</span>
                </div>
              </div>
            </div>

            <SwitchRow
              label="写文件冲突保护"
              hint="执行前校验并行任务的修改目标，拦截重叠写操作以避免冲突"
              checked={swarmDraft.strict_file_lock}
              onChange={(next) => handleSwarmStrictLockChange(next)}
            />

            {swarmError ? (
              <div
                role="alert"
                className="px-3.5 py-2 text-[11px] text-status-danger leading-relaxed"
              >
                {swarmError}
              </div>
            ) : null}
          </SectionBlock>

          {/* 05 // 4D Optical Appearance */}
          <SectionBlock eyebrow="05 / 外观">
            <div className="flex flex-wrap items-center justify-between gap-2 px-3.5 py-2.5">
              <div className="shrink-0 text-xs font-medium text-ink-primary whitespace-nowrap">主题色板</div>
              <OpticalSegmentedControl
                options={THEME_OPTIONS}
                value={config.theme}
                onChange={(value) => updateConfig({ theme: value })}
                ariaLabel="主题"
                tabClassName="px-2.5 py-1 text-[11px]"
              />
            </div>
            <SwitchRow
              label="色散棱镜"
              hint={config.prism === 'on' ? '光谱色散' : 'APO 单色'}
              checked={config.prism === 'on'}
              onChange={(next) => updateConfig({ prism: next ? 'on' : 'apo' })}
            />
            <SwitchRow
              label="流光呼吸"
              hint={config.ambient === 'on' ? '聚焦呼吸光效' : '仅悬停聚光'}
              checked={config.ambient === 'on'}
              onChange={(next) => updateConfig({ ambient: next ? 'on' : 'off' })}
            />
          </SectionBlock>
        </OpticalScrollArea>
      </aside>
    </>
  );
}
