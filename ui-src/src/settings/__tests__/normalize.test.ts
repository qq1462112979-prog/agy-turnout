import { describe, it, expect } from 'vitest';
import type { RoutingConfig } from '../../types';
import {
  timeoutConflictMessage,
  normalizeRouteTarget,
  cloneRouting,
  routingEqual,
  sanitizeOptionChoices,
  sanitizeOptionSpecs,
  sanitizeSecretSpecs,
  sanitizeAdapterSchema,
  sanitizeBackends,
  sanitizeSecretsMap,
  sanitizeSecretSlots,
  sanitizeModelChoicesMap,
} from '../normalize';

describe('timeoutConflictMessage', () => {
  it('returns null when hard timeout is unlimited or >= idle', () => {
    expect(timeoutConflictMessage(300, 0)).toBeNull();
    expect(timeoutConflictMessage(90, 300)).toBeNull();
    expect(timeoutConflictMessage(180, 180)).toBeNull();
  });

  it('returns conflict message when idle exceeds hard timeout', () => {
    const msg = timeoutConflictMessage(300, 180);
    expect(msg).not.toBeNull();
    expect(msg).toContain('300s');
    expect(msg).toContain('180s');
    expect(msg).toContain('静默超时');
  });
});

describe('normalizeRouteTarget', () => {
  it('trims object targets and falls back for missing backend', () => {
    expect(normalizeRouteTarget({ backend: '  codex ', model: '  gpt ' }, 'auto')).toEqual({
      backend: 'codex',
      model: 'gpt',
    });
    expect(normalizeRouteTarget({ model: 'm' }, 'fallback')).toEqual({
      backend: 'fallback',
      model: 'm',
    });
    expect(normalizeRouteTarget({ backend: '   ', model: 42 }, 'auto')).toEqual({
      backend: 'auto',
      model: '',
    });
  });

  it('clears model for follow_cheap targets', () => {
    expect(normalizeRouteTarget({ backend: 'follow_cheap', model: 'ignored' }, 'auto')).toEqual({
      backend: 'follow_cheap',
      model: '',
    });
  });

  it('accepts string shorthand and falls back for invalid values', () => {
    expect(normalizeRouteTarget('  claude ', 'auto')).toEqual({ backend: 'claude', model: '' });
    expect(normalizeRouteTarget('', 'auto')).toEqual({ backend: 'auto', model: '' });
    expect(normalizeRouteTarget(null, 'follow_cheap')).toEqual({
      backend: 'follow_cheap',
      model: '',
    });
    expect(normalizeRouteTarget(123, 'auto')).toEqual({ backend: 'auto', model: '' });
    expect(normalizeRouteTarget(['x'], 'auto')).toEqual({ backend: 'auto', model: '' });
  });
});

describe('cloneRouting and routingEqual', () => {
  const routing: RoutingConfig = {
    cheap: { backend: 'a', model: 'm1' },
    strong: { backend: 'b', model: 'm2' },
    ro: { backend: 'follow_cheap', model: '' },
  };

  it('deep clones routing without shared references', () => {
    const cloned = cloneRouting(routing);
    expect(cloned).toEqual(routing);
    cloned.cheap.model = 'changed';
    expect(routing.cheap.model).toBe('m1');
    expect(routingEqual(routing, cloned)).toBe(false);
  });

  it('compares every field', () => {
    expect(routingEqual(routing, cloneRouting(routing))).toBe(true);
    expect(routingEqual(routing, { ...routing, cheap: { backend: 'a', model: 'x' } })).toBe(false);
    expect(routingEqual(routing, { ...routing, strong: { backend: 'x', model: 'm2' } })).toBe(
      false,
    );
    expect(routingEqual(routing, { ...routing, ro: { backend: 'follow_cheap', model: 'x' } })).toBe(
      false,
    );
  });
});

