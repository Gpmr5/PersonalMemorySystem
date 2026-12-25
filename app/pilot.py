"""Record paired, real-world measurements without storing prompts or personal details."""

import argparse
from datetime import date, datetime
import json
import os
from pathlib import Path
from statistics import median
from typing import Annotated, Literal
from zoneinfo import ZoneInfo

from pydantic import BaseModel, ConfigDict, Field, ValidationError


MINIMUM_DAYS = 5
DEFAULT_LOG = Path(".pilot/usage.jsonl")
LOCAL_ZONE = ZoneInfo("Asia/Ulaanbaatar")
Outcome = Literal["correct", "incorrect", "stale", "missing"]


class Observation(BaseModel):
    model_config = ConfigDict(extra="forbid")

    day: date
    baseline_seconds: Annotated[float, Field(gt=0, allow_inf_nan=False)]
    jarvis_seconds: Annotated[float, Field(gt=0, allow_inf_nan=False)]
    outcome: Outcome
    unnecessary_reminders: Annotated[int, Field(ge=0)] = 0


def today() -> date:
    return datetime.now(LOCAL_ZONE).date()


def record(path: Path, entry: Observation):
    if entry.day > today():
        raise ValueError("Observations must be dated today or earlier")
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    descriptor = os.open(path, os.O_CREAT | os.O_APPEND | os.O_WRONLY, 0o600)
    with os.fdopen(descriptor, "a", encoding="utf-8") as file:
        file.write(entry.model_dump_json() + "\n")


def report(path: Path):
    try:
        with path.open(encoding="utf-8") as file:
            entries = [Observation.model_validate_json(line) for line in file if line.strip()]
    except FileNotFoundError:
        entries = []
    if any(entry.day > today() for entry in entries):
        raise ValueError("The log contains a future observation")

    days = sorted({entry.day.isoformat() for entry in entries})
    correct = [entry for entry in entries if entry.outcome == "correct"]
    paired_savings = [entry.baseline_seconds - entry.jarvis_seconds for entry in correct]
    return {
        "days_recorded": len(days),
        "required_days": MINIMUM_DAYS,
        "days_remaining": max(0, MINIMUM_DAYS - len(days)),
        "complete": len(days) >= MINIMUM_DAYS,
        "dates": days,
        "observations": len(entries),
        "correct": len(correct),
        "incorrect": sum(entry.outcome == "incorrect" for entry in entries),
        "stale": sum(entry.outcome == "stale" for entry in entries),
        "missing": sum(entry.outcome == "missing" for entry in entries),
        "unnecessary_reminders": sum(entry.unnecessary_reminders for entry in entries),
        "successful_pairs": len(correct),
        "median_baseline_seconds": round(median(entry.baseline_seconds for entry in correct), 2) if correct else None,
        "median_jarvis_seconds": round(median(entry.jarvis_seconds for entry in correct), 2) if correct else None,
        "median_paired_seconds_saved": round(median(paired_savings), 2) if paired_savings else None,
        "net_seconds_saved": round(sum(entry.baseline_seconds - entry.jarvis_seconds for entry in entries), 2)
        if entries else None,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--log", type=Path, default=DEFAULT_LOG)
    actions = parser.add_subparsers(dest="command", required=True)
    add = actions.add_parser("record")
    add.add_argument("--day", type=date.fromisoformat, default=today())
    add.add_argument("--baseline-seconds", type=float, required=True)
    add.add_argument("--jarvis-seconds", type=float, required=True)
    add.add_argument("--outcome", choices=("correct", "incorrect", "stale", "missing"), required=True)
    add.add_argument("--unnecessary-reminders", type=int, default=0)
    actions.add_parser("report")
    args = parser.parse_args()
    try:
        if args.command == "record":
            entry = Observation(
                day=args.day, baseline_seconds=args.baseline_seconds,
                jarvis_seconds=args.jarvis_seconds, outcome=args.outcome,
                unnecessary_reminders=args.unnecessary_reminders,
            )
            record(args.log, entry)
            result = {"recorded": entry.day.isoformat()}
        else:
            result = report(args.log)
    except (OSError, ValueError, ValidationError) as error:
        parser.exit(2, f"Pilot measurement failed: {error}\n")
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
