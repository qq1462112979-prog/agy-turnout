import { useEffect, useLayoutEffect, useRef, useState, type ReactNode } from 'react';

export interface OpticalCollapseProps {
  /** Whether the collapsible content is open (defaults to true for always-open height morphing across tabs/views). */
  open?: boolean;
  /** Optional key representing the active tab/filter/view; changing it triggers an Optical transition. */
  contentKey?: string | number;
  /** Add a subtle vertical optical lift (`translateY(8px -> 0)`) with fade when `contentKey` changes (ideal for view/page switches). */
  slide?: boolean;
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
 *   and `.optical-collapse-content` (`transition: opacity 0.24s, transform 0.26s`) in `optical-tokens.css`.
 * - Outer wrapper remains mounted at `0px` when closed so parent layout never jumps on unmount;
 *   never apply external `space-y-*` / `gap-*` directly above a collapsible sibling—place spacing
 *   inside the inner content (`pt-*`) so it collapses smoothly with height.
 * - `data-animate` is managed imperatively via ref (never hardcoded in JSX) so parent re-renders
 *   never cancel in-flight CSS height transitions.
 */
export function OpticalCollapse({
  open = true,
  contentKey,
  slide = false,
  keepMounted = false,
  allowOverflowWhenSettled = false,
  children,
  className = '',
  contentClassName = '',
}: OpticalCollapseProps) {
  const outerRef = useRef<HTMLDivElement | null>(null);
  const innerRef = useRef<HTMLDivElement | null>(null);
  const readyRef = useRef(false);
  const prevOpenRef = useRef(open);
  const openRef = useRef(open);
  const prevKeyRef = useRef(contentKey);
  const animatingOpenRef = useRef(false);
  const settleTimerRef = useRef<number | null>(null);

  const [keepChildrenMounted, setKeepChildrenMounted] = useState(open || keepMounted);

  openRef.current = open;
  const showChildren = open || keepMounted || keepChildrenMounted;

  const clearSettleTimer = () => {
    if (settleTimerRef.current !== null) {
      window.clearTimeout(settleTimerRef.current);
      settleTimerRef.current = null;
    }
  };

  const applyOverflow = (settledOpen: boolean) => {
    const outer = outerRef.current;
    if (!outer) return;
    outer.style.overflow = allowOverflowWhenSettled && settledOpen ? 'visible' : 'hidden';
  };

  useEffect(() => {
    if (open || keepMounted) {
      setKeepChildrenMounted(true);
    }
  }, [open, keepMounted]);

  // Measure & animate height strictly on mount and `open` transitions
  useLayoutEffect(() => {
    const outer = outerRef.current;
    const inner = innerRef.current;
    if (!outer) return;

    const reduced = prefersReducedMotion();

    // First paint: lock exact initial pixel height with zero animation
    if (!readyRef.current) {
      readyRef.current = true;
      prevOpenRef.current = open;
      outer.setAttribute('data-animate', 'false');
      if (open && inner) {
        const h = Math.ceil(inner.offsetHeight);
        outer.style.height = `${h}px`;
        inner.style.opacity = '1';
        inner.style.transform = '';
        applyOverflow(true);
      } else {
        outer.style.height = '0px';
        if (inner) {
          inner.style.opacity = '0';
          inner.style.transform = '';
        }
        applyOverflow(false);
      }
      const raf = window.requestAnimationFrame(() => {
        if (outerRef.current) {
          outerRef.current.setAttribute('data-animate', reduced ? 'false' : 'true');
        }
      });
      return () => window.cancelAnimationFrame(raf);
    }

    if (open === prevOpenRef.current) {
      return;
    }
    prevOpenRef.current = open;
    clearSettleTimer();

    if (open) {
      if (!inner) return;
      if (reduced) {
        animatingOpenRef.current = false;
        outer.setAttribute('data-animate', 'false');
        outer.style.height = `${Math.ceil(inner.offsetHeight)}px`;
        inner.style.opacity = '1';
        inner.style.transform = '';
        applyOverflow(true);
        return;
      }

      animatingOpenRef.current = true;
      applyOverflow(false);
      const currentH = outer.getBoundingClientRect().height;

      if (currentH <= 0.5) {
        // Commit 0px starting frame synchronously before transitioning to measured target
        outer.setAttribute('data-animate', 'false');
        outer.style.height = '0px';
        inner.style.opacity = '0';
        void outer.offsetHeight;

        const raf1 = window.requestAnimationFrame(() => {
          if (!outerRef.current || !innerRef.current || !openRef.current) return;
          const freshTarget = Math.ceil(innerRef.current.offsetHeight);
          outerRef.current.setAttribute('data-animate', 'true');
          outerRef.current.style.height = `${freshTarget}px`;
          innerRef.current.style.opacity = '1';

          settleTimerRef.current = window.setTimeout(() => {
            animatingOpenRef.current = false;
            if (openRef.current && outerRef.current && innerRef.current) {
              const settled = Math.ceil(innerRef.current.offsetHeight);
              outerRef.current.style.height = `${settled}px`;
              applyOverflow(true);
            }
          }, TRANSITION_MS);
        });
        return () => {
          window.cancelAnimationFrame(raf1);
          clearSettleTimer();
        };
      }

      // Interrupted mid-collapse: transition smoothly from current painted pixel height
      outer.setAttribute('data-animate', 'false');
      outer.style.height = `${Math.ceil(currentH)}px`;
      void outer.offsetHeight;
      outer.setAttribute('data-animate', 'true');
      outer.style.height = `${Math.ceil(inner.offsetHeight)}px`;
      inner.style.opacity = '1';
      settleTimerRef.current = window.setTimeout(() => {
        animatingOpenRef.current = false;
        if (openRef.current && outerRef.current && innerRef.current) {
          outerRef.current.style.height = `${Math.ceil(innerRef.current.offsetHeight)}px`;
          applyOverflow(true);
        }
      }, TRANSITION_MS);
      return () => clearSettleTimer();
    } else {
      animatingOpenRef.current = false;
      applyOverflow(false);
      if (reduced) {
        outer.setAttribute('data-animate', 'false');
        outer.style.height = '0px';
        if (inner) inner.style.opacity = '0';
        if (!keepMounted) setKeepChildrenMounted(false);
        return;
      }

      const currentH = Math.ceil(
        outer.getBoundingClientRect().height || (inner ? inner.offsetHeight : 0)
      );
      outer.setAttribute('data-animate', 'false');
      outer.style.height = `${currentH}px`;
      void outer.offsetHeight;

      const raf1 = window.requestAnimationFrame(() => {
        if (!outerRef.current || openRef.current) return;
        outerRef.current.setAttribute('data-animate', 'true');
        outerRef.current.style.height = '0px';
        if (innerRef.current) innerRef.current.style.opacity = '0';

        settleTimerRef.current = window.setTimeout(() => {
          if (!openRef.current && !keepMounted) {
            setKeepChildrenMounted(false);
          }
        }, TRANSITION_MS);
      });
      return () => {
        window.cancelAnimationFrame(raf1);
        clearSettleTimer();
      };
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open, keepMounted, allowOverflowWhenSettled]);

  // Continuously morph height via ResizeObserver whenever settled open content changes size
  useEffect(() => {
    if (!open || !showChildren) return;
    const outer = outerRef.current;
    const inner = innerRef.current;
    if (!outer || !inner || typeof ResizeObserver === 'undefined') return;

    const ro = new ResizeObserver(() => {
      if (!openRef.current || animatingOpenRef.current) return;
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
          if (openRef.current) applyOverflow(true);
        }, TRANSITION_MS);
      }
    });

    ro.observe(inner);
    return () => {
      ro.disconnect();
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open, showChildren, allowOverflowWhenSettled]);

