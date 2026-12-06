#!/usr/bin/env python3
"""Render a two-person text script with local voices.

Write each new turn as "Speaker: dialogue". Unlabeled lines continue the current
turn. The speaker with more words gets Genie, with the first speaker winning a
tie. Use --named-hosts for scripts explicitly labeled Genie and Samantha.
Use --cast with a local voice renderer for Speaker One and Speaker Two scripts.
Supply a new MP3 path. Use --preview-turns to render only the opening.
"""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager, nullcontext, suppress
from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
from tempfile import TemporaryDirectory
import wave

# The workflow uses Python's isolated mode for the renderer.
sys.path.insert(0, str(Path(__file__).resolve().parent))
from casting import RENDER_VOICES, SPEAKER_LABELS, VOICE_POOL, voice_renderer_command
from pronunciation import load_pronunciations, speech_transform
from turn_cache import TurnCache

FFMPEG = os.environ.get("PODCAST_FFMPEG", "ffmpeg")
NODE = os.environ.get("PODCAST_NODE", "node")
SAMPLE_RATE = 24000
SPEAKER_LINE = re.compile(r"^([\w][\w .’'-]{0,39}):\s*(.*)$")
KOKORO_CHARS = 360
VOICE_TIMEOUT = 540
JUNO_CREDIT = "Voice by Underdog Woof (underdog.ai)"


@dataclass(frozen=True)
class Turn:
    speaker: str
    text: str


class CastCancellation:
    def __init__(self):
        self.received = None
        self.waiting = False

    def check(self):
        if self.received is not None:
            raise ValueError(f"render cancelled by {self.received.name}")

    def receive(self, signum, _frame):
        if self.received is None:
            self.received = signal.Signals(signum)
            if self.waiting:
                self.check()

    @contextmanager
    def listen(self):
        previous = {sig: signal.signal(sig, self.receive) for sig in (signal.SIGTERM, signal.SIGINT)}
        try:
            yield
        finally:
            for sig, handler in previous.items():
                signal.signal(sig, handler)

    def run(self, command, *, timeout=None, capture=False, cancel_grace=0):
        output = subprocess.PIPE if capture else None
        self.check()
        with subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=output, stderr=output,
                              start_new_session=True, text=True) as child:
            try:
                # Raise asynchronously only after the process is available for cleanup.
                self.waiting = True
                self.check()
                stdout, stderr = child.communicate(timeout=timeout)
            except (ValueError, subprocess.TimeoutExpired):
                self.waiting = False
                if cancel_grace:
                    child.terminate()
                    try:
                        child.wait(timeout=cancel_grace)
                    except subprocess.TimeoutExpired:
                        pass
                    else:
                        raise
                with suppress(ProcessLookupError):
                    os.killpg(child.pid, signal.SIGKILL)
                raise
            finally:
                self.waiting = False
        self.check()
        result = subprocess.CompletedProcess(command, child.returncode, stdout, stderr)
        result.check_returncode()
        return result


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


def ffmpeg(*args: str | Path, capture: bool = False,
           cancellation: CastCancellation | None = None) -> subprocess.CompletedProcess:
    command = [FFMPEG, "-hide_banner", "-nostdin", *args]
    if cancellation is not None:
        return cancellation.run(command, capture=capture)
    return subprocess.run(command, check=True, text=True, capture_output=capture)


def render_kokoro(jobs: list[dict[str, str | float]], scratch: Path) -> None:
    if not jobs:
        return
    job_file = scratch / "kokoro-jobs.json"
    job_file.write_text(json.dumps(jobs), encoding="utf-8")
    subprocess.run([NODE, os.environ["PODCAST_KOKORO_RENDER"], "--in", job_file, "--out-dir", scratch],
                   check=True, stdout=subprocess.DEVNULL)


def shorten_gaps(signal, path: Path, np, cancellation: CastCancellation | None = None):
    """Shorten quiet intervals with the same threshold and fades as the preview."""
    report = ffmpeg("-i", path, "-af", "silencedetect=n=-45dB:d=0.60",
                    "-f", "null", "-", capture=True, cancellation=cancellation)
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
    from underdog_woof import Woof, runtime
    from runpy import run_path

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

    paths = [[scratch / f"{key}.wav" for key in ids] for ids in clips]
    return assemble_audio(turns, paths, scratch, title, f"{JUNO_CREDIT}. Second voice by Kokoro af_bella.")


