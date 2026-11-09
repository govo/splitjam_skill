#!/usr/bin/env python3
"""Merge a local transcription with the App's score.

The rule the whole feature rests on: **the transcription supplies melody, the App keeps the
harmony**. Chords, bar notes and lyrics come from the project's own `chordSegments` and lyric
store, because that data is shared by the whole song and already carries the user's edits. A
model that emits its own chord track would be a second truth, and the two would fight.

    python3 scripts/score/score_merge.py \
        --ss2 ~/.cache/splitjam/scores/p_leadGuitar.score.json \
        --app ~/.cache/splitjam/scores/p_app_score.json \
        --out ~/.cache/splitjam/scores/p_leadGuitar_merged.score.json \
        --musicxml ~/.cache/splitjam/scores/p_leadGuitar_merged.musicxml

`--app` accepts what `score_get` returns (`{ "doc": …, "events": … }`) or a bare document.

Flags, all applied explicitly rather than baked into prose:

    --melody-from ss2|app     which side's notes are the melody        (default ss2)
    --harmony-from app|ss2    which side's chords land on the grid     (default app)
    --polyphony-from app      take the App's notes wholesale (polyphonic stems, clean strums)
    --note-conflict match     same bar+tick+pitch: keep the primary, weight it with the other
    --keep-app-measures N     the first N bars stay exactly as the App had them
"""

from __future__ import annotations

import argparse
import datetime
import json
import pathlib
import sys
from typing import Any, Sequence

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

import musicxml_writer  # noqa: E402
import ss2_decode  # noqa: E402

GRID_KEYS = ("bpm", "beatsPerBar", "beatUnit", "keyFifths")


class MergeError(RuntimeError):
    pass


# ------------------------------------------------------------------- loading


def load_document(path: str | pathlib.Path, label: str) -> dict[str, Any]:
    target = pathlib.Path(path).expanduser()
    if not target.is_file():
        raise MergeError(f"{label} file not found: {target}")
    try:
        payload = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        raise MergeError(f"{label} file is not readable JSON: {error}") from error
    if isinstance(payload, dict) and isinstance(payload.get("doc"), dict):
        payload = payload["doc"]
    if not isinstance(payload, dict) or not payload.get("staves"):
        raise MergeError(f"{label} has no staves; expected a ScoreDocument or a score_get result")
    measures = payload["staves"][0].get("measures")
    if not measures:
        raise MergeError(f"{label} has no measures")
    return payload


def _boundaries(document: dict[str, Any]) -> list[float]:
    bounds = document.get("measureBoundaries") or []
    if len(bounds) < 2:
        raise MergeError("document is missing measureBoundaries (need at least two entries)")
    return [float(value) for value in bounds]


def _beat_seconds(document: dict[str, Any]) -> float:
    bpm = float(document.get("bpm") or 120.0)
    if bpm <= 0:
        raise MergeError("document has a non-positive bpm")
    return 60.0 / bpm


def notes_in_seconds(document: dict[str, Any]) -> list[dict[str, Any]]:
    """Flatten a document to absolute seconds — the only common ground between two grids.

    Ties are re-joined here: a note cut at a bar line is stored as two entries, and placing
    those as two separate notes would inflate the count and lose the length.
    """
    beat = _beat_seconds(document)
    bounds = _boundaries(document)
    flat: list[dict[str, Any]] = []
    for index, measure in enumerate(document["staves"][0]["measures"]):
        base = bounds[index] if index < len(bounds) else bounds[-1]
        for note in measure.get("notes") or []:
            start = base + (int(note.get("tick") or 0) / musicxml_writer.DIVISIONS) * beat
            duration = (int(note.get("durationTicks") or 0) / musicxml_writer.DIVISIONS) * beat
            flat.append({
                "start": start,
                "end": start + max(duration, 0.02),
                "midi": int(note["midi"]),
                "amp": float(note.get("amplitude") or 0.75),
                "tieFrom": bool(note.get("tieFromPrevious")),
                "tieTo": bool(note.get("tieToNext")),
            })
    flat.sort(key=lambda item: (item["start"], item["midi"]))

    notes: list[dict[str, Any]] = []
    open_notes: dict[int, dict[str, Any]] = {}
    for item in flat:
        held = open_notes.get(item["midi"])
        if item["tieFrom"] and held is not None:
            held["end"] = item["end"]
            if not item["tieTo"]:
                open_notes.pop(item["midi"], None)
            continue
        entry = {"start": item["start"], "end": item["end"], "midi": item["midi"], "amp": item["amp"]}
        notes.append(entry)
        if item["tieTo"]:
            open_notes[item["midi"]] = entry
        else:
            open_notes.pop(item["midi"], None)
    notes.sort(key=lambda item: (item["start"], item["midi"]))
    return notes


