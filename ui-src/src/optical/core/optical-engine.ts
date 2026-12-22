/**
 * ============================================================================
 * VERCEL × OPTICAL LENS — Framework-Agnostic Runtime Engine (v3.0)
 *
 * Zero framework or Tailwind runtime dependency. SSR-safe across Next.js,
 * Nuxt, Astro, Remix, and vanilla ESM apps.
 *
 * Responsibilities:
 * 1. Chromium SVG liquid glass refraction detection & DOM-safe filter injection
 * 2. Validated 4D Orthogonal State Management + pub/sub listener
 * 3. XSS-safe SSR Anti-FOUC synchronous inline <head> script generator
 * 4. rAF-throttled 1px Flush Cursor Spotlight binder (--mx, --my, touch-safe)
 * 5. Accessible Global Viewport Shallow Depth-of-Field toggle (with `inert`)
 * 6. Incremental Zero-Gap Stacked Toast state machine (zero Tailwind coupling)
 * 7. rAF-coalesced Overlay Floating Scrollbar controller
 * ============================================================================
 */

export type OpticalTheme = 'oled' | 'white' | 'deep-cyan' | 'eclipse-red';
export type OpticalPrismMode = 'on' | 'apo';
export type OpticalAmbientMode = 'on' | 'off';
export type OpticalFontPreset = 'geist' | 'inter';
export type OpticalToastType = 'info' | 'success' | 'warning' | 'error';

export interface OpticalConfig {
  theme?: OpticalTheme;
  prism?: OpticalPrismMode;
  ambient?: OpticalAmbientMode;
  font?: OpticalFontPreset;
  reduced?: boolean;
}

export type ResolvedOpticalConfig = Required<OpticalConfig>;

export interface OpticalInitOptions {
  /** Automatically inject the hidden #optical-refract SVG filter into document.body */
  injectSvgFilter?: boolean;
  /** Restore saved config from localStorage using this key (set false to disable) */
  storageKey?: string | false;
  /** Fallback default config when no persisted config exists */
  defaults?: OpticalConfig;
  /** Sync OS prefers-reduced-motion when user has not explicitly saved `reduced` */
  respectSystemReducedMotion?: boolean;
}

export interface OpticalToastPayload {
  type?: OpticalToastType;
  title: string;
  description?: string;
  durationMs?: number;
}

export interface OpticalToastOptions {
  maxVisible?: number;
  /** Fallback height (px) used only when layout measurement is unavailable (e.g. non-layout JSDOM). */
  slotHeight?: number;
  /** Uniform vertical gap (px) between adjacent toasts when the stack is expanded. */
  gap?: number;
  defaultTtlMs?: number;
  closeLabel?: string;
  regionLabel?: string;
}

export interface OpticalToastController {
  push: (payload: OpticalToastPayload) => number;
  dismiss: (id: number) => void;
  clear: () => void;
  destroy: () => void;
}

export interface OpticalScrollController {
  update: () => void;
  wake: () => void;
  destroy: () => void;
}

export interface OpticalSegmentedController {
  update: (animate?: boolean) => void;
  destroy: () => void;
}

export type OpticalConfigListener = (config: ResolvedOpticalConfig) => void;

const DEFAULT_STORAGE_KEY = 'optical-lens-config-v3';
const SVG_FILTER_ID = 'optical-refract';

const VALID_THEMES = new Set<OpticalTheme>(['oled', 'white', 'deep-cyan', 'eclipse-red']);
const VALID_PRISMS = new Set<OpticalPrismMode>(['on', 'apo']);
const VALID_AMBIENTS = new Set<OpticalAmbientMode>(['on', 'off']);
const VALID_FONTS = new Set<OpticalFontPreset>(['geist', 'inter']);

const DEFAULT_CONFIG: ResolvedOpticalConfig = {
  theme: 'oled',
  prism: 'on',
  ambient: 'on',
  font: 'geist',
  reduced: false,
};

const configListeners = new Set<OpticalConfigListener>();
let activeDelegatedSpotlights = 0;

function isBrowser(): boolean {
  return typeof window !== 'undefined' && typeof document !== 'undefined';
}

function prefersReducedMotion(): boolean {
  if (!isBrowser() || typeof window.matchMedia !== 'function') return false;
  return window.matchMedia('(prefers-reduced-motion: reduce)').matches;
}

/**
 * Strips invalid/corrupted values from untrusted config objects (e.g. localStorage).
 */
export function sanitizeOpticalConfig(raw: unknown): OpticalConfig {
  if (!raw || typeof raw !== 'object') return {};
  const input = raw as Record<string, unknown>;
  const clean: OpticalConfig = {};

  if (typeof input.theme === 'string' && VALID_THEMES.has(input.theme as OpticalTheme)) {
    clean.theme = input.theme as OpticalTheme;
  }
  if (typeof input.prism === 'string' && VALID_PRISMS.has(input.prism as OpticalPrismMode)) {
    clean.prism = input.prism as OpticalPrismMode;
  }
  if (typeof input.ambient === 'string' && VALID_AMBIENTS.has(input.ambient as OpticalAmbientMode)) {
    clean.ambient = input.ambient as OpticalAmbientMode;
  }
  if (typeof input.font === 'string' && VALID_FONTS.has(input.font as OpticalFontPreset)) {
    clean.font = input.font as OpticalFontPreset;
  }
  if (typeof input.reduced === 'boolean') {
    clean.reduced = input.reduced;
  }
  return clean;
}

