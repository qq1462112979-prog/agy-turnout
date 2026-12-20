'use client';

import { useEffect, useRef, type RefObject } from 'react';
import { bindPrismSpotlight, resetPrismSpotlight } from '../core/optical-engine.js';

/**
 * Attaches an isolated rAF-throttled 1px spotlight binder to a specific element ref.
 * Note: Not required if `<OpticalProvider enableDelegatedSpotlights />` is mounted.
 */
export function usePrismSpotlight<T extends HTMLElement = HTMLDivElement>(
  active = true
): RefObject<T | null> {
  const ref = useRef<T | null>(null);

  useEffect(() => {
    const el = ref.current;
    if (!el || !active) {
      resetPrismSpotlight(el);
      return;
    }
    return bindPrismSpotlight(el);
  }, [active]);

  return ref;
}

