// One searchable list of presets, opened from a button: the user's own presets and the
// shipped and database ones, narrowed by words, instrument, owner and tags.
import { DESCRIPTORS, gearInstrument } from "./sound-presets-core.js";
import { searchTones } from "./official-tones.js";

const MAIN_TAGS = ["Clean", "Overdrive", "Distortion", "Lead", "Acoustic"];
const MAX_TAGS = 3;   // a tone carries no more, so a fourth could never match
const tagName = new Map(DESCRIPTORS.map(tag => [tag.UIName, tag.Name]));

export function describePreset(entry) {
  return {
    title: entry.title || entry.tone.Name,
    artist: entry.artist || "",
    tags: (entry.tone.ToneDescriptors || []).map(tag => tagName.get(tag) || tag),
    bass: gearInstrument(entry.tone.GearList.Amp.Key) === "Bass",
  };
}

export function tagPills(tags) {
  return tags.map(tag => { const pill = document.createElement("span"); pill.className = "preset-tag"; pill.textContent = tag; return pill; });
}

const make = (tag, className, text) => {
  const el = document.createElement(tag);
  if (className) el.className = className;
  if (text !== undefined) el.textContent = text;
  return el;
};

// `panel` is a [popover] element, opened by a button's popovertarget. `groups()` returns
// the local presets as { yours, project, presets }; `place(panel)` positions the open panel.
export function presetPicker({ panel, groups, selected, onPick, place }) {
  const nothing = () => ({ tones: [], total: 0, read: 0, tags: [], query: {} });
  let instrument = "", own = false, allTags = false, timer = 0, request = 0, loading = false, remote = nothing(), status = "";
  const tags = new Set();   // a preset has to carry every one of them
  const search = make("input", "preset-search");
  Object.assign(search, { type: "search", placeholder: "Search by name, artist or tag", autocomplete: "off" });
  search.setAttribute("aria-label", "Search presets");
  const seg = make("div", "preset-instruments"); seg.setAttribute("role", "group"); seg.setAttribute("aria-label", "Instrument");
  const source = make("div", "preset-instruments preset-source"); source.setAttribute("role", "group"); source.setAttribute("aria-label", "Source");
  const chips = make("div", "preset-chips"); chips.setAttribute("role", "group"); chips.setAttribute("aria-label", "Tag");
  const list = make("div", "preset-list"); list.setAttribute("role", "listbox"); list.setAttribute("aria-label", "Presets");
  const note = make("span", "preset-status"); note.setAttribute("role", "status");
  const head = make("div", "preset-head"); head.append(search, seg, source, chips);
  const foot = make("div", "preset-foot"); foot.append(note, make("span", "", "↑ ↓ to move · Enter to choose"));
  panel.append(head, list, foot);

  const chip = (parent, text, on, action) => {
    const button = make("button", "preset-chip", text); button.type = "button";
    button.setAttribute("aria-pressed", String(on));
    button.addEventListener("click", () => {
      action(); const name = parent.getAttribute("aria-label"); render(); fetchRemote();
      ([...panel.querySelectorAll(`[aria-label="${name}"] button`)].find(item => item.textContent === button.textContent) || search).focus();
    });
    parent.append(button);
    return button;
  };
  const matches = entry => {
    const info = describePreset(entry);
    const text = `${info.title} ${entry.tone.Name} ${info.artist} ${info.tags.join(" ")}`.toLowerCase();
    return search.value.toLowerCase().split(/\s+/).every(word => text.includes(word))
      && (!instrument || info.bass === (instrument === "bass"))
      && [...tags].every(name => info.tags.includes(name));
  };

  function row(entry, own) {
    const info = describePreset(entry), on = entry.id === selected();
    const button = make("button", "preset-row"); button.type = "button"; button.dataset.id = entry.id;
    button.setAttribute("role", "option"); button.setAttribute("aria-selected", String(on));
    const text = make("span", "preset-row-text");
    text.append(make("span", "preset-row-title", info.title), make("span", "preset-row-artist", info.artist || (own ? "Yours" : "")));
    const tags = make("span", "preset-row-tags"); tags.append(...tagPills(info.tags));
    button.append(make("span", "preset-check", on ? "✓" : ""), text, tags);
    button.addEventListener("click", () => { panel.hidePopover(); onPick(entry); });
    return button;
  }

  // The count beside the Presets heading, while further pages are still to be loaded.
  let presetTotal = 0;
  const groupLabel = (name, shown, total) => `${name} · ${total > shown ? `${shown} of ${total.toLocaleString("en-US")}` : shown}`;

  function render() {
    if (own) status = "";   // nothing is fetched for it, so nothing is still on the way
    seg.replaceChildren(); source.replaceChildren(); chips.replaceChildren();
    for (const [value, text] of [["", "All"], ["guitar", "Guitar"], ["bass", "Bass"]]) chip(seg, text, instrument === value, () => { instrument = value; });
    for (const [value, text] of [[false, "All presets"], [true, "Yours"]]) chip(source, text, own === value, () => { own = value; });
    const known = [...new Set([...MAIN_TAGS, ...remote.tags])];
    const shown = allTags ? known : known.filter(name => MAIN_TAGS.includes(name) || tags.has(name));
    for (const name of shown) {
      const button = chip(chips, name, tags.has(name), () => { tags.delete(name) || tags.add(name); });
      button.disabled = tags.size >= MAX_TAGS && !tags.has(name);
      if (button.disabled) button.title = `Up to ${MAX_TAGS} tags`;
    }
    if (known.length > shown.length) chip(chips, `${known.length - shown.length} more`, false, () => { allTags = true; });
    if (tags.size) chip(chips, "Clear tags", false, () => { tags.clear(); }).classList.add("preset-clear");

    const local = groups(), kept = new Set([...local.yours, ...local.project].map(entry => entry.id));
    const yours = local.yours.filter(matches), project = local.project.filter(matches);
    const shipped = own ? [] : local.presets.filter(entry => !kept.has(entry.id) && matches(entry));
    const seen = new Set([...kept, ...shipped.map(entry => entry.id)]);
    const found = own ? [] : remote.tones.filter(entry => !seen.has(entry.id));
    presetTotal = shipped.length + (own ? 0 : remote.total);
    list.replaceChildren();
    for (const [name, entries, total, mine] of [["Yours", yours, yours.length, true], ["This project", project, project.length, true],
      ["Presets", [...shipped, ...found], presetTotal, false]]) {
      if (!entries.length) continue;
      const group = make("div", "preset-group"); group.setAttribute("role", "group"); group.setAttribute("aria-label", name);
      group.append(make("div", "preset-group-name", groupLabel(name, entries.length, total)), ...entries.map(entry => row(entry, mine)));
      list.append(group);
    }
    note.textContent = status || (list.childElementCount ? "Type to narrow down, or pick up to three tags" : "No presets found");
  }

  const asked = () => ({ q: search.value.trim(), tag: [...tags].join("|"), instrument });
  // Whether the database rows on screen answer what is typed and chosen now.
  const current = () => own || JSON.stringify(remote.query) === JSON.stringify(asked());

  // Enter takes the first match, so it first waits for the matches.
  async function chooseFirst() {
    clearTimeout(timer);
    if (!current()) await fetchRemote();
    if (current() && panel.matches(":popover-open")) list.querySelector(".preset-row")?.click();
  }

  // The database is searched on the server; the first search also downloads it.
  async function fetchRemote() {
    const mine = ++request;
    if (own) return;
    const query = asked();
    try {
      const data = await searchTones(query, message => { status = message; note.textContent = message; });
      if (mine !== request) return;
      remote = { ...data, query }; status = "";
    } catch (error) {
      if (mine !== request) return;
      remote = { ...nothing(), tags: remote.tags, query }; status = error.message;
    }
    // The list may be closed by now, and its presets gone with it. Opening renders again.
    if (!panel.matches(":popover-open")) return;
    const focused = document.activeElement?.closest?.(".preset-row")?.dataset.id;
    render();
    if (focused) list.querySelector(`[data-id="${CSS.escape(focused)}"]`)?.focus();
  }

  // The next page of the results on screen, added below them.
  async function fetchMore() {
    if (loading || own || remote.read >= remote.total) return;
    loading = true;
    const mine = request, shown = remote;
    try {
      const data = await searchTones({ ...shown.query, offset: shown.read });
      const group = list.querySelector('.preset-group[aria-label="Presets"]');
      if (mine !== request || shown !== remote || !group) return;
      shown.read += data.read || shown.total;   // an empty page ends the list
      const ids = new Set([...list.querySelectorAll(".preset-row")].map(item => item.dataset.id));
      const next = data.tones.filter(entry => !ids.has(entry.id));
      shown.tones.push(...next);
      group.append(...next.map(entry => row(entry, false)));
      group.firstChild.textContent = groupLabel("Presets", group.childElementCount - 1, presetTotal);
    } catch (error) {
      note.textContent = error.message;
    } finally {
      loading = false;
    }
  }
  list.addEventListener("scroll", () => { if (list.scrollTop + list.clientHeight > list.scrollHeight - 400) fetchMore(); });

  search.addEventListener("input", () => { clearTimeout(timer); render(); timer = setTimeout(fetchRemote, 200); });
  panel.addEventListener("keydown", event => {
    event.stopPropagation();   // the settings window and the editor have their own keys
    const rows = [...list.querySelectorAll(".preset-row")], at = rows.indexOf(document.activeElement);
    if (event.key === "Escape") { event.preventDefault(); panel.hidePopover(); }
    else if (event.key === "ArrowDown" && (at >= 0 || event.target === search)) { event.preventDefault(); rows[Math.min(at + 1, rows.length - 1)]?.focus(); }
    else if (event.key === "ArrowUp" && at >= 0) { event.preventDefault(); (rows[at - 1] || search).focus(); }
    else if (event.key === "Enter" && event.target === search) { event.preventDefault(); chooseFirst(); }
  });
  // Cleared before it opens: "toggle" arrives a moment later and would wipe what was typed by then.
  panel.addEventListener("beforetoggle", event => {
    if (event.newState !== "open") return;
    search.value = ""; instrument = ""; own = false; tags.clear(); allTags = false; status = "";
  });
  panel.addEventListener("toggle", event => {
    if (event.newState !== "open") { request++; return; }
    render(); place(panel); search.focus(); fetchRemote();
    list.querySelector('[aria-selected="true"]')?.scrollIntoView({ block: "nearest" });
  });
  window.addEventListener("resize", () => { if (panel.matches(":popover-open")) place(panel); });
  return { refresh: () => { if (panel.matches(":popover-open")) render(); } };
}
