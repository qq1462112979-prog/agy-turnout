import { useEffect, useId, useMemo, useRef, useState } from 'react';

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
  } = props;

  const listboxId = useId();
  const rootRef = useRef<HTMLDivElement | null>(null);
  const inputRef = useRef<HTMLInputElement | null>(null);
  const [open, setOpen] = useState(false);
  const [filterMode, setFilterMode] = useState(false);
  const [highlightIndex, setHighlightIndex] = useState(-1);

  const filtered = useMemo(() => {
    const query = filterMode ? value.trim().toLowerCase() : '';
    if (!query) return options;
    return options.filter(
      (opt) =>
        opt.label.toLowerCase().includes(query) || opt.value.toLowerCase().includes(query),
    );
  }, [filterMode, options, value]);

  useEffect(() => {
    if (!open) return;
    const onPointerDown = (event: MouseEvent) => {
      if (rootRef.current && !rootRef.current.contains(event.target as Node)) {
        setOpen(false);
        setFilterMode(false);
      }
    };
    document.addEventListener('mousedown', onPointerDown);
    return () => document.removeEventListener('mousedown', onPointerDown);
  }, [open]);

  useEffect(() => {
    if (!open) {
      setHighlightIndex(-1);
      return;
    }
    const idx = filtered.findIndex((opt) => opt.value === value);
    setHighlightIndex(idx >= 0 ? idx : filtered.length > 0 ? 0 : -1);
  }, [open, filtered, value]);

  const handleSelect = (nextValue: string) => {
    onChange(nextValue);
    setOpen(false);
    setFilterMode(false);
    inputRef.current?.focus();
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
    } else if (event.key === 'Enter' && open) {
      const target = highlightIndex >= 0 ? filtered[highlightIndex] : undefined;
      if (target) {
        event.preventDefault();
        handleSelect(target.value);
      } else {
        setOpen(false);
      }
    } else if (event.key === 'Escape' && open) {
      event.preventDefault();
      event.stopPropagation();
      setOpen(false);
      setFilterMode(false);
    }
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
    <div ref={rootRef} className={`relative min-w-0 flex-1 ${open ? 'z-30' : ''}`}>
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

      <div
        id={listboxId}
        role="listbox"
        aria-label={`${ariaLabel}候选项`}
        aria-hidden={!open}
        style={{
          boxShadow: 'var(--opt-toast-shadow)',
          transitionTimingFunction: 'var(--opt-ease)',
        }}
        className={`optical-prism prism-hover absolute left-0 right-0 top-[calc(100%+6px)] z-30 rounded-opt-lg bg-surface-2 p-1.5 origin-top transition-all duration-200 ${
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

        <div className="max-h-48 overflow-y-auto optical-thin-scroll space-y-0.5">
          {filtered.length > 0 ? (
            filtered.map((opt, idx) => {
              const isSelected = opt.value === value;
              const isHighlighted = idx === highlightIndex;
              return (
                <button
                  key={`${opt.value}__${opt.label}`}
                  type="button"
                  role="option"
                  tabIndex={open ? 0 : -1}
                  aria-selected={isSelected}
                  onMouseDown={(event) => event.preventDefault()}
                  onMouseEnter={() => setHighlightIndex(idx)}
                  onClick={() => handleSelect(opt.value)}
                  className={`w-full flex items-center justify-between gap-2 rounded-opt-sm px-2.5 py-1.5 text-left text-xs transition-colors cursor-pointer ${
                    isSelected
                      ? 'bg-accent-bg text-ink-primary font-medium'
                      : isHighlighted
                        ? 'bg-surface-3 text-ink-primary'
                        : 'text-ink-secondary hover:bg-surface-hover hover:text-ink-primary'
                  }`}
                >
                  <span className={`truncate ${mono ? 'font-mono' : ''}`} title={opt.label}>
                    {opt.label}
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
      </div>
    </div>
  );
}
