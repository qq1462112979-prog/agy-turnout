'use client';

import {
  useCallback,
  useEffect,
  useId,
  useLayoutEffect,
  useRef,
  useState,
  type CSSProperties,
  type FocusEvent as ReactFocusEvent,
  type KeyboardEvent as ReactKeyboardEvent,
} from 'react';
import { createPortal } from 'react-dom';

export interface OpticalSelectOption<T extends string = string> {
  value: T;
  label: string;
  disabled?: boolean;
}

export interface OpticalSelectProps<T extends string = string> {
  options: readonly OpticalSelectOption<T>[];
  value: T | '';
  onChange: (value: T) => void;
  ariaLabel: string;
  placeholder?: string;
  disabled?: boolean;
  mono?: boolean;
  /** `field` uses rounded-opt-md + optical prism hover; `pill` uses a compact rounded-full button without prism. */
  variant?: 'field' | 'pill';
  size?: 'xs' | 'sm' | 'md';
  /** `right` aligns the menu to the trigger's right edge while clamping inside the viewport. */
  align?: 'left' | 'right';
  minMenuWidth?: number;
  className?: string;
  triggerClassName?: string;
}

interface MenuPosition {
  top: number;
  left: number;
  width: number;
  maxHeight: number;
  placement: 'top' | 'bottom';
}

const VIEWPORT_MARGIN = 8;
const TRIGGER_GAP = 6;

/**
 * Anchored floating combobox / listbox select backed by `.optical-popover`.
 *
 * - Renders the menu in a `document.body` portal with fixed positioning measured from
 *   `triggerRef.getBoundingClientRect()` in `useLayoutEffect`; coordinates never transition
 *   (`top/left/width` are applied instantly) so menus never fly in from `(0, 0)`.
 * - `data-open` is gated on a measured position (`open && menuPos !== null`), and the last
 *   measured `menuPos` is preserved on close so the fade-out finishes in place.
 * - Repositions on resize, capture-phase scroll, capture-phase transitionend, and
 *   `ResizeObserver` for both trigger and menu.
 */