  // Optical cross-fade (`0.55 -> 1`) or subtle view lift (`translateY(8px -> 0)`) on key switch
  useLayoutEffect(() => {
    if (contentKey === prevKeyRef.current) return;
    prevKeyRef.current = contentKey;
    const inner = innerRef.current;
    const outer = outerRef.current;
    if (!open || !inner) return;

    const reduced = prefersReducedMotion();
    if (outer && !animatingOpenRef.current) {
      const nextH = Math.ceil(inner.offsetHeight);
      outer.setAttribute('data-animate', reduced ? 'false' : 'true');
      outer.style.height = `${nextH}px`;
    }
    if (reduced) return;

    inner.style.transition = 'none';
    inner.style.opacity = slide ? '0' : '0.55';
    inner.style.transform = slide ? 'translate3d(0, 8px, 0)' : '';
    void inner.offsetHeight;
    inner.style.transition = '';
    inner.style.opacity = '1';
    inner.style.transform = slide ? 'translate3d(0, 0, 0)' : '';
  }, [contentKey, open, slide]);

  return (
    <div
      ref={outerRef}
      className={`optical-collapse ${className}`.trim()}
      aria-hidden={!open}
    >
      <div ref={innerRef} className={`optical-collapse-content w-full ${contentClassName}`.trim()}>
        {showChildren ? children : null}
      </div>
    </div>
  );
}
