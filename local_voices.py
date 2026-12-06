#!/usr/bin/env python3
"""Render a persona's turn files from installed local speech assets."""

import argparse
from array import array
import ast
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import wave

PERSONAS = {"Zoey": "phonon", "Easton": "phonon", "Juno": "woof", "Alba": "pocket", "Danny": "kitten"}
EASTON_VOICE_ID = "LMDIYE0Oa377Qh6Z"
SAMPLE_RATE = 24000
PCM_FORMAT = (1, 2, SAMPLE_RATE, "NONE")
MINIMUM_PEAK = 185  # Approximately -45 dBFS, well below normal model output.
MAX_CHARS = 200
OFFLINE = {"HF_HUB_OFFLINE": "1", "TRANSFORMERS_OFFLINE": "1"}


def local_path(value, label, *, directory=False, executable=False):
    if not isinstance(value, str) or not Path(value).is_absolute():
        raise ValueError(f"{label} must be an absolute local path")
    path = Path(value)
    if not (path.is_dir() if directory else path.is_file()):
        raise ValueError(f"{label} is missing")
    if executable and not os.access(path, os.X_OK):
        raise ValueError(f"{label} is not executable")
    # Keep symlink spelling. Python virtual environments depend on it.
    return path


def read_assets(config_file, engine, voice=None):
    config = json.loads(config_file.read_text())
    if not isinstance(config, dict) or not isinstance(config.get(engine), dict):
        raise ValueError(f"asset config requires a {engine} object")
    section = config[engine]
    keys = {
        "phonon": ("binary", "model_dir", "voice_catalog"),
        "woof": ("python", "profile", "model_dir"),
        "pocket": ("binary", "model_config", "voice_file"),
        "kitten": ("python", "model", "voices", "vocab", "espeak", "fallback_source"),
    }
    assets = {
        key: local_path(
            section.get(key), f"{engine}.{key}",
            directory=key in {"model_dir", "voice_catalog"},
            executable=key in {"binary", "python", "espeak"},
        )
        for key in keys[engine]
    }
    if engine == "phonon":
        for name in ("config.json", "model.q8.gguf", "tokenizer.json"):
            local_path(str(assets["model_dir"] / name), f"Phonon {name}")
        local_path(str(assets["voice_catalog"] / "voices.jsonl"), "Phonon voices.jsonl")
        selected = (str(assets["voice_catalog"] / "voices" / f"{EASTON_VOICE_ID}.safetensors")
                    if voice == "Easton" else section.get("voice_file"))
        assets["voice_file"] = local_path(selected, "phonon.voice_file")
    elif engine == "woof":
        local_path(str(assets["model_dir"] / "woof_int8.npz"), "Woof weights")
    elif engine == "pocket":
        verify_pocket_config(assets["model_config"])
    if "voice_file" in assets and assets["voice_file"].suffix != ".safetensors":
        raise ValueError(f"{engine}.voice_file must be a local safetensors file")
    assets["ffmpeg"] = local_path(config.get("ffmpeg"), "ffmpeg", executable=True)
    return assets


def verify_pocket_config(path):
    """Require explicit filesystem sources so Pocket cannot fall back to a hub."""
    if path.suffix != ".yaml":
        raise ValueError("Pocket model config must use the .yaml extension")
    config = json.loads(path.read_text())
    try:
        lookup = config["flow_lm"]["lookup_table"]
        codec = config["mimi"]
        candidates = (
            (config["weights_path"], "weights_path"),
            (lookup["tokenizer_path"], "tokenizer_path"),
        )
        optional = [
            (section[key], key)
            for section, key in (
                (config, "weights_path_without_voice_cloning"),
                (codec, "weights_path"),
                (config["flow_lm"], "weights_path"),
            )
            if section.get(key) is not None
        ]
    except (AttributeError, KeyError, TypeError) as exc:
        raise ValueError("invalid local Pocket model config") from exc
    return tuple(local_path(value, f"Pocket {label}") for value, label in (*candidates, *optional))