export function OpticalSelect<T extends string = string>({
  options,
  value,
  onChange,
  ariaLabel,
  placeholder = 'Select…',
  disabled = false,
  mono = false,
  variant = 'field',
  size = 'sm',
  align = 'left',
  minMenuWidth,
  className = '',
  triggerClassName = '',
}: OpticalSelectProps<T>) {
  const listboxId = `optical-select-${useId().replace(/:/g, '')}`;
  const triggerRef = useRef<HTMLButtonElement | null>(null);
  const menuRef = useRef<HTMLDivElement | null>(null);
  const optionRefs = useRef<Array<HTMLDivElement | null>>([]);

  const [open, setOpen] = useState(false);
  const [menuPos, setMenuPos] = useState<MenuPosition | null>(null);
  const [activeIndex, setActiveIndex] = useState(-1);

  const isMenuVisible = open && menuPos !== null;
  const selectedOption = options.find((opt) => opt.value === value);

  const findNextEnabled = useCallback(
    (from: number, step: 1 | -1): number => {
      const len = options.length;
      if (len === 0) return -1;
      let idx = from;
      for (let attempts = 0; attempts < len; attempts += 1) {
        if (idx < 0) idx = len - 1;
        if (idx >= len) idx = 0;
        const option = options[idx];
        if (option && !option.disabled) return idx;
        idx += step;
      }
      return -1;
    },
    [options]
  );

  const updatePosition = useCallback(() => {
    const trigger = triggerRef.current;
    if (!trigger) return;
    const rect = trigger.getBoundingClientRect();
    const vw = window.innerWidth || document.documentElement.clientWidth || 1024;
    const vh = window.innerHeight || document.documentElement.clientHeight || 768;
    const menu = menuRef.current;

    const fallbackHeight = Math.min(Math.max(options.length, 1), 8) * 30 + 12;
    const naturalHeight = menu
      ? Math.max(menu.scrollHeight, menu.offsetHeight) || fallbackHeight
      : fallbackHeight;
    const desiredWidth = Math.max(rect.width, minMenuWidth ?? 0);
    const width = Math.min(desiredWidth, Math.max(120, vw - VIEWPORT_MARGIN * 2));

    let left = align === 'right' ? rect.right - width : rect.left;
    left = Math.min(
      Math.max(left, VIEWPORT_MARGIN),
      Math.max(VIEWPORT_MARGIN, vw - width - VIEWPORT_MARGIN)
    );

    const spaceBelow = vh - rect.bottom - TRIGGER_GAP - VIEWPORT_MARGIN;
    const spaceAbove = rect.top - TRIGGER_GAP - VIEWPORT_MARGIN;
    const fitsBelow = naturalHeight <= spaceBelow;
    const fitsAbove = naturalHeight <= spaceAbove;
    const placement: 'top' | 'bottom' =
      fitsBelow || (!fitsAbove && spaceBelow >= spaceAbove) ? 'bottom' : 'top';

    const available = placement === 'bottom' ? spaceBelow : spaceAbove;
    const maxHeight = Math.max(48, Math.min(naturalHeight, Math.floor(available)));
    const visibleHeight = Math.min(naturalHeight, maxHeight);

    let top =
      placement === 'bottom' ? rect.bottom + TRIGGER_GAP : rect.top - TRIGGER_GAP - visibleHeight;
    top = Math.min(
      Math.max(top, VIEWPORT_MARGIN),
      Math.max(VIEWPORT_MARGIN, vh - visibleHeight - VIEWPORT_MARGIN)
    );

    const next: MenuPosition = {
      top: Math.round(top),
      left: Math.round(left),
      width: Math.round(width),
      maxHeight: Math.round(maxHeight),
      placement,
    };

    setMenuPos((prev) => {
      if (
        prev &&
        prev.top === next.top &&
        prev.left === next.left &&
        prev.width === next.width &&
        prev.maxHeight === next.maxHeight &&
        prev.placement === next.placement
      ) {
        return prev;
      }
      return next;
    });
  }, [align, minMenuWidth, options.length]);

  const openMenu = useCallback(() => {
    if (disabled) return;
    const selectedIndex = options.findIndex((opt) => opt.value === value);
    if (selectedIndex >= 0 && !options[selectedIndex]?.disabled) {
      setActiveIndex(selectedIndex);
    } else {
      setActiveIndex(findNextEnabled(Math.max(selectedIndex + 1, 0), 1));
    }
    setOpen(true);
  }, [disabled, findNextEnabled, options, value]);

  const closeMenu = useCallback((restoreFocus = false) => {
    setOpen(false);
    if (restoreFocus) triggerRef.current?.focus();
  }, []);

  const selectOption = useCallback(
    (option: OpticalSelectOption<T> | undefined) => {
      if (!option || option.disabled) return;
      onChange(option.value);
      setOpen(false);
      triggerRef.current?.focus();
    },
    [onChange]
  );

  // Close automatically when the trigger becomes disabled.
  useEffect(() => {
    if (disabled && open) setOpen(false);
  }, [disabled, open]);

  // Measure, clamp, and track anchor geometry while open. Coordinates are preserved on close.
  useLayoutEffect(() => {
    if (!open) return;
    updatePosition();

    const trigger = triggerRef.current;
    const menu = menuRef.current;
    let raf = 0;
    const schedule = () => {
      if (raf) return;
      raf = window.requestAnimationFrame(() => {
        raf = 0;
        updatePosition();
      });
    };

    window.addEventListener('resize', schedule);
    window.addEventListener('scroll', schedule, true);
    document.addEventListener('transitionend', schedule, true);

    let ro: ResizeObserver | null = null;
    if (typeof ResizeObserver !== 'undefined') {
      ro = new ResizeObserver(schedule);
      if (trigger) ro.observe(trigger);
      if (menu) ro.observe(menu);
    }

    return () => {
      if (raf) window.cancelAnimationFrame(raf);
      window.removeEventListener('resize', schedule);
      window.removeEventListener('scroll', schedule, true);
      document.removeEventListener('transitionend', schedule, true);
      ro?.disconnect();
    };
  }, [open, updatePosition]);

  // Keep hidden portal content out of the tab order & accessibility tree.
  useEffect(() => {
    const el = menuRef.current;
    if (!el) return;
    el.inert = !isMenuVisible;
  }, [isMenuVisible]);

  // Close on outside pointer down.
  useEffect(() => {
    if (!open) return;
    const handleMouseDown = (event: MouseEvent) => {
      const target = event.target as Node | null;
      if (!target) return;
      if (triggerRef.current?.contains(target) || menuRef.current?.contains(target)) return;
      setOpen(false);
    };
    document.addEventListener('mousedown', handleMouseDown, true);
    return () => document.removeEventListener('mousedown', handleMouseDown, true);
  }, [open]);

  // Escape closes the popover only and stops propagation so enclosing drawers/dialogs stay open.
  useEffect(() => {
    if (!open) return;
    const handleKeyDown = (event: globalThis.KeyboardEvent) => {
      if (event.key !== 'Escape') return;
      event.preventDefault();
      event.stopPropagation();
      closeMenu(true);
    };
    document.addEventListener('keydown', handleKeyDown, true);
    return () => document.removeEventListener('keydown', handleKeyDown, true);
  }, [open, closeMenu]);

  // Keep keyboard-highlighted option scrolled into view.
  useEffect(() => {
    if (!isMenuVisible || activeIndex < 0) return;
    const el = optionRefs.current[activeIndex];
    el?.scrollIntoView?.({ block: 'nearest' });
  }, [activeIndex, isMenuVisible]);

  const handleTriggerKeyDown = (event: ReactKeyboardEvent<HTMLButtonElement>) => {
    if (disabled) return;
    switch (event.key) {
      case 'ArrowDown':
        event.preventDefault();
        if (!open) openMenu();
        else setActiveIndex(findNextEnabled(activeIndex + 1, 1));
        break;
      case 'ArrowUp':
        event.preventDefault();
        if (!open) openMenu();
        else setActiveIndex(findNextEnabled(activeIndex - 1, -1));
        break;
      case 'Home':
        if (open) {
          event.preventDefault();
          setActiveIndex(findNextEnabled(0, 1));
        }
        break;
      case 'End':
        if (open) {
          event.preventDefault();
          setActiveIndex(findNextEnabled(options.length - 1, -1));
        }
        break;
      case 'Enter':
      case ' ':
        event.preventDefault();
        if (!open) openMenu();
        else selectOption(activeIndex >= 0 ? options[activeIndex] : undefined);
        break;
      case 'Escape':
        if (open) {
          event.preventDefault();
          event.stopPropagation();
          closeMenu(true);
        }
        break;
      case 'Tab':
        if (open) setOpen(false);
        break;
      default:
        break;
    }
  };

  const handleTriggerBlur = (event: ReactFocusEvent<HTMLButtonElement>) => {
    const next = event.relatedTarget as Node | null;
    if (next && (triggerRef.current?.contains(next) || menuRef.current?.contains(next))) return;
    setOpen(false);
  };

  const sizeClass =
    size === 'xs'
      ? 'px-2 py-0.5 text-[10px]'
      : size === 'md'
        ? 'px-3 py-1.5 text-xs'
        : 'px-2.5 py-1 text-xs';

  const variantClass =
    variant === 'pill'
      ? 'rounded-full bg-surface-2 text-ink-primary hover:bg-surface-3'
      : 'optical-prism prism-hover rounded-opt-md bg-surface-2 text-ink-primary hover:bg-surface-3';

  const triggerClasses = [
    'inline-flex items-center justify-between gap-2 whitespace-nowrap font-medium cursor-pointer transition-colors duration-150 disabled:cursor-not-allowed disabled:opacity-50',
    mono ? 'font-mono' : '',
    sizeClass,
    variantClass,
    triggerClassName,
  ]
    .filter(Boolean)
    .join(' ');

  const menuStyle: CSSProperties = menuPos
    ? {
        top: `${menuPos.top}px`,
        left: `${menuPos.left}px`,
        width: `${menuPos.width}px`,
      }
    : { top: '0px', left: '0px', width: minMenuWidth ? `${minMenuWidth}px` : undefined };

  const canPortal = typeof document !== 'undefined';

  return (
    <div className={`relative inline-flex ${className}`.trim()}>
      <button
        ref={triggerRef}
        type="button"
        role="combobox"
        aria-label={ariaLabel}
        aria-haspopup="listbox"
        aria-expanded={open}
        aria-controls={listboxId}
        aria-activedescendant={
          isMenuVisible && activeIndex >= 0 ? `${listboxId}-opt-${activeIndex}` : undefined
        }
        disabled={disabled}
        title={selectedOption ? selectedOption.label : undefined}
        onClick={() => {
          if (open) setOpen(false);
          else openMenu();
        }}
        onKeyDown={handleTriggerKeyDown}
        onBlur={handleTriggerBlur}
        className={triggerClasses}
      >
        <span
          className={`min-w-0 truncate text-left ${selectedOption ? 'text-ink-primary' : 'text-ink-subtle'}`}
        >
          {selectedOption ? selectedOption.label : placeholder}
        </span>
        <svg
          className={`${size === 'xs' ? 'h-2.5 w-2.5' : 'h-3 w-3'} shrink-0 text-ink-muted transition-transform duration-150 ${
            open ? 'rotate-180' : ''
          }`}
          viewBox="0 0 12 12"
          fill="none"
          stroke="currentColor"
          strokeWidth="1.5"
          strokeLinecap="round"
          strokeLinejoin="round"
          aria-hidden="true"
        >
          <path d="M2.5 4.5 6 8l3.5-3.5" />
        </svg>
      </button>

      {canPortal
        ? createPortal(
            <div
              ref={menuRef}
              id={listboxId}
              role="listbox"
              aria-label={ariaLabel}
              aria-hidden={!isMenuVisible}
              data-open={isMenuVisible ? 'true' : 'false'}
              data-placement={menuPos?.placement ?? 'bottom'}
              className="optical-popover optical-prism prism-hover p-1.5"
              style={menuStyle}
            >
              <div
                className="overflow-y-auto optical-thin-scroll space-y-0.5"
                style={{
                  maxHeight: menuPos
                    ? `${Math.max(48, Math.min(240, menuPos.maxHeight - 12))}px`
                    : '240px',
                }}
              >
              {options.map((option, index) => {
                const selected = option.value === value;
                const active = index === activeIndex;
                const optionClasses = [
                  'flex w-full items-center justify-between gap-2 rounded-opt-sm px-2 py-1 text-left text-xs transition-colors duration-100 select-none',
                  option.disabled
                    ? 'cursor-not-allowed text-ink-subtle opacity-50'
                    : 'cursor-pointer',
                  !option.disabled && active
                    ? 'bg-accent-bg text-ink-primary'
                    : !option.disabled
                      ? 'text-ink-secondary hover:bg-surface-3 hover:text-ink-primary'
                      : '',
                  selected && !option.disabled ? 'text-ink-primary' : '',
                ]
                  .filter(Boolean)
                  .join(' ');
                return (
                  <div
                    key={option.value}
                    ref={(node) => {
                      optionRefs.current[index] = node;
                    }}
                    id={`${listboxId}-opt-${index}`}
                    role="option"
                    aria-selected={selected}
                    aria-disabled={option.disabled || undefined}
                    onMouseEnter={() => {
                      if (!option.disabled) setActiveIndex(index);
                    }}
                    onMouseDown={(event) => {
                      event.preventDefault();
                    }}
                    onClick={() => selectOption(option)}
                    className={optionClasses}
                  >
                    <span className={mono ? 'truncate font-mono' : 'truncate'}>{option.label}</span>
                    <span
                      className={`h-1.5 w-1.5 shrink-0 rounded-full bg-accent-fg ${
                        selected ? '' : 'opacity-0'
                      }`}
                      aria-hidden="true"
                    />
                  </div>
                );
              })}
              </div>
            </div>,
            document.body
          )
        : null}
    </div>
  );
}
