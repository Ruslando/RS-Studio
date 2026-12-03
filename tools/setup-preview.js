// Development only: every state of setup's page (bootstrap/installer.html) in the real window,
// installing nothing. `npm start -- --setup-preview` in launcher/ puts this in front of the
// page's own script. Pick a state at the top; Install, Back, Browse… and Finish work too.
(() => {
  const MB = 1048576;
  const folder = "C:\\Users\\you\\AppData\\Local\\RS Studio";
  const offer = {
    version: "1.0.0",
    core: { download_bytes: 526 * MB },
    cuda: { download_bytes: 2895 * MB, useful: true, reason: "NVIDIA GeForce RTX 3070 · 8 GB · driver 551.23" },
    models: [["demucs", "Demucs (6-stem model)", "Stem separation", 52], ["roformer", "BS-RoFormer (6-stem model)", "Stem separation", 667],
      ["piano", "Piano Transcription (piano model)", "Note detection", 164], ["mt3", "MR-MT3 (multi-instrument model)", "Note detection", 175]]
      .map(([id, label, kind, mb]) => ({ id, label, kind, size: mb * MB })),
  };
  let state, timer = null, log = [], logged = 0;
  const set = (name, message = "", more = {}) => { state = { state: name, message, done: 0, total: 0, folder, ...more }; };
  const note = (line) => { log.push(line); logged += 1; };
  const ready = (kind, more = {}) => set("ready", "", { kind, ...offer, ...more });

  const WHEEL = "torch-2.14.1+cu126-cp312-cp312-win_amd64.whl";
  const RUN = [
    ["Downloading", ["RS-Studio-app-1.0.0.zip", "RS-Studio-ffmpeg-windows-x64.zip", WHEEL]],
    ["Unpacking", ["RS Studio", "FFmpeg"]],
    ["Preparing Python", ["Python 3.12.13", "Using CPython 3.12.13"]],
    ["Installing libraries", ["12 of 214 unpacked · 0 of 214 installed", "130 of 214 unpacked · 58 of 214 installed",
      "214 of 214 unpacked · 171 of 214 installed", "214 of 214 installed"]],
    ["Checking installation", ["numpy", "torch", "ffmpeg"]],
  ];
  const stop = () => clearInterval(timer);
  // An installation played through; failAt: the stage it stops in.
  function run(failAt) {
    stop();
    log = [];
    note(`RS Studio 1.0.0 (cuda) in ${folder}`);
    const steps = RUN.flatMap(([stage, files], phase) => files.map((file, i) => ({ stage, file, phase, i, of: files.length })));
    let at = 0;
    const tick = () => {
      const step = steps[at++];
      if (!step) { stop(); set("done", "RS Studio is installed.", { models_failed: [] }); return; }
      if (step.i === 0) note(step.stage);
      note(`  ${step.file}`);
      if (step.phase === failAt && step.i === 1) {
        stop();
        const message = "Installing libraries failed: there is not enough space on the disk.";
        note(`  error: Failed to install: ${WHEEL}`);
        note("    Caused by: There is not enough space on the disk. (os error 112)");
        note(`error: ${message}`);
        set("error", message);
        return;
      }
      const downloading = step.stage === "Downloading";
      const total = downloading ? 2895 * MB : step.stage === "Unpacking" ? 280 * MB : step.of;   // bytes, or things counted
      const done = (total * (step.i + 1)) / (step.of + 1);
      set("installing", step.stage, { file: step.file, done, total,
        speed: downloading ? 18.4 * MB : 0, eta: downloading ? (total - done) / (18.4 * MB) : null });
    };
    tick();
    timer = setInterval(tick, failAt === undefined ? 900 : 400);
  }

  const SCENARIOS = {
    "New installation": () => ready("install"),
    "Interrupted installation": () => ready("continue"),
    "No NVIDIA GPU": () => ready("install", { cuda: { ...offer.cuda, useful: false, reason: "No NVIDIA GPU was found, so RS Studio installs the CPU version." } }),
    "Folder holds other files": () => ready("occupied", { folder: "D:\\Documents\\RS Studio" }),
    "Already installed": () => ready("installed", { installed_version: "1.0.0", installed_runtime: "cuda" }),
    "Update from before 1.0": () => ready("update", { installed_version: "0.9.4", installed_runtime: "cuda" }),
    "Installing": () => run(),
    "Setup stopped": () => run(3),
    "Complete, a model missing": () => set("done", "RS Studio is installed.", { models_failed: ["Demucs (6-stem model)"] }),
  };
  // One poll as "checking" first, so the page starts the state afresh.
  function show(name) {
    stop();
    log = [];
    logged += 1;
    set("checking", "Checking your installation…");
    setTimeout(SCENARIOS[name], 400);
  }

  window.setupFake = {
    ...window.desktop,
    status: async () => ({ ...state, log: [...log], logged }),
    install: async () => run(),
    repair: async () => run(),
    open: async () => {},
    browse: async () => ready(state.kind || "install", { folder: state.folder === folder ? "D:\\Apps\\RS Studio" : folder }),
    finish: async () => show("New installation"),
    quit: () => window.desktop.quit(),
  };

  const picker = document.createElement("select");
  picker.id = "scenario";
  picker.setAttribute("aria-label", "Preview state");
  picker.style.cssText = "margin-left:auto;-webkit-app-region:no-drag;height:24px;background:#272a2e;color:#f1f2f4;border:1px solid #f0b54f;border-radius:4px;font:inherit";
  picker.append(...Object.keys(SCENARIOS).map((name) => new Option(name)));
  picker.addEventListener("change", () => show(picker.value));
  document.querySelector("header").append(picker);
  show("New installation");
})();
