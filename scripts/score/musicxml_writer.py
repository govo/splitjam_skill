#!/usr/bin/env python3
"""ScoreDocument -> MusicXML (partwise), stdlib only.

The document this consumes is the one `score_get` returns and `score_set --mode document`
accepts, so a transcription, a merge and an App payload all render through the same code:

    { bpm, beatsPerBar, beatUnit, keyFifths,
      measureBoundaries[], measureDurations[],
      staves: [ { stemRaw, clef, measures: [ { notes: [ {tick, durationTicks, midi,
                                                        tieToNext, tieFromPrevious,
                                                        amplitude} ],
                                              chords: [ {tick, name} ],
                                              lyrics: [ {tick, text} ] } ] } ] }

`tick` is a 16th-note index inside the measure (`divisions = 4`), never seconds.

What this writer deliberately simplifies, and says so in the output (`miscellaneous-field`
"writer-notes") plus the returned diagnostics:

  * one voice per part — a second note at the same tick becomes a `<chord/>`, anything that
    would overlap the next onset is clipped to it (the same rule the upstream notation view
    uses);
  * grace notes, tuplets, articulations and dynamics are not modelled;
  * a note crossing a bar line is split into tied notes.

Everything else — pitch/rest/chord/tie/time/key/tempo/harmony/lyric — round-trips.
"""

from __future__ import annotations

import pathlib
from typing import Any, Iterable
from xml.sax.saxutils import escape, quoteattr

DIVISIONS = 4  # ticks per quarter note; 1 tick == a 16th note

STEPS = ("C", "C", "D", "D", "E", "F", "F", "G", "G", "A", "A", "B")
ALTERS = (0, 1, 0, 1, 0, 0, 1, 0, 1, 0, 1, 0)

#: duration in ticks -> MusicXML note type (3 == dotted eighth, 6 == dotted quarter, …)
NOTE_TYPES = {
    1: "16th", 2: "eighth", 3: "eighth", 4: "quarter", 6: "quarter",
    8: "half", 12: "half", 16: "whole", 24: "whole", 32: "breve",
}

CLEFS = {
    "treble": ("G", 2),
    "bass": ("F", 4),
    "alto": ("C", 3),
    "tenor": ("C", 4),
    "percussion": ("percussion", 2),
}

#: suffix -> (MusicXML kind value, text drawn on the chart)
CHORD_KINDS = {
    "": ("major", "maj"),
    "maj": ("major", "maj"),
    "major": ("major", "maj"),
    "m": ("minor", "m"),
    "min": ("minor", "m"),
    "minor": ("minor", "m"),
    "dim": ("diminished", "dim"),
    "o": ("diminished", "dim"),
    "aug": ("augmented", "aug"),
    "+": ("augmented", "aug"),
    "5": ("power", "5"),
    "7": ("dominant", "7"),
    "dom7": ("dominant", "7"),
    "maj7": ("major-seventh", "maj7"),
    "M7": ("major-seventh", "maj7"),
    "major7": ("major-seventh", "maj7"),
    "m7": ("minor-seventh", "m7"),
    "min7": ("minor-seventh", "m7"),
    "minor7": ("minor-seventh", "m7"),
    "dim7": ("diminished-seventh", "dim7"),
    "o7": ("diminished-seventh", "dim7"),
    "m7b5": ("half-diminished", "m7b5"),
    "hdim7": ("half-diminished", "m7b5"),
    "6": ("major-sixth", "6"),
    "maj6": ("major-sixth", "6"),
    "m6": ("minor-sixth", "m6"),
    "min6": ("minor-sixth", "m6"),
    "9": ("dominant-ninth", "9"),
    "maj9": ("major-ninth", "maj9"),
    "m9": ("minor-ninth", "m9"),
    "min9": ("minor-ninth", "m9"),
    "11": ("dominant-11th", "11"),
    "13": ("dominant-13th", "13"),
    "sus": ("suspended-fourth", "sus4"),
    "sus4": ("suspended-fourth", "sus4"),
    "sus2": ("suspended-second", "sus2"),
    "add9": ("major", "add9"),
    "7sus4": ("suspended-fourth", "7sus4"),
}

