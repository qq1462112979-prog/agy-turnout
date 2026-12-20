import { useEffect } from 'react';
import { useOpticalContext } from '../optical/react/OpticalProvider';

export interface ConflictDialogState {
  action: 'apply' | 'undo';
  jobId: string;
  message: string;
  conflicts: string[];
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

  useEffect(() => {
    optical?.setOverlayOpen(isOpen, 'optical-viewport');
    return () => {
      if (isOpen) optical?.setOverlayOpen(false, 'optical-viewport');
    };
  }, [isOpen, optical]);

  useEffect(() => {
    if (!isOpen) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape' && !busy) onCancel();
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
      >
        <div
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
                      data-type="warning"
                      aria-hidden="true"
                    />
                    <h2
                      id="conflict-dialog-title"
                      className="text-sm font-semibold text-ink-primary optical-display-cjk"
                    >
                      {dialog.action === 'apply'
                        ? '应用变更存在工作区冲突'
                        : '撤销快照存在工作区冲突'}
                    </h2>
                  </div>
                  <p className="text-xs leading-relaxed text-ink-secondary">{dialog.message}</p>
                </div>

                {dialog.conflicts.length > 0 ? (
                  <div className="border-t border-b border-divider py-2.5 space-y-1.5 max-h-40 overflow-y-auto">
                    <div className="text-[11px] font-medium text-ink-muted">
                      受影响文件（<span className="optical-tabular">{dialog.conflicts.length}</span>）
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

                <div className="flex items-center justify-end gap-2 pt-1">
                  <button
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
                    {busy ? '执行中…' : dialog.action === 'apply' ? '强制应用' : '强制撤销'}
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
