import { useEffect, useRef } from 'react';
import { useOpticalContext } from '../optical/react/OpticalProvider';
import type { StaticCheckIssue } from '../types';
import { formatStaticIssueKind } from '../utils/format';

const FOCUSABLE_SELECTOR = [
  'button:not([disabled])',
  'a[href]',
  'input:not([disabled])',
  'select:not([disabled])',
  'textarea:not([disabled])',
  '[tabindex]:not([tabindex="-1"])',
].join(', ');

export type ForceDialogReason = 'conflict' | 'out_of_scope' | 'static_check';

export interface ConflictDialogState {
  action: 'apply' | 'undo';
  jobId: string;
  swarmId?: string;
  reason?: ForceDialogReason;
  message: string;
  conflicts: string[];
  issues?: StaticCheckIssue[];
}

function getDialogTitle(dialog: ConflictDialogState): string {
  const reason = dialog.reason ?? 'conflict';
  const isSwarm = Boolean(dialog.swarmId);
  if (reason === 'out_of_scope') {
    if (isSwarm) return '蜂群批次合入超出任务范围';
    return dialog.action === 'apply' ? '应用变更超出任务申报范围' : '撤回变更超出任务申报范围';
  }
  if (reason === 'static_check') {
    if (isSwarm) return '蜂群批次合入静态检查未通过';
    return dialog.action === 'apply' ? '应用变更静态检查未通过' : '撤回快照静态检查未通过';
  }
  if (isSwarm) {
    return dialog.action === 'apply' ? '蜂群批次合入存在工作区冲突' : '蜂群批次撤回存在工作区冲突';
  }
  return dialog.action === 'apply' ? '应用变更存在工作区冲突' : '撤销快照存在工作区冲突';
}

function getConfirmLabel(dialog: ConflictDialogState): string {
  if (dialog.action === 'undo') return '强制撤销';
  const reason = dialog.reason ?? 'conflict';
  if (reason === 'out_of_scope') return '忽略并强行合入';
  if (reason === 'static_check') return '仍强制合入';
  return '强制应用';
}

function getConflictListLabel(dialog: ConflictDialogState): string {
  return (dialog.reason ?? 'conflict') === 'out_of_scope' ? '越界文件' : '受影响文件';
}

function getDialogDescription(dialog: ConflictDialogState): string {
  if (!dialog.swarmId) return dialog.message;
  const jobSuffix = dialog.jobId ? ` · 任务 ${dialog.jobId}` : '';
  return `蜂群批次 ${dialog.swarmId}${jobSuffix}：${dialog.message}`;
}

export interface ConflictDialogProps {
  dialog: ConflictDialogState | null;
  busy: boolean;
  onCancel: () => void;
  onConfirmForce: () => void;
}

