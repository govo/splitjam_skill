#!/usr/bin/env python3
"""
score_pref.py — remember which model turns a stem into a score.

A score can be produced two ways, and they are not equally good:

  * **strong** — a strong model the user already runs (GPT-6.3 and the like) listens to the
    stem itself and writes the notes;
  * **local**  — `scripts/score/` runs the sheet model on this machine.

Which one runs is the user's decision, not the agent's, and asking it again on every
request is how a skill becomes an interview. So the answer is written once to

    ~/.config/splitjam/score-model.json      (0600, next to the MCP token)

and read back on every score job. Two things re-open the question:

  * nothing recorded yet, or the file is unreadable;
  * **the skill version changed** — a new version may change what the routes can do, so
    the recorded answer is stale and the question is asked again.

    ./scripts/score_pref.py show                 # needsAsk + the recorded answer (JSON)
    ./scripts/score_pref.py show --brief         # one line, for a report
    ./scripts/score_pref.py set --strong-model "GPT-6.3" --prefer strong
    ./scripts/score_pref.py set --no-strong-model
    ./scripts/score_pref.py set --strong-model "GPT-6.3" --prefer local
    ./scripts/score_pref.py clear                # forget it; the next score job asks again

`show` never writes and never touches the app. `set` writes one small JSON file and
nothing else. Stdlib only — this has to run on a machine with no torch, no venv and no
SplitJam running.

A one-off override ("this time use the local one") is deliberately **not** a `set`: the
recorded answer stays what the user chose for later runs.
"""

from __future__ import annotations

import argparse
import datetime
import json
import os
import pathlib
import re
import sys
from typing import Any

SKILL_ROOT = pathlib.Path(__file__).resolve().parent.parent
SKILL_FILE = SKILL_ROOT / "SKILL.md"
PREF_FILE = pathlib.Path.home() / ".config" / "splitjam" / "score-model.json"
SCHEMA_VERSION = 1


class Failure(Exception):
    def __init__(self, message: str, code: int = 2, hint: str | None = None):
        super().__init__(message)
        self.message = message
        self.code = code
        self.hint = hint


# ------------------------------------------------------------------ skill version


def skill_version() -> str | None:
    """`metadata.version` out of SKILL.md's frontmatter, or None when it cannot be read."""
    try:
        text = SKILL_FILE.read_text(encoding="utf-8")
    except OSError:
        return None
    match = re.match(r"^---\n(.*?)\n---\n", text, re.S)
    front = match.group(1) if match else text[:2000]
    found = re.search(r"^\s*version:\s*\"?([^\"\n]+)\"?\s*$", front, re.M)
    return found.group(1).strip() if found else None


# ------------------------------------------------------------------ the record


def read_pref() -> tuple[dict[str, Any] | None, str | None]:
    """(record, problem). A missing file is (None, None) — a normal first run."""
    try:
        raw = PREF_FILE.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None, None
    except OSError as error:
        return None, f"unreadable ({error})"
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError as error:
        return None, f"not JSON ({error})"
    if not isinstance(payload, dict):
        return None, "not a JSON object"
    return payload, None


def needs_ask(record: dict[str, Any] | None, problem: str | None, version: str | None) -> tuple[bool, str]:
    if problem is not None:
        return True, f"the recorded answer is {problem}"
    if record is None:
        return True, "nothing recorded yet"
    asked = record.get("askedAtSkillVersion")
    if version and asked != version:
        return True, f"recorded for skill version {asked!r}, this install is {version!r}"
    strong = record.get("strongModel")
    if not isinstance(strong, dict) or "available" not in strong:
        return True, "the record does not say whether a strong model is in use"
    if strong.get("available") and record.get("prefer") not in {"strong", "local"}:
        return True, "a strong model is in use but no route was chosen"
    return False, "recorded for this skill version"


def route_of(record: dict[str, Any] | None) -> str | None:
    """`strong` / `local` / None — what the next score job would run by default."""
    if not record:
        return None
    strong = record.get("strongModel") or {}
    if not strong.get("available"):
        return "local"
    prefer = record.get("prefer")
    return prefer if prefer in {"strong", "local"} else None


def describe(record: dict[str, Any] | None, version: str | None) -> dict[str, Any]:
    problem_record, problem = read_pref()
    record = problem_record if record is None else record
    ask, why = needs_ask(record, problem, version)
    strong = (record or {}).get("strongModel") or {}
    return {
        "path": str(PREF_FILE),
        "skillVersion": version,
        "needsAsk": ask,
        "reason": why,
        "route": route_of(record),
        "strongModel": {
            "available": bool(strong.get("available")),
            "name": strong.get("name") or None,
        },
        "prefer": (record or {}).get("prefer"),
        "askedAtSkillVersion": (record or {}).get("askedAtSkillVersion"),
        "updatedAt": (record or {}).get("updatedAt"),
    }


