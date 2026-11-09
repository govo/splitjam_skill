#!/usr/bin/env python3
"""Decode a 24 kHz mono waveform into the App's ScoreDocument shape.

Three things about this model are not obvious, and all three are load-bearing:

  1. The decoder reads `mixed_hidden_state` — the layer-weighted mix of the encoder's 24
     layers — **not** the last layer. `get_audio_features()` already returns the mix;
     feeding `hidden` instead silently degrades without any error.
  2. `encoder_mask` must be all ones. Trimming it to the real audio length changes the
     logits by ~15.7. The official path passes `encoder_attention_mask=None`, i.e. the
     whole 300 s window attends.
  3. One window is 300 s (7500 frames at 25 Hz). Longer audio is split into windows with
     an overlap prefix; `model.transcribe()` already does that, so we hand it the whole
     waveform rather than slicing it ourselves.

Decoding is autoregressive, one token per full forward pass, so a few minutes of audio is
minutes of compute — not seconds. Every call here reports its own timings; nothing in this
file promises a duration.
"""

from __future__ import annotations

import datetime
import json
import pathlib
import statistics
import sys
import time
from fractions import Fraction
from typing import Any, Callable, Iterable, Sequence

SAMPLE_RATE = 24000
WINDOW_SECONDS = 300.0

#: The one prompt set that has been measured end to end. Shorter prefixes (timestamp +
#: melody only) are valid by the schema but not numerically verified, so they are opt-in.
FULL_TASK_PROMPTS = ("timestamp", "downbeat_meter", "structure", "key", "chord_full", "melody_full")

#: fifths for each key the model can emit
MAJOR_FIFTHS = {"C": 0, "G": 1, "D": 2, "A": 3, "E": 4, "B": 5, "F#": 6, "C#": 7,
                "F": -1, "Bb": -2, "Eb": -3, "Ab": -4, "Db": -5, "Gb": -6, "Cb": -7}
MINOR_FIFTHS = {"A": 0, "E": 1, "B": 2, "F#": 3, "C#": 4, "G#": 5, "D#": 6, "A#": 7,
                "D": -1, "G": -2, "C": -3, "F": -4, "Bb": -5, "Eb": -6, "Ab": -7}

TICKS_PER_QUARTER = 4  # divisions in the writer; 1 tick == a 16th note


class DecodeError(RuntimeError):
    """Something upstream of the score (audio, model, runtime) went wrong."""


# ------------------------------------------------------------------- device


def resolve_device(spec: str = "auto") -> str:
    """`auto` prefers CUDA, then MPS, then CPU.

    MPS works but is not the safe default on every macOS/torch combination; when a run
    dies on the GPU path, `--device cpu` is the answer, not a different model.
    """
    if spec and spec != "auto":
        return spec
    try:
        import torch
    except ImportError as error:  # pragma: no cover - dependency error, reported verbatim
        raise DecodeError("torch is not installed; see scripts/score/README.md") from error
    if torch.cuda.is_available():
        return "cuda"
    if getattr(torch.backends, "mps", None) and torch.backends.mps.is_available():
        return "mps"
    return "cpu"


