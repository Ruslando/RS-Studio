// The tone database (src/rs_studio/official_tones.py): searched on the server,
// downloaded into the data folder the first time it is wanted.
import { normalizeSound, rememberOfficialTones } from "./sound-presets-core.js";

// What a new layer starts on, when the database has it (web/tone-marker-core.js).
export const START_TONES = { guitar: "official:FreeAllR_drive", bass: "official:BrandNew_bass" };

async function request(url, options) {
  const response = await fetch(url, options);
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(data.detail || "The tone database is not available");
  return data;
}

// Makes the database tones a project names known to the editor. Never throws: without
// the database those tones keep the definition the project carries.
export async function loadOfficialTones(ids) {
  const keys = [...new Set(ids.filter(id => typeof id === "string" && id.startsWith("official:")).map(id => id.slice(9)))];
  if (!keys.length) return;
  try { rememberOfficialTones((await request(`/api/official-tones/lookup?keys=${encodeURIComponent(keys.join(","))}`)).tones); }
  catch (error) { console.warn("Tones could not be loaded", error); }
}

// Called when the app starts, so the database is there before anyone searches. Offline,
// the first search tries again and shows why it failed.
export function prefetchTones() {
  searchTones({ limit: 1 }).catch(error => console.warn("Tones could not be downloaded", error));
}

let download = null;
// { total, read, tags, tones }, each tone as a preset entry; `read` is how far `offset` moves. `say` reports the one-time download.
export async function searchTones(query, say = () => {}) {
  const url = `/api/official-tones?${new URLSearchParams(query)}`;
  let data = await request(url);
  if (!data.available) {
    say("Downloading presets (8 MB)…");
    download ||= request("/api/official-tones/download", { method: "POST" }).finally(() => { download = null; });
    await download;
    data = await request(url);
  }
  const tones = data.tones.map(item => ({ ...item, tone: normalizeSound(item.tone, { allowOutOfRange: true }) })).filter(item => item.tone);
  return { total: data.total, read: data.tones.length, tags: data.tags, tones };
}
