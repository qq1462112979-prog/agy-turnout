export type FileChangeKind = 'added' | 'modified' | 'deleted';

export interface ParsedFileDiff {
  path: string;
  basename: string;
  dir: string;
  kind: FileChangeKind;
  added: number;
  deleted: number;
  lines: string[];
}

export interface ParsedDiffBundle {
  files: ParsedFileDiff[];
  totalAdded: number;
  totalDeleted: number;
  byPath: Record<string, ParsedFileDiff>;
  /** True when the raw diff exceeded the safe parse bound and was truncated. */
  truncated?: boolean;
}

const MAX_DIFF_CHARS = 1_000_000;
const MAX_DIFF_LINES = 5000;

function splitPath(filePath: string): { basename: string; dir: string } {
  const normalized = filePath.replace(/\\/g, '/').replace(/^\/+/, '');
  const idx = normalized.lastIndexOf('/');
  if (idx < 0) {
    return { basename: normalized, dir: '' };
  }
  return {
    basename: normalized.slice(idx + 1),
    dir: normalized.slice(0, idx),
  };
}

function normalizeGitPath(raw: string): string {
  const trimmed = raw.trim().replace(/^"(.*)"$/, '$1');
  if (trimmed.startsWith('a/') || trimmed.startsWith('b/')) {
    return trimmed.slice(2);
  }
  return trimmed;
}

/**
 * Parse a unified git diff into per-file sections with line delta counts (+added / -deleted).
 */
export function parseUnifiedDiff(rawDiff: string, fallbackFiles?: string[]): ParsedDiffBundle {
  const files: ParsedFileDiff[] = [];
  const byPath: Record<string, ParsedFileDiff> = {};
  const normalized = (rawDiff || '').replace(/\r\n/g, '\n').trimEnd();
  let truncated = false;
  let text = normalized;

  if (text.length > MAX_DIFF_CHARS) {
    truncated = true;
    const lastBreak = text.lastIndexOf('\n', MAX_DIFF_CHARS);
    text = text.slice(0, lastBreak > 0 ? lastBreak : MAX_DIFF_CHARS);
  }

  if (text) {
    const allLines = text.split('\n');
    let lines = allLines;
    if (allLines.length > MAX_DIFF_LINES) {
      truncated = true;
      lines = allLines.slice(0, MAX_DIFF_LINES);
    }
    let current: ParsedFileDiff | null = null;
    let oldRemaining = 0;
    let newRemaining = 0;

    const resetHunk = () => {
      oldRemaining = 0;
      newRemaining = 0;
    };

    const flush = () => {
      if (!current) return;
      files.push(current);
      byPath[current.path] = current;
      current = null;
      resetHunk();
    };

    const ensureCurrent = () => {
      if (current) return;
      const fallbackPath = fallbackFiles?.[0] || 'diff';
      const { basename, dir } = splitPath(fallbackPath);
      current = {
        path: fallbackPath,
        basename,
        dir,
        kind: 'modified',
        added: 0,
        deleted: 0,
        lines: [],
      };
    };

    for (const line of lines) {
      if (line.startsWith('diff --git ')) {
        flush();
        const match = /^diff --git\s+(.+?)\s+(.+)$/.exec(line);
        const targetRaw = match?.[2] ?? line.slice('diff --git '.length);
        const path = normalizeGitPath(targetRaw);
        const { basename, dir } = splitPath(path);
        current = {
          path,
          basename,
          dir,
          kind: 'modified',
          added: 0,
          deleted: 0,
          lines: [line],
        };
        continue;
      }

      const hunkActive = oldRemaining > 0 || newRemaining > 0;

      if (!hunkActive && line.startsWith('--- ')) {
        const afterGitHeader = Boolean(current && current.lines[0]?.startsWith('diff --git '));
        if (!afterGitHeader) {
          const path = normalizeGitPath(line.slice(4));
          flush();
          if (path && path !== '/dev/null') {
            const { basename, dir } = splitPath(path);
            current = {
              path,
              basename,
              dir,
              kind: 'modified',
              added: 0,
              deleted: 0,
              lines: [line],
            };
            continue;
          }
        }
      }

      if (!hunkActive && !current && (line.startsWith('--- ') || line.startsWith('+++ '))) {
        const path = normalizeGitPath(line.slice(4));
        if (path && path !== '/dev/null') {
          const { basename, dir } = splitPath(path);
          current = {
            path,
            basename,
            dir,
            kind: 'modified',
            added: 0,
            deleted: 0,
            lines: [line],
          };
          continue;
        }
      }

      ensureCurrent();
      if (!current) continue;
      current.lines.push(line);

      if (line.startsWith('@@')) {
        const hunkMatch = /^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@/.exec(line);
        if (hunkMatch) {
          oldRemaining = hunkMatch[2] === undefined ? 1 : Number(hunkMatch[2]);
          newRemaining = hunkMatch[4] === undefined ? 1 : Number(hunkMatch[4]);
        } else {
          resetHunk();
        }
        continue;
      }

      if (hunkActive) {
        // Hunk body: '+++ ' / '--- ' here are added/removed content lines, not file headers.
        if (line.startsWith('+')) {
          current.added += 1;
          if (newRemaining > 0) newRemaining -= 1;
        } else if (line.startsWith('-')) {
          current.deleted += 1;
          if (oldRemaining > 0) oldRemaining -= 1;
        } else if (line.startsWith(' ')) {
          if (oldRemaining > 0) oldRemaining -= 1;
          if (newRemaining > 0) newRemaining -= 1;
        } else if (line.startsWith('\\')) {
          // "\ No newline at end of file" consumes no hunk line.
        } else if (line === '') {
          if (oldRemaining > 0) oldRemaining -= 1;
          if (newRemaining > 0) newRemaining -= 1;
        }
        continue;
      }

      if (line.startsWith('new file mode ') || line === '--- /dev/null') {
        current.kind = 'added';
      } else if (line.startsWith('deleted file mode ') || line === '+++ /dev/null') {
        current.kind = 'deleted';
      } else if (line.startsWith('+++ b/')) {
        const nextPath = normalizeGitPath(line.slice(4));
        if (nextPath && nextPath !== '/dev/null') {
          const { basename, dir } = splitPath(nextPath);
          current.path = nextPath;
          current.basename = basename;
          current.dir = dir;
        }
      } else if (line.startsWith('+') && !line.startsWith('+++')) {
        current.added += 1;
      } else if (line.startsWith('-') && !line.startsWith('---')) {
        current.deleted += 1;
      }
    }

    flush();
  }

  let totalAdded = 0;
  let totalDeleted = 0;
  for (const f of files) {
    totalAdded += f.added;
    totalDeleted += f.deleted;
  }

  return { files, totalAdded, totalDeleted, byPath, truncated };
}
