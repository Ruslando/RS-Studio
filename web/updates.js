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
    throw new Error(data.detail || "Cannot check for updates");
  }
  return response.json();
}

const fetchUpdate = (signal) => requestJSON("/api/update", { signal });
const MANUAL = "This copy runs from source. Update it with git pull.";

// The release notes' Markdown, as GitHub shows it: headings, bullets, paragraphs, bold,
// code and links. Built as nodes, never as HTML.
function inline(text) {
  return text.split(/(\*\*.+?\*\*|`[^`]+`|\[[^\]]+\]\(https?:\/\/[^\s)]+\))/).map((part, i) => {
    if (!(i % 2)) return part;
    const link = part.match(/^\[(.+)\]\((.+)\)$/), code = part.startsWith("`");
    const node = document.createElement(link ? "a" : code ? "code" : "strong");
    if (link) Object.assign(node, { href: link[2], target: "_blank", rel: "noreferrer" });
    node.append(...(link ? [link[1]] : code ? [part.slice(1, -1)] : inline(part.slice(2, -2))));
    return node;
  });
}

function markdown(source) {
  const blocks = [];   // [tag, text], null for a blank line
  for (const line of source.split(/\r?\n/)) {
    const marked = line.match(/^(#{1,6}|\s*[-*])\s+(.*)/), last = blocks.at(-1);
    if (!line.trim()) blocks.push(null);
    else if (marked) blocks.push([marked[1].startsWith("#") ? "h3" : "li", marked[2]]);
    else if (last && last[0] !== "h3") last[1] += " " + line.trim();   // a wrapped line
    else blocks.push(["p", line.trim()]);
  }
  const box = document.createElement("div");
  box.className = "markdown";
  let list = null;
  for (const [tag, text] of blocks.filter(Boolean)) {
    const node = document.createElement(tag);
    node.append(...inline(text));
    if (tag !== "li") { list = null; box.append(node); continue; }
    if (!list) box.append(list = document.createElement("ul"));
    list.append(node);
  }
  return box;
}

function showUpdate(data) {
  const latest = data.available ? data : null;
  const button = $("welcomeUpdateBtn"), label = latest ? `Update available: ${latest.latest}` : "Check for updates";
  button.classList.toggle("has-update", !!latest);   // a dot on the icon
  button.title = label;
  button.setAttribute("aria-label", label);
}

// The desktop window installs updates (launcher/main.js), only through "Update now": it is
// followed here, then RS Studio restarts.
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
  else if (state.state === "failed") toast("Cannot update RS Studio: " + state.message, 8000, "error");
  else if (state.message) toast(state.message, 8000, "error");   // why it does not update
  else toast("You are up to date.", 3000);
}

async function installUpdate(data) {
  if (!shell()?.update_now) {
    toast("Install updates in the RS Studio window.", 6000, "error");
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
          let message = "You are up to date.";
          if (data.available) {
            message = markdown(data.notes || `Installed: ${data.current}`);
            if (!data.supported) message.append(...markdown(MANUAL).children);
          }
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
