'use client';

import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useState,
  type ReactNode,
} from 'react';
import {
  bindDelegatedPrismSpotlights,
  getOpticalConfig,
  initOpticalEngine,
  sanitizeOpticalConfig,
  setOpticalConfig,
  setViewportOverlayState,
  subscribeOpticalConfig,
  type OpticalConfig,
  type OpticalInitOptions,
  type ResolvedOpticalConfig,
} from '../core/optical-engine.js';

const SSR_DEFAULT_CONFIG: ResolvedOpticalConfig = {
  theme: 'oled',
  prism: 'on',
  ambient: 'on',
  font: 'geist',
  reduced: false,
};

export interface OpticalContextValue {
  config: ResolvedOpticalConfig;
  updateConfig: (patch: OpticalConfig) => ResolvedOpticalConfig;
  setOverlayOpen: (isOpen: boolean, viewportId?: string) => void;
  refractionMode: 'svg-refract' | 'css-fallback';
}

const OpticalContext = createContext<OpticalContextValue | null>(null);

export interface OpticalProviderProps extends OpticalInitOptions {
  children: ReactNode;
  /** Attach a single root-level delegated spotlight binder for all `.prism-hover` elements */
  enableDelegatedSpotlights?: boolean;
}

/**
 * Root client provider for React & Next.js App Router applications.
 * Pairs with `getOpticalInitScript()` inside `<head>` for zero-FOUC hydration.
 */
export function OpticalProvider({
  children,
  defaults,
  storageKey,
  injectSvgFilter = true,
  respectSystemReducedMotion = true,
  enableDelegatedSpotlights = true,
}: OpticalProviderProps) {
  const defaultTheme = defaults?.theme;
  const defaultPrism = defaults?.prism;
  const defaultAmbient = defaults?.ambient;
  const defaultFont = defaults?.font;
  const defaultReduced = defaults?.reduced;

  const stableDefaults = useMemo<OpticalConfig | undefined>(() => {
    const raw: OpticalConfig = {};
    if (defaultTheme !== undefined) raw.theme = defaultTheme;
    if (defaultPrism !== undefined) raw.prism = defaultPrism;
    if (defaultAmbient !== undefined) raw.ambient = defaultAmbient;
    if (defaultFont !== undefined) raw.font = defaultFont;
    if (defaultReduced !== undefined) raw.reduced = defaultReduced;
    return Object.keys(raw).length > 0 ? sanitizeOpticalConfig(raw) : undefined;
  }, [defaultTheme, defaultPrism, defaultAmbient, defaultFont, defaultReduced]);

  const [config, setConfig] = useState<ResolvedOpticalConfig>(() => ({
    ...SSR_DEFAULT_CONFIG,
    ...stableDefaults,
  }));
  const [refractionMode, setRefractionMode] = useState<'svg-refract' | 'css-fallback'>(
    'css-fallback'
  );

  useEffect(() => {
    const mode = initOpticalEngine({
      defaults: stableDefaults,
      storageKey,
      injectSvgFilter,
      respectSystemReducedMotion,
    });
    setRefractionMode(mode);
    setConfig(getOpticalConfig());

    const unsubConfig = subscribeOpticalConfig(setConfig);
    const unsubSpotlight = enableDelegatedSpotlights
      ? bindDelegatedPrismSpotlights()
      : () => {};

    return () => {
      unsubConfig();
      unsubSpotlight();
    };
  }, [
    stableDefaults,
    storageKey,
    injectSvgFilter,
    respectSystemReducedMotion,
    enableDelegatedSpotlights,
  ]);

  const updateConfig = useCallback(
    (patch: OpticalConfig) => setOpticalConfig(patch, storageKey ?? true),
    [storageKey]
  );

  const setOverlayOpen = useCallback((isOpen: boolean, viewportId?: string) => {
    setViewportOverlayState(isOpen, viewportId);
  }, []);

  const value = useMemo<OpticalContextValue>(
    () => ({ config, updateConfig, setOverlayOpen, refractionMode }),
    [config, updateConfig, setOverlayOpen, refractionMode]
  );

  return <OpticalContext.Provider value={value}>{children}</OpticalContext.Provider>;
}

export function useOpticalContext(): OpticalContextValue | null {
  return useContext(OpticalContext);
}

