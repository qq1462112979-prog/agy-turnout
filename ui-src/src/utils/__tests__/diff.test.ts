import { describe, it, expect } from 'vitest';
import { parseUnifiedDiff } from '../diff';

describe('parseUnifiedDiff', () => {
  it('parses an added file with hunk stats', () => {
    const raw = [
      'diff --git a/src/new.ts b/src/new.ts',
      'new file mode 100644',
      'index 0000000..1111111',
      '--- /dev/null',
      '+++ b/src/new.ts',
      '@@ -0,0 +1,2 @@',
      '+export const a = 1;',
      '+export const b = 2;',
    ].join('\n');

    const bundle = parseUnifiedDiff(raw);
    expect(bundle.truncated).toBe(false);
    expect(bundle.files).toHaveLength(1);
    const file = bundle.files[0];
    expect(file).toMatchObject({
      path: 'src/new.ts',
      basename: 'new.ts',
      dir: 'src',
      kind: 'added',
      added: 2,
      deleted: 0,
    });
    expect(bundle.totalAdded).toBe(2);
    expect(bundle.totalDeleted).toBe(0);
    expect(bundle.byPath['src/new.ts']).toBe(file);
  });

  it('parses a modified file and ignores content lines that look like headers', () => {
    const raw = [
      'diff --git a/README.md b/README.md',
      '--- a/README.md',
      '+++ b/README.md',
      '@@ -1,3 +1,4 @@',
      ' line1',
      '-old',
      '+++not-a-header',
      '---also-content',
      ' line3',
    ].join('\n');

    const bundle = parseUnifiedDiff(raw);
    expect(bundle.files).toHaveLength(1);
    const file = bundle.files[0];
    expect(file?.path).toBe('README.md');
    expect(file?.kind).toBe('modified');
    expect(file?.added).toBe(1);
    expect(file?.deleted).toBe(2);
  });

  it('parses a deleted file', () => {
    const raw = [
      'diff --git a/old/legacy.ts b/old/legacy.ts',
      'deleted file mode 100644',
      '--- a/old/legacy.ts',
      '+++ /dev/null',
      '@@ -1,2 +0,0 @@',
      '-one',
      '-two',
    ].join('\n');

    const bundle = parseUnifiedDiff(raw);
    expect(bundle.files).toHaveLength(1);
    expect(bundle.files[0]).toMatchObject({
      path: 'old/legacy.ts',
      basename: 'legacy.ts',
      dir: 'old',
      kind: 'deleted',
      added: 0,
      deleted: 2,
    });
    expect(bundle.totalDeleted).toBe(2);
  });

  it('parses multi-file bundles and aggregates total stats', () => {
    const raw = [
      'diff --git a/a.ts b/a.ts',
      '--- a/a.ts',
      '+++ b/a.ts',
      '@@ -1 +1,2 @@',
      '-old',
      '+new1',
      '+new2',
      'diff --git a/dir/b.ts b/dir/b.ts',
      'new file mode 100644',
      '--- /dev/null',
      '+++ b/dir/b.ts',
      '@@ -0,0 +1 @@',
      '+hello',
    ].join('\n');

    const bundle = parseUnifiedDiff(raw);
    expect(bundle.files.map((f) => f.path)).toEqual(['a.ts', 'dir/b.ts']);
    expect(bundle.byPath['a.ts']?.kind).toBe('modified');
    expect(bundle.byPath['dir/b.ts']?.kind).toBe('added');
    expect(bundle.files[0]).toMatchObject({ added: 2, deleted: 1 });
    expect(bundle.files[1]).toMatchObject({ added: 1, deleted: 0, dir: 'dir', basename: 'b.ts' });
    expect(bundle.totalAdded).toBe(3);
    expect(bundle.totalDeleted).toBe(1);
  });

  it('counts hunk lines using explicit counts and trailing no-newline markers', () => {
    const raw = [
      'diff --git a/x.ts b/x.ts',
      '--- a/x.ts',
      '+++ b/x.ts',
      '@@ -1,2 +1,2 @@',
      '-a',
      '\\ No newline at end of file',
      '+b',
      ' ctx',
    ].join('\r\n');

    const bundle = parseUnifiedDiff(raw);
    expect(bundle.files[0]).toMatchObject({ added: 1, deleted: 1, path: 'x.ts' });
  });

  it('handles quoted, backslash, and leading-slash paths in git headers', () => {
    const raw = [
      'diff --git "a/src/quoted.ts" "b/src/quoted.ts"',
      '--- "a/src/quoted.ts"',
      '+++ "b/src/quoted.ts"',
      '@@ -1 +1 @@',
      '-a',
      '+b',
    ].join('\n');

    const bundle = parseUnifiedDiff(raw);
    expect(bundle.files[0]).toMatchObject({
      path: 'src/quoted.ts',
      basename: 'quoted.ts',
      dir: 'src',
    });

    const winRaw = [
      'diff --git a\\src\\win.ts b\\src\\win.ts',
      '@@ -1 +1 @@',
      '-x',
      '+y',
    ].join('\n');
    const winBundle = parseUnifiedDiff(winRaw);
    expect(winBundle.files[0]?.basename).toBe('win.ts');
  });

  it('uses fallbackFiles when the diff has no file headers', () => {
    const raw = ['@@ -1,2 +1,2 @@', '-old', '+new', ' same'].join('\n');
    const bundle = parseUnifiedDiff(raw, ['src/fallback.ts']);
    expect(bundle.files).toHaveLength(1);
    expect(bundle.files[0]).toMatchObject({
      path: 'src/fallback.ts',
      basename: 'fallback.ts',
      dir: 'src',
      kind: 'modified',
      added: 1,
      deleted: 1,
    });
  });

  it('uses "diff" as path when fallbackFiles is absent and diff lacks headers', () => {
    const bundle = parseUnifiedDiff('@@ -1 +1 @@\n-a\n+b');
    expect(bundle.files[0]).toMatchObject({
      path: 'diff',
      basename: 'diff',
      dir: '',
      added: 1,
      deleted: 1,
    });
  });

  it('returns empty bundle for empty or whitespace-only diff', () => {
    const bundle = parseUnifiedDiff('', ['ignored.ts']);
    expect(bundle.files).toEqual([]);
    expect(bundle.byPath).toEqual({});
    expect(bundle.totalAdded).toBe(0);
    expect(bundle.totalDeleted).toBe(0);
    expect(bundle.truncated).toBe(false);
  });

  it('parses non-git unified diff headers', () => {
    const raw = ['--- a/src/one.ts', '+++ b/src/one.ts', '@@ -1 +1 @@', '-a', '+b'].join('\n');
    const bundle = parseUnifiedDiff(raw);
    // Header section creates the current file; path normalizes to src/one.ts.
    expect(bundle.files.length).toBeGreaterThanOrEqual(1);
    const withStats = bundle.files.find((f) => f.path === 'src/one.ts');
    expect(withStats).toBeDefined();
  });

  it('marks truncated when exceeding MAX_DIFF_LINES', () => {
    const content = Array.from({ length: 5005 }, (_, i) => `+line ${i}`).join('\n');
    const raw = [
      'diff --git a/big.ts b/big.ts',
      'new file mode 100644',
      '--- /dev/null',
      '+++ b/big.ts',
      '@@ -0,0 +1,5005 @@',
      content,
    ].join('\n');
    const bundle = parseUnifiedDiff(raw);
    expect(bundle.truncated).toBe(true);
    expect(bundle.files[0]?.added).toBeLessThanOrEqual(5000);
    expect(bundle.files[0]?.added).toBeGreaterThan(4900);
  });
});
