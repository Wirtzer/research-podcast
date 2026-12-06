from array import array
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import wave

from test_cast_render import FAKE_RENDERER, FFMPEG, ROOT
import turn_cache


def make_manifest(path, *assets):
    path.write_text(json.dumps({"files": {
        str(asset): hashlib.sha256(asset.read_bytes()).hexdigest()
        for asset in (Path(sys.executable), *assets)
    }}), encoding="utf-8")


def write_wave(path, amplitude=4000, sample_rate=24000):
    with wave.open(str(path), "wb") as target:
        target.setparams((1, 2, sample_rate, 0, "NONE", "not compressed"))
        target.writeframes(array("h", [amplitude, -amplitude] * 3000).tobytes())


class RuntimeFingerprintTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.manifest = self.root / "voice-runtime.json"
        self.worker = self.root / "worker.py"
        self.worker.write_bytes(b"voice worker v1")
        self.weights = self.root / "model"
        self.weights.write_bytes(b"weights v1")
        self.command = [sys.executable, str(self.worker)]
        make_manifest(self.manifest, self.worker, self.weights)

    def fingerprint(self, command=None):
        return turn_cache.runtime_fingerprint(self.manifest, command or self.command)

    def test_checked_digest_is_canonical_and_binds_command_and_assets(self):
        original = self.fingerprint()
        self.assertRegex(original, r"^[a-f0-9]{64}$")
        make_manifest(self.manifest, self.weights, self.worker)
        self.assertEqual(self.fingerprint(), original)
        self.assertNotEqual(self.fingerprint([*self.command, "--speed=2"]), original)
        self.weights.write_bytes(b"weights v2")
        with self.assertRaisesRegex(ValueError, "could not be verified"):
            self.fingerprint()
        make_manifest(self.manifest, self.weights, self.worker)
        self.assertNotEqual(self.fingerprint(), original)

    def test_rejects_empty_duplicate_invalid_relative_and_nonregular_entries(self):
        fifo = self.root / "pipe"
        os.mkfifo(fifo)
        worker = json.dumps(str(self.worker))
        digest = "a" * 64
        invalid = ["{}", '{"files":{}}', f'{{"files":{{{worker}:"{digest}",{worker}:"{digest}"}}}}',
                   json.dumps({"files": {"relative": digest}}),
                   json.dumps({"files": {str(self.worker): "X" * 64}}),
                   json.dumps({"files": {str(fifo): digest}})]
        for text in invalid:
            with self.subTest(manifest=text):
                self.manifest.write_text(text, encoding="utf-8")
                with self.assertRaises(ValueError):
                    self.fingerprint()

    def test_manifest_file_count_and_byte_limits(self):
        for name, limit in (("MAX_MANIFEST_BYTES", 8), ("MAX_RUNTIME_FILES", 1),
                            ("MAX_RUNTIME_FILE_BYTES", 2), ("MAX_RUNTIME_BYTES", 24)):
            with self.subTest(limit=name), patch.object(turn_cache, name, limit):
                with self.assertRaises(ValueError):
                    self.fingerprint()

    def test_manifest_must_pin_the_worker_and_launcher(self):
        make_manifest(self.manifest, self.weights)
        with self.assertRaisesRegex(ValueError, "could not be verified"):
            self.fingerprint()
        self.manifest.write_text(json.dumps({"files": {
            str(self.worker): hashlib.sha256(self.worker.read_bytes()).hexdigest()
        }}))
        with self.assertRaisesRegex(ValueError, "could not be verified"):
            self.fingerprint()

    def test_bundled_worker_requires_config_and_selected_voice_files(self):
        from local_voices import __file__ as adapter

        adapter = Path(adapter).resolve()
        self.worker.chmod(0o700)
        model = self.root / "woof_int8.npz"
        model.write_bytes(b"test weights")
        config = self.root / "voice-config.json"
        config.write_text(json.dumps({
            "ffmpeg": str(self.worker),
            "woof": {"python": sys.executable, "profile": str(self.worker), "model_dir": str(self.root)},
        }))
        command = [sys.executable, "-B", str(adapter), str(config)]
        for assets in ((adapter, self.worker, model), (adapter, self.worker, config)):
            make_manifest(self.manifest, *assets)
            with self.assertRaisesRegex(ValueError, "could not be verified"):
                turn_cache.runtime_fingerprint(self.manifest, command, ("Juno",))
        make_manifest(self.manifest, adapter, self.worker, config, model)
        self.assertRegex(turn_cache.runtime_fingerprint(self.manifest, command, ("Juno",)), r"^[a-f0-9]{64}$")


class TurnCacheTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.cache = turn_cache.TurnCache(self.root / "cache", "a" * 64)
        self.audio = self.root / "clip.wav"
        write_wave(self.audio)
        self.key = self.cache.key("Juno", "A test turn.")
        self.restored = self.root / "restored.wav"

    def save(self, *keys):
        self.cache.save([(key, self.audio) for key in keys], lambda: None)

    def test_private_entry_round_trips_and_valid_existing_entry_wins(self):
        self.save(self.key)
        initial = self.audio.read_bytes()
        write_wave(self.audio, amplitude=8000)
        self.save(self.key)
        self.assertTrue(self.cache.restore(self.key, self.restored))
        self.assertEqual(self.restored.read_bytes(), initial)
        self.assertEqual(self.cache.root.stat().st_mode & 0o777, 0o700)
        self.assertEqual((self.cache.root / self.key).stat().st_mode & 0o777, 0o600)
        self.assertFalse((self.cache.root / ".pending").exists())

    def test_checksum_format_silence_and_truncation_are_cache_misses(self):
        self.save(self.key)
        entry = self.cache.root / self.key
        good = entry.read_bytes()
        entry.write_bytes(good[:-1] + bytes([good[-1] ^ 1]))
        self.assertFalse(self.cache.restore(self.key, self.restored))
        another_key = self.cache.key("Zoey", "A different turn.")
        (self.cache.root / another_key).write_bytes(good)
        (self.cache.root / another_key).chmod(0o600)
        self.assertFalse(self.cache.restore(another_key, self.restored))
        pcm = good[turn_cache.DIGEST_BYTES:]
        wrong_bit_depth = pcm[:34] + b"\x0f\x00" + pcm[36:]
        for wav, label in ((pcm[:-2], "truncated"), (wrong_bit_depth, "bit depth"),
                           (None, "sample rate"), (None, "silent")):
            with self.subTest(invalid=label):
                if wav is None:
                    write_wave(self.audio, amplitude=0 if label == "silent" else 4000,
                               sample_rate=22050 if label == "sample rate" else 24000)
                    wav = self.audio.read_bytes()
                entry.write_bytes(turn_cache._entry_digest(self.key, wav) + wav)
                self.assertFalse(self.cache.restore(self.key, self.restored))
        write_wave(self.audio)
        self.save(self.key)
        self.assertTrue(self.cache.restore(self.key, self.restored))

    def test_symlink_or_nonprivate_cache_is_ignored(self):
        original = self.root / "unrelated"
        original.mkdir()
        self.cache.root.symlink_to(original)
        self.save(self.key)
        self.assertFalse(self.cache.restore(self.key, self.restored))
        self.assertEqual(list(original.iterdir()), [])

    def test_byte_and_entry_budgets_allow_valid_repair(self):
        another = self.cache.key("Juno", "Different speech.")
        clip_bytes = self.audio.stat().st_size + turn_cache.DIGEST_BYTES
        for limit_name, limit in (("MAX_BYTES", clip_bytes), ("MAX_ENTRIES", 1)):
            with self.subTest(limit=limit_name), patch.object(turn_cache, limit_name, limit):
                self.save(self.key, another)
                self.assertTrue(self.cache.restore(self.key, self.restored))
                self.assertFalse(self.cache.restore(another, self.restored))
                (self.cache.root / self.key).write_bytes(b"damaged")
                (self.cache.root / ".pending").write_bytes(b"interrupted write")
                self.save(self.key, another)
                self.assertTrue(self.cache.restore(self.key, self.restored))
                self.assertFalse((self.cache.root / ".pending").exists())
        self.cache = turn_cache.TurnCache(self.root / "small", "a" * 64)
        with patch.object(turn_cache, "MAX_WAV_BYTES", clip_bytes - turn_cache.DIGEST_BYTES - 1):
            self.save(self.key)
            self.assertFalse(self.cache.restore(self.key, self.restored))


