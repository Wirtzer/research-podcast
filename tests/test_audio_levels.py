import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

import audio_levels

FFMPEG = os.environ.get("PODCAST_FFMPEG", "ffmpeg")


@unittest.skipUnless(shutil.which(FFMPEG), "FFmpeg is needed to test the final MP3 gate")
class AudioLevelTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.output = Path(scratch.name) / "example.mp3"

    def synth(self, filters="anull", seconds=5):
        subprocess.run([FFMPEG, "-v", "error", "-f", "lavfi", "-i",
                        f"sine=frequency=440:sample_rate=24000:duration={seconds}",
                        "-af", filters, "-c:a", "libmp3lame", self.output], check=True)

    def test_healthy_mp3_passes(self):
        self.synth()
        report = audio_levels.measure(self.output)
        self.assertEqual(report.issues, ())
        self.assertAlmostEqual(report.integrated_lufs, -22, delta=2)

    def test_embedded_level_drop_fails_even_with_healthy_integrated_loudness(self):
        self.synth("volume='if(between(t,12,30),0.14,1)':eval=frame", seconds=45)
        report = audio_levels.measure(self.output)
        self.assertTrue(-26 < report.integrated_lufs < -14)
        self.assertEqual(report.extended_silence, ())
        self.assertTrue(report.weak_passages)
        self.assertTrue(any("level drop" in issue for issue in report.issues))

    def test_near_clipping_is_independently_reported(self):
        self.synth("volume=8")
        report = audio_levels.measure(self.output)
        self.assertTrue(any("true peak" in issue for issue in report.issues))

    def test_both_end_silences_are_reported(self):
        self.synth("adelay=2200:all=1,apad=pad_dur=2.4")
        report = audio_levels.measure(self.output)
        self.assertEqual(len(report.extended_silence), 2)
        self.assertAlmostEqual(report.extended_silence[0][0], 0, places=1)
        self.assertGreater(report.extended_silence[-1][0], 7)

    def test_corrupt_audio_cannot_pass(self):
        self.output.write_bytes(b"not encoded audio")
        with self.assertRaisesRegex(ValueError, "could not decode"):
            audio_levels.measure(self.output)
