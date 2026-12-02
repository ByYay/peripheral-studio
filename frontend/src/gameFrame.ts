import type { GameProfile, GameTrack } from './types';

let offset = Date.now() / 1000 - performance.now() / 1000;
export function setGameClock(now: number) { offset = now - performance.now() / 1000; }
export function gameTime() { return offset + performance.now() / 1000; }

function ease(value: number) {
  const x = Math.max(0, Math.min(1, value));
  return x * x * (3 - 2 * x);
}
function rgb(color: string) { return [1,3,5].map(i => parseInt(color.slice(i,i+2),16)); }
function mix(a: number[], b: number[], t: number) {
  return a.map((v,i) => Math.round(v + (b[i]-v)*t));
}
function raw(track: GameTrack, zone: string, now: number) {
  const frames = track.tracks[zone];
  if (!frames?.length) return undefined;
  const elapsed = Math.max(0, now - track.started);
  let u = elapsed * track.speed / track.duration + (track.phase ?? 0);
  if (!track.loop && ['out','explosion','slowFade','smoothWave','fadeInOut','victory'].includes(track.style)) {
    u = Math.min(1, elapsed / track.duration) ** (1 / track.speed);
  } else if (track.loop || (track.speed > 1 && elapsed < track.duration)) u %= 1;
  const x = Math.min(u, 1) * (frames.length - 1), i = Math.floor(x);
  const [color, a] = frames[i], [next,b] = frames[Math.min(i + 1, frames.length - 1)];
  const gain = (a + (b - a) * (x - i)) / 100;
  const level = (track.minimum + (track.maximum - track.minimum) * gain) * track.signal * track.brightness / 10000;
  return mix(rgb(color),rgb(next),x-i).map(v => Math.round(v*level));
}
function sample(track: GameTrack, zone: string, now: number): number[] {
  const base = track.base && sample(track.base,zone,now);
  let channels = raw(track,zone,now) ?? base ?? [0,0,0];
  if (base && !track.loop) {
    const remaining = track.started + track.duration - now;
    if (remaining <= 0) channels = base;
    else if (track.release) channels = mix(base,channels,ease(remaining/track.release));
  }
  const entry = track.entry;
  if (entry?.from[zone]) channels = mix(rgb(entry.from[zone]),channels,ease((now-entry.start)/entry.seconds));
  return channels;
}
export function gameFrame(track: GameTrack, zone: string, now: number) {
  const channels = sample(track,zone,now);
  const max = Math.max(...channels);
  return {color:'#'+channels.map(v=>Math.round(max ? v*255/max : 0).toString(16).padStart(2,'0')).join(''),level:max/255};
}


export function keyboardPreview(track: GameTrack, level: number, transitions: GameProfile['transitions']): GameTrack {
  const value = Math.round(255 * level / 100).toString(16).padStart(2,'0');
  const from = '#' + value.repeat(3);
  const base: GameTrack = {...track, key:'backlight', style:'solid', loop:true, signal:1, brightness:level,
    minimum:100, maximum:100, tracks:{white:[['#ffffff',100]]}};
  const attack = transitions.enabled ? Math.min(track.duration/2,transitions.inMs/1000) : 0;
  return {...track, base, release:transitions.enabled ? Math.min(track.duration/2,transitions.outMs/1000) : 0,
    entry:attack ? {start:track.started,seconds:attack,from:{white:from}} : undefined};
}
