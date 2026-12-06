#!/usr/bin/env python3
"""Render a two-person text script with local Woof Juno and Kokoro af_bella voices.

Write each new turn as "Speaker: dialogue". Unlabeled lines continue the current
turn. The speaker with more words gets Genie, with the first speaker winning a
tie. Use --named-hosts for scripts explicitly labeled Genie and Samantha.
Supply a new MP3 path. Use --preview-turns to render only the opening.
"""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from tempfile import TemporaryDirectory
import wave

# The workflow uses Python's isolated mode for the renderer.
sys.path.insert(0, str(Path(__file__).resolve().parent))
from pronunciation import load_pronunciations, speech_transform

FFMPEG = os.environ.get("PODCAST_FFMPEG", "ffmpeg")
NODE = os.environ.get("PODCAST_NODE", "node")
SAMPLE_RATE = 24000
SPEAKER_LINE = re.compile(r"^([\w][\w .’'-]{0,39}):\s*(.*)$")
KOKORO_CHARS = 360


@dataclass(frozen=True)
class Turn:
    speaker: str
    text: str


def parse_script(source: str) -> tuple[list[Turn], dict[str, int]]:
    turns = []
    speaker = None
    lines = []
    for number, line in enumerate(source.splitlines(), 1):
        if not line.strip():
            continue
        match = SPEAKER_LINE.fullmatch(line.lstrip())
        if match:
            if speaker is not None:
                turns.append(Turn(speaker, " ".join(" ".join(lines).split())))
            speaker, first_line = match.groups()
            speaker = speaker.strip()
            lines = [first_line]
        elif speaker is None:
            raise ValueError(f"line {number} must begin with a speaker label")
        else:
            lines.append(line)
    if speaker is not None:
        turns.append(Turn(speaker, " ".join(" ".join(lines).split())))
    counts: dict[str, int] = {}
    for index, turn in enumerate(turns, 1):
        if not turn.text:
            raise ValueError(f"turn {index} ({turn.speaker}) has no dialogue")
        counts[turn.speaker] = counts.get(turn.speaker, 0) + len(turn.text.split())
    if len(counts) != 2:
        raise ValueError(f"expected exactly two speaker labels, found {len(counts)}")
    return turns, counts


def kokoro_chunks(text: str) -> list[str]:
    """Split long inputs at punctuation or a word boundary before tokenization."""
    chunks = []
    while len(text) > KOKORO_CHARS:
        window = text[:KOKORO_CHARS + 1]
        stops = list(re.finditer(r"(?<=[.!?;,:])\s+", window))
        boundary = stops[-1].start() if stops and stops[-1].start() >= KOKORO_CHARS // 2 else window.rfind(" ")
        if boundary < 1:
            raise ValueError("Kokoro input has an overlong word")
        chunks.append(text[:boundary])
        text = text[boundary:].lstrip()
    return chunks + [text]


def ffmpeg(*args: str | Path, capture: bool = False) -> subprocess.CompletedProcess:
    return subprocess.run([FFMPEG, "-hide_banner", "-nostdin", *args], check=True, text=True,
                          capture_output=capture)


def render_kokoro(jobs: list[dict[str, str | float]], scratch: Path) -> None:
    if not jobs:
        return
    job_file = scratch / "kokoro-jobs.json"
    job_file.write_text(json.dumps(jobs), encoding="utf-8")
    subprocess.run([NODE, os.environ["PODCAST_KOKORO_RENDER"], "--in", job_file, "--out-dir", scratch],
                   check=True, stdout=subprocess.DEVNULL)


def shorten_gaps(signal, path: Path, np):
    """Shorten quiet intervals with the same threshold and fades as the preview."""
    report = ffmpeg("-i", path, "-af", "silencedetect=n=-45dB:d=0.60",
                    "-f", "null", "-", capture=True)
    cuts = []
    for match in re.finditer(r"silence_start: (\S+).*?silence_end: (\S+)", report.stderr, re.S):
        start, end = map(float, match.groups())
        if start > 0 and end < len(signal) / SAMPLE_RATE - 0.005:
            cuts.append((round((start + 0.20) * SAMPLE_RATE), round((end - 0.20) * SAMPLE_RATE)))
    fade = SAMPLE_RATE // 200
    for left, right in reversed(cuts):
        signal[left-fade:left] *= np.linspace(1, 0, fade)
        signal[right:right+fade] *= np.linspace(0, 1, fade)
        signal = np.concatenate((signal[:left], signal[right:]))
    return signal


