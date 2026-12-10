// Settings → Folders: where projects are kept and where exports go. The server owns the
// projects folder; the window owns the export folder and picks both (launcher/main.js).
import { $, welcome } from "./dom.js";
import { S } from "./store.js";
import { confirmChoice } from "./dialog.js";
import { toast } from "./notify.js";
import { showWelcome } from "./project-library.js";

let folders = null;

async function ask(url, options) {
  const response = await fetch(url, options);
  const data = await response.json();
  if (!response.ok) throw new Error(data.detail || response.statusText);
  return data;
}

export async function renderFolders() {
  const shell = window.desktop;
  try {
    folders = await ask("/api/folders");
  } catch (error) {
    toast(`Cannot read the folders: ${error.message}`, 5000, "error");
    return;
  }
  show("folderProjects", folders.projects);
  $("folderProjectsNote").textContent = folders.missing ? `Not available: ${folders.missing}` : "";
  $("folderProjectsNote").hidden = !folders.missing;
  const change = $("folderProjectsChange");
  change.hidden = !shell?.choose_folder;
  change.disabled = !!S.state;   // an open project is saved into this folder
  change.title = S.state ? "Close the project to change it" : "";
  await renderExportFolder();
}

// Shown in Settings and in the Rocksmith export window.
const EXPORT_ROWS = ["folderExports", "rsExportFolder"];

export async function renderExportFolder() {
  const shell = window.desktop;
  const folder = shell?.export_folder ? await shell.export_folder() : "Downloads";   // a browser decides itself
  for (const id of EXPORT_ROWS) {
    show(id, folder);
    $(`${id}Change`).hidden = !shell?.export_folder;
  }
}

function show(id, folder) {
  $(id).textContent = $(id).title = folder;
}

async function useProjectsFolder(path) {
  try {
    const projects = await ask("/api/projects");
    let move = false;
    if (projects.length) {
      const choice = await confirmChoice({
        title: "Move your projects?",
        message: `Move ${projects.length === 1 ? "1 project" : `${projects.length} projects`} to the new folder?`,
        confirmLabel: "Move", alternativeLabel: "Leave them",
      });
      if (choice === "cancel") return;
      move = choice === "confirm";
    }
    const now = await ask("/api/folders", { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ projects: path, move }) });
    if (now.projects.endsWith("RS Studio Projects") && !path.endsWith("RS Studio Projects"))
      toast("Projects are in “RS Studio Projects” inside that folder", 5000);
    if (!welcome.hidden) showWelcome();   // the home screen lists the new folder
  } catch (error) {
    toast(`Cannot change the folder: ${error.message}`, 5000, "error");
  }
  renderFolders();
}

export function initFolders() {
  $("folderProjectsChange").addEventListener("click", async () => {
    const picked = await window.desktop.choose_folder(folders.projects);
    if (picked) useProjectsFolder(picked);
  });
  for (const id of EXPORT_ROWS) $(`${id}Change`).addEventListener("click", async () => {
    await window.desktop.export_folder("choose");
    renderExportFolder();
  });
}
