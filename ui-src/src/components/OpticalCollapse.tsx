import { useEffect, useLayoutEffect, useRef, useState, type ReactNode } from 'react';

export interface OpticalCollapseProps {
  open: boolean;
  children: ReactNode;
  className?: string;
  contentClassName?: string;
}

function prefersReducedMotion(): boolean {
  if (typeof window === 'undefined') return true;
  if (document.documentElement.getAttribute('data-optical-reduced') === 'true') return true;
  return window.matchMedia?.('(prefers-reduced-motion: reduce)').matches ?? false;
}

/**
 * Smooth measured-height disclosure strictly backed by `.optical-collapse`
 * and `.optical-collapse-content` in `optical-tokens.css` (Zero-CLS).
 */
export function OpticalCollapse({
  open,
  children,
  className = '',
  contentClassName = '',
}: OpticalCollapseProps) {
  const innerRef = useRef<HTMLDivElement | null>(null);
  const [rendered, setRendered] = useState(open);
  const [height, setHeight] = useState<string>(open ? 'auto' : '0px');
  const [visible, setVisible] = useState(open);
  const [animate, setAnimate] = useState(false);
  const firstMountRef = useRef(true);

  useEffect(() => {
    if (open) {
      setRendered(true);
    }
  }, [open]);

  useLayoutEffect(() => {
    if (firstMountRef.current) {
      firstMountRef.current = false;
      setHeight(open ? 'auto' : '0px');
      setVisible(open);
      setAnimate(false);
      return;
    }

    const reduced = prefersReducedMotion();
    const el = innerRef.current;

    if (reduced) {
      setAnimate(false);
      setHeight(open ? 'auto' : '0px');
      setVisible(open);
      if (!open) setRendered(false);
      return;
    }

    let raf1 = 0;
    let raf2 = 0;
    let timer = 0;

    if (open) {
      if (!el) return;
      setAnimate(false);
      setHeight('0px');
      setVisible(false);
      raf1 = window.requestAnimationFrame(() => {
        const target = el.scrollHeight;
        setAnimate(true);
        setHeight(`${target}px`);
        setVisible(true);
        timer = window.setTimeout(() => {
          setHeight('auto');
        }, 360);
      });
    } else {
      if (!el) {
        setHeight('0px');
        setVisible(false);
        setRendered(false);
        return;
      }
      const current = el.scrollHeight;
      setAnimate(false);
      setHeight(`${current}px`);
      raf1 = window.requestAnimationFrame(() => {
        raf2 = window.requestAnimationFrame(() => {
          setAnimate(true);
          setHeight('0px');
          setVisible(false);
          timer = window.setTimeout(() => {
            setRendered(false);
          }, 360);
        });
      });
    }

    return () => {
      if (raf1) window.cancelAnimationFrame(raf1);
      if (raf2) window.cancelAnimationFrame(raf2);
      if (timer) window.clearTimeout(timer);
    };
  }, [open, rendered]);

  if (!rendered && !open) {
    return null;
  }

  return (
    <div
      className={`optical-collapse ${className}`}
      data-animate={animate ? 'true' : 'false'}
      style={{ height }}
      aria-hidden={!open}
    >
      <div
        ref={innerRef}
        className={`optical-collapse-content ${contentClassName}`}
        style={{ opacity: visible ? 1 : 0 }}
      >
        {children}
      </div>
    </div>
  );
}
