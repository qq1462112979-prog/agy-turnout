import { describe, it, expect } from 'vitest';
import type { JobRecord } from '../../types';
import {
  getStatusMeta,
  formatDuration,
  formatTokens,
  getJobCacheHitRate,
  formatCacheHitRate,
  getVerifyResultBadge,
  getOutOfScopeBadge,
  getJobVerifyBadges,
  canApplyJob,
  canUndoJob,
  canDiscardJob,
  formatShortId,
  isPartialSalvageJob,
  isReapplyJob,
  formatDiffStatCompact,
} from '../format';

function makeJob(overrides: Partial<JobRecord> = {}): JobRecord {
  return {
    job_id: 'job_abcdef123456',
    status: 'completed',
    backend: 'demo',
    mode: 'rw',
    ...overrides,
  };
}

describe('getStatusMeta', () => {
  it('returns known status metadata', () => {
    expect(getStatusMeta('running').label).toBe('运行中');
    expect(getStatusMeta('completed').label).toBe('已完成');
    expect(getStatusMeta('applied').label).toBe('已应用');
    expect(getStatusMeta('failed').label).toBe('失败');
    expect(getStatusMeta('discarded').dotClass).toBe('bg-ink-subtle');
  });

  it('falls back for unknown status preserving the raw label', () => {
    const meta = getStatusMeta('weird_state');
    expect(meta).toEqual({
      label: 'weird_state',
      dotClass: 'bg-ink-muted',
      textClass: 'text-ink-muted',
    });
  });
});

describe('formatDuration', () => {
  it('returns dash for invalid values', () => {
    expect(formatDuration(undefined)).toBe('—');
    expect(formatDuration(null)).toBe('—');
    expect(formatDuration(Number.NaN)).toBe('—');
    expect(formatDuration(Number.POSITIVE_INFINITY)).toBe('—');
    expect(formatDuration(-1)).toBe('—');
  });

  it('formats sub-second, second, and minute ranges', () => {
    expect(formatDuration(0)).toBe('0ms');
    expect(formatDuration(999.4)).toBe('999ms');
    expect(formatDuration(1000)).toBe('1.0s');
    expect(formatDuration(59000)).toBe('59.0s');
    expect(formatDuration(60000)).toBe('1m 0s');
    expect(formatDuration(125500)).toBe('2m 6s');
  });

  it('rounds total seconds first to avoid 1m 60s', () => {
    expect(formatDuration(119_960)).toBe('2m 0s');
    expect(formatDuration(59_960)).toBe('1m 0s');
  });
});

describe('formatTokens', () => {
  it('returns 0 for nullish/NaN', () => {
    expect(formatTokens()).toBe('0');
    expect(formatTokens(null)).toBe('0');
    expect(formatTokens(Number.NaN)).toBe('0');
  });

  it('formats units and boundaries', () => {
    expect(formatTokens(0)).toBe('0');
    expect(formatTokens(42.6)).toBe('43');
    expect(formatTokens(999)).toBe('999');
    expect(formatTokens(1000)).toBe('1.0k');
    expect(formatTokens(12_500)).toBe('12.5k');
    expect(formatTokens(1_000_000)).toBe('1.00M');
    expect(formatTokens(1_234_567)).toBe('1.23M');
  });
});

describe('getJobCacheHitRate', () => {
  it('returns null when job or usage missing', () => {
    expect(getJobCacheHitRate(null)).toBeNull();
    expect(getJobCacheHitRate(undefined)).toBeNull();
    expect(getJobCacheHitRate({ usage: null })).toBeNull();
  });

  it('uses explicit cache_hit_rate and clamps to [0, 1]', () => {
    expect(getJobCacheHitRate({ usage: { cache_hit_rate: 0.42 } })).toBeCloseTo(0.42);
    expect(getJobCacheHitRate({ usage: { cache_hit_rate: 2.5 } })).toBe(1);
    expect(getJobCacheHitRate({ usage: { cache_hit_rate: 0 } })).toBe(0);
  });

  it('falls back to token computation when explicit rate invalid', () => {
    expect(
      getJobCacheHitRate({
        usage: {
          input_tokens: 100,
          output_tokens: 50,
          reasoning_tokens: 50,
          cache_read_tokens: 100,
        },
      }),
    ).toBeCloseTo(100 / 300);
    // total_tokens takes priority over component sum
    expect(
      getJobCacheHitRate({
        usage: { total_tokens: 100, cache_read_tokens: 300 },
      }),
    ).toBeCloseTo(300 / 400);
    // negative explicit rate falls back to computed value
    expect(
      getJobCacheHitRate({
        usage: { cache_hit_rate: -1, total_tokens: 50, cache_read_tokens: 50 },
      }),
    ).toBeCloseTo(0.5);
  });

  it('returns null when denominator is zero', () => {
    expect(getJobCacheHitRate({ usage: { input_tokens: 0, output_tokens: 0 } })).toBeNull();
    expect(getJobCacheHitRate({ usage: { total_tokens: 0, cache_read_tokens: 0 } })).toBeNull();
  });
});

