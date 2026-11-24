// Run: node tests/web/launcher-setup.test.mjs
// The window's setup (launcher/setup.js) with a stand-in installer: what it offers for the
// folder it is given, and what it asks the installer to do.
import assert from "node:assert/strict";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { createRequire } from "node:module";

const { Setup, installTarget } = createRequire(import.meta.url)("../../launcher/setup.js");
const folder = fs.mkdtempSync(path.join(os.tmpdir(), "rs-setup-"));
fs.writeFileSync(path.join(folder, "installer.lock"), "0");   // an installation

// installed: the default version's row; offer: the channel's newest, newer or not.
async function setupWith(installed, offer) {
  const calls = [];
  const installer = async (args) => {
    calls.push(args.filter((arg) => !arg.includes("rs-studio-cancel")));
    if (args[0] === "installed") return installed ? [{ default: true, runtime: "core", ...installed }] : [];
    if (args[0] === "offer") return { version: "1.1.0", manifest_url: "https://example.com/m.json", core: {}, cuda: null, models: [], ...offer };
    return { failed: [] };
  };
  const setup = new Setup({ root: folder, installer, chooseFolder: async () => null, openApp() {}, close() {} });
  await setup.inspect();
  return { setup, calls };
}
const installArgs = (calls) => calls.find((args) => args.includes("install"));

// A version from before 1.0, which the window cannot start: updated to the newer release.
{
  const { setup, calls } = await setupWith({ version: "0.5.0-rc.4", ready: false }, { newer: true });
  assert.equal(setup.status().kind, "update");
  setup.install(false, []);
  await new Promise((resolve) => setTimeout(resolve, 10));
  assert.deepEqual(installArgs(calls).slice(-6), ["1.1.0", "--runtime", "core", "--default", "--from", "https://example.com/m.json"]);
}

// A newer version that is incomplete (a preview, the channel since set to Stable): repaired,
// never replaced by the channel's older one.
{
  const { setup, calls } = await setupWith({ version: "1.2.0-beta", ready: false }, { newer: false });
  assert.equal(setup.status().kind, "continue");
  setup.install(false, []);
  await new Promise((resolve) => setTimeout(resolve, 10));
  assert.deepEqual(installArgs(calls).slice(-5), ["1.2.0-beta", "--runtime", "core", "--default", "--repair"]);
}

// A chosen folder that cannot be looked into is not taken as empty: RS Studio goes in a subfolder.
{
  const odd = fs.mkdtempSync(path.join(os.tmpdir(), "rs-setup-odd-"));
  fs.writeFileSync(path.join(odd, "data"), "a file, not a folder");
  assert.equal(installTarget(odd), path.join(odd, "RS Studio"));
  fs.rmSync(odd, { recursive: true });
}
fs.rmSync(folder, { recursive: true });
console.log("launcher setup ok");
