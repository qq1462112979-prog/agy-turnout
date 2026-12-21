import { useEffect, useMemo, useRef, useState } from 'react';
import {
  OpticalCollapse,
  OpticalScrollArea,
  OpticalSegmentedControl,
  useOpticalConfig,
  type OpticalTheme,
} from '../optical/react/index';
import { useOpticalContext } from '../optical/react/OpticalProvider';
import type {
  AdapterOptionSpec,
  AdapterUiSchema,
  BackendSummary,
  LimitsConfig,
  RouteTarget,
  RoutingConfig,
  SaveSettingsArgs,
  SecretSlot,
  SecretSpec,
  SecretStatusItem,
} from '../types';
import { OpticalCombobox, type ComboboxOption } from './OpticalCombobox';

export interface SettingsDrawerProps {
  open: boolean;
  onClose: () => void;
  defaultBackend: string;
  routing?: RoutingConfig;
  limits?: LimitsConfig;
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
}

const IDLE_TIMEOUT_PRESETS: readonly number[] = [60, 90, 180];
const HARD_TIMEOUT_PRESETS: readonly number[] = [300, 600, 900];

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

const COMMON_SECRET_PRESETS: readonly ComboboxOption[] = [
  { value: 'DEEPSEEK_API_KEY', label: 'DeepSeek · DEEPSEEK_API_KEY' },
  { value: 'OPENCODE_API_KEY', label: 'OpenCode · OPENCODE_API_KEY' },
  { value: 'OPENAI_API_KEY', label: 'OpenAI · OPENAI_API_KEY' },
  { value: 'ANTHROPIC_API_KEY', label: 'Anthropic · ANTHROPIC_API_KEY' },
  { value: 'OPENROUTER_API_KEY', label: 'OpenRouter · OPENROUTER_API_KEY' },
  { value: 'GEMINI_API_KEY', label: 'Gemini · GEMINI_API_KEY' },
];

const THEME_OPTIONS: readonly { value: OpticalTheme; label: string }[] = [
  { value: 'oled', label: '纯黑' },
  { value: 'white', label: '极白' },
  { value: 'deep-cyan', label: '青蓝' },
  { value: 'eclipse-red', label: '绯红' },
];

const FALLBACK_SCHEMAS: Record<string, AdapterUiSchema> = {
  opencode: {
    type: 'opencode',
    display_name: 'OpenCode',
    options: [
      { key: 'standalone', label: '独立运行', kind: 'boolean', default: true, hint: '避免复用外部守护进程' },
      { key: 'thinking', label: '深度思考', kind: 'boolean', default: false, hint: '输出思考链' },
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
        placeholder: '默认（或自定义）',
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
          { value: 'workspace-write', label: '可写' },
        ],
        hint: '仅对 rw 生效',
      },
      {
        key: 'approval_policy',
        label: '审批策略',
        kind: 'select',
        default: 'never',
        choices: [
          { value: 'never', label: '免审' },
          { value: 'ask', label: '询问' },
        ],
        hint: '无头后台建议免审',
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
      },
    ],
  },
};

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
  options: readonly { value: T; label: string }[];
  value: T;
  onChange: (next: T) => void;
}) {
  const { label, hint, options, value, onChange } = props;
  return (
    <div className="flex items-center justify-between gap-3 px-3.5 py-2.5">
      <div className="min-w-0">
        <div className="text-xs font-medium text-ink-primary truncate">{label}</div>
        {hint ? <div className="text-[11px] text-ink-muted truncate mt-0.5">{hint}</div> : null}
      </div>
      <div className="shrink-0">
        <OpticalSegmentedControl
          options={options}
          value={value}
          onChange={onChange}
          ariaLabel={label}
        />
      </div>
    </div>
  );
}

