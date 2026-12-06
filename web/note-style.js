// How a note body is painted: three styles, picked in Settings, Editor.
//   solid  a tinted glass bar with a coloured edge
//   lens   the note lightens the sound under it; the layer colour marks the edges
//   frame  an empty frame with a dark keyline; the sound shows through (the default)
// Everything that is not the body (names, tags, warnings) is the same in all three.
import { easedCurveAt } from './bend.js';
import { PAINT } from './stage-paint.js';
import { hexA } from './util.js';

export const NOTE_STYLES = ['solid', 'lens', 'frame'];
let style = 'frame';
export const noteStyle = () => style;
export function setNoteStyle(value) { style = NOTE_STYLES.includes(value) ? value : 'frame'; }

function rectangle(ctx, x, y, width, height, radius) {
  ctx.beginPath();
  if (ctx.roundRect) ctx.roundRect(x, y, width, height, Math.max(0, radius));
  else ctx.rect(x, y, width, height);
}

// The body of a flat note that is not selected. `y`/`height` are the row without its inset.
export function paintFlatBody(ctx, x, y, width, height, color, hovered, emphasis, attack = true) {
  const radius = Math.min(2, width / 2, height / 2), edge = hovered ? PAINT.text : color;
  ctx.save();
  if (style === 'lens') {
    ctx.globalCompositeOperation = 'screen';
    ctx.fillStyle = hexA(PAINT.paper, hovered ? .46 : .32); ctx.fillRect(x, y, width, height);
    ctx.globalCompositeOperation = 'source-over';
    for (const ey of [y - .75, y + height - 1.5 + .75]) {
      ctx.fillStyle = hexA(PAINT.ink, .45); ctx.fillRect(x, ey - .75, width, 3);
      ctx.fillStyle = edge; ctx.fillRect(x, ey, width, 1.5);
    }
    if (attack) { ctx.fillStyle = color; ctx.fillRect(x, y - .75, Math.min(3, width), height + 1.5); }
  } else if (style === 'frame') {
    if (hovered) { rectangle(ctx, x + 1, y + 1, Math.max(0, width - 2), Math.max(0, height - 2), radius); ctx.fillStyle = hexA(PAINT.paper, .16); ctx.fill(); }
    rectangle(ctx, x + .75, y + .75, Math.max(1, width - 1.5), Math.max(1, height - 1.5), radius);
    ctx.lineWidth = 3.5; ctx.strokeStyle = hexA(PAINT.ink, .7); ctx.stroke();
    ctx.lineWidth = 1.5; ctx.strokeStyle = edge; ctx.stroke();
    if (emphasis > 0) { ctx.lineWidth = 1; ctx.strokeStyle = hexA(PAINT.text, emphasis * .65); ctx.stroke(); }
  }
  ctx.restore();
}

// ---- ribbons: a bend or slide drawn as an outline that follows the pitch ----
// Points of the curve's centre and of both its edges, one every 2px across the note.
// The edges are offset along the normal, so a steep part keeps the ribbon's full width.
function sampleRibbon(x, w, ym, pts, rowH, half) {
  const steps = Math.max(2, Math.ceil(w / 2)), centre = [], top = [], bottom = [];
  const at = (i) => { const t = i / steps; return [x + w * t, ym - easedCurveAt(pts, t) * rowH]; };
  for (let i = 0; i <= steps; i++) {
    const [px, py] = at(i), [ax, ay] = at(Math.max(0, i - 1)), [bx, by] = at(Math.min(steps, i + 1));
    const dx = bx - ax, dy = by - ay, len = Math.hypot(dx, dy) || 1, nx = -dy / len, ny = dx / len;
    centre.push([px, py]); top.push([px + nx * half, py + ny * half]); bottom.push([px - nx * half, py - ny * half]);
  }
  return { centre, top, bottom };
}

function line(ctx, points) {
  ctx.beginPath(); ctx.moveTo(points[0][0], points[0][1]);
  for (let i = 1; i < points.length; i++) ctx.lineTo(points[i][0], points[i][1]);
}

// `pts` as in bendCurve: [time 0..1, semitones]. `ym` is the row centre of the note's pitch.
export function paintRibbon(ctx, x, w, ym, pts, rowH, color, hovered = false, emphasis = 0) {
  const half = rowH / 2, { centre, top, bottom } = sampleRibbon(x, w, ym, pts, rowH, half);
  const edge = hovered ? PAINT.text : color;
  ctx.save();
  ctx.lineCap = 'butt'; ctx.lineJoin = 'round';
  const body = (alpha, widthLess = 3) => {
    line(ctx, centre); ctx.lineWidth = Math.max(1, rowH - widthLess); ctx.strokeStyle = alpha; ctx.stroke();
  };
  const outline = (lineWidth, colour, inset = 0) => {
    const k = inset / half, mix = (a, b) => [a[0] + (b[0] - a[0]) * k, a[1] + (b[1] - a[1]) * k];
    const outer = top.map((p, i) => mix(p, centre[i])), inner = bottom.map((p, i) => mix(p, centre[i]));
    ctx.lineWidth = lineWidth; ctx.strokeStyle = colour;
    for (const edgeLine of [outer, inner]) { line(ctx, edgeLine); ctx.stroke(); }
    ctx.beginPath(); ctx.moveTo(...outer[0]); ctx.lineTo(...inner[0]);
    ctx.moveTo(...outer.at(-1)); ctx.lineTo(...inner.at(-1)); ctx.stroke();
  };
  if (style === 'lens') {
    ctx.globalCompositeOperation = 'screen'; body(hexA(PAINT.paper, hovered ? .46 : .32)); ctx.globalCompositeOperation = 'source-over';
    line(ctx, top); ctx.lineWidth = 3; ctx.strokeStyle = hexA(PAINT.ink, .45); ctx.stroke();
    line(ctx, bottom); ctx.stroke();
    outline(1.5, edge, .75);
  } else {
    if (style === 'solid') body(hexA(color, hovered ? .4 : .28));
    outline(3.5, hexA(PAINT.ink, style === 'solid' ? .8 : .7), .75);
    outline(1.5, edge, .75);
  }
  if (emphasis > 0) outline(1, hexA(PAINT.text, emphasis * .65), .75);
  ctx.restore();
}