const SVG_REFRACT_MARKUP = `
<svg width="0" height="0" style="position:fixed;pointer-events:none;" aria-hidden="true" data-optical-svg-filter="true">
  <defs>
    <filter id="${SVG_FILTER_ID}" x="-5%" y="-5%" width="110%" height="110%" color-interpolation-filters="sRGB">
      <feImage
        preserveAspectRatio="none"
        result="bevelMap"
        href="data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 600 64'%3E%3Cdefs%3E%3ClinearGradient id='gx' x1='0' y1='0' x2='1' y2='0'%3E%3Cstop offset='0%25' stop-color='%23ff8080'/%3E%3Cstop offset='6%25' stop-color='%23808080'/%3E%3Cstop offset='94%25' stop-color='%23808080'/%3E%3Cstop offset='100%25' stop-color='%23008080'/%3E%3C/linearGradient%3E%3ClinearGradient id='gy' x1='0' y1='0' x2='0' y2='1'%3E%3Cstop offset='0%25' stop-color='%2380ff80'/%3E%3Cstop offset='26%25' stop-color='%23808080'/%3E%3Cstop offset='74%25' stop-color='%23808080'/%3E%3Cstop offset='100%25' stop-color='%23800080'/%3E%3C/linearGradient%3E%3C/defs%3E%3Crect width='600' height='64' fill='%23808080'/%3E%3Crect width='600' height='64' fill='url(%23gx)' opacity='0.8'/%3E%3Crect width='600' height='64' fill='url(%23gy)' style='mix-blend-mode:overlay' opacity='0.85'/%3E%3C/svg%3E"
      />
      <feDisplacementMap in="SourceGraphic" in2="bevelMap" scale="11" xChannelSelector="R" yChannelSelector="G" />
    </filter>
  </defs>
</svg>`.trim();

function ensureSvgFilterAndEnable(): boolean {
  if (!isBrowser() || !document.body) return false;
  if (!document.getElementById(SVG_FILTER_ID)) {
    const wrapper = document.createElement('div');
    wrapper.innerHTML = SVG_REFRACT_MARKUP;
    const svgNode = wrapper.firstElementChild;
    if (svgNode) document.body.prepend(svgNode);
  }
  if (document.getElementById(SVG_FILTER_ID)) {
    document.documentElement.classList.add('supports-svg-refract');
    return true;
  }
  return false;
}

/* ============================================================================
   1. ENGINE INITIALIZATION & 4D CONFIGURATION STATE
   ============================================================================ */

/**
 * Initializes the Optical Lens runtime in a single DOM write (zero flash):
 * - Merges defaults + persisted localStorage preferences (sanitized)
 * - Detects Chromium SVG backdrop-filter support and injects #optical-refract safely
 */
export function initOpticalEngine(
  options: OpticalInitOptions = {}
): 'svg-refract' | 'css-fallback' {
  if (!isBrowser()) {
    return 'css-fallback';
  }

  const {
    injectSvgFilter = true,
    storageKey = DEFAULT_STORAGE_KEY,
    defaults,
    respectSystemReducedMotion = true,
  } = options;

  const cleanDefaults = sanitizeOpticalConfig(defaults);
  let persisted: OpticalConfig = {};

  if (storageKey) {
    try {
      const raw = window.localStorage.getItem(storageKey);
      if (raw) {
        persisted = sanitizeOpticalConfig(JSON.parse(raw));
      }
    } catch {
      // Ignore storage access or malformed JSON errors
    }
  }

  const systemReduced =
    respectSystemReducedMotion &&
    persisted.reduced === undefined &&
    cleanDefaults.reduced === undefined
      ? prefersReducedMotion()
      : undefined;

  const merged: OpticalConfig = {
    ...DEFAULT_CONFIG,
    ...cleanDefaults,
    ...persisted,
    ...(systemReduced !== undefined ? { reduced: systemReduced } : {}),
  };

  setOpticalConfig(merged, false);

  const isChromium =
    'chrome' in window &&
    /Chrome|Chromium|Edg/i.test(navigator.userAgent) &&
    !/OPR|SamsungBrowser/i.test(navigator.userAgent);

  if (isChromium) {
    if (!injectSvgFilter) {
      if (document.getElementById(SVG_FILTER_ID)) {
        document.documentElement.classList.add('supports-svg-refract');
        return 'svg-refract';
      }
      return 'css-fallback';
    }

    if (document.body) {
      return ensureSvgFilterAndEnable() ? 'svg-refract' : 'css-fallback';
    }

    // Body not parsed yet: defer injection until DOMContentLoaded so CSS never
    // references a non-existent #optical-refract filter ID.
    document.addEventListener(
      'DOMContentLoaded',
      () => {
        ensureSvgFilterAndEnable();
      },
      { once: true }
    );
    return 'css-fallback';
  }

  return 'css-fallback';
}

/**
 * Reads the current validated 4D orthogonal optical attributes from `<html>`.
 */
export function getOpticalConfig(): ResolvedOpticalConfig {
  if (!isBrowser()) {
    return { ...DEFAULT_CONFIG };
  }
  const el = document.documentElement;
  const sanitized = sanitizeOpticalConfig({
    theme: el.getAttribute('data-theme') ?? undefined,
    prism: el.getAttribute('data-prism') ?? undefined,
    ambient: el.getAttribute('data-ambient') ?? undefined,
    font: el.getAttribute('data-font') ?? undefined,
    reduced: el.hasAttribute('data-optical-reduced')
      ? el.getAttribute('data-optical-reduced') === 'true'
      : undefined,
  });

  return {
    theme: sanitized.theme ?? DEFAULT_CONFIG.theme,
    prism: sanitized.prism ?? DEFAULT_CONFIG.prism,
    ambient: sanitized.ambient ?? DEFAULT_CONFIG.ambient,
    font: sanitized.font ?? DEFAULT_CONFIG.font,
    reduced: sanitized.reduced ?? DEFAULT_CONFIG.reduced,
  };
}

/**
 * Updates any combination of the 4D orthogonal attributes on `<html>`,
 * notifies subscribers, and optionally persists to localStorage.
 */
