import type { RefObject, WheelEvent } from 'react';
import { OpticalCollapse } from '../../optical/react/index';
import type {
  AdapterOptionSpec,
  AdapterUiSchema,
  BackendSummary,
  SecretSlot,
  SecretSpec,
  SecretStatusItem,
} from '../../types';
import type { ComboboxOption } from '../OpticalCombobox';
import { OpticalCombobox } from '../OpticalCombobox';
import { InlineSegmentedRow, SectionBlock, SwitchRow } from './SettingsPrimitives';

export interface BackendsCredentialsSectionProps {
  backends: BackendSummary[];
  activeBackend: string;
  onSelectBackend: (name: string) => void;
  backendRailRef: RefObject<HTMLDivElement | null>;
  onBackendWheel: (event: WheelEvent<HTMLDivElement>) => void;
  modelsLoading: boolean;
  onRefreshModels: (backend: string) => void;
  backend: BackendSummary | null;
  activeSchema: AdapterUiSchema | null;
  schemaOptions: readonly AdapterOptionSpec[];
  optionDraft: Record<string, unknown>;
  onOptionChange: (key: string, value: unknown) => void;
  enabled: boolean;
  onEnabledChange: (next: boolean) => void;
  defaultModel: string;
  onDefaultModelChange: (next: string) => void;
  modelComboboxOptions: ComboboxOption[];
  supportsSecretSlots: boolean;
  scopedSlots: SecretSlot[];
  secrets: Record<string, SecretStatusItem>;
  backendSecrets: readonly SecretSpec[];
  secretKeyOptions: ComboboxOption[];
  missingRequiredSpec: SecretSpec | null;
  osEnvDetectedKeys: string[];
  addingSecret: boolean;
  onToggleAddSecret: () => void;
  newSecretKey: string;
  onNewSecretKeyChange: (value: string) => void;
  newSecretLabel: string;
  onNewSecretLabelChange: (value: string) => void;
  newSecretValue: string;
  onNewSecretValueChange: (value: string) => void;
  editingSlotId: string | null;
  onToggleEditSlot: (slot: SecretSlot) => void;
  editSlotValue: string;
  onEditSlotValueChange: (value: string) => void;
  editSlotLabel: string;
  onEditSlotLabelChange: (value: string) => void;
  busySecretId: string | null;
  secretError: string | null;
  saving: boolean;
  onAddSecretSlot: () => Promise<void>;
  onUpdateSecretSlot: (slotId: string) => Promise<void>;
  onActivateSecretSlot: (slotId: string) => Promise<void>;
  onDeleteSecretSlot: (slotId: string) => Promise<void>;
  activeEditingSlot: SecretSlot | null;
  renderedEditingSlot: SecretSlot | null;
  canSubmitEditSlot: boolean;
  backendError: string | null;
  onSaveBackend: () => Promise<void>;
}

