// First-run setup and the persistent Rocksmith warning on the launcher.
// The completion flag lives on the server because the desktop app uses a new
// localhost port on each run, and browser localStorage is scoped to that port.

import { $ } from "./dom.js";
import { ESC_DEPTH, registerEscapeLayer } from "./escape-stack.js";
import { renderModels, stopModelPolling, wwiseRow } from "./models.js";
import { recheckWwise, wwiseLink, wwiseName, wwiseStatus } from "./wwise.js";

let step = 1;
// False when RS Studio Setup installed this copy: it already offered the models.
let modelsStep = true;
let audio;   // the last Wwise check: undefined before it, null when it could not be made

// The home screen's bar and the first-run window's row say the same thing. The bar
// stays after the window is closed, until the converter is found.
function showAudioStatus(status) {
  audio = status;
  const ready = status?.found === true;
  // An unreachable status route is not evidence that Wwise is missing.
  $("welcomeRocksmithWarning").hidden = !status || ready;
  if (status && !ready) {
    const link = wwiseLink(status);
    $("welcomeRocksmithWarningText").textContent = status.platform === "linux"
      ? `Rocksmith export is unavailable. ${status.detail || "Install wwise-wem."}`
      : "Wwise not found. Rocksmith export needs it.";
    $("welcomeRocksmithLink").href = link.href;
    $("welcomeRocksmithLink").textContent = link.label;
  }
  const row = wwiseRow(status);
  if (ready) row.querySelector("button").remove();   // nothing left to check for
  $("setupWwise").replaceChildren(row);
  syncNext();
}

function syncNext() {
  $("setupNext").textContent = step === 2 ? "Go to projects"
    : audio?.found === false ? `Continue without ${wwiseName(audio)}`
    : !audio ? "Continue"
    : modelsStep ? "Choose models" : "Go to projects";
}

export async function refreshRocksmithReadiness() {
  showAudioStatus(await wwiseStatus());
}

function showStep(next) {
  step = next;
  $("setupModal").classList.toggle("wide", step === 2);
  $("setupStepAudio").hidden = step !== 1;
  $("setupStepModels").hidden = step !== 2;
  if (step === 1) {
    $("setupProgressAudio").setAttribute("aria-current", "step");
    $("setupProgressModels").removeAttribute("aria-current");
  } else {
    $("setupProgressAudio").removeAttribute("aria-current");
    $("setupProgressModels").setAttribute("aria-current", "step");
  }
  $("setupBack").hidden = step !== 2;
  syncNext();
  if (step === 2) renderModels($("setupModels"));
  else stopModelPolling();
  $("setupNext").focus();
}

async function finishSetup() {
  try {
    const response = await fetch("/api/setup/complete", { method: "POST" });
    if (!response.ok) throw new Error(`Cannot save the setup (${response.status})`);
    stopModelPolling();
    $("setupBackdrop").hidden = true;
    $("welcomeNew").focus();
    refreshRocksmithReadiness();
  } catch (error) {
    const status = $("setupSaveStatus");
    status.textContent = error.message;
    status.hidden = false;
  }
}

export async function init_setup() {
  $("setupNext").addEventListener("click", () => {
    if (step === 1 && modelsStep) showStep(2);
    else finishSetup();
  });
  $("setupBack").addEventListener("click", () => showStep(1));
  $("welcomeRocksmithRecheck").addEventListener("click", recheckWwise);
  window.addEventListener("cw-wwise-status", (event) => showAudioStatus(event.detail));
  $("setupClose").addEventListener("click", finishSetup);
  registerEscapeLayer(ESC_DEPTH.modal, () => {
    if ($("setupBackdrop").hidden) return false;
    finishSetup();
    return true;
  });
  window.addEventListener("focus", () => {
    if (!$("welcome").hidden) refreshRocksmithReadiness();
  });

  try {
    const response = await fetch("/api/setup");
    if (!response.ok) return;
    const state = await response.json();
    if (state.complete) return;
    modelsStep = state.models_step !== false;
    $("setupProgressModels").closest(".setup-progress").hidden = !modelsStep;   // no steps to show for one
    $("setupSaveStatus").hidden = true;
    $("setupBackdrop").hidden = false;
    $("setupWwise").replaceChildren(wwiseRow(audio));
    showStep(1);
    refreshRocksmithReadiness();
  } catch {
    // The launcher remains usable if the server cannot report setup state.
  }
}