@unittest.skipUnless(shutil.which(FFMPEG), "FFmpeg is needed")
class CachedCastRenderTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.worker = self.root / "voice-worker.py"
        self.worker.write_text(FAKE_RENDERER, encoding="utf-8")
        self.trace = self.root / "adapter.jsonl"
        self.script = self.root / "script.txt"
        self.script.write_text("Speaker One: Read arXiv.\nSpeaker Two: Check that.\n"
                               "Speaker One: Interesting.\n", encoding="utf-8")
        self.output = self.root / "episode.mp3"
        self.manifest = self.root / "voice-runtime.json"
        self.cache = self.root / "cache"
        self.command = [sys.executable, str(self.worker), "ok", str(self.trace)]
        make_manifest(self.manifest, self.worker)

    def options(self, *, digest=None):
        return ["--turn-cache", self.cache, "--voice-runtime-sha256",
                digest or turn_cache.runtime_fingerprint(self.manifest, self.command),
                "--voice-runtime-manifest", self.manifest]

    def run_renderer(self, *options, voices=("Zoey", "Juno")):
        self.trace.unlink(missing_ok=True)
        self.output.unlink(missing_ok=True)
        args = ["--cast", *voices, "--voice-renderer-json", json.dumps(self.command)] if voices else []
        return subprocess.run([sys.executable, "-B", ROOT / "render.py", self.script, self.output,
                               *args, *options], capture_output=True, text=True, timeout=15)

    def render(self, *options, voices=("Zoey", "Juno")):
        result = self.run_renderer(*self.options(), *options, voices=voices)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertGreater(self.output.stat().st_size, 0)
        if not self.trace.exists():
            return []
        return [json.loads(line)[:2] for line in self.trace.read_text(encoding="utf-8").splitlines()]

    def test_only_missing_voices_and_turns_are_sent_after_edit_and_reorder(self):
        self.assertEqual(self.render(), [
            ["Zoey", [{"id": "0001", "text": "Read archive."}, {"id": "0003", "text": "Interesting."}]],
            ["Juno", [{"id": "0002", "text": "Check that."}]],
        ])
        initial = self.output.read_bytes()
        self.assertEqual(self.render(), [])
        self.assertEqual(self.output.read_bytes(), initial)
        self.script.write_text("Speaker Two: Check that.\nSpeaker One: Interesting.\n"
                               "Speaker One: Read arXiv Today.\n", encoding="utf-8")
        self.assertEqual(self.render(), [["Zoey", [{"id": "0003", "text": "Read archive Today."}]]])
        self.assertEqual(self.render(), [])

    def test_voice_pronunciation_and_runtime_change_invalidate_only_relevant_entries(self):
        self.render()
        self.assertEqual(self.render(voices=("Alba", "Juno")), [
            ["Alba", [{"id": "0001", "text": "Read archive."}, {"id": "0003", "text": "Interesting."}]],
        ])
        pronunciations = self.root / "pronunciations.json"
        pronunciations.write_text('{"arXiv":"ar five"}', encoding="utf-8")
        self.assertEqual(self.render("--pronunciations", pronunciations), [
            ["Zoey", [{"id": "0001", "text": "Read ar five."}]],
        ])
        self.worker.write_text(FAKE_RENDERER + "\n# verified worker update\n", encoding="utf-8")
        make_manifest(self.manifest, self.worker)
        self.assertEqual(self.render(), [
            ["Zoey", [{"id": "0001", "text": "Read archive."}, {"id": "0003", "text": "Interesting."}]],
            ["Juno", [{"id": "0002", "text": "Check that."}]],
        ])

    def test_corrupt_entry_is_synthesized_and_repaired(self):
        self.render()
        runtime = turn_cache.runtime_fingerprint(self.manifest, self.command)
        key = turn_cache.TurnCache(self.cache, runtime).key("Juno", "Check that.")
        (self.cache / key).write_bytes(b"damaged")
        self.assertEqual(self.render(), [["Juno", [{"id": "0002", "text": "Check that."}]]])
        self.assertEqual(self.render(), [])

    def test_cache_flags_are_optional_and_partial_or_wrong_flags_fail_before_work(self):
        self.assertEqual(self.run_renderer().returncode, 0)
        self.assertFalse(self.cache.exists())
        for options, voices in ((["--turn-cache", self.cache], ("Zoey", "Juno")),
                                (self.options(digest="a" * 64), ("Zoey", "Juno")),
                                (self.options(), ())):
            with self.subTest(options=options, voices=voices):
                result = self.run_renderer(*options, voices=voices)
                self.assertNotEqual(result.returncode, 0)
                self.assertFalse(self.trace.exists())
                self.assertFalse(self.output.exists())
                self.assertFalse(self.cache.exists())

    def test_runtime_drift_during_render_leaves_no_published_clip_or_mp3(self):
        asset = self.root / "runtime-data"
        asset.write_text("before", encoding="utf-8")
        mutate = f"\nPath({str(asset)!r}).write_text('after', encoding='utf-8')\n"
        self.worker.write_text(FAKE_RENDERER + mutate, encoding="utf-8")
        make_manifest(self.manifest, self.worker, asset)
        result = self.run_renderer(*self.options())
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("voice runtime manifest could not be verified", result.stderr)
        self.assertFalse(self.output.exists())
        self.assertFalse(self.cache.exists())
