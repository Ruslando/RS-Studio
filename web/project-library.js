// The project library UI: the welcome/launcher screen shown whenever no project
// is open, and the File ▸ Open project… picker. Both browse the same library and
// share one row builder, so they live together — the picker is the launcher's
// list shown inside the editor.
//
// This module knows nothing about opening a project. "No project is open" is a
// state `project.js` owns; this is only the screen it shows for it. Everything
// that would point back — create a project, load a .chart, open a job — arrives as
// a callback through `initProjectLibrary`, so the import edge runs one way:
// project.js → here. That is what lets the launcher come out of the 1,900-line
// project module without the two of them importing each other.

import { confirmAction } from "./dialog.js";
import { modalOpen } from "./modal-focus.js";
import { icon } from './icons.js';
import { $, appbar, openProjBackdrop, openProjClose, openProjList, openProjMenuBtn, recentCountEl, recentListEl, recentNextBtn, recentPageEl, recentPageSizeSel, recentPaginationEl, recentPrevBtn, recentSearchEl, welcome, welcomeNewBtn, welcomeOpenBtn, welcomeRecent, welcomeVersion } from "./dom.js";
import { ESC_DEPTH, registerEscapeLayer } from "./escape-stack.js";
import { toast } from "./notify.js";
import { projectCardInfo } from "./project-card.js";
import { refreshRocksmithReadiness } from "./setup.js";
import { isAudioFile, isGuitarProFile } from "./util.js";
import { fillPreview } from "./library-preview.js";
import { stopSong } from "./library-player.js";

// Set by initProjectLibrary. See the module banner: these are the only way out.
let onNewProject = () => {};
let onOpenProjectFile = () => {};
let onPickProject = () => {};

// ---- the launcher ----
export function showWelcome() {
  selectRecent(null);   // closed before the screen shows, so it does not shrink in view
  appbar.hidden = true;
  welcome.hidden = false;
  setDropping(false);
  loadVersion();
  loadRecents();
  refreshRocksmithReadiness();
}

export function hideWelcome() {
  stopSong();
  setDropping(false);
  // A focused list row left behind would swallow the editor's keys.
  if (welcome.contains(document.activeElement)) document.activeElement.blur();
  welcome.hidden = true;
  appbar.hidden = false;
}

function setDropping(on) {
  if (welcome) welcome.classList.toggle("is-dropping", !!on);
}

let versionLoaded = false;
async function loadVersion() {
  if (!welcomeVersion || versionLoaded) return;
  versionLoaded = true;
  try {
    const data = await (await fetch("/api/version")).json();
    if (data.version) {
      welcomeVersion.textContent = `v${data.version} · ${data.variant} version`;
      welcomeVersion.title = data.variant === "CUDA" && !data.cuda_available
        ? "CUDA is installed, but no CUDA device is accessible. Models will use CPU where supported."
        : "";
      welcomeVersion.hidden = false;
    }
  } catch {
    versionLoaded = false;
    welcomeVersion.hidden = true;
  }
}

const EMPTY_FOLDER_SVG = icon('folderClosed', 24);
const NO_MATCH_SVG = icon('search', 24);
const PROJECT_ART_SVG = icon('waveform', 22);
const TRASH_SVG = icon('trash', 14);

let recentItems = [];
let recentPage = 0;
let recentPick = null;   // the job whose details are open; the pane's buttons act on this one
const RECENT_PAGE_SIZE_KEY = "rs-studio.projects-per-page";
const RECENT_PAGE_SIZES = [3, 5, 10];

function selectedRecentPageSize() {
  const value = Number(recentPageSizeSel?.value);
  return RECENT_PAGE_SIZES.includes(value) ? value : 5;
}

function recentPageSize() {
  return selectedRecentPageSize();
}

function recentMatches(items, query) {
  const needle = query.trim().toLocaleLowerCase();
  if (!needle) return items;
  return items.filter((project) => {
    const info = projectCardInfo(project);
    return [info.title, info.context, info.utility, project.name, project.filename]
      .filter(Boolean).join(" ").toLocaleLowerCase().includes(needle);
  });
}

function emptyNote(svg, text) {
  const empty = document.createElement("div");
  empty.className = "recent-empty";
  empty.innerHTML = `${svg}<span>${text}</span>`;
  return empty;
}

