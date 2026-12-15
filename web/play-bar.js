// The top bar's readouts: where the playhead is and what is in force there.
// draw.js refreshes them with every frame, so seeking, playing and editing all reach them.
import { $, scroll } from "./dom.js";
import { S } from "./store.js";
import { barNumberAt, gridAt } from "./grid-read.js";
import { gridDivLabelFor } from "./grid-controls.js";
import { createOverviewTime, formatTimelineTime } from "./timeline-time.js";
import { closeMarkerPop, openMarkerPop } from "./markers.js";
import { closeSectionMarkerPop, sectionList } from "./section-markers.js";
import { closePhraseMarkerPop, phraseList } from "./phrase-markers.js";
import { closeCrowdEventPop } from "./crowd-events.js";
import { closeToneMarkerPop } from "./tone-markers.js";
import { closeCommentPop } from "./comments.js";
import { buildMenu, ensureCtxMenu, hideNoteMenu, noteMenuEl, placeCtxMenu } from "./editor-menu.js";
import { setPlaybackCursor } from "./tracing.js";
import { moveViewportTo } from "./viewport-motion.js";
import { xOf } from "./geometry.js";
import { draw } from "./repaint.js";

let shown = 0;   // the time the bar describes, which its popovers open on
let clock = null;   // the time field: typed into like the overview's

function set(id, text) {
  const value = $(id).querySelector("b");
  if (value.textContent !== text) value.textContent = text;
}

// The one in force at a time: the last that starts at or before it.
const current = (list, time) => list.findLast((item) => item.t <= time + 1e-3);

// A section or phrase cell: the name in force, and a list to open while there is anything in it.
function setName(id, kind, list, time) {
  const button = $(id), name = current(list, time)?.name;
  set(id, name || "–");
  button.disabled = !list.length;
  const title = name ? `${kind}: ${name}` : list.length ? `${kind}s` : `No ${kind.toLowerCase()}s yet`;
  if (button.dataset.said !== title) button.title = button.dataset.said = title;
}

export function syncPlayBar(time) {
  if (!S.state) return;
  shown = time;
  clock.sync(time, Number(S.state.duration) || Number(S.state.scoreDuration) || 0, 1, 0);
  const bar = barNumberAt(time);
  set("pbBar", bar ? String(bar) : "–");
  const seg = gridAt(time);
  set("pbBpm", seg.bpm ? String(+Number(seg.bpm).toFixed(2)) : "–");
  set("pbSig", `${seg.tsNum}/${seg.tsDen}`);
  set("pbGrid", gridDivLabelFor(seg.subdiv || 1));
  setName("pbSection", "Section", sectionList(), time);
  setName("pbPhrase", "Phrase", phraseList(), time);
}

function jump(t) {
  setPlaybackCursor(t);
  moveViewportTo(xOf(t) - scroll.clientWidth / 2);
  draw();
}

// One thing open at a time, whether the bar opened it or a flag did.
function closeViews() {
  closeMarkerPop(); closeSectionMarkerPop(); closePhraseMarkerPop();
  closeCrowdEventPop(); closeToneMarkerPop(); closeCommentPop(); hideNoteMenu();
}

function openList(id, list, x, y) {
  const menu = ensureCtxMenu(), here = current(list, shown);
  menu.innerHTML = "";
  menu.dataset.origin = "playbar";   // stays open while playback scrolls the stage
  menu.dataset.owner = id;
  buildMenu(menu, list.map((item) => ({
    label: (item === here ? "✓ " : "") + item.name, note: formatTimelineTime(item.t), fn: () => jump(item.t),
  })));
  placeCtxMenu(menu, x, y);
}

const listShown = (id) => !!noteMenuEl && !noteMenuEl.hidden && noteMenuEl.dataset.origin === "playbar" && noteMenuEl.dataset.owner === id;

export function initPlayBar() {
  clock = createOverviewTime({
    root: $("pbClock"), button: $("pbTimeLabel"), input: $("pbTimeInput"),
    getProject: () => S.state, getTime: () => shown, onSeek: jump,
  });
  // A cell opens its view, and closes it when pressed again.
  const cell = (id, isOpen, open) => {
    let wasOpen = null;   // asked on the way down: a press outside a list closes it first
    $(id).addEventListener("mousedown", () => { wasOpen = isOpen(); });
    $(id).addEventListener("click", () => {
      const close = wasOpen ?? isOpen();   // the keyboard clicks without a mousedown
      wasOpen = null;
      closeViews();
      if (close) return;
      const box = $(id).getBoundingClientRect();
      open(box.left, box.bottom + 4);
    });
  };
  // Each of the three opens the tempo marker with only its own field.
  for (const [id, part] of [["pbBpm", "bpm"], ["pbSig", "ts"], ["pbGrid", "subdiv"]])
    cell(id, () => !$("markerPop").hidden && $("markerPop").dataset.only === part,
      (x, y) => openMarkerPop(x, y, gridAt(shown), undefined, part));
  for (const [id, list] of [["pbSection", sectionList], ["pbPhrase", phraseList]])
    cell(id, () => listShown(id), (x, y) => openList(id, list(), x, y));

  // A narrower window tightens the field, then drops the words that its values do not
  // need, and only then gives it a row of its own. Nothing is ever hidden.
  const toolbar = $("transport"), steps = ["pb-tight-fit", "pb-bare", "pb-own-row"];
  new ResizeObserver(() => {
    toolbar.classList.remove(...steps);
    for (const step of steps) {
      if (toolbar.scrollWidth <= toolbar.clientWidth) break;
      toolbar.classList.add(step);
    }
  }).observe(toolbar);

  // The desktop window draws its own title bar: the project's name belongs there.
  if ("frameless" in document.documentElement.dataset) {
    $("titlebar").removeAttribute("aria-hidden");
    $("titlebar").append($("projTab"));
  }
}