def load_model(
    *,
    models_dir: str | pathlib.Path | None = None,
    device: str = "auto",
    revision: str | None = None,
    local_only: bool = True,
    head_path: str | pathlib.Path | None = None,
    backbone_path: str | pathlib.Path | None = None,
):
    """Load the decoder head + encoder, preferring directories already on disk.

    Two ways in:

      * `head_path` / `backbone_path` — real directories. The upstream loader accepts
        `base_model_path` and then never resolves the encoder through the hub, so this branch
        touches no network at all. This is how an existing clone or a foreign HF cache is
        reused instead of downloaded again.
      * `models_dir` — the skill's own cache, addressed by repo id plus `revision`.
    """
    try:
        import torch
        from transformers import AutoModel
    except ImportError as error:
        raise DecodeError(
            "torch / transformers are missing. Create the venv described in "
            "scripts/score/README.md, then re-run."
        ) from error

    kwargs: dict[str, Any] = {"trust_remote_code": True, "attn_implementation": "sdpa"}
    if head_path:
        source = str(pathlib.Path(head_path).expanduser())
        if backbone_path:
            # Consumed by the model's own `from_pretrained`, which otherwise asks the hub
            # for the pinned MERT-v2 revision.
            kwargs["base_model_path"] = str(pathlib.Path(backbone_path).expanduser())
    else:
        source = "m-a-p/SheetSage2"
        if models_dir is not None:
            kwargs["cache_dir"] = str(pathlib.Path(models_dir).expanduser() / "hf")
        if revision:
            kwargs["revision"] = revision
            kwargs["code_revision"] = revision
        kwargs["local_files_only"] = local_only

    started = time.monotonic()
    try:
        model = AutoModel.from_pretrained(source, **kwargs)
    except OSError as error:
        raise DecodeError(
            "The model is not usable from where it points. Run `python3 "
            "scripts/score/ss2_models.py --detect` to see what is on this machine, or start "
            f"a recogniser and use --engine auto. Original error: {error}"
        ) from error
    model.eval()
    target = resolve_device(device)
    model.to(target)
    if target == "cpu":
        torch.set_num_threads(min(8, torch.get_num_threads()))
    elapsed = time.monotonic() - started
    print(f"[ss2] model loaded from {source} on {target} in {elapsed:.1f}s",
          file=sys.stderr, flush=True)
    return model


# ----------------------------------------------------------------- progress


class ProgressPrinter:
    """One line every `every` seconds of decoding, so a long run is visibly alive."""

    def __init__(self, every: float = 30.0, stream=sys.stderr):
        self.every = every
        self.stream = stream
        self.started = time.monotonic()
        self.last = 0.0
        self.tokens = 0
        self.window = 0
        self.windows = 0

    def __call__(self, payload: dict[str, Any]) -> None:
        stage = payload.get("stage")
        now = time.monotonic()
        if stage in {"encoding", "audio"}:
            self.window = int(payload.get("window") or 0)
            self.windows = int(payload.get("windows") or 0)
            if self.window:
                print(f"[ss2] window {self.window}/{self.windows} · encoding", file=self.stream, flush=True)
        elif stage == "decoding":
            self.tokens = int(payload.get("tokens") or self.tokens)
            if now - self.last >= self.every:
                self.last = now
                print(
                    f"[ss2] decoded {self.tokens} tokens · {now - self.started:.0f}s elapsed",
                    file=self.stream, flush=True,
                )
        elif stage == "notation":
            print(f"[ss2] decoding done ({self.tokens} tokens), building score", file=self.stream, flush=True)


# ------------------------------------------------------------------- decode


def transcribe_waveform(
    model,
    waveform,
    *,
    prompts: Sequence[str] = FULL_TASK_PROMPTS,
    progress: Callable[[dict[str, Any]], None] | None = None,
    melody_only: bool = False,
    overlap_seconds: float | None = None,
    lookahead_seconds: float | None = None,
) -> dict[str, Any]:
    """Run the official pipeline on an in-memory waveform.

    Passing a float32 tensor at 24 kHz is deliberate: with a file path the upstream loader
    shells out to `ffmpeg`, and the design forbids requiring ffmpeg. The tensor path goes
    through `torch.as_tensor`, so the only requirement is that we already resampled.
    """
    import torch

    wave = torch.as_tensor(waveform, dtype=torch.float32).flatten().contiguous()
    if wave.numel() < SAMPLE_RATE // 2:
        raise DecodeError("audio is shorter than 0.5 s; there is nothing to transcribe")

    kwargs: dict[str, Any] = {
        "prompts": tuple(prompts),
        # bf16 only applies on CUDA; CPU/MPS stay fp32, which is what the reference run used.
        "dtype": "fp32",
        "melody_only": melody_only,
    }
    if progress is not None:
        kwargs["progress"] = progress
    if overlap_seconds is not None:
        kwargs["overlap_seconds"] = overlap_seconds
    if lookahead_seconds is not None:
        kwargs["lookahead_seconds"] = lookahead_seconds

    started = time.monotonic()
    try:
        result = model.transcribe(wave, sampling_rate=SAMPLE_RATE, **kwargs)
    except (ValueError, RuntimeError) as error:
        raise DecodeError(f"transcription failed: {error}") from error
    result["_decode_seconds"] = time.monotonic() - started
    return result