function renderRecents() {
  if (!recentListEl) return;
  const matches = recentMatches(recentItems, recentSearchEl?.value || "");
  const pageSize = recentPageSize();
  const pages = Math.max(1, Math.ceil(matches.length / pageSize));
  recentPage = Math.min(recentPage, pages - 1);
  recentListEl.innerHTML = "";
  welcomeRecent.parentElement.classList.toggle("is-empty", !recentItems.length);

  const shown = matches.slice(recentPage * pageSize, (recentPage + 1) * pageSize);
  if (!shown.length) recentListEl.append(recentItems.length
    ? emptyNote(NO_MATCH_SVG, "No projects match your search")
    : emptyNote(EMPTY_FOLDER_SVG, "No projects yet"));
  for (const project of shown) recentListEl.append(buildLibraryRow(project));

  if (recentCountEl) recentCountEl.textContent = matches.length === recentItems.length
    ? `${matches.length} project${matches.length === 1 ? "" : "s"}`
    : `${matches.length} of ${recentItems.length}`;
  if (recentPaginationEl) recentPaginationEl.hidden = pages <= 1;
  if (recentPageEl) recentPageEl.textContent = `Page ${recentPage + 1} of ${pages}`;
  if (recentPrevBtn) recentPrevBtn.disabled = recentPage === 0;
  if (recentNextBtn) recentNextBtn.disabled = recentPage === pages - 1;
  // Turning pages keeps the details open; only a search that no longer finds the project, or
  // its deletion, closes them.
  selectRecent(matches.some((p) => p.job === recentPick) ? recentPick : null);
}

const pickedProject = () => recentItems.find((p) => p.job === recentPick);

// Selects a project for the always-visible details pane, or clears the selection.
function selectRecent(job) {
  const changed = job !== recentPick;
  if (changed) stopSong();
  recentPick = job;
  const rows = [...recentListEl.querySelectorAll(".lib-row")];
  for (const row of rows) row.setAttribute("aria-selected", String(row.dataset.job === job));
  const current = rows.find((row) => row.dataset.job === job) || rows[0];
  for (const row of rows) row.tabIndex = row === current ? 0 : -1;
  const project = pickedProject();
  $("welcomeDetail").classList.toggle("has-selection", !!project);
  const detailBody = $("welcomeDetailBody");
  if (project && changed) fillPreview(detailBody, project, { player: true });
  else if (!project) {
    fillPreview(detailBody, null);
    detailBody.append(emptyNote(PROJECT_ART_SVG, "No project selected"));
  }
}

// A second click on the open project closes its details again.
const toggleRecent = (job) => selectRecent(job === recentPick ? null : job);

function buildLibraryRow(project) {
  const info = projectCardInfo(project);
  const row = document.createElement("div");
  row.className = "lib-row";
  row.dataset.job = project.job;
  row.setAttribute("role", "option");
  const column = (className, tag, first, second) => {
    const el = document.createElement("span");
    el.className = className;
    for (const [name, text] of [[tag, first], ["span", second]]) {
      if (text) el.append(Object.assign(document.createElement(name), { textContent: text }));
    }
    return el;
  };
  const meta = column("lib-meta", "span", savedAgo(project.saved_at), info.utility);
  if (project.saved_at) meta.title = `Last edited ${new Date(project.saved_at).toLocaleString()}`;
  row.append(coverElement(info, "lib-cover"), column("lib-main", "b", info.title, info.artist || info.context), meta);
  row.addEventListener("click", (e) => { if (e.detail < 2) toggleRecent(project.job); });
  return row;
}

// Quiet at once: loading the project takes a moment before the home screen goes.
function openFromLibrary(job) {
  stopSong();
  onPickProject(job);
}

// The first click widens the card, which moves the list. So a double-click opens the row it
// began on, whatever has slid under the pointer by the second click.
let clickedRow = null;
function onLibraryDoubleClick(e) {
  if (e.detail === 1) clickedRow = e.target.closest(".lib-row")?.dataset.job ?? null;
  if (e.detail !== 2 || !clickedRow) return;
  e.preventDefault();
  e.stopPropagation();
  const job = clickedRow;
  clickedRow = null;
  openFromLibrary(job);
}