def brief(state: dict[str, Any]) -> str:
    if state["needsAsk"]:
        return f"score model: ASK — {state['reason']}"
    strong = state["strongModel"]
    if not strong["available"]:
        return "score model: local sheet model (no strong model in use)"
    name = strong["name"] or "strong model"
    if state["route"] == "strong":
        return f"score model: {name} listens to the stem (preferred)"
    return f"score model: local sheet model ({name} available, not preferred)"


# ------------------------------------------------------------------ writing


def write_pref(record: dict[str, Any]) -> None:
    PREF_FILE.parent.mkdir(parents=True, exist_ok=True)
    PREF_FILE.write_text(json.dumps(record, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    try:
        os.chmod(PREF_FILE, 0o600)
    except OSError:
        # A filesystem that refuses 0600 (network share, some sandboxes) still got the
        # answer; losing the mode is not worth failing the write over.
        pass


def now() -> str:
    return datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0).isoformat()


def cmd_show(args: argparse.Namespace) -> int:
    version = skill_version()
    state = describe(None, version)
    if args.brief:
        print(brief(state))
    else:
        print(json.dumps(state, indent=2, ensure_ascii=False))
    return 0


def cmd_set(args: argparse.Namespace) -> int:
    version = skill_version()
    record, problem = read_pref()
    if problem is not None:
        raise Failure(
            f"{PREF_FILE} is {problem}; clear it or fix it by hand before recording a new answer.",
            2,
            f"rm {PREF_FILE}",
        )
    record = dict(record or {})

    if args.no_strong_model and args.strong_model:
        raise Failure("--strong-model and --no-strong-model contradict each other.", 2)

    if args.no_strong_model:
        record["strongModel"] = {"available": False, "name": None}
        record["prefer"] = "local"
    elif args.strong_model:
        record["strongModel"] = {"available": True, "name": args.strong_model.strip()}

    if args.prefer:
        available = bool((record.get("strongModel") or {}).get("available"))
        if args.prefer == "strong" and not available:
            raise Failure(
                "--prefer strong needs a strong model on record; pass --strong-model <name> too.",
                2,
            )
        record["prefer"] = args.prefer
    elif "prefer" not in record:
        record["prefer"] = "local"

    record["schemaVersion"] = SCHEMA_VERSION
    record["askedAtSkillVersion"] = version
    record["updatedAt"] = now()

    ask, why = needs_ask(record, None, version)
    if ask:
        raise Failure(f"the answer is still incomplete: {why}", 2)

    write_pref(record)
    state = describe(record, version)
    print(brief(state))
    print(json.dumps(state, indent=2, ensure_ascii=False))
    return 0


def cmd_clear(args: argparse.Namespace) -> int:
    try:
        PREF_FILE.unlink()
    except FileNotFoundError:
        print(f"nothing recorded at {PREF_FILE}")
        return 0
    except OSError as error:
        raise Failure(f"could not remove {PREF_FILE}: {error}", 1)
    print(f"removed {PREF_FILE} — the next score job asks again")
    return 0


# ------------------------------------------------------------------ entry


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Read or record which model transcribes a stem into a score.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
The question, in the order it is asked:

  1. do you run a stronger model such as GPT-6.3?
  2. if yes — should it be the one that listens to the stem, instead of the local
     sheet model?

`show` answers "has this been asked for this skill version"; `set` records the answer.
""",
    )
    sub = parser.add_subparsers(dest="command")

    show = sub.add_parser("show", help="recorded answer, and whether it must be asked again")
    show.add_argument("--brief", action="store_true", help="one line instead of JSON")
    show.set_defaults(handler=cmd_show)

    setter = sub.add_parser("set", help="record the answer for this skill version")
    setter.add_argument("--strong-model", default=None, metavar="NAME",
                        help="the user runs this model, e.g. \"GPT-6.3\"")
    setter.add_argument("--no-strong-model", action="store_true",
                        help="no stronger model in use; the local sheet model is the route")
    setter.add_argument("--prefer", choices=("strong", "local"), default=None,
                        help="which route runs by default")
    setter.set_defaults(handler=cmd_set)

    clear = sub.add_parser("clear", help="forget the answer; the next score job asks again")
    clear.set_defaults(handler=cmd_clear)

    args = parser.parse_args(argv)
    if not getattr(args, "handler", None):
        parser.print_help()
        return 2

    try:
        return args.handler(args)
    except Failure as failure:
        print(f"x {failure.message}", file=sys.stderr)
        if failure.hint:
            print(f"  fix: {failure.hint}", file=sys.stderr)
        return failure.code


if __name__ == "__main__":
    sys.exit(main())
