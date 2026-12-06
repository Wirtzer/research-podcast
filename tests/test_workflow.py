import fcntl
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

import podcast
from audio_levels import AudioLevels
from render import kokoro_chunks, parse_script


DAY = "2026-01-02"
PASS = AudioLevels("speech-levels-v1", -22.0, -1.0, (), (), ())
FAIL = AudioLevels("speech-levels-v1", -38.0, -18.0, (), (), ("too quiet",))


def good_script():
    explanation = "The researchers measured a small effect in a controlled setting and reported uncertainty. "
    question = "which conditions were measured and what did the evaluation actually establish? "
    turns = ["Samantha: Hi, I'm Samantha.", "Genie: And I'm Genie."]
    for index in range(5):
        prefix = "Today we will cover the setup, measurements, and limits. " if index == 0 else ""
        if index == 1:
            prefix = "Hey Genie, "
        turns.extend([f"Samantha: {prefix}{question * 13}", f"Genie: {explanation * 13}"])
    return "\n".join(line.rstrip() for line in turns)


class WorkflowTests(unittest.TestCase):
    def setUp(self):
        self.scratch = tempfile.TemporaryDirectory()
        self.addCleanup(self.scratch.cleanup)
        self.root = Path(self.scratch.name)
        self.packet = self.root / f"{DAY}.json"
        self.config = {"paper_dir": str(self.root), "output_dir": str(self.root / "episodes"),
                       "writer_model": "fixture-model"}
        self.data = {"date": DAY, "id": "2601.00001", "title": "Synthetic research example",
                     "url": "https://arxiv.org/abs/2601.00001", "text": "Synthetic evidence only. " * 60}
        self.packet.write_text(json.dumps(self.data))
        self.writer = Mock(side_effect=[(good_script(), "writer-fixture"), ("PASS", "audit-fixture")])
        self.mix = Mock(side_effect=self.fake_mix)

    def fake_mix(self, _config, script, audio, _title, words):
        self.assertEqual(words, podcast.validate_dialogue(script.read_text()))
        audio.write_bytes(b"synthetic fixture bytes")
        return 600

    def run_episode(self):
        return podcast.produce(self.config, DAY, call=self.writer, mix=self.mix, inspect=lambda _: PASS)

    def test_ready_bundle_is_idempotent_and_checksums_are_verified(self):
        result = self.run_episode()
        self.assertEqual(self.run_episode(), result)
        self.assertEqual(self.writer.call_count, 2)
        self.mix.assert_called_once()
        ready = Path(self.config["output_dir"]) / DAY / "ready"
        self.assertEqual(podcast.verify(ready, DAY), result)
        (ready / "episode.mp3").write_bytes(b"changed")
        with self.assertRaisesRegex(podcast.Held, "differ from their receipt"):
            podcast.verify(ready, DAY)

    def test_wrong_date_or_private_origin_stops_before_provider_calls(self):
        for change in [{"date": "2026-01-01"}, {"url": "https://example.com/private"}]:
            self.packet.write_text(json.dumps({**self.data, **change}))
            with self.assertRaises(podcast.Held):
                self.run_episode()
        self.writer.assert_not_called()

    def test_missing_packet_blocks_writer_and_is_recoverable(self):
        self.packet.unlink()
        with self.assertRaises(FileNotFoundError):
            self.run_episode()
        self.writer.assert_not_called()
        self.packet.write_text(json.dumps(self.data))
        self.assertEqual(self.run_episode()["paper_id"], "2601.00001")

    def test_ambiguous_writer_failure_is_held_without_replay(self):
        self.writer.side_effect = TimeoutError("response lost")
        with self.assertRaises(TimeoutError):
            self.run_episode()
        with self.assertRaisesRegex(podcast.Held, "attempted without a settled result"):
            self.run_episode()
        self.writer.assert_called_once()
        self.mix.assert_not_called()

    def test_ambiguous_audit_failure_reuses_the_writer_and_holds_the_audit(self):
        self.writer.side_effect = [(good_script(), "writer-fixture"), TimeoutError("response lost")]
        with self.assertRaises(TimeoutError):
            self.run_episode()
        with self.assertRaisesRegex(podcast.Held, "audit was attempted"):
            self.run_episode()
        self.assertEqual(self.writer.call_count, 2)
        self.mix.assert_not_called()

    def test_failed_render_reuses_the_script_and_approval(self):
        self.mix.side_effect = [RuntimeError("local rendering did not complete"), 600]
        with self.assertRaises(RuntimeError):
            self.run_episode()
        self.assertFalse((Path(self.config["output_dir"]) / DAY / "ready").exists())
        self.mix.side_effect = self.fake_mix
        self.run_episode()
        self.assertEqual(self.writer.call_count, 2)

    def test_rejected_audio_holds_daily_publication_and_keeps_the_source_audit(self):
        with self.assertRaisesRegex(podcast.Held, "too quiet"):
            podcast.produce(self.config, DAY, call=self.writer, mix=self.mix, inspect=lambda _: FAIL)
        self.assertFalse((Path(self.config["output_dir"]) / DAY / "ready").exists())
        receipt = self.run_episode()
        self.assertEqual(receipt["audio_levels"]["policy"], "speech-levels-v1")
        self.assertEqual(self.writer.call_count, 2)
        self.assertEqual(self.mix.call_count, 2)

    def test_failed_audit_does_not_render_or_retry(self):
        self.writer.side_effect = [(good_script(), "writer-fixture"), ("HOLD", "audit-fixture")]
        for _ in range(2):
            with self.assertRaisesRegex(podcast.Held, "audit did not pass"):
                self.run_episode()
        self.assertEqual(self.writer.call_count, 2)
        self.mix.assert_not_called()

    def test_daily_audit_checks_first_use_explanations_before_render(self):
        opening = "Today we will cover the setup, measurements, and limits."
        bare = "Today we will look at RouteSense-X and its results."
        explained = ("Today we will look at a system that adjusts a robot arm when a tool catches. "
                     "The authors call it RouteSense-X.")
        for preview, verdict in [(bare, "HOLD"), (explained, "PASS")]:
            with self.subTest(verdict=verdict):
                config = {**self.config, "output_dir": str(self.root / verdict)}
                self.writer.reset_mock()
                self.mix.reset_mock()
                script = good_script().replace(opening, preview, 1)
                self.writer.side_effect = [(script, "writer-fixture"), (verdict, "audit-fixture")]
                if verdict == "HOLD":
                    with self.assertRaisesRegex(podcast.Held, "audit did not pass"):
                        podcast.produce(config, DAY, call=self.writer, mix=self.mix, inspect=lambda _: PASS)
                    self.mix.assert_not_called()
                else:
                    podcast.produce(config, DAY, call=self.writer, mix=self.mix, inspect=lambda _: PASS)
                    self.mix.assert_called_once()
                writer_call, audit_call = self.writer.call_args_list
                self.assertIn("what it is and what it does or measures", writer_call.args[1])
                self.assertIn("before or as it is first named", audit_call.args[1])
                self.assertIn(script, audit_call.args[1])

    def test_conflicting_run_holds_before_any_provider_call(self):
        day_directory = Path(self.config["output_dir"]) / DAY
        day_directory.mkdir(parents=True)
        with (day_directory / ".lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            with self.assertRaises(BlockingIOError):
                self.run_episode()
        self.writer.assert_not_called()

    def test_bad_script_is_held(self):
        self.writer.side_effect = [("Genie: I will read this alone.", "writer-fixture")]
        with self.assertRaises((ValueError, podcast.Held)):
            self.run_episode()
        self.mix.assert_not_called()

    def test_writer_rejects_non_loopback_endpoint(self):
        with self.assertRaisesRegex(podcast.Held, "loopback"):
            podcast.writer_call({"writer_url": "https://example.com/v1/chat/completions"}, "fixture", "nonce")

    def test_named_script_parses_and_chunks_without_losing_words(self):
        text = "A long sentence to be separated at a quiet boundary. " * 20
        chunks = kokoro_chunks(text.strip())
        self.assertGreater(len(chunks), 1)
        self.assertEqual(" ".join(chunks), text.strip())
        turns, counts = parse_script(good_script())
        self.assertEqual(len(turns), 12)
        self.assertEqual(set(counts), {"Genie", "Samantha"})


if __name__ == "__main__":
    unittest.main()
