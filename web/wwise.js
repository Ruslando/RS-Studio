// The audio converter Rocksmith export needs (Wwise on Windows, wwise-wem on Linux).
// One manual check updates every place that reports it: each listens for "cw-wwise-status".

import { toast } from "./notify.js";

export const wwiseName = (status) => (status?.platform === "linux" ? "wwise-wem" : "Wwise");

export const wwiseLink = (status) => (status?.platform === "linux"
  ? { href: "https://github.com/rabbit-smith/wem", label: "Get wwise-wem" }
  : { href: "https://www.audiokinetic.com/download/", label: "Get Wwise" });

// null when the server cannot say, which is not evidence that anything is missing.
export async function wwiseStatus() {
  try {
    const res = await fetch("/api/rocksmith/audio-converter");
    return res.ok ? await res.json() : null;
  } catch {
    return null;
  }
}

// The Check again buttons. Says what it found, since an unchanged result changes nothing on screen.
export async function recheckWwise() {
  const status = await wwiseStatus();
  window.dispatchEvent(new CustomEvent("cw-wwise-status", { detail: status }));
  if (!status) toast("Cannot check the audio converter", 2200, "error");
  else toast(`${wwiseName(status)} ${status.found ? "found" : "not found"}`, 2200, status.found ? "ok" : "warn");
}
