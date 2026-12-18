import contextlib
import io
import json
import os
import re
from pathlib import Path
import shutil
import stat
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

import episode_sources
import podcast
from test_casting_workflow import cast_script
from test_workflow import DAY, PASS, good_script
from turn_cache import runtime_fingerprint


def short_script():
    question = "what did the document say and which example makes the idea clearest? "
    explanation = "The document describes an ordinary process and uses a preprint to explain the background. "
    turns = ["Samantha: Hi, I'm Samantha.", "Genie: And I'm Genie."]
    for index in range(4):
        prefix = ("Today we'll cover the process and its supporting examples. ", "Hey Genie, ", "", "")[index]
        turns.extend([f"Samantha: {prefix}{question * 5}", f"Genie: {explanation * 5}"])
    return "\n".join(line.rstrip() for line in turns)


def shared_script():
    """A briefing fixture where the co-host also asks questions and the lead carries most of the news,
    as the shared-hosting style requires."""
    lines = short_script().splitlines()
    for index in (2, 4, 6, 8):
        lines[index] += " Riders on the early routes will also see more frequent trains and shorter waits each morning."
    for index in (-1, -3):
        lines[index] += " What stands out to you?"
    return "\n".join(lines)


def cast_briefing(script, prefix="It's Friday, January second. And this is your Daily Briefing."):
    return (script.replace("Today we'll cover the process and its supporting examples.",
                           prefix + " Here's what's changing for commuters.")
            .replace("Samantha:", "Speaker One:").replace("Genie:", "Speaker Two:")
            .replace("Samantha", "Zoey").replace("Genie", "Juno"))


def briefing_packet():
    return {"date": DAY, "profile": "newsletter", "title": "Test newsletter",
            "text": "The transit agency reported a new schedule.", "topics": [], "opening_format": "daily-briefing-v1",
            "context": {"weather": {"status": "unavailable"}, "markets": {"status": "unavailable"}}}


class EpisodeProfileTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.root = Path(scratch.name)
        self.document = self.root / "original-private-path.md"
        self.document.write_text("# First heading\nAn original private source detail.\n")
        self.config = {"profile": "document", "document_path": str(self.document), "episode_id": "first-brief",
                       "document_title": "Original document", "allow_source_in_writer": True,
                       "output_dir": str(self.root / "episodes"), "writer_model": "fixture-model"}
        self.call = Mock(side_effect=self.writer)
        self.mix = Mock(side_effect=self.render)

    @staticmethod
    def writer(_config, prompt, _nonce):
        return ("PASS", "audit") if prompt.startswith("Audit") else (short_script(), "writer")

    @staticmethod
    def render(_config, script, audio, _title, _words):
        audio.write_bytes(script.read_bytes() + b" mock audio")
        return 100

    def run_episode(self, config=None):
        return podcast.produce(config or self.config, DAY, call=self.call, mix=self.mix, inspect=lambda _: PASS)

    def test_research_default_and_explicit_profile_preserve_old_prompt_and_identity_bytes(self):
        paper = {"date": DAY, "id": "2601.00001", "title": "Synthetic research example",
                 "url": "https://arxiv.org/abs/2601.00001", "text": "Synthetic evidence only. " * 60}
        (self.root / f"{DAY}.json").write_text(json.dumps(paper))
        for cast, hashes in (
            (None, ("f036c915774ad25f6569db8cab2b5d656cd145fb786d4eff56a2ab72f292d67a",
                    "6ee4fc2be7c93f70d3d083dc580231b05c724f58f8eed124e737910ca210f98b")),
            ({"speaker_one": "Zoey", "speaker_two": "Juno"},
             ("2915ad5fb3f6fec5198ff90514d2ccbcf48ed9b2655b1c261be5eac5b9de2a22",
              "00846307aac7a8cf7348916a7a808270f37ca0caa03e211c037caa58e30dc825")),
        ):
            with self.subTest(cast=cast):
                output = self.root / ("cast" if cast else "legacy")
                config = {"paper_dir": str(self.root), "output_dir": str(output), "writer_model": "fixture-model"}
                script = good_script()
                identity = {"date": DAY, "writer_model": "fixture-model",
                            "paper_sha256": "6fbd4f2c124695fdd0379c23e4aedf35c12df67634c16a525ba40bf7c8d3dac6",
                            "prompt_sha256": "dccbd11d5fda7a09c0e70563cd1545d13dcca34a0cfb6f7fe7696ba960b7293f"}
                if cast:
                    config.update(casting=cast, voice_renderer=["voice-fixture"])
                    identity.update(cast=cast, host_names={"Speaker One": "Zoey", "Speaker Two": "Juno"})
                    script = cast_script("Zoey", "Juno")
                day = output / DAY
                day.mkdir(parents=True)
                (day / "identity.json").write_bytes(podcast.json_bytes(identity))
                self.call.reset_mock()
                self.call.side_effect = [(script, "writer"), ("PASS", "audit")]
                self.mix.side_effect = RuntimeError("local failure")
                with self.assertRaisesRegex(RuntimeError, "local failure"):
                    self.run_episode(config)
                seen = tuple(podcast.sha(call.args[1].encode()) for call in self.call.call_args_list)
                self.assertEqual(seen, hashes)
                self.assertEqual((output / DAY / "identity.json").read_bytes(), podcast.json_bytes(identity))
                self.assertFalse((output / DAY / "source.json").exists())
                self.mix.side_effect = self.render
                receipt = self.run_episode({**config, "profile": "research"})
                self.assertNotIn("profile", receipt)
                self.assertEqual(receipt["paper_id"], paper["id"])
                self.assertEqual(self.call.call_count, 2)

    def test_document_snapshot_resumes_after_upstream_input_changes_and_stays_private(self):
        day = Path(self.config["output_dir"], "document", DAY, "first-brief")
        self.mix.side_effect = RuntimeError("local failure")
        with self.assertRaisesRegex(RuntimeError, "local failure"):
            self.run_episode()
        snapshot = day / "source.json"
        digest = podcast.sha(snapshot.read_bytes())
        self.assertEqual(stat.S_IMODE(snapshot.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(day.stat().st_mode), 0o700)
        for filename in ("identity.json", "writer-intent.json", "writer.json", "audit-intent.json", "audit.json"):
            self.assertEqual(json.loads((day / filename).read_text())["source_sha256"], digest)
        self.document.write_text("A different document body.")
        self.mix.side_effect = self.render
        receipt = self.run_episode({**self.config, "allow_source_in_writer": False})
        self.assertEqual(self.call.call_count, 2)
        self.assertEqual(receipt["source_sha256"], digest)
        self.assertNotIn("paper_id", receipt)
        for call in self.call.call_args_list:
            self.assertIn("An original private source detail", call.args[1])
            self.assertNotIn(str(self.document), call.args[1])
            self.assertNotIn("input_sha256", call.args[1])
            self.assertNotIn("public paper", call.args[1])
        second = self.run_episode({**self.config, "episode_id": "second-brief"})
        self.assertNotEqual(second["source_sha256"], digest)
        self.assertEqual(second["episode_id"], "second-brief")
        shutil.copytree(day, day.with_name("misplaced"))
        with self.assertRaisesRegex(podcast.Held, "archive location"):
            self.run_episode({**self.config, "episode_id": "misplaced"})
        with snapshot.open("ab") as stream:
            stream.write(b" ")
        with self.assertRaisesRegex(podcast.Held, "differs from the episode identity"):
            podcast.verify(day / "ready", DAY)

    def test_snapshot_tampering_during_audio_render_holds_before_publication(self):
        day = podcast.episode_directory(self.config, DAY)

        def tamper_and_render(*args):
            (day / "source.json").write_text("Changed during rendering")
            return self.render(*args)

        self.mix.side_effect = tamper_and_render
        with self.assertRaisesRegex(podcast.Held, "differs from the episode identity"):
            self.run_episode()
        self.assertFalse((day / "ready").exists())

    def test_only_explicit_consent_can_allow_each_provider_request(self):
        self.config["allow_source_in_writer"] = "true"
        with self.assertRaisesRegex(podcast.Held, "allow_source_in_writer"):
            self.run_episode()
        day = podcast.episode_directory(self.config, DAY)
        self.assertFalse((day / "writer-intent.json").exists())
        self.call.assert_not_called()

        def revoke_after_writer(config, prompt, nonce):
            config["allow_source_in_writer"] = False
            return self.writer(config, prompt, nonce)

        self.config["allow_source_in_writer"] = True
        self.call.side_effect = revoke_after_writer
        with self.assertRaisesRegex(podcast.Held, "allow_source_in_writer"):
            self.run_episode()
        self.assertEqual(self.call.call_count, 1)
        self.assertTrue((day / "writer.json").exists())
        self.assertFalse((day / "audit-intent.json").exists())
        self.config["allow_source_in_writer"] = True
        self.call.side_effect = self.writer
        self.run_episode()
        self.assertEqual(self.call.call_count, 2)

    def test_recover_snapshot_created_before_identity_but_hold_an_orphaned_intent(self):
        day = podcast.episode_directory(self.config, DAY)
        store = podcast.store

        def stop_before_identity(path, raw):
            if path.name == "identity.json":
                raise RuntimeError("stopped before identity")
            store(path, raw)

        with patch.object(podcast, "store", side_effect=stop_before_identity):
            with self.assertRaisesRegex(RuntimeError, "stopped before identity"):
                self.run_episode()
        self.call.assert_not_called()
        snapshot = day / "source.json"
        original = snapshot.read_bytes()
        snapshot.write_bytes(original + b" ")
        with self.assertRaisesRegex(podcast.Held, "source snapshot differs"):
            self.run_episode()
        self.call.assert_not_called()
        snapshot.write_bytes(original)
        self.run_episode()
        self.assertEqual(self.call.call_count, 2)
        other = {**self.config, "episode_id": "other-brief"}
        other_day = podcast.episode_directory(other, DAY)
        other_day.mkdir(mode=0o700)
        (other_day / "writer-intent.json").write_text("{}")
        with self.assertRaisesRegex(podcast.Held, "identity is missing"):
            self.run_episode(other)
        self.assertEqual(self.call.call_count, 2)

    def test_newsletter_uses_ordered_topic_evidence_and_explicit_context_status(self):
        config = {**self.config, "profile": "newsletter"}
        topics = [{"topic_id": tag, "canonical_title": title,
                   "evidence": [{"source_id": f"source-{tag}", "contribution": f"Evidence on {title}"}]}
                  for tag, title in (("b", "First topic"), ("a", "Second topic"))]
        packet = {"date": DAY, "profile": "newsletter", "title": "Morning newsletter", "text": "Fixture synopsis.",
                  "topics": topics, "context": {"weather": {"status": "unavailable"},
                                                "markets": {"status": "unavailable"}},
                  "provenance": {"run_id": "private producer receipt"}}
        self.mix.side_effect = RuntimeError("local failure")
        with patch.object(episode_sources, "load_source", return_value=packet) as load_source:
            with self.assertRaisesRegex(RuntimeError, "local failure"):
                self.run_episode(config)
        load_source.assert_called_once_with(config, DAY, "newsletter")
        day = Path(config["output_dir"], "newsletter", DAY)
        self.mix.side_effect = self.render
        with patch.object(episode_sources, "load_source", side_effect=AssertionError("reload of pinned source")):
            receipt = self.run_episode(config)
        self.assertEqual(podcast.verify(day / "ready", DAY), receipt)
        self.assertEqual((day / "source.json").read_bytes(), podcast.json_bytes(packet))
        writer, audit = (call.args[1] for call in self.call.call_args_list)
        self.assertEqual(podcast.sha(writer.encode()),
                         "d76ae98f7ac31f300079e4b4fd13b03e2bb02d10b5f17d89ab3cdd29232a39ae")
        self.assertIn("HOLD on the first line", audit)
        self.assertIn("Passage | Problem | Correction", audit)
        self.assertIn("then cover weather, then markets", writer)
        self.assertIn("weather, markets, and every topic in checklist order", audit)
        for prompt in writer, audit:
            self.assertLess(prompt.index("First topic"), prompt.index("Second topic"))
            self.assertIn('"weather": {"status": "unavailable"}', prompt)
            self.assertIn('"markets": {"status": "unavailable"}', prompt)
            self.assertNotIn("private producer receipt", prompt)
        podcast.edit_script(day, DAY)
        revision = podcast.rerecord(config, day, DAY, mix=self.mix, inspect=lambda _: PASS)
        self.assertEqual(revision["source_sha256"], receipt["source_sha256"])

    def test_newsletter_rewrite_reuses_the_pinned_evidence_and_cast(self):
        cast = {"speaker_one": "Zoey", "speaker_two": "Juno"}
        config = {**self.config, "profile": "newsletter", "casting": cast, "voice_renderer": ["voice-fixture"]}
        packet = {"date": DAY, "profile": "newsletter", "title": "Morning newsletter", "text": "Fixture synopsis.",
                  "topics": [], "opening_format": "daily-briefing-v1",
                  "context": {"weather": {"status": "unavailable"}, "markets": {"status": "unavailable"}},
                  "provenance": {"run_id": "private producer receipt"}}
        revised = (shared_script().replace("Today we'll cover the process and its supporting examples.",
                    "It's Friday, January second. And this is your Daily Briefing. How are morning commuters adapting?")
                    .replace("Samantha:", "Speaker One:").replace("Genie:", "Speaker Two:")
                    .replace("Samantha", "Zoey").replace("Genie", "Juno"))
        original = revised.replace("an ordinary process", "a snow emergency", 1)
        findings = "Snow emergency | The source lacks a forecast | Say that the forecast is unavailable"
        self.call.side_effect = [(original, "writer-1"), (f"HOLD\n{findings}", "audit-1"),
                                 (revised, "writer-2"), ("PASS", "audit-2")]

        with patch.object(episode_sources, "load_source", return_value=packet) as load_source:
            receipt = self.run_episode(config)

        load_source.assert_called_once_with(config, DAY, "newsletter")
        _, first_audit, writer, second_audit = (call.args[1] for call in self.call.call_args_list)
        for prompt in (first_audit, writer, second_audit):
            self.assertIn('"weather": {"status": "unavailable"}', prompt)
            self.assertNotIn("private producer receipt", prompt)
        self.assertIn(findings, writer)
        self.assertIn(revised, second_audit)
        self.assertEqual(receipt["cast"], cast)
        self.assertEqual(receipt["audit_id"], "audit-2")
        self.assertEqual(receipt["audit_attempt"], 1)

    def test_daily_briefing_audit_returns_invented_doubt_for_rewrite(self):
        config = {**self.config, "profile": "newsletter"}
        packet = briefing_packet()
        packet["text"] += " The agency did not say when the holiday routes will change."
        script = shared_script().replace(
            "Today we'll cover the process and its supporting examples.",
            "It's Friday, January second. And this is your Daily Briefing. Here's what's changing for commuters.",
        )
        handoff = "Hey Genie, what did the document say and which example makes the idea clearest?"
        question = "Hey Genie, what does the new schedule mean for commuters?"
        doubt = "Hey Genie, do we think it's true when only one person says it?"
        caveat = "The transit agency reported a new schedule. It did not say when the holiday routes will change."
        revised = script.replace(handoff, question, 1).replace("Genie: The document describes",
                                                               f"Genie: {caveat} The document describes", 1)
        first = revised.replace(question, doubt, 1)
        finding = "Do we think it's true | The hosts introduce doubt about the reported claim | Ask what changes for commuters"

        def provider(_config, prompt, _nonce):
            if prompt.startswith("Audit"):
                criteria, dialogue = prompt.split("\n\nDialogue for audit:\n", 1)
                self.assertIn("Hold invented skepticism", criteria)
                self.assertIn("Preserve uncertainty stated in the source", criteria)
                self.assertIn(caveat, dialogue)
                self.mix.assert_not_called()
                if doubt in dialogue:
                    return f"HOLD\n{finding}", "audit-1"
                self.assertIn(question, dialogue)
                return "PASS", "audit-2"
            self.assertIn("Summarize what was reported", prompt)
            self.assertIn("Clarify what happened", prompt)
            self.assertNotIn("asks at least three questions", prompt)
            if "Revise the prior dialogue" in prompt:
                self.assertIn(finding, prompt)
                return revised, "writer-2"
            return first, "writer-1"

        self.call.side_effect = provider
        with patch.object(episode_sources, "load_source", return_value=packet):
            receipt = self.run_episode(config)
        day = podcast.episode_directory(config, DAY)
        self.assertEqual(receipt["audit_attempt"], 1)
        self.assertEqual((day / "ready/script.txt").read_text(), revised)
        self.mix.assert_called_once()

    def test_started_daily_briefing_preserves_exact_writer_and_audit_prompts(self):
        config = {**self.config, "profile": "newsletter"}
        packet = briefing_packet()
        day = podcast.episode_directory(config, DAY)
        day.mkdir(mode=0o700, parents=True)
        with patch.object(episode_sources, "load_source", return_value=packet):
            _, binding = podcast.pin_episode_source(day, config, DAY, {"profile": "newsletter"}, None)
        identity = {**binding, "date": DAY, "writer_model": config["writer_model"], "audit_policy": podcast.AUDIT_POLICY,
                    "prompt_sha256": "3890b02d9510858ee8e586ecede41b2014c2dbdde7c78c452b1d4c8f1dcb2624"}
        (day / "identity.json").write_bytes(podcast.json_bytes(identity))
        script = short_script().replace(
            "Today we'll cover the process and its supporting examples.",
            "It's Friday, January second. And this is your Daily Briefing. Here's what's changing for commuters.",
        )
        self.call.side_effect = [(script, "writer"), ("PASS", "audit")]
        self.run_episode(config)
        writer, audit = (call.args[1] for call in self.call.call_args_list)
        self.assertEqual(podcast.sha(writer.encode()), "7120d97c121118bd1ce61a2bea3d3af55ba535e9787006de3d3a32c78aa66939")
        self.assertEqual(podcast.sha(audit.removesuffix(script).encode()),
                         "c3f0f71e941d228971336b166ac0e4d1e1ee46290879e7a2c5bc7df27db7e7ff")
        self.assertEqual((day / "identity.json").read_bytes(), podcast.json_bytes(identity))

    def test_daily_briefing_market_causes_require_same_session_evidence(self):
        separate_story = "Quarry Journal reports that officials are discussing changes to mine permits."
        later_story = "The transit agency reported a new schedule."
        market_lead = "Lithium miners gained. Basin Lithium rose 4.2 percent."
        cause = "Market Wire attributes Basin Lithium's gain to its upgraded sales forecast."
        unsupported = "Basin Lithium rose because officials are discussing mine permits."
        poisoned_finding = ("Basin Lithium | The market section lacks the cause | " + unsupported)
        forecast_finding = ("The forecast says rain | No forecast was supplied | Say the forecast is unavailable")
        evidence_marker = "\n\nSource evidence follows."

        for scenario in ("no-cause", "reported-cause", "bad-earlier-finding"):
            with self.subTest(scenario=scenario):
                reported_cause = scenario == "reported-cause"
                needs_revision = scenario == "bad-earlier-finding"
                config = {**self.config, "profile": "newsletter", "output_dir": str(self.root / scenario)}
                packet = briefing_packet()
                packet["text"] = separate_story + " " + later_story
                packet["topics"] = [
                    {"topic_id": "permits", "canonical_title": "Mine permits", "evidence": [
                        {"source_id": 1, "contribution": separate_story}]},
                    {"topic_id": "transit", "canonical_title": "New transit schedule", "evidence": [
                        {"source_id": 2, "contribution": later_story}]},
                ]
                market_summary = "Stocks were up through midday."
                packet["context"]["markets"] = {
                    "status": "available", "source": "Market Wire", "session": "intraday", "session_date": DAY,
                    "as_of": "2026-01-02T12:00:00-05:00", "summary": market_summary,
                    "lead": {"source": "Market Wire", "summary": market_lead + (" " + cause if reported_cause else "")},
                }
                lines = shared_script().splitlines()
                lines[2] = lines[2].replace(
                    "Today we'll cover the process and its supporting examples.",
                    f"{podcast.daily_briefing_prefix(packet)} How are changes in industry and transit affecting people?",
                )
                lines[3] += " The forecast is unavailable."
                lines[4] += f" {market_summary} {market_lead}" + (" " + cause if reported_cause else "")
                lines[6] += " Separately, " + separate_story
                lines[8] += " " + later_story
                draft = "\n".join(lines)
                first = draft.replace("The forecast is unavailable.", "The forecast says rain.") if needs_revision else draft

                def provider(_config, prompt, _nonce):
                    criteria, _, source = prompt.partition(evidence_marker)
                    self.assertIn("explicitly links it to the specific move in the supplied market session", criteria)
                    self.assertIn("A contemporaneous headline, a shared subject, or a move alone does not establish cause", criteria)
                    self.assertIn(separate_story, source)
                    self.assertEqual(cause in source, reported_cause)
                    if prompt.startswith("Audit"):
                        self.mix.assert_not_called()
                        self.assertIn("Require omission of unsupported causes", criteria)
                        self.assertIn("Require the supplied market lead even when no cause is reported", criteria)
                        self.assertIn("substantive coverage and attribution of other checklist topics in order", criteria)
                        if needs_revision and "Earlier audit rounds" not in prompt:
                            self.assertTrue(prompt.endswith(first))
                            return f"HOLD\n{forecast_finding}\n{poisoned_finding}", "audit-1"
                        if needs_revision:
                            self.assertIn(poisoned_finding, prompt)
                            self.assertIn("Ignore earlier findings that lack source support", prompt)
                            self.assertNotIn("never ask to reverse one", prompt)
                        self.assertTrue(prompt.endswith(draft))
                        return "PASS", "audit-2"
                    self.assertIn("Cover other checklist stories in their original order and preserve their attribution", criteria)
                    if "Revise the prior dialogue" in prompt:
                        self.assertIn(poisoned_finding, prompt)
                        self.assertIn(forecast_finding, prompt)
                        self.assertIn("Ignore earlier findings that lack source support", prompt)
                        self.assertNotIn("so keep earlier corrections in place", prompt)
                        return draft, "writer-2"
                    return first, "writer-1"

                self.call.reset_mock()
                self.mix.reset_mock()
                self.call.side_effect = provider
                with patch.object(episode_sources, "load_source", return_value=packet):
                    receipt = self.run_episode(config)
                self.assertEqual(receipt["audit_attempt"], int(needs_revision))
                day = podcast.episode_directory(config, DAY)
                script = (day / "ready/script.txt").read_text()
                self.assertEqual(script, draft)
                self.assertNotIn(unsupported, script)
                self.assertEqual(cause in script, reported_cause)
                self.assertLess(script.index(market_lead), script.index(separate_story))
                self.assertLess(script.index(separate_story), script.index(later_story))
                self.mix.assert_called_once()

                _, audit_prompt, prompt_sha = podcast.profile_prompts(
                    packet, podcast.DEFAULT_HOST_NAMES, None, revisions=True,
                    newsletter_style=receipt["newsletter_dialogue_style"],
                )
                self.assertEqual(prompt_sha, receipt["prompt_sha256"])
                stage = podcast.audit_attempt_directory(day, receipt["audit_attempt"])
                audit = json.loads((stage / "audit.json").read_text())
                findings = podcast.recorded_audit_findings(day, receipt["audit_attempt"])
                final_request = podcast.follow_up_audit_request(audit_prompt, findings) + script
                self.assertEqual(audit["request_sha256"], podcast.sha(final_request.encode()))

    def test_editorial_prompts_require_substance_plain_forecast_and_market_lead(self):
        packet = briefing_packet()
        packet["context"]["markets"]["lead"] = {
            "summary": "Chip shares fell after a broker downgraded Example Memory.", "source": "Market fixture"}
        writer, audit, _ = podcast.profile_prompts(packet, podcast.DEFAULT_HOST_NAMES, None, revisions=True)
        for prompt in (writer, audit):
            self.assertIn("Example Memory", prompt)
        self.assertIn("the essay’s thesis", writer)
        self.assertIn("Keep the forecast provider in the evidence", writer)
        self.assertIn("Stocks are down this morning", writer)
        self.assertIn("Include the supplied market lead", writer)
        self.assertIn("Hold generic caveats", audit)
        self.assertIn("Require the supplied market lead", audit)
        self.assertNotIn("Attribute the weather and market figures to their sources", writer)
        self.assertNotIn("Give the exact clock minute", writer)

    def test_new_briefing_prompt_matches_the_dialogue_gate(self):
        config = {**self.config, "profile": "newsletter"}
        packet = briefing_packet()
        script = shared_script().replace(
            "Today we'll cover the process and its supporting examples.",
            "It's Friday, January second. And this is your Daily Briefing. Here's what's changing for commuters.",
        )

        def provider(_config, prompt, _nonce):
            self.assertIn("alternate on every turn", prompt)
            self.assertIn("at least three questions", prompt)
            self.assertIn("Hold repeated coverage of the same market story" if prompt.startswith("Audit")
                          else "Markets come up once", prompt)
            self.assertIn("one host only asks questions" if prompt.startswith("Audit")
                          else "neither host only asks questions", prompt)
            if prompt.startswith("Audit the dialogue"):
                self.assertTrue(prompt.endswith(script))
                return "PASS", "audit"
            return script, "writer"

        self.call.side_effect = provider
        with patch.object(episode_sources, "load_source", return_value=packet):
            receipt = self.run_episode(config)
        self.assertEqual(receipt["newsletter_dialogue_style"], "shared-hosting-v7")
        self.assertEqual(receipt["audit_id"], "audit")

    def test_prior_editorial_style_keeps_original_prompt_fingerprints(self):
        writer, audit, digest = podcast.profile_prompts(
            briefing_packet(), podcast.DEFAULT_HOST_NAMES, None, revisions=True,
            newsletter_style="editorial-summary-v2",
        )
        self.assertEqual(digest, "224105db3089b024db88c65ce647d02cb9b07f255a181b2ad577d0439e868cef")
        self.assertEqual(podcast.sha(writer.encode()), "051ec00121d4cfceb32daa6421c87ab3af837a98cf053643cd48e19f562a2a14")
        self.assertEqual(podcast.sha(audit.encode()), "2ac66a88c5c7c8bcf1ea3f1e2794283c66070ba383b0a4dc5e138190b7afc866")

    def test_exchange_style_keeps_original_prompt_fingerprints(self):
        cast = {"speaker_one": "Zoey", "speaker_two": "Juno"}
        _, _, digest = podcast.profile_prompts(briefing_packet(), podcast.cast_names(cast), cast, revisions=True,
                                               newsletter_style="editorial-summary-v3")
        self.assertEqual(digest, "a20d884008aac78d2ab90ff00a5b44c827205628693d2cda93e9fae774518fd8")

    def test_shared_style_keeps_prompt_fingerprints(self):
        # Published shared-hosting episodes are re-verified against this digest; change the style name instead.
        cast = {"speaker_one": "Zoey", "speaker_two": "Juno"}
        _, _, digest = podcast.profile_prompts(briefing_packet(), podcast.cast_names(cast), cast, revisions=True,
                                               newsletter_style="shared-hosting-v4")
        self.assertEqual(digest, "93af913f7e7ddff1d2c5e8708e234a1222f62a85aee15c060587b1ac3474d409")

    def test_lead_anchor_style_keeps_prompt_fingerprints(self):
        # Published lead-anchor episodes are re-verified against this digest; change the style name instead.
        cast = {"speaker_one": "Zoey", "speaker_two": "Juno"}
        writer, audit, digest = podcast.profile_prompts(briefing_packet(), podcast.cast_names(cast), cast,
                                                        revisions=True, newsletter_style="shared-hosting-v5")
        self.assertIn("Zoey is the main anchor and leads more of the stories than Juno; aim for Zoey to speak "
                      "about 55 to 60 percent of the words and Juno at least a third.", writer)
        self.assertEqual(digest, "720e874fbc95b614391dbd21233d2f3d91bfcd7f1bfcf9db09f8329c18873751")
        findings = ["Forecast | A factual detail is missing | Say the forecast is unavailable"]
        follow_up = podcast.follow_up_audit_request(audit, findings)
        rewrite = podcast.revision_prompt(writer, "test dialogue", findings)
        self.assertEqual(podcast.sha(follow_up.encode()), "5d039c87e285860adf1fd00d2fa077b5cc793ade02fd940e5b91d0a22ea33957")
        self.assertEqual(podcast.sha(rewrite.encode()), "34b9cd55b0b4fb3f55814fb84e159b6fb54552de255cfc87e29704d6db71595e")

    def test_market_evidence_style_keeps_prompt_fingerprints(self):
        # Published market-evidence episodes are re-verified against this digest; change the style name instead.
        cast = {"speaker_one": "Zoey", "speaker_two": "Easton"}
        writer, audit, digest = podcast.profile_prompts(briefing_packet(), podcast.cast_names(cast), cast,
                                                        revisions=True, newsletter_style="shared-hosting-v6")
        self.assertEqual(digest, "8038f4a34b90eabccda5663628de736755857bb6f3028e7dd3a613f4de751916")
        findings = ["Forecast | A factual detail is missing | Say the forecast is unavailable"]
        follow_up = podcast.follow_up_audit_request(audit, findings)
        rewrite = podcast.revision_prompt(writer, "test dialogue", findings)
        self.assertEqual(podcast.sha(follow_up.encode()), "9fc30b232b4fe780293b53b8529e933ac4ad3f6f15b1f5bbd9aaa2dd479eca65")
        self.assertEqual(podcast.sha(rewrite.encode()), "bfa0d60bce59f5436b3b47950c4d1332381cd570b6c4fc7993ca482e3eedf6a4")

    def test_fixed_introduction_style_gives_writer_and_auditor_the_checked_opening(self):
        cast = {"speaker_one": "Zoey", "speaker_two": "Juno"}
        names = podcast.cast_names(cast)
        writer, audit, _ = podcast.profile_prompts(briefing_packet(), names, cast, revisions=True,
                                                   newsletter_style="shared-hosting-v7")
        self.assertIn('Speaker One says only "Hi, I\'m Zoey." and Speaker Two says only "And I\'m Juno."', writer)
        self.assertIn("Keep the show name, roles and any other words out of those two lines", writer)
        self.assertIn("Keep these two lines as written even when a later finding asks to change them.", writer)
        self.assertNotIn("standalone named introductions", writer)
        self.assertNotIn("Require standalone introductions", audit)
        self.assertIn('fixed introductions, "Hi, I\'m Zoey." and "And I\'m Juno.", that a separate format check '
                      "enforces. Never ask to add a show name, a role or other words to them.", audit)

        # The lines the writer is told to say pass the format check the engine runs after every draft.
        prefix = podcast.daily_briefing_prefix(briefing_packet())
        told = re.findall(r'(Speaker One|Speaker Two) says only "([^"]+)"', writer)
        self.assertEqual([label for label, _ in told], ["Speaker One", "Speaker Two"])
        lines = cast_briefing(shared_script()).splitlines()
        lines[:2] = [f"{label}: {line}" for label, line in told]
        podcast.validate_dialogue("\n".join(lines), names, cast=cast, profile="newsletter", briefing_prefix=prefix,
                                  lead_share=podcast.SHARED_LEAD_WORD_SHARE["shared-hosting-v7"])
        # The opening the v6 auditor asked for on 2026-12-18 is the one the format check holds.
        lines[0] = "Speaker One: Hi, I'm Zoey, co-anchor of the Daily Briefing."
        with self.assertRaisesRegex(podcast.Held, "introduce themselves as Zoey in a brief standalone turn"):
            podcast.validate_dialogue("\n".join(lines), names, cast=cast, profile="newsletter",
                                      briefing_prefix=prefix,
                                      lead_share=podcast.SHARED_LEAD_WORD_SHARE["shared-hosting-v7"])

    def test_fixed_introduction_style_changes_only_the_introduction_wording(self):
        cast = {"speaker_one": "Zoey", "speaker_two": "Juno"}
        names = podcast.cast_names(cast)
        packet = briefing_packet()
        packet["context"]["markets"]["lead"] = {
            "summary": "Chip shares fell after a broker downgraded Example Memory.", "source": "Market fixture"}
        for revisions in (False, True):
            v6_writer, v6_audit, v6_digest = podcast.profile_prompts(
                packet, names, cast, revisions=revisions, newsletter_style="shared-hosting-v6")
            v7_writer, v7_audit, v7_digest = podcast.profile_prompts(
                packet, names, cast, revisions=revisions, newsletter_style="shared-hosting-v7")
            self.assertNotEqual(v6_digest, v7_digest)
            self.assertEqual(
                v7_writer.replace('Open with exactly two introduction lines: Speaker One says only "Hi, I\'m Zoey." '
                                  'and Speaker Two says only "And I\'m Juno." Keep the show name, roles and any other '
                                  "words out of those two lines; turn three names the show. Keep these two lines "
                                  "as written even when a later finding asks to change them. ",
                                  "Open with short, standalone named introductions from Speaker One and then "
                                  "Speaker Two. "),
                v6_writer)
            self.assertEqual(
                v7_audit.replace('The first two lines are fixed introductions, "Hi, I\'m Zoey." and "And I\'m Juno.", '
                                 "that a separate format check enforces. Never ask to add a show name, a role or "
                                 "other words to them. Require ",
                                 "Require standalone introductions and "),
                v6_audit)
            self.assertIn(podcast.MARKET_CAUSE_EVIDENCE, v7_writer)
            self.assertEqual(podcast.SOURCE_FIRST_FINDINGS in v7_audit, revisions)
        self.assertEqual(podcast.SHARED_LEAD_WORD_SHARE["shared-hosting-v7"],
                         podcast.SHARED_LEAD_WORD_SHARE["shared-hosting-v6"])

    def test_a_dressed_up_introduction_is_rewritten_with_the_exact_opening(self):
        cast = {"speaker_one": "Zoey", "speaker_two": "Juno"}
        config = {**self.config, "profile": "newsletter", "casting": cast, "voice_renderer": ["voice-fixture"]}
        shared = cast_briefing(shared_script())
        dressed = shared.replace("Speaker One: Hi, I'm Zoey.",
                                 "Speaker One: Hi, I'm Zoey, and I co-anchor the Daily Briefing.", 1)
        self.call.side_effect = [(dressed, "writer-1"), (shared, "writer-2"), ("PASS", "audit")]
        with patch.object(episode_sources, "load_source", return_value=briefing_packet()):
            receipt = self.run_episode(config)
        first_writer, rewrite, audit = (call.args[1] for call in self.call.call_args_list)
        self.assertIn('Speaker One says only "Hi, I\'m Zoey."', first_writer)
        self.assertIn("Format check: the Speaker One role must introduce themselves as Zoey in a brief "
                      "standalone turn", rewrite)
        self.assertIn("Keep these two lines as written even when a later finding asks to change them.", rewrite)
        self.assertIn("Never ask to add a show name, a role or other words to them.", audit)
        self.assertTrue(audit.endswith(shared))
        self.assertEqual(receipt["newsletter_dialogue_style"], "shared-hosting-v7")
        self.assertEqual(receipt["audit_attempt"], 1)

    def test_a_day_started_on_the_market_evidence_style_finishes_on_it(self):
        config = {**self.config, "profile": "newsletter"}
        packet = briefing_packet()
        day = podcast.episode_directory(config, DAY)
        day.mkdir(mode=0o700, parents=True)
        with patch.object(episode_sources, "load_source", return_value=packet):
            pinned, binding = podcast.pin_episode_source(day, config, DAY, {"profile": "newsletter"}, None)
        _, _, digest = podcast.profile_prompts(pinned, podcast.host_names(config), None, revisions=True,
                                               newsletter_style="shared-hosting-v6")
        identity = {**binding, "date": DAY, "writer_model": config["writer_model"], "audit_policy": podcast.AUDIT_POLICY,
                    "prompt_sha256": digest, "newsletter_dialogue_style": "shared-hosting-v6"}
        (day / "identity.json").write_bytes(podcast.json_bytes(identity))
        script = shared_script().replace(
            "Today we'll cover the process and its supporting examples.",
            "It's Friday, January second. And this is your Daily Briefing. Here's what's changing for commuters.",
        )
        self.call.side_effect = [(script, "writer"), ("PASS", "audit")]
        with patch.object(episode_sources, "load_source", return_value=packet):
            receipt = self.run_episode(config)
        writer, audit = (call.args[1] for call in self.call.call_args_list)
        self.assertIn("Open with short, standalone named introductions", writer)
        self.assertIn("Require standalone introductions", audit)
        self.assertEqual(receipt["newsletter_dialogue_style"], "shared-hosting-v6")
        self.assertEqual(receipt["prompt_sha256"], digest)

    def test_lead_anchor_style_holds_an_even_split_that_the_even_style_accepts(self):
        cast = {"speaker_one": "Zoey", "speaker_two": "Juno"}
        names, prefix = podcast.cast_names(cast), "It's Friday, January second. And this is your Daily Briefing."
        even = cast_briefing(short_script().replace("Hey Genie, ", "Hey Genie, can you hear me? ")
                             .replace("background. The", "background. What stands out? The", 1))
        podcast.validate_dialogue(even, names, cast=cast, profile="newsletter", briefing_prefix=prefix,
                                  lead_share=podcast.SHARED_LEAD_WORD_SHARE["shared-hosting-v4"])
        with self.assertRaisesRegex(podcast.Held, r"Speaker One speaks 4\d\.\d% of the words and must speak 50% "
                                                  r"to 70%; give Speaker One more of the stories"):
            podcast.validate_dialogue(even, names, cast=cast, profile="newsletter", briefing_prefix=prefix,
                                      lead_share=podcast.SHARED_LEAD_WORD_SHARE["shared-hosting-v5"])

    def lopsided_script(self, follow_up="Hey Juno, what else?"):
        return ("Speaker One: Hi, I'm Zoey.\nSpeaker Two: And I'm Juno.\n"
                "Speaker One: It's Friday, January second. And this is your Daily Briefing. How are commutes changing?\n"
                + "\n".join(f"Speaker {'Two' if index % 2 == 0 else 'One'}: "
                             + ("The agency reported a new schedule with longer trips for riders. " * 12
                                + "Which part matters most, Zoey?" if index % 2 == 0 else follow_up)
                             for index in range(10)))

    def test_one_sided_briefing_is_rewritten_until_both_hosts_carry_the_news(self):
        cast = {"speaker_one": "Zoey", "speaker_two": "Juno"}
        config = {**self.config, "profile": "newsletter", "casting": cast, "voice_renderer": ["voice-fixture"]}
        shared = cast_briefing(shared_script())
        self.call.side_effect = [(self.lopsided_script(), "writer-1"), (shared, "writer-2"), ("PASS", "audit")]
        with patch.object(episode_sources, "load_source", return_value=briefing_packet()):
            receipt = self.run_episode(config)
        first_writer, rewrite, audit = (call.args[1] for call in self.call.call_args_list)
        self.assertIn("Zoey and Juno are co-anchors", first_writer)
        self.assertIn("Start every line with the label Speaker One: or Speaker Two:", first_writer)
        self.assertRegex(rewrite, r"Format check: Speaker One speaks \d+\.\d% of the words and must speak 50% to 70%; "
                                  r"give Speaker One more of the stories and Speaker Two fewer")
        self.assertTrue(audit.endswith(shared))
        self.assertEqual(receipt["newsletter_dialogue_style"], "shared-hosting-v7")
        self.assertEqual(receipt["audit_attempt"], 1)

    def test_format_rewrites_do_not_spend_the_audit_revisions(self):
        cast = {"speaker_one": "Zoey", "speaker_two": "Juno"}
        config = {**self.config, "profile": "newsletter", "casting": cast, "voice_renderer": ["voice-fixture"]}
        shared = cast_briefing(shared_script())
        finding = "Weather alert | The source gives no weather alert | Say that the forecast is unavailable"
        self.call.side_effect = [
            (self.lopsided_script(), "writer-1"), (self.lopsided_script("Hey Juno, and then?"), "writer-2"),
            (shared, "writer-3"), (f"HOLD\n{finding}", "audit-1"),
            (shared + " ", "writer-4"), (f"HOLD\n{finding}", "audit-2"),
            (shared + "  ", "writer-5"), ("PASS", "audit-3"),
        ]
        with patch.object(episode_sources, "load_source", return_value=briefing_packet()):
            receipt = self.run_episode(config)
        self.assertEqual(receipt["audit_attempt"], podcast.LAST_DRAFT_ATTEMPT)
        self.assertEqual(receipt["audit_id"], "audit-3")
        day = podcast.episode_directory(config, DAY)
        self.assertEqual(podcast.recorded_audit_findings(day, receipt["audit_attempt"]), [finding, finding])

    def test_a_third_format_failure_holds_even_with_audit_revisions_left(self):
        cast = {"speaker_one": "Zoey", "speaker_two": "Juno"}
        config = {**self.config, "profile": "newsletter", "casting": cast, "voice_renderer": ["voice-fixture"]}
        self.call.side_effect = [(self.lopsided_script() + " " * attempt, f"writer-{attempt}") for attempt in range(3)]
        with (patch.object(episode_sources, "load_source", return_value=briefing_packet()),
              self.assertRaisesRegex(podcast.Held, "Speaker One speaks")):
            self.run_episode(config)
        self.assertEqual(self.call.call_count, 3)
        self.mix.assert_not_called()

    def test_shared_hosting_rewrites_talk_about_the_supplied_text(self):
        cast = {"speaker_one": "Zoey", "speaker_two": "Juno"}
        names, prefix = podcast.cast_names(cast), "It's Friday, January second. And this is your Daily Briefing."
        script, share = cast_briefing(shared_script(), prefix), podcast.SHARED_LEAD_WORD_SHARE["shared-hosting-v5"]
        podcast.validate_dialogue(script, names, cast=cast, profile="newsletter", briefing_prefix=prefix,
                                  lead_share=share)
        meta = script.replace("What stands out to you?", "The supplied text doesn't say why.", 1)
        with self.assertRaisesRegex(podcast.Held, r"turn \d+ talks about the supplied text"):
            podcast.validate_dialogue(meta, names, cast=cast, profile="newsletter", briefing_prefix=prefix,
                                      lead_share=share)

    def test_shared_hosting_holds_a_lopsided_word_share(self):
        cast = {"speaker_one": "Zoey", "speaker_two": "Juno"}
        names, prefix = podcast.cast_names(cast), "It's Friday, January second. And this is your Daily Briefing."
        with self.assertRaisesRegex(podcast.Held, r"Speaker One speaks \d+\.\d% of the words and must speak 35% "
                                                  r"to 65%; give Speaker One more of the stories"):
            podcast.validate_dialogue(self.lopsided_script(), names, cast=cast, profile="newsletter",
                                      briefing_prefix=prefix,
                                      lead_share=podcast.SHARED_LEAD_WORD_SHARE["shared-hosting-v4"])
        podcast.validate_dialogue(self.lopsided_script(), names, cast=cast, profile="newsletter",
                                  briefing_prefix=prefix)

    def test_first_summary_style_keeps_original_prompt_fingerprints(self):
        writer, audit, digest = podcast.profile_prompts(
            briefing_packet(), podcast.DEFAULT_HOST_NAMES, None, revisions=True,
            newsletter_style=podcast.NEWSLETTER_DIALOGUE_STYLE,
        )
        self.assertEqual(digest, "4cc775ab64b1acd95d156887a9bc3710379ad79b325d47f8ef243e6cb270b897")
        self.assertEqual(podcast.sha(writer.encode()), "ca0a8ccfa4823e2943dc50808c2dfe178063a7afdea5ab2f01d845ad2118bb73")
        self.assertEqual(podcast.sha(audit.encode()), "01ea75050a8b3bd47b900c63d29aff7a63a93c724321d23b59d4678014439c79")

    def test_new_newsletter_opening_is_required_for_produce_and_rerecord(self):
        prefix = "It's Friday, January second. And this is your Daily Briefing."
        preview = "How are U.S. commuters adapting to longer trips?"
        legacy_preview = "Today we'll cover the process and its supporting examples."
        baseline = shared_script()
        script = baseline.replace(legacy_preview, f"{prefix} {preview}").replace("It's Friday", "It’s Friday")
        core = {**self.config, "profile": "newsletter"}
        packet = {"date": DAY, "profile": "newsletter", "title": "Morning newsletter", "text": "Fixture synopsis.",
                  "topics": [], "opening_format": "daily-briefing-v1",
                  "context": {
                      "weather": {"status": "available", "kind": "forecast",
                                  "summary": "Rain with a high near 48.", "source": "Forecast fixture",
                                  "as_of": "2026-01-02T05:30:00-08:00"},
                      "markets": {"status": "available", "session": "intraday", "session_date": DAY,
                                  "summary": "Stocks were down. Example Chip Fund tracks chip stocks and fell four percent.",
                                  "source": "Markets fixture", "as_of": "2026-01-02T11:02:00-05:00"},
                  },
                  "provenance": {"run_id": "private producer receipt"}}
        for output, draft, message in (
            ("legacy-preview", baseline, "edition date"),
            ("wrong-date", script.replace("January second", "January third"), "edition date"),
            ("missing-preview", "\n".join([
                *script.splitlines()[:2], f"Samantha: {prefix}", *script.splitlines()[3:]
            ]), "short thematic preview"),
        ):
            with self.subTest(output=output):
                self.call.reset_mock(side_effect=True)
                self.call.side_effect = [(draft + " " * attempt, f"writer-{attempt}") for attempt in range(3)]
                config = {**core, "output_dir": str(self.root / output)}
                with (patch.object(episode_sources, "load_source", return_value=packet),
                      self.assertRaisesRegex(podcast.Held, message)):
                    self.run_episode(config)
                self.assertEqual(self.call.call_count, 3)
                self.assertIn("Format check: ", self.call.call_args_list[1].args[1])
                self.mix.assert_not_called()

        for cast in (None, {"speaker_one": "Zoey", "speaker_two": "Juno"}):
            with self.subTest(cast=cast):
                config = {**core, "output_dir": str(self.root / ("cast" if cast else "fixed"))}
                draft = script
                if cast:
                    config.update(casting=cast, voice_renderer=["voice-fixture"])
                    draft = (script.replace("Samantha:", "Speaker One:").replace("Genie:", "Speaker Two:")
                             .replace("Samantha", "Zoey").replace("Genie", "Juno"))
                self.call.reset_mock()
                self.call.side_effect = [(draft, "writer"), ("PASS", "audit")]
                with patch.object(episode_sources, "load_source", return_value=packet):
                    receipt = self.run_episode(config)
                day = podcast.episode_directory(config, DAY)
                self.assertEqual(podcast.verify(day / "ready", DAY), receipt)
                writer, audit = (call.args[1] for call in self.call.call_args_list)
                for prompt in writer, audit:
                    self.assertIn(prefix, prompt)
                    self.assertIn("thematic preview", prompt)
                    self.assertIn("day-ahead", prompt)
                    self.assertIn('"session": "intraday"', prompt)
                    self.assertIn('"as_of": "2026-01-02T05:30:00-08:00"', prompt)
                    self.assertIn("Example Chip Fund tracks chip stocks", prompt)
                    self.assertNotIn("private producer receipt", prompt)
                self.assertIn("one or two named examples", writer)
                self.assertIn("what a fund tracks", writer)
                self.assertIn("market figures and examples against their session", audit)
                path, _ = podcast.edit_script(day, DAY)
                path.write_text(draft.replace("Daily Briefing", "Weekly Briefing"), encoding="utf-8")
                with self.assertRaisesRegex(podcast.Held, "Daily Briefing"):
                    podcast.rerecord(config, day, DAY, mix=self.mix, inspect=lambda _: PASS)
                path.write_text(draft.replace(preview, "We'll look at how commutes are changing across the U.S."),
                                encoding="utf-8")
                rerecorded = podcast.rerecord(config, day, DAY, mix=self.mix, inspect=lambda _: PASS)
                self.assertEqual(rerecorded["source_sha256"], receipt["source_sha256"])

    def test_cli_check_edit_rerecord_and_export_use_the_document_archive(self):
        config_path = self.root / "config.json"
        config_path.write_bytes(podcast.json_bytes(self.config))
        day = podcast.episode_directory(self.config, DAY)
        expected = self.run_episode()
        self.config.pop("allow_source_in_writer")
        config_path.write_bytes(podcast.json_bytes(self.config))
        rerecord, export = podcast.rerecord, podcast.export_episode

        def cli(action, *options):
            arguments = ["podcast.py", action, str(config_path), "--date", DAY, *options]
            output = io.StringIO()
            with patch.object(sys, "argv", arguments), patch.dict(os.environ, {"VISUAL": "", "EDITOR": ""}):
                with contextlib.redirect_stdout(output):
                    self.assertEqual(podcast.main(), 0)
            return json.loads(output.getvalue())

        def record(*args):
            return rerecord(*args, mix=self.mix, inspect=lambda _: PASS)

        def save(*args, **kwargs):
            return export(*args, **kwargs, inspect=lambda _: PASS)

        with (patch.object(podcast, "rerecord", side_effect=record),
              patch.object(podcast, "export_episode", side_effect=save)):
            self.assertEqual(cli("check")["source_sha256"], expected["source_sha256"])
            self.assertEqual(Path(cli("edit")["path"]), (day / "review/script.txt").resolve())
            receipt = cli("rerecord")
            self.assertEqual(receipt["source_sha256"], expected["source_sha256"])
            self.assertEqual(receipt["source_audit"], "not_run")
            output = self.root / "export.mp3"
            cli("export", "--output", str(output), "--revision", receipt["revision"], "--reviewed")
            self.assertEqual(podcast.sha(output.read_bytes()), receipt["mp3_sha256"])
        self.assertEqual(self.call.call_count, 2)

    def test_cast_runtime_is_opt_in_and_binds_the_rerecord_revision(self):
        asset = self.root / "asset"
        asset.touch(mode=0o700)
        manifest = self.root / "manifest.json"

        def update_asset(data):
            asset.write_bytes(data)
            manifest.write_bytes(podcast.json_bytes({"files": {str(asset): podcast.sha(data)}}))

        update_asset(b"runtime one")
        config = {**self.config, "casting": {"speaker_one": "Zoey", "speaker_two": "Juno"},
                  "voice_renderer": [str(asset)], "audio_reuse_manifest": str(manifest)}
        self.call.side_effect = [(cast_script("Zoey", "Juno"), "writer"), ("PASS", "audit")]
        first = self.run_episode(config)
        day = podcast.episode_directory(config, DAY)
        runtime = runtime_fingerprint(manifest, config["voice_renderer"])
        self.assertEqual(first["voice_runtime_sha256"], runtime)
        self.assertEqual(self.mix.call_args.args[0]["turn_cache"], str(day / ".turn-cache"))
        with patch.object(podcast.CastCancellation, "run") as run, \
                patch.object(podcast.subprocess, "check_output", return_value=b"100"):
            render_config = self.mix.call_args.args[0]
            podcast.render_episode(render_config, day / "ready/script.txt", day / "tmp.mp3", "Fixture", 500)
        command = run.call_args.args[0]
        for flag, value in (("--turn-cache", str(day / ".turn-cache")), ("--voice-runtime-sha256", runtime),
                            ("--voice-runtime-manifest", str(manifest))):
            self.assertEqual(command[command.index(flag) + 1], value)
        podcast.edit_script(day, DAY)

        def record(config):
            return podcast.rerecord(config, day, DAY, mix=self.mix, inspect=lambda _: PASS)

        legacy = record({key: value for key, value in config.items() if key != "audio_reuse_manifest"})
        self.assertNotIn("voice_runtime_sha256", legacy)
        self.assertNotIn("turn_cache", self.mix.call_args.args[0])
        revision = record(config)
        self.assertNotEqual(legacy["revision"], revision["revision"])
        self.assertEqual(revision, record(config))
        asset.write_bytes(b"unverified change")
        with self.assertRaisesRegex(ValueError, "manifest could not be verified"):
            record(config)
        update_asset(b"runtime two")
        second = record(config)
        self.assertNotEqual(second["revision"], revision["revision"])
        changed = day / "revisions" / second["revision"]
        (changed / "receipt.json").write_bytes(podcast.json_bytes({**second, "voice_runtime_sha256": runtime}))
        with self.assertRaisesRegex(podcast.Held, "does not match its revision ID"):
            podcast.verify_revision(changed, DAY, second["revision"])
        self.assertEqual(self.call.call_count, 2)

    def test_unsafe_document_id_is_rejected_before_creating_an_archive(self):
        for episode_id in (None, "", "../escape", "Uppercase", "double--hyphen", "a" * 65):
            with self.subTest(episode_id=episode_id), self.assertRaisesRegex(podcast.Held, "episode_id"):
                self.run_episode({**self.config, "episode_id": episode_id})
        self.call.assert_not_called()
        self.assertFalse(Path(self.config["output_dir"]).exists())
