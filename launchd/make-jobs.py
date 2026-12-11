#!/usr/bin/env python3
"""Write macOS job definitions without loading them."""
import argparse
import json
from pathlib import Path
import plistlib
import re


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("python", type=Path)
    parser.add_argument("config", type=Path)
    parser.add_argument("destination", type=Path)
    parser.add_argument("--label", default="local.research-podcast")
    parser.add_argument("--launcher", type=Path, help="optional private executable that sets up runtime credentials")
    parser.add_argument("--context", type=Path, help="live_context.py config; refreshes weather and markets before each run")
    parser.add_argument("--feed", type=Path, help="feed.py config; publishes after each run and serves the feed")
    args = parser.parse_args()
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9.-]+", args.label):
        parser.error("label must contain only letters, numbers, dots, or hyphens")
    repo = Path(__file__).resolve().parents[1]
    python = str(args.python.resolve())
    config = str(args.config.resolve())
    commands = {"run": ([python, str(repo / "podcast.py"), "run", config], [(8, 35), (9, 5)]),
                "check": ([python, str(repo / "podcast.py"), "check", config], [(10, 0)])}
    if args.context is not None:
        output = json.loads(args.config.read_bytes()).get("newsletter_context")
        if not output:
            parser.error("--context needs newsletter_context set in the podcast config")
        commands["context"] = ([python, str(repo / "live_context.py"), str(args.context.resolve()), output],
                               [(8, 33), (9, 3)])
    if args.feed is not None:
        feed = str(args.feed.resolve())
        commands["feed"] = ([python, str(repo / "feed.py"), "publish", feed], [(8, 55), (9, 25), (10, 5)])
        commands["feed-server"] = ([python, str(repo / "feed.py"), "serve", feed], None)
    jobs = {}
    for action, (argv, times) in commands.items():
        label = f"{args.label}.{action}"
        if args.launcher is not None and action in ("run", "check"):
            argv = [str(args.launcher.resolve()), *argv]
        job = {"Label": label, "ProgramArguments": argv,
               "StandardOutPath": str((args.destination / f"{label}.out.log").resolve()),
               "StandardErrorPath": str((args.destination / f"{label}.err.log").resolve())}
        if times is None:
            job.update(RunAtLoad=True, KeepAlive=True, ThrottleInterval=30)
        else:
            job["StartCalendarInterval"] = [{"Hour": hour, "Minute": minute} for hour, minute in times]
        jobs[label] = job
    if any((args.destination / f"{label}.plist").exists() for label in jobs):
        parser.error("destination already contains a generated job definition")
    args.destination.mkdir(parents=True, exist_ok=True)
    for label, job in jobs.items():
        with (args.destination / f"{label}.plist").open("xb") as output:
            plistlib.dump(job, output)


if __name__ == "__main__":
    main()
