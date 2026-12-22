'use client';

import { useEffect, useRef, type ReactNode } from 'react';
import {
  initOpticalScrollArea,
  type OpticalScrollController,
} from '../core/optical-engine.js';

export interface OpticalScrollAreaProps {
  children: ReactNode;
  className?: string;
  viewportClassName?: string;
  /** Optional same-color melt gradient matching the container's surface tone */
  meltSurface?: 'none' | 'surface-1' | 'surface-2';
  /** Active melt edges: bottom-only (default) or conditional top + bottom */
  meltEdges?: 'bottom' | 'both';
}

/**
 * Zero-layout-shift overlay floating scrollbar container for drawers, palettes, and code panels.
 */
export function OpticalScrollArea({
  children,
  className = '',
  viewportClassName = '',
  meltSurface = 'none',
  meltEdges = 'bottom',
}: OpticalScrollAreaProps) {
  const rootRef = useRef<HTMLDivElement | null>(null);
  const ctrlRef = useRef<OpticalScrollController | null>(null);

  useEffect(() => {
    const root = rootRef.current;
    if (!root) return;
    const ctrl = initOpticalScrollArea(root);
    ctrlRef.current = ctrl;
    return () => {
      ctrlRef.current = null;
      ctrl?.destroy();
    };
  }, []);

  // Sync melt overlay visibility when melt configuration changes after mount.
  useEffect(() => {
    ctrlRef.current?.update();
  }, [meltSurface, meltEdges]);

  const meltClass =
    meltSurface === 'surface-1'
      ? 'optical-melt-surface-1'
      : meltSurface === 'surface-2'
        ? 'optical-melt-surface-2'
        : '';

  return (
    <div
      ref={rootRef}
      className={`optical-scroll-root ${className}`.trim()}
      data-melt-edges={meltEdges}
    >
      <div className={`optical-scroll-viewport overflow-y-auto ${viewportClassName}`.trim()}>
        {children}
      </div>
      <div className="optical-scrollbar" aria-hidden="true">
        <div className="optical-scrollbar-thumb" />
      </div>
      {meltClass ? (
        <>
          <div className={`optical-scroll-melt ${meltClass}`} aria-hidden="true" />
          {meltEdges === 'both' ? (
            <div className={`optical-scroll-melt-top ${meltClass}`} aria-hidden="true" />
          ) : null}
        </>
      ) : null}
    </div>
  );
}

