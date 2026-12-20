import { useEffect, useRef, useState } from 'react';
import {
  OpticalScrollArea,
  OpticalSegmentedControl,
  useOpticalConfig,
  type OpticalTheme,
} from '../optical/react/index';
import { useOpticalContext } from '../optical/react/OpticalProvider';
import type {
  BackendSummary,
  DispatchMode,
  SaveSettingsArgs,
  SecretStatusItem,
  ViewMode,
} from '../types';

export interface SettingsDrawerProps {
  open: boolean;
  onClose: () => void;
  dispatchMode: DispatchMode;
  viewMode: ViewMode;
  defaultBackend: string;
  backends: BackendSummary[];
  secrets: Record<string, SecretStatusItem>;
  modelChoices: Record<string, string[]>;
  modelsLoading: boolean;
  saving: boolean;
  onSetModes: (params: { dispatch_mode?: DispatchMode; view_mode?: ViewMode }) => void;
  onRefreshModels: (backend: string) => void;
  onSaveSettings: (args: SaveSettingsArgs) => Promise<void>;
}

type SecretKey = 'DEEPSEEK_API_KEY' | 'OPENCODE_API_KEY';
type PermissionMode = 'read-only' | 'workspace-write';

const DISPATCH_OPTIONS: readonly { value: DispatchMode; label: string }[] = [
  { value: 'auto', label: '自动委派' },
  { value: 'manual', label: '手动确认' },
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

const SECRET_KEY_OPTIONS: readonly { value: SecretKey; label: string }[] = [
  { value: 'DEEPSEEK_API_KEY', label: 'DeepSeek Key' },
  { value: 'OPENCODE_API_KEY', label: 'OpenCode Key' },
];

const DSH_PERMISSION_OPTIONS: readonly { value: PermissionMode; label: string }[] = [
  { value: 'read-only', label: '只读' },
  { value: 'workspace-write', label: '工作区写入' },
];

function SwitchRow(props: {
  label: string;
  hint: string;
  checked: boolean;
  onChange: (next: boolean) => void;
}) {
  const { label, hint, checked, onChange } = props;
  return (
    <div className="flex items-center justify-between gap-3">
      <div className="min-w-0">
        <div className="text-xs text-ink-primary truncate">{label}</div>
        <div className="text-[11px] text-ink-muted truncate">{hint}</div>
      </div>
      <button
        type="button"
        role="switch"
        aria-checked={checked}
        aria-label={label}
        className="optical-switch"
        onClick={() => onChange(!checked)}
      />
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
    modelChoices,
    modelsLoading,
    saving,
    onSetModes,
    onRefreshModels,
    onSaveSettings,
  } = props;

  const optical = useOpticalContext();
  const { config, updateConfig } = useOpticalConfig();

  const [activeBackend, setActiveBackend] = useState<string>(
    defaultBackend === 'auto' ? (backends[0]?.name ?? '') : defaultBackend,
  );
  const [enabled, setEnabled] = useState<boolean>(false);
  const [cheapModel, setCheapModel] = useState<string>('');
  const [strongModel, setStrongModel] = useState<string>('');
  const [standalone, setStandalone] = useState<boolean>(false);
  const [thinking, setThinking] = useState<boolean>(false);
  const [agent, setAgent] = useState<string>('');
  const [permissionMode, setPermissionMode] = useState<PermissionMode>('read-only');
  const [secretKey, setSecretKey] = useState<SecretKey>('DEEPSEEK_API_KEY');
  const [secretValue, setSecretValue] = useState<string>('');
  const [secretBusy, setSecretBusy] = useState<boolean>(false);
  const autoRequestedBackends = useRef<Set<string>>(new Set());

  const backend = backends.find((item) => item.name === activeBackend) ?? null;

  const backendKey = backend
    ? [
        backend.name,
        backend.enabled ? '1' : '0',
        backend.models.cheap,
        backend.models.strong,
        String(backend.mode_options['standalone']),
        String(backend.mode_options['thinking']),
        String(backend.mode_options['permission_mode']),
        typeof backend.mode_options['agent'] === 'string' ? backend.mode_options['agent'] : '',
      ].join('|')
    : '';

  useEffect(() => {
    optical?.setOverlayOpen(open, 'optical-viewport');
  }, [open, optical]);

  useEffect(() => {
    if (!open) return;
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') {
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
    setStandalone(backend.mode_options['standalone'] === true);
    setThinking(backend.mode_options['thinking'] === true);
    const rawAgent = backend.mode_options['agent'];
    setAgent(typeof rawAgent === 'string' ? rawAgent : '');
    setPermissionMode(
      backend.mode_options['permission_mode'] === 'workspace-write'
        ? 'workspace-write'
        : 'read-only',
    );
    // Re-hydrate the draft only when the selected backend or its persisted values change.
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

  const handleSaveBackend = () => {
    if (!backend) return;
    const modeOptions: Record<string, unknown> = { ...backend.mode_options };
    if (backend.name === 'opencode') {
      modeOptions['standalone'] = standalone;
      modeOptions['thinking'] = thinking;
      modeOptions['agent'] = agent.trim();
    } else if (backend.name === 'dsh') {
      modeOptions['permission_mode'] = permissionMode;
    }
    void onSaveSettings({
      backend: backend.name,
      enabled,
      cheap_model: cheapModel,
      strong_model: strongModel,
      mode_options: modeOptions,
    });
  };

  const handleWriteSecret = async () => {
    if (!secretValue) return;
    setSecretBusy(true);
    try {
      await onSaveSettings({ secret_key: secretKey, secret_value: secretValue });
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

  const currentSecret = secrets[secretKey];
  const choices = modelChoices[activeBackend] ?? [];
  const secretDisabled = saving || secretBusy;

  return (
    <>
      <div
        className="optical-backdrop"
        data-open={open ? 'true' : 'false'}
        aria-hidden={!open}
        onClick={onClose}
      />
      <aside
        className="optical-drawer flex flex-col overflow-hidden"
        data-open={open ? 'true' : 'false'}
        aria-hidden={!open}
        aria-label="插件设置"
      >
        <header className="flex items-center justify-between gap-3 border-b border-divider px-4 py-3">
          <h2 className="text-sm font-medium text-ink-primary">配置与外观</h2>
          <button
            type="button"
            className="optical-btn-ghost rounded-full px-2.5 py-1 text-xs font-medium whitespace-nowrap cursor-pointer"
            aria-label="关闭设置"
            onClick={onClose}
          >
            关闭
          </button>
        </header>

        <OpticalScrollArea
          meltSurface="surface-2"
          className="flex-1 min-h-0"
          viewportClassName="h-full p-4 space-y-5"
        >
          <section className="space-y-2.5">
            <div className="text-[11px] font-medium uppercase tracking-wide text-ink-muted">
              工作流模式
            </div>
            <div className="space-y-2">
              <div className="text-xs text-ink-secondary">委派模式</div>
              <OpticalSegmentedControl
                options={DISPATCH_OPTIONS}
                value={dispatchMode}
                onChange={(value) => onSetModes({ dispatch_mode: value })}
                ariaLabel="委派模式"
              />
            </div>
            <div className="space-y-2">
              <div className="text-xs text-ink-secondary">面板视图</div>
              <OpticalSegmentedControl
                options={VIEW_OPTIONS}
                value={viewMode}
                onChange={(value) => onSetModes({ view_mode: value })}
                ariaLabel="面板视图"
              />
            </div>
          </section>

          <section className="space-y-2.5">
            <div className="text-[11px] font-medium uppercase tracking-wide text-ink-muted">
              光学外观
            </div>
            <div className="space-y-2">
              <div className="text-xs text-ink-secondary">主题</div>
              <OpticalSegmentedControl
                options={THEME_OPTIONS}
                value={config.theme}
                onChange={(value) => updateConfig({ theme: value })}
                ariaLabel="主题"
              />
            </div>
            <SwitchRow
              label="色散棱镜"
              hint={config.prism === 'on' ? '开' : 'APO 单色'}
              checked={config.prism === 'on'}
              onChange={(next) => updateConfig({ prism: next ? 'on' : 'apo' })}
            />
            <SwitchRow
              label="流光呼吸"
              hint={config.ambient === 'on' ? '开' : '关'}
              checked={config.ambient === 'on'}
              onChange={(next) => updateConfig({ ambient: next ? 'on' : 'off' })}
            />
          </section>

          <section className="space-y-2.5">
            <div className="text-[11px] font-medium uppercase tracking-wide text-ink-muted">
              子代理后端与模型
            </div>
            <div className="space-y-2">
              <div className="text-xs text-ink-secondary">默认后端</div>
              <OpticalSegmentedControl
                options={[
                  { value: 'auto', label: '自动' },
                  ...backends.map((item) => ({ value: item.name, label: item.name })),
                ]}
                value={defaultBackend}
                onChange={(value) => void onSaveSettings({ default_backend: value })}
                ariaLabel="默认后端"
              />
            </div>

            {backends.length > 0 ? (
              <div className="flex flex-wrap gap-1.5" role="tablist" aria-label="编辑目标后端">
                {backends.map((item) => (
                  <button
                    key={item.name}
                    type="button"
                    role="tab"
                    className="optical-file-tab"
                    aria-selected={item.name === activeBackend}
                    onClick={() => setActiveBackend(item.name)}
                  >
                    {item.name}
                  </button>
                ))}
              </div>
            ) : (
              <div className="text-xs text-ink-muted">暂无可用后端</div>
            )}

            {backend ? (
              <>
                <SwitchRow
                  label={`启用 ${backend.name}`}
                  hint={backend.available ? `可用 · ${backend.type}` : (backend.reason ?? '不可用')}
                  checked={enabled}
                  onChange={setEnabled}
                />

                <div className="space-y-2">
                  <div className="text-xs text-ink-secondary">Cheap 模型</div>
                  <div className="optical-prism prism-focus-within rounded-opt-md">
                    <input
                      type="text"
                      value={cheapModel}
                      onChange={(event) => setCheapModel(event.target.value)}
                      className="w-full bg-surface-1 rounded-opt-md px-2.5 py-1.5 text-xs text-ink-primary focus:bg-surface-3 outline-none"
                      aria-label="Cheap 模型"
                      spellCheck={false}
                    />
                  </div>
                  <div className="text-xs text-ink-secondary">Strong 模型</div>
                  <div className="optical-prism prism-focus-within rounded-opt-md">
                    <input
                      type="text"
                      value={strongModel}
                      onChange={(event) => setStrongModel(event.target.value)}
                      className="w-full bg-surface-1 rounded-opt-md px-2.5 py-1.5 text-xs text-ink-primary focus:bg-surface-3 outline-none"
                      aria-label="Strong 模型"
                      spellCheck={false}
                    />
                  </div>
                  <div className="flex items-center justify-between gap-2">
                    <span className="text-[11px] text-ink-muted">
                      {modelsLoading ? '正在刷新模型列表…' : `可选 ${choices.length} 个模型`}
                    </span>
                    <button
                      type="button"
                      className="optical-btn-tonal rounded-full px-3 py-1 text-xs font-medium whitespace-nowrap cursor-pointer disabled:opacity-50"
                      disabled={modelsLoading}
                      onClick={() => onRefreshModels(activeBackend)}
                    >
                      刷新模型列表
                    </button>
                  </div>
                  {choices.length > 0 ? (
                    <div className="space-y-1 rounded-opt-md bg-surface-1 p-1.5 max-h-44 overflow-y-auto">
                      {choices.map((model) => (
                        <div
                          key={model}
                          className="flex items-center justify-between gap-2 rounded-opt-sm px-2 py-1"
                        >
                          <span className="text-xs font-mono text-ink-primary truncate" title={model}>
                            {model}
                          </span>
                          <div className="flex shrink-0 gap-1">
                            <button
                              type="button"
                              className="optical-btn-ghost rounded-full px-2 py-0.5 text-[11px] font-medium whitespace-nowrap cursor-pointer"
                              onClick={() => setCheapModel(model)}
                            >
                              Cheap
                            </button>
                            <button
                              type="button"
                              className="optical-btn-ghost rounded-full px-2 py-0.5 text-[11px] font-medium whitespace-nowrap cursor-pointer"
                              onClick={() => setStrongModel(model)}
                            >
                              Strong
                            </button>
                          </div>
                        </div>
                      ))}
                    </div>
                  ) : null}
                </div>

                {backend.name === 'opencode' ? (
                  <>
                    <SwitchRow
                      label="standalone"
                      hint={standalone ? '开' : '关'}
                      checked={standalone}
                      onChange={setStandalone}
                    />
                    <SwitchRow
                      label="thinking"
                      hint={thinking ? '开' : '关'}
                      checked={thinking}
                      onChange={setThinking}
                    />
                    <div className="space-y-2">
                      <div className="text-xs text-ink-secondary">Agent 角色（可选）</div>
                      <div className="optical-prism prism-focus-within rounded-opt-md">
                        <input
                          type="text"
                          value={agent}
                          onChange={(event) => setAgent(event.target.value)}
                          placeholder="留空使用默认，如 build / plan"
                          className="w-full bg-surface-1 rounded-opt-md px-2.5 py-1.5 text-xs text-ink-primary placeholder:text-ink-subtle focus:bg-surface-3 outline-none"
                          aria-label="Agent 角色（可选）"
                          spellCheck={false}
                        />
                      </div>
                      <div className="flex flex-wrap items-center gap-1">
                        <button
                          type="button"
                          className="optical-btn-ghost rounded-full px-2 py-0.5 text-[11px] font-medium whitespace-nowrap cursor-pointer"
                          onClick={() => setAgent('')}
                        >
                          默认
                        </button>
                        <button
                          type="button"
                          className="optical-btn-ghost rounded-full px-2 py-0.5 text-[11px] font-medium whitespace-nowrap cursor-pointer"
                          onClick={() => setAgent('build')}
                        >
                          build
                        </button>
                        <button
                          type="button"
                          className="optical-btn-ghost rounded-full px-2 py-0.5 text-[11px] font-medium whitespace-nowrap cursor-pointer"
                          onClick={() => setAgent('plan')}
                        >
                          plan
                        </button>
                      </div>
                    </div>
                  </>
                ) : null}

                {backend.name === 'dsh' ? (
                  <>
                    <div className="space-y-2">
                      <div className="text-xs text-ink-secondary">权限模式</div>
                      <OpticalSegmentedControl
                        options={DSH_PERMISSION_OPTIONS}
                        value={permissionMode}
                        onChange={setPermissionMode}
                        ariaLabel="权限模式"
                      />
                    </div>
                    {secrets['DEEPSEEK_API_KEY']?.configured !== true ? (
                      <div className="rounded-opt-md bg-surface-1 px-2.5 py-2 text-[11px] text-status-warning">
                        DSH 无头模式需先在下方「本地密钥保险箱」填入 DEEPSEEK_API_KEY 方可运行。
                      </div>
                    ) : null}
                  </>
                ) : null}

                <button
                  type="button"
                  className="optical-btn-primary rounded-full px-4 py-1.5 text-xs font-medium min-w-[108px] whitespace-nowrap cursor-pointer disabled:opacity-50"
                  disabled={saving}
                  onClick={handleSaveBackend}
                >
                  {saving ? '保存中…' : '保存后端设置'}
                </button>
              </>
            ) : null}
          </section>

          <section className="space-y-2.5">
            <div className="text-[11px] font-medium uppercase tracking-wide text-ink-muted">
              本地密钥保险箱
            </div>
            <div className="space-y-2">
              <div className="text-xs text-ink-secondary">密钥名</div>
              <OpticalSegmentedControl
                options={SECRET_KEY_OPTIONS}
                value={secretKey}
                onChange={setSecretKey}
                ariaLabel="密钥名"
              />
              <div className="flex items-center gap-2">
                <span
                  className={`inline-block h-1.5 w-1.5 rounded-full ${
                    currentSecret?.configured === true ? 'bg-status-success' : 'bg-ink-muted'
                  }`}
                  aria-hidden="true"
                />
                <span className="text-[11px] text-ink-muted">
                  {currentSecret?.configured === true ? '已配置' : '未配置'}
                  {currentSecret?.source ? ` · ${currentSecret.source}` : ''}
                </span>
              </div>
              <div className="optical-prism prism-focus-within rounded-opt-md">
                <input
                  type="password"
                  value={secretValue}
                  onChange={(event) => setSecretValue(event.target.value)}
                  placeholder={`输入 ${secretKey}（不会回显）`}
                  className="w-full bg-surface-1 rounded-opt-md px-2.5 py-1.5 text-xs text-ink-primary placeholder:text-ink-subtle focus:bg-surface-3 outline-none"
                  aria-label="密钥值"
                  autoComplete="off"
                  spellCheck={false}
                />
              </div>
              <div className="flex flex-wrap items-center gap-2">
                <button
                  type="button"
                  className="optical-btn-primary rounded-full px-3.5 py-1.5 text-xs font-medium min-w-[84px] whitespace-nowrap cursor-pointer disabled:opacity-50"
                  disabled={secretDisabled || !secretValue}
                  onClick={() => void handleWriteSecret()}
                >
                  写入密钥
                </button>
                <button
                  type="button"
                  className="optical-btn-tonal rounded-full px-3.5 py-1.5 text-xs font-medium min-w-[64px] whitespace-nowrap cursor-pointer disabled:opacity-50"
                  disabled={secretDisabled}
                  onClick={() => void handleClearSecret()}
                >
                  清除
                </button>
              </div>
            </div>
          </section>
        </OpticalScrollArea>
      </aside>
    </>
  );
}
