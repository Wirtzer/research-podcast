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
FINDING = ("Threefold improvement | The source gives no such result | "
           "Describe the measured effect qualitatively")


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

    def test_hold_before_an_episode_directory_exists_keeps_its_own_reason(self):
        config = {**self.config, "profile": "document", "episode_id": "Not A Slug"}
        with self.assertRaisesRegex(podcast.Held, "episode_id") as caught:
            podcast.produce(config, DAY, call=self.writer, mix=self.mix, inspect=lambda _: PASS)
        self.assertTrue(any("hold record was not written" in note for note in caught.exception.__notes__))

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

    def test_audit_without_findings_does_not_render_or_retry(self):
        for index, verdict in enumerate(("HOLD", "HOLD\nNo findings available.",
                                        "HOLD\nThreefold improvement | None | N/A",
                                        f"HOLD\n```\n{FINDING}\n```")):
            with self.subTest(verdict=verdict):
                self.config["output_dir"] = str(self.root / str(index))
                self.writer.reset_mock()
                self.writer.side_effect = [(good_script(), "writer-fixture"), (verdict, "audit-fixture")]
                for _ in range(2):
                    with self.assertRaisesRegex(podcast.Held, "audit did not pass"):
                        self.run_episode()
                self.assertEqual(self.writer.call_count, 2)
                self.mix.assert_not_called()

    def test_audit_findings_reach_writer_and_only_the_approved_revision_renders(self):
        original = good_script().replace("a small effect", "a threefold improvement", 1)
        revised = good_script()
        self.writer.side_effect = [
            (original, "writer-original"), (f"HOLD\n{FINDING}", "audit-original"),
            (revised, "writer-revised"), ("PASS", "audit-revised"),
        ]

        result = self.run_episode()

        self.assertEqual(self.writer.call_count, 4)
        rewrite_prompt = self.writer.call_args_list[2].args[1]
        self.assertIn(FINDING, rewrite_prompt)
        self.assertIn("a threefold improvement", rewrite_prompt)
        self.assertIn("Synthetic evidence only", rewrite_prompt)
        self.assertIn(revised, self.writer.call_args_list[3].args[1])
        self.assertEqual(result["writer_id"], "writer-revised")
        self.assertEqual(result["audit_id"], "audit-revised")
        ready = Path(self.config["output_dir"]) / DAY / "ready"
        self.assertEqual((ready / "script.txt").read_text(), revised)
        self.mix.assert_called_once()
        self.assertEqual(self.run_episode(), result)
        self.assertEqual(self.writer.call_count, 4)

    def test_long_but_well_formed_audit_findings_still_reach_the_rewrite(self):
        original = good_script().replace("a small effect", "a threefold improvement", 1)
        lines = [f"Passage {index} {'quoted context ' * 22}| The source gives no such result {index} | "
                 f"Describe the measured effect {'with care ' * 12}qualitatively" for index in range(5)]
        findings = "\n".join(lines)
        self.assertGreater(len(findings.encode()), podcast.MAX_AUDIT_FINDINGS_BYTES)
        self.writer.side_effect = [
            (original, "writer-original"), (f"HOLD\n{findings}", "audit-original"),
            (good_script(), "writer-revised"), ("PASS", "audit-revised"),
        ]

        result = self.run_episode()

        self.assertEqual(self.writer.call_count, 4)
        rewrite_prompt = self.writer.call_args_list[2].args[1]
        for line in lines:
            self.assertIn(line, rewrite_prompt)
        self.assertEqual(result["audit_id"], "audit-revised")
        self.mix.assert_called_once()

    def test_one_finding_over_the_requested_count_still_reaches_the_rewrite(self):
        original = good_script().replace("a small effect", "a threefold improvement", 1)
        lines = [f"Passage {index} | The source gives no such result {index} | Describe it qualitatively"
                 for index in range(podcast.MAX_AUDIT_FINDINGS_LINES + 1)]
        self.writer.side_effect = [
            (original, "writer-original"), ("HOLD\n" + "\n".join(lines), "audit-original"),
            (good_script(), "writer-revised"), ("PASS", "audit-revised"),
        ]

        result = self.run_episode()

        rewrite_prompt = self.writer.call_args_list[2].args[1]
        for line in lines:
            self.assertIn(line, rewrite_prompt)
        self.assertEqual(result["audit_id"], "audit-revised")

    def test_runaway_finding_count_holds_with_a_specific_reason(self):
        lines = [f"Passage {index} | The source gives no such result | Describe it qualitatively"
                 for index in range(podcast.AUDIT_FINDINGS_CEILING_LINES + 1)]
        self.writer.side_effect = [(good_script(), "writer-original"), ("HOLD\n" + "\n".join(lines), "audit-original")]

        with self.assertRaisesRegex(podcast.Held, "too many findings"):
            self.run_episode()

        self.assertEqual(self.writer.call_count, 2)
        self.mix.assert_not_called()

    def test_runaway_audit_findings_hold_with_a_specific_reason(self):
        finding = f"Passage {'x' * podcast.AUDIT_FINDINGS_CEILING_BYTES} | The source gives no such result | Describe it qualitatively"
        self.writer.side_effect = [(good_script(), "writer-original"), (f"HOLD\n{finding}", "audit-original")]

        with self.assertRaisesRegex(podcast.Held, "too long"):
            self.run_episode()

        self.assertEqual(self.writer.call_count, 2)
        self.mix.assert_not_called()

    def test_each_hold_reason_is_appended_to_the_episode_record(self):
        self.writer.side_effect = [(good_script(), "writer-original"), ("HOLD", "audit-original")]
        for _ in range(2):
            with self.assertRaises(podcast.Held) as raised:
                self.run_episode()

        record = Path(self.config["output_dir"]) / DAY / "holds.jsonl"
        reasons = [json.loads(line)["reason"] for line in record.read_text().splitlines()]
        self.assertEqual(reasons, [str(raised.exception)] * 2)
        self.assertEqual(record.stat().st_mode & 0o777, 0o600)

    def test_an_unwritable_hold_record_keeps_the_original_hold(self):
        self.writer.side_effect = [(good_script(), "writer-original"), ("HOLD", "audit-original")]
        day_dir = Path(self.config["output_dir"]) / DAY
        day_dir.mkdir(parents=True)
        (day_dir / "holds.jsonl").symlink_to(self.root / "elsewhere")

        with self.assertRaisesRegex(podcast.Held, "supplied no revision findings") as raised:
            self.run_episode()

        self.assertIn("hold record was not written", raised.exception.__notes__[0])
        self.assertFalse((self.root / "elsewhere").exists())

    def test_later_rounds_carry_every_earlier_finding_to_writer_and_audit(self):
        first = "Threefold improvement | The source gives no such result | Describe the effect qualitatively"
        second = "Weather segment | The forecast provider is named aloud | Speak the forecast without the provider"
        drafts = [good_script().replace("a small effect", f"a {size} improvement", 1)
                  for size in ("threefold", "twofold")]
        self.writer.side_effect = [
            (drafts[0], "writer-1"), (f"HOLD\n{first}", "audit-1"),
            (drafts[1], "writer-2"), (f"HOLD\n{second}", "audit-2"),
            (good_script(), "writer-3"), ("PASS", "audit-3"),
        ]

        result = self.run_episode()

        prompts = [call.args[1] for call in self.writer.call_args_list]
        self.assertNotIn("Earlier audit rounds", prompts[1])
        self.assertIn(first, prompts[3])
        self.assertIn("Earlier audit rounds", prompts[3])
        self.assertIn(first, prompts[4])
        self.assertIn(second, prompts[4])
        self.assertIn(first, prompts[5])
        self.assertIn(second, prompts[5])
        self.assertTrue(prompts[5].endswith(good_script()))
        self.assertEqual(result["audit_attempt"], 2)
        self.mix.assert_called_once()
        day_dir = Path(self.config["output_dir"]) / DAY
        self.assertEqual(podcast.recorded_audit_findings(day_dir, 2), [first, second])
        final_audit = json.loads((day_dir / "audit-attempts" / "2" / "audit.json").read_text())
        rebuilt = podcast.follow_up_audit_request(prompts[1].removesuffix(drafts[0]), [first, second])
        self.assertEqual(final_audit["request_sha256"], podcast.sha((rebuilt + good_script()).encode()))

    def test_render_retry_reuses_the_approved_rewrite_and_audit(self):
        original = good_script().replace("a small effect", "a threefold improvement", 1)
        self.writer.side_effect = [
            (original, "writer-original"), (f"HOLD\n{FINDING}", "audit-original"),
            (good_script(), "writer-revised"), ("PASS", "audit-revised"),
        ]
        self.mix.side_effect = RuntimeError("local rendering did not complete")

        with self.assertRaisesRegex(RuntimeError, "local rendering"):
            self.run_episode()
        self.mix.side_effect = self.fake_mix
        result = self.run_episode()

        self.assertEqual(self.writer.call_count, 4)
        self.assertEqual(result["audit_id"], "audit-revised")
        self.assertEqual(result["audit_attempt"], 1)

    def test_a_draft_that_breaks_turn_order_is_rewritten_before_the_audit_sees_it(self):
        lines = good_script().splitlines()
        repeated = "\n".join(lines[:8] + [lines[7]] + lines[8:])
        self.writer.side_effect = [
            (repeated, "writer-repeated"), (good_script(), "writer-fixed"), ("PASS", "audit-fixed"),
        ]
        self.mix.side_effect = RuntimeError("local rendering did not complete")

        with self.assertRaisesRegex(RuntimeError, "local rendering"):
            self.run_episode()
        self.mix.side_effect = self.fake_mix
        result = self.run_episode()

        self.assertEqual(self.writer.call_count, 3)
        rewrite_prompt = self.writer.call_args_list[1].args[1]
        self.assertIn("Genie speaks twice in a row", rewrite_prompt)
        self.assertIn("Synthetic evidence only", rewrite_prompt)
        audit_request = self.writer.call_args_list[2].args[1]
        self.assertNotIn("twice in a row", audit_request)
        self.assertEqual(result["writer_id"], "writer-fixed")
        self.assertEqual(result["audit_attempt"], 1)
        self.assertEqual(self.run_episode(), result)
        self.assertEqual(self.writer.call_count, 3)

    def test_recorded_findings_rebuild_the_passing_audit_request_after_a_format_rewrite(self):
        lines = good_script().splitlines()
        repeated = "\n".join(lines[:8] + [lines[7]] + lines[8:])
        revised = good_script().replace("a small effect", "a modest effect", 1)
        self.writer.side_effect = [
            (repeated, "writer-repeated"), (good_script(), "writer-fixed"), (f"HOLD\n{FINDING}", "audit-1"),
            (revised, "writer-revised"), ("PASS", "audit-2"),
        ]

        result = self.run_episode()

        archive = Path(self.config["output_dir"]) / DAY
        self.assertEqual(result["audit_attempt"], 2)
        self.assertEqual(podcast.recorded_audit_findings(archive, 2), [FINDING])
        passing_request = self.writer.call_args_list[4].args[1]
        audit = json.loads((archive / "audit-attempts" / "2" / "audit.json").read_text())
        self.assertEqual(audit["request_sha256"], podcast.sha(passing_request.encode()))
        self.assertTrue(passing_request.endswith(revised))
        rebuilt = podcast.follow_up_audit_request(
            passing_request.removesuffix(revised).split(podcast.FOLLOW_UP_AUDIT)[0] + podcast.AUDIT_DIALOGUE_MARKER,
            podcast.recorded_audit_findings(archive, 2))
        self.assertEqual(podcast.sha((rebuilt + revised).encode()), audit["request_sha256"])

    def test_a_one_host_draft_is_rewritten_like_any_other_format_failure(self):
        one_host = "\n".join(line for line in good_script().splitlines() if line.startswith("Samantha:"))
        self.writer.side_effect = [
            (one_host, "writer-one-host"), (good_script(), "writer-fixed"), ("PASS", "audit-fixed"),
        ]

        result = self.run_episode()

        self.assertIn("Format check: ", self.writer.call_args_list[1].args[1])
        self.assertEqual(result["writer_id"], "writer-fixed")

    def test_a_draft_that_keeps_breaking_turn_order_holds_with_the_specific_reason(self):
        lines = good_script().splitlines()
        repeated = "\n".join(lines[:8] + [lines[7]] + lines[8:])
        self.writer.side_effect = [
            (repeated, "writer-1"), (repeated + " ", "writer-2"), (repeated + "  ", "writer-3"),
        ]

        with self.assertRaisesRegex(podcast.Held, "Genie speaks twice in a row"):
            self.run_episode()

        self.assertEqual(self.writer.call_count, 3)
        self.mix.assert_not_called()

    def test_audit_revisions_stop_after_two_rewrites_across_runs(self):
        original = good_script().replace("a small effect", "a threefold improvement", 1)
        second = original.replace("threefold", "tenfold", 1)
        third = original.replace("threefold", "hundredfold", 1)
        findings = "HOLD\nReported improvement | The source does not give a multiplier | Describe the effect qualitatively"
        self.writer.side_effect = [
            (original, "writer-1"), (findings, "audit-1"),
            (second, "writer-2"), (findings, "audit-2"),
            (third, "writer-3"), (findings, "audit-3"),
        ]

        for _ in range(2):
            with self.assertRaisesRegex(podcast.Held, "audit did not pass.*revision"):
                self.run_episode()

        self.assertEqual(self.writer.call_count, 6)
        self.mix.assert_not_called()
        archive = Path(self.config["output_dir"]) / DAY
        self.assertFalse((archive / "ready").exists())
        editable, source = podcast.edit_script(archive, DAY)
        self.assertEqual(editable.read_text(), third)
        self.assertEqual(source["source_status"], "held_draft")
        self.assertEqual(source["draft_attempt"], 2)
        editable.write_text(good_script())
        self.assertEqual(podcast.edit_script(archive, DAY), (editable, source))
        manual = podcast.rerecord(self.config, archive, DAY, mix=self.mix, inspect=lambda _: PASS)
        self.assertEqual(manual["base_script_sha256"], podcast.sha(third.encode()))
        self.assertEqual(manual["source_audit"], "not_run")
        self.assertEqual(self.writer.call_count, 6)

    def test_ambiguous_rewrite_and_reaudit_are_each_held_without_replay(self):
        original = good_script().replace("a small effect", "a threefold improvement", 1)
        findings = f"HOLD\n{FINDING}"
        for ambiguous_stage in ("writer", "audit"):
            with self.subTest(stage=ambiguous_stage):
                self.config["output_dir"] = str(self.root / ambiguous_stage)
                settled = [(original, "writer-1"), (findings, "audit-1")]
                if ambiguous_stage == "audit":
                    settled.append((good_script(), "writer-2"))
                self.writer.reset_mock()
                self.writer.side_effect = [*settled, TimeoutError("response lost")]
                with self.assertRaises(TimeoutError):
                    self.run_episode()
                with self.assertRaisesRegex(podcast.Held, "attempted without a settled result"):
                    self.run_episode()
                self.assertEqual(self.writer.call_count, len(settled) + 1)
                self.mix.assert_not_called()

    def test_reused_auditor_response_holds_before_requesting_a_rewrite(self):
        self.writer.side_effect = [
            (good_script(), "shared-response"),
            (f"HOLD\n{FINDING}", "shared-response"),
        ]
        with self.assertRaises(podcast.Held):
            self.run_episode()
        self.assertEqual(self.writer.call_count, 2)
        self.mix.assert_not_called()

    def test_an_unchanged_rewrite_cannot_get_a_second_chance_to_pass(self):
        original = good_script().replace("a small effect", "a threefold improvement", 1)
        self.writer.side_effect = [
            (original, "writer-original"), (f"HOLD\n{FINDING}", "audit-original"),
            (original, "writer-revised"), ("PASS", "audit-revised"),
        ]

        with self.assertRaisesRegex(podcast.Held, "matches an earlier draft"):
            self.run_episode()

        self.assertEqual(self.writer.call_count, 3)
        self.mix.assert_not_called()

    def test_a_later_attempt_with_missing_predecessor_holds_without_replay(self):
        self.writer.side_effect = [(good_script(), "writer-1"), ("HOLD", "audit-1")]
        with self.assertRaisesRegex(podcast.Held, "audit did not pass"):
            self.run_episode()
        archive = Path(self.config["output_dir"]) / DAY
        (archive / "audit-attempts" / "2").mkdir(parents=True, mode=0o700)

        with self.assertRaisesRegex(podcast.Held, "without its predecessor receipts"):
            self.run_episode()

        self.assertEqual(self.writer.call_count, 2)
        self.mix.assert_not_called()

    def test_audit_intent_prevents_replaying_a_missing_writer(self):
        original = good_script().replace("a small effect", "a threefold improvement", 1)
        for attempt in (0, 1):
            with self.subTest(attempt=attempt):
                self.config["output_dir"] = str(self.root / str(attempt))
                archive = Path(self.config["output_dir"]) / DAY
                stage = archive / "audit-attempts" / "1" if attempt else archive
                settled = [(original, "writer-1")]
                if attempt:
                    settled.extend([(f"HOLD\n{FINDING}", "audit-1"), (good_script(), "writer-2")])
                self.writer.reset_mock()
                self.writer.side_effect = [*settled, TimeoutError("audit response lost")]
                with self.assertRaises(TimeoutError):
                    self.run_episode()
                (stage / "writer.json").unlink()
                (stage / "writer-intent.json").unlink()

                with self.assertRaisesRegex(podcast.Held, "audit attempt exists without its writer receipt"):
                    self.run_episode()

                self.assertEqual(self.writer.call_count, len(settled) + 1)
                self.mix.assert_not_called()

    def seed_pre_policy_episode(self, verdict):
        # Captured from a settled draft and audit on main before bounded-audit support.
        day = Path(self.config["output_dir"]) / DAY
        day.mkdir(parents=True)
        script = good_script()
        records = {
            "identity.json": {
                "date": DAY,
                "paper_sha256": "6fbd4f2c124695fdd0379c23e4aedf35c12df67634c16a525ba40bf7c8d3dac6",
                "prompt_sha256": "dccbd11d5fda7a09c0e70563cd1545d13dcca34a0cfb6f7fe7696ba960b7293f",
                "writer_model": self.config["writer_model"],
            },
            "writer.json": {
                "provider_id": "writer-fixture", "text": script,
                "request_sha256": "f036c915774ad25f6569db8cab2b5d656cd145fb786d4eff56a2ab72f292d67a",
                "text_sha256": "c8bb4d5067b1990c32de5df0c201851a99da29963814747d978a2b8136697448",
            },
            "audit.json": {
                "provider_id": "audit-fixture", "text": verdict,
                "request_sha256": "6ee4fc2be7c93f70d3d083dc580231b05c724f58f8eed124e737910ca210f98b",
                "text_sha256": podcast.sha(verdict.encode()),
            },
        }
        for name, record in records.items():
            (day / name).write_bytes(podcast.json_bytes(record))
        return day

    def test_pre_policy_pass_can_resume_and_an_existing_review_stays_on_its_original(self):
        day = self.seed_pre_policy_episode("PASS")
        review = day / "review"
        review.mkdir()
        original = good_script()
        (review / "script.txt").write_text(original)
        (review / "source.json").write_bytes(podcast.json_bytes({
            "date": DAY, "origin": "draft", "base_script_sha256": podcast.sha(original.encode()),
            "title": "Research podcast", "source_status": "settled_draft",
        }))

        self.assertEqual(self.run_episode()["audit_id"], "audit-fixture")
        self.writer.assert_not_called()
        editable, _ = podcast.edit_script(day, DAY)
        self.assertEqual(editable.read_text(), original)
        revision = podcast.rerecord(self.config, day, DAY, mix=self.mix, inspect=lambda _: PASS)
        self.assertEqual(revision["source_audit"], "not_run")

    def test_pre_policy_hold_does_not_start_the_new_rewrite_loop(self):
        self.seed_pre_policy_episode(f"HOLD\n{FINDING}")
        with self.assertRaisesRegex(podcast.Held, "audit did not pass"):
            self.run_episode()
        self.writer.assert_not_called()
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
        self.writer.side_effect = [(f"Genie: I will read this alone{'.' * (attempt + 1)}", f"writer-{attempt}")
                                   for attempt in range(3)]
        with self.assertRaisesRegex(podcast.Held, "needs both hosts"):
            self.run_episode()
        self.assertEqual(self.writer.call_count, 3)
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
