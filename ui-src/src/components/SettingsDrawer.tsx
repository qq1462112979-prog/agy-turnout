import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { OpticalScrollArea } from '../optical/react/index';
import { useOpticalContext } from '../optical/react/OpticalProvider';
import type {
  AdapterOptionSpec,
  AdapterUiSchema,
  ApplyPolicy,
  BackendSummary,
  DispatchMode,
  LimitsConfig,
  RoutingConfig,
  SaveSettingsArgs,
  SecretSlot,
  SecretSpec,
  SecretStatusItem,
  SetModesPayload,
} from '../types';
import type { ComboboxOption } from './OpticalCombobox';
import { getFocusableElements } from './settings/SettingsPrimitives';
import { BackendsCredentialsSection } from './settings/BackendsCredentialsSection';
import { ExecutionPolicySection } from './settings/ExecutionPolicySection';
import { RoutingTimeoutsSection } from './settings/RoutingTimeoutsSection';
import { AppearanceSection } from './settings/AppearanceSection';
import {
  DEFAULT_MAX_CONCURRENT_JOBS,
  MAX_MAX_CONCURRENT_JOBS,
  MIN_MAX_CONCURRENT_JOBS,
  cloneRouting,
  errorMessage,
  normalizeRouteTarget,
  routingEqual,
  sanitizeAdapterSchema,
  sanitizeBackends,
  sanitizeModelChoicesMap,
  sanitizeSecretSlots,
  sanitizeSecretsMap,
  timeoutConflictMessage,
} from '../settings/normalize';

export interface SettingsDrawerProps {
  open: boolean;
  onClose: () => void;
  defaultBackend: string;
  routing?: RoutingConfig;
  limits?: LimitsConfig;
  dispatchMode?: DispatchMode;
  applyPolicy?: ApplyPolicy;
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
  onSetModes: (params: SetModesPayload) => void | Promise<void>;
}

