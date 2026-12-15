"""The Electron window (launcher/) around the real app.

Each test starts launcher/'s Electron on a throwaway data folder, drives the page
over the Chrome DevTools protocol and reads or acts on Electron's main process
through its Node inspector (main_eval). Needs `npm install` in launcher/ and the
Electron binary (node launcher/node_modules/electron/install.js); skipped otherwise.
"""
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LAUNCHER = ROOT / "launcher"
ELECTRON_DIST = LAUNCHER / "node_modules/electron/dist"
ELECTRON = ELECTRON_DIST / ("electron.exe" if os.name == "nt" else "electron")


def _free_port():
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def _until(check, timeout=20, message="timed out"):
    deadline = time.monotonic() + timeout
    while True:
        value = check()
        if value:
            return value
        if time.monotonic() > deadline:
            raise AssertionError(message)
        time.sleep(0.2)


def _closed(url):
    try:
        urllib.request.urlopen(url, timeout=1).close()
        return False
    except OSError:
        return True


def main_eval(inspect_port, expression):
    """Evaluate in Electron's main process, through its Node inspector; `electron` is its module."""
    from websockets.sync.client import connect

    targets = json.load(urllib.request.urlopen(f"http://127.0.0.1:{inspect_port}/json/list", timeout=5))
    source = f"(async () => {{ const electron = process.mainModule.require('electron'); return ({expression}); }})()"
    with connect(targets[0]["webSocketDebuggerUrl"], max_size=None) as ws:
        ws.send(json.dumps({"id": 1, "method": "Runtime.evaluate",
                            "params": {"expression": source, "awaitPromise": True, "returnByValue": True}}))
        while True:
            message = json.loads(ws.recv(timeout=15))
            if message.get("id") == 1:
                result = message["result"]
                if "exceptionDetails" in result:
                    raise AssertionError(result["exceptionDetails"])
                return result["result"].get("value")


def start_electron(env, playwright, output=None, args=(), wait_for_app=True):
    """Electron on launcher/, attached; returns (process, inspector port, browser, app page).

    `output`, a file, takes Electron's and the server's console output. `args` go to
    the launcher (--install-root …). Without wait_for_app, the page may still be the
    window's own (starting, or why it cannot).
    """
    inspect, cdp = _free_port(), _free_port()
    electron = subprocess.Popen([str(ELECTRON), f"--inspect={inspect}", f"--remote-debugging-port={cdp}", str(LAUNCHER), *args],
                                env=env, stdout=output, stderr=output and subprocess.STDOUT)

    def attach():
        try:
            return playwright.chromium.connect_over_cdp(f"http://127.0.0.1:{cdp}")
        except Exception:
            return None
    try:
        browser = _until(attach, 60, "Electron's window did not open")
        # The window opens on a loading page and moves to the app once the server is up.
        # Waited for through Playwright: its sync API only takes in events during its own calls.
        page = _until(lambda: browser.contexts and browser.contexts[0].pages, 30)[0]
        if wait_for_app:
            page.wait_for_url("http://127.0.0.1:*/", timeout=120000)
    except BaseException:
        electron.kill()
        raise
    return electron, inspect, browser, page


def _isolated_env(data):
    config = data / "config"
    (config / "rs-studio").mkdir(parents=True)
    (config / "rs-studio" / "setup-complete").write_text("1\n")
    # Set when the tests run from inside another Electron app (an editor): it would
    # start electron.exe as plain Node.
    env = {key: value for key, value in os.environ.items() if key != "ELECTRON_RUN_AS_NODE"}
    return {**env, "RS_STUDIO_DATA_ROOT": str(data), "RS_STUDIO_PYTHON": sys.executable,
            "APPDATA": str(config), "XDG_CONFIG_HOME": str(config)}


