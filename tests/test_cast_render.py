from array import array
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

import podcast


ROOT = Path(__file__).resolve().parents[1]
FFMPEG = os.environ.get("PODCAST_FFMPEG", "ffmpeg")
FFPROBE = os.environ.get("PODCAST_FFPROBE", "ffprobe")
DIALOGUE = ("Speaker Two: My doorknob came from arXiv.\n"
            "Speaker One: My doorknob stays.\n"
            "Speaker Two: The doorknob is still here.\n")
FAKE_RENDERER = """
import array
import json
import math
import os
from pathlib import Path
import signal
import subprocess
import sys
import time
import wave

mode, trace, voice, jobs_file, output_dir = sys.argv[1:]
jobs = json.loads(Path(jobs_file).read_text(encoding="utf-8"))
with Path(trace).open("a", encoding="utf-8") as stream:
    stream.write(json.dumps([voice, jobs, output_dir]) + "\\n")
if mode == "timeout":
    time.sleep(20)
if mode == "cancel":
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(20)"])
    receipt = Path(trace + ".pids.tmp")
    receipt.write_text(f"{os.getpid()} {child.pid} {os.getppid()}", encoding="utf-8")
    receipt.replace(Path(trace + ".pids"))
    child.wait()
if mode == "error":
    sys.exit(4)
for job in jobs:
    target = Path(output_dir) / (job["id"] + ".wav")
    if mode == "missing":
        continue
    if mode == "symlink":
        target.symlink_to(jobs_file)
        continue
    frequency = 440 if voice == "Juno" else 220
    amplitude = 0 if mode == "silent" else 4000
    samples = array.array("h", (int(amplitude * math.sin(2 * math.pi * frequency * i / 24000))
                               for i in range(6000)))
    with wave.open(str(target), "wb") as stream:
        stream.setparams((1, 2, 22050 if mode == "wrong-rate" else 24000, 0, "NONE", "not compressed"))
        stream.writeframes(samples.tobytes())
    if mode == "truncated":
        target.write_bytes(target.read_bytes()[:-40])
if mode == "extra":
    (Path(output_dir) / "extra.wav").touch()
"""


