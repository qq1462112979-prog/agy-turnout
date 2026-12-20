'use client';

import { useEffect, useRef } from 'react';
import { initOpticalSegmentedControl } from '../core/optical-engine.js';

export interface OpticalSegmentedOption<T extends string> {
  value: T;
  label: string;
}

export interface OpticalSegmentedControlProps<T extends string> {
  options: readonly OpticalSegmentedOption<T>[];
  value: T;
  onChange: (value: T) => void;
  ariaLabel: string;
  className?: string;
  tabClassName?: string;
}

/**
 * Declarative gliding pill segmented control with smooth horizontal indicator animation
 * and ARIA ArrowLeft/ArrowRight keyboard navigation.
 */
export function OpticalSegmentedControl<T extends string>({
  options,
  value,
  onChange,
  ariaLabel,
  className = '',
  tabClassName = '',
}: OpticalSegmentedControlProps<T>) {
  const groupRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    const el = groupRef.current;
    if (!el) return;
    const ctrl = initOpticalSegmentedControl(el);
    return () => {
      ctrl?.destroy();
    };
  }, []);

  return (
    <div
      ref={groupRef}
      role="radiogroup"
      aria-label={ariaLabel}
      className={`optical-seg-group ${className}`.trim()}
    >
      <span className="optical-seg-indicator" aria-hidden="true" />
      {options.map((opt) => {
        const active = opt.value === value;
        return (
          <button
            key={opt.value}
            type="button"
            role="radio"
            aria-checked={active}
            tabIndex={active ? 0 : -1}
            onClick={() => onChange(opt.value)}
            className={`optical-seg-tab px-2.5 py-1 text-xs font-medium whitespace-nowrap cursor-pointer ${tabClassName}`.trim()}
          >
            {opt.label}
          </button>
        );
      })}
    </div>
  );
}