export function SettingsDrawer(props: SettingsDrawerProps) {
  const {
    open,
    onClose,
    defaultBackend,
    routing,
    limits,
    backends,
    secrets,
    secretSlots = [],
    supportsSecretSlots = false,
    adapterSchemas,
    modelChoices,
    modelsLoading,
    saving,
    onRefreshModels,
    onSaveSettings,
  } = props;

  const optical = useOpticalContext();
  const { config, updateConfig } = useOpticalConfig();

  const [activeBackend, setActiveBackend] = useState<string>(
    defaultBackend === 'auto' ? (backends[0]?.name ?? '') : defaultBackend,
  );
  const [enabled, setEnabled] = useState<boolean>(false);
  const [defaultModel, setDefaultModel] = useState<string>('');
  const [optionDraft, setOptionDraft] = useState<Record<string, unknown>>({});

  const persistedIdleTimeout = limits?.idle_timeout_sec ?? 90;
  const persistedHardTimeout = limits?.default_timeout_sec ?? 300;
  const [idleTimeoutDraft, setIdleTimeoutDraft] = useState<string>(String(persistedIdleTimeout));
  const [hardTimeoutDraft, setHardTimeoutDraft] = useState<string>(String(persistedHardTimeout));

  // Multi-slot + custom env secret management (clean minimal row list)
  const [addingSecret, setAddingSecret] = useState<boolean>(false);
  const [newSecretKey, setNewSecretKey] = useState<string>('');
  const [newSecretLabel, setNewSecretLabel] = useState<string>('');
  const [newSecretValue, setNewSecretValue] = useState<string>('');
  const [editingSlotId, setEditingSlotId] = useState<string | null>(null);
  const [editSlotValue, setEditSlotValue] = useState<string>('');
  const [editSlotLabel, setEditSlotLabel] = useState<string>('');
  const [busySecretId, setBusySecretId] = useState<string | null>(null);

  const backendRailRef = useRef<HTMLDivElement | null>(null);
  const autoRequestedBackends = useRef<Set<string>>(new Set());

  const backend = backends.find((item) => item.name === activeBackend) ?? null;

  const activeSchema: AdapterUiSchema | null = useMemo(() => {
    if (!backend) return null;
    const key = backend.type.toLowerCase();
    return adapterSchemas?.[key] ?? FALLBACK_SCHEMAS[key] ?? null;
  }, [adapterSchemas, backend]);

  const backendSecrets: readonly SecretSpec[] = useMemo(
    () => activeSchema?.secrets ?? [],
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
      if (!seen.has(value)) {
        seen.add(value);
        out.push({ value, label });
      }
    };
    backendSecrets.forEach((s) => pushOpt(s.key, `${s.label} · ${s.key}`));
    scopedSlots.forEach((s) => pushOpt(s.env_key, s.env_key));
    COMMON_SECRET_PRESETS.forEach((p) => pushOpt(p.value, p.label));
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
        backend.models.cheap,
        backend.models.strong,
        JSON.stringify(backend.mode_options ?? {}),
      ].join('|')
    : '';

  const effectiveRouting: RoutingConfig = useMemo(
    () => ({
      cheap: normalizeRouteTarget(routing?.cheap, 'auto'),
      strong: normalizeRouteTarget(routing?.strong, 'auto'),
      ro: normalizeRouteTarget(routing?.ro, 'follow_cheap'),
    }),
    [routing],
  );

  useEffect(() => {
    setIdleTimeoutDraft(String(persistedIdleTimeout));
  }, [persistedIdleTimeout]);

  useEffect(() => {
    setHardTimeoutDraft(String(persistedHardTimeout));
  }, [persistedHardTimeout]);

  useEffect(() => {
    optical?.setOverlayOpen(open, 'optical-viewport');
  }, [open, optical]);

  useEffect(() => {
    if (!open) return;
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape' && !event.defaultPrevented) {
        event.preventDefault();
        onClose();
      }
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [open, onClose]);

  useEffect(() => {
    if (!backend) return;
    setEnabled(backend.enabled);
    setDefaultModel(
      (backend.default_model || backend.models.cheap || backend.models.strong || '').trim(),
    );
    const nextDraft: Record<string, unknown> = { ...(backend.mode_options ?? {}) };
    if (activeSchema) {
      for (const spec of activeSchema.options) {
        if (nextDraft[spec.key] === undefined && spec.default !== undefined) {
          nextDraft[spec.key] = spec.default;
        }
      }
    }
    setOptionDraft(nextDraft);
    setAddingSecret(false);
    setEditingSlotId(null);
    setNewSecretValue('');
    setEditSlotValue('');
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
    const raw = modelChoices[backendName] ?? [];
    const seen = new Set<string>();
    const out: ComboboxOption[] = [];
    for (const item of raw) {
      if (item && !seen.has(item)) {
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

  const handleSaveBackend = () => {
    if (!backend) return;
    const persisted = backend.mode_options ?? {};
    const modeOptions: Record<string, unknown> = {};
    if (activeSchema) {
      for (const spec of activeSchema.options) {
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
    }
    void onSaveSettings({
      backend: backend.name,
      enabled,
      default_model: defaultModel.trim(),
      ...(Object.keys(modeOptions).length > 0 ? { mode_options: modeOptions } : {}),
    });
  };

  const handleRouteBackendChange = (slot: 'cheap' | 'strong' | 'ro', nextBackend: string) => {
    const target = nextBackend.trim() || (slot === 'ro' ? 'follow_cheap' : 'auto');
    if (
      target !== 'auto' &&
      target !== 'follow_cheap' &&
      modelChoices[target] === undefined &&
      !autoRequestedBackends.current.has(target)
    ) {
      autoRequestedBackends.current.add(target);
      onRefreshModels(target);
    }
    void onSaveSettings({
      routing: {
        [slot]: { backend: target, model: '' },
      },
    });
  };

  const handleRouteModelChange = (slot: 'cheap' | 'strong' | 'ro', nextModel: string) => {
    const cur = effectiveRouting[slot];
    if (slot === 'ro' && cur.backend === 'follow_cheap') return;
    void onSaveSettings({
      routing: {
        [slot]: { backend: cur.backend, model: nextModel.trim() },
      },
    });
  };

  const commitIdleTimeout = (raw: string) => {
    const parsed = Number.parseInt(raw.trim(), 10);
    if (!Number.isFinite(parsed)) {
      setIdleTimeoutDraft(String(persistedIdleTimeout));
      return;
    }
    const clamped = parsed <= 0 ? 0 : Math.max(15, Math.min(600, parsed));
    setIdleTimeoutDraft(String(clamped));
    if (clamped !== persistedIdleTimeout) {
      void onSaveSettings({ limits: { idle_timeout_sec: clamped } });
    }
  };

  const commitHardTimeout = (raw: string) => {
    const parsed = Number.parseInt(raw.trim(), 10);
    if (!Number.isFinite(parsed)) {
      setHardTimeoutDraft(String(persistedHardTimeout));
      return;
    }
    const clamped = Math.max(30, Math.min(1800, parsed));
    setHardTimeoutDraft(String(clamped));
    if (clamped !== persistedHardTimeout) {
      void onSaveSettings({ limits: { default_timeout_sec: clamped } });
    }
  };

  const handleAddSecretSlot = async () => {
    if (!backend) return;
    const key = newSecretKey.trim().toUpperCase();
    const val = newSecretValue.trim();
    if (!key || !val) return;
    setBusySecretId('__add__');
    try {
      await onSaveSettings({
        secret_action: 'add',
        secret_backend: backend.name,
        secret_key: key,
        secret_label: newSecretLabel.trim() || undefined,
        secret_value: val,
      });
      setNewSecretValue('');
      setNewSecretLabel('');
      setAddingSecret(false);
    } finally {
      setBusySecretId(null);
    }
  };

  const handleUpdateSecretSlot = async (slotId: string) => {
    const val = editSlotValue.trim();
    const lbl = editSlotLabel.trim();
    if (!val && !lbl) return;
    setBusySecretId(slotId);
    try {
      await onSaveSettings({
        secret_action: 'update',
        secret_id: slotId,
        ...(val ? { secret_value: val } : {}),
        ...(lbl ? { secret_label: lbl } : {}),
      });
      setEditSlotValue('');
      setEditingSlotId(null);
    } finally {
      setBusySecretId(null);
    }
  };

  const handleActivateSecretSlot = async (slotId: string) => {
    setBusySecretId(slotId);
    try {
      await onSaveSettings({
        secret_action: 'activate',
        secret_id: slotId,
      });
    } finally {
      setBusySecretId(null);
    }
  };

  const handleDeleteSecretSlot = async (slotId: string) => {
    setBusySecretId(slotId);
    try {
      await onSaveSettings({
        secret_action: 'delete',
        secret_id: slotId,
      });
      if (editingSlotId === slotId) {
        setEditingSlotId(null);
        setEditSlotValue('');
      }
    } finally {
      setBusySecretId(null);
    }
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

    if (spec.kind === 'select' && spec.choices && spec.choices.length > 0 && spec.choices.length <= 3) {
      const strVal = typeof rawVal === 'string' && rawVal ? rawVal : (spec.choices[0]?.value ?? '');
      return (
        <InlineSegmentedRow
          key={spec.key}
          label={spec.label}
          hint={spec.hint}
          options={spec.choices}
          value={strVal}
          onChange={(next) => handleOptionChange(spec.key, next)}
        />
      );
    }

    if (spec.kind === 'combobox') {
      const strVal = typeof rawVal === 'string' ? rawVal : '';
      const opts: ComboboxOption[] = (spec.choices ?? []).map((c) => ({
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

  const activeEditingSlot = scopedSlots.find((s) => s.id === editingSlotId) ?? null;
  const lastEditingSlotRef = useRef<SecretSlot | null>(null);
  if (activeEditingSlot) {
    lastEditingSlotRef.current = activeEditingSlot;
  }
  const renderedEditingSlot = activeEditingSlot ?? lastEditingSlotRef.current;

  return (
    <>
      <div
        className="optical-backdrop"
        data-open={open ? 'true' : 'false'}
        aria-hidden={!open}
        onClick={onClose}
      />
      <aside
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
            <h2 className="text-sm font-medium text-ink-primary mt-0.5">子代理与外观</h2>
          </div>
          <button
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
                        setAddingSecret(false);
                        setEditingSlotId(null);
                        setEditSlotValue('');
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
                    label={`启用 ${activeSchema?.display_name ?? backend.name}`}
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

                  {(activeSchema?.options ?? []).map((spec) => renderSchemaOption(spec))}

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
                                missingRequiredSpec?.key ?? backendSecrets[0]?.key ?? 'OPENAI_API_KEY',
                              );
                              setNewSecretLabel('');
                              setNewSecretValue('');
                              setEditingSlotId(null);
                            }
                            setAddingSecret((prev) => !prev);
                          }}
                          className="optical-btn-tonal rounded-full px-2.5 py-0.5 text-[10px] font-medium whitespace-nowrap cursor-pointer disabled:opacity-50"
                        >
                          {addingSecret ? '收起' : '+ 添加密钥'}
                        </button>
                      ) : null}
                    </div>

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
                                  placeholder="选择预设或输入环境变量名"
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
                                      className="optical-btn-tonal rounded-full px-2 py-0.5 text-[10px] font-medium cursor-pointer disabled:opacity-50"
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
                                      } else {
                                        setAddingSecret(false);
                                        setEditingSlotId(slot.id);
                                        setEditSlotLabel(slot.label);
                                        setEditSlotValue('');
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
                                  ? `${activeSchema?.display_name ?? backend.name} 无头模式需先点击右上角「+ 添加密钥」配置 ${missingRequiredSpec.label}`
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
                                    placeholder="别名"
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
                                      if (e.key === 'Enter' && (editSlotValue.trim() || editSlotLabel.trim())) {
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
                                    (!editSlotValue.trim() && !editSlotLabel.trim())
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

                  <div className="flex items-center justify-end px-3.5 py-3">
                    <button
                      type="button"
                      className="optical-btn-primary rounded-full px-4 py-1.5 text-xs font-medium min-w-[104px] whitespace-nowrap cursor-pointer disabled:opacity-50"
                      disabled={saving}
                      onClick={handleSaveBackend}
                    >
                      {saving ? '保存中…' : '保存后端设置'}
                    </button>
                  </div>
                </div>
              </OpticalCollapse>
            ) : null}
          </SectionBlock>

          {/* 02 // Task Routing Table & Dual-Clock Watchdog */}
          <SectionBlock eyebrow="02 / 任务路由与超时">
            {(
              [
                { slot: 'cheap', label: '轻任务', sub: '日常/批量' },
                { slot: 'strong', label: '重任务', sub: '复杂架构' },
                { slot: 'ro', label: '只读调研', sub: '读码检索' },
              ] as const
            ).map(({ slot, label, sub }) => {
              const entry = effectiveRouting[slot];
              const isFollowCheap = slot === 'ro' && entry.backend === 'follow_cheap';
              const modelTargetBackend =
                entry.backend !== 'auto' && entry.backend !== 'follow_cheap'
                  ? entry.backend
                  : fallbackBackendName;
              const slotModelOptions = modelTargetBackend ? buildModelOptions(modelTargetBackend) : [];
              return (
                <div key={slot} className="px-3.5 py-2.5 space-y-2">
                  <div className="flex items-center gap-3">
                    <div className="w-[72px] shrink-0">
                      <div className="text-xs font-medium text-ink-primary">{label}</div>
                      <div className="text-[10px] text-ink-subtle">{sub}</div>
                    </div>
                    <OpticalCombobox
                      value={entry.backend}
                      onChange={(value) => handleRouteBackendChange(slot, value)}
                      options={slot === 'ro' ? roRoutingBackendOptions : routingBackendOptions}
                      ariaLabel={`${label}路由后端`}
                    />
                  </div>
                  <OpticalCollapse open={!isFollowCheap} allowOverflowWhenSettled>
                    <div className="flex items-center gap-3 pt-0.5">
                      <div className="w-[72px] shrink-0 text-[10px] text-ink-subtle pl-0.5">
                        指定模型
                      </div>
                      <OpticalCombobox
                        value={entry.model}
                        onChange={(value) => handleRouteModelChange(slot, value)}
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

            <div className="flex items-center gap-3 px-3.5 py-2.5">
              <div className="w-[72px] shrink-0">
                <div className="text-xs font-medium text-ink-primary">默认兜底</div>
                <div className="text-[10px] text-ink-subtle">自动/降级</div>
              </div>
              <OpticalCombobox
                value={defaultBackend}
                onChange={(value) => void onSaveSettings({ default_backend: value })}
                options={defaultBackendOptions}
                ariaLabel="默认兜底后端"
              />
            </div>

            <div className="flex items-center justify-between gap-2 px-3.5 py-2.5">
              <div className="min-w-0">
                <div className="text-xs font-medium text-ink-primary">静音超时</div>
                <div className="text-[10px] text-ink-subtle truncate">无输出卡死自动回收</div>
              </div>
              <div className="flex items-center gap-1 shrink-0">
                {IDLE_TIMEOUT_PRESETS.map((sec) => {
                  const active = persistedIdleTimeout === sec;
                  return (
                    <button
                      key={sec}
                      type="button"
                      disabled={saving}
                      onClick={() => {
                        setIdleTimeoutDraft(String(sec));
                        if (!active) void onSaveSettings({ limits: { idle_timeout_sec: sec } });
                      }}
                      className={`${
                        active ? 'optical-btn-tonal text-ink-primary' : 'optical-btn-ghost text-ink-muted'
                      } rounded-full px-2 py-0.5 text-[10px] font-mono optical-tabular cursor-pointer disabled:opacity-50`}
                    >
                      {sec}s
                    </button>
                  );
                })}
                <div className="optical-prism prism-focus-within rounded-opt-md w-[58px] ml-0.5">
                  <input
                    type="number"
                    min={0}
                    max={600}
                    value={idleTimeoutDraft}
                    onChange={(e) => setIdleTimeoutDraft(e.target.value)}
                    onBlur={() => commitIdleTimeout(idleTimeoutDraft)}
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

            <div className="flex items-center justify-between gap-2 px-3.5 py-2.5">
              <div className="min-w-0">
                <div className="text-xs font-medium text-ink-primary">总时长上限</div>
                <div className="text-[10px] text-ink-subtle truncate">单任务最长运行上限</div>
              </div>
              <div className="flex items-center gap-1 shrink-0">
                {HARD_TIMEOUT_PRESETS.map((sec) => {
                  const active = persistedHardTimeout === sec;
                  return (
                    <button
                      key={sec}
                      type="button"
                      disabled={saving}
                      onClick={() => {
                        setHardTimeoutDraft(String(sec));
                        if (!active) void onSaveSettings({ limits: { default_timeout_sec: sec } });
                      }}
                      className={`${
                        active ? 'optical-btn-tonal text-ink-primary' : 'optical-btn-ghost text-ink-muted'
                      } rounded-full px-2 py-0.5 text-[10px] font-mono optical-tabular cursor-pointer disabled:opacity-50`}
                    >
                      {sec}s
                    </button>
                  );
                })}
                <div className="optical-prism prism-focus-within rounded-opt-md w-[58px] ml-0.5">
                  <input
                    type="number"
                    min={30}
                    max={1800}
                    value={hardTimeoutDraft}
                    onChange={(e) => setHardTimeoutDraft(e.target.value)}
                    onBlur={() => commitHardTimeout(hardTimeoutDraft)}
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
            <SwitchRow
              label="无头工人前置声明"
              hint="新会话自动注入极简边界指令，防仓库 AGENTS.md 误导子代理读文档"
              checked={limits?.headless_preamble ?? true}
              onChange={(next) => void onSaveSettings({ limits: { headless_preamble: next } })}
            />
          </SectionBlock>

          {/* 03 // 4D Optical Appearance */}
          <SectionBlock eyebrow="03 / 外观">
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
