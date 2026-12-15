import { $ } from './dom.js';
import { paintBarNumber, paintNoteRow, paintTimeGridLine } from './timeline-paint.js';
import { S } from './store.js';
import { TAG_H, chipColour, chipFont, paintChip, paintDots, paintLeader } from './effect-chip-paint.js';
import { noteLabelRowHeight, paintNoteCap, paintNoteLabel, paintSlideLabel } from './note-label-paint.js';
import { resolveNoteAppearance, spectrogramLabel, spectrogramLabelOptions, stringLabel } from './spectrogram-labels.js';
import { rsStringKey } from './string-colors.js';
import { PAINT } from './stage-paint.js';
import { dpr } from './util.js';
import { drawFretboardSettingsPreview } from './fretboard.js';
import { notePreviewLayout } from './editor-preview-layout.js';

// A standard guitar, highest string first: the preview's second string is the B.
const PREVIEW_TUNING = [64, 59, 55, 50, 45, 40];
let noteHover = -1, boardFrame = 0, boardStart = null, boardHover = false;
const reducedMotion = matchMedia('(prefers-reduced-motion: reduce)');
// The stage's row height, but tall enough for the chosen label size: the
// preview is there to show the labels, which a short row leaves out.
const previewRowHeight = () => Math.max(S.state?.rowH || 12, noteLabelRowHeight());

export function drawNoteAppearancePreview() {
  const canvas = $('noteAppearancePreview');
  if (!canvas) return;
  const width = Math.max(260, canvas.clientWidth || 420), height = 128, dp = dpr();
  canvas.width = Math.round(width * dp); canvas.height = Math.round(height * dp);
  const ctx = canvas.getContext('2d');
  ctx.setTransform(dp, 0, 0, dp, 0, 0);
  ctx.fillStyle = PAINT.ground; ctx.fillRect(0, 0, width, height);
  ctx.lineWidth = 1; ctx.strokeStyle = PAINT.gridBeat;
  const layout = notePreviewLayout(width, previewRowHeight());
  // The stage's grid, half-beat subdivision included, and its bar numbers.
  for (let half = 0; half * layout.cellWidth / 2 < width; half++)
    paintTimeGridLine(ctx, half * layout.cellWidth / 2, 0, height, half % 8 ? half % 2 ? 'sub' : 'beat' : 'bar');
  for (let bar = 0; bar * 4 * layout.cellWidth < width; bar++)
    paintBarNumber(ctx, bar * 4 * layout.cellWidth, height - 3, String(bar + 1));
  const options = spectrogramLabelOptions(), laneColor = S.state?.lanes.find(lane => lane.active)?.color || PAINT.ok;
  for (let i = 0; i < 2; i++) {
    const { x, y, width: span, height: rowHeight } = layout.notes[i], hovered = i === noteHover;
    const note = { pitch: [64, 67][i], slide: ['inBelow', 'outUp'][i], fx: { palmMute: i === 1 } };
    const { mode, effects } = resolveNoteAppearance(options, hovered);
    paintNoteRow(ctx, x, y, span, rowHeight, laneColor, false, hovered);
    // The string and fret are the cap at the note's start; the name and effect marks are the label.
    const cap = mode === 'positions' || mode === 'both' ? paintNoteCap(ctx, stringLabel(options.stringLabel, 1, PREVIEW_TUNING), [5, 8][i] + (options.fromNut ? 2 : 0), PAINT[rsStringKey(1, PREVIEW_TUNING.length)], x, y + rowHeight / 2, span, rowHeight) : 0;
    const label = spectrogramLabel(note, null, mode === 'notes' || mode === 'both' ? 'notes' : 'none', [], 0);
    paintNoteLabel(ctx, label, x + cap, span - cap, y + rowHeight / 2, rowHeight);
    // The effect is a chip under the note, with a dotted line to the end of a palm mute, as on the stage.
    if (effects && note.fx.palmMute) {
      const top = y + rowHeight + 3;
      ctx.save(); ctx.font = chipFont(); ctx.textAlign = 'center'; ctx.textBaseline = 'middle';
      const w = ctx.measureText('Palm mute').width + 9;
      paintLeader(ctx, x + 3.5, y + rowHeight, top, laneColor);
      paintChip(ctx, x, top, w, 'Palm mute', chipColour('Palm mute'));
      if (span > w + 5) paintDots(ctx, x + w + 3, x + span, top + TAG_H / 2);
      ctx.restore();
    }
    if (effects) paintSlideLabel(ctx, note.slide, x, x + span, y + rowHeight / 2, rowHeight);
  }
}

function boardTick(now) {
  boardFrame = 0;
  const canvas = $('fretboardSettingsPreview');
  if (!boardHover || document.hidden || canvas.closest('[hidden]') || reducedMotion.matches) return;
  boardStart ??= now;
  drawFretboardSettingsPreview(1.5 + (now - boardStart) / 1000);
  boardFrame = requestAnimationFrame(boardTick);
}

function resetBoard() {
  cancelAnimationFrame(boardFrame); boardFrame = 0; boardStart = null;
  const canvas = $('fretboardSettingsPreview');
  if (canvas.closest('[hidden]') || !canvas.matches(':hover')) boardHover = false;
  drawFretboardSettingsPreview(1.5);
  if (boardHover && !document.hidden && !reducedMotion.matches)
    boardFrame = requestAnimationFrame(boardTick);
}

export function refreshEditorPreviews() {
  const note = $('noteAppearancePreview');
  if (!note.matches(':hover') && document.activeElement !== note) noteHover = -1;
  drawNoteAppearancePreview(); resetBoard();
}

export function initEditorPreviews() {
  const note = $('noteAppearancePreview'), board = $('fretboardSettingsPreview');
  note.addEventListener('mousemove', event => {
    const rect = note.getBoundingClientRect(), x = event.clientX - rect.left, y = event.clientY - rect.top;
    const layout = notePreviewLayout(Math.max(260, note.clientWidth || 420), previewRowHeight());
    noteHover = layout.notes.findIndex(rect => x >= rect.x - 14 && x <= rect.x + rect.width + 14 && y >= rect.y && y <= rect.y + rect.height);
    drawNoteAppearancePreview();
  });
  note.addEventListener('mouseleave', () => { noteHover = -1; drawNoteAppearancePreview(); });
  note.addEventListener('focus', () => { noteHover = 1; drawNoteAppearancePreview(); });
  note.addEventListener('blur', () => { noteHover = -1; drawNoteAppearancePreview(); });
  board.addEventListener('mouseenter', () => { boardHover = true; resetBoard(); });
  board.addEventListener('mouseleave', () => { boardHover = false; resetBoard(); });
  document.addEventListener('visibilitychange', resetBoard);
  reducedMotion.addEventListener('change', resetBoard);
  new ResizeObserver(refreshEditorPreviews).observe($('spTrace'));
  refreshEditorPreviews();
}