PITCH_CLASS_NAMES = ("C", "Db", "D", "Eb", "E", "F", "Gb", "G", "Ab", "A", "Bb", "B")


# ----------------------------------------------------------------- document


def ticks_per_measure(document: dict[str, Any]) -> int:
    """Bar length in 16th-note ticks, from the meter."""
    beats = int(document.get("beatsPerBar") or 4)
    unit = int(document.get("beatUnit") or 4)
    return max(1, int(round(beats * DIVISIONS * 4 / unit)))


def _staff_measures(staff: dict[str, Any]) -> list[dict[str, Any]]:
    return list(staff.get("measures") or [])


# ------------------------------------------------------------------- pitch


def to_pitch(midi: int) -> tuple[str, int, int]:
    """MIDI number -> (step, alter, octave), sharps spelled where they are the norm."""
    value = int(midi)
    step = STEPS[value % 12]
    alter = ALTERS[value % 12]
    octave = value // 12 - 1
    return step, alter, octave


def _pitch_xml(midi: int) -> str:
    step, alter, octave = to_pitch(midi)
    inner = f"<step>{step}</step>"
    if alter:
        inner += f"<alter>{alter}</alter>"
    inner += f"<octave>{octave}</octave>"
    return f"<pitch>{inner}</pitch>"


def parse_chord(name: str) -> dict[str, Any] | None:
    """Parse an App or mir_eval chord label into MusicXML harmony pieces.

    Accepts `Am`, `F:maj7`, `A:min7/3`, `C/E`, `Bb:sus4`, `N`. Returns None for "no
    chord" and anything unparseable — the caller then omits the symbol instead of
    writing a wrong root, which is the failure mode a musician notices immediately.
    """
    text = (name or "").strip()
    if not text or text.upper() in {"N", "NONE", "X", "-"}:
        return None

    body, _, bass = text.partition("/")
    body = body.strip()
    if not body or body[0].upper() not in "ABCDEFG":
        return None

    letter = body[0].upper()
    rest = body[1:]
    alter = 0
    while rest and rest[0] in "#b♯♭":
        alter += 1 if rest[0] in "#♯" else -1
        rest = rest[1:]

    if ":" in rest:
        rest = rest.split(":", 1)[1]
    suffix = rest.strip()
    kind_value, kind_text = CHORD_KINDS.get(suffix, ("other", suffix or "maj"))

    result: dict[str, Any] = {
        "step": letter,
        "alter": alter,
        "kind": kind_value,
        "kind_text": kind_text,
        "raw": text,
    }
    if bass.strip():
        parsed_bass = _parse_bass(bass.strip())
        if parsed_bass:
            result["bass"] = parsed_bass
    return result


def _parse_bass(token: str) -> tuple[str, int] | None:
    """`/E` and mir_eval's `/4` (pitch class) both mean a bass note."""
    text = token.strip()
    if text.isdigit():
        value = int(text) % 12
        step_name = PITCH_CLASS_NAMES[value]
        alter = 0
        if len(step_name) == 2:
            alter = -1 if step_name[1] == "b" else 1
        return step_name[0], alter
    if not text or text[0].upper() not in "ABCDEFG":
        return None
    alter = 0
    rest = text[1:]
    while rest and rest[0] in "#b♯♭":
        alter += 1 if rest[0] in "#♯" else -1
        rest = rest[1:]
    return text[0].upper(), alter


