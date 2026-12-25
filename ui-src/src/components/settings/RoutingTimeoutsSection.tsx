import { OpticalCollapse } from '../../optical/react/index';
import type { RoutingConfig } from '../../types';
import {
  HARD_TIMEOUT_PRESETS,
  IDLE_TIMEOUT_PRESETS,
} from '../../settings/normalize';
import { OpticalCombobox, type ComboboxOption } from '../OpticalCombobox';
import { SectionBlock } from './SettingsPrimitives';

type RouteSlot = 'cheap' | 'strong' | 'ro';

export interface RoutingTimeoutsSectionProps {
  effectiveRouting: RoutingConfig;
  routingDraft: RoutingConfig;
  onRouteBackendDraftChange: (slot: RouteSlot, nextBackend: string) => void;
  onCommitRouteBackend: (slot: RouteSlot, rawNext: unknown) => Promise<void>;
  onRouteModelDraftChange: (slot: RouteSlot, nextModel: string) => void;
  onCommitRouteModel: (slot: RouteSlot, rawNext: unknown) => Promise<void>;
  fallbackBackendName: string;
  buildModelOptions: (backendName: string) => ComboboxOption[];
  routingBackendOptions: ComboboxOption[];
  roRoutingBackendOptions: ComboboxOption[];
  defaultBackendDraft: string;
  onDefaultBackendDraftChange: (next: string) => void;
  onCommitDefaultBackend: (rawNext: unknown) => Promise<void>;
  defaultBackendOptions: ComboboxOption[];
  routingError: string | null;
  modelsLoading: boolean;
  onRefreshModels: (backend: string) => void;
  persistedIdleTimeout: number;
  persistedHardTimeout: number;
  idleTimeoutDraft: string;
  onIdleTimeoutDraftChange: (value: string) => void;
  idleTimeoutError: string | null;
  onIdleTimeoutErrorChange: (value: string | null) => void;
  onCommitIdleTimeout: (raw: string) => Promise<void>;
  onApplyIdleTimeoutPreset: (sec: number) => Promise<void>;
  hardTimeoutDraft: string;
  onHardTimeoutDraftChange: (value: string) => void;
  hardTimeoutError: string | null;
  onHardTimeoutErrorChange: (value: string | null) => void;
  onCommitHardTimeout: (raw: string) => Promise<void>;
  onApplyHardTimeoutPreset: (sec: number) => Promise<void>;
  timeoutConflict: string | null;
  saving: boolean;
  maxConcurrentDraft: string;
  onMaxConcurrentDraftChange: (value: string) => void;
  maxConcurrentError: string | null;
  onMaxConcurrentErrorChange: (value: string | null) => void;
  onCommitMaxConcurrentJobs: (raw: string) => Promise<void>;
}

export function RoutingTimeoutsSection(props: RoutingTimeoutsSectionProps) {
  const {
    effectiveRouting,
    routingDraft,
    onRouteBackendDraftChange,
    onCommitRouteBackend,
    onRouteModelDraftChange,
    onCommitRouteModel,
    fallbackBackendName,
    buildModelOptions,
    routingBackendOptions,
    roRoutingBackendOptions,
    defaultBackendDraft,
    onDefaultBackendDraftChange,
    onCommitDefaultBackend,
    defaultBackendOptions,
    routingError,
    modelsLoading,
    onRefreshModels,
    persistedIdleTimeout,
    persistedHardTimeout,
    idleTimeoutDraft,
    onIdleTimeoutDraftChange,
    idleTimeoutError,
    onIdleTimeoutErrorChange,
    onCommitIdleTimeout,
    onApplyIdleTimeoutPreset,
    hardTimeoutDraft,
    onHardTimeoutDraftChange,
    hardTimeoutError,
    onHardTimeoutErrorChange,
    onCommitHardTimeout,
    onApplyHardTimeoutPreset,
    timeoutConflict,
    saving,
    maxConcurrentDraft,
    onMaxConcurrentDraftChange,
    maxConcurrentError,
    onMaxConcurrentErrorChange,
    onCommitMaxConcurrentJobs,
  } = props;

  return (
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
                onChange={(value) => onRouteBackendDraftChange(slot, value)}
                onCommit={(value) => void onCommitRouteBackend(slot, value)}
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
                  onChange={(value) => onRouteModelDraftChange(slot, value)}
                  onCommit={(value) => void onCommitRouteModel(slot, value)}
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
          onChange={onDefaultBackendDraftChange}
          onCommit={(value) => void onCommitDefaultBackend(value)}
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
                  onClick={() => void onApplyIdleTimeoutPreset(sec)}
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
                  onIdleTimeoutDraftChange(e.target.value);
                  if (idleTimeoutError) onIdleTimeoutErrorChange(null);
                }}
                onBlur={() => void onCommitIdleTimeout(idleTimeoutDraft)}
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
                  onClick={() => void onApplyHardTimeoutPreset(sec)}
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
                  onHardTimeoutDraftChange(e.target.value);
                  if (hardTimeoutError) onHardTimeoutErrorChange(null);
                }}
                onBlur={() => void onCommitHardTimeout(hardTimeoutDraft)}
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

      <div className="px-3.5 py-2.5">
        <div className="flex items-center justify-between gap-2">
          <div className="min-w-0">
            <div className="text-xs font-medium text-ink-primary">最大并发任务数</div>
            <div className="text-[10px] text-ink-subtle truncate">
              同时运行的后台任务上限（1–10，默认 3）
            </div>
          </div>
          <div className="flex items-center gap-1 shrink-0">
            <div className="optical-prism prism-focus-within rounded-opt-md w-[58px]">
              <input
                type="text"
                inputMode="numeric"
                pattern="[0-9]*"
                value={maxConcurrentDraft}
                onChange={(e) => {
                  onMaxConcurrentDraftChange(e.target.value);
                  if (maxConcurrentError) onMaxConcurrentErrorChange(null);
                }}
                onBlur={() => void onCommitMaxConcurrentJobs(maxConcurrentDraft)}
                onKeyDown={(e) => {
                  if (e.key === 'Enter') {
                    e.currentTarget.blur();
                  }
                }}
                aria-label="最大并发任务数"
                className="w-full rounded-opt-md bg-surface-2 px-2 py-1 text-[11px] font-mono optical-tabular text-right text-ink-primary focus:bg-surface-3 outline-none"
              />
            </div>
            <span className="text-[10px] font-mono text-ink-subtle">个</span>
          </div>
        </div>
        {maxConcurrentError ? (
          <div
            role="alert"
            className="mt-1.5 text-right text-[10px] text-status-danger leading-relaxed"
          >
            {maxConcurrentError}
          </div>
        ) : null}
      </div>
    </SectionBlock>
  );
}
