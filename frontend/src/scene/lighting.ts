import { Color } from 'three';
import type { Device, LightingEffect, LightingSpeed, Settings } from '../types';

export type PreviewAnimation = 'static' | 'breathing' | 'spectrum';

/** Lighting zones rendered per device, in the order of the geometry `zone` attribute channels. */
export const LIGHT_ZONES = { 'aerox-3': ['front', 'middle', 'rear'], 'g733': ['top', 'bottom'] } as const;

// Phase in palette steps, matching the three hardware zones.
export function mouseCyclePhase(index: number) {
  return -0.5 * index;
}

type PreviewEffect = NonNullable<Device['colorEffects']>[number];

export function previewEffectZones(device: Device['id'], plan: PreviewEffect): PreviewEffect[] {
  if (device !== 'aerox-3' || plan.effect !== 'cycle' || plan.zones.length < 2) return [plan];
  const order: readonly string[] = LIGHT_ZONES['aerox-3'];
  return plan.zones.map(zone => ({ ...plan, zones: [zone], phase: mouseCyclePhase(order.indexOf(zone)) }));
}

export function brightness(value: number | undefined) {
  return Number.isFinite(value) ? Math.min(100, Math.max(0, value!)) / 100 : 0.65;
}

const HEX = /^#[0-9a-f]{6}$/i;

export function safeColor(value: string | undefined, fallback = '#72e8cc') {
  return value && HEX.test(value) ? value : fallback;
}

/** Zone colour: a valid settings.lightingZones entry overrides settings.lightingColor. */
export function zoneColor(settings: Pick<Settings, 'lightingColor' | 'lightingZones'>, zone: string) {
  const zones = settings.lightingZones;
  const value = zones && Object.prototype.hasOwnProperty.call(zones, zone) ? zones[zone] : undefined;
  return typeof value === 'string' && HEX.test(value) ? value : safeColor(settings.lightingColor);
}

/** Per-device effect (settings.lightingEffect) wins over the global preview animation; reduced motion is static. */
export function resolveEffect(effect: LightingEffect | undefined, fallback: PreviewAnimation, reducedMotion = false): PreviewAnimation {
  if (reducedMotion) return 'static';
  if (effect === 'rainbow') return 'spectrum';
  if (effect === 'breathing' || effect === 'static') return effect;
  return fallback;
}

type DisplayConnection = { connection: string; status?: { code: string } };

export function canShowDeviceLights(device: DisplayConnection) {
  return device.connection === 'simulated' || (device.connection === 'connected'
    && (!device.status || device.status.code === 'connected'));
}

/**
 * Zone intensity 0..1 for a device. Safety rule: a non-simulated device without an acknowledged
 * lightingBrightness stays dark (never infer real lighting state).
 */
export function lightingAmount(device: DisplayConnection & { settings: { lightingBrightness?: number } }) {
  if (!canShowDeviceLights(device)) return 0;
  return device.connection !== 'simulated' && device.settings.lightingBrightness === undefined
    ? 0 : brightness(device.settings.lightingBrightness);
}

/** MX Keys Mini white backlight 0..100 -> 0..1; missing/invalid means off. */
export function backlightLevel(value: number | undefined) {
  return Number.isFinite(value) ? Math.min(100, Math.max(0, value!)) / 100 : 0;
}

/** Animation rate for settings.lightingSpeed, matching the devices (breathing 6/4/2 s, rainbow 12/6/3 s). */
export function effectRate(animation: PreviewAnimation, speed: LightingSpeed | undefined) {
  if (speed === 'fast') return 2;
  if (speed === 'slow') return animation === 'spectrum' ? 0.5 : 2 / 3;
  return 1;
}

export function breathingGain(position: number) {
  const phase = position - Math.floor(position);
  const ramp = 1 - Math.abs(2 * phase - 1);
  const edge = Math.min(ramp, 1 - ramp);
  const corner = 0.16;
  const distance = edge < corner ? edge * edge / (2 * corner) : edge - corner / 2;
  const rise = distance / (1 - corner);
  return 0.05 + 0.95 * (ramp <= 0.5 ? rise : 1 - rise);
}

// Mutates a reusable Color: no per-frame allocations or React state updates.
// At rate 1 breathing takes 4 s and the spectrum 6 s, like the devices' normal speed.
export function sampleLighting(target: Color, base: string | Color, amount: number, animation: PreviewAnimation, seconds: number, phase = 0) {
  target.set(base);
  if (animation === 'spectrum') target.setHSL((seconds / 6 + phase) % 1, 0.85, 0.60);
  const pulse = animation === 'breathing' ? breathingGain(seconds / 4 + phase) : 1;
  return amount * pulse;
}
