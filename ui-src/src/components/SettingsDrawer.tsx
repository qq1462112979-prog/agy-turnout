import { useEffect, useMemo, useRef, useState } from 'react';
import {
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
  DispatchMode,
  SaveSettingsArgs,
  SecretSpec,
  SecretStatusItem,
  ViewMode,
} from '../types';
import { OpticalCollapse } from './OpticalCollapse';
import { OpticalCombobox, type ComboboxOption } from './OpticalCombobox';

export interface SettingsDrawerProps {
  open: boolean;
  onClose: () => void;
  dispatchMode: DispatchMode;
  viewMode: ViewMode;
  defaultBackend: string;
  backends: BackendSummary[];
  secrets: Record<string, SecretStatusItem>;
  adapterSchemas?: Record<string, AdapterUiSchema>;
  secretSpecs?: SecretSpec[];
  modelChoices: Record<string, string[]>;
  modelsLoading: boolean;
  saving: boolean;
  onSetModes: (params: { dispatch_mode?: DispatchMode; view_mode?: ViewMode }) => void;
  onRefreshModels: (backend: string) => void;
  onSaveSettings: (args: SaveSettingsArgs) => Promise<void>;
}

const DISPATCH_OPTIONS: readonly { value: DispatchMode; label: string }[] = [
  { value: 'auto', label: '自动' },
  { value: 'manual', label: '手动' },
];

const VIEW_OPTIONS: readonly { value: ViewMode; label: string }[] = [
  { value: 'minimal', label: '精简' },
  { value: 'monitor', label: '监控' },
];

const THEME_OPTIONS: readonly { value: OpticalTheme; label: string }[] = [
  { value: 'oled', label: '纯黑' },
  { value: 'white', label: '极白' },
  { value: 'deep-cyan', label: '青蓝' },
  { value: 'eclipse-red', label: '绯红' },
];

