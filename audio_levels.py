#!/usr/bin/env python3
"""Measure the final encoded audio without modifying it."""
from __future__ import annotations

import argparse
from dataclasses import asdict, dataclass
import json
import math
import os
from pathlib import Path
import re
from statistics import median
import subprocess
import sys

POLICY = "speech-levels-v1"
MIN_LUFS, MAX_LUFS = -26.0, -14.0
MAX_PEAK_DBTP = -0.5
SILENCE_SECONDS = 2.0
DROP_DB, DROP_SECONDS = 10.0, 15
REFERENCE_SECONDS = 10
RMS_KEY = "lavfi.astats.Overall.RMS_level="
FILTERS = (
    f"asetpts=N/SR/TB,silencedetect=n=-45dB:d={SILENCE_SECONDS},"
    "ebur128=peak=true:framelog=verbose,aresample=24000,asetnsamples=n=24000:p=0,"
    "astats=metadata=1:reset=1:measure_perchannel=none:measure_overall=RMS_level,"
    f"ametadata=print:key={RMS_KEY[:-1]}:file=-"
)


@dataclass(frozen=True)
class AudioLevels:
    policy: str
    integrated_lufs: float | None
    true_peak_dbtp: float | None
    extended_silence: tuple[tuple[float, float], ...]
    weak_passages: tuple[tuple[int, int], ...]
    issues: tuple[str, ...]


def weak_passages(levels: list[float]) -> tuple[tuple[int, int], ...]:
    """Find sustained drops against the strongest ten-second median."""
    if len(levels) < REFERENCE_SECONDS:
        return ()
    baseline = max(median(levels[i:i + REFERENCE_SECONDS])
                   for i in range(len(levels) - REFERENCE_SECONDS + 1))
    if not math.isfinite(baseline):
        return ()
    passages = []
    start = 0
    for index, level in enumerate([*levels, math.inf]):
        if level <= baseline - DROP_DB:
            continue
        if index - start >= DROP_SECONDS:
            passages.append((start, index))
        start = index + 1
    return tuple(passages)


def finite_measurement(pattern: str, summary: str) -> float | None:
    match = re.search(pattern, summary, re.MULTILINE)
    if match is None:
        raise ValueError("FFmpeg did not return a complete audio-level summary")
    value = float(match[1])
    return value if math.isfinite(value) else None


def measure(path: Path) -> AudioLevels:
    command = [os.environ.get("PODCAST_FFMPEG", "ffmpeg"), "-hide_banner", "-nostdin",
               "-nostats", "-xerror", "-i", str(path.resolve()), "-map", "0:a:0",
               "-af", FILTERS, "-f", "null", "-"]
    try:
        result = subprocess.run(command, capture_output=True, text=True, timeout=180, check=True)
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as error:
        raise ValueError("FFmpeg could not decode and measure the audio") from error
    summary = result.stderr.rsplit("Summary:", 1)[-1]
    integrated = finite_measurement(r"^\s*I:\s+(\S+) LUFS", summary)
    peak = finite_measurement(r"^\s*Peak:\s+(\S+) dBFS", summary)
    levels = [float(line.removeprefix(RMS_KEY)) for line in result.stdout.splitlines() if line.startswith(RMS_KEY)]
    if not levels or any(math.isnan(level) or level == math.inf for level in levels):
        raise ValueError("FFmpeg did not return usable RMS samples")
    starts = re.findall(r"silence_start: (\S+)", result.stderr)
    ends = re.findall(r"silence_end: (\S+)", result.stderr)
    if len(starts) != len(ends):
        raise ValueError("FFmpeg did not return complete silence intervals")
    silence = tuple(zip(map(float, starts), map(float, ends)))
    weak = weak_passages(levels)
    issues = []
    if integrated is None or not MIN_LUFS <= integrated <= MAX_LUFS:
        issues.append(f"integrated loudness must be between {MIN_LUFS:g} and {MAX_LUFS:g} LUFS")
    if peak is None or peak > MAX_PEAK_DBTP:
        issues.append(f"true peak must be at or below {MAX_PEAK_DBTP:g} dBTP")
    if silence:
        issues.append(f"silence of at least {SILENCE_SECONDS:g} seconds")
    if weak:
        issues.append(f"a level drop of at least {DROP_DB:g} dB lasting {DROP_SECONDS} seconds")
    return AudioLevels(POLICY, integrated, peak, silence, weak, tuple(issues))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("audio", type=Path)
    args = parser.parse_args()
    try:
        report = measure(args.audio)
    except (OSError, ValueError) as error:
        print(f"Audio check failed: {error}", file=sys.stderr)
        return 1
    print(json.dumps(asdict(report), allow_nan=False))
    return int(bool(report.issues))


if __name__ == "__main__":
    raise SystemExit(main())
