// The startup check marks the launcher button. Both update buttons open the
// shared dialog, where changing the channel checks again before installation.
import { $ } from "./dom.js";
import { confirmChoice } from "./dialog.js";
import { progressToast, toast } from "./notify.js";

let checkGeneration = 0;
let dialogOpen = false;

async function requestJSON(path, options = {}) {
  const response = await fetch(path, options);
  if (!response.ok) {
    const data = await response.json().catch(() => ({}));
    throw new Error(data.detail || "Could not check for updates");
  }
  return response.json();
}

const fetchUpdate = (signal) => requestJSON("/api/update", { signal });
const MANUAL = "This copy runs from source. Update it with:\ngit pull";

function showUpdate(data) {
  const latest = data.available ? data : null;
  $("welcomeUpdateBtn").classList.toggle("has-update", !!latest);
  $("welcomeUpdateTitle").textContent = latest ? "Update available" : "Check for updates";
  $("welcomeUpdateVersion").hidden = !latest;
  $("welcomeUpdateVersion").textContent = latest ? latest.latest : "";
}

// The desktop window installs updates (launcher/main.js): in the background after every
// start, and through "Update now" while one is followed here, then RS Studio restarts.
const shell = () => window.desktop;
let following = null;   // the progress toast of the update "Update now" started

function followUpdate(state) {
  if (!following || !state) return;
  if (state.state === "checking" || state.state === "downloading") {
    following.update({ stage: state.stage || "Checking", fraction: state.total ? state.done / state.total : NaN });
    return;
  }
  following.finish();
  following = null;
  if (state.state === "ready") window.cwQuitRequested?.(() => shell().restart());   // asks about unsaved work first
  else if (state.state === "failed") toast("Could not update RS Studio: " + state.message, 8000, "error");
  else if (state.message) toast(state.message, 8000, "error");   // why it does not update
  else toast("You are up to date.", 3000);
}

async function installUpdate(data) {
  if (!shell()?.update_now) {
    toast("Updates are installed from the RS Studio window.", 6000, "error");
    return;
  }
  following ??= progressToast("Updating RS Studio", `Version ${data.latest}`);
  following.update({ stage: "Checking", fraction: NaN });
  followUpdate(await shell().update_now());
}

async function openUpdate() {
  if (dialogOpen) return;
  dialogOpen = true;
  let offered = null;
  const content = document.createElement("label");
  content.className = "field-group block";
  const label = document.createElement("span");
  label.className = "field-label";
  label.textContent = "Update channel";
  const channel = document.createElement("select");
  channel.id = "updateDialogChannel";
  channel.disabled = true;
  channel.innerHTML = '<option value="stable">Stable</option><option value="preview">Preview</option>';
  content.append(label, channel);

  try {
    const choice = await confirmChoice({ title: "Updates", message: "Checking for updates…", confirmLabel: "Close", content,
      onOpen: ({ update }) => {
        const controller = new AbortController();
        const { signal } = controller;
        let savedChannel = "stable";
        const report = (error) => {
          if (signal.aborted) return;
          offered = null;
          update({ title: "Updates", message: error.message, confirmLabel: "Close", confirmDisabled: false });
        };
        const refresh = async () => {
          offered = null;
          const generation = ++checkGeneration;
          update({ title: "Updates", message: "Checking for updates…", confirmLabel: "Close", confirmDisabled: false });
          const data = await fetchUpdate(signal);
          if (signal.aborted || generation !== checkGeneration) return;
          offered = data;
          showUpdate(data);
          const message = data.available
            ? (data.notes || `Installed: ${data.current}`) + (data.supported ? "" : `\n\n${MANUAL}`)
            : "You are up to date.";
          update({ title: data.available ? `RS Studio ${data.latest}` : "Updates", message,
            confirmLabel: data.available && data.supported ? "Update now" : "Close",
            confirmDisabled: !!(data.available && data.supported && !data.can_install) });
        };
        const changeChannel = async () => {
          channel.disabled = true;
          offered = null;
          ++checkGeneration;
          showUpdate({ available: false });
          update({ title: "Updates", message: "Checking for updates…", confirmLabel: "Close", confirmDisabled: false });
          try {
            const state = await requestJSON("/api/update/channel", { method: "POST", signal,
              headers: { "Content-Type": "application/json" }, body: JSON.stringify({ channel: channel.value }) });
            if (signal.aborted) return;
            savedChannel = state.channel;
            await refresh();
          } catch (error) {
            channel.value = savedChannel;
            report(error);
          } finally {
            if (!signal.aborted) channel.disabled = false;
          }
        };
        channel.addEventListener("change", changeChannel);
        (async () => {
          try {
            const state = await requestJSON("/api/update/channel", { signal });
            if (signal.aborted) return;
            savedChannel = state.channel;
            channel.value = savedChannel;
            await refresh();
          } catch (error) {
            report(error);
          } finally {
            if (!signal.aborted) channel.disabled = false;
          }
        })();
        return () => { channel.removeEventListener("change", changeChannel); controller.abort(); };
      },
    });
    if (choice === "confirm" && offered?.available && offered.supported && offered.can_install)
      await installUpdate(offered);
  } finally {
    dialogOpen = false;
  }
}

export function init_updates() {
  $("welcomeUpdateBtn").addEventListener("click", openUpdate);
  shell()?.app_update?.(followUpdate);
  const generation = checkGeneration;
  fetchUpdate().then(data => { if (generation === checkGeneration) showUpdate(data); }).catch(() => {});
}