describe('formatCacheHitRate', () => {
  it('returns dash for invalid values', () => {
    expect(formatCacheHitRate(null)).toBe('—');
    expect(formatCacheHitRate(undefined)).toBe('—');
    expect(formatCacheHitRate(Number.NaN)).toBe('—');
    expect(formatCacheHitRate(-0.1)).toBe('—');
  });

  it('formats percentages clamped at 100%', () => {
    expect(formatCacheHitRate(0)).toBe('0.0%');
    expect(formatCacheHitRate(0.12345)).toBe('12.3%');
    expect(formatCacheHitRate(1)).toBe('100.0%');
    expect(formatCacheHitRate(1.5)).toBe('100.0%');
  });
});

describe('verify and scope badges', () => {
  it('returns null for missing verify result', () => {
    expect(getVerifyResultBadge(null)).toBeNull();
    expect(getVerifyResultBadge(undefined)).toBeNull();
  });

  it('builds passed badges with and without command', () => {
    expect(
      getVerifyResultBadge({
        command: 'npm test',
        exit_code: 0,
        passed: true,
        output: '',
      }),
    ).toEqual({
      key: 'VERIFY_PASSED',
      label: '验证通过',
      tone: 'success',
      title: '验证命令通过：npm test',
    });
    expect(
      getVerifyResultBadge({ command: '', exit_code: 0, passed: true, output: '' })?.title,
    ).toBe('验证命令通过');
  });

  it('builds failed badges for exit codes and timeout', () => {
    expect(
      getVerifyResultBadge({ command: 'lint', exit_code: 2, passed: false, output: '' }),
    ).toEqual({
      key: 'VERIFY_FAILED',
      label: '验证未过',
      tone: 'danger',
      title: '验证命令未通过（exit=2）：lint',
    });
    expect(
      getVerifyResultBadge({ command: '', exit_code: null, passed: false, output: '' })?.title,
    ).toBe('验证命令未通过（exit=n/a）');
    expect(
      getVerifyResultBadge({
        command: '',
        exit_code: 1,
        passed: false,
        output: '',
        timed_out: true,
      })?.title,
    ).toBe('验证命令超时');
  });

  it('builds out-of-scope badge only when files exist', () => {
    expect(getOutOfScopeBadge({ out_of_scope_files: [] })).toBeNull();
    expect(getOutOfScopeBadge({})).toBeNull();
    expect(getOutOfScopeBadge({ out_of_scope_files: ['a.ts', 'b.ts'] })).toEqual({
      key: 'OUT_OF_SCOPE_EDIT',
      label: '越界',
      tone: 'warning',
      title: '越界文件：a.ts、b.ts',
    });
  });

  it('combines job badges in order', () => {
    const job = makeJob({
      out_of_scope_files: ['x.ts'],
      verify_result: { command: 'test', exit_code: 0, passed: true, output: '' },
    });
    const badges = getJobVerifyBadges(job);
    expect(badges.map((b) => b.key)).toEqual(['OUT_OF_SCOPE_EDIT', 'VERIFY_PASSED']);
    expect(getJobVerifyBadges(makeJob({}))).toEqual([]);
  });
});