export function setOpticalConfig(
  config: OpticalConfig,
  persist: boolean | string = DEFAULT_STORAGE_KEY
): ResolvedOpticalConfig {
  if (!isBrowser()) {
    return { ...DEFAULT_CONFIG, ...sanitizeOpticalConfig(config) };
  }

  const clean = sanitizeOpticalConfig(config);
  const el = document.documentElement;

  if (clean.theme) el.setAttribute('data-theme', clean.theme);
  if (clean.prism) el.setAttribute('data-prism', clean.prism);
  if (clean.ambient) el.setAttribute('data-ambient', clean.ambient);
  if (clean.font) el.setAttribute('data-font', clean.font);
  if (clean.reduced !== undefined) {
    el.setAttribute('data-optical-reduced', String(clean.reduced));
  }

  const current = getOpticalConfig();

  if (persist) {
    const key = typeof persist === 'string' ? persist : DEFAULT_STORAGE_KEY;
    try {
      window.localStorage.setItem(key, JSON.stringify(current));
    } catch {
      // Ignore storage quota or sandbox errors
    }
  }

  configListeners.forEach((listener) => {
    try {
      listener(current);
    } catch {
      // Isolate subscriber errors
    }
  });

  return current;
}

/**
 * Subscribes to `setOpticalConfig` state changes. Returns an unsubscribe cleanup function.
 */
export function subscribeOpticalConfig(listener: OpticalConfigListener): () => void {
  configListeners.add(listener);
  return () => {
    configListeners.delete(listener);
  };
}

/**
 * Toggles the global shallow Depth-of-Field recession state AND keyboard/screen-reader
 * `inert` isolation across `<html>`, `#optical-viewport`, and sibling fixed/sticky nav
 * (`.optical-flat-nav`) when drawers or modals open/close.
 * Toasts (`.optical-toast-stack`) stay on the topmost layer above overlays and remain interactive.
 */
export function setViewportOverlayState(
  isOpen: boolean,
  viewportId = 'optical-viewport'
): void {
  if (!isBrowser()) return;
  const root = document.documentElement;
  const vp = document.getElementById(viewportId) as (HTMLElement & { inert?: boolean }) | null;
  const siblingChrome = Array.from(
    document.querySelectorAll<HTMLElement & { inert?: boolean }>('.optical-flat-nav')
  ).filter((el) => !vp || !vp.contains(el));

  if (isOpen) {
    root.setAttribute('data-overlay-open', 'true');
    if (vp) {
      const scrollY = Math.max(0, Math.round(window.scrollY || 0));
      vp.style.setProperty('--opt-vp-origin-y', `calc(${scrollY}px + 50vh)`);
      vp.setAttribute('data-overlay-open', 'true');
      vp.setAttribute('aria-hidden', 'true');
      if ('inert' in vp) vp.inert = true;
    }
    siblingChrome.forEach((el) => {
      el.setAttribute('aria-hidden', 'true');
      if ('inert' in el) el.inert = true;
    });
  } else {
    root.removeAttribute('data-overlay-open');
    if (vp) {
      vp.removeAttribute('data-overlay-open');
      vp.removeAttribute('aria-hidden');
      if ('inert' in vp) vp.inert = false;
    }
    siblingChrome.forEach((el) => {
      el.removeAttribute('aria-hidden');
      if ('inert' in el) el.inert = false;
    });
  }
}

/**
 * Generates an XSS-safe synchronous inline `<head>` script string for SSR frameworks
 * (Next.js App Router, Nuxt, Astro) to prevent theme/font FOUC before hydration.
 */
export function getOpticalInitScript(options?: {
  storageKey?: string | false;
  defaults?: OpticalConfig;
}): string {
  const safeSerialize = (val: unknown) =>
    JSON.stringify(val).replace(/</g, '\\u003c').replace(/>/g, '\\u003e').replace(/\u2028/g, '\\u2028').replace(/\u2029/g, '\\u2029');

  const cleanDefaults = sanitizeOpticalConfig(options?.defaults);
  const storageKeyVal = options?.storageKey === false ? false : (options?.storageKey ?? DEFAULT_STORAGE_KEY);
  const key = safeSerialize(storageKeyVal);
  const defaults = safeSerialize({
    theme: cleanDefaults.theme ?? DEFAULT_CONFIG.theme,
    prism: cleanDefaults.prism ?? DEFAULT_CONFIG.prism,
    ambient: cleanDefaults.ambient ?? DEFAULT_CONFIG.ambient,
    font: cleanDefaults.font ?? DEFAULT_CONFIG.font,
    reduced: cleanDefaults.reduced,
  });

  return `(function(){try{var d=document.documentElement,f=${defaults},k=${key},p={};if(k){try{var s=localStorage.getItem(k);if(s){var o=JSON.parse(s);if(o&&typeof o==='object')p=o;}}catch(e){}}var T={oled:1,white:1,'deep-cyan':1,'eclipse-red':1},P={on:1,apo:1},A={on:1,off:1},F={geist:1,inter:1};d.setAttribute('data-theme',T[p.theme]===1?p.theme:f.theme);d.setAttribute('data-prism',P[p.prism]===1?p.prism:f.prism);d.setAttribute('data-ambient',A[p.ambient]===1?p.ambient:f.ambient);d.setAttribute('data-font',F[p.font]===1?p.font:f.font);var r=typeof p.reduced==='boolean'?p.reduced:(typeof f.reduced==='boolean'?f.reduced:!!(window.matchMedia&&window.matchMedia('(prefers-reduced-motion: reduce)').matches));d.setAttribute('data-optical-reduced',r?'true':'false');}catch(e){}})();`;
}

/* ============================================================================
   2. rAF-THROTTLED 1PX FLUSH CURSOR SPOTLIGHT BINDER
   ============================================================================ */

function isFinePointerEvent(e: PointerEvent): boolean {
  return e.pointerType !== 'touch';
}

