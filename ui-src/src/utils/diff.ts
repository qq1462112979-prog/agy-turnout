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
}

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
  const text = (rawDiff || '').replace(/\r\n/g, '\n').trimEnd();

  if (text) {
    const lines = text.split('\n');
    let current: ParsedFileDiff | null = null;

    const flush = () => {
      if (!current) return;
      files.push(current);
      byPath[current.path] = current;
      current = null;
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

      if (!current && (line.startsWith('--- ') || line.startsWith('+++ '))) {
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

      if (!current) {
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
      }

      current.lines.push(line);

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

  return { files, totalAdded, totalDeleted, byPath };
}