# -------------------------------------------------------- events -> document


def _melody_notes(events: Iterable[dict[str, Any]], track: int | None) -> list[tuple[float, float, int]]:
    notes: list[tuple[float, float, int]] = []
    for event in events:
        start = float(event.get("time") or 0.0)
        for note in event.get("values", {}).get("melody") or ():
            if track is not None and int(note.get("track", 0)) != track:
                continue
            end = float(note.get("end_time") or (start + 0.04))
            pitch = int(note.get("pitch", -1))
            if 0 <= pitch <= 127 and end > start:
                notes.append((start, end, pitch))
    notes.sort()
    return notes


def _beat_rows(events: Iterable[dict[str, Any]]) -> list[tuple[float, int, int, int]]:
    """(time, beat index in bar, numerator, denominator) from the rhythm field.

    The model stores an **eighth-note position**, not a beat index: with a 6/8 bar the
    position runs 0…11, and `position * denominator / 8` is the beat it belongs to.
    """
    rows: list[tuple[float, int, int, int]] = []
    meter = (4, 4)
    for event in events:
        rhythm = event.get("values", {}).get("rhythm")
        if not isinstance(rhythm, dict):
            continue
        if rhythm.get("meter"):
            meter = tuple(int(value) for value in rhythm["meter"])
        eighth = rhythm.get("eighth_position")
        if eighth is None:
            continue
        numerator, denominator = meter
        position = Fraction(int(eighth) * denominator, 8)
        if position.denominator != 1:
            continue
        index = int(position)
        if 0 <= index < numerator:
            rows.append((float(event.get("time") or 0.0), index, numerator, denominator))
    return rows


def _dominant_key(events: Iterable[dict[str, Any]], duration: float) -> tuple[int, str | None]:
    """Pick the key that holds the most time; a key change is a field event, not a bar."""
    items = [
        (float(event.get("time") or 0.0), str(event["values"]["key"]))
        for event in events
        if event.get("values", {}).get("key")
    ]
    if not items:
        return 0, None
    spans: dict[str, float] = {}
    first_seen: dict[str, int] = {}
    for index, (start, name) in enumerate(items):
        first_seen.setdefault(name, index)
        end = items[index + 1][0] if index + 1 < len(items) else max(start, duration)
        spans[name] = spans.get(name, 0.0) + max(0.0, end - start)
    winner = max(spans, key=lambda name: (spans[name], -first_seen[name]))
    return _fifths_of(winner), winner


def _fifths_of(key: str) -> int:
    text = str(key).strip()
    if not text:
        return 0
    lowered = text.lower()
    if "minor" in lowered or lowered.endswith("m"):
        root = text.split()[0].rstrip("m")
        return MINOR_FIFTHS.get(root, 0)
    root = text.split()[0]
    return MAJOR_FIFTHS.get(root, 0)


def _measure_plan(
    beats: list[tuple[float, int, int, int]], duration: float
) -> tuple[list[float], float, tuple[int, int]]:
    """Bar boundaries in seconds, a tempo, and the meter."""
    downbeats = [time for time, index, _, _ in beats if index == 0]
    meter = (beats[0][2], beats[0][3]) if beats else (4, 4)
    if len(beats) >= 3:
        gaps = [b[0] - a[0] for a, b in zip(beats, beats[1:]) if b[0] > a[0]]
        beat_seconds = statistics.median(gaps) if gaps else 0.5
    else:
        beat_seconds = 0.5
    bpm = 60.0 / beat_seconds if beat_seconds > 0 else 120.0
    bpm = min(300.0, max(20.0, bpm))

    unique = sorted({round(value, 4) for value in downbeats if value < duration})
    boundaries = [0.0] + [value for value in unique if value > 0.05]
    boundaries.append(max(duration, boundaries[-1] + 1e-3))
    boundaries = sorted(dict.fromkeys(round(value, 4) for value in boundaries))
    return boundaries, bpm, meter