function applyPrismSpotlightVars(el: HTMLElement, clientX: number, clientY: number): void {
  const rect = el.getBoundingClientRect();
  const x = clientX - rect.left;
  const y = clientY - rect.top;
  const nx = rect.width > 0 ? Math.max(0, Math.min(1, x / rect.width)) : 0.5;
  const ny = rect.height > 0 ? Math.max(0, Math.min(1, y / rect.height)) : 0.5;
  const spatialDeg = (nx - 0.5) * 240 + (ny - 0.5) * 90;
  el.style.setProperty('--mx', `${x.toFixed(1)}px`);
  el.style.setProperty('--my', `${y.toFixed(1)}px`);
  el.style.setProperty('--prism-spatial-angle', `${spatialDeg.toFixed(1)}deg`);
}

/**
 * Binds rAF-throttled pointer tracking (`--mx`, `--my`) to an `.optical-prism.prism-hover` element.
 * Ignores touch pointers dynamically so 2-in-1 devices hot-plugging a mouse work seamlessly.
 */
export function bindPrismSpotlight(el: HTMLElement): () => void {
  if (!isBrowser()) return () => {};

  let rafId: number | null = null;
  let lastX = 0;
  let lastY = 0;

  const flush = () => {
    rafId = null;
    applyPrismSpotlightVars(el, lastX, lastY);
  };

  const onPointer = (e: PointerEvent) => {
    if (!isFinePointerEvent(e)) return;
    lastX = e.clientX;
    lastY = e.clientY;
    if (rafId === null) {
      rafId = window.requestAnimationFrame(flush);
    }
  };

  el.addEventListener('pointerenter', onPointer, { passive: true });
  el.addEventListener('pointermove', onPointer, { passive: true });

  return () => {
    if (rafId !== null) window.cancelAnimationFrame(rafId);
    el.removeEventListener('pointerenter', onPointer);
    el.removeEventListener('pointermove', onPointer);
  };
}

/**
 * Clears cached spotlight coordinates (recommended when closing floating drawers or modals).
 */
export function resetPrismSpotlight(el: HTMLElement | null): void {
  if (!el) return;
  el.style.setProperty('--mx', '-999px');
  el.style.setProperty('--my', '-999px');
  el.style.removeProperty('--prism-spatial-angle');
}

/**
 * Automatically binds all `.prism-hover` elements within `root` using a single
 * rAF-throttled delegated listener. Safe to call in SSR (no-ops cleanly).
 */
export function bindDelegatedPrismSpotlights(
  root?: Document | HTMLElement
): () => void {
  if (!isBrowser()) return () => {};
  const targetRoot = root ?? document;

  let rafId: number | null = null;
  let pendingHost: HTMLElement | null = null;
  let lastX = 0;
  let lastY = 0;

  const flush = () => {
    rafId = null;
    if (!pendingHost) return;
    applyPrismSpotlightVars(pendingHost, lastX, lastY);
    pendingHost = null;
  };

  const handleMove = (e: Event) => {
    const pe = e as PointerEvent;
    if (!isFinePointerEvent(pe)) return;
    const target = pe.target as HTMLElement | null;
    if (!target || typeof target.closest !== 'function') return;
    const host = target.closest('.prism-hover') as HTMLElement | null;
    if (!host) return;
    pendingHost = host;
    lastX = pe.clientX;
    lastY = pe.clientY;
    if (rafId === null) {
      rafId = window.requestAnimationFrame(flush);
    }
  };

  const isDocumentRoot = targetRoot === document;
  let disposed = false;
  if (isDocumentRoot) activeDelegatedSpotlights += 1;
  targetRoot.addEventListener('pointermove', handleMove, { passive: true });

  return () => {
    if (disposed) return;
    disposed = true;
    if (isDocumentRoot) {
      activeDelegatedSpotlights = Math.max(0, activeDelegatedSpotlights - 1);
    }
    if (rafId !== null) window.cancelAnimationFrame(rafId);
    targetRoot.removeEventListener('pointermove', handleMove);
  };
}

/* ============================================================================
   3. INCREMENTAL ZERO-GAP STACKED TOAST CONTROLLER (ZERO TAILWIND DEPENDENCY)
   ============================================================================ */

interface InternalToast {
  id: number;
  type: OpticalToastType;
  title: string;
  description: string;
  remaining: number;
  startedAt: number;
  timerId: ReturnType<typeof setTimeout> | null;
  slotEl: HTMLElement;
  cleanupSpotlight: (() => void) | null;
}

/**
 * Mounts an incremental, zero-gap, anti-flicker stacked toast manager onto `.optical-toast-stack`.
 * - Preserves existing DOM nodes across pushes/dismissals so CSS transitions animate smoothly
 * - Uses semantic `.optical-liquid-glass` & `.optical-toast-*` classes (no Tailwind required)
 * - Ignores synthetic touch mouseenter so single toasts never freeze on mobile
 */