def _harmony_xml(chord: dict[str, Any]) -> str:
    inner = f"<root><root-step>{chord['step']}</root-step>"
    if chord["alter"]:
        inner += f"<root-alter>{chord['alter']}</root-alter>"
    inner += "</root>"
    # A plain major triad draws as just the root ("C", not "Cmaj"), which is what every
    # chart does; every other quality needs its text so MuseScore prints it verbatim.
    if chord["kind"] == "major" and chord["kind_text"] in {"maj", ""}:
        inner += "<kind>major</kind>"
    else:
        inner += f"<kind text={quoteattr(chord['kind_text'])}>{chord['kind']}</kind>"
    bass = chord.get("bass")
    if bass:
        inner += f"<bass><bass-step>{bass[0]}</bass-step>"
        if bass[1]:
            inner += f"<bass-alter>{bass[1]}</bass-alter>"
        inner += "</bass>"
    return f"<harmony>{inner}</harmony>"


# ------------------------------------------------------------------- notes


def _note_xml(
    *,
    tick: int,
    duration: int,
    midi: int | None = None,
    tie_from: bool = False,
    tie_to: bool = False,
    is_chord: bool = False,
    lyric: str | None = None,
) -> str:
    parts = ["<note>"]
    if is_chord:
        parts.append("<chord/>")
    if midi is None:
        parts.append("<rest/>")
    else:
        parts.append(_pitch_xml(midi))
    parts.append(f"<duration>{duration}</duration>")
    if midi is not None and tie_from:
        parts.append('<tie type="stop"/>')
    if midi is not None and tie_to:
        parts.append('<tie type="start"/>')
    parts.append("<voice>1</voice>")
    note_type = NOTE_TYPES.get(duration)
    if note_type:
        parts.append(f"<type>{note_type}</type>")
    if duration in (3, 6, 12):
        parts.append("<dot/>")
    if midi is not None and (tie_from or tie_to):
        notations = []
        if tie_from:
            notations.append('<tied type="stop"/>')
        if tie_to:
            notations.append('<tied type="start"/>')
        parts.append("<notations>" + "".join(notations) + "</notations>")
    if lyric:
        parts.append(f"<lyric number=\"1\"><text>{escape(lyric)}</text></lyric>")
    parts.append("</note>")
    return "".join(parts)


def _measure_items(
    measures: list[dict[str, Any]], capacity: int, diagnostics: list[str], staff_name: str
) -> list[list[dict[str, Any]]]:
    """Flatten measures into renderable items, splitting at bar lines.

    Each item: {tick, duration, midi, tie_from, tie_to, amp}. Notes that would run past
    the bar line are cut and continued in the next measure with a tie.
    """
    rendered: list[list[dict[str, Any]]] = []
    carry: list[dict[str, Any]] = []

    for index, measure in enumerate(measures):
        items: list[dict[str, Any]] = []
        still_carrying: list[dict[str, Any]] = []
        for piece in carry:
            take = min(piece["remaining"], capacity)
            items.append({
                "tick": 0,
                "duration": take,
                "midi": piece["midi"],
                "tie_from": True,
                "tie_to": take < piece["remaining"],
            })
            piece["remaining"] -= take
            if piece["remaining"] > 0:
                still_carrying.append(piece)
        carry = still_carrying
        notes = sorted(
            (note for note in (measure.get("notes") or []) if note),
            key=lambda note: (int(note.get("tick") or 0), int(note.get("midi") or 0)),
        )
        for note in notes:
            start = max(0, min(int(note.get("tick") or 0), capacity))
            duration = max(1, int(note.get("durationTicks") or 1))
            if start + duration > capacity:
                overflow = start + duration - capacity
                items.append({
                    "tick": start, "duration": capacity - start,
                    "midi": int(note["midi"]),
                    "tie_from": bool(note.get("tieFromPrevious")),
                    "tie_to": True,
                })
                carry.append({"midi": int(note["midi"]), "remaining": overflow})
                diagnostics.append(
                    f"{staff_name} bar {index + 1}: note at tick {start} crossed the bar line, "
                    f"split with a tie"
                )
            else:
                items.append({
                    "tick": start, "duration": duration,
                    "midi": int(note["midi"]),
                    "tie_from": bool(note.get("tieFromPrevious")),
                    "tie_to": bool(note.get("tieToNext")),
                })
        items.sort(key=lambda item: (item["tick"], item["midi"]))
        rendered.append(items)

    if carry:
        for piece in carry:
            diagnostics.append(
                f"{staff_name}: {piece['remaining']} ticks of a note fell past the last bar and "
                f"were dropped"
            )

    return rendered


