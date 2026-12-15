// The page's bridge to the window, window.desktop: for the app, and for setup
// (bootstrap/installer.html). The main process answers each page only its own calls.
const { contextBridge, ipcRenderer } = require("electron");

const setup = (name) => (...args) => ipcRenderer.invoke("setup", name, ...args);

contextBridge.exposeInMainWorld("desktop", {
  // The window has no system frame (main.js, FRAMELESS): the pages draw their own title bar.
  frameless: ipcRenderer.sendSync("frameless") === true,
  quit: () => ipcRenderer.send("quit"),
  set_zoom: (factor) => ipcRenderer.invoke("zoom", factor),
  // The colours of the page's title bar, for the window's own buttons over it. Returns once the
  // window has applied them, so the page cannot draw its new colours before the buttons have theirs.
  set_titlebar: (colors) => ipcRenderer.sendSync("titlebar", colors),
  // Exports: choose_save asks where the file goes (null when cancelled) before it is built;
  // save_file writes it there afterwards.
  choose_save: (name) => ipcRenderer.invoke("choose-save", name),
  save_file: (id, bytes) => ipcRenderer.invoke("save-file", id, bytes),
  // Folders (Settings): pick one for the projects (null when cancelled); the export folder,
  // after "choose" if asked to.
  choose_folder: (start) => ipcRenderer.invoke("choose-folder", start),
  export_folder: (action) => ipcRenderer.invoke("export-folder", action),
  // .chart files RS Studio was opened with: callback(name, bytes), now and later.
  on_open_file: (callback) => {
    ipcRenderer.on("open-file", (_event, name, bytes) => callback(name, bytes));
    ipcRenderer.send("open-file-ready");
  },
  // Updates of the app (main.js, updateApp): its state, now and through callback as it
  // changes; update_now starts it if it is not under way; restart opens the new version.
  app_update: (callback) => {
    ipcRenderer.on("app-update", (_event, state) => callback(state));
    return ipcRenderer.invoke("app-update");
  },
  update_now: () => ipcRenderer.invoke("update-now"),
  restart: () => ipcRenderer.send("restart"),
  // NVIDIA CUDA for the running version (main.js, installCuda): its state; "install" or "pause" first.
  cuda: (action) => ipcRenderer.invoke("cuda", action),
  // Setup's calls (launcher/setup.js).
  status: setup("status"), install: setup("install"), repair: setup("repair"), open: setup("open"),
  browse: setup("browse"), finish: setup("finish"),
});
