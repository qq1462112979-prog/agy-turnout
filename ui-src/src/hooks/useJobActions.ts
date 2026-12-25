import { useCallback, useState, type Dispatch, type SetStateAction } from 'react';
import { turnoutApi, TurnoutApiError } from '../api';
import type { ConflictDialogState } from '../components/ConflictDialog';
import type { OpticalToastType } from '../optical/core/optical-engine';
import type { SaveSettingsArgs, SetModesPayload, UiStateResponse } from '../types';
import {
  APPLY_POLICY_LABELS,
  DISPATCH_MODE_LABELS,
  asStringArray,
} from '../utils/scope';

type UseJobActionsParams = {
  pushToast: (type: OpticalToastType, title: string, description?: string) => void;
  refreshState: (overrideJobId?: string | null, silent?: boolean) => Promise<void>;
  setState: Dispatch<SetStateAction<UiStateResponse | null>>;
  state: UiStateResponse | null;
};

export function useJobActions({
  pushToast,
  refreshState,
  setState,
  state,
}: UseJobActionsParams) {
  const [modelChoicesByBackend, setModelChoicesByBackend] = useState<Record<string, string[]>>({});
  const [loadingModelsByBackend, setLoadingModelsByBackend] = useState(false);
  const [savingSettings, setSavingSettings] = useState(false);
  const [busyAction, setBusyAction] = useState<string | null>(null);
  const [conflict, setConflict] = useState<ConflictDialogState | null>(null);
  const [conflictBusy, setConflictBusy] = useState(false);

  const handleSetModes = useCallback(
    async (params: SetModesPayload) => {
      try {
        const res = await turnoutApi.setModes(params);
        setState((prev) =>
          prev
            ? {
                ...prev,
                dispatch_mode: res.dispatch_mode,
                apply_policy: res.apply_policy ?? prev.apply_policy,
                view_mode: res.view_mode ?? prev.view_mode,
              }
            : prev,
        );
        if (params.dispatch_mode) {
          pushToast(
            'success',
            `触发模式已设为「${DISPATCH_MODE_LABELS[params.dispatch_mode]}」`,
          );
        } else if (params.apply_policy) {
          pushToast(
            'success',
            `变更合入已设为「${APPLY_POLICY_LABELS[params.apply_policy]}」`,
            params.apply_policy === 'auto'
              ? '无冲突、无越界且 verify 通过时自动快照合入'
              : '保留 Worktree，查看 Diff 与 verify 验证结果后手动合入',
          );
        } else if (params.view_mode) {
          pushToast(
            'success',
            params.view_mode === 'monitor' ? '已切换至监控视图' : '已切换至任务视图',
          );
        } else {
          pushToast('success', '模式已更新');
        }
      } catch (err) {
        pushToast('error', '切换模式失败', err instanceof Error ? err.message : String(err));
      }
    },
    [pushToast, setState],
  );

  const handleRefreshModels = useCallback(
    async (backend: string) => {
      setLoadingModelsByBackend(true);
      try {
        const res = await turnoutApi.listModels(backend);
        setModelChoicesByBackend((prev) => ({ ...prev, [backend]: res.models }));
        if (res.secrets || res.secret_slots) {
          setState((prev) =>
            prev
              ? {
                  ...prev,
                  ...(res.secrets ? { secrets: res.secrets } : {}),
                  ...(res.secret_slots ? { secret_slots: res.secret_slots } : {}),
                }
              : prev,
          );
        }
        pushToast(
          'success',
          `已刷新 ${backend} 模型`,
          res.models.length > 0 ? `发现 ${res.models.length} 个可用模型` : (res.note ?? '无新增模型'),
        );
      } catch (err) {
        pushToast('error', '刷新模型失败', err instanceof Error ? err.message : String(err));
      } finally {
        setLoadingModelsByBackend(false);
      }
    },
    [pushToast, setState],
  );

  const handleSaveSettings = useCallback(
    async (args: SaveSettingsArgs) => {
      setSavingSettings(true);
      try {
        await turnoutApi.saveSettings(args);
        await refreshState(undefined, true);
        if (args.secret_action === 'add') {
          pushToast('success', '已添加本地密钥', args.secret_key);
        } else if (args.secret_action === 'update') {
          pushToast('success', '已更新本地密钥');
        } else if (args.secret_action === 'activate') {
          pushToast('success', '已切换当前启用密钥');
        } else if (args.secret_action === 'delete') {
          pushToast('info', '已删除本地密钥');
        } else if (args.secret_key) {
          pushToast('success', '已安全写入本地保险箱', args.secret_key);
        } else {
          pushToast('success', '设置已保存');
        }
      } catch (err) {
        pushToast('error', '保存设置失败', err instanceof Error ? err.message : String(err));
        throw err;
      } finally {
        setSavingSettings(false);
      }
    },
    [pushToast, refreshState],
  );

  const handleStopJob = useCallback(
    async (jobId: string) => {
      setBusyAction(jobId);
      try {
        await turnoutApi.stopJob(jobId);
        pushToast('info', '已停止后台任务');
        await refreshState(jobId, true);
      } catch (err) {
        pushToast('error', '停止失败', err instanceof Error ? err.message : String(err));
      } finally {
        setBusyAction(null);
      }
    },
    [pushToast, refreshState],
  );

  const handleApplyJob = useCallback(
    async (jobId: string, force = false) => {
      setBusyAction(jobId);
      try {
        const wasReverted =
          (state?.jobs ?? []).find((j) => j.job_id === jobId)?.status === 'reverted';
        await turnoutApi.applyJob(jobId, force);
        setConflict(null);
        pushToast(
          'success',
          wasReverted ? '已重新应用变更到工作区' : '已应用变更到主工作区',
          '已创建最新 SHA-256 快照，可随时撤回',
        );
        await refreshState(jobId, true);
      } catch (err) {
        if (err instanceof TurnoutApiError && err.code === 'APPLY_CONFLICT') {
          setConflict({
            action: 'apply',
            jobId,
            reason: 'conflict',
            message: err.message,
            conflicts: err.conflicts ?? [],
          });
        } else if (err instanceof TurnoutApiError && err.code === 'OUT_OF_SCOPE_EDIT') {
          setConflict({
            action: 'apply',
            jobId,
            reason: 'out_of_scope',
            message: err.message,
            conflicts: asStringArray(err.details?.out_of_scope_files),
          });
        } else {
          pushToast('error', '应用失败', err instanceof Error ? err.message : String(err));
        }
      } finally {
        setBusyAction(null);
      }
    },
    [pushToast, refreshState, state?.jobs, setConflict],
  );

  const handleUndoJob = useCallback(
    async (jobId: string, force = false) => {
      setBusyAction(jobId);
      try {
        await turnoutApi.undoJob(jobId, force);
        setConflict(null);
        pushToast('success', '已撤回本次应用', '原工作树仍保留，可随时重新应用');
        await refreshState(jobId, true);
      } catch (err) {
        if (err instanceof TurnoutApiError && err.code === 'UNDO_CONFLICT') {
          setConflict({
            action: 'undo',
            jobId,
            message: err.message,
            conflicts: err.conflicts ?? [],
          });
        } else {
          pushToast('error', '撤回失败', err instanceof Error ? err.message : String(err));
        }
      } finally {
        setBusyAction(null);
      }
    },
    [pushToast, refreshState, setConflict],
  );

  const handleDiscardJob = useCallback(
    async (jobId: string) => {
      setBusyAction(jobId);
      try {
        await turnoutApi.discardJob(jobId);
        pushToast('info', '已丢弃隔离工作树');
        await refreshState(jobId, true);
      } catch (err) {
        pushToast('error', '丢弃失败', err instanceof Error ? err.message : String(err));
      } finally {
        setBusyAction(null);
      }
    },
    [pushToast, refreshState],
  );

  const handleConfirmForce = useCallback(async () => {
    if (!conflict) return;
    setConflictBusy(true);
    try {
      if (conflict.action === 'apply') {
        await handleApplyJob(conflict.jobId, true);
      } else {
        await handleUndoJob(conflict.jobId, true);
      }
    } finally {
      setConflictBusy(false);
    }
  }, [conflict, handleApplyJob, handleUndoJob]);

  return {
    busyAction,
    conflict,
    setConflict,
    conflictBusy,
    modelChoicesByBackend,
    loadingModelsByBackend,
    savingSettings,
    handleSetModes,
    handleRefreshModels,
    handleSaveSettings,
    handleStopJob,
    handleApplyJob,
    handleUndoJob,
    handleDiscardJob,
    handleConfirmForce,
  };
}
