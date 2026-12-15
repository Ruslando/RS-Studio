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

// The string and fret, built into the note: a cap in the string's colour at its start, with the
// string's name or number and the fret on it. A note too short for both gets the fret alone, then a
// plain colour cap over the whole note (atEnd: against the end of the room, for a cap left of a point). Returns the width the cap takes, 0 when the row is too low.
// The text is always ink: it reads on every string colour, where a white or black chosen by
// brightness would change from string to string.
export function paintNoteCap(ctx, stringName, fret, colour, x, y, width, rowHeight, atEnd = false) {
  if (rowHeight < noteLabelRowHeight() || fret == null) return 0;
  ctx.save();
  ctx.font = stageMono(STAGE_ANCHORED, 600);
  const inset = Math.min(2, rowHeight * .12), wide = (text) => Math.max(12, Math.ceil(ctx.measureText(text).width) + 7);
  // The string and fret if they fit; else the fret alone; else the cap is the whole note, with the fret if even that fits.
  let text = stringName ? `${stringName} ${fret}` : String(fret), cap = wide(text);
  if (cap + 3 > width && stringName) { text = String(fret); cap = wide(text); }
  if (cap + 3 > width) {
    cap = width - 2;
    if (cap < 3) { ctx.restore(); return 0; }
    if (ctx.measureText(text).width + 2 > cap) text = '';
  }
  if (atEnd) x += width - cap;   // the cap sits against the far end of the room it is given
  ctx.beginPath(); ctx.roundRect(x, y - rowHeight / 2 + inset, cap, rowHeight - 2 * inset, 2);
  ctx.fillStyle = colour; ctx.fill();
  ctx.textAlign = 'center'; ctx.textBaseline = 'middle'; ctx.fillStyle = PAINT.ink;
  if (text) ctx.fillText(text, x + cap / 2, y + .5);
  ctx.restore();
  return cap;
}