def place_note(
    measures: list[dict[str, Any]],
    boundaries: list[float],
    beat_seconds: float,
    start: float,
    end: float,
    midi: int,
    *,
    amplitude: float = 0.75,
    ticks_per_measure: int | None = None,
) -> bool:
    """Split a note at bar lines and write it into the measure list.

    A start that sits within a millisecond of a bar line belongs to the *next* bar — without
    that nudge, a re-grid between two tempos puts a note at tick == bar length, which then
    reads as a note in the wrong bar with zero room left.
    """
    ticks_per_quarter = TICKS_PER_QUARTER
    index = measure_index(boundaries, start)
    if index is not None and index + 1 < len(boundaries):
        if abs(start - boundaries[index + 1]) < 1e-3:
            start = boundaries[index + 1]
            index = index + 1
    if index is None:
        return False
    placed = False
    cursor = start
    tie_from = False
    guard = 0
    while cursor < end and index < len(measures) and guard < 64:
        guard += 1
        bar_start = boundaries[index]
        bar_end = boundaries[index + 1] if index + 1 < len(boundaries) else end
        piece_end = min(end, bar_end)
        tick = int(round((cursor - bar_start) / beat_seconds * ticks_per_quarter))
        duration = int(round((piece_end - cursor) / beat_seconds * ticks_per_quarter))
        tick = max(0, tick)
        if ticks_per_measure:
            tick = min(tick, ticks_per_measure - 1)
        duration = max(1, duration)
        measures[index]["notes"].append({
            "tick": tick,
            "durationTicks": duration,
            "midi": midi,
            "tieFromPrevious": tie_from,
            "tieToNext": piece_end < end - 1e-6,
            "amplitude": round(amplitude, 3),
        })
        placed = True
        if piece_end >= end - 1e-6:
            break
        tie_from = True
        cursor = piece_end
        index += 1
    return placed


def measure_index(boundaries: list[float], time: float) -> int | None:
    if time < boundaries[0] - 1e-6:
        return None
    for index in range(len(boundaries) - 1):
        if boundaries[index] <= time < boundaries[index + 1]:
            return index
    if time <= boundaries[-1]:
        return len(boundaries) - 2
    return None


def _chord_marks(
    events: Iterable[dict[str, Any]], boundaries: list[float], beat_seconds: float
) -> dict[int, list[dict[str, Any]]]:
    marks: dict[int, list[dict[str, Any]]] = {}
    for event in events:
        label = event.get("values", {}).get("chord")
        if not label:
            continue
        time = float(event.get("time") or 0.0)
        index = measure_index(boundaries, time)
        if index is None:
            continue
        tick = max(0, int(round((time - boundaries[index]) / beat_seconds * TICKS_PER_QUARTER)))
        marks.setdefault(index, []).append({"tick": tick, "name": str(label)})
    return marks


def build_document(
    result: dict[str, Any],
    *,
    stem: str = "melody",
    track: int | None = 1,
    clef: str = "treble",
    include_chords: bool = False,
    source: str = "external",
    duration: float | None = None,
) -> dict[str, Any]:
    """Turn a decoded result into the document `score_set --mode document` accepts."""
    events = list(result.get("events") or [])
    total = float(duration or result.get("duration_seconds") or 0.0)
    if total <= 0:
        total = max((float(event.get("time") or 0.0) for event in events), default=1.0) + 1.0

    notes = _melody_notes(events, track)
    beats = _beat_rows(events)
    boundaries, bpm, meter = _measure_plan(beats, total)
    beat_seconds = 60.0 / bpm if bpm > 0 else 0.5

    measures: list[dict[str, Any]] = [
        {"notes": [], "chords": [], "lyrics": []} for _ in range(len(boundaries) - 1)
    ]

    capacity = max(1, int(round(meter[0] * 16 / meter[1])))
    placed = 0
    for start, end, midi in notes:
        if place_note(measures, boundaries, beat_seconds, start, end, midi,
                      ticks_per_measure=capacity):
            placed += 1

    if include_chords:
        for index, marks in _chord_marks(events, boundaries, beat_seconds).items():
            if 0 <= index < len(measures):
                measures[index]["chords"] = marks

    fifths, key_name = _dominant_key(events, total)
    document = {
        "bpm": round(bpm, 3),
        "beatsPerBar": meter[0],
        "beatUnit": meter[1],
        "keyFifths": fifths,
        "measureBoundaries": [round(value, 4) for value in boundaries],
        "measureDurations": [
            round(boundaries[index + 1] - boundaries[index], 4) for index in range(len(boundaries) - 1)
        ],
        "staves": [{
            "stemRaw": stem,
            "clef": clef,
            "noteCount": placed,
            "measures": measures,
        }],
        "provenance": {
            # What the App records. The engine stays generic on purpose: this document can be
            # written into a user's project, and the model's name belongs in the script's
            # README and first-run notice, not in product data.
            "source": source,
            "engine": "local-transcription",
            "createdAt": datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0).isoformat(),
            "noteCount": placed,
            "quantized": bool(beats),
            "key": key_name,
            "decodeSeconds": round(float(result.get("_decode_seconds") or 0.0), 1),
        },
    }
    return document