export function createToastStackController(
  stackEl: HTMLElement,
  options: OpticalToastOptions = {}
): OpticalToastController {
  const maxVisible = options.maxVisible ?? 3;
  const fallbackHeight = options.slotHeight ?? 52;
  const gap = options.gap ?? 8;
  const defaultTtlMs = options.defaultTtlMs ?? 4800;
  const closeLabel = options.closeLabel ?? 'Close notification';
  const regionLabel = options.regionLabel ?? 'Notifications';

  stackEl.setAttribute('role', 'region');
  stackEl.setAttribute('aria-live', 'polite');
  stackEl.setAttribute('aria-atomic', 'false');
  stackEl.setAttribute('aria-label', regionLabel);

  let items: InternalToast[] = [];
  let seq = 0;
  let hovered = false;
  let collapseTimer: ReturnType<typeof setTimeout> | null = null;
  const exitTimers = new Map<HTMLElement, ReturnType<typeof setTimeout>>();

  const ro =
    typeof ResizeObserver !== 'undefined'
      ? new ResizeObserver(() => {
          syncGeometry();
        })
      : null;

  function measureItemHeight(item: InternalToast): number {
    const card = item.slotEl.firstElementChild as HTMLElement | null;
    const raw = (card ? card.offsetHeight : 0) || item.slotEl.offsetHeight;
    return raw > 0 ? Math.ceil(raw) : fallbackHeight;
  }

  function syncGeometry() {
    const visibleItems = items.slice(0, maxVisible);
    const count = visibleItems.length;
    stackEl.setAttribute('data-has-items', count > 0 ? 'true' : 'false');
    if (count === 0) {
      hovered = false;
      stackEl.setAttribute('data-expanded', 'false');
      stackEl.style.height = '0px';
      return;
    }

    let cumulativeY = 0;
    let frontHeight = fallbackHeight;
    visibleItems.forEach((item, idx) => {
      const h = measureItemHeight(item);
      if (idx === 0) frontHeight = h;
      item.slotEl.style.setProperty('--toast-expanded-y', cumulativeY === 0 ? '0px' : `-${cumulativeY}px`);
      cumulativeY += h + gap;
    });

    const expandedHeight = Math.max(0, cumulativeY - gap);
    stackEl.setAttribute('data-expanded', hovered ? 'true' : 'false');
    stackEl.style.height = hovered
      ? `${expandedHeight}px`
      : `${frontHeight + (count - 1) * 9}px`;
  }

  function syncIndices() {
    items.forEach((item, idx) => {
      item.slotEl.setAttribute('data-index', String(idx));
    });
    syncGeometry();
  }

  function pauseTimers() {
    const now = Date.now();
    items.forEach((t) => {
      if (t.timerId !== null) {
        clearTimeout(t.timerId);
        t.timerId = null;
        t.remaining = Math.max(800, t.remaining - (now - t.startedAt));
      }
    });
  }

  function resumeTimers() {
    const now = Date.now();
    items.forEach((t) => {
      if (t.timerId === null) {
        t.startedAt = now;
        t.timerId = setTimeout(() => dismiss(t.id), t.remaining);
      }
    });
  }

  function buildToastElement(
    id: number,
    type: OpticalToastType,
    title: string,
    description: string
  ): { slotEl: HTMLElement; cleanupSpotlight: (() => void) | null } {
    const slot = document.createElement('div');
    slot.className = 'optical-toast-slot';
    slot.setAttribute('data-toast-id', String(id));
    slot.setAttribute('data-index', '0');
    slot.setAttribute('data-state', 'entering');

    const card = document.createElement('div');
    card.className = 'optical-toast-item optical-liquid-glass optical-prism prism-hover';
    card.setAttribute('data-type', type);
    card.setAttribute('role', type === 'error' ? 'alert' : 'status');

    const body = document.createElement('div');
    body.className = 'optical-toast-body';

    const dot = document.createElement('span');
    dot.className = 'optical-toast-dot';
    dot.setAttribute('data-type', type);
    dot.setAttribute('aria-hidden', 'true');

    const content = document.createElement('div');
    content.className = 'optical-toast-content';

    const titleEl = document.createElement('div');
    titleEl.className = 'optical-toast-title';
    titleEl.textContent = title;
    content.appendChild(titleEl);

    if (description) {
      const descEl = document.createElement('div');
      descEl.className = 'optical-toast-desc';
      descEl.textContent = description;
      content.appendChild(descEl);
    }

    body.appendChild(dot);
    body.appendChild(content);

    const closeBtn = document.createElement('button');
    closeBtn.type = 'button';
    closeBtn.className = 'optical-toast-close';
    closeBtn.setAttribute('aria-label', closeLabel);
    closeBtn.textContent = '×';
    closeBtn.addEventListener('click', () => dismiss(id));

    card.appendChild(body);
    card.appendChild(closeBtn);
    slot.appendChild(card);

    // Avoid double-binding when a root delegated spotlight binder is already active
    const cleanupSpotlight =
      activeDelegatedSpotlights > 0 ? null : bindPrismSpotlight(card);

    return { slotEl: slot, cleanupSpotlight };
  }

  function removeItemNode(item: InternalToast, immediate = false) {
    if (item.timerId !== null) clearTimeout(item.timerId);
    ro?.unobserve(item.slotEl);
    item.cleanupSpotlight?.();
    const existingTimer = exitTimers.get(item.slotEl);
    if (existingTimer) {
      clearTimeout(existingTimer);
      exitTimers.delete(item.slotEl);
    }

    if (immediate) {
      item.slotEl.remove();
      return;
    }

    item.slotEl.setAttribute('data-state', 'leaving');
    const t = setTimeout(() => {
      exitTimers.delete(item.slotEl);
      item.slotEl.remove();
    }, 280);
    exitTimers.set(item.slotEl, t);
  }

  function dismiss(id: number) {
    const idx = items.findIndex((t) => t.id === id);
    if (idx === -1) return;
    const removed = items[idx];
    if (removed) removeItemNode(removed, false);
    items.splice(idx, 1);
    syncIndices();
  }

  function push(payload: OpticalToastPayload): number {
    const id = ++seq;
    const type: OpticalToastType = payload.type ?? 'info';
    const description = payload.description ?? '';
    const { slotEl, cleanupSpotlight } = buildToastElement(
      id,
      type,
      payload.title,
      description
    );

    const item: InternalToast = {
      id,
      type,
      title: payload.title,
      description,
      remaining: payload.durationMs ?? defaultTtlMs,
      startedAt: Date.now(),
      timerId: null,
      slotEl,
      cleanupSpotlight,
    };

    if (!hovered) {
      item.timerId = setTimeout(() => dismiss(id), item.remaining);
    }

    items.unshift(item);
    stackEl.prepend(slotEl);
    ro?.observe(slotEl);

    while (items.length > maxVisible) {
      const dropped = items.pop();
      if (dropped) removeItemNode(dropped, false);
    }

    syncIndices();

    // Commit initial entering style against final stack indices, then promote on next frame
    void slotEl.offsetHeight;
    if (typeof window !== 'undefined' && typeof window.requestAnimationFrame === 'function') {
      window.requestAnimationFrame(() => {
        if (slotEl.getAttribute('data-state') === 'entering') {
          slotEl.setAttribute('data-state', 'open');
        }
        syncGeometry();
      });
    } else {
      slotEl.setAttribute('data-state', 'open');
    }

    return id;
  }

  function clear() {
    items.forEach((item) => removeItemNode(item, true));
    items = [];
    exitTimers.forEach((timer, el) => {
      clearTimeout(timer);
      el.remove();
    });
    exitTimers.clear();
    syncGeometry();
  }

  const onPointerEnter = (e: PointerEvent) => {
    if (!isFinePointerEvent(e) || !items.length) return;
    if (collapseTimer !== null) clearTimeout(collapseTimer);
    hovered = true;
    pauseTimers();
    syncGeometry();
  };

  const onPointerLeave = (e: PointerEvent) => {
    if (!isFinePointerEvent(e)) return;
    if (collapseTimer !== null) clearTimeout(collapseTimer);
    collapseTimer = setTimeout(() => {
      hovered = false;
      syncGeometry();
      resumeTimers();
    }, 120);
  };

  const onTouchExpand = (e: PointerEvent) => {
    if (e.pointerType !== 'touch' || items.length <= 1 || hovered) return;
    if (collapseTimer !== null) clearTimeout(collapseTimer);
    hovered = true;
    pauseTimers();
    syncGeometry();
  };

  const onOutsidePointerDown = (e: PointerEvent) => {
    if (!hovered || e.pointerType !== 'touch') return;
    if (!stackEl.contains(e.target as Node)) {
      hovered = false;
      syncGeometry();
      resumeTimers();
    }
  };

  stackEl.addEventListener('pointerenter', onPointerEnter);
  stackEl.addEventListener('pointerleave', onPointerLeave);
  stackEl.addEventListener('pointerdown', onTouchExpand, { passive: true });
  if (isBrowser()) {
    document.addEventListener('pointerdown', onOutsidePointerDown, { passive: true });
  }

  function destroy() {
    clear();
    ro?.disconnect();
    if (collapseTimer !== null) clearTimeout(collapseTimer);
    stackEl.removeEventListener('pointerenter', onPointerEnter);
    stackEl.removeEventListener('pointerleave', onPointerLeave);
    stackEl.removeEventListener('pointerdown', onTouchExpand);
    if (isBrowser()) {
      document.removeEventListener('pointerdown', onOutsidePointerDown);
    }
  }

  return { push, dismiss, clear, destroy };
}