describe('sanitizeOptionChoices', () => {
  it('returns empty array for non-arrays', () => {
    expect(sanitizeOptionChoices(null)).toEqual([]);
    expect(sanitizeOptionChoices({})).toEqual([]);
  });

  it('filters invalid entries, dedupes by value, and fills labels', () => {
    const result = sanitizeOptionChoices([
      null,
      'str',
      { value: 1, label: 'num' },
      { value: 'a', label: 'Alpha' },
      { value: 'a', label: 'Duplicate' },
      { value: 'b', label: '   ' },
      { value: 'c' },
    ]);
    expect(result).toEqual([
      { value: 'a', label: 'Alpha' },
      { value: 'b', label: 'b' },
      { value: 'c', label: 'c' },
    ]);
  });
});

describe('sanitizeOptionSpecs', () => {
  it('sanitizes, dedupes, trims keys, and applies defaults', () => {
    const result = sanitizeOptionSpecs([
      null,
      { label: 'no key' },
      { key: '  ', label: 'blank key' },
      {
        key: ' mode ',
        label: 'Mode',
        kind: 'select',
        default: 'fast',
        choices: [{ value: 'fast', label: 'Fast' }],
        placeholder: 'pick one',
        hint: 'hint text',
      },
      { key: 'mode', label: 'Dup' },
      { key: 'flag' },
      {
        key: 'weird',
        label: '',
        kind: 'unknown-kind',
        placeholder: 123,
        hint: null,
        choices: 'not-array',
      },
    ]);

    expect(result).toEqual([
      {
        key: 'mode',
        label: 'Mode',
        kind: 'select',
        default: 'fast',
        choices: [{ value: 'fast', label: 'Fast' }],
        placeholder: 'pick one',
        hint: 'hint text',
      },
      { key: 'flag', label: 'flag', kind: 'text' },
      { key: 'weird', label: 'weird', kind: 'unknown-kind' },
    ]);
    expect('default' in result[1]!).toBe(false);
    expect('choices' in result[1]!).toBe(false);
  });

  it('preserves own default property even if undefined', () => {
    const result = sanitizeOptionSpecs([{ key: 'x', default: undefined }]);
    expect(Object.prototype.hasOwnProperty.call(result[0], 'default')).toBe(true);
  });
});

describe('sanitizeSecretSpecs', () => {
  it('sanitizes and dedupes secret specs', () => {
    const result = sanitizeSecretSpecs([
      null,
      { key: '  ' },
      { key: ' API_KEY ', label: 'API Key', required_for_headless: true, hint: 'get one' },
      { key: 'API_KEY', label: 'Dup' },
      { key: 'TOKEN', label: '', required_for_headless: 'yes', hint: 5 },
    ]);
    expect(result).toEqual([
      { key: 'API_KEY', label: 'API Key', required_for_headless: true, hint: 'get one' },
      { key: 'TOKEN', label: 'TOKEN' },
    ]);
  });

  it('returns empty for non-array', () => {
    expect(sanitizeSecretSpecs('nope')).toEqual([]);
  });
});

describe('sanitizeAdapterSchema', () => {
  it('rejects null, arrays, and primitives', () => {
    expect(sanitizeAdapterSchema(null)).toBeNull();
    expect(sanitizeAdapterSchema([])).toBeNull();
    expect(sanitizeAdapterSchema('x')).toBeNull();
  });

  it('normalizes schema with sanitized children and display name fallback', () => {
    const result = sanitizeAdapterSchema({
      type: 'codex',
      display_name: '  ',
      options: [{ key: 'a' }],
      secrets: [{ key: 'S' }],
    });
    expect(result).toEqual({
      type: 'codex',
      display_name: 'codex',
      options: [{ key: 'a', label: 'a', kind: 'text' }],
      secrets: [{ key: 'S', label: 'S' }],
    });
  });

  it('uses provided display name and empty type fallback', () => {
    expect(sanitizeAdapterSchema({ display_name: 'My Adapter' })).toEqual({
      type: '',
      display_name: 'My Adapter',
      options: [],
      secrets: [],
    });
  });
});

