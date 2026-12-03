import { useCallback, useEffect, useMemo, useRef, useState, type CSSProperties } from 'react';
import { activateProfile, clearData, createProfile, deleteProfile, gameLive, getSnapshot, getHealth, lightSync, mouseAcceleration, getPreferences, getProfiles, pickFile, saveAssignment, savePreferences, saveIdleMinutes, saveMouseLightIdle, saveTrayBatteryIndicators, saveBatteryOsd, previewBatteryOsd, saveStartWithWindows, updateProfile, updateSettings, type Assignment, type AssignmentState, type ProfileList } from './api';
import { deviceColorEffects, nativeEffectSeconds, type Device, type Preferences, type DeviceColorEffect, type Language, type LightSync, type GameLive, type GamePreview, type Profile, type ProfileState, type Settings, type Trigger } from './types';
import { gameFrame, gameTime, setGameClock } from './gameFrame';
import { DEVICE_PARTS, DeviceScene } from './scene';
import { Icon, type IconName } from './ui/Icon';
import { AssignmentPanel, Battery, GeneralPanel, LightingPanel, controlOf, partLabel } from './ui/PartPanels';
import { LIGHT_ZONES } from './scene/lighting';
import { SyncControls } from './ui/SyncControls';
import { ProfilesMenu } from './ui/ProfilesMenu';
import { I18nContext, LocalizedError, createI18n, errorText, formatPercent, initialLanguage, languageNames, languages, type MessageKey } from './i18n';
import './styles.css';

type Notice = { key: MessageKey; values?: Record<string, string | number> };
type Inset = { right: number; bottom: number };
type DeviceId = keyof typeof DEVICE_PARTS;
const osdEvents = ['charging', 'unplugged', 'full', 'low20', 'low10', 'critical5'] as const;
const deviceOrder: DeviceId[] = ['g733', 'mx-keys-mini', 'aerox-3'];
const deviceIcons: Record<Device['kind'], IconName> = { keyboard: 'keyboard', headset: 'headset', mouse: 'mouse' };
// Shown in 3D only when no lighting data is reported; labeled as simulated in the UI.
const simulatedLighting: Partial<Record<Device['id'], Settings>> = {
  g733: { lightingColor: '#8B5CF6', lightingBrightness: 70 },
  'aerox-3': { lightingColor: '#22D3EE', lightingBrightness: 80 },
};
const narrowQuery = '(max-width: 760px)';
const noInset: Inset = { right: 0, bottom: 0 };
const acknowledgedOnly = (item: Device) => item.telemetry?.writeVerification === 'acknowledged';
// Devices that cannot read settings back show the last values sent from this app.
const baseline = (item: Device): Settings => acknowledgedOnly(item) ? { ...item.desiredSettings } : item.settings;
const isCharging = (item: Device) => item.telemetry?.charging === true;
const partsOf = (id: string) => DEVICE_PARTS[id as DeviceId] ?? ['body'];
const panelKind = (part: string) => part.startsWith('zone:') ? 'lighting' : part === 'body' ? 'general' : 'assignment';

