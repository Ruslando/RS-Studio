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
    def test_hand_anchor_changes_edit_drag_delete_undo_and_reopen(self):
        self.open_reference_project()
        page = self.page
        page.evaluate('''async () => {
            const {S} = await import('/store.js'), lane = S.state.editLanes[0];
            lane.instrument = 'electric'; lane.tuning = 'guitar6'; lane.capo = 0;
            lane.transpositionPitch = 0; lane.refBoxes = {}; lane.repeatGroups = [];
            lane.notes = [5,5,7].map((fret,i) => ({id:`anchor-note-${i}`, pitch:64+fret,
                start:[2.13,3.77,5.49][i], end:[2.6,4.2,6][i], pos:{string:0,fret}}));
            lane.handHolds = lane.notes.map((n,i) => ({id:`anchor-${i}`,t:n.start,fret:[3,3,5][i]}));
            delete lane.handAnchorVersion;
            S.zoomX = 1; S.pxPerSec = (await import('/constants.js')).PX_PER_SEC;
            (await import('/geometry.js')).layout();
            S.selection = new Set(); S.voicingRevision++;
            await (await import('/lane-fingering.js')).laneFingering(lane);
            (await import('/repaint.js')).draw();
        }''')
        state = '''async () => {
            const {S} = await import('/store.js'), lane = S.state.editLanes[0];
            const found = await (await import('/lane-fingering.js')).laneFingering(lane);
            return {anchors:lane.handHolds.map(h=>[h.t,h.fret]),version:lane.handAnchorVersion,
                seats:lane.notes.map(n=>found.seats.get(n)),
                positions:lane.notes.map(n=>[n.pitch,n.pos.string,n.pos.fret]),undo:S.undoStack.length};
        }'''

        def flag_point(t):
            return page.evaluate('''async t => {
                const {scroll,stage} = await import('/dom.js');
                const {xOf} = await import('/geometry.js');
                const {railBand} = await import('/marker-rails.js');
                scroll.scrollLeft = 0;
                await new Promise(requestAnimationFrame); await new Promise(requestAnimationFrame);
                const r = stage.getBoundingClientRect();
                return {x:r.left+xOf(t)-scroll.scrollLeft+5,y:r.top+railBand('hand-anchor').y+10};
            }''', t)

        initial = page.evaluate(state)
        self.assertEqual(initial['anchors'], [[2.13,3],[5.49,5]])
        first = flag_point(2.13)
        page.mouse.click(first['x'],first['y'])
        expect(page.get_by_role('button',name='Delete hand position',exact=True)).to_be_disabled()
        page.get_by_role('button',name='Initial hand position',exact=True).hover()
        page.locator('.ctxmenu-child').get_by_role('button',name='4',exact=True).click()
        changed = page.evaluate(state)
        self.assertEqual(changed['seats'],[4,4,5])
        self.assertEqual(changed['positions'],initial['positions'])

        source, target = flag_point(5.49), flag_point(3.77)
        page.mouse.move(source['x'],source['y']); page.mouse.down()
        page.mouse.move(target['x']+2,target['y'],steps=8); page.mouse.up()
        moved = page.evaluate(state)
        self.assertEqual(moved['anchors'],[[2.13,4],[3.77,5]])
        self.assertEqual(moved['undo'],changed['undo']+1,'one drag is one undo step')
        page.evaluate("async () => (await import('/edit.js')).undo()")
        self.assertEqual(page.evaluate(state)['seats'],[4,4,5])
        page.evaluate("async () => (await import('/edit.js')).redo()")
        self.assertEqual(page.evaluate(state)['seats'],[4,5,5])

        source, target = flag_point(3.77), flag_point(5.49)
        page.mouse.move(source['x'],source['y']); page.mouse.down()
        page.mouse.move(target['x'],target['y'],steps=5)
        page.keyboard.press('Escape'); page.mouse.up()
        self.assertEqual(page.evaluate(state)['anchors'],moved['anchors'],'Escape cancels the draft')
        source = flag_point(3.77)
        page.mouse.click(source['x'],source['y'])
        page.get_by_role('button',name='Delete hand position',exact=True).click()
        self.assertEqual(page.evaluate(state)['seats'],[4,4,4])
        self.assertEqual(page.evaluate("async () => (await import('/marker-rails.js')).markerSelection().size"),0)
        page.evaluate("async () => (await import('/edit.js')).undo()")

        source = flag_point(3.77)
        page.keyboard.down('Control'); page.mouse.click(source['x'],source['y']); page.keyboard.up('Control')
        page.keyboard.press('Delete')
        self.assertEqual(page.evaluate(state)['seats'],[4,4,4], 'selected flags support Delete')
        page.evaluate("async () => (await import('/edit.js')).undo()")
        protected = page.evaluate(state)
        first = flag_point(2.13)
        page.keyboard.down('Control'); page.mouse.click(first['x'],first['y']); page.keyboard.up('Control')
        page.keyboard.press('Delete')
        self.assertEqual(page.evaluate(state)['anchors'],protected['anchors'])
        self.assertEqual(page.evaluate(state)['undo'],protected['undo'], 'deleting the initial value has no effect')

        exported = page.evaluate('''async () => {
            const lane = (await import('/store.js')).S.state.editLanes[0];
            const spec = await (await import('/tablature.js')).buildSpecForLanesAsync([lane]);
            return {hands:spec.tracks[0].notes.map(n=>n.hand),version:spec.tracks[0].handAnchorVersion};
        }''')
        self.assertEqual(exported,{'hands':[4,5,5],'version':1})
        before = page.evaluate(state)
        hidden = page.evaluate('''async () => {
            const project = await import('/project.js'), {S} = await import('/store.js');
            const lane = {...S.state.editLanes[0], id:'unseen-hand-lane', active:false, visible:false,
                notes:[{id:'unseen-hand-note',start:7,end:8,pitch:69,pos:{string:0,fret:5}}],
                handAnchorVersion:1,handHolds:[],refBoxes:{},repeatGroups:[]};
            S.state.editLanes.push(lane);
            if (S.state.lanes !== S.state.editLanes) S.state.lanes.push(lane);
            const job = S.state.job;
            await project.saveToServer();
            const saved = structuredClone(lane.handHolds);
            project.markSaved(); await project.closeProject();
            await project.loadCached(job);
            return {saved,reopened:S.state.editLanes.find(l=>l.id==='unseen-hand-lane').handHolds};
        }''')
        self.assertEqual(len(hidden['saved']),1,'saving initializes notes in an unseen, previously empty lane')
        self.assertEqual(hidden['saved'][0]['t'],7)
        self.assertEqual(hidden['reopened'],hidden['saved'])
        after = page.evaluate(state)
        self.assertEqual(after['version'],1)
        for key in ('anchors','seats','positions'):
            self.assertEqual(after[key],before[key],key)

    def open_repeat_project(self):
        self.open_reference_project()
        page = self.page
        page.evaluate('''async () => {
            const {S} = await import('/store.js');
            const lane = S.state.editLanes.find(lane => lane.active) || S.state.editLanes[0];
            lane.notes = [0, 4, 8].flatMap(start => [40,43,45,47,45,43,40,38].map((pitch,i) => ({
                id:`repeat-${start}-${i}`, start:start+i*.5, end:start+i*.5+.4,
                pitch, pos:{string:5,fret:pitch-35}
            })));
            lane.repeatGroups = []; S.voicingRevision++;
            (await import('/repeats.js')).runFindRepeats(lane);
        }''')
        expect(page.locator('#repeatNavigator')).to_be_visible()
        expect(page.locator('#repeatNavigator')).to_have_attribute('aria-busy', 'false')
        expect(page.locator('#splitPane')).to_be_visible()

    def test_repeat_comparison_restores_after_project_reopen(self):
        self.open_repeat_project()
        page = self.page
        page.click('#repeatNext')
        before = page.evaluate('''async () => {
            const state = (await import('/split-view.js')).savedSplitView();
            await (await import('/project.js')).saveToServer();
            (await import('/project.js')).markSaved();
            return state;
        }''')
        page.evaluate('''async () => { await (await import('/project.js')).closeProject(); }''')
        page.evaluate('''async job => { await (await import('/project.js')).loadCached(job); }''', self.reference_job)
        expect(page.locator('#repeatNavigator')).to_be_visible()
        expect(page.locator('#splitPane')).to_be_visible()
        after = page.evaluate("async () => (await import('/split-view.js')).savedSplitView()")
        self.assertEqual(after['review']['group'], before['review']['group'])
        self.assertEqual(after['review']['copyKey'], before['review']['copyKey'])
        self.assertEqual(after['review']['other']['copyKey'], before['review']['other']['copyKey'])
        self.assertAlmostEqual(after['live']['time'], before['live']['time'], places=3)
        # With no local view preferences, the saved project carries the mode too.
        page.evaluate('''async job => {
            await (await import('/project.js')).closeProject();
            localStorage.removeItem(`cw.split.${job}`);
            localStorage.removeItem(`cw.view.${job}`);
            await (await import('/project.js')).loadCached(job);
        }''', self.reference_job)
        expect(page.locator('#repeatNavigator')).to_be_visible()
        portable = page.evaluate("async () => (await import('/split-view.js')).savedSplitView()")
        self.assertEqual(portable['review']['copyKey'], before['review']['copyKey'])
        self.assertEqual(portable['review']['other']['copyKey'], before['review']['other']['copyKey'])
        self.assertAlmostEqual(portable['live']['time'], before['live']['time'], places=3)
        # Closing the comparison is itself remembered, even with the split left open.
        page.click('#repeatClose')
        page.evaluate('''async () => { await (await import('/project.js')).closeProject(); }''')
        page.evaluate('''async job => { await (await import('/project.js')).loadCached(job); }''', self.reference_job)
        expect(page.locator('#repeatNavigator')).to_be_hidden()

    def open_split_settings(self):
        """The split view settings are a tab of the floating spectrogram controls."""
        self.page.evaluate('''async () => {
            if (document.getElementById('stagePaneSplit').hidden)
                (await import('/spectrogram-dock.js')).toggleStageTab('split');
        }''')

    def test_unmatched_passage_moves_into_a_group_from_its_box_menu(self):
        self.open_repeat_project()
        page = self.page
        # A fourth, different passage with no counterpart: listed under Unmatched.
        page.evaluate('''async () => {
            const {S} = await import('/store.js');
            const lane = S.state.editLanes.find(lane => lane.active) || S.state.editLanes[0];
            lane.notes.push(...[50,53,52,55,50].map((pitch,i) => ({ id:`odd-${i}`, start:13+i*.5, end:13+i*.5+.4,
                pitch, pos:{string:5,fret:pitch-35} })));
            lane.notes = [...lane.notes];
            S.voicingRevision++;
            (await import('/repeats.js')).runFindRepeats(lane);
        }''')
        expect(page.locator('#repeatNavigator')).to_have_attribute('aria-busy', 'false')
        unmatched = page.locator('#repeatGroup optgroup[label="Unmatched"] option')
        expect(unmatched).to_have_count(1)
        page.select_option('#repeatGroup', unmatched.first.get_attribute('value'))
        page.wait_for_timeout(1500)   # the view still glides, and any scroll closes a floating menu   # the view scrolls to the passage
        spot = page.evaluate('''async () => {
            const {stage} = await import('/dom.js'), {xOf, yOf} = await import('/geometry.js'), {scroll} = await import('/dom.js');
            const {S} = await import('/store.js');
            const n = S.state.editLanes.flatMap(l => l.notes).find(n => n.id === 'odd-0'), r = stage.getBoundingClientRect();
            return [r.left + xOf(n.start) - 6 - scroll.scrollLeft, r.top + yOf(n.pitch) + S.state.rowH / 2 - scroll.scrollTop];
        }''')
        page.mouse.click(spot[0], spot[1], button='right')
        page.locator('.ctxmenu-parent', has_text='Move to group').hover()
        page.locator('.ctxmenu-child .ctxmenu-item').first.click()
        expect(page.locator('#repeatGroup optgroup[label="Unmatched"] option')).to_have_count(0)
        expect(page.locator('#repeatInstance option')).to_have_count(4)

    def test_repeat_grouping_mode_switches_and_persists_on_layer(self):
        self.open_repeat_project()
        page = self.page
        mode = page.locator('#repeatMode')
        expect(mode).to_be_visible()
        expect(mode).to_have_value('fine')
        self.assertEqual(page.evaluate("document.getElementById('repeatMode').closest('.rail-center')?.id"), 'splitRailCenter')
        self.assertEqual(page.evaluate("[...document.querySelectorAll('#repeatMode option')].map(o => o.value)"), ['fine', 'balanced', 'whole'])
        page.select_option('#repeatMode', 'balanced')
        expect(page.locator('#repeatNavigator')).to_have_attribute('aria-busy', 'false')
        expect(mode).to_have_value('balanced')
        self.assertEqual(page.evaluate('''async () => {
            const {S} = await import('/store.js');
            const lane = S.state.editLanes.find(l => l.active) || S.state.editLanes[0];
            return lane.repeatMode;
        }'''), 'balanced')
        page.select_option('#repeatMode', 'whole')
        expect(page.locator('#repeatNavigator')).to_have_attribute('aria-busy', 'false')
        expect(mode).to_have_value('whole')
        self.assertEqual(page.evaluate('''async () => {
            const {S} = await import('/store.js');
            const lane = S.state.editLanes.find(l => l.active) || S.state.editLanes[0];
            return lane.repeatMode;
        }'''), 'whole')

    def test_repeat_group_summary_ignore_and_done_tracking(self):
        self.open_repeat_project()
        page = self.page
        # Introduce two differences on instance 2 so issues appear in the group summary and hover card.
        page.evaluate('''async () => {
            const {S} = await import('/store.js');
            const lane = S.state.editLanes.find(l => l.active) || S.state.editLanes[0];
            const second = lane.notes.filter(n => n.id.startsWith('repeat-4-'));
            second[1].fx = { vibrato: true };
            second[2].pitch += 2;
            second[2].pos = { ...second[2].pos, fret: second[2].pos.fret + 2 };   // the same note, two frets up
            S.voicingRevision++;
            (await import('/repaint.js')).draw();
        }''')
        option = page.locator('#repeatGroup option').first
        expect(option).to_contain_text(re.compile('3× · [23] issues'))
        # Fingerings of the changed copy follow once the voicer is done and may add a difference of their own.
        page.wait_for_timeout(1500)
        before = int(re.search(r'(\d+) issues?', option.inner_text())[1])
        self.assertGreaterEqual(before, 2)
        left = f'3× · {before - 1} issue' + ('' if before - 1 == 1 else 's')
        page.click('#repeatChangeNext')
        expect(page.locator('#repeatHover')).to_be_visible()
        page.click('#repeatHoverIgnore')
        expect(page.locator('#repeatHover')).to_be_hidden()
        expect(option).to_contain_text(left)
        done = page.locator('#repeatGroupDone')
        expect(done).to_have_attribute('aria-pressed', 'false')
        done.click()
        expect(done).to_have_attribute('aria-pressed', 'true')
        expect(option).to_contain_text('✓')
        expect(option).to_contain_text('Done')
        expect(page.locator('#repeatChangeNavigation')).to_be_hidden()
        done.click()
        expect(done).to_have_attribute('aria-pressed', 'false')
        expect(option).to_contain_text(left)

    def test_find_repeats_button_toggles_and_takes_the_split_with_it(self):
        self.open_repeat_project()
        page = self.page
        button = page.locator('#findRepeatsBtn')
        expect(button).to_have_attribute('aria-pressed', 'true')
        button.click()
        expect(button).to_have_attribute('aria-pressed', 'false')
        expect(page.locator('#repeatNavigator')).to_be_hidden()
        expect(page.locator('#splitPane')).to_be_hidden()
        button.click()
        expect(button).to_have_attribute('aria-pressed', 'true')
        expect(page.locator('#repeatNavigator')).to_have_attribute('aria-busy', 'false')
        expect(page.locator('#splitPane')).to_be_visible()
        # The navigator's own close ends the review but leaves the split open.
        page.click('#repeatClose')
        expect(button).to_have_attribute('aria-pressed', 'false')
        expect(page.locator('#splitPane')).to_be_visible()

    def test_note_arrows_keep_linked_repeat_playhead_visible(self):
        self.open_repeat_project()
        page = self.page
        self.open_split_settings()
        page.select_option('#splitMode', 'link')
        page.check('#splitSyncView')
        page.evaluate('''async () => {
            const {S} = await import('/store.js');
            const {PX_PER_SEC} = await import('/constants.js');
            S.zoomX = 12; S.pxPerSec = PX_PER_SEC * S.zoomX;
            (await import('/geometry.js')).layout();
            (await import('/repaint.js')).draw();
            document.activeElement.blur();
            await new Promise(requestAnimationFrame);
        }''')
        for key in ['ArrowRight', 'ArrowRight', 'ArrowLeft']:
            page.evaluate("document.querySelector('#splitPane .split-scroll').scrollLeft = 0")
            page.keyboard.press(key)
            result = page.evaluate('''async () => {
                await new Promise(requestAnimationFrame);
                await new Promise(requestAnimationFrame);
                const view = (await import('/split-view.js')).savedSplitView();
                const {xOf} = await import('/geometry.js');
                const sc = document.querySelector('#splitPane .split-scroll');
                return {x:xOf(view.other.time), left:sc.scrollLeft, width:sc.clientWidth};
            }''')
            self.assertGreaterEqual(result['x'], result['left'])
            self.assertLessEqual(result['x'], result['left'] + result['width'])

    def test_repeat_instance_contains_navigation_and_stops_at_end(self):
        self.open_repeat_project()
        page = self.page
        self.open_split_settings()
        page.select_option('#splitMode', 'link')
        page.evaluate('document.activeElement.blur()')
        initial = page.evaluate("async () => (await import('/repeats.js')).savedRepeatReview()")
        for _ in range(12):
            page.keyboard.press('ArrowRight')
        state = page.evaluate('''async () => {
            const repeats = await import('/repeats.js'), playback = await import('/playback.js');
            const {S} = await import('/store.js');
            return {review:repeats.savedRepeatReview(), zone:playback.playbackZone(),
                time:playback.playbackTime(), notes:[...S.selection].map(note => note.start)};
        }''')
        self.assertEqual(state['review']['copyKey'], initial['copyKey'])
        self.assertTrue(state['notes'])
        self.assertTrue(all(state['zone']['t0'] <= start < state['zone']['t1'] for start in state['notes']))
        self.assertGreaterEqual(state['time'], state['zone']['t0'])
        self.assertLessEqual(state['time'], state['zone']['t1'])
        # A delayed frame can run past the next instance's start. The chosen
        # instance remains fixed and playback stops at its own exact end.
        page.evaluate('''async () => {
            const playback = await import('/playback.js');
            playback.seekPlayback(playback.playbackZone().t1 - .05);
            await playback.playTransport();
        }''')
        page.wait_for_function("async () => !(await import('/playback.js')).transportPlaying()")
        now = '''async () => {
            const playback = await import('/playback.js'), repeats = await import('/repeats.js');
            return {review:repeats.savedRepeatReview(), time:playback.playbackTime(), zone:playback.playbackZone()};
        }'''
        stopped = page.evaluate(now)
        self.assertEqual(stopped['review']['copyKey'], initial['copyKey'])
        self.assertAlmostEqual(stopped['time'], state['zone']['t1'], places=6)
        self.assertEqual(stopped['zone'], state['zone'])
        # Paused, the playhead may be put anywhere, also past the end: that never
        # chooses another instance (find-repeats.md).
        page.evaluate("async () => { const p = await import('/playback.js'); p.seekPlayback(p.playbackZone().t1 + .02); }")
        parked = page.evaluate(now)
        self.assertAlmostEqual(parked['time'], state['zone']['t1'] + .02, places=6)
        self.assertEqual(parked['review']['copyKey'], initial['copyKey'])
        self.assertEqual(parked['zone'], state['zone'])
        page.click('#repeatNext')
        selected = page.evaluate("async () => (await import('/repeats.js')).savedRepeatReview()")
        self.assertNotEqual(selected['copyKey'], initial['copyKey'], 'the instance control can still choose another instance')

    def test_repeat_navigation_is_visible_and_usable_in_both_panes(self):
        self.open_repeat_project()
        page = self.page
        expect(page.locator('#repeatNavigator')).to_be_visible()
        expect(page.locator('#splitRepeatNavigator')).to_be_visible()
        expect(page.locator('#repeatPosition')).to_have_text('1 / 3')
        expect(page.locator('#splitRepeatPosition')).to_have_text('2 / 3')
        initial = page.evaluate("async () => (await import('/repeats.js')).savedRepeatReview()")
        page.click('#splitRepeatNext')
        expect(page.locator('#repeatPosition')).to_have_text('3 / 3')
        expect(page.locator('#splitRepeatPosition')).to_have_text('1 / 3')
        changed = page.evaluate("async () => (await import('/repeats.js')).savedRepeatReview()")
        self.assertEqual(changed['other']['copyKey'], initial['copyKey'], 'the command leaves the first pane on its own instance')
        # The inactive pane's native picker also chooses for that pane.
        page.select_option('#splitRepeatInstance', label='Instance 2 of 3')
        expect(page.locator('#repeatPosition')).to_have_text('2 / 3')
        expect(page.locator('#splitRepeatPosition')).to_have_text('3 / 3')
        expect(page.locator('#repeatNavigator')).to_be_visible()
        expect(page.locator('#splitRepeatNavigator')).to_be_visible()
        self.open_split_settings()
        page.select_option('#splitLayout', 'rows')
        expect(page.locator('#repeatNavigator')).to_be_visible()
        expect(page.locator('#splitRepeatNavigator')).to_be_visible()
        page.click('#repeatClose')
        expect(page.locator('#repeatNavigator')).to_be_hidden()
        expect(page.locator('#splitRepeatNavigator')).to_be_hidden()

    def test_review_rail_replaces_the_heads_and_settings_are_a_tab(self):
        self.open_repeat_project()
        page = self.page
        def layout():
            return page.evaluate('''async () => {
                await new Promise(requestAnimationFrame);
                await new Promise(requestAnimationFrame);
                const box = id => document.getElementById(id).getBoundingClientRect();
                const cells = ['splitRailZone0', 'splitRailZone1'];
                const navs = ['repeatNavigator', 'splitRepeatNavigator'].map(id => {
                    const nav = document.getElementById(id), b = nav.getBoundingClientRect();
                    return {cell:cells.indexOf(nav.parentElement.id), x:b.x, y:b.y, bottom:b.bottom};
                });
                const stages = [box('viewer'), box('splitPane')];
                const visible = sel => [...document.querySelectorAll(sel)].filter(el => el.checkVisibility()).length;
                return {navs, stageTop:Math.min(...stages.map(s => s.top)),
                    groupCell:document.getElementById('repeatGroup').closest('.rail-center')?.id,
                    audio:visible('#splitSharedStem, #splitSharedLane, .split-head select'),
                    settingsTab:document.getElementById('splitLayout').closest('[role=tabpanel]')?.id,
                    groups:visible('[aria-label="Repeat group"]'), closes:visible('[aria-label="Close compare view"]'),
                    floating:getComputedStyle(document.getElementById('repeatNavigator')).position};
            }''')
        self.open_split_settings()
        for mode in ['columns', 'rows']:
            page.select_option('#splitLayout', mode)
            before = layout()
            self.assertEqual(sorted(nav['cell'] for nav in before['navs']), [0, 1], 'one toolbar on each side of the rail')
            self.assertEqual(before['floating'], 'static', 'the toolbar is fixed in the rail, not docked')
            self.assertEqual(before['groupCell'], 'splitRailCenter', 'what both panes share sits in the middle')
            self.assertEqual(before['audio'], 2, 'one audio and one layer select for both panes')
            self.assertEqual(before['settingsTab'], 'stagePaneSplit', 'the split settings are a tab of the floating controls')
            self.assertEqual(before['groups'], 1, 'the shared group control shows once')
            self.assertEqual(before['closes'], 1)
            self.assertTrue(all(nav['bottom'] <= before['stageTop'] + 1 for nav in before['navs']), 'nothing covers the stages')
            for _ in range(2):
                page.locator('#splitPane .split-ruler').click()
                after = layout()
                # Activating a pane swaps the toolbars, never where each side's sits.
                for old, new in zip(sorted(before['navs'], key=lambda n: n['cell']), sorted(after['navs'], key=lambda n: n['cell'])):
                    self.assertAlmostEqual(new['x'], old['x'], delta=1)
                    self.assertAlmostEqual(new['y'], old['y'], delta=1)
        page.click('#repeatClose')
        expect(page.locator('#splitRail')).to_be_hidden()
        expect(page.locator('#splitHead0')).to_be_visible()
        expect(page.locator('#splitHead1')).to_be_visible()
        expect(page.locator('#stageTabSplit')).to_be_visible()
        page.click('#splitViewToggle')
        expect(page.locator('#stageTabSplit')).to_be_hidden()

    def test_a_second_click_closes_a_dropdown_and_focus_returns(self):
        # Dropdowns open on a completed click (select-pickers.js); with a styled
        # popup the next click on the select must close it again, not reopen it.
        self.open_repeat_project()
        page = self.page
        box = page.locator('#repeatGroup').bounding_box()
        x, y = box['x'] + box['width'] / 2, box['y'] + box['height'] / 2
        states = []
        for _ in range(4):
            page.mouse.click(x, y)
            page.wait_for_timeout(150)
            states.append(page.evaluate("document.querySelector('#repeatGroup').matches(':open')"))
        self.assertEqual(states, [True, False, True, False])
        # Used with the pointer, the dropdown gives focus back, so note traversal keys work.
        self.assertNotEqual(page.evaluate('document.activeElement?.id'), 'repeatGroup', 'closing it releases focus')
        self.open_split_settings()
        box = page.locator('#splitMode').bounding_box()
        page.mouse.click(box['x'] + box['width'] / 2, box['y'] + box['height'] / 2)
        page.locator('#splitMode option[value="link"]').click()
        page.wait_for_timeout(150)
        self.assertEqual(page.locator('#splitMode').input_value(), 'link')
        self.assertNotEqual(page.evaluate('document.activeElement?.tagName'), 'SELECT', 'choosing an option releases focus')
        page.keyboard.press('ArrowRight')
        self.assertTrue(page.evaluate("async () => (await import('/store.js')).S.selection.size > 0"),
                        'the arrow keys traverse notes again')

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

    def time_boxes(self, field_id):
        """The visible minutes and seconds boxes that stand for a marker's time field."""
        wrap = self.page.locator(f"#{field_id}").locator("xpath=following::*[contains(@class,'timefield')][1]")
        return wrap.locator("input").nth(0), wrap.locator("input").nth(1)

    def set_time(self, field_id, seconds):
        minutes, secs = self.time_boxes(field_id)
        minutes.fill(str(int(seconds // 60)))
        secs.fill(f"{seconds % 60:.2f}")
        secs.press("Tab")

    def open_reference_project(self):
        page = self.page
        bundle = self.data / "reference-showcase.chart"
        with zipfile.ZipFile(bundle, "w") as archive:
            archive.write(Path(__file__).resolve().parents[1] / "examples/reference-showcase/project.json", "project.json")
        with page.expect_file_chooser() as chooser:
            page.click("#welcomeOpen")
        chooser.value.set_files(bundle)
        expect(page.locator("#lanes .lane-row")).to_be_visible()
        self.reference_job = page.evaluate("async () => (await import('/store.js')).S.state.job")

    def start_artifact_drag(self, source, at, pitch=None):
        """Use native mouse dragging; synthetic DragEvents bypass drag initiation."""
        page = self.page
        target = page.evaluate("""async ({at, pitch}) => {
            const { xOf, yOf } = await import('/geometry.js');
            const { S } = await import('/store.js');
            const scroll = document.querySelector('#scroll');
            scroll.scrollLeft = xOf(at) - scroll.clientWidth / 2;
            if (pitch != null) scroll.scrollTop = yOf(pitch) - scroll.clientHeight / 2;
            await new Promise(resolve => requestAnimationFrame(resolve));
            const r = document.querySelector('#stage').getBoundingClientRect();
            return { x: r.left + xOf(at) - scroll.scrollLeft,
                y: pitch == null ? r.top + r.height / 2
                    : r.top + yOf(pitch) + S.state.rowH / 2 - scroll.scrollTop };
        }""", {"at": at, "pitch": pitch})
        source.scroll_into_view_if_needed()
        rect = source.bounding_box()
        x, y = rect["x"] + rect["width"] / 2, rect["y"] + rect["height"] / 2
        page.mouse.move(x, y)
        page.mouse.down()
        page.mouse.move(x - 10, y, steps=5)
        page.mouse.move(target["x"], target["y"], steps=15)
        page.mouse.move(target["x"] + 1, target["y"])

    def replace_selected_device(self):
        self.page.locator('#soundChain .sound-chain-card:has([aria-pressed="true"]) .sound-chain-replace').click()

    def pick_sound_gear(self, key):
        if not self.page.locator("#soundGearDialog").is_visible():
            self.replace_selected_device()
        self.page.locator("#soundGearSelect").select_option(key)
        self.page.click("#soundGearApply" if self.page.locator("#soundGearApply").is_visible() else "#soundGearClose")

    def pick_sound_mic(self, mic, position):
        self.page.get_by_role("radiogroup", name="Cabinet microphone").get_by_role("radio", name=mic, exact=True).check()
        self.page.get_by_role("radiogroup", name="Microphone position").get_by_role("radio", name=position, exact=True).check()

    def pick_sound_switch(self, group, option):
        self.page.get_by_role("radiogroup", name=group, exact=True).get_by_role("radio", name=option, exact=True).check()

    def add_sound_effect(self, bank):
        self.page.get_by_role("button", name=f"Add {bank} effects", exact=True).click()
        self.page.click("#soundGearApply")

    def open_settings(self, pane):
        """The gear lists the settings pages; one opens the window on it."""
        self.page.click("#settingsMenuBtn")
        self.page.click(f'[data-open-pane="{pane}"]')
        expect(self.page.locator("#settingsModalBackdrop")).to_be_visible()

    def open_tone_presets(self):
        # The pane is inert while it reads the preset folder; typing before that is lost.
        self.page.click('[data-settings-pane="sounds"]')
        expect(self.page.locator("#soundPresetField")).to_be_enabled()

    def preset_rows(self, panel="#soundPresetPanel", group=None):
        scope = f'{panel} .preset-group[aria-label="{group}"]' if group else panel
        return self.page.locator(f"{scope} .preset-row")

    def expect_preset_count(self, count):
        self.page.click("#soundPresetField")
        expect(self.preset_rows()).to_have_count(count)
        self.page.keyboard.press("Escape")

    def pick_preset(self, wanted):
        """Chooses a preset in the designer's search, by id."""
        self.page.click("#soundPresetField")
        self.page.locator(f'#soundPresetPanel .preset-row[data-id="{wanted}"]').click()

    def preset_id(self):
        return self.page.locator("#soundPresetField").get_attribute("data-id")

    def pick_marker_preset(self, name=None, wanted=None):
        """Chooses a preset for the open tone switch, by shown name or by id."""
        self.page.click("#toneMarkerChange")
        rows = self.preset_rows("#toneMarkerPicker")
        if wanted:
            rows = self.page.locator(f'#toneMarkerPicker .preset-row[data-id="{wanted}"]')
        else:
            rows = rows.filter(has=self.page.locator(".preset-row-title", has_text=re.compile(f"^{re.escape(name)}$")))
        rows.click()
        expect(self.page.locator("#toneMarkerPicker")).to_be_hidden()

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

    def test_model_download_refreshes_pickers_and_displays_supported_modes(self):
        page = self.page
        ready = False

        def separators(route):
            route.fulfill(json=[
                {"id": "demucs", "label": "Demucs", "available": True,
                 "stems": [{"id": "bass", "label": "Bass"}]},
                {"id": "roformer", "label": "BS-RoFormer", "available": ready,
                 "reason": "" if ready else "Not downloaded",
                 "stems": [{"id": "bass", "label": "Bass"}]},
            ])

        page.route("**/api/separators", separators)
        page.route("**/api/version", lambda route: route.fulfill(json={
            "version": "0.5.0rc1", "variant": "CUDA", "cuda_available": False}))
        page.route("**/api/setup", lambda route: route.fulfill(json={"complete": True}))
        page.reload()
        expect(page.locator("#welcomeVersion")).to_have_text("v0.5.0rc1 · CUDA version")
        expect(page.locator("#welcomeVersion")).to_have_attribute("title", re.compile("No CUDA device"))
        self.new_audio_project()
        page.click("#stemTabs .layer-add")
        option = page.locator('.stem-add-menu option[value="roformer"]')
        # Not to_be_disabled: on an option inside a <label> it asks the select.
        expect(option).to_have_js_property("disabled", True)
        expect(option).to_have_text("BS-RoFormer — Not downloaded")
        page.keyboard.press("Escape")

        # Completion while the picker is closed must work even if Settings has
        # stopped polling. No page reload or app restart is involved.
        ready = True
        page.click("#stemTabs .layer-add")
        expect(option).to_have_js_property("disabled", False)
        page.locator('.stem-add-menu select[aria-label="Separation model"]').select_option("roformer")
        page.keyboard.press("Escape")
        ready = False
        page.click("#stemTabs .layer-add")
        expect(option).to_have_js_property("disabled", True)
        page.keyboard.press("Escape")

        # Inventory rendering also publishes changes to existing picker data.
        await_render = """async () => {
            const root = document.createElement('div');
            root.innerHTML = '<div class="model-status"></div><div class="model-list-separation"></div><div class="model-list-detection"></div>';
            document.body.append(root);
            root.id = 'modelTest';
            await (await import('/models.js')).renderModels(root);
        }"""
        page.route("**/api/models", lambda route: route.fulfill(json=[{
            "id": "roformer", "label": "BS-RoFormer", "kind": "Stem separation",
            "state": "ready", "modes": ["cpu", "cuda"], "size": 100,
            "downloadable": True, "files": ["model.ckpt"]}]))
        ready = True
        page.evaluate(await_render)
        expect(page.locator("#modelTest .model-mode")).to_have_text(["CPU", "CUDA"])
        page.wait_for_function("async () => (await import('/separators.js')).separators.find(model => model.id === 'roformer')?.available")
        page.evaluate("document.getElementById('modelTest').remove()")

    def test_the_cuda_tile_installs_pauses_and_restarts_through_the_window(self):
        page = self.page
        page.route("**/api/version", lambda route: route.fulfill(json={"version": "1.0.0", "variant": "CPU",
                                                                      "cuda_available": False, "gpu": None}))
        page.reload()
        page.evaluate("""async () => {
            const states = { install: { state: 'downloading', done: 42e6, total: 100e6, speed: 0 }, pause: { state: 'paused', done: 42e6, total: 100e6 } };
            let now = { state: 'idle', size: 2484.6e6 };
            window.cudaAsked = [];
            window.cwQuitRequested = (then) => then();
            const shell = { cuda: async (action) => { if (action) { window.cudaAsked.push(action); now = states[action]; } return now; },
                            restart: () => window.cudaAsked.push('restart') };
            window.finishCuda = () => { now = { state: 'installed' }; };
            const root = document.createElement('div');
            root.id = 'cudaTest';
            root.style.cssText = 'position:fixed;top:40px;left:0;right:0;z-index:99999';
            root.innerHTML = '<div class="model-status"></div><div class="model-list model-list-components"></div>'
                + '<div class="model-list-separation"></div><div class="model-list-detection"></div>';
            document.body.append(root);
            await (await import('/models.js')).renderModels(root, shell);
        }""")
        tile = page.locator('#cudaTest [data-component="NVIDIA CUDA"]')
        expect(tile).to_contain_text("2484.6 MB")
        tile.get_by_role("button", name="Install NVIDIA CUDA").click()
        expect(tile).to_contain_text("42% · 42.0 / 100.0 MB")
        tile.get_by_role("button", name="Pause NVIDIA CUDA").click()
        tile.get_by_role("button", name="Resume NVIDIA CUDA").click()
        page.evaluate("window.finishCuda()")
        tile.get_by_role("button", name="Restart NVIDIA CUDA").click()
        self.assertEqual(page.evaluate("window.cudaAsked"), ["install", "pause", "install", "restart"])

    @unittest.skipIf(ELECTRON_SHELL, "a browser tab has no title bar; the window has one")
    def test_a_browser_tab_has_no_title_bar(self):
        expect(self.page.locator('#titlebar')).to_be_hidden()
        self.assertEqual(self.page.evaluate("() => document.getElementById('welcome').getBoundingClientRect().top"), 0)

    def stand_in_for_the_window(self):
        """window.desktop as RS Studio's window has it, for its update calls: they are
        recorded in window.desktopCalls, and window.desktopUpdate(state) reports a state
        of the update as the window would. Takes effect on the next load."""
        self.page.add_init_script("""(() => {
            window.desktopCalls = [];
            let listener = () => {};
            window.desktopUpdate = (state) => listener(state);
            window.desktop = {
                app_update: (callback) => { listener = callback; return Promise.resolve({ state: 'idle' }); },
                update_now: () => { window.desktopCalls.push('update_now');
                    return Promise.resolve({ state: 'downloading', stage: 'Downloading', done: 1, total: 4 }); },
                restart: () => window.desktopCalls.push('restart'),
                quit: () => window.desktopCalls.push('quit'),
            };
        })()""")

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
        before = rows.count()
        page.click("#welcomeSettingsBtn")
        expect(page.locator("#folderProjects")).to_contain_text(".runs")
        page.click("#folderProjectsChange")
        page.get_by_role("button", name="Move", exact=True).click()
        expect(page.locator("#folderProjects")).to_have_text(str(target))
        expect(rows).to_have_count(before)
        self.assertTrue((target / self.reference_job / "project.json").is_file())

        expect(page.locator("#folderExports")).to_have_text("C:/Users/me/Downloads")
        page.click("#folderExportsChange")
        expect(page.locator("#folderExports")).to_have_text("C:/My exports")
        page.screenshot(path=".runs/folder-settings.png")

    def test_top_bar_follows_the_playhead_and_opens_what_it_shows(self):
        page = self.page
        self.open_reference_project()
        page.set_viewport_size({"width": 1440, "height": 900})
        for cell, text in (("Bar", "1"), ("Bpm", "120"), ("Sig", "4/4"), ("Grid", "1/8"), ("Section", "–")):
            expect(page.locator(f"#pb{cell} b")).to_have_text(text)
        expect(page.locator("#pbTimeLabel")).to_have_text("00:00.000")
        expect(page.locator("#pbPhrase")).to_be_disabled()   # no phrases yet
        page.evaluate("""async () => {
            const { S } = await import('/store.js');
            S.state.sectionMarkers.unshift({ id: 'verse', t: 8, sectionType: 'verse', text: 'Verse', custom: true });
            const lane = S.state.editLanes[0];
            lane.phraseBoundaries = [{ id: 'riff', t: 8, name: 'riffA' }];
            // A tempo marker inside a bar starts a new one, and bar times left from a score import do not count.
            S.state.tempoMap = [{ t: 5, bpm: 120, tsNum: 4, tsDen: 4, subdiv: 2 }];
            S.state.scoreBars = [{ seconds: 0 }, { seconds: 1 }];
            (await import('/section-markers.js')).sectionMarkersChanged();
        }""")
        page.locator("#pbTimeLabel").dblclick()
        page.fill("#pbTimeInput", "00:09")
        page.keyboard.press("Enter")
        expect(page.locator("#pbTimeLabel")).to_have_text("00:09.000")
        expect(page.locator("#pbBar b")).to_have_text("6")
        expect(page.locator("#pbSection b")).to_have_text("Verse")
        expect(page.locator("#pbPhrase b")).to_have_text("riffA")
        listed = page.locator('.ctxmenu[data-origin="playbar"]')
        page.click("#pbSection")
        expect(listed.locator(".ctxmenu-item")).to_have_count(2)   # Verse, and the project's End
        page.click("#pbSection")
        expect(listed).to_be_hidden()   # pressed again
        page.click("#pbSection")
        page.click("#pbBpm")            # one view at a time
        expect(listed).to_be_hidden()
        expect(page.locator("#markerPop")).to_be_visible()
        page.click("#pbPhrase")
        expect(page.locator("#markerPop")).to_be_hidden()
        expect(listed.locator(".ctxmenu-item")).to_have_text(["riffA00:08"])
        listed.locator(".ctxmenu-item").click()
        expect(page.locator("#pbTimeLabel")).to_have_text("00:08.000")
        expect(listed).to_be_hidden()
        page.click("#pbBpm")
        page.click("#pbBpm")
        expect(page.locator("#markerPop")).to_be_hidden()
        page.click("#pbBpm")
        page.click("#pbSig")            # the other field, not closed
        expect(page.locator("#markerTsNum")).to_be_visible()
        expect(page.locator("#markerBpm")).to_be_hidden()
        page.click("#markerPopClose")
        parts = ("bpm", "ts", "subdiv", "time")
        for cell, only in (("#pbBpm", "bpm"), ("#pbSig", "ts"), ("#pbGrid", "subdiv")):
            page.click(cell)
            for part in parts:
                field = page.locator(f'#markerPop label[data-part="{part}"]').first
                expect(field).to_be_visible() if part == only else expect(field).to_be_hidden()
            page.click("#markerPopClose")
        page.evaluate("async () => (await import('/markers.js')).openFirstMarkerPop()")
        for part in parts:   # the flag itself still opens everything
            expect(page.locator(f'#markerPop label[data-part="{part}"]').first).to_be_visible()
        page.click("#markerPopClose")

        # Loop off plays through a marked range; on, it comes back to its start.
        def play_from_the_start_of_the_range():
            page.evaluate("""async () => {
                (await import('/store.js')).S.detectRegion = { t0: 9, t1: 9.6 };
                (await import('/playback.js')).seekPlayback(9);
            }""")
            page.click("#play")
            page.wait_for_timeout(1500)
            page.click("#play")
            return page.evaluate("async () => (await import('/playback.js')).playbackTime()")

        self.assertLess(play_from_the_start_of_the_range(), 9.7)
        page.click("#loopToggle")
        expect(page.locator("#loopToggle")).to_have_attribute("aria-pressed", "false")
        self.assertGreater(play_from_the_start_of_the_range(), 9.9)

        for width in (1200, 1000, 720):   # narrower windows keep every field
            page.set_viewport_size({"width": width, "height": 700})
            for shown in ("#pbGrid", "#pbSig", "#pbBpm", "#metroToggle", "#artifactsToggle", "#play"):
                expect(page.locator(shown)).to_be_in_viewport(ratio=1)

    def desktop_calls(self):
        return self.page.evaluate("() => window.desktopCalls")

    @unittest.skipIf(ELECTRON_SHELL, "stands in for the window's bridge, which the window has for real")
    def test_update_dialog_checks_both_channels_and_survives_reload(self):
        page = self.page
        page.request.post(self.url + 'api/update/channel', data={'channel': 'stable'})
        self.addCleanup(lambda: page.request.post(self.url + 'api/update/channel', data={'channel': 'stable'}))
        self.stand_in_for_the_window()

        def update_feed(route):
            state = json.loads((self.data / 'update-channel.json').read_text())
            preview = state['channel'] == 'preview'
            route.fulfill(json={'supported': True, 'current': '0.3.0-alpha',
                'latest': '0.5.0-rc.1' if preview else '0.3.0-alpha', 'available': preview,
                'notes': '## Preview\r\n\r\n- **Release** notes, [online](https://example.com)\r\n  and wrapped.\r\n- <b>No HTML</b>',
                'can_install': True})
        page.route('**/api/update', update_feed)
        page.reload()
        page.click('#welcomeUpdateBtn')
        expect(page.locator('#actionConfirmModal')).to_be_visible()
        expect(page.locator('#actionConfirmMsg')).to_have_text('You are up to date.')
        expect(page.locator('#updateDialogChannel')).to_have_value('stable')
        expect(page.locator('#updateDialogChannel option[value="stable"]')).to_have_text('Stable')
        expect(page.locator('#updateDialogChannel')).to_be_enabled()
        shots = Path(__file__).resolve().parents[1] / 'design-shots'
        shots.mkdir(exist_ok=True)
        page.locator('#actionConfirmModal').screenshot(path=str(shots / 'updates-current.png'))
        page.select_option('#updateDialogChannel', 'preview')
        expect(page.locator('#actionConfirmTitle')).to_have_text('RS Studio 0.5.0-rc.1')
        notes = page.locator('#actionConfirmMsg .markdown')
        expect(notes.locator('h3')).to_have_text('Preview')
        expect(notes.locator('li')).to_have_text(['Release notes, online and wrapped.', '<b>No HTML</b>'])
        expect(notes.locator('strong')).to_have_text('Release')
        expect(notes.locator('a')).to_have_attribute('href', 'https://example.com')
        expect(page.locator('#actionConfirmAccept')).to_have_text('Update now')
        page.locator('#actionConfirmModal').screenshot(path=str(shots / 'updates-available.png'))
        self.assertEqual(page.locator('#updateDialogChannel').count(), 1)
        self.assertEqual(page.request.get(self.url + 'api/update/channel').json()['channel'], 'preview')
        self.assertEqual(self.desktop_calls(), [], 'Choosing a channel must not install an update')
        page.keyboard.press('Escape')
        expect(page.locator('#updateDialogChannel')).to_have_count(0)
        page.reload()
        page.click('#welcomeSettingsBtn')
        for pane in ['general', 'trace', 'tunings', 'sounds', 'keys', 'models']:
            page.click(f'[data-settings-pane="{pane}"]')
            self.assertEqual(page.locator('#settingsModal .pane-intro p').count(), 0)
        expect(page.locator('#settingsApply')).to_be_hidden()
        expect(page.locator('[data-settings-pane=acceleration], [data-settings-pane=updates], #spAcceleration, #spUpdates')).to_have_count(0)
        page.click('#settingsModalClose')
        page.click('#welcomeUpdateBtn')
        expect(page.locator('#updateDialogChannel')).to_have_value('preview')
        expect(page.locator('#actionConfirmAccept')).to_have_text('Update now')
        page.select_option('#updateDialogChannel', 'stable')
        expect(page.locator('#actionConfirmMsg')).to_have_text('You are up to date.')
        expect(page.locator('#actionConfirmAccept')).to_have_text('Close')
        page.click('#actionConfirmAccept')
        expect(page.locator('#actionConfirmModal')).to_be_hidden()
        expect(page.locator('#settingsModal')).to_be_hidden()
        self.assertEqual(self.desktop_calls(), [])

    @unittest.skipIf(ELECTRON_SHELL, "stands in for the window's bridge, which the window has for real")
    def test_update_now_follows_the_windows_download_then_restarts(self):
        page = self.page
        self.stand_in_for_the_window()
        page.route('**/api/update', lambda route: route.fulfill(json={
            'supported': True, 'current': '1.0.0', 'latest': '1.1.0',
            'available': True, 'notes': 'Release notes', 'can_install': True}))
        page.reload()
        page.click('#welcomeUpdateBtn')
        expect(page.locator('#actionConfirmAccept')).to_have_text('Update now')
        page.click('#actionConfirmCancel')
        self.assertEqual(self.desktop_calls(), [], 'only after Update now')
        page.click('#welcomeUpdateBtn')
        page.click('#actionConfirmAccept')
        toast = page.locator('.processing-toast')
        expect(toast).to_contain_text('Updating RS Studio')
        expect(toast.locator('.processing-stage')).to_have_text('Downloading · 25%')
        page.evaluate("() => window.desktopUpdate({ state: 'downloading', stage: 'Installing libraries', done: 3, total: 4 })")
        expect(toast.locator('.processing-stage')).to_have_text('Installing libraries · 75%')
        page.evaluate("() => window.desktopUpdate({ state: 'ready', version: '1.1.0' })")
        page.wait_for_function("() => window.desktopCalls.includes('restart')")
        self.assertEqual(self.desktop_calls(), ['update_now', 'restart'], 'nothing unsaved: straight to the restart')

    @unittest.skipIf(ELECTRON_SHELL, "stands in for the window's bridge, which the window has for real")
    def test_a_failed_update_is_reported_and_rs_studio_stays_open(self):
        page = self.page
        self.stand_in_for_the_window()
        page.route('**/api/update', lambda route: route.fulfill(json={
            'supported': True, 'current': '1.0.0', 'latest': '1.1.0',
            'available': True, 'notes': 'Release notes', 'can_install': True}))
        page.reload()
        page.click('#welcomeUpdateBtn')
        page.click('#actionConfirmAccept')
        page.evaluate("() => window.desktopUpdate({ state: 'failed', message: 'Not enough free disk space.' })")
        expect(page.locator('.toast').filter(has_text='Cannot update RS Studio: Not enough free disk space.')).to_be_visible()
        self.assertEqual(self.desktop_calls(), ['update_now'])

    def test_update_dialog_shows_manual_update_for_source_copies(self):
        page = self.page
        page.route('**/api/update', lambda route: route.fulfill(json={
            'supported': False, 'current': '0.3.0-alpha', 'latest': '0.5.0-rc.1',
            'available': True, 'notes': 'Release notes', 'can_install': False}))
        page.click('#welcomeUpdateBtn')
        expect(page.locator('#actionConfirmMsg')).to_contain_text('git pull')
        expect(page.locator('#actionConfirmAccept')).to_have_text('Close')
        expect(page.locator('#updateDialogChannel')).to_be_enabled()
        page.click('#actionConfirmAccept')
        expect(page.locator('#actionConfirmModal')).to_be_hidden()
        page.evaluate("() => { import('/dialog.js').then(m => m.confirmChoice({title:'Other action', message:'Confirm action', confirmLabel:'Proceed'})); }")
        expect(page.locator('#actionConfirmTitle')).to_have_text('Other action')
        expect(page.locator('#actionConfirmMsg')).to_have_text('Confirm action')
        expect(page.locator('#updateDialogChannel')).to_have_count(0)
        expect(page.locator('#actionConfirmAccept')).to_have_text('Proceed')
        expect(page.locator('#actionConfirmAccept')).to_be_enabled()
        page.keyboard.press('Escape')

    def test_theme_choice_follows_the_system_until_one_is_picked(self):
        page = self.page
        light = lambda: page.evaluate("document.documentElement.dataset.theme === 'light'")
        page.click('#welcomeSettingsBtn')
        expect(page.locator('input[name="theme"][value="system"]')).to_be_checked()
        self.assertFalse(light())
        page.emulate_media(color_scheme='light')   # the system switches while the app is open
        page.wait_for_function("document.documentElement.dataset.theme === 'light'")
        shots = Path(__file__).resolve().parents[1] / 'design-shots'
        shots.mkdir(exist_ok=True)
        page.locator('#settingsModal').screenshot(path=str(shots / 'appearance-light.png'))
        page.locator('.preview-choice:has(input[value=dark])').click()
        self.assertFalse(light(), 'a picked theme ignores the system')
        page.locator('#settingsModal').screenshot(path=str(shots / 'appearance-dark.png'))
        page.click('#settingsApply')
        page.click('#settingsModalClose')
        page.reload()
        self.assertFalse(light())
        page.click('#welcomeSettingsBtn')
        page.locator('input[name="theme"][value="dark"]').focus()
        page.keyboard.press('ArrowLeft')   # in the settings window the arrows only move
        page.keyboard.press('Enter')
        expect(page.locator('input[name="theme"][value="system"]')).to_be_checked()
        self.assertTrue(light())
        page.click('#settingsApply')
        page.click('#settingsModalClose')
        page.reload()
        self.assertTrue(light(), 'System is applied before the first paint')
        page.emulate_media(color_scheme='dark')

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

    def test_chord_names_show_on_stage_and_board_and_can_be_renamed(self):
        self.open_reference_project()
        page = self.page
        # C E G A: C6, or Am7/C. The engine says C6 and offers the other.
        page.evaluate("""async () => {
            const { S } = await import('/store.js');
            const lane = S.state.editLanes[0];
            lane.refBoxes = {}; lane.handHolds = [];
            lane.notes = [48, 52, 55, 57].map((pitch, i) => ({ id: 'c' + i, start: 2, end: 3, pitch }));
            S.voicingRevision++;
            (await import('/repaint.js')).draw();
            await new Promise(requestAnimationFrame);
        }""")
        label = """async () => {
            const { S } = await import('/store.js');
            const r = document.querySelector('#stage').getBoundingClientRect(), sc = document.querySelector('#scroll');
            const l = S.chordLabels[0];
            return l && { name: l.chord.name, at: [l.x + l.w / 2 - sc.scrollLeft + r.left, l.y + l.h / 2 - sc.scrollTop + r.top] };
        }"""
        page.wait_for_function("async () => (await import('/store.js')).S.chordLabels.length === 1")
        found = page.evaluate(label)
        self.assertEqual(found["name"], "C6")
        # The fretboard's bar names it too.
        self.fretboard_hover_points(2.1)
        board = page.locator('#fretboardChordInput')
        expect(board).to_have_value("C6")
        # Double-click the name: the readings are offered, and the one picked is kept.
        # (Read again: opening the board moved the stage.)
        page.evaluate("async () => { (await import('/repaint.js')).draw(); await new Promise(requestAnimationFrame); }")
        page.mouse.dblclick(*page.evaluate(label)["at"])
        field = page.locator(".chord-rename")
        expect(field).to_be_focused()
        expect(page.locator("#chordRenameNames option")).to_have_count(2)
        self.assertEqual(page.locator("#chordRenameNames option").evaluate_all("o => o.map(x => x.value)"), ["C6", "Am7/C"])
        field.fill("Am7/C"); field.press("Enter")
        expect(board).to_have_value("Am7/C")
        names = "async () => (await import('/store.js')).S.state.editLanes[0].notes.map(n => n.chordName || '')"
        self.assertEqual(page.evaluate(names), ["Am7/C"] * 4)
        # Any text is a name: typed into the board's field this time.
        board.fill("Intro chord")
        board.press("Enter")
        expect(board).to_have_value("Intro chord")
        page.keyboard.press("Control+z")
        expect(board).to_have_value("Am7/C")
        # Auto returns the chord to the engine's name.
        page.click("#fretboardChordAuto")
        expect(board).to_have_value("C6")
        self.assertEqual(page.evaluate(names), [""] * 4)
        # A given name belongs to its tones: change one and the engine names it again.
        board.fill("Mine"); board.press("Enter")
        page.evaluate("""async () => {
            const { S } = await import('/store.js');
            S.state.editLanes[0].notes[3].pitch = 58;
            S.voicingRevision++; (await import('/repaint.js')).draw();
        }""")
        expect(board).to_have_value("C7")
        # Two notes are still a chord, but take no name: not even the one stored on them.
        page.evaluate("""async () => {
            const { S } = await import('/store.js');
            const lane = S.state.editLanes[0];
            lane.notes = lane.notes.slice(0, 2);
            lane.notes[1].pitch = 55;
            for (const n of lane.notes) { n.chordName = 'Mine'; n.chordNameFor = '48,55'; }
            S.voicingRevision++; (await import('/repaint.js')).draw();
        }""")
        expect(page.locator('#fretboardChordInput')).to_be_disabled()
        page.wait_for_function("async () => (await import('/store.js')).S.chordLabels.length === 0")
        self.assertEqual(page.evaluate("""async () => {
            const { S } = await import('/store.js');
            const { laneChords } = await import('/chord-names.js');
            return laneChords(S.state.editLanes[0]).map(c => [c.notes.length, c.name]);
        }"""), [[2, ""]])
        # A shape of two notes says why a double-click opens no name field.
        page.evaluate("""async () => {
            const { S } = await import('/store.js');
            for (const n of S.state.editLanes[0].notes) { n.shapeId = 'shape_1'; n.shapeKind = 'handshape'; }
            S.voicingRevision++; (await import('/repaint.js')).draw();
        }""")
        page.wait_for_function("async () => (await import('/store.js')).S.shapeLabels.length === 1")
        page.mouse.dblclick(*page.evaluate("""async () => {
            const { S } = await import('/store.js');
            const r = document.querySelector('#stage').getBoundingClientRect(), sc = document.querySelector('#scroll');
            for (let i = 0; i < 60 && !S.shapeLabels[0]; i++) await new Promise(requestAnimationFrame);   // a redraw may be rebuilding them
            const l = S.shapeLabels[0];
            return [l.x + l.w / 2 - sc.scrollLeft + r.left, l.y + l.h / 2 - sc.scrollTop + r.top];
        }"""))
        expect(page.get_by_text("A shape of two notes takes no name")).to_be_visible()
        expect(page.locator(".artifact-rename")).to_have_count(0)

    def test_overrides_always_use_guided(self):
        self.open_reference_project()
        modes = self.page.evaluate("""async () => {
            const {mapLane} = await import('/project.js');
            const lane = (await import('/store.js')).S.state.editLanes[0];
            return mapLane({...lane, notes:['here','locked',undefined].map((follow,i) => ({
                pitch:57,start:i,end:i+1,pos:{string:4,fret:12,follow}
            }))}).notes.map(n => n.pos.follow);
        }""")
        self.assertEqual(modes, ['guided'] * 3)
        expect(self.page.locator('#fretboardFollow')).to_have_count(0)

    def test_typed_fingering_sets_a_notes_finger_and_keeps_its_position(self):
        self.open_reference_project()
        page = self.page
        page.evaluate("""async () => {
            const { S } = await import('/store.js');
            const lane = S.state.editLanes[0];
            const pin = (string, fret) => ({ string, fret, scope: 'local' });
            lane.notes = [{ id: 'g1', start: 1, end: 1.6, pitch: 52, pos: pin(4, 7) }];
            lane.handHolds = []; lane.refBoxes = {};
            S.voicingRevision++;
        }""")
        state = """async () => {
            const { S } = await import('/store.js');
            const tab = await import('/lane-fingering.js');
            const lane = S.state.editLanes[0], f = await tab.laneFingering(lane);
            const n = lane.notes[0];
            return { typed: n.finger ?? null, played: f.fingers.get(f.notes[0]) ?? null, pos: [n.pos.string, n.pos.fret] };
        }"""
        points = self.fretboard_hover_points(1.1)
        auto = page.evaluate(state)
        self.assertIsNone(auto["typed"])
        # Point at the note on the neck and type its finger: one edit at once (16fb00c).
        page.mouse.move(*points["note"])
        page.keyboard.press("3")
        got = page.evaluate(state)
        self.assertEqual((got["typed"], got["played"], got["pos"]), (3, 3, [4, 7]), "the typed finger, on the same position")
        page.keyboard.press("Control+z")
        self.assertIsNone(page.evaluate(state)["typed"], "undone like any edit")
        # Delete gives the note back to the automatic fingering.
        points = self.fretboard_hover_points(1.1)   # the board drawn again after the undo
        page.mouse.move(*points["note"])
        page.keyboard.press("2")
        self.assertEqual(page.evaluate(state)["typed"], 2)
        page.keyboard.press("Delete")
        self.assertIsNone(page.evaluate(state)["typed"])

    def test_rocksmith_hand_positions_are_the_fretboards(self):
        """What the fretboard shows is what Rocksmith gets: every note's hand position and every chord's fingers."""
        from rs_studio.rocksmith import builder
        page = self.page
        for example, capo in (("override-showcase", 0), ("chord-showcase", 0), ("override-showcase", 3)):
            bundle = self.data / f"{example}-{capo}.chart"
            with zipfile.ZipFile(bundle, "w") as archive:
                archive.write(Path(__file__).resolve().parents[1] / f"examples/{example}/project.json", "project.json")
            page.goto(self.url)
            with page.expect_file_chooser() as chooser:
                page.click("#welcomeOpen")
            chooser.value.set_files(bundle)
            expect(page.locator("#lanes .lane-row").first).to_be_visible()
            got = page.evaluate("""async capo => {
                const { S } = await import('/store.js');
                const tab = await import('/tablature.js');
                const lane = S.state.editLanes[0];
                lane.capo = capo;
                const spec = await tab.buildSpecForLanesAsync([lane]);
                const fingering = await (await import('/lane-fingering.js')).laneFingering(lane);
                return { spec, shown: fingering.notes.map(n => fingering.seats.get(n) ?? null),
                         fingers: fingering.notes.map(n => (fingering.voiced.get(n)?.fret > 0 ? fingering.fingers.get(n) : null) ?? null),
                         duration: S.state.duration };
            }""", capo)
            spec, shown = got["spec"], got["shown"]
            notes = spec["tracks"][0]["notes"]
            self.assertEqual([n.get("hand") for n in notes], shown, f"{example}: the spec carries the fretboard's hands")
            self.assertEqual([n.get("finger") for n in notes], got["fingers"], f"{example}: and its fingers")
            warnings = []
            built = builder._compile_arrangement(spec, spec["tracks"][0], {"kind": "lead"},
                                                 float(got["duration"]) + 1, "KEY", warnings)
            hands = {}
            for n in notes:
                if n.get("hand") is not None and n["fret"] and n["fret"] > 0:
                    hands.setdefault(round(n["start"], 3), n["hand"])
            checked = 0
            for sng_note in built.compiled.sng.levels[0].notes:
                hand = hands.get(round(sng_note.time, 3))
                if hand is None:
                    continue
                self.assertEqual(sng_note.anchor_fret, hand + capo,
                                 f"{example} capo {capo}: note at {sng_note.time:.3f}s")
                checked += 1
            self.assertGreater(checked, 10, example)
            # Every chord box shows the fretboard's fingers; open strings none.
            strings = len(spec["tracks"][0]["tuning"])
            by_time = {}
            for n in notes:
                if n.get("string") is not None:
                    by_time.setdefault(round(n["start"], 3), {}).setdefault(strings - n["string"], n)
            chords = 0
            sng = built.compiled.sng
            for sng_note in sng.levels[0].notes:
                if sng_note.chord_id < 0 or sng_note.finger_print_id[1] != -1:
                    continue
                template = sng.chords[sng_note.chord_id]
                at = by_time[round(sng_note.time, 3)]
                want = [at[s]["finger"] if s in at and at[s]["fret"] > 0 and not (at[s].get("fx") or {}).get("dead")
                        and "finger" in at[s] else -1 for s in range(6)]
                self.assertEqual(list(template.fingers), want, f"{example}: chord at {sng_note.time:.3f}s")
                chords += 1
            if example == "chord-showcase":
                self.assertGreater(chords, 10)

    def test_overlap_count_remains_visible_when_warning_is_ignored(self):
        self.assert_overlap_count_visible()

    def test_overlap_count_includes_notes_on_separate_strings(self):
        self.assert_overlap_count_visible(separate_strings=True)

    def assert_overlap_count_visible(self, separate_strings=False):
        self.open_reference_project()
        result = self.page.evaluate("""async separateStrings => {
            const {S, setSelection} = await import('/store.js');
            const {rebuildLanes} = await import('/lanes.js');
            const {xOf, yOf} = await import('/geometry.js');
            const {drawNow} = await import('/repaint.js');
            const {sctx} = await import('/dom.js');
            const {warningMarks} = await import('/diagnostic-marks.js');
            const {PAINT} = await import('/stage-paint.js');
            const lane = S.state.editLanes[0];
            lane.notes = [
                {id:'overlap-a', start:2, end:4, pitch:64},
                {id:'overlap-b', start:2, end:4, pitch:64},
            ];
            if (separateStrings) lane.notes.forEach((note, i) => {
                note.pos = {string:i, fret:64-[64,59][i]};
            });
            lane.refBoxes = {}; lane.repeatGroups = [];
            S.state.editLanes = [lane];
            S.state.metadata.rocksmith = {ignoredIssues:separateStrings ? [] : ['editor.note.stack']};
            S.voicingRevision++;
            setSelection(new Set()); rebuildLanes();
            const scroll = document.getElementById('scroll');
            scroll.scrollLeft = 0; scroll.scrollTop = Math.max(0, yOf(64)-150);
            const text = [], fillText = sctx.fillText;
            sctx.fillText = function(value, x, y, ...rest) {
                text.push({value:String(value), x, y, alpha:this.globalAlpha,
                    ring:this.strokeStyle});
                return fillText.call(this, value, x, y, ...rest);
            };
            try { drawNow(); } finally { sctx.fillText = fillText; }
            return {
                badge: text.find(t => t.value === '×2' && t.x > xOf(2) && t.x < xOf(2) + 30
                    && Math.abs(t.y-yOf(64)-S.state.rowH/2-.5)<.1),
                hint: PAINT.hint,
                warnings: warningMarks.filter(m => m.tip.diagnostic?.issue.kind === 'stack').length,
            };
        }""", separate_strings)
        self.assertIsNotNone(result.get('badge'), 'ignored warnings must retain the overlap count')
        self.assertEqual(result['badge']['alpha'], 1, 'the count must remain legible')
        self.assertEqual(result['badge']['ring'], result['hint'], 'the ignored count uses a neutral ring')
        self.assertEqual(result['warnings'], 0, 'the ignored warning stays hidden')

    def test_canvas_warning_menu_uses_current_frame_and_undo(self):
        self.open_reference_project()
        page = self.page
        target = page.evaluate("""async () => {
            const {S,setSelection} = await import('/store.js');
            const {rebuildLanes} = await import('/lanes.js');
            const {yOf} = await import('/geometry.js');
            const {drawNow} = await import('/repaint.js');
            const {warningMarks} = await import('/diagnostic-marks.js');
            const lane = S.state.editLanes[0];
            lane.notes = [
                {id:'warning-a',start:2,end:4,pitch:64},
                {id:'warning-b',start:2,end:4,pitch:64},
            ];
            lane.refBoxes = {}; lane.repeatGroups = [];
            S.state.editLanes = [lane]; S.state.metadata.rocksmith = {};
            S.undoStack = []; S.redoStack = []; S.voicingRevision++;
            setSelection(new Set()); rebuildLanes();
            const scroll = document.getElementById('scroll');
            scroll.scrollLeft = 0; scroll.scrollTop = Math.max(0,yOf(64)-150);
            drawNow();
            const mark = warningMarks.find(m => m.tip.diagnostic?.issue.kind === 'stack');
            if (!mark) throw new Error('Expected a painted overlap warning');
            const x = (mark.x0+mark.x1)/2, y = (mark.y0+mark.y1)/2;
            const box = document.getElementById('stage').getBoundingClientRect();
            return {x,y,clientX:box.left+x-scroll.scrollLeft,clientY:box.top+y-scroll.scrollTop};
        }""")
        page.mouse.click(target['clientX'], target['clientY'], button='right')
        page.locator('.ctxmenu').get_by_role('button', name='Ignore occurrence', exact=True).click()
        hits = """async ({x,y}) => {
            (await import('/repaint.js')).drawNow();
            return (await import('/diagnostic-marks.js')).diagnosticMarksAt(x,y).length;
        }"""
        self.assertEqual(page.evaluate(hits,target),0, 'hidden warnings must not leave stale context-menu targets')
        page.keyboard.press('Control+z')
        self.assertEqual(page.evaluate(hits,target),1, 'undo restores the painted warning and its action')

    def test_rocksmith_issues_follow_the_chart_while_it_is_edited(self):
        page = self.page
        note = lambda i, start, fret, **fx: {"id": f"n{i}", "start": start, "end": start + 1, "pitch": 55 + fret,
                                             "pos": {"string": 3, "fret": fret, "scope": "local"}, **fx}
        lane = {"id": "edit", "name": "Lead", "kind": "edit", "color": "#6ee7b7", "visible": True, "active": True,
                "instrument": "electric", "tablatureEnabled": True, "tuning": "guitar6", "capo": 0,
                "rocksmithArrangement": "lead",
                "notes": [note(1, 2.0, 12, harmonic="natural", bend="full"), note(2, 4.0, 5)]}
        # Long enough that the outro applause (9 s before the end) clears the intro applause after the first note.
        project = {"name": "Rocksmith check", "duration": 60.0, "scoreDuration": 60.0, "editLanes": [lane],
                   "grid": {"bpm": 120, "offset": 0.0, "tsNum": 4, "tsDen": 4, "subdiv": 2, "tempoMap": []},
                   "sectionMarkers": [], "stems": [], "metadata": {"title": "Check", "artist": "E2E"}}
        bundle = self.data / "rocksmith-check.chart"
        with zipfile.ZipFile(bundle, "w") as archive:
            archive.writestr("project.json", json.dumps(project))
        with page.expect_file_chooser() as chooser:
            page.click("#welcomeOpen")
        chooser.value.set_files(bundle)
        # The export's own checker reports the harmonic bend once edits settle. Issues
        # of one kind are a group (b9af37a); its instances show once it is opened.
        group = page.locator("#artifactWarnings .artifact-issue-group", has_text="Natural harmonic with bend")
        group.locator(".artifact-issue-group-head .artifact-row-head").click()
        row = group.locator(".artifact-issue-row")
        expect(row).to_be_visible()
        self.assertEqual(row.get_attribute("data-tip-tone"), "warning")
        self.assertNotIn("I35", row.get_attribute("data-tip"), "DLC Builder's codes stay internal")
        row.hover()
        expect(page.locator(".app-tooltip")).to_contain_text("Warning")
        expect(page.locator(".app-tooltip")).to_contain_text("use Pinch")   # the fix, from checker.py
        row.click()
        time_at = lambda: page.evaluate("async () => (await import('/playback.js')).playbackTime()")
        self.assertAlmostEqual(time_at(), 2.0, places=2)
        # Delete that note: the issue goes, and an empty list hides its section.
        page.mouse.move(700, 200)
        page.keyboard.press("ArrowRight")
        page.keyboard.press("ArrowLeft")
        page.keyboard.press("Delete")
        expect(page.locator("#artifactWarnings .artifact-issue-row")).to_have_count(0)
        expect(page.locator("#artifactWarningsBody")).to_be_hidden()

    def test_a_reference_box_off_the_grid_is_a_warning(self):
        page = self.page
        page.route("**/api/rocksmith/check", lambda route: route.fulfill(json=[]))
        notes = [{"id": f"n{i}", "start": t, "end": t + 0.5, "pitch": 57} for i, t in enumerate((2.0, 4.0, 8.0, 10.0))]
        # #1's occurrence 2 starts 2 ms before its beat. #2's is only 0.178 ms off:
        # drift under a millisecond is put on the grid when the project opens.
        ref = {"rt0": 0, "rt1": 1, "rb0": 0, "rb1": 2, "pLo": 50, "pHi": 64, "anchors": [2.0, 3.998]}
        drift = {"rt0": 0, "rt1": 1, "rb0": 0, "rb1": 2.000356, "pLo": 50, "pHi": 64, "anchors": [8.0, 9.999822]}
        lane = {"id": "edit", "name": "Bass", "kind": "edit", "color": "#6ee7b7", "visible": True, "active": True,
                "instrument": "bass", "tablatureEnabled": True, "tuning": "bass4", "capo": 0,
                "notes": notes, "refBoxes": {"1": ref, "2": drift}}
        project = {"name": "Reference grid", "duration": 12.0, "scoreDuration": 12.0, "editLanes": [lane],
                   "grid": {"bpm": 120, "offset": 0.0, "tsNum": 4, "tsDen": 4, "subdiv": 2, "tempoMap": []},
                   "sectionMarkers": [], "stems": [], "metadata": {"title": "Grid", "artist": "E2E"}}
        bundle = self.data / "reference-grid.chart"
        with zipfile.ZipFile(bundle, "w") as archive:
            archive.writestr("project.json", json.dumps(project))
        with page.expect_file_chooser() as chooser:
            page.click("#welcomeOpen")
        chooser.value.set_files(bundle)
        group = page.locator("#artifactWarnings .artifact-issue-group", has_text="Reference #1 is off the grid")
        group.locator(".artifact-issue-group-head .artifact-row-head").click()
        row = group.locator(".artifact-issue-row")
        expect(row).to_have_count(1)
        self.assertIn("Copy 2 starts 2 ms off the grid.", row.get_attribute("data-tip"))
        row.click()
        time_at = lambda: page.evaluate("async () => (await import('/playback.js')).playbackTime()")
        self.assertAlmostEqual(time_at(), 4.0, places=2)
        expect(page.locator("#artifactWarnings .artifact-issue-group", has_text="Reference #2")).to_have_count(0)
        shape = """async ref => { const g = (await import('/store.js')).S.state.editLanes[0].refBoxes[ref];
            return [g.anchors, g.rb0, g.rb1]; }"""
        self.assertEqual(page.evaluate(shape, 2), [[8, 10], 0, 2])
        # The stage marks it beside the occurrence's label, as a note's warning is marked.
        stage_marks = """async () => {
            const { S } = await import('/store.js');
            (await import('/repaint.js')).drawNow();
            const b = S.refBadges.find(b => b.ref == 1 && b.i === 1);
            return (await import('/diagnostic-marks.js')).diagnosticMarksAt(b.x - 10, b.baseline - 6)
                .map(entry => entry.issue.key);
        }"""
        self.assertEqual(page.evaluate(stage_marks), ["editor.reference.offGrid"])
        expect(row.locator(".artifact-issue-fix")).to_be_visible()
        # Its tooltip offers the auto-fix first, the ignore choice under it.
        gx, gy = page.evaluate("""async () => {
            const { S } = await import('/store.js');
            (await import('/viewport-motion.js')).stopViewportMotion();   // the row click scrolls there
            (await import('/repaint.js')).drawNow();
            const b = S.refBadges.find(b => b.ref == 1 && b.i === 1), sc = document.querySelector('#scroll');
            const r = document.querySelector('#stage').getBoundingClientRect();
            return [r.left + b.x - 10 - sc.scrollLeft, r.top + b.baseline - 6 - sc.scrollTop];
        }""")
        page.mouse.move(gx, gy)
        buttons = page.locator(".app-tooltip .app-tooltip-actions > button")
        expect(buttons).to_have_text(["Auto-fix: Snap to grid", "Ignore occurrence"])
        first, second = buttons.nth(0).bounding_box(), buttons.nth(1).bounding_box()
        self.assertGreater(second["y"], first["y"] + first["height"] - 1, "actions stack vertically")
        # The auto-fix puts occurrence 2 on its beat, as one undo step.
        buttons.nth(0).click()
        expect(group).to_have_count(0)
        self.assertEqual(page.evaluate(stage_marks), [])
        self.assertEqual(page.evaluate(shape, 1), [[2, 4], 0, 2])
        page.keyboard.press("Control+z")
        expect(group).to_have_count(1)
        self.assertEqual(page.evaluate(shape, 1), [[2, 3.998], 0, 2])

    def test_arrow_navigation_steps_back_from_the_focused_chord(self):
        self.open_reference_project()
        page = self.page
        page.evaluate("""async () => {
            const {S,setSelection} = await import('/store.js');
            const lane = S.state.editLanes[0];
            lane.refBoxes = {}; lane.notes = [
                {id:'nav0',start:1,end:1.4,pitch:40},
                {id:'nav1',start:2,end:2.4,pitch:45},
                {id:'nav1b',start:2.005,end:2.4,pitch:49},
                {id:'nav2',start:3,end:3.4,pitch:52}];
            (await import('/playback.js')).seekPlayback(1);
            setSelection(new Set([lane.notes[0]]));
            (await import('/repaint.js')).drawNow();
            document.activeElement.blur();
        }""")
        page.mouse.move(700, 200)
        time_at = lambda: page.evaluate("async () => (await import('/playback.js')).playbackTime()")
        page.keyboard.press('ArrowRight')
        self.assertAlmostEqual(time_at(), 2)
        self.assertEqual(page.evaluate("async () => (await import('/store.js')).S.selection.size"), 2)
        # Model the coarse time reported after a real media seek.
        page.evaluate("async () => { (await import('/store.js')).S.scoreTime = 2.005; }")
        page.keyboard.press('ArrowLeft')
        self.assertAlmostEqual(time_at(), 1)
        for key, expected in [('ArrowRight',2),('ArrowRight',3),('ArrowLeft',2),('ArrowLeft',1),('ArrowLeft',1)]:
            page.keyboard.press(key)
            self.assertAlmostEqual(time_at(), expected)

    def test_legato_parts_are_individually_selected_and_editable_on_the_fretboard(self):
        self.open_reference_project()
        page = self.page
        page.evaluate("""async () => {
            const {S,setSelection} = await import('/store.js');
            const lane = S.state.editLanes[0];
            lane.notes = [
                {id:'before',start:0,end:1,pitch:57,pos:{string:2,fret:2}},
                {id:'source',start:2,end:3,pitch:60,pos:{string:2,fret:5},slide:'legato'},
                {id:'landing',start:3,end:4,pitch:62,pos:{string:2,fret:7}},
                {id:'after',start:5,end:6,pitch:64,pos:{string:2,fret:9}}];
            lane.handHolds = []; lane.refBoxes = {};
            setSelection(new Set()); S.voicingRevision++;
        }""")
        self.fretboard_hover_points(0)
        page.mouse.move(700, 200)
        for key, note_id, time in [('ArrowRight','source',2), ('ArrowRight','landing',3),
                                   ('ArrowRight','after',5), ('ArrowLeft','landing',3),
                                   ('ArrowLeft','source',2)]:
            page.keyboard.press(key)
            actual = page.evaluate("""async () => ({
                selected:[...(await import('/store.js')).S.selection].map(n => n.id),
                time:(await import('/playback.js')).playbackTime()
            })""")
            self.assertEqual(actual['selected'], [note_id])
            self.assertAlmostEqual(actual['time'], time)
            expect(page.locator('#fretboardPanel')).not_to_have_attribute('data-edit-blocked', '')
            expect(page.locator('#fretboardHandPositions')).to_be_visible()
            expect(page.locator('#fretboardWarning')).to_be_hidden()
        self.assertEqual(page.evaluate("async () => (await import('/store.js')).S.state.editLanes[0].notes[1].slide"), 'legato')

    def test_plain_drag_pans_and_ctrl_drag_draws_without_changing_clicks(self):
        self.open_reference_project()
        page = self.page
        start = page.evaluate("""async () => {
            const {S,setSelection} = await import('/store.js');
            const {zoomBothTo} = await import('/geometry.js');
            const {traceSnapInput} = await import('/dom.js');
            const lane = S.state.editLanes[0];
            lane.refBoxes = {}; lane.notes = [{id:'keep',start:.5,end:1,pitch:60}];
            lane.toneMarkers = []; lane.phraseBoundaries = []; lane.handHolds = [];
            S.state.sectionMarkers = []; S.state.tempoMap = []; S.detectRegion = null;
            const image = document.createElement('canvas'); image.width = 500; image.height = 73;
            const ctx = image.getContext('2d'); ctx.fillStyle = 'white'; ctx.fillRect(0,0,500,73);
            S.spectImg = image; (await import('/tracing.js')).prepareSpectSample();
            traceSnapInput.checked = false;
            const stage = document.querySelector('#stage'), scroll = document.querySelector('#scroll');
            const rect = stage.getBoundingClientRect();
            zoomBothTo(3, rect.left + rect.width/2, rect.top + rect.height/2);
            (await import('/playback.js')).seekPlayback(1.25);
            setSelection(new Set(lane.notes)); S.undoStack = []; S.redoStack = [];
            scroll.scrollLeft = 300; scroll.scrollTop = 200;
            // The note gets the position it is played at in the background (keepVoicing):
            // let that land first, so it is not mistaken for an edit by the drag.
            await (await import('/lane-fingering.js')).laneFingering(lane);
            (await import('/repaint.js')).drawNow();
            const r = stage.getBoundingClientRect();
            return [r.left + r.width*.65, r.top + r.height*.65];
        }""")
        state = lambda: page.evaluate("""async () => {
            const {S} = await import('/store.js'); const scroll = document.querySelector('#scroll');
            // auto is where the engine last voiced a note (keepVoicing), not an edit.
            return {left:scroll.scrollLeft,top:scroll.scrollTop,notes:S.state.editLanes[0].notes.map(({auto, ...n}) => n),
                selection:[...S.selection].map(n=>n.id),undo:S.undoStack.length,
                time:(await import('/playback.js')).playbackTime()};
        }""")
        before = state()
        page.mouse.move(*start); page.mouse.down()
        page.mouse.move(start[0]-100, start[1]-80, steps=10)
        expect(page.locator('#stage')).to_have_css('cursor', 'grabbing')
        page.wait_for_timeout(120)  # Release after stopping, so this is a pan rather than a flick.
        page.mouse.up()
        after = state()
        self.assertAlmostEqual(after['left']-before['left'], 100)
        self.assertAlmostEqual(after['top']-before['top'], 80)
        for key in ['notes','selection','undo','time']:
            self.assertEqual(after[key], before[key], key)
        expected_time = page.evaluate("""async ([x,y]) => {
            const rect = document.querySelector('#stage').getBoundingClientRect();
            return (await import('/geometry.js')).timeAt(x-rect.left+document.querySelector('#scroll').scrollLeft);
        }""", start)
        page.mouse.click(*start)
        self.assertAlmostEqual(state()['time'], expected_time,
                               delta=1/page.evaluate("async () => (await import('/store.js')).S.pxPerSec"))
        self.assertEqual(state()['selection'], [])
        self.assertEqual(state()['notes'], before['notes'])
        # With Ctrl held, the same empty-space drag draws rather than pans.
        before_draw = state()
        page.keyboard.down('Control')
        page.mouse.move(*start); page.mouse.down()
        page.mouse.move(start[0]+120, start[1], steps=12)
        self.assertEqual(page.evaluate("async () => (await import('/store.js')).S.drag.mode"), 'trace')
        page.mouse.up(); page.keyboard.up('Control')
        drawn = state()
        self.assertGreater(len(drawn['notes']), len(before['notes']))
        self.assertEqual(drawn['left'], before_draw['left'])
        self.assertEqual(drawn['top'], before_draw['top'])
        self.assertEqual(drawn['undo'], 1)
        page.keyboard.press('Control+z')
        self.assertEqual(state()['notes'], before['notes'])
        page.mouse.dblclick(*start)
        self.assertEqual(len(state()['notes']), len(before['notes']) + 1, 'plain double-click still inserts a note')
        page.keyboard.press('Control+z')
        self.assertEqual(state()['notes'], before['notes'])

    def test_hand_anchors_stay_when_marker_lanes_hide(self):
        self.open_reference_project()
        page = self.page
        page.evaluate("""async () => {
            const {S} = await import('/store.js'), lane = S.state.editLanes[0];
            lane.instrument = 'electric'; lane.tuning = 'guitar6'; lane.capo = 0; lane.refBoxes = {};
            lane.notes = [{id:'hand-note', pitch:69, start:2.13, end:2.6, pos:{string:0,fret:5}}];
            lane.handHolds = [{id:'hand-0', t:2.13, fret:3}];
            S.state.sectionMarkers = [{t:0,kind:'intro',name:'Intro'}];
            (await import('/marker-rails.js')).setRailsHidden(false);
            S.voicingRevision++;
            await (await import('/lane-fingering.js')).laneFingering(lane);
            // The crowd rail fills in when the export check of this chart returns,
            // which moves the hand rail down: measure after it. A check answering
            // within the settle delay (700 ms, rocksmith-check.js) predates this one.
            const start = performance.now();
            (await import('/repaint.js')).drawNow();
            while (performance.now() - start < 15000) {
                const checked = await new Promise(done => {
                    window.addEventListener('cw-rocksmith-checked', () => done(true), {once: true});
                    setTimeout(() => done(false), 1000);
                });
                if (checked && performance.now() - start >= 700) break;
            }
        }""")
        bands = """async () => {
            const {railBand} = await import('/marker-rails.js');
            return {section: railBand('section'), hand: railBand('hand-anchor')};
        }"""
        shown = page.evaluate(bands)
        self.assertGreater(shown['section']['h'], 0)
        def settle(scale):   # an async wait_for_function is truthy at once (its promise)
            for _ in range(100):
                if page.evaluate("async () => (await import('/marker-rails.js')).railScale()") == scale: return
                page.wait_for_timeout(20)
            self.fail(f'rails never reached scale {scale}')
        page.click('#markerLanesToggle')
        settle(0)
        hidden = page.evaluate(bands)
        self.assertEqual(hidden['section']['h'], 0, 'song markers hide')
        self.assertGreater(hidden['hand']['h'], 0, 'hand anchors stay')
        self.assertLess(hidden['hand']['y'], shown['hand']['y'], 'moved up into the freed space')
        flag = page.evaluate("""async () => {
            const {scroll,stage} = await import('/dom.js');
            const {xOf} = await import('/geometry.js');
            const {railBand} = await import('/marker-rails.js');
            scroll.scrollLeft = 0;
            await new Promise(requestAnimationFrame); await new Promise(requestAnimationFrame);
            const r = stage.getBoundingClientRect();
            return {x:r.left+xOf(2.13)+5, y:r.top+railBand('hand-anchor').y+10};
        }""")
        page.mouse.click(flag['x'], flag['y'])
        expect(page.get_by_role('button', name='Initial hand position', exact=True)).to_be_visible()
        page.keyboard.press('Escape')
        page.click('#markerLanesToggle')
        settle(1)
        self.assertEqual(page.evaluate(bands), shown)

    def test_ctrl_click_selects_notes_between_and_under_hidden_marker_rails(self):
        self.open_reference_project()
        page = self.page
        page.evaluate("""async () => {
            const {S,setSelection} = await import('/store.js');
            const lane = S.state.editLanes[0];
            lane.refBoxes = {}; lane.phraseBoundaries = []; lane.handHolds = []; lane.toneMarkers = [];
            S.state.sectionMarkers = [{t:0,kind:'intro',name:'Intro'}];
            lane.notes = [
                {id:'upper',start:2,end:3,pitch:S.state.spec.midi_high},
                {id:'lower',start:3,end:4,pitch:60},
            ];
            S.toolMode = 'pan'; setSelection(new Set()); S.undoStack = [];
            (await import('/marker-rails.js')).setRailsHidden(false);
            document.querySelector('#scroll').scrollTop = 0;
            (await import('/repaint.js')).drawNow();
        }""")
        selected = lambda: page.evaluate("async () => [...(await import('/store.js')).S.selection].map(n=>n.id)")

        def point(note_id, scrolled=False):
            return page.evaluate("""async ([id,scrolled]) => {
                const {S} = await import('/store.js');
                const {xOf,yOf,zoomBothTo} = await import('/geometry.js');
                const scroll = document.querySelector('#scroll'), stage = document.querySelector('#stage');
                if (scrolled) {
                    const r = stage.getBoundingClientRect();
                    zoomBothTo(3, r.left+r.width/2, r.top+r.height/2);
                }
                const n = S.state.editLanes[0].notes.find(n=>n.id===id);
                scroll.scrollLeft = Math.max(0, xOf((n.start+n.end)/2)-stage.clientWidth/2);
                if (scrolled) scroll.scrollTop = yOf(n.pitch);
                (await import('/repaint.js')).drawNow();
                const r = stage.getBoundingClientRect();
                return [r.left+xOf((n.start+n.end)/2)-scroll.scrollLeft,
                    r.top+yOf(n.pitch)+S.state.rowH/2-scroll.scrollTop];
            }""", [note_id, scrolled])

        page.keyboard.down('Control')
        page.mouse.click(*point('upper'))
        self.assertEqual(selected(), ['upper'], 'empty space in a visible rail must not block the note')
        marker = page.evaluate("""async () => {
            const r = (await import('/markers.js')).firstMarkerViewportRect();
            return [r.left+r.width/2, r.top+r.height/2];
        }""")
        page.mouse.move(*marker)
        page.mouse.down()
        self.assertIsNone(page.evaluate("async () => (await import('/store.js')).S.drag"),
                          'a visible marker must still block Ctrl selection and tracing')
        page.mouse.up()
        flags = "async () => (await import('/marker-rails.js')).markerSelection().size"
        # One selection at a time (marker-clipboard.js): the flag takes it from the notes.
        self.assertEqual(selected(), [])
        self.assertEqual(page.evaluate(flags), 1)
        page.mouse.click(*point('upper'))
        self.assertEqual(selected(), ['upper'], 'a Ctrl-click on a note takes it back')
        self.assertEqual(page.evaluate(flags), 0)
        page.mouse.click(*point('upper'))
        self.assertEqual(selected(), [])
        page.mouse.click(*point('lower', scrolled=True))
        self.assertEqual(selected(), ['lower'], 'scrolling a note into a rail must not disable Ctrl-click')
        page.evaluate("""async () => {
            (await import('/marker-rails.js')).setRailsHidden(true);
            (await import('/repaint.js')).drawNow();
        }""")
        page.mouse.click(*point('lower'))
        self.assertEqual(selected(), [], 'hidden rails must not block deselection')
        page.mouse.click(*point('lower'))
        self.assertEqual(selected(), ['lower'])
        page.keyboard.up('Control')
        self.assertEqual(page.evaluate("async () => (await import('/store.js')).S.undoStack.length"), 0)

    def test_ctrl_click_remains_a_click_when_the_viewport_moves(self):
        self.open_reference_project()
        page = self.page
        for tool in ['pan', 'select', 'trace', 'marquee', 'frame']:
            for spectrogram in [False, True]:
                with self.subTest(tool=tool, spectrogram=spectrogram):
                    point = page.evaluate("""async ([tool,spectrogram]) => {
                        const {S,setSelection} = await import('/store.js');
                        const {xOf,yOf} = await import('/geometry.js');
                        const lane = S.state.editLanes[0];
                        lane.refBoxes = {}; lane.notes = [{id:'target',start:2,end:3,pitch:60}];
                        S.toolMode = tool; setSelection(new Set());
                        S.spectImg = spectrogram ? document.createElement('canvas') : null;
                        const scroll = document.querySelector('#scroll'), stage = document.querySelector('#stage');
                        scroll.scrollLeft = 0; scroll.scrollTop = 0;
                        (await import('/repaint.js')).drawNow();
                        const r = stage.getBoundingClientRect();
                        return [r.left+xOf(2.5),r.top+yOf(60)+S.state.rowH/2];
                    }""", [tool, spectrogram])
                    page.keyboard.down('Control')
                    page.mouse.move(*point)
                    page.mouse.down()
                    # Playback following / viewport animations can scroll between
                    # press and release, without the user dragging the mouse.
                    page.evaluate("document.querySelector('#scroll').scrollLeft += 20")
                    page.mouse.move(point[0]+1, point[1])
                    self.assertEqual(page.evaluate("async () => (await import('/store.js')).S.drag.mode"),
                                     'tracePending', 'viewport movement must not become a drawing gesture')
                    page.mouse.up()
                    page.keyboard.up('Control')
                    self.assertEqual(page.evaluate("async () => [...(await import('/store.js')).S.selection].map(n=>n.id)"),
                                     ['target'])

    def test_alt_click_clears_existing_loop_before_setting_another(self):
        self.open_reference_project()
        page = self.page
        points = page.evaluate("""async () => {
            const {S,setSelection} = await import('/store.js');
            const {xOf,yOf} = await import('/geometry.js');
            const lane = S.state.editLanes[0];
            lane.notes = []; lane.refBoxes = {}; S.detectRegion = null;
            setSelection(new Set()); S.toolMode = 'pan';
            (await import('/playback.js')).seekPlayback(1);
            const scroll = document.querySelector('#scroll');
            scroll.scrollLeft = 0; scroll.scrollTop = 0;
            (await import('/repaint.js')).drawNow();
            const r = document.querySelector('#stage').getBoundingClientRect();
            return [2,3,4].map(t=>[r.left+xOf(t),r.top+yOf(60)+S.state.rowH/2]);
        }""")
        region = lambda: page.evaluate("async () => (await import('/store.js')).S.detectRegion")

        def assert_region(start, end):
            self.assertAlmostEqual(region()['t0'], start, delta=.02)
            self.assertAlmostEqual(region()['t1'], end, delta=.02)

        page.keyboard.down('Alt')
        page.mouse.click(*points[1])
        assert_region(1, 3)
        page.mouse.click(*points[0])  # Inside the loop: clear it.
        self.assertIsNone(region())
        page.mouse.click(*points[2])
        assert_region(1, 4)
        page.mouse.click(*points[2])  # On the loop edge: also clear it.
        self.assertIsNone(region())
        page.mouse.click(*points[0])
        assert_region(1, 2)
        page.mouse.click(*points[2])  # Outside the loop: clear instead of replace.
        self.assertIsNone(region())
        page.mouse.click(*points[0])
        assert_region(1, 2)
        # An intentional Alt-drag still replaces an existing range directly.
        page.mouse.move(*points[1]); page.mouse.down()
        page.mouse.move(*points[2], steps=8); page.mouse.up()
        assert_region(3, 4)
        page.mouse.click(*points[0])
        self.assertIsNone(region())
        page.keyboard.up('Alt')

    def test_panning_coasts_after_a_flick_and_new_input_stops_it(self):
        self.open_reference_project()
        page = self.page
        start = page.evaluate("""async () => {
            const {S,setSelection} = await import('/store.js');
            const lane = S.state.editLanes[0]; lane.notes = []; lane.refBoxes = {};
            lane.handHolds = []; lane.phraseBoundaries = []; lane.toneMarkers = [];
            S.detectRegion = null;
            const stage = document.querySelector('#stage'), scroll = document.querySelector('#scroll');
            const rect = stage.getBoundingClientRect();
            (await import('/geometry.js')).zoomBothTo(3,rect.left+rect.width/2,rect.top+rect.height/2);
            (await import('/playback.js')).seekPlayback(1.25);
            setSelection(new Set()); S.undoStack = []; S.redoStack = [];
            scroll.scrollLeft = 500; scroll.scrollTop = 300;
            (await import('/repaint.js')).drawNow();
            const r = stage.getBoundingClientRect();
            return [r.left+r.width*.65,r.top+r.height*.65];
        }""")
        position = lambda: page.locator('#scroll').evaluate('el => [el.scrollLeft,el.scrollTop]')
        page.mouse.move(*start); page.mouse.down()
        page.mouse.move(start[0]-120,start[1]-60,steps=8); page.mouse.up()
        released = position()
        page.wait_for_function('left => document.querySelector("#scroll").scrollLeft > left+5', arg=released[0])
        self.assertGreater(position()[1], released[1])
        page.wait_for_function("async () => !(await import('/viewport-motion.js')).viewportMoving()")
        self.assertEqual(page.evaluate("async () => (await import('/playback.js')).playbackTime()"), 1.25)
        self.assertEqual(page.evaluate("async () => (await import('/store.js')).S.undoStack.length"), 0)
        self.assertEqual(page.evaluate("async () => (await import('/store.js')).S.state.editLanes[0].notes.length"), 0)
        # A second flick is interrupted immediately by a new keyboard gesture.
        page.mouse.move(*start); page.mouse.down()
        page.mouse.move(start[0]-100,start[1],steps=6); page.mouse.up()
        page.keyboard.down('Control')
        stopped = position()
        page.wait_for_timeout(80)
        self.assertEqual(position(), stopped)
        self.assertFalse(page.evaluate("async () => (await import('/viewport-motion.js')).viewportMoving()"))
        page.keyboard.up('Control')

    def show_spectrogram_controls(self):
        # The reference project has no audio; a stand-in stem is enough to show the controls.
        self.page.evaluate("""async () => {
            const {S} = await import('/store.js');
            S.state.stems.push({id:'ui-stem', name:'Test audio', volume:1, channel:'stereo'});
            S.state.curStem = 'ui-stem';
            window.dispatchEvent(new Event('cw-stem-view-changed'));
        }""")
        expect(self.page.locator('#spectrogramControls')).to_be_visible()

    def test_a_loading_spectrogram_shows_on_the_stage_even_with_the_controls_collapsed(self):
        self.new_audio_project()
        page = self.page
        held = []
        page.route('**/api/spectrogram/**view=contrast*', lambda route: held.append(route))
        page.click('#stageControlsToggle')
        page.locator('.seg-inline button[data-key="contrast"]').click()   # View: CQT | HPS | SW
        page.click('#stageControlsToggle')
        expect(page.locator('#stageControlsBody')).to_be_hidden()
        expect(page.locator('#spectLoading')).to_be_visible()
        while not held: page.wait_for_timeout(50)   # the request reaches the handler
        for route in held: route.continue_()
        expect(page.locator('#spectLoading')).to_be_hidden(timeout=60000)
        expect(page.locator('#stageViewLabel')).to_have_text('SW')

    def test_drawing_settings_live_on_the_spectrogram_controls_tab(self):
        self.open_reference_project()
        page = self.page
        self.show_spectrogram_controls()
        expect(page.locator('#drawingSettings')).to_have_count(0)
        expect(page.locator('#autoGridStatus')).to_have_count(0)
        # No title, open or closed: collapsed shows only the handle and the chevron.
        expect(page.locator('#stageControlsTabs')).to_be_hidden()
        page.evaluate('document.activeElement.blur()')
        page.evaluate("async () => (await import('/keymap.js')).setKey('drawingSnap', 'T')")   # no default key
        page.keyboard.press('t')
        expect(page.locator('#traceSnap')).not_to_be_checked()
        page.keyboard.press('Alt+d')
        expect(page.locator('#stagePaneDraw')).to_be_visible()
        expect(page.locator('#stagePaneView')).to_be_hidden()
        expect(page.locator('#stageTabDraw')).to_have_attribute('aria-selected', 'true')
        # Editor-page controls keep no focus (modal-focus.js): Space stays play/pause.
        page.locator('#quickTraceSnap').click()
        expect(page.locator('#traceSnap')).to_be_checked()
        self.assertFalse(page.evaluate("async () => (await import('/playback.js')).transportPlaying()"))
        page.locator('.seg-inline button[data-key="3"]').click()   # Drawing range: ±1 ±2 ±3
        expect(page.locator('#traceRange')).to_have_value('3')
        expect(page.locator('#traceRangeM')).to_have_value('3')
        page.locator('#stageTabView').click()
        expect(page.locator('#stagePaneView')).to_be_visible()
        expect(page.locator('#stagePaneDraw')).to_be_hidden()
        page.locator('#stageTabDraw').click()
        page.screenshot(path=str(Path('.runs/spectrogram-controls-drawing.png')), full_page=True)
        page.evaluate('document.activeElement.blur()')
        page.keyboard.press('Alt+d')
        expect(page.locator('#stageControlsBody')).to_be_hidden()
        expect(page.locator('#stageControlsTabs')).to_be_hidden()

    def test_comments_snap_to_grid_and_list_under_artifacts(self):
        self.open_reference_project()
        page = self.page
        box = page.locator('#stage').bounding_box()
        x, y = box['x'] + box['width'] * .5 + 3, box['y'] + box['height'] * .6
        page.mouse.click(x, y, button='right')
        page.locator('.ctxmenu-item', has_text='Add comment').click()
        expect(page.locator('#commentPop')).to_be_visible()
        expect(page.locator('#commentText')).to_be_focused()
        page.keyboard.type('Check the bend here')
        active = "async () => (await import('/store.js')).S.state.editLanes.find(l => l.active)"
        comment = page.evaluate(f"async () => (await ({active})()).comments[0]")
        self.assertEqual(comment['text'], 'Check the bend here')
        snapped = page.evaluate("async t => (await import('/grid-read.js')).snap(t)", comment['t'])
        self.assertAlmostEqual(comment['t'], snapped, places=6)
        self.assertEqual(comment['pitch'], round(comment['pitch']))
        page.keyboard.press('Escape')
        expect(page.locator('#commentPop')).to_be_hidden()
        row = page.locator('[data-marker-key^="comment:"]')
        expect(row.locator('.artifact-name')).to_have_text('Check the bend here')
        page.screenshot(path=str(Path('.runs/comments.png')), full_page=True)
        # It belongs to the layer it was made on: another layer neither shows nor lists it.
        first = page.evaluate(f"async () => (await ({active})()).id")
        page.click("#addLane")
        page.click("#layerSave")
        switch = "async id => { const {S} = await import('/store.js'); (await import('/lanes.js')).activateLane(S.state.editLanes.find(l => l.id === id)); }"
        second = page.evaluate("async () => (await import('/store.js')).S.state.editLanes[1].id")
        page.evaluate(switch, second)
        expect(row).to_have_count(0)
        page.evaluate(switch, first)
        expect(row).to_have_count(1)
        # Saved and opened again, it is still that layer's, and only that one's.
        job = page.evaluate("async () => { await (await import('/project.js')).saveProject(); return (await import('/store.js')).S.state.job; }")
        stored = "async job => { const m = await (await fetch(`/api/projects/${job}`)).json(); return [m.comments, m.editLanes.map(l => l.comments.map(c => c.text))]; }"
        self.assertEqual(page.evaluate(stored, job), [[], [['Check the bend here'], []]])
        # A project from before, with the song's own list: the first layer takes it over.
        page.evaluate("""async () => { const {S} = await import('/store.js'); const project = await import('/project.js');
            const old = await (await fetch(`/api/projects/${S.state.job}`)).json();
            old.editLanes.forEach(lane => { delete lane.comments; });
            old.comments = [{ id: 'comment_old', t: 2, pitch: 52, text: 'From before' }];
            await project.applyProject(old, { preferSavedView: false }); }""")
        self.assertEqual(page.evaluate("async () => (await import('/store.js')).S.state.editLanes.map(l => l.comments.map(c => c.text))"),
                         [['From before'], []])
        page.evaluate("async job => { await (await import('/project.js')).loadCached(job); }", job)
        expect(row).to_have_count(1)
        # Adding it can still be undone.
        page.mouse.click(x, y + 60, button='right')
        page.locator('.ctxmenu-item', has_text='Add comment').click()
        page.keyboard.type('Second thought')
        page.keyboard.press('Escape')
        expect(row).to_have_count(2)
        page.keyboard.press('Control+z')
        expect(row).to_have_count(1)
        # An empty comment is removed when closed.
        page.mouse.click(x, y, button='right')
        page.locator('.ctxmenu-item', has_text='Add comment').click()
        page.keyboard.press('Escape')
        expect(row).to_have_count(1)
        self.assertEqual(page.evaluate(f"async () => (await ({active})()).comments.length"), 1)

    def test_drawing_search_range_five_is_removed_and_migrated(self):
        page = self.page
        # A preference saved by an older version: the page mirrors it to the server, which
        # hands it back on reload.
        page.evaluate("localStorage.setItem('cw.settings', JSON.stringify({traceRange:'5'}))")
        page.reload()
        for control in ['traceRange','traceRangeM','quickTraceRange']:
            expect(page.locator(f'#{control}')).to_have_value('3')
            self.assertEqual(page.locator(f'#{control} option').evaluate_all('options => options.map(o=>o.value)'), ['1','2','3'])
        self.assertEqual(page.evaluate("JSON.parse(localStorage.getItem('cw.settings')).traceRange"), '3')

    def test_keyboard_zoom_panels_and_marker_navigation(self):
        page = self.page
        # Navigation also stops at the export's automatic events, which arrive with
        # the background export check whenever it returns. Keep them out.
        page.route('**/api/rocksmith/check', lambda route: route.fulfill(json=[]))
        self.open_reference_project()
        page.mouse.move(700, 200)
        page.evaluate("document.activeElement.blur()")
        next_note = page.evaluate("""async () => {
            const {S} = await import('/store.js');
            return Math.min(...S.state.editLanes[0].notes.filter(n => n.start > .001).map(n => n.start));
        }""")
        page.keyboard.press('ArrowRight')
        self.assertAlmostEqual(page.evaluate("async () => (await import('/playback.js')).playbackTime()"), next_note)
        zoom = lambda: page.evaluate("async () => (await import('/store.js')).S.zoomX")
        initial_zoom = zoom()
        page.keyboard.press('+')
        self.assertGreater(zoom(), initial_zoom)
        page.keyboard.press('-')
        self.assertAlmostEqual(zoom(), initial_zoom)
        self.assertFalse(page.evaluate("""() => {
            const event = new KeyboardEvent('keydown', {key:'+', ctrlKey:true, bubbles:true, cancelable:true});
            document.body.dispatchEvent(event); return event.defaultPrevented;
        }"""), 'Ctrl+plus is left to browser zoom')
        self.assertAlmostEqual(zoom(), initial_zoom)
        for key, selector in [('Alt+ArrowLeft', '#appshell'), ('Alt+ArrowRight', '#artifactsPanel')]:
            collapsed = lambda: page.locator(selector).evaluate("el => el.id === 'appshell' ? el.classList.contains('side-collapsed') : el.hasAttribute('data-collapsed')")
            before = collapsed()
            page.keyboard.press(key)
            self.assertNotEqual(collapsed(), before)
            page.keyboard.press(key)
            self.assertEqual(collapsed(), before)

        page.evaluate("""async () => {
            const {S} = await import('/store.js');
            const lane = S.state.editLanes[0];
            S.state.tempoMap = [{t:12, bpm:120, tsNum:3, tsDen:4, subdiv:2}];
            S.state.sectionMarkers = [{id:'nav_section', t:4, text:'Verse', sectionType:'verse'}];
            lane.phraseBoundaries = [{id:'nav_phrase', t:6}];
            lane.handHolds = [{t:8, fret:3}];
            lane.toneMarkers = [{id:'nav_start', t:0, tone:'missing'}, {id:'nav_tone', t:12, tone:'missing'}];
            const other = {...lane, id:'nav_other', active:false, notes:[], refBoxes:{}, handHolds:[],
                phraseBoundaries:[{id:'other_phrase',t:10}], toneMarkers:[]};
            other.timing = (await import('/timing.js')).addTiming({
                grid:{bpm:120,offset:0,tsNum:4,tsDen:4,subdiv:2},
                tempoMap:[{t:16,bpm:100,tsNum:4,tsDen:4,subdiv:2}], sectionMarkers:[],scoreBars:[]});
            S.state.editLanes.push(other);
            const {rebuildLanes,renderLanes} = await import('/lanes.js');
            rebuildLanes(); renderLanes();
            (await import('/playback.js')).seekPlayback(0);
            (await import('/repaint.js')).drawNow();
        }""")
        time_at = lambda: page.evaluate("async () => (await import('/playback.js')).playbackTime()")
        expect(page.locator('#previousMarker')).to_be_disabled()
        # Ctrl+arrows reach marker navigation from the focused overview.
        page.locator('#overviewRuler').focus()
        page.keyboard.press('Control+ArrowRight')
        self.assertAlmostEqual(time_at(), 4)
        page.locator('#nextMarker').click()
        self.assertAlmostEqual(time_at(), 6)
        # Ctrl+arrows also work while the pointer is over the fretboard.
        if page.locator('#fretboardToggle').get_attribute('aria-expanded') != 'true':
            page.locator('#fretboardToggle').click()
        page.locator('#fretboard').hover()
        page.keyboard.press('Control+ArrowRight')
        self.assertAlmostEqual(time_at(), 12, msg='skip hidden hand positions, inactive-layer markers and duplicate timestamps')
        expect(page.locator('#nextMarker')).to_be_disabled()
        page.keyboard.press('Control+ArrowLeft')
        self.assertAlmostEqual(time_at(), 6)
        page.locator('#previousMarker').click()
        self.assertAlmostEqual(time_at(), 4)
        page.evaluate("""async () => {
            const {S} = await import('/store.js');
            (await import('/lanes.js')).activateLane(S.state.editLanes.at(-1));
        }""")
        page.keyboard.press('Control+ArrowRight')
        self.assertAlmostEqual(time_at(), 10, msg='navigation follows the newly active layer')
        page.keyboard.press('Control+ArrowRight')
        self.assertAlmostEqual(time_at(), 16, msg='use the active layer timing rather than song markers')
        page.mouse.move(700, 200)
        page.wait_for_timeout(1500)   # the view still glides, and any scroll closes a floating menu
        page.locator('#settingsMenuBtn').click()
        page.locator('[data-open-pane="keys"]').click()
        page.screenshot(path=str(Path('.runs/keyboard-shortcuts.png')), full_page=True)

    def test_keyboard_unassigned_actions_bind_clear_cancel_and_apply(self):
        self.open_reference_project()
        page = self.page
        page.locator('#settingsMenuBtn').click()
        page.evaluate("async () => (await import('/keymap.js')).setKey('metronome', null)")   # as if unassigned
        page.locator('[data-open-pane="keys"]').click()
        row = page.locator('.keymap-slot[data-slot="metronome"]')
        expect(row.locator('.keymap-key')).to_have_text('Add key')
        row.locator('.keymap-key').click()
        page.keyboard.press('Control+c')
        expect(page.locator('#keymapNote')).to_contain_text('Ctrl+C is used by “Copy”')
        expect(row.locator('.keymap-key')).to_have_text('Add key')
        row.locator('.keymap-key').click()
        page.keyboard.press('o')
        expect(row.locator('.keymap-key')).to_have_text('O')
        page.keyboard.press('Escape')  # Cancel restores the original unbound state.
        self.assertIsNone(page.evaluate("async () => (await import('/keymap.js')).keyOf('metronome')"))
        page.locator('#settingsMenuBtn').click()
        page.locator('[data-open-pane="keys"]').click()
        row.locator('.keymap-key').click()
        page.keyboard.press('o')
        page.locator('#settingsApply').click()
        page.keyboard.press('Escape')
        page.evaluate('document.activeElement.blur()')
        before = page.locator('#metro').is_checked()
        page.keyboard.press('o')
        self.assertNotEqual(page.locator('#metro').is_checked(), before)
        # A newly bindable note technique uses the normal undoable edit path.
        page.evaluate("""async () => {
            const {S,setSelection} = await import('/store.js');
            const note = S.state.editLanes[0].notes[0];
            setSelection(new Set([note]));
            (await import('/keymap.js')).setKey('palmMute', 'U');
        }""")
        palm_muted = lambda: page.evaluate("async () => !!(await import('/store.js')).S.state.editLanes[0].notes[0].fx?.palmMute")
        original = palm_muted()
        page.keyboard.press('u')
        self.assertNotEqual(palm_muted(), original)
        page.keyboard.press('Control+z')
        self.assertEqual(palm_muted(), original)
        page.locator('#settingsMenuBtn').click()
        page.locator('[data-open-pane="keys"]').click()
        row.get_by_role('button', name='Clear Metronome, primary key', exact=True).click()
        expect(row.locator('.keymap-key')).to_have_text('Add key')
        zoom_row = page.locator('.keymap-slot[data-slot="zoomIn"]')
        zoom_row.get_by_role('button', name='Clear Zoom in, primary key', exact=True).click()
        expect(page.locator('#zoomIn')).to_have_attribute('title', 'Zoom in (=)')   # the second key stands in
        page.keyboard.press('Escape')
        expect(page.locator('#zoomIn')).to_have_attribute('title', 'Zoom in (+)')
        self.assertEqual(page.evaluate("async () => (await import('/keymap.js')).keyOf('metronome')"), 'O')
        # Input and modal keystrokes do not activate project commands.
        page.evaluate("async () => (await import('/keymap.js')).setKey('addLayer', 'Y')")
        page.evaluate('document.activeElement.blur()')
        page.keyboard.press('y')
        field = page.locator('#layerName')
        field.fill('')
        field.press_sequentially('B+R-')
        expect(field).to_have_value('B+R-')
        page.keyboard.press('Escape')
        # The held slice key follows its binding.
        page.evaluate("async () => (await import('/keymap.js')).setKey('slice', 'J')")
        page.evaluate('document.activeElement.blur()')
        held = lambda: page.evaluate("async () => !!(await import('/store.js')).S.sliceHeld")
        page.keyboard.down('s')
        self.assertFalse(held())
        page.keyboard.up('s')
        page.keyboard.down('j')
        self.assertTrue(held())
        page.keyboard.up('j')
        self.assertFalse(held())
        # So do the key held for drawing and a familiar one like undo.
        page.evaluate("async () => { const k = await import('/keymap.js'); k.setKey('mouse.add', 'Alt+Shift'); k.setKey('undo', 'U'); k.setKey('palmMute', null); }")
        drawing = lambda: page.evaluate("async () => !!(await import('/store.js')).S.traceHeld")
        page.keyboard.down('Control')
        self.assertFalse(drawing())
        page.keyboard.up('Control')
        page.keyboard.down('Alt')
        page.keyboard.down('Shift')
        self.assertTrue(drawing())
        page.keyboard.up('Shift')
        page.keyboard.up('Alt')
        expect(page.locator('#menuUndo .kbd')).to_have_text('U')

    def test_keyboard_shortcuts_take_two_keys_ask_for_used_ones_and_filter(self):
        page = self.page
        page.click('#welcomeSettingsBtn')
        page.click('[data-settings-pane="keys"]')
        slot = lambda name: page.locator(f'.keymap-slot[data-slot="{name}"] .keymap-key')
        slot('metronome#2').click()
        page.keyboard.press('m')   # the mute key: asked, then moved over
        expect(page.locator('#keymapNote')).to_contain_text('M is used by')
        page.get_by_role('button', name='Move it here').click()
        expect(slot('metronome#2')).to_have_text('M')
        expect(slot('palmMute')).to_have_text('Add key')
        page.get_by_role('button', name='Back to M for Toggle palm mute').click()
        page.get_by_role('button', name='Keep as it is').click()
        expect(slot('metronome#2')).to_have_text('M')
        page.fill('#keymapSearch', 'm')   # by key too
        expect(page.locator('.keymap-row[data-command="metronome"]')).to_have_count(1)
        expect(page.locator('.keymap-row[data-command="playPause"]')).to_have_count(0)
        page.fill('#keymapSearch', '')
        page.click('.keymap-filter[data-filter="unassigned"]')
        expect(page.locator('.keymap-row[data-command="playPause"]')).to_have_count(0)
        expect(page.locator('.keymap-row[data-command="addLayer"]')).to_have_count(1)
        page.click('.keymap-filter[data-filter="unassigned"]')
        page.click('.keymap-group[data-group="Playback"]')
        expect(page.locator('.keymap-row[data-command="slower"]')).to_have_count(0)
        # Escape answers the question, then empties the search, before it may close the window.
        slot('hammer').click()
        page.keyboard.press('m')
        page.keyboard.press('Escape')
        expect(page.locator('#keymapNote')).to_have_count(0)
        page.fill('#keymapSearch', 'zoom')
        page.click('.keymap-group[data-group="View"]')   # nothing to fold while searching
        page.keyboard.press('Escape')
        expect(page.locator('#keymapSearch')).to_have_value('')
        expect(page.locator('#settingsModal')).to_be_visible()
        expect(page.locator('.keymap-group[data-group="View"]')).to_have_attribute('aria-expanded', 'true')
        page.click('#keymapReset')
        expect(page.locator('#keymapReset')).to_be_hidden()
        expect(page.locator('#keysTabEdit')).to_be_focused()
        expect(slot('palmMute')).to_have_text('M')
        expect(page.locator('#settingsApply')).to_be_hidden()
        page.click('#keysTabMouse')
        row = lambda name: page.locator(f'.keymap-mouse-row[data-gesture="mouse.{name}"]')
        key = lambda name, modifier: row(name).get_by_role('button', name=modifier, exact=True)
        expect(page.locator('.keymap-mouse-row')).to_have_count(7)
        expect(key('range', 'Shift')).to_have_attribute('aria-pressed', 'true')
        expect(key('range', 'Shift').locator('svg')).to_have_count(1)   # Shift is a symbol; Ctrl keeps its name
        key('range', 'Shift').click()   # none held: the gesture is off
        key('range', 'Ctrl').click()    # Ctrl draws: asked, then swapped
        expect(page.locator('#keymapNote')).to_contain_text('Ctrl is used by')
        page.get_by_role('button', name='Move it here').click()
        expect(key('range', 'Ctrl')).to_have_attribute('aria-pressed', 'true')
        expect(key('add', 'Ctrl')).to_have_attribute('aria-pressed', 'false')
        key('add', 'Shift').click()
        expect(key('add', 'Shift')).to_have_attribute('aria-pressed', 'true')
        page.click('#keymapReset')
        expect(key('add', 'Ctrl')).to_have_attribute('aria-pressed', 'true')
        expect(page.locator('#keysTabMouse')).to_be_focused()
        page.click('#keysTabEdit')
        page.click('.keymap-group[data-group="Playback"]')   # open again
        expect(slot('playPause').locator('svg')).to_have_count(1)
        expect(slot('playPause')).to_have_attribute('aria-label', 'Play / pause, primary key: Space. Change')
        # A combination: the modifier waits for its key, and both show in the slot.
        expect(slot('previousMarker').locator('svg')).to_have_count(1)
        slot('slower').click()
        page.keyboard.press('Control+k')
        expect(slot('slower')).to_have_text('Ctrl+K')

    def test_tie_to_next_note_shortcut_toggles_and_undoes(self):
        self.open_reference_project()
        page = self.page
        page.locator('#settingsMenuBtn').click()
        page.locator('[data-open-pane="keys"]').click()
        row = page.locator('[data-command="linkNext"]')
        expect(row).to_contain_text('Toggle tie / link to next note')
        expect(row.locator('.keymap-key')).to_have_text(['L', 'Add key'])
        page.keyboard.press('Escape')
        page.evaluate("""async () => {
            const {S,setSelection} = await import('/store.js');
            setSelection(new Set([S.state.editLanes[0].notes[0]]));
            (await import('/keymap.js')).setKey('linkNext', 'J');
        }""")
        page.evaluate('document.activeElement.blur()')
        linked = lambda: page.evaluate("async () => (await import('/store.js')).S.state.editLanes[0].notes[0].linkNext ?? null")
        self.assertIsNone(linked())
        page.keyboard.press('j')
        self.assertTrue(linked())
        page.keyboard.press('j')
        self.assertIsNone(linked())
        page.keyboard.press('Control+z')
        self.assertTrue(linked())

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

    def test_marking_shortcuts_toggle(self):
        self.open_reference_project()
        page = self.page
        page.evaluate("""async () => {
            const {S,setSelection} = await import('/store.js');
            const lane = S.state.editLanes[0];
            lane.refBoxes = {};
            for (const n of lane.notes) { delete n.motifId; delete n.shapeId; delete n.shapeKind; }
            setSelection(new Set(lane.notes));   // all of them: no repeats to ask about
            document.activeElement.blur();
        }""")
        marks = lambda: page.evaluate("""async () => {
            const lane = (await import('/store.js')).S.state.editLanes[0];
            return [Object.keys(lane.refBoxes || {}).length, !!lane.notes[0].motifId, lane.notes[0].shapeKind || null];
        }""")
        for key, on, off in [('Shift+R', [1, False, None], [0, False, None]),
                             ('Shift+O', [0, True, None], [0, False, None]),
                             ('Shift+A', [0, False, 'arpeggio'], [0, False, None]),
                             ('Shift+H', [0, False, 'handshape'], [0, False, None])]:
            page.keyboard.press(key)
            self.assertEqual(marks(), on, key)
            page.keyboard.press(key)
            self.assertEqual(marks(), off, key)

    def test_spectrogram_shortcuts_cycle_view_and_channel(self):
        self.new_audio_project()
        page = self.page
        page.evaluate('document.activeElement.blur()')
        view = page.locator('#stageViewLabel')
        expect(view).to_have_text('CQT')
        page.keyboard.press('Alt+w')
        expect(view).to_have_text('HPS')
        expect(page.locator('#spectLoading')).to_be_hidden(timeout=60000)
        channel = page.locator('#stageChannelLabel')
        expect(channel).to_have_text('Stereo')
        page.keyboard.press('Alt+c')
        expect(channel).to_have_text('Left')
        expect(page.locator('#spectLoading')).to_be_hidden(timeout=60000)
        fretboard = page.locator('#fretboardToggle')
        before = fretboard.get_attribute('aria-expanded')
        page.keyboard.press('Alt+ArrowDown')   # no menu button kept the focus
        expect(fretboard).not_to_have_attribute('aria-expanded', before)

    def test_settings_contextual_apply_and_footer_actions(self):
        page = self.page
        reads = []
        page.on("request", lambda request: reads.append(request.url) if request.url.endswith('/api/sound-presets') else None)
        page.click("#welcomeSettingsBtn")
        expect(page.locator("#settingsApply")).to_be_hidden()
        expect(page.locator("#settingsCancel")).to_be_hidden()
        self.assertEqual(reads, [])
        page.locator('.preview-choice:has(input[value=light])').click()
        expect(page.locator("#settingsApply")).to_be_visible()
        expect(page.locator("#settingsApply")).to_have_text("Apply")
        page.locator('.preview-choice:has(input[value=system])').click()
        expect(page.locator("#settingsApply")).to_be_hidden()
        page.click('[data-settings-pane="fretboard"]')
        page.uncheck("#fretboardAnimations")
        expect(page.locator("#settingsApply")).to_be_visible()
        page.check("#fretboardAnimations")
        expect(page.locator("#settingsApply")).to_be_hidden()
        page.click('[data-settings-pane="keys"]')
        page.locator('.keymap-key').first.click()
        page.keyboard.press('Control')   # a modifier alone: the slot keeps waiting
        expect(page.locator('.keymap-key').first).to_have_text('Press a key')
        page.keyboard.press('y')
        expect(page.locator("#settingsApply")).to_be_visible()
        page.click('#keymapReset')
        expect(page.locator("#settingsApply")).to_be_hidden()
        self.open_tone_presets()
        expect(page.locator('[data-settings-pane="sounds"]')).to_have_text('Tone presets')
        expect(page.locator('#soundName')).to_have_value('Guitar Clean')
        expect(page.locator('#settingsApply')).to_be_hidden()
        expect(page.locator('#spSounds #soundImport')).to_have_text('Import preset')
        expect(page.locator('#spSounds #soundExport')).to_have_text('Export preset')
        self.assertEqual(len(reads), 1)
        page.fill('#soundName', 'A pending preset')
        expect(page.locator('#settingsApply')).to_be_visible()
        page.click('[data-settings-pane="models"]')
        expect(page.locator('#settingsApply')).to_be_hidden()
        expect(page.locator('#soundFileActions')).to_be_hidden()
        self.open_tone_presets()
        expect(page.locator('#settingsApply')).to_be_visible()
        self.assertEqual(len(reads), 1, 'Switching panes keeps the active draft without rescanning')
        page.click('#soundDelete'); page.click('#actionConfirmCancel')
        expect(page.locator('#settingsApply')).to_be_visible()
        page.click('#soundDelete'); page.click('#actionConfirmAccept')
        expect(page.locator('#settingsApply')).to_be_hidden()
        page.click('#settingsModalClose')
        page.click('#welcomeSettingsBtn'); self.open_tone_presets()
        expect(page.locator('#soundName')).to_have_value('Guitar Clean')
        self.assertEqual(len(reads), 2)
        page.fill('#soundName', 'First save'); page.click('#settingsApply')
        expect(page.locator('#settingsModalBackdrop')).to_be_visible()
        expect(page.locator('#settingsApply')).to_be_hidden()
        page.fill('#soundName', 'Saved preset')
        page.get_by_role('spinbutton', name='Amp Mid value', exact=True).fill('40')
        page.click('#settingsApply')
        saved = page.evaluate("async () => (await import('/sound-presets-core.js')).readSoundLibrary()[0].tone")
        self.assertEqual(saved['GearList']['Amp']['KnobValues']['Amp_MarshallPlexi_Mid'], 40)
        expect(page.locator('#settingsApply')).to_be_hidden()
        page.fill('#soundName', 'Discard this'); page.click('#settingsModalClose')
        page.click('#welcomeSettingsBtn'); self.open_tone_presets()
        expect(page.locator('#soundName')).to_have_value('Saved preset')
        expect(page.locator('#settingsApply')).to_be_hidden()
        page.fill('#soundName', 'Changed')
        expect(page.locator('#settingsApply')).to_be_visible()
        page.fill('#soundName', 'Saved preset')
        expect(page.locator('#settingsApply')).to_be_hidden()
        page.click('#settingsModalClose')
        self.open_reference_project()
        page.locator('#lanes .lane-row').first.hover()
        page.locator('#lanes .lane-row .edit-btn').first.click()
        expect(page.locator('#layerSave')).to_be_hidden()
        name = page.locator('#layerName').input_value()
        page.fill('#layerName', 'Changed layer')
        expect(page.locator('#layerSave')).to_be_visible()
        expect(page.locator('#layerSave')).to_have_text('Apply')
        page.fill('#layerName', name)
        expect(page.locator('#layerSave')).to_be_hidden()
        page.click('#settingsClose')

    def test_settings_apply_keeps_window_and_rebases_visited_panes(self):
        page = self.page
        page.click('#welcomeSettingsBtn')
        page.locator('.preview-choice:has(input[value=light])').click()
        page.click('[data-settings-pane="fretboard"]')
        page.uncheck('#fretboardAnimations')
        page.click('#settingsApply')
        expect(page.locator('#settingsModalBackdrop')).to_be_visible()
        expect(page.locator('#settingsApply')).to_be_hidden()
        page.check('#fretboardAnimations')
        page.click('[data-settings-pane="general"]')
        page.locator('.preview-choice:has(input[value=dark])').click()
        page.click('#settingsModalClose')
        page.click('#welcomeSettingsBtn')
        expect(page.locator('input[name="theme"][value="light"]')).to_be_checked()
        page.click('[data-settings-pane="fretboard"]')
        expect(page.locator('#fretboardAnimations')).not_to_be_checked()
        page.click('#settingsModalClose')
        self.open_reference_project()
        page.locator('#lanes .lane-row').first.hover()
        page.locator('#lanes .lane-row .edit-btn').first.click()
        page.fill('#layerName', 'Applied layer')
        page.click('#layerSave')
        expect(page.locator('#layerSettingsBackdrop')).to_be_visible()
        expect(page.locator('#layerSave')).to_be_hidden()
        page.fill('#layerName', 'Discard layer')
        page.click('#settingsClose')
        expect(page.locator('#lanes')).to_contain_text('Applied layer')
        page.route('**/apply-stem.wav', lambda route: route.fulfill(path=str(self.audio), content_type='audio/wav'))
        page.evaluate("""async () => {
            const {S} = await import('/store.js');
            S.state.stems.push({id:'apply-stem', name:'Test audio', volume:1, audioUrl:'/apply-stem.wav'});
            const {openStemSettings} = await import('/stem-settings.js');
            openStemSettings(S.state.stems[0], true);
        }""")
        page.locator('#stemVolume').fill('60')
        page.click('#stemSave')
        expect(page.locator('#stemSettingsBackdrop')).to_be_visible()
        expect(page.locator('#stemSave')).to_be_hidden()
        page.locator('#stemVolume').fill('30')
        page.click('#stemSettingsClose')
        self.assertEqual(page.evaluate("async () => (await import('/store.js')).S.state.stems[0].volume"), .6)

    def test_sound_json_import_export_and_folder_reload(self):
        page = self.page
        page.click("#welcomeSettingsBtn"); self.open_tone_presets()
        expect(page.locator("#soundName")).to_have_value("Guitar Clean")
        self.expect_preset_count(STARTING_PRESETS)
        expect(page.locator("#soundPresetFolder")).to_have_count(0)
        page.set_viewport_size({"width":720,"height":800})
        self.assertTrue(page.locator("#spSounds").evaluate("""pane => {
            const bounds = pane.getBoundingClientRect();
            return [...pane.querySelectorAll('.sound-form button, .sound-form input:not([type=range]), .sound-form select')]
                .filter(el => el.getClientRects().length)
                .every(el => { const r=el.getBoundingClientRect(); return r.left>=bounds.left && r.right<=bounds.right; });
        }"""), "Preset actions and exact values must fit in a narrow window")
        page.set_viewport_size({"width":1440,"height":900})
        with self.expect_export() as download:
            page.click("#soundExport")
        exported = json.loads(Path(download.value.path()).read_text("utf-8"))
        self.assertEqual(exported["Name"], "Guitar Clean")
        self.assertEqual(exported["GearList"]["Amp"]["Key"], "Amp_MarshallPlexi")
        self.assertNotIn("Artist", exported)
        exported["Name"] = "Imported JSON"
        exported["Artist"] = "Some Band"
        exported["GearList"]["Amp"]["KnobValues"]["Amp_MarshallPlexi_Mid"] = 40
        upload = {"name": "custom.json", "mimeType": "application/json", "buffer": json.dumps(exported).encode()}
        page.locator("#soundImportFiles").set_input_files(upload)
        expect(page.locator("#soundName")).to_have_value("Imported JSON")
        expect(page.locator("#soundArtist")).to_have_value("Some Band")
        expect(page.locator("#soundDraftStatus")).to_have_text("Unsaved changes")
        page.locator("#soundImportFiles").set_input_files(upload)
        expect(page.locator("#soundFileStatus")).to_contain_text("duplicate preset skipped")
        self.expect_preset_count(STARTING_PRESETS + 1)
        page.click("#settingsModalClose")
        page.click("#welcomeSettingsBtn"); self.open_tone_presets()
        self.expect_preset_count(STARTING_PRESETS)
        page.locator("#soundImportFiles").set_input_files(upload)
        expect(page.locator("#soundName")).to_have_value("Imported JSON")
        self.apply_settings_and_close()
        page.click("#welcomeSettingsBtn"); self.open_tone_presets()
        expect(page.locator("#soundName")).to_have_value("Imported JSON")
        expect(page.locator("#soundArtist")).to_have_value("Some Band")
        with self.expect_export() as download:
            page.click("#soundExport")
        self.assertEqual(json.loads(Path(download.value.path()).read_text("utf-8"))["Artist"], "Some Band")
        expect(page.locator("#soundExportLibrary")).to_have_count(0)
        expect(page.locator("#soundReloadFolder")).to_have_count(0)
        expect(page.locator("#settingsApply")).to_be_hidden()
        folder = self.data / "presets" / "sounds"
        extra, invalid = folder / "z-external.json", folder / "invalid.json"
        try:
            exported["Name"] = "From folder"
            extra.write_text(json.dumps(exported), encoding="utf-8")
            invalid.write_text("{}", encoding="utf-8")
            page.click("#settingsModalClose")
            page.click("#welcomeSettingsBtn"); self.open_tone_presets()
            self.expect_preset_count(STARTING_PRESETS + 2)
            expect(page.locator("#soundFileStatus")).to_contain_text("invalid.json")
            expect(page.locator("#soundName")).to_have_value("Imported JSON")
            self.pick_preset("file:z-external.json")
            expect(page.locator("#soundName")).to_have_value("From folder")
            expect(page.locator("#soundArtist")).to_have_value("Some Band")
            extra.unlink(); invalid.unlink()
            page.click("#settingsModalClose")
            page.click("#welcomeSettingsBtn"); self.open_tone_presets()
            expect(page.locator("#soundName")).to_have_value("Imported JSON")
            page.locator("#soundImportFiles").set_input_files({"name":"bad.json", "mimeType":"application/json", "buffer":b"{}"})
            expect(page.locator("#soundFileStatus")).to_contain_text("is invalid")
            page.locator("#soundImportFiles").set_input_files({"name":"tone.psarc", "mimeType":"application/octet-stream", "buffer":b"PSAR"})
            expect(page.locator("#soundFileStatus")).to_contain_text("Only JSON")
            self.expect_preset_count(STARTING_PRESETS + 1)
        finally:
            extra.unlink(missing_ok=True); invalid.unlink(missing_ok=True)
        page.click("#settingsModalClose")
        self.open_reference_project()
        page.evaluate("""async () => {
            const {S} = await import('/store.js');
            const lane = S.state.editLanes[0];
            (await import('/tone-markers.js')).openToneMarkerPop(600,200,lane.toneMarkers[0],lane);
        }""")
        self.pick_marker_preset("Bass Clean")
        marker = page.evaluate("async () => (await import('/store.js')).S.state.editLanes[0].toneMarkers[0]")
        self.assertTrue(marker["tone"].startswith("sound_file_"))
        self.assertNotIn("toneData", marker)

    def test_sound_designer_drag_cards_remove_and_slider_scale(self):
        page = self.page
        page.click("#welcomeSettingsBtn"); self.open_tone_presets()
        self.pick_preset("lead")
        # Amp parameters are dials over the native range, labelled with their default.
        slider = page.locator('input[aria-label="Amp Loudness 1"]')
        scale = slider.locator("..")
        expect(scale.locator(".parameter-default")).to_have_text("88")
        self.assertEqual(float(slider.get_attribute("min")), 1)
        self.assertEqual(float(slider.get_attribute("max")), 100)
        value = page.get_by_role("spinbutton", name="Amp Loudness 1 value", exact=True)
        value.fill("46.5")
        scale.get_by_role("button").click()
        expect(value).to_have_value("88")
        # Dragging the dial upwards raises the value; double-click restores the default.
        face = scale.locator(".sound-dial-face")
        face.scroll_into_view_if_needed()
        box = face.bounding_box()
        page.mouse.move(box["x"] + 32, box["y"] + 32); page.mouse.down()
        page.mouse.move(box["x"] + 32, box["y"] + 32 - 16, steps=4); page.mouse.up()
        self.assertGreater(float(value.input_value()), 88)
        face.dblclick()
        expect(value).to_have_value("88")
        # At its default the volume thumb sits exactly over the highlighted default mark.
        slider = page.locator('input[aria-label="Tone volume"]')
        offset = slider.evaluate("""input => {
            const box = input.getBoundingClientRect(), mark = input.parentElement.querySelector('.is-default').getBoundingClientRect();
            const thumb = parseFloat(getComputedStyle(input).getPropertyValue('--w-slider-thumb'));
            return box.left + thumb / 2 + (box.width - thumb) * (input.value - input.min) / (input.max - input.min) - (mark.left + mark.width / 2);
        }""")
        self.assertLess(abs(offset), 0.6)
        # Selecting a card shows its controls; clicking it again opens nothing.
        page.locator('#soundChain [data-slot="Cabinet"]').click()
        page.locator('#soundChain [data-slot="Cabinet"]').click()
        expect(page.locator("#soundGearDialog")).not_to_be_visible()
        self.replace_selected_device()
        expect(page.locator("#soundGearDialogTitle")).to_have_text("Replace cabinet")
        page.click("#soundGearClose")
        # Any tag can be removed, down to the last one.
        page.click("#soundAddDescription")
        page.get_by_role("button", name="Remove tag 1", exact=True).click()
        expect(page.locator("#soundDescriptors .sound-tag")).to_have_count(1)
        expect(page.get_by_role("button", name="Remove tag 1", exact=True)).to_be_disabled()
        before = page.evaluate("""async () => (await import('/sound-presets-core.js')).SOUND_BASES.lead.GearList""")
        rack1 = page.locator('.sound-chain-card:has([data-slot="Rack1"])')
        rack2 = page.locator('.sound-chain-card:has([data-slot="Rack2"])')
        rack2.drag_to(rack1, target_position={"x": 30, "y": 6})
        expect(page.locator('#soundChain [data-slot="Rack1"]')).to_contain_text("Chamber")
        # A pedal can move to the other bank, keeping all its original values.
        page.locator('.sound-chain-card:has([data-slot="PrePedal1"])').drag_to(
            page.locator('[data-bank="PostPedal"] > .section-head'))
        expect(page.locator('#soundChain [data-slot="PostPedal2"]')).to_contain_text("Germanium")
        # Invalid rack -> pedal moves leave the chain unchanged. (The loop bank stays
        # in view beside the rack; the pre bank would need the chain to scroll mid-drag.)
        page.locator('.sound-chain-card:has([data-slot="Rack1"])').drag_to(
            page.locator('[data-bank="PostPedal"] > .section-head'))
        expect(page.locator('#soundChain [data-slot="PostPedal2"]')).to_contain_text("Germanium")
        expect(page.locator('#soundChain [data-slot="Rack1"]')).to_contain_text("Chamber")
        page.locator('#soundChain [data-slot="Rack2"]').click()
        shots = Path(__file__).resolve().parents[1] / "design-shots"
        shots.mkdir(exist_ok=True)
        for theme in ("dark", "light"):
            page.evaluate("theme => document.documentElement.dataset.theme = theme", theme)
            page.screenshot(path=str(shots / f"sound-designer-controls-{theme}.png"), animations="disabled")
        page.get_by_role("button", name="Remove Mod Delay from chain", exact=True).click()
        expect(page.locator('#soundChain [data-slot="PostPedal2"]')).to_have_count(0)
        self.apply_settings_and_close()
        saved = page.evaluate("async () => (await import('/sound-presets-core.js')).readSoundLibrary()[0].tone")
        self.assertEqual(saved["GearList"]["PostPedal1"], before["PrePedal1"])
        self.assertEqual(saved["GearList"]["Rack1"], before["Rack2"])
        self.assertEqual(saved["GearList"]["Rack2"], before["Rack1"])

    def test_sound_designer_device_shaped_controls(self):
        page = self.page
        page.click("#welcomeSettingsBtn"); self.open_tone_presets()
        self.pick_preset("lead")
        # A control offers a way back to the preset's value only once it differs.
        revert = page.get_by_role("button", name="Amp Treble back to preset value", exact=True)
        treble = page.get_by_role("spinbutton", name="Amp Treble value", exact=True)
        original = treble.input_value()
        expect(revert).to_be_hidden()
        treble.fill("12")
        expect(revert).to_be_visible()
        revert.click()
        expect(treble).to_have_value(original)
        expect(revert).to_be_hidden()
        # The selected card's replace button opens the picker.
        self.replace_selected_device()
        expect(page.locator("#soundGearDialogTitle")).to_have_text("Replace amplifier")
        page.click("#soundGearClose")
        # Every device in the chain has its own replace button, the unselected ones included.
        page.get_by_role("button", name="Replace Marshall 1960 TV", exact=True).click()
        expect(page.locator("#soundGearDialogTitle")).to_have_text("Replace cabinet")
        page.click("#soundGearClose")
        expect(page.locator('#soundChain [data-slot="Cabinet"]')).to_have_attribute("aria-pressed", "true")
        expect(page.locator('#soundChain [data-slot="Cabinet"]')).to_be_focused()
        # A parametric EQ is a curve: dragging a band point writes its gain and frequency.
        page.locator('#soundChain [data-slot="Rack1"]').click()
        expect(page.locator("#soundDevices")).to_have_attribute("data-layout", "parametric")
        page.get_by_role("group", name="Band").get_by_role("button").nth(2).click()
        gain = page.get_by_role("spinbutton", name="Rack1 High-Mid value", exact=True)
        freq = page.get_by_role("spinbutton", name="Rack1 High-Mid Freq. value", exact=True)
        before_gain, before_freq = float(gain.input_value()), float(freq.input_value())
        page.locator(".eq-node").nth(2).scroll_into_view_if_needed()
        node = page.locator(".eq-node").nth(2).bounding_box()
        page.mouse.move(node["x"] + node["width"] / 2, node["y"] + node["height"] / 2); page.mouse.down()
        page.mouse.move(node["x"] - 40, node["y"] + 40, steps=4); page.mouse.up()
        self.assertLess(float(gain.input_value()), before_gain)
        self.assertLess(float(freq.input_value()), before_freq)
        expect(page.get_by_role("radiogroup", name="Rack1 High-Mid \"Q\"", exact=True)).to_be_visible()
        # Fixed-band graphic EQs get one fader per band.
        self.pick_sound_gear("Rack_StudioChamber")
        page.locator('#soundChain [data-slot="PrePedal1"]').click()
        self.pick_sound_gear("Pedal_EQ8")
        expect(page.locator("#soundDevices")).to_have_attribute("data-layout", "graphic")
        expect(page.locator(".sound-fader")).to_have_count(8)
        self.assertEqual(len({round(box.bounding_box()["y"]) for box in page.locator(".sound-fader").all()}), 1,
                         "the bands stand in one row")
        fader = page.get_by_role("slider", name="PrePedal1 50HZ", exact=True)
        fader.press("Enter")
        fader.press("ArrowUp")
        expect(page.get_by_role("spinbutton", name="PrePedal1 50HZ value", exact=True)).to_have_value("5")

    def test_sound_designer_large_device_view_preserves_edits_and_focus(self):
        page = self.page
        page.set_viewport_size({"width": 720, "height": 700})   # small enough that the EQ does not fit
        page.click("#welcomeSettingsBtn"); self.open_tone_presets()
        self.pick_preset("lead")
        page.locator('#soundChain [data-slot="Rack1"]').click()
        # The band grid hugs its controls, rather than adding hundreds of empty pixels.
        self.assertLess(page.locator(".sound-eq-bands").evaluate("el => el.getBoundingClientRect().height"), 180)
        expect(page.locator("#soundExpandDevice")).to_be_visible()
        expect(page.locator("#soundSectionChain .sound-section-device-name")).to_have_count(0)
        page.click("#soundExpandDevice")
        expect(page.locator("#soundDeviceDialog")).to_be_visible()
        expect(page.locator("#soundDeviceDialogClose")).to_be_focused()
        self.assertTrue(page.locator("#soundDeviceDialog").evaluate("""dialog => {
            const box = dialog.getBoundingClientRect();
            const inner = document.querySelector('#settingsModal .settings-layout > .dialog-body').getBoundingClientRect();
            return Math.abs(box.width-inner.width)<2 && Math.abs(box.height-inner.height)<2
                && Math.abs(box.left-inner.left)<2 && Math.abs(box.top-inner.top)<2;
        }"""))
        expect(page.locator("#soundDeviceDialog .sound-workbench")).to_have_count(1)
        page.get_by_role("group", name="Band").get_by_role("button").nth(2).click()
        gain = page.get_by_role("spinbutton", name="Rack1 High-Mid value", exact=True)
        curve = page.locator(".eq-curve")
        original_curve = curve.get_attribute("d")
        gain.fill("3.5")
        page.wait_for_function("""() => {
            const box = document.querySelector('#soundDeviceDialog').getBoundingClientRect();
            const inner = document.querySelector('#settingsModal .settings-layout > .dialog-body').getBoundingClientRect();
            return Math.abs(box.height-inner.height)<2;
        }""")
        self.assertNotEqual(curve.get_attribute("d"), original_curve)
        page.get_by_role("button", name="Rack1 High-Mid back to preset value", exact=True).click()
        expect(curve).to_have_attribute("d", original_curve)
        gain.fill("3.5")
        page.keyboard.press("Escape")
        expect(page.locator("#soundDeviceDialog")).not_to_be_visible()
        expect(page.locator("#spSounds")).to_be_visible()
        expect(page.locator("#soundWorkbenchHome .sound-workbench")).to_have_count(1)
        expect(page.locator("#soundExpandDevice")).to_be_focused()
        expect(gain).to_have_value("3.5")
        page.click("#soundExpandDevice"); page.click("#soundDeviceDialogClose")
        expect(gain).to_have_value("3.5")
        self.apply_settings_and_close()
        saved = page.evaluate("async () => (await import('/sound-presets-core.js')).readSoundLibrary()[0].tone")
        self.assertEqual(saved["GearList"]["Rack1"]["KnobValues"]["Rack_StudioEQ_HiMid"], 3.5)
        page.click("#welcomeSettingsBtn"); self.open_tone_presets()
        # With room to spare the amp fits, so no expansion is needed.
        page.set_viewport_size({"width": 1440, "height": 900})
        page.click('[aria-controls="soundSectionPreset"]')
        expect(page.locator("#soundExpandDevice")).to_be_hidden()

    def test_sound_designer_picker_cancel_and_controls_space(self):
        page = self.page
        page.click("#welcomeSettingsBtn"); self.open_tone_presets()
        expect(page.locator("#soundGearDialog")).not_to_be_visible()
        # Collapsing the preset leaves room for every amp control without
        # scrolling, and the layout is remembered when Settings reopens.
        page.click('[aria-controls="soundSectionPreset"]')
        page.click("#settingsModalClose"); page.click("#welcomeSettingsBtn"); self.open_tone_presets()
        expect(page.locator('[aria-controls="soundSectionPreset"]')).to_have_attribute("aria-expanded", "false")
        expect(page.locator("#soundPresetSummary")).to_have_text("Clean")
        page.wait_for_function("() => !document.getAnimations().length")
        self.assertTrue(page.locator(".sound-workbench").evaluate("el => el.scrollHeight <= el.clientHeight + 1"))
        page.click('[aria-controls="soundSectionPreset"]')
        before = page.locator("#soundChain").inner_text()
        page.get_by_role("button", name="Add pre effects", exact=True).click()
        page.locator("#soundGearSelect").select_option("Pedal_MultiPitch")
        shots = Path(__file__).resolve().parents[1] / "design-shots"
        shots.mkdir(exist_ok=True)
        page.screenshot(path=str(shots / "sound-designer-device-picker.png"))
        page.click("#soundGearClose")
        self.assertEqual(page.locator("#soundChain").inner_text(), before)
        expect(page.locator("#soundDraftStatus")).to_have_text("")
        self.replace_selected_device()
        page.fill("#soundGearSearch", "JCM800")
        page.keyboard.press("Escape")
        expect(page.locator("#soundGearDialog")).not_to_be_visible()
        expect(page.locator("#spSounds")).to_be_visible()
        expect(page.locator("#soundDraftStatus")).to_have_text("")
        # Applying the already-selected cabinet must retain its microphone.
        page.locator('#soundChain [data-slot="Cabinet"]').click()
        self.pick_sound_mic("Ribbon", "Edge")
        self.replace_selected_device()
        expect(page.locator('#soundGearApply')).to_be_hidden()
        page.click("#soundGearClose")
        expect(page.get_by_role("radio", name="Edge", exact=True)).to_be_checked()
        # A newly added effect uses the chosen device, with no intermediate default.
        page.get_by_role("button", name="Add pre effects", exact=True).click()
        page.locator("#soundGearSelect").select_option("Pedal_MultiPitch")
        page.click("#soundGearApply")
        expect(page.locator('#soundChain [aria-pressed="true"]')).to_contain_text("MultiPitch")
        self.apply_settings_and_close()
        saved = page.evaluate("async () => (await import('/sound-presets-core.js')).readSoundLibrary()[0].tone")
        self.assertEqual(saved["GearList"]["PrePedal1"]["Key"], "Pedal_MultiPitch")

    def test_sound_designer_visual_chain_and_new_preset_workflow(self):
        page = self.page
        page.click("#welcomeSettingsBtn"); self.open_tone_presets()
        expect(page.locator("#settingsApply")).to_have_text("Apply")
        expect(page.get_by_role("button", name="Listen", exact=True)).to_have_count(0)
        expect(page.locator("#soundDraftStatus")).to_have_text("")
        page.click("#soundNew")
        expect(page.locator("#soundName")).to_have_value("Untitled preset")
        expect(page.locator("#soundName")).to_be_focused()
        expect(page.locator("#soundDraftStatus")).to_have_text("Unsaved changes")
        expect(page.locator("#soundChain [data-slot]")).to_have_count(2)
        first = self.preset_id()
        page.fill("#soundName", "New visual rig")
        self.add_sound_effect("pre")
        expect(page.locator('#soundChain [data-slot="PrePedal1"]')).to_have_attribute("aria-pressed", "true")
        expect(page.locator('#soundChain [aria-pressed="true"]')).to_contain_text("Germanium Drive")
        page.click("#soundDuplicate")
        expect(page.locator("#soundName")).to_have_value("New visual rig copy")
        self.assertNotEqual(self.preset_id(), first)
        self.apply_settings_and_close()
        page.click("#welcomeSettingsBtn"); self.open_tone_presets()
        expect(page.locator("#soundDraftStatus")).to_have_text("")
        page.click("#soundNew")
        page.click("#settingsModalClose")
        saved = page.evaluate("async () => (await import('/sound-presets-core.js')).readSoundLibrary()")
        self.assertEqual([entry["tone"]["Name"] for entry in saved], ["New visual rig", "New visual rig copy"])

        page.click("#welcomeSettingsBtn"); self.open_tone_presets()
        self.pick_preset("lead")
        shots = Path(__file__).resolve().parents[1] / "design-shots"
        shots.mkdir(exist_ok=True)
        for theme in ["dark", "light"]:
            page.evaluate("theme => { if (theme === 'light') document.documentElement.dataset.theme = theme; else delete document.documentElement.dataset.theme; }", theme)
            for width, height in [(1440, 900), (1000, 700), (720, 800)]:
                page.set_viewport_size({"width": width, "height": height})
                # Every card must remain reachable, including in a full chain.
                for slot in ["PrePedal1", "Amp", "PostPedal1", "Cabinet", "Rack1", "Rack2"]:
                    page.locator(f'#soundChain [data-slot="{slot}"]').click()
                    expect(page.locator(f'#soundChain [data-slot="{slot}"]')).to_have_attribute("aria-pressed", "true")
                page.locator('#soundChain [data-slot="Amp"]').click()
                self.assertTrue(page.evaluate("""() => {
                    const pane = document.querySelector('#spSounds');
                    const body = pane.closest('.dialog-body');
                    return body.scrollWidth <= body.clientWidth + 1;
                }"""), "The settings body should not overflow horizontally")
                page.screenshot(path=str(shots / f"sound-designer-flow-{theme}-{width}.png"))
        page.click("#settingsModalClose")

    def test_sound_designer_device_scroll_keyboard_focus_and_cross_pane_validation(self):
        page = self.page
        page.set_viewport_size({"width": 720, "height": 800})
        page.click("#welcomeSettingsBtn"); self.open_tone_presets()
        # Switching devices starts at the top of their editor, even when the
        # previous device's last control was being edited.
        expect(page.locator('#soundChain [data-slot="Amp"]')).to_have_attribute("aria-pressed", "true")
        self.assertGreater(page.evaluate("""() => {
            const editor = document.querySelector('.sound-workbench');
            editor.scrollTop = editor.scrollHeight;
            return editor.scrollTop;
        }"""), 0)
        page.locator('#soundChain [data-slot="Rack1"]').click()
        self.assertEqual(page.locator('.sound-workbench').evaluate('(el) => el.scrollTop'), 0)
        # Rebuilding the chain must not lose keyboard focus to the document.
        page.get_by_role("button", name="Add pre effects", exact=True).focus()
        page.keyboard.press("Enter")
        page.click("#soundGearApply")
        expect(page.locator('#soundChain [data-slot="PrePedal1"]')).to_be_focused()
        self.add_sound_effect("pre")
        # Delete removes the focused effect card.
        expect(page.locator('#soundChain [data-slot="PrePedal2"]')).to_be_focused()
        page.keyboard.press("Delete")
        expect(page.locator('#soundChain [data-slot="Amp"]')).to_be_focused()
        # Saving another settings pane must reveal the preset blocking Save.
        page.fill("#soundName", "")
        page.click('[data-settings-pane="general"]')
        page.click("#settingsApply")
        expect(page.locator("#spSounds")).to_be_visible()
        expect(page.locator("#soundName")).to_be_focused()
        expect(page.locator("#soundValidation")).to_contain_text("preset name")
        page.fill("#soundName", "Repaired preset")
        page.mouse.move(0, 0)   # off the error message, which stays while hovered and can cover Apply
        self.apply_settings_and_close()
        expect(page.locator("#settingsModalBackdrop")).to_be_hidden()
        # Validation of a knob on a non-active device must reveal and focus it.
        page.click("#welcomeSettingsBtn"); self.open_tone_presets()
        value = page.get_by_role("spinbutton", name="Amp Loudness 1 value", exact=True)
        value.fill("101")
        page.locator('#soundChain [data-slot="Cabinet"]').click()
        page.click('[data-settings-pane="general"]'); page.click("#settingsApply")
        expect(page.locator("#spSounds")).to_be_visible()
        expect(value).to_be_focused()
        expect(value).to_have_value("101")
        value.fill("42")
        page.mouse.move(0, 0)
        self.apply_settings_and_close()
        expect(page.locator("#settingsModalBackdrop")).to_be_hidden()

    def test_sound_designer_empty_volume_repair_and_duplicate(self):
        page = self.page
        page.click("#welcomeSettingsBtn"); self.open_tone_presets()
        page.fill("#soundVolumeNumber", "")
        key = self.preset_id()
        expect(page.locator("#soundValidation")).to_contain_text("Volume")
        self.pick_preset("bass")
        self.pick_preset(key)
        expect(page.locator("#soundVolumeNumber")).to_have_value("")
        page.click("#settingsApply")
        expect(page.locator("#settingsModalBackdrop")).to_be_visible()
        expect(page.locator("#soundVolumeNumber")).to_have_value("")
        page.locator("#soundVolume").fill("5")
        expect(page.locator("#soundVolumeNumber")).to_have_attribute("aria-invalid", "false")
        expect(page.locator("#soundValidation")).to_be_hidden()
        page.locator("#soundVolumeNumber").fill("5.125")
        expect(page.locator("#soundVolumeNumber")).to_have_attribute("aria-invalid", "false")
        page.click("#soundDuplicate")
        self.apply_settings_and_close()
        saved = page.evaluate("async () => (await import('/sound-presets-core.js')).readSoundLibrary()")
        self.assertEqual(len(saved), 2)
        self.assertTrue(all(float(entry["tone"]["Volume"]) == -5.125 for entry in saved))

    def test_sound_designer_preserves_unavailable_data_and_detects_conflicts(self):
        page = self.page
        page.evaluate("""async () => {
            const {SOUND_BASES, cloneSound, SOUND_LIBRARY_KEY} = await import('/sound-presets-core.js');
            localStorage.setItem(SOUND_LIBRARY_KEY, JSON.stringify([
                {id:'sound_seed', tone:{...cloneSound(SOUND_BASES.clean), Name:'Original'}},
                {id:'sound_future', tone:{Name:'Unsupported future gear', GearList:{}}}
            ]));
        }""")
        page.click("#welcomeSettingsBtn"); self.open_tone_presets()
        expect(page.locator("#soundLibraryWarning")).to_be_visible()
        page.fill("#soundName", "Renamed")
        self.apply_settings_and_close()
        saved = page.evaluate("JSON.parse(localStorage.getItem('cw.soundPresets.v1'))")
        self.assertEqual(saved[0]["tone"]["Name"], "Renamed")
        self.assertEqual(saved[1], {"id": "sound_future", "tone": {"Name": "Unsupported future gear", "GearList": {}}})
        page.click("#welcomeSettingsBtn"); self.open_tone_presets()
        page.fill("#soundName", "Conflicting draft")
        page.evaluate("""() => {
            const list=JSON.parse(localStorage.getItem('cw.soundPresets.v1'));
            list[0].tone.Name='Saved elsewhere'; localStorage.setItem('cw.soundPresets.v1',JSON.stringify(list));
        }""")
        page.click("#settingsApply")
        expect(page.locator("#settingsModalBackdrop")).to_be_visible()
        expect(page.locator("#soundName")).to_have_value("Conflicting draft")
        self.assertEqual(page.evaluate("JSON.parse(localStorage.getItem('cw.soundPresets.v1'))[0].tone.Name"), "Saved elsewhere")
        page.click("#settingsModalClose")
        page.evaluate("localStorage.setItem('cw.soundPresets.v1','broken JSON')")
        page.click("#welcomeSettingsBtn"); self.open_tone_presets()
        page.fill("#soundName", "New draft")
        page.click("#settingsApply")
        expect(page.locator("#settingsModalBackdrop")).to_be_visible()
        self.assertEqual(page.evaluate("localStorage.getItem('cw.soundPresets.v1')"), "broken JSON")

    def test_sound_project_references_follow_library_edits_and_warn_after_delete(self):
        page = self.page
        page.click('#welcomeSettingsBtn'); self.open_tone_presets()
        page.fill('#soundName', 'First version')
        key = self.preset_id()
        self.apply_settings_and_close()
        self.open_reference_project()
        def open_marker():
            page.evaluate("""async () => {
                const {S} = await import('/store.js'); const lane=S.state.editLanes[0];
                (await import('/tone-markers.js')).openToneMarkerPop(600,200,lane.toneMarkers[0],lane);
            }""")
        open_marker(); self.pick_marker_preset(wanted=key)
        page.click('#toneMarkerPopClose')
        self.open_settings('sounds'); self.open_tone_presets()
        page.fill('#soundName', 'Latest version')
        self.apply_settings_and_close()
        open_marker()
        expect(page.locator('#toneMarkerName')).to_have_text('Latest version')
        marker = page.evaluate("async () => (await import('/store.js')).S.state.editLanes[0].toneMarkers[0]")
        self.assertNotIn('toneData', marker)
        page.click('#toneMarkerChange')
        self.assertTrue(all('project copy' not in text for text in self.preset_rows('#toneMarkerPicker').all_text_contents()))
        page.keyboard.press('Escape')
        page.click('#toneMarkerPopClose')
        self.open_settings('sounds'); self.open_tone_presets()
        page.click('#soundDelete'); page.click('#actionConfirmAccept'); self.apply_settings_and_close()
        open_marker()
        expect(page.locator('#toneMarkerName')).to_contain_text('Missing preset')
        expect(page.locator('#toneMarkerEditPreset')).to_be_disabled()

    def test_sound_designer_starting_points_are_directly_editable(self):
        page = self.page
        def slot(key):
            page.locator(f'#soundChain [data-slot="{key}"]').click()
        def named(text):
            page.fill("#soundName", "")
            page.locator("#soundName").press_sequentially(text)
            expect(page.locator("#soundName")).to_be_focused()
            expect(page.locator("#soundName")).to_have_value(text)
        def slider():
            control = page.get_by_role("slider", name="Amp Loudness 1", exact=True)
            control.fill("42")
            control.press("Enter")   # a slider takes the arrows only once opened
            control.press("ArrowRight")
            expect(control).to_have_value("43")
        def amp_number():
            page.get_by_role("spinbutton", name="Amp Loudness 1 value", exact=True).fill("46.5")
        def microphone():
            slot("Cabinet")
            self.pick_sound_mic("Ribbon", "Edge")
        def enum():
            slot("Rack1")
            self.pick_sound_switch("Rack1 Ratio", "20:1")
        def remove():
            slot("PrePedal1"); page.keyboard.press("Delete")
        card = lambda name: page.locator(f'.sound-chain-card:has([data-slot="{name}"])')
        def move():
            card("Rack2").drag_to(card("Rack1"), target_position={"x": 30, "y": 6})
        def bank():
            card("PrePedal1").drag_to(card("PostPedal1"), target_position={"x": 30, "y": 6})
        cases = [
            ("name", "clean", lambda: named("My direct edit"), lambda tone: tone["Name"] == "My direct edit"),
            ("description", "clean", lambda: page.get_by_role("combobox", name="Tag 1", exact=True).select_option(label="Distortion"), lambda tone: tone["ToneDescriptors"] == ["$[35722]DISTORTION"]),
            ("slider", "clean", slider, lambda tone: tone["GearList"]["Amp"]["KnobValues"]["Amp_MarshallPlexi_Loudness1"] == 43),
            ("number", "clean", amp_number, lambda tone: tone["GearList"]["Amp"]["KnobValues"]["Amp_MarshallPlexi_Loudness1"] == 46.5),
            ("volume", "clean", lambda: page.fill("#soundVolumeNumber", "18.5"), lambda tone: float(tone["Volume"]) == -18.5),
            ("amplifier", "clean", lambda: self.pick_sound_gear("Amp_MarshallJCM800"), lambda tone: tone["GearList"]["Amp"]["Key"] == "Amp_MarshallJCM800"),
            ("microphone", "clean", microphone, lambda tone: tone["GearList"]["Cabinet"]["Key"] == "Cab_Marshall1960TV_Ribbon_Edge"),
            ("enum", "bass", enum, lambda tone: tone["GearList"]["Rack1"]["KnobValues"]["Rack_StudioCompressor_Ratio"] == 4),
            ("remove", "lead", remove, lambda tone: "PrePedal1" not in tone["GearList"]),
            ("add", "clean", lambda: self.add_sound_effect("pre"), lambda tone: "PrePedal1" in tone["GearList"]),
            ("reorder", "lead", move, lambda tone: tone["GearList"]["Rack1"]["Key"] == "Rack_StudioChamber"),
            ("relocate", "lead", bank, lambda tone: tone["GearList"]["PostPedal1"]["Key"] == "Pedal_GermaniumDrive"),
            ("reset", "clean", lambda: page.get_by_role("button", name="Amp Loudness 1 default 88", exact=True).click(), lambda tone: tone["GearList"]["Amp"]["KnobValues"]["Amp_MarshallPlexi_Loudness1"] == 88),
            ("add description", "clean", lambda: page.click("#soundAddDescription"), lambda tone: len(tone["ToneDescriptors"]) == 2),
        ]
        for index, (name, base, action, verify) in enumerate(cases):
            with self.subTest(control=name):
                page.click("#welcomeSettingsBtn"); self.open_tone_presets()
                self.pick_preset(base)
                original = page.evaluate("async (base) => (await import('/sound-presets-core.js')).SOUND_BASES[base]", base)
                expect(page.locator("#soundName")).to_be_editable()
                expect(page.get_by_role("combobox", name="Tag 1", exact=True)).to_be_enabled()
                expect(page.locator("#soundGearSelect")).to_be_enabled()
                action()
                key = self.preset_id()
                self.assertTrue(key.startswith("sound_"), name)
                self.apply_settings_and_close()
                library = page.evaluate("async () => (await import('/sound-presets-core.js')).readSoundLibrary()")
                self.assertEqual(len(library), index + 1, "one first edit creates exactly one preset")
                saved = next(entry["tone"] for entry in library if entry["id"] == key)
                self.assertTrue(verify(saved), name)
                self.assertEqual(page.evaluate("async (base) => (await import('/sound-presets-core.js')).SOUND_BASES[base]", base), original)

    def test_sound_designer_automatic_copies_are_discarded_on_cancel(self):
        page = self.page
        page.click("#welcomeSettingsBtn"); self.open_tone_presets()
        page.fill("#soundName", "Discarded automatic copy")
        page.get_by_role("combobox", name="Tag 1", exact=True).select_option(label="Crunch")
        page.click("#settingsModalClose")
        page.reload()
        page.click("#welcomeSettingsBtn"); self.open_tone_presets()
        expect(page.locator("#soundName")).to_have_value("Clean")
        expect(page.get_by_role("combobox", name="Tag 1", exact=True)).to_have_value("$[35720]CLEAN")
        self.assertEqual(page.evaluate("async () => (await import('/sound-presets-core.js')).readSoundLibrary()"), [])

    def test_sound_designer_presets_are_staged_portable_and_exportable(self):
        page = self.page
        page.click("#welcomeSettingsBtn")
        self.open_tone_presets()
        expect(page.locator("#soundName")).to_be_editable()
        page.click("#soundDuplicate")
        page.fill("#soundName", "Test solo")
        page.locator('input[aria-label="Amp Loudness 1"]').fill("42")
        shots = Path(__file__).resolve().parents[1] / "design-shots"
        shots.mkdir(exist_ok=True)
        page.screenshot(path=str(shots / "sound-designer-prototype.png"))
        self.apply_settings_and_close()
        page.reload()
        page.click("#welcomeSettingsBtn")
        self.open_tone_presets()
        expect(page.locator("#soundName")).to_have_value("Test solo")
        page.fill("#soundName", "Discard this edit")
        page.click("#settingsModalClose")
        page.click("#welcomeSettingsBtn")
        self.open_tone_presets()
        expect(page.locator("#soundName")).to_have_value("Test solo")
        page.click("#settingsModalClose")
        self.open_reference_project()
        page.evaluate("""async () => {
            const {S} = await import('/store.js');
            const {openToneMarkerPop} = await import('/tone-markers.js');
            const lane = S.state.editLanes[0];
            openToneMarkerPop(600, 200, lane.toneMarkers[0], lane);
        }""")
        self.pick_marker_preset("Test solo")
        page.click("#toneMarkerPopClose")
        snapshot = page.evaluate("""async () => {
            const {S} = await import('/store.js');
            return S.state.editLanes[0].toneMarkers[0];
        }""")
        self.assertNotIn("toneData", snapshot)
        # A portable project does not depend on this machine's preset library.
        with page.expect_response(lambda response: response.request.method == "POST" and response.url.endswith(f"/api/projects/{self.reference_job}")):
            page.keyboard.press("Control+s")
        saved = page.request.get(f"{self.url}api/projects/{self.reference_job}").json()
        self.assertNotIn("toneData", saved["editLanes"][0]["toneMarkers"][0])
        chart = self.data / "custom-sound.chart"
        chart.write_bytes(self.download("#saveAs").read_bytes())
        self.home()
        page.evaluate("localStorage.removeItem('cw.soundPresets.v1')")
        with page.expect_file_chooser() as chooser:
            page.click("#welcomeOpen")
        chooser.value.set_files(chart)
        expect(page.locator("#lanes .lane-row")).to_be_visible()
        restored = page.evaluate("async () => (await import('/store.js')).S.state.editLanes[0].toneMarkers[0]")
        self.assertEqual(restored["toneData"]["Name"], "Test solo")
        # Backend export accepts precisely the snapshot saved by the UI.
        base, _, _ = rocksmith_builder._arrangement_tones(
            {"toneMarkers": [restored]}, False, "test", "lead", 60, [])
        self.assertEqual(base["Name"], "Test solo")

    def test_sound_designer_effect_banks_and_delete_cancel(self):
        page = self.page
        page.click("#welcomeSettingsBtn")
        self.open_tone_presets()
        self.pick_preset("lead")
        page.click("#soundDuplicate")
        page.fill("#soundName", "Effect test")
        expect(page.get_by_role("button", name="Add pre effects", exact=True)).to_be_disabled()
        page.locator('#soundChain [data-slot="PrePedal1"]').click()
        page.get_by_role("button", name="Remove Germanium Drive from chain", exact=True).click()
        expect(page.get_by_role("button", name="Add pre effects", exact=True)).to_be_enabled()
        self.add_sound_effect("rack")
        self.pick_sound_gear("Rack_StudioCompressor")
        self.apply_settings_and_close()
        expect(page.locator("#settingsModalBackdrop")).to_be_hidden()
        page.click("#welcomeSettingsBtn")
        self.open_tone_presets()
        page.click("#soundDelete")
        page.click("#actionConfirmAccept")
        expect(page.locator("#soundName")).to_be_editable()
        page.click("#settingsModalClose")
        page.click("#welcomeSettingsBtn")
        self.open_tone_presets()
        expect(page.locator("#soundName")).to_have_value("Effect test")
        # Switching to a bass starting point keeps the same editing workflow.
        self.pick_preset("bass")
        page.click("#settingsModalClose")

    def test_sound_designer_full_native_devices_mics_enums_and_chain(self):
        page = self.page
        page.click("#welcomeSettingsBtn")
        self.open_tone_presets()
        page.click("#soundDuplicate")
        page.fill("#soundName", "Native rig")
        self.assertEqual(page.locator("#soundGearSelect option").count(), 63)
        self.replace_selected_device()
        page.fill("#soundGearSearch", "JCM800")
        self.pick_sound_gear("Amp_MarshallJCM800")
        gain = page.get_by_role("spinbutton", name="Amp PreAmp value", exact=True)
        gain.fill("46.5")
        expect(gain).to_have_value("46.5")
        gain.fill("101")
        expect(page.locator("#soundValidation")).to_contain_text("PreAmp")
        page.click("#settingsApply")
        expect(page.locator("#settingsModalBackdrop")).to_be_visible()
        expect(page.locator("#soundValidation")).to_contain_text("PreAmp")
        page.get_by_role("spinbutton", name="Amp PreAmp value", exact=True).fill("46.5")
        expect(page.locator("#soundValidation")).to_be_hidden()
        page.locator('#soundChain [data-slot="Cabinet"]').click()
        self.assertEqual(page.locator("#soundGearSelect option").count(), 58)
        self.pick_sound_gear("Cab_Marshall1936_57_Cone")
        self.pick_sound_mic("Ribbon", "Off Axis")
        page.locator('#soundChain [data-slot="Rack1"]').click()
        self.assertEqual(page.locator("#soundGearSelect option").count(), 17)
        self.pick_sound_gear("Rack_StudioCompressor")
        self.pick_sound_switch("Rack1 Ratio", "8:1")
        self.add_sound_effect("pre")
        self.assertEqual(page.locator("#soundGearSelect option").count(), 83)
        self.pick_sound_gear("Pedal_MultiPitch")
        page.get_by_role("spinbutton", name="PrePedal1 Pitch 1 value", exact=True).fill("-7.5")
        page.locator('.sound-chain-card:has([data-slot="PrePedal1"])').drag_to(
            page.locator('[data-bank="PostPedal"] > .section-head'))
        expect(page.get_by_role("spinbutton", name="PostPedal1 Pitch 1 value", exact=True)).to_have_value("-7.5")
        self.add_sound_effect("loop")
        page.locator('.sound-chain-card:has([data-slot="PostPedal2"])').drag_to(
            page.locator('.sound-chain-card:has([data-slot="PostPedal1"])'), target_position={"x": 30, "y": 6})
        expect(page.locator("#soundGearSelect")).to_have_value("Pedal_GermaniumDrive")
        page.locator('#soundChain [data-slot="PostPedal2"]').click()
        expect(page.get_by_role("spinbutton", name="PostPedal2 Pitch 1 value", exact=True)).to_have_value("-7.5")
        page.click("#soundAddDescription")
        page.get_by_role("combobox", name="Tag 2", exact=True).select_option(label="High Gain")
        page.get_by_role("spinbutton", name="Tone volume value", exact=True).fill("18.5")
        self.apply_settings_and_close()
        page.reload()
        page.click("#welcomeSettingsBtn")
        self.open_tone_presets()
        expect(page.locator("#soundName")).to_have_value("Native rig")
        saved = page.evaluate("async () => (await import('/sound-presets-core.js')).readSoundLibrary()[0].tone")
        self.assertEqual(saved["GearList"]["Cabinet"]["Key"], "Cab_Marshall1936_Ribbon_OffAxis")
        self.assertEqual(saved["GearList"]["Rack1"]["KnobValues"]["Rack_StudioCompressor_Ratio"], 3)
        self.assertEqual(saved["GearList"]["PostPedal2"]["KnobValues"]["Pedal_MultiPitch_Pitch1"], -7.5)
        self.assertEqual(saved["GearList"]["Amp"]["KnobValues"]["Amp_MarshallJCM800_Gain"], 46.5)
        self.assertEqual(float(saved["Volume"]), -18.5)
        self.assertIn("$[35755]HIGH GAIN", saved["ToneDescriptors"])
        base, _, _ = rocksmith_builder._arrangement_tones({"toneMarkers": [{"t": 0, "tone": "sound_test", "toneData": saved}]}, False, "test", "lead", 60, [])
        self.assertEqual(base["GearList"], saved["GearList"])

    def test_trace_accepts_cells_shorter_than_fifty_ms(self):
        self.open_reference_project()
        result = self.page.evaluate("""async () => {
            const { S } = await import('/store.js');
            const { bpmInput, offsetInput, tsDenInput, traceSnapInput } = await import('/dom.js');
            const { setSubdiv } = await import('/grid-controls.js');
            const { gridStep } = await import('/grid-read.js');
            const { syncRowHeight, xOf, yOf } = await import('/geometry.js');
            const { notesFromTrace, prepareSpectSample } = await import('/tracing.js');
            bpmInput.value = '173'; offsetInput.value = '0'; tsDenInput.value = '4';
            setSubdiv(8);
            S.state.spec = { midi_low: 24, midi_high: 96 };
            syncRowHeight();
            const image = document.createElement('canvas');
            image.width = 500; image.height = 73;
            const ctx = image.getContext('2d');
            ctx.fillStyle = '#ffffff'; ctx.fillRect(0, 0, 500, 73);
            S.spectImg = image; prepareSpectSample();
            const step = gridStep(), y = yOf(60) + S.state.rowH / 2;
            const trace = (cells) => [[xOf(step * 8), y], [xOf(step * (8 + cells)), y]];
            const trials = [];
            for (const snap of [true, false]) {
                traceSnapInput.checked = snap;
                trials.push({ single: notesFromTrace(trace(1)), long: notesFromTrace(trace(8)) });
            }
            traceSnapInput.checked = false;
            const changing = notesFromTrace([
                [xOf(step * 8), y], [xOf(step * 9), y],
                [xOf(step * 9), y - S.state.rowH], [xOf(step * 10), y - S.state.rowH]
            ]);
            return { step, trials, changing };
        }""")
        self.assertLess(result['step'], 0.05)
        for trial in result['trials']:
            for key, cells in [('single', 1), ('long', 8)]:
                self.assertEqual(len(trial[key]), 1)
                note = trial[key][0]
                self.assertAlmostEqual(note['end'] - note['start'], result['step'] * cells)
        self.assertEqual([n['pitch'] for n in result['changing']], [60, 61])
        for note in result['changing']:
            self.assertAlmostEqual(note['end'] - note['start'], result['step'])

    def fretboard_chord_boxes(self):
        return self.page.evaluate("""async () => {
            const {drawFretboard} = await import('/fretboard.js');
            const canvas = document.querySelector('#fretboard'), ctx = canvas.getContext('2d');
            for (let i=0; i<300; i++) {
                const boxes=[], original=ctx.roundRect;
                ctx.roundRect=function(x,y,w,h,...rest) {
                    if (Math.abs(this.lineWidth-1.8)<1e-3 && rest[0] === 8) boxes.push([x+w/2,y+h/2]);
                    return original.call(this,x,y,w,h,...rest);
                };
                try {drawFretboard();} finally {ctx.roundRect=original;}
                if (boxes.length) {
                    const r=canvas.getBoundingClientRect();
                    return boxes.map(([x,y])=>[x+r.left,y+r.top]);
                }
                await new Promise(requestAnimationFrame);
            }
            return [];
        }""")

    def fretboard_hover_points(self, time=2):
        page = self.page
        page.emulate_media(reduced_motion="reduce")
        page.evaluate("""async t => {
            (await import('/store.js')).setSelection(new Set());
            (await import('/playback.js')).seekPlayback(t);
            (await import('/fretboard.js')).setFretboardVisible(true);
            await (await import('/lane-fingering.js')).laneFingering((await import('/store.js')).S.state.editLanes[0]);
            await new Promise(requestAnimationFrame);
        }""", time)
        expect(page.locator('#fretboardBusy')).to_be_hidden()
        return page.evaluate("""async () => {
            const { drawFretboard } = await import('/fretboard.js');
            const canvas = document.querySelector('#fretboard'), ctx = canvas.getContext('2d');
            const original = ctx.fillText, labels = [];
            ctx.fillText = function(text, x, y, ...args) {
                labels.push({ text: String(text), x, y, baseline: this.textBaseline });
                return original.call(this, text, x, y, ...args);
            };
            try { drawFretboard(); } finally { ctx.fillText = original; }
            const rect = canvas.getBoundingClientRect();
            const digit = labels.find(l => /^[1-4]$/.test(l.text) && l.baseline === 'middle');
            const tuning = labels.find(l => l.text === 'E2'), high = labels.find(l => l.text === 'E4');
            const { S } = await import('/store.js');
            const { laneFingering } = await import('/lane-fingering.js');
            const { fretboardFor, fretCentre, boardHalfWidthAt } = await import('/fretboard-core.js');
            const lane = S.state.editLanes[0], hand = await laneFingering(lane), spec = fretboardFor(lane.instrument);
            const current = hand.notes.find(n => n.start <= (S.scoreTime || 0) && n.end > (S.scoreTime || 0));
            const seat = hand.seats.get(current), scale = (tuning.y - high.y) / spec.spreadAtNut;
            const originX = tuning.x + 8 + spec.nutDepth * scale, mid = (tuning.y + high.y) / 2;
            const anchorMm = fretCentre(seat, spec);
            return { note: [rect.left + digit.x, rect.top + digit.y],
                anchor: [rect.left + originX + anchorMm * scale,
                    rect.top + mid + boardHalfWidthAt(anchorMm, spec) * scale * 0.9],
                nut: [rect.left + tuning.x + 11, rect.top + mid] };
        }""")

    def test_fretboard_grip_visibility_and_panel_visibility(self):
        self.open_reference_project()
        page = self.page
        points = self.fretboard_hover_points()
        checkbox = page.get_by_label('Show grips', exact=True)
        checkbox.uncheck()
        expect(checkbox).not_to_be_checked()
        checkbox.check()
        expect(checkbox).to_be_checked()
        page.evaluate('document.activeElement.blur()')
        page.mouse.move(30, 30)
        expect(page.locator('#fretboardPin')).to_be_visible()
        page.locator('#fretboardChevron').click()
        expect(page.locator('#fretboardPin')).to_be_hidden()
        expect(page.locator('#fretboardPanel')).to_have_attribute('data-collapsed', '')
        page.mouse.move(*points['nut'])
        expect(page.locator('#fretboardPin')).to_be_hidden()
        page.locator('#fretboardChevron').click()
        expect(page.locator('#fretboardPin')).to_be_visible()
        page.keyboard.press('Escape')
        expect(page.locator('#fretboardPin')).to_be_visible()
        expect(page.locator('#fretboardPanel')).to_have_attribute('data-editing', '')

    def test_fretboard_single_note_shows_every_position_as_rings(self):
        self.open_reference_project()
        page = self.page
        points = self.fretboard_hover_points()
        before = page.evaluate("async () => JSON.stringify((await import('/store.js')).S.state.editLanes[0].notes)")
        page.mouse.click(*points['note'])
        rings = page.evaluate("""async () => {
            const { drawFretboard } = await import('/fretboard.js');
            const canvas = document.querySelector('#fretboard'), ctx = canvas.getContext('2d');
            const arc = ctx.arc, stroke = ctx.stroke, out = [];
            let last = null;
            ctx.arc = function(x, y, ...rest) { last = [x, y]; return arc.call(this, x, y, ...rest); };
            ctx.stroke = function(...a) { if (last && Math.abs(this.lineWidth - 1.8) < 1e-3) out.push(last); last = null; return stroke.apply(this, a); };
            try { drawFretboard(); } finally { ctx.arc = arc; ctx.stroke = stroke; }
            const r = canvas.getBoundingClientRect();
            return out.map(([x, y]) => [r.left + x, r.top + y]);
        }""")
        self.assertEqual(len(rings), 2)
        page.mouse.move(*rings[1])
        expect(page.locator('#fretboardPanel')).to_have_attribute('data-alternative-count', '1')
        page.mouse.move(30, 30)
        expect(page.locator('#fretboardPanel')).to_have_attribute('data-alternative-count', '0')
        page.mouse.click(*rings[1])
        moved = page.evaluate("async () => JSON.stringify((await import('/store.js')).S.state.editLanes[0].notes)")
        self.assertNotEqual(moved, before)
        page.keyboard.press('Control+z')
        self.assertEqual(page.evaluate("async () => JSON.stringify((await import('/store.js')).S.state.editLanes[0].notes)"), before)

    def test_capo_stays_in_layer_settings(self):
        self.open_reference_project()
        page = self.page
        self.fretboard_hover_points()
        pitches = page.evaluate("async () => (await import('/store.js')).S.state.editLanes[0].notes.map(n => n.pitch)")
        page.hover('#lanes .lane-row')
        page.click('#lanes .lane-row .edit-btn')
        page.select_option('#layerCapo', '2')
        self.assertEqual(page.evaluate("async () => (await import('/store.js')).S.state.editLanes[0].capo"), 2)
        self.assertEqual(page.evaluate("async () => (await import('/store.js')).S.state.editLanes[0].notes.map(n => n.pitch)"), pitches)
        expect(page.locator('#fretboardCapoList')).to_have_count(0)
        page.click('#settingsClose')

    def test_marker_flags_snap_to_note_subdivisions(self):
        self.open_reference_project()
        page = self.page
        result = page.evaluate("""async () => {
            const { S } = await import('/store.js');
            const { snap, snapBar, snapBeat } = await import('/grid-read.js');
            const { addMarker } = await import('/grid.js');
            const { railMenuItems } = await import('/marker-rails.js');
            const { closeSectionMarkerPop } = await import('/section-markers.js');
            const time = 3.31, expected = snap(time), expectedBar = snapBar(time), expectedBeat = snapBeat(time);
            railMenuItems(time,400,200).find(item => item.label === 'Add section marker').fn();
            closeSectionMarkerPop();
            const section = S.state.sectionMarkers.find(marker => Math.abs(marker.t-expectedBar)<1e-5);
            const phrase = (await import('/phrase-markers.js')).snapPhraseTime(time);
            const tempo = addMarker(time);
            return {expected,expectedBar,expectedBeat,section:section?.t,phrase,tempo:tempo.t};
        }""")
        self.assertEqual(result['section'], result['expectedBar'])
        self.assertEqual(result['phrase'], result['expectedBeat'])
        self.assertEqual(result['tempo'], result['expected'])

    def test_marker_flag_hover_uses_grab_cursor(self):
        self.open_reference_project()
        page = self.page
        points = page.evaluate("""async () => {
            const { addMarker } = await import('/grid.js');
            const { railMenuItems, railBand } = await import('/marker-rails.js');
            addMarker(3);
            for (const [label, module, close] of [
                ['Add section marker','section-markers','closeSectionMarkerPop'],
                ['Add phrase boundary','phrase-markers','closePhraseMarkerPop'],
                ['Add tone switch','tone-markers','closeToneMarkerPop']]) {
                railMenuItems(3,400,200).find(item => item.label === label).fn();
                (await import('/'+module+'.js'))[close]();
            }
            (await import('/repaint.js')).drawNow();
            const { xOf } = await import('/geometry.js');
            const rect = document.querySelector('#stage').getBoundingClientRect();
            const scroll = document.querySelector('#scroll');
            return [10,...['section','phrase','tone'].map(id => railBand(id).y+10)]
                .map(y => [rect.left+xOf(3)-scroll.scrollLeft+8,rect.top+y]);
        }""")
        for point in points:
            page.mouse.move(*point)
            expect(page.locator('#stage')).to_have_css('cursor','grab')

    def test_phrase_boundary_drag_moves_freely_and_snaps_on_release(self):
        self.open_reference_project()
        page = self.page
        start = page.evaluate("""async () => {
            const { railMenuItems, railBand } = await import('/marker-rails.js');
            const { xOf } = await import('/geometry.js');
            railMenuItems(3,400,200).find(item => item.label === 'Add phrase boundary').fn();
            (await import('/phrase-markers.js')).closePhraseMarkerPop();
            (await import('/repaint.js')).drawNow();
            const rect = document.querySelector('#stage').getBoundingClientRect();
            const scroll = document.querySelector('#scroll');
            return [rect.left + xOf(3) - scroll.scrollLeft + 8, rect.top + railBand('phrase').y + 10];
        }""")
        page.mouse.move(*start)
        page.mouse.down()
        page.mouse.move(start[0] + 23, start[1], steps=5)
        mid = page.evaluate("""async () => {
            const { S } = await import('/store.js');
            const { snapBeat } = await import('/grid-read.js');
            const lane = S.state.editLanes.find(l => l.active) || S.state.editLanes[0];
            const t = lane.phraseBoundaries.at(-1).t;
            return { t, snapped: snapBeat(t) };
        }""")
        self.assertGreater(abs(mid['t'] - mid['snapped']), 1e-4, 'moves freely while held')
        page.mouse.up()
        end = page.evaluate("""async () => {
            const { S } = await import('/store.js');
            const { snapBeat } = await import('/grid-read.js');
            const lane = S.state.editLanes.find(l => l.active) || S.state.editLanes[0];
            const t = lane.phraseBoundaries.at(-1).t;
            return { t, snapped: snapBeat(t) };
        }""")
        self.assertAlmostEqual(end['t'], end['snapped'], places=5)

    def test_marker_flags_drag_freely_with_an_outline_where_they_land(self):
        self.open_reference_project()
        page = self.page
        for kind, label, module, close in [
                ('section', 'Add section marker', 'section-markers', 'closeSectionMarkerPop'),
                ('phrase', 'Add phrase boundary', 'phrase-markers', 'closePhraseMarkerPop'),
                ('tone', 'Add tone switch', 'tone-markers', 'closeToneMarkerPop')]:
            with self.subTest(kind=kind):
                start = page.evaluate("""async ([kind, label, module, close]) => {
                    const { railMenuItems, railBand } = await import('/marker-rails.js');
                    const { xOf } = await import('/geometry.js');
                    railMenuItems(3,400,200).find(item => item.label === label).fn();
                    (await import('/'+module+'.js'))[close]();
                    (await import('/repaint.js')).drawNow();
                    const rect = document.querySelector('#stage').getBoundingClientRect();
                    const scroll = document.querySelector('#scroll');
                    const { S } = await import('/store.js');
                    const lane = S.state.editLanes.find(l => l.active) || S.state.editLanes[0];
                    const list = kind === 'section' ? S.state.sectionMarkers : kind === 'phrase' ? lane.phraseBoundaries : lane.toneMarkers;
                    const at = list.find(m => m.sectionType !== 'end' && Math.abs(m.t - 3) < 3).t;   // it snaps on creation
                    return [rect.left + xOf(at) - scroll.scrollLeft + 8, rect.top + railBand(kind).y + 10];
                }""", [kind, label, module, close])
                page.mouse.move(*start)
                page.mouse.down()
                page.mouse.move(start[0] + 23, start[1], steps=5)
                mid = page.evaluate("""async (kind) => {
                    const { S } = await import('/store.js');
                    const { dragGhostTime } = await import('/marker-rails.js');
                    const lane = S.state.editLanes.find(l => l.active) || S.state.editLanes[0];
                    const list = kind === 'section' ? S.state.sectionMarkers : kind === 'phrase' ? lane.phraseBoundaries : lane.toneMarkers;
                    const flag = list.find(m => m.sectionType !== 'end' && Math.abs(m.t - 3) < 3);
                    return { t: flag.t, ghost: dragGhostTime(kind, flag.id), id: flag.id };
                }""", kind)
                self.assertIsNotNone(mid['ghost'], 'an outline shows where it will land')
                self.assertGreater(abs(mid['t'] - mid['ghost']), 1e-4, 'the flag itself is free')
                page.mouse.up()
                end = page.evaluate("""async ([kind, id]) => {
                    const { S } = await import('/store.js');
                    const { dragGhostTime } = await import('/marker-rails.js');
                    const lane = S.state.editLanes.find(l => l.active) || S.state.editLanes[0];
                    const list = kind === 'section' ? S.state.sectionMarkers : kind === 'phrase' ? lane.phraseBoundaries : lane.toneMarkers;
                    return { t: list.find(m => m.id === id).t, ghost: dragGhostTime(kind, id) };
                }""", [kind, mid['id']])
                self.assertIsNone(end['ghost'], 'the outline goes away on release')
                self.assertAlmostEqual(end['t'], mid['ghost'], places=5, msg='it lands where the outline was')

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

    def test_grid_flags_control_selection_and_resize(self):
        self.open_reference_project()
        page = self.page
        points = page.evaluate("""async () => {
            const { S, setSelection } = await import('/store.js');
            const { xOf, yOf } = await import('/geometry.js');
            const { snap, snapBeat } = await import('/grid-read.js');
            const { snapPhraseTime } = await import('/phrase-markers.js');
            const lane = S.state.editLanes[0];
            lane.notes = [{id:'left',start:2,end:3,pitch:60}, {id:'right',start:3,end:4,pitch:60}];
            lane.refBoxes = {}; S.toolMode = 'select'; setSelection(new Set());
            (await import('/repaint.js')).drawNow();
            const rect = document.querySelector('#stage').getBoundingClientRect();
            const scroll = document.querySelector('#scroll');
            const point = t => [rect.left + xOf(t) - scroll.scrollLeft,
                rect.top + yOf(60) + S.state.rowH/2 - scroll.scrollTop];
            return {left:point(2.5),right:point(3.5),
                edgePoint:point(3),target:point(3.5),snap:snapBeat(2.31),phrase:snapPhraseTime(2.31)};
        }""")
        self.assertEqual(points['snap'], points['phrase'])
        page.keyboard.down('Control')
        page.mouse.click(*points['left'])
        page.mouse.click(*points['right'])
        self.assertEqual(page.evaluate("async () => (await import('/store.js')).S.selection.size"), 2)
        page.mouse.click(*points['left'])
        self.assertEqual(page.evaluate("async () => [...(await import('/store.js')).S.selection].map(n=>n.id)"), ['right'])
        page.keyboard.up('Control')
        page.mouse.click(*points['left'])
        # Stay just inside the left note's edge rather than hitting the next attack.
        page.mouse.move(points['edgePoint'][0]-2, points['edgePoint'][1])
        page.mouse.down()
        page.mouse.move(*points['target'], steps=8)
        page.mouse.up()
        times = page.evaluate("async () => (await import('/store.js')).S.state.editLanes[0].notes.map(n=>[n.start,n.end])")
        self.assertEqual(times, [[2,3.5],[3.5,4]])
        page.keyboard.press('Control+z')
        self.assertEqual(page.evaluate("async () => (await import('/store.js')).S.state.editLanes[0].notes.map(n=>[n.start,n.end])"), [[2,3],[3,4]])

    def test_fretboard_toolbar_light_mode_and_responsive_layout(self):
        page = self.page
        bundle = self.data / 'toolbar-showcase.chart'
        with zipfile.ZipFile(bundle, 'w') as archive:
            archive.write(Path(__file__).resolve().parents[1] / 'examples/chord-showcase/project.json', 'project.json')
        with page.expect_file_chooser() as chooser: page.click('#welcomeOpen')
        chooser.value.set_files(bundle)
        expect(page.locator('#lanes .lane-row')).to_be_visible()
        self.fretboard_hover_points(80)
        page.evaluate("() => { const theme = document.querySelector('input[name=theme][value=light]'); theme.checked = true; theme.dispatchEvent(new Event('input', {bubbles: true})); }")
        expect(page.locator('#fretboardBusy')).to_be_hidden()
        for width, height in [(1920,1080), (1280,1024), (1024,768), (900,1100)]:
            page.set_viewport_size({'width':width, 'height':height})
            page.evaluate('() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))')
            geometry = page.evaluate("""async () => {
                const canvas = document.querySelector('#fretboard'), ctx = canvas.getContext('2d');
                const original = ctx.fillText, xs = [];
                ctx.fillText = function(text, x, y, ...args) {
                    if (this.textBaseline === 'top' && ['3','21'].includes(String(text))) xs.push(x);
                    return original.call(this, text, x, y, ...args);
                };
                try { (await import('/fretboard.js')).drawFretboard(); } finally { ctx.fillText = original; }
                const stage = canvas.getBoundingClientRect(), controls = document.querySelector('#fretboardControls').getBoundingClientRect();
                const cells=[...document.querySelector('#fretboardHandPositions').children].map(el=>el.getBoundingClientRect());
                return {width:stage.width, span:cells.at(-1).right-cells[1].left, bottom:stage.bottom, controlsTop:controls.top,
                    shapeGrouped:document.querySelector('#fretboardShape').parentElement === document.querySelector('#fretboardShapeActions')};
            }""")
            self.assertGreater(geometry['span'], geometry['width'] * .65, (width, height, geometry))
            self.assertLessEqual(geometry['bottom'], geometry['controlsTop'] + 1, geometry)
            self.assertTrue(geometry['shapeGrouped'])
            shot = Path(__file__).resolve().parents[1] / '.runs' / f'fretboard-toolbar-{width}x{height}.png'
            shot.parent.mkdir(exist_ok=True)
            page.locator('#fretboardPanel').screenshot(path=str(shot))
        page.set_viewport_size({'width':1440, 'height':900})
        audit_script = """() => {
            const ctx = document.createElement('canvas').getContext('2d');
            const rgb = s => { ctx.clearRect(0,0,1,1); ctx.fillStyle=s; ctx.fillRect(0,0,1,1); const c=[...ctx.getImageData(0,0,1,1).data]; return [...c.slice(0,3),c[3]/255]; };
            const over = (a,b) => a.slice(0,3).map((v,i)=>v*a[3]+b[i]*(1-a[3]));
            const lum = c => c.map(v=>{v/=255; return v<=.04045?v/12.92:((v+.055)/1.055)**2.4;}).reduce((v,x,i)=>v+x*[.2126,.7152,.0722][i],0);
            return [...document.querySelectorAll('button')].filter(el=>!el.disabled && el.getClientRects().length && getComputedStyle(el).visibility==='visible').map(el=>{
                const chain=[]; for(let p=el;p;p=p.parentElement) chain.push(rgb(getComputedStyle(p).backgroundColor));
                let bg=[255,255,255]; for(const c of chain.reverse()) bg=over(c,bg);
                const text=over(rgb(getComputedStyle(el).color),bg), a=lum(text),b=lum(bg);
                const visibleText = [...el.childNodes].some(n => n.nodeType===3 ? n.textContent.trim() : n.textContent.trim() && n.getClientRects().length && Number(getComputedStyle(n).opacity)>0);
                return {id:el.id||el.getAttribute('aria-label'),text:visibleText?el.textContent.trim().slice(0,40):'',ratio:(Math.max(a,b)+.05)/(Math.min(a,b)+.05)};
            }).filter(x=>x.ratio < (x.text?4.5:3));
        }"""
        # Audit the current controls in both hover and engaged states.
        page.locator('#fretboardHandPositions .is-allowed').first.hover()
        self.assertEqual(page.evaluate(audit_script), [], 'Hovered light-mode buttons need readable foregrounds')
        page.locator('#fretboardShape').click()
        page.locator('#fretboardShape').hover()
        self.assertEqual(page.evaluate(audit_script), [], 'Engaged light-mode buttons need readable foregrounds')
        page.keyboard.press('Escape')
        page.mouse.move(5,5)
        self.assertEqual(page.evaluate(audit_script), [], 'Visible light-mode buttons need readable foregrounds')
        self.open_settings('fretboard')
        self.assertEqual(page.evaluate(audit_script), [], 'Light-mode settings buttons need readable foregrounds')
        page.click('#settingsModalClose')

    def test_custom_shape_only_shows_draft_notes_and_supports_revisiting(self):
        page = self.page
        bundle = self.data / 'custom-shape-showcase.chart'
        with zipfile.ZipFile(bundle, 'w') as archive:
            archive.write(Path(__file__).resolve().parents[1] / 'examples/chord-showcase/project.json', 'project.json')
        with page.expect_file_chooser() as chooser: page.click('#welcomeOpen')
        chooser.value.set_files(bundle)
        expect(page.locator('#lanes .lane-row')).to_be_visible()
        self.fretboard_hover_points(80)
        original = page.evaluate("async () => JSON.stringify((await import('/store.js')).S.state.editLanes[0].notes)")
        expect(page.locator('#fretboardBusy')).to_be_hidden()
        page.locator('#fretboardShape').click()
        expect(page.locator('#fretboardShape')).to_have_text('Cancel')
        expect(page.locator('#fretboardApply')).to_have_text('Done')
        expect(page.locator('#fretboardApply')).to_be_disabled()
        for selector in ['#fretboardSetup','#fretboardHandPositions','#fretboardInfluence']:
            expect(page.locator(selector)).to_be_hidden()

        def painted():
            return page.evaluate("""async () => {
                const canvas=document.querySelector('#fretboard'), ctx=canvas.getContext('2d');
                const original={begin:ctx.beginPath,arc:ctx.arc,stroke:ctx.stroke,text:ctx.fillText};
                const rings=[],notes=[],tuning={}; let arc=null;
                ctx.beginPath=function(...a){arc=null;return original.begin.apply(this,a);};
                ctx.arc=function(x,y,r,...a){arc={x,y,r};return original.arc.call(this,x,y,r,...a);};
                ctx.stroke=function(...a){if(arc)rings.push(arc);return original.stroke.apply(this,a);};
                ctx.fillText=function(text,x,y,...a){
                    if(this.textBaseline==='middle' && /^[A-G]#?[0-9]$/.test(String(text))) {
                        if(this.textAlign==='right') tuning[text]={x,y}; else notes.push(text);
                    }
                    return original.text.call(this,text,x,y,...a);
                };
                try{(await import('/fretboard.js')).drawFretboard();}finally{ctx.beginPath=original.begin;ctx.arc=original.arc;ctx.stroke=original.stroke;ctx.fillText=original.text;}
                const rect=canvas.getBoundingClientRect();
                return {rings,notes,tuning,left:rect.left,top:rect.top};
            }""")

        def pick(string, fret):
            sample = painted()
            point = page.evaluate("""async ({sample,string,fret}) => {
                const {fretboardFor,fretCentre,stringOffsetAt}=await import('/fretboard-core.js');
                const s=fretboardFor('electric'), lo=sample.tuning.E2, hi=sample.tuning.E4;
                const scale=(lo.y-hi.y)/s.spreadAtNut, mm=fretCentre(fret,s);
                return [sample.left+lo.x+8+s.nutDepth*scale+mm*scale,
                    sample.top+(lo.y+hi.y)/2+stringOffsetAt(string,Math.max(0,mm),s)*scale];
            }""", {'sample':sample,'string':string,'fret':fret})
            page.mouse.click(*point)

        self.assertEqual(set(painted()['notes']), {'A2'})
        self.assertEqual(len(painted()['rings']), 2, 'Only the two A2 placements may be outlined; no original-chord ghosts')
        expect(page.locator('#fretboardName')).to_have_text('1 / 3 \u00b7 A2')
        page.locator('#fretboardShapeNext').click()
        expect(page.locator('#fretboardName')).to_have_text('2 / 3 \u00b7 G3')
        page.locator('#fretboardShapePrev').click()
        pick(4,0)
        expect(page.locator('#fretboardName')).to_have_text('2 / 3 \u00b7 G3')
        self.assertEqual(set(painted()['notes']), {'A2','G3'})
        pick(3,5)
        expect(page.locator('#fretboardName')).to_have_text('3 / 3 \u00b7 C4')
        pick(2,5)
        expect(page.locator('#fretboardApply')).to_be_enabled()
        page.locator('#fretboardShapePrev').click()
        expect(page.locator('#fretboardName')).to_have_text('2 / 3 \u00b7 G3')
        page.locator('#fretboardShapePrev').click()
        self.assertEqual(len(painted()['rings']), 2, 'Returning to a note must allow its current string again')
        pick(5,5)
        expect(page.locator('#fretboardApply')).to_be_enabled()
        pick(4,0)
        pick(2,5)  # A previously placed note is selectable without clearing it.
        expect(page.locator('#fretboardName')).to_have_text('3 / 3 \u00b7 C4')
        expect(page.locator('#fretboardApply')).to_be_enabled()
        self.assertEqual(page.evaluate("async () => JSON.stringify((await import('/store.js')).S.state.editLanes[0].notes)"), original)
        shot=Path(__file__).resolve().parents[1]/'.runs'/'custom-shape-navigation.png'
        page.locator('#fretboardPanel').screenshot(path=str(shot))
        page.locator('#fretboardShape').click()
        expect(page.locator('#fretboardShape')).to_have_text('Custom grip')
        expect(page.locator('#fretboardSetup')).to_be_visible()
        self.assertEqual(page.evaluate("async () => JSON.stringify((await import('/store.js')).S.state.editLanes[0].notes)"), original)
        page.locator('#fretboardShape').click()
        pick(4,0);pick(3,5);pick(2,5)
        page.locator('#fretboardApply').click()
        expect(page.locator('#fretboardSetup')).to_be_visible()
        expect(page.locator('#fretboardShape')).to_have_text('Custom grip')
        actual=page.evaluate("async () => (await import('/store.js')).S.state.editLanes[0].notes.find(n=>n.start===80&&n.pitch===45).pos")
        self.assertEqual((actual['string'],actual['fret']), (4,0))
        page.keyboard.press('Control+z')
        self.assertEqual(page.evaluate("async () => JSON.stringify((await import('/store.js')).S.state.editLanes[0].notes)"), original)

    def test_fretboard_label_choices_and_custom_shape_targets(self):
        page = self.page
        bundle = self.data / 'label-showcase.chart'
        with zipfile.ZipFile(bundle, 'w') as archive:
            archive.write(Path(__file__).resolve().parents[1] / 'examples/chord-showcase/project.json', 'project.json')
        with page.expect_file_chooser() as chooser: page.click('#welcomeOpen')
        chooser.value.set_files(bundle)
        expect(page.locator('#lanes .lane-row')).to_be_visible()
        self.fretboard_hover_points(20)

        def painted_labels():
            return page.evaluate("""async () => {
                const { UI_PAINT: paint } = await import('/stage-paint.js');
                const ctx = document.querySelector('#fretboard').getContext('2d');
                const original = ctx.fillText, stroke = ctx.stroke, roundRect = ctx.roundRect;
                const fingers = [], notes = [], inks = [], noteInks = [], noteX = {}, fingerX = [], dotted = [], boxes = [];
                ctx.roundRect = function(x, y, w, h, ...args) {
                    if (w > 9 && w < 40 && h < 20) boxes.push({x, y, w, h});   // not the open strings' 7 px caps
                    return roundRect.call(this, x, y, w, h, ...args);
                };
                ctx.stroke = function(...args) {
                    if (this.getLineDash().length) dotted.push(this.getLineDash());
                    return stroke.apply(this, args);
                };
                ctx.fillText = function(text, x, y, ...args) {
                    if (this.textBaseline === 'middle' && this.globalAlpha > .9) {
                        if (/^[1-4]$/.test(String(text))) { fingers.push(text); fingerX.push(x); inks.push(this.fillStyle); }
                        if (/^[A-G]#?[0-9]$/.test(String(text)) && ['#0f1012', '#edeef0', paint.text].includes(this.fillStyle)) {
                            notes.push(text); noteInks.push(this.fillStyle); noteX[text] = x;
                        }
                    }
                    return original.call(this, text, x, y, ...args);
                };
                try { (await import('/fretboard.js')).drawFretboard(); } finally { ctx.fillText = original; ctx.stroke = stroke; ctx.roundRect = roundRect; }
                return {fingers, notes, inks, noteInks, noteX, fingerX, dotted, boxes, textInk: paint.text};
            }""")

        self.open_settings('fretboard')
        expect(page.locator('input[name=fretboardLabels][value=both]')).to_be_checked()
        expect(page.locator('#fretboardSettingsPreview')).to_be_visible()
        self.assertEqual(page.locator('input[name=fretboardLabels]').count(), 4)
        shot = Path(__file__).resolve().parents[1] / '.runs' / 'fretboard-label-settings.png'
        shot.parent.mkdir(exist_ok=True)
        page.locator('#settingsModal').screenshot(path=str(shot))
        for mode, fingers, notes in [('fingers', 3, 0), ('notes', 0, 6), ('both', 3, 6), ('none', 0, 0)]:
            page.locator(f'input[name=fretboardLabels][value={mode}]').check(force=True)
            actual = painted_labels()
            self.assertEqual(len(actual['fingers']), fingers, mode)
            self.assertEqual(len(actual['notes']), notes, mode)
            if notes:
                self.assertTrue({'D3', 'G3', 'B3'}.issubset(actual['notes']))
                self.assertEqual(len(actual['dotted']), 0, 'Open strings are plain text')
                self.assertEqual(len(actual['boxes']), 3 if mode == 'notes' else 0)
            if mode == 'fingers':
                contact_x = sorted(actual['fingerX'])
            if mode == 'notes':
                self.assertEqual(sorted(actual['noteX'][pitch] for pitch in ['G2', 'B2', 'G4']), contact_x)
            if mode == 'both':
                for pitch in ['D3', 'G3', 'B3']:
                    self.assertEqual(actual['noteX'][pitch], min(contact_x))
        # Marks take Rocksmith's string colours, and their digits contrast with those, not with the layer's hue.
        page.evaluate("async () => { const {S} = await import('/store.js'); S.state.editLanes[0].color = '#2b7a53'; }")
        page.locator('input[name=fretboardLabels][value=both]').check(force=True)
        string_inks = painted_labels()['inks']
        self.assertTrue(string_inks and set(string_inks) <= {'#0f1012', '#edeef0'})
        fills = page.evaluate("""async () => {
            const { UI_PAINT: paint } = await import('/stage-paint.js');
            const ctx = document.querySelector('#fretboard').getContext('2d'), fill = ctx.fill, stroke = ctx.stroke, used = new Set();
            ctx.fill = function(...args) { used.add(this.fillStyle); return fill.apply(this, args); };
            ctx.stroke = function(...args) { used.add(this.strokeStyle); return stroke.apply(this, args); };
            try { (await import('/fretboard.js')).drawFretboard(); } finally { ctx.fill = fill; ctx.stroke = stroke; }
            return { used: [...used], strings: [0, 1, 2, 3, 4, 5].map(i => paint['string' + i]) };
        }""")
        self.assertTrue(any(color in fills['used'] for color in fills['strings']), 'marks are drawn in a Rocksmith string colour')
        self.assertNotIn('#2b7a53', fills['used'], "and not in the layer's hue")
        self.assertEqual(set(painted_labels()['noteInks']), {painted_labels()['textInk']})
        page.evaluate("() => { const theme = document.querySelector('input[name=theme][value=light]'); theme.checked = true; theme.dispatchEvent(new Event('input', {bubbles: true})); }")
        page.locator('#settingsModal').screenshot(path=str(shot.with_name('fretboard-label-settings-light.png')))
        page.evaluate("""async () => {
            const {S} = await import('/store.js'); S.state.editLanes[0].color = '#64ecc0';
            const theme = document.querySelector('input[name=theme][value=dark]'); theme.checked = true; theme.dispatchEvent(new Event('input', {bubbles: true}));
        }""")
        self.assertEqual(painted_labels()['inks'], string_inks, 'the layer hue does not change the marks')
        page.click('#settingsModalClose')
        expect(page.locator('input[name=fretboardLabels][value=both]')).to_be_checked()
        self.assertEqual(len(painted_labels()['notes']), 6)
        self.open_settings('fretboard')
        page.locator('input[name=fretboardLabels][value=none]').check(force=True)
        self.apply_settings_and_close()
        self.assertEqual(page.evaluate("JSON.parse(localStorage.getItem('cw.settings')).fretboardLabels"), 'none')
        page.click('#fretboardShape')
        actual = painted_labels()
        self.assertTrue(actual['notes'], 'Custom-shape placement rings must identify their note even with playback labels off')
        self.assertEqual(actual['fingers'], [])
        page.locator('#fretboardPanel').screenshot(path=str(shot.with_name('fretboard-custom-labels.png')))
        page.reload()
        expect(page.locator('input[name=fretboardLabels][value=none]')).to_be_checked()

    def test_showcase_hand_poses_are_rendered_with_matching_anchors(self):
        page = self.page
        bundle = self.data / 'joint-hand-showcase.chart'
        with zipfile.ZipFile(bundle, 'w') as archive:
            archive.write(Path(__file__).resolve().parents[1] / 'examples/chord-showcase/project.json', 'project.json')
        with page.expect_file_chooser() as chooser: page.click('#welcomeOpen')
        chooser.value.set_files(bundle)
        expect(page.locator('#lanes .lane-row')).to_be_visible()
        self.fretboard_hover_points(68)
        for start, anchor, digits in [(20,2,[1,2,3]), (68,4,[1,2,3,4]), (72,6,[1,2,3,4]), (84,5,[1,3]), (92,5,[1,3])]:
            page.evaluate("async t => (await import('/playback.js')).seekPlayback(t)", start)
            expect(page.locator('#fretboardBusy')).to_be_hidden()
            actual = page.evaluate("""async start => {
                const { S } = await import('/store.js');
                const found = await (await import('/lane-fingering.js')).laneFingering(S.state.editLanes[0]);
                const notes = found.notes.filter(n => n.start === start);
                const ctx = document.querySelector('#fretboard').getContext('2d');
                const original = ctx.fillText, clear = ctx.clearRect, digits = [];
                // Layout can repaint recursively. Only the last cleared canvas remains visible.
                ctx.clearRect = function(...args) { digits.length = 0; return clear.apply(this, args); };
                ctx.fillText = function(text, x, y, ...args) {
                    if (/^[1-4]$/.test(String(text)) && this.textBaseline === 'middle' && this.globalAlpha > .9)
                        digits.push(Number(text));
                    return original.call(this,text,x,y,...args);
                };
                try { (await import('/fretboard.js')).drawFretboard(); }
                finally { ctx.fillText = original; ctx.clearRect = clear; }
                return {seats:notes.map(n=>found.seats.get(n)),digits:digits.sort()};
            }""", start)
            self.assertEqual(set(actual['seats']), {anchor})
            self.assertEqual(actual['digits'], digits)
            expect(page.locator('#fretboardHandPositions .is-current')).to_have_text(str(anchor))
            expect(page.locator('#fretboardPanel')).to_have_attribute('data-alternative-count','0')
            shot = Path(__file__).resolve().parents[1] / '.runs' / f'joint-hand-case-{int(start/4+1)}.png'
            shot.parent.mkdir(exist_ok=True)
            page.locator('#fretboardPanel').screenshot(path=str(shot))

    def test_fretboard_anchor_band_moves_with_animation(self):
        self.open_reference_project()
        page = self.page
        self.fretboard_hover_points()
        result = page.evaluate("""async () => {
            const { S } = await import('/store.js');
            const { drawFretboard, setFretboardEdit } = await import('/fretboard.js');
            const { laneFingering } = await import('/lane-fingering.js');
            const { hexA } = await import('/util.js');
            const { WASH } = await import('/stage-paint.js');
            const lane = S.state.editLanes[0];
            lane.notes = [{id:'a',start:0,end:1,pitch:52,pos:{string:3,fret:2}},
                {id:'b',start:1,end:2,pitch:58,pos:{string:3,fret:8}}];
            // No saved hand changes: they are fixed points the planner keeps the hand at.
            lane.refBoxes = {}; lane.handHolds = []; S.voicingRevision++;
            (await import('/store.js')).setSelection(new Set());
            setFretboardEdit(false);  // sample the transport, without a held alternative-edit column
            (await import('/playback.js')).seekPlayback(.75);
            await laneFingering(lane);
            drawFretboard(); await new Promise(requestAnimationFrame); await new Promise(requestAnimationFrame);
            const ctx = document.querySelector('#fretboard').getContext('2d');
            const original = {begin:ctx.beginPath,move:ctx.moveTo,line:ctx.lineTo,fill:ctx.fill};
            ctx.fillStyle = hexA(lane.color,WASH); const bandColor = ctx.fillStyle;
            let points = [], bands = [];
            ctx.beginPath = function(...a) {points=[];return original.begin.apply(this,a);};
            ctx.moveTo = function(x,y) {points.push([x,y]);return original.move.call(this,x,y);};
            ctx.lineTo = function(x,y) {points.push([x,y]);return original.line.call(this,x,y);};
            ctx.fill = function(...a) {if(this.fillStyle===bandColor && points.length===4) bands.push(points.map(p=>[...p])); return original.fill.apply(this,a);};
            const paint = async (time,playing,animate) => {
                S.scorePlaying=playing; S.scoreTime=time; S.scoreAnchorSong=time; S.scoreAnchorClock=performance.now()/1000;
                document.querySelector('#fretboardAnimations').checked=animate;
                drawFretboard(); await new Promise(requestAnimationFrame);
                S.scoreTime=time; S.scoreAnchorSong=time; S.scoreAnchorClock=performance.now()/1000;
                bands=[];drawFretboard();return bands[0]?.[0][0];
            };
            try {
                return {from:await paint(0,false,false),middle:await paint(.75,true,true),
                    off:await paint(.75,true,false),to:await paint(1,false,false)};
            } finally {
                S.scorePlaying=false;
                ctx.beginPath=original.begin;ctx.moveTo=original.move;ctx.lineTo=original.line;ctx.fill=original.fill;
            }
        }""")
        self.assertGreater(result['middle'], min(result['from'], result['to']), result)
        self.assertLess(result['middle'], max(result['from'], result['to']), result)
        self.assertAlmostEqual(result['off'],result['from'],places=5)

    def test_slide_start_handle_drags_and_resets(self):
        self.open_reference_project()
        page = self.page
        # A legato slide from the first note onto the next, with the selection on it.
        page.evaluate("""async () => {
            const { S, setSelection } = await import('/store.js');
            const { commit, snapshotEdit } = await import('/edit.js');
            const [a, b] = [...S.state.editLanes[0].notes].sort((p, q) => p.start - q.start);
            const prev = snapshotEdit();
            a.slide = 'legato'; b.pitch = a.pitch + 3;
            commit(prev);
            setSelection(new Set([a]));
            (await import('/repaint.js')).draw();
        }""")
        note_id = page.evaluate("async () => [...(await import('/store.js')).S.selection][0].id")
        def handle():
            return page.evaluate("""async (id) => {
                const { S } = await import('/store.js');
                const { laneOf } = await import('/lanes.js');
                const { scroll } = await import('/dom.js');
                const note = S.state.editLanes[0].notes.find((n) => n.id === id);
                const h = (await import('/note-render.js')).slideStartHandle(note, laneOf(note));
                const rect = document.querySelector('#stage').getBoundingClientRect();
                const { yOf } = await import('/geometry.js');
                return { x: h.x - scroll.scrollLeft + rect.left, y: h.y - scroll.scrollTop + rect.top,
                         row: yOf(note.pitch) + S.state.rowH / 2 - scroll.scrollTop + rect.top, rowH: S.state.rowH,
                         start: note.start, end: note.end, slideStart: note.slideStart ?? null };
            }""", note_id)
        h = handle()
        self.assertIsNone(h["slideStart"])
        # At the pick the grip sits beside the note, leaving its start edge to other gestures.
        self.assertGreater(abs(h["y"] - h["row"]), h["rowH"] / 2)
        page.mouse.move(h["x"] + 1, h["row"])
        page.mouse.down()
        self.assertNotEqual(page.evaluate("async () => (await import('/store.js')).S.drag?.mode"), "effectStart")
        page.mouse.up()
        self.assertEqual(handle()["start"], h["start"])
        shot = Path(__file__).resolve().parents[1] / '.runs' / 'slide-start-pick.png'
        shot.parent.mkdir(exist_ok=True)
        page.screenshot(path=str(shot), clip={"x": max(0, h["x"] - 120), "y": max(0, h["y"] - 120), "width": 520, "height": 240})
        width = page.evaluate("async () => (await import('/geometry.js')).xOf(1) - (await import('/geometry.js')).xOf(0)")
        page.mouse.move(h["x"], h["y"])
        page.mouse.down()
        page.mouse.move(h["x"] + (h["end"] - h["start"]) * width * 0.5, h["y"], steps=5)
        page.mouse.up()
        moved = handle()
        self.assertIsNotNone(moved["slideStart"])
        self.assertGreater(moved["slideStart"], 0.3)
        self.assertLess(moved["slideStart"], 0.7)
        shot = Path(__file__).resolve().parents[1] / '.runs' / 'slide-start.png'
        shot.parent.mkdir(exist_ok=True)
        page.screenshot(path=str(shot), clip={"x": max(0, h["x"] - 120), "y": max(0, h["y"] - 120), "width": 520, "height": 240})
        page.mouse.click(moved["x"], moved["y"], button="right")
        self.assertIsNone(handle()["slideStart"], "right-click moves the start back to the pick")
        page.keyboard.press("Control+z")
        self.assertIsNotNone(handle()["slideStart"], "undo restores the dragged start")

    def test_vibrato_start_handle_drags_and_resets(self):
        self.open_reference_project()
        page = self.page
        note_id = page.evaluate("""async () => {
            const { S, setSelection } = await import('/store.js');
            const { commit, snapshotEdit } = await import('/edit.js');
            const note = [...S.state.editLanes[0].notes].sort((p, q) => (q.end - q.start) - (p.end - p.start))[0];
            const prev = snapshotEdit();
            note.fx = { ...note.fx, vibrato: true };
            commit(prev); setSelection(new Set([note]));
            // Zoomed in on the note, so the wave and the handle have room.
            const { xOf, yOf, zoomBothTo } = await import('/geometry.js');
            const { scroll } = await import('/dom.js');
            const rect = document.querySelector('#stage').getBoundingClientRect();
            zoomBothTo(3, rect.left + xOf(note.start) - scroll.scrollLeft, rect.top + yOf(note.pitch) - scroll.scrollTop);
            (await import('/repaint.js')).drawNow?.() ?? (await import('/repaint.js')).draw();
            return note.id;
        }""")
        def handle(kind="vibrato"):
            return page.evaluate("""async ([id, kind]) => {
                const { S } = await import('/store.js');
                const { laneOf } = await import('/lanes.js');
                const { scroll } = await import('/dom.js');
                const note = S.state.editLanes[0].notes.find((n) => n.id === id);
                const h = (await import('/note-render.js')).effectStartHandles(note, laneOf(note)).find((h) => h.kind === kind);
                const rect = document.querySelector('#stage').getBoundingClientRect();
                const { xOf } = await import('/geometry.js');
                return { x: h.x - scroll.scrollLeft + rect.left, y: h.y - scroll.scrollTop + rect.top,
                         width: xOf(note.end) - xOf(note.start), vibratoStart: note.vibratoStart ?? null, vibratoEnd: note.vibratoEnd ?? null };
            }""", [note_id, kind])
        h = handle()
        self.assertIsNone(h["vibratoStart"])
        page.mouse.move(h["x"], h["y"])
        page.mouse.down()
        page.mouse.move(h["x"] + h["width"] * 0.5, h["y"], steps=5)
        page.mouse.up()
        moved = handle()
        self.assertGreater(moved["vibratoStart"], 0.3)
        self.assertLess(moved["vibratoStart"], 0.7)
        shot = Path(__file__).resolve().parents[1] / '.runs' / 'vibrato-start.png'
        shot.parent.mkdir(exist_ok=True)
        page.screenshot(path=str(shot), clip={"x": max(0, h["x"] - 60), "y": max(0, h["y"] - 120), "width": 520, "height": 200})
        page.mouse.click(moved["x"], moved["y"], button="right")
        self.assertIsNone(handle()["vibratoStart"], "right-click moves the start back to the pick")

        end = handle("vibratoEnd")
        self.assertIsNone(end["vibratoEnd"])
        page.mouse.move(end["x"], end["y"])
        page.mouse.down()
        page.mouse.move(end["x"] - end["width"] * .5, end["y"], steps=5)
        page.mouse.up()
        moved_end = handle("vibratoEnd")
        self.assertGreater(moved_end["vibratoEnd"], .3)
        self.assertLess(moved_end["vibratoEnd"], .7)
        page.mouse.click(moved_end["x"], moved_end["y"], button="right")
        self.assertIsNone(handle("vibratoEnd")["vibratoEnd"], "right-click restores the full vibrato end")
        page.keyboard.press("Control+z")
        self.assertAlmostEqual(handle("vibratoEnd")["vibratoEnd"], moved_end["vibratoEnd"])

    def test_curved_notes_are_grabbed_where_they_are_drawn(self):
        self.open_reference_project()
        page = self.page
        # A slide onto a note five rows up, and a full-step bend: both curves leave
        # their base row, and the slide's ribbon runs on past its note's end.
        points = page.evaluate("""async () => {
            const { S, setSelection } = await import('/store.js');
            const { commit, snapshotEdit } = await import('/edit.js');
            const { scroll } = await import('/dom.js');
            const { xOf, yOf } = await import('/geometry.js');
            const [a, b, c] = [...S.state.editLanes[0].notes].sort((p, q) => p.start - q.start);
            const prev = snapshotEdit();
            a.slide = 'shift'; a.end = a.start + (b.start - a.start) / 2; b.pitch = a.pitch + 5;
            c.bend = 'custom'; c.bendPoints = [[0, 0], [0.5, 2], [1, 2]];
            commit(prev); setSelection(new Set());
            // Zoomed in: at the default zoom the slide's last tenth is within a
            // note edge's grab distance (EDGE_PX) of the note it lands on.
            const stage = document.querySelector('#stage').getBoundingClientRect();
            (await import('/geometry.js')).zoomBothTo(2.5, stage.left + stage.width / 2, stage.top + stage.height / 2);
            scroll.scrollLeft = Math.max(0, xOf(a.start) - 80);
            scroll.scrollTop = Math.max(0, yOf(b.pitch + 1) - 40);
            (await import('/repaint.js')).drawNow();
            const rect = document.querySelector('#stage').getBoundingClientRect();
            const at = (t, pitch) => ({ x: xOf(t) - scroll.scrollLeft + rect.left,
                y: yOf(pitch) + S.state.rowH / 2 - scroll.scrollTop + rect.top });
            return { slide: at(a.start + (b.start - a.start) * 0.9, a.pitch + 4.7),
                     slideBase: at(a.start + (a.end - a.start) * 0.9, a.pitch),
                     bend: at(c.start + (c.end - c.start) * 0.8, c.pitch + 2),
                     bendBase: at(c.start + (c.end - c.start) * 0.8, c.pitch),
                     ids: [a.id, c.id] };
        }""")
        selected = "async () => [...(await import('/store.js')).S.selection].map((n) => n.id)"
        for key, note_id in (("slide", points["ids"][0]), ("bend", points["ids"][1])):
            page.mouse.click(points[key]["x"], points[key]["y"])
            self.assertEqual(page.evaluate(selected), [note_id], f"the {key} is grabbed on its curve")
            page.keyboard.press("Escape")
            page.mouse.click(points[key + "Base"]["x"], points[key + "Base"]["y"])
            self.assertNotIn(note_id, page.evaluate(selected), f"the {key} is not grabbed where it is not drawn")

    def test_slide_finger_can_be_edited_from_either_end(self):
        self.open_reference_project()
        result = self.page.evaluate("""async () => {
            const { S } = await import('/store.js');
            const edit = await import('/edit.js');
            const lane = S.state.editLanes[0];
            const notes = [5, 7, 9].map((fret, i) => ({ id: 'slide-finger-' + i,
                start: i * .5, end: (i + 1) * .5, pitch: 55 + fret,
                pos: { string: 2, fret, scope: 'local' }, ...(i < 2 ? { slide: 'legato' } : {}) }));
            lane.notes = notes;
            const values = () => lane.notes.map(n => n.finger ?? null);
            const original = new Map();
            edit.draftNoteFinger(original, notes[2], 4);
            const fromEnd = values();
            const { laneFingering } = await import('/lane-fingering.js');
            const found = await laneFingering(lane);
            const displayed = notes.map(n => found.fingers.get(n));
            edit.settleFingerDraft(original, false);
            const cancelled = values();
            edit.draftNoteFinger(original, notes[0], 2);
            edit.settleFingerDraft(original, true);
            const fromStart = values();
            edit.draftNoteFinger(original, notes[2], 3);
            edit.settleFingerDraft(original, true);
            const changed = values();
            edit.undo(); const undone = values();
            edit.redo(); const redone = values();
            const current = await laneFingering(lane);
            edit.draftNoteFinger(original, lane.notes[1], 0, current.voiced);
            const thumbFromMiddle = values();
            edit.settleFingerDraft(original, false);
            edit.draftNoteFinger(original, lane.notes[2], null);
            const reset = values();
            edit.settleFingerDraft(original, false);
            return { thumbFromMiddle, displayed, fromEnd, cancelled, fromStart, changed, undone, redone, reset, restored: values() };
        }""")
        self.assertEqual(result, dict(thumbFromMiddle=[0]*3, displayed=[4]*3, fromEnd=[4]*3, cancelled=[None]*3, fromStart=[2]*3,
            changed=[3]*3, undone=[2]*3, redone=[3]*3, reset=[None]*3, restored=[3]*3))

    def test_bend_and_whammy_are_simple_toggles_with_default_curves(self):
        self.open_reference_project()
        page = self.page
        def open_effects():
            page.evaluate("""async () => {
                const { S, setSelection } = await import('/store.js');
                setSelection(new Set([S.state.editLanes[0].notes[0]]));
                (await import('/edit.js')).openNoteMenu(400, 200);
            }""")
            page.locator(".ctxmenu-family > .ctxmenu-parent", has_text="Bends & slides").hover()

        for label, field, expected, curve in [
            ('Bend', 'bend', 'full', [[0, 0], [0.5, 2], [1, 2]]),
            ('Whammy bar', 'whammy', 'dip', [[0, 0], [0.5, -2], [1, 0]]),
        ]:
            open_effects()
            page.get_by_role('button', name=re.compile('^' + re.escape(label) + r'(?:$| )')).click()
            actual = page.evaluate("""async field => {
                const { S } = await import('/store.js');
                const note = S.state.editLanes[0].notes[0];
                return [note[field], (await import('/edit.js')).curveOf(note, field)];
            }""", field)
            self.assertEqual(actual, [expected, curve])
            open_effects()
            page.get_by_role('button', name=re.compile('^' + re.escape(label) + r'(?:$| )')).click()
            self.assertIsNone(page.evaluate("""async field => {
                const { S } = await import('/store.js');
                return S.state.editLanes[0].notes[0][field] ?? null;
            }""", field))

    def test_tie_to_next_note_toggles_from_the_rocksmith_menu_and_survives_undo(self):
        self.open_reference_project()
        page = self.page
        def open_rocksmith_menu():
            page.evaluate("""async () => {
                const { S, setSelection } = await import('/store.js');
                setSelection(new Set([S.state.editLanes[0].notes[0]]));
                (await import('/edit.js')).openNoteMenu(400, 200);
            }""")
            page.get_by_role("button", name="Rocksmith", exact=True).hover()
        def linked():
            return page.evaluate("""async () => {
                const { S } = await import('/store.js');
                return S.state.editLanes[0].notes[0].linkNext ?? null;
            }""")

        open_rocksmith_menu()
        expect(page.locator(".ctxmenu-item", has_text="Tie to next note")).to_be_visible()
        page.locator(".ctxmenu-item", has_text="Tie to next note").click()
        self.assertTrue(linked())
        open_rocksmith_menu()
        expect(page.locator(".ctxmenu-item", has_text="Tie to next note").locator(".chkmark")).to_be_visible()
        page.locator(".ctxmenu-item", has_text="Tie to next note").click()
        self.assertIsNone(linked())
        page.evaluate("async () => (await import('/edit.js')).undo()")
        self.assertTrue(linked())

    def test_bend_and_natural_harmonic_exclude_each_other(self):
        self.open_reference_project()
        page = self.page
        stacked = page.evaluate("""async () => {
            const { S, setSelection } = await import('/store.js');
            const note = S.state.editLanes[0].notes[0];
            note.bend = 'custom'; note.bendPoints = [[0, 0], [0.5, 2], [0.5, 2], [1, 2]];
            setSelection(new Set([note]));
            (await import('/edit.js')).openNoteMenu(400, 200);
            return (await import('/note-render.js')).stackedBendPoints(note).map(p => p.count);
        }""")
        self.assertEqual(stacked, [2], "two points on one moment are flagged once")
        page.locator(".ctxmenu-family > .ctxmenu-parent", has_text="Picking").hover()
        page.get_by_role("button", name="Harmonic", exact=True).hover()
        natural = page.locator(".ctxmenu-item", has_text="Natural")
        expect(natural).to_be_disabled()
        expect(natural).to_contain_text("Not with a bend")
        expect(page.get_by_role("button", name="Pinch (P.H.)", exact=True)).to_be_enabled()
        natural.hover(force=True)
        expect(page.locator(".app-tooltip")).to_contain_text("cannot bend")

    def test_unplayable_chord_warning_and_shape_exit_on_seek(self):
        page = self.page
        bundle = self.data / 'chord-warnings.chart'
        with zipfile.ZipFile(bundle, 'w') as archive:
            archive.write(Path(__file__).resolve().parents[1] / 'examples/chord-showcase/project.json', 'project.json')
        with page.expect_file_chooser() as chooser: page.click('#welcomeOpen')
        chooser.value.set_files(bundle)
        expect(page.locator('#lanes .lane-row')).to_be_visible()
        self.fretboard_hover_points(76)
        expect(page.locator('#fretboardGripList')).to_have_count(0)
        shot = Path(__file__).resolve().parents[1] / '.runs' / 'fretboard-controls-b7.png'
        shot.parent.mkdir(exist_ok=True)
        page.locator('#fretboardPanel').screenshot(path=str(shot))
        page.evaluate("async () => (await import('/playback.js')).seekPlayback(80)")
        page.locator('#fretboardShape').click()
        expect(page.locator('#fretboardShape')).to_have_text('Cancel')
        page.evaluate("async () => (await import('/playback.js')).seekPlayback(100)")
        expect(page.locator('#fretboardShape')).to_have_attribute('aria-pressed', 'false')
        expect(page.locator('#fretboardPanel')).to_have_attribute('data-unplayable', '')
        expect(page.locator('#fretboardWarning')).to_contain_text('Chord has no valid fingering')
        for start in [96,100,104,108]:
            page.evaluate("async t => (await import('/playback.js')).seekPlayback(t)", start)
            expect(page.locator('#fretboardWarning')).to_be_visible()
            expect(page.locator('#fretboardShowAnyway')).to_be_visible()
            expect(page.locator('#fretboardPanel')).to_have_attribute('data-edit-blocked', '')
            count_script = """async () => {
                const ctx = document.querySelector('#fretboard').getContext('2d'), original = ctx.fillText, stroke = ctx.stroke;
                let digits = 0, marks = 0; const strings = [];
                ctx.stroke = function(...args) { marks++; return stroke.apply(this, args); };
                ctx.fillText = function(text,...args) {
                    if (/^[1-4]$/.test(String(text)) && this.textBaseline === 'middle') digits++;
                    if (['E2','E4'].includes(String(text))) strings.push(args[1]);
                    return original.call(this,text,...args);
                };
                try { (await import('/fretboard.js')).drawFretboard(); } finally { ctx.fillText = original; ctx.stroke = stroke; }
                return {digits,marks,strings};
            }"""
            count = page.evaluate(count_script)
            self.assertEqual(count['digits'], 0, 'invalid shape is hidden initially')
            hidden = count
            page.locator('#fretboardShowAnyway').click()
            expect(page.locator('#fretboardShowAnyway')).to_be_hidden()
            expect(page.locator('#fretboardPanel')).not_to_have_attribute('data-edit-blocked', '')
            count = page.evaluate(count_script)
            # The shape is drawn now; an open string needs no finger, so a chord of open
            # strings shows its marks without digits.
            self.assertGreater(count['marks'] + count['digits'], hidden['marks'] + hidden['digits'],
                               'Show anyway reveals the available fingering')
            expect(page.locator('#fretboardPanel')).to_have_attribute('data-alternative-count','0')
        warning = page.locator('#fretboardWarning').bounding_box()
        board = page.locator('#fretboard').bounding_box()
        self.assertAlmostEqual(warning['x']+warning['width']/2,board['x']+board['width']/2,delta=2)
        self.assertEqual(len(count['strings']),2)
        self.assertLess(warning['y'] + warning['height'], board['y'] + board['height'] / 2, 'warning leaves the shape visible')
        # An edit invalidates the opt-in, including when the chord stays at the same time.
        page.evaluate("""async () => {
            const { S } = await import('/store.js');
            S.voicingRevision++;
            (await import('/repaint.js')).drawNow();
        }""")
        expect(page.locator('#fretboardShowAnyway')).to_be_visible()
        expect(page.locator('#fretboardPanel')).to_have_attribute('data-edit-blocked', '')
        self.assertEqual(page.evaluate(count_script)['digits'], 0)
        page.locator('#fretboardShowAnyway').click()
        expect(page.locator('#fretboardShowAnyway')).to_be_hidden()
        page.wait_for_function('async () => (await (' + count_script + ')()).digits > 0')
        page.evaluate("""async () => {
            const { S } = await import('/store.js');
            const lane = S.state.editLanes[0];
            lane.notes.push(...[[45,4,0], [52,3,2], [57,2,2], [66,1,7], [64,0,0]].map(([pitch,string,fret], i) =>
                ({id: 'stretch-test-' + i, start: 112, end: 114, pitch, pos: {string,fret}})));
            S.voicingRevision++;
            (await import('/playback.js')).seekPlayback(112);
        }""")
        expect(page.locator('#fretboardWarning')).to_contain_text('large hand stretch')
        expect(page.locator('#fretboardShowAnyway')).to_be_hidden()
        expect(page.locator('#fretboardPanel')).not_to_have_attribute('data-edit-blocked', '')
        page.wait_for_function('async () => (await (' + count_script + ')()).digits > 0')
        page.evaluate("async () => (await import('/playback.js')).seekPlayback(100)")

        page.evaluate("""async () => {
            const { xOf } = await import('/geometry.js');
            document.querySelector('#scroll').scrollLeft = xOf(98);
            (await import('/repaint.js')).drawNow();
        }""")
        shot = Path(__file__).resolve().parents[1] / '.runs' / 'chord-warning.png'
        shot.parent.mkdir(exist_ok=True)
        page.locator('#appshell').screenshot(path=str(shot))
        page.evaluate("""async () => {
            (await import('/store.js')).setSelection(new Set());
            (await import('/playback.js')).seekPlayback(0);
        }""")
        expect(page.locator('#fretboardPanel')).not_to_have_attribute('data-unplayable', '')

    def test_fretboard_previews_only_one_chord_alternative(self):
        page = self.page
        bundle = self.data / 'chord-showcase.chart'
        with zipfile.ZipFile(bundle, 'w') as archive:
            archive.write(Path(__file__).resolve().parents[1] / 'examples/chord-showcase/project.json', 'project.json')
        with page.expect_file_chooser() as chooser: page.click('#welcomeOpen')
        chooser.value.set_files(bundle)
        expect(page.locator('#lanes .lane-row')).to_be_visible()
        points = self.fretboard_hover_points(80)
        original = page.evaluate("async () => JSON.stringify((await import('/store.js')).S.state.editLanes[0].notes)")
        page.mouse.move(*points['note'])
        expect(page.locator('#fretboardPin')).to_be_visible()
        boxes = self.fretboard_chord_boxes()
        self.assertGreater(len(boxes), 1)
        page.mouse.move(*boxes[0])
        expect(page.locator('#fretboardPanel')).to_have_attribute('data-alternative-count', '1')
        alphas = page.evaluate("""async () => {
            const { drawFretboard, setFretboardEdit } = await import('/fretboard.js');
            const ctx = document.querySelector('#fretboard').getContext('2d'), original = ctx.fillText, alphas = [];
            ctx.fillText = function(text, x, y, ...args) {
                if (/^[1-4]$/.test(String(text)) && this.textBaseline === 'middle') alphas.push(this.globalAlpha);
                return original.call(this, text, x, y, ...args);
            };
            try { drawFretboard(); } finally { ctx.fillText = original; }
            return alphas;
        }""")
        self.assertTrue(any(0 < a < 0.5 for a in alphas), alphas)
        self.assertIn(1, alphas)
        page.mouse.move(*boxes[1])
        expect(page.locator('#fretboardPanel')).to_have_attribute('data-alternative-count', '1')
        self.assertEqual(page.evaluate("async () => JSON.stringify((await import('/store.js')).S.state.editLanes[0].notes)"), original)
        page.mouse.click(*boxes[1])
        self.assertNotEqual(page.evaluate("async () => JSON.stringify((await import('/store.js')).S.state.editLanes[0].notes)"), original)

    def test_fretboard_reset_preview_restores_original_shape(self):
        self.test_fretboard_previews_only_one_chord_alternative()
        page = self.page
        page.mouse.move(5, 5)
        # Using the position refingers the lane in the background; until the bar has its
        # values again, the controls move and Reset would slide out from under the pointer.
        expect(page.locator('#fretboardHandPositions [aria-checked="true"]')).not_to_have_text('\u2013')
        expect(page.locator('#fretboardBusy')).to_be_hidden()
        page.get_by_label('Show suggestion', exact=True).check()
        expect(page.locator('#fretboardResetStatus')).to_contain_text('Suggested hand position:')
        self.assertFalse(self.faults, self.faults)
        pinned = page.evaluate("""async () => (await import('/store.js')).S.state.editLanes[0].notes
            .filter(n => n.start === 80).map(n => [n.pos.scope, n.pos.string, n.pos.fret]).sort()""")
        page.locator('#fretboardAuto').click()
        expect(page.locator('#fretboardResetStatus')).to_be_hidden()
        expect(page.locator('#fretboardPanel')).to_have_attribute('data-alternative-count', '0')
        # Recalculate position drops the chord's pin: it takes the planner's answer,
        # whatever that is, stored in the background (keepVoicing).
        chord = page.evaluate("""async () => {
            const lane = (await import('/store.js')).S.state.editLanes[0];
            const found = await (await import('/lane-fingering.js')).laneFingering(lane);
            const notes = lane.notes.filter(n => n.start === 80), at = p => [p.string, p.fret];
            return { pinned: notes.some(n => n.pos?.scope === 'local'),
                stored: notes.map(n => at(n.pos)).sort(), planned: notes.map(n => at(found.voiced.get(n))).sort() };
        }""")
        self.assertFalse(chord['pinned'], 'the chord is no longer pinned')
        self.assertEqual(chord['stored'], chord['planned'], 'it is played where the planner puts it')
        # Undo brings the chord back pinned as it was.
        page.keyboard.press('Control+z')
        self.assertEqual(page.evaluate("""async () => (await import('/store.js')).S.state.editLanes[0].notes
            .filter(n => n.start === 80).map(n => [n.pos.scope, n.pos.string, n.pos.fret]).sort()"""), pinned)
        self.assertTrue(all(scope == 'local' for scope, *_ in pinned))

    def test_fretboard_redesigned_controls(self):
        self.open_reference_project()
        page = self.page
        self.fretboard_hover_points()
        for selector in ['#fretboardFollow', '#fretboardCapoList', '#fretboardHandList',
                         '#fretboardGripList', '#fretboardChoose']:
            expect(page.locator(selector)).to_have_count(0)
        expect(page.get_by_label('Show grips', exact=True)).to_be_visible()
        row = page.locator('#fretboardHandPositions')
        expect(row).to_be_visible()
        # Which hands are allowed is the planner's business (fewest shifts, a 4-fret
        # window, stretches only warned): the row offers exactly those, with the
        # current one among them and checked.
        frets = row.locator('button[data-value]:not([data-value=""])')
        buttons = frets.evaluate_all("""bs => bs.map(b => ({ value: b.dataset.value, allowed: b.classList.contains('is-allowed'),
            disabled: b.disabled, current: b.classList.contains('is-current'), checked: b.getAttribute('aria-checked') === 'true' }))""")
        self.assertTrue(any(b['allowed'] for b in buttons) and any(not b['allowed'] for b in buttons), buttons)
        self.assertTrue(all(b['disabled'] != b['allowed'] for b in buttons), 'only allowed hands can be chosen')
        current = [b for b in buttons if b['current']]
        self.assertEqual(len(current), 1, buttons)
        self.assertTrue(current[0]['allowed'] and current[0]['checked'])
        expect(page.locator('#layerCapo')).to_have_count(1)
        defaults = page.evaluate("async () => (await import('/voicing-core.js')).defaultPinFlags()")
        self.assertEqual(defaults, {"follow": "guided"})
        page.locator('#fretboardPanel').screenshot(path=str(Path('.runs/fretboard-redesign.png')))

    def test_any_hand_position_can_be_set_on_any_note_and_is_only_flagged(self):
        self.open_reference_project()
        page = self.page
        page.evaluate("""async () => {
            const {S} = await import('/store.js');
            const lane = S.state.editLanes[0];
            const at = (i, pitch, extra = {}) => ({id:'h'+i,start:i*2,end:i*2+1.5,pitch,...extra});
            // A fretted note (A3, fret 2 on the G string), a dead open G3, the fretted note again.
            lane.notes = [at(0, 57), at(1, 55, {fx:{dead:true}}), at(2, 57)];
            lane.handHolds = []; lane.refBoxes = {};
            S.voicingRevision++;
        }""")
        row = page.locator('#fretboardHandPositions')

        def show(time):   # the helper below wants a fingered note to measure; a dead open one has none
            page.evaluate("""async t => {
                (await import('/store.js')).setSelection(new Set());
                (await import('/playback.js')).seekPlayback(t);
                (await import('/fretboard.js')).setFretboardVisible(true);
                await (await import('/lane-fingering.js')).laneFingering((await import('/store.js')).S.state.editLanes[0]);
                await new Promise(requestAnimationFrame);
                (await import('/fretboard.js')).drawFretboard();
            }""", time)
            expect(page.locator('#fretboardBusy')).to_be_hidden()
        # A dead note on an open string has no fretted finger, and still takes a hand.
        show(2.1)
        expect(row).to_be_visible()
        expect(row.locator('button[data-value="9"]')).to_be_enabled()
        row.locator('button[data-value="9"]').click()
        held = page.evaluate("async () => (await import('/store.js')).S.state.editLanes[0].handHolds.map(h => [h.t, h.fret])")
        self.assertIn([2, 9], held)
        # Above the note's own fret (2) is allowed too, flagged as outside the 4-fret window.
        show(4.1)
        expect(row.locator('button[data-value="9"]')).to_be_enabled()
        expect(row.locator('button[data-value="9"]')).to_have_class(re.compile('is-soft-limit'))
        expect(row.locator('button[data-value="2"]')).not_to_have_class(re.compile('is-soft-limit'))

    def test_fretboard_suggestion_is_a_read_only_comparison(self):
        self.open_reference_project()
        page = self.page
        page.evaluate("""async () => {
            const {S} = await import('/store.js');
            const lane = S.state.editLanes[0];
            lane.notes = [0,1,2].map(i => ({id:'s'+i,start:i*2,end:i*2+1.5,pitch:57,
                pos:{string:4,fret:12,follow:'guided',scope:'local'}}));
            lane.notes[1].pos = {string:5,fret:17,follow:'guided',scope:'local'};
            lane.handHolds = []; lane.refBoxes = {};
            S.voicingRevision++;
        }""")
        self.fretboard_hover_points(2.1)
        checkbox = page.get_by_label('Show suggestion', exact=True)
        expect(checkbox).to_be_visible()
        before = page.evaluate("async () => JSON.stringify((({notes, handHolds}) => ({notes, handHolds}))((await import('/store.js')).S.state.editLanes[0]))")
        checkbox.check()
        expect(page.locator('#fretboardResetStatus')).to_contain_text('Suggested hand position:')
        expect(page.locator('#fretboardHandPositions .is-suggested')).to_have_count(1)
        page.locator('#fretboardPanel').screenshot(path=str(Path('.runs/fretboard-suggestion.png')))
        checkbox.uncheck()
        expect(page.locator('#fretboardResetStatus')).to_be_hidden()
        self.assertEqual(page.evaluate("async () => JSON.stringify((({notes, handHolds}) => ({notes, handHolds}))((await import('/store.js')).S.state.editLanes[0]))"), before)
        # With no saved placement and a fresh solve, there is no differing suggestion.
        page.evaluate("""async () => {
            const {S} = await import('/store.js');
            const lane = S.state.editLanes[0];
            lane.notes = [{id:'same',start:0,end:2,pitch:57}];
            lane.handHolds = [];
            S.voicingRevision++;
            (await import('/playback.js')).seekPlayback(0);
            (await import('/repaint.js')).draw();
        }""")
        page.wait_for_timeout(1000)   # disabled also while the suggestion is computed
        expect(checkbox).to_be_disabled()

    def test_fretboard_hand_position_list(self):
        self.open_reference_project()
        page = self.page
        self.fretboard_hover_points()
        before = page.evaluate("async () => (await import('/store.js')).S.state.editLanes[0].handHolds")
        hand = lambda value: page.locator(f'#fretboardHandPositions [data-value="{value}"]')
        expect(hand(7)).to_be_enabled()
        page.locator('#fretboardHandPositions [data-value="7"]').click()
        holds = page.evaluate("async () => (await import('/store.js')).S.state.editLanes[0].handHolds")
        self.assertEqual((holds[0]['t'], holds[0]['fret']), (2, 7))
        expect(page.locator('#fretboardHandPositions [data-value="auto"]')).to_be_disabled()
        page.keyboard.press('Control+z')
        self.assertEqual(page.evaluate("async () => (await import('/store.js')).S.state.editLanes[0].handHolds"), before)
        page.keyboard.press('Control+Shift+z')
        expect(hand(7)).to_have_attribute('aria-checked', 'true')
        page.locator('#lanes .lock-btn').click()
        expect(hand(7)).to_be_disabled()
        page.locator('#lanes .lock-btn').click()
        expect(hand(7)).to_be_enabled()
        hand(7).click()
        expect(hand(7)).not_to_be_focused()   # the editor keeps its keys
        # The initial hand is the player's call: any fret, even one that can't reach the note.
        for fret in (1, 15):
            expect(hand(fret)).to_be_enabled()
            hand(fret).click()
            holds = page.evaluate("async () => (await import('/store.js')).S.state.editLanes[0].handHolds")
            self.assertEqual((holds[0]['t'], holds[0]['fret']), (2, fret))

    def test_minimap_eases_while_pointer_keeps_moving(self):
        self.open_reference_project()
        result = self.page.evaluate("""async () => {
            const { S } = await import('/store.js');
            const { MM_HEAD } = await import('/constants.js');
            const { moveViewportTo, stopViewportMotion, viewportMoving } = await import('/viewport-motion.js');
            const scroll = document.querySelector('#scroll');
            const minimap = document.querySelector('#minimap');
            const r = minimap.getBoundingClientRect();
            const frame = () => new Promise(requestAnimationFrame);
            const event = (target, type, fraction, y) => target.dispatchEvent(new MouseEvent(type,
                { bubbles: true, button: 0, buttons: type === 'mouseup' ? 0 : 1,
                  clientX: r.left + r.width * fraction, clientY: y }));
            const samples = [];
            for (const y of [r.top + MM_HEAD + 8, r.top + 3]) {
                stopViewportMotion(); scroll.scrollLeft = 0;
                moveViewportTo(scroll.scrollWidth - scroll.clientWidth);
                event(minimap, 'mousedown', 1, y);
                const immediate = scroll.scrollLeft;
                const path = [];
                // Continual events must not reset easing and stall its progress.
                for (let i = 0; i < 8; i++) {
                    event(window, 'mousemove', 1, y);
                    await frame();
                    path.push(scroll.scrollLeft);
                }
                const max = scroll.scrollWidth - scroll.clientWidth;
                const beforeReverse = scroll.scrollLeft;
                event(window, 'mousemove', 0, y);
                const afterReverse = scroll.scrollLeft;
                await frame(); await frame();
                const reversed = scroll.scrollLeft;
                event(window, 'mouseup', 0, y);
                for (let i = 0; i < 120 && viewportMoving(); i++) await frame();
                samples.push({ immediate, path, max, beforeReverse, afterReverse, reversed,
                    finalLeft: scroll.scrollLeft, moving: viewportMoving() });
            }
            return { samples, dragging: S.mmDragging, seeking: S.mmSeeking };
        }""")
        for sample in result["samples"]:
            self.assertEqual(sample["immediate"], 0, "viewport eases instead of jumping")
            self.assertGreater(sample["max"], 0)
            self.assertGreater(sample["path"][-1], sample["max"] * 0.4,
                               "viewport follows even while mouse events keep arriving")
            self.assertTrue(all(a <= b for a, b in zip(sample["path"], sample["path"][1:])))
            self.assertLess(sample["path"][0], sample["max"], "first frame does not jump to the target")
            self.assertEqual(sample["afterReverse"], sample["beforeReverse"])
            self.assertLess(sample["reversed"], sample["beforeReverse"])
            self.assertEqual(sample["finalLeft"], 0)
            self.assertFalse(sample["moving"])
        self.assertFalse(result["dragging"])
        self.assertFalse(result["seeking"])
        self.page.emulate_media(reduced_motion="reduce")
        self.assertTrue(self.page.evaluate("""async () => {
            const { followViewportTo, viewportMoving } = await import('/viewport-motion.js');
            const scroll = document.querySelector('#scroll');
            const target = scroll.scrollWidth - scroll.clientWidth;
            followViewportTo(target);
            return scroll.scrollLeft === target && !viewportMoving();
        }"""))

    def test_timeline_scrolling_preview_animation(self):
        self.open_reference_project()
        page = self.page
        before = page.evaluate("async () => (await import('/playback.js')).playbackTime()")
        self.open_settings('trace')
        preview = page.locator('#timelineScrollPreview')
        follow = page.locator('#timelineScrollPreviewFollow')
        expect(preview).to_be_visible()
        expect(preview).to_have_attribute('data-running', 'false')
        preview.hover()
        expect(preview).to_have_attribute('data-running', 'true')
        boundary = page.evaluate("""async () => {
            const canvas = document.querySelector('#timelineScrollPreview');
            let lastHead = 0;
            const deadline = performance.now() + 10000;
            while (!Number(canvas.dataset.scroll) && performance.now() < deadline) {
                lastHead = Number(canvas.dataset.playhead);
                await new Promise(requestAnimationFrame);
            }
            const viewport = canvas.clientWidth - 16;
            const referenceWidth = document.querySelector('#scroll').clientWidth;
            return {lastHead, viewport, scrolled:Number(canvas.dataset.scroll), expected:viewport * (1 - 60 / referenceWidth)};
        }""")
        self.assertGreater(boundary['scrolled'], 0, boundary)
        self.assertGreater(boundary['lastHead'], boundary['viewport'] * .85)
        self.assertAlmostEqual(boundary['lastHead'], boundary['expected'], delta=8)
        # Hovering the other card switches the animation, without choosing a preference.
        follow.hover()
        expect(preview).to_have_attribute('data-running', 'false')
        expect(follow).to_have_attribute('data-running', 'true')
        page.wait_for_function("Number(document.querySelector('#timelineScrollPreviewFollow').dataset.scroll) > 0")
        sample = follow.evaluate("""canvas => ({head:Number(canvas.dataset.playhead), width:canvas.clientWidth,
            referenceWidth:document.querySelector('#scroll').clientWidth})""")
        self.assertAlmostEqual(sample['head'], (sample['width'] - 16) * min(60 / sample['referenceWidth'], .1), delta=1)
        expect(page.locator('#playbackScrollMode')).to_have_value('page')
        page.locator('#settingsModalTitle').hover()
        expect(follow).to_have_attribute('data-running', 'false')
        paused = follow.evaluate('(canvas) => canvas.toDataURL()')
        page.evaluate('() => new Promise(resolve => setTimeout(resolve, 150))')
        self.assertEqual(follow.evaluate('(canvas) => canvas.toDataURL()'), paused)
        self.assertEqual(page.locator('input[name=playbackScrollMode]').count(), 2)
        page.click('[data-settings-pane=general]')
        expect(preview).to_have_attribute('data-running', 'false')
        page.click('[data-settings-pane=trace]')
        expect(preview).to_have_attribute('data-running', 'false')
        preview.hover()
        expect(preview).to_have_attribute('data-running', 'true')
        page.click('#settingsModalClose')
        expect(preview).to_have_attribute('data-running', 'false')
        after = page.evaluate("async () => (await import('/playback.js')).playbackTime()")
        self.assertEqual(after, before, 'The preview must not move the project playhead')
        page.emulate_media(reduced_motion='reduce')
        page.reload()
        page.click('#welcomeSettingsBtn')
        page.click('[data-settings-pane=trace]')
        preview.hover()
        expect(preview).to_have_attribute('data-running', 'false')
        page.emulate_media(reduced_motion='no-preference')
        expect(preview).to_have_attribute('data-running', 'true')
        page.click('#settingsModalClose')
        expect(preview).to_have_attribute('data-running', 'false')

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

    def test_startup_with_fretboard_animations_disabled(self):
        page = self.page
        settings = json.dumps({'fretboardAnimations': False})
        page.evaluate("settings => localStorage.setItem('cw.settings', settings)", settings)
        self.set_prefs({'cw.settings': settings})
        page.reload()
        expect(page.locator('#fretboardAnimations')).not_to_be_checked()
        # Settings previews run during startup, before the editor controls and
        # artifact lists are wired. A saved preference must not interrupt boot.
        self.assertEqual(self.faults, [])
        page.click('#welcomeSettingsBtn')
        expect(page.locator('#settingsModalBackdrop')).to_be_visible()
        page.click('[data-settings-pane="fretboard"]')
        page.locator('#fretboardSettingsPreview').hover()
        page.click('#settingsModalClose')
        self.open_reference_project()
        expect(page.locator('#artifactList .artifact-row')).not_to_have_count(0)
        expect(page.locator('#artifactMarkers .artifact-row')).not_to_have_count(0)
        page.click('#fretboardToggle')
        expect(page.locator('#fretboardToggle')).to_have_attribute('aria-expanded', 'true')
        page.click('#fretboardToggle')
        expect(page.locator('#fretboardToggle')).to_have_attribute('aria-expanded', 'false')
        self.open_settings('fretboard')
        expect(page.locator('#settingsModalBackdrop')).to_be_visible()
        page.click('#settingsModalClose')

    def test_fretboard_settings_preview_matches_the_live_neck(self):
        self.open_reference_project()
        page=self.page
        self.open_settings('fretboard')
        result=page.evaluate("""async () => {
            const {S}=await import('./store.js'); const board=await import('./fretboard.js');
            const {UI_PAINT}=await import('./stage-paint.js'); const {hexA,dpr}=await import('./util.js');
            document.querySelector('#fretboardAnimations').checked=false;
            document.querySelector('#fretboardOnionEnabled').checked=false;
            document.querySelector('input[name=fretboardLabels][value=none]').checked=true;
            board.setFretboardVisible(true);
            await new Promise(requestAnimationFrame);await new Promise(requestAnimationFrame);
            const live=document.querySelector('#fretboard'),preview=document.querySelector('#fretboardSettingsPreview');
            preview.style.width=(live.width/dpr()+2)+'px';preview.style.height=(live.height/dpr()+2)+'px';
            const capture=(canvas,draw) => {
                const ctx=canvas.getContext('2d'),original=ctx.fillRect,wires=[];
                ctx.fillStyle=hexA(UI_PAINT.label,.6);const wireColor=ctx.fillStyle;
                ctx.fillRect=function(...bounds){if(this.fillStyle===wireColor)wires.push(bounds.map(n=>+n.toFixed(5)));return original.apply(this,bounds);};
                try{draw();}finally{ctx.fillRect=original;}
                return wires;
            };
            const actual=capture(live,()=>board.drawFretboard());
            const settings=capture(preview,()=>board.drawFretboardSettingsPreview(1.5));
            preview.style.width='';preview.style.height='';
            return {actual,settings};
        }""")
        self.assertEqual(len(result['actual']),22)
        self.assertEqual(len(result['settings']),12)
        actual, settings = result['actual'][:12], result['settings']
        scale = settings[0][3] / actual[0][3]
        for live, preview in zip(actual, settings):
            # Cropping changes the fitted scale, not the physical instrument.
            self.assertAlmostEqual(preview[0]-settings[0][0], (live[0]-actual[0][0])*scale, delta=.001)
            self.assertAlmostEqual(preview[1]-settings[0][1], (live[1]-actual[0][1])*scale, delta=.001)
            self.assertAlmostEqual(preview[3], live[3]*scale, delta=.001)
        page.screenshot(path='design-shots/editor-fretboard-two-columns.png')
        samples=page.evaluate("""async () => {
            const board=await import('./fretboard.js'),canvas=document.querySelector('#fretboardSettingsPreview');
            const control=document.querySelector('#fretboardAnimations');
            const sample=(time)=>{board.drawFretboardSettingsPreview(time);return canvas.toDataURL();};
            const still=[sample(.08),sample(.14),sample(2.0),sample(6.08)];
            control.checked=true;
            const moving=[sample(.08),sample(.14)];
            return {still,moving};
        }""")
        self.assertTrue(samples['still'][0]==samples['still'][1], 'no movement between attacks when disabled')
        self.assertTrue(samples['still'][0]!=samples['still'][2], 'chords still change with animation disabled')
        self.assertTrue(samples['still'][2]!=samples['still'][3], 'phrase continues into single notes')
        self.assertTrue(samples['moving'][0]!=samples['moving'][1], 'enabled preview includes string attack effects')


    def test_note_labels_show_at_a_low_zoom_whatever_their_font_size(self):
        """A bigger font must not need more zoom to show: only a row too short for any label hides them."""
        self.open_reference_project()
        page = self.page
        labels_at = lambda size, row: page.evaluate("""async ({size, row}) => {
            const {S} = await import('/store.js'), {PX_PER_SEC} = await import('/constants.js');
            const geometry = await import('/geometry.js'), notes = await import('/note-render.js');
            document.querySelector('#noteLabelSize').value = String(size);
            S.zoomX = 6; S.pxPerSec = PX_PER_SEC * S.zoomX; S.zoomY = 1; geometry.layout();
            S.zoomY = row / S.state.rowH; geometry.layout();
            const lane = S.state.editLanes.find(l => l.active) || S.state.editLanes[0], scroll = document.querySelector('#scroll');
            scroll.scrollLeft = geometry.xOf(lane.notes[0].start) - 20;
            scroll.scrollTop = geometry.yOf(lane.notes[0].pitch) - scroll.clientHeight / 2;
            const ctx = document.querySelector('#stage').getContext('2d'), original = ctx.fillText, fonts = [];
            ctx.fillText = function(...args) { fonts.push(this.font); return original.apply(this, args); };
            try { notes.drawNoteFx(); } finally { ctx.fillText = original; }
            return fonts.filter(font => !font.includes('Mono')).length;
        }""", {"size": size, "row": row})
        for size in (10, 16):
            self.assertGreater(labels_at(size, 10), 0, f"{size} px labels show on a 10 px row")
            self.assertEqual(labels_at(size, 6), 0, f"and not on a row too short for any label ({size} px)")

    def test_effect_tags_are_spelled_out_per_note_and_do_not_move_with_the_view(self):
        """Effects are tagged outside the note, so a name never hides for them; a run of palm mutes shares one chip."""
        self.open_reference_project()
        result = self.page.evaluate("""async () => {
            const {S} = await import('/store.js'), {PX_PER_SEC} = await import('/constants.js');
            const geometry = await import('/geometry.js'), tags = await import('/effect-tag-paint.js');
            S.zoomX = 6; S.pxPerSec = PX_PER_SEC * S.zoomX; geometry.layout();
            const lane = S.state.editLanes.find(l => l.active) || S.state.editLanes[0], base = lane.notes[0];
            lane.notes = [0, .25, .5, .75, 1].map((t, i) => ({ ...base, id: "fx" + i, start: 10 + t, end: 10.25 + t,
              fx: i < 3 ? { palmMute: true } : i === 3 ? { accent: true } : undefined }));
            S.voicingRevision++;
            const scroll = document.querySelector('#scroll');
            const ctx = document.querySelector('#stage').getContext('2d'), original = ctx.fillText;
            const paint = (left, top, width) => {
                scroll.scrollLeft = geometry.xOf(10) - left; scroll.scrollTop = top;
                const seen = [];
                ctx.fillText = function(text, x, y) { seen.push([text, Math.round(x), Math.round(y)]); return original.call(this, text, x, y); };
                try { tags.drawEffectTags(scroll.scrollLeft, scroll.scrollLeft + width); } finally { ctx.fillText = original; }
                return seen;
            };
            const top = geometry.yOf(base.pitch) - scroll.clientHeight / 2;
            const first = paint(40, top, scroll.clientWidth), scrolled = paint(30, top - 25, scroll.clientWidth - 200);
            S.zoomX = .4; S.pxPerSec = PX_PER_SEC * S.zoomX; geometry.layout();   // too tight for the words
            const narrowTop = geometry.yOf(base.pitch) - scroll.clientHeight / 2;
            return { first, scrolled, narrow: paint(40, narrowTop, scroll.clientWidth) };
        }""")
        self.assertEqual(sorted(text for text, _, _ in result["first"]), ["Accent", "Palm mute"],
                         "three palm mutes in a row share one chip, spelled out; the accent has its own")
        self.assertEqual(sorted(text for text, _, _ in result["narrow"]), ["Acc.", "PM"],
                         "where the words do not fit before the next note they shrink to their short forms")
        self.assertTrue(result["scrolled"], "the smaller view still shows a tag")
        for tag in result["scrolled"]:
            self.assertIn(tag, result["first"], "scrolling or a smaller view leaves every tag where it is")

    def test_effect_tags_of_close_notes_share_a_row(self):
        """At a low zoom two dead notes a few pixels apart each get an X chip under their note, on a row of their own where the chips would touch."""
        self.open_reference_project()
        rows = self.page.evaluate("""async () => {
            const {S} = await import('/store.js'), {PX_PER_SEC} = await import('/constants.js');
            const geometry = await import('/geometry.js'), tags = await import('/effect-tag-paint.js');
            S.zoomX = .4; S.pxPerSec = PX_PER_SEC * S.zoomX; geometry.layout();
            const lane = S.state.editLanes.find(l => l.active) || S.state.editLanes[0], base = lane.notes[0];
            lane.notes = [0, .2, .4].map((t, i) => ({ ...base, id: 'dead' + i, start: 10 + t, end: 10.1 + t, fx: i < 2 ? { dead: true } : undefined }));
            S.voicingRevision++;
            const scroll = document.querySelector('#scroll');
            scroll.scrollLeft = geometry.xOf(10) - 40;
            scroll.scrollTop = geometry.yOf(base.pitch) - scroll.clientHeight / 2;
            const ctx = document.querySelector('#stage').getContext('2d'), original = ctx.fillText, seen = [];
            ctx.fillText = function(text, x, y) { seen.push([text, y]); return original.call(this, text, x, y); };
            try { tags.drawEffectTags(scroll.scrollLeft, scroll.scrollLeft + scroll.clientWidth); } finally { ctx.fillText = original; }
            return seen;
        }""")
        self.assertEqual([text for text, _ in rows], ["X", "X"])
        self.assertLessEqual(abs(rows[0][1] - rows[1][1]), 14, "both marks sit under their notes, at most one row apart")

    def test_note_label_font_size_preview_apply_and_cancel(self):
        self.open_reference_project()
        page = self.page
        self.open_settings('trace')
        slider = page.locator('#noteLabelSize')
        expect(slider).to_have_value('12')
        # Label sizes drawn in the preview and on the stage; the bar numbers (monospace) aside.
        sizes = lambda: page.evaluate("""async () => {
            const preview = await import('./editor-previews.js');
            const notes = await import('./note-render.js');
            const capture = (id, paint) => {
                const ctx=document.querySelector(id).getContext('2d'), original=ctx.fillText, fonts=[];
                ctx.fillText=function(...args){fonts.push(this.font); return original.apply(this,args);};
                try{paint();}finally{ctx.fillText=original;}
                return fonts.filter(f => !f.includes('Mono')).map(f => parseFloat(f.match(/([0-9.]+)px/)[1]));
            };
            return {preview:capture('#noteAppearancePreview',preview.drawNoteAppearancePreview),
                actual:capture('#stage',notes.drawNoteFx)};
        }""")
        # A label has one size, and a note too short or narrow for it goes without:
        # zoom the stage until 16 px labels fit. The preview sizes its own rows to fit.
        page.evaluate("""async () => {
            const {S} = await import('/store.js'), {PX_PER_SEC} = await import('/constants.js');
            const geometry = await import('/geometry.js');
            S.zoomY = 1.5; S.zoomX = 6; S.pxPerSec = PX_PER_SEC * S.zoomX; geometry.layout();
            const lane = S.state.editLanes.find(l => l.active) || S.state.editLanes[0];
            document.querySelector('#scroll').scrollLeft = geometry.xOf(lane.notes[0].start) - 20;
        }""")
        slider.evaluate("el => {el.value='10'; el.dispatchEvent(new Event('input', {bubbles:true}));}")
        expect(page.locator('#noteLabelSizeValue')).to_have_text('10 px')
        small = sizes()
        slider.evaluate("el => {el.value='16'; el.dispatchEvent(new Event('input', {bubbles:true}));}")
        expect(page.locator('#noteLabelSizeValue')).to_have_text('16 px')
        fonts = sizes()
        for key in ('preview', 'actual'):
            self.assertTrue(fonts[key], key)
            self.assertLessEqual(max(fonts[key]), 16 + 1e-6, fonts)
            self.assertGreater(max(fonts[key]), max(small[key]), (small, fonts))
        page.locator('#noteAppearancePreview').scroll_into_view_if_needed()
        page.screenshot(path='design-shots/editor-note-appearance.png')
        page.click('#settingsApply')
        slider.evaluate("el => {el.value='10'; el.dispatchEvent(new Event('input', {bubbles:true}));}")
        page.click('#settingsModalClose')
        self.open_settings('trace')
        expect(slider).to_have_value('16')
        expect(page.locator('#noteLabelSizeValue')).to_have_text('16 px')
        page.click('#settingsModalClose')
        page.reload()
        page.click('#welcomeSettingsBtn')
        page.click('[data-settings-pane=trace]')
        expect(slider).to_have_value('16')

    def test_playback_and_fretboard_preferences(self):
        self.open_reference_project()
        page = self.page
        self.open_settings('trace')
        expect(page.locator("#playbackScrollMode")).to_have_value("page")
        expect(page.locator("#fretboardStringOrder")).to_have_value("low-bottom")
        expect(page.locator("#fretboardAnimations")).to_be_checked()
        page.locator("input[name=playbackScrollMode][value=follow]").check(force=True)
        page.click("[data-settings-pane=fretboard]")
        page.select_option("#fretboardStringOrder", "low-top")
        page.uncheck("#fretboardAnimations")
        page.click("#settingsModalClose")
        expect(page.locator("#playbackScrollMode")).to_have_value("page")
        expect(page.locator("#fretboardStringOrder")).to_have_value("low-bottom")
        expect(page.locator("#fretboardAnimations")).to_be_checked()
        self.open_settings("trace")
        page.locator("input[name=playbackScrollMode][value=follow]").check(force=True)
        page.click("[data-settings-pane=fretboard]")
        page.select_option("#fretboardStringOrder", "low-top")
        page.uncheck("#fretboardAnimations")
        self.apply_settings_and_close()
        # Exercise the actual transport reveal path.
        positions = page.evaluate("""async () => {
            const { seekPlayback, revealPlaybackPosition } = await import('/playback.js');
            const { stopViewportMotion, viewportMoving } = await import('/viewport-motion.js');
            stopViewportMotion();
            const { S } = await import('/store.js');
            const scroll = document.querySelector('#scroll');
            seekPlayback(12);
            scroll.scrollLeft = 0;
            revealPlaybackPosition();
            for (let i = 0; i < 120 && viewportMoving(); i++) await new Promise(requestAnimationFrame);
            const followed = scroll.scrollLeft;
            const expected = Math.min(scroll.scrollWidth - scroll.clientWidth, 12 * S.pxPerSec - 60);
            return { followed, expected };
        }""")
        self.assertAlmostEqual(positions["followed"], positions["expected"], delta=1)
        # Flip the real canvas: tuning labels stay readable and swap vertical order.
        labels = page.evaluate("""async () => {
            const { setFretboardVisible, drawFretboard } = await import('/fretboard.js');
            setFretboardVisible(true);
            await new Promise(requestAnimationFrame);
            const ctx = document.querySelector('#fretboard').getContext('2d');
            const original = ctx.fillText;
            const orders = [];
            try {
                for (const value of ['low-bottom', 'low-top']) {
                    document.querySelector('#fretboardStringOrder').value = value;
                    const texts = [];
                    ctx.fillText = function(text, x, y, ...args) {
                        if (/^[A-G]#?-?[0-9]$/.test(String(text))) texts.push({ text, y });
                        return original.call(this, text, x, y, ...args);
                    };
                    drawFretboard();
                    orders.push(texts);
                }
            } finally { ctx.fillText = original; }
            return orders;
        }""")
        self.assertGreaterEqual(len(labels[0]), 4)
        self.assertEqual([x["text"] for x in labels[0]], [x["text"] for x in labels[1]])
        self.assertLess(labels[0][0]["y"], labels[0][-1]["y"])
        self.assertGreater(labels[1][0]["y"], labels[1][-1]["y"])
        page.reload()
        expect(page.locator("#playbackScrollMode")).to_have_value("follow")
        expect(page.locator("#fretboardStringOrder")).to_have_value("low-top")
        expect(page.locator("#fretboardAnimations")).not_to_be_checked()

    def test_legacy_no_follow_preference_becomes_page(self):
        page = self.page
        page.evaluate("localStorage.setItem('cw.settings', JSON.stringify({playbackScrollMode:'off'}))")
        page.reload()
        expect(page.locator('#playbackScrollMode')).to_have_value('page')
        expect(page.locator('input[name=playbackScrollMode][value=page]')).to_be_checked()
        self.assertEqual(page.locator('input[name=playbackScrollMode]').count(), 2)
        self.assertEqual(page.evaluate("JSON.parse(localStorage.getItem('cw.settings')).playbackScrollMode"), 'page')

    def test_manual_scrolling_suspends_playback_follow_until_restart(self):
        self.open_reference_project()
        self.page.emulate_media(reduced_motion='reduce')
        results = self.page.evaluate("""async () => {
            const { playTransport, pauseTransport, seekPlayback, revealPlaybackPosition } = await import('/playback.js');
            const { stopViewportMotion, followViewportTo } = await import('/viewport-motion.js');
            const scroll = document.querySelector('#scroll');
            const { S } = await import('/store.js');
            const frame = () => new Promise(requestAnimationFrame);
            const results = [];
            for (const mode of ['page', 'follow']) for (const gesture of ['wheel', 'overview', 'scrollbar']) {
                pauseTransport(); stopViewportMotion();
                document.querySelector('#playbackScrollMode').value = mode;
                seekPlayback(12); scroll.scrollLeft = 0;
                await playTransport(); await frame(); await frame();
                const before = scroll.scrollLeft;
                if (gesture === 'wheel') {
                    scroll.dispatchEvent(new WheelEvent('wheel', {deltaY:-180, bubbles:true, cancelable:true}));
                } else if (gesture === 'overview') {
                    followViewportTo(100);
                } else {
                    const rect = scroll.getBoundingClientRect();
                    scroll.dispatchEvent(new PointerEvent('pointerdown', {clientX:rect.left+20, clientY:rect.top+scroll.clientHeight+1}));
                    scroll.scrollLeft = 100;
                }
                const manual = scroll.scrollLeft;
                seekPlayback(20); revealPlaybackPosition();
                await frame(); await frame();
                const held = scroll.scrollLeft;
                pauseTransport(); scroll.scrollLeft = 0;
                await playTransport(); await frame(); await frame();
                const resumed = scroll.scrollLeft;
                results.push({mode, gesture, before, manual, held, resumed});
            }
            pauseTransport();
            return results;
        }""")
        for result in results:
            self.assertGreater(result['before'], 100, result)
            self.assertNotEqual(result['before'], result['manual'], result)
            self.assertEqual(result['held'], result['manual'], result)
            self.assertGreater(result['resumed'], result['manual'] + 100, result)

    def test_pausing_does_not_jump_the_view_back_to_the_playhead(self):
        self.open_reference_project()
        self.page.emulate_media(reduced_motion='reduce')
        result = self.page.evaluate("""async () => {
            const { playTransport, pauseTransport, seekPlayback } = await import('/playback.js');
            const { stopViewportMotion } = await import('/viewport-motion.js');
            const scroll = document.querySelector('#scroll');
            const frame = () => new Promise(requestAnimationFrame);
            pauseTransport(); stopViewportMotion();
            document.querySelector('#playbackScrollMode').value = 'page';
            seekPlayback(12); scroll.scrollLeft = 0;
            await playTransport(); await frame(); await frame();
            const head = scroll.scrollLeft;   // playing follows the playhead
            // Scroll away by hand while it plays (the wheel suspends following), then pause.
            scroll.dispatchEvent(new WheelEvent('wheel', {deltaY:-180, bubbles:true, cancelable:true}));
            scroll.scrollLeft = 0;
            await frame();
            pauseTransport();
            await frame(); await frame(); await frame();
            return { head, paused: scroll.scrollLeft };
        }""")
        self.assertGreater(result['head'], 100, result)
        self.assertEqual(result['paused'], 0, 'the view stays where it was scrolled to')

    def test_playback_scrolling_resumes_after_two_seconds_with_playhead_in_frame(self):
        self.open_reference_project()
        self.page.emulate_media(reduced_motion='reduce')
        results = self.page.evaluate("""async () => {
            const { playTransport, pauseTransport, seekPlayback, playbackTime } = await import('/playback.js');
            const { manualViewportNavigation, stopViewportMotion } = await import('/viewport-motion.js');
            const { S } = await import('/store.js');
            const scroll = document.querySelector('#scroll'), audio = document.querySelector('#audio');
            const wait = ms => new Promise(resolve => setTimeout(resolve, ms));
            const originalRate = audio.playbackRate, results = [];
            try {
                // Keep the playhead in the paging edge zone for the full idle
                // interval, so both Page and Follow have a visible resume.
                audio.playbackRate = .125;
                for (const mode of ['page', 'follow']) {
                    pauseTransport(); stopViewportMotion();
                    document.querySelector('#playbackScrollMode').value = mode;
                    seekPlayback(12); await playTransport();
                    manualViewportNavigation(); scroll.scrollLeft = 0;
                    await wait(2150);
                    const outside = scroll.scrollLeft;
                    manualViewportNavigation();
                    scroll.scrollLeft = playbackTime() * S.pxPerSec - scroll.clientWidth + 45;
                    const returned = scroll.scrollLeft;
                    await wait(1000);
                    const beforeTimeout = scroll.scrollLeft;
                    // More movement restarts the complete two-second window.
                    scroll.scrollLeft += 30;
                    const moved = scroll.scrollLeft;
                    await wait(1300);
                    const afterMovement = scroll.scrollLeft;
                    await wait(1050);
                    const resumed = scroll.scrollLeft;
                    results.push({mode, outside, returned, beforeTimeout, moved, afterMovement, resumed});
                }
            } finally { pauseTransport(); audio.playbackRate = originalRate; }
            return results;
        }""")
        for result in results:
            self.assertEqual(result['outside'], 0, result)
            self.assertEqual(result['beforeTimeout'], result['returned'], result)
            self.assertEqual(result['afterMovement'], result['moved'], result)
            self.assertGreater(result['resumed'], result['moved'] + 100, result)

    def test_playback_follow_eases_and_retargets(self):
        self.open_reference_project()
        result = self.page.evaluate("""async () => {
            const { seekPlayback, revealPlaybackPosition } = await import('/playback.js');
            const { stopViewportMotion, viewportMoving } = await import('/viewport-motion.js');
            const { S } = await import('/store.js');
            const scroll = document.querySelector('#scroll');
            const mode = document.querySelector('#playbackScrollMode');
            const frame = () => new Promise(requestAnimationFrame);
            const target = t => Math.min(scroll.scrollWidth - scroll.clientWidth, t * S.pxPerSec - 60);
            stopViewportMotion(); scroll.scrollLeft = 0;
            mode.value = 'follow';
            seekPlayback(8); revealPlaybackPosition();
            const immediate = scroll.scrollLeft;
            await frame(); await frame(); revealPlaybackPosition();
            const catchingUp = scroll.scrollLeft;
            // Seek again during the ease: it must update the destination, not wait
            // for the old destination or snap straight to the new one.
            seekPlayback(16); revealPlaybackPosition();
            const retargeted = scroll.scrollLeft;
            const samples = [];
            for (let i = 0; i < 8; i++) {
                await frame(); revealPlaybackPosition(); samples.push(scroll.scrollLeft);
            }
            for (let i = 0; i < 120 && viewportMoving(); i++) await frame();
            const settled = scroll.scrollLeft;
            seekPlayback(4); revealPlaybackPosition();
            await frame(); await frame();
            stopViewportMotion();
            const stopped = scroll.scrollLeft;
            await frame(); await frame();
            return { immediate, catchingUp, retargeted, samples, settled, target: target(16),
                firstTarget: target(8), stopped, afterStop: scroll.scrollLeft, moving: viewportMoving() };
        }""")
        self.assertEqual(result["immediate"], 0)
        self.assertGreater(result["catchingUp"], 0)
        self.assertLess(result["catchingUp"], result["firstTarget"])
        self.assertEqual(result["retargeted"], result["catchingUp"])
        self.assertGreater(result["samples"][-1], result["firstTarget"])
        self.assertTrue(all(a <= b for a, b in zip(result["samples"], result["samples"][1:])))
        self.assertAlmostEqual(result["settled"], result["target"], delta=1)
        self.assertEqual(result["stopped"], result["afterStop"])
        self.assertFalse(result["moving"])

    def test_playback_follow_locks_after_catchup(self):
        self.open_reference_project()
        result = self.page.evaluate("""async () => {
            const { S } = await import('/store.js');
            const { seekPlayback, revealPlaybackPosition } = await import('/playback.js');
            const { stopViewportMotion, viewportMoving } = await import('/viewport-motion.js');
            const scroll = document.querySelector('#scroll');
            document.querySelector('#playbackScrollMode').value = 'follow';
            stopViewportMotion(); scroll.scrollLeft = 0;
            seekPlayback(8); revealPlaybackPosition();
            const immediate = scroll.scrollLeft;
            const samples = [];
            for (let i = 0; i < 40; i++) {
                await new Promise(requestAnimationFrame);
                // Advance the clock without seeking: ordinary continuous playback.
                S.scoreTime = 8 + i / 60;
                revealPlaybackPosition();
                const expected = Math.min(scroll.scrollWidth - scroll.clientWidth, S.scoreTime * S.pxPerSec - 60);
                samples.push({ error: Math.abs(scroll.scrollLeft - expected), moving: viewportMoving() });
            }
            seekPlayback(16); revealPlaybackPosition();
            const seekEases = viewportMoving();
            for (let i = 0; i < 120 && viewportMoving(); i++) await new Promise(requestAnimationFrame);
            scroll.scrollLeft = 0;
            revealPlaybackPosition();
            const manualEases = viewportMoving();
            stopViewportMotion();
            return { immediate, samples, seekEases, manualEases };
        }""")
        self.assertEqual(result["immediate"], 0)
        for sample in result["samples"][-10:]:
            self.assertLessEqual(sample["error"], 0.5, "locked following has no easing lag")
            self.assertFalse(sample["moving"], "easing stays off once caught up")
        self.assertTrue(result["seekEases"])
        self.assertTrue(result["manualEases"])

    def test_artifact_previews_fit_when_sidebar_shrinks(self):
        self.open_reference_project()
        page = self.page
        page.emulate_media(reduced_motion="reduce")
        page.evaluate("""async () => {
            const { S } = await import('/store.js');
            const { markMotif } = await import('/motifs.js');
            markMotif(S.state.editLanes[0].notes.filter(n => n.start >= 8 && n.start < 12), 'motif_v2_1');
            (await import('/artifacts.js')).renderArtifacts();
        }""")
        expect(page.locator('#motifList .artifact-preview')).to_have_count(1)
        panel = page.locator('#artifactsPanel')
        for width in [400, 280, 260, 240, 220, 300]:
            grip = page.locator('#artifactsResize').bounding_box()
            x, y = grip['x'] + grip['width'] / 2, grip['y'] + grip['height'] / 2
            current = panel.bounding_box()['width']
            page.mouse.move(x, y)
            page.mouse.down()
            page.mouse.move(x + current - width, y, steps=5)
            page.mouse.up()
            bounds = page.locator('.artifact-preview').evaluate_all("""previews => previews.map(preview => {
                const row = preview.closest('.artifact-row').getBoundingClientRect();
                const stage = preview.querySelector('.artifact-preview-stage').getBoundingClientRect();
                const canvas = preview.querySelector('canvas').getBoundingClientRect();
                const footer = preview.querySelector('.artifact-preview-footer').getBoundingClientRect();
                const move = preview.querySelector('.artifact-jump').getBoundingClientRect();
                return { rowLeft: row.left, rowRight: row.right, stageRight: stage.right,
                    canvasLeft: canvas.left, canvasRight: canvas.right, footerRight: footer.right,
                    moveRight: move.right, canvasWidth: canvas.width };
            })""")
            self.assertEqual(len(bounds), 3)
            for box in bounds:
                self.assertGreater(box['canvasWidth'], 0)
                self.assertGreaterEqual(box['canvasLeft'], box['rowLeft'])
                for key in ['stageRight', 'canvasRight', 'footerRight', 'moveRight']:
                    self.assertLessEqual(box[key], box['rowRight'], f'{key} overflows at sidebar width {width}')

    def test_home_screen_works_by_keyboard_and_the_editor_keeps_its_keys(self):
        page = self.page
        focused = "() => document.activeElement.id"
        inside = "() => !!document.activeElement.closest('#welcome, #titlebar') || document.activeElement === document.body"

        def walk():
            seen = []
            for _ in range(12):
                page.keyboard.press("Tab")
                self.assertTrue(page.evaluate(inside), "Tab left the home screen")
                seen.append(page.evaluate(focused))
            return seen

        self.assertTrue({"welcomeNew", "welcomeOpen", "welcomeGp"} <= set(walk()))
        page.locator("#welcomeNew").focus()
        page.keyboard.press("Space")
        expect(page.locator("#npDrop")).to_be_visible()
        page.keyboard.press("Escape")
        expect(page.locator("#npDrop")).to_be_hidden()

        self.open_reference_project()
        page.keyboard.press("Tab")
        self.assertEqual(page.evaluate("() => document.activeElement.tagName"), "BODY")
        page.click("#homeBtn")
        self.assertIn("welcomeNew", walk())

    def test_home_screen_arrows_move_between_the_columns(self):
        self.open_reference_project()
        page = self.page
        with page.expect_response(lambda response: response.request.method == "POST" and response.url.endswith(f"/api/projects/{self.reference_job}")):
            page.keyboard.press("Control+s")
        page.reload()
        row = page.locator("#recentList .lib-row >> nth=0").first
        expect(row).to_be_focused()
        expect(row).to_have_attribute("aria-selected", "true")

        def press(key, target):
            page.keyboard.press(key)
            expect(page.locator(target)).to_be_focused()

        expect(page.locator("#libOpen")).to_be_visible()
        expect(page.locator("#welcomeDetailBody .lp-layer .lp-sub").first).to_have_text("Lead · E Standard")
        press("ArrowRight", "#libOpen")   # this project has no audio, so no Play
        press("ArrowRight", "#libDelete")
        press("ArrowLeft", "#libOpen")
        press("ArrowLeft", "#recentList .lib-row >> nth=0")
        press("ArrowLeft", "#welcomeNew")
        press("ArrowDown", "#welcomeOpen")
        press("ArrowDown", "#welcomeGp")
        press("ArrowDown", "#welcomeSettingsBtn")
        press("ArrowRight", "#welcomeUpdateBtn")
        press("ArrowRight", "#recentList .lib-row >> nth=0")
        press("ArrowLeft", "#welcomeUpdateBtn")
        press("ArrowUp", "#welcomeGp")
        press("ArrowRight", "#recentList .lib-row >> nth=0")
        press("ArrowUp", "#recentSearch")
        press("ArrowRight", "#recentPageSize")
        press("ArrowDown", "#recentList .lib-row >> nth=0")
        press("ArrowRight", "#libOpen")
        press("Escape", "#recentList .lib-row >> nth=0")   # the pane is gone, its project keeps the focus

    def test_home_screen_volume_changes_only_after_enter_or_space(self):
        self.open_reference_project()
        page = self.page
        with page.expect_response(lambda response: response.request.method == "POST" and response.url.endswith(f"/api/projects/{self.reference_job}")):
            page.keyboard.press("Control+s")
        # The player needs a project with audio; the arrows never fetch the audio itself.
        page.route("**/preview", lambda route: route.fulfill(json={"duration": 24, "stem": "master", "stems": [], "layers": [], "sections": []}))
        page.reload()
        slider = page.locator(".lp-slide input")
        expect(page.locator(".lp-play")).to_be_visible()
        page.keyboard.press("ArrowRight")
        page.keyboard.press("ArrowRight")
        expect(page.locator(".lp-mute")).to_be_focused()
        page.keyboard.press("ArrowLeft")
        expect(slider).to_be_focused()
        start = slider.input_value()
        page.keyboard.press("ArrowLeft")   # closed: the arrows walk past, back to Play
        expect(page.locator(".lp-play")).to_be_focused()
        self.assertEqual(slider.input_value(), start)
        for key in ["Enter", " "]:
            slider.focus()
            page.keyboard.press(key)
            before = int(slider.input_value())
            page.keyboard.press("ArrowLeft")
            self.assertEqual(int(slider.input_value()), before - 5)
            expect(slider).to_be_focused()
            page.keyboard.press(key)
            page.keyboard.press("ArrowLeft")
            expect(page.locator(".lp-play")).to_be_focused()
        slider.focus()
        page.keyboard.press("Enter")
        page.keyboard.press("Escape")   # leaves the slider closed, the details stay
        expect(slider).to_be_focused()
        expect(slider).not_to_have_attribute("data-adjusting", "")
        expect(page.locator("#libOpen")).to_be_visible()

    def test_settings_arrows_open_pages_and_choose_only_on_enter(self):
        page = self.page
        def nav(name):
            return page.locator(f'[data-settings-pane="{name}"]')
        def press(key, target):
            page.keyboard.press(key)
            expect(target).to_be_focused()

        page.click("#welcomeSettingsBtn")
        expect(nav("general")).to_be_focused()
        press("ArrowDown", nav("keys"))
        expect(page.locator("#spKeys")).to_be_visible()
        press("ArrowUp", nav("general"))
        expect(page.locator("#spGeneral")).to_be_visible()

        chosen = page.locator('#spGeneral input[type="radio"]:checked')
        before = chosen.input_value()
        toggle = page.locator('#spGeneral [aria-controls="generalSectionAppearance"]')
        press("ArrowRight", toggle)
        page.keyboard.press("Enter")
        expect(toggle).to_have_attribute("aria-expanded", "false")
        page.keyboard.press("Enter")
        expect(toggle).to_have_attribute("aria-expanded", "true")
        press("ArrowDown", chosen)
        self.assertEqual(before, "system")
        other = page.locator('#spGeneral input[name="theme"][value="dark"]')
        press("ArrowRight", other)
        expect(other).not_to_be_checked()   # the arrows only move
        page.keyboard.press("Enter")
        expect(other).to_be_checked()

        scale = page.locator("#uiScale")
        press("ArrowDown", scale)
        value = scale.input_value()
        page.keyboard.press("Enter")
        page.keyboard.press("ArrowRight")
        self.assertNotEqual(scale.input_value(), value)
        page.keyboard.press("Enter")
        value = scale.input_value()
        press("ArrowLeft", nav("general"))   # closed again: left leaves the page
        self.assertEqual(scale.input_value(), value)

        nav("trace").focus()
        page.keyboard.press("Enter")
        dropdown = page.locator("#spectrogramNoteNames")
        press("ArrowDown", dropdown)
        page.keyboard.press("Enter")   # opens it
        expect(dropdown).not_to_be_focused()
        press("Escape", dropdown)      # closes only the dropdown
        expect(page.locator("#settingsModal")).to_be_visible()

        # A changed setting brings up Apply, below the page.
        nav("fretboard").focus()
        page.keyboard.press("Enter")
        animation, onion = page.locator("#fretboardAnimations"), page.locator("#fretboardOnionEnabled")
        animation.focus()
        page.keyboard.press("Enter")
        expect(animation).not_to_be_checked()
        press("ArrowDown", onion)
        previous, following = page.locator("#onionAlphaPrev"), page.locator("#onionAlphaNext")
        press("ArrowDown", previous)
        press("ArrowDown", following)
        press("ArrowDown", page.locator("#settingsCancel"))
        press("ArrowRight", page.locator("#settingsApply"))
        press("ArrowUp", following)
        press("ArrowUp", previous)
        press("ArrowUp", onion)
        press("ArrowUp", animation)
        press("ArrowLeft", nav("fretboard"))
        page.keyboard.press("Escape")
        expect(page.locator("#settingsModal")).to_be_hidden()
        expect(page.locator("#welcomeSettingsBtn")).to_be_focused()

    def test_settings_arrows_walk_the_tuning_and_tone_editors(self):
        page = self.page
        def press(key, target):
            page.keyboard.press(key)
            expect(target).to_be_focused()

        page.click("#welcomeSettingsBtn")
        page.locator('[data-settings-pane="tunings"]').click()
        tiles = page.locator("#tuningList .tuning-item")
        expect(tiles.first).to_have_attribute("aria-selected", "true")
        tiles.first.focus()
        press("ArrowRight", tiles.nth(1))
        expect(tiles.nth(1)).to_have_attribute("aria-selected", "false")   # the arrows only move
        press("ArrowDown", tiles.nth(6))                                   # the same column
        page.keyboard.press("Enter")
        expect(tiles.nth(6)).to_have_attribute("aria-selected", "true")
        expect(tiles.nth(6)).to_be_focused()
        up = page.locator('[data-string="4"] [aria-label$="up a semitone"]')
        up.focus()
        press("ArrowRight", page.locator('[data-string="3"] [aria-label$="up a semitone"]'))
        press("ArrowDown", page.locator('[data-string="3"] .tuning-pitch'))
        page.locator("#settingsCancel").click() if page.locator("#settingsCancel").is_visible() else None

        page.locator('[data-settings-pane="sounds"]').click()
        page.wait_for_timeout(1000)   # the preset library draws the chain again once it has loaded
        amp = page.locator('#soundChain [data-slot="Amp"]')
        expect(amp).to_have_attribute("aria-pressed", "true")
        amp.focus()
        expect(amp).to_be_focused()
        page.keyboard.press("ArrowDown")
        reached = page.locator("#soundChain .sound-chain-item:focus")
        expect(reached).to_have_attribute("aria-pressed", "true")         # shown at once
        expect(amp).to_have_attribute("aria-pressed", "false")
        press("ArrowUp", amp)
        knobs = page.locator("#soundDevices .sound-hidden-range")
        knobs.first.focus()
        value = knobs.first.input_value()
        press("ArrowRight", knobs.nth(1))
        press("ArrowLeft", knobs.first)
        self.assertEqual(knobs.first.input_value(), value)
        page.keyboard.press("Enter")
        page.keyboard.press("ArrowDown")
        expect(knobs.first).to_be_focused()
        self.assertNotEqual(knobs.first.input_value(), value)
        page.keyboard.press("Escape")                                      # closes only the knob
        expect(page.locator("#settingsModal")).to_be_visible()
        press("ArrowRight", knobs.nth(1))
        amp.focus()
        page.keyboard.press("Enter")                                       # the device list
        expect(page.locator("#soundGearSearch")).to_be_focused()
        press("ArrowDown", page.locator("#soundGearSelect"))

    def test_welcome_detail_stays_visible_and_empty_states_align(self):
        self.open_reference_project()
        page = self.page
        page.click("#homeBtn")
        expect(page.locator("#welcomeDetail")).to_be_visible()
        page.locator("#recentSearch").fill("no matching project")

        no_match = page.locator("#recentList .recent-empty span")
        no_selection = page.locator("#welcomeDetailBody .recent-empty span")
        expect(no_match).to_have_text("No projects match your search")
        expect(no_selection).to_have_text("No project selected")
        expect(page.locator(".welcome-detail-actions")).to_be_hidden()
        expect(no_match).to_be_visible()
        expect(no_selection).to_be_visible()   # both can still be fading in when the text is already there
        # Measured until they settle: the lists can still redraw after the text shows.
        page.wait_for_function("""() => {
            const [a, b] = ['#recentList', '#welcomeDetailBody'].map(list => {
                const box = document.querySelector(`${list} .recent-empty span`)?.getBoundingClientRect();
                return box?.height ? box.y + box.height / 2 : NaN;
            });
            return Math.abs(a - b) <= 1;
        }""")

        page.locator("#recentSearch").fill("")
        page.locator(f'#recentList .lib-row[data-job="{self.reference_job}"]').click()
        expect(page.locator(".welcome-detail-actions")).to_be_visible()
        expect(page.locator("#welcomeDetailBody .lp-top")).to_be_visible()

    def test_artifact_example_and_reference_navigation(self):
        self.open_reference_project()
        page = self.page
        # Reopen through the ordinary library, as with every user project.
        page.click("#homeBtn")
        page.locator(f'#recentList .lib-row[data-job="{self.reference_job}"]').dblclick()
        expect(page.locator("#artifactsPanel")).to_be_visible()
        expect(page.locator("#artifactList .artifact-row")).to_have_count(2)
        expect(page.locator("#artifactList .artifact-jump")).to_have_count(2)
        expect(page.locator(".artifact-preview-canvas")).to_have_count(2)
        page.locator('.artifact-row[data-reference="1"] .artifact-instance-next').click()
        motion = page.evaluate("""async () => {
            document.querySelector('#artifactList .artifact-jump').click();
            const { viewportMoving } = await import('/viewport-motion.js');
            return viewportMoving();
        }""")
        self.assertTrue(motion)
        page.wait_for_function("async () => !(await import('/viewport-motion.js')).viewportMoving()")
        state = page.evaluate("""async () => {
            const { S } = await import('/store.js');
            return { time: S.scoreTime, selected: S.selection.size,
                scroll: document.querySelector('#scroll').scrollLeft, job: S.state.job };
        }""")
        self.assertEqual(state["time"], 16)
        self.assertEqual(state["selected"], 6)
        self.assertGreater(state["scroll"], 0)
        stored = page.request.get(f"{self.url}api/projects/{state['job']}").json()
        self.assertEqual(len(stored["editLanes"][0]["refBoxes"]["1"]["anchors"]), 2)
        page.emulate_media(reduced_motion="reduce")
        panel = page.locator("#artifactsPanel")
        original_width = panel.bounding_box()["width"]
        grip = page.locator("#artifactsResize").bounding_box()
        x, y = grip["x"] + grip["width"] / 2, grip["y"] + grip["height"] / 2
        page.mouse.move(x, y)
        page.mouse.down()
        page.mouse.move(x - 80, y, steps=8)
        page.mouse.up()
        width = panel.bounding_box()["width"]
        self.assertAlmostEqual(width, original_width + 80, delta=2)
        page.click("#artifactsChevron")
        expect(panel).to_have_attribute("data-collapsed", "")
        expect(page.locator("#artifactsToggle")).to_have_attribute("aria-expanded", "false")
        self.assertTrue(page.locator("#artifactsContent").evaluate("el => el.inert"))
        page.mouse.move(700, 40)
        self.assertAlmostEqual(panel.bounding_box()["width"], 28, delta=1)
        panel.hover()
        self.assertAlmostEqual(panel.bounding_box()["width"], 40, delta=1)
        page.click("#artifactsToggle")
        expect(panel).not_to_have_attribute("data-collapsed", "")
        self.assertAlmostEqual(panel.bounding_box()["width"], width, delta=1)
        # Drag across the fold threshold, then pull back out from the narrow strip.
        grip = page.locator("#artifactsResize").bounding_box()
        x = grip["x"] + grip["width"] / 2
        page.mouse.move(x, y)
        page.mouse.down()
        page.mouse.move(x + width - 100, y, steps=8)
        page.mouse.up()
        expect(panel).to_have_attribute("data-collapsed", "")
        page.mouse.move(700, 40)
        page.reload()
        page.locator(f'#recentList .lib-row[data-job="{self.reference_job}"]').dblclick()
        expect(panel).to_have_attribute("data-collapsed", "")
        page.locator("#artifactsResize").dblclick()
        expect(panel).not_to_have_attribute("data-collapsed", "")
        self.assertAlmostEqual(panel.bounding_box()["width"], width, delta=1)
        page.locator("#artifactsResize").dblclick()
        expect(panel).to_have_attribute("data-collapsed", "")
        page.mouse.move(700, 40)
        grip = page.locator("#artifactsResize").bounding_box()
        x = grip["x"] + grip["width"] / 2
        page.mouse.move(x, y)
        page.mouse.down()
        page.mouse.move(x - 280, y, steps=8)
        page.mouse.up()
        expect(panel).not_to_have_attribute("data-collapsed", "")
        self.assertGreater(panel.bounding_box()["width"], 280)
        # The retained strip can be opened directly. (Editor-page buttons keep no focus,
        # modal-focus.js, so the chevron is clicked rather than focused and pressed.)
        page.locator("#artifactsChevron").click()
        expect(panel).to_have_attribute("data-collapsed", "")
        panel.click()
        expect(panel).not_to_have_attribute("data-collapsed", "")
        # The jump reveals a hidden lane too; deletion/undo must refresh the index.
        page.evaluate("""async () => {
            const { S } = await import('/store.js');
            S.state.editLanes[0].visible = false;
        }""")
        page.locator("#artifactList .artifact-jump").first.click()
        self.assertTrue(page.evaluate("async () => (await import('/store.js')).S.state.editLanes[0].visible"))
        page.evaluate("""async () => {
            const { S } = await import('/store.js');
            const { detachRefGroup } = await import('/references.js');
            detachRefGroup(S.state.editLanes[0], 1);
        }""")
        expect(page.locator("#artifactList .artifact-row")).to_have_count(1)
        page.keyboard.press("Control+z")
        expect(page.locator("#artifactList .artifact-row")).to_have_count(2)
        expect(page.locator("#artifactList .artifact-jump")).to_have_count(2)

    def test_reference_windows_and_instance_navigation(self):
        self.open_reference_project()
        page = self.page
        expect(page.locator('#artifactList .artifact-row')).to_have_count(2)
        expect(page.locator('#artifactCount')).to_have_text('2')
        expect(page.locator('.artifact-preview-canvas')).to_have_count(2)
        first = page.locator('.artifact-row[data-reference="1"]')
        second = page.locator('.artifact-row[data-reference="2"]')
        expect(first.locator('.artifact-instance-previous')).to_be_disabled()
        first.locator('.artifact-instance-next').click()
        expect(first.locator('.artifact-preview')).to_have_attribute('data-instance', '2')
        expect(first.locator('.artifact-instance-next')).to_be_disabled()
        expect(first.locator('.artifact-preview-canvas')).to_have_attribute('aria-label', 'Reference #1, instance 2 in Guitar motif, 6 notes')
        expect(second.locator('.artifact-instance-next')).to_be_hidden()
        first.locator('.artifact-preview-play').click()
        expect(first.locator('.artifact-preview')).to_have_attribute('data-playing', '')
        second.locator('.artifact-preview-play').click()
        expect(first.locator('.artifact-preview')).not_to_have_attribute('data-playing', '')
        expect(second.locator('.artifact-preview')).to_have_attribute('data-playing', '')
        first.locator('.artifact-instance-previous').click()
        expect(first.locator('.artifact-preview')).to_have_attribute('data-instance', '1')
        second.locator('.artifact-preview-play').click()
        expect(second.locator('.artifact-preview')).not_to_have_attribute('data-playing', '')
        page.mouse.move(700, 40)
        first.locator('.artifact-reference-toggle').click()
        expect(first.locator('.artifact-preview')).to_be_hidden()
        expect(second.locator('.artifact-preview')).to_be_visible()
        page.locator('#artifactReferencesToggle').click()
        expect(page.locator('#artifactReferencesBody')).to_be_hidden()
        page.locator('#artifactReferencesToggle').click()
        expect(page.locator('#artifactReferencesBody')).to_be_visible()
        expect(first.locator('.artifact-preview')).to_be_hidden()
        first.locator('.artifact-reference-toggle').click()
        expect(first.locator('.artifact-preview')).to_be_visible()
        # Both the miniature and Move to now target the first instance again.
        first.locator('.artifact-jump').click()
        self.assertEqual(page.evaluate("async () => (await import('/store.js')).S.scoreTime"), 2)

    def test_reference_where_bar_shows_every_occurrence_and_jumps_to_one(self):
        self.open_reference_project()
        first = self.page.locator('.artifact-row[data-reference="1"]')
        ticks = first.locator('.artifact-where-tick')
        expect(first.locator('.artifact-count-chip')).to_have_text('×2')
        expect(ticks).to_have_count(2)
        expect(ticks.nth(0)).to_have_class(re.compile('is-current'))
        ticks.nth(1).click()
        expect(first.locator('.artifact-preview')).to_have_attribute('data-instance', '2')
        expect(ticks.nth(1)).to_have_class(re.compile('is-current'))
        expect(ticks.nth(0)).not_to_have_class(re.compile('is-current'))
        expect(self.page.locator('.artifact-row[data-reference="2"] .artifact-where')).to_be_hidden()

    def test_reference_hover_menu_and_live_updates(self):
        self.open_reference_project()
        page = self.page
        first = page.locator('.artifact-row[data-reference="1"]')
        preview = first.locator('.artifact-preview')
        page.evaluate("() => { window.artifactWindow = document.querySelector('.artifact-preview'); }")
        # Hovering never plays; the play button starts and stops it.
        preview.hover()
        page.wait_for_timeout(700)
        expect(preview).not_to_have_attribute('data-playing', '')
        play = first.locator('.artifact-preview-play')
        play.click()
        expect(preview).to_have_attribute('data-playing', '')
        expect(play).to_have_attribute('aria-pressed', 'true')
        play.click()
        expect(preview).not_to_have_attribute('data-playing', '')
        # The ordinary editor reference menu acts on the currently displayed instance.
        first.locator('.artifact-instance-next').click()
        preview.click(button='right')
        menu = page.locator('.ctxmenu')
        for label in ('Copy', 'Cut', 'Delete this copy', 'Delete entire reference', 'Detach entire reference (keep notes)'):
            expect(menu.get_by_text(label, exact=True)).to_be_visible()
        menu.get_by_text('Copy', exact=True).click()
        copied = page.evaluate("async () => (await import('/store.js')).S.clipboard.map(n => n.start)")
        self.assertEqual(len(copied), 6)
        self.assertEqual(min(copied), 16)
        preview.click(button='right')
        menu.get_by_text('Cut', exact=True).click()
        expect(first.locator('.artifact-preview-title')).to_contain_text('1 / 1')
        expect(first.locator('.artifact-instance-next')).to_be_hidden()
        self.assertEqual(page.evaluate("async () => (await import('/store.js')).S.state.editLanes[0].notes.length"), 11)
        page.keyboard.press('Control+z')
        expect(first.locator('.artifact-instance-next')).to_be_visible()
        # Editor changes and mirrored notes update the same existing artifact DOM.
        page.evaluate("""async () => {
            const { S } = await import('/store.js');
            const { snapshotEdit, commit } = await import('/edit.js');
            const lane = S.state.editLanes[0], previous = snapshotEdit();
            lane.notes = lane.notes.filter(n => n.start !== 2);
            commit(previous);
            await new Promise(requestAnimationFrame);
        }""")
        expect(first.locator('canvas')).to_have_attribute('aria-label', 'Reference #1, instance 1 in Guitar motif, 5 notes')
        self.assertTrue(page.evaluate("window.artifactWindow === document.querySelector('.artifact-preview')"))
        page.keyboard.press('Control+z')
        expect(first.locator('canvas')).to_have_attribute('aria-label', 'Reference #1, instance 1 in Guitar motif, 6 notes')

    def test_reference_preview_is_bounded_and_does_not_seek_transport(self):
        self.open_reference_project()
        page = self.page
        # Earliest in the song, even when the box array is in a different order.
        page.evaluate("""async () => {
            const { S } = await import('/store.js');
            S.state.editLanes[0].refBoxes[1].anchors.reverse();
            (await import('/repaint.js')).draw();
        }""")
        preview = page.locator('.artifact-preview').first
        preview.locator('.artifact-preview-play').click()
        expect(preview).to_have_attribute('data-playing', '')
        expect(preview).not_to_have_attribute('data-playing', '', timeout=10000)
        self.assertEqual(page.evaluate("async () => (await import('/store.js')).S.scoreTime"), 0)
        expect(page.locator('.toast')).to_have_count(0)
        # Attach actual audio through the existing project flow and audition its crop.
        with page.expect_file_chooser() as chooser:
            self.file_menu('#attachAudio')
        chooser.value.set_files(self.audio)
        # Processing the audio takes the server 35-40 s here; a busy machine needs more.
        expect(page.locator('#stemTabs .stem-row')).to_have_count(1, timeout=180000)
        page.evaluate("""() => {
            window.referenceAudio = [];
            for (const type of ['playing', 'timeupdate']) document.addEventListener(type, event => {
                if (event.target.classList.contains('artifact-audio')) {
                    window.referencePlayer = event.target;
                    window.referenceAudio.push({type, time: event.target.currentTime});
                }
            }, true);
        }""")
        page.locator('.artifact-preview-play').first.click()
        expect(page.locator('.artifact-audio')).to_have_count(1)
        page.wait_for_function("window.referenceAudio.some(e => e.type === 'playing')")
        expect(page.locator('.artifact-preview').first).not_to_have_attribute('data-playing', '')
        events = page.evaluate('window.referenceAudio')
        self.assertAlmostEqual(events[0]['time'], 2, delta=0.2)
        last_time = max(event['time'] for event in events)
        self.assertGreater(last_time, 4.5)
        self.assertLess(last_time, 5.3)
        self.assertTrue(page.evaluate('window.referencePlayer.paused && !window.referencePlayer.isConnected'))
        expect(page.locator('.artifact-preview').first).not_to_have_attribute('data-playing', '')
        self.assertEqual(page.locator('#audio').evaluate('el => el.currentTime'), 0)
        # Arrowing to another instance must audition that recording slice as well.
        page.locator('.artifact-row[data-reference="1"] .artifact-instance-next').click()
        page.evaluate('window.referenceAudio = []')
        page.locator('.artifact-preview-play').first.click()
        page.wait_for_function("window.referenceAudio.some(e => e.type === 'playing')")
        expect(page.locator('.artifact-preview').first).not_to_have_attribute('data-playing', '')
        events = page.evaluate('window.referenceAudio')
        self.assertAlmostEqual(events[0]['time'], 16, delta=0.2)
        self.assertEqual(page.locator('#audio').evaluate('el => el.currentTime'), 0)

    def test_reference_rename_and_corner_resize(self):
        self.open_reference_project()
        page = self.page
        row = page.locator('.artifact-row[data-reference="1"]')
        # Rename from the artifact row; Undo restores the numbered name.
        row.locator('.artifact-name').dblclick()
        page.locator('.artifact-rename').fill('Intro riff')
        page.keyboard.press('Enter')
        expect(row.locator('.artifact-name')).to_have_text('Intro riff')
        self.assertEqual(page.evaluate("async () => (await import('/store.js')).S.state.editLanes[0].refBoxes[1].name"), 'Intro riff')
        page.keyboard.press('Control+z')
        expect(row.locator('.artifact-name')).to_have_text('Reference #1')
        # Where the first box's label and bottom-right corner are, in client px.
        where = """async () => {
            const { S } = await import('/store.js');
            const r = document.querySelector('#stage').getBoundingClientRect(), sc = document.querySelector('#scroll');
            const at = (x, y) => [x - sc.scrollLeft + r.left, y - sc.scrollTop + r.top];
            const b = S.refBoxRects.find(b => b.ref === 1 && b.i === 0), l = S.refBadges.find(b => b.ref === 1 && b.i === 0);
            return { label: at(l.x + l.w / 2, l.y + l.h / 2), corner: at(b.x1, b.y1) };
        }"""
        spots = page.evaluate(where)
        # Rename on the stage by double-clicking the label.
        page.mouse.dblclick(*spots['label'])
        page.locator('.artifact-rename').fill('Hook')
        page.keyboard.press('Enter')
        expect(row.locator('.artifact-name')).to_have_text('Hook')
        # The corner shows a diagonal cursor and resizes time and pitch at once.
        page.mouse.move(*spots['corner'])
        expect(page.locator('#stage')).to_have_css('cursor', 'nwse-resize')
        before = page.evaluate("async () => { const g = (await import('/store.js')).S.state.editLanes[0].refBoxes[1]; return [g.rt1, g.pLo]; }")
        page.mouse.down()
        page.mouse.move(spots['corner'][0] + 80, spots['corner'][1] + 40, steps=5)
        page.mouse.up()
        after = page.evaluate("async () => { const g = (await import('/store.js')).S.state.editLanes[0].refBoxes[1]; return [g.rt1, g.pLo]; }")
        self.assertGreater(after[0], before[0])
        self.assertLess(after[1], before[1])

    def test_reference_double_click_moves_and_drag_places_an_occurrence(self):
        self.open_reference_project()
        page = self.page
        anchors = "async () => (await import('/store.js')).S.state.editLanes[0].refBoxes[1].anchors"
        row = page.locator('.artifact-row[data-reference="1"]')
        # Double-clicking the entry moves there, like Move to.
        row.locator('.artifact-preview-canvas').dblclick()
        page.wait_for_timeout(300)
        self.assertEqual(page.evaluate("async () => (await import('/store.js')).S.scoreTime"), 2)
        # Dropping it on the spectrogram adds a linked occurrence where it lands.
        self.start_artifact_drag(row.locator('.artifact-preview-canvas'), 12)
        # While dragging, the stage previews exactly where the notes will land.
        preview = page.evaluate("async () => (await import('/store.js')).S.dropPreview.notes.map(n => [n.start, n.pitch])")
        self.assertEqual(len(preview), 6)
        self.assertAlmostEqual(min(start for start, _ in preview), 12, delta=0.6)
        page.mouse.up()
        self.assertIsNone(page.evaluate("async () => (await import('/store.js')).S.dropPreview"))
        self.assertFalse(row.evaluate('(row) => row.contains(document.activeElement)'),
                         'finishing a drag returns keyboard shortcuts to the editor')
        expect(row.locator('.artifact-preview-title')).to_contain_text('/ 3')
        landed = page.evaluate("""async () => (await import('/store.js')).S.selection.size
            && [...(await import('/store.js')).S.selection].map(n => [n.start, n.pitch])""")
        self.assertEqual(sorted(landed), sorted(preview))
        self.assertTrue(any(abs(a - 12) < 0.6 for a in page.evaluate(anchors)), page.evaluate(anchors))
        page.keyboard.press('Control+z')
        expect(row.locator('.artifact-preview-title')).to_contain_text('/ 2')

    def test_reference_pitch_can_be_freed_and_locked_again(self):
        self.open_reference_project()
        page = self.page
        group = "async () => JSON.parse(JSON.stringify((await import('/store.js')).S.state.editLanes[0].refBoxes[1]))"
        inside = """async (t0) => (await import('/store.js')).S.state.editLanes[0].notes
            .filter(n => n.start >= t0 - 0.01 && n.start < t0 + 3).sort((a, b) => a.start - b.start).map(n => n.pitch)"""
        row = page.locator('.artifact-row[data-reference="1"]')
        menu = page.locator('.ctxmenu')
        base = page.evaluate(inside, 2)
        # Locked by default: the menu offers to free it.
        row.locator('.artifact-preview').click(button='right')
        menu.get_by_text('Allow transposition', exact=True).click()
        self.assertTrue(page.evaluate(group)['transposable'])
        # Drop a copy at 0:12, two semitones above the first note.
        self.drag_artifact('.artifact-row[data-reference="1"]', 12, base[0] + 2)
        expect(row.locator('.artifact-preview-title')).to_contain_text('/ 3')
        g = page.evaluate(group)
        self.assertEqual(len(g['anchors']), 3)
        self.assertEqual(g['shifts'][2], 2)
        self.assertEqual(page.evaluate(inside, 12), [p + 2 for p in base])
        # An edit in the first occurrence mirrors into the shifted one, relative to its pitch.
        page.evaluate("""async () => {
            const { S } = await import('/store.js');
            const { snapshotEdit, commit } = await import('/edit.js');
            const lane = S.state.editLanes[0], prev = snapshotEdit();
            const first = lane.notes.filter(n => n.start >= 1.99 && n.start < 5).sort((a, b) => a.start - b.start)[1];
            first.pitch += 1;
            commit(prev);
        }""")
        edited = page.evaluate(inside, 2)
        self.assertEqual(page.evaluate(inside, 12), [p + 2 for p in edited])
        self.assertEqual(page.evaluate(inside, 16), edited)
        # Locking again asks; Move back returns the copy to the first's pitch.
        row.locator('.artifact-preview').click(button='right')
        menu.get_by_text('Use the same pitch', exact=True).click()
        expect(page.locator('#actionConfirmModal')).to_be_visible()
        page.locator('#actionConfirmAccept').click()
        self.assertEqual(page.evaluate(inside, 12), edited)
        g = page.evaluate(group)
        self.assertNotIn('shifts', g)
        self.assertNotIn('transposable', g)
        # Undo, then lock again and detach the shifted copy instead.
        page.keyboard.press('Control+z')
        self.assertEqual(page.evaluate(inside, 12), [p + 2 for p in edited])
        row.locator('.artifact-preview').click(button='right')
        menu.get_by_text('Use the same pitch', exact=True).click()
        page.locator('#actionConfirmDiscard').click()
        self.assertEqual(len(page.evaluate(group)['anchors']), 2)
        self.assertEqual(page.evaluate(inside, 12), [p + 2 for p in edited])

    def test_reference_label_drag_moves_in_pitch_only_when_freed(self):
        self.open_reference_project()
        page = self.page
        shifts = "async () => (await import('/store.js')).S.state.editLanes[0].refBoxes[1].shifts || []"
        label = """async () => {
            const { S } = await import('/store.js');
            const r = document.querySelector('#stage').getBoundingClientRect(), sc = document.querySelector('#scroll');
            const l = S.refBadges.find(b => b.ref === 1 && b.i === 0);
            return [l.x + l.w / 2 - sc.scrollLeft + r.left, l.y + l.h / 2 - sc.scrollTop + r.top, S.state.rowH];
        }"""
        def drag_up(rows):
            x, y, row_h = page.evaluate(label)
            page.mouse.move(x, y); page.mouse.down()
            page.mouse.move(x, y - rows * row_h, steps=5); page.mouse.up()
        # Locked: dragging up changes nothing in pitch.
        drag_up(3)
        self.assertEqual(page.evaluate(shifts), [])
        page.keyboard.press('Control+z')
        page.locator('.artifact-row[data-reference="1"] .artifact-preview').click(button='right')
        page.locator('.ctxmenu').get_by_text('Allow transposition', exact=True).click()
        drag_up(3)
        self.assertEqual(page.evaluate(shifts)[0], 3)
        expect(page.locator('.artifact-row[data-reference="1"] .artifact-preview-title')).to_contain_text('+3')

    def test_reference_label_drag_takes_its_hand_positions_along(self):
        self.open_reference_project()
        page = self.page
        # Both occurrences of Reference #1 at fret 7, Reference #2 between them at fret 2.
        hands = """async () => {
            const { S } = await import('/store.js');
            const { handAnchorAt } = await import('/hand-anchor-state.js');
            const lane = S.state.editLanes[0];
            return Object.fromEntries(lane.notes.map(n => [n.id, handAnchorAt(lane.handHolds, n.start + 1e-9)?.fret]));
        }"""
        page.evaluate("""async () => {
            const { S } = await import('/store.js');
            const lane = S.state.editLanes[0];
            lane.handHolds = [{ id: 'h0', t: 2, fret: 7 }, { id: 'h1', t: 3.5, fret: 9 }, { id: 'h2', t: 8, fret: 2 },
                              { id: 'h3', t: 16, fret: 7 }, { id: 'h4', t: 17.5, fret: 9 }];
            lane.handAnchorVersion = 1;
        }""")
        before = page.evaluate(hands)
        self.assertEqual([before[n] for n in ("n1", "n3", "n4", "n13", "n7", "n10")], [7, 7, 9, 2, 7, 9])
        x, y, px = page.evaluate("""async () => {
            const { S } = await import('/store.js');
            const { xOf } = await import('/geometry.js');
            (await import('/repaint.js')).drawNow();
            const r = document.querySelector('#stage').getBoundingClientRect(), sc = document.querySelector('#scroll');
            const l = S.refBadges.find(b => b.ref === 1 && b.i === 0);
            return [l.x + l.w / 2 - sc.scrollLeft + r.left, l.y + l.h / 2 - sc.scrollTop + r.top, xOf(1) - xOf(0)];
        }""")
        page.mouse.move(x, y); page.mouse.down()
        page.mouse.move(x + px, y, steps=5); page.mouse.up()
        self.assertEqual(page.evaluate("async () => (await import('/store.js')).S.state.editLanes[0].refBoxes[1].anchors[0]"), 3)
        self.assertEqual(page.evaluate(hands), before, "every note keeps its hand, inside the box and around it")

    def test_a_dragged_note_takes_its_hand_position_along(self):
        page = self.page
        page.route("**/api/rocksmith/check", lambda route: route.fulfill(json=[]))
        notes = [{"id": f"n{i}", "start": t, "end": t + 0.25, "pitch": 45 + i, "pos": {"string": 3, "fret": 2 + i}}
                 for i, t in enumerate((1.0, 2.0, 3.0, 4.0))]
        lane = {"id": "edit", "name": "Bass", "kind": "edit", "color": "#6ee7b7", "visible": True, "active": True,
                "instrument": "bass", "tablatureEnabled": True, "tuning": "bass4", "capo": 0, "notes": notes,
                "handAnchorVersion": 1, "handHolds": [{"id": "h0", "t": 1.0, "fret": 1}, {"id": "h1", "t": 3.0, "fret": 4}]}
        project = {"name": "Hand drag", "duration": 12.0, "scoreDuration": 12.0, "editLanes": [lane],
                   "grid": {"bpm": 120, "offset": 0.0, "tsNum": 4, "tsDen": 4, "subdiv": 2, "tempoMap": []},
                   "sectionMarkers": [], "stems": [], "metadata": {"title": "Hands", "artist": "E2E"}}
        bundle = self.data / "hand-drag.chart"
        with zipfile.ZipFile(bundle, "w") as archive:
            archive.writestr("project.json", json.dumps(project))
        with page.expect_file_chooser() as chooser:
            page.click("#welcomeOpen")
        chooser.value.set_files(bundle)
        expect(page.locator("#lanes .lane-row")).to_be_visible()
        hands = """async () => {
            const { S } = await import('/store.js');
            const { handAnchorAt } = await import('/hand-anchor-state.js');
            const lane = S.state.editLanes[0];
            return Object.fromEntries(lane.notes.map(n => [n.id, [n.start, handAnchorAt(lane.handHolds, n.start + 1e-9)?.fret]]));
        }"""
        self.assertEqual(page.evaluate(hands), {"n0": [1.0, 1], "n1": [2.0, 1], "n2": [3.0, 4], "n3": [4.0, 4]})
        # Drag the note the hand moves to fret 4 on half a second earlier.
        x, y, px = page.evaluate("""async () => {
            const { S } = await import('/store.js');
            const { xOf, yOf } = await import('/geometry.js');
            const sc = document.querySelector('#scroll'), r = document.querySelector('#stage').getBoundingClientRect();
            const n = S.state.editLanes[0].notes.find(n => n.id === 'n2');
            sc.scrollLeft = Math.max(0, xOf(n.start) - 200); sc.scrollTop = Math.max(0, yOf(n.pitch) - 200);
            (await import('/repaint.js')).drawNow();
            return [r.left + xOf(n.start + 0.12) - sc.scrollLeft, r.top + yOf(n.pitch) + S.state.rowH / 2 - sc.scrollTop, xOf(1) - xOf(0)];
        }""")
        page.mouse.move(x, y); page.mouse.down()
        page.mouse.move(x - 0.5 * px, y, steps=5); page.mouse.up()
        self.assertEqual(page.evaluate(hands), {"n0": [1.0, 1], "n1": [2.0, 1], "n2": [2.5, 4], "n3": [4.0, 4]})

    def drag_artifact(self, row, t, pitch=None):
        """Drag an artifact row onto the stage at song time t (and pitch, else near the
        top), the way the pane does it: pointer events (artifacts.js). The stage first
        scrolls t into sight, as a drop lands only on the visible stage. Returns whether
        the drop preview refused the spot."""
        return self.page.evaluate("""async ([selector, t, pitch]) => {
            const { xOf, yOf } = await import('/geometry.js');
            const { S } = await import('/store.js');
            const scroll = document.querySelector('#scroll');
            scroll.scrollLeft = Math.max(0, xOf(t) - scroll.clientWidth / 2);
            (await import('/repaint.js')).drawNow();
            const r = scroll.getBoundingClientRect();
            const at = { clientX: r.left + xOf(t) - scroll.scrollLeft + 2,
                clientY: pitch == null ? r.top + 100 : r.top + yOf(pitch) + S.state.rowH / 2 - scroll.scrollTop };
            const fire = (el, type, extra = {}) => el.dispatchEvent(new PointerEvent(type, { bubbles: true, cancelable: true, button: 0, ...extra }));
            const row = document.querySelector(selector), grip = row.querySelector('.artifact-name') || row;
            const from = grip.getBoundingClientRect();
            fire(grip, 'pointerdown', { clientX: from.left + 2, clientY: from.top + 2 });
            fire(window, 'pointermove', at);
            const blocked = !!S.dropPreview?.blocked;
            fire(window, 'pointerup', at);
            return blocked;
        }""", [row, t, pitch])

    def test_references_never_land_inside_another_reference(self):
        self.open_reference_project()
        page = self.page
        anchors = "async () => (await import('/store.js')).S.state.editLanes[0].refBoxes[1].anchors"
        # Dropping Reference #1 over its own second occurrence (0:16) is refused,
        # and the preview says so while dragging.
        blocked = self.drag_artifact('.artifact-row[data-reference="1"] .artifact-name', 17)
        self.assertTrue(blocked)
        self.assertEqual(page.evaluate(anchors), [2, 16])
        expect(page.locator('.toast').filter(has_text='inside another reference')).to_be_visible()
        # Dragging an occurrence's label into the other one stops at its last free spot.
        x, y, px = page.evaluate("""async () => {
            const { S } = await import('/store.js');
            const { zoomCenter } = await import('/geometry.js');
            zoomCenter('x', 0.3); document.querySelector('#scroll').scrollLeft = 0;
            (await import('/repaint.js')).drawNow();
            const r = document.querySelector('#stage').getBoundingClientRect(), sc = document.querySelector('#scroll');
            const l = S.refBadges.find(b => b.ref === 1 && b.i === 0);
            const { xOf } = await import('/geometry.js');
            return [l.x + l.w / 2 - sc.scrollLeft + r.left, l.y + l.h / 2 - sc.scrollTop + r.top, xOf(1) - xOf(0)];
        }""")
        page.mouse.move(x, y); page.mouse.down()
        page.mouse.move(x + 14.5 * px, y, steps=20); page.mouse.up()
        first, second = sorted(page.evaluate(anchors))
        self.assertEqual(second, 16)
        self.assertLessEqual(first, 13 + 1e-6)

    def test_locked_reference_cannot_start_native_drag(self):
        self.open_reference_project()
        page = self.page
        row = page.locator('.artifact-row[data-reference="1"]')
        row.get_by_role('button', name='Lock reference', exact=True).click()
        for surface in ['.artifact-preview-canvas', '.artifact-name']:
            self.start_artifact_drag(row.locator(surface), 12)
            page.mouse.up()
            self.assertIsNone(page.evaluate("async () => (await import('/store.js')).S.dropPreview"))
            self.assertEqual(page.evaluate("async () => (await import('/store.js')).S.state.editLanes[0].refBoxes[1].anchors"), [2, 16])

    def test_reference_edit_lock_protects_content_and_survives_reload(self):
        self.open_reference_project()
        page = self.page
        row = page.locator('.artifact-row[data-reference="1"]')
        lock = row.get_by_role('button', name='Lock reference', exact=True)
        transpose = row.get_by_role('button', name='Transposable', exact=True)
        expect(lock).to_have_attribute('aria-pressed', 'false')
        lock.click()
        expect(lock).to_have_attribute('aria-pressed', 'true')
        expect(transpose).to_be_disabled()
        # Dragging is by pointer events now; test_locked_reference_cannot_start_native_drag
        # proves a locked row cannot be dropped. The row is marked locked.
        expect(row).to_have_attribute('data-locked', '')
        page.evaluate('document.activeElement.blur()')
        page.keyboard.press('Control+z')
        expect(lock).to_have_attribute('aria-pressed', 'false')
        page.keyboard.press('Control+Shift+z')
        expect(lock).to_have_attribute('aria-pressed', 'true')
        # Destructive actions are visibly unavailable, while Copy remains useful.
        row.locator('.artifact-preview').click(button='right')
        menu = page.locator('.ctxmenu')
        expect(menu.get_by_text('Delete entire reference', exact=True)).to_be_disabled()
        expect(menu.get_by_text('Allow transposition', exact=True)).to_be_disabled()
        expect(menu.get_by_text('Copy', exact=True)).to_be_enabled()
        page.keyboard.press('Escape')
        # The commit boundary protects keyboard edits, effects, insertion and
        # reference geometry, even if a caller bypasses the disabled controls.
        checks = page.evaluate("""async () => {
            const { S, setSelection } = await import('/store.js');
            const { snapshotEdit, commit, doDelete } = await import('/edit.js');
            const refs = await import('/references.js');
            const { laneClock } = await import('/reference-clock.js');
            const lane = () => S.state.editLanes[0];
            const group = () => lane().refBoxes[1];
            const signature = () => JSON.stringify({ notes: lane().notes, group: group() });
            const before = signature(), undo = S.undoStack.length;
            const protectedNotes = () => refs.notesInBox(refs.occurrenceBox(group(), 0, laneClock(lane())), lane().notes);
            const results = [];
            setSelection(new Set(protectedNotes())); doDelete(); results.push(signature() === before);
            let prev = snapshotEdit();
            protectedNotes()[0].pitch += 1; commit(prev); results.push(signature() === before);
            prev = snapshotEdit();
            const n = protectedNotes()[0]; n.fx ||= {}; n.fx.vibrato = true;
            commit(prev); results.push(signature() === before);
            prev = snapshotEdit();
            lane().notes.push({ ...protectedNotes()[0], id: 'locked-insertion' });
            commit(prev); results.push(signature() === before);
            prev = snapshotEdit();
            group().anchors[0] += 1; commit(prev); results.push(signature() === before);
            refs.moveRefOccurrence({lane: lane(), ref: 1}, 0, 0);
            refs.resizeRefBox({lane: lane(), ref: 1}, 0, 0);
            refs.deleteRefGroup(lane(), 1); refs.detachRefGroup(lane(), 1);
            await refs.setRefPitchLock(lane(), 1, false);
            results.push(signature() === before);
            const undoUnchanged = S.undoStack.length === undo;
            // Other references and notes remain editable in the same layer.
            prev = snapshotEdit();
            const outside = lane().notes.find(n => n.start >= 8 && n.start < 9);
            const outsideId = outside.id, oldPitch = outside.pitch;
            outside.pitch += 1; commit(prev);
            const unrelatedAllowed = lane().notes.find(n => n.id === outsideId)?.pitch === oldPitch + 1;
            return { results, undoUnchanged, unrelatedAllowed };
        }""")
        self.assertTrue(all(checks['results']), checks)
        self.assertTrue(checks['undoUnchanged'])
        self.assertTrue(checks['unrelatedAllowed'])
        # A note drag on the real canvas must not even start moving the note.
        point = page.evaluate("""async () => {
            const { S } = await import('/store.js');
            const { xOf, yOf } = await import('/geometry.js');
            const n = S.state.editLanes[0].notes.find(n => n.start >= 2 && n.start < 3);
            const rect = document.querySelector('#stage').getBoundingClientRect(), sc = document.querySelector('#scroll');
            // The edit above revoices the lane in the background (keepVoicing): let it land.
            await (await import('/lane-fingering.js')).laneFingering(S.state.editLanes[0]);
            window.lockedNoteSignature = JSON.stringify(S.state.editLanes[0].notes);
            return [rect.left + xOf((n.start + n.end) / 2) - sc.scrollLeft,
                rect.top + yOf(n.pitch) + S.state.rowH / 2 - sc.scrollTop];
        }""")
        page.mouse.move(*point); page.mouse.down()
        page.mouse.move(point[0] + 80, point[1] - 15, steps=5); page.mouse.up()
        self.assertTrue(page.evaluate("async () => JSON.stringify((await import('/store.js')).S.state.editLanes[0].notes) === window.lockedNoteSignature"))
        page.evaluate("async () => { const p = await import('/project.js'); await p.saveToServer(); p.markSaved(); }")
        page.reload()
        page.locator(f'#recentList .lib-row[data-job="{self.reference_job}"]').dblclick()
        expect(lock).to_have_attribute('aria-pressed', 'true')
        expect(transpose).to_be_disabled()
        lock.click()
        expect(lock).to_have_attribute('aria-pressed', 'false')
        expect(transpose).to_be_enabled()
        transpose.click()
        expect(transpose).to_have_attribute('aria-pressed', 'true')
        self.assertTrue(page.evaluate("""async () => {
            const { S } = await import('/store.js');
            const { snapshotEdit, commit } = await import('/edit.js');
            const prev = snapshotEdit(), lane = S.state.editLanes[0];
            const note = lane.notes.find(n => n.start >= 2 && n.start < 3), pitch = note.pitch;
            note.pitch += 1; commit(prev);
            return S.state.editLanes[0].notes.find(n => n.id === note.id)?.pitch === pitch + 1;
        }"""))

    def test_reference_edit_lock_on_timeline(self):
        self.open_reference_project()
        page = self.page
        x, y = page.evaluate("""async () => {
            const { S } = await import('/store.js');
            const r = document.querySelector('#stage').getBoundingClientRect(), sc = document.querySelector('#scroll');
            const l = S.refLocks.find(b => b.ref === 1 && b.i === 0 && b.kind === 'edit');
            return [l.x + l.w / 2 - sc.scrollLeft + r.left, l.y + l.h / 2 - sc.scrollTop + r.top];
        }""")
        lock = page.locator('.artifact-row[data-reference="1"] .artifact-edit-lock')
        page.mouse.click(x, y)
        expect(lock).to_have_attribute('aria-pressed', 'true')
        page.mouse.click(x, y)
        expect(lock).to_have_attribute('aria-pressed', 'false')

    def test_reference_transpose_toggle_describes_pitch_without_a_padlock(self):
        self.open_reference_project()
        page = self.page
        row = page.locator('.artifact-row[data-reference="1"]')
        toggle = row.get_by_role('button', name='Transposable', exact=True)
        expect(toggle).to_have_attribute('aria-pressed', 'false')
        expect(toggle).to_have_attribute('title', re.compile('All copies have the same pitch'))
        expect(toggle.locator('svg ellipse')).to_have_count(1)
        expect(toggle.locator('svg rect')).to_have_count(0)
        toggle.click()
        expect(toggle).to_have_attribute('aria-pressed', 'true')
        page.mouse.move(700, 450)   # a title is held back while the pointer is on its button
        expect(toggle).to_have_attribute('title', re.compile('own pitch'))
        page.evaluate('document.activeElement.blur()')
        page.keyboard.press('Control+z')
        expect(toggle).to_have_attribute('aria-pressed', 'false')
        page.keyboard.press('Control+Shift+z')
        expect(toggle).to_have_attribute('aria-pressed', 'true')
        toggle.click()
        expect(toggle).to_have_attribute('aria-pressed', 'false')

    def test_reference_transpose_on_the_stage_flips_transposability(self):
        self.open_reference_project()
        page = self.page
        free = "async () => !!(await import('/store.js')).S.state.editLanes[0].refBoxes[1].transposable"
        x, y = page.evaluate("""async () => {
            const { S } = await import('/store.js');
            const r = document.querySelector('#stage').getBoundingClientRect(), sc = document.querySelector('#scroll');
            const box = S.refBoxRects.find(b => b.ref === 1 && b.i === 0), l = S.refLocks.find(b => b.ref === 1 && b.i === 0);
            if (l.x + l.w < box.x1 - 24) throw new Error('the transposition icon is not at the right end of its box');
            return [l.x + l.w / 2 - sc.scrollLeft + r.left, l.y + l.h / 2 - sc.scrollTop + r.top];
        }""")
        page.mouse.move(x, y)
        expect(page.locator('#stage')).to_have_css('cursor', 'pointer')
        page.mouse.click(x, y)
        page.wait_for_function("() => document.querySelector('.artifact-transpose').getAttribute('aria-pressed') === 'true'")
        self.assertTrue(page.evaluate(free))
        page.mouse.click(x, y)   # nothing is shifted, so locking needs no question
        page.wait_for_function("() => document.querySelector('.artifact-transpose').getAttribute('aria-pressed') === 'false'")
        self.assertFalse(page.evaluate(free))

    def test_reference_keeps_its_rhythm_under_another_tempo(self):
        self.open_reference_project()
        page = self.page
        # 120 BPM up to 0:20, then 240: after the marker a beat is half as long.
        page.evaluate("""async () => {
            const { S } = await import('/store.js');
            S.state.tempoMap = [{ t: 20, bpm: 240, tsNum: 4, tsDen: 4, subdiv: 2 }];
            (await import('/repaint.js')).draw();
        }""")
        starts = """async (t0) => (await import('/store.js')).S.state.editLanes[0].notes
            .filter(n => n.start >= t0 - 0.01 && n.start < t0 + 3).sort((a, b) => a.start - b.start).map(n => [n.start, n.end])"""
        source = page.evaluate(starts, 2)
        # Drop Reference #1 at 0:20.5, under the faster tempo.
        self.drag_artifact('.artifact-row[data-reference="1"]', 20.5)
        expect(page.locator('.artifact-row[data-reference="1"] .artifact-preview-title')).to_contain_text('/ 3')
        copy = page.evaluate(starts, 20.5)
        self.assertEqual(len(copy), len(source))
        # Every onset and length is halved: the same beats at twice the tempo.
        for (s0, e0), (s1, e1) in zip(source, copy):
            self.assertAlmostEqual(s1 - copy[0][0], (s0 - source[0][0]) / 2, places=6)
            self.assertAlmostEqual(e1 - s1, (e0 - s0) / 2, places=6)
        # The box on the stage is half as long there too.
        widths = page.evaluate("""async () => {
            const { S } = await import('/store.js');
            const { laneClock } = await import('/reference-clock.js');
            const { occurrenceBox } = await import('/reference-core.js');
            const lane = S.state.editLanes[0], group = lane.refBoxes[1], clock = laneClock(lane);
            return group.anchors.map((a, i) => [a, occurrenceBox(group, i, clock)]).sort((p, q) => p[0] - q[0]).map(([, b]) => b.t1 - b.t0);
        }""")
        self.assertAlmostEqual(widths[-1], widths[0] / 2, places=6)
        # An edit in the first occurrence mirrors into the copy in beats, not seconds.
        page.evaluate("""async () => {
            const { S } = await import('/store.js');
            const { snapshotEdit, commit } = await import('/edit.js');
            const lane = S.state.editLanes[0], prev = snapshotEdit();
            const note = lane.notes.filter(n => n.start >= 1.99 && n.start < 5).sort((a, b) => a.start - b.start)[1];
            note.end = note.start + 0.25;   // half a beat at 120
            commit(prev);
        }""")
        copy = page.evaluate(starts, 20.5)
        self.assertAlmostEqual(copy[1][1] - copy[1][0], 0.125, places=6)
        # A motif dropped there keeps its rhythm in beats as well.
        page.evaluate("""async () => {
            const { S } = await import('/store.js');
            const lane = S.state.editLanes[0];
            const notes = lane.notes.filter(n => n.start >= 8 && n.start < 9.9).sort((a, b) => a.start - b.start);
            (await import('/motifs.js')).markMotif(notes, (await import('/ids.js')).motifId());
            (await import('/repaint.js')).draw();
        }""")
        expect(page.locator('#motifList .artifact-row')).to_have_count(1)
        motif = [n for n in page.evaluate(starts, 8) if n[0] < 9.9]   # the marked notes
        self.drag_artifact('#motifList .artifact-row', 22.5)
        expect(page.locator('#motifList .artifact-count-chip')).to_have_text('×2')   # the same motif once more
        expect(page.locator('#motifList .artifact-row')).to_have_count(1)
        dropped = sorted(page.evaluate("""async () => [...(await import('/store.js')).S.selection].map(n => n.start)"""))
        self.assertAlmostEqual(dropped[-1] - dropped[0], (motif[-1][0] - motif[0][0]) / 2, places=6)

    def test_motif_drop_keeps_its_intervals_at_the_pointers_pitch(self):
        self.open_reference_project()
        page = self.page
        original = page.evaluate("""async () => {
            const {S} = await import('/store.js');
            const lane = S.state.editLanes[0];
            const notes = [...lane.notes].sort((a, b) => a.start - b.start).slice(0, 3);
            (await import('/motifs.js')).markMotif(notes, (await import('/ids.js')).motifId());
            (await import('/repaint.js')).draw();
            return notes.map(n => n.pitch);
        }""")
        row = page.locator('#motifList .artifact-row')
        expect(row).to_have_count(1)
        # Drag it to 0:13 (clear of any reference box), three semitones above its first note.
        self.start_artifact_drag(row.locator('.artifact-name'), 13, original[0] + 3)
        page.mouse.up()
        # Another time and pitch, the same shape: one motif with two instances.
        expect(row.locator('.artifact-count-chip')).to_have_text('×2')
        expect(row).to_have_count(1)
        placed = page.evaluate("""async () => [...(await import('/store.js')).S.selection]
            .sort((a, b) => a.start - b.start).map(n => [n.start, n.pitch, n.pos ?? null])""")
        self.assertAlmostEqual(placed[0][0], 13, delta=0.3)
        self.assertEqual([p for _, p, _ in placed], [p + 3 for p in original])
        # The source's positions do not come along; a later solve places the copy anew.
        tuning = [64, 59, 55, 50, 45, 40]
        self.assertTrue(all(pos is None or tuning[pos['string']] + pos['fret'] == p for _, p, pos in placed))

    def test_arpeggios_and_handshapes_are_artifacts_grouped_by_shape(self):
        self.open_reference_project()
        page = self.page
        page.evaluate("""async () => {
            const {S} = await import('/store.js');
            const {markShape} = await import('/shapes.js');
            const {shapeId} = await import('/ids.js');
            const notes = [...S.state.editLanes[0].notes].sort((a, b) => a.start - b.start);
            markShape(notes.slice(0, 2), shapeId(), 'handshape');
            (await import('/repaint.js')).draw();
        }""")
        row = page.locator('#handshapeList .artifact-row')
        expect(row).to_have_count(1)
        expect(page.locator('#arpeggioList .artifact-row')).to_have_count(0)
        # Dragged elsewhere: the same handshape once more, a shape of its own on the stage.
        self.start_artifact_drag(row.locator('.artifact-name'), 13, 60)
        page.mouse.up()
        expect(row.locator('.artifact-count-chip')).to_have_text('×2')
        expect(row).to_have_count(1)
        row.click(button='right')
        page.locator('.ctxmenu').get_by_text('Remove handshape (keep notes)', exact=True).click()
        expect(row.locator('.artifact-count-chip')).to_have_text('')
        expect(row).to_have_count(1)

    def test_motifs_are_only_note_labels_and_live_artifacts(self):
        self.open_reference_project()
        page = self.page
        # Two non-adjacent notes: the unmarked note between them is not a member.
        page.evaluate("""async () => {
            const {S, setSelection} = await import('/store.js');
            const notes = S.state.editLanes[0].notes;
            window.motifMusicBefore = JSON.stringify(notes);
            setSelection(new Set(notes.filter(n => n.start === 8 || n.start === 9)));
            (await import('/edit.js')).openNoteMenu(600, 300);
        }""")
        page.locator('.ctxmenu').get_by_text('Motif', exact=True).click()
        page.locator('.ctxmenu').get_by_text('Mark as motif', exact=True).click()
        expect(page.locator('#motifList .artifact-row')).to_have_count(1)
        motif = page.locator('#motifList .artifact-row').first
        expect(motif.locator('canvas')).to_have_attribute('aria-label', 'Motif #1, instance 1 in Guitar motif, 2 notes')
        self.assertTrue(page.evaluate("""async () => {
            const {S} = await import('/store.js');
            return JSON.stringify(S.state.editLanes[0].notes.map(({motifId, ...note}) => note)) === window.motifMusicBefore;
        }"""))
        motif.locator('.artifact-jump').click()
        self.assertEqual(page.evaluate("async () => (await import('/store.js')).S.selection.size"), 2)
        motif.click(button='right')
        page.locator('.ctxmenu').get_by_text('Copy', exact=True).click()
        self.assertEqual(page.evaluate("async () => (await import('/store.js')).S.clipboard.length"), 2)
        # A copy is the same motif once more, and the marking constrains no fingering.
        page.evaluate("""async () => {
            (await import('/playback.js')).seekPlayback(20);
            await (await import('/edit.js')).doPaste({mode:'copy'});
        }""")
        expect(page.locator('#motifList .artifact-count-chip')).to_have_text('×2')
        expect(page.locator('#motifList .artifact-name')).to_have_text(['Motif #1'])
        page.evaluate("""async () => {
            const {S, setSelection} = await import('/store.js');
            const lane = S.state.editLanes[0], note = lane.notes.find(n => n.start === 8);
            const {snapshotEdit, commit, doDelete} = await import('/edit.js');
            const prev = snapshotEdit();
            (await import('/lanes.js')).setLaneNotePitch(lane, note, 66);
            commit(prev);
            window.tagAfterPitchEdit = note.motifId;
            setSelection(new Set([note])); doDelete();
        }""")
        self.assertTrue(page.evaluate('!!window.tagAfterPitchEdit'))
        expect(motif.locator('canvas')).to_have_attribute('aria-label', re.compile(r', 1 notes$'))
        page.keyboard.press('Control+z')
        expect(motif.locator('canvas')).to_have_attribute('aria-label', re.compile(r', 2 notes$'))
        page.evaluate("async () => { const p = await import('/project.js'); await p.saveToServer(); p.markSaved(); }")
        page.reload()
        page.locator(f'#recentList .lib-row[data-job="{self.reference_job}"]').dblclick()
        expect(page.locator('#motifList .artifact-row')).to_have_count(2)
        expect(page.locator('#motifList .artifact-name')).to_have_text(['Motif #1', 'Motif #2'])
        page.locator('#artifactMotifsToggle').click()
        expect(page.locator('#artifactMotifsBody')).to_be_hidden()
        page.locator('#artifactMotifsToggle').click()
        page.locator('#motifList .artifact-row').first.click(button='right')
        before = page.evaluate("async () => (await import('/store.js')).S.state.editLanes[0].notes.length")
        page.locator('.ctxmenu').get_by_text('Unmark motif (keep notes)', exact=True).click()
        expect(page.locator('#motifList .artifact-row')).to_have_count(1)
        self.assertEqual(page.evaluate("async () => (await import('/store.js')).S.state.editLanes[0].notes.length"), before)
        page.keyboard.press('Control+z')
        expect(page.locator('#motifList .artifact-row')).to_have_count(2)
        # A linked reference's sibling notes are not silently marked as a motif.
        page.evaluate("""async () => {
            const {S, setSelection} = await import('/store.js');
            setSelection(new Set([S.state.editLanes[0].notes.find(n => n.start === 2)]));
            (await import('/edit.js')).markSelectionAsMotif();
        }""")
        self.assertFalse(page.evaluate("async () => !!(await import('/store.js')).S.state.editLanes[0].notes.find(n => n.start === 16).motifId"))

    def test_mark_as_motif_extends_a_fully_selected_motif(self):
        self.open_reference_project()
        page = self.page
        page.evaluate("""async () => {
            const {S, setSelection} = await import('/store.js');
            const {markSelectionAsMotif} = await import('/edit.js');
            const notes = S.state.editLanes[0].notes;
            setSelection(new Set(notes.filter(n => n.start === 8 || n.start === 9)));
            markSelectionAsMotif();
            window.originalMotifId = notes.find(n => n.start === 8).motifId;
            setSelection(new Set(notes.filter(n => n.start >= 8 && n.start <= 9)));
            (await import('/edit.js')).openNoteMenu(600, 300);
        }""")
        page.locator('.ctxmenu').get_by_text('Motif', exact=True).click()
        page.locator('.ctxmenu').get_by_text('Mark as motif', exact=True).click()
        motif = page.locator('#motifList .artifact-row')
        expect(motif).to_have_count(1)
        expect(motif.locator('canvas')).to_have_attribute('aria-label', 'Motif #1, instance 1 in Guitar motif, 3 notes')
        self.assertTrue(page.evaluate("""async () => {
            const {S} = await import('/store.js');
            return S.state.editLanes[0].notes.filter(n => n.start >= 8 && n.start <= 9)
                .every(n => n.motifId === window.originalMotifId) && S.motifUid === 2;
        }"""))
        page.keyboard.press('Control+z')
        expect(motif.locator('canvas')).to_have_attribute('aria-label', re.compile(r'Motif #1,.*2 notes$'))
        page.keyboard.press('Control+Shift+z')
        expect(motif.locator('canvas')).to_have_attribute('aria-label', re.compile(r'Motif #1,.*3 notes$'))

    def test_tone_designer_existing_presets_remain_live_references(self):
        self.open_reference_project()
        page = self.page
        page.evaluate('''async () => {
            const {S} = await import('/store.js'); const lane=S.state.editLanes[0];
            (await import('/tone-markers.js')).openToneMarkerPop(600,200,lane.toneMarkers[0],lane);
        }''')
        self.pick_marker_preset('Bass Clean')
        key = page.evaluate("async () => (await import('/store.js')).S.state.editLanes[0].toneMarkers[0].tone")
        page.click('#toneMarkerEditPreset')
        expect(page.locator('#soundPresetField')).to_be_enabled()
        expect(page.locator('#soundPresetField')).to_have_attribute('data-id', key)
        expect(page.locator('#soundName')).to_have_value('Bass Clean')
        expect(page.locator('#soundPresetScope')).to_have_count(0)
        page.click('#soundPresetField')
        expect(self.preset_rows(group='This project')).to_have_count(0)
        expect(page.locator('#soundPresetPanel :focus')).to_have_count(1)   # else Escape closes Settings
        page.keyboard.press('Escape')
        page.fill('#soundName', 'Live app bass')
        page.fill('#soundVolumeNumber', '7')
        page.click('#settingsApply')
        page.click('#settingsModalClose')
        result = page.evaluate('''async () => {
            const {S} = await import('/store.js');
            const {readAvailableSoundPresets} = await import('/sound-presets-core.js');
            return {marker:S.state.editLanes[0].toneMarkers[0], presets:readAvailableSoundPresets()};
        }''')
        self.assertEqual(result['marker']['tone'], key)
        self.assertNotIn('toneData', result['marker'])
        self.assertEqual(len(result['presets']), STARTING_PRESETS + BUILTIN_PRESETS, 'editing an existing preset keeps its identity')
        current = next(p for p in result['presets'] if p['id'] == key)
        self.assertEqual(current['tone']['Name'], 'Live app bass')
        self.assertEqual(current['tone']['Volume'], '-7')
        spec = page.evaluate('''async () => {
            const {S} = await import('/store.js');
            return (await import('/tablature.js')).buildSpecForLanesAsync([S.state.editLanes[0]]);
        }''')
        self.assertEqual(spec['tracks'][0]['toneMarkers'][0]['toneData']['Name'], 'Live app bass')
        chart = self.data / 'reference-tones.chart'
        chart.write_bytes(self.download('#saveAs').read_bytes())
        saved = page.request.get(f'{self.url}api/projects/{self.reference_job}').json()
        self.assertNotIn('toneData', saved['editLanes'][0]['toneMarkers'][0])
        with zipfile.ZipFile(chart) as archive:
            portable = json.loads(archive.read('project.json'))
        self.assertEqual(portable['editLanes'][0]['toneMarkers'][0]['toneData']['Name'], 'Live app bass')
        # Import where the preset exists: retain the reference and discard the definition.
        self.home()
        with page.expect_file_chooser() as chooser: page.click('#welcomeOpen')
        chooser.value.set_files(chart)
        expect(page.locator('#lanes .lane-row')).to_be_visible()
        marker = page.evaluate('''async () => (await import('/store.js')).S.state.editLanes[0].toneMarkers[0]''')
        self.assertNotIn('toneData', marker)
        # Import where it does not exist: use the portable definition as a project preset.
        self.home()
        page.evaluate("localStorage.removeItem('cw.soundPresets.v1')")
        page.route('**/api/sound-presets', lambda route: route.fulfill(json={'presets': [], 'errors': [], 'folder': 'Other machine'}))
        with page.expect_file_chooser() as chooser: page.click('#welcomeOpen')
        chooser.value.set_files(chart)
        expect(page.locator('#lanes .lane-row')).to_be_visible()
        marker = page.evaluate('''async () => (await import('/store.js')).S.state.editLanes[0].toneMarkers[0]''')
        self.assertEqual(marker['toneData']['Name'], 'Live app bass')
        page.evaluate('''async () => {
            const {S} = await import('/store.js'); const lane=S.state.editLanes[0];
            (await import('/tone-markers.js')).openToneMarkerPop(600,200,lane.toneMarkers[0],lane);
        }''')
        page.click('#toneMarkerEditPreset')
        expect(page.locator('#soundPresetField')).to_be_enabled()
        expect(page.locator('#soundPresetField')).to_have_attribute('data-id', re.compile('^project:'))
        expect(page.locator('#soundName')).to_have_value('Live app bass')

    def test_tone_designer_imported_unavailable_versions_remain_project_local(self):
        self.open_reference_project()
        page = self.page
        app_before = page.evaluate('''async () => {
            const {S} = await import('/store.js');
            const {readAvailableSoundPresets, cloneSound} = await import('/sound-presets-core.js');
            const original = readAvailableSoundPresets().find(entry => entry.tone.Name === 'Bass Clean');
            const preset = {id:'sound_imported_bass', tone:{...cloneSound(original.tone),Name:'Imported bass'}};
            S.state.editLanes[0].toneMarkers = [
                {id:'first',t:0,tone:preset.id,toneData:cloneSound(preset.tone)},
                {id:'shared',t:4,tone:preset.id,toneData:cloneSound(preset.tone)},
                {id:'variant',t:8,tone:preset.id,toneData:{...cloneSound(preset.tone),Name:'Other version'}},
            ];
            (await import('/repaint.js')).draw();
            return readAvailableSoundPresets();
        }''')
        def snapshots():
            return page.evaluate('''async () => (await import('/store.js')).S.state.editLanes[0].toneMarkers.map(marker => marker.toneData)''')
        page.evaluate('''async () => {
            const {S} = await import('/store.js'); const lane = S.state.editLanes[0];
            (await import('/tone-markers.js')).openToneMarkerPop(600,200,lane.toneMarkers[1],lane);
        }''')
        expect(page.locator('#toneMarkerName')).to_have_text('Imported bass')
        shots = Path(__file__).resolve().parents[1] / 'design-shots'
        shots.mkdir(exist_ok=True)
        page.locator('#toneMarkerPop').screenshot(path=str(shots / 'tone-switch-designer-link.png'))
        page.click('#toneMarkerEditPreset')
        expect(page.locator('#settingsModal')).to_be_visible()
        expect(page.locator('#soundPresetField')).to_be_enabled()
        expect(page.locator('#soundName')).to_have_value('Imported bass')
        expect(page.locator('#soundPresetField')).to_have_attribute('data-id', re.compile('^project:'))
        expect(page.locator('#soundArtist')).to_be_disabled()
        page.click('#soundPresetField')
        expect(self.preset_rows(group='This project')).to_have_count(2)
        page.keyboard.press('Escape')
        expect(page.locator('#settingsModal')).to_be_visible()   # Escape closes only the search
        expect(page.locator('#soundPresetScope')).to_have_count(0)
        expect(page.locator('#settingsApply')).to_be_hidden()
        page.fill('#soundName', 'Song bass')
        page.fill('#soundVolumeNumber', '7')
        self.assertEqual(snapshots()[0]['Name'], 'Imported bass', 'project edits remain staged')
        page.click('#settingsApply')
        self.assertEqual([tone['Name'] for tone in snapshots()], ['Song bass', 'Song bass', 'Other version'])
        self.assertEqual(snapshots()[1]['Volume'], '-7')
        self.assertEqual(page.evaluate('''async () => (await import('/sound-presets-core.js')).readAvailableSoundPresets()'''), app_before)
        expect(page.locator('#settingsApply')).to_be_hidden()
        page.locator('#settingsModal').screenshot(path=str(shots / 'project-tone-designer.png'))
        page.click('#settingsModalClose')
        page.evaluate('document.activeElement.blur()')
        page.keyboard.press('Control+z')
        self.assertEqual(snapshots()[0]['Name'], 'Imported bass')
        page.keyboard.press('Control+Shift+z')
        self.assertEqual(snapshots()[0]['Name'], 'Song bass')
        page.evaluate('''async () => { await (await import('/project.js')).saveToServer(); }''')
        page.reload()
        page.evaluate('''async job => { await (await import('/project.js')).loadCached(job); }''', self.reference_job)
        self.assertEqual([tone['Name'] for tone in snapshots()], ['Song bass', 'Song bass', 'Other version'])
        self.open_settings('sounds')
        self.open_tone_presets()
        page.click('#soundPresetField')
        self.preset_rows(group='This project').filter(has_text='Song bass').click()
        expect(page.locator('#soundName')).to_have_value('Song bass')

    def test_tone_designer_reference_edits_cancel_without_creating_presets(self):
        self.open_reference_project()
        page = self.page
        before = page.evaluate('''async () => ({
            marker:(await import('/store.js')).S.state.editLanes[0].toneMarkers[0],
            library:localStorage.getItem('cw.soundPresets.v1')
        })''')
        page.evaluate('''async () => {
            const {S} = await import('/store.js'); const lane=S.state.editLanes[0];
            (await import('/tone-markers.js')).openToneMarkerPop(600,200,lane.toneMarkers[0],lane);
        }''')
        page.click('#toneMarkerEditPreset')
        expect(page.locator('#soundPresetField')).to_be_enabled()
        page.fill('#soundName', 'Discarded project edit')
        page.click('[data-settings-pane=general]')
        self.open_tone_presets()
        expect(page.locator('#soundName')).to_have_value('Discarded project edit')
        page.click('#settingsModalClose')
        after = page.evaluate('''async () => ({
            marker:(await import('/store.js')).S.state.editLanes[0].toneMarkers[0],
            library:localStorage.getItem('cw.soundPresets.v1')
        })''')
        self.assertEqual(after, before)

    def test_tone_switch_offers_only_current_presets_without_opening_settings(self):
        self.open_reference_project()
        page = self.page
        page.evaluate('''async () => {
            const {S} = await import('/store.js');
            const lane = S.state.editLanes[0];
            (await import('/tone-markers.js')).openToneMarkerPop(600, 200, lane.toneMarkers[0], lane);
        }''')
        page.click('#toneMarkerChange')
        rows = self.preset_rows('#toneMarkerPicker')
        expect(rows).to_have_count(STARTING_PRESETS + BUILTIN_PRESETS)
        self.assertEqual(rows.evaluate_all('els => els.every(el => /^sound_(file|base)_/.test(el.dataset.id))'), True)
        # Typing narrows the list; the arrow keys and Enter choose without the mouse.
        page.keyboard.type('bass clean')
        expect(rows).to_have_count(1)
        expect(rows.locator('.preset-tag').first).to_be_visible()
        page.keyboard.press('ArrowDown')
        page.keyboard.press('Enter')
        expect(page.locator('#toneMarkerPicker')).to_be_hidden()
        expect(page.locator('#toneMarkerPop')).to_be_visible()
        expect(page.locator('#toneMarkerName')).to_have_text('Bass Clean')
        selected = page.evaluate('''async () => (await import('/store.js')).S.state.editLanes[0].toneMarkers[0]''')
        self.assertNotIn('toneData', selected)

    def test_tone_switch_without_files_or_database_starts_on_the_app_tones(self):
        page = self.page
        page.route('**/api/sound-presets', lambda route: route.fulfill(json={'presets': [], 'errors': [], 'folder': 'Empty'}))
        self.open_reference_project()
        page.evaluate('''async () => (await import('/tone-markers.js')).addToneMarkerAtTime(3, 600, 200)''')
        expect(page.locator('#toneMarkerPop')).to_be_visible()
        added = page.evaluate('''async () => (await import('/store.js')).S.state.editLanes[0].toneMarkers.find(marker => marker.t === 3)''')
        self.assertIn(added['tone'], ['sound_base_crunch', 'sound_base_bass'])
        self.assertNotIn('toneData', added)

    def test_database_tones_download_on_first_search_and_start_a_copy_in_the_designer(self):
        page = self.page
        database = self.data / 'presets' / 'official.db'
        database.unlink(missing_ok=True)
        self.addCleanup(database.unlink, missing_ok=True)
        page.click('#welcomeSettingsBtn'); self.open_tone_presets()
        page.unroute('**/api/official-tones/lookup*')
        page.unroute('**/api/official-tones?*')
        page.click('#soundPresetField')
        remote = page.locator('#soundPresetPanel .preset-row[data-id^="official:"]')
        expect(remote).to_have_count(4)   # the first search fetched the database
        self.assertTrue(database.exists())
        search = page.get_by_role('searchbox', name='Search presets')
        search.fill('all right lead')   # artist, title and tags are all searched
        expect(self.preset_rows()).to_have_count(1)
        expect(remote.first.locator('.preset-row-title')).to_have_text('All Right Now')
        expect(remote.first.locator('.preset-row-artist')).to_have_text('Free')
        search.fill('')
        page.get_by_role('group', name='Tag').get_by_role('button', name=re.compile(r'\d+ more')).click()
        page.get_by_role('group', name='Tag').get_by_role('button', name='Bass', exact=True).click()
        expect(remote).to_have_count(2)
        page.get_by_role('group', name='Instrument').get_by_role('button', name='Guitar').click()
        expect(page.locator('#soundPresetPanel .preset-status')).to_have_text('No presets found')
        page.get_by_role('group', name='Instrument').get_by_role('button', name='All').click()
        chosen = page.get_by_role('group', name='Tag')
        chosen.get_by_role('button', name='Bass', exact=True).click()   # a second click takes the tag off
        expect(remote).to_have_count(4)
        search.fill('free all right')
        page.locator('#soundPresetPanel .preset-row[data-id="official:FreeAllR_drive"]').click()
        expect(page.locator('#soundName')).to_have_value('All Right Now (Overdrive)')
        expect(page.locator('#soundArtist')).to_have_value('Free')
        expect(page.locator('#soundPresetName')).to_have_text('All Right Now')
        self.assertEqual(self.preset_id(), 'official:FreeAllR_drive')
        page.fill('#soundName', 'My version')   # a starting point: editing makes a copy, the database tone stays
        expect(page.locator('#soundPresetName')).to_have_text('My version')
        self.assertNotEqual(self.preset_id(), 'official:FreeAllR_drive')
        self.apply_settings_and_close()
        saved = page.evaluate("async () => (await import('/sound-presets-core.js')).readSoundLibrary()[0]")
        self.assertEqual((saved['tone']['Name'], saved['artist']), ('My version', 'Free'))
        # Cancel takes back the edits and stays on the database tone being looked at.
        page.click('#welcomeSettingsBtn'); self.open_tone_presets()
        page.click('#soundNew')
        page.click('#soundPresetField')
        page.get_by_role('searchbox', name='Search presets').fill('running')
        page.locator('#soundPresetPanel .preset-row[data-id="official:MuseTime_bass"]').click()
        with page.expect_response('**/api/sound-presets'):
            page.click('#settingsCancel')
        expect(page.locator('#soundPresetField')).to_be_enabled()
        expect(page.locator('#soundPresetField')).to_have_attribute('data-id', 'official:MuseTime_bass')
        expect(page.locator('#soundArtist')).to_have_value('Muse')
        # A new artist makes a copy, named so it can be told from the tone it came from.
        page.fill('#soundArtist', 'Someone else')
        expect(page.locator('#soundName')).to_have_value('Time Is Running Out (Bass) copy')

    def test_database_tones_are_downloaded_when_the_app_starts(self):
        page = self.page
        database = self.data / 'presets' / 'official.db'
        database.unlink(missing_ok=True)
        self.addCleanup(database.unlink, missing_ok=True)
        page.unroute('**/api/official-tones?*')
        with page.expect_response(lambda response: response.url.endswith('/api/official-tones/download')):
            page.reload()
        self.assertTrue(database.exists())

    def test_preset_search_loads_further_pages_at_the_end_of_the_list(self):
        page = self.page
        source = (Path(__file__).resolve().parents[1] / "web/sound-catalog.js").read_text("utf-8")
        tone = json.loads(source.split("export const SOUND_BASES = ", 1)[1].strip().removesuffix(";"))["clean"]
        offsets = []
        def answer(route):
            offset = int(parse_qs(urlparse(route.request.url).query).get('offset', ['0'])[0])
            offsets.append(offset)
            route.fulfill(json={'available': True, 'total': 120, 'tags': [], 'tones': [
                {'id': f'official:t{n}', 'key': f't{n}', 'artist': 'Band', 'title': f'Song {n}', 'tags': [], 'tone': tone}
                for n in range(offset, min(offset + 50, 120))]})
        page.route('**/api/official-tones?*', answer)
        page.click('#welcomeSettingsBtn'); self.open_tone_presets()
        page.click('#soundPresetField')
        remote = page.locator('#soundPresetPanel .preset-row[data-id^="official:"]')
        heading = page.locator('#soundPresetPanel .preset-group[aria-label="Presets"] .preset-group-name')
        expect(remote).to_have_count(50)
        expect(heading).to_have_text(f'Presets · {STARTING_PRESETS + 50} of {STARTING_PRESETS + 120}')
        for count in (100, 120):
            remote.last.scroll_into_view_if_needed()
            expect(remote).to_have_count(count)
        expect(heading).to_have_text(f'Presets · {STARTING_PRESETS + 120}')
        remote.last.scroll_into_view_if_needed()
        page.wait_for_timeout(300)
        self.assertEqual(offsets, [0, 50, 100], 'each page is asked for once, and none past the end')

    def test_preset_search_enter_waits_for_the_results_of_what_is_typed(self):
        page = self.page
        source = (Path(__file__).resolve().parents[1] / "web/sound-catalog.js").read_text("utf-8")
        tone = json.loads(source.split("export const SOUND_BASES = ", 1)[1].strip().removesuffix(";"))["clean"]
        def page_of(name):
            return {'available': True, 'total': 1, 'tags': [], 'tones': [
                {'id': f'official:{name}', 'key': name, 'artist': 'Band', 'title': name, 'tags': [], 'tone': tone}]}
        held = []
        page.route('**/api/official-tones?*', lambda route: held.append(route)
                   if 'q=wanted' in route.request.url else route.fulfill(json=page_of('stale')))
        page.click('#welcomeSettingsBtn'); self.open_tone_presets()
        page.click('#soundPresetField')
        expect(page.locator('#soundPresetPanel [data-id="official:stale"]')).to_be_visible()
        page.get_by_role('searchbox', name='Search presets').fill('wanted')
        with page.expect_request(lambda request: 'q=wanted' in request.url):
            page.keyboard.press('Enter')
        page.wait_for_timeout(200)
        expect(page.locator('#soundPresetPanel')).to_be_visible()   # the old row was not taken
        held[0].fulfill(json=page_of('wanted'))
        expect(page.locator('#soundPresetPanel')).to_be_hidden()
        expect(page.locator('#soundPresetField')).to_have_attribute('data-id', 'official:wanted')

    def test_database_tones_are_found_in_the_tone_switch_and_stay_references(self):
        page = self.page
        page.unroute('**/api/official-tones/lookup*')
        page.unroute('**/api/official-tones?*')
        self.assertEqual(page.request.post(f'{self.url}api/official-tones/download').status, 200)
        self.addCleanup((self.data / 'presets' / 'official.db').unlink, missing_ok=True)
        self.open_reference_project()
        started = page.evaluate('''async () => {
            const {startTone} = await import('/tone-marker-core.js');
            return [startTone({instrument:'electric'}), startTone({instrument:'bass'})];
        }''')
        self.assertEqual(started, ['official:FreeAllR_drive', 'sound_base_bass'],
                         'the stub database has the guitar start tone, not the bass one')
        page.evaluate('''async () => {
            const {S} = await import('/store.js');
            const lane = S.state.editLanes[0];
            (await import('/tone-markers.js')).openToneMarkerPop(600, 200, lane.toneMarkers[0], lane);
        }''')
        page.click('#toneMarkerChange')
        search = page.get_by_role('searchbox', name='Search presets')
        remote = page.locator('#toneMarkerPicker .preset-row[data-id^="official:"]')
        search.fill('running')
        expect(remote).to_have_count(1)
        remote.click()
        expect(page.locator('#toneMarkerPicker')).to_be_hidden()
        marker = page.evaluate("async () => (await import('/store.js')).S.state.editLanes[0].toneMarkers[0]")
        self.assertEqual(marker['tone'], 'official:MuseTime_bass')
        self.assertNotIn('toneData', marker)
        expect(page.locator('#toneMarkerName')).to_have_text('Time Is Running Out')
        expect(page.locator('#toneMarkerArtist')).to_have_text('Muse')
        # The project keeps the reference; opening it again finds the tone in the database.
        chart = self.data / 'official-tone.chart'
        chart.write_bytes(self.download('#saveAs').read_bytes())
        self.home()
        with page.expect_file_chooser() as chooser: page.click('#welcomeOpen')
        chooser.value.set_files(chart)
        expect(page.locator('#lanes .lane-row')).to_be_visible()
        again = page.evaluate('''async () => {
            const {S} = await import('/store.js');
            const {readAvailableSoundPresets} = await import('/sound-presets-core.js');
            const marker = S.state.editLanes[0].toneMarkers[0];
            return [marker.tone, 'toneData' in marker, readAvailableSoundPresets().some(p => p.id === marker.tone)];
        }''')
        self.assertEqual(again, ['official:MuseTime_bass', False, True])
        # The saved project carries a copy, so it still has the tone once the database is gone.
        job = page.evaluate("async () => (await import('/store.js')).S.state.job")
        page.evaluate("async () => (await import('/project.js')).saveToServer()")
        saved = page.request.get(f'{self.url}api/projects/{job}').json()
        self.assertEqual(saved['editLanes'][0]['toneMarkers'][0]['toneData']['Name'], 'Time Is Running Out (Bass)')
        (self.data / 'presets' / 'official.db').unlink()
        page.route('**/api/official-tones?*', lambda route: route.fulfill(
            json={'available': True, 'total': 0, 'tags': [], 'tones': []}))   # no download at the next start
        page.reload()
        page.evaluate("async job => (await import('/project.js')).loadCached(job)", job)
        without = page.evaluate("async () => (await import('/store.js')).S.state.editLanes[0].toneMarkers[0]")
        self.assertEqual((without['tone'], without['toneData']['Name']), ('official:MuseTime_bass', 'Time Is Running Out (Bass)'))

    def test_tone_switch_missing_presets_keep_marker_warnings_without_a_load_toast(self):
        page = self.page
        root = Path(__file__).resolve().parents[1]
        data = json.loads((root / 'examples/reference-showcase/project.json').read_text('utf-8'))
        tone = json.loads((self.data / 'presets/sounds/guitar-clean.json').read_text('utf-8'))
        tone['Name'] = 'Removed custom preset'
        data['editLanes'][0]['toneMarkers'] = [
            {'id': f'removed_{key}', 't': index, 'tone': key}
            for index, key in enumerate(['lead', 'clean', 'crunch', 'bass'])] + [
            {'id': 'removed_custom', 't': 4, 'tone': 'sound_removed', 'toneData': tone}]
        bundle = self.data / 'missing-tones.chart'
        with zipfile.ZipFile(bundle, 'w') as archive:
            archive.writestr('project.json', json.dumps(data))
        with page.expect_file_chooser() as chooser:
            page.click('#welcomeOpen')
        chooser.value.set_files(bundle)
        expect(page.locator('#appshell')).to_be_visible()   # opening the bundle takes a moment
        self.loaded()
        warning = page.locator('.toast').filter(has_text='Missing tone presets:')
        expect(warning).to_have_count(0)
        before = page.evaluate('''async () => (await import('/store.js')).S.state.editLanes[0].toneMarkers''')
        self.assertEqual([m['tone'] for m in before], ['lead', 'clean', 'crunch', 'bass', 'sound_removed'])
        strokes = page.evaluate('''async () => {
            const {sctx} = await import('/dom.js'), {PAINT} = await import('/stage-paint.js');
            const original = sctx.stroke; let warnings = 0;
            sctx.stroke = function(...args) { if (this.strokeStyle === PAINT.warn) warnings++; return original.apply(this, args); };
            try { (await import('/tone-markers.js')).drawToneMarkers(); } finally { sctx.stroke = original; }
            return warnings;
        }''')
        self.assertEqual(strokes, 4, 'each unresolved flag draws its warning triangle')
        shots = root / 'design-shots'
        shots.mkdir(exist_ok=True)
        page.screenshot(path=str(shots / 'tone-missing-presets.png'))
        page.evaluate('''async () => {
            const {S} = await import('/store.js'); const lane = S.state.editLanes[0];
            (await import('/tone-markers.js')).openToneMarkerPop(600,200,lane.toneMarkers[0],lane);
        }''')
        expect(page.locator('#toneMarkerName')).to_have_text('⚠ Missing preset: lead')
        expect(page.locator('#toneMarkerEditPreset')).to_be_disabled()
        page.click('#toneMarkerChange')
        expect(self.preset_rows('#toneMarkerPicker')).to_have_count(STARTING_PRESETS + BUILTIN_PRESETS)
        page.keyboard.press('Escape')
        self.pick_marker_preset('Guitar Clean')
        expect(page.locator('#toneMarkerName')).to_have_text('Guitar Clean')
        expect(page.locator('#toneMarkerEditPreset')).to_be_enabled()
        repaired = page.evaluate('''async () => (await import('/store.js')).S.state.editLanes[0].toneMarkers[0]''')
        self.assertTrue(repaired['tone'].startswith('sound_file_'))
        self.assertNotIn('toneData', repaired)
        self.assertEqual(repaired['t'], 0)

    def test_all_marker_artifacts_edit_jump_and_update_live(self):
        self.open_reference_project()
        page = self.page
        page.evaluate("""async () => {
            const {S} = await import('/store.js');
            const lane = S.state.editLanes[0];
            S.state.sectionMarkers = [{id:'section_song', t:4, text:'Verse', sectionType:'verse'}];
            S.state.tempoMap = [{t:12, bpm:120, tsNum:3, tsDen:4, subdiv:2}];
            const {readAvailableSoundPresets} = await import('/sound-presets-core.js');
            const library = readAvailableSoundPresets();
            const clean = library.find(p => p.tone.Name === 'Guitar Clean');
            const crunch = library.find(p => p.tone.Name === 'Guitar Crunch');
            lane.toneMarkers = [{id:'start', t:0, tone:clean.id}, {id:'tone_song', t:12, tone:crunch.id}];
            lane.phraseBoundaries = [{id:'phrase_song', t:6}];
            const other = {...lane, id:'other', name:'Other guitar', active:false,
                notes:[], refBoxes:{}, toneMarkers:[{id:'tone_other', t:10, tone:clean.id}],
                phraseBoundaries:[{id:'phrase_other', t:14}, {id:'phrase_other2', t:18}]};
            S.state.editLanes.push(other);
            const {rebuildLanes, renderLanes} = await import('/lanes.js');
            rebuildLanes(); renderLanes();
            (await import('/section-markers.js')).sectionMarkersChanged();
            (await import('/repaint.js')).draw();
        }""")
        root = page.locator('#artifactMarkers')
        # Only the active layer's markers are listed.
        expect(root.locator('[data-marker-kind="tempo"] .artifact-row')).to_have_count(2)
        expect(root.locator('[data-marker-kind="section"] .artifact-row')).to_have_count(1)
        expect(root.locator('[data-marker-kind="phrase"] .artifact-row')).to_have_count(1)
        expect(root.locator('[data-marker-kind="tone"] .artifact-row')).to_have_count(2)
        expect(root.locator('[data-marker-key$=":tone_other"]')).to_have_count(0)
        # Real editor dialog: the section can be renamed and undone from here.
        verse = root.locator('.artifact-row').filter(has_text='Verse')
        verse.locator('.artifact-marker-edit').click()
        expect(page.locator('#sectionMarkerPop')).to_be_visible()
        page.locator('#sectionMarkerKind').select_option('custom')
        page.locator('#sectionMarkerName').fill('Opening verse')
        page.locator('#sectionMarkerName').press('Tab')
        page.locator('#sectionMarkerPopClose').click()
        expect(root.locator('.artifact-name').filter(has_text='Opening verse')).to_have_count(1)
        page.keyboard.press('Control+z')
        expect(root.locator('.artifact-name').filter(has_text='Opening verse')).to_have_count(0)
        # Move to seeks and animates the viewport; clicking the row does the same.
        page.evaluate("async () => { const {S} = await import('/store.js'); S.zoomX = 8; (await import('/repaint.js')).draw(); }")
        tone = root.locator('[data-marker-key$=":tone_song"]')
        tone.locator('.artifact-marker-jump').click()
        self.assertEqual(page.evaluate("async () => (await import('/playback.js')).playbackTime()"), 12)
        page.wait_for_function("document.querySelector('#scroll').scrollLeft > 100")
        root.locator('[data-marker-kind="tempo"] .artifact-row').filter(has_text='Start').locator('.artifact-name').click()
        self.assertEqual(page.evaluate("async () => (await import('/playback.js')).playbackTime()"), 0)
        tone.locator('.artifact-marker-edit').click()
        self.pick_marker_preset('Bass Clean')
        expect(tone.locator('.artifact-name')).to_have_text('Bass Clean')
        page.locator('#toneMarkerPopClose').click()
        # Right-click opens the same phrase editor, with time and delete actions.
        phrase = root.locator('[data-marker-kind="phrase"] .artifact-row')
        phrase.click(button='right')
        expect(page.locator('#phraseMarkerPop')).to_be_visible()
        self.set_time('phraseMarkerTime', 15)
        expect(phrase.locator('.artifact-detail')).to_contain_text('0:15.000')
        page.locator('#phraseMarkerDelete').click()
        expect(root.locator('[data-marker-kind="phrase"] .artifact-row')).to_have_count(0)
        # An empty list is hidden, header included.
        expect(root.get_by_role('button', name='Collapse phrases', exact=True)).to_be_hidden()
        # The start tempo is present, editable, and cannot be deleted.
        start = root.locator('[data-marker-kind="tempo"] .artifact-row').filter(has_text='Start')
        start.locator('.artifact-marker-edit').click()
        expect(page.locator('#markerDelete')).to_be_hidden()
        page.locator('#markerPopClose').click()
        tempo = root.locator('[data-marker-kind="tempo"] .artifact-row').filter(has_text='3/4')
        tempo.locator('.artifact-marker-edit').click()
        page.locator('#markerTsNum').fill('5')
        page.locator('#markerTsNum').dispatch_event('input')
        expect(root.locator('[data-marker-kind="tempo"] .artifact-name').filter(has_text='5/4')).to_have_count(1)
        page.locator('#markerDelete').click()
        expect(root.locator('[data-marker-kind="tempo"] .artifact-row')).to_have_count(1)
        page.keyboard.press('Control+z')
        expect(root.locator('[data-marker-kind="tempo"] .artifact-row')).to_have_count(2)
        toggle = root.get_by_role('button', name='Collapse tone switches', exact=True)
        toggle.click()
        expect(page.locator('#artifact-tone-body')).to_be_hidden()
        root.get_by_role('button', name='Expand tone switches', exact=True).click()
        expect(page.locator('#artifact-tone-body')).to_be_visible()
        # Timeline-side edits also refresh an existing artifact row.
        page.evaluate("""async () => {
            const {S} = await import('/store.js');
            S.state.editLanes[0].toneMarkers[1].tone = (await import('/sound-presets-core.js')).readAvailableSoundPresets().find(p => p.tone.Name === 'Guitar Crunch').id;
            delete S.state.editLanes[0].toneMarkers[1].toneData;
            (await import('/repaint.js')).draw();
        }""")
        expect(tone.locator('.artifact-name')).to_have_text('Guitar Crunch')
        # Switching the active layer switches the list.
        page.locator('#lanes .lane-row').filter(has_text='Other guitar').click()
        expect(root.locator('[data-marker-kind="phrase"] .artifact-row')).to_have_count(2)
        expect(root.locator('[data-marker-key$=":tone_other"]')).to_have_count(1)
        expect(root.locator('[data-marker-key$=":tone_song"]')).to_have_count(0)

    def test_marker_artifacts_follow_the_active_layers_own_timing(self):
        self.open_reference_project()
        page = self.page
        page.evaluate("""async () => {
            const {S} = await import('/store.js');
            S.state.sectionMarkers = [{id:'song_section', t:4, text:'Song verse', sectionType:'verse', custom:true}];
            (await import('/timing.js')).setOwnTiming(S.state.editLanes[0], { tempo: true, sections: true });
            S.state.sectionMarkers = [{id:'own_section', t:8, text:'Layer solo', sectionType:'solo', custom:true}];
            (await import('/repaint.js')).draw();
        }""")
        root = page.locator('#artifactMarkers')
        expect(root.locator('.artifact-name').filter(has_text='Layer solo')).to_have_count(1)
        expect(root.locator('.artifact-name').filter(has_text='Song verse')).to_have_count(0)

    def test_slide_in_shows_derived_hand_anchors_at_both_ends(self):
        self.open_reference_project()
        page = self.page
        page.evaluate("""async () => {
            const {S} = await import('/store.js');
            const lane = S.state.editLanes[0];
            lane.notes = [{id:'slide-hand-rail', start:2, end:4, pitch:73,
                pos:{string:0,fret:9,scope:'local'}, finger:1,
                slide:'inBelow', slideFrets:4, slideEnd:.5}];
            lane.handHolds = [{t:2,fret:9}];
            S.voicingRevision++;
            const {sctx} = await import('/dom.js');
            const {railBand} = await import('/marker-rails.js');
            const {scroll} = await import('/dom.js');
            window.slideHandPaint = [];
            const original = sctx.fillText.bind(sctx);
            sctx.fillText = (text,x,y,...rest) => {
                const top = scroll.scrollTop + railBand('hand-anchor').y;
                if (y >= top && y <= top+20) window.slideHandPaint.push([String(text), x]);
                return original(text,x,y,...rest);
            };
            (await import('/repaint.js')).draw();
        }""")
        page.wait_for_function("['5','9'].every(l => window.slideHandPaint.some(([t]) => t === l))")
        # The saved 9 on the slide's note is drawn at the landing, after the start flag.
        paints = dict(page.evaluate("window.slideHandPaint"))
        self.assertGreater(paints['9'], paints['5'])
        self.assertIn('5', paints, 'the rail shows the hand at the slide start')
        self.assertIn('9', paints, 'the rail shows the hand at the slide landing')

    def test_shift_slide_landing_paints_an_implicit_hand_flag(self):
        self.open_reference_project()
        page = self.page
        page.evaluate("""async () => {
            const {S} = await import('/store.js');
            const lane = S.state.editLanes[0];
            lane.notes = [
                {id:'shift-hand-rail', start:2, end:4, pitch:67,
                 pos:{string:0,fret:3,scope:'local'}, finger:1, slide:'shift'},
                {id:'shift-hand-target', start:4, end:5, pitch:73,
                 pos:{string:0,fret:9,scope:'local'}, finger:1}];
            lane.handHolds = [{id:'h0',t:2,fret:3}];
            lane.handAnchorVersion = 1;
            S.voicingRevision++;
            const {sctx, scroll} = await import('/dom.js');
            const {railBand} = await import('/marker-rails.js');
            window.shiftHandPaint = [];
            const original = sctx.fillText.bind(sctx);
            sctx.fillText = (text,x,y,...rest) => {
                const top = scroll.scrollTop + railBand('hand-anchor').y;
                if (y >= top && y <= top+20) window.shiftHandPaint.push(String(text));
                return original(text,x,y,...rest);
            };
            (await import('/repaint.js')).draw();
        }""")
        # Saved 3, and the slide's landing on 9 as an implicit flag.
        page.wait_for_function(
            "window.shiftHandPaint.includes('3') && window.shiftHandPaint.includes('9')")

    def test_slide_shows_its_start_and_landing_on_the_rail_and_the_board(self):
        self.open_reference_project()
        page = self.page
        got = page.evaluate("""async () => {
            const {S} = await import('/store.js');
            const lane = S.state.editLanes[0];
            // A slide out of the 4th fret, then a note under a different saved hand.
            lane.notes = [
                {id:'up', start:2, end:3, pitch:68, pos:{string:0,fret:4,scope:'local'}, finger:1, slide:'outUp', slideFrets:5},
                {id:'next', start:3, end:4, pitch:66, pos:{string:0,fret:2,scope:'local'}}];
            lane.handHolds = [{id:'h0',t:2,fret:4},{id:'h1',t:3,fret:2}];
            lane.handAnchorVersion = 1;
            S.voicingRevision++;
            const {xOf} = await import('/geometry.js');
            (await import('/fretboard.js')).setFretboardVisible(true);
            (await import('/playback.js')).seekPlayback(2.1);
            const {laneFingering} = await import('/lane-fingering.js');
            await laneFingering(lane);
            (await import('/repaint.js')).draw();
            await new Promise(r => setTimeout(r, 400));
            (await import('/repaint.js')).draw();
            await new Promise(requestAnimationFrame);
            return { x2: xOf(2), x3: xOf(3) };
        }""")
        # The rail: the slide's start flag starts at 2 s, its landing ends at 3 s, and the
        # next note's saved 2 starts at 3 s; none of them sit on top of each other.
        flags = page.evaluate("""async () => {
            const {sctx} = await import('/dom.js');
            const seen = [], original = sctx.fillText.bind(sctx);
            sctx.fillText = (text, x, y, ...rest) => { seen.push([String(text), x]); return original(text, x, y, ...rest); };
            (await import('/repaint.js')).draw(); await new Promise(requestAnimationFrame);
            sctx.fillText = original;
            return seen;
        }""")
        def label_x(text):
            return [x for t, x in flags if t == text]
        self.assertTrue(any(abs(x - 7 - got['x2']) < 2 for x in label_x('4')), f'the slide starts at 4: {flags}')
        landing = [x for x in label_x('9') if x < got['x3']]
        self.assertTrue(landing, f'the landing 9 ends at the end of the slide note: {flags}')
        self.assertTrue(any(abs(x - 7 - got['x3']) < 2 for x in label_x('2')), 'the next hand starts at 3 s')
        # The board: the hand at 4 and, lighter, where the slide takes it.
        to = page.evaluate("""async () => {
            const {S} = await import('/store.js');
            const {laneFingering} = await import('/lane-fingering.js');
            const {handAt, fretboardFor} = await import('/fretboard-core.js');
            const lane = S.state.editLanes[0], f = await laneFingering(lane);
            const s = {...fretboardFor(lane.instrument), strings: 6, capo: 0};
            const cols = [{start: 2, end: 3, eighth: .25, seat: f.seats.get(f.notes[0]),
              fingers: [{note: f.notes[0], string: 0, fret: 4, finger: 1, start: 2}]}];
            const pose = handAt(cols, 2.1, 0, s, false);
            return { anchor: !!pose.anchor, to: !!pose.anchorTo, same: pose.anchorTo?.x0 === pose.anchor?.x0 };
        }""")
        self.assertEqual(to, {'anchor': True, 'to': True, 'same': False})

    def test_slide_out_landing_holds_the_hand_in_the_export(self):
        self.open_reference_project()
        hands = self.page.evaluate("""async () => {
            const {S} = await import('/store.js');
            const lane = S.state.editLanes[0];
            lane.notes = [
                {id:'out', start:2, end:3, pitch:68, pos:{string:0,fret:4,scope:'local'},
                 finger:1, slide:'outUp', slideFrets:5},
                {id:'after', start:3, end:4, pitch:75, pos:{string:0,fret:11,scope:'local'}},
                {id:'later', start:4, end:5, pitch:66, pos:{string:0,fret:2,scope:'local'}}];
            lane.handHolds = [{id:'h0',t:2,fret:4},{id:'h1',t:4,fret:2}];
            lane.handAnchorVersion = 1;
            S.voicingRevision++;
            const spec = await (await import('/tablature.js')).buildSpecForLanesAsync([lane]);
            return spec.tracks[0].notes.map(n => n.hand);
        }""")
        # 4 slides out to 9, which holds until the saved anchor on 2.
        self.assertEqual(hands, [4, 9, 2])

    def open_split_with_two_layers(self):
        """Split view: the left view on layer 'edit', the right on 'own' (its own 3/8 timing)."""
        self.open_reference_project()
        page = self.page
        page.evaluate("""async () => {
            const {S} = await import('/store.js');
            const {addTiming} = await import('/timing.js');
            const lane = S.state.editLanes[0];
            const own = addTiming({grid:{bpm:146,offset:.85,tsNum:3,tsDen:8,subdiv:4},tempoMap:[],sectionMarkers:[],scoreBars:[]});
            const other = {id:'own',name:'Own timing',kind:'edit',instrument:lane.instrument,tuning:lane.tuning,
                active:false,locked:false,visible:true,timing:own,color:lane.color,volume:1,handHolds:[],phraseBoundaries:[],
                refBoxes:{},toneMarkers:[],notes:lane.notes.map(n => ({id:'o'+n.id,start:n.start,end:n.end,pitch:n.pitch}))};
            S.state.editLanes.push(other);
            if (S.state.lanes !== S.state.editLanes) S.state.lanes.push(other);
            (await import('/lanes.js')).renderLanes();
            (await import('/playback.js')).seekPlayback(2);
            (await import('/fretboard.js')).setFretboardVisible(true);
        }""")
        page.click('#splitViewToggle')
        right = page.locator('#splitHead1 select[aria-label="Right pane editing layer"]')
        expect(right.locator('option[value="own"]')).to_have_count(1)
        right.select_option('own')
        return page

    def test_split_view_with_two_layers_settles_its_fingering(self):
        # Each pane's board used to evict the other's fingering from one shared slot,
        # and each answer's redraw evicted the next: an endless "Working out" flicker.
        page = self.open_split_with_two_layers()
        # Both layers get their fingering (the anchors are written when it lands).
        page.wait_for_function("""async () => (await import('/store.js')).S.state.editLanes
            .every(l => l.handAnchorVersion === 1 && l.handHolds.length)""")
        page.wait_for_timeout(500)
        frames = page.evaluate("""async () => {
            let n = 0; const raf = window.requestAnimationFrame.bind(window);
            window.requestAnimationFrame = f => { n++; return raf(f); };
            (await import('/repaint.js')).draw();
            await new Promise(r => setTimeout(r, 1000));
            window.requestAnimationFrame = raf;
            return n;
        }""")
        self.assertLess(frames, 10, 'the split view keeps repainting: the two boards evict each other')

    def test_split_view_has_an_active_layer_per_view(self):
        page = self.open_split_with_two_layers()
        row = lambda lane: page.locator(f'#lanes .lane-row[data-lane="{lane}"]')
        # Both views' layers are active in the sidebar, badged with their view.
        for lane, side in (('edit', '1'), ('own', '2')):
            expect(row(lane)).to_have_class(re.compile(r'\bactive\b'))
            expect(row(lane).locator('.pane-badge')).to_have_text(side)
        # The views carry the same numbers.
        expect(page.locator('#splitHead0 .pane-badge')).to_have_text('1')
        expect(page.locator('#splitHead1 .pane-badge')).to_have_text('2')
        # The badge sits inside the name, so the row's buttons keep their place.
        ctrls = lambda lane: row(lane).locator('.lane-ctrls').bounding_box()['x']
        self.assertEqual(ctrls('edit'), ctrls('own'))
        # Clicking the right view's layer goes to the right view; nothing moves view.
        row('own').locator('.lane-name').click()
        expect(page.locator('#splitHead1')).to_have_attribute('data-live', '')
        self.assertEqual(page.evaluate("async () => (await import('/lanes.js')).activeLane().id"), 'own')
        expect(page.locator('#splitHead0 select[aria-label="Left pane editing layer"]')).to_have_value('edit')
        for lane, side in (('edit', '1'), ('own', '2')):
            expect(row(lane).locator('.pane-badge')).to_have_text(side)
        # Closed, there is one view again: one active layer, no badges.
        page.click('#splitViewToggle')
        expect(page.locator('#lanes .pane-badge')).to_have_count(0)
        expect(page.locator('#lanes .lane-row.active')).to_have_count(1)

    def test_split_view_shows_only_each_views_active_layer(self):
        page = self.open_split_with_two_layers()
        # A note of the right view's layer, where the left (live) view has none.
        point = page.evaluate_handle("""async () => {
            const {S} = await import('/store.js');
            const {xOf, yOf} = await import('/geometry.js');
            const {scroll, stage} = await import('/dom.js');
            const edit = S.state.editLanes.find(l => l.id !== 'own');
            const own = S.state.editLanes.find(l => l.id === 'own');
            own.notes.forEach(n => { n.pitch += 3; });
            const free = n => !edit.notes.some(e => e.pitch === n.pitch && e.start < n.end && e.end > n.start);
            const note = own.notes.find(n => n.start >= 2 && free(n));
            return async () => {
                (await import('/repaint.js')).draw();
                await new Promise(requestAnimationFrame); await new Promise(requestAnimationFrame);
                const r = stage.getBoundingClientRect();
                return { id: note.id, x: r.left + xOf(note.start) - scroll.scrollLeft + 4,
                         y: r.top + yOf(note.pitch) - scroll.scrollTop + S.state.rowH / 2 };
            };
        }""")
        where = lambda: page.evaluate("f => f()", point)
        selected = lambda: page.evaluate("async () => [...(await import('/store.js')).S.selection].map(n => n.id)")
        # Split: the left view shows its own layer only, so the visible 'own' note isn't there.
        p = where()
        page.mouse.click(p['x'], p['y'])
        self.assertEqual(selected(), [])
        # One view again: every visible layer is shown, and the note can be picked.
        page.click('#splitViewToggle')
        p = where()
        page.mouse.click(p['x'], p['y'])
        self.assertEqual(selected(), [p['id']])

    def test_hand_anchor_overrides_a_slide_out_landing(self):
        self.open_reference_project()
        hands = self.page.evaluate("""async () => {
            const {S} = await import('/store.js');
            const lane = S.state.editLanes[0];
            lane.notes = [
                {id:'out', start:2, end:3, pitch:68, pos:{string:0,fret:4,scope:'local'},
                 finger:1, slide:'outUp', slideFrets:5},
                {id:'after', start:3, end:4, pitch:70, pos:{string:0,fret:6,scope:'local'}},
                {id:'later', start:4, end:5, pitch:70, pos:{string:0,fret:6,scope:'local'}}];
            lane.handHolds = [{id:'h0',t:2,fret:4}];
            lane.handAnchorVersion = 1;
            S.voicingRevision++;
            // The same fret as the slide's own anchor: still a change, from the landing.
            (await import('/edit.js')).setHandAnchor(lane, 3, 4);
            const spec = await (await import('/tablature.js')).buildSpecForLanesAsync([lane]);
            return spec.tracks[0].notes.map(n => n.hand);
        }""")
        self.assertEqual(hands, [4, 4, 4])

    def test_slide_hand_rail_matches_compiled_rocksmith_export(self):
        from rs_studio.rocksmith import chart
        self.open_reference_project()
        for kind, capo, finger in (("inBelow", 0, 1), ("inAbove", 0, 1),
                                   ("inBelow", 2, 1), ("inBelow", 0, 3),
                                   ("shift", 0, 1), ("legato", 2, 1)):
            with self.subTest(kind=kind, capo=capo, finger=finger):
                got = self.page.evaluate("""async ({kind,capo,finger}) => {
                    const {S} = await import('/store.js');
                    const lane = S.state.editLanes[0];
                    lane.capo = capo;
                    const onto = ['shift','legato'].includes(kind);
                    const fret = kind === 'inAbove' ? 5 : onto ? 5 : 9;
                    lane.notes = [{id:'rail-export-source', start:2, end:4,
                        pitch:64+capo+fret, pos:{string:0,fret,scope:'local'},
                        finger, slide:kind, slideFrets:4, slideEnd:.4}];
                    if (onto) lane.notes.push({id:'rail-export-target', start:4, end:5,
                        pitch:73+capo, pos:{string:0,fret:9,scope:'local'},finger});
                    lane.handHolds = [];
                    S.voicingRevision++;
                    const found = await (await import('/lane-fingering.js')).laneFingering(lane);
                    const {timingSegments} = await import('/grid-read.js');
                    const {timingData,timingIdOf} = await import('/timing.js');
                    const segments = timingSegments(timingData(timingIdOf(lane)));
                    const eighthAt = t => 30 / ([...segments].reverse().find(s=>s.t<=t+1e-6)?.bpm || 120);
                    const changes = (await import('/hand-anchor-core.js')).seatChanges(
                        found.notes,found.seats,found.voiced,eighthAt);
                    const spec = await (await import('/tablature.js')).buildSpecForLanesAsync([lane]);
                    return {changes,spec};
                }""", {"kind": kind, "capo": capo, "finger": finger})
                spec = got["spec"]
                compiled = chart.compile_track(spec["tracks"][0], spec["grid"], 10.,
                                               dynamic_difficulty=True)
                # Compare the actual export, including generated slide-in notes,
                # against the hand position in force on the editor's rail.
                for song in (compiled.sng, compiled.dd_sng):
                    for pi_id, pi in enumerate(song.phrase_iterations):
                        level = song.levels[song.phrases[pi.phrase_id].max_difficulty]
                        for note in level.notes:
                            if note.phrase_iteration_id != pi_id:
                                continue
                            shown = [c for c in got["changes"] if c["t"] <= note.time + 1e-6]
                            self.assertTrue(shown)
                            self.assertEqual(note.anchor_fret, shown[-1]["fret"] + capo)
                    for change in got["changes"]:
                        pi = next(pi for pi in reversed(song.phrase_iterations)
                                  if pi.start_time <= change["t"] + 1e-6)
                        level = song.levels[song.phrases[pi.phrase_id].max_difficulty]
                        active = [a for a in level.anchors if a.start_time <= change["t"] + 1e-6]
                        self.assertTrue(active)
                        self.assertEqual(active[-1].fret, change["fret"] + capo)

    def test_fixed_hands_show_on_the_rail_and_survive_reload(self):
        self.open_reference_project()
        page = self.page
        self.fretboard_hover_points()
        initial = page.evaluate("async () => (await import('/store.js')).S.state.editLanes[0].handHolds[0].fret")
        page.locator('#fretboardHandPositions [data-value="7"]').click()
        expect(page.locator('#fretboardHandPositions [data-value="7"]')).to_have_attribute('aria-checked', 'true')
        result = page.evaluate("""async () => {
            const {S} = await import('/store.js');
            const lane = S.state.editLanes[0];
            const rails = await import('/marker-rails.js');
            const markers = (await import('/marker-artifacts.js')).markerArtifacts();
            const found = await (await import('/lane-fingering.js')).laneFingering(lane);
            return {holds:lane.handHolds, seats:found.notes.filter(n => n.start === 2).map(n => found.seats.get(n)),
                rails:rails.overviewMarkerRails().map(r => r.id),
                menu:rails.railMenuItems(2, 0, 0).map(item => item.label), kinds:markers.map(m => m.kind)};
        }""")
        self.assertEqual(result['holds'][0]['fret'], 7)
        self.assertEqual(set(result['seats']), {7})
        self.assertIn('hand-anchor', result['rails'])
        self.assertNotIn('Add hand anchor', result['menu'])
        self.assertNotIn('anchor', result['kinds'])
        expect(page.locator('#handAnchorPop')).to_have_count(0)
        expect(page.locator('[data-marker-kind="anchor"]')).to_have_count(0)
        page.keyboard.press('Control+z')
        expect(page.locator(f'#fretboardHandPositions [data-value="{initial}"]')).to_have_attribute('aria-checked', 'true')
        expect(page.locator('#fretboardHandPositions [data-value="auto"]')).to_be_disabled()
        page.keyboard.press('Control+Shift+z')
        expect(page.locator('#fretboardHandPositions [data-value="7"]')).to_have_attribute('aria-checked', 'true')
        page.evaluate("async () => { const p = await import('/project.js'); await p.saveToServer(); p.markSaved(); }")
        page.reload()
        page.locator(f'#recentList .lib-row[data-job="{self.reference_job}"]').dblclick()
        expect(page.locator('#lanes .lane-row')).to_be_visible()
        holds = page.evaluate("async () => (await import('/store.js')).S.state.editLanes[0].handHolds")
        self.assertEqual(holds, result['holds'])
        expect(page.locator('[data-marker-kind="anchor"]')).to_have_count(0)

    def open_guitar_pro_project(self):
        page = self.page
        with page.expect_file_chooser() as chooser:
            page.click("#welcomeGp")
        chooser.value.set_files(self.data / "song.gp5")
        # No project is open, so the file starts one in the New project window: details filled in
        # from the score, its tracks on the right, Create makes the project and brings them in.
        expect(page.locator("#npGpTracks")).to_contain_text("8")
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

    def rail_point(self, t):
        """Viewport point on the tempo-flag rail at song time t, asked of the app at the
        moment of use: the view may still be laid out again after a project opens."""
        return self.page.evaluate("""async (t) => {
            const { xOf } = await import("./geometry.js");
            const { drawNow } = await import("./repaint.js");
            drawNow();   // the flags' hit areas are built by the paint
            const r = document.getElementById("stage").getBoundingClientRect();
            return [r.left + xOf(t) - document.getElementById("scroll").scrollLeft + 5, r.top + 10];
        }""", t)

    def tempo_flag(self, t):
        """Time of the tempo flag nearest t, the start flag included: addMarker snaps
        a new marker to the song's detected note grid, so it is rarely at t itself."""
        flags = self.page.evaluate("""async () => { const { S } = await import('./store.js'), { gridOffset } = await import('./grid-controls.js');
            return [gridOffset(), ...S.state.tempoMap.map((m) => m.t)]; }""")
        return min(flags, key=lambda flag: abs(flag - t))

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
        expect(page.locator("#rsVersion")).to_have_value("2")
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
        page.keyboard.press("Escape")

    def test_rocksmith_export_lists_issues_per_layer(self):
        page = self.page
        issue = lambda id, title, n: [{"id": id, "code": id, "title": title, "help": "Why", "time": 1 + i} for i in range(n)]
        # The check's answer per exported track: the guitar layer has two kinds, the bass one.
        page.route("**/api/rocksmith/check", lambda route: route.fulfill(json=[
            {"track": 0, "events": [], "issues": issue("I90", "Ghost note not supported", 3) + issue("I91", "Staccato not supported", 1)},
            {"track": 1, "events": [], "issues": issue("I90", "Ghost note not supported", 2)}]))
        self.open_reference_project()
        page.evaluate("""async () => {
            const {S} = await import('/store.js'), lane = S.state.editLanes[0];
            S.state.editLanes.push({...lane, id: 'e2e_bass', name: 'Bass', instrument: 'bass', tuning: 'bass4',
                rocksmithArrangement: 'bass', capo: 0, refBoxes: {}, handHolds: [], tablatureEnabled: true,
                notes: lane.notes.map(n => ({...n, id: n.id + 'b', pitch: n.pitch - 24, pos: null}))});
            const {rebuildLanes, renderLanes} = await import('/lanes.js'); rebuildLanes(); renderLanes();
            S.voicingRevision++;
            const start = performance.now();
            (await import('/repaint.js')).drawNow();
            while (performance.now() - start < 15000) {
                const checked = await new Promise(done => {
                    window.addEventListener('cw-rocksmith-checked', () => done(true), {once: true});
                    setTimeout(() => done(false), 1000);
                });
                if (checked && performance.now() - start >= 700) break;
            }
        }""")
        self.file_menu("#menuExportRocksmith")
        cards = page.locator(".rs-arr-row")
        guitar, bass = cards.nth(0), cards.nth(1)
        expect(bass.locator(".rs-arr-name")).to_have_text("Bass")
        # Each layer lists its own issues; the editor's own checks add theirs, so compare by id.
        expect(guitar.locator(".rs-issue-row[data-issue-id=I90] .count")).to_have_text("3×")
        expect(guitar.locator(".rs-issue-row[data-issue-id=I91]")).to_have_count(1)
        expect(bass.locator(".rs-issue-row[data-issue-id=I90] .count")).to_have_text("2×")
        expect(bass.locator(".rs-issue-row[data-issue-id=I91]")).to_have_count(0)
        expect(page.locator("#rsExportGo")).to_be_disabled()
        # Ignoring is per kind and per layer: ignored in the bass card, it stays open in the guitar card.
        bass.locator(".rs-issue-row[data-issue-id=I90] .rs-issue-ignore").check()
        expect(bass.locator(".rs-issue-row[data-issue-id=I90]")).to_have_attribute("data-ignored", "")
        expect(guitar.locator(".rs-issue-row[data-issue-id=I90]")).not_to_have_attribute("data-ignored", "")
        expect(guitar.locator(".rs-issue-row[data-issue-id=I90] .rs-issue-ignore")).not_to_be_checked()
        ignores = page.evaluate("""async () => {
            const {S} = await import('/store.js'), rs = S.state.metadata.rocksmith;
            return {song: rs.ignoredIssues || [], lanes: rs.ignoredLaneIssues || []};
        }""")
        self.assertNotIn("I90", ignores["song"])
        self.assertIn('["e2e_bass","I90"]', ignores["lanes"])
        # Export stays off while the guitar layer's issues are open, and opens once they are ignored.
        expect(page.locator("#rsExportGo")).to_be_disabled()
        guitar.locator(".rs-issue-all").check()
        expect(guitar.locator(".rs-issue-row[data-issue-id=I91]")).to_have_attribute("data-ignored", "")
        for card in (guitar, bass):   # the editor's own checks may add kinds of their own
            for box in card.locator(".rs-issue-row:not([data-tone=note]) .rs-issue-ignore").all():
                box.check()
        expect(page.locator("#rsExportGo")).to_have_attribute("title", re.compile(r"^(?!Fix or ignore)"))
        # A layer that is not exported shows no issues.
        guitar.locator(".rs-arr-on").uncheck()
        expect(guitar.locator(".rs-arr-issues")).to_be_hidden()
        expect(guitar.locator(".rs-arr-tally")).to_be_hidden()
        page.click("#rsExportClose")

    def test_rocksmith_preview_clip_is_chosen_on_the_song(self):
        page = self.page
        self.new_audio_project()
        # Two section markers to jump between, off the clip's 0.1 s steps: a jump
        # must not land on the rounded start and find the same marker again.
        page.evaluate("""async () => {
            const { S } = await import('/store.js');
            S.state.sectionMarkers = [{ id: 'a', t: 2.04, text: 'Verse', sectionType: 'verse' },
                                      { id: 'b', t: 6.07, text: 'Chorus', sectionType: 'chorus' }];
        }""")
        self.file_menu("#menuExportRocksmith")
        strip = page.locator("#rsPreviewMap")
        expect(strip).to_be_visible()
        expect(page.locator("#rsVolume")).to_have_count(0)       # volume is leveled, not asked
        expect(page.locator("#rsPreviewLength")).to_have_value("28")
        playhead = lambda: float(page.locator("#rsPreviewRuler").get_attribute("aria-valuenow"))
        start = lambda: float(page.locator("#rsPreviewStart").input_value())
        # The playhead waits at the clip's start, and Space plays at once: the
        # window has the focus, not the title field.
        self.assertAlmostEqual(playhead(), start(), delta=0.05)
        frame = strip.bounding_box()
        page.keyboard.press("Space")
        expect(page.locator("#rsPreviewPlay")).to_have_attribute("aria-pressed", "true")
        page.keyboard.press("Space")
        expect(page.locator("#rsPreviewPlay")).to_have_attribute("aria-pressed", "false")
        # A field typed in and then left by a click on a blank spot keeps its text,
        # and focus does not jump back into the title.
        page.click("#rsAlbum")
        page.mouse.click(frame["x"] + 2, page.locator(".section-head:has-text('Preview clip')").bounding_box()["y"] + 2)
        self.assertNotEqual(page.evaluate("document.activeElement.id"), "rsTitle")
        page.keyboard.press("Space")
        expect(page.locator("#rsTitle")).to_have_value("E2E Audio")
        expect(page.locator("#rsPreviewPlay")).to_have_attribute("aria-pressed", "true")
        page.keyboard.press("Space")
        song = float(page.evaluate("async () => (await import('/store.js')).S.state.duration"))
        # A short clip, so it can sit anywhere in this short song; the first chorus starts it.
        page.fill("#rsPreviewLength", "5")
        page.locator("#rsPreviewLength").dispatch_event("change")
        minutes, secs = self.time_boxes("rsPreviewStart")
        self.set_time("rsPreviewStart", 6)
        page.click("#rsPreviewPrev")
        expect(minutes).to_have_value("0")
        expect(secs).to_have_value("02.0")
        page.click("#rsPreviewNext")
        expect(secs).to_have_value("06.1")
        page.click("#rsPreviewPrev")
        expect(secs).to_have_value("02.0")
        # Lengths are clamped to 5..30 s and the clip stays inside the song.
        page.fill("#rsPreviewLength", "60")
        page.locator("#rsPreviewLength").dispatch_event("change")
        expect(page.locator("#rsPreviewLength")).to_have_value("30")
        self.assertLessEqual(start(), max(0.0, song - 30) + 0.05)
        page.fill("#rsPreviewLength", "5")
        page.locator("#rsPreviewLength").dispatch_event("change")
        strip = strip.bounding_box()
        # Changing the clip puts the playhead back at its start.
        page.mouse.click(strip["x"] + strip["width"] * 0.9, strip["y"] + 4)
        self.set_time("rsPreviewStart", 1.3)
        expect(secs).to_have_value("01.3")
        self.assertAlmostEqual(playhead(), 1.3, delta=0.05)
        # Chosen is saved: the project on disk has it without an export.
        page.wait_for_function("""async () => {
            const { S } = await import('/store.js');
            const m = await (await fetch(`/api/projects/${S.state.job}`)).json();
            return m.metadata?.rocksmith?.previewStart === 1.3;
        }""")
        # Space is this window's: it plays the clip, and the editor stays stopped.
        secs.focus()
        page.keyboard.press("Space")
        expect(page.locator("#rsPreviewPlay")).to_have_attribute("aria-pressed", "true")
        self.assertFalse(page.evaluate("async () => (await import('/playback.js')).transportPlaying()"))
        page.keyboard.press("Space")
        expect(page.locator("#rsPreviewPlay")).to_have_attribute("aria-pressed", "false")
        page.click("#rsPreviewPlay")
        expect(page.locator("#rsPreviewPlay")).to_have_attribute("aria-pressed", "true")
        page.click("#rsExportClose")
        expect(page.locator("#rsPreviewPlay")).to_have_attribute("aria-pressed", "false")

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
        page.select_option("#detectModel", "torchcrepe")
        page.click("#detectBtn")
        # A new project's grid is already 1/32, so detection asks nothing about the grid.
        expected = tutorial.PHRASE * tutorial.REPEATS
        expect(page.locator("#lanes")).to_contain_text(f"{len(expected)} notes", timeout=180000)

        track = gp.parse(io.BytesIO(self.download("#menuExportTab").read_bytes())).tracks[0]
        pitches = [track.strings[note.string - 1].value + note.value for measure in track.measures
                   for voice in measure.voices for beat in voice.beats for note in beat.notes
                   if note.type == gp.NoteType.normal]           # a tie continues the note before it
        self.assertEqual(pitches, expected, "the detected notes are the ones in the audio")

        with urllib.request.urlopen(self.url + "api/rocksmith/audio-converter") as response:
            if not json.load(response)["found"]:
                self.skipTest("no audio converter (Wwise) on this machine: the Rocksmith package was not built")
        self.file_menu("#menuExportRocksmith")
        expect(page.locator(".rs-arr-row .rs-arr-notes")).to_have_text(f"{len(expected)} notes")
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
        self.assertEqual(song["NotesHard"], len(expected))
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
        times = {n.get("time") for level in lead.find("levels") for n in level.find("notes")}
        self.assertEqual(len(times), len(expected))
        self.file_menu("#menuExportRocksmith")
        expect(page.locator("#rsPsarcOnly")).not_to_be_checked()
        page.click("#rsExportClose")

    def test_stem_is_separated_from_the_song(self):
        page = self.page
        with urllib.request.urlopen(self.url + "api/models") as response:
            if not any(model["id"] == "demucs" and model["state"] == "ready" for model in json.load(response)):
                self.skipTest("the Demucs model is not downloaded on this machine: no separation was run")
        self.new_audio_project()
        page.click("#stemTabs .layer-add")
        page.locator("select:has(option[value=bass]):visible").select_option("bass")
        page.locator(".sc-go:visible").click()
        rows = page.locator("#stemTabs .stem-row")
        expect(rows).to_have_count(2)
        expect(page.locator("#stemTabs .stem-pending")).to_have_count(0, timeout=300000)
        # The new stem is the one on screen, and the song is still there beside it.
        expect(rows.nth(1)).to_contain_text("Bass")
        expect(rows.nth(1)).to_have_class(re.compile(r"\bviewing\b"))
        expect(rows.nth(0)).to_contain_text("Full song")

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

    def test_project_start_translates_all_timings_and_locked_references(self):
        self.open_reference_project()
        page = self.page
        page.evaluate("""async () => {
            const {S} = await import('./store.js');
            const {addTiming} = await import('./timing.js');
            const lane = S.state.editLanes[0];
            lane.refBoxes[1].locked = true;
            lane.notes[0].start += .013; lane.notes[0].end += .013;
            lane.handHolds = [{t: 2, fret: 3}];
            lane.phraseBoundaries = [{id:'p',t:8}];
            S.state.tempoMap = [{t:4,bpm:160,tsNum:4,tsDen:4,subdiv:2},{t:12,bpm:100,tsNum:3,tsDen:4,subdiv:4}];
            // The song's end is a section of its own (sectionType 'end'), which every loaded project has.
            const end = S.state.sectionMarkers.filter(m => m.sectionType === 'end');
            S.state.sectionMarkers = [{id:'v',t:0,text:'Verse',sectionType:'verse'},{id:'s',t:12,text:'Solo',sectionType:'solo'}, ...end];
            const bars = await import('./score-structure-core.js');
            S.state.scoreBars = bars.coverScoreDuration(bars.normalizeScoreBars([{seconds:0,durationSeconds:2},{seconds:2,durationSeconds:2}]),S.state.duration);
            const own = addTiming({grid:{bpm:90,offset:.125,tsNum:4,tsDen:4,subdiv:2},
                tempoMap:[{t:10,bpm:110,tsNum:4,tsDen:4,subdiv:2}],sectionMarkers:[{id:'other',t:2,text:'Riff'}, ...end],scoreBars:[{seconds:.125,durationSeconds:2}]});
            S.state.editLanes.push({id:'own',name:'Own timing',kind:'edit',instrument:lane.instrument,tuning:lane.tuning,
                active:false,locked:true,visible:false,timing:own,color:lane.color,volume:1,handHolds:[],phraseBoundaries:[],
                refBoxes:{},notes:[{id:'own-note',start:14.137,end:15.137,pitch:45}],toneMarkers:[{id:'own-tone',t:0,tone:lane.toneMarkers[0].tone}]});
            (await import('./lanes.js')).renderLanes();
            // A saved hand change sits on its note's start, set in the background with the
            // fingering: let it land before the "before" snapshot.
            const { laneFingering } = await import('./lane-fingering.js');
            for (const each of S.state.editLanes) await laneFingering(each);
            (await import('./repaint.js')).drawNow();
        }""")
        state = """async () => {
            const {S} = await import('./store.js');
            const {timingSnapshot} = await import('./timing.js');
            return {start:S.state.projectStart||0,duration:S.state.duration,
                lanes:S.state.editLanes.map(l=>({notes:l.notes.map(n=>[n.start,n.end]),boxes:l.refBoxes,
                    holds:l.handHolds,tones:l.toneMarkers,phrases:l.phraseBoundaries})),
                timings:Object.fromEntries(Object.entries(timingSnapshot().timings).map(([id,t])=>[id,{grid:t.grid,
                    tempoMap:t.tempoMap.map(m=>({t:m.t})),sectionMarkers:t.sectionMarkers.map(m=>({t:m.t})),scoreBars:t.scoreBars.map(b=>({seconds:b.seconds}))}]))};
        }"""
        before = page.evaluate(state)
        handle = page.locator('#projectStartHandle')
        expect(handle).to_be_visible()
        def assert_start_alignment():
            positions = page.evaluate("""async () => {
                const {S}=await import('./store.js'); const {xOf}=await import('./geometry.js');
                const {gridOffset}=await import('./grid-controls.js'); const {firstMarkerViewportRect}=await import('./markers.js');
                const {drawNow}=await import('./repaint.js'); drawNow();
                const stage=document.querySelector('#stage').getBoundingClientRect();
                const line=document.querySelector('#projectStartHandle').getBoundingClientRect();
                const scroll=document.querySelector('#scroll');
                return {tempo:firstMarkerViewportRect().left,tempoTime:stage.left+xOf(gridOffset())-scroll.scrollLeft,
                    start:stage.left+xOf(S.state.projectStart||0)-scroll.scrollLeft,line:line.left+line.width/2};
            }""")
            self.assertAlmostEqual(positions['tempo'],positions['tempoTime'],delta=.1)
            self.assertAlmostEqual(positions['start']-positions['line'],12,delta=.1)
        assert_start_alignment()
        self.assertEqual(handle.evaluate('e=>getComputedStyle(e).position'), 'absolute')
        self.assertEqual(handle.evaluate('e=>getComputedStyle(e,"::before").width'), '1px')
        self.assertEqual(handle.evaluate('e=>getComputedStyle(e).backgroundColor'), 'rgba(0, 0, 0, 0)')
        box = handle.bounding_box()
        x, y = box['x'] + box['width'] / 2 + 1, box['y'] + 175
        px = page.evaluate("async () => (await import('./store.js')).S.pxPerSec")
        page.mouse.move(x,y)
        expect(handle.locator('svg')).to_have_css('opacity','1')
        page.mouse.down()
        page.mouse.move(x + .375 * px,y,steps=8)
        during = page.evaluate(state)
        self.assertAlmostEqual(during['start'], .375, places=3)
        page.mouse.up()
        moved = page.evaluate(state)
        assert_start_alignment()
        self.assertEqual(moved, during, 'release must not quantize the imported rhythm')
        for old, new in zip(before['lanes'], moved['lanes']):
            for note0, note1 in zip(old['notes'],new['notes']):
                for a,b in zip(note0,note1): self.assertAlmostEqual(b-a,.375,places=6)
            for field in ['holds','tones','phrases']:
                for a,b in zip(old[field],new[field]): self.assertAlmostEqual(b['t']-a['t'],.375,places=6)
            for key, group in old['boxes'].items():
                for a,b in zip(group['anchors'],new['boxes'][key]['anchors']): self.assertAlmostEqual(b-a,.375,places=6)
        for key, timing in before['timings'].items():
            shifted=moved['timings'][key]
            self.assertAlmostEqual(shifted['grid']['offset']-timing['grid']['offset'],.375,places=6)
            for field,time_key in [('tempoMap','t'),('sectionMarkers','t'),('scoreBars','seconds')]:
                for a,b in zip(timing[field],shifted[field]): self.assertAlmostEqual(b[time_key]-a[time_key],.375,places=6)
        self.assertEqual(page.evaluate("async () => (await import('./store.js')).S.undoStack.length"),1)
        self.assertAlmostEqual(moved['duration']-before['duration'],.375,places=6)
        page.keyboard.press('Control+z')
        self.assertEqual(page.evaluate(state),before)
        page.keyboard.press('Control+Shift+z')
        self.assertEqual(page.evaluate(state),moved)
        saved = page.evaluate("""async () => {
            const {S}=await import('./store.js'); const p=await import('./project.js');
            await p.saveToServer();
            const saved=await (await fetch('/api/projects/'+S.state.job)).json();
            await p.applyProject(saved);
            return saved;
        }""")
        self.assertAlmostEqual(saved['projectStart'],.375,places=6)
        self.assertEqual(page.evaluate(state),moved)
        exported = page.request.post(self.url + 'api/projects/' + saved['job'] + '/export',data={})
        self.assertTrue(exported.ok)
        with zipfile.ZipFile(io.BytesIO(exported.body())) as chart:
            self.assertAlmostEqual(json.loads(chart.read('project.json'))['projectStart'],.375)
        handle = page.locator('#projectStartHandle')
        box = handle.bounding_box()
        page.mouse.move(box['x']+box['width']/2,box['y']+175)
        page.screenshot(path='design-shots/project-start-implemented.png')

    def drag_project_start(self, seconds):
        page = self.page
        box = page.locator('#projectStartHandle').bounding_box()
        x, y = box['x'] + box['width'] / 2, box['y'] + box['height'] / 2
        width = seconds * page.evaluate("async ()=>(await import('./store.js')).S.pxPerSec")
        page.mouse.move(x, y); page.mouse.down(); page.mouse.move(x + width, y, steps=5); page.mouse.up()
        page.evaluate('document.activeElement.blur()')

    def test_project_start_blocks_placement_and_drag_can_be_cancelled(self):
        self.open_reference_project()
        page = self.page
        handle = page.locator('#projectStartHandle')
        self.drag_project_start(.5)
        self.assertAlmostEqual(page.evaluate("async ()=>(await import('./store.js')).S.state.projectStart"),.5)
        lane_state = "async ()=>JSON.stringify((await import('./edit.js')).snapshotEdit())"
        before = page.evaluate(lane_state)
        p = page.evaluate("""async () => {
            const {xOf}=await import('./geometry.js'); const stage=document.querySelector('#stage').getBoundingClientRect();
            return {x:stage.left+xOf(.1), y:stage.top+180};
        }""")
        page.mouse.dblclick(p['x'],p['y'])
        page.mouse.click(p['x'],p['y'],button='right')
        self.assertEqual(page.evaluate(lane_state),before)
        self.assertEqual(page.locator('.ctxmenu:visible').count(),0)
        self.assertGreaterEqual(page.evaluate("async ()=>(await import('./grid-read.js')).snap(-10)"),.5)
        self.assertGreaterEqual(page.evaluate("async ()=>(await import('./tone-markers.js')).snapToneTime(-1)"),.5)
        box=handle.bounding_box()
        page.mouse.move(box['x']+box['width']/2,box['y']+170)
        page.mouse.down(); page.mouse.move(box['x']+45,box['y']+170,steps=5)
        page.keyboard.press('Escape');page.mouse.up()
        self.assertAlmostEqual(page.evaluate("async ()=>(await import('./store.js')).S.state.projectStart"),.5)
        self.assertEqual(page.evaluate(lane_state),before)

    def test_project_start_keeps_audio_fixed_and_preserves_the_last_note(self):
        self.new_audio_project()
        page=self.page
        original=page.evaluate("""async () => {
            const {S}=await import('./store.js'); const {restoreGridState}=await import('./grid-controls.js');
            restoreGridState({bpm:120,offset:0,tsNum:4,tsDen:4,subdiv:2});
            const lane=S.state.editLanes[0];
            lane.notes=[{id:'tail',start:S.state.duration-1,end:S.state.duration-.25,pitch:45}];
            (await import('./repaint.js')).drawNow();
            return {duration:S.state.duration,src:document.querySelector('#audio').currentSrc,
                image:S.spectImg?.src,grid:S.appliedGrid.offset};
        }""")
        handle=page.locator('#projectStartHandle');box=handle.bounding_box()
        page.mouse.move(box['x']+box['width']/2+1,box['y']+170)
        page.mouse.down();page.mouse.move(box['x']+180,box['y']+170,steps=10);page.mouse.up()
        result=page.evaluate("""async()=>{
            const {S}=await import('./store.js');return {start:S.state.projectStart,duration:S.state.duration,
                end:S.state.editLanes[0].notes[0].end,src:document.querySelector('#audio').currentSrc,image:S.spectImg?.src};
        }""")
        self.assertAlmostEqual(result['start'],.25,places=6)
        self.assertAlmostEqual(result['end'],original['duration'],places=6)
        for key in ['duration','src','image']: self.assertEqual(result[key],original[key])
        page.keyboard.press('Control+z')
        self.assertAlmostEqual(page.evaluate("async ()=>(await import('./store.js')).S.state.projectStart||0"),0)

    def test_guitar_pro_import_respects_an_existing_project_start(self):
        self.open_reference_project()
        page = self.page
        self.drag_project_start(.5)
        page.click('#fileMenuBtn')
        with page.expect_file_chooser() as chooser: page.click('#importGp')
        chooser.value.set_files(self.data / 'song.gp5')
        page.click('#gpImportConfirm')
        expect(page.locator('#gpImportBackdrop')).to_be_hidden()
        self.loaded()
        imported = page.evaluate("""async () => {
            const {S}=await import('./store.js'); const {timingData,timingIdOf}=await import('./timing.js');
            const lane=S.state.editLanes.find(l=>l.gpSource);   // an imported layer keeps its staff of the file
            const timing=timingData(timingIdOf(lane));
            return {start:S.state.projectStart,notes:lane.notes.map(n=>n.start),offset:timing.grid.offset,
                tones:lane.toneMarkers.map(m=>m.t),bars:timing.scoreBars.map(b=>b.seconds)};
        }""")
        self.assertAlmostEqual(imported['start'],.5)
        self.assertAlmostEqual(imported['offset'],.5)
        self.assertAlmostEqual(min(imported['notes']),.5)
        self.assertTrue(all(t>=.5 for t in imported['tones']+imported['bars']))

    def test_dragging_a_tempo_marker_carries_what_is_in_its_span(self):
        page = self.page
        self.new_audio_project()
        # Tempo markers at 2 s and 4 s; a section flag and a note before, inside and
        # after the first span, and a tone marker inside it.
        page.evaluate("""async () => {
            const { S } = await import("./store.js");
            const { addMarker } = await import("./grid.js");
            const { snap } = await import("./grid-read.js");
            const { drawNow } = await import("./repaint.js");   // now: the flags' hit areas are built by the paint
            // The grid starts before everything here, wherever the detected one began:
            // the start flag's span is 0.5 s to 2 s. Nothing is in the project yet to shift.
            const { offsetInput } = await import("./dom.js");
            offsetInput.value = "0.5"; offsetInput.dispatchEvent(new Event("change"));
            addMarker(2); addMarker(4);
            S.state.sectionMarkers = [1, 3, 5].map((t) => ({ id: "s" + t, t, type: "verse", name: "" }));
            const lane = S.state.editLanes[0];
            lane.toneMarkers = [{ id: "tone1", t: 3, tone: "A" }];
            lane.notes = [1, 3, 5].map((t) => ({ start: snap(t), end: t + 0.25, pitch: 45, string: 5, fret: 0 }));
            drawNow();
        }""")
        times = lambda: page.evaluate("""async () => {
            const { S } = await import("./store.js");
            const lane = S.state.editLanes[0];
            return [S.state.sectionMarkers.map((m) => m.t), lane.notes.map((n) => n.start).sort((a, b) => a - b),
                    lane.toneMarkers[0].t];
        }""")
        def drag(t, by, then=None):
            x, y = self.rail_point(self.tempo_flag(t))
            x1 = x + by * page.evaluate("async () => (await import('./store.js')).S.pxPerSec")
            page.mouse.move(x, y)
            page.mouse.down()
            page.mouse.move(x1, y, steps=6)
            if then: then()
            page.mouse.up()

        def near(got, want):
            for g, w in zip(got, want):
                self.assertAlmostEqual(g, w, delta=0.02)

        on_grid = times()[1]   # each note sits on its own span's gridline

        def moved_while_dragging():   # live, not on release
            sections, notes, tone = times()
            a, b, c = on_grid
            near(sections + notes + [tone], [1, 3.5, 5, a, b + 0.5, c, 3.5])

        drag(2, 0.5, then=moved_while_dragging)
        moved_while_dragging()
        page.keyboard.press("Control+z")
        self.assertEqual(times(), [[1, 3, 5], on_grid, 3])
        # The start flag carries only its own span (up to 2 s), not the whole song.
        drag(float(page.input_value("#offset")), 0.5)
        sections, notes, tone = times()
        a, b, c = on_grid
        near(sections + notes + [tone], [1.5, 3, 5, a + 0.5, b, c, 3])
        page.keyboard.press("Control+z")
        # Typing a marker's time is the same move as dragging its flag.
        flag = self.tempo_flag(2)
        page.mouse.click(*self.rail_point(flag))
        self.set_time("markerTime", flag + 0.5)
        page.click("#markerPopClose")
        sections, notes, tone = times()
        near(sections + notes + [tone], [1, 3.5, 5, a, b + 0.5, c, 3.5])
        page.keyboard.press("Control+z")
        self.assertEqual(times(), [[1, 3, 5], on_grid, 3])

    def test_the_start_tempo_flag_drags_freely_off_its_own_grid(self):
        page = self.page
        self.new_audio_project()
        page.evaluate("""async () => {
            const { offsetInput } = await import("./dom.js");
            const { drawNow } = await import("./repaint.js");
            offsetInput.value = "0.5"; offsetInput.dispatchEvent(new Event("change"));
            drawNow();
        }""")
        start = float(page.input_value("#offset"))
        x, y = self.rail_point(self.tempo_flag(start))
        px = page.evaluate("async () => (await import('./store.js')).S.pxPerSec")
        dx = 13   # pixels: an odd distance, nowhere near the 1/32 lines of the grid it defines
        page.mouse.move(x, y)
        page.mouse.down()
        page.mouse.move(x + dx, y, steps=6)
        page.mouse.up()
        self.assertAlmostEqual(float(page.input_value("#offset")) - start, dx / px, delta=1.5 / px)
        # It stops before the next tempo marker instead of swallowing it.
        page.evaluate("async () => { (await import('./grid.js')).addMarker(2); (await import('./repaint.js')).drawNow(); }")
        x, y = self.rail_point(self.tempo_flag(float(page.input_value("#offset"))))
        page.mouse.move(x, y)
        page.mouse.down()
        page.mouse.move(x + 3 * px, y, steps=6)   # 3 s further: well past the marker at 2 s
        page.mouse.up()
        self.assertLess(float(page.input_value("#offset")), 2)

    def test_a_note_dragged_into_another_tempo_lands_on_its_grid(self):
        page = self.page
        self.new_audio_project()
        page.evaluate("""async () => {
            const { S } = await import("./store.js");
            const { addMarker } = await import("./grid.js");
            const { drawNow } = await import("./repaint.js");   // now: the flags' hit areas are built by the paint
            // The grid starts on the beat the note sits on, wherever the detected one began.
            const { offsetInput } = await import("./dom.js");
            offsetInput.value = "0.5"; offsetInput.dispatchEvent(new Event("change"));
            addMarker(2); addMarker(4).bpm = 90;
            S.state.editLanes[0].notes = [{ start: 3, end: 3.25, pitch: 45, string: 5, fret: 0 }];
            drawNow();
        }""")
        flag = self.tempo_flag(2)
        (x, y), (x1, _) = self.rail_point(flag), self.rail_point(flag + 1.3)
        page.mouse.move(x, y)
        page.mouse.down()
        page.mouse.move(x1, y, steps=6)   # the note crosses the 90 BPM flag at 4 s
        page.mouse.up()
        start, cells = page.evaluate("""async () => {
            const { S } = await import("./store.js");
            const { gridAt, segStep } = await import("./grid-read.js");
            const n = S.state.editLanes[0].notes[0], seg = gridAt(n.start);
            return [n.start, (n.start - seg.t) / segStep(seg)];
        }""")
        self.assertGreater(start, 4)
        self.assertAlmostEqual(cells, round(cells), places=6)

    def test_tempo_marker_position_follows_the_flag_and_scrubs(self):
        page = self.page
        self.new_audio_project()
        page.evaluate("""async () => {
            const { addMarker } = await import("./grid.js");
            const { drawNow } = await import("./repaint.js");   // now: the flags' hit areas are built by the paint
            addMarker(2); drawNow();
        }""")
        marker_t = lambda: page.evaluate("async () => (await import('./store.js')).S.state.tempoMap[0].t")
        original_time = marker_t()  # addMarker snaps to the song's detected note grid.
        (x, y), (x1, _) = self.rail_point(original_time), self.rail_point(original_time + 0.5)
        page.mouse.click(x, y)                               # open its popover
        expect(page.locator("#markerPop")).to_be_visible()
        page.mouse.move(x, y)
        page.mouse.down()
        page.mouse.move(x1, y, steps=6)
        self.assertAlmostEqual(float(page.input_value("#markerTime")), marker_t(), places=3)   # live
        self.assertAlmostEqual(marker_t(), original_time + 0.5, delta=0.02)   # moved by the drag, snapped to the grid
        page.mouse.up()
        # Drag sideways on the Position field: 10 ms per pixel.
        before = marker_t()
        field = self.time_boxes("markerTime")[1].bounding_box()
        fx, fy = field["x"] + field["width"] / 2, field["y"] + field["height"] / 2
        page.mouse.move(fx, fy)
        page.mouse.down()
        page.mouse.move(fx + 50, fy, steps=5)
        page.mouse.up()
        self.assertAlmostEqual(marker_t(), before + 0.5, delta=0.011)
        self.assertAlmostEqual(float(page.input_value("#markerTime")), marker_t(), places=3)
        edited_time = marker_t()
        page.click("#markerPopClose")
        page.evaluate('document.activeElement.blur()')       # global undo ignores focused form buttons
        page.keyboard.press("Control+z")                     # the popover session is one step
        self.assertEqual(marker_t(), original_time)
        page.keyboard.press("Control+Shift+z")
        self.assertEqual(marker_t(), edited_time)

    def test_layer_and_bus_volumes_are_dragged_and_muted_in_the_sidebar(self):
        page = self.page
        state = lambda expr: page.evaluate(f"async () => {{ const {{ S }} = await import('./store.js'); return {expr}; }}")
        def drag(control, dx):
            box = control.bounding_box()
            x, y = box["x"] + box["width"] / 2, box["y"] + box["height"] / 2
            page.mouse.move(x, y)
            page.mouse.down()
            page.mouse.move(x + dx, y, steps=5)
            page.mouse.up()
        self.new_audio_project()
        layer = page.locator("#lanes .lane-row .vol").first
        notes_bus = page.locator("#layersSection .side-header .vol")
        audio_bus = page.locator("#stemsSection .side-header .vol")
        expect(layer).to_have_text("100")
        drag(layer, -60)                                     # half a percent a pixel
        expect(layer).to_have_text("70")
        self.assertFalse(state("S.state.editLanes[0].muted"), "a drag is not a click")
        layer.click()
        self.assertTrue(state("S.state.editLanes[0].muted"))
        drag(audio_bus, -100)
        expect(audio_bus).to_have_text("50")
        notes_bus.click()
        expect(notes_bus).to_have_attribute("aria-pressed", "true")
        expect(layer).to_have_class(re.compile(r"\bdim\b"))   # silent by its bus
        # The mixer is the project's.
        page.keyboard.press("Control+s")
        expect(page.locator("#projDirtyDot")).to_be_hidden()
        self.home()
        page.locator("#recentList .lib-row").filter(has_text="E2E Audio").first.dblclick()
        self.loaded()
        expect(layer).to_have_text("70")
        expect(layer).to_have_attribute("aria-pressed", "true")
        expect(audio_bus).to_have_text("50")
        expect(notes_bus).to_have_attribute("aria-pressed", "true")

    def test_guitar_pro_import_in_another_tempo_gets_its_own_timing(self):
        page = self.page
        state = lambda expr: page.evaluate(f"async () => {{ const {{ S }} = await import('./store.js'); return {expr}; }}")
        own = lambda: state("S.state.editLanes.filter((l) => l.timing).length")   # layers on a timing of their own
        rows = page.locator("#lanes .lane-row")
        self.new_audio_project()   # its detected grid does not start at 0, the file's does
        page.dblclick("#stage", position={"x": 300, "y": 300})
        page.evaluate("""async () => {
            const { S } = await import("./store.js");
            S.state.sectionMarkers = [{ id: "song_verse", t: 1, type: "verse", name: "" }];
        }""")
        song_offset = float(page.input_value("#offset"))
        page.click("#fileMenuBtn")
        with page.expect_file_chooser() as chooser:
            page.click("#importGp")
        chooser.value.set_files(self.data / "song.gp5")
        page.click("#gpImportConfirm")
        expect(rows).to_have_count(2)
        self.loaded()
        self.assertEqual(own(), 1)
        # The imported layer is active: its grid and sections are on screen, not the song's.
        self.assertEqual(float(page.input_value("#offset")), 0)
        self.assertNotIn("song_verse", state("S.state.sectionMarkers.map((m) => m.id)"))
        # Back on Layer 1, the song's are.
        page.locator("#lanes .lane-row", has_text="Layer 1").click()
        self.assertAlmostEqual(float(page.input_value("#offset")), song_offset, places=3)
        self.assertIn("song_verse", state("S.state.sectionMarkers.map((m) => m.id)"))
        # It survives saving and reopening.
        page.keyboard.press("Control+s")
        expect(page.locator("#projDirtyDot")).to_be_hidden()   # the save has landed
        self.home()
        page.locator("#recentList .lib-row").filter(has_text="E2E Audio").first.dblclick()
        expect(rows).to_have_count(2)
        self.loaded()
        self.assertEqual(own(), 1)
        # Following the song again is two Layer settings switches, one undo step each.
        guitar = page.locator("#lanes .lane-row").filter(has_not_text="Layer 1").first
        guitar.click()
        guitar.hover()
        guitar.locator(".edit-btn").click()
        page.locator(".switch-row", has_text="Tempo").get_by_role("radio", name="Follows song").click()
        self.assertAlmostEqual(float(page.input_value("#offset")), song_offset, places=3)   # the song's tempo...
        self.assertNotIn("song_verse", state("S.state.sectionMarkers.map((m) => m.id)"))  # ...its own sections
        page.locator(".switch-row", has_text="Sections").get_by_role("radio", name="Follows song").click()
        page.click("#layerSave"); expect(page.locator("#layerSettingsBackdrop")).to_be_visible(); expect(page.locator("#layerSave")).to_be_hidden(); page.click("#settingsClose")
        expect(page.locator("#layerSettingsBackdrop")).to_be_hidden()
        self.assertEqual(own(), 0)
        self.assertAlmostEqual(float(page.input_value("#offset")), song_offset, places=3)
        page.keyboard.press("Control+z")
        page.keyboard.press("Control+z")
        self.assertEqual(own(), 1)
        self.assertEqual(float(page.input_value("#offset")), 0)

    def test_layer_settings_reach_the_layer_row_and_the_export_window(self):
        page = self.page
        self.open_guitar_pro_project()
        page.hover("#lanes .lane-row")                 # the edit button shows on hover
        page.click("#lanes .lane-row .edit-btn")
        page.select_option("#layerCapo", "2")
        page.select_option("#layerArrangement", "rhythm")
        speed = page.locator("#layerScrollSpeed")
        expect(speed).to_have_value("1.3")             # DLC Builder's default
        speed.fill("0.2"); speed.press("Tab")
        expect(speed).to_have_value("0.5")             # its fastest
        speed.fill("2"); speed.press("Tab")
        expect(speed).to_have_value("2.0")
        page.click("#layerSave"); expect(page.locator("#layerSettingsBackdrop")).to_be_visible(); expect(page.locator("#layerSave")).to_be_hidden(); page.click("#settingsClose")
        expect(page.locator("#layerSettingsBackdrop")).to_be_hidden()
        page.hover("#lanes .lane-row"); page.click("#lanes .lane-row .edit-btn")
        expect(speed).to_have_value("2.0")
        page.click("#settingsClose")
        expect(page.locator("#lanes")).to_contain_text("Rhythm")
        expect(page.locator("#lanes")).to_contain_text("Capo 2")
        self.file_menu("#menuExportRocksmith")
        row = page.locator(".rs-arr-row")
        expect(row.locator(".rs-arr-kind")).to_have_value("rhythm")
        expect(row.locator(".rs-arr-setup")).to_contain_text("Capo 2")
        page.click("#rsExportClose")

        # A second layer takes the next free arrangement, and cannot take the first one's.
        page.click("#addLane")
        expect(page.locator("#layerArrangement")).to_have_value("lead")
        expect(page.locator("#layerScrollSpeed")).to_have_value("1.3")
        expect(page.locator("#layerArrangement option[value=rhythm]")).to_have_js_property("disabled", True)
        expect(page.locator("#layerArrangement option[value=bass]")).to_have_js_property("disabled", True)   # not on a guitar neck
        expect(page.locator("#layerArrangement option[value=auto]")).to_have_count(0)
        page.select_option("#layerInstr", "bass")
        expect(page.locator("#layerArrangement")).to_have_value("bass")
        page.click("#layerSave")
        rows = page.locator("#lanes .lane-row")
        expect(rows).to_have_count(2)
        expect(rows.nth(0)).to_contain_text("Rhythm")
        expect(rows.nth(1)).to_contain_text("Bass")

    def test_tuning_string_rows_edit_pitch_and_preserve_order(self):
        page = self.page
        page.click('#welcomeSettingsBtn')
        page.click('[data-settings-pane=tunings]')
        page.click('#tuningNewBtn')
        rows = page.locator('.tuning-string-row')
        expect(rows).to_have_count(6)
        # One column per string, the lowest on the left.
        self.assertEqual(rows.locator('.tuning-pitch').all_text_contents(), ['E2', 'A2', 'D3', 'G3', 'B3', 'E4'])
        self.assertEqual(rows.evaluate_all('els => els.map(el => el.dataset.string)'), ['6', '5', '4', '3', '2', '1'])
        low = page.locator('.tuning-string-row[data-string="6"]')
        high = page.locator('.tuning-string-row[data-string="1"]')
        picker = page.locator('#tuningPitch6')
        low.locator('.tuning-string-down').click()
        expect(low.locator('.tuning-pitch')).to_have_text('D#2')
        expect(low.locator('.tuning-string-down')).to_be_focused()
        low.locator('.tuning-pitch').click()
        picker.locator('.tuning-note').select_option('2')
        picker.locator('.tuning-octave').select_option('1')
        expect(low.locator('.tuning-pitch')).to_have_text('D1')
        expect(picker.locator('.tuning-octave')).to_be_focused()
        page.keyboard.press('Escape')
        expect(picker).to_be_hidden()
        expect(low.locator('.tuning-pitch')).to_be_focused()
        expect(page.locator('#settingsModal')).to_be_visible()
        expect(high.locator('.tuning-pitch')).to_have_text('E4')
        page.fill('.tuning-name', 'String row tuning')
        page.click('#settingsApply')
        page.click('#settingsModalClose')
        page.reload()
        page.click('#welcomeSettingsBtn')
        page.click('[data-settings-pane=tunings]')
        page.locator('.tuning-item', has_text='String row tuning').click()
        expect(low.locator('.tuning-pitch')).to_have_text('D1')
        expect(high.locator('.tuning-pitch')).to_have_text('E4')
        page.click('.tuning-counts [data-value="8"]')
        expect(rows).to_have_count(8)
        self.assertEqual(rows.locator('.tuning-pitch').all_text_contents(), ['F#1', 'B1', 'E2', 'A2', 'D3', 'G3', 'B3', 'E4'])
        shots = Path(__file__).resolve().parents[1] / 'design-shots'
        shots.mkdir(exist_ok=True)
        page.locator('#settingsModal').screenshot(path=str(shots / 'tuning-string-rows-dark.png'))
        page.click('[data-settings-pane=general]')
        page.locator('.preview-choice:has(input[value=light])').click()
        page.click('[data-settings-pane=tunings]')
        page.locator('#settingsModal').screenshot(path=str(shots / 'tuning-string-rows-light.png'))
        self.assertTrue(rows.evaluate_all('els => els.every(el => el.getBoundingClientRect().right <= document.querySelector("#tuningEditor").getBoundingClientRect().right)'))
        rows.first.locator('.tuning-pitch').click()
        page.locator('#settingsModal').screenshot(path=str(shots / 'tuning-string-pitch-picker.png'))
        page.keyboard.press('Escape')
        # Smaller windows keep the list and editor independently scrollable.
        page.set_viewport_size({'width': 900, 'height': 720})
        rows.last.locator('.tuning-pitch').scroll_into_view_if_needed()
        expect(rows.last.locator('.tuning-pitch')).to_be_in_viewport()
        page.locator('#tuningEditor .tuning-whole-btn').first.scroll_into_view_if_needed()
        expect(page.locator('#tuningEditor .tuning-whole-btn').first).to_be_in_viewport()

    def test_settings_height_changes_ease_and_respect_reduced_motion(self):
        page = self.page
        page.emulate_media(reduced_motion='no-preference')
        page.click('#welcomeSettingsBtn')
        def sample(pane):
            return page.evaluate('''async pane => {
                const modal = document.querySelector('#settingsModal');
                const initial = modal.getBoundingClientRect().height;
                document.querySelector(`[data-settings-pane="${pane}"]`).click();
                const heights = [], started = performance.now();
                await new Promise(resolve => {
                    const frame = now => {
                        heights.push(modal.getBoundingClientRect().height);
                        if (now - started < 350) requestAnimationFrame(frame); else resolve();
                    };
                    requestAnimationFrame(frame);
                });
                return {initial, heights, end: modal.getBoundingClientRect().height};
            }''', pane)
        # The window opens on General, one of the tall pages; each page has its own height.
        shrunk = sample('tunings')
        self.assertLess(shrunk['end'], shrunk['initial'])
        self.assertTrue(any(shrunk['end'] + 1 < h < shrunk['initial'] - 1 for h in shrunk['heights']))
        grown = sample('general')
        self.assertAlmostEqual(grown['end'], shrunk['initial'], delta=1)
        self.assertTrue(any(grown['initial'] + 1 < h < grown['end'] - 1 for h in grown['heights']))
        page.emulate_media(reduced_motion='reduce')
        self.open_tone_presets()
        page.wait_for_function('document.querySelector("#settingsModal").getBoundingClientRect().height >= 799')
        self.assertEqual(page.locator('#settingsModal').evaluate('el => getComputedStyle(el).transitionDuration'), '0.001s')

    def test_tuning_string_order_preference(self):
        page = self.page
        page.click('#welcomeSettingsBtn')
        modal = page.locator('#settingsModal')
        original_size = modal.bounding_box()
        page.click('[data-settings-pane=tunings]')
        self.assertEqual(modal.bounding_box()['width'], original_size['width'])
        expect(page.locator('#settingsApply')).to_be_hidden()
        page.click('#tuningNewBtn')
        order = page.locator('.tuning-order')
        expect(order.locator('[data-value="low-left"]')).to_have_attribute('aria-checked', 'true')
        rows = page.locator('.tuning-string-row')
        expect(rows.first.locator('.tuning-pitch')).to_have_text('E2')
        apply_shown = page.locator('#settingsApply').is_visible()
        order.locator('[data-value="high-left"]').click()
        self.assertEqual(page.locator('#settingsApply').is_visible(), apply_shown, 'the string order is not a setting to apply')
        expect(rows.first.locator('.tuning-pitch')).to_have_text('E4')
        expect(rows.last.locator('.tuning-pitch')).to_have_text('E2')
        page.reload()
        page.click('#welcomeSettingsBtn')
        page.click('[data-settings-pane=tunings]')
        page.click('#tuningNewBtn')
        expect(page.locator('.tuning-order [data-value="high-left"]')).to_have_attribute('aria-checked', 'true')
        expect(rows.first.locator('.tuning-pitch')).to_have_text('E4')
        low = page.locator('.tuning-string-row[data-string="6"]')
        low.locator('.tuning-string-up').click()
        expect(rows.last.locator('.tuning-pitch')).to_have_text('F2')
        page.locator('.tuning-order [data-value="low-left"]').click()
        expect(rows.first.locator('.tuning-pitch')).to_have_text('F2')
        expect(rows.last.locator('.tuning-pitch')).to_have_text('E4')
        expect(page.locator('.tuning-item[aria-selected=true] .tuning-item-notes')).to_have_text('F A D G B E')

    def test_tuning_builtin_string_changes_can_be_reset(self):
        page = self.page
        page.click('#welcomeSettingsBtn')
        page.click('[data-settings-pane=tunings]')
        page.get_by_role('option', name='E Standard E A D G B E', exact=True).click()
        low = page.locator('.tuning-string-row[data-string="6"]')
        low.locator('.tuning-string-down').click()
        expect(low.locator('.tuning-pitch')).to_have_text('D#2')
        expect(page.locator('#tuningEditor').get_by_role('button', name='Save as my tuning')).to_be_enabled()
        page.locator('#tuningEditor .tuning-reset').click()
        expect(low.locator('.tuning-pitch')).to_have_text('E2')
        expect(page.locator('#tuningEditor').get_by_role('button', name='Save as my tuning')).to_be_disabled()
        expect(page.locator('#settingsApply')).to_be_hidden()

    def test_tuning_string_pitch_limits_disable_steps(self):
        page = self.page
        page.click('#welcomeSettingsBtn')
        page.click('[data-settings-pane=tunings]')
        page.click('#tuningNewBtn')
        row = page.locator('.tuning-string-row[data-string="6"]')
        picker = page.locator('#tuningPitch6')
        row.locator('.tuning-pitch').click()
        picker.locator('.tuning-note').select_option('0')
        picker.locator('.tuning-octave').select_option('0')
        expect(row.locator('.tuning-pitch')).to_have_text('C0')
        expect(row.locator('.tuning-string-down')).to_be_disabled()
        expect(page.locator('.tuning-whole-btn').first).to_be_disabled()
        picker.locator('.tuning-octave').select_option('6')
        picker.locator('.tuning-note').select_option('4')
        expect(row.locator('.tuning-pitch')).to_have_text('E6')
        expect(row.locator('.tuning-string-up')).to_be_disabled()
        expect(picker.locator('.tuning-note option[value="5"]')).to_have_attribute('disabled', '')
        expect(page.locator('.tuning-whole-btn').last).to_be_disabled()
        row.locator('.tuning-pitch').click()
        row.locator('.tuning-string-down').click()
        expect(row.locator('.tuning-pitch')).to_have_text('D#6')
        expect(row.locator('.tuning-string-up')).to_be_enabled()
        row.locator('.tuning-pitch').click()
        picker.locator('.tuning-octave').select_option('5')
        picker.locator('.tuning-note').select_option('11')
        expect(row.locator('.tuning-pitch')).to_have_text('B5')
        expect(picker.locator('.tuning-octave option[value="6"]')).to_have_attribute('disabled', '')

    def test_tunings_are_their_strings_and_outlive_the_window(self):
        page = self.page
        self.open_guitar_pro_project()
        # The file's E A D G B E is E Standard, not a nameless tuning.
        expect(page.locator("#lanes .lane-row").first).to_contain_text("E Standard")
        self.open_settings("tunings")
        page.click("#tuningNewBtn")                       # E Standard's strings: not yet a tuning of its own
        expect(page.locator("#tuningEditor .status-line")).to_contain_text("Standard")
        page.click("#tuningEditor .tuning-whole-btn >> nth=0")   # down a semitone: still D# Standard's
        page.click("#tuningEditor .tuning-whole-btn >> nth=0")   # D Standard's
        page.click("#tuningEditor .tuning-whole-btn >> nth=0")   # C#
        page.click("#tuningEditor .tuning-whole-btn >> nth=0")   # C
        page.click("#tuningEditor .tuning-whole-btn >> nth=0")   # B Standard: no built-in has it
        expect(page.locator("#tuningEditor .status-line")).to_have_count(0)
        page.fill("#tuningEditor .tuning-name", "My tuning")
        expect(page.locator("#tuningEditor").get_by_role("button", name="Duplicate")).to_have_count(0)
        # A built-in's strings, unchanged, are that built-in: Save is refused.
        page.locator(".tuning-item", has_text="Drop D").first.click()
        expect(page.locator("#tuningEditor").get_by_role("button", name="Save")).to_be_disabled()
        self.apply_settings_and_close()
        expect(page.locator("#settingsModalBackdrop")).to_be_hidden()
        # A new window keeps it: it is the server's, not the window's.
        page.reload()
        page.click("#welcomeSettingsBtn")
        page.click("[data-settings-pane=tunings]")
        expect(page.locator(".tuning-item", has_text="My tuning")).to_have_count(1)

    def test_project_pitch_target_shifts_the_audio_only_when_asked(self):
        # The pitch section (d260a9c): the detected pitch, a target, and an opt-in
        # audio shift that Apply carries out; the target alone changes nothing.
        self.new_audio_project()
        page = self.page
        reference = page.evaluate("""async () => {
            const {S} = await import('/store.js');
            const reference = 1200*Math.log2(441/440);
            await (await import('/project.js')).setTuning({reference, shift:0});
            S.state.tuning.estimate = reference;
            return S.state.tuning.reference;   // as stored: rounded to a tenth of a cent
        }""")
        self.file_menu('#menuProjectSettings')
        expect(page.locator('#projPitchDetected')).to_have_text('441 Hz')
        expect(page.locator('#projPitchTarget')).to_have_value('441')
        expect(page.locator('#projPitchShiftAudio')).not_to_be_checked()
        expect(page.locator('#projPitchApply')).to_be_hidden()
        page.fill('#projPitchTarget', '440')
        expect(page.locator('#projPitchApply')).to_be_hidden()   # no audio shift asked for
        page.locator('#projTuning').get_by_role('radio', name='Shift to target').click()
        expect(page.locator('#projPitchApply')).to_be_visible()
        with page.expect_request(re.compile(r'/tuning$')) as request:
            page.click('#projPitchApply')
        sent = request.value.post_data_json
        self.assertAlmostEqual(sent['reference'], reference, places=6)
        self.assertAlmostEqual(sent['shift'], -reference, places=6)   # 441 Hz down to 440
        expect(page.locator('#projPitchStatus')).to_have_text('Pitch shift applied', timeout=60000)
        expect(page.locator('#projPitchTarget')).to_have_value('440')
        expect(page.locator('#projPitchShiftAudio')).to_be_checked()
        expect(page.locator('#projPitchApply')).to_be_hidden()
        # Unticking the shift and applying gives the recording back unchanged.
        page.locator('#projTuning').get_by_role('radio', name=re.compile('Keep as recorded')).click()
        with page.expect_request(re.compile(r'/tuning$')) as request:
            page.click('#projPitchApply')
        self.assertEqual(request.value.post_data_json['shift'], 0)
        expect(page.locator('#projPitchStatus')).to_have_text('Pitch shift applied', timeout=60000)
        self.assertEqual(page.evaluate("async () => (await import('/store.js')).S.state.tuning.shift"), 0)

    def test_project_pitch_without_audio_is_disabled(self):
        self.open_reference_project()
        self.file_menu('#menuProjectSettings')
        for control in ['projPitchTarget', 'projPitchShiftAudio']:
            expect(self.page.locator(f'#{control}')).to_be_disabled()
        expect(self.page.locator('#projPitchApply')).to_be_hidden()
        expect(self.page.locator('#projPitchDetected')).to_have_text('Not detected')

    def test_open_project_shows_the_project_under_the_pointer_beside_the_list(self):
        page = self.page
        self.open_guitar_pro_project()
        self.file_menu("#openProjMenu")
        row = page.locator("#openProjList .recent-item").first
        row.hover()
        preview = page.locator("#openProjPreview")
        expect(preview).to_contain_text("Layers")
        expect(preview).to_contain_text("Lead")   # its Rocksmith arrangement
        row.click()
        expect(page.locator("#openProjOpen")).to_be_enabled()
        expect(preview).to_contain_text("8")   # the layer's note count

    def test_layer_sections_fold_to_their_header_and_back(self):
        page = self.page
        self.open_guitar_pro_project()
        section = page.locator("#layersSection")
        full = section.bounding_box()["height"]
        page.locator('.side-label[data-sec="layers"]').click()
        expect(section).to_have_class(re.compile("collapsed"))
        page.wait_for_function("document.getElementById('layersSection').getAnimations().length === 0")
        self.assertLess(section.bounding_box()["height"], 60)
        page.locator('.side-label[data-sec="layers"]').click()
        page.wait_for_function("document.getElementById('layersSection').getAnimations().length === 0")
        self.assertAlmostEqual(section.bounding_box()["height"], full, delta=2)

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
        with page.expect_file_chooser() as chooser:
            page.click("#welcomeOpen")
        chooser.value.set_files(chart)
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

    @unittest.skip("the walkthrough is switched off on the welcome screen (f5b8afe)")
    def test_walkthrough_runs_from_first_card_to_last(self):
        page = self.page
        page.click("#welcomeTour")
        card = page.locator(".tour-card")
        # A cold process may still be compiling the audio-analysis kernels.
        expect(card).to_be_visible(timeout=120000)
        expect(card.locator('.tour-body')).to_be_visible()
        expect(card.locator('textarea')).to_have_count(0)
        head = card.locator(".tour-head")
        # The demo song starts on its real grid, at detection's 1/32.
        expect(page.locator("#bpm")).to_have_value("120")
        expect(page.locator("#offset")).to_have_value("0.35")
        expect(page.locator("#subdiv")).to_have_value("8")
        seen = []
        while not card.locator(".tour-home").is_visible():
            expect(card.locator('.tour-body')).to_be_visible()
            self.assertTrue(page.evaluate('''async () => {
                const {S} = await import('/store.js');
                const marker = S.state.editLanes.flatMap(lane => lane.toneMarkers || []).find(marker => marker.id === 'tour_tone_middle');
                return !marker || marker.tone === 'sound_base_clean' && !marker.toneData;
            }'''))
            self.assertLess(len(seen), 400, "the walkthrough does not end")
            seen.append(head.inner_text())
            card.locator(".tour-next").click()          # "Next", or "Skip" on a card that waits for a task
            expect(head).not_to_have_text(seen[-1])
        self.assertGreater(len(seen), 20, seen)
        self.assertIn("Introduction", seen[0])
        self.assertNotIn("Introduction", seen[1])   # the chapter is just the welcome card
        self.assertIn("Overview", seen[1])

if __name__ == "__main__":
    unittest.main()