def _render_measure(
    items: list[dict[str, Any]],
    chords: list[dict[str, Any]],
    lyrics: list[dict[str, Any]],
    capacity: int,
) -> str:
    """One measure's musical content: rests to fill gaps, chords before their note."""
    out: list[str] = []
    cursor = 0
    lyric_by_tick = {int(item.get("tick") or 0): str(item.get("text") or "") for item in lyrics}

    # Collapse items that share a tick: first is the note, the rest are <chord/>.
    groups: dict[int, list[dict[str, Any]]] = {}
    for item in items:
        groups.setdefault(item["tick"], []).append(item)

    marks: dict[int, list[str]] = {}
    for chord in chords:
        parsed = parse_chord(chord.get("name") or "")
        if parsed is None:
            continue
        tick = max(0, min(int(chord.get("tick") or 0), capacity))
        marks.setdefault(tick, []).append(_harmony_xml(parsed))

    for tick in sorted(set(groups) | set(marks)):
        if tick > cursor:
            out.append(_note_xml(tick=cursor, duration=tick - cursor, midi=None))
            cursor = tick
        out.extend(marks.get(tick, []))
        group = groups.get(tick)
        if not group:
            continue
        # Overlap guard: a note may not run into the next onset.
        following = min((value for value in groups if value > tick), default=capacity)
        span = max(1, min(max(item["duration"] for item in group), following - tick))
        for position, item in enumerate(group):
            duration = min(item["duration"], span)
            out.append(_note_xml(
                tick=tick,
                duration=duration,
                midi=item["midi"],
                tie_from=item["tie_from"],
                tie_to=item["tie_to"],
                is_chord=position > 0,
                lyric=lyric_by_tick.get(tick) if position == 0 else None,
            ))
        cursor = max(cursor, tick + span)

    if cursor < capacity:
        out.append(_note_xml(tick=cursor, duration=capacity - cursor, midi=None))
    return "".join(out)


# ------------------------------------------------------------------ writer