/* ============================================================================
   4. rAF-COALESCED OVERLAY FLOATING SCROLLBAR CONTROLLER
   ============================================================================ */

/**
 * Mounts an auto-hiding overlay floating scrollbar onto `.optical-scroll-root`.
 * Expects children: `.optical-scroll-viewport`, `.optical-scrollbar`, `.optical-scrollbar-thumb`,
 * and optionally `.optical-scroll-melt`.
 */
export function initOpticalScrollArea(rootEl: HTMLElement): OpticalScrollController | null {
  if (!isBrowser()) return null;

  const viewport = rootEl.querySelector<HTMLElement>(':scope > .optical-scroll-viewport');
  const track = rootEl.querySelector<HTMLElement>(':scope > .optical-scrollbar');
  const thumb = rootEl.querySelector<HTMLElement>(
    ':scope > .optical-scrollbar > .optical-scrollbar-thumb'
  );
  if (!viewport || !track || !thumb) return null;

  const vp: HTMLElement = viewport;
  const tr: HTMLElement = track;
  const th: HTMLElement = thumb;

  let hideTimer: ReturnType<typeof setTimeout> | null = null;
  let updateRafId: number | null = null;
  let dragRafId: number | null = null;
  let isDragging = false;
  let dragStartY = 0;
  let dragStartTop = 0;
  let pendingClientY = 0;

  function wake() {
    rootEl.setAttribute('data-scrolling', 'true');
    if (hideTimer !== null) clearTimeout(hideTimer);
    hideTimer = setTimeout(() => {
      if (!isDragging) rootEl.removeAttribute('data-scrolling');
    }, 850);
  }

  function update() {
    const scrollH = vp.scrollHeight;
    const clientH = vp.clientHeight;
    const maxScroll = Math.max(0, vp.scrollHeight - vp.clientHeight);
    const meltBottom = rootEl.querySelector<HTMLElement>(':scope > .optical-scroll-melt');
    const meltTop = rootEl.querySelector<HTMLElement>(':scope > .optical-scroll-melt-top');
    if (meltBottom) meltBottom.style.opacity = maxScroll > 1 && maxScroll - vp.scrollTop > 6 ? '1' : '0';
    if (meltTop) meltTop.style.opacity = maxScroll > 1 && vp.scrollTop > 6 ? '1' : '0';
    if (clientH <= 0 || maxScroll <= 1) {
      rootEl.setAttribute('data-scrollable', 'false');
      return;
    }

    rootEl.setAttribute('data-scrollable', 'true');
    const trackH = tr.clientHeight || Math.max(clientH - 12, 1);
    const thumbH = Math.max(28, Math.round((clientH / scrollH) * trackH));
    const maxThumbY = Math.max(trackH - thumbH, 0);
    const ratio = Math.min(1, Math.max(0, vp.scrollTop / maxScroll));

    th.style.height = `${thumbH}px`;
    th.style.transform = `translate3d(0, ${(ratio * maxThumbY).toFixed(1)}px, 0)`;
  }

  function scheduleUpdate() {
    if (updateRafId !== null) return;
    updateRafId = window.requestAnimationFrame(() => {
      updateRafId = null;
      update();
    });
  }

  const onScroll = () => {
    scheduleUpdate();
    wake();
  };

  const onThumbDown = (e: PointerEvent) => {
    e.preventDefault();
    e.stopPropagation();
    isDragging = true;
    dragStartY = e.clientY;
    dragStartTop = vp.scrollTop;
    rootEl.setAttribute('data-dragging', 'true');
    try {
      th.setPointerCapture(e.pointerId);
    } catch {
      // Ignore synthetic events without active pointerId
    }
  };

  const applyDrag = () => {
    dragRafId = null;
    if (!isDragging) return;
    const maxScroll = vp.scrollHeight - vp.clientHeight;
    const maxThumbY = Math.max((tr.clientHeight || 1) - th.offsetHeight, 1);
    vp.scrollTop = dragStartTop + ((pendingClientY - dragStartY) / maxThumbY) * maxScroll;
  };

  const onThumbMove = (e: PointerEvent) => {
    if (!isDragging) return;
    pendingClientY = e.clientY;
    if (dragRafId === null) {
      dragRafId = window.requestAnimationFrame(applyDrag);
    }
  };

  const onThumbUp = (e: PointerEvent) => {
    if (!isDragging) return;
    isDragging = false;
    rootEl.removeAttribute('data-dragging');
    try {
      th.releasePointerCapture(e.pointerId);
    } catch {
      // Ignore if pointer capture already released
    }
    wake();
  };

  const onTrackDown = (e: PointerEvent) => {
    if (e.target === th) return;
    const rect = tr.getBoundingClientRect();
    if (rect.height <= 0) return;
    const clickRatio = Math.min(1, Math.max(0, (e.clientY - rect.top) / rect.height));
    vp.scrollTo({
      top: clickRatio * Math.max(0, vp.scrollHeight - vp.clientHeight),
      behavior: 'smooth',
    });
    wake();
  };

  vp.addEventListener('scroll', onScroll, { passive: true });
  th.addEventListener('pointerdown', onThumbDown);
  th.addEventListener('pointermove', onThumbMove);
  th.addEventListener('pointerup', onThumbUp);
  th.addEventListener('pointercancel', onThumbUp);
  tr.addEventListener('pointerdown', onTrackDown);

  let ro: ResizeObserver | null = null;
  let mo: MutationObserver | null = null;
  let rootMo: MutationObserver | null = null;
  if (typeof ResizeObserver !== 'undefined') {
    ro = new ResizeObserver(scheduleUpdate);
    ro.observe(vp);
  }
  if (typeof MutationObserver !== 'undefined') {
    mo = new MutationObserver(scheduleUpdate);
    mo.observe(vp, { childList: true, subtree: true });
    rootMo = new MutationObserver(scheduleUpdate);
    rootMo.observe(rootEl, { childList: true });
  }

  update();

  return {
    update,
    wake,
    destroy() {
      if (hideTimer !== null) clearTimeout(hideTimer);
      if (updateRafId !== null) window.cancelAnimationFrame(updateRafId);
      if (dragRafId !== null) window.cancelAnimationFrame(dragRafId);
      vp.removeEventListener('scroll', onScroll);
      th.removeEventListener('pointerdown', onThumbDown);
      th.removeEventListener('pointermove', onThumbMove);
      th.removeEventListener('pointerup', onThumbUp);
      th.removeEventListener('pointercancel', onThumbUp);
      tr.removeEventListener('pointerdown', onTrackDown);
      ro?.disconnect();
      mo?.disconnect();
      rootMo?.disconnect();
    },
  };
}