// Arrows move through the rows on screen, Space opens or closes the details, Enter opens.
function onLibraryKey(e) {
  const row = e.target.closest(".lib-row");
  if (!row) return;
  if (e.key === "Enter") { e.preventDefault(); openFromLibrary(row.dataset.job); return; }
  if (e.key === " ") { e.preventDefault(); toggleRecent(row.dataset.job); return; }
  const next = e.key === "ArrowDown" ? row.nextElementSibling : e.key === "ArrowUp" ? row.previousElementSibling : null;
  if (!next) return;
  e.preventDefault();
  selectRecent(next.dataset.job);
  next.focus();
}

// Where the keys start: the newest project, or New project when there is none.
function focusHome() {
  const row = recentListEl.querySelector('.lib-row[tabindex="0"]');
  if (row) goTo(row); else welcomeNewBtn.focus();
}

// Arrows move the way the home screen looks: up and down inside a column, left and right
// along a line and then into the next column, up from the top into Settings and Updates.
const TOOLS = ".welcome-tools";
const COLUMNS = [".welcome-start", ".welcome-recent", "#welcomeDetail"];
const AREAS = [TOOLS, ...COLUMNS];
const STEPS = { ArrowUp: [0, -1], ArrowDown: [0, 1], ArrowLeft: [-1, 0], ArrowRight: [1, 0] };
const lastIn = new Map();   // area → where the focus last was
let cameFrom = COLUMNS[1];

// An area's controls as the lines they make on screen.
function linesOf(area) {
  const lines = [];
  for (const el of welcome.querySelector(area).querySelectorAll("button, input, select, .lib-row")) {
    if (el.disabled || !el.checkVisibility({ visibilityProperty: true })) continue;
    const { top, bottom } = el.getBoundingClientRect(), line = lines.at(-1);
    if (line && top < line.bottom) { line.items.push(el); line.bottom = Math.max(line.bottom, bottom); }
    else lines.push({ bottom, items: [el] });
  }
  return lines.map((line) => line.items);
}

// A project reached by arrow is selected, as it is inside the list.
function goTo(el) {
  if (el.matches(".lib-row")) selectRecent(el.dataset.job);
  el.focus();
}

// Back to where you were in an area; the first time to its selected project or Play.
function enter(area) {
  const items = linesOf(area).flat();
  const target = items.includes(lastIn.get(area)) ? lastIn.get(area)
    : items.find((el) => el.matches('.lib-row[tabindex="0"], .lp-play')) || items[0];
  if (target) goTo(target);
}

function onHomeArrow(e) {
  const step = STEPS[e.key], el = e.target;
  if (!step || e.defaultPrevented || e.ctrlKey || e.metaKey || e.altKey || e.shiftKey || welcome.hidden || modalOpen()) return;
  if (el !== document.body && (!welcome.contains(el) || el.tagName === "OPTION")) return;
  const [dx, dy] = step;
  // An opened volume slider keeps the arrows; the search box moves its cursor first.
  if (el.matches("[data-adjusting]")) return;
  if (dx && el.type === "search" && (dx < 0 ? el.selectionStart > 0 : el.selectionEnd < el.value.length)) return;
  e.preventDefault();
  const area = AREAS.find((a) => el.closest(a));
  const lines = area ? linesOf(area) : [];
  const y = lines.findIndex((line) => line.includes(el));
  if (y < 0) { focusHome(); return; }
  const x = lines[y].indexOf(el);
  if (dy) {
    // Always the first control of the line, so up and down never land on Delete.
    const line = lines[y + dy];
    if (line) goTo(line[0]);
    else if (area === TOOLS && dy > 0) enter(cameFrom);
    else if (area !== TOOLS && dy < 0) { cameFrom = area; enter(TOOLS); }
  } else if (lines[y][x + dx]) goTo(lines[y][x + dx]);
  else if (area !== TOOLS) {
    const next = COLUMNS[COLUMNS.indexOf(area) + dx];
    if (next) enter(next);
  }
}

// The list stays on its page; the details close with the project they showed.
async function deletePicked() {
  const project = pickedProject();
  stopSong();
  if (!project || !await deleteProject(project.job, projectCardInfo(project).title)) return;
  recentItems = recentItems.filter((p) => p !== project);
  renderRecents();
  focusHome();
}

