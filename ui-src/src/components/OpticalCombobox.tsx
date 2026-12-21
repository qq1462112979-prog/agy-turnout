import { useCallback, useEffect, useId, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { createPortal } from 'react-dom';

export interface ComboboxOption {
  value: string;
  label: string;
}

export interface OpticalComboboxProps {
  value: string;
  onChange: (next: string) => void;
  options: readonly ComboboxOption[];
  placeholder?: string;
  ariaLabel: string;
  mono?: boolean;
  loading?: boolean;
  emptyText?: string;
  onRefresh?: () => void;
  refreshLabel?: string;
  onCommit?: (next: string) => void;
}

interface MenuPosition {
  top: number;
  left: number;
  width: number;
  maxHeight: number;
  placement: 'top' | 'bottom';
}

/**
 * Bound combobox / dropdown input strictly following Optical Lens SSOT:
 * - Zero custom CSS, zero hardcoded colors, zero outer focus-visible outlines.
 * - Uses tonal surface elevation (`bg-surface-2` -> `bg-surface-3`) + `.optical-prism.prism-focus-within`.
 * - Dropdown menu is bound directly underneath the input with live filtering and keyboard support.
 */
export function OpticalCombobox(props: OpticalComboboxProps) {
  const {
    value,
    onChange,
    options,
    placeholder,
    ariaLabel,
    mono = false,
    loading = false,
    emptyText = '无匹配项，可直接输入自定义值',
    onRefresh,
    refreshLabel = '刷新列表',
    onCommit,
  } = props;

  const listboxId = useId();
  const rootRef = useRef<HTMLDivElement | null>(null);
  const inputRef = useRef<HTMLInputElement | null>(null);
  const menuRef = useRef<HTMLDivElement | null>(null);
  const suppressNextFocusOpenRef = useRef(false);
  const [open, setOpen] = useState(false);
  const [filterMode, setFilterMode] = useState(false);
  const [highlightIndex, setHighlightIndex] = useState(-1);
  const [menuPos, setMenuPos] = useState<MenuPosition | null>(null);

  const filtered = useMemo(() => {
    const query = filterMode ? value.trim().toLowerCase() : '';
    if (!query) return options;
    return options.filter((opt) => {
      const label = String(opt?.label ?? '').toLowerCase();
      const optValue = String(opt?.value ?? '').toLowerCase();
      return label.includes(query) || optValue.includes(query);
    });
  }, [filterMode, options, value]);

  const updateMenuPosition = useCallback(() => {
    const anchor = rootRef.current;
    if (!anchor) return;
    const rect = anchor.getBoundingClientRect();
    const gap = 6;
    const margin = 8;
    const viewportW = window.innerWidth;
    const viewportH = window.innerHeight;
    const menuHeight = menuRef.current?.offsetHeight ?? 260;
    const spaceBelow = viewportH - rect.bottom - gap - margin;
    const spaceAbove = rect.top - gap - margin;
    const placeAbove = spaceBelow < menuHeight && spaceAbove > spaceBelow;
    const width = Math.max(0, Math.min(rect.width, viewportW - margin * 2));
    const left = Math.min(
      Math.max(margin, rect.left),
      Math.max(margin, viewportW - margin - width),
    );
    const top = placeAbove
      ? Math.max(margin, rect.top - gap - Math.min(menuHeight, spaceAbove))
      : Math.max(margin, rect.bottom + gap);
    const maxHeight = Math.max(120, placeAbove ? spaceAbove : spaceBelow);
    setMenuPos({ top, left, width, maxHeight, placement: placeAbove ? 'top' : 'bottom' });
  }, []);

  useEffect(() => {
    if (!open) return;
    const onPointerDown = (event: MouseEvent) => {
      const target = event.target as Node;
      if (rootRef.current?.contains(target) || menuRef.current?.contains(target)) return;
      setOpen(false);
      setFilterMode(false);
    };
    document.addEventListener('mousedown', onPointerDown);
    return () => document.removeEventListener('mousedown', onPointerDown);
  }, [open]);

  useLayoutEffect(() => {
    if (!open) return;
    updateMenuPosition();
  }, [open, filtered, loading, updateMenuPosition]);

  useEffect(() => {
    if (!open) return;
    const handleReposition = () => updateMenuPosition();
    window.addEventListener('resize', handleReposition);
    window.addEventListener('scroll', handleReposition, true);
    const observer =
      typeof ResizeObserver !== 'undefined' ? new ResizeObserver(handleReposition) : null;
    if (observer) {
      if (rootRef.current) observer.observe(rootRef.current);
      if (menuRef.current) observer.observe(menuRef.current);
    }
    return () => {
      window.removeEventListener('resize', handleReposition);
      window.removeEventListener('scroll', handleReposition, true);
      observer?.disconnect();
    };
  }, [open, updateMenuPosition]);

  useEffect(() => {
    if (!open) {
      setHighlightIndex(-1);
      return;
    }
    const idx = filtered.findIndex((opt) => String(opt?.value ?? '') === value);
    setHighlightIndex(idx >= 0 ? idx : filtered.length > 0 ? 0 : -1);
  }, [open, filtered, value]);

  const handleSelect = (nextValue: string) => {
    onChange(nextValue);
    onCommit?.(nextValue);
    setOpen(false);
    setFilterMode(false);
    suppressNextFocusOpenRef.current = true;
    const input = inputRef.current;
    if (input) {
      if (document.activeElement !== input) {
        input.focus();
      }
      window.setTimeout(() => {
        suppressNextFocusOpenRef.current = false;
      }, 0);
    }
  };

  const handleKeyDown = (event: React.KeyboardEvent<HTMLInputElement>) => {
    if (event.key === 'ArrowDown') {
      event.preventDefault();
      if (!open) {
        setOpen(true);
        setFilterMode(false);
        return;
      }
      if (filtered.length > 0) {
        setHighlightIndex((prev) => (prev + 1) % filtered.length);
      }
    } else if (event.key === 'ArrowUp') {
      event.preventDefault();
      if (!open) {
        setOpen(true);
        setFilterMode(false);
        return;
      }
      if (filtered.length > 0) {
        setHighlightIndex((prev) => (prev <= 0 ? filtered.length - 1 : prev - 1));
      }
    } else if (event.key === 'Enter') {
      if (open) {
        const target = highlightIndex >= 0 ? filtered[highlightIndex] : undefined;
        event.preventDefault();
        if (target) {
          handleSelect(String(target?.value ?? ''));
        } else {
          setOpen(false);
          setFilterMode(false);
          onCommit?.(value);
        }
      } else {
        onCommit?.(value);
      }
    } else if (event.key === 'Escape' && open) {
      event.preventDefault();
      event.stopPropagation();
      setOpen(false);
      setFilterMode(false);
    }
  };

  const handleBlur = (event: React.FocusEvent<HTMLDivElement>) => {
    const related = event.relatedTarget as Node | null;
    if (
      related &&
      (rootRef.current?.contains(related) || menuRef.current?.contains(related))
    ) {
      return;
    }
    if (open) {
      setOpen(false);
      setFilterMode(false);
    }
    onCommit?.(value);
  };

  const toggleMenu = () => {
    if (open) {
      setOpen(false);
      setFilterMode(false);
    } else {
      setOpen(true);
      setFilterMode(false);
      inputRef.current?.focus();
    }
  };

  return (
    <div
      ref={rootRef}
      onBlur={handleBlur}
      className={`relative min-w-0 flex-1 ${open ? 'z-30' : ''}`}
    >
      <div className="optical-prism prism-focus-within rounded-opt-md">
        <div className="flex items-center rounded-opt-md bg-surface-2 focus-within:bg-surface-3 transition-colors duration-150">
          <input
            ref={inputRef}
            type="text"
            role="combobox"
            aria-label={ariaLabel}
            aria-expanded={open}
            aria-controls={listboxId}
            aria-autocomplete="list"
            value={value}
            placeholder={placeholder}
            spellCheck={false}
            autoComplete="off"
            onFocus={() => {
              if (suppressNextFocusOpenRef.current) {
                suppressNextFocusOpenRef.current = false;
                return;
              }
              setOpen(true);
              setFilterMode(false);
            }}
            onChange={(event) => {
              onChange(event.target.value);
              setOpen(true);
              setFilterMode(true);
            }}
            onKeyDown={handleKeyDown}
            className={`w-full min-w-0 bg-transparent pl-2.5 pr-1 py-1.5 text-xs text-ink-primary placeholder:text-ink-subtle outline-none ${
              mono ? 'font-mono' : ''
            }`}
          />
          <button
            type="button"
            tabIndex={-1}
            aria-label={`展开${ariaLabel}下拉选项`}
            onClick={toggleMenu}
            className="shrink-0 px-2 py-1.5 text-ink-muted hover:text-ink-primary transition-colors cursor-pointer"
          >
            <svg
              width="12"
              height="12"
              viewBox="0 0 12 12"
              fill="none"
              aria-hidden="true"
              className={`transition-transform duration-150 ${open ? 'rotate-180' : ''}`}
            >
              <path
                d="M3 4.5L6 7.5L9 4.5"
                stroke="currentColor"
                strokeWidth="1.4"
                strokeLinecap="round"
                strokeLinejoin="round"
              />
            </svg>
          </button>
        </div>
      </div>

      {typeof document !== 'undefined'
        ? createPortal(
            <div
              ref={menuRef}
              id={listboxId}
              role="listbox"
              aria-label={`${ariaLabel}候选项`}
              aria-hidden={!open}
              onMouseDown={(event) => event.preventDefault()}
              style={{
                position: 'fixed',
                top: menuPos?.top ?? 0,
                left: menuPos?.left ?? 0,
                width: menuPos?.width,
                boxShadow: 'var(--opt-toast-shadow)',
                transitionTimingFunction: 'var(--opt-ease)',
              }}
              className={`optical-prism prism-hover z-[var(--opt-z-toast)] rounded-opt-lg bg-surface-2 p-1.5 transition-all duration-200 ${
                menuPos?.placement === 'top' ? 'origin-bottom' : 'origin-top'
              } ${
                open
                  ? 'opacity-100 translate-y-0 scale-100 pointer-events-auto visible'
                  : 'opacity-0 -translate-y-1 scale-[0.985] pointer-events-none invisible'
              }`}
            >
        {onRefresh ? (
          <div className="flex items-center justify-between gap-2 px-2 pb-1.5 mb-1 border-b border-divider">
            <span className="text-[11px] text-ink-subtle optical-tabular">
              {loading ? '正在获取模型…' : `共 ${options.length} 项`}
            </span>
            <button
              type="button"
              tabIndex={open ? 0 : -1}
              disabled={loading}
              onMouseDown={(event) => event.preventDefault()}
              onClick={() => onRefresh()}
              className="optical-btn-ghost rounded-full px-2 py-0.5 text-[11px] font-medium whitespace-nowrap cursor-pointer disabled:opacity-50"
            >
              {loading ? '刷新中…' : refreshLabel}
            </button>
          </div>
        ) : null}

        <div
          className="max-h-48 overflow-y-auto optical-thin-scroll space-y-0.5"
          style={{
            maxHeight: menuPos
              ? Math.min(192, Math.max(96, menuPos.maxHeight - (onRefresh ? 54 : 28)))
              : undefined,
          }}
        >
          {filtered.length > 0 ? (
            filtered.map((opt, idx) => {
              const optValue = String(opt?.value ?? '');
              const optLabel = String(opt?.label ?? '');
              const isSelected = optValue === value;
              const isHighlighted = idx === highlightIndex;
              return (
                <button
                  key={`${optValue}__${optLabel}`}
                  type="button"
                  role="option"
                  tabIndex={open ? 0 : -1}
                  aria-selected={isSelected}
                  onMouseDown={(event) => event.preventDefault()}
                  onMouseEnter={() => setHighlightIndex(idx)}
                  onClick={() => handleSelect(optValue)}
                  className={`w-full flex items-center justify-between gap-2 rounded-opt-sm px-2.5 py-1.5 text-left text-xs transition-colors cursor-pointer ${
                    isSelected
                      ? 'bg-accent-bg text-ink-primary font-medium'
                      : isHighlighted
                        ? 'bg-surface-3 text-ink-primary'
                        : 'text-ink-secondary hover:bg-surface-hover hover:text-ink-primary'
                  }`}
                >
                  <span className={`truncate ${mono ? 'font-mono' : ''}`} title={optLabel}>
                    {optLabel}
                  </span>
                  {isSelected ? (
                    <span
                      className="shrink-0 h-1.5 w-1.5 rounded-full bg-accent-fg"
                      aria-hidden="true"
                    />
                  ) : null}
                </button>
              );
            })
          ) : (
            <div className="px-2.5 py-2 text-[11px] text-ink-subtle">
              {loading ? '正在加载候选项…' : emptyText}
            </div>
          )}
        </div>
            </div>,
            document.body,
          )
        : null}
    </div>
  );
}
