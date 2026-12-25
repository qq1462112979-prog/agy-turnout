import { OpticalSegmentedControl, useOpticalConfig } from '../../optical/react/index';
import { SectionBlock, SwitchRow, THEME_OPTIONS } from './SettingsPrimitives';

export function AppearanceSection() {
  const { config, updateConfig } = useOpticalConfig();
  return (
    <SectionBlock eyebrow="04 / 外观">
      <div className="flex flex-wrap items-center justify-between gap-2 px-3.5 py-2.5">
        <div className="shrink-0 text-xs font-medium text-ink-primary whitespace-nowrap">主题色板</div>
        <OpticalSegmentedControl
          options={THEME_OPTIONS}
          value={config.theme}
          onChange={(value) => updateConfig({ theme: value })}
          ariaLabel="主题"
          tabClassName="px-2.5 py-1 text-[11px]"
        />
      </div>
      <SwitchRow
        label="色散棱镜"
        hint={config.prism === 'on' ? '光谱色散' : 'APO 单色'}
        checked={config.prism === 'on'}
        onChange={(next) => updateConfig({ prism: next ? 'on' : 'apo' })}
      />
      <SwitchRow
        label="流光呼吸"
        hint={config.ambient === 'on' ? '聚焦呼吸光效' : '仅悬停聚光'}
        checked={config.ambient === 'on'}
        onChange={(next) => updateConfig({ ambient: next ? 'on' : 'off' })}
      />
    </SectionBlock>
  );
}