def build_audio(turns: list[Turn], genie: str, scratch: Path, title: str) -> Path:
    woof = Path(os.environ["PODCAST_WOOF_DIR"])
    profile = Path(os.environ["PODCAST_JUNO_PROFILE"])
    sys.path[:0] = [str(profile.parent), str(woof), str(Path(__file__).resolve().parent)]
    import numpy as np
    from underdog_woof import Woof, runtime
    from runpy import run_path
    from audio import peak_and_clipping, speech_bounds, to_pcm16, trim_gain

    juno_profile = run_path(str(profile))

    juno_profile["verify_model_contract"](woof)
    juno = Woof(weights=str(woof / "woof_int8.npz"), voice="juno", temp=0.9)
    jobs = []
    clips = []
    for index, turn in enumerate(turns, 1):
        if turn.speaker == genie:
            clips.append([f"{index:04}"])
            continue
        ids = []
        for part, text in enumerate(kokoro_chunks(turn.text), 1):
            key = f"{index:04}-{part:02}"
            ids.append(key)
            jobs.append(dict(id=key, text=text, voice="af_bella", speed=1.0))
        clips.append(ids)

    with ThreadPoolExecutor(max_workers=1) as pool:
        kokoro = pool.submit(render_kokoro, jobs, scratch)
        for index, (turn, ids) in enumerate(zip(turns, clips), 1):
            if turn.speaker != genie:
                continue
            audio, _ = juno_profile["render"](juno, turn.text, runtime.RNG, SAMPLE_RATE,
                                          pause_s=0.22, seed=0)
            raw = scratch / "juno-raw.wav"
            Woof.save(str(raw), audio)
            ffmpeg("-v", "error", "-y", "-i", raw, "-af", "atempo=1.1",
                   "-ar", str(SAMPLE_RATE), "-ac", "1", scratch / f"{ids[0]}.wav")
            if index % 10 == 0:
                print(f"Rendered Genie through turn {index}/{len(turns)}", flush=True)
        kokoro.result()

    mixed = scratch / "mixed.wav"
    silence = lambda seconds: bytes(round(SAMPLE_RATE * seconds) * 2)
    with wave.open(str(mixed), "wb") as target:
        target.setparams((1, 2, SAMPLE_RATE, 0, "NONE", "not compressed"))
        for index, (turn, ids) in enumerate(zip(turns, clips), 1):
            start_time = target.tell() / SAMPLE_RATE
            for part, key in enumerate(ids):
                path = scratch / f"{key}.wav"
                with wave.open(str(path), "rb") as source:
                    if (source.getnchannels(), source.getsampwidth(), source.getframerate()) != (1, 2, SAMPLE_RATE):
                        raise ValueError(f"unexpected WAV format for turn {index}")
                    signal = np.frombuffer(source.readframes(source.getnframes()), dtype="<i2").astype(np.float32) / 32768
                start, end = speech_bounds(signal)
                if end - start < SAMPLE_RATE / 20:
                    raise ValueError(f"no usable speech in turn {index}, part {part + 1}")
                audio, _ = trim_gain(shorten_gaps(signal, path, np))
                if not np.isfinite(audio).all() or peak_and_clipping(audio)[1]:
                    raise ValueError(f"invalid audio in turn {index}, part {part + 1}")
                if part:
                    target.writeframes(silence(0.10))
                target.writeframes(to_pcm16(audio).tobytes())
            end_time = target.tell() / SAMPLE_RATE
            print(f"Turn {index:03} {turn.speaker}: {start_time:.3f}–{end_time:.3f}s")
            if index < len(turns):
                target.writeframes(silence(0.26 if turn.speaker != turns[index].speaker else 0.10))

    result = scratch / "episode.mp3"
    ffmpeg("-v", "error", "-i", mixed, "-c:a", "libmp3lame", "-b:a", "96k",
           "-metadata", f"title={title}", "-metadata",
           "comment=Voice by Underdog Woof (underdog.ai). Second voice by Kokoro af_bella.", result)
    ffmpeg("-v", "error", "-xerror", "-i", result, "-f", "null", "-")
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("script", type=Path, help="UTF-8 dialogue file")
    parser.add_argument("output", type=Path, help="new MP3 path")
    parser.add_argument("--title", default="Two-voice podcast", help="MP3 title metadata")
    parser.add_argument("--pronunciations", type=Path, help="local JSON dictionary of spoken spellings")
    parser.add_argument("--preview-turns", type=int, help="render only the first N turns")
    parser.add_argument("--named-hosts", action="store_true",
                        help="require Genie and Samantha labels and keep their assigned voices")
    args = parser.parse_args()
    if args.preview_turns is not None and args.preview_turns < 1:
        parser.error("--preview-turns must be positive")
    try:
        source = args.script.resolve()
        destination = args.output.absolute()
        if destination.suffix.lower() != ".mp3":
            raise ValueError("output filename must end in .mp3")
        if os.path.lexists(destination):
            raise FileExistsError(f"output already exists: {destination}")
        turns, counts = parse_script(source.read_text(encoding="utf-8-sig"))
        if args.named_hosts and counts.keys() != {"Genie", "Samantha"}:
            raise ValueError("--named-hosts requires Genie and Samantha speaker labels")
        genie = "Genie" if args.named_hosts else max(counts, key=counts.__getitem__)
        for name, count in counts.items():
            voice = "Genie (Woof Juno)" if name == genie else "Samantha (Kokoro af_bella)"
            print(f"{name}: {voice}, {count} words", flush=True)
        if args.preview_turns is not None:
            turns = turns[:args.preview_turns]
        print(f"Rendering {len(turns)} turns locally", flush=True)

        # Fixed thread counts keep numeric behavior independent of the caller's shell.
        for name in ("OPENBLAS_NUM_THREADS", "OMP_NUM_THREADS", "VECLIB_MAXIMUM_THREADS"):
            os.environ[name] = "1"
        os.environ["PYTHONDONTWRITEBYTECODE"] = "1"
        with TemporaryDirectory(prefix=".podcast-", dir=destination.parent) as directory:
            speak = speech_transform(load_pronunciations(args.pronunciations))
            spoken_turns = [Turn(turn.speaker, speak(turn.text)) for turn in turns]
            result = build_audio(spoken_turns, genie, Path(directory), args.title)
            # The temporary file is on the destination filesystem. Publish without clobbering.
            os.link(result, destination)
        print(f"Saved {destination}")
    except (ValueError, OSError, KeyError, ImportError, subprocess.CalledProcessError) as error:
        print(f"Podcast render failed: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.dont_write_bytecode = True
    raise SystemExit(main())