async function loadRecents() {
  if (!recentListEl) return;
  try {
    // Server already sorts by saved_at desc, so the newest saves lead.
    const response = await fetch("/api/projects");
    if (!response.ok) throw new Error('Project library unavailable');
    recentItems = await response.json();
    recentPage = 0;
    welcomeRecent.hidden = false;
    renderRecents();
    if (!welcome.hidden && document.activeElement === document.body && !modalOpen()) focusHome();
  } catch {
    welcomeRecent.hidden = false;
    recentItems = [];
    welcomeRecent.parentElement.classList.add("is-empty");
    recentListEl.replaceChildren();
    const empty = document.createElement('div');
    empty.className = 'recent-empty';
    const message = document.createElement('span');
    message.textContent = 'Could not load your projects.';
    const retry = document.createElement('button');
    retry.textContent = 'Try again';
    retry.addEventListener('click', () => loadRecents());
    empty.append(message, retry);
    recentListEl.append(empty);
    if (recentPaginationEl) recentPaginationEl.hidden = true;
    selectRecent(null);
  }
}

function plural(n, unit) {
  return `${n} ${unit}${n === 1 ? "" : "s"} ago`;
}

// Compact "time since last save" for the recents list. Relative through weeks,
// then a fixed en-US date once the save is about a month old.
function savedAgo(iso) {
  const then = iso ? new Date(iso).getTime() : NaN;
  if (Number.isNaN(then)) return "";
  const s = Math.max(0, (Date.now() - then) / 1000);
  if (s < 60) return plural(Math.max(1, Math.floor(s)), "second");
  const m = Math.floor(s / 60); if (m < 60) return plural(m, "minute");
  const h = Math.floor(m / 60); if (h < 24) return plural(h, "hour");
  const d = Math.floor(h / 24); if (d < 7) return plural(d, "day");
  const w = Math.floor(d / 7); if (d < 30) return plural(w, "week");
  const dt = new Date(iso);
  const sameYear = dt.getFullYear() === new Date().getFullYear();
  return dt.toLocaleDateString("en-US", sameYear
    ? { month: "short", day: "numeric" }
    : { month: "short", day: "numeric", year: "numeric" });
}

function coverElement(info, className) {
  const cover = document.createElement("span");
  cover.className = className;
  const placeholder = () => { cover.classList.add("placeholder"); cover.innerHTML = PROJECT_ART_SVG; };
  if (!info.coverUrl) { placeholder(); return cover; }
  const image = document.createElement("img");
  image.src = info.coverUrl;
  image.alt = "";
  image.loading = "lazy";
  image.addEventListener("error", placeholder, { once: true });
  cover.append(image);
  return cover;
}

// Asks first; true once the project is gone.
async function deleteProject(job, label) {
  const confirmed = await confirmAction({
    title: "Delete project",
    message: `“${label}” and its stems are deleted. This cannot be undone.`,
    confirmLabel: "Delete",
    danger: true,
  });
  if (!confirmed) return false;
  try {
    const r = await fetch(`/api/projects/${job}`, { method: "DELETE" });
    if (!r.ok) throw new Error("delete failed");
    for (const kind of ["view", "split"]) localStorage.removeItem(`cw.${kind}.${job}`);
    return true;
  } catch { toast("Couldn't delete project", 2200, "error"); return false; }
}

// One row of the Open-project picker. onPick(job) chooses it; onDeleted() re-renders the list.
function buildProjectRow(p, { onPick, onDeleted }) {
  const info = projectCardInfo(p);
  const label = info.title;
  const row = document.createElement("div");
  row.className = "recent-item";
  row.dataset.job = p.job;

  const open = document.createElement("button");
  open.className = "ri-open";
  open.type = "button";
  open.setAttribute("aria-label", `Open ${label}`);

  const copy = document.createElement("span");
  copy.className = "ri-copy";
  const line = (parent, className, text) => {
    if (!text) return null;
    const el = Object.assign(document.createElement("span"), { className, textContent: text });
    parent.append(el);
    return el;
  };
  line(copy, "ri-name", label);
  line(copy, "ri-context", info.context);
  const facts = document.createElement('span'); facts.className = 'ri-facts';
  line(facts, "ri-utility", info.utility);
  const ago = savedAgo(p.saved_at);
  const meta = line(facts, "ri-meta", ago && `Edited ${ago}`);
  if (meta) meta.title = `Last edited ${new Date(p.saved_at).toLocaleString()}`;
  copy.append(facts);

  open.append(coverElement(info, "ri-cover"), copy);
  open.addEventListener("click", () => onPick(p.job));

  const side = document.createElement("div");
  side.className = "ri-side";
  const del = document.createElement("button");
  del.type = 'button'; del.className = "icon-btn btn--compact ri-delete";
  del.setAttribute("aria-label", `Delete ${label}`);
  del.title = `Delete ${label}`;
  del.innerHTML = TRASH_SVG;
  del.addEventListener("click", async (e) => {
    e.stopPropagation();
    del.focus();
    if (await deleteProject(p.job, label)) onDeleted();
  });
  side.append(del);
  row.append(open, side);
  return row;
}

