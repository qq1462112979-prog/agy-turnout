'use client';

import { useCallback, useEffect, useState } from 'react';
import {
  getOpticalConfig,
  setOpticalConfig,
  subscribeOpticalConfig,
  type OpticalConfig,
  type ResolvedOpticalConfig,
} from '../core/optical-engine.js';
import { useOpticalContext } from './OpticalProvider.js';

const SSR_DEFAULT_CONFIG: ResolvedOpticalConfig = {
  theme: 'oled',
  prism: 'on',
  ambient: 'on',
  font: 'geist',
  reduced: false,
};

/**
 * Reactive hook for reading and updating the 4D optical configuration.
 * Works both inside `<OpticalProvider>` and standalone.
 */
export function useOpticalConfig() {
  const ctx = useOpticalContext();
  const [standaloneConfig, setStandaloneConfig] = useState<ResolvedOpticalConfig>(
    SSR_DEFAULT_CONFIG
  );

  useEffect(() => {
    if (ctx) return;
    setStandaloneConfig(getOpticalConfig());
    return subscribeOpticalConfig(setStandaloneConfig);
  }, [ctx]);

  const standaloneUpdate = useCallback((patch: OpticalConfig) => {
    return setOpticalConfig(patch);
  }, []);

  return {
    config: ctx ? ctx.config : standaloneConfig,
    updateConfig: ctx ? ctx.updateConfig : standaloneUpdate,
    refractionMode: ctx ? ctx.refractionMode : 'css-fallback',
  };
}

