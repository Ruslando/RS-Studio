import { STAGE_ANCHORED, stageMono, stageUi } from './constants.js';
import { PAINT, halo } from './stage-paint.js';
import { edgeSlide } from './spectrogram-labels.js';

const NOTE_LABEL_SIZE = 12;
const NOTE_LABEL_SIZES = [10, 11, 12, 13, 14, 15, 16];
function noteLabelSize() {
  const size = Number(document.getElementById('noteLabelSize')?.value);
  return NOTE_LABEL_SIZES.includes(size) ? size : NOTE_LABEL_SIZE;
}

// The shortest note row a label is drawn in. Not tied to the font size: a bigger font must
// not need more zoom to show. A label taller than its row overhangs the note, which its halo
// keeps readable; one that is too wide for the note is still left out (see paintNoteLabel).
export const noteLabelRowHeight = () => 8;

export function paintNoteLabel(ctx, text, x, width, y, height = Infinity, availableWidth = width) {
  if (!text) return;
  ctx.save();
  const preferred = noteLabelSize();
  ctx.font = stageUi(preferred, 600);
  const measured = ctx.measureText(text).width;
  // A note name has one configured, readable size. It is never scaled down (neighboring
  // names would look like a different kind of annotation); it is omitted when the note is
  // too narrow for it or its row too short to carry it at all.
  if (height < noteLabelRowHeight() || availableWidth < measured + 6) { ctx.restore(); return; }
  ctx.textAlign = 'center'; ctx.textBaseline = 'middle';
  ctx.lineWidth = 2.5; ctx.strokeStyle = halo(); ctx.fillStyle = PAINT.text;
  ctx.strokeText(text, x + width / 2, y);
  ctx.fillText(text, x + width / 2, y);
  ctx.restore();
}

// A label just outside x on `side`, so it names a point without covering the note.
export function paintNoteLabelBeside(ctx, text, x, side, y, height, availableWidth) {
  if (!text) return;
  ctx.save(); ctx.font = stageUi(noteLabelSize(), 600);
  const half = ctx.measureText(text).width / 2 + 5; ctx.restore();
  paintNoteLabel(ctx, text, x + (side === 'left' ? -half : half), 0, y, height, availableWidth);
}

export function paintSlideLabel(ctx, slide, x0, x1, y, height = Infinity) {
  const mark = edgeSlide(slide);
  if (mark) paintNoteLabel(ctx, mark.glyph, mark.side === 'left' ? x0 - 9 : x1 + 9, 0, y, height, Math.abs(x1 - x0));
}

// The string and fret, built into the note: a cap in the string's colour at its start, the
// fret in it. Returns the width the cap takes, 0 when the note or its row has no room for it.
// Text on the cap is ink or paper, whichever reads on the colour.
const onColour = (colour) => {
  const v = parseInt(/^#[0-9a-f]{6}$/i.test(colour) ? colour.slice(1) : '808080', 16);
  return 0.299 * ((v >> 16) & 255) + 0.587 * ((v >> 8) & 255) + 0.114 * (v & 255) > 140 ? PAINT.ink : PAINT.paper;
};
export function paintNoteCap(ctx, fret, colour, x, y, width, rowHeight) {
  if (rowHeight < noteLabelRowHeight() || fret == null) return 0;
  ctx.save();
  ctx.font = stageMono(STAGE_ANCHORED, 600);
  const text = String(fret), cap = Math.max(12, Math.ceil(ctx.measureText(text).width) + 7), inset = Math.min(2, rowHeight * .12);
  if (width < cap + 3) { ctx.restore(); return 0; }
  ctx.beginPath(); ctx.roundRect(x, y - rowHeight / 2 + inset, cap, rowHeight - 2 * inset, 2);
  ctx.fillStyle = colour; ctx.fill();
  ctx.textAlign = 'center'; ctx.textBaseline = 'middle'; ctx.fillStyle = onColour(colour);
  ctx.fillText(text, x + cap / 2, y + .5);
  ctx.restore();
  return cap;
}