def build_cast_audio(turns: list[Turn], cast: dict[str, str], command: list[str],
                     pronunciations: dict[str, str], scratch: Path, title: str,
                     cancellation: CastCancellation, cache: TurnCache | None = None,
                     manifest_path: Path | None = None) -> Path:
    if len(turns) > 9999:
        raise ValueError("--cast supports at most 9999 turns")
    if cache is not None:
        cache.verify_runtime(manifest_path, command, cast.values(), cancellation.check)
    clips = [[] for _ in turns]
    pending = []
    for position, (speaker, voice) in enumerate(cast.items(), 1):
        rules = {"doorknob": "door knob", **pronunciations} if voice == "Juno" else pronunciations
        speak = speech_transform(rules)
        output_dir = scratch / f"voice-{position}"
        jobs = []
        for index, turn in enumerate(turns, 1):
            if turn.speaker != speaker:
                continue
            job_id = f"{index:04}"
            spoken = speak(turn.text)
            output = output_dir / f"{job_id}.wav"
            if cache is not None:
                cancellation.check()
                key = cache.key(voice, spoken)
                cached = scratch / f"cached-{job_id}.wav"
                if cache.restore(key, cached):
                    clips[index - 1].append(cached)
                    continue
                pending.append((key, output))
            jobs.append({"id": job_id, "text": spoken})
            clips[index - 1].append(output)
        if not jobs:
            continue

        output_dir.mkdir()
        job_file = scratch / f"voice-{position}.json"
        job_file.write_text(json.dumps(jobs, ensure_ascii=False), encoding="utf-8")
        try:
            cancellation.run([*command, voice, job_file, output_dir], timeout=VOICE_TIMEOUT)
        except subprocess.TimeoutExpired as error:
            raise ValueError(f"{voice} voice renderer timed out after {VOICE_TIMEOUT} seconds") from error
        except subprocess.CalledProcessError as error:
            raise ValueError(f"{voice} voice renderer failed with exit status {error.returncode}") from error
        expected = {f"{job['id']}.wav" for job in jobs}
        entries = list(output_dir.iterdir())
        produced = {path.name for path in entries if not path.is_symlink() and path.is_file()}
        missing = expected - produced
        unexpected = {path.name for path in entries} - expected
        if missing or unexpected:
            raise ValueError(f"{voice} voice renderer returned invalid WAV files "
                             f"(missing: {sorted(missing)}, unexpected: {sorted(unexpected)})")

    comment = JUNO_CREDIT if "Juno" in cast.values() else None
    result = assemble_audio(turns, clips, scratch, title, comment, cancellation)
    if cache is not None:
        cache.verify_runtime(manifest_path, command, cast.values(), cancellation.check)
        cache.save(pending, cancellation.check)
    return result


