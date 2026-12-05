#!/usr/bin/env python3
"""Write macOS job definitions without loading them."""
import argparse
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
    args = parser.parse_args()
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9.-]+", args.label):
        parser.error("label must contain only letters, numbers, dots, or hyphens")
    program = Path(__file__).resolve().parents[1] / "podcast.py"
    command = [str(args.python.resolve()), str(program)]
    schedules = {"run": [(8, 35), (9, 5)], "check": [(10, 0)]}
    jobs = {}
    for action, times in schedules.items():
        label = f"{args.label}.{action}"
        argv = [*command, action, str(args.config.resolve())]
        if args.launcher is not None:
            argv.insert(0, str(args.launcher.resolve()))
        jobs[label] = {"Label": label, "ProgramArguments": argv,
                       "StartCalendarInterval": [{"Hour": hour, "Minute": minute} for hour, minute in times],
                       "StandardOutPath": str((args.destination / f"{label}.out.log").resolve()),
                       "StandardErrorPath": str((args.destination / f"{label}.err.log").resolve())}
    if any((args.destination / f"{label}.plist").exists() for label in jobs):
        parser.error("destination already contains a generated job definition")
    args.destination.mkdir(parents=True, exist_ok=True)
    for label, job in jobs.items():
        with (args.destination / f"{label}.plist").open("xb") as output:
            plistlib.dump(job, output)


if __name__ == "__main__":
    main()
