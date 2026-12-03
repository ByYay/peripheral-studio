export interface Settings {
  lightingColor?: string;
  lightingBrightness?: number;
  dpi?: number;
  pollingRate?: number;
  backlightMode?: 'off' | 'auto' | 'manual';
  backlightLevel?: number;
  /** Per-zone colors (aerox: front/middle/rear, g733: top/bottom); override lightingColor. */
  lightingZones?: Record<string, string>;
  lightingEffect?: LightingEffect;
  lightingSpeed?: LightingSpeed;
}

export type LightingEffect = 'static' | 'breathing' | 'rainbow';
export type LightingSpeed = 'slow' | 'normal' | 'fast';

export function nativeEffectSeconds(effect: LightingEffect, speed: LightingSpeed = 'normal') {
  // Spectrum traverses six hues per native cycle. Breathing has one pulse per period.
  return effect === 'rainbow' ? { fast: 0.5, normal: 1, slow: 2 }[speed] : { fast: 2, normal: 4, slow: 6 }[speed];
}

export interface Range {
  min: number;
  max: number;
  step: number;
}

export type SyncDevice = 'aerox-3' | 'g733';
export interface ColorEffect {
  effect: 'fade' | 'cycle' | 'static';
  brightness?: number;
  spectrum: boolean;
  colors: string[];
  seconds: number;
}

export interface DeviceColorEffect extends ColorEffect { zones: string[] }

export interface GameEvent {
  enabled: boolean; color: string; style: string; duration: number; brightness: number;
  minimum: number; maximum: number; speed: number; priority: number;
}
export type GameDevice = SyncDevice | 'mx-keys-mini';
export interface GameProfile {
  transitions: { enabled: boolean; inMs: number; outMs: number; teamMs: number };
  enabled: boolean; automatic: boolean; zones: Record<SyncDevice, string[]>; events: Record<string, GameEvent>;
  devices: Record<GameDevice, boolean>; overrides: Record<GameDevice, Record<string, Partial<GameEvent>>>;
}
export type GamePreview = {device:GameDevice; track:GameTrack} | null;
export interface GameTrack extends GameEvent {
  base?: GameTrack; release?: number; entry?: {start:number; seconds:number; from:Record<string,string>};
  key: string; started: number; phase?: number; signal: number; loop: boolean; zones: string[]; tracks: Record<string, [string, number][]>;
}
export interface GameLive { clock: number; status: string; error: string; active: boolean; overlay: {devices: Partial<Record<GameDevice, GameTrack>>} | null; revision: number }
export interface GameView extends GameLive {
  profile: GameProfile; mode: 'simulation' | 'hardware'; defaults: Record<GameDevice, Record<string, GameEvent>>;
  styles: string[]; monoStyles: string[]; previewOnly: string[];
}

export interface LightSync extends ColorEffect {
  enabled: boolean;
  zones: Record<SyncDevice, string[]>;
  local?: Partial<Record<SyncDevice, DeviceColorEffect | DeviceColorEffect[]>>;
  source?: SyncDevice;
}

export function deviceColorEffects(config: LightSync | undefined, device: SyncDevice): DeviceColorEffect[] {
  const saved = config?.local?.[device];
  return Array.isArray(saved) ? saved : saved ? [saved] : [];
}

export interface Device {
  colorEffects?: (DeviceColorEffect & { phase: number; game?: GameTrack })[];
  id: 'mx-keys-mini' | 'g733' | 'aerox-3';
  name: string;
  kind: 'keyboard' | 'headset' | 'mouse';
  connection: 'simulated' | 'connected' | 'disconnected' | 'unsupported';
  batteryPercent: number | null;
  capabilities: { lighting: boolean; dpi: boolean; pollingRate: boolean; backlight?: boolean };
  settings: Settings;
  desiredSettings?: Settings;
  status?: { code: string; message: string };
  telemetry?: Record<string, unknown> & { reportedDpi?: number; dpiReportedAt?: string; batteryMillivolts?: number; writeVerification?: 'readback' | 'acknowledged'; fnKeys?: 'special' | 'standard'; sharedKeys?: string[] };
  limits: { dpi?: Range; pollingRates?: number[]; backlightLevel?: Range; lightingZones?: string[]; lightingEffects?: LightingEffect[]; lightingSpeedEffects?: LightingEffect[] };
}

export type Language = 'tr' | 'en';

export interface Preferences {
  language: Language;
  /** Present only when Windows can start the app (the installed EXE). */
  startWithWindows?: boolean;
  batteryOsd?: Record<'enabled' | 'charging' | 'unplugged' | 'full' | 'low20' | 'low10' | 'critical5', boolean>;
  trayBatteryIndicators?: boolean;
  mouseLightIdle?: boolean;
  mouseIdleMinutes?: number;
}

/** A time range (local, may pass midnight) or programs (.exe file names) that must be running. */
export type Trigger = { type: 'time'; start: string; end: string } | { type: 'app'; apps: string[] };

export interface Profile {
  id: string;
  name: string;
  /** One main profile is chosen; an automatic one applies while its trigger holds. */
  kind: 'main' | 'automatic';
  settings: Record<string, Settings>;
  trigger?: Trigger;
}

export interface ProfileState {
  mainProfileId: string | null;
  /** Changes made while it is active are saved into it. */
  activeProfileId: string | null;
  activeBy: 'main' | 'rule' | 'manual' | null;
}