def runtime_asset_paths(config_file, voices):
    paths = set()
    for voice in voices:
        engine = PERSONAS[voice]
        assets = read_assets(config_file, engine, voice)
        paths.update(path for path in assets.values() if path.is_file())
        if engine == "phonon":
            paths.update(assets["model_dir"] / name for name in ("config.json", "model.q8.gguf", "tokenizer.json"))
            paths.add(assets["voice_catalog"] / "voices.jsonl")
        elif engine == "woof":
            paths.add(assets["model_dir"] / "woof_int8.npz")
        elif engine == "pocket":
            paths.update(verify_pocket_config(assets["model_config"]))
    return paths


def read_jobs(jobs_file):
    jobs = json.loads(jobs_file.read_text())
    if not isinstance(jobs, list) or not jobs:
        raise ValueError("jobs must be a nonempty array")
    result = []
    seen = set()
    for job in jobs:
        if not isinstance(job, dict) or set(job) != {"id", "text"}:
            raise ValueError("each job requires id and text")
        job_id, spoken = job["id"], job["text"]
        if not isinstance(job_id, str) or not re.fullmatch(r"[0-9]{4}", job_id):
            raise ValueError("job IDs must contain exactly four ASCII digits")
        if job_id in seen:
            raise ValueError(f"duplicate job ID {job_id}")
        if not isinstance(spoken, str) or not spoken.strip() or "\0" in spoken:
            raise ValueError(f"job {job_id} needs nonempty speech text without null characters")
        seen.add(job_id)
        result.append((job_id, spoken))
    return result