// ---- File ▸ Open project… ----
// Pick an existing library project from within the editor (the welcome list is
// otherwise the only way in). Reuses the same rows.
// Rule 17/21: this is a modal, so picking a row stages the choice and Open
// commits it — clicking a row used to open the project outright, which is what a
// window with no footer always ends up doing. The welcome screen keeps the
// direct pick: a launcher is not scrimmed and has nothing to stage.
let openProjPick = null;
let openProjItems = [], openProjPage = 0;
const OPEN_PAGE_SIZE = 5;
const showOpenPreview = (job) => fillPreview($("openProjPreview"), openProjItems.find((p) => p.job === job));
async function openProjectPicker() {
  if (!openProjBackdrop) return;
  openProjList.innerHTML = "";
  selectOpenProj(null);
  openProjBackdrop.hidden = false;
  try {
    openProjItems = await (await fetch("/api/projects")).json();
  } catch {
    openProjList.innerHTML = `<div class="recent-empty"><span>Couldn't load projects</span></div>`;
    return;
  }
  openProjPage = 0;
  renderOpenProj();
}

function renderOpenProj() {
  openProjList.innerHTML = "";
  const pages = Math.max(1, Math.ceil(openProjItems.length / OPEN_PAGE_SIZE));
  openProjPage = Math.min(openProjPage, pages - 1);
  if (!openProjItems.length) {
    openProjList.innerHTML = `<div class="recent-empty">${EMPTY_FOLDER_SVG}<span>No projects yet</span></div>`;
    showOpenPreview(null);
  }
  for (const p of openProjItems.slice(openProjPage * OPEN_PAGE_SIZE, (openProjPage + 1) * OPEN_PAGE_SIZE)) {
    const row = buildProjectRow(p, { onPick: () => selectOpenProj(p.job), onDeleted: openProjectPicker });
    row.addEventListener("dblclick", commitOpenProj);
    // The pane follows the pointer, and settles back on the chosen project when it leaves.
    row.addEventListener("mouseenter", () => showOpenPreview(p.job));
    row.addEventListener("mouseleave", () => showOpenPreview(openProjPick));
    openProjList.append(row);
  }
  $("openProjPager").hidden = pages <= 1;
  $("openProjPage").textContent = `${openProjPage + 1} / ${pages}`;
  $("openProjPrev").disabled = openProjPage === 0;
  $("openProjNext").disabled = openProjPage === pages - 1;
  selectOpenProj(openProjPick && openProjList.querySelector(`.recent-item[data-job="${CSS.escape(openProjPick)}"]`) ? openProjPick : null);
  if (!openProjPick) showOpenPreview(openProjItems[openProjPage * OPEN_PAGE_SIZE]?.job);
}

function selectOpenProj(job) {
  openProjPick = job;
  openProjList.querySelectorAll(".recent-item").forEach((r) => r.classList.remove("selected"));
  if (job) openProjList.querySelector(`.recent-item[data-job="${CSS.escape(job)}"]`)?.classList.add("selected");
  $("openProjOpen").disabled = !job;
  if (job) showOpenPreview(job);
}

function commitOpenProj() {
  if (!openProjPick) return;
  const job = openProjPick;
  closeOpenProjPicker();
  onPickProject(job);
}

function closeOpenProjPicker() {
  if (openProjBackdrop) openProjBackdrop.hidden = true;
}

// ---- drag and drop onto the launcher ----
function isFileDrag(e) {
  const dt = e.dataTransfer;
  if (!dt) return false;
  const items = Array.from(dt.items || []);
  if (items.length) return items.some((item) => item.kind === "file");
  return Array.from(dt.types || []).includes("Files");
}

let dragDepth = 0;

