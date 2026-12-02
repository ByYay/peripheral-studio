import { useEffect, useRef, useState } from 'react';
import { getGame, previewGame, saveGame, selectGame } from '../api';
import { errorText, useI18n } from '../i18n';
import { gameFrame, gameTime, setGameClock, keyboardPreview } from '../gameFrame';
import type { GameDevice, GameEvent, GameLive, GamePreview, GameProfile, GameTrack, GameView } from '../types';

const devices = { 'aerox-3': 'Aerox 3 Wireless', g733: 'G733', 'mx-keys-mini': 'MX Keys Mini' } as const;
const names: Record<string, [string,string]> = {
  default:['Ana menü','Main menu'], CT:['CT','CT'], T:['T','T'], death:['Ölüm','Death'], ace:['ACE','ACE'],
  matchWon:['Maç kazanıldı','Match won'], matchLost:['Maç kaybedildi','Match lost'], draw:['Beraberlik','Draw'],
  flash:['Flashbang','Flashbang'], exploded:['Bomba patladı','Bomb exploded'], defused:['Bomba imha edildi','Bomb defused'],
  four:['4K','4K'], triple:['Triple Kill','Triple kill'], double:['Double Kill','Double kill'], won:['Round kazanıldı','Round won'],
  lost:['Round kaybedildi','Round lost'], mvp:['MVP','MVP'], headshot:['Headshot','Headshot'], kill:['Kill','Kill'],
  damage:['Hasar','Damage'], armor:['Zırh hasarı','Armor damage'], fire:['Yanma','Burning'], defusing:['Bomba imha ediliyor','Defusing'],
  planting:['Bomba kuruluyor','Planting'], planted:['Bomba kuruldu','Planted'], carry:['Bomba taşıma','Carrying C4'],
  low:['Düşük sağlık','Low health'], reload:['Şarjör değiştirme','Reload'], empty:['Şarjör boş','Empty magazine'],
  smoke:['Duman etkisi','Smoked'], respawn:['Yeniden doğma','Respawn'], roundStart:['Round başlangıcı','Round start'],
  freeze:['Hazırlık süresi','Freeze time'], warmup:['Isınma','Warmup'], halftime:['Devre arası','Halftime'],
  overtime:['Uzatma','Overtime'], spectator:['İzleyici','Spectator'],
};
const palette = ['#ff0000','#00ff00','#0000ff','#ff8000','#ffff00','#00ffff','#ff00ff','#ffffff','#000000'];
const styleNames: Record<string,string> = {smoothWave:'Smooth Wave',slowFade:'Slow Fade',fadeInOut:'Fade In / Out',slowBreathe:'Slow Breathing',solid:'Static',out:'Fade Out',flash:'Flashbang',breathe:'Breathing',dim:'Dimmed Static',
  progress:'Progress / Pulse',bombPulse:'Accelerating Pulse',expanding:'Expanding Wave',rainbow:'Rainbow Wave',victory:'Victory Wave'};

function Preview({ track, mono }: {track: GameTrack; mono: boolean}) {
  const group = useRef<HTMLDivElement>(null);
  useEffect(() => {
    let timer: number;
    const end = track.duration + (track.base ? 0.4 : 0);
    function draw() {
      const t = Math.max(0,gameTime() - track.started);
      Array.from(group.current?.children ?? []).forEach((element,i) => {
        const sample = gameFrame(track,track.zones[i],track.started + t);
        const bar = element as HTMLElement;
        bar.style.backgroundColor = mono ? '#ffffff' : sample.color;
        bar.style.opacity = String(t >= end ? 0 : mono ? Math.round(sample.level * 7) / 7 : sample.level);
      });
      if (t < end) timer = window.setTimeout(draw, 50);
    }
    draw();
    return () => window.clearTimeout(timer);
  },[track,mono]);
  return <div className="cs2-preview" ref={group}>{track.zones.map(z => <span key={z} title={z} />)}</div>;
}