export function SettingsDrawer(props: SettingsDrawerProps) {
  const {
    open,
    onClose,
    defaultBackend: rawDefaultBackend,
    routing,
    limits,
    dispatchMode = 'auto',
    applyPolicy = 'review',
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

  const persistedIdleTimeout =
    typeof limits?.idle_timeout_sec === 'number' && Number.isFinite(limits.idle_timeout_sec)
      ? limits.idle_timeout_sec
      : 300;
  const persistedHardTimeout =
    typeof limits?.default_timeout_sec === 'number' && Number.isFinite(limits.default_timeout_sec)
      ? limits.default_timeout_sec
      : 0;
  const persistedMaxConcurrentJobs =
    typeof limits?.max_concurrent_jobs === 'number' &&
    Number.isFinite(limits.max_concurrent_jobs) &&
    limits.max_concurrent_jobs >= MIN_MAX_CONCURRENT_JOBS &&
    limits.max_concurrent_jobs <= MAX_MAX_CONCURRENT_JOBS
      ? Math.round(limits.max_concurrent_jobs)
      : DEFAULT_MAX_CONCURRENT_JOBS;
  const [idleTimeoutDraft, setIdleTimeoutDraft] = useState<string>(String(persistedIdleTimeout));
  const [hardTimeoutDraft, setHardTimeoutDraft] = useState<string>(String(persistedHardTimeout));
  const [idleTimeoutError, setIdleTimeoutError] = useState<string | null>(null);
  const [hardTimeoutError, setHardTimeoutError] = useState<string | null>(null);
  const [maxConcurrentDraft, setMaxConcurrentDraft] = useState<string>(
    String(persistedMaxConcurrentJobs),
  );
  const [maxConcurrentError, setMaxConcurrentError] = useState<string | null>(null);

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
    setMaxConcurrentDraft(String(persistedMaxConcurrentJobs));
    setMaxConcurrentError(null);
  }, [persistedMaxConcurrentJobs]);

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

  const commitMaxConcurrentJobs = async (raw: string) => {
    const trimmed = typeof raw === 'string' ? raw.trim() : '';
    if (!/^\d+$/.test(trimmed)) {
      setMaxConcurrentDraft(String(persistedMaxConcurrentJobs));
      setMaxConcurrentError('最大并发任务数需为 1–10 的整数');
      return;
    }
    const parsed = Number(trimmed);
    if (
      !Number.isSafeInteger(parsed) ||
      parsed < MIN_MAX_CONCURRENT_JOBS ||
      parsed > MAX_MAX_CONCURRENT_JOBS
    ) {
      setMaxConcurrentDraft(String(persistedMaxConcurrentJobs));
      setMaxConcurrentError('最大并发任务数需为 1–10 的整数');
      return;
    }
    setMaxConcurrentDraft(String(parsed));
    setMaxConcurrentError(null);
    if (parsed === persistedMaxConcurrentJobs) return;
    try {
      await onSaveSettings({ limits: { max_concurrent_jobs: parsed } });
    } catch (err) {
      setMaxConcurrentDraft(String(persistedMaxConcurrentJobs));
      setMaxConcurrentError(`保存最大并发任务数失败：${errorMessage(err)}`);
    }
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

  const handleSelectBackend = (name: string) => {
    setActiveBackend(name);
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
  };

  const handleToggleAddSecret = () => {
    if (!addingSecret) {
      setNewSecretKey(missingRequiredSpec?.key ?? backendSecrets[0]?.key ?? '');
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
  };

  const handleToggleEditSlot = (slot: SecretSlot) => {
    if (editingSlotId === slot.id) {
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
  };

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
          <BackendsCredentialsSection
            backends={backends}
            activeBackend={activeBackend}
            onSelectBackend={handleSelectBackend}
            backendRailRef={backendRailRef}
            onBackendWheel={handleBackendWheel}
            modelsLoading={modelsLoading}
            onRefreshModels={onRefreshModels}
            backend={backend}
            activeSchema={activeSchema}
            schemaOptions={schemaOptions}
            optionDraft={optionDraft}
            onOptionChange={handleOptionChange}
            enabled={enabled}
            onEnabledChange={setEnabled}
            defaultModel={defaultModel}
            onDefaultModelChange={setDefaultModel}
            modelComboboxOptions={modelComboboxOptions}
            supportsSecretSlots={supportsSecretSlots}
            scopedSlots={scopedSlots}
            secrets={secrets}
            backendSecrets={backendSecrets}
            secretKeyOptions={secretKeyOptions}
            missingRequiredSpec={missingRequiredSpec}
            osEnvDetectedKeys={osEnvDetectedKeys}
            addingSecret={addingSecret}
            onToggleAddSecret={handleToggleAddSecret}
            newSecretKey={newSecretKey}
            onNewSecretKeyChange={setNewSecretKey}
            newSecretLabel={newSecretLabel}
            onNewSecretLabelChange={setNewSecretLabel}
            newSecretValue={newSecretValue}
            onNewSecretValueChange={setNewSecretValue}
            editingSlotId={editingSlotId}
            onToggleEditSlot={handleToggleEditSlot}
            editSlotValue={editSlotValue}
            onEditSlotValueChange={setEditSlotValue}
            editSlotLabel={editSlotLabel}
            onEditSlotLabelChange={setEditSlotLabel}
            busySecretId={busySecretId}
            secretError={secretError}
            saving={saving}
            onAddSecretSlot={handleAddSecretSlot}
            onUpdateSecretSlot={handleUpdateSecretSlot}
            onActivateSecretSlot={handleActivateSecretSlot}
            onDeleteSecretSlot={handleDeleteSecretSlot}
            activeEditingSlot={activeEditingSlot}
            renderedEditingSlot={renderedEditingSlot}
            canSubmitEditSlot={canSubmitEditSlot}
            backendError={backendError}
            onSaveBackend={handleSaveBackend}
          />

          <ExecutionPolicySection
            dispatchMode={dispatchMode}
            applyPolicy={applyPolicy}
            onSetModes={onSetModes}
          />

          <RoutingTimeoutsSection
            effectiveRouting={effectiveRouting}
            routingDraft={routingDraft}
            onRouteBackendDraftChange={handleRouteBackendDraftChange}
            onCommitRouteBackend={commitRouteBackend}
            onRouteModelDraftChange={handleRouteModelDraftChange}
            onCommitRouteModel={commitRouteModel}
            fallbackBackendName={fallbackBackendName}
            buildModelOptions={buildModelOptions}
            routingBackendOptions={routingBackendOptions}
            roRoutingBackendOptions={roRoutingBackendOptions}
            defaultBackendDraft={defaultBackendDraft}
            onDefaultBackendDraftChange={handleDefaultBackendDraftChange}
            onCommitDefaultBackend={commitDefaultBackend}
            defaultBackendOptions={defaultBackendOptions}
            routingError={routingError}
            modelsLoading={modelsLoading}
            onRefreshModels={onRefreshModels}
            persistedIdleTimeout={persistedIdleTimeout}
            persistedHardTimeout={persistedHardTimeout}
            idleTimeoutDraft={idleTimeoutDraft}
            onIdleTimeoutDraftChange={setIdleTimeoutDraft}
            idleTimeoutError={idleTimeoutError}
            onIdleTimeoutErrorChange={setIdleTimeoutError}
            onCommitIdleTimeout={commitIdleTimeout}
            onApplyIdleTimeoutPreset={applyIdleTimeoutPreset}
            hardTimeoutDraft={hardTimeoutDraft}
            onHardTimeoutDraftChange={setHardTimeoutDraft}
            hardTimeoutError={hardTimeoutError}
            onHardTimeoutErrorChange={setHardTimeoutError}
            onCommitHardTimeout={commitHardTimeout}
            onApplyHardTimeoutPreset={applyHardTimeoutPreset}
            timeoutConflict={timeoutConflict}
            saving={saving}
            maxConcurrentDraft={maxConcurrentDraft}
            onMaxConcurrentDraftChange={setMaxConcurrentDraft}
            maxConcurrentError={maxConcurrentError}
            onMaxConcurrentErrorChange={setMaxConcurrentError}
            onCommitMaxConcurrentJobs={commitMaxConcurrentJobs}
          />

          <AppearanceSection />
        </OpticalScrollArea>
      </aside>
    </>
  );
}