/**
 * Wire the launcher and the Open-project picker.
 * @param {object} hooks
 * @param {(file?: File) => void} hooks.onNew   start a new project, optionally seeded with an audio file
 * @param {() => void} hooks.onOpenFile         open a .chart from disk
 * @param {(job: string) => void} hooks.onPick  open a library project by job id
 */
export function initProjectLibrary({ onNew, onOpenFile, onPick }) {
  onNewProject = onNew;
  onOpenProjectFile = onOpenFile;
  onPickProject = onPick;

  welcomeNewBtn.addEventListener("click", () => { hideWelcome(); onNewProject(); });
  welcomeOpenBtn.addEventListener("click", () => onOpenProjectFile());  // the caller hides the launcher on success
  recentSearchEl?.addEventListener("input", () => { recentPage = 0; renderRecents(); });
  if (recentPageSizeSel) {
    try {
      const saved = Number(localStorage.getItem(RECENT_PAGE_SIZE_KEY));
      if (RECENT_PAGE_SIZES.includes(saved)) recentPageSizeSel.value = String(saved);
    } catch { /* use the default */ }
    recentPageSizeSel.addEventListener("change", () => {
      try { localStorage.setItem(RECENT_PAGE_SIZE_KEY, String(selectedRecentPageSize())); } catch { /* preference is optional */ }
      recentPage = 0;
      renderRecents();
    });
  }
  recentPrevBtn?.addEventListener("click", () => { recentPage = Math.max(0, recentPage - 1); renderRecents(); });
  recentNextBtn?.addEventListener("click", () => { recentPage += 1; renderRecents(); });
  recentListEl?.addEventListener("keydown", onLibraryKey);
  document.addEventListener("keydown", onHomeArrow);
  welcome.addEventListener("focusin", (e) => {
    const area = AREAS.find((a) => e.target.closest(a));
    if (area) lastIn.set(area, e.target);
  });
  welcome.addEventListener("click", onLibraryDoubleClick, true);
  registerEscapeLayer(ESC_DEPTH.selection, () => {
    if (welcome.hidden || !recentPick) return false;
    // The pane's controls go with the details: focus returns to their project.
    const row = $("welcomeDetail").contains(document.activeElement) && recentListEl.querySelector('[aria-selected="true"]');
    selectRecent(null);
    if (row) row.focus();
    return true;
  });
  $("libOpen").addEventListener("click", () => { if (recentPick) openFromLibrary(recentPick); });
  welcome.querySelector(".welcome-start").addEventListener("click", stopSong);
  $("libDelete").addEventListener("click", deletePicked);

  openProjMenuBtn.addEventListener("click", openProjectPicker);
  openProjClose.addEventListener("click", closeOpenProjPicker);
  $("openProjPrev").addEventListener("click", () => { openProjPage -= 1; renderOpenProj(); });
  $("openProjNext").addEventListener("click", () => { openProjPage += 1; renderOpenProj(); });
  $("openProjOpen").addEventListener("click", commitOpenProj);
  registerEscapeLayer(ESC_DEPTH.modal, () => {
    if (openProjBackdrop.hidden) return false;
    closeOpenProjPicker(); return true;
  });

  welcome.addEventListener("dragenter", (e) => {
    if (!isFileDrag(e)) return;
    e.preventDefault();
    dragDepth += 1;
    setDropping(true);
  });
  welcome.addEventListener("dragover", (e) => {
    if (!isFileDrag(e)) return;
    e.preventDefault();
    e.dataTransfer.dropEffect = "copy";
  });
  welcome.addEventListener("dragleave", (e) => {
    if (!isFileDrag(e)) return;
    dragDepth = Math.max(0, dragDepth - 1);
    if (dragDepth === 0) setDropping(false);
  });
  welcome.addEventListener("drop", (e) => {
    if (!isFileDrag(e)) return;
    e.preventDefault();
    dragDepth = 0;
    setDropping(false);
    const files = Array.from(e.dataTransfer.files || []);
    const gpFile = files.find(isGuitarProFile);
    if (gpFile) {
      // guitar-pro-import.js listens; going through the window keeps the GP
      // importer off this module's import list.
      window.dispatchEvent(new CustomEvent("cw-open-guitar-pro", { detail: gpFile }));
      return;
    }
    const file = files.find(isAudioFile);
    if (!file) {
      toast("Drop audio or a Guitar Pro file to start a project");
      return;
    }
    hideWelcome();
    onNewProject(file);
  });
}