/* ============================================================================
   5. GLIDING SEGMENTED CONTROL INDICATOR CONTROLLER
   ============================================================================ */

const segmentedControllers = new WeakMap<HTMLElement, OpticalSegmentedController>();

/**
 * Mounts a smoothly gliding pill indicator inside an `.optical-seg-group` container.
 * - Idempotent: repeated calls on the same element return the existing controller without leaking listeners or breaking transitions
 * - Automatically tracks `.optical-seg-tab[aria-selected="true"]` changes via MutationObserver
 * - Syncs pill geometry on resize or font preset change without initial mount jump
 * - Adds ARIA ArrowLeft / ArrowRight / Home / End keyboard navigation
 */
export function initOpticalSegmentedControl(
  groupEl: HTMLElement
): OpticalSegmentedController | null {
  if (!isBrowser()) return null;

  const existing = segmentedControllers.get(groupEl);
  if (existing) return existing;

  let indicator = groupEl.querySelector<HTMLElement>(':scope > .optical-seg-indicator');
  let createdIndicator = false;
  if (!indicator) {
    indicator = document.createElement('span');
    indicator.className = 'optical-seg-indicator';
    indicator.setAttribute('aria-hidden', 'true');
    groupEl.prepend(indicator);
    createdIndicator = true;
  }

  const ind = indicator;
  let rafId: number | null = null;
  let enableAnimRafId: number | null = null;
  let initialized = false;

  function getTabs(): HTMLElement[] {
    return Array.from(groupEl.querySelectorAll<HTMLElement>('.optical-seg-tab'));
  }

  let destroyed = false;

  function update(animate = true) {
    if (destroyed) return;
    const active =
      groupEl.querySelector<HTMLElement>(
        '.optical-seg-tab[aria-selected="true"], .optical-seg-tab[aria-checked="true"]'
      ) ?? getTabs()[0];

    if (!active) {
      groupEl.setAttribute('data-ready', 'false');
      return;
    }

    const shouldAnimate = initialized && animate;
    groupEl.setAttribute('data-animate', shouldAnimate ? 'true' : 'false');

    const left = active.offsetLeft;
    const top = active.offsetTop;
    const width = active.offsetWidth;
    const height = active.offsetHeight;
    ind.style.transform = `translate3d(${left}px, ${top}px, 0)`;
    ind.style.width = `${width}px`;
    ind.style.height = `${height}px`;
    groupEl.setAttribute('data-ready', 'true');

    if (!initialized) {
      initialized = true;
      enableAnimRafId = window.requestAnimationFrame(() => {
        enableAnimRafId = null;
        if (!destroyed) groupEl.setAttribute('data-animate', 'true');
      });
    }
  }

  function scheduleUpdate(animate = true) {
    if (destroyed) return;
    if (rafId !== null) window.cancelAnimationFrame(rafId);
    rafId = window.requestAnimationFrame(() => {
      rafId = null;
      if (!destroyed) update(animate);
    });
  }

  const onKeyDown = (e: KeyboardEvent) => {
    const tabs = getTabs();
    if (tabs.length < 2) return;
    const currentIdx = tabs.indexOf(document.activeElement as HTMLElement);
    if (currentIdx === -1) return;

    let nextIdx = -1;
    if (e.key === 'ArrowRight') nextIdx = (currentIdx + 1) % tabs.length;
    else if (e.key === 'ArrowLeft') nextIdx = (currentIdx - 1 + tabs.length) % tabs.length;
    else if (e.key === 'Home') nextIdx = 0;
    else if (e.key === 'End') nextIdx = tabs.length - 1;

    if (nextIdx !== -1) {
      e.preventDefault();
      const target = tabs[nextIdx];
      target?.focus();
      target?.click();
    }
  };

  groupEl.addEventListener('keydown', onKeyDown);

  let mo: MutationObserver | null = null;
  if (typeof MutationObserver !== 'undefined') {
    mo = new MutationObserver(() => scheduleUpdate(true));
    mo.observe(groupEl, {
      subtree: true,
      attributes: true,
      attributeFilter: ['aria-selected', 'aria-checked'],
    });
  }

  let ro: ResizeObserver | null = null;
  if (typeof ResizeObserver !== 'undefined') {
    ro = new ResizeObserver(() => scheduleUpdate(false));
    ro.observe(groupEl);
  }

  let lastFont = getOpticalConfig().font;
  const unsubFont = subscribeOpticalConfig((next) => {
    if (next.font !== lastFont) {
      lastFont = next.font;
      scheduleUpdate(false);
    }
  });

  if (document.fonts && typeof document.fonts.ready?.then === 'function') {
    document.fonts.ready.then(() => scheduleUpdate(false)).catch(() => {});
  }

  update(false);

  const controller: OpticalSegmentedController = {
    update,
    destroy() {
      destroyed = true;
      if (rafId !== null) window.cancelAnimationFrame(rafId);
      if (enableAnimRafId !== null) window.cancelAnimationFrame(enableAnimRafId);
      groupEl.removeEventListener('keydown', onKeyDown);
      mo?.disconnect();
      ro?.disconnect();
      unsubFont();
      if (createdIndicator) ind.remove();
      segmentedControllers.delete(groupEl);
    },
  };

  segmentedControllers.set(groupEl, controller);
  return controller;
}