export function GamePanel({ live, onChange, onPreview, keyboardLevel }: { keyboardLevel:number; onPreview:(value:GamePreview)=>void; live: GameLive | null; onChange: (enabled: boolean) => void }) {
  const { language } = useI18n(), tr = language === 'tr';
  const [view,setView] = useState<GameView>(), [draft,setDraft] = useState<GameProfile>();
  const [device,setDevice] = useState<GameDevice>('aerox-3'), [key,setKey] = useState('CT');
  const [busy,setBusy] = useState(false), [error,setError] = useState<unknown>(null);
  const [test,setTest] = useState(false), [preview,setPreview] = useState<GameTrack>();
  useEffect(() => {
    let open = true;
    getGame().then(v => { if (open) {setGameClock(v.clock);setView(v); setDraft(v.profile);} }).catch(e => {if(open) setError(e);});
    return () => { open = false; };
  },[]);
  useEffect(() => {
    if (!preview) return;
    onPreview({device,track:preview});
    const id = window.setTimeout(()=>setPreview(undefined),
      Math.max(0,preview.started+preview.duration+(preview.base ? 0.4 : 0)-gameTime())*1000);
    return () => { window.clearTimeout(id); onPreview(null); };
  },[device,preview,onPreview]);
  const mono = device === 'mx-keys-mini';
  const current = live && (!view || live.revision > view.revision) ? live : view;
  const base = view?.defaults[device][key];
  const shared = draft?.events[key];
  const event = base && shared && draft ? { ...shared, ...(mono ? {color:base.color,style:base.style,enabled:base.enabled} : {}),
    ...draft.overrides[device][key] } : undefined;
  function edit(values: Partial<GameEvent>) {
    if (!draft) return;
    const group = draft.overrides[device];
    setDraft({...draft,overrides:{...draft.overrides,[device]:{...group,[key]:{...group[key],...values}}}});
    setPreview(undefined);
  }
  async function save(config: GameProfile, keepDraft = false) {
    if (busy || !view) return;
    setBusy(true); setError(null);
    try {
      const v = await saveGame(config,config.enabled && view.mode === 'hardware');
      setView(v); setDraft(previous => keepDraft && previous ? {...previous,enabled:v.profile.enabled} : v.profile);
      onChange(v.profile.enabled && v.mode === 'hardware');
    } catch(e) { setError(e); } finally { setBusy(false); }
  }
  const check = (title:string, value:boolean, changed:(v:boolean)=>void) => <label className="setting-switch">
    <input type="checkbox" checked={value} aria-label={title} onChange={e=>changed(e.target.checked)} /><strong>{title}</strong></label>;
  return <section className="profile-section">
    <label className="setting-switch"><input type="checkbox" aria-label="Counter-Strike 2" checked={view?.profile.enabled ?? false}
      disabled={!view || busy} onChange={e=>view && void save({...view.profile,enabled:e.target.checked},true)} />
      <span><strong>Counter-Strike 2</strong><small>{current?.status ?? '…'}</small>
      {view?.mode==='hardware' && !view.profile.enabled && <small>{tr?'Açıldığında CS2 için GSI dosyası oluşturulur.':'Enabling creates the CS2 GSI file.'}</small>}</span></label>
    {view && draft && event && base && <details><summary>{tr?'Cihaz ve olay ayarları':'Device and event settings'}</summary>
      <fieldset className="cs2-fields editor-stack compact" disabled={busy}>
        {check(tr?'Otomatik profil geçişi':'Automatic profile switching',draft.automatic,v=>setDraft({...draft,automatic:v}))}
        {check(tr?'Yumuşak geçişler':'Smooth transitions',draft.transitions.enabled,v=>setDraft({...draft,transitions:{...draft.transitions,enabled:v}}))}
        {draft.transitions.enabled && ([['inMs',tr?'Giriş (ms)':'Fade in (ms)'],['outMs',tr?'Çıkış (ms)':'Fade out (ms)'],
          ['teamMs',tr?'Takım geçişi (ms)':'Team transition (ms)']] as const).map(([id,label])=><label key={id}>{label}
            <input aria-label={label} type="number" min={0} max={3000} value={draft.transitions[id]}
              onChange={e=>setDraft({...draft,transitions:{...draft.transitions,[id]:Number(e.target.value)}})} /></label>)}
        {current?.status==='Connected' && <button className="button secondary" onClick={async()=>{
          setBusy(true); try {setView(await selectGame(!current.active));} catch(e){setError(e);} finally{setBusy(false);}
        }}>{current.active?(tr?'Normal profile dön':'Return to profile'):(tr?'CS2 profilini seç':'Select CS2 profile')}</button>}
        <label>{tr?'Cihaz':'Device'}<select aria-label={tr?'Cihaz':'Device'} value={device} onChange={e=>{setDevice(e.target.value as GameDevice);if(e.target.value==='mx-keys-mini' && ['CT','T'].includes(key))setKey('kill');setPreview(undefined);}}>
          {Object.entries(devices).map(([d,n])=><option key={d} value={d}>{n}</option>)}</select></label>
        {mono && view.mode === 'hardware'
          ? <label className="setting-switch"><input type="checkbox" checked={false} disabled />{tr?'Fiziksel klavye efektleri':'Physical keyboard effects'}</label>
          : check(tr?'Cihaz efektleri':'Device effects',draft.devices[device],v=>setDraft({...draft,devices:{...draft.devices,[device]:v}}))}
        {!mono && !['CT','T'].includes(key) && <div className="segmented">{(device === 'g733' ? ['top','bottom'] : ['front','middle','rear']).map(z => {
          const selected = draft.zones[device];
          const zoneNames: Record<string,string> = {top:'Üst',bottom:'Alt',front:'Ön',middle:'Orta',rear:'Arka'};
          return <button type="button" key={z} aria-pressed={selected.includes(z)} onClick={()=>{
            setDraft({...draft,zones:{...draft.zones,[device]:selected.includes(z)?selected.filter(n=>n!==z):[...selected,z]}});
            setPreview(undefined);
          }}>{tr?zoneNames[z]:z}</button>;
        })}</div>}
        {mono && <small>{tr?'Fiziksel animasyon kapalı. Sürücü parlaklığı yalnızca manuel modda, aydınlatma yapılandırmasını yazarak değiştiriyor. Aşağıdaki seçimler beyaz ışık simülasyonu içindir.':'Hardware animation unavailable. The driver writes the backlight configuration in manual mode. These controls preview white-light effects.'}</small>}
        <label>{tr?'Olay':'Event'}<select aria-label={tr?'Olay':'Event'} value={key} onChange={e=>{setKey(e.target.value);setPreview(undefined);}}>
          {Object.keys(draft.events).filter(k=>!mono || !['CT','T'].includes(k)).map(k=><option key={k} value={k}>{names[k]?.[tr?0:1] ?? k}</option>)}</select></label>
        {view.previewOnly.includes(key) && <small>{tr?'Yalnızca test modu · GSI bu durumu güvenilir biçimde ayırt etmiyor.':'Test mode only · No reliable GSI signal.'}</small>}
        {['defusing','planting','reload'].includes(key) && <small>{tr?'İlerleme yüzdesi bildirilmediğinde ışık darbesi kullanılır.':'A pulse is used when progress is unavailable.'}</small>}
        {['matchLost','matchWon'].includes(key) && <small>{tr?'Maç sonucu, GSI kazanan tarafı seri galibiyet sayısıyla doğruladığında gösterilir.':'Shown when the series win counter confirms the winning side.'}</small>}
        {key==='ace' && <small>{tr?'Canlı ACE için aynı round boyunca doğrulanmış 5’e 5 rakip kadrosu gerekir.':'Live ACE requires a verified five-versus-five roster for the round.'}</small>}
        {check(tr?'Bu olay etkin':'Enable event',event.enabled,v=>edit({enabled:v}))}
        {!mono && event.style !== 'rainbow' && <label>{tr?'Renk':'Color'}<select aria-label={tr?'Renk':'Color'} value={event.color.toLowerCase()} onChange={e=>edit({color:e.target.value})}>
          {Array.from(new Set([...palette,event.color.toLowerCase()])).map(c=><option key={c}>{c}</option>)}</select></label>}
        <label>{tr?'Animasyon':'Animation'}<select aria-label={tr?'Animasyon':'Animation'} value={event.style} onChange={e=>edit({style:e.target.value})}>
          {(mono?view.monoStyles:view.styles).map(s=><option key={s} value={s}>{styleNames[s] ?? s.replace(/([A-Z])/g,' $1')}</option>)}</select></label>
        {([['priority',tr?'Olay önceliği':'Event priority',0,100],['speed',tr?'Hız (×)':'Speed (×)',0.25,4],['duration',tr?'Süre (sn)':'Duration (s)',0.25,30],
          ['brightness',tr?'Parlaklık (%)':'Brightness (%)',0,100],['minimum',tr?'Alt sınır (%)':'Minimum (%)',0,100],
          ['maximum',tr?'Üst sınır (%)':'Maximum (%)',0,100]] as const).map(([id,n,min,max])=><label key={id}>{n}
            <input aria-label={n} type="number" min={min} max={max} step={id === "priority" ? 1 : "any"} value={event[id]} onChange={e=>edit({[id]:Number(e.target.value)})} /></label>)}
        <button className="text-button" onClick={()=>{const {color,...rest}=base;edit(mono?rest:{...rest,color});}}>{tr?'Olayı varsayılana döndür':'Reset event to default'}</button>
        {check(tr?'Test modu · yalnızca önizleme':'Test mode · preview only',test,v=>{setTest(v);setPreview(undefined);})}
        {test && <><button className="button secondary" onClick={async()=>{
          setBusy(true);setError(null);
          try {
            const track = await previewGame(draft,device,key);
            setPreview(mono ? keyboardPreview(track,keyboardLevel,draft.transitions) : track);
          } catch(e) {setError(e);} finally {setBusy(false);}
        }}>{tr?'Önizle':'Preview'}</button>{preview && <Preview track={preview} mono={mono}/>}</>}
        <button className="button secondary" onClick={()=>void save(draft)}>{tr?'Kaydet':'Save'}</button>
      </fieldset></details>}
    {(error || current?.error) ? <small role="alert">{error ? errorText(language,error) : current?.error}</small> : null}
  </section>;
}