def summarise(document: dict[str, Any]) -> dict[str, Any]:
    staff = document["staves"][0]
    measures = staff["measures"]
    content = [index + 1 for index, measure in enumerate(measures) if measure["notes"]]
    return {
        "notes": staff["noteCount"],
        "measures": len(measures),
        "measuresWithContent": len(content),
        "firstBar": content[0] if content else None,
        "lastBar": content[-1] if content else None,
        "bpm": document["bpm"],
        "meter": f"{document['beatsPerBar']}/{document['beatUnit']}",
        "keyFifths": document["keyFifths"],
        "key": document.get("provenance", {}).get("key"),
        "quantized": document.get("provenance", {}).get("quantized"),
        "decodeSeconds": document.get("provenance", {}).get("decodeSeconds"),
    }


def write_json(payload: dict[str, Any], path: str | pathlib.Path) -> pathlib.Path:
    target = pathlib.Path(path).expanduser()
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return target


# --------------------------------------------------------------------- cli


def main(argv: Sequence[str] | None = None) -> int:
    import argparse

    parser = argparse.ArgumentParser(description="Decode one WAV into a ScoreDocument (24 kHz mono).")
    parser.add_argument("--audio", required=True, help="WAV, already mono/24 kHz or not")
    parser.add_argument("--out", required=True, help="destination .score.json")
    parser.add_argument("--stem", default="melody")
    parser.add_argument("--track", type=int, default=1, help="0 vocal, 1 instrumental")
    parser.add_argument("--models", default=None, help="model cache root (default ~/.cache/splitjam/models)")
    parser.add_argument("--device", default="auto")
    parser.add_argument("--include-chords", action="store_true", help="also write the model's chords")
    args = parser.parse_args(argv)

    try:
        import numpy as np
    except ImportError:
        print("x numpy is required", file=sys.stderr)
        return 2

    try:
        import soundfile as sf

        data, rate = sf.read(args.audio, dtype="float32", always_2d=True)
        mono = data.mean(axis=1)
        if rate != SAMPLE_RATE:
            # linear interpolation is enough for a debug path; the real entry point
            # (ss2_transcribe.py) uses the proper resampler.
            count = int(round(len(mono) * SAMPLE_RATE / rate))
            mono = np.interp(np.linspace(0, len(mono) - 1, count), np.arange(len(mono)), mono)
    except ImportError:
        print("x soundfile is required for this debug entry point", file=sys.stderr)
        return 2
    except (OSError, ValueError) as error:
        print(f"x cannot read {args.audio}: {error}", file=sys.stderr)
        return 2

    models = args.models or str(pathlib.Path.home() / ".cache" / "splitjam" / "models")
    try:
        model = load_model(models_dir=models, device=args.device)
        result = transcribe_waveform(model, mono, progress=ProgressPrinter())
        document = build_document(
            result, stem=args.stem, track=args.track, include_chords=args.include_chords,
        )
    except DecodeError as error:
        print(f"x {error}", file=sys.stderr)
        return 1

    write_json(document, args.out)
    print(json.dumps(summarise(document), indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
