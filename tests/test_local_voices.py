import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
import wave

import local_voices


class JobTests(unittest.TestCase):
    def test_long_line_preserves_words_and_prefers_sentence_boundary(self):
        spoken = "The robot makes contact. We measure its reaction, then check the result."
        result = list(local_voices.chunks(spoken, limit=32))
        self.assertEqual(result[0], ("The robot makes contact.", .14))
        self.assertEqual(" ".join(chunk for chunk, _ in result), spoken)
        self.assertTrue(all(len(chunk) <= 32 for chunk, _ in result))

    def test_long_identifier_stays_bounded_without_inserted_content(self):
        spoken = "x" * 51
        result = list(local_voices.chunks(spoken, limit=16))
        self.assertEqual("".join(chunk for chunk, _ in result), spoken)
        self.assertTrue(all(len(chunk) <= 16 for chunk, _ in result))

    def test_rejects_invalid_and_repeated_output_ids_before_render(self):
        cases = [
            [{"id": "./42", "text": "speech"}],
            [{"id": "００４２", "text": "speech"}],
            [{"id": "0042", "text": ""}],
            [{"id": "0042", "text": "a\0b"}],
            [{"id": "0042", "text": "same"}] * 2,
        ]
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "jobs.json"
            for jobs in cases:
                with self.subTest(jobs=jobs):
                    path.write_text(json.dumps(jobs))
                    with self.assertRaises(ValueError):
                        local_voices.read_jobs(path)


class EngineTests(unittest.TestCase):
    def test_phonon_personas_use_distinct_local_embeddings(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            catalog = root / "catalog"
            (catalog / "voices").mkdir(parents=True)
            model = root / "model"
            model.mkdir()
            for name in ("config.json", "model.q8.gguf", "tokenizer.json"):
                (model / name).touch()
            (catalog / "voices.jsonl").touch()
            zoey = root / "zoey.safetensors"
            zoey.touch()
            easton = catalog / "voices" / f"{local_voices.EASTON_VOICE_ID}.safetensors"
            embedding = root / "easton-embedding.safetensors"
            embedding.touch()
            easton.symlink_to(embedding)
            config = root / "assets.json"
            config.write_text(json.dumps({
                "ffmpeg": sys.executable,
                "phonon": {
                    "binary": sys.executable,
                    "model_dir": str(model),
                    "voice_catalog": str(catalog),
                    "voice_file": str(zoey),
                },
            }))

            for name, expected in (("Zoey", zoey), ("Easton", easton)):
                with self.subTest(voice=name):
                    assets = local_voices.read_assets(config, "phonon", name)
                    command = local_voices.engine_command("phonon", assets, "Hi.", root / "clip.wav")
                    self.assertEqual(command[command.index("--voice") + 1], expected)
                    paths = local_voices.runtime_asset_paths(config, (name,))
                    self.assertIn(expected, paths)
                    self.assertNotIn(easton if name == "Zoey" else zoey, paths)

            both = local_voices.runtime_asset_paths(config, ("Zoey", "Easton"))
            self.assertTrue({zoey, easton} <= both)
            easton.unlink()
            with self.assertRaisesRegex(ValueError, "phonon.voice_file is missing"):
                local_voices.read_assets(config, "phonon", "Easton")

    def test_pocket_uses_absolute_weight_and_tokenizer_paths(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            weights, tokenizer = root / "weights", root / "tokenizer"
            weights.touch()
            tokenizer.touch()
            config = {
                "weights_path": str(weights),
                "flow_lm": {"lookup_table": {"tokenizer_path": str(tokenizer)}},
                "mimi": {},
            }
            path = root / "model.yaml"
            path.write_text(json.dumps(config))
            local_voices.verify_pocket_config(path)
            config["weights_path_without_voice_cloning"] = "hf://weights"
            path.write_text(json.dumps(config))
            with self.assertRaisesRegex(ValueError, "weights_path_without_voice_cloning"):
                local_voices.verify_pocket_config(path)

    def test_text_is_passed_as_an_argument_and_environment_is_offline(self):
        spoken = "-test $(false)"
        with patch("local_voices.subprocess.run") as process:
            process.return_value.returncode = 0
            local_voices.run([sys.executable, spoken], stage="test")
        args, kwargs = process.call_args
        self.assertEqual(args[0], [sys.executable, spoken])
        self.assertEqual(kwargs["env"]["HF_HUB_OFFLINE"], "1")
        self.assertFalse(kwargs.get("shell", False))

    def test_phonon_voice_and_seed_are_explicit(self):
        assets = {key: Path("/example") / key for key in
                  ("binary", "model_dir", "voice_catalog", "voice_file")}
        command = local_voices.engine_command("phonon", assets, "-test", Path("clip.wav"))
        self.assertEqual(command[command.index("--voice") + 1], assets["voice_file"])
        self.assertEqual(command[command.index("--seed") + 1], "42")
        self.assertEqual(command[-2:], ["--", "-test"])


class OutputTests(unittest.TestCase):
    def stub_render(self, root, *, fail_second=False):
        output = root / "output"
        jobs = [("0002", "A short first turn."), ("0042", "A short second turn.")]
        converted = []

        def stub_run(argv, *, stage, **kwargs):
            if stage != "Zoey PCM conversion":
                return
            converted.append(argv[-1])
            if fail_second and len(converted) == 2:
                raise ValueError("simulated second turn failure")
            with wave.open(str(argv[-1]), "wb") as target:
                local_voices.write_pcm(target, b"\0\1" * 2400)

        assets = {key: Path("/example") / key for key in
                  ("ffmpeg", "binary", "model_dir", "voice_catalog", "voice_file")}
        with patch("local_voices.read_assets", return_value=assets), patch(
            "local_voices.run", side_effect=stub_run
        ):
            if fail_second:
                with self.assertRaisesRegex(ValueError, "simulated second turn failure"):
                    local_voices.render(root / "assets.json", "Zoey", jobs, output)
            else:
                local_voices.render(root / "assets.json", "Zoey", jobs, output)
        return output

    def test_outputs_only_the_original_turn_ids_in_required_pcm(self):
        with tempfile.TemporaryDirectory() as tmp:
            output = self.stub_render(Path(tmp))
            self.assertEqual(sorted(path.name for path in output.iterdir()), ["0002.wav", "0042.wav"])
            for path in output.iterdir():
                self.assertEqual(len(local_voices.read_pcm(path)), 4800)

    def test_failure_during_second_turn_keeps_output_empty(self):
        with tempfile.TemporaryDirectory() as tmp:
            output = self.stub_render(Path(tmp), fail_second=True)
            self.assertEqual(list(output.iterdir()), [])
            self.assertEqual(list(Path(tmp).iterdir()), [output])

    def test_rejects_near_silent_pcm_even_with_nonzero_samples(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "silent.wav"
            with wave.open(str(path), "wb") as target:
                local_voices.write_pcm(target, b"\1\0" * 2400)
            with self.assertRaisesRegex(ValueError, "near-silent audio"):
                local_voices.read_pcm(path)


if __name__ == "__main__":
    unittest.main()