describe('canApplyJob', () => {
  it('rejects read-only and handed-off jobs even with can_apply=true', () => {
    expect(canApplyJob(makeJob({ mode: 'ro', can_apply: true }))).toBe(false);
    expect(canApplyJob(makeJob({ worktree_handed_off_to: 'other', can_apply: true }))).toBe(false);
  });

  it('rejects empty changed_files unless partial or recoverable flags exist', () => {
    expect(
      canApplyJob(makeJob({ changed_files: [], can_apply: true })),
    ).toBe(false);
    expect(
      canApplyJob(makeJob({ changed_files: [], partial_changes: true, can_apply: true })),
    ).toBe(true);
    expect(
      canApplyJob(
        makeJob({ changed_files: [], has_recoverable_changes: true, can_apply: true }),
      ),
    ).toBe(true);
  });

  it('honors explicit can_apply boolean for failed/timeout partial salvage and verify failure', () => {
    expect(
      canApplyJob(
        makeJob({
          status: 'failed',
          partial_changes: true,
          has_recoverable_changes: true,
          can_apply: true,
        }),
      ),
    ).toBe(true);
    expect(
      canApplyJob(
        makeJob({
          status: 'timed_out',
          partial_changes: true,
          can_apply: true,
          verify_result: { command: 'test', exit_code: 1, passed: false, output: '' },
        }),
      ),
    ).toBe(true);
    expect(canApplyJob(makeJob({ status: 'completed', can_apply: false }))).toBe(false);
  });

  it('derives applicability implicitly from worktree, changes, and status', () => {
    expect(
      canApplyJob(makeJob({ status: 'completed', worktree_path: '.wt', changed_files: ['a.ts'] })),
    ).toBe(true);
    expect(
      canApplyJob(makeJob({ status: 'timed_out', use_worktree: true, changed_files: ['a.ts'] })),
    ).toBe(true);
    expect(
      canApplyJob(makeJob({ status: 'reverted', worktree_path: '.wt', changed_files: ['a.ts'] })),
    ).toBe(true);
    expect(
      canApplyJob(makeJob({ status: 'stopped', worktree_path: '.wt', partial_changes: true })),
    ).toBe(true);
    // Verify failure does not block implicit apply either.
    expect(
      canApplyJob(
        makeJob({
          status: 'completed',
          worktree_path: '.wt',
          changed_files: ['a.ts'],
          verify_result: { command: 'test', exit_code: 1, passed: false, output: '' },
        }),
      ),
    ).toBe(true);
    // Failed status is not implicitly applicable even with recoverable changes.
    expect(
      canApplyJob(
        makeJob({
          status: 'failed',
          worktree_path: '.wt',
          changed_files: ['a.ts'],
          has_recoverable_changes: true,
        }),
      ),
    ).toBe(false);
    // Applied / running are not applicable.
    expect(
      canApplyJob(makeJob({ status: 'applied', worktree_path: '.wt', changed_files: ['a.ts'] })),
    ).toBe(false);
    expect(
      canApplyJob(makeJob({ status: 'running', worktree_path: '.wt', changed_files: ['a.ts'] })),
    ).toBe(false);
    // Missing worktree.
    expect(canApplyJob(makeJob({ status: 'completed', changed_files: ['a.ts'] }))).toBe(false);
    // Empty changed files without partial flag.
    expect(
      canApplyJob(makeJob({ status: 'timed_out', worktree_path: '.wt', changed_files: [] })),
    ).toBe(false);
  });

  it('classifies partial salvage and reapply jobs', () => {
    expect(
      isPartialSalvageJob(
        makeJob({ status: 'timed_out', worktree_path: '.wt', changed_files: ['a.ts'] }),
      ),
    ).toBe(true);
    expect(
      isPartialSalvageJob(
        makeJob({ status: 'stopped', worktree_path: '.wt', partial_changes: true }),
      ),
    ).toBe(true);
    expect(
      isPartialSalvageJob(
        makeJob({ status: 'completed', worktree_path: '.wt', changed_files: ['a.ts'] }),
      ),
    ).toBe(false);
    expect(
      isReapplyJob(
        makeJob({ status: 'reverted', worktree_path: '.wt', changed_files: ['a.ts'] }),
      ),
    ).toBe(true);
    expect(
      isReapplyJob(
        makeJob({ status: 'reverted', worktree_path: '.wt', changed_files: [], can_apply: false }),
      ),
    ).toBe(false);
  });
});

describe('canUndoJob', () => {
  it('rejects ro mode and honors explicit can_undo', () => {
    expect(canUndoJob(makeJob({ mode: 'ro', status: 'applied', can_undo: true }))).toBe(false);
    expect(canUndoJob(makeJob({ status: 'completed', can_undo: true }))).toBe(true);
    expect(canUndoJob(makeJob({ status: 'applied', can_undo: false }))).toBe(false);
  });

  it('falls back to applied status', () => {
    expect(canUndoJob(makeJob({ status: 'applied' }))).toBe(true);
    expect(canUndoJob(makeJob({ status: 'completed' }))).toBe(false);
    expect(canUndoJob(makeJob({ status: 'reverted' }))).toBe(false);
  });
});

describe('canDiscardJob', () => {
  it('honors explicit can_discard', () => {
    expect(canDiscardJob(makeJob({ status: 'running', can_discard: true }))).toBe(true);
    expect(canDiscardJob(makeJob({ status: 'completed', can_discard: false }))).toBe(false);
  });

  it('derives from worktree and terminal statuses', () => {
    for (const status of ['completed', 'reverted', 'timed_out', 'stopped', 'failed'] as const) {
      expect(canDiscardJob(makeJob({ status, worktree_path: '.wt' }))).toBe(true);
    }
    expect(canDiscardJob(makeJob({ status: 'applied', worktree_path: '.wt' }))).toBe(false);
    expect(canDiscardJob(makeJob({ status: 'running', use_worktree: true }))).toBe(false);
    expect(canDiscardJob(makeJob({ status: 'completed' }))).toBe(false);
  });
});

describe('formatShortId', () => {
  it('takes first 8 chars of trailing segment when long enough', () => {
    expect(formatShortId('job_abcdef123456')).toBe('abcdef12');
    expect(formatShortId('job_1234567')).toBe('1234567');
  });

  it('falls back to first 12 chars when tail is short', () => {
    expect(formatShortId('job_abc')).toBe('job_abc');
    expect(formatShortId('abc')).toBe('abc');
    expect(formatShortId('abcdefghijklmnop')).toBe('abcdefgh');
  });
});

describe('formatDiffStatCompact', () => {
  it('formats fingerprint summary and ignores empty', () => {
    expect(formatDiffStatCompact(null)).toBe('');
    expect(
      formatDiffStatCompact({
        files_changed: 0,
        total_added: 0,
        total_deleted: 0,
        files: [],
      }),
    ).toBe('');
    expect(
      formatDiffStatCompact({
        files_changed: 2,
        total_added: 10,
        total_deleted: 3,
        files: [],
      }),
    ).toBe('+10/-3 · 2文件');
  });
});