const FALLBACK_SECRET_SPECS: readonly SecretSpec[] = [
  { key: 'DEEPSEEK_API_KEY', label: 'DeepSeek Key', required_for_headless: true },
  { key: 'OPENCODE_API_KEY', label: 'OpenCode Key', required_for_headless: false },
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
        hint: 'DSH 无头模式需先配置 DEEPSEEK_API_KEY 方可运行。',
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

function formatSecretSource(item?: SecretStatusItem): string {
  if (!item?.configured) return '未配置';
  if (item.source === 'vault') return '已配置 · 保险箱';
  if (item.source === 'env') return '已配置 · 环境变量';
  return '已配置';
}

export function SettingsDrawer(props: SettingsDrawerProps) {
  const {
    open,
    onClose,
    dispatchMode,
    viewMode,
    defaultBackend,
    backends,
    secrets,
    adapterSchemas,
    secretSpecs,
    modelChoices,
    modelsLoading,
    saving,
    onSetModes,
    onRefreshModels,
    onSaveSettings,
  } = props;

  const optical = useOpticalContext();
  const { config, updateConfig } = useOpticalConfig();

  const resolvedSecretSpecs = useMemo<readonly SecretSpec[]>(() => {
    if (secretSpecs && secretSpecs.length > 0) return secretSpecs;
    return FALLBACK_SECRET_SPECS;
  }, [secretSpecs]);

  const [activeBackend, setActiveBackend] = useState<string>(
    defaultBackend === 'auto' ? (backends[0]?.name ?? '') : defaultBackend,
  );
  const [enabled, setEnabled] = useState<boolean>(false);
  const [cheapModel, setCheapModel] = useState<string>('');
  const [strongModel, setStrongModel] = useState<string>('');
  const [optionDraft, setOptionDraft] = useState<Record<string, unknown>>({});

  // Unified secret management state (per-key targeted edit/clear, zero ambiguous sliders)
  const [secretScope, setSecretScope] = useState<'backend' | 'all'>('backend');
  const [editingSecretKey, setEditingSecretKey] = useState<string | null>(null);
  const [secretDraft, setSecretDraft] = useState<string>('');
  const [busySecretKey, setBusySecretKey] = useState<string | null>(null);

  const backendRailRef = useRef<HTMLDivElement | null>(null);
  const autoRequestedBackends = useRef<Set<string>>(new Set());

  const backend = backends.find((item) => item.name === activeBackend) ?? null;

  const activeSchema: AdapterUiSchema | null = useMemo(() => {
    if (!backend) return null;
    const key = backend.type.toLowerCase();
    return adapterSchemas?.[key] ?? FALLBACK_SCHEMAS[key] ?? null;
  }, [adapterSchemas, backend]);

  const backendKey = backend
    ? [
        backend.name,
        backend.enabled ? '1' : '0',
        backend.models.cheap,
        backend.models.strong,
        JSON.stringify(backend.mode_options ?? {}),
      ].join('|')
    : '';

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
    setCheapModel(backend.models.cheap);
    setStrongModel(backend.models.strong);
    const nextDraft: Record<string, unknown> = { ...(backend.mode_options ?? {}) };
    if (activeSchema) {
      for (const spec of activeSchema.options) {
        if (nextDraft[spec.key] === undefined && spec.default !== undefined) {
          nextDraft[spec.key] = spec.default;
        }
      }
    }
    setOptionDraft(nextDraft);
    // Re-hydrate draft only when selected backend or persisted config changes.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [backendKey]);

  useEffect(() => {
    if (!activeBackend && backends.length > 0) {
      setActiveBackend(backends[0]?.name ?? '');
    }
  }, [activeBackend, backends]);

  useEffect(() => {
    if (!open || !activeBackend) return;
    if (modelChoices[activeBackend] !== undefined) return;
    if (modelsLoading) return;
    if (autoRequestedBackends.current.has(activeBackend)) return;
    autoRequestedBackends.current.add(activeBackend);
    onRefreshModels(activeBackend);
  }, [open, activeBackend, modelChoices, modelsLoading, onRefreshModels]);

  const modelComboboxOptions: ComboboxOption[] = useMemo(() => {
    const raw = modelChoices[activeBackend] ?? [];
    const seen = new Set<string>();
    const out: ComboboxOption[] = [];
    for (const item of raw) {
      if (item && !seen.has(item)) {
        seen.add(item);
        out.push({ value: item, label: item });
      }
    }
    return out;
  }, [activeBackend, modelChoices]);

  const totalConfiguredSecrets = useMemo(
    () => resolvedSecretSpecs.filter((s) => secrets[s.key]?.configured === true).length,
    [resolvedSecretSpecs, secrets],
  );

  const visibleSecretSpecs = useMemo<readonly SecretSpec[]>(() => {
    if (secretScope === 'all') return resolvedSecretSpecs;
    const activeSecrets = activeSchema?.secrets ?? [];
    if (activeSecrets.length > 0) return activeSecrets;
    return resolvedSecretSpecs;
  }, [activeSchema, resolvedSecretSpecs, secretScope]);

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
        // Avoid sending unchanged schema defaults (e.g. provider) so older running MCP workers stay compatible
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
      cheap_model: cheapModel.trim(),
      strong_model: strongModel.trim(),
      ...(Object.keys(modeOptions).length > 0 ? { mode_options: modeOptions } : {}),
    });
  };

  const handleWriteSecret = async (key: string) => {
    const val = secretDraft.trim();
    if (!val) return;
    setBusySecretKey(key);
    try {
      await onSaveSettings({ secret_key: key, secret_value: val });
      setSecretDraft('');
      setEditingSecretKey(null);
    } finally {
      setBusySecretKey(null);
    }
  };

  const handleClearSecret = async (key: string) => {
    setBusySecretKey(key);
    try {
      await onSaveSettings({ clear_secret_key: key });
      if (editingSecretKey === key) {
        setSecretDraft('');
        setEditingSecretKey(null);
      }
    } finally {
      setBusySecretKey(null);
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
      { value: 'auto', label: 'auto（自动路由）' },
      ...backends.map((item) => ({
        value: item.name,
        label: item.enabled && item.available ? item.name : `${item.name}（未启用）`,
      })),
    ],
    [backends],
  );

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
            <h2 className="text-sm font-medium text-ink-primary mt-0.5">配置与外观</h2>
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
          {/* 01 // Workflow & Default Routing */}
          <SectionBlock eyebrow="01 / 工作流">
            <InlineSegmentedRow
              label="委派模式"
              options={DISPATCH_OPTIONS}
              value={dispatchMode}
              onChange={(value) => onSetModes({ dispatch_mode: value })}
            />
            <InlineSegmentedRow
              label="面板视图"
              options={VIEW_OPTIONS}
              value={viewMode}
              onChange={(value) => onSetModes({ view_mode: value })}
            />
            <div className="flex items-center gap-3 px-3.5 py-2.5">
              <div className="w-[72px] shrink-0 text-xs font-medium text-ink-primary">
                默认后端
              </div>
              <OpticalCombobox
                value={defaultBackend}
                onChange={(value) => void onSaveSettings({ default_backend: value })}
                options={defaultBackendOptions}
                ariaLabel="默认后端"
              />
            </div>
          </SectionBlock>

          {/* 02 // Backend Adapter, Models & Integrated Secret Credentials */}
          <SectionBlock
            eyebrow="02 / 子代理、模型与凭据"
            right={
              <span className="text-[11px] text-ink-subtle optical-tabular">
                密钥 {totalConfiguredSecrets}/{resolvedSecretSpecs.length}
              </span>
            }
          >
            {/* Horizontally wheel-scrollable backend rail (zero wrap, scales to N agents) */}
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
                        setEditingSecretKey(null);
                        setSecretDraft('');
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
              <>
                <SwitchRow
                  label={`启用 ${activeSchema?.display_name ?? backend.name}`}
                  hint={backend.available ? `已就绪 · ${backend.type}` : (backend.reason ?? '未检测到 CLI')}
                  checked={enabled}
                  onChange={setEnabled}
                />

                <div className="flex items-center gap-3 px-3.5 py-2.5">
                  <div className="w-[72px] shrink-0">
                    <div className="text-xs font-medium text-ink-primary">Cheap</div>
                    <div className="text-[10px] text-ink-subtle">轻量任务</div>
                  </div>
                  <OpticalCombobox
                    value={cheapModel}
                    onChange={setCheapModel}
                    options={modelComboboxOptions}
                    placeholder="选择或输入轻量模型"
                    ariaLabel="Cheap 模型"
                    mono
                    loading={modelsLoading}
                    onRefresh={() => onRefreshModels(backend.name)}
                  />
                </div>

                <div className="flex items-center gap-3 px-3.5 py-2.5">
                  <div className="w-[72px] shrink-0">
                    <div className="text-xs font-medium text-ink-primary">Strong</div>
                    <div className="text-[10px] text-ink-subtle">复杂任务</div>
                  </div>
                  <OpticalCombobox
                    value={strongModel}
                    onChange={setStrongModel}
                    options={modelComboboxOptions}
                    placeholder="选择或输入强力模型"
                    ariaLabel="Strong 模型"
                    mono
                    loading={modelsLoading}
                    onRefresh={() => onRefreshModels(backend.name)}
                  />
                </div>

                {(activeSchema?.options ?? []).map((spec) => renderSchemaOption(spec))}

                {/* Integrated Height-Capped Per-Key Secret List (replaces separate slider vault) */}
                <div className="px-3.5 py-3 space-y-2.5">
                  <div className="flex items-center justify-between gap-2">
                    <div className="flex items-center gap-2 min-w-0">
                      <span className="text-xs font-medium text-ink-primary whitespace-nowrap">
                        本地密钥凭据
                      </span>
                      <span className="rounded-opt-sm bg-surface-2 px-1.5 py-0.5 text-[10px] text-ink-secondary optical-tabular whitespace-nowrap">
                        已配 {totalConfiguredSecrets} / {resolvedSecretSpecs.length}
                      </span>
                    </div>
                    <div className="flex items-center gap-1 shrink-0" role="tablist" aria-label="密钥范围">
                      <button
                        type="button"
                        role="tab"
                        aria-selected={secretScope === 'backend'}
                        onClick={() => setSecretScope('backend')}
                        className="optical-file-tab px-2 py-0.5 text-[11px] whitespace-nowrap cursor-pointer"
                      >
                        当前后端
                      </button>
                      <button
                        type="button"
                        role="tab"
                        aria-selected={secretScope === 'all'}
                        onClick={() => setSecretScope('all')}
                        className="optical-file-tab px-2 py-0.5 text-[11px] whitespace-nowrap cursor-pointer"
                      >
                        全部 ({resolvedSecretSpecs.length})
                      </button>
                    </div>
                  </div>

                  <OpticalScrollArea
                    meltSurface="surface-2"
                    className="max-h-56 rounded-opt-md bg-surface-2"
                    viewportClassName="max-h-56 divide-y divide-divider"
                  >
                    {visibleSecretSpecs.map((spec) => {
                      const status = secrets[spec.key];
                      const isConfigured = status?.configured === true;
                      const inVault = isConfigured && status?.source === 'vault';
                      const isEditing = editingSecretKey === spec.key;
                      const isBusy = saving || busySecretKey === spec.key;

                      return (
                        <div key={spec.key} className="px-3 py-2.5 space-y-2">
                          <div className="flex items-center justify-between gap-2">
                            <div className="min-w-0">
                              <div className="flex items-center gap-1.5 min-w-0">
                                <span
                                  className={`h-1.5 w-1.5 shrink-0 rounded-full ${
                                    isConfigured
                                      ? 'bg-status-success'
                                      : spec.required_for_headless
                                        ? 'bg-status-warning'
                                        : 'bg-ink-subtle'
                                  }`}
                                  aria-hidden="true"
                                />
                                <span className="text-xs font-medium text-ink-primary truncate">
                                  {spec.label}
                                </span>
                                {spec.required_for_headless ? (
                                  <span className="rounded-opt-sm bg-surface-3 px-1 py-0.5 text-[9px] text-ink-muted shrink-0">
                                    必需
                                  </span>
                                ) : null}
                              </div>
                              <div className="flex items-center gap-2 mt-0.5 text-[10px] text-ink-subtle">
                                <span className="font-mono truncate">{spec.key}</span>
                                <span className="shrink-0">· {formatSecretSource(status)}</span>
                              </div>
                            </div>

                            <div className="flex items-center gap-1 shrink-0">
                              <button
                                type="button"
                                disabled={isBusy}
                                onClick={() => {
                                  if (isEditing) {
                                    setEditingSecretKey(null);
                                    setSecretDraft('');
                                  } else {
                                    setEditingSecretKey(spec.key);
                                    setSecretDraft('');
                                  }
                                }}
                                className="optical-btn-tonal rounded-full px-2.5 py-0.5 text-[11px] font-medium whitespace-nowrap cursor-pointer disabled:opacity-50"
                              >
                                {isEditing ? '收起' : isConfigured ? '更新' : '配置'}
                              </button>
                              {inVault ? (
                                <button
                                  type="button"
                                  disabled={isBusy}
                                  onClick={() => void handleClearSecret(spec.key)}
                                  title={`仅清除本机保险箱中的 ${spec.key}`}
                                  className="optical-btn-ghost rounded-full px-2 py-0.5 text-[11px] text-status-danger whitespace-nowrap cursor-pointer disabled:opacity-50"
                                >
                                  清除
                                </button>
                              ) : null}
                            </div>
                          </div>

                          <OpticalCollapse open={isEditing}>
                            <div className="pt-1 space-y-2">
                              <div className="optical-prism prism-focus-within rounded-opt-md">
                                <input
                                  type="password"
                                  value={secretDraft}
                                  onChange={(event) => setSecretDraft(event.target.value)}
                                  onKeyDown={(event) => {
                                    if (event.key === 'Enter' && secretDraft.trim()) {
                                      event.preventDefault();
                                      void handleWriteSecret(spec.key);
                                    }
                                  }}
                                  placeholder={`输入 ${spec.key}（仅存本机，不回显）`}
                                  aria-label={`输入 ${spec.key}`}
                                  autoComplete="off"
                                  spellCheck={false}
                                  className="w-full rounded-opt-md bg-surface-1 px-2.5 py-1.5 text-xs text-ink-primary placeholder:text-ink-subtle focus:bg-surface-3 outline-none transition-colors duration-150"
                                />
                              </div>
                              <div className="flex items-center justify-end gap-1.5">
                                <button
                                  type="button"
                                  disabled={isBusy}
                                  onClick={() => {
                                    setEditingSecretKey(null);
                                    setSecretDraft('');
                                  }}
                                  className="optical-btn-ghost rounded-full px-2.5 py-1 text-[11px] whitespace-nowrap cursor-pointer"
                                >
                                  取消
                                </button>
                                <button
                                  type="button"
                                  disabled={isBusy || !secretDraft.trim()}
                                  onClick={() => void handleWriteSecret(spec.key)}
                                  className="optical-btn-primary rounded-full px-3 py-1 text-[11px] font-medium whitespace-nowrap cursor-pointer disabled:opacity-50"
                                >
                                  {busySecretKey === spec.key ? '写入中…' : '写入保险箱'}
                                </button>
                              </div>
                            </div>
                          </OpticalCollapse>
                        </div>
                      );
                    })}
                  </OpticalScrollArea>
                </div>

                <div className="flex items-center justify-between gap-3 px-3.5 py-3">
                  <span className="text-[11px] text-ink-subtle truncate">
                    修改当前后端后点击保存
                  </span>
                  <button
                    type="button"
                    className="optical-btn-primary rounded-full px-4 py-1.5 text-xs font-medium min-w-[104px] whitespace-nowrap cursor-pointer disabled:opacity-50"
                    disabled={saving}
                    onClick={handleSaveBackend}
                  >
                    {saving ? '保存中…' : '保存后端设置'}
                  </button>
                </div>
              </>
            ) : null}
          </SectionBlock>

          {/* 03 // 4D Optical Appearance */}
          <SectionBlock eyebrow="03 / 光学外观">
            <div className="px-3.5 py-3 space-y-2">
              <div className="text-xs font-medium text-ink-primary">主题色板</div>
              <OpticalSegmentedControl
                options={THEME_OPTIONS}
                value={config.theme}
                onChange={(value) => updateConfig({ theme: value })}
                ariaLabel="主题"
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
