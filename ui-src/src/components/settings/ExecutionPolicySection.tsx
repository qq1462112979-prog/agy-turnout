import type { ApplyPolicy, DispatchMode, SetModesPayload } from '../../types';
import {
  APPLY_POLICY_HELP,
  APPLY_POLICY_OPTIONS,
  DISPATCH_MODE_HELP,
  DISPATCH_MODE_OPTIONS,
} from '../../settings/normalize';
import { InlineSegmentedRow, SectionBlock } from './SettingsPrimitives';

export interface ExecutionPolicySectionProps {
  dispatchMode: DispatchMode;
  applyPolicy: ApplyPolicy;
  onSetModes: (params: SetModesPayload) => void | Promise<void>;
}

export function ExecutionPolicySection(props: ExecutionPolicySectionProps) {
  const { dispatchMode, applyPolicy, onSetModes } = props;
  const activeDispatchDesc = DISPATCH_MODE_HELP[dispatchMode];
  const activeApplyDesc = APPLY_POLICY_HELP[applyPolicy];

  return (
    <SectionBlock eyebrow="02 / 执行策略">
      <div>
        <InlineSegmentedRow
          label="触发模式"
          footerHint={activeDispatchDesc}
          options={DISPATCH_MODE_OPTIONS}
          value={dispatchMode}
          onChange={(next) => {
            void onSetModes({ dispatch_mode: next });
          }}
        />

        <div className="border-t border-divider">
          <InlineSegmentedRow
            label="变更合入"
            footerHint={activeApplyDesc}
            options={APPLY_POLICY_OPTIONS}
            value={applyPolicy}
            onChange={(next) => {
              void onSetModes({ apply_policy: next });
            }}
          />
        </div>
      </div>
    </SectionBlock>
  );
}