@unittest.skipUnless(shutil.which(FFMPEG) and shutil.which(FFPROBE), "FFmpeg and FFprobe are needed")
class CastRenderTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        self.worker = self.root / "voice renderer.py"
        self.worker.write_text(FAKE_RENDERER, encoding="utf-8")
        self.trace = self.root / "trace.jsonl"
        self.script = self.root / "dialogue.txt"
        self.script.write_text(DIALOGUE, encoding="utf-8")
        self.output = self.root / "episode.mp3"

    def worker_command(self, mode):
        return [sys.executable, str(self.worker), mode, str(self.trace)]

    def render(self, voices=("Zoey", "Juno"), *options, mode="ok", command=None, cast_flag="--cast"):
        launcher = [sys.executable, "-B", str(ROOT / "render.py")]
        if mode == "timeout":
            launcher = [sys.executable, "-B", "-c",
                        "import render; render.VOICE_TIMEOUT = 0.2; raise SystemExit(render.main())"]
        if command is None:
            command = self.worker_command(mode)
        return subprocess.run([*launcher, self.script, self.output, cast_flag, *voices,
                               "--voice-renderer-json", json.dumps(command), *options], cwd=ROOT,
                              capture_output=True, text=True, timeout=20)

    def calls(self):
        return [json.loads(line) for line in self.trace.read_text(encoding="utf-8").splitlines()]

    def metadata(self):
        raw = subprocess.check_output([FFPROBE, "-v", "error", "-show_entries", "format_tags",
                                       "-of", "json", self.output], timeout=10)
        return json.loads(raw)["format"]["tags"]

    def test_cast_positions_route_original_turn_ids_transformed_speech_and_ordered_audio(self):
        result = self.render()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.script.read_text(encoding="utf-8"), DIALOGUE)
        zoey, juno = self.calls()
        self.assertEqual(zoey[:2], ["Zoey", [{"id": "0002", "text": "My doorknob stays."}]])
        self.assertEqual(juno[:2], ["Juno", [{"id": "0001", "text": "My door knob came from archive."},
                                           {"id": "0003", "text": "The door knob is still here."}]])
        self.assertNotEqual(zoey[2], juno[2])
        self.assertEqual(self.metadata()["comment"], "Voice by Underdog Woof (underdog.ai)")
        raw = subprocess.check_output([FFMPEG, "-v", "error", "-i", self.output,
                                       "-f", "s16le", "-"], timeout=10)
        samples = array("h", raw)
        for turn, frequency in enumerate((440, 220, 440)):
            # Step through 0.25 seconds of speech and 0.26 seconds of interspeaker gap.
            start = 1440 + turn * 12240
            clip = samples[start:start + 2400]
            rises = sum(before <= 0 < after for before, after in zip(clip, clip[1:]))
            self.assertAlmostEqual(rises, frequency / 10, delta=1)

    def test_dictionary_precedes_juno_default_and_preview_only_invokes_needed_voice(self):
        dictionary = self.root / "pronunciations.json"
        dictionary.write_text('{"DoorKnob": "door handle"}', encoding="utf-8")
        long_turn = "My doorknob came from arXiv. " * 20 + "It’s intact."
        self.script.write_text(f"Speaker Two: {long_turn}\nSpeaker One: Hello.\n", encoding="utf-8")
        result = self.render(("Alba", "Juno"), "--preview-turns", "1", "--pronunciations", dictionary)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual([call[:2] for call in self.calls()],
                         [["Juno", [{"id": "0001", "text": "My door handle came from archive. " * 20
                                    + "It’s intact."}]]])

    def test_non_juno_cast_does_not_receive_woof_credit(self):
        result = self.render(("Alba", "Easton"))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("comment", self.metadata())

    def test_danny_only_renders_through_archived_cast_mode(self):
        result = self.render(("Alba", "Danny"))
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(self.trace.exists())

        result = self.render(("Alba", "Danny"), cast_flag="--archived-cast")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual([call[0] for call in self.calls()], ["Alba", "Danny"])

    def test_invalid_worker_results_fail_without_publishing(self):
        errors = {"missing": "missing", "symlink": "missing", "extra": "unexpected",
                  "wrong-rate": "unexpected WAV format", "truncated": "truncated WAV data",
                  "silent": "no usable speech", "error": "exit status 4", "timeout": "timed out"}
        for mode, message in errors.items():
            with self.subTest(mode=mode):
                result = self.render(mode=mode)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(message, result.stderr)
                self.assertFalse(self.output.exists())
                self.assertEqual(list(self.root.glob(".podcast-*")), [])

    def test_invalid_cast_and_command_fail_before_invoking_worker(self):
        for voices, command in ((["Juno", "Juno"], None), (["Juno", "Unknown"], None),
                                (["Juno", "Zoey"], "not a command array")):
            with self.subTest(voices=voices, command=command):
                result = self.render(voices, command=command)
                self.assertNotEqual(result.returncode, 0)
                self.assertFalse(self.trace.exists())
                self.assertFalse(self.output.exists())

    def test_legacy_labels_are_rejected_in_cast_mode(self):
        self.script.write_text("Genie: Hi.\nSamantha: Hello.\n", encoding="utf-8")
        result = self.render()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("requires Speaker One and Speaker Two", result.stderr)
        self.assertFalse(self.trace.exists())
        self.assertFalse(self.output.exists())

    def worker_pids(self):
        ready = self.trace.with_suffix(".jsonl.pids")
        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            if ready.exists():
                return tuple(map(int, ready.read_text(encoding="utf-8").split()))
            time.sleep(0.01)
        self.fail("fixture voice worker never recorded its process group")

    def assert_cancelled(self, pids):
        def active(pid):
            try:
                os.kill(pid, 0)
                if sys.platform == "linux":
                    status = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8")
                    return status.rsplit(") ", 1)[1].split()[0] != "Z"
                return True
            except (ProcessLookupError, FileNotFoundError):
                return False

        deadline = time.monotonic() + 3
        while time.monotonic() < deadline:
            if not any(map(active, pids)):
                break
            time.sleep(0.02)
        else:
            if active(pids[0]) or active(pids[1]):
                os.killpg(pids[0], signal.SIGKILL)
            if active(pids[2]):
                os.kill(pids[2], signal.SIGKILL)
            self.fail(f"voice worker process group remained active: {pids}")
        self.assertEqual(list(self.root.glob(".podcast-*")), [])
        self.assertFalse(self.output.exists())

    def test_direct_cancel_cleans_up_voice_worker_and_child(self):
        for signum in (signal.SIGTERM, signal.SIGINT):
            with self.subTest(signum=signum):
                self.trace.with_suffix(".jsonl.pids").unlink(missing_ok=True)
                command = [sys.executable, "-B", str(ROOT / "render.py"), self.script, self.output,
                           "--cast", "Zoey", "Juno", "--voice-renderer-json",
                           json.dumps(self.worker_command("cancel"))]
                errors = self.root / "renderer.stderr"
                with errors.open("w") as stderr, subprocess.Popen(command, stdout=subprocess.DEVNULL,
                                                                 stderr=stderr) as renderer:
                    pids = self.worker_pids()
                    renderer.send_signal(signum)
                    renderer.wait(timeout=5)
                    self.assertNotEqual(renderer.returncode, 0)
                    self.assert_cancelled(pids)
                    self.assertIn(f"render cancelled by {signum.name}", errors.read_text(encoding="utf-8"))

    def test_daily_deadline_cleans_up_renderer_voice_worker_and_child(self):
        config = {"cast": {"speaker_one": "Zoey", "speaker_two": "Juno"},
                  "voice_renderer": self.worker_command("cancel")}
        with patch.object(podcast, "RENDER_TIMEOUT", 1.5):
            with self.assertRaises(subprocess.TimeoutExpired):
                podcast.render_episode(config, self.script, self.output, "Test", 12)
        self.assert_cancelled(self.worker_pids())

    def test_daily_sigterm_cleans_up_renderer_voice_worker_and_child(self):
        config = {"cast": {"speaker_one": "Zoey", "speaker_two": "Juno"},
                  "voice_renderer": self.worker_command("cancel")}
        command = [sys.executable, "-B", "-c", (
            "import json, pathlib, podcast, sys; "
            "podcast.render_episode(json.loads(sys.argv[1]), pathlib.Path(sys.argv[2]), "
            "pathlib.Path(sys.argv[3]), 'Test', 12)"
        ), json.dumps(config), self.script, self.output]
        errors = self.root / "daily.stderr"
        with errors.open("w") as stderr, subprocess.Popen(command, cwd=ROOT, stdout=subprocess.DEVNULL,
                                                         stderr=stderr) as daily:
            pids = self.worker_pids()
            daily.terminate()
            daily.wait(timeout=8)
            self.assertNotEqual(daily.returncode, 0)
            self.assert_cancelled(pids)
            self.assertIn("render cancelled by SIGTERM", errors.read_text(encoding="utf-8"))