class ServeForShellTests(unittest.TestCase):
    def test_server_reports_its_port_and_quits_when_the_shell_goes(self):
        data = Path(tempfile.mkdtemp(prefix="rs-serve-"))
        self.addCleanup(shutil.rmtree, data, ignore_errors=True)
        shell = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])
        self.addCleanup(lambda: shell.poll() is None and shell.kill())
        server = subprocess.Popen([sys.executable, str(ROOT / "standalone.py"), "--serve"], cwd=ROOT,
                                  stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                  env={**_isolated_env(data), "RS_STUDIO_SHELL_PID": str(shell.pid)})
        self.addCleanup(server.stdout.close)
        self.addCleanup(lambda: server.poll() is None and server.kill())
        for line in server.stdout:
            if line.startswith(b"RS_STUDIO_READY "):
                url = f"http://127.0.0.1:{int(line.split()[1])}/"
                break
        with urllib.request.urlopen(url, timeout=30) as page:
            self.assertEqual(page.status, 200)
        shell.kill()   # the shell is gone, however it went
        self.assertEqual(server.wait(15), 0)
        self.assertTrue(_closed(url))


@unittest.skipUnless(ELECTRON.is_file(), "Electron is not installed in launcher/")
class ElectronShellTests(unittest.TestCase):
    def setUp(self):
        from playwright.sync_api import sync_playwright

        self.data = Path(tempfile.mkdtemp(prefix="rs-electron-"))
        self.addCleanup(shutil.rmtree, self.data, ignore_errors=True)
        self.env = _isolated_env(self.data)
        self.playwright = playwright = sync_playwright().start()
        self.addCleanup(playwright.stop)
        self.electron, self.inspect, self.browser, self.page = start_electron(self.env, playwright)
        self.addCleanup(self._stop_electron)
        self.page.set_default_timeout(15000)
        self.page.wait_for_selector("#welcomeOpen")
        self.page.emulate_media(color_scheme="dark")   # the theme follows the system until one is picked
        self.set_export_folder(self.data / "downloads")   # never the real Downloads folder

    def _stop_electron(self):
        if self.electron.poll() is None:
            self.electron.kill()
            self.electron.wait(15)

    def main_eval(self, expression):
        return main_eval(self.inspect, expression)

    def set_export_folder(self, folder):
        self.main_eval(f"""process.mainModule.require('node:fs').writeFileSync(
            process.mainModule.require('node:path').join(electron.app.getPath('userData'), 'export-folder.txt'),
            {json.dumps(str(folder))})""")

    def lose_export_folder(self):
        """One that cannot be made: the window then asks where to save."""
        (self.data / "a-file").write_text("")
        self.set_export_folder(self.data / "a-file" / "exports")

    def windows(self):
        return self.main_eval("electron.BrowserWindow.getAllWindows().length")

    def test_a_second_start_brings_the_running_window_forward(self):
        second = subprocess.run([str(ELECTRON), str(LAUNCHER)], env=self.env, timeout=30)
        self.assertEqual(second.returncode, 0)
        self.assertEqual(self.windows(), 1)
        self.assertIsNone(self.electron.poll(), "the first window keeps running")

    def test_interface_scale_zooms_the_window_and_ctrl_wheel_does_not(self):
        zoom = "electron.BrowserWindow.getAllWindows()[0].webContents.getZoomFactor()"
        self.page.evaluate("""() => { const input = document.getElementById('uiScale');
            input.value = '1.5'; input.dispatchEvent(new Event('change')); }""")
        _until(lambda: self.main_eval(zoom) == 1.5, 10, "the scale setting did not zoom the window")
        self.page.keyboard.down("Control")
        self.page.mouse.move(400, 400)
        self.page.mouse.wheel(0, -500)
        self.page.keyboard.up("Control")
        self.page.wait_for_timeout(300)
        self.assertEqual(self.main_eval(zoom), 1.5)
        # The slider ends at 2×, and so does the window, whatever a saved setting or a call says.
        self.page.evaluate("""() => { const input = document.getElementById('uiScale');
            input.value = '3'; input.dispatchEvent(new Event('change')); }""")
        _until(lambda: self.main_eval(zoom) == 2, 10, "a scale above 2 was not held to 2")
        self.assertEqual(self.page.evaluate("() => window.desktop.set_zoom(3).then(() => 0)"), 0)
        self.assertEqual(self.main_eval(zoom), 2)

    def test_the_window_has_its_own_title_bar_whose_buttons_follow_the_theme_and_the_scale(self):
        bar = self.page.evaluate("""() => { const b = document.getElementById('titlebar'), r = b.getBoundingClientRect();
            return { top: r.top, height: r.height, drag: getComputedStyle(b).webkitAppRegion,
                     welcomeTop: document.getElementById('welcome').getBoundingClientRect().top }; }""")
        self.assertEqual((bar["top"], bar["height"], bar["drag"], bar["welcomeTop"]), (0, 32, "drag", 32),
                         "a bar the window is dragged by, with the page below it")
        # The app is up and has settled its own theme: a late start-up change would be a second call.
        self.page.wait_for_selector("#welcome", state="visible")
        self.page.wait_for_timeout(500)
        # The window's own buttons are native; what the page can see of them is what it asks for.
        self.main_eval("""(() => { const win = electron.BrowserWindow.getAllWindows()[0]; globalThis.overlays = [];
            win.setTitleBarOverlay = (options) => globalThis.overlays.push(options); })()""")
        # Not "soon after": by the time the page's own change has been noticed, before it draws, the
        # window has its buttons in the new colours, so they never trail the page.
        self.page.evaluate("""async () => { document.documentElement.dataset.theme = 'light';
            await new Promise((resolve) => queueMicrotask(resolve)); }""")
        self.assertEqual(self.main_eval("globalThis.overlays.length"), 1, "the window had not applied them when the page went on")
        light = self.main_eval("globalThis.overlays.at(-1)")
        self.assertEqual(light["color"], "#eeeef0", "the light theme's page colour")
        self.assertEqual(light["height"], 31, "the bar less its 1px line")
        # Nothing else changes the colours, so nothing else sends them: not other attributes or
        # variables on the root, not transitions elsewhere on the page.
        self.page.evaluate("""() => { document.documentElement.dataset.busy = '1'; document.documentElement.style.setProperty('--x', '1');
            document.querySelector('.welcome-card').style.transition = 'opacity .1s'; document.querySelector('.welcome-card').style.opacity = '.99'; }""")
        self.page.wait_for_timeout(500)
        self.assertEqual(self.main_eval("globalThis.overlays.length"), 1)
        self.page.evaluate("""() => { const input = document.getElementById('uiScale');
            input.value = '1.5'; input.dispatchEvent(new Event('change')); }""")
        # 32 css px at 1.5x = 48, less the bar's line (1 device pixel there), rounded down: never over the line.
        _until(lambda: self.main_eval("globalThis.overlays.at(-1).height") == 46, 10, "the buttons did not grow with the scale")
        self.page.evaluate("""() => { const input = document.getElementById('uiScale');
            input.value = '0.5'; input.dispatchEvent(new Event('change')); }""")
        _until(lambda: self.main_eval("globalThis.overlays.at(-1).height") == 15, 10, "the buttons did not shrink with the scale")   # 16 - 1, not 16

    def test_the_window_opens_in_the_theme_the_app_last_had(self):
        look = self.data / ".electron" / "look.json"
        self.page.evaluate("() => { document.documentElement.dataset.theme = 'light'; }")
        _until(lambda: look.is_file() and json.loads(look.read_text())["ground"] == "#e4e4e7", 10,
               "the app did not tell the window how it looks")
        self.assertEqual(json.loads(look.read_text())["color"], "#eeeef0", "the light theme's bar")
        self._stop_electron()
        # Before the app has loaded again: the window and its start page already wear the light theme.
        self.electron, self.inspect, _browser, page = start_electron(self.env, self.playwright, wait_for_app=False)
        self.assertEqual(self.main_eval("electron.BrowserWindow.getAllWindows()[0].getBackgroundColor()").lower(), "#e4e4e7")
        if page.url.startswith("data:"):
            self.assertEqual(page.evaluate("() => getComputedStyle(document.body).backgroundColor"), "rgb(228, 228, 231)")

    def test_the_app_tells_the_window_its_colours_before_its_modules_load(self):
        # A plain script after the bar says them at the first paint, not the module graph at its end.
        told = self.page.evaluate("""async () => (await fetch('/')).text()""")
        self.assertLess(told.index('src="titlebar.js"'), told.index('type="module"'))
        self.assertNotIn("titlebar", self.page.evaluate("""async () => (await fetch('/main.js')).text()"""))

    def test_nothing_dims_the_title_bar_whose_buttons_cannot_be_dimmed(self):
        page = self.page
        # A dialog's scrim, the loading screen and the tour's spotlight all dim what is behind them.
        page.click("#welcomeSettingsBtn")
        page.wait_for_selector("#settingsModal", state="visible")
        covered = """() => {
            const bar = document.getElementById('titlebar');
            const scrims = [...document.querySelectorAll('#settingsModalBackdrop, .project-loading-backdrop, .tour-spot')];
            return { barOnTop: bar.contains(document.elementFromPoint(300, 10)),
                     scrimTops: scrims.filter(el => el.offsetParent !== null || getComputedStyle(el).position === 'fixed')
                                      .map(el => el.getBoundingClientRect().top) };
        }"""
        state = page.evaluate(covered)
        self.assertTrue(state["barOnTop"], "the bar is above the dialog's scrim")
        self.assertEqual(state["scrimTops"], [32], "the scrim starts under the bar")
        page.keyboard.press("Escape")
        # The loading screen and the tour's spotlight are styled the same way: the bar is above both too.
        above = page.evaluate("""() => {
            const z = (name) => Number(getComputedStyle(document.documentElement).getPropertyValue(name));
            const loading = document.createElement('div'); loading.className = 'project-loading-backdrop'; document.body.append(loading);
            const spot = document.createElement('div'); spot.className = 'tour-spot'; spot.style.cssText = 'left:300px;top:300px;width:50px;height:50px';
            document.body.append(spot);
            const out = { bar: Number(getComputedStyle(document.getElementById('titlebar')).zIndex),
                          loading: Number(getComputedStyle(loading).zIndex), spot: Number(getComputedStyle(spot).zIndex),
                          loadingTop: loading.getBoundingClientRect().top,
                          barOnTop: document.getElementById('titlebar').contains(document.elementFromPoint(300, 10)) };
            loading.remove(); spot.remove();
            return out;
        }""")
        self.assertGreater(above["bar"], max(above["loading"], above["spot"]))
        self.assertEqual((above["loadingTop"], above["barOnTop"]), (32, True))
        # A modal <dialog> is in the top layer, above any z-index: its scrim has to start under the bar by itself.
        backdrops = page.evaluate("""() => ['soundGearDialog', 'soundDeviceDialog'].map((id) => {
            const dialog = document.getElementById(id); dialog.showModal();
            const top = getComputedStyle(dialog, '::backdrop').top; dialog.close(); return top; })""")
        self.assertEqual(backdrops, ["32px", "32px"])

    def test_links_open_in_the_browser_and_the_window_stays_on_the_app(self):
        self.main_eval("""(() => { globalThis.opened = [];
            electron.shell.openExternal = async (url) => { globalThis.opened.push(url); }; })()""")
        url = self.page.url
        self.page.evaluate("""() => { const a = Object.assign(document.createElement('a'),
            { href: 'https://www.audiokinetic.com/download/', target: '_blank', rel: 'noopener' });
            document.body.append(a); a.click(); a.remove(); }""")
        _until(lambda: self.main_eval("globalThis.opened.length") == 1, 10, "the link did not reach the browser")
        self.assertEqual(self.main_eval("globalThis.opened"), ["https://www.audiokinetic.com/download/"])
        self.assertEqual(self.windows(), 1)
        # What a file dropped outside a drop zone does: navigate the window to it.
        self.page.evaluate("() => { location.href = 'file:///C:/somewhere/song.chart'; }")
        self.page.wait_for_timeout(500)
        self.assertEqual(self.page.url, url)

    def test_a_new_project_takes_its_song(self):
        """Uploading runs FFmpeg and an audio worker: they hung while the server held a stdin pipe."""
        from rs_studio import tutorial

        page = self.page
        audio = tutorial.write_audio(self.data / "audio")["bass"]
        page.click("#welcomeNew")
        with page.expect_file_chooser() as chooser:
            page.click("#npDrop")
        chooser.value.set_files(audio)
        page.wait_for_selector("#npSongTitle", state="visible", timeout=60000)

    def test_downloads_go_into_the_export_folder(self):
        # Playwright takes over downloads when it attaches; give them back to the window.
        self.browser.new_browser_cdp_session().send("Browser.setDownloadBehavior", {"behavior": "default"})
        self.page.evaluate("""async () => { const { downloadProjectBlob } = await import('/notify.js');
            downloadProjectBlob(new Blob(['psarc bytes']), 'song_p.psarc'); }""")
        target = self.data / "downloads" / "song_p.psarc"
        _until(lambda: target.is_file() and target.read_bytes() == b"psarc bytes", 10, "the download was not saved")

    def stub_save_dialog(self, answer):
        """The destination question answers `answer` (a path, or None for cancel) and notes when it was asked."""
        self.lose_export_folder()
        self.main_eval(f"""(() => {{ globalThis.asked = [];
            electron.dialog.showSaveDialogSync = () => {{ asked.push(Date.now()); return {json.dumps(answer)}; }}; }})()""")

    def open_guitar_pro_project(self):
        from rs_studio import tutorial
        from tests.test_e2e import _gp5_song

        song = self.data / "song.gp5"
        song.write_bytes(_gp5_song())
        with self.page.expect_file_chooser() as chooser:
            self.page.click("#welcomeGp")
        chooser.value.set_files(song)
        # The file starts a project in the New project window: details from the score, the full
        # song beside it, Create brings it in.
        self.page.wait_for_selector("#npGpTracks:has-text('8')")
        self.page.set_input_files("#file", tutorial.write_audio(self.data / "audio")["bass"])
        self.page.wait_for_selector("#npPitch", timeout=120000)
        if not self.page.input_value("#npArtist"):
            self.page.fill("#npArtist", "E2E Artist")
        self.page.click("#go")
        self.page.wait_for_selector("#lanes:has-text('8 notes')")

    def test_a_chosen_export_folder_takes_exports_without_asking(self):
        folder = self.data / "my exports"
        folder.mkdir()
        self.main_eval(f"""(() => {{ globalThis.asked = [];
            electron.dialog.showOpenDialogSync = () => [{json.dumps(str(folder))}];
            electron.dialog.showSaveDialogSync = () => {{ asked.push(1); return undefined; }}; }})()""")
        save = """async () => { const chosen = await window.desktop.choose_save('a_p.psarc');
            await window.desktop.save_file(chosen.id, new Uint8Array([1]).buffer); return chosen.name; }"""
        self.assertEqual(self.page.evaluate("() => window.desktop.export_folder('choose')"), str(folder))
        self.assertEqual([self.page.evaluate(save), self.page.evaluate(save)], ["a_p.psarc", "a_p (2).psarc"])
        self.assertEqual(sorted(file.name for file in folder.iterdir()), ["a_p (2).psarc", "a_p.psarc"])
        self.assertEqual(self.main_eval("globalThis.asked"), [], "never asked")

    def test_save_file_writes_only_to_a_destination_the_shell_chose(self):
        target = self.data / "out" / "a_p.psarc"
        target.parent.mkdir()
        self.stub_save_dialog(str(target))
        result = self.page.evaluate("""async () => { const api = window.desktop;
            const chosen = await api.choose_save('a_p.psarc');
            await api.save_file(chosen.id, new Uint8Array([1, 2, 3]).buffer);
            let refused = false;
            try { await api.save_file('not-an-id', new Uint8Array([9]).buffer); } catch { refused = true; }
            return { name: chosen.name, refused }; }""")
        self.assertEqual(result, {"name": "a_p.psarc", "refused": True})
        self.assertEqual(target.read_bytes(), bytes([1, 2, 3]))
        self.assertEqual([file.name for file in target.parent.iterdir()], ["a_p.psarc"], "nothing else was written")

    def test_an_export_asks_where_to_save_before_it_builds_anything(self):
        target = self.data / "out" / "song.gp5"
        target.parent.mkdir()
        self.stub_save_dialog(str(target))
        self.open_guitar_pro_project()
        built = []
        self.page.on("request", lambda request: "/api/tab" in request.url and built.append(time.time() * 1000))
        self.page.click("#fileMenuBtn")
        self.page.click("#menuExportTab")
        self.page.wait_for_selector(".toast:has-text('Exported song.gp5')")
        asked = self.main_eval("globalThis.asked")
        self.assertEqual((len(asked), len(built)), (1, 1))
        self.assertLessEqual(asked[0], built[0], "the question comes before the build")
        self.assertIn(b"FICHIER GUITAR PRO", target.read_bytes()[:30], "the file is where the question said")

    def test_a_rocksmith_export_with_a_mac_package_is_one_zip_after_one_question(self):
        from rs_studio import tutorial
        from rs_studio.rocksmith.psarc import read_psarc

        with urllib.request.urlopen(self.page.url + "api/rocksmith/audio-converter") as response:
            if not json.load(response)["found"]:
                self.skipTest("no audio converter (Wwise) on this machine: the Rocksmith package was not built")
        out = self.data / "dlc"
        out.mkdir()
        self.lose_export_folder()
        self.main_eval(f"""(() => {{ const path = process.mainModule.require('node:path'); globalThis.asked = [];
            electron.dialog.showSaveDialogSync = (_window, options) => {{ asked.push(options.defaultPath);
                return path.join({json.dumps(str(out))}, path.basename(options.defaultPath)); }}; }})()""")
        page = self.page
        page.set_default_timeout(60000)
        with page.expect_file_chooser() as chooser:
            page.click("#welcomeNew")
            page.click("#npDrop")
        chooser.value.set_files(tutorial.write_audio(self.data / "audio")["bass"])
        # The details are filled once the song is in, so its own tags cannot replace them.
        page.wait_for_selector("#npPitch", state="visible", timeout=120000)
        page.fill("#npSongTitle", "Mac Song")
        page.fill("#npArtist", "Mac Artist")
        page.click("#go")
        page.wait_for_selector("#appshell", state="visible")
        page.wait_for_selector(".project-loading-backdrop", state="detached")
        page.click("#stage", button="right", position={"x": 300, "y": 80})
        page.get_by_text("Detect notes…").click()
        page.select_option("#detectModel", "basic_pitch")
        page.click("#detectBtn")
        page.wait_for_function("() => /[1-9]\\d* notes/.test(document.querySelector('#lanes')?.textContent || '')", timeout=180000)
        page.click("#fileMenuBtn")
        page.click("#menuExportRocksmith")
        # Detected notes keep their raw timing, off the grid: export waits until that is ignored.
        ignore = page.locator(".rs-arr-row input[aria-label^='Ignore ']")
        ignore.first.wait_for()
        for box in ignore.all():
            box.check()
        page.check("#rsPsarcOnly")
        page.check("#rsMac")
        page.click("#rsExportGo")
        page.wait_for_selector(".toast:has-text('Exported')", timeout=300000)
        self.assertEqual([Path(name).name for name in self.main_eval("globalThis.asked")], ["Mac-Artist_Mac-Song_v1.zip"],
                         "one question, for a zip named as the server names it")
        self.assertEqual([file.name for file in out.iterdir()], ["Mac-Artist_Mac-Song_v1.zip"])
        with zipfile.ZipFile(out / "Mac-Artist_Mac-Song_v1.zip") as archive:
            self.assertEqual(sorted(archive.namelist()), ["Mac-Artist_Mac-Song_v1_m.psarc", "Mac-Artist_Mac-Song_v1_p.psarc"],
                             "the two packages and nothing else: only the packages was asked for")
            for name in archive.namelist():
                self.assertTrue(read_psarc(archive.read(name)), name)

    def test_cancelling_the_question_builds_and_writes_nothing(self):
        self.stub_save_dialog(None)
        self.open_guitar_pro_project()
        built = []
        self.page.on("request", lambda request: "/api/tab" in request.url and built.append(request.url))
        self.page.click("#fileMenuBtn")
        self.page.click("#menuExportTab")
        _until(lambda: self.main_eval("globalThis.asked.length") == 1, 10, "the question was not asked")
        self.page.wait_for_timeout(1500)
        self.assertEqual(built, [])
        self.assertEqual([file.name for file in self.data.glob("**/*.gp5") if file.name != "song.gp5"], [],
                         "nothing was written (song.gp5 is the one that was imported)")

    def test_an_error_notification_copies_its_text_to_the_clipboard(self):
        self.main_eval("electron.clipboard.writeText('before')")
        self.page.evaluate("""async () => (await import('/notify.js')).toast('Export failed: Wwise exited', 8000, 'error')""")
        self.page.click(".toast-copy")
        self.page.wait_for_selector(".toast-copy:has-text('Copied')")
        self.assertEqual(self.main_eval("electron.clipboard.readText()"), "Export failed: Wwise exited")

    def test_closing_asks_about_unsaved_work_then_quits_with_the_server(self):
        page = self.page
        bundle = self.data / "reference-showcase.chart"
        with zipfile.ZipFile(bundle, "w") as archive:
            archive.write(ROOT / "examples/reference-showcase/project.json", "project.json")
        with page.expect_file_chooser() as chooser:
            page.click("#welcomeOpen")
        chooser.value.set_files(bundle)
        page.click("#actionConfirmAccept")   # "Open the project?"
        page.wait_for_selector("#lanes .lane-row")
        page.evaluate("""async () => { const {S} = await import('/store.js');
            S.state.editLanes[0].notes.pop(); (await import('/save-state.js')).refreshSaveState(); }""")
        close = "electron.BrowserWindow.getAllWindows()[0].close()"

        self.main_eval(close)
        page.wait_for_selector("#actionConfirmTitle:has-text('Save changes')")
        page.click("#actionConfirmCancel")
        page.wait_for_timeout(500)
        self.assertEqual(self.windows(), 1, "Cancel keeps the window open")

        server = page.url
        self.main_eval(close)
        page.click("#actionConfirmDiscard")
        self.assertEqual(self.electron.wait(20), 0)
        _until(lambda: _closed(server), 20, "the server outlived the window")

    def test_a_chart_opened_with_rs_studio_opens_in_the_window(self):
        """The file association starts RS Studio with the file: a second start hands it to
        the running window, a first start opens it once the app is up."""
        bundle = self.data / "opened with.chart"
        with zipfile.ZipFile(bundle, "w") as archive:
            archive.write(ROOT / "examples/reference-showcase/project.json", "project.json")
        loaded = "async () => !!(await import('/store.js')).S.state?.job"
        subprocess.run([str(ELECTRON), str(LAUNCHER), str(bundle)], env=self.env, timeout=30)
        self.page.wait_for_selector("#lanes .lane-row")
        self.assertTrue(self.page.evaluate(loaded))

        self._stop_electron()
        self.electron, self.inspect, _browser, page = start_electron(self.env, self.playwright, args=[str(bundle)])
        page.wait_for_selector("#lanes .lane-row", timeout=60000)
        self.assertTrue(page.evaluate(loaded))

    def test_the_server_stops_when_electron_is_killed(self):
        server = self.page.url
        self.electron.kill()   # a crash: no quit event, only the process gone
        self.electron.wait(15)
        _until(lambda: _closed(server), 20, "the server outlived a crashed window")


if __name__ == "__main__":
    unittest.main()
