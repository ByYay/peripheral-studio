import { useState, type CSSProperties } from 'react';
import type { DeviceColorEffect } from '../types';
import { useI18n } from '../i18n';
import { Icon } from './Icon';

export function ColorPreview({ color, spectrum = false }: { color: string; spectrum?: boolean }) {
  const { t } = useI18n();
  return <div className="color-preview" data-spectrum={spectrum || undefined}
    style={{ '--chosen-color': spectrum ? '#8c00ff' : color } as CSSProperties}>
    <span /><small>{t('lighting.signature')}</small>
    <strong>{spectrum ? t('colorEffect.spectrum') : color.toUpperCase()}</strong>
  </div>;
}

export function EffectPalette({ draft, onChange, busy, swatches }: {
  draft: DeviceColorEffect; onChange: (value: DeviceColorEffect) => void;
  busy: boolean; swatches: string[];
}) {
  const { t } = useI18n();
  const [custom, setCustom] = useState<{ color: string; palette: string[] }>();
  const selected = [...new Set(draft.colors.map(color => color.toLowerCase()))];
  const choices = [...new Set([...swatches, ...selected])];
  const preview = (custom?.palette === draft.colors ? custom.color : undefined) ?? selected.at(-1) ?? '#ffffff';
  function toggleColor(color: string) {
    const chosen = selected.includes(color);
    if (chosen ? selected.length === 1 : selected.length >= 8) return;
    setCustom(undefined);
    onChange({ ...draft, colors: chosen ? selected.filter(value => value !== color) : [...selected, color] });
  }

  return <fieldset className="sync-editor editor-stack" disabled={busy}>
    <div className="segmented" role="group" aria-label={t('colorEffect.palette')}>
      <button type="button" aria-pressed={draft.spectrum} onClick={() => onChange({ ...draft, spectrum: true })}>{t('colorEffect.spectrum')}</button>
      <button type="button" aria-pressed={!draft.spectrum} onClick={() => onChange({ ...draft, spectrum: false })}>{t('colorEffect.palette')}</button>
    </div>
    <ColorPreview color={preview} spectrum={draft.spectrum} />
    {!draft.spectrum && <>
      <div className="color-swatches effect-swatches">
        {choices.map(color => {
          const chosen = selected.includes(color);
          return <button key={color} type="button" disabled={chosen ? selected.length === 1 : selected.length >= 8}
            aria-label={t('colorEffect.pick', { color })} aria-pressed={chosen} className={chosen ? 'chosen' : ''}
            style={{ backgroundColor: color }} onClick={() => toggleColor(color)} />;
        })}
      </div>
      <small>{t('colorEffect.count', { count: selected.length })}</small>
      <div className="custom-swatch">
        <input type="color" aria-label={t('lighting.custom')} value={preview}
          onChange={event => setCustom({ color: event.currentTarget.value, palette: draft.colors })} />
        <button type="button" className="button secondary" disabled={selected.length >= 8 || selected.includes(preview)}
          onClick={() => toggleColor(preview)}><Icon name="plus" size={14} />{t('colorEffect.add')}</button>
      </div>
    </>}
    {!draft.spectrum && draft.effect === 'cycle' && selected.length < 2 && <small role="status">{t('lighting.twoColors')}</small>}
    <label className="control-label">{t('colorEffect.time')}<output>{draft.seconds} s</output>
      <input type="range" min={draft.effect === 'cycle' ? 0 : 2} max="30" value={draft.seconds === 0.5 ? 0 : draft.seconds} onChange={event => onChange({ ...draft, seconds: event.currentTarget.valueAsNumber || 0.5 })} />
    </label>
  </fieldset>;
}
