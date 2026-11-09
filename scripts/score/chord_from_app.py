#!/usr/bin/env python3
"""Attach the App's chord chart to a ScoreDocument, in bars and 16th ticks.

The chord chart is timed on real time and has nothing to do with bar lines — the App lays
`record.chordSegments` over whatever grid the project currently has. This script is the one
place that translation happens on the skill side, so the merge step never has to guess:

    chords (seconds)  +  grid (bpm / meter / boundaries)  ->  measures[].chords[{tick, name}]

Two ways in:

    # a live project (chord_get through mcp.py; the tool name is chord_sheet_get on new builds)
    python3 chord_from_app.py --project "Midnight Drive" --doc merged.score.json --out final.score.json

    # offline, from a saved chord_get payload (self-test, no app needed)
    python3 chord_from_app.py --app-json chords.json --doc merged.score.json \
        --out final.score.json --musicxml final.musicxml

Rules that are deliberate, not incidental:

  * The chart replaces the document's chords by default. The chart is the truth; keeping the
    score's own chords would leave two versions of the same bar. `--keep-existing` appends
    instead, for the rare case where the score already carries marks the chart does not.
  * A segment that spans several bars puts **one** mark on its first bar. Repeating it on
    every bar would print the same chord four times on the page; a renderer already holds a
    chord until the next one. `--repeat-spanning` exists for text exports only.
  * A label the writer cannot parse (`N`, `Am7/G`, a rehearsal mark) is still written, and
    reported as `unparsedChords` instead of being dropped silently.
"""

from __future__ import annotations

import argparse
import json
import pathlib
import subprocess
import sys
from typing import Any, Sequence

HERE = pathlib.Path(__file__).resolve().parent
SKILL_ROOT = HERE.parent.parent

import musicxml_writer  # noqa: E402  (same directory, run as a script)

DIVISIONS = musicxml_writer.DIVISIONS
MCP = SKILL_ROOT / "scripts" / "mcp.py"

#: Keys a chord payload can hide its segments behind, in the order they are tried.
SEGMENT_KEYS = ("segments", "chordSegments", "chord_segments")

#: Labels that mean "no chord". They are counted, not listed as parse failures — a chart
#: with a silent bar is correct, not malformed.
NO_CHORD_LABELS = {"N", "NC", "NONE", "X", "-"}
WRAPPER_KEYS = ("result", "data", "chart", "sheet", "payload")


class ChordError(RuntimeError):
    """The payload or the target document cannot be used as given."""


# ------------------------------------------------------------------ payload


def unwrap(payload: Any) -> dict[str, Any]:
    """Find the object that actually holds the segments, whatever the envelope."""
    if isinstance(payload, list):
        return {"segments": payload}
    if not isinstance(payload, dict):
        raise ChordError("chord payload is neither an object nor a list")

    if any(key in payload for key in SEGMENT_KEYS):
        return payload
    for key in WRAPPER_KEYS:
        inner = payload.get(key)
        if isinstance(inner, (dict, list)):
            return unwrap(inner)
    # An MCP error envelope is worth naming precisely: the fix is in the app, not here.
    error = payload.get("error")
    if isinstance(error, dict) and error.get("code"):
        raise ChordError(
            f"chord_get returned {error.get('code')}: {error.get('message') or 'no message'}"
        )
    raise ChordError("no `segments` in the payload — is this a chord chart at all?")


def segments_of(payload: dict[str, Any]) -> list[dict[str, Any]]:
    for key in SEGMENT_KEYS:
        found = payload.get(key)
        if isinstance(found, list):
            return [item for item in found if isinstance(item, dict)]
    return []


def load_payload(path: str) -> dict[str, Any]:
    try:
        raw = pathlib.Path(path).expanduser().read_text(encoding="utf-8")
    except OSError as error:
        raise ChordError(f"cannot read {path}: {error.strerror}")
    try:
        return unwrap(json.loads(raw))
    except json.JSONDecodeError as error:
        raise ChordError(f"{path} is not JSON: {error}")


def fetch_from_app(project: str, extra: Sequence[str]) -> dict[str, Any]:
    """Ask the running app. The script never stores a second copy of the chart."""
    command = [sys.executable, str(MCP), "call", "chord_get", f"project={project}", *extra]
    completed = subprocess.run(command, capture_output=True, text=True)
    if completed.returncode != 0:
        detail = (completed.stderr or completed.stdout).strip().splitlines()
        raise ChordError(
            f"chord_get failed ({completed.returncode}): {detail[0] if detail else 'no output'}"
        )
    try:
        return unwrap(json.loads(completed.stdout))
    except json.JSONDecodeError:
        raise ChordError("chord_get did not return JSON — run `scripts/mcp.py doctor` first")