def chord_marks(document: dict[str, Any]) -> list[tuple[int, dict[str, Any]]]:
    """(measure index, chord mark) — the App's chart, ready to attach to the merged grid."""
    marks: list[tuple[int, dict[str, Any]]] = []
    for index, measure in enumerate(document["staves"][0]["measures"]):
        for chord in measure.get("chords") or []:
            marks.append((index, dict(chord)))
    return marks


# ------------------------------------------------------------------- placing


def empty_measures(boundaries: Sequence[float]) -> list[dict[str, Any]]:
    return [{"notes": [], "chords": [], "lyrics": []} for _ in range(len(boundaries) - 1)]


def place_into(
    document: dict[str, Any],
    notes: Sequence[dict[str, Any]],
    measures: list[dict[str, Any]],
    *,
    only_measures: range | None = None,
    conflict_map: dict[tuple[int, int, int], float] | None = None,
    conflict_weight: float = 0.25,
) -> dict[str, int]:
    """Write second-based notes into a measure list laid out by `document`'s grid."""
    beat = _beat_seconds(document)
    bounds = _boundaries(document)
    capacity = max(1, int(round(
        float(document.get("beatsPerBar") or 4) * 16 / float(document.get("beatUnit") or 4)
    )))
    stats = {"placed": 0, "fragments": 0, "skipped": 0, "weighted": 0}

    for note in notes:
        index = ss2_decode.measure_index(bounds, note["start"])
        if index is None or index >= len(measures):
            stats["skipped"] += 1
            continue
        if only_measures is not None and index not in only_measures:
            continue
        before = sum(len(measure["notes"]) for measure in measures)
        placed = ss2_decode.place_note(
            measures, bounds, beat, note["start"], note["end"], note["midi"],
            amplitude=note["amp"], ticks_per_measure=capacity,
        )
        if not placed:
            stats["skipped"] += 1
            continue
        stats["placed"] += 1
        stats["fragments"] += sum(len(measure["notes"]) for measure in measures) - before
        if conflict_map is not None:
            tick = int(round((note["start"] - bounds[index]) / beat * musicxml_writer.DIVISIONS))
            other = conflict_map.get((index, tick, note["midi"]))
            if other is not None:
                for item in measures[index]["notes"]:
                    if item["tick"] == tick and item["midi"] == note["midi"]:
                        item["amplitude"] = round(
                            min(1.0, float(item["amplitude"]) + conflict_weight * other), 3
                        )
                        stats["weighted"] += 1
                        break
    return stats


def index_notes(document: dict[str, Any]) -> dict[tuple[int, int, int], float]:
    """(measure, tick, midi) -> amplitude, for clash detection on the target grid."""
    beat = _beat_seconds(document)
    bounds = _boundaries(document)
    index: dict[tuple[int, int, int], float] = {}
    for note in notes_in_seconds(document):
        measure = ss2_decode.measure_index(bounds, note["start"])
        if measure is None:
            continue
        tick = int(round((note["start"] - bounds[measure]) / beat * musicxml_writer.DIVISIONS))
        index[(measure, tick, note["midi"])] = note["amp"]
    return index


# --------------------------------------------------------------------- merge