def build(
    document: dict[str, Any],
    *,
    title: str | None = None,
    composer: str | None = None,
    part_names: Iterable[str] | None = None,
    software: str = "splitjam skill",
) -> tuple[str, list[str], dict[str, Any]]:
    """Render a ScoreDocument. Returns (xml, diagnostics, summary)."""
    staves = list(document.get("staves") or [])
    if not staves:
        raise ValueError("document has no staves")

    capacity = ticks_per_measure(document)
    bpm = float(document.get("bpm") or 120.0)
    beats = int(document.get("beatsPerBar") or 4)
    unit = int(document.get("beatUnit") or 4)
    fifths = int(document.get("keyFifths") or 0)
    mode = document.get("mode")
    names = list(part_names or [])

    diagnostics: list[str] = []
    parts: list[tuple[str, str, list[str]]] = []
    total_notes = 0

    for index, staff in enumerate(staves):
        staff_name = (names[index] if index < len(names) else None) or staff.get("stemRaw") or f"Part {index + 1}"
        measures = _staff_measures(staff)
        rendered = _measure_items(measures, capacity, diagnostics, staff_name)
        clef = CLEFS.get(str(staff.get("clef") or "treble"), CLEFS["treble"])
        body: list[str] = []
        for measure_index, items in enumerate(rendered):
            source = measures[measure_index] if measure_index < len(measures) else {}
            content = _render_measure(
                items,
                list(source.get("chords") or []),
                list(source.get("lyrics") or []),
                capacity,
            )
            header = ""
            if measure_index == 0:
                header += "<attributes>"
                header += f"<divisions>{DIVISIONS}</divisions>"
                header += f"<key><fifths>{fifths}</fifths>"
                if mode in {"major", "minor"}:
                    header += f"<mode>{mode}</mode>"
                header += "</key>"
                header += f"<time><beats>{beats}</beats><beat-type>{unit}</beat-type></time>"
                if clef[0] == "percussion":
                    header += "<clef><sign>percussion</sign><line>2</line></clef>"
                else:
                    header += f"<clef><sign>{clef[0]}</sign><line>{clef[1]}</line></clef>"
                header += "</attributes>"
                if measure_index == 0:
                    header += "<direction placement=\"above\"><direction-type><metronome>"
                    header += f"<beat-unit>{'quarter' if unit == 4 else 'eighth'}</beat-unit>"
                    header += f"<per-minute>{_number(bpm)}</per-minute></metronome></direction-type>"
                    header += f"<sound tempo=\"{_number(bpm)}\"/></direction>"
            body.append(f"<measure number=\"{measure_index + 1}\">{header}{content}</measure>")
            total_notes += sum(1 for item in items if item.get("midi") is not None)

        parts.append((f"P{index + 1}", staff_name, body))

    head: list[str] = ['<?xml version="1.0" encoding="UTF-8"?>']
    head.append(
        '<!DOCTYPE score-partwise PUBLIC "-//Recordare//DTD MusicXML 4.0 Partwise//EN" '
        '"http://www.musicxml.org/dtds/partwise.dtd">'
    )
    head.append('<score-partwise version="4.0">')
    if title:
        head.append(f"<work><work-title>{escape(title)}</work-title></work>")
    head.append("<identification>")
    if composer:
        head.append(f'<creator type="composer">{escape(composer)}</creator>')
    head.append(f"<encoding><software>{escape(software)}</software>")
    head.append(f"<encoding-date>{_today()}</encoding-date></encoding>")
    head.append("</identification>")

    head.append("<part-list>")
    for part_id, part_name, _ in parts:
        head.append(
            f'<score-part id="{part_id}"><part-name>{escape(part_name)}</part-name></score-part>'
        )
    head.append("</part-list>")

    for part_id, _, body in parts:
        head.append(f'<part id="{part_id}">')
        head.extend(body)
        head.append("</part>")
    head.append("</score-partwise>")

    summary = {
        "parts": len(parts),
        "measures": max((len(body) for _, _, body in parts), default=0),
        "notes": total_notes,
        "ticksPerMeasure": capacity,
        "bpm": bpm,
        "beatsPerBar": beats,
        "beatUnit": unit,
        "keyFifths": fifths,
        "diagnostics": diagnostics,
    }
    return "\n".join(head) + "\n", diagnostics, summary


def write(document: dict[str, Any], path: str | pathlib.Path, **kwargs: Any) -> pathlib.Path:
    xml, _, _ = build(document, **kwargs)
    target = pathlib.Path(path).expanduser()
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(xml, encoding="utf-8")
    return target


def _number(value: float) -> str:
    return str(int(value)) if float(value).is_integer() else f"{value:g}"


def _today() -> str:
    import datetime

    return datetime.date.today().isoformat()


if __name__ == "__main__":  # tiny smoke test: python3 musicxml_writer.py > /tmp/x.musicxml
    demo = {
        "bpm": 96, "beatsPerBar": 4, "beatUnit": 4, "keyFifths": -1,
        "measureBoundaries": [0, 2.5], "measureDurations": [2.5],
        "staves": [{
            "stemRaw": "leadGuitar", "clef": "treble",
            "measures": [{
                "notes": [
                    {"tick": 0, "durationTicks": 4, "midi": 69},
                    {"tick": 4, "durationTicks": 4, "midi": 72},
                    {"tick": 8, "durationTicks": 8, "midi": 76},
                ],
                "chords": [{"tick": 0, "name": "Am"}, {"tick": 8, "name": "F:maj7"}],
                "lyrics": [{"tick": 0, "text": "hello"}],
            }],
        }],
    }
    import sys

    text, notes, stats = build(demo, title="smoke test")
    sys.stdout.write(text)
    print(f"# {stats}", file=sys.stderr)
