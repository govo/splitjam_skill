#!/usr/bin/env python3
"""Transcript segments -> enhanced LRC the App's import panel accepts.

Two jobs, both pure (no audio, no model, no network):

  * **words inside a line** — when the recogniser returns word times, keep them; when it only
    returns a line span, distribute the line across its characters (the same pass 1 the
    lyrics reference describes). Distribution is *estimated*, and the report says so.
  * **the file itself** — one shape only, enhanced LRC:

        [00:12.34]<00:12.34>往<00:12.56>日<00:12.78>的<00:13.00>歌

    One `<` anywhere makes the App use the enhanced parser for the whole file, so mixing the
    `[..]`-per-word shape into the same sheet would drop those rows. Everything here is
    enhanced, including Latin lines.

Why Latin lines carry the space inside the previous tag: enhanced LRC assigns text to the tag
before it, so a space written *between* tags becomes part of the earlier word and widens its
highlight by one character — the same place, but the joined line text then matches the sheet.
"""

from __future__ import annotations

import re
from typing import Any, Iterable, Sequence

CJK = re.compile(r"[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\uac00-\ud7af]")
LATIN_TAIL = re.compile(r"[A-Za-z0-9%)]$")
LATIN_HEAD = re.compile(r"^[A-Za-z0-9(]")
PUNCTUATION = set("，。！？、；：,.!?;:…—-~～()（）[]【】《》\"'“”‘’·/\\|")
#: A punctuation mark should not take a full syllable's time.
PUNCT_WEIGHT = 0.2
MIN_WORD_SECONDS = 0.04