def merge(
    ss2: dict[str, Any],
    app: dict[str, Any] | None,
    *,
    melody_from: str = "ss2",
    harmony_from: str = "app",
    polyphony_from_app: bool = False,
    note_conflict: str = "match",
    keep_app_measures: int = 0,
    stem: str | None = None,
    title: str | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    if app is None and (melody_from == "app" or harmony_from == "app"):
        raise MergeError("--app is required when melody or harmony comes from the app")
    if polyphony_from_app:
        melody_from = "app"

    grid_source = "app" if (harmony_from == "app" and app is not None) else "ss2"
    grid_doc = app if grid_source == "app" else ss2
    boundaries = _boundaries(grid_doc)
    measures = empty_measures(boundaries)

    primary_doc = ss2 if melody_from == "ss2" else app
    secondary_doc = app if melody_from == "ss2" else ss2
    if primary_doc is None:
        raise MergeError(f"cannot take the melody from {melody_from}: that side is missing")

    primary_notes = notes_in_seconds(primary_doc)
    secondary_index = index_notes(secondary_doc) if (note_conflict == "match" and secondary_doc) else None
    stats = place_into(
        grid_doc, primary_notes, measures,
        conflict_map=secondary_index,
    )

    kept = 0
    if keep_app_measures > 0 and app is not None:
        limit = min(keep_app_measures, len(measures))
        for index in range(limit):
            measures[index]["notes"] = []
        app_stats = place_into(grid_doc, notes_in_seconds(app), measures, only_measures=range(limit))
        kept = app_stats["placed"]

    harmony_doc = app if harmony_from == "app" else ss2
    if harmony_doc is not None:
        for index, chord in chord_marks(harmony_doc):
            if 0 <= index < len(measures):
                measures[index]["chords"].append(chord)

    if app is not None:
        for index, measure in enumerate(app["staves"][0]["measures"]):
            if index < len(measures) and measure.get("lyrics"):
                measures[index]["lyrics"] = list(measure["lyrics"])

    staff_name = stem or ss2["staves"][0].get("stemRaw") or app["staves"][0].get("stemRaw") or "melody"
    document = {
        **{key: grid_doc.get(key) for key in GRID_KEYS},
        "measureBoundaries": [round(value, 4) for value in boundaries],
        "measureDurations": [round(boundaries[i + 1] - boundaries[i], 4) for i in range(len(boundaries) - 1)],
        "staves": [{
            "stemRaw": staff_name,
            "clef": ss2["staves"][0].get("clef") or "treble",
            "noteCount": sum(
                1 for measure in measures for note in measure["notes"]
                if not note.get("tieFromPrevious")
            ),
            "measures": measures,
        }],
        "provenance": {
            "source": "merged",
            "createdAt": datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0).isoformat(),
            "melodyFrom": melody_from,
            "harmonyFrom": harmony_from,
            "polyphonyFrom": "app" if polyphony_from_app else None,
            "gridFrom": grid_source,
            "noteConflict": note_conflict,
            "keepAppMeasures": keep_app_measures,
            "noteCount": 0,  # filled below
            "sources": {
                "transcription": {
                    "noteCount": len(primary_notes),
                    "noteCountAll": sum(len(m.get("notes") or []) for m in ss2["staves"][0]["measures"]),
                    "source": ss2.get("provenance", {}).get("source"),
                },
                "app": None if app is None else {
                    "noteCount": sum(len(m.get("notes") or []) for m in app["staves"][0]["measures"]),
                    "bpm": app.get("bpm"),
                },
            },
        },
    }
    document["provenance"]["noteCount"] = document["staves"][0]["noteCount"]

    report = {
        "gridFrom": grid_source,
        "melodyFrom": melody_from,
        "harmonyFrom": harmony_from,
        "measures": len(measures),
        "notes": document["staves"][0]["noteCount"],
        "placed": stats["placed"],
        "fragments": stats["fragments"],
        "skipped": stats["skipped"],
        "weightedConflicts": stats["weighted"],
        "keptAppMeasures": kept,
        "chords": sum(len(measure["chords"]) for measure in measures),
        "bpm": document["bpm"],
        "meter": f"{document['beatsPerBar']}/{document['beatUnit']}",
        "title": title,
    }
    return document, report


# ----------------------------------------------------------------------- cli


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Merge a local transcription with the App's score.")
    parser.add_argument("--ss2", required=True, help="transcription .score.json")
    parser.add_argument("--app", default="", help="App score: score_get result or a document")
    parser.add_argument("--out", default="", help="merged .score.json (default: <ss2>.merged.score.json)")
    parser.add_argument("--musicxml", default="", help="also write MusicXML here")
    parser.add_argument("--title", default="", help="work title")
    parser.add_argument("--stem", default="", help="part name override")
    parser.add_argument("--melody-from", choices=("ss2", "app"), default="ss2")
    parser.add_argument("--harmony-from", choices=("app", "ss2"), default="app")
    parser.add_argument("--polyphony-from", choices=("app", "ss2"), default="ss2",
                        help="polyphonic stems: 'app' takes the App's notes wholesale")
    parser.add_argument("--note-conflict", choices=("match", "keep"), default="match")
    parser.add_argument("--keep-app-measures", type=int, default=0,
                        help="first N bars stay exactly as the App had them")
    args = parser.parse_args(argv)

    try:
        ss2 = load_document(args.ss2, "--ss2")
        app = load_document(args.app, "--app") if args.app else None
        document, report = merge(
            ss2, app,
            melody_from=args.melody_from,
            harmony_from=args.harmony_from,
            polyphony_from_app=(args.polyphony_from == "app"),
            note_conflict=args.note_conflict,
            keep_app_measures=max(0, args.keep_app_measures),
            stem=args.stem or None,
            title=args.title or None,
        )
    except MergeError as error:
        print(f"x {error}", file=sys.stderr)
        return 1

    out = pathlib.Path(args.out).expanduser() if args.out else pathlib.Path(args.ss2).with_suffix(".merged.score.json")
    ss2_decode.write_json(document, out)
    print(f"[merge] wrote {out}", file=sys.stderr)
    if args.musicxml:
        target = pathlib.Path(args.musicxml).expanduser()
        xml, diagnostics, xml_stats = musicxml_writer.build(
            document, title=args.title or document["staves"][0]["stemRaw"],
            software="splitjam skill · merged",
        )
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(xml, encoding="utf-8")
        report["musicxml"] = str(target)
        report["xml"] = xml_stats
        if diagnostics:
            report["diagnostics"] = diagnostics
        print(f"[merge] wrote {target}", file=sys.stderr)

    print(json.dumps(report, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