/**
 * Convenience helper to initialize gliding pill indicators on all `.optical-seg-group`
 * elements within `root`. Safe in SSR and idempotent across repeated calls.
 */
export function initAllOpticalSegmentedControls(
  root?: Document | HTMLElement
): () => void {
  if (!isBrowser()) return () => {};
  const target = root ?? document;
  const groups = Array.from(target.querySelectorAll<HTMLElement>('.optical-seg-group'));
  const newlyCreated: OpticalSegmentedController[] = [];

  for (const g of groups) {
    if (!segmentedControllers.has(g)) {
      const ctrl = initOpticalSegmentedControl(g);
      if (ctrl) newlyCreated.push(ctrl);
    }
  }

  return () => {
    newlyCreated.forEach((c) => c.destroy());
  };
}

/* ============================================================================
   6. STEPLESS OPTICAL RANGE SLIDERS (--opt-slider-ratio SYNC)
   ============================================================================ */

const boundOpticalSliders = new WeakMap<HTMLInputElement, () => void>();

/**
 * Syncs an `.optical-slider` input's `--opt-slider-ratio` CSS variable (0..1)
 * so the filled progress track stays locked to the exact thumb center without lag.
 */
export function syncOpticalSlider(input: HTMLInputElement | null | undefined): number {
  if (!input) return 0;
  const min = Number.parseFloat(input.min);
  const max = Number.parseFloat(input.max);
  const val = Number.parseFloat(input.value);
  const lo = Number.isFinite(min) ? min : 0;
  const hi = Number.isFinite(max) ? max : 100;
  const span = hi - lo;
  const ratio =
    span > 0 && Number.isFinite(val)
      ? Math.min(1, Math.max(0, (val - lo) / span))
      : 0;
  input.style.setProperty('--opt-slider-ratio', ratio.toFixed(6));
  return ratio;
}

/**
 * Binds live continuous progress-rail sync on all `.optical-slider` elements
 * inside `root`. Safe in SSR and idempotent across repeated calls.
 */
export function initOpticalSliders(
  root?: Document | HTMLElement
): () => void {
  if (!isBrowser()) return () => {};
  const target = root ?? document;
  const sliders = Array.from(
    target.querySelectorAll<HTMLInputElement>('input[type="range"].optical-slider')
  );
  const newlyBound: Array<[HTMLInputElement, () => void]> = [];

  for (const slider of sliders) {
    syncOpticalSlider(slider);
    if (boundOpticalSliders.has(slider)) continue;

    const onUpdate = () => {
      syncOpticalSlider(slider);
    };
    slider.addEventListener('input', onUpdate);
    slider.addEventListener('change', onUpdate);

    const cleanup = () => {
      slider.removeEventListener('input', onUpdate);
      slider.removeEventListener('change', onUpdate);
      if (boundOpticalSliders.get(slider) === cleanup) {
        boundOpticalSliders.delete(slider);
      }
    };
    boundOpticalSliders.set(slider, cleanup);
    newlyBound.push([slider, cleanup]);
  }

  return () => {
    newlyBound.forEach(([slider, cleanup]) => {
      if (boundOpticalSliders.get(slider) === cleanup) {
        cleanup();
      }
    });
  };
}

