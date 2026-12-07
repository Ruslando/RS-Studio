import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path, PureWindowsPath

from rs_studio import official_tones
from tests.test_sound_preset_files import sample_tone

SCHEMA = """CREATE TABLE Tones (Id INTEGER NOT NULL UNIQUE PRIMARY KEY AUTOINCREMENT, Artist VARCHAR(100) NOT NULL,
    ArtistSort VARCHAR(100) NOT NULL, Title VARCHAR(100) NOT NULL, TitleSort VARCHAR(100) NOT NULL, Name VARCHAR(100) NOT NULL,
    BassTone BOOLEAN NOT NULL, Description VARCHAR(100) NOT NULL, Definition VARCHAR(8000) NOT NULL)"""


def make_db(path: Path) -> None:
    drifted = sample_tone()   # the game's data can carry a knob the catalogue lacks, or leave one out
    drifted["GearList"]["Amp"]["KnobValues"]["Amp_Gone"] = 1
    drifted["GearList"]["Amp"]["KnobValues"].popitem()
    broken = sample_tone()
    broken["GearList"]["Amp"]["Key"] = "Amp_DoesNotExist"
    rows = [("Free", "All Right Now", "FreeAllR_drive", 0, "Overdrive|Lead", sample_tone()),
            ("Free", "All Right Now", "FreeAllR_bass", 1, "Bass", sample_tone()),
            ("Muse", "Time Is Running Out", "MuseTime_bass", 1, "Bass", sample_tone()),
            ("Muse", "Muscle Museum", "MuseTime_bass", 1, "Bass|Fuzz", sample_tone()),   # a key two songs share
            ("The Kinks", "50% Off", "Kinks_drifted", 0, "Clean", drifted),
            ("Nobody", "Unknown Gear", "Nobody_broken", 0, "Clean", broken)]
    with closing(sqlite3.connect(path)) as db:
        db.execute(SCHEMA)
        for artist, title, key, bass, tags, tone in rows:
            db.execute("INSERT INTO Tones (Artist, ArtistSort, Title, TitleSort, Name, BassTone, Description, Definition) VALUES (?,?,?,?,?,?,?,?)",
                       (artist, artist, title, title, key, bass, tags, json.dumps(tone)))
        db.commit()
    official_tones._unusable.cache_clear()


class OfficialTonesTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.db = Path(self.directory.name) / "official.db"
        make_db(self.db)

    def keys(self, **query):
        return [tone["key"] for tone in official_tones.search(self.db, **query)["tones"]]

    def test_search_matches_artist_title_key_and_tags(self):
        self.assertEqual(self.keys(query="free"), ["FreeAllR_bass", "FreeAllR_drive"])
        self.assertEqual(self.keys(query="all right lead"), ["FreeAllR_drive"], "every word must match")
        self.assertEqual(self.keys(query="overdrive"), ["FreeAllR_drive"], "tags are searched")
        self.assertEqual(self.keys(query="50%"), ["Kinks_drifted"], "wildcards are literal")
        self.assertEqual(self.keys(tag="Bass"), ["FreeAllR_bass", "MuseTime_bass"])
        self.assertEqual(self.keys(tag="Overdrive|Lead"), ["FreeAllR_drive"])
        self.assertEqual(self.keys(tag="Overdrive|Bass"), [], "a tone has to carry every tag")
        self.assertEqual(self.keys(instrument="guitar", query="free"), ["FreeAllR_drive"])

    def test_a_key_is_one_tone_and_unusable_tones_are_not_offered(self):
        result = official_tones.search(self.db)
        self.assertEqual(result["total"], 4)
        self.assertEqual(next(t for t in result["tones"] if t["key"] == "MuseTime_bass")["title"], "Time Is Running Out")
        self.assertNotIn("Nobody_broken", self.keys())
        self.assertEqual(result["tags"], ["Bass", "Clean", "Lead", "Overdrive"])

    def test_tones_are_named_and_fitted_to_the_catalogue(self):
        tone = official_tones.lookup(self.db, ["Kinks_drifted"])[0]["tone"]
        self.assertEqual(tone["Name"], "50% Off (Clean)")
        self.assertNotIn("Amp_Gone", tone["GearList"]["Amp"]["KnobValues"])
        self.assertEqual(set(tone["GearList"]["Amp"]["KnobValues"]), set(sample_tone()["GearList"]["Amp"]["KnobValues"]))
        self.assertEqual(official_tones.lookup(self.db, ["Nobody_broken", "nope"]), [])

    def test_a_database_on_a_network_share_gets_a_uri_sqlite_takes(self):
        self.assertEqual(official_tones._database_uri(PureWindowsPath(r"\\server\share\official.db")),
                         "file:////server/share/official.db")
        self.assertEqual(official_tones._database_uri(PureWindowsPath(r"C:\data\official.db")), "file:///C:/data/official.db")

    def test_download_replaces_the_database_only_with_a_working_one(self):
        target = Path(self.directory.name) / "data" / "official.db"
        official_tones.download(target, self.db.as_uri())
        self.assertEqual(official_tones.search(target)["total"], 4)
        junk = Path(self.directory.name) / "junk.db"
        junk.write_bytes(b"not a database")
        with self.assertRaises(sqlite3.DatabaseError):
            official_tones.download(target, junk.as_uri())
        self.assertEqual(official_tones.search(target)["total"], 4, "the old file stays")
        self.assertEqual([p.name for p in target.parent.iterdir()], ["official.db"], "no partial file is left")


if __name__ == "__main__":
    unittest.main()