def chunks(spoken, limit=MAX_CHARS):
    """Prefer sentence or clause boundaries and bound input to every model."""
    rest = re.sub(r"\s+", " ", spoken).strip()
    while len(rest) > limit:
        spaces = [match.start() for match in re.finditer(" ", rest[:limit + 1])]
        if not spaces:
            # Long identifiers or URLs may lack word boundaries.
            yield rest[:limit], .08
            rest = rest[limit:]
            continue
        nearby = [offset for offset in spaces if offset >= limit // 3]
        sentences, clauses = [], []
        for offset in nearby:
            prefix = rest[:offset].rstrip('”’"\')]}')
            if prefix.endswith(("!", "?", "…")) or (
                prefix.endswith(".")
                and re.match(r"""["'“‘(\[]*[A-Z0-9]""", rest[offset + 1:])
                and not re.search(r"\b(?:[A-Za-z]|[A-Za-z]\.[A-Za-z])\.$", prefix)
            ):
                sentences.append(offset)
            elif prefix.endswith((",", ";", ":", "—", "--")):
                clauses.append(offset)
        cut = (sentences or clauses or spaces)[-1]
        yield rest[:cut], .14 if sentences else .08
        rest = rest[cut + 1:]
    if rest:
        yield rest, 0


def run(argv, *, stage, input_text=None, read_output=False, env=None, timeout=120):
    try:
        result = subprocess.run(
            [str(arg) for arg in argv], input=input_text, text=True,
            capture_output=True, timeout=timeout, check=False,
            env={**os.environ, **OFFLINE, **(env or {})},
        )
    except subprocess.TimeoutExpired as exc:
        raise ValueError(f"{stage} timed out") from exc
    if result.returncode:
        # Engine logs and command arguments may contain the original speech.
        raise ValueError(f"{stage} exited with status {result.returncode}")
    if read_output:
        return result.stdout


def engine_command(engine, assets, text, output):
    if engine == "phonon":
        return [
            assets["binary"], "--device", "cpu", "--threads", "2", "--quant", "q8_0",
            "--model", assets["model_dir"], "--voice-catalog", assets["voice_catalog"],
            "--lang", "en", "--seed", "42", "--voice", assets["voice_file"],
            "-o", output, "--", text,
        ]
    if engine == "woof":
        return [
            assets["python"], "-B", assets["profile"], "--model-dir", assets["model_dir"],
            "--voice", "juno", "--temp", "0.9", "--pause", "0.22",
            "--out", output, "--metrics", output.with_suffix(".json"), f"--text={text}",
        ]
    return [
        assets["binary"], "generate", "--device", "cpu", "--config", assets["model_config"],
        "--voice", assets["voice_file"], "--temperature", "0.3", f"--text={text}",
        "--output-path", output,
    ]


def fallback_map(path):
    """Read Kitten's pinned eSpeak table as data without loading external code."""
    module = ast.parse(path.read_text())
    try:
        fallback = next(
            node for node in module.body
            if isinstance(node, ast.ClassDef) and node.name == "EspeakFallback"
        )
        assignment = next(
            node for node in fallback.body
            if isinstance(node, ast.Assign)
            and any(isinstance(target, ast.Name) and target.id == "E2M" for target in node.targets)
        )
        table = ast.literal_eval(assignment.value.args[0].func.value)
    except (AttributeError, IndexError, StopIteration, ValueError) as exc:
        raise ValueError("unsupported Kitten eSpeak fallback source") from exc
    if not isinstance(table, dict) or not table or any(
        not isinstance(key, str) or not key or not isinstance(value, str)
        for key, value in table.items()
    ):
        raise ValueError("invalid Kitten eSpeak fallback table")
    return sorted(table.items(), key=lambda pair: -len(pair[0]))


def kitten_phonemes(spoken, espeak, mapping):
    phonemes = []
    for part in re.split(r"([,.;:!?])", spoken):
        if not part.strip():
            continue
        if part in ",.;:!?":
            phonemes.append(part)
            continue
        result = run(
            [espeak, "-q", "--ipa=3", "-v", "en-us", "--stdin"],
            stage="Kitten eSpeak", input_text=part, read_output=True,
        ).strip().replace("\u200d", "^").replace("\n", " ")
        for original, replacement in mapping:
            result = result.replace(original, replacement)
        result = re.sub(r"(\S)\u0329", r"ᵊ\1", result).replace("\u0329", "")
        for original, replacement in (
            ("o^ʊ", "O"), ("ɜːɹ", "ɜɹ"), ("ɜː", "ɜɹ"), ("ɪə", "iə"),
            ("ː", ""), ("o", "ɔ"), ("ɾ", "T"), ("ʔ", "t"), ("^", ""),
        ):
            result = result.replace(original, replacement)
        phonemes.append(result)
    return " ".join(phonemes)


def kitten_batch(config_file, manifest_path, stage):
    import numpy as np
    import onnxruntime as ort

    assets = read_assets(config_file, "kitten")
    vocabulary = json.loads(assets["vocab"].read_text())
    mapping = fallback_map(assets["fallback_source"])
    options = ort.SessionOptions()
    options.intra_op_num_threads = 4
    options.inter_op_num_threads = 1
    ort.set_seed(42)
    session = ort.InferenceSession(str(assets["model"]), options, providers=["CPUExecutionProvider"])
    with np.load(assets["voices"], allow_pickle=False) as voices:
        voice = voices["danny"]
    for index, spoken in enumerate(json.loads(manifest_path.read_text())):
        phonemes = kitten_phonemes(spoken, assets["espeak"], mapping)
        tokens = [vocabulary[symbol] for symbol in phonemes if symbol in vocabulary]
        if not tokens:
            raise ValueError("Kitten produced no usable speech tokens")
        tokens = [0, *tokens, 10, 0]
        style = voice[min(len(tokens) - 1, len(voice) - 1)][None]
        ort.set_seed(42)
        samples, durations = session.run(None, {
            "input_ids": np.array([tokens], dtype=np.int64),
            "style": style.astype(np.float32),
            "speed": np.array([1.0], dtype=np.float32),
        })
        if samples.ndim != 1 or not samples.size or not np.isfinite(samples).all():
            raise ValueError("Kitten produced invalid audio")
        per_phone = max(1, round(len(samples) / max(int(durations.sum()), 1)))
        trim = max(0, int(durations[-1]) - 1) * per_phone
        if trim and trim + per_phone < len(samples):
            samples = samples[:-trim]
        pcm = (np.clip(samples, -1, 1) * 32768).round().clip(-32768, 32767).astype("<i2")
        with wave.open(str(stage / f"raw-{index}.wav"), "wb") as target:
            write_pcm(target, pcm.tobytes())


def write_pcm(output, data):
    output.setnchannels(PCM_FORMAT[0])
    output.setsampwidth(PCM_FORMAT[1])
    output.setframerate(PCM_FORMAT[2])
    output.writeframes(data)


def read_pcm(path):
    with wave.open(str(path), "rb") as source:
        actual = (source.getnchannels(), source.getsampwidth(), source.getframerate(),
                  source.getcomptype())
        if actual != PCM_FORMAT or source.getnframes() == 0:
            raise ValueError("engine returned empty audio or an unexpected WAV format")
        data = source.readframes(source.getnframes())
        if len(data) != source.getnframes() * PCM_FORMAT[1]:
            raise ValueError("engine returned truncated audio")
        samples = array("h")
        samples.frombytes(data)
        if sys.byteorder == "big":
            samples.byteswap()
        if not any(abs(sample) >= MINIMUM_PEAK for sample in samples):
            raise ValueError("engine returned near-silent audio")
        return data


def render(config_file, name, jobs, output_dir):
    engine = PERSONAS[name]
    assets = read_assets(config_file, engine, name)
    output_dir.mkdir(parents=True, exist_ok=True)
    if any(output_dir.iterdir()):
        raise ValueError("output directory must be empty")
    planned = [(job_id, list(chunks(spoken))) for job_id, spoken in jobs]
    text_chunks = [spoken for _, turns in planned for spoken, _ in turns]
    with tempfile.TemporaryDirectory(prefix=".voice-", dir=output_dir.parent) as scratch:
        stage = Path(scratch)
        if engine == "kitten":
            manifest = stage / "kitten.json"
            manifest.write_text(json.dumps(text_chunks))
            run(
                [assets["python"], "-B", Path(__file__).resolve(), "--kitten-worker",
                 config_file, manifest, stage],
                stage="Kitten rendering", timeout=max(120, 10 * len(text_chunks)),
            )
        index = 0
        for job_id, turns in planned:
            data = []
            for spoken, pause in turns:
                raw = stage / f"raw-{index}.wav"
                if engine == "kitten":
                    data.append(read_pcm(raw))
                else:
                    env = {"WOOF_FIRST_MAX": "0", "OPENBLAS_NUM_THREADS": "1"} if engine == "woof" else None
                    run(engine_command(engine, assets, spoken, raw), stage=f"{name} synthesis", env=env)
                    normalized = stage / f"pcm-{index}.wav"
                    tempo = ["-af", "atempo=1.1"] if engine == "woof" else []
                    run([
                        assets["ffmpeg"], "-nostdin", "-v", "error", "-i", raw, *tempo,
                        "-ar", SAMPLE_RATE, "-ac", "1", "-c:a", "pcm_s16le", normalized,
                    ], stage=f"{name} PCM conversion")
                    data.append(read_pcm(normalized))
                data.append(b"\0\0" * round(SAMPLE_RATE * pause))
                index += 1
            with wave.open(str(stage / f"{job_id}.wav"), "wb") as target:
                write_pcm(target, b"".join(data))
        for job_id, _ in planned:
            (stage / f"{job_id}.wav").replace(output_dir / f"{job_id}.wav")


def main(argv=None):
    args = sys.argv[1:] if argv is None else argv
    if args and args[0] == "--kitten-worker":
        kitten_batch(*(Path(value) for value in args[1:]))
        return 0
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("assets", type=Path)
    parser.add_argument("name", choices=PERSONAS)
    parser.add_argument("jobs", type=Path)
    parser.add_argument("output_dir", type=Path)
    parsed = parser.parse_args(args)
    try:
        render(parsed.assets, parsed.name, read_jobs(parsed.jobs), parsed.output_dir)
    except (OSError, ValueError, wave.Error, EOFError) as exc:
        print(f"{parsed.name}: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