export function App() {
  const [mode, setMode] = useState<'simulation' | 'hardware'>('hardware');
  const [language, setLanguage] = useState<Language>(initialLanguage);
  const [devices, setDevices] = useState<Device[]>([]);
  const [profiles, setProfiles] = useState<Profile[]>([]);
  const [assignments, setAssignments] = useState<AssignmentState | null>(null);
  // null is the desk overview; a device focus shows its parts; a part opens its settings.
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [selectedPart, setSelectedPart] = useState<string | null>(null);
  const [hoveredId, setHoveredId] = useState<string | null>(null);
  const [hoveredPart, setHoveredPart] = useState<string | null>(null);
  const [gameEnabled, setGameEnabled] = useState(false);
  const [gamePreview,setGamePreview] = useState<GamePreview>(null);
  const [previewLevel,setPreviewLevel] = useState<number>();
  const [game, setGame] = useState<GameLive | null>(null);
  const [profilesOpen, setProfilesOpen] = useState(false);
  const [sync, setSync] = useState<LightSync>();
  const [pendingEffect, setPendingEffect] = useState<DeviceColorEffect[]>();
  const [settingsOpen, setSettingsOpen] = useState(false);
  const [startWithWindows, setStartWithWindows] = useState<boolean | undefined>(undefined);
  const [idleMinutes, setIdleMinutes] = useState(30);
  const [delivery, setDelivery] = useState<Record<string, string>>({});
  const [osd, setOsd] = useState<Preferences['batteryOsd']>();
  const [testEvent, setTestEvent] = useState<typeof osdEvents[number]>('charging');
  function changeOsd(key: keyof NonNullable<Preferences['batteryOsd']>, enabled: boolean) {
    if (osd) void perform(async () => setOsd((await saveBatteryOsd({ ...osd, [key]: enabled })).batteryOsd));
  }
  const [trayBatteryIndicators, setTrayBatteryIndicators] = useState<boolean>();
  const [mouseLightIdle, setMouseLightIdle] = useState<boolean>();
  // The desktop host sends upm:pause before it suspends a minimized window: dropping the 3D scene
  // then frees its GPU memory; upm:resume rebuilds it.
  const [sceneActive, setSceneActive] = useState(true);
  // A lost WebGL context (GPU reset after sleep or a driver update) leaves a dark canvas: build a new one.
  const [sceneGeneration, setSceneGeneration] = useState(0);
  const rebuildScene = useCallback(() => { window.setTimeout(() => setSceneGeneration(value => value + 1), 1000); }, []);
  const [edits, setEdits] = useState<Settings>({});
  const draftProfile = useRef<string | null | undefined>(undefined);
  const [profileRecovery, setProfileRecovery] = useState(false);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const [notice, setNotice] = useState<Notice | null>(null);
  // Without an active profile the settings are the unsaved custom workspace.
  const [profileState, setProfileState] = useState<ProfileState | null>(null);
  const [inset, setInset] = useState<Inset>(noInset);
  const requestLock = useRef(false);
  const refreshing = useRef(false);
  const revision = useRef<number | undefined>(undefined);
  const generation = useRef(0);
  const activeId = useRef<string | null | undefined>(undefined);
  const languageChosen = useRef(false);
  const savedLanguage = useRef(language);
  const languageEdit = useRef(0);
  const panelRef = useRef<HTMLElement>(null);
  const overlayRef = useRef<HTMLDivElement>(null);
  const i18n = useMemo(() => createI18n(language), [language]);
  const { t } = i18n;
  const sceneLabels = useMemo(() => ({ canvas: t('scene.canvas'), unavailable: t('scene.unavailable'), webgl: t('scene.webgl') }), [t]);
  const ordered = useMemo(() => [...devices].sort((a, b) => deviceOrder.indexOf(a.id) - deviceOrder.indexOf(b.id)), [devices]);
  const device = devices.find(item => item.id === selectedId);
  const base = device ? baseline(device) : {};
  const draft = useMemo(() => ({ ...(device ? baseline(device) : {}), ...edits }), [device, edits]);
  function editSettings(action: React.SetStateAction<Settings>) {
    if (draftProfile.current === undefined) draftProfile.current = activeId.current;
    setEdits(previous => {
      const next = typeof action === 'function' ? action({ ...base, ...previous }) : action;
      return Object.fromEntries(Object.entries(next).filter(([key, value]) =>
        JSON.stringify(base[key as keyof Settings]) !== JSON.stringify(value)));
    });
  }
  function editEffects(effects: DeviceColorEffect[]) {
    if (draftProfile.current === undefined) draftProfile.current = activeId.current;
    setPendingEffect(effects);
  }
  const hovered = devices.find(item => item.id === hoveredId);
  const effectDevice = device?.id === 'aerox-3' || device?.id === 'g733' ? device.id : undefined;
  const shared = sync && ((sync.source && deviceColorEffects(sync, sync.source)[0]) || sync);
  const savedEffects = shared && sync?.enabled && effectDevice ? [{
    effect: shared.effect, colors: shared.colors, seconds: shared.seconds, spectrum: shared.spectrum,
    brightness: shared.brightness ?? 100, zones: [...LIGHT_ZONES[effectDevice]],
  }] : effectDevice ? deviceColorEffects(sync, effectDevice) : [];
  const effectDirty = pendingEffect !== undefined && JSON.stringify(pendingEffect) !== JSON.stringify(savedEffects);

  useEffect(() => { document.documentElement.lang = language; }, [language]);
  useEffect(() => {
    // The saved choice (or Windows language) wins unless the user already switched.

    getPreferences().then(preferences => {
      if (!languageChosen.current) { savedLanguage.current = preferences.language; setLanguage(preferences.language); }
      setStartWithWindows(preferences.startWithWindows);
      setIdleMinutes(preferences.mouseIdleMinutes ?? 30);
      setMouseLightIdle(preferences.mouseLightIdle ?? false);
    }).catch(() => undefined);
  }, []);
  useEffect(() => {
    if (!settingsOpen) return;
    let current = true;
    let sequence = 0;
    const read = async () => {
      const id = ++sequence;
      try {
        const value = await getPreferences();
        if (current && id === sequence && !requestLock.current) {
          setStartWithWindows(value.startWithWindows);
          setOsd(value.batteryOsd);
          setTrayBatteryIndicators(value.trayBatteryIndicators ?? true);
        }
      } catch { /* Retry on the next focus or poll. */ }
    };
    void read();
    window.addEventListener('focus', read);
    const timer = window.setInterval(read, 3000);
    return () => { current = false; window.clearInterval(timer); window.removeEventListener('focus', read); };
  }, [settingsOpen, busy]);
  function changeStartWithWindows(enabled: boolean) {
    void perform(async () => {
      const preferences = await saveStartWithWindows(enabled);
      setStartWithWindows(preferences.startWithWindows);
      setNotice({ key: preferences.startWithWindows ? 'notice.startupOn' : 'notice.startupOff' });
    });
  }
  const languageWrites = useRef(Promise.resolve());
  function changeLanguage(next: Language) {
    if (next === language) return;
    languageChosen.current = true;
    const edit = ++languageEdit.current;
    setLanguage(next);
    languageWrites.current = languageWrites.current.then(async () => {
      try { savedLanguage.current = (await savePreferences(next)).language; }
      catch {
        if (languageEdit.current === edit) {
          setLanguage(savedLanguage.current);
          setError(new LocalizedError('language.saveFailed'));
        }
      }
    });
  }

  // Remembers the active profile: a later refresh tells when a rule switched it.
  const showProfiles = useCallback((list: ProfileList) => {
    setProfiles(list.profiles); setProfileState(list.profileState);
    activeId.current = list.profileState.activeProfileId;
  }, []);
  // Background (quiet) refreshes never block clicks; a change made meanwhile wins over their result.
  const refresh = useCallback(async (quiet = false) => {
    if (requestLock.current || (quiet && refreshing.current)) return;
    const started = generation.current;
    if (quiet) refreshing.current = true;
    else { requestLock.current = true; setBusy(true); setError(null); }
    try {
      const snapshot = await getSnapshot();
      const { devices: nextDevices, assignments: nextAssignments } = snapshot;
      if (quiet && (started !== generation.current || requestLock.current)) return;
      if (!quiet) setError(null);
      setMode(snapshot.mode);
      setProfileRecovery(!!snapshot.profileRecovery);
      setSync(snapshot.lighting);
      if (draftProfile.current !== undefined && draftProfile.current !== snapshot.profileState.activeProfileId) {
        setEdits({}); setPendingEffect(undefined); draftProfile.current = undefined;
        setError(new LocalizedError('profile.changedDuringEdit'));
      }
      revision.current = snapshot.devicesRevision;
      const previousActive = activeId.current;
      showProfiles(snapshot);
      setDevices(nextDevices); setAssignments(nextAssignments);
      const switched = snapshot.profileState.activeBy === 'rule' || snapshot.profileState.activeBy === 'main'
        ? snapshot.profiles.find(item => item.id === snapshot.profileState.activeProfileId) : undefined;
      if (quiet && previousActive !== undefined && switched && switched.id !== previousActive) setNotice({ key: 'notice.profileSwitched', values: { name: switched.name } });
      else if (!quiet) setNotice({ key: `notice.connected.${snapshot.mode}` });
    } catch (failure) { setError(failure); }
    finally {
      if (quiet) refreshing.current = false;
      else { requestLock.current = false; setBusy(false); }
      setLoading(false);
    }
  }, [showProfiles]);
  useEffect(() => { void refresh(); }, [refresh]);

  useEffect(() => {
    if (!notice) return;
    const timer = window.setTimeout(() => setNotice(null), 7000);
    return () => window.clearTimeout(timer);
  }, [notice]);

  async function perform(operation: () => Promise<void>) {
    if (requestLock.current) return false;
    generation.current += 1;
    requestLock.current = true; setBusy(true); setError(null); setNotice(null);
    try { await operation(); return true; }
    catch (failure) { setError(failure); return false; }
    finally { requestLock.current = false; setBusy(false); }
  }
  const changes = useMemo(() => {
    if (!device) return {} as Settings;
    const base = baseline(device) as Record<string, unknown>;
    const patch: Settings = Object.fromEntries(Object.entries(draft).filter(([key, value]) => JSON.stringify(base[key]) !== JSON.stringify(value)));
    if (patch.lightingZones && !patch.lightingColor) {
      const saved = baseline(device).lightingZones;
      patch.lightingZones = Object.fromEntries(Object.entries(patch.lightingZones).filter(([zone, color]) => saved?.[zone] !== color));
      if (!Object.keys(patch.lightingZones).length) delete patch.lightingZones;
    }
    return patch;
  }, [device, draft]);
  const deviceDirty = Object.keys(changes).length > 0;
  const dirty = deviceDirty || effectDirty;
  const invalidPalette = pendingEffect?.some(e => e.effect === 'cycle' && !e.spectrum && new Set(e.colors.map(c => c.toLowerCase())).size < 2);
  const panelDirty = effectDirty || deviceDirty;
  useEffect(() => {
    // Restored after a while: the device list may be stale.
    const pause = () => setSceneActive(false), resume = () => { setSceneActive(true); void refresh(true); };
    window.addEventListener('upm:pause', pause);
    window.addEventListener('upm:resume', resume);
    return () => { window.removeEventListener('upm:pause', pause); window.removeEventListener('upm:resume', resume); };
  }, [refresh]);
  useEffect(() => {
    if (busy) return;
    const timer = window.setInterval(() => { if (document.visibilityState === 'visible') void refresh(true); }, 15000);
    // A device came, went or got its settings back: show it within seconds. Health is cheap; a
    // device scan is not, so the full refresh runs only when the revision changed.
    const watch = window.setInterval(() => {
      if (document.visibilityState !== 'visible' || refreshing.current || requestLock.current) return;
      getHealth().then(health => {
        setGameEnabled(!!health.cs2Enabled && health.mode === 'hardware');
        setDelivery(health.lightingDelivery ?? {});
        if (revision.current !== undefined && health.devicesRevision !== revision.current) void refresh(true);
      }).catch(() => undefined);
    }, 3000);
    return () => { window.clearInterval(timer); window.clearInterval(watch); };
  }, [busy, refresh]);

  useEffect(() => {
    if (!gameEnabled || !sceneActive) { setGame(null); return; }
    let closed = false, timer: number, version: number | undefined;
    const listen = async () => {
      let delay = 0;
      try {
        const value = await gameLive(version);
        if (closed) return;
        if (version !== value.revision) { setGameClock(value.clock); setGame(value); }
        version = value.revision;
        if (!['Connected', 'Disconnected', 'Waiting for CS2'].includes(value.status)) delay = 3000;
      } catch { if (!closed) setGame(null); version = undefined; delay = 1500; }
      if (!closed) timer = window.setTimeout(listen, delay);
    };
    void listen();
    return () => { closed = true; window.clearTimeout(timer); };
  }, [gameEnabled, sceneActive]);
  const gameOverlay = game?.overlay;
  const displayDevices = useMemo(() => devices.map(item => {
    if (sync && item.id !== 'mx-keys-mini') {
      const local = item.id === effectDevice && pendingEffect ? pendingEffect : deviceColorEffects(sync, item.id);
      const preview = (sync.enabled && pendingEffect?.[0]) || shared || sync;
      const syncedZones = sync.enabled ? (pendingEffect ? [...LIGHT_ZONES[item.id]] : sync.zones[item.id]) : [];
      const level = (item.id === device?.id ? draft : baseline(item)).lightingBrightness ?? 100;
      const colorEffects: Device['colorEffects'] = [];
      if (syncedZones.length) colorEffects.push({ ...preview, zones: syncedZones, phase: 0 });
      for (const effect of local) {
        const independent = effect.zones.filter(zone => !syncedZones.includes(zone));
        if (independent.length) colorEffects.push({ ...effect, brightness: level, zones: independent, phase: item.id === 'g733' ? 0.5 : 0 });
      }
      item = { ...item, colorEffects };
    }
    const settings = item.id === device?.id ? draft : baseline(item);
    const testing = gamePreview?.device === item.id;
    const track = testing ? gamePreview.track : gameOverlay?.devices[item.id];
    if (track && item.id !== 'mx-keys-mini' && (testing || delivery[item.id] === 'sent')) {
      const zones = track.zones;
      const level = Math.min(baseline(item).lightingBrightness ?? 100, sync?.enabled ? sync.brightness ?? 100 : 100);
      if (zones.length) item = { ...item, colorEffects: [
        ...zones.map(zone => ({ game: track, colors: [track.color], zones: [zone], phase: 0, spectrum: false, effect: 'static' as const,
          seconds: track.duration, brightness: level })),
        ...(item.colorEffects ?? []).map(plan => ({ ...plan, zones: plan.zones.filter(z => !zones.includes(z)) })).filter(plan => plan.zones.length),
      ] };
    }
    const fallback = simulatedLighting[item.id];
    return fallback && item.connection !== 'simulated' && settings.lightingBrightness === undefined
      ? { ...item, settings: { ...fallback, ...settings } } : { ...item, settings };
  }), [devices, device, draft, sync, shared, effectDevice, pendingEffect, gameOverlay, gamePreview, delivery]);
  // The 3D keyboard shows the reported backlight; without data, a labeled simulated level.
  const keyboard = displayDevices.find(item => item.id === 'mx-keys-mini');
  useEffect(() => {
    if (gamePreview?.device !== 'mx-keys-mini') {setPreviewLevel(undefined);return;}
    const steps = Math.max(1,keyboard?.limits.backlightLevel?.max ?? 7);
    const update = () => setPreviewLevel(Math.round(gameFrame(gamePreview.track,'white',gameTime()).level * steps)*100/steps);
    update(); const id = window.setInterval(update,80);
    return () => window.clearInterval(id);
  },[gamePreview,keyboard?.limits.backlightLevel?.max]);
  const keyboardBacklight = keyboard?.settings.backlightMode === 'off' ? 0 : keyboard?.settings.backlightLevel === undefined ? 60
    : Math.round(keyboard.settings.backlightLevel / Math.max(1, keyboard.limits.backlightLevel?.max ?? 7) * 100);

  const discard = useCallback(() => {
    if (deviceDirty || effectDirty) setNotice({ key: 'notice.discarded' });
    setPendingEffect(undefined); setEdits({}); draftProfile.current = undefined;
  }, [deviceDirty, effectDirty]);
  const selectDevice = useCallback((id: string) => {
    if (requestLock.current || id === selectedId) return;
    discard();
    setSelectedId(id); setSelectedPart(null); setHoveredPart(null);
  }, [selectedId, discard]);
  const selectPart = useCallback((part: string) => {
    if (requestLock.current || part === selectedPart) return;
    discard();
    setSelectedPart(part);
  }, [selectedPart, discard, device]);
  const goBack = useCallback(() => {
    discard();
    if (selectedPart) { setSelectedPart(null); }
    else { setSelectedId(null); setHoveredPart(null); }
  }, [discard, selectedPart, device]);
  function closeSettings() { setSettingsOpen(false); }
  useEffect(() => {
    if (selectedId === null && !profilesOpen && !settingsOpen) return;
    const onKey = (event: KeyboardEvent) => {
      if (event.key !== 'Escape' || event.defaultPrevented) return;
      event.preventDefault();
      if (settingsOpen) closeSettings(); else if (profilesOpen) setProfilesOpen(false); else goBack();
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [selectedId, profilesOpen, settingsOpen, goBack]);

  // The scene frames its subject in the canvas area not covered by UI.
  const focused = !!device;
  const partOpen = focused && selectedPart !== null;
  useEffect(() => {
    const measure = () => {
      const panel = panelRef.current, overlay = overlayRef.current;
      let next = noInset;
      if (panel) next = window.matchMedia(narrowQuery).matches ? { right: 0, bottom: panel.offsetHeight + 8 } : { right: panel.offsetWidth + 16, bottom: 0 };
      else if (overlay) next = { right: 0, bottom: overlay.offsetHeight };
      setInset(previous => previous.right === next.right && previous.bottom === next.bottom ? previous : next);
    };
    measure();
    const observer = new ResizeObserver(measure);
    for (const element of [panelRef.current, overlayRef.current]) if (element) observer.observe(element);
    window.addEventListener('resize', measure);
    return () => { observer.disconnect(); window.removeEventListener('resize', measure); };
  }, [focused, partOpen, devices.length]);

  async function applyChanges() {
    if (!device || !panelDirty || invalidPalette) return;
    await perform(async () => {
      let receipt: unknown;
      if (deviceDirty) {
        const updated = await updateSettings(device.id, changes, draftProfile.current);
        receipt = updated.telemetry?.lastWrite;
        setDevices(previous => previous.map(item => item.id === updated.id ? updated : item));
        setEdits({});
      }
      if (effectDirty && sync && effectDevice && pendingEffect) {
        if (sync.enabled) {
          const { effect, spectrum, colors, seconds, brightness } = pendingEffect[0];
          setSync(await lightSync({ ...sync, source: undefined, effect, spectrum, colors, seconds, brightness,
            zones: { 'aerox-3': [...LIGHT_ZONES['aerox-3']], g733: [...LIGHT_ZONES.g733] } }, draftProfile.current));
        } else {
          setSync(await lightSync({ ...sync, local: { ...sync.local, [effectDevice]: pendingEffect } }, draftProfile.current));
        }
        setPendingEffect(undefined);
      }
      draftProfile.current = undefined;
      setNotice({ key: receipt === 'pending' ? 'lighting.savedPending' : receipt === 'acknowledged' && !effectDirty ? 'lighting.ack' : effectDirty && mode === 'hardware' ? 'lighting.saved' : deviceDirty && acknowledgedOnly(device) ? 'notice.applied.sent' : `notice.applied.${mode}` });
    });
  }
  function changeSync(enabled: boolean) {
    if (!sync || sync.enabled === enabled) return;
    const next = { ...sync, enabled };
    if (enabled) {
      next.zones = { 'aerox-3': [...LIGHT_ZONES['aerox-3']], g733: [...LIGHT_ZONES.g733] };
      const candidates = [...devices].sort((a, b) => Number(b.id === (effectDevice ?? 'aerox-3')) - Number(a.id === (effectDevice ?? 'aerox-3')));
      const source = candidates.find(d => d.id !== 'mx-keys-mini' && (deviceColorEffects(sync, d.id).length ||
        Object.keys(baseline(d).lightingZones ?? {}).length || baseline(d).lightingColor || baseline(d).lightingEffect || baseline(d).lightingBrightness === 0));
      if (!source || source.id === 'mx-keys-mini') { setError(new LocalizedError('lighting.noSource')); return; }
      const settings = baseline(source);
      const zone = selectedPart?.startsWith('zone:') && source.id === effectDevice ? selectedPart.slice(5) : LIGHT_ZONES[source.id][0];
      const effects = deviceColorEffects(sync, source.id);
      const local = effects.find(e => e.zones.includes(zone)) ?? (!selectedPart?.startsWith('zone:') ? effects[0] : undefined);
      const color = settings.lightingZones?.[zone] ?? settings.lightingColor ?? Object.values(settings.lightingZones ?? {})[0];
      if (!local && !color && settings.lightingEffect !== 'rainbow' && settings.lightingBrightness !== 0) {
        setError(new LocalizedError('lighting.noSource')); return;
      }
      next.source = undefined;
      next.effect = local?.effect ?? (settings.lightingEffect === 'rainbow' ? 'cycle' : settings.lightingEffect === 'breathing' ? 'fade' : 'static');
      next.colors = local?.colors ?? [color ?? '#000000'];
      next.spectrum = local?.spectrum ?? settings.lightingEffect === 'rainbow';
      next.seconds = local?.seconds ?? nativeEffectSeconds(settings.lightingEffect ?? 'static', settings.lightingSpeed);
      next.brightness = settings.lightingBrightness ?? 100;
    }
    void perform(async () => {
      setSync(await lightSync(next, activeId.current));
      setPendingEffect(undefined);
      setNotice({ key: 'sync.saved' });
    });
  }
  async function storeAssignment(action: Assignment) {
    if (!device || !selectedPart) return;
    await perform(async () => {
      setAssignments(await saveAssignment(device.id, controlOf(selectedPart), action));
      setNotice({ key: 'assign.saved' });
    });
  }
  async function chooseFile() {
    try { return await pickFile(); }
    catch (failure) { setError(failure); return null; }
  }
  async function saveProfile(name: string, trigger?: Trigger) {
    return perform(async () => {
      const { profile } = await createProfile(name, trigger);
      showProfiles(await getProfiles());  // the first automatic profile may also create a main one
      setNotice({ key: trigger ? 'notice.automaticSaved' : 'notice.profileSaved', values: { name: profile.name } });
    });
  }
  function saveRule(profile: Profile, trigger: Trigger) {
    return perform(async () => {
      await updateProfile(profile.id, { trigger });
      showProfiles(await getProfiles());
      setNotice({ key: 'notice.ruleSaved', values: { name: profile.name } });
    });
  }
  function removeProfile(profile: Profile) {
    const wasActive = profile.id === profileState?.activeProfileId;
    void perform(async () => {
      showProfiles(await deleteProfile(profile.id));
      setNotice({ key: 'notice.profileDeleted', values: { name: profile.name } });
    }).then(() => { if (wasActive) void refresh(true); });  // the main profile applies again
  }
  async function eraseData() {
    await perform(async () => {
      const result = await clearData();
      showProfiles(result); setAssignments(result.assignments);
      setSync(await lightSync());
      setPendingEffect(undefined);
      setNotice({ key: result.assignments.error ? 'notice.resetPending' : 'notice.dataCleared' });
    });
    void refresh(true);  // the last sent settings shown for the mouse are gone too
  }
  function applyProfile(profile: Profile) {
    void perform(async () => {
      const result = await activateProfile(profile.id);
      setEdits({}); draftProfile.current = undefined;
      setDevices(result.devices);
      setSync(await lightSync());
      setPendingEffect(undefined);
      showProfiles({ profiles, profileState: result.profileState });
      setNotice({ key: `notice.profileActivated.${mode}`, values: { name: result.profile.name } });
    });
  }
  const activeName = profiles.find(item => item.id === profileState?.activeProfileId)?.name;

  const [acceleration, setAcceleration] = useState<boolean | null>(null);
  const mousePanel = device?.kind === 'mouse' && selectedPart === 'body';
  useEffect(() => {
    if (!mousePanel || mode !== 'hardware' || busy) return;
    let current = true;
    const read = () => mouseAcceleration().then(result => {
      if (current) setAcceleration(result.enabled);
    }).catch(failure => {
      if (current) { setAcceleration(null); setError(failure); }
    });
    void read();
    window.addEventListener('focus', read);
    return () => { current = false; window.removeEventListener('focus', read); };
  }, [mousePanel, mode, busy]);

  const kind = selectedPart ? panelKind(selectedPart) : null;
  const parts = device ? partsOf(device.id) : [];
  const caption = hoveredPart ? partLabel(t, hoveredPart, device?.kind) : t('focus.hint');

  return <I18nContext.Provider value={i18n}><div className="showroom" data-view={partOpen ? 'part' : focused ? 'focus' : 'desk'} style={{ '--panel-space': `${inset.right}px` } as CSSProperties}>
    <div className="stage">
      {!sceneActive ? null : devices.length > 0 ? <DeviceScene key={sceneGeneration} onContextLost={rebuildScene} devices={displayDevices} selectedId={device?.id ?? null} selectedPart={partOpen ? selectedPart : null} onSelect={selectDevice} onSelectPart={selectPart} onHover={setHoveredId} onHoverPart={setHoveredPart} keyboardBacklight={gamePreview?.device === 'mx-keys-mini' ? previewLevel ?? keyboardBacklight : keyboardBacklight} inset={inset} labels={sceneLabels} /> : <div className="stage-empty"><Icon name="grid" size={36} /><p>{loading ? t('scene.loading') : t('scene.offline')}</p></div>}
    </div>

    <header className="showroom-bar"><div className="wordmark">PERIPHERAL<span> / </span><span className="muted">STUDIO</span></div><div className="topbar-right"><button className={`chip-button ${profilesOpen ? 'active' : ''}`} aria-expanded={profilesOpen} onClick={() => { closeSettings(); setProfilesOpen(open => !open); }}><Icon name="profiles" size={14} />{game?.active ? 'Counter-Strike 2' : t('profiles.menu')}</button><button className={`chip-button ${settingsOpen ? 'active' : ''}`} aria-expanded={settingsOpen} onClick={() => { setProfilesOpen(false); if (settingsOpen) closeSettings(); else setSettingsOpen(true); }}><Icon name="sliders" size={14} />{t('settings.menu')}</button><div className="language-switch" role="group" aria-label={t('language.label')}>{languages.map(code => <button key={code} type="button" lang={code} aria-label={languageNames[code]} aria-pressed={language === code} className={language === code ? 'active' : ''} onClick={() => changeLanguage(code)}>{code.toUpperCase()}</button>)}</div><span className="simulation-badge"><i />{t(`badge.${mode}`)}</span></div></header>
    {settingsOpen && <div className="profiles-menu" role="dialog" aria-label={t('settings.menu')}>
      <div className="profiles-menu-head"><strong>{t('settings.title')}</strong><button className="text-button" onClick={closeSettings}>{t('action.close')}</button></div>
      <label className="setting-switch"><input type="checkbox" role="switch" checked={trayBatteryIndicators === true}
        disabled={busy || trayBatteryIndicators === undefined} onChange={event => {
          const enabled = event.currentTarget.checked;
          void perform(async () => {
            const saved = await saveTrayBatteryIndicators(enabled);
            setTrayBatteryIndicators(saved.trayBatteryIndicators ?? true);
          });
        }} />
        <span><strong>{t('settings.trayBattery')}</strong><small>{t(mode === 'simulation' ? 'settings.trayBatteryDemo' : 'settings.trayBatteryHint')}</small></span>
      </label>
      <label className="setting-switch"><input type="checkbox" role="switch" checked={startWithWindows === true} disabled={busy || startWithWindows === undefined} onChange={event => changeStartWithWindows(event.target.checked)} /><span><strong>{t('settings.startup')}</strong><small>{startWithWindows === undefined ? t('settings.startupUnavailable') : t('settings.startupHint')}</small></span></label>
      {osd && <>
        <label className="setting-switch"><input type="checkbox" role="switch" checked={osd.enabled} disabled={busy}
          onChange={e => changeOsd('enabled', e.target.checked)} /><span><strong>{t('osd.title')}</strong></span></label>
        {osdEvents.map(key => <label key={key} className="setting-switch"><input type="checkbox" checked={osd[key]}
          disabled={busy || !osd.enabled} onChange={e => changeOsd(key, e.target.checked)} /><span>{t(`osd.${key}`)}</span></label>)}
        <label className="control-label">{t('osd.sample')}<select disabled={busy || !osd.enabled} value={testEvent} onChange={e => setTestEvent(e.target.value as typeof testEvent)}>
          {osdEvents.map(key => <option key={key} value={key}>{t(`osd.${key}`)}</option>)}</select></label>
        <button className="chip-button" disabled={busy || !osd.enabled || !osd[testEvent]}
          onClick={() => void perform(async () => { await previewBatteryOsd(testEvent); })}>{t('osd.test')}</button>
      </>}
      <SyncControls enabled={sync?.enabled === true} disabled={busy || !sync || dirty} onChange={changeSync} />
      {dirty && <small>{t('sync.draft')}</small>}
      <label className="setting-switch"><input type="checkbox" role="switch" checked={mouseLightIdle === true}
        disabled={busy || mouseLightIdle === undefined || mode !== 'hardware'} onChange={event => {
          const enabled = event.currentTarget.checked;
          void perform(async () => {
            setMouseLightIdle((await saveMouseLightIdle(enabled)).mouseLightIdle ?? false);
            setNotice({ key: 'settings.mouseLightIdleSaved' });
          });
        }} />
        <span><strong>{t('settings.mouseLightIdle')}</strong><small>{t(mode === 'hardware' ? 'settings.mouseLightIdleHint' : 'settings.mouseLightIdleUnavailable')}</small></span>
      </label>
      <label className="control-label">{t('settings.idleMinutes')}
        <input key={idleMinutes} type="number" min="1" max="35791394" step="1" required defaultValue={idleMinutes} disabled={busy}
          onKeyDown={e => { if (e.key === 'Enter') e.currentTarget.blur(); }}
          onBlur={e => {
            const input = e.currentTarget, value = input.valueAsNumber;
            if (!input.reportValidity()) { input.value = String(idleMinutes); return; }
            if (value !== idleMinutes) void perform(async () => {
              try { await saveIdleMinutes(value); setIdleMinutes(value); }
              catch (failure) { input.value = String(idleMinutes); throw failure; }
            });
          }} />
      </label>
    </div>}
    {profilesOpen && <ProfilesMenu keyboardLevel={keyboardBacklight} onPreview={setGamePreview} live={game} onGameChange={setGameEnabled} profiles={profiles} state={profileState} busy={busy} dirty={dirty} onPickFile={assignments?.filePicker ? chooseFile : undefined} onActivate={applyProfile} onCreate={saveProfile} onSaveRule={saveRule} onDelete={removeProfile} onClearData={() => void eraseData()} onClose={() => setProfilesOpen(false)} />}

    <div className="toast-stack">
      {profileRecovery && <div className="status-message" role="alert">{language === 'tr' ? 'Profil deposu okunamadı. Veriler korundu. Profil dosyalarını onarıp uygulamayı yeniden başlatın.' : 'Profile storage could not be read. Your data has been preserved. Repair the profile files and restart.'}</div>}
      {Object.entries(delivery).filter(([, state]) => state !== 'sent').map(([id, state]) =>
        <div key={id} className="status-message" role="status">{devices.find(d => d.id === id)?.name ?? id} · {t(state === 'failed' ? 'lighting.failed' : state === 'retry' ? 'lighting.retry' : 'lighting.pending')}</div>)}
      {error !== null && <div className="error-banner" role="alert"><strong>{t('error.title')}</strong> {errorText(language, error)}<button className="text-button" onClick={() => void refresh()} disabled={busy}>{t('error.retry')}</button></div>}
      <div className="status-message" role="status" aria-live="polite">{notice ? t(notice.key, notice.values) : ''}</div>
    </div>

    {devices.length > 0 && !partOpen && <div className="desk-overlay" ref={overlayRef}>
      {!focused ? <>
        <div className="desk-caption">
          {hovered ? <><strong>{hovered.name}</strong><span>{hovered.batteryPercent === null ? t('battery.unreadable') : formatPercent(language, hovered.batteryPercent)}{isCharging(hovered) ? ` · ${t('battery.charging')}` : ''} · {t('desk.open')}</span></> : <><strong>{t('desk.hint')}</strong><span>{t('desk.lightingSimulated')}</span></>}
        </div>
        <nav className="device-dock" aria-label={t('desk.devices')}>{ordered.map(item => <button className={`device-card ${item.id === hoveredId ? 'hovered' : ''}`} key={item.id} disabled={busy} onClick={() => selectDevice(item.id)}><Icon name={deviceIcons[item.kind]} size={18} /><strong>{item.name}</strong><Battery value={item.batteryPercent} charging={isCharging(item)} /></button>)}</nav>
      </> : device && <div className="focus-bar">
        <div className="focus-head"><button className="back-button" onClick={goBack}><Icon name="arrow" size={16} />{t('focus.back')}<kbd>Esc</kbd></button><strong>{device.name}</strong><Battery value={device.batteryPercent} charging={isCharging(device)} /></div>
        <p className="focus-caption">{caption}</p>
        <nav className="part-chips" aria-label={t('focus.parts')}>{parts.map(part => <button key={part} className={`part-chip ${part === hoveredPart ? 'hovered' : ''}`} onClick={() => selectPart(part)}>{partLabel(t, part, device?.kind)}</button>)}</nav>
      </div>}
    </div>}

    {device && partOpen && selectedPart && <aside className="settings-panel" aria-label={t('panel.label')} ref={panelRef} key={`${device.id}:${selectedPart}`}>
      <div className="settings-header"><div className="panel-top"><button className="back-button" onClick={goBack}><Icon name="arrow" size={16} />{device.name}<kbd>Esc</kbd></button><Battery value={device.batteryPercent} charging={isCharging(device)} /></div><div className="device-heading"><h2>{partLabel(t, selectedPart, device?.kind)}</h2><Icon name={kind === 'lighting' ? 'sparkles' : kind === 'assignment' ? 'keys' : deviceIcons[device.kind]} size={26} /></div></div>
      <div className="settings-content" id="settings-content">
        {device.connection !== 'simulated' && device.status?.code !== 'connected' && <div className="notice" role="status">{t('device.offline')}</div>}
        {kind === 'lighting' && <LightingPanel device={device} zone={selectedPart.slice(5)} draft={draft} setDraft={editSettings}
          busy={busy} mode={mode} colorEffects={pendingEffect ?? savedEffects} defaultEffect={sync}
          onEffectsChange={editEffects} synchronized={!!(sync?.enabled && effectDevice)} />}
        {mousePanel && <label className="setting-switch">
          <input type="checkbox" role="switch" aria-label={t('mouse.acceleration')} checked={acceleration === true}
            disabled={busy || acceleration === null || mode !== 'hardware'} onChange={event => {
              const enabled = event.currentTarget.checked;
              void perform(async () => setAcceleration((await mouseAcceleration(enabled)).enabled));
            }} />
          <span><strong>{t('mouse.acceleration')}</strong><small>{mode === 'hardware' ? t('mouse.accelerationHint') : t('mouse.simulationHint')}</small></span>
        </label>}
        {kind === 'general' && <GeneralPanel device={device} draft={draft} setDraft={editSettings} busy={busy} mode={mode} />}
        {selectedPart === 'dpi' && <button className="button secondary" disabled={busy} onClick={() => selectPart('body')}>{t('dpi.open')}<Icon name="sliders" size={16} /></button>}
        {kind === 'assignment' && <AssignmentPanel device={device} control={controlOf(selectedPart)} state={assignments} busy={busy} onSave={action => void storeAssignment(action)} onPickFile={chooseFile} />}
      </div>
      {kind !== 'assignment' && <div className="settings-footer"><div><span className="eyebrow">{panelDirty ? t('footer.unsaved') : activeName ? t('footer.profile') : t('footer.current')}</span><strong>{activeName ?? t('workspace.custom')}</strong></div><div className="footer-actions">{panelDirty && <button className="text-button" disabled={busy} onClick={() => { setPendingEffect(undefined); setEdits({}); draftProfile.current = undefined; }}>{t('action.reset')}</button>}<button className="button primary" disabled={!panelDirty || busy || invalidPalette} onClick={() => void applyChanges()}>{busy ? t('action.working') : t('action.apply')}<Icon name="check" size={16} /></button></div></div>}
    </aside>}
  </div></I18nContext.Provider>;
}

export default App;