def format_timestamp(seconds: float) -> str:
    """`mm:ss.xx` — two-digit minutes and seconds, centiseconds. Longer is invalid."""
    total = max(0.0, float(seconds))
    minutes = int(total // 60)
    rest = total - minutes * 60
    # Round to centiseconds first, then re-split: 59.999 must become 01:00.00, not 00:60.00.
    centis = int(round(rest * 100))
    if centis >= 6000:
        minutes += 1
        centis -= 6000
    return f"{minutes:02d}:{centis // 100:02d}.{centis % 100:02d}"


def _weight(text: str) -> float:
    return sum(PUNCT_WEIGHT if char in PUNCTUATION else 1.0 for char in text)


def split_units(text: str) -> list[str]:
    """Split a phrase into highlight-sized units: CJK characters, Latin words + punctuation."""
    units: list[str] = []
    buffer = ""
    for char in text:
        if CJK.match(char) or char.isspace() or char in PUNCTUATION:
            if buffer:
                units.append(buffer)
                buffer = ""
            if CJK.match(char):
                units.append(char)
            elif char in PUNCTUATION:
                units.append(char)
            # whitespace is a separator, never a unit
        else:
            buffer += char
    if buffer:
        units.append(buffer)
    return [unit for unit in units if unit.strip()]


def _spread(units: Sequence[str], start: float, end: float) -> list[dict[str, Any]]:
    """Give each unit a slice of [start, end] proportional to its weight."""
    weights = [_weight(unit) for unit in units]
    total = sum(weights) or 1.0
    span = max(MIN_WORD_SECONDS * len(units), float(end) - float(start))
    cursor = float(start)
    out: list[dict[str, Any]] = []
    for index, (unit, weight) in enumerate(zip(units, weights)):
        share = span * (weight / total)
        unit_end = cursor + share if index < len(units) - 1 else float(start) + span
        out.append({"text": unit, "start": round(cursor, 3), "end": round(unit_end, 3)})
        cursor = unit_end
    return out


def _from_recogniser(words: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    """Keep model word times, refining any token that still holds several characters."""
    out: list[dict[str, Any]] = []
    for word in words:
        text = str(word.get("text") or word.get("word") or "").strip()
        if not text:
            continue
        start = float(word.get("start") or 0.0)
        end = float(word.get("end") or start)
        if end <= start:
            end = start + MIN_WORD_SECONDS
        # A Chinese "word" from Whisper is often a whole phrase: split it, keep the span.
        if len(text) > 1 and CJK.search(text):
            units = split_units(text)
            if len(units) > 1:
                out.extend(_spread(units, start, end))
                continue
        out.append({"text": text, "start": round(start, 3), "end": round(end, 3)})
    return out


def words_for_segment(segment: dict[str, Any], *, distribute: bool = True) -> list[dict[str, Any]]:
    """The word list for one line: model times if present, otherwise a fair split."""
    start = float(segment.get("start") or 0.0)
    end = float(segment.get("end") or start)
    words = _from_recogniser(segment.get("words") or [])
    if words:
        return _monotonic(words, start, end)
    if not distribute:
        return []
    text = str(segment.get("text") or "").strip()
    if not text:
        return []
    units = split_units(text)
    if not units:
        return []
    return _spread(units, start, max(end, start + MIN_WORD_SECONDS * len(units)))


def _monotonic(words: list[dict[str, Any]], start: float, end: float) -> list[dict[str, Any]]:
    """Clamp into the line and keep starts non-decreasing; a highlight cannot go backwards."""
    out: list[dict[str, Any]] = []
    cursor = float(start)
    limit = max(float(end), float(start) + MIN_WORD_SECONDS)
    for word in words:
        word_start = min(max(float(word["start"]), cursor), limit)
        word_end = min(max(float(word["end"]), word_start + MIN_WORD_SECONDS), limit)
        if word_end <= word_start:
            word_end = min(limit, word_start + MIN_WORD_SECONDS)
        out.append({"text": word["text"], "start": round(word_start, 3), "end": round(word_end, 3)})
        cursor = word_end
    return out


def _with_latin_spaces(words: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Put the separator inside the previous tag, so the joined text reads as written."""
    out = [dict(word) for word in words]
    for index in range(1, len(out)):
        previous = out[index - 1]["text"]
        current = out[index]["text"]
        if LATIN_TAIL.search(previous) and LATIN_HEAD.search(current):
            out[index - 1]["text"] = previous + " "
    return out


def build_line(segment: dict[str, Any], *, distribute: bool = True) -> dict[str, Any]:
    """One LRC line, with or without word tags."""
    start = float(segment.get("start") or 0.0)
    end = float(segment.get("end") or start)
    text = str(segment.get("text") or "").strip()
    words = _with_latin_spaces(words_for_segment(segment, distribute=distribute)) if text else []
    if words:
        rendered = "".join(f"<{format_timestamp(word['start'])}>{word['text']}" for word in words)
        line_text = "".join(word["text"] for word in words).strip()
        return {
            "start": round(start, 3),
            "end": round(end, 3),
            "text": line_text,
            "words": words,
            "lrc": f"[{format_timestamp(start)}]{rendered}",
            "wordLevel": True,
        }
    return {
        "start": round(start, 3),
        "end": round(end, 3),
        "text": text,
        "words": [],
        "lrc": f"[{format_timestamp(start)}]{text}",
        "wordLevel": False,
    }


def build_lrc(
    segments: Iterable[dict[str, Any]],
    *,
    title: str | None = None,
    artist: str | None = None,
    album: str | None = None,
    distribute: bool = True,
) -> dict[str, Any]:
    """Segments -> (LRC text, lines, counts). Skips empty and out-of-order duplicates."""
    lines: list[dict[str, Any]] = []
    previous_start = -1.0
    for segment in segments:
        text = str(segment.get("text") or "").strip()
        if not text:
            continue
        start = float(segment.get("start") or 0.0)
        if start < previous_start - 0.05:
            continue
        previous_start = start
        lines.append(build_line(segment, distribute=distribute))

    header = [
        f"[ti:{title}]" if title else "",
        f"[ar:{artist}]" if artist else "",
        f"[al:{album}]" if album else "",
    ]
    body = [line["lrc"] for line in lines]
    text = "\n".join([row for row in header if row] + body)
    if text:
        text += "\n"

    word_count = sum(len(line["words"]) for line in lines)
    worded = sum(1 for line in lines if line["wordLevel"])
    return {
        "text": text,
        "lines": lines,
        "lineCount": len(lines),
        "wordCount": word_count,
        "wordedLines": worded,
        # The import reports `wordEnhanced` when the file carries `<…>` tags, `lrc` otherwise.
        "format": "wordEnhanced" if word_count else "lrc",
        "allLinesWorded": bool(lines) and worded == len(lines),
    }


def from_transcript(payload: dict[str, Any], **kwargs: Any) -> dict[str, Any]:
    """Convenience: a normalised transcript (`{"segments": [...]}`) straight to LRC."""
    return build_lrc(payload.get("segments") or [], **kwargs)
