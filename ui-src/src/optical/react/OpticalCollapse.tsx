import { useEffect, useLayoutEffect, useRef, useState, type ReactNode } from 'react';

export interface OpticalCollapseProps {
  /** Whether the collapsible content is open (defaults to true for always-open height morphing across tabs/filters). */
  open?: boolean;
  /** Optional key representing the active tab/filter view; changing it triggers a subtle Optical cross-fade (`0.55 -> 1`). */
  contentKey?: string | number;
  /** Keep children mounted even when collapsed (prevents unmount/remount flicker for stateful content). */
  keepMounted?: boolean;
  /** Allow `overflow: visible` once height transition settles (useful when children render floating popovers/comboboxes). */
  allowOverflowWhenSettled?: boolean;
  children: ReactNode;
  className?: string;
  contentClassName?: string;
}

function prefersReducedMotion(): boolean {
  if (typeof window === 'undefined') return true;
  if (document.documentElement.getAttribute('data-optical-reduced') === 'true') return true;
  return window.matchMedia?.('(prefers-reduced-motion: reduce)').matches ?? false;
}

const TRANSITION_MS = 350;

/**
 * Optical Lens Zero-CLS Measured-Height Disclosure & Dynamic-Height Morph Container.
 *
 * - Strictly backed by `.optical-collapse` (`transition: height 0.34s var(--opt-ease)`)
 *   and `.optical-collapse-content` (`transition: opacity 0.16s ease`) in `optical-tokens.css`.
 * - Inner content always lays out at full container width (`w-full`, zero transform scaling)
 *   so text and child layouts never reflow or overshoot mid-animation.
 * - Uses `ResizeObserver` while open so tab/filter/backend switches morph smoothly between
 *   different pixel heights without sudden snapping to `auto`.
 */
