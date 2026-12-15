"""End-to-end: a real browser clicks through the running app.

The server runs as its own process on a throwaway data folder, so nothing here
touches the real project library. The browser is the installed Microsoft Edge,
the engine the desktop window (WebView2) uses. Every test also fails on any
JavaScript error, failed script load or server error it caused, whatever it was
checking: a button whose handler throws is a failure even if nothing asserts on it.

RS_STUDIO_E2E_SHELL=electron runs the same tests in the Electron window
(launcher/, see test_electron_shell.py), which starts the server itself.
"""
import io
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
from contextlib import contextmanager
from types import SimpleNamespace
import time
import unittest
import zipfile
import xml.etree.ElementTree as ET
import urllib.request
from urllib.parse import parse_qs, urlparse
from pathlib import Path

import guitarpro as gp
from playwright.sync_api import expect, sync_playwright

from rs_studio import tutorial
from rs_studio.rocksmith.psarc import read_psarc
from rs_studio.rocksmith import builder as rocksmith_builder
from rs_studio.tab import build_gp5
from tests.test_official_tones import make_db as make_tone_db

ELECTRON_SHELL = os.environ.get("RS_STUDIO_E2E_SHELL") == "electron"

expect.set_options(timeout=15000)
FRETS = [0, 3, 5, 7, 5, 3, 0, 3]                        # on the A string, an eighth each
# The user's own tone files the server starts with (presets/sounds in its data folder), and the tones the app itself offers.
# "Guitar Clean" has the Lead tone's effects, so the chain has devices to walk.
FOLDER_PRESETS = {"guitar-clean": ("Guitar Clean", "lead"), "guitar-crunch": ("Guitar Crunch", "crunch"), "bass-clean": ("Bass Clean", "bass")}
STARTING_PRESETS = len(FOLDER_PRESETS)
BUILTIN_PRESETS = 4          # Clean, Crunch, Lead and Bass, always available to a project


def _gp5_song() -> bytes:
    notes = [{"start": i * 0.5, "end": i * 0.5 + 0.4, "pitch": 45 + fret, "string": 5, "fret": fret}
             for i, fret in enumerate(FRETS)]
    track = {"name": "Guitar", "tuning": [64, 59, 55, 50, 45, 40], "capo": 0, "notes": notes}
    grid = {"bpm": 120, "offset": 0.0, "tsNum": 4, "tsDen": 4}
    return build_gp5({"name": "E2E Song", "grid": grid, "resolution": 4, "tracks": [track]})[0]


class EndToEndTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.data = Path(tempfile.mkdtemp(prefix="rs-e2e-"))
        cls.addClassCleanup(shutil.rmtree, cls.data, ignore_errors=True)
        (cls.data / "song.gp5").write_bytes(_gp5_song())
        bases = json.loads((Path(__file__).resolve().parents[1] / "web/sound-catalog.js").read_text("utf-8")
                           .split("export const SOUND_BASES = ", 1)[1].strip().removesuffix(";"))
        (cls.data / "presets" / "sounds").mkdir(parents=True)
        for file, (name, base) in FOLDER_PRESETS.items():
            (cls.data / "presets" / "sounds" / f"{file}.json").write_text(json.dumps({**bases[base], "Name": name}), encoding="utf-8")
        make_tone_db(cls.data / "official-source.db")   # what "download the tones" fetches
        cls.tones_url = (cls.data / "official-source.db").as_uri()
        # A bass line whose notes are known: one a beat, the same phrase four times.
        cls.audio = tutorial.write_audio(cls.data / "audio")["bass"]
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
        cls.url = f"http://127.0.0.1:{port}/"
        cls.log = open(cls.data / "server.log", "w", encoding="utf-8")
        cls.addClassCleanup(cls.log.close)
        # The server keeps setup state and the editor's preferences in the user's
        # config folder; give it a throwaway one so tests neither read nor
        # overwrite the real preferences, and setup counts as done.
        config = cls.data / "config"
        (config / "rs-studio").mkdir(parents=True)
        (config / "rs-studio" / "setup-complete").write_text("1\n")
        if ELECTRON_SHELL:
            cls._start_electron(config)
            return
        cls.server = subprocess.Popen(
            [sys.executable, "-m", "rs_studio", "serve", "--port", str(port)],
            env={**os.environ, "RS_STUDIO_DATA_ROOT": str(cls.data), "APPDATA": str(config),
                 "XDG_CONFIG_HOME": str(config), "RS_STUDIO_TONES_URL": cls.tones_url}, stdout=cls.log, stderr=subprocess.STDOUT)
        cls.addClassCleanup(cls.server.wait, 10)
        cls.addClassCleanup(cls.server.terminate)
        deadline = time.monotonic() + 120
        while True:
            try:
                urllib.request.urlopen(cls.url, timeout=1).close()
                break
            except OSError:
                if cls.server.poll() is not None or time.monotonic() > deadline:
                    raise RuntimeError("The server did not start:\n" + (cls.data / "server.log").read_text(encoding="utf-8"))
                time.sleep(0.2)
        playwright = sync_playwright().start()
        cls.addClassCleanup(playwright.stop)
        cls.browser = playwright.chromium.launch(channel="msedge")

    @classmethod
    def _start_electron(cls, config):
        from tests.test_electron_shell import ELECTRON, main_eval, start_electron

        if not ELECTRON.is_file():
            raise unittest.SkipTest("Electron is not installed in launcher/")
        env = {key: value for key, value in os.environ.items() if key != "ELECTRON_RUN_AS_NODE"}
        env.update(RS_STUDIO_DATA_ROOT=str(cls.data), RS_STUDIO_PYTHON=sys.executable,
                   APPDATA=str(config), XDG_CONFIG_HOME=str(config), RS_STUDIO_TONES_URL=cls.tones_url)
        playwright = sync_playwright().start()
        cls.addClassCleanup(playwright.stop)
        electron, inspect, _browser, cls.electron_page = start_electron(env, playwright, output=cls.log)
        cls.addClassCleanup(electron.wait, 15)
        cls.addClassCleanup(electron.kill)
        cls.url = cls.electron_page.url
        cls.electron_inspect = inspect

    @contextmanager
    def expect_export(self, timeout=30000):
        """The file an export produces: yields what Playwright's expect_download does (.value with
        .path() and .suggested_filename). In the Electron window an export is written into the export
        folder, so that is set here and the file read from it."""
        if not ELECTRON_SHELL:
            with self.page.expect_download(timeout=timeout) as download:
                yield download
            return
        from tests.test_electron_shell import main_eval

        folder = Path(tempfile.mkdtemp(prefix="export-", dir=self.data))
        main_eval(self.electron_inspect, f"""process.mainModule.require('node:fs').writeFileSync(
            process.mainModule.require('node:path').join(electron.app.getPath('userData'), 'export-folder.txt'),
            {json.dumps(str(folder))})""")
        result = SimpleNamespace(value=None)
        yield result
        deadline, sizes = time.monotonic() + timeout / 1000, None
        while True:   # written, and no longer growing
            files = list(folder.iterdir())
            now = [(file.name, file.stat().st_size) for file in files]
            if files and now == sizes:
                break
            sizes = now
            if time.monotonic() > deadline:
                raise AssertionError("the export wrote no file")
            time.sleep(0.3)
        self.assertEqual(len(files), 1, files)
        result.value = SimpleNamespace(path=lambda: str(files[0]), suggested_filename=files[0].name)

    def clear_tunings(self):
        """The server keeps custom tunings between tests; one test's must not be another's New tuning."""
        request = urllib.request.Request(self.url + "api/tunings", data=b"[]",
                                         headers={"Content-Type": "application/json"}, method="POST")
        urllib.request.urlopen(request, timeout=10).close()

    def set_prefs(self, prefs):
        """Replace the preferences the server hands every page on load (/api/prefs)."""
        request = urllib.request.Request(self.url + "api/prefs", data=json.dumps(prefs).encode(),
                                         headers={"Content-Type": "application/json"}, method="POST")
        urllib.request.urlopen(request, timeout=10).close()

    def _flush_preferences(self):
        try:
            self.page.evaluate("async () => { await window.cwFlushPreferences?.(); }")
        except Exception:
            pass   # a page that crashed or navigated away has nothing left to send

    def setUp(self):
        # A new context per test, and no preferences on the server, which the page loads
        # into localStorage: nothing in localStorage carries over.
        if ELECTRON_SHELL:
            # One window for every test: it forgets the last test's routes and storage instead.
            # Leaving the last test's page saves its preferences (pagehide), which would
            # land after the reset below; that save is dropped on the way out.
            page = self.page = self.electron_page
            page.unroute_all(behavior="ignoreErrors")
            page.route("**/api/prefs", lambda route: route.abort() if route.request.method != "GET" else route.continue_())
            page.goto("about:blank")
            page.unroute_all(behavior="ignoreErrors")
            session = page.context.new_cdp_session(page)
            session.send("Storage.clearDataForOrigin", {"origin": self.url.rstrip("/"),
                                                        "storageTypes": "local_storage,session_storage,indexeddb,cache_storage"})
            session.detach()
            self.set_prefs({})
            self.clear_tunings()
            page.set_viewport_size({"width": 1440, "height": 900})
            page.emulate_media(reduced_motion="no-preference", color_scheme="dark")   # several tests change these
            page.mouse.move(0, 0)   # a fresh page's pointer: not still hovering the last test's target
        else:
            self.set_prefs({})
            self.clear_tunings()
            context = self.browser.new_context(viewport={"width": 1440, "height": 900}, color_scheme="dark")
            self.addCleanup(context.close)
            self.page = context.new_page()
        # Closing the context would send the page's unsaved preferences on pagehide,
        # and that late save could land after the next test cleared them: a preset
        # one test made then showed up in the next. Save them now, and wait for it.
        self.addCleanup(self._flush_preferences)
        self.page.set_default_timeout(15000)
        self.faults = []
        watchers = {
            "pageerror": lambda error: self.faults.append(f"script error: {error}"),
            "console": lambda message: message.type == "error"
                and not message.location["url"].endswith("/favicon.ico")
                and self.faults.append(f"console: {message.text}"),
            "response": lambda response: response.status >= 500
                and self.faults.append(f"HTTP {response.status} {response.url}"),
        }
        for event, watcher in watchers.items():
            self.page.on(event, watcher)
            self.addCleanup(self.page.remove_listener, event, watcher)   # the Electron page outlives the test
        # Tones the database would add change the counts of the app's own presets; the tests that want it unroute this.
        self.page.route("**/api/official-tones/lookup*", lambda route: route.fulfill(json={"tones": []}))
        self.page.route("**/api/official-tones?*", lambda route: route.fulfill(
            json={"available": True, "total": 0, "tags": [], "tones": []}))
        # The startup update check asks GitHub, which rate-limits anonymous callers; answer it here.
        self.page.route("**/api/update", lambda route: route.fulfill(json={
            "supported": False, "current": "0", "latest": "0", "available": False, "notes": "", "can_install": False}))
        # Existing interaction tests use a fixed rig to exercise EQ, pedal banks
        # and keyboard editing. The JSON workflow test below uses the real folder.
        if self._testMethodName.startswith("test_sound_") and not self._testMethodName.startswith("test_sound_json_"):
            source = (Path(__file__).resolve().parents[1] / "web/sound-catalog.js").read_text("utf-8")
            bases = json.loads(source.split("export const SOUND_BASES = ", 1)[1].strip().removesuffix(";"))
            self.page.route("**/api/sound-presets", lambda route: route.fulfill(json={
                "folder": "Fixture presets", "errors": [],
                "presets": [{"id": key, "tone": tone} for key, tone in bases.items()]}))
        self.page.goto(self.url)
        # Registered last, so it runs first: before the page is closed.
        self.addCleanup(lambda: self.assertEqual(self.faults, [], "the app reported errors during this test"))

    def open_reference_project(self):
        page = self.page
        bundle = self.data / "reference-showcase.chart"
        with zipfile.ZipFile(bundle, "w") as archive:
            archive.write(Path(__file__).resolve().parents[1] / "examples/reference-showcase/project.json", "project.json")
        with page.expect_file_chooser() as chooser:
            page.click("#welcomeOpen")
        chooser.value.set_files(bundle)
        page.click("#actionConfirmAccept")   # "Open the project?"
        expect(page.locator("#lanes .lane-row")).to_be_visible()
        self.reference_job = page.evaluate("async () => (await import('/store.js')).S.state.job")

    def open_settings(self, pane):
        """The gear lists the settings pages; one opens the window on it."""
        self.page.click("#settingsMenuBtn")
        self.page.click(f'[data-open-pane="{pane}"]')
        expect(self.page.locator("#settingsModalBackdrop")).to_be_visible()

    def apply_settings_and_close(self):
        self.page.click("#settingsApply")
        expect(self.page.locator("#settingsModalBackdrop")).to_be_visible()
        if 'project-window' in self.page.locator('#settingsModal').get_attribute('class'):
            expect(self.page.locator("#settingsApply")).to_be_disabled()
        else:
            expect(self.page.locator("#settingsApply")).to_be_hidden()
        self.page.click("#settingsModalClose")

    def test_project_from_a_newer_version_saves_only_after_a_warning(self):
        page = self.page
        project = json.loads((Path(__file__).resolve().parents[1] / "examples/reference-showcase/project.json").read_text("utf-8"))
        bundle = self.data / "newer-format.chart"
        with zipfile.ZipFile(bundle, "w") as archive:
            archive.writestr("project.json", json.dumps({**project, "format": 999}))
        with page.expect_file_chooser() as chooser:
            page.click("#welcomeOpen")
        chooser.value.set_files(bundle)
        page.click("#actionConfirmAccept")   # "Open the project?"
        expect(page.locator("#lanes .lane-row").first).to_be_visible()
        expect(page.locator("#projTabName")).to_contain_text("(newer version)")
        writes = []
        page.on("request", lambda request: request.method == "POST" and "/api/projects/" in request.url
                and writes.append(request.url))
        page.evaluate("""async () => { const {S} = await import('/store.js');
            S.state.editLanes[0].notes.pop(); (await import('/save-state.js')).refreshSaveState(); }""")
        expect(page.locator("#projDirtyDot")).to_be_visible()
        # A Guitar Pro import saves by itself, but not over a newer project.
        page.evaluate("""async () => {
            const { S } = await import('/store.js');
            await (await import('/tablature.js')).loadAlphaTab();
            const score = new alphaTab.model.Score(); score.title = 'Imported';
            for (let i = 0; i < 2; i++) score.addMasterBar(new alphaTab.model.MasterBar());
            const { appendCreatedLanes } = await import('/guitar-pro-edit.js');
            appendCreatedLanes(alphaTab, score, [{ name: 'G', customTuning: 'E4 B3 G3 D3 A2 E2', gmProgram: 30,
                notes: [{ start: 0, end: .5, pitch: 64, pos: { string: 0, fret: 0, scope: 'local' } }] }], [0, 2, 4]);
            window.__gp = [...new alphaTab.exporter.Gp7Exporter().export(score, new alphaTab.Settings())];
            window.__lanes = S.state.editLanes.length;
        }""")
        page.locator("#gpImportFile").set_input_files(
            {"name": "import.gp", "mimeType": "application/octet-stream", "buffer": bytes(page.evaluate("window.__gp"))})
        page.click("#gpImportConfirm")
        page.wait_for_function("async () => (await import('/store.js')).S.state.editLanes.length === window.__lanes + 1")
        expect(page.locator("#gpImportBackdrop")).to_be_hidden()
        expect(page.locator("#projTabName")).to_contain_text("(newer version)")
        expect(page.locator("#projDirtyDot")).to_be_visible()
        self.assertEqual(writes, [], "an import does not overwrite a newer project")
        page.locator("#stage").click()

        page.keyboard.press("Control+s")
        expect(page.locator("#actionConfirmTitle")).to_have_text("Save a project from a newer version?")
        page.click("#actionConfirmCancel")
        page.wait_for_timeout(300)
        self.assertEqual(writes, [], "nothing is written until the user agrees")
        expect(page.locator("#projDirtyDot")).to_be_visible()
        page.locator("#stage").click()

        page.keyboard.press("Control+s")
        with page.expect_response(lambda response: "overwrite=true" in response.url) as saved:
            page.click("#actionConfirmAccept")
        self.assertEqual(saved.value.status, 200)
        expect(page.locator("#projTabName")).not_to_contain_text("(newer version)")
        expect(page.locator("#projDirtyDot")).to_be_hidden()
        page.keyboard.press("Control+s")   # it is this version's project now: no second warning
        expect(page.locator("#actionConfirmBackdrop")).to_be_hidden()
        page.wait_for_timeout(300)
        self.assertEqual(len(writes), 2)

    @unittest.skipIf(ELECTRON_SHELL, "stands in for the window's folder pickers")
    def test_folder_settings_move_the_projects_and_show_the_export_folder(self):
        page = self.page
        target = self.data / "moved projects"
        self.addCleanup(shutil.rmtree, target, ignore_errors=True)
        self.addCleanup(lambda: page.request.post(self.url + "api/folders", data={"projects": None, "move": True}))
        page.add_init_script(f"""(() => {{ let exports = 'C:/Users/me/Downloads';
            window.desktop = {{
                choose_folder: async () => {json.dumps(str(target))},
                export_folder: async (action) => {{
                    if (action === 'choose') exports = 'C:/My exports'; return exports; }},
                app_update: () => Promise.resolve({{ state: 'idle' }}), quit: () => {{}},
            }}; }})()""")
        page.reload()
        self.open_reference_project()
        self.open_settings("general")
        page.fill("#setRsAuthor", "Charter")
        self.apply_settings_and_close()
        page.keyboard.press("Control+e")
        expect(page.locator("#rsAuthor")).to_have_value("Charter")
        page.click("#rsExportClose")
        self.open_settings("general")
        expect(page.locator("#folderProjectsChange")).to_be_disabled()   # a project is open
        page.click("#settingsModalClose")
        page.click("#homeBtn")
        rows = page.locator("#recentList .lib-row")
        expect(rows.first).to_be_visible()
        before = rows.evaluate_all("els => els.map(e => e.dataset.job)")
        page.click("#welcomeSettingsBtn")
        expect(page.locator("#folderProjects")).to_contain_text(".runs")
        page.click("#folderProjectsChange")
        page.get_by_role("button", name="Move", exact=True).click()
        expect(page.locator("#folderProjects")).to_have_text(str(target))
        # The same projects are still listed. Asked of the library, not its first page:
        # a late save by an earlier test may add one and push another to page two.
        listed = {p["job"] for p in page.request.get(self.url + "api/projects").json()}
        self.assertLessEqual(set(before), listed)
        self.assertTrue((target / self.reference_job / "project.json").is_file())

        expect(page.locator("#folderExports")).to_have_text("C:/Users/me/Downloads")
        page.click("#folderExportsChange")
        expect(page.locator("#folderExports")).to_have_text("C:/My exports")
        page.screenshot(path=".runs/folder-settings.png")

    def test_playback_started_inside_a_note_is_audible_and_resumes_after_seek(self):
        self.open_reference_project()
        page = self.page
        page.evaluate("""async () => {
            const {S,setSelection} = await import('/store.js');
            const {warmSynths,seekPlayback} = await import('/playback.js');
            const lane = S.state.editLanes[0];
            lane.refBoxes = {}; lane.muted = false; lane.volume = 1;
            lane.notes = [{id:'sustain_c',start:.5,end:6,pitch:60},
                {id:'sustain_e',start:.5,end:6,pitch:64}];
            S.voicingRevision++; S.detectRegion = null; setSelection(new Set());
            warmSynths(); await Tone.loaded();
            const synth = lane._synth, attack = synth.triggerAttack;
            window.__midNoteAttacks = [];
            synth.triggerAttack = function(...args) {
                window.__midNoteAttacks.push(args[0]); return attack.apply(this,args);
            };
            window.__midNoteAnalyser = new Tone.Analyser('waveform',512).toDestination();
            synth.connect(window.__midNoteAnalyser);
            seekPlayback(2); document.activeElement.blur();
        }""")
        page.locator('#play').click()
        page.wait_for_function("""() => window.__midNoteAttacks.length >= 2 &&
            window.__midNoteAnalyser.getValue().some(value => Math.abs(value) > .0001)""", timeout=3000)
        self.assertEqual(page.evaluate('window.__midNoteAttacks'), ['C4','E4'])
        page.wait_for_timeout(150)
        self.assertEqual(page.evaluate('window.__midNoteAttacks.length'), 2, 'held notes are not reattacked by each tick')
        page.evaluate("async () => (await import('/playback.js')).seekPlayback(3)")
        page.wait_for_function('window.__midNoteAttacks.length >= 4')
        self.assertEqual(page.evaluate('window.__midNoteAttacks.slice(-2)'), ['C4','E4'])
        page.locator('#play').click()
        before_resume = page.evaluate('window.__midNoteAttacks.length')
        page.locator('#play').click()
        page.wait_for_function('before => window.__midNoteAttacks.length >= before+2', arg=before_resume)
        self.assertEqual(page.evaluate('window.__midNoteAttacks.slice(-2)'), ['C4','E4'])
        page.locator('#play').click()

    def test_note_keys_split_move_set_effects_and_slice(self):
        self.open_reference_project()
        page = self.page
        page.wait_for_function("async () => !!(await import('/store.js')).S.spectPixels")
        step = page.evaluate("""async () => {
            const {S,setSelection} = await import('/store.js');
            const {snap, gridAt, displayGridStep} = await import('/grid-read.js');
            const lane = S.state.editLanes[0], start = snap(2), step = displayGridStep(gridAt(start));
            lane.refBoxes = {};
            lane.notes = [{id: 'k1', start, end: start + 8 * step, pitch: 55}];
            setSelection(new Set(lane.notes));
            document.activeElement.blur();
            return step;
        }""")
        notes = lambda: page.evaluate("async () => (await import('/store.js')).S.state.editLanes[0].notes")
        first = lambda: notes()[0]
        original = first()
        page.keyboard.press('k')
        expect(page.get_by_role('spinbutton', name='Parts')).to_be_focused()
        page.keyboard.type('4')
        page.keyboard.press('Enter')
        page.wait_for_function("async () => (await import('/store.js')).S.state.editLanes[0].notes.length === 4")
        page.evaluate('document.activeElement.blur()')
        page.keyboard.press('j')
        self.assertEqual(len(notes()), 1)
        self.assertAlmostEqual(first()['end'], original['end'])
        page.keyboard.press('w')
        self.assertAlmostEqual(first()['end'], original['end'] + step)
        page.keyboard.press('q')
        self.assertAlmostEqual(first()['end'], original['end'])
        page.keyboard.press('Control+Shift+ArrowRight')
        self.assertAlmostEqual(first()['start'], original['start'] + step)
        page.keyboard.press('Control+Shift+ArrowLeft')
        self.assertAlmostEqual(first()['start'], original['start'])
        page.keyboard.press('Control+Shift+ArrowUp')
        self.assertEqual(first()['pitch'], 56)
        page.keyboard.press('Control+Shift+ArrowDown')
        for key, field, value in [('b', 'bend', 'full'), ('b', 'bend', None), ('d', 'slide', 'shift'),
                                  ('d', 'slide', 'legato'), ('d', 'slide', None), ('n', 'harmonic', 'natural'),
                                  ('b', 'bend', None), ('e', 'harmonic', 'pinch'), ('e', 'harmonic', None),
                                  ('s', 'slap', 'slap'), ('p', 'slap', 'pop'), ('t', 'slap', 'tap'), ('t', 'slap', None)]:
            page.keyboard.press(key)
            self.assertEqual(first().get(field), value, key)
        page.keyboard.press('g')
        page.keyboard.press('m')
        self.assertTrue(first()['fx']['ghost'] and first()['fx']['palmMute'])
        page.keyboard.press('Tab')
        split = page.locator('.ctxmenu-item', has_text='Split')
        expect(split.locator('.ctxmenu-key')).to_have_attribute('data-key', 'K')
        page.keyboard.press('Escape')
        page.evaluate('document.activeElement.blur()')
        page.keyboard.press('Control+d')
        page.wait_for_function("async () => (await import('/store.js')).S.state.editLanes[0].notes.length === 2")
        self.assertAlmostEqual(notes()[1]['start'], original['end'])
        self.assertEqual(page.evaluate("async () => (await import('/store.js')).S.clipboard.length"), 0)
        muted = lambda: page.evaluate("async () => !!(await import('/store.js')).S.state.editLanes[0].muted")
        page.keyboard.press('Alt+m')
        self.assertTrue(muted())
        now = lambda: page.evaluate("async () => (await import('/playback.js')).playbackTime()")
        page.keyboard.press('End')
        self.assertGreater(now(), original['end'] + 1)
        page.keyboard.press('Home')
        self.assertAlmostEqual(now(), 0, places=2)
        sections = lambda: page.evaluate("async () => (await import('/store.js')).S.state.sectionMarkers.length")
        before = sections()
        page.keyboard.press('Shift+S')
        self.assertEqual(sections(), before + 1)
        page.keyboard.press('Escape')
        page.evaluate('document.activeElement.blur()')
        # Shift+K held and dragged across the first note cuts it, Shift and all.
        x, y = page.evaluate("""async () => {
            const {S,setSelection} = await import('/store.js');
            const {xOf, yOf} = await import('/geometry.js');
            const {scroll, stage} = await import('/dom.js');
            const note = S.state.editLanes[0].notes[0];
            setSelection(new Set());
            scroll.scrollLeft = 0;
            scroll.scrollTop = yOf(note.pitch) - scroll.clientHeight / 2;
            await new Promise(done => requestAnimationFrame(() => requestAnimationFrame(done)));
            const box = stage.getBoundingClientRect();
            return [box.left + xOf((note.start + note.end) / 2) - scroll.scrollLeft,
                    box.top + yOf(note.pitch) - scroll.scrollTop + S.state.rowH / 2];
        }""")
        page.keyboard.down('Shift')
        page.keyboard.down('K')
        page.mouse.move(x, y - 30)
        page.mouse.down()
        page.mouse.move(x, y + 30, steps=4)
        page.mouse.up()
        page.keyboard.up('K')
        page.keyboard.up('Shift')
        self.assertEqual(len(notes()), 3)

    def test_detect_adds_only_new_attacks(self):
        self.open_reference_project()
        page = self.page
        page.route('**/api/detect', lambda route: route.fulfill(json={
            'notes':[{'start':2,'end':2.5,'pitch':60}, {'start':3,'end':3.5,'pitch':64},
                     {'start':3,'end':3.5,'pitch':64}]}))
        page.evaluate("""async () => {
            const { S } = await import('/store.js');
            S.state.editLanes[0].notes = [{id:'existing',start:2,end:3,pitch:60}];
            const select = document.querySelector('#detectModel');
            select.innerHTML = '<option value="mock">Test detector</option>';
            select.dispatchEvent(new Event('change'));
            (await import('/detect.js')).openDetectPanel(400,200);
        }""")
        page.click('#detectBtn')
        page.click('#confirmAppend')
        expect(page.locator('#detectStatus')).to_contain_text('+1 note')
        notes = page.evaluate("async () => (await import('/store.js')).S.state.editLanes[0].notes")
        self.assertEqual([(n['pitch'],n['start'],n['end']) for n in notes], [(60,2,3),(64,3,3.5)])
        page.keyboard.press('Control+z')
        self.assertEqual(page.evaluate("async () => (await import('/store.js')).S.state.editLanes[0].notes.length"), 1)

    def test_frontend_startup_failures_reach_terminal(self):
        page = self.page
        cases = [
            ('throw new Error("injected startup failure");', 'exception', 'injected startup failure'),
            ('const broken = ;', 'exception', 'Unexpected token'),
            ('import "./missing-diagnostic-module.js";', 'script-load', 'Cannot load the script'),
        ]
        for source, kind, message in cases:
            with self.subTest(kind=kind, message=message):
                page.route('**/main.js', lambda route: route.fulfill(
                    content_type='text/javascript', body=source))
                with page.expect_response(lambda r: r.url.endswith('/api/frontend-error')) as report:
                    page.reload()
                self.assertEqual(report.value.status, 204)
                payload = report.value.request.post_data_json
                self.assertEqual(payload['phase'], 'startup')
                self.assertEqual(payload['kind'], kind)
                self.assertIn(message, payload['message'])
                terminal = (self.data / 'server.log').read_text(encoding='utf-8')
                self.assertIn(f'[frontend:startup:{kind}]', terminal)
                self.assertIn(message, terminal)
                # These failures are intentional. Unexpected errors still fail.
                self.assertTrue(self.faults)
                self.assertTrue(all(message in fault or '404' in fault for fault in self.faults), self.faults)
                self.faults.clear()
                page.unroute('**/main.js')

    def test_frontend_runtime_failures_reach_terminal(self):
        page = self.page
        for kind, code, message in [
            ('exception', 'setTimeout(() => { throw new Error("injected click failure"); }, 0)', 'injected click failure'),
            ('rejection', 'void Promise.reject(new Error("injected async failure"))', 'injected async failure'),
            ('console', 'console.error("injected console failure", new Error("diagnostic stack"))', 'injected console failure'),
        ]:
            with self.subTest(kind=kind):
                with page.expect_response(lambda r: r.url.endswith('/api/frontend-error')) as report:
                    page.evaluate('() => { ' + code + '; }')
                self.assertEqual(report.value.status, 204)
                payload = report.value.request.post_data_json
                self.assertEqual(payload['phase'], 'runtime')
                self.assertEqual(payload['kind'], kind)
                self.assertIn(message, payload['message'])
                terminal = (self.data / 'server.log').read_text(encoding='utf-8')
                self.assertIn(f'[frontend:runtime:{kind}]', terminal)
                self.assertIn(message, terminal)
                self.assertIn('at ', payload['message'])
                self.assertTrue(self.faults)
                self.assertTrue(all(message in fault for fault in self.faults), self.faults)
                self.faults.clear()

    def open_guitar_pro_project(self):
        page = self.page
        with page.expect_file_chooser() as chooser:
            page.click("#welcomeGp")
        chooser.value.set_files(self.data / "song.gp5")
        # No project is open, so the file starts one in the New project window: details filled in
        # from the score, its tracks on the right, Create makes the project and brings them in.
        expect(page.locator("#npGpTracks")).to_contain_text("8")
        expect(page.locator("#go")).to_be_disabled()     # the score alone is not enough
        page.set_input_files("#file", self.audio)
        expect(page.locator("#npPitch")).to_be_visible(timeout=120000)
        if not page.input_value("#npArtist"): page.fill("#npArtist", "E2E Artist")
        page.click("#go")
        expect(page.locator("#lanes")).to_contain_text("8 notes")
        self.loaded()
        expect(page.locator("#tabViewBackdrop")).to_be_hidden()   # an import stays on the editor

    def new_audio_project(self):
        page = self.page
        page.click("#welcomeNew")
        page.set_input_files("#file", self.audio)
        expect(page.locator("#go")).to_be_disabled()     # not while the song is still uploading
        # The pitch block appears once the audio is in (new-project.js), which takes as long
        # as the upload; the details are filled after it, so the song's own tags cannot replace them.
        expect(page.locator("#npPitch")).to_be_visible(timeout=120000)
        page.fill("#npSongTitle", "E2E Audio")
        page.fill("#npArtist", "E2E Artist")
        page.click("#go", timeout=60000)
        expect(page.locator("#appshell")).to_be_visible()
        expect(page.locator("#lanes")).to_contain_text("0 notes")
        self.loaded()

    def loaded(self):
        """The loading screen is gone. It fades out after the editor is already there,
        and until then it takes the clicks and swallows the keys meant for the editor."""
        expect(self.page.locator(".project-loading-backdrop")).to_have_count(0)

    def file_menu(self, item):
        self.page.click("#fileMenuBtn")
        self.page.click(item)

    def download(self, item, timeout=30000):
        with self.expect_export(timeout) as download:
            self.file_menu(item)
        return Path(download.value.path())

    def home(self):
        self.page.click("#homeBtn")
        expect(self.page.locator("#welcomeNew")).to_be_visible()

    def test_app_loads(self):
        expect(self.page.locator("#welcomeNew")).to_be_visible()
        expect(self.page.locator("#welcomeVersion")).to_contain_text("v")
        self.page.click("#welcomeSettingsBtn")
        expect(self.page.locator("#settingsModalBackdrop")).to_be_visible()

    def test_rocksmith_export_window_opens_with_the_project_in_it(self):
        page = self.page
        self.open_guitar_pro_project()
        self.file_menu("#menuExportRocksmith")
        expect(page.locator("#rocksmithExportModal")).to_be_visible()
        expect(page.locator("#rsTitle")).to_have_value("E2E Song")
        # The stepper beside a number counts it up and down by the field's own step.
        page.click("#rsVersion ~ .stepper-nudge [aria-label=Increase]")
        expect(page.locator("#rsVersion")).to_have_value("1.1")
        # Leading silence is fixed at ten seconds and is not an export choice.
        expect(page.locator("#rsLeadIn")).to_have_count(0)
        row = page.locator(".rs-arr-row")
        expect(row).to_have_count(1)
        expect(row.locator(".rs-arr-on")).to_be_checked()
        expect(row.locator(".rs-arr-notes")).to_have_text("8 notes")
        expect(row.locator(".rs-arr-kind")).to_have_value("lead")
        # Only the arrangement is chosen here: a guitar layer offers no bass, and
        # its tuning and capo are named, not changed.
        expect(row.locator(".rs-arr-kind option[value=bass]")).to_have_count(0)
        expect(row.locator("select")).to_have_count(1)
        expect(row.locator(".rs-arr-setup")).to_have_text("E Standard · No capo")
        # Project details' Pitch section is here while the window is open, and back after.
        expect(page.locator("#rsPitchHost #projPitchTarget")).to_be_visible()
        expect(page.locator("#rsPitchHost #projPitchHeading")).to_be_hidden()
        page.click("#rsExportClose")
        expect(page.locator("#rocksmithExportModal")).to_be_hidden()
        page.evaluate("async () => (await import('/ui.js')).openSettingsModal('project')")
        expect(page.locator("#spProject #projPitchTarget")).to_be_visible()
        expect(page.locator("#spProject #rsPreviewOverview")).to_be_visible()
        # So is its Package, without the two settings of one export.
        expect(page.locator("#spProject #rsVersion")).to_have_value("1")
        expect(page.locator("#spProject #rsAuthor")).to_be_visible()
        expect(page.locator("#rsMac")).to_be_hidden()
        expect(page.locator("#rsPsarcOnly")).to_be_hidden()
        page.keyboard.press("Escape")

    def test_guitar_pro_file_comes_back_out_as_it_went_in(self):
        self.open_guitar_pro_project()
        song = gp.parse(io.BytesIO(self.download("#menuExportTab").read_bytes()))
        played = [(note.string, note.value) for measure in song.tracks[0].measures
                  for voice in measure.voices for beat in voice.beats for note in beat.notes]
        self.assertEqual(played, [(5, fret) for fret in FRETS])

    def test_song_becomes_a_rocksmith_package(self):
        """The whole way: audio in, notes detected, Guitar Pro and Rocksmith files out."""
        page = self.page
        self.new_audio_project()
        page.click("#stage", button="right", position={"x": 300, "y": 80})
        page.get_by_text("Detect notes…").click()
        page.select_option("#detectModel", "basic_pitch")
        page.click("#detectBtn")
        expected = tutorial.PHRASE * tutorial.REPEATS
        expect(page.locator("#lanes")).to_contain_text(re.compile(r"[1-9]\d* notes"), timeout=180000)

        track = gp.parse(io.BytesIO(self.download("#menuExportTab").read_bytes())).tracks[0]
        pitches = [track.strings[note.string - 1].value + note.value for measure in track.measures
                   for voice in measure.voices for beat in voice.beats for note in beat.notes
                   if note.type == gp.NoteType.normal]           # a tie continues the note before it
        self.assertTrue(set(expected).issubset(set(pitches)), "every played note pitch is detected")

        with urllib.request.urlopen(self.url + "api/rocksmith/audio-converter") as response:
            if not json.load(response)["found"]:
                self.skipTest("no audio converter (Wwise) on this machine: the Rocksmith package was not built")
        self.file_menu("#menuExportRocksmith")
        expect(page.locator(".rs-arr-row .rs-arr-notes")).to_have_text(re.compile(r"[1-9]\d* notes"))
        # Detected notes keep their raw timing, off the grid: export waits until that is ignored.
        ignore = page.locator(".rs-arr-row input[aria-label^='Ignore ']")
        ignore.first.wait_for()
        for box in ignore.all():
            box.check()
        page.check("#rsPsarcOnly")
        with self.expect_export(300000) as download:
            page.click("#rsExportGo")
        self.assertEqual(download.value.suggested_filename, "E2E-Artist_E2E-Audio_v1_p.psarc")
        files = read_psarc(Path(download.value.path()).read_bytes())
        kinds = sorted({name.rsplit(".", 1)[-1] for name in files})
        self.assertEqual(kinds, ["appid", "bnk", "dds", "flat", "hsan", "json", "nt", "sng", "version", "wem", "xblock", "xml"])
        self.assertTrue(all(files.values()), "no empty file in the package")
        manifest = json.loads(next(blob for name, blob in files.items() if name.endswith(".json")))
        song = next(iter(manifest["Entries"].values()))["Attributes"]
        self.assertEqual((song["SongName"], song["ArtistName"], song["ArrangementName"]), ("E2E Audio", "E2E Artist", "Lead"))
        self.assertGreaterEqual(song["NotesHard"], len(expected))
        expect(page.locator("#rocksmithExportModal")).to_be_hidden()

        # By default one zip holds the package and DLC Builder's project folder for it.
        self.file_menu("#menuExportRocksmith")
        expect(page.locator("#rsPsarcOnly")).to_be_checked()   # remembered from the export before
        page.uncheck("#rsPsarcOnly")
        with self.expect_export(300000) as download:
            page.click("#rsExportGo")
        self.assertEqual(download.value.suggested_filename, "E2E-Artist_E2E-Audio_v1.zip")
        with zipfile.ZipFile(download.value.path()) as archive:
            names = set(archive.namelist())
            self.assertTrue({"E2E-Artist_E2E-Audio_v1_p.psarc", "cover.dds", "arr_showlights_RS2.xml",
                             "arr_lead_RS2.xml", ".phrase-levels", "E2E-Artist_E2E-Audio.rs2dlc"} <= names, names)
            self.assertEqual(len([n for n in names if n.endswith(".wem")]), 2, "main and preview audio")
            project = json.loads(archive.read("E2E-Artist_E2E-Audio.rs2dlc"))
            lead = ET.fromstring(archive.read("arr_lead_RS2.xml"))
        self.assertEqual(project["Arrangements"][0]["Fields"][0]["XML"], "arr_lead_RS2.xml")
        # Every note is in some level: a phrase with fewer levels keeps its notes below the top one.
        played = {(n.get("time"), n.get("string")) for level in lead.find("levels") for n in level.find("notes")}
        played |= {(c.get("time"), n.get("string")) for level in lead.find("levels")
                   for c in level.find("chords") for n in c.findall("chordNote")}
        layer = int(re.search(r"(\d+) notes", page.locator("#lanes").inner_text())[1])
        self.assertEqual(len(played), layer)
        self.file_menu("#menuExportRocksmith")
        expect(page.locator("#rsPsarcOnly")).not_to_be_checked()
        page.click("#rsExportClose")

    def test_edits_undo_and_survive_saving(self):
        page = self.page
        # The row's summary ("Lead · E Standard · 2 notes"), not the whole row: the
        # volume's level follows it in the row's text with no space between.
        notes = lambda count: expect(page.locator("#lanes .lane-row .count")).to_contain_text(re.compile(rf"\b{count} notes?\b"))
        self.new_audio_project()
        page.dblclick("#stage", position={"x": 300, "y": 300})
        notes(1)
        # A new note is a quarter long, whatever the grid division.
        quarter, length = page.evaluate("""async () => {
            const { S } = await import("./store.js");
            const { gridAt } = await import("./grid-read.js");
            const n = S.state.editLanes.flatMap((l) => l.notes)[0];
            return [60 / gridAt(n.start).bpm, n.end - n.start];
        }""")
        self.assertAlmostEqual(length, quarter, places=6)
        page.dblclick("#stage", position={"x": 500, "y": 400})
        notes(2)
        page.keyboard.press("Control+z")
        notes(1)
        page.keyboard.press("Control+Shift+z")
        notes(2)
        # Shift-drag a box around both notes, then delete what it caught.
        box = page.locator("#stage").bounding_box()
        page.keyboard.down("Shift")
        page.mouse.move(box["x"] + 200, box["y"] + 200)
        page.mouse.down()
        page.mouse.move(box["x"] + 700, box["y"] + 500, steps=8)
        page.mouse.up()
        page.keyboard.up("Shift")
        page.keyboard.press("Delete")
        notes(0)
        page.keyboard.press("Control+z")
        notes(2)
        page.keyboard.press("Control+s")
        self.home()
        page.locator("#recentList .lib-row").filter(has_text="E2E Audio").first.dblclick()
        expect(page.locator("#appshell")).to_be_visible()
        notes(2)

    def test_project_restore_migrates_sections_and_repairs_ids_without_audio(self):
        self.open_reference_project()
        got = self.page.evaluate('''async () => {
            const {S} = await import('/store.js');
            const {applyProject, saveToServer} = await import('/project.js');
            const data = await (await fetch(`/api/projects/${S.state.job}`)).json();
            const pitches = data.editLanes.flatMap(lane => lane.notes.map(n => [n.start, n.end, n.pitch]));
            const count = data.editLanes.flatMap(lane => lane.notes).length;
            data.stems = [];
            data.sectionMarkers = [];
            for (const lane of data.editLanes) {
                lane.active = false;
                lane.sectionMarkers = [
                    {id:'old-verse-a', t:1, text:'Verse', sectionType:'verse'},
                    {id:'old-verse-b', t:1, text:'Verse', sectionType:'verse'}];
            }
            data.editLanes[0].notes[1].id = data.editLanes[0].notes[0].id;
            await applyProject(data);
            await saveToServer();
            const restored = await (await fetch(`/api/projects/${S.state.job}`)).json();
            const notes = restored.editLanes.flatMap(lane => lane.notes);
            return {count, restoredCount:notes.length, uniqueIds:new Set(notes.map(n => n.id)).size,
                pitches, restoredPitches:notes.map(n => [n.start, n.end, n.pitch]),
                verses:restored.sectionMarkers.filter(m => m.text === 'Verse' && m.t === 1).length,
                active:restored.editLanes.filter(lane => lane.active).map(lane => lane.id),
                firstLane:restored.editLanes[0].id, stems:S.state.stems.length,
                warnings:document.getElementById('warnings').textContent};
        }''')
        self.assertGreater(got['count'], 1)
        self.assertEqual(got['restoredCount'], got['count'])
        self.assertEqual(got['uniqueIds'], got['count'])
        self.assertEqual(got['restoredPitches'], got['pitches'])
        self.assertEqual(got['verses'], 1)
        self.assertEqual(got['active'], [got['firstLane']])
        self.assertEqual(got['stems'], 0)
        self.assertIn('Repaired 1 duplicate id', got['warnings'])

    def test_project_is_renamed_then_deleted_from_the_library(self):
        page = self.page
        self.open_guitar_pro_project()
        self.file_menu("#menuProjectSettings")
        page.fill("#projTitle", "Gone Soon")
        page.fill("#projArtist", "Nobody")
        self.apply_settings_and_close()
        expect(page.locator("#projTabName")).to_contain_text("Gone Soon")
        page.keyboard.press("Control+s")
        self.home()
        card = page.locator("#recentList .lib-row").filter(has_text="Gone Soon")
        expect(card).to_have_count(1)
        if card.get_attribute("aria-selected") != "true":   # the newest project starts selected; a second click closes it
            card.click()
        page.click("#libDelete")
        page.click("#actionConfirmAccept")
        expect(card).to_have_count(0)
        page.reload()
        expect(page.locator("#welcomeNew")).to_be_visible()
        expect(card).to_have_count(0)

    def test_chart_file_reopens_as_the_same_project(self):
        page = self.page
        self.open_guitar_pro_project()
        chart = self.data / "exported.chart"
        chart.write_bytes(self.download("#saveAs").read_bytes())
        self.home()
        # Dropped on the home screen; the question can leave it unopened in the library.
        drop = """([name, bytes]) => { const data = new DataTransfer();
            data.items.add(new File([new Uint8Array(bytes)], name));
            document.querySelector('#welcome').dispatchEvent(
                new DragEvent('drop', { dataTransfer: data, bubbles: true, cancelable: true })); }"""
        dropped = [chart.name, list(chart.read_bytes())]
        page.evaluate(drop, dropped)
        expect(page.locator("#actionConfirmTitle")).to_have_text("Open the project?")
        page.click("#actionConfirmDiscard")   # "Not now"
        expect(page.locator("#actionConfirmBackdrop")).to_be_hidden()
        expect(page.locator("#welcome")).to_be_visible()
        with page.expect_file_chooser() as chooser:
            page.click("#welcomeOpen")
        chooser.value.set_files(chart)
        page.click("#actionConfirmAccept")
        expect(page.locator("#appshell")).to_be_visible()
        expect(page.locator("#lanes")).to_contain_text("8 notes")

    def test_modern_guitar_pro_export_can_be_opened_again(self):
        page = self.page
        self.open_guitar_pro_project()
        modern = self.data / "exported.gp"
        modern.write_bytes(self.download("#menuExportModernGp").read_bytes())
        self.home()
        with page.expect_file_chooser() as chooser:
            page.click("#welcomeGp")
        chooser.value.set_files(modern)
        expect(page.locator("#npGpTracks")).to_contain_text("8")

if __name__ == "__main__":
    unittest.main()
