import copy
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from starlette.datastructures import UploadFile

from rs_studio import pipeline, server


class ReplacedFullSongTests(unittest.TestCase):
    """Replacing the full song must make it the separation source (it kept the old one)."""

    def test_replace_portable_source_keeps_regenerated_playback(self):
        with tempfile.TemporaryDirectory() as tmp:
            job_dir = Path(tmp)
            playback = job_dir / "playback_mix.opus"
            playback.write_bytes(b"old playback")
            m = {"inputRel": playback.name, "stems": [
                {"id": "mix", "name": "Full song", "audio_rel": playback.name, "spectrogram": {}}]}

            def ingest(source, folder, *args, **kwargs):
                (folder / playback.name).write_bytes(b"new playback")
                return pipeline.StemView("mix", "Full song", folder / playback.name, {"duration": 2.0})

            with patch.object(server, "_read_manifest", return_value=m), \
                 patch.object(server, "_write_manifest"), \
                 patch.object(server, "_job_dir", return_value=job_dir), \
                 patch.object(server, "_cache_busted", return_value=({}, "u")), \
                 patch.object(server.pipeline, "ingest_stem", side_effect=ingest):
                server.api_stem_replace("j", "mix", UploadFile(io.BytesIO(b"new source"), filename="song.wav"))

            self.assertEqual(playback.read_bytes(), b"new playback")
            self.assertEqual(m["inputRel"], "upload_mix.wav")
            self.assertEqual(server._project_input(job_dir, m).read_bytes(), b"new source")

    def test_replace_full_song_drops_the_old_recordings_tuning(self):
        with tempfile.TemporaryDirectory() as tmp:
            job_dir = Path(tmp)
            m = {"tuning": {"estimate": 30.0, "reference": 30.0, "shift": 32.0},
                 "stems": [{"id": "mix", "name": "Full song", "audio_rel": "playback_mix.opus", "spectrogram": {}}]}
            def view(source, folder, *args, **kwargs):
                return pipeline.StemView("mix", "Full song", folder / "playback_mix.opus", {"duration": 2.0})

            with patch.object(server, "_read_manifest", return_value=m), \
                 patch.object(server, "_write_manifest"), \
                 patch.object(server, "_job_dir", return_value=job_dir), \
                 patch.object(server, "_cache_busted", return_value=({}, "u")), \
                 patch.object(server.pipeline, "estimate_tuning", return_value=1.5), \
                 patch.object(server.pipeline, "ingest_stem", side_effect=view):
                server.api_stem_replace("j", "mix", UploadFile(io.BytesIO(b"new"), filename="song.wav"))
            self.assertEqual(m["tuning"], {"estimate": 1.5, "reference": 0.0, "shift": 0.0})

    def test_a_failed_separation_from_a_file_leaves_the_layer_alone(self):
        with tempfile.TemporaryDirectory() as tmp:
            job_dir = Path(tmp)
            (job_dir / "upload_bass.wav").write_bytes(b"old layer")
            stem = {"id": "bass", "name": "Bass", "audio_rel": "playback_bass.opus", "spectrogram": {}}
            m = {"stems": [{"id": "mix", "name": "Full song"}, stem]}
            before = dict(stem)
            with patch.object(server, "_read_manifest", return_value=m), \
                 patch.object(server, "_write_manifest") as write, \
                 patch.object(server, "_job_dir", return_value=job_dir), \
                 patch.object(server.pipeline, "list_separators", return_value=[{"id": "roformer"}]), \
                 patch.object(server.processing, "run",
                              side_effect=server.processing.OperationCancelled()):
                server.api_stem_source("j", "bass", UploadFile(io.BytesIO(b"mix"), filename="mix.flac"))
                resp = server.api_stem_recreate("j", "bass", {"backend": "roformer", "part": "bass", "source": "file"})
            self.assertEqual(resp.status_code, 409)
            self.assertEqual((stem, [p.name for p in job_dir.iterdir()]), (before, ["upload_bass.wav"]))
            self.assertEqual((job_dir / "upload_bass.wav").read_bytes(), b"old layer")
            write.assert_not_called()

    def test_separating_from_a_file_publishes_through_the_staging_folder(self):
        with tempfile.TemporaryDirectory() as tmp:
            job_dir = Path(tmp)
            old = job_dir / "upload_bass.mp3"
            old.write_bytes(b"old layer")
            os.utime(old, (1, 1))
            stem = {"id": "bass", "name": "Bass", "audio_rel": "playback_bass.opus", "spectrogram": {}}
            m = {"stems": [{"id": "mix", "name": "Full song"}, stem]}

            def separator(_name, source, out, parts):
                (out / "bass.wav").write_bytes(b"from " + source.read_bytes())
                return {"bass": out / "bass.wav"}, None

            def run(_id, function, *args, output_dir):
                # As processing.run does it, without the child process.
                with tempfile.TemporaryDirectory(dir=output_dir) as staging:
                    result = function(*args, work_dir=Path(staging))
                    self.assertEqual(old.read_bytes(), b"old layer", "nothing changes before publishing")
                    return server.processing._publish(result, Path(staging), output_dir)

            with patch.object(server, "_read_manifest", return_value=m), \
                 patch.object(server, "_write_manifest"), \
                 patch.object(server, "_job_dir", return_value=job_dir), \
                 patch.object(server, "_cache_busted", return_value=({}, "u")), \
                 patch.object(server.pipeline, "list_separators", return_value=[{"id": "roformer"}]), \
                 patch.object(server.processing, "run", side_effect=run), \
                 patch.object(server.pipeline, "_run_separator", side_effect=separator), \
                 patch.object(server.pipeline, "_to_playback", return_value=False), \
                 patch.object(server.pipeline, "compute_spectrogram", return_value={"duration": 1.0}):
                server.api_stem_source("j", "bass", UploadFile(io.BytesIO(b"mix"), filename="mix.flac"))
                server.api_stem_recreate("j", "bass", {"backend": "roformer", "part": "bass", "source": "file"})

            self.assertEqual(sorted(p.name for p in job_dir.iterdir()), ["upload_bass.wav"])
            self.assertEqual((job_dir / "upload_bass.wav").read_bytes(), b"from mix")
            self.assertEqual(stem["audio_rel"], "upload_bass.wav")

    def test_a_replacement_that_cannot_be_read_changes_nothing(self):
        for name in ("broken.wav", "broken.mp3"):
            with self.subTest(name), tempfile.TemporaryDirectory() as tmp:
                job_dir = Path(tmp)
                (job_dir / "upload_mix.wav").write_bytes(b"the source")
                (job_dir / "playback_mix.opus").write_bytes(b"old playback")
                m = {"inputRel": "upload_mix.wav", "stems": [
                    {"id": "mix", "name": "Full song", "audio_rel": "playback_mix.opus", "spectrogram": {}}]}

                def ingest(source, folder, *args, **kwargs):
                    (folder / "playback_mix.opus").write_bytes(b"half done")
                    raise ValueError("not audio")

                with patch.object(server, "_read_manifest", return_value=m), \
                     patch.object(server, "_write_manifest") as write, \
                     patch.object(server, "_job_dir", return_value=job_dir), \
                     patch.object(server.pipeline, "ingest_stem", side_effect=ingest), \
                     self.assertRaises(server.HTTPException):
                    server.api_stem_replace("j", "mix", UploadFile(io.BytesIO(b"junk"), filename=name))
                self.assertEqual({p.name: p.read_bytes() for p in job_dir.iterdir()},
                                 {"upload_mix.wav": b"the source", "playback_mix.opus": b"old playback"})
                write.assert_not_called()

    def test_what_is_saved_during_a_separation_stays(self):
        with tempfile.TemporaryDirectory() as tmp:
            job_dir = Path(tmp)
            stored = {"editLanes": ["before"], "stems": [
                {"id": "mix", "name": "Full song"},
                {"id": "bass", "name": "Bass", "audio_rel": "playback_bass.opus", "spectrogram": {}}]}

            def run(_id, function, *args, output_dir=None):
                stored["editLanes"] = ["saved while separating"]
                return pipeline.StemView("bass", "Bass", job_dir / "playback_bass.opus", {"duration": 1.0}), None

            def write(_job, manifest, **_):
                stored.clear()
                stored.update(copy.deepcopy(manifest))

            with patch.object(server, "_read_manifest", side_effect=lambda _job: copy.deepcopy(stored)), \
                 patch.object(server, "_write_manifest", side_effect=write), \
                 patch.object(server, "_job_dir", return_value=job_dir), \
                 patch.object(server, "_cache_busted", return_value=({}, "u")), \
                 patch.object(server, "_project_input", return_value=job_dir / "song.wav"), \
                 patch.object(server.pipeline, "list_separators", return_value=[{"id": "roformer"}]), \
                 patch.object(server.processing, "run", side_effect=run):
                server.api_stem_recreate("j", "bass", {"backend": "roformer", "part": "bass"})
            self.assertEqual(stored["editLanes"], ["saved while separating"])
            self.assertEqual(stored["stems"][1]["separation"]["part"], "bass")

    def test_replace_full_song_then_separate_uses_new_file_and_records_settings(self):
        with tempfile.TemporaryDirectory() as tmp:
            job_dir = Path(tmp)
            (job_dir / "input.mp3").write_bytes(b"old song")
            stale = job_dir / "stems" / "roformer" / "vocals.wav"
            stale.parent.mkdir(parents=True)
            stale.write_bytes(b"old vocals")
            m = {"job": "j", "inputRel": "input.mp3", "filename": "old.mp3", "stems": [
                {"id": "mix", "name": "Full song", "audio_rel": "playback_mix.opus", "spectrogram": {}},
                {"id": "bass", "name": "Bass", "audio_rel": "playback_bass.opus", "spectrogram": {}},
            ]}
            saved = {}

            def view(stem_id, folder=job_dir):
                (folder / f"playback_{stem_id}.opus").write_bytes(b"x")
                return pipeline.StemView(stem_id, stem_id, folder / f"playback_{stem_id}.opus", {"duration": 1.0})

            seen = {}

            def add_stem(jd, source, backend, part, out_id):
                seen["source"] = source.name
                seen["cached"] = pipeline._separated_wav(jd, backend, source, part)
                return view(out_id), None

            with patch.object(server, "_read_manifest", side_effect=lambda job: m), \
                 patch.object(server, "_write_manifest", side_effect=lambda job, mm: saved.update(mm)), \
                 patch.object(server, "_job_dir", return_value=job_dir), \
                 patch.object(server, "_cache_busted", return_value=({}, "u")), \
                 patch.object(server.pipeline, "ingest_stem", side_effect=lambda src, jd, sid, name: view(sid, jd)), \
                 patch.object(server.pipeline, "list_separators", return_value=[{"id": "roformer"}]), \
                 patch.object(server.processing, "run", side_effect=lambda _id, fn, *a, output_dir=None: fn(*a)), \
                 patch.object(server.pipeline, "add_stem", side_effect=add_stem):
                server.api_stem_replace("j", "mix", UploadFile(io.BytesIO(b"instrumental"), filename="inst.wav"))
                resp = server.api_stem_recreate("j", "bass", {"backend": "roformer", "part": "vocals"})

            self.assertEqual(seen["source"], "upload_mix.wav")
            self.assertIsNone(seen["cached"])            # old song's vocals are gone
            self.assertFalse((job_dir / "input.mp3").exists())
            self.assertEqual(saved["stems"][1]["separation"], {"backend": "roformer", "part": "vocals", "source": "song"})
            self.assertEqual(json.loads(resp.body)["stem"]["separation"]["part"], "vocals")


if __name__ == "__main__":
    unittest.main()