export function ConflictDialog({
  dialog,
  busy,
  onCancel,
  onConfirmForce,
}: ConflictDialogProps) {
  const optical = useOpticalContext();
  const isOpen = dialog !== null;
  const dialogRef = useRef<HTMLDivElement>(null);
  const cancelRef = useRef<HTMLButtonElement>(null);
  const previousFocusRef = useRef<HTMLElement | null>(null);

  useEffect(() => {
    optical?.setOverlayOpen(isOpen, 'optical-viewport');
    return () => {
      if (isOpen) optical?.setOverlayOpen(false, 'optical-viewport');
    };
  }, [isOpen, optical]);

  useEffect(() => {
    if (!isOpen) return;
    previousFocusRef.current =
      document.activeElement instanceof HTMLElement ? document.activeElement : null;
    cancelRef.current?.focus();
    return () => {
      const previous = previousFocusRef.current;
      previousFocusRef.current = null;
      if (previous && previous.isConnected) previous.focus();
    };
  }, [isOpen]);

  useEffect(() => {
    if (!isOpen) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        if (!busy) onCancel();
        return;
      }
      if (e.key !== 'Tab') return;
      const root = dialogRef.current;
      if (!root) return;
      const focusables = Array.from(
        root.querySelectorAll<HTMLElement>(FOCUSABLE_SELECTOR),
      ).filter((el) => el.tabIndex !== -1);
      if (focusables.length === 0) {
        e.preventDefault();
        return;
      }
      const first = focusables[0];
      const last = focusables[focusables.length - 1];
      if (!first || !last) return;
      const active = document.activeElement;
      if (e.shiftKey) {
        if (active === first || !root.contains(active)) {
          e.preventDefault();
          last.focus();
        }
      } else if (active === last || !root.contains(active)) {
        e.preventDefault();
        first.focus();
      }
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [isOpen, busy, onCancel]);

  return (
    <>
      <div
        className="optical-backdrop optical-backdrop-frosted"
        data-open={isOpen ? 'true' : 'false'}
        aria-hidden={!isOpen}
        onClick={() => {
          if (!busy) onCancel();
        }}
      />
      <div
        className="optical-dialog-layer"
        data-open={isOpen ? 'true' : 'false'}
        role="dialog"
        aria-modal="true"
        aria-hidden={!isOpen}
        aria-labelledby="conflict-dialog-title"
        aria-describedby={dialog ? 'conflict-dialog-description' : undefined}
      >
        <div
          ref={dialogRef}
          className="optical-dialog optical-liquid-glass optical-dialog-frosted optical-prism prism-hover w-full max-w-md rounded-opt-lg"
          data-open={isOpen ? 'true' : 'false'}
        >
          <div className="optical-dialog-surface p-5 space-y-4">
            {dialog ? (
              <>
                <div className="space-y-1.5">
                  <div className="flex items-center gap-2">
                    <span
                      className="optical-toast-dot shrink-0"
                      data-type={dialog.reason === 'static_check' ? 'error' : 'warning'}
                      aria-hidden="true"
                    />
                    <h2
                      id="conflict-dialog-title"
                      className="text-sm font-semibold text-ink-primary optical-display-cjk"
                    >
                      {getDialogTitle(dialog)}
                    </h2>
                  </div>
                  <p
                    id="conflict-dialog-description"
                    className="text-xs leading-relaxed text-ink-secondary"
                  >
                    {getDialogDescription(dialog)}
                  </p>
                </div>

                {dialog.conflicts.length > 0 ? (
                  <div className="border-t border-b border-divider py-2.5 space-y-1.5 max-h-40 overflow-y-auto">
                    <div className="text-[11px] font-medium text-ink-muted">
                      {getConflictListLabel(dialog)}（
                      <span className="optical-tabular">{dialog.conflicts.length}</span>）
                    </div>
                    <ul className="space-y-1">
                      {dialog.conflicts.map((file) => (
                        <li
                          key={file}
                          className="text-xs font-mono text-status-warning truncate"
                          title={file}
                        >
                          {file}
                        </li>
                      ))}
                    </ul>
                  </div>
                ) : null}

                {(dialog.issues?.length ?? 0) > 0 ? (
                  <div className="border-t border-b border-divider py-2.5 space-y-1.5 max-h-40 overflow-y-auto">
                    <div className="text-[11px] font-medium text-ink-muted">
                      静态检查问题（
                      <span className="optical-tabular">{dialog.issues?.length ?? 0}</span>）
                    </div>
                    <ul className="space-y-1">
                      {(dialog.issues ?? []).map((issue, index) => {
                        const line = `${issue.path}:${issue.line} · [${formatStaticIssueKind(issue.kind)}] ${issue.message}`;
                        return (
                          <li
                            key={`${issue.path}:${issue.line}:${issue.kind}:${index}`}
                            className="text-xs font-mono text-status-danger break-words"
                            title={line}
                          >
                            {line}
                          </li>
                        );
                      })}
                    </ul>
                  </div>
                ) : null}

                <div className="flex items-center justify-end gap-2 pt-1">
                  <button
                    ref={cancelRef}
                    type="button"
                    disabled={busy}
                    onClick={onCancel}
                    className="optical-btn-tonal rounded-full px-3.5 py-1.5 text-xs font-medium min-w-[72px] whitespace-nowrap cursor-pointer disabled:opacity-50"
                  >
                    取消
                  </button>
                  <button
                    type="button"
                    disabled={busy}
                    onClick={onConfirmForce}
                    className="optical-btn-primary rounded-full px-3.5 py-1.5 text-xs font-medium min-w-[96px] whitespace-nowrap cursor-pointer disabled:opacity-50"
                  >
                    {busy ? '执行中…' : getConfirmLabel(dialog)}
                  </button>
                </div>
              </>
            ) : null}
          </div>
        </div>
      </div>
    </>
  );
}
