import json
from pathlib import Path
import tempfile
import unittest

from rs_studio.rocksmith.tones import gear_catalog, tone_catalog
from rs_studio.sound_presets import decode_presets, read_preset_folder, portable_tone_lanes, MAX_PRESET_BYTES


def sample_tone() -> dict:
    """An amplifier and a cabinet at their default settings."""
    def device(kind: str) -> dict:
        gear = next(gear for gear in gear_catalog().values() if gear["Type"] == kind)
        return {"Key": gear["Key"], "Type": kind, "KnobValues": {knob["Key"]: knob["DefaultValue"] for knob in gear.get("Knobs", [])}}
    return {"GearList": {"Amp": device("Amps"), "Cabinet": device("Cabinets")}, "Name": "Sample", "Volume": "-20",
            "ToneDescriptors": [tone_catalog()["Descriptors"][0]["UIName"]]}


class SoundPresetFilesTests(unittest.TestCase):
    def test_portable_definitions_do_not_change_saved_references(self):
        tone = sample_tone()
        lanes = [{'toneMarkers': [{'id': 'a', 't': 0, 'tone': 'sound_reference'}]}]
        portable = portable_tone_lanes(lanes, {'sound_reference': tone})
        self.assertNotIn('toneData', lanes[0]['toneMarkers'][0])
        self.assertEqual(portable[0]['toneMarkers'][0]['toneData']['Name'], tone['Name'])

    def test_libraries_and_arrays_validate_atomically(self):
        tone = sample_tone()
        for data in ([tone, tone], {"format": "rs-studio.sound-presets", "version": 1, "presets": [tone, tone]}):
            self.assertEqual(len(decode_presets(json.dumps(data).encode())), 2)
        for data in ([tone, {}], [], {"format": "rs-studio.sound-presets", "version": 9, "presets": [tone]}):
            with self.assertRaises(ValueError):
                decode_presets(json.dumps(data).encode())
        with self.assertRaisesRegex(ValueError, "1 MiB"):
            decode_presets(b" " * (MAX_PRESET_BYTES + 1))

    def test_folder_reads_only_the_users_files_and_reports_broken_ones(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory) / "sounds"
            self.assertEqual(read_preset_folder(folder)["presets"], [], "nothing is seeded")
            (folder / "library.json").write_text(json.dumps([sample_tone(), sample_tone()]), encoding="utf-8")
            (folder / "broken.json").write_text("not json", encoding="utf-8")
            (folder / "not-a-tone.psarc").write_bytes(b"not read")
            result = read_preset_folder(folder)
            self.assertEqual([p["id"] for p in result["presets"]], ["file:library.json:1", "file:library.json:2"])
            self.assertEqual([e["file"] for e in result["errors"]], ["broken.json"])


if __name__ == "__main__":
    unittest.main()
