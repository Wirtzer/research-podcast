import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock

import podcast
from audio_levels import AudioLevels

DAY = "2026-01-02"
SCRIPT = "Genie: I have a result.\nSamantha: What did the researchers find?\n"
GOOD = AudioLevels("speech-levels-v1", -22.0, -1.0, (), (), ())
QUIET = AudioLevels("speech-levels-v1", -35.0, -19.0, (), (), ("too quiet",))


class ReviewTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        self.day = self.root / DAY
        self.day.mkdir()
        self.mix = Mock(side_effect=self.render)
        self.inspect = Mock(return_value=GOOD)

    def make_legacy(self):
        ready = self.day / "ready"
        ready.mkdir()
        (ready / "script.txt").write_text(SCRIPT)
        (ready / "episode.mp3").write_bytes(b"legacy recording")
        (ready / "receipt.json").write_bytes(podcast.json_bytes(
            {"date": DAY, "audit_id": "original-audit", "script_sha256": podcast.sha(SCRIPT.encode()),
             "mp3_sha256": podcast.sha(b"legacy recording")}))
        return ready

    def make_draft(self, held=False):
        (self.day / "writer.json").write_bytes(podcast.json_bytes({
            "text": SCRIPT, "text_sha256": podcast.sha(SCRIPT.encode()), "provider_id": "writer"}))
        if held:
            (self.day / "audit.json").write_bytes(podcast.json_bytes({
                "text": "HOLD", "text_sha256": podcast.sha(b"HOLD"), "provider_id": "audit"}))

    def render(self, _config, script, audio, _title, _words):
        audio.write_bytes(script.read_bytes() + b"fixture audio")
        return 5.0

    def record(self):
        return podcast.rerecord({}, self.day, DAY, mix=self.mix, inspect=self.inspect)

    def test_edit_keeps_original_and_rerecord_reuses_exact_revision(self):
        original = self.make_legacy()
        review, source = podcast.edit_script(self.day, DAY)
        self.assertEqual(source["source_status"], "audited")
        self.assertEqual(review.read_text(), SCRIPT)
        review.write_text(SCRIPT.replace("result.", "result!"))
        self.assertEqual(podcast.edit_script(self.day, DAY)[0].read_text(), review.read_text())

        receipt = self.record()
        self.assertEqual(receipt, self.record())
        self.mix.assert_called_once()
        self.assertEqual(receipt["source_audit"], "not_run")
        self.assertNotIn("audit_id", receipt)
        self.assertEqual(receipt["base_script_sha256"], podcast.sha(SCRIPT.encode()))
        self.assertEqual(receipt["audio_levels"]["integrated_lufs"], -22)
        self.assertEqual((original / "script.txt").read_text(), SCRIPT)
        self.assertEqual((original / "episode.mp3").read_bytes(), b"legacy recording")

    def test_edit_from_held_writer_cannot_inherit_source_review(self):
        self.make_draft(held=True)
        _, source = podcast.edit_script(self.day, DAY)
        self.assertEqual(source["source_status"], "held_draft")
        revision = self.record()["revision"]
        output = self.root / "share.mp3"
        with self.assertRaisesRegex(podcast.Held, "--reviewed"):
            podcast.export_episode(self.day, DAY, output, revision=revision, inspect=self.inspect)
        self.assertFalse(output.exists())
        receipt = podcast.export_episode(self.day, DAY, output, revision=revision, reviewed=True, inspect=self.inspect)
        self.assertEqual(receipt["mp3_sha256"], podcast.sha(output.read_bytes()))

    def test_settled_writer_copy_and_rejected_audio_keep_edits(self):
        self.make_draft()
        review, source = podcast.edit_script(self.day, DAY)
        self.assertEqual(source["source_status"], "settled_draft")
        self.inspect.return_value = QUIET
        with self.assertRaisesRegex(podcast.Held, "too quiet"):
            self.record()
        self.assertEqual(list((self.day / "revisions").iterdir()), [])
        self.assertEqual(review.read_text(), SCRIPT)

    def test_export_snapshots_the_checked_bytes_and_rejects_replacement(self):
        original = self.make_legacy()
        output = self.root / "share.mp3"

        def inspect(snapshot):
            self.assertEqual(snapshot.read_bytes(), b"legacy recording")
            (original / "episode.mp3").write_bytes(b"changed during check")
            return GOOD

        podcast.export_episode(self.day, DAY, output, inspect=inspect)
        self.assertEqual(output.read_bytes(), b"legacy recording")
        with self.assertRaisesRegex(podcast.Held, "already exists"):
            podcast.export_episode(self.day, DAY, output, inspect=inspect)
        self.assertEqual(output.read_bytes(), b"legacy recording")

    def test_verified_script_can_be_recovered_from_an_episode_with_damaged_audio(self):
        original = self.make_legacy()
        (original / "episode.mp3").write_bytes(b"damaged")
        with self.assertRaises(podcast.Held):
            podcast.verify(original, DAY)
        review, _ = podcast.edit_script(self.day, DAY)
        self.assertEqual(review.read_text(), SCRIPT)
        self.assertEqual(self.record()["script_sha256"], podcast.sha(SCRIPT.encode()))

    def test_export_cannot_replace_a_file_created_during_measurement(self):
        self.make_legacy()
        output = self.root / "share.mp3"

        def inspect(_):
            output.write_bytes(b"another copy")
            return GOOD

        with self.assertRaises(FileExistsError):
            podcast.export_episode(self.day, DAY, output, inspect=inspect)
        self.assertEqual(output.read_bytes(), b"another copy")

    def test_old_check_survives_but_bad_legacy_export_is_held(self):
        original = self.make_legacy()
        self.assertEqual(podcast.verify(original, DAY)["audit_id"], "original-audit")
        output = self.root / "share.mp3"
        with self.assertRaisesRegex(podcast.Held, "too quiet"):
            podcast.export_episode(self.day, DAY, output, inspect=lambda _: QUIET)
        self.assertFalse(output.exists())

    def test_concurrent_edit_cannot_change_rendered_script_or_revision_identity(self):
        self.make_draft()
        review, _ = podcast.edit_script(self.day, DAY)

        def render_and_edit(config, script, audio, title, words):
            review.write_text(SCRIPT.replace("result.", "result!"))
            return self.render(config, script, audio, title, words)

        self.mix.side_effect = render_and_edit
        first = self.record()
        self.mix.side_effect = self.render
        second = self.record()
        self.assertNotEqual(first["revision"], second["revision"])
        first_bundle = self.day / "revisions" / first["revision"]
        self.assertEqual((first_bundle / "script.txt").read_text(), SCRIPT)
        self.assertEqual(first["revision"], podcast.sha(SCRIPT.encode()))
        (first_bundle / "episode.mp3").write_bytes(b"changed")
        with self.assertRaisesRegex(podcast.Held, "differ from their receipt"):
            podcast.export_episode(self.day, DAY, self.root / "share.mp3",
                                   revision=first["revision"], reviewed=True, inspect=self.inspect)
