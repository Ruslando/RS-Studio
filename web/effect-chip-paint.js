// The pieces of an effect tag (effect-tag-paint.js on the stage, editor-previews.js in Settings):
// a small chip with the effect's name, and the dotted line from it to where the effect ends.
import { stageUi } from './constants.js';
import { PAINT } from './stage-paint.js';
import { hexA } from './util.js';

export const TAG_PX = 11, TAG_H = 13;
// The chip's border by kind: how the note sounds (muted), how it is played, how loud.
const MUTES = new Set(['Palm mute', 'Dead note']), LOUDNESS = new Set(['Ghost note', 'Accent', 'Staccato']);
export const chipColour = (word) => MUTES.has(word) ? PAINT.label : LOUDNESS.has(word) ? PAINT.warn : PAINT.accent;
export const chipFont = () => stageUi(TAG_PX, 600);

// The text must be drawn with chipFont(), centred on the middle (textAlign center, baseline middle).
export function paintChip(ctx, x, top, width, text, colour) {
  ctx.beginPath(); ctx.roundRect(x, top, width, TAG_H, 3);
  ctx.fillStyle = hexA(PAINT.chrome, 0.88); ctx.fill();
  ctx.beginPath(); ctx.roundRect(x + .5, top + .5, width - 1, TAG_H - 1, 3);
  ctx.lineWidth = 1; ctx.strokeStyle = hexA(colour, 0.8); ctx.stroke();
  ctx.fillStyle = PAINT.text; ctx.fillText(text, x + width / 2, top + TAG_H / 2 + .5);
}

// Round dots at height `mid` from `from` to `to`.
export function paintDots(ctx, from, to, mid) {
  ctx.save(); ctx.lineCap = 'round'; ctx.setLineDash([0.1, 4.2]);
  ctx.beginPath(); ctx.moveTo(from, mid); ctx.lineTo(to, mid);
  ctx.lineWidth = 4.2; ctx.strokeStyle = hexA(PAINT.ink, 0.8); ctx.stroke();
  ctx.lineWidth = 2; ctx.strokeStyle = PAINT.text; ctx.stroke();
  ctx.restore();
}

// A thin line from a note to its chips, so it is clear whose they are.
export function paintLeader(ctx, x, from, to, colour) {
  ctx.beginPath(); ctx.moveTo(x, from); ctx.lineTo(x, to);
  ctx.lineWidth = 3; ctx.strokeStyle = hexA(PAINT.ink, 0.7); ctx.stroke();
  ctx.lineWidth = 1; ctx.strokeStyle = colour; ctx.stroke();
}
