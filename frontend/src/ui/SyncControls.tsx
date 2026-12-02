import { useI18n } from '../i18n';

export function SyncControls({ enabled, onChange, disabled }: {
  enabled: boolean; onChange: (enabled: boolean) => void; disabled: boolean;
}) {
  const { t } = useI18n();
  return <label className="setting-switch">
    <input type="checkbox" role="switch" checked={enabled} disabled={disabled}
      onChange={event => onChange(event.currentTarget.checked)} />
    <span><strong>{t('sync.title')}</strong><small>{t('sync.hint')}</small></span>
  </label>;
}
