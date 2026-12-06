import itertools
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

import podcast
from casting import SPEAKER_SLOTS, VOICE_POOL
from test_workflow import DAY, PASS, good_script


def cast_script(one, two):
    return (good_script().replace("Samantha:", "Speaker One:").replace("Genie:", "Speaker Two:")
            .replace("Samantha", one).replace("Genie", two))


class CastingWorkflowTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        self.day = self.root / "episodes" / DAY
        packet = {"date": DAY, "id": "2601.00001", "title": "Synthetic research example",
                  "url": "https://arxiv.org/abs/2601.00001", "text": "Synthetic evidence only. " * 60}
        (self.root / f"{DAY}.json").write_text(json.dumps(packet))
        self.cast = dict(zip(SPEAKER_SLOTS, ("Zoey", "Juno")))
        self.config = {"paper_dir": str(self.root), "output_dir": str(self.day.parent),
                       "writer_model": "fixture-model", "voice_renderer": ["local-voice-fixture"],
                       "casting": self.cast}
        self.call = Mock(side_effect=[(cast_script("Zoey", "Juno"), "writer"), ("PASS", "audit")])
        self.mix = Mock(side_effect=self.fixture_mix)

    def fixture_mix(self, config, script, audio, title, words):
        audio.write_bytes(script.read_bytes() + b" fixture audio")
        return 500

    def produce(self, config=None):
        return podcast.produce(self.config if config is None else config, DAY,
                               call=self.call, mix=self.mix, inspect=lambda _: PASS)

    def rerecord(self, config=None):
        return podcast.rerecord(self.config if config is None else config, self.day, DAY,
                                mix=self.mix, inspect=lambda _: PASS)

    def test_each_ordered_pair_can_be_bound_to_the_script_and_receipt(self):
        for index, (one, two) in enumerate(itertools.permutations(VOICE_POOL, 2)):
            with self.subTest(one=one, two=two):
                output = self.root / str(index)
                cast = dict(zip(SPEAKER_SLOTS, (one, two)))
                script = cast_script(one, two)

                def writer(config, prompt, nonce):
                    identity = json.loads((output / DAY / "identity.json").read_text())
                    self.assertEqual(identity["cast"], cast)
                    if prompt.startswith("Audit"):
                        self.assertIn(script, prompt)
                        return "PASS", "audit"
                    self.assertIn(f'"Speaker One": "{one}"', prompt)
                    self.assertIn(f'"Speaker Two": "{two}"', prompt)
                    self.assertIn("where Speaker One starts with Today", prompt)
                    return script, "writer"

                self.call.side_effect = writer
                receipt = self.produce({**self.config, "output_dir": str(output), "casting": cast})
                self.assertEqual(receipt["cast"], cast)
                self.assertEqual(self.mix.call_args.args[0]["cast"], cast)
                self.assertEqual(podcast.verify(output / DAY / "ready", DAY), receipt)
                for filename in ("writer-intent.json", "writer.json", "audit-intent.json", "audit.json"):
                    self.assertEqual(json.loads((output / DAY / filename).read_text())["cast"], cast)

    def test_new_casts_offer_easton_and_refuse_danny_before_writing(self):
        self.assertEqual(set(VOICE_POOL), {"Zoey", "Easton", "Alba", "Juno"})
        with self.assertRaisesRegex(ValueError, "Easton"):
            self.produce({**self.config, "casting": {"speaker_one": "Zoey", "speaker_two": "Danny"}})
        self.call.assert_not_called()
        self.mix.assert_not_called()

    def test_recorded_danny_cast_still_verifies_and_rerecords(self):
        recorded_cast = {"speaker_one": "Zoey", "speaker_two": "Danny"}
        self.call.side_effect = [(cast_script("Zoey", "Danny"), "archive-writer"), ("PASS", "archive-audit")]
        with patch.object(podcast, "sample", return_value=("Zoey", "Danny")):
            ready = self.produce({**self.config, "casting": "random"})
        archived_config = {**self.config, "casting": recorded_cast}

        self.assertEqual(podcast.verify(self.day / "ready", DAY)["cast"], recorded_cast)
        self.assertEqual(self.produce(archived_config), ready)
        _, source = podcast.edit_script(self.day, DAY)
        self.assertEqual(source["cast"], recorded_cast)
        self.assertEqual(self.rerecord(archived_config)["cast"], recorded_cast)
        self.assertEqual(self.call.call_count, 2)

    def test_random_reuses_committed_cast_and_source_audit_after_render_failure(self):
        config = {**self.config, "casting": "random"}
        self.mix.side_effect = RuntimeError("render failed")
        with patch.object(podcast, "sample", side_effect=[("Zoey", "Juno")]) as pick:
            with self.assertRaisesRegex(RuntimeError, "render failed"):
                self.produce(config)
            with self.assertRaisesRegex(podcast.Held, "requested cast differs"):
                self.produce({**config, "casting": {"speaker_one": "Juno", "speaker_two": "Zoey"}})
            self.mix.side_effect = self.fixture_mix
            ready = self.produce(config)
            self.assertEqual(self.produce(config), ready)
            with self.assertRaisesRegex(podcast.Held, "requested cast differs"):
                self.produce({**config, "casting": {"speaker_one": "Alba", "speaker_two": "Easton"}})
            pick.assert_called_once_with(VOICE_POOL, 2)
        self.assertEqual(ready["cast"], self.cast)
        self.assertEqual(self.call.call_count, 2)
        self.assertEqual(self.mix.call_count, 2)

    def test_random_cast_cannot_replay_an_ambiguous_writer(self):
        config = {**self.config, "casting": "random"}
        self.call.side_effect = TimeoutError("no response")
        with patch.object(podcast, "sample", side_effect=[("Zoey", "Juno")]) as pick:
            with self.assertRaises(TimeoutError):
                self.produce(config)
            with self.assertRaisesRegex(podcast.Held, "attempted without a settled result"):
                self.produce(config)
            pick.assert_called_once()
        self.call.assert_called_once()
        self.mix.assert_not_called()

    def test_duplicate_voice_and_missing_renderer_fail_before_writer(self):
        with self.assertRaisesRegex(ValueError, "distinct voices"):
            self.produce({**self.config, "casting": {"speaker_one": "Zoey", "speaker_two": "Zoey"}})
        with self.assertRaisesRegex(ValueError, "voice_renderer"):
            self.produce({**self.config, "voice_renderer": "local-voice-fixture"})
        self.call.assert_not_called()
        self.mix.assert_not_called()
        self.assertFalse((self.day / "identity.json").exists())

    def test_review_inherits_cast_without_changing_source_audit_or_original(self):
        ready = self.produce()
        review, source = podcast.edit_script(self.day, DAY)
        self.assertEqual(source["cast"], self.cast)
        self.assertEqual(source["source_status"], "audited")
        review.write_text(review.read_text().replace("reported uncertainty", "discussed uncertainty", 1))
        with self.assertRaisesRegex(podcast.Held, "requested cast differs"):
            self.rerecord({**self.config, "casting": {"speaker_one": "Alba", "speaker_two": "Easton"}})
        config = {key: value for key, value in self.config.items() if key != "casting"}
        revision = self.rerecord(config)
        self.assertEqual(revision, self.rerecord({**config, "casting": "random"}))
        self.assertEqual(revision["cast"], self.cast)
        self.assertEqual(revision["source_audit"], "not_run")
        self.assertNotIn("audit_id", revision)
        self.assertNotEqual(revision["revision"], podcast.revision_id(
            revision["script_sha256"], revision["pronunciations_sha256"]))
        self.assertEqual(self.mix.call_count, 2)
        self.assertEqual(self.mix.call_args.args[0]["cast"], self.cast)
        self.assertEqual(podcast.verify(self.day / "ready", DAY), ready)

    def test_held_writer_review_retains_cast_and_cannot_inherit_audit(self):
        self.call.side_effect = [(cast_script("Zoey", "Juno"), "writer"), ("HOLD", "audit")]
        with self.assertRaisesRegex(podcast.Held, "audit did not pass"):
            self.produce()
        self.mix.assert_not_called()
        _, source = podcast.edit_script(self.day, DAY)
        self.assertEqual(source["cast"], self.cast)
        self.assertEqual(source["source_status"], "held_draft")
        self.assertEqual(self.rerecord()["source_audit"], "not_run")

    def test_ready_verification_rejects_missing_cast_metadata(self):
        self.produce()
        path = self.day / "ready" / "receipt.json"
        receipt = json.loads(path.read_text())
        del receipt["cast"]
        path.write_bytes(podcast.json_bytes(receipt))
        with self.assertRaisesRegex(podcast.Held, "differs from the cast saved for this date"):
            podcast.verify(path.parent, DAY)

    def test_cast_review_checks_exact_labels_order_and_names(self):
        self.produce()
        review, _ = podcast.edit_script(self.day, DAY)
        original = review.read_text()
        lines = original.splitlines()
        for script, expected in (
            (original.replace("Speaker One:", "speaker One:", 1), "exact Speaker One"),
            ("\n".join([lines[1], lines[0], *lines[2:]]), "open with Speaker One"),
            (original.replace("I'm Zoey", "I'm zoey"), "introduce themselves as Zoey"),
            (original.replace("Hey Juno,", "Hey juno,"), "addresses the other host"),
            (original.replace("Today we will cover the setup, measurements, and limits.", "Let's start."), "preview"),
        ):
            with self.subTest(expected=expected):
                review.write_text(script)
                with self.assertRaisesRegex(podcast.Held, expected):
                    self.rerecord()
        self.mix.assert_called_once()

    def test_legacy_resume_still_uses_same_writer_and_audit_receipts(self):
        legacy = {key: value for key, value in self.config.items() if key != "casting"}
        self.call.side_effect = [(good_script(), "writer"), ("PASS", "audit")]
        self.mix.side_effect = RuntimeError("render failed")
        with self.assertRaisesRegex(RuntimeError, "render failed"):
            self.produce(legacy)
        with self.assertRaisesRegex(podcast.Held, "started with legacy hosts"):
            self.produce()
        self.mix.side_effect = self.fixture_mix
        ready = self.produce(legacy)
        self.assertEqual(self.produce(), ready)
        _, source = podcast.edit_script(self.day, DAY)
        self.assertNotIn("cast", ready)
        self.assertNotIn("cast", source)
        self.assertNotIn("cast", self.rerecord())
        self.assertEqual(self.call.call_count, 2)

    def test_orphan_legacy_intent_is_never_replayed_or_recast(self):
        self.day.mkdir(parents=True)
        (self.day / "writer-intent.json").write_text("{}")
        with self.assertRaisesRegex(podcast.Held, "started with legacy hosts"):
            self.produce()
        self.call.assert_not_called()
        self.mix.assert_not_called()

    def test_renderer_cli_receives_effective_cast_and_local_command_in_slot_order(self):
        with patch.object(podcast.CastCancellation, "run") as run, \
                patch.object(podcast.subprocess, "check_output", return_value=b"500"):
            self.assertEqual(podcast.render_episode({**self.config, "cast": self.cast},
                             self.root / "script.txt", self.root / "episode.mp3", "Fixture", 1500), 500)
        command = run.call_args.args[0]
        slot = command.index("--cast")
        self.assertEqual(command[slot + 1:slot + 3], ["Zoey", "Juno"])
        self.assertEqual(json.loads(command[command.index("--voice-renderer-json") + 1]),
                         self.config["voice_renderer"])
        self.assertNotIn("--named-hosts", command)