export function OpticalCollapse({
  open = true,
  contentKey,
  keepMounted = false,
  allowOverflowWhenSettled = false,
  children,
  className = '',
  contentClassName = '',
}: OpticalCollapseProps) {
  const outerRef = useRef<HTMLDivElement | null>(null);
  const innerRef = useRef<HTMLDivElement | null>(null);
  const readyRef = useRef(false);
  const openRef = useRef(open);
  const prevKeyRef = useRef(contentKey);
  const settleTimerRef = useRef<number | null>(null);

  const [mounted, setMounted] = useState(open || keepMounted);

  openRef.current = open;

  const clearSettleTimer = () => {
    if (settleTimerRef.current !== null) {
      window.clearTimeout(settleTimerRef.current);
      settleTimerRef.current = null;
    }
  };

  const applyOverflow = (settledOpen: boolean) => {
    const outer = outerRef.current;
    if (!outer) return;
    if (allowOverflowWhenSettled && settledOpen) {
      outer.style.overflow = 'visible';
    } else {
      outer.style.overflow = 'hidden';
    }
  };

  // Mount immediately before layout measurement when opening
  useEffect(() => {
    if (open || keepMounted) {
      setMounted(true);
    }
  }, [open, keepMounted]);

  // Measure & transition on open/close changes
  useLayoutEffect(() => {
    const outer = outerRef.current;
    const inner = innerRef.current;
    if (!outer) return;

    clearSettleTimer();
    const reduced = prefersReducedMotion();

    // First paint: lock exact initial pixel height with zero animation
    if (!readyRef.current) {
      readyRef.current = true;
      outer.setAttribute('data-animate', 'false');
      if (open && inner) {
        const h = Math.ceil(inner.offsetHeight);
        outer.style.height = `${h}px`;
        inner.style.opacity = '1';
        applyOverflow(true);
      } else {
        outer.style.height = '0px';
        if (inner) inner.style.opacity = '0';
        applyOverflow(false);
      }
      const raf = window.requestAnimationFrame(() => {
        if (outerRef.current) {
          outerRef.current.setAttribute('data-animate', reduced ? 'false' : 'true');
        }
      });
      return () => window.cancelAnimationFrame(raf);
    }

    if (open) {
      if (!inner) return;
      const target = Math.ceil(inner.offsetHeight);
      if (reduced) {
        outer.setAttribute('data-animate', 'false');
        outer.style.height = `${target}px`;
        inner.style.opacity = '1';
        applyOverflow(true);
        return;
      }
      applyOverflow(false);
      // If outer was unmounted/closed at 0px, ensure browser paints 0px before transitioning to target
      const currentH = outer.getBoundingClientRect().height;
      if (currentH <= 0.5) {
        outer.setAttribute('data-animate', 'false');
        outer.style.height = '0px';
        inner.style.opacity = '0';
        let raf2 = 0;
        const raf1 = window.requestAnimationFrame(() => {
          const freshTarget = Math.ceil(inner.offsetHeight);
          outer.setAttribute('data-animate', 'true');
          outer.style.height = `${freshTarget}px`;
          raf2 = window.requestAnimationFrame(() => {
            inner.style.opacity = '1';
          });
          settleTimerRef.current = window.setTimeout(() => {
            applyOverflow(true);
          }, TRANSITION_MS);
        });
        return () => {
          window.cancelAnimationFrame(raf1);
          if (raf2) window.cancelAnimationFrame(raf2);
          clearSettleTimer();
        };
      }
      outer.setAttribute('data-animate', 'true');
      outer.style.height = `${target}px`;
      inner.style.opacity = '1';
      settleTimerRef.current = window.setTimeout(() => {
        applyOverflow(true);
      }, TRANSITION_MS);
      return () => clearSettleTimer();
    } else {
      applyOverflow(false);
      if (reduced) {
        outer.setAttribute('data-animate', 'false');
        outer.style.height = '0px';
        if (inner) inner.style.opacity = '0';
        if (!keepMounted) setMounted(false);
        return;
      }
      const currentH = inner ? Math.ceil(inner.offsetHeight) : Math.ceil(outer.getBoundingClientRect().height);
      outer.setAttribute('data-animate', 'false');
      outer.style.height = `${currentH}px`;
      let raf2 = 0;
      const raf1 = window.requestAnimationFrame(() => {
        raf2 = window.requestAnimationFrame(() => {
          outer.setAttribute('data-animate', 'true');
          outer.style.height = '0px';
          if (inner) inner.style.opacity = '0';
          settleTimerRef.current = window.setTimeout(() => {
            if (!openRef.current && !keepMounted) {
              setMounted(false);
            }
          }, TRANSITION_MS);
        });
      });
      return () => {
        window.cancelAnimationFrame(raf1);
        if (raf2) window.cancelAnimationFrame(raf2);
        clearSettleTimer();
      };
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open, mounted, keepMounted, allowOverflowWhenSettled]);

  // Continuously morph height via ResizeObserver whenever open content changes size (tab/filter/async updates)
  useEffect(() => {
    if (!open || !mounted) return;
    const outer = outerRef.current;
    const inner = innerRef.current;
    if (!outer || !inner || typeof ResizeObserver === 'undefined') return;

    const ro = new ResizeObserver(() => {
      if (!openRef.current) return;
      const next = Math.ceil(inner.offsetHeight);
      const currentStyleH = Number.parseFloat(outer.style.height || '0');
      if (Math.abs(next - currentStyleH) < 1) return;

      const reduced = prefersReducedMotion();
      clearSettleTimer();
      applyOverflow(false);
      outer.setAttribute('data-animate', reduced ? 'false' : 'true');
      outer.style.height = `${next}px`;
      if (reduced) {
        applyOverflow(true);
      } else {
        settleTimerRef.current = window.setTimeout(() => {
          applyOverflow(true);
        }, TRANSITION_MS);
      }
    });

    ro.observe(inner);
    return () => {
      ro.disconnect();
      clearSettleTimer();
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open, mounted, allowOverflowWhenSettled]);

  // Subtle Optical cross-fade (`0.55 -> 1`) on tab/filter key switch (mirrors component-kit.ts)
  useLayoutEffect(() => {
    if (contentKey === prevKeyRef.current) return;
    prevKeyRef.current = contentKey;
    const inner = innerRef.current;
    if (!open || !inner || prefersReducedMotion()) return;
    inner.style.opacity = '0.55';
    const raf = window.requestAnimationFrame(() => {
      if (innerRef.current && openRef.current) {
        innerRef.current.style.opacity = '1';
      }
    });
    return () => window.cancelAnimationFrame(raf);
  }, [contentKey, open]);

  if (!mounted && !open) {
    return null;
  }

  return (
    <div
      ref={outerRef}
      className={`optical-collapse ${className}`}
      data-animate="false"
      aria-hidden={!open}
    >
      <div ref={innerRef} className={`optical-collapse-content w-full ${contentClassName}`}>
        {children}
      </div>
    </div>
  );
}