describe('sanitizeBackends', () => {
  it('returns empty for non-array and filters invalid names', () => {
    expect(sanitizeBackends({})).toEqual([]);
    expect(sanitizeBackends([null, 'x', { name: '  ' }, { type: 'no-name' }])).toEqual([]);
  });

  it('normalizes backend summary fields with defensive fallbacks', () => {
    const result = sanitizeBackends([
      {
        name: 'demo',
        type: 'cli',
        enabled: true,
        available: 'yes',
        resolved_command: 'demo-cli',
        models: { cheap: 'c', strong: 5 },
        default_model: 'm',
        mode_options: { fast: true },
        env_present: { KEY_A: true, KEY_B: 'true', KEY_C: 1 },
        reason: 'ok',
      },
      {
        name: 'minimal',
        models: ['bad'],
        mode_options: ['bad'],
        env_present: ['bad'],
      },
    ]);

    expect(result).toHaveLength(2);
    expect(result[0]).toEqual({
      name: 'demo',
      type: 'cli',
      enabled: true,
      available: false,
      resolved_command: 'demo-cli',
      models: { cheap: 'c', strong: '' },
      default_model: 'm',
      mode_options: { fast: true },
      env_present: { KEY_A: true, KEY_B: false, KEY_C: false },
      reason: 'ok',
    });
    expect(result[1]).toEqual({
      name: 'minimal',
      type: '',
      enabled: false,
      available: false,
      resolved_command: null,
      models: { cheap: '', strong: '' },
      default_model: undefined,
      mode_options: {},
      env_present: {},
      reason: null,
    });
  });
});

describe('sanitizeSecretsMap', () => {
  it('rejects invalid container shapes', () => {
    expect(sanitizeSecretsMap(null)).toEqual({});
    expect(sanitizeSecretsMap([])).toEqual({});
    expect(sanitizeSecretsMap('x')).toEqual({});
  });

  it('normalizes entries and skips non-object values', () => {
    const result = sanitizeSecretsMap({
      A: { configured: true, source: 'env' },
      B: { configured: 'true', source: 5 },
      C: null,
      D: ['x'],
    });
    expect(result).toEqual({
      A: { configured: true, source: 'env' },
      B: { configured: false, source: 'none' },
    });
  });
});

describe('sanitizeSecretSlots', () => {
  it('filters slots missing required fields and trims them', () => {
    const result = sanitizeSecretSlots([
      null,
      [],
      { id: ' ', backend: 'b', env_key: 'K' },
      { id: '1', backend: '', env_key: 'K' },
      { id: '2', backend: 'b', env_key: '  ' },
      {
        id: ' sec_1 ',
        backend: ' demo ',
        env_key: ' API_KEY ',
        label: 'Primary',
        active: true,
        configured: true,
        source: 'env',
        updated_at: 1234.5,
      },
      {
        id: 'sec_2',
        backend: 'demo',
        env_key: 'OTHER',
        label: '',
        active: 'yes',
        configured: 1,
        updated_at: 'bad',
      },
    ]);

    expect(result).toEqual([
      {
        id: 'sec_1',
        backend: 'demo',
        env_key: 'API_KEY',
        label: 'Primary',
        active: true,
        configured: true,
        source: 'vault',
        updated_at: 1234.5,
      },
      {
        id: 'sec_2',
        backend: 'demo',
        env_key: 'OTHER',
        label: 'OTHER',
        active: false,
        configured: false,
        source: 'vault',
        updated_at: undefined,
      },
    ]);
  });

  it('returns empty for non-array', () => {
    expect(sanitizeSecretSlots({})).toEqual([]);
  });
});

describe('sanitizeModelChoicesMap', () => {
  it('rejects invalid containers and non-array values', () => {
    expect(sanitizeModelChoicesMap(null)).toEqual({});
    expect(sanitizeModelChoicesMap([])).toEqual({});
    expect(sanitizeModelChoicesMap({ a: 'x', b: {} })).toEqual({});
  });

  it('keeps only non-empty string entries and preserves empty arrays', () => {
    const result = sanitizeModelChoicesMap({
      demo: ['m1', '', '   ', 3, null, ' m2 '],
      empty: [],
    });
    expect(result).toEqual({
      demo: ['m1', ' m2 '],
      empty: [],
    });
  });
});
