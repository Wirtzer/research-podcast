#!/usr/bin/env python3
"""Maintain reviewed phonetic spellings for the two local podcast voices."""
from __future__ import annotations

import argparse
from pathlib import Path
import fcntl
import json
import os
import re
import sys
import tempfile

DEFAULT_PRONUNCIATIONS = {
    "ai": "A I",
    "arxiv": "archive",
    "cryptography": "kriptography",
}
MAX_DICTIONARY_BYTES = 64_000


def normalized_rules(value) -> dict[str, str]:
    if not isinstance(value, dict):
        raise ValueError("pronunciations must be a JSON object of terms and spoken spellings")
    rules = {}
    for term, spoken in value.items():
        if not isinstance(term, str) or not isinstance(spoken, str):
            raise ValueError("pronunciation terms and spellings must be strings")
        if (not 1 <= len(term.strip()) <= 100 or not 1 <= len(spoken.strip()) <= 160
                or any(ord(character) < 32 for character in term + spoken)):
            raise ValueError("pronunciation entries must be short, nonempty, single-line text")
        key = term.strip().lower()
        if key in rules:
            raise ValueError(f"duplicate pronunciation for {term!r}")
        rules[key] = spoken.strip()
    return rules


def read_overrides(path: Path) -> dict[str, str]:
    with path.open("rb") as stream:
        data = stream.read(MAX_DICTIONARY_BYTES + 1)
    if len(data) > MAX_DICTIONARY_BYTES:
        raise ValueError("pronunciation dictionary exceeds the supported size")
    return normalized_rules(json.loads(data))


def load_pronunciations(path: Path | str | None = None) -> dict[str, str]:
    return {**DEFAULT_PRONUNCIATIONS, **(read_overrides(Path(path)) if path is not None else {})}


def speech_transform(rules: dict[str, str]):
    spellings = sorted(rules, key=len, reverse=True)
    if not spellings:
        return lambda text: text
    alternatives = "|".join(f"({re.escape(term)})" for term in spellings)
    pattern = re.compile(r"(?<!\w)(?:" + alternatives + r")(?!\w)", re.I)
    return lambda text: pattern.sub(lambda match: rules[spellings[match.lastindex - 1]], text)


def remember(path: Path, term: str, spoken: str) -> None:
    update = normalized_rules({term: spoken})
    with path.with_name(f".{path.name}.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        rules = read_overrides(path) if path.exists() else {}
        data = (json.dumps({**rules, **update}, ensure_ascii=False, sort_keys=True, indent=2) + "\n").encode()
        if len(data) > MAX_DICTIONARY_BYTES:
            raise ValueError("pronunciation dictionary exceeds the supported size")
        with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".pronunciation-", delete=False) as stream:
            stage = Path(stream.name)
            try:
                stream.write(data)
                stream.flush()
                os.fsync(stream.fileno())
                stage.replace(path)
            finally:
                stage.unlink(missing_ok=True)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["set"])
    parser.add_argument("dictionary", type=Path)
    parser.add_argument("term")
    parser.add_argument("spoken")
    args = parser.parse_args()
    try:
        remember(args.dictionary, args.term, args.spoken)
    except (OSError, ValueError) as error:
        print(f"Pronunciation update failed: {error}", file=sys.stderr)
        return 1
    print(f"Saved the spoken spelling for {args.term!r} in {args.dictionary}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
