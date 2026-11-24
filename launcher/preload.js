// The page's bridge to the window, window.desktop: for the app, and for setup
// (bootstrap/installer.html). The main process answers each page only its own calls.
const { contextBridge, ipcRenderer } = require("electron");

const setup = (name) => (...args) => ipcRenderer.invoke("setup", name, ...args);

contextBridge.exposeInMainWorld("desktop", {
  quit: () => ipcRenderer.send("quit"),
  set_zoom: (factor) => ipcRenderer.invoke("zoom", factor),
  // Exports: choose_save asks where the file goes (null when cancelled) before it is built;
  // save_file writes it there afterwards.
  choose_save: (name) => ipcRenderer.invoke("choose-save", name),
  save_file: (id, bytes) => ipcRenderer.invoke("save-file", id, bytes),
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
  // Setup's calls (launcher/setup.js).
  status: setup("status"), install: setup("install"), repair: setup("repair"), open: setup("open"),
  browse: setup("browse"), finish: setup("finish"),
});