export function BackendsCredentialsSection(props: BackendsCredentialsSectionProps) {
  const {
    backends,
    activeBackend,
    onSelectBackend,
    backendRailRef,
    onBackendWheel,
    modelsLoading,
    onRefreshModels,
    backend,
    activeSchema,
    schemaOptions,
    optionDraft,
    onOptionChange,
    enabled,
    onEnabledChange,
    defaultModel,
    onDefaultModelChange,
    modelComboboxOptions,
    supportsSecretSlots,
    scopedSlots,
    secrets,
    backendSecrets,
    secretKeyOptions,
    missingRequiredSpec,
    osEnvDetectedKeys,
    addingSecret,
    onToggleAddSecret,
    newSecretKey,
    onNewSecretKeyChange,
    newSecretLabel,
    onNewSecretLabelChange,
    newSecretValue,
    onNewSecretValueChange,
    editingSlotId,
    onToggleEditSlot,
    editSlotValue,
    onEditSlotValueChange,
    editSlotLabel,
    onEditSlotLabelChange,
    busySecretId,
    secretError,
    saving,
    onAddSecretSlot,
    onUpdateSecretSlot,
    onActivateSecretSlot,
    onDeleteSecretSlot,
    activeEditingSlot,
    renderedEditingSlot,
    canSubmitEditSlot,
    backendError,
    onSaveBackend,
  } = props;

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
          onChange={(next) => onOptionChange(spec.key, next)}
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
          onChange={(next) => onOptionChange(spec.key, next)}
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
            onChange={(next) => onOptionChange(spec.key, next)}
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
            onChange={(event) => onOptionChange(spec.key, event.target.value)}
            placeholder={spec.placeholder}
            aria-label={spec.label}
            spellCheck={false}
            className="w-full rounded-opt-md bg-surface-2 px-2.5 py-1.5 text-xs text-ink-primary placeholder:text-ink-subtle focus:bg-surface-3 outline-none transition-colors duration-150"
          />
        </div>
      </div>
    );
  };

  return (
    <SectionBlock eyebrow="01 / 子代理与凭据">
      {backends.length > 0 ? (
        <div className="flex items-center justify-between gap-2 px-3 py-2">
          <div
            ref={backendRailRef}
            onWheel={onBackendWheel}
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
                onClick={() => onSelectBackend(item.name)}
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
              onChange={onEnabledChange}
            />

            <div className="flex items-center gap-3 px-3.5 py-2.5">
              <div className="w-[72px] shrink-0">
                <div className="text-xs font-medium text-ink-primary">兜底模型</div>
                <div className="text-[10px] text-ink-subtle">留空/降级</div>
              </div>
              <OpticalCombobox
                value={defaultModel}
                onChange={onDefaultModelChange}
                options={modelComboboxOptions}
                placeholder="可选，路由未指定模型或降级时使用"
                ariaLabel="后端兜底模型"
                mono
                loading={modelsLoading}
                onRefresh={() => onRefreshModels(backend.name)}
              />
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
                    onClick={onToggleAddSecret}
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
                            onChange={(v) => onNewSecretKeyChange(v.toUpperCase())}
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
                              onChange={(e) => onNewSecretLabelChange(e.target.value)}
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
                              onChange={(e) => onNewSecretValueChange(e.target.value)}
                              onKeyDown={(e) => {
                                if (e.key === 'Enter' && newSecretKey.trim() && newSecretValue.trim()) {
                                  e.preventDefault();
                                  void onAddSecretSlot();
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
                            onClick={() => void onAddSecretSlot()}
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
                                onClick={() => void onActivateSecretSlot(slot.id)}
                                className="optical-btn-ghost rounded-full px-2 py-0.5 text-[10px] font-medium cursor-pointer disabled:opacity-50"
                              >
                                启用
                              </button>
                            ) : null}
                            <button
                              type="button"
                              disabled={isBusy}
                              onClick={() => onToggleEditSlot(slot)}
                              className="optical-btn-ghost rounded-full px-2 py-0.5 text-[10px] font-medium cursor-pointer disabled:opacity-50"
                            >
                              {isEditing ? '收起' : '更新'}
                            </button>
                            <button
                              type="button"
                              disabled={isBusy}
                              onClick={() => void onDeleteSecretSlot(slot.id)}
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
                              onChange={(e) => onEditSlotLabelChange(e.target.value)}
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
                              onChange={(e) => onEditSlotValueChange(e.target.value)}
                              onKeyDown={(e) => {
                                if (e.key === 'Enter' && canSubmitEditSlot) {
                                  e.preventDefault();
                                  void onUpdateSecretSlot(renderedEditingSlot.id);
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
                            onClick={() => void onUpdateSecretSlot(renderedEditingSlot.id)}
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
                onClick={() => void onSaveBackend()}
              >
                {saving ? '保存中…' : '保存后端设置'}
              </button>
            </div>
          </div>
        </OpticalCollapse>
      ) : null}
    </SectionBlock>
  );
}