# --------------------------------------------------------------------- grid


def beat_seconds(document: dict[str, Any]) -> float:
    bpm = float(document.get("bpm") or 120.0)
    unit = float(document.get("beatUnit") or 4.0)
    return 60.0 / bpm * (4.0 / unit)


def boundaries_of(document: dict[str, Any]) -> list[float]:
    boundaries = [float(value) for value in (document.get("measureBoundaries") or [])]
    if len(boundaries) >= 2:
        return boundaries
    # No grid in the document: derive one from bpm / meter so the chart still lands in bars.
    beat = beat_seconds(document)
    per_bar = float(document.get("beatsPerBar") or 4)
    count = int(document.get("measureCount") or 1)
    return [round(index * beat * per_bar, 4) for index in range(count + 1)]


def measure_index(boundaries: Sequence[float], seconds: float) -> int | None:
    if seconds < boundaries[0] or seconds >= boundaries[-1]:
        return None
    low, high = 0, len(boundaries) - 1
    while low < high - 1:
        middle = (low + high) // 2
        if boundaries[middle] <= seconds:
            low = middle
        else:
            high = middle
    return low


def synthetic_document(
    payload: dict[str, Any],
    *,
    bpm: float,
    beats_per_bar: int,
    beat_unit: int,
    duration: float | None,
) -> dict[str, Any]:
    """A document just big enough to hold the chart, when no score was handed over."""
    segments = segments_of(payload)
    song = payload.get("song") or {}
    end = duration or song.get("duration") or max(
        (float(item.get("end") or 0) for item in segments), default=0.0
    )
    end = max(float(end or 0.0), 1.0)
    beat = 60.0 / bpm * (4.0 / beat_unit)
    bar = beat * beats_per_bar
    count = max(1, int(-(-end // bar)))  # ceil
    return {
        "bpm": bpm,
        "beatsPerBar": beats_per_bar,
        "beatUnit": beat_unit,
        "keyFifths": 0,
        "measureBoundaries": [round(index * bar, 4) for index in range(count + 1)],
        "staves": [{
            "stemRaw": "chords",
            "clef": "treble",
            "measures": [{"notes": [], "chords": [], "lyrics": []} for _ in range(count)],
        }],
    }


# ---------------------------------------------------------------- placement


def place(
    document: dict[str, Any],
    payload: dict[str, Any],
    *,
    keep_existing: bool = False,
    repeat_spanning: bool = False,
) -> dict[str, Any]:
    staff = document["staves"][0]
    measures = staff["measures"]
    boundaries = boundaries_of(document)
    beat = beat_seconds(document)
    capacity = musicxml_writer.ticks_per_measure(document)

    if not keep_existing:
        for measure in measures:
            measure["chords"] = []

    report: dict[str, Any] = {
        "segments": 0,
        "placed": 0,
        "outsideGrid": 0,
        "spanningBars": 0,
        "noChord": 0,
        "unparsedChords": [],
        "firstBar": None,
        "lastBar": None,
        "labels": {},
    }

    for segment in segments_of(payload):
        label = str(segment.get("label") or "").strip()
        start = segment.get("start")
        if not label or start is None:
            continue
        report["segments"] += 1
        start = float(start)
        end = float(segment.get("end") or start)
        index = measure_index(boundaries, start)
        if index is None or index >= len(measures):
            # A chart that outlives the score (or a re-grid) is a data problem, not an error:
            # say how many segments fell outside instead of failing the whole write.
            report["outsideGrid"] += 1
            continue

        tick = int(round((start - boundaries[index]) / beat * DIVISIONS))
        # A segment that starts within a millisecond of the next bar line belongs to that
        # bar; without the clamp it would sit at tick == capacity and read as bar + 1.
        tick = max(0, min(tick, capacity - 1))
        bars = [index]
        if repeat_spanning:
            tail = measure_index(boundaries, max(start, end - 1e-6))
            if tail is not None:
                bars = list(range(index, min(tail, len(measures) - 1) + 1))
                if len(bars) > 1:
                    report["spanningBars"] += 1

        for position, bar in enumerate(bars):
            mark = {"tick": tick if position == 0 else 0, "name": label}
            if segment.get("degreeOverride"):
                mark["degreeOverride"] = segment["degreeOverride"]
            measures[bar]["chords"].append(mark)
            report["placed"] += 1
            report["firstBar"] = bar + 1 if report["firstBar"] is None else min(report["firstBar"], bar + 1)
            report["lastBar"] = bar + 1 if report["lastBar"] is None else max(report["lastBar"], bar + 1)

        if label.upper().replace(".", "") in NO_CHORD_LABELS:
            report["noChord"] += 1
        elif musicxml_writer.parse_chord(label) is None:
            report["unparsedChords"].append(label)
        counts = report["labels"]
        counts[label] = counts.get(label, 0) + 1

    # Bar notes (`notes: [{bar, text}]`) belong to the chart, and the document has no slot for
    # them. Counted so the caller knows they were seen, never silently dropped.
    notes = [item for item in (payload.get("notes") or []) if isinstance(item, dict)]
    report["barNotesInChart"] = len(notes)
    report["bpm"] = document.get("bpm")
    report["meter"] = f"{document.get('beatsPerBar')}/{document.get('beatUnit')}"
    report["measures"] = len(measures)
    report["totalChords"] = sum(len(measure["chords"]) for measure in measures)
    return report


# --------------------------------------------------------------------- pass


def load_document(path: str, flag: str) -> dict[str, Any]:
    try:
        document = json.loads(pathlib.Path(path).expanduser().read_text(encoding="utf-8"))
    except OSError as error:
        raise ChordError(f"cannot read {flag} {path}: {error.strerror}")
    except json.JSONDecodeError as error:
        raise ChordError(f"{flag} {path} is not JSON: {error}")
    if not isinstance(document, dict) or not document.get("staves"):
        raise ChordError(f"{flag} {path} is not a ScoreDocument (no `staves`)")
    if not document["staves"][0].get("measures"):
        raise ChordError(f"{flag} {path} has no measures to hang chords on")
    return document


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Write the App's chord chart into a ScoreDocument's bars."
    )
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--app-json", default="", help="saved chord_get output (offline)")
    source.add_argument("--project", default="", help="project name/UUID; reads the live chart")
    parser.add_argument("--doc", default="", help="ScoreDocument to attach chords to")
    parser.add_argument("--out", default="", help="where to write the result (.score.json)")
    parser.add_argument("--musicxml", default="", help="also write MusicXML here")
    parser.add_argument("--title", default="", help="work title for the MusicXML header")
    parser.add_argument("--bpm", type=float, default=120.0,
                        help="grid tempo when --doc is omitted (default 120)")
    parser.add_argument("--beats-per-bar", type=int, default=4)
    parser.add_argument("--beat-unit", type=int, default=4)
    parser.add_argument("--duration", type=float, default=0.0,
                        help="chart length in seconds when --doc is omitted")
    parser.add_argument("--keep-existing", action="store_true",
                        help="append instead of replacing the document's chords")
    parser.add_argument("--repeat-spanning", action="store_true",
                        help="re-emit a multi-bar chord on every bar (text exports only)")
    parser.add_argument("--json", action="store_true", help="print the whole report")
    args = parser.parse_args(argv)

    try:
        payload = (load_payload(args.app_json) if args.app_json
                   else fetch_from_app(args.project, []))
        song = payload.get("song") or {}

        if args.doc:
            document = load_document(args.doc, "--doc")
        else:
            document = synthetic_document(
                payload,
                bpm=args.bpm,
                beats_per_bar=args.beats_per_bar or int(song.get("beatsPerBar") or 4),
                beat_unit=args.beat_unit or 4,
                duration=args.duration or None,
            )
            print("[chords] no --doc: built a bare grid "
                  f"{document['bpm']} BPM {document['beatsPerBar']}/{document['beatUnit']}, "
                  f"{len(document['staves'][0]['measures'])} bars", file=sys.stderr)

        report = place(
            document, payload,
            keep_existing=args.keep_existing,
            repeat_spanning=args.repeat_spanning,
        )
    except ChordError as error:
        print(f"x {error}", file=sys.stderr)
        return 1

    out = args.out or (f"{pathlib.Path(args.doc).with_suffix('')}.chords.score.json"
                       if args.doc else "")
    if out:
        target = pathlib.Path(out).expanduser()
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(json.dumps(document, ensure_ascii=False, indent=2), encoding="utf-8")
        report["out"] = str(target)
        print(f"[chords] wrote {target}", file=sys.stderr)

    if args.musicxml:
        target = pathlib.Path(args.musicxml).expanduser()
        staff = document["staves"][0]
        xml, diagnostics, xml_stats = musicxml_writer.build(
            document,
            title=args.title or staff.get("stemRaw") or "Chords",
            software="splitjam skill · chords",
        )
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(xml, encoding="utf-8")
        report["musicxml"] = str(target)
        report["xml"] = xml_stats
        if diagnostics:
            report["diagnostics"] = diagnostics
        print(f"[chords] wrote {target}", file=sys.stderr)

    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        print(json.dumps(report, ensure_ascii=False))

    if report["placed"] == 0:
        print("x nothing was placed: every segment fell outside the grid", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
