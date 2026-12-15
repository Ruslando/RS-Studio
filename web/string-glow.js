// A lit string says it is in use: steady while its note lasts, fading out after.
// Song time keeps the fade and repeated attacks in step with slowed playback.
import { strikeTime } from "./articulations.js";

export const GLOW_RELEASE_SECONDS = 0.6;
export function stringGlow(mark, t) {
  const n = mark.note || {}, fx = n.fx || {};
  const start = n.start ?? mark.start;
  const end = mark.soundingEnd ?? (fx.staccato ? Math.min(n.end ?? Infinity, start + 0.18) : n.end ?? Infinity);
  if (t >= end + GLOW_RELEASE_SECONDS) return 0;
  const strike = strikeTime(mark, Math.min(t, end - 1e-8));
  if (strike == null || t < strike) return 0;
  const u = Math.max(0, (t - end) / GLOW_RELEASE_SECONDS);
  const release = 1 - u * u * (3 - 2 * u);
  const strength = fx.ghost ? 0.4 : fx.dead ? 0.5 : fx.palmMute ? 0.7 : fx.accent ? 1.15 : 1;
  // Short of full brightness: the pick's pulse has to rise above it.
  return Math.min(1, 0.7 * strength * release);
}

export function stringAttackPulse(mark, t) {
  if (mark.slurred && !mark.tremoloStep) return 0;
  const strike = strikeTime(mark, t);
  if (strike == null) return 0;
  const fx = mark.note?.fx || {};
  const window = Math.min(fx.dead ? 0.04 : 0.1, mark.tremoloStep ? mark.tremoloStep * 0.65 : 0.1);
  const age = t - strike;
  if (age >= window) return 0;
  const strength = fx.ghost ? 0.35 : fx.accent ? 1.2 : 1;
  return Math.min(1, strength * (1 - age / window) ** 2);
}

// The fingertip takes a fretted pick's hit as well as the string lighting up.
// Progress 0..1 through the pulse, or null outside it. Arrivals by hammer, pull or
// legato slide are not picked, so they have none (their technique cue shows instead).
const FRET_STRIKE_SECONDS = 0.22;
export function fretStrikeAt(mark, t) {
  if (mark.dead || (mark.slurred && !mark.tremoloStep)) return null;
  const strike = strikeTime(mark, t);
  if (strike == null) return null;
  const window = mark.tremoloStep ? Math.min(FRET_STRIKE_SECONDS, mark.tremoloStep * 0.8) : FRET_STRIKE_SECONDS;
  const age = t - strike;
  return age >= 0 && age < window ? age / window : null;
}
