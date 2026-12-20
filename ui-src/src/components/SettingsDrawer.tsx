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
        hint: 'DSH 无头模式需先在下方「密钥保险箱」填入 DEEPSEEK_API_KEY 方可运行。',
      },
    ],
  },
};

function SectionBlock(props: { eyebrow: string; children: React.ReactNode }) {
  return (
    <section className="space-y-2">
      <div className="px-1 text-[11px] font-mono uppercase tracking-wider text-ink-subtle">
        {props.eyebrow}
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
  const [secretKey, setSecretKey] = useState<string>(
    resolvedSecretSpecs[0]?.key ?? 'DEEPSEEK_API_KEY',
  );
  const [secretValue, setSecretValue] = useState<string>('');
  const [secretBusy, setSecretBusy] = useState<boolean>(false);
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
    if (!resolvedSecretSpecs.some((s) => s.key === secretKey)) {
      const first = resolvedSecretSpecs[0]?.key;
      if (first) setSecretKey(first);
    }
  }, [resolvedSecretSpecs, secretKey]);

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

  const missingRequiredSecrets = useMemo(() => {
    if (!activeSchema) return [];
    return activeSchema.secrets.filter(
      (sec) => sec.required_for_headless && secrets[sec.key]?.configured !== true,
    );
  }, [activeSchema, secrets]);

  const handleOptionChange = (key: string, value: unknown) => {
    setOptionDraft((prev) => ({ ...prev, [key]: value }));
  };

  const handleSaveBackend = () => {
    if (!backend) return;
    const modeOptions: Record<string, unknown> = {};
    if (activeSchema) {
      for (const spec of activeSchema.options) {
        const val = optionDraft[spec.key];
        if (spec.kind === 'boolean') {
          modeOptions[spec.key] = val === true;
        } else if (typeof val === 'string') {
          modeOptions[spec.key] = val.trim();
        } else if (val !== undefined) {
          modeOptions[spec.key] = val;
        }
      }
    }
    void onSaveSettings({
      backend: backend.name,
      enabled,
      cheap_model: cheapModel.trim(),
      strong_model: strongModel.trim(),
      mode_options: modeOptions,
    });
  };

  const handleWriteSecret = async () => {
    if (!secretValue.trim()) return;
    setSecretBusy(true);
    try {
      await onSaveSettings({ secret_key: secretKey, secret_value: secretValue.trim() });
      setSecretValue('');
    } finally {
      setSecretBusy(false);
    }
  };

  const handleClearSecret = async () => {
    setSecretBusy(true);
    try {
      await onSaveSettings({ clear_secret_key: secretKey });
      setSecretValue('');
    } finally {
      setSecretBusy(false);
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

  const currentSecret = secrets[secretKey];
  const secretDisabled = saving || secretBusy;
  const defaultBackendOptions = [
    { value: 'auto', label: '自动' },
    ...backends.map((item) => ({ value: item.name, label: item.name })),
  ];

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
            {defaultBackendOptions.length <= 3 ? (
              <InlineSegmentedRow
                label="默认后端"
                options={defaultBackendOptions}
                value={defaultBackend}
                onChange={(value) => void onSaveSettings({ default_backend: value })}
              />
            ) : (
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
            )}
          </SectionBlock>

          {/* 02 // Backend Adapter & Model Selection (100% Schema-Driven) */}
          <SectionBlock eyebrow="02 / 子代理与模型">
            {backends.length > 0 ? (
              <div
                className="flex items-center justify-between gap-2 px-3 py-2"
                role="tablist"
                aria-label="编辑目标后端"
              >
                <div className="flex flex-wrap items-center gap-1">
                  {backends.map((item) => (
                    <button
                      key={item.name}
                      type="button"
                      role="tab"
                      className="optical-file-tab inline-flex items-center gap-1.5"
                      aria-selected={item.name === activeBackend}
                      onClick={() => setActiveBackend(item.name)}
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
                  className="optical-btn-ghost rounded-full px-2.5 py-1 text-[11px] font-medium min-w-[60px] whitespace-nowrap cursor-pointer disabled:opacity-50"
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

                {missingRequiredSecrets.length > 0 ? (
                  <div className="px-3.5 py-2.5">
                    {missingRequiredSecrets.map((sec) => (
                      <div
                        key={sec.key}
                        className="rounded-opt-md bg-surface-2 px-3 py-2 text-[11px] leading-relaxed text-status-warning"
                      >
                        {sec.hint || `运行此后端前需先在下方「密钥保险箱」配置 ${sec.key}。`}
                      </div>
                    ))}
                  </div>
                ) : null}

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

          {/* 03 // Local Secret Vault (Schema-Driven) */}
          <SectionBlock eyebrow="03 / 密钥保险箱">
            <div className="flex items-center justify-between gap-3 px-3.5 py-2.5">
              {resolvedSecretSpecs.length <= 2 ? (
                <OpticalSegmentedControl
                  options={resolvedSecretSpecs.map((s) => ({ value: s.key, label: s.label }))}
                  value={secretKey}
                  onChange={setSecretKey}
                  ariaLabel="密钥名"
                />
              ) : (
                <OpticalCombobox
                  value={secretKey}
                  onChange={setSecretKey}
                  options={resolvedSecretSpecs.map((s) => ({ value: s.key, label: s.label }))}
                  ariaLabel="密钥名"
                />
              )}
              <div className="flex items-center gap-1.5 shrink-0">
                <span
                  className={`inline-block h-1.5 w-1.5 rounded-full ${
                    currentSecret?.configured === true ? 'bg-status-success' : 'bg-ink-subtle'
                  }`}
                  aria-hidden="true"
                />
                <span className="text-[11px] text-ink-muted whitespace-nowrap">
                  {currentSecret?.configured === true ? '已配置' : '未配置'}
                </span>
              </div>
            </div>

            <div className="px-3.5 py-3 space-y-2.5">
              <div className="optical-prism prism-focus-within rounded-opt-md">
                <input
                  type="password"
                  value={secretValue}
                  onChange={(event) => setSecretValue(event.target.value)}
                  placeholder={`输入 ${secretKey}（仅存本机，不回显）`}
                  className="w-full rounded-opt-md bg-surface-2 px-2.5 py-1.5 text-xs text-ink-primary placeholder:text-ink-subtle focus:bg-surface-3 outline-none transition-colors duration-150"
                  aria-label="密钥值"
                  autoComplete="off"
                  spellCheck={false}
                />
              </div>
              <div className="flex items-center justify-end gap-2">
                <button
                  type="button"
                  className="optical-btn-tonal rounded-full px-3 py-1 text-xs font-medium min-w-[56px] whitespace-nowrap cursor-pointer disabled:opacity-50"
                  disabled={secretDisabled}
                  onClick={() => void handleClearSecret()}
                >
                  清除
                </button>
                <button
                  type="button"
                  className="optical-btn-primary rounded-full px-3.5 py-1 text-xs font-medium min-w-[80px] whitespace-nowrap cursor-pointer disabled:opacity-50"
                  disabled={secretDisabled || !secretValue.trim()}
                  onClick={() => void handleWriteSecret()}
                >
                  写入密钥
                </button>
              </div>
            </div>
          </SectionBlock>

          {/* 04 // 4D Optical Appearance */}
          <SectionBlock eyebrow="04 / 光学外观">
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
