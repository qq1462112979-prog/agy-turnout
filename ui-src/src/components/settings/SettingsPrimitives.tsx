import type { ReactNode } from 'react';
import { OpticalSegmentedControl, type OpticalTheme } from '../../optical/react/index';

export const FOCUSABLE_SELECTOR =
  'a[href], button:not([disabled]), input:not([disabled]):not([type="hidden"]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])';

export function getFocusableElements(root: HTMLElement): HTMLElement[] {
  return Array.from(root.querySelectorAll<HTMLElement>(FOCUSABLE_SELECTOR)).filter((el) => {
    if (el.hasAttribute('disabled')) return false;
    if (el.getAttribute('tabindex') === '-1') return false;
    if (el.getAttribute('aria-hidden') === 'true') return false;
    if (el.closest('[aria-hidden="true"]')) return false;
    const style = window.getComputedStyle(el);
    if (style.display === 'none' || style.visibility === 'hidden') return false;
    return true;
  });
}

export const THEME_OPTIONS: readonly { value: OpticalTheme; label: string }[] = [
  { value: 'oled', label: '纯黑' },
  { value: 'white', label: '极白' },
  { value: 'deep-cyan', label: '青蓝' },
  { value: 'eclipse-red', label: '绯红' },
];

export function SectionBlock(props: { eyebrow: string; right?: ReactNode; children: ReactNode }) {
  return (
    <section className="space-y-2">
      <div className="flex items-center justify-between gap-2 px-1">
        <div className="text-[11px] font-mono uppercase tracking-wider text-ink-subtle">
          {props.eyebrow}
        </div>
        {props.right}
      </div>
      <div className="rounded-opt-lg bg-surface-1 divide-y divide-divider">{props.children}</div>
    </section>
  );
}

export function SwitchRow(props: {
  label: string;
  hint?: string;
  checked: boolean;
  onChange: (next: boolean) => void;
}) {
  const { label, hint, checked, onChange } = props;
  return (
    <div className="flex items-center justify-between gap-3 px-3.5 py-3">
      <div className="min-w-0">
        <div className="text-xs font-medium text-ink-primary truncate">{label}</div>
        {hint ? <div className="text-[11px] text-ink-muted truncate mt-0.5">{hint}</div> : null}
      </div>
      <button
        type="button"
        role="switch"
        aria-checked={checked}
        aria-label={label}
        className="optical-switch shrink-0"
        onClick={() => onChange(!checked)}
      />
    </div>
  );
}

export function InlineSegmentedRow<T extends string>(props: {
  label: string;
  hint?: string;
  footerHint?: string;
  options: readonly { value: T; label: string }[];
  value: T;
  onChange: (next: T) => void;
}) {
  const { label, hint, footerHint, options, value, onChange } = props;
  return (
    <div className="px-3.5 py-2.5">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="min-w-0">
          <div className="text-xs font-medium text-ink-primary truncate" title={label}>
            {label}
          </div>
          {hint ? (
            <div className="text-[11px] text-ink-muted truncate mt-0.5" title={hint}>
              {hint}
            </div>
          ) : null}
        </div>
        <div className="shrink-0">
          <OpticalSegmentedControl options={options} value={value} onChange={onChange} ariaLabel={label} />
        </div>
      </div>
      {footerHint ? (
        <div className="mt-1.5 text-[11px] text-ink-muted leading-snug">
          {footerHint}
        </div>
      ) : null}
    </div>
  );
}