def assemble_audio(turns: list[Turn], clips: list[list[Path]], scratch: Path, title: str,
                   comment: str | None, cancellation: CastCancellation | None = None) -> Path:
    import numpy as np
    from audio import peak_and_clipping, speech_bounds, to_pcm16, trim_gain

    mixed = scratch / "mixed.wav"
    silence = lambda seconds: bytes(round(SAMPLE_RATE * seconds) * 2)
    with wave.open(str(mixed), "wb") as target:
        target.setparams((1, 2, SAMPLE_RATE, 0, "NONE", "not compressed"))
        for index, (turn, paths) in enumerate(zip(turns, clips), 1):
            start_time = target.tell() / SAMPLE_RATE
            for part, path in enumerate(paths):
                with wave.open(str(path), "rb") as source:
                    if (source.getnchannels(), source.getsampwidth(), source.getframerate()) != (1, 2, SAMPLE_RATE):
                        raise ValueError(f"unexpected WAV format for turn {index}")
                    frames = source.readframes(source.getnframes())
                    if len(frames) != source.getnframes() * 2:
                        raise ValueError(f"truncated WAV data for turn {index}")
                    signal = np.frombuffer(frames, dtype="<i2").astype(np.float32) / 32768
                start, end = speech_bounds(signal)
                if end - start < SAMPLE_RATE / 20:
                    raise ValueError(f"no usable speech in turn {index}, part {part + 1}")
                audio, _ = trim_gain(shorten_gaps(signal, path, np, cancellation))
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
    metadata = ["-metadata", f"comment={comment}"] if comment else []
    ffmpeg("-v", "error", "-i", mixed, "-c:a", "libmp3lame", "-b:a", "96k",
           "-metadata", f"title={title}", *metadata, result, cancellation=cancellation)
    ffmpeg("-v", "error", "-xerror", "-i", result, "-f", "null", "-", cancellation=cancellation)
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("script", type=Path, help="UTF-8 dialogue file")
    parser.add_argument("output", type=Path, help="new MP3 path")
    parser.add_argument("--title", default="Two-voice podcast", help="MP3 title metadata")
    parser.add_argument("--pronunciations", type=Path, help="local JSON dictionary of spoken spellings")
    parser.add_argument("--preview-turns", type=int, help="render only the first N turns")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--named-hosts", action="store_true",
                      help="require Genie and Samantha labels and keep their assigned voices")
    mode.add_argument("--cast", nargs=2, choices=VOICE_POOL, metavar="VOICE",
                      help="assign voices to Speaker One and Speaker Two in order")
    mode.add_argument("--archived-cast", dest="cast", nargs=2, choices=RENDER_VOICES,
                      help=argparse.SUPPRESS)
    parser.add_argument("--voice-renderer-json", help="local voice renderer command as a JSON array")
    parser.add_argument("--turn-cache", type=Path, help="private episode directory for cast turn reuse")
    parser.add_argument("--voice-runtime-sha256", help="verified runtime digest for cast turn reuse")
    parser.add_argument("--voice-runtime-manifest", type=Path, help="local file hashes for the cast runtime")
    args = parser.parse_args()
    if args.preview_turns is not None and args.preview_turns < 1:
        parser.error("--preview-turns must be positive")
    if (args.cast is None) != (args.voice_renderer_json is None):
        parser.error("--cast and --voice-renderer-json must be used together")
    if args.cast and args.cast[0] == args.cast[1]:
        parser.error("--cast requires two distinct voices")
    cache_flags = [args.turn_cache, args.voice_runtime_sha256, args.voice_runtime_manifest]
    if any(flag is not None for flag in cache_flags) and None in cache_flags:
        parser.error("--turn-cache, --voice-runtime-sha256, and --voice-runtime-manifest must be used together")
    if args.turn_cache is not None and not args.cast:
        parser.error("--turn-cache requires --cast")
    try:
        source = args.script.resolve()
        destination = args.output.absolute()
        if destination.suffix.lower() != ".mp3":
            raise ValueError("output filename must end in .mp3")
        if os.path.lexists(destination):
            raise FileExistsError(f"output already exists: {destination}")
        turns, counts = parse_script(source.read_text(encoding="utf-8-sig"))
        cast = dict(zip(SPEAKER_LABELS, args.cast)) if args.cast else None
        if cast:
            if counts.keys() != cast.keys():
                raise ValueError("--cast requires Speaker One and Speaker Two speaker labels")
            command = voice_renderer_command(json.loads(args.voice_renderer_json))
            voices = cast
        else:
            if args.named_hosts and counts.keys() != {"Genie", "Samantha"}:
                raise ValueError("--named-hosts requires Genie and Samantha speaker labels")
            genie = "Genie" if args.named_hosts else max(counts, key=counts.__getitem__)
            voices = {name: "Genie (Woof Juno)" if name == genie else "Samantha (Kokoro af_bella)"
                      for name in counts}
        for name, count in counts.items():
            print(f"{name}: {voices[name]}, {count} words", flush=True)
        if args.preview_turns is not None:
            turns = turns[:args.preview_turns]
        print(f"Rendering {len(turns)} turns locally", flush=True)

        # Fixed thread counts keep numeric behavior independent of the caller's shell.
        for name in ("OPENBLAS_NUM_THREADS", "OMP_NUM_THREADS", "VECLIB_MAXIMUM_THREADS"):
            os.environ[name] = "1"
        os.environ["PYTHONDONTWRITEBYTECODE"] = "1"
        cancellation = CastCancellation() if cast else None
        cache = TurnCache(args.turn_cache, args.voice_runtime_sha256) if args.turn_cache is not None else None
        signals = cancellation.listen() if cancellation else nullcontext()
        with signals, TemporaryDirectory(prefix=".podcast-", dir=destination.parent) as directory:
            pronunciations = load_pronunciations(args.pronunciations)
            if cast:
                result = build_cast_audio(turns, cast, command, pronunciations, Path(directory), args.title,
                                          cancellation, cache, args.voice_runtime_manifest)
                cancellation.check()
            else:
                speak = speech_transform(pronunciations)
                spoken_turns = [Turn(turn.speaker, speak(turn.text)) for turn in turns]
                result = build_audio(spoken_turns, genie, Path(directory), args.title)
            # The temporary file is on the destination filesystem. Publish without clobbering.
            os.link(result, destination)
        print(f"Saved {destination}")
    except (ValueError, OSError, EOFError, KeyError, ImportError, wave.Error, subprocess.CalledProcessError) as error:
        print(f"Podcast render failed: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.dont_write_bytecode = True
    raise SystemExit(main())
