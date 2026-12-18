import unittest

import podcast
from pronunciation import load_pronunciations, speech_transform
from render import parse_script
from test_review import SCRIPT


class OpeningTests(unittest.TestCase):
    def validate(self, text, names=None):
        turns, _ = parse_script(text)
        podcast.validate_opening(turns, podcast.host_names({"host_names": names} if names else {}))

    def test_two_named_introductions_and_preview_pass(self):
        self.validate(SCRIPT)
        edited = SCRIPT.replace("I'm Genie.", "I’m Morgan.").replace("I'm Samantha.", "I'm Sam.")
        self.validate(edited, {"Genie": "Morgan", "Samantha": "Sam"})

    def test_missing_or_wrong_introduction_holds(self):
        with self.assertRaisesRegex(podcast.Held, "introduce themselves as Genie"):
            self.validate(SCRIPT.replace("Hi, I'm Genie.", "Hello."))
        # Rewrite requests quote this message and resuming a started day re-checks their digests, so it is fixed.
        with self.assertRaises(podcast.Held) as held:
            self.validate(SCRIPT.replace("Hi, I'm Genie.", "Hi, I'm Genie, your co-host on this show."))
        self.assertEqual(str(held.exception),
                         "the Genie role must introduce themselves as Genie in a brief standalone turn")
        with self.assertRaisesRegex(podcast.Held, "introduce themselves as Sam"):
            self.validate(SCRIPT, {"Samantha": "Sam"})

    def test_introductions_alone_do_not_pass_without_preview(self):
        with self.assertRaisesRegex(podcast.Held, "preview what this episode"):
            self.validate(SCRIPT.replace("Today we will cover the setup, measurements, and limits. ", ""))

    def test_today_in_a_result_is_not_an_episode_preview(self):
        script = SCRIPT.replace("Today we will cover the setup, measurements, and limits.",
                                "Researchers finished the task today using a different tool.")
        with self.assertRaisesRegex(podcast.Held, "preview what this episode"):
            self.validate(script)

    def test_topic_before_second_host_is_rejected(self):
        preview = "Today we will cover the setup, measurements, and limits."
        legacy = ("Genie: I'm Genie. " + preview + "\nSamantha: I'm Samantha.\n"
                  "Genie: Here is the main result.")
        with self.assertRaisesRegex(podcast.Held, "standalone"):
            self.validate(legacy)

    def test_preview_must_be_the_third_turn(self):
        lines = SCRIPT.splitlines()
        shifted = "\n".join([*lines[:2], "Genie: Why does this matter?", lines[2]])
        with self.assertRaisesRegex(podcast.Held, "third turn"):
            self.validate(shifted)

    def test_named_question_uses_other_hosts_configured_spoken_name(self):
        names = podcast.host_names({"host_names": {"Genie": "Morgan", "Samantha": "Sam"}})
        script = SCRIPT.replace("Genie, what", "Hey Morgan, what")
        turns, _ = parse_script(script)
        podcast.validate_named_question(turns, names)
        for invalid in ("Hey Sam, what", "what"):
            turns, _ = parse_script(script.replace("Hey Morgan, what", invalid))
            with self.assertRaisesRegex(podcast.Held, "other host"):
                podcast.validate_named_question(turns, names)

    def test_named_question_accepts_the_name_closing_the_question(self):
        names = podcast.host_names({"host_names": {"Genie": "Morgan", "Samantha": "Sam"}})
        line = next(line for line in SCRIPT.splitlines() if "Genie, what" in line)
        question = line.split("Genie, what", 1)[1].split("?", 1)[0]
        for spoken in (f"What{question}, Morgan?", f"So what{question}, Morgan?"):
            turns, _ = parse_script(SCRIPT.replace(f"Genie, what{question}?", spoken))
            podcast.validate_named_question(turns, names)
        for invalid in (f"What{question}, Sam?", f"What{question}? Morgan.", f"Morgan said what{question}?"):
            turns, _ = parse_script(SCRIPT.replace(f"Genie, what{question}?", invalid))
            with self.assertRaisesRegex(podcast.Held, "other host"):
                podcast.validate_named_question(turns, names)

    def test_renderer_handles_printed_arxiv_without_narrated_instructions(self):
        transform = speech_transform(load_pronunciations())
        text = "This is an arXiv paper. arXivist is a different string."
        self.assertEqual(transform(text), "This is an archive paper. arXivist is a different string.")
        podcast.validate_spoken_text(text)
        with self.assertRaisesRegex(podcast.Held, "remove the spoken pronunciation note"):
            podcast.validate_spoken_text("This is an arXiv paper, spoken “archive,” about speech.")

    def test_substitutions_are_literal_and_do_not_cascade(self):
        transform = speech_transform({"hist": "history", "history": "past", "a.b": "ay bee"})
        self.assertEqual(transform("Hist and history. a.b or axb."),
                         "history and past. ay bee or axb.")

    def test_ai_initials_and_cryptography_are_speech_only_whole_words(self):
        transform = speech_transform(load_pronunciations())
        text = "AI, AI's cryptography research, and OpenAI's cryptographic study."
        self.assertEqual(transform(text), "A I, A I's kriptography research, and OpenAI's cryptographic study.")
