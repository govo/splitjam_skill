#!/usr/bin/env python3
"""Stem audio -> MusicXML + ScoreDocument, on this machine.

    python3 scripts/score/ss2_transcribe.py \
        --audio ~/.cache/splitjam/audio/<project>_leadGuitar/ \
        --stem leadGuitar --range whole \
        --out ~/.cache/splitjam/scores/<project>_leadGuitar.musicxml \
        --models ~/.cache/splitjam/models --device auto

Why it looks like this:

  * `--audio` may be repeated or point at a directory. The App hands out 80 s slices because
    a tool result is capped at 8 MiB inline, so a 4-minute stem arrives as 3-4 files; they are
    concatenated in name order before anything else happens.
  * Input is normalised here: mono, 24 kHz, peak-normalised. The decoder wants 24 kHz mono and
    `soundfile`/`torchaudio` are the only readers — **no ffmpeg**, which the user's machine may
    not have.
  * Decoding is autoregressive, one token per full forward pass. A few minutes of audio is
    minutes of compute. This script therefore prints `load / decode / notation / total` on every
    run and never states a fixed duration anywhere.
  * Which recogniser runs is decided here, cheapest first: a service already answering on this
    machine, then a model already on disk (reused where it lies, no network), and only then a
    download. `--discover` prints that decision and stops, so nothing is fetched silently.
  * `--range whole` is the default: a stem under five minutes is transcribed whole without
    asking. Narrowing the range is the caller's decision, made with the user, not a default.
"""

from __future__ import annotations

import argparse
import json
import math
import pathlib
import re
import sys
import time
from typing import Any, Sequence

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

import musicxml_writer  # noqa: E402
import score_engine  # noqa: E402
import ss2_decode  # noqa: E402
import ss2_models  # noqa: E402

SAMPLE_RATE = ss2_decode.SAMPLE_RATE
DEFAULT_OUT_DIR = pathlib.Path.home() / ".cache" / "splitjam" / "scores"


# -------------------------------------------------------------------- audio


def collect_audio(entries: Sequence[str], stem: str | None = None) -> list[pathlib.Path]:
    """Resolve the slice list. A directory is expanded in natural order.

    `--audio-dir` is shared by every stem, so a directory usually holds several stems' slices.
    When `--stem` is given and some file names contain it (the App writes
    `<project>_<track>_<range>.wav`), only those are taken — concatenating another stem's audio
    would produce a wrong score with no error anywhere.
    """
    files: list[pathlib.Path] = []
    for entry in entries:
        path = pathlib.Path(entry).expanduser()
        if path.is_dir():
            found = sorted(
                (item for item in path.iterdir() if item.suffix.lower() in {".wav", ".flac"}),
                key=_natural_key,
            )
            if not found:
                raise SystemExit(f"x {path} has no .wav files")
            if stem and len(found) > 1:
                matching = [item for item in found if stem.lower() in item.name.lower()]
                if matching:
                    if len(matching) != len(found):
                        print(f"[ss2] {path.name}: taking {len(matching)} of {len(found)} files "
                              f"that match stem {stem!r}", file=sys.stderr)
                    found = matching
                else:
                    print(f"[ss2] {path.name}: no file name mentions {stem!r}; taking all "
                          f"{len(found)} — check that they belong to one stem", file=sys.stderr)
            files.extend(found)
        elif path.is_file():
            files.append(path)
        else:
            raise SystemExit(f"x no such file or directory: {path}")
    if not files:
        raise SystemExit("x no audio given")
    return files


def _natural_key(path: pathlib.Path) -> list[Any]:
    """`slice_2.wav` before `slice_10.wav` — slice order is time order."""
    return [int(part) if part.isdigit() else part.lower() for part in re.split(r"(\d+)", path.name)]


def read_mono(path: pathlib.Path) -> tuple[Any, int]:
    """Read one file as mono float32. soundfile first, stdlib `wave` as the fallback."""
    try:
        import numpy as np
        import soundfile as sf

        data, rate = sf.read(str(path), dtype="float32", always_2d=True)
        mono = data.mean(axis=1) if data.shape[1] > 1 else data[:, 0]
        return mono.astype(np.float32, copy=False), int(rate)
    except ImportError:
        pass
    except (OSError, RuntimeError, ValueError) as error:
        raise SystemExit(f"x cannot read {path}: {error}")

    import numpy as np
    import wave

    try:
        with wave.open(str(path), "rb") as handle:
            channels = handle.getnchannels()
            width = handle.getsampwidth()
            rate = handle.getframerate()
            raw = handle.readframes(handle.getnframes())
    except (OSError, wave.Error) as error:
        raise SystemExit(
            f"x cannot read {path}: {error}\n"
            f"  fix: pip install soundfile (it handles float and compressed WAV)"
        )

    if width == 1:
        data = (np.frombuffer(raw, dtype=np.uint8).astype(np.float32) - 128.0) / 128.0
    elif width == 2:
        data = np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768.0
    elif width == 3:
        triplets = np.frombuffer(raw, dtype=np.uint8).reshape(-1, 3).astype(np.int32)
        values = triplets[:, 0] | (triplets[:, 1] << 8) | (triplets[:, 2] << 16)
        values = np.where(values & 0x800000, values - 0x1000000, values)
        data = values.astype(np.float32) / 8388608.0
    elif width == 4:
        data = np.frombuffer(raw, dtype="<i4").astype(np.float32) / 2147483648.0
    else:
        raise SystemExit(f"x unsupported sample width {width * 8} bit in {path}")

    if channels > 1:
        data = data.reshape(-1, channels).mean(axis=1)
    return data.astype(np.float32, copy=False), int(rate)


def resample(samples: Any, source_rate: int, target_rate: int = SAMPLE_RATE) -> Any:
    """24 kHz mono is what the encoder expects; do the conversion without shelling out."""
    import numpy as np

    if source_rate == target_rate:
        return samples
    try:
        import torch
        import torchaudio

        tensor = torch.from_numpy(np.ascontiguousarray(samples, dtype=np.float32))
        return torchaudio.functional.resample(tensor, source_rate, target_rate).numpy()
    except Exception:
        pass
    try:
        from math import gcd

        from scipy.signal import resample_poly

        divisor = gcd(source_rate, target_rate)
        return resample_poly(samples, target_rate // divisor, source_rate // divisor).astype(np.float32)
    except Exception:
        count = max(1, int(round(len(samples) * target_rate / source_rate)))
        grid = np.linspace(0, len(samples) - 1, count)
        return np.interp(grid, np.arange(len(samples)), samples).astype(np.float32)


def prepare(files: Sequence[pathlib.Path], range_spec: str) -> tuple[Any, dict[str, Any]]:
    """Read, concat, resample, normalise. Returns the waveform and what happened."""
    import numpy as np

    chunks = []
    rates = set()
    for path in files:
        samples, rate = read_mono(path)
        chunks.append((samples, rate))
        rates.add(rate)
    # Slices come from one export and share a rate in practice; if they do not, lift the
    # odd ones to the highest rate before concatenating rather than mixing time bases.
    source_rate = max(rates)
    chunks = [(resample(samples, rate, source_rate) if rate != source_rate else samples, source_rate)
              for samples, rate in chunks]
    raw = np.concatenate([samples for samples, _ in chunks])
    mono = resample(raw.astype(np.float32, copy=False), source_rate)
    duration = len(mono) / SAMPLE_RATE

    start, end = parse_range(range_spec, duration)
    if start > 0 or end < duration:
        mono = mono[int(start * SAMPLE_RATE): int(end * SAMPLE_RATE)]

    peak = float(np.max(np.abs(mono))) if mono.size else 0.0
    if peak > 1e-6:
        mono = (mono * (0.95 / peak)).astype(np.float32)

    stats = {
        "files": [str(path) for path in files],
        "sourceRate": source_rate,
        "slices": len(files),
        "concatenatedSeconds": round(duration, 2),
        "range": [round(start, 2), round(end, 2)],
        "seconds": round(len(mono) / SAMPLE_RATE, 2),
        "peak": round(peak, 4),
    }
    return mono, stats


def parse_range(spec: str, duration: float) -> tuple[float, float]:
    text = (spec or "whole").strip().lower()
    if text in {"whole", "all", ""}:
        return 0.0, duration
    match = re.fullmatch(r"(\d+(?:\.\d+)?)\s*-\s*(\d+(?:\.\d+)?)", text)
    if not match:
        raise SystemExit(f"x bad --range {spec!r}; use whole or <start>-<end> in seconds")
    start, end = float(match.group(1)), float(match.group(2))
    if end <= start:
        raise SystemExit("x --range end must be after start")
    return max(0.0, start), min(duration, end)


# ------------------------------------------------------------------ selftest


def self_test() -> dict[str, Any]:
    """Exercise decode->document->MusicXML without a model or a download.

    A fixed 8-bar melody in A minor, 4/4 at 96 BPM, including a note that crosses a bar
    line — the arithmetic that actually breaks is the tick/bar mapping, so that is what
    gets covered.
    """
    beat = 60.0 / 96.0
    events: list[dict[str, Any]] = []
    for index in range(32):
        events.append({
            "time": index * beat,
            "values": {"rhythm": {"meter": (4, 4), "eighth_position": (index % 4) * 2},
                       "timestamp": index * beat},
        })
    melody = [(0.0, 3, 69), (1.0, 2, 72), (2.0, 2, 76), (3.0, 5, 74),
              (5.5, 2, 72), (6.0, 2, 69), (7.0, 4.5, 71), (9.0, 2, 72),
              (10.0, 4, 74), (12.0, 3, 76),
              (16.0, 2, 77), (18.0, 2, 76), (20.0, 3, 74), (23.0, 1, 72),
              (24.0, 4, 69), (28.0, 4, 71)]
    for start_beats, length_beats, pitch in melody:
        events.append({
            "time": start_beats * beat,
            "values": {"melody": [{"pitch": pitch, "track": 1,
                                   "end_time": (start_beats + length_beats) * beat}]},
        })
    events.append({"time": 0.0, "values": {"key": "A minor"}})
    events.append({"time": 0.0, "values": {"chord": "A:min"}})
    events.append({"time": 4 * beat, "values": {"chord": "F:maj"}})
    events.sort(key=lambda event: float(event["time"]))
    return {
        "events": events,
        "duration_seconds": 32 * beat,
        "prompts": list(ss2_decode.FULL_TASK_PROMPTS),
        "_decode_seconds": 0.0,
        "_self_test": True,
    }


# ---------------------------------------------------------------------- run


def run(args: argparse.Namespace) -> int:
    started = time.monotonic()
    out = pathlib.Path(args.out).expanduser()
    if out.suffix.lower() != ".musicxml":
        out = out.with_suffix(".musicxml")
    score_json = out.with_suffix(".score.json")

    audio_stats: dict[str, Any] = {}
    decode_seconds = 0.0
    load_seconds = 0.0
    resolution: dict[str, Any] | None = None

    if args.self_test:
        print("[ss2] self-test: synthetic 8-bar melody, no model, no download", file=sys.stderr)
        result = self_test()
        if args.audio:
            files = collect_audio(args.audio, args.stem)
            _, audio_stats = prepare(files, args.range)
            print(f"[ss2] preprocessing check: {audio_stats}", file=sys.stderr)
        else:
            audio_stats = {"files": [], "seconds": round(result["duration_seconds"], 2),
                           "note": "synthetic"}
    else:
        # The engine decision comes before the audio: `--discover` must be able to answer
        # "what would run here" without any audio, and the decision never depends on it.
        models_dir = args.models or str(ss2_models.default_models_dir())
        try:
            resolution = score_engine.resolve(
                engine=args.engine,
                service_url=args.service_url,
                models_dir=models_dir,
                head_path=args.head_path,
                backbone_path=args.backbone_path,
                probe_timeout=args.probe_timeout,
            )
        except score_engine.EngineError as error:
            print(f"x {error}", file=sys.stderr)
            return 1

        if args.discover:
            print(json.dumps({
                **score_engine.summary(resolution),
                "probed": resolution.get("probed"),
                "models": {
                    "complete": resolution["models"]["complete"],
                    "heads": resolution["models"]["heads"],
                    "backbones": resolution["models"]["backbones"],
                    "scanned": resolution["models"]["scanned"],
                    "licenseAccepted": resolution["models"]["licenseAccepted"],
                },
            }, indent=2, ensure_ascii=False))
            return 0

        print(score_engine.describe(resolution), file=sys.stderr, flush=True)

        files = collect_audio(args.audio, args.stem)
        waveform, audio_stats = prepare(files, args.range)
        print(
            f"[ss2] {audio_stats['slices']} slice(s) · {audio_stats['concatenatedSeconds']}s "
            f"@ {audio_stats['sourceRate']} Hz → 24 kHz mono · range "
            f"{audio_stats['range'][0]}-{audio_stats['range'][1]}s",
            file=sys.stderr, flush=True,
        )
        if audio_stats["seconds"] > ss2_decode.WINDOW_SECONDS:
            windows = math.ceil(audio_stats["seconds"] / ss2_decode.WINDOW_SECONDS)
            print(
                f"[ss2] longer than one {int(ss2_decode.WINDOW_SECONDS)}s window: ~{windows} "
                f"windows with an overlap prefix. This is an offline batch job; the timings "
                f"below are the real ones for this machine.",
                file=sys.stderr, flush=True,
            )
        else:
            print(
                "[ss2] decoding is autoregressive (one forward pass per token): expect minutes, "
                "not seconds. Real timings follow.",
                file=sys.stderr, flush=True,
            )

        if resolution["choice"] == "service":
            requested = audio_stats.get("range") or [0.0, 0.0]
            whole = requested[0] <= 0.01 and requested[1] >= audio_stats.get("seconds", 0) - 0.01
            try:
                result = score_engine.transcribe(
                    resolution["service"],
                    [str(path) for path in files],
                    stem=args.stem,
                    include_chords=args.include_chords,
                    range_seconds=None if whole else (float(requested[0]), float(requested[1])),
                    timeout=args.service_timeout,
                )
            except score_engine.EngineError as error:
                print(f"x {error}", file=sys.stderr)
                return 1
            decode_seconds = float(result.get("_decode_seconds") or 0.0)
        else:
            try:
                manifest = ss2_models.ensure(
                    models_dir,
                    accept=args.accept_license,
                    download=resolution["choice"] == "download" and not args.no_download,
                    head_path=args.head_path,
                    backbone_path=args.backbone_path,
                )
            except ss2_models.ModelError as error:
                print(f"x {error}", file=sys.stderr)
                return 11 if "CC-BY-NC" in str(error) else 1

            repos = manifest.get("repos") or {}
            head_entry = repos.get(ss2_models.HEAD_REPO) or {}
            head_path = head_entry.get("path")
            backbone_path = next(
                (entry.get("path") for repo, entry in repos.items()
                 if repo != ss2_models.HEAD_REPO and entry.get("path")),
                None,
            )
            revision = None if head_path else head_entry.get("revision")

            load_started = time.monotonic()
            try:
                model = ss2_decode.load_model(
                    models_dir=models_dir,
                    device=args.device,
                    revision=revision,
                    head_path=head_path,
                    backbone_path=backbone_path,
                )
            except ss2_decode.DecodeError as error:
                print(f"x {error}", file=sys.stderr)
                return 1
            load_seconds = time.monotonic() - load_started

            decode_started = time.monotonic()
            try:
                result = ss2_decode.transcribe_waveform(
                    model, waveform,
                    progress=ss2_decode.ProgressPrinter(every=30.0),
                    overlap_seconds=args.overlap,
                    lookahead_seconds=args.lookahead,
                )
            except ss2_decode.DecodeError as error:
                print(f"x {error}", file=sys.stderr)
                return 1
            decode_seconds = time.monotonic() - decode_started

    notation_started = time.monotonic()
    supplied = result.get("document") if isinstance(result, dict) else None
    if isinstance(supplied, dict) and supplied.get("staves"):
        # A service may hand back a finished ScoreDocument; re-deriving it from events would
        # throw away whatever grid it already agreed with the app.
        document = supplied
    else:
        document = ss2_decode.build_document(
            result,
            stem=args.stem or _stem_from(audio_stats) or "melody",
            track=0 if args.track == "vocal" else 1,
            clef="treble",
            include_chords=args.include_chords or args.self_test,
            source=args.source,
            duration=float(result.get("duration_seconds") or audio_stats.get("seconds") or 0.0),
        )
    title = args.title or document["staves"][0]["stemRaw"]
    xml, diagnostics, xml_stats = musicxml_writer.build(
        document, title=title, software="splitjam skill · local transcription"
    )
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(xml, encoding="utf-8")
    ss2_decode.write_json(document, score_json)
    notation_seconds = time.monotonic() - notation_started
    total_seconds = time.monotonic() - started

    summary = ss2_decode.summarise(document)
    summary.update({
        "musicxml": str(out),
        "document": str(score_json),
        "selfTest": bool(args.self_test),
        "engine": score_engine.summary(resolution) if resolution else {"engine": "self-test"},
        "xml": {"parts": xml_stats["parts"], "measures": xml_stats["measures"],
                "noteElements": xml_stats["notes"]},
        "diagnostics": diagnostics,
        "audio": audio_stats,
        "elapsedSeconds": {
            "load": round(load_seconds, 1),
            "decode": round(decode_seconds, 1),
            "notation": round(notation_seconds, 2),
            "total": round(total_seconds, 1),
        },
    })

    if args.json:
        ss2_decode.write_json(summary, args.json)

    print(json.dumps(summary, indent=2, ensure_ascii=False))
    print(
        f"[ss2] wrote {out} · {summary['notes']} notes · {summary['measures']} bars · "
        f"load {load_seconds:.1f}s decode {decode_seconds:.1f}s total {total_seconds:.1f}s",
        file=sys.stderr, flush=True,
    )
    if diagnostics:
        print(f"[ss2] {len(diagnostics)} writer note(s); see the JSON diagnostics", file=sys.stderr)
    return 0


def _stem_from(audio_stats: dict[str, Any]) -> str | None:
    files = audio_stats.get("files") or []
    if not files:
        return None
    name = pathlib.Path(files[0]).stem
    # The app names slices `<project>_<stem>_<start>-<end>[_mono]`; keep the stem part only.
    match = re.match(r"(.+?)_\d+-\d+", name)
    return (match.group(1) if match else name) or None


# ---------------------------------------------------------------------- cli


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Transcribe a stem into MusicXML + ScoreDocument (local, no upload).",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Engine order (unless --engine pins one):
  1. a recogniser already answering on this machine  — nothing loaded here
  2. a model already on disk                         — reused where it lies
  3. download only what is missing, then decode locally

  --discover  print that decision, the URLs probed and the directories scanned.
              Downloads nothing, decodes nothing.

Setup, models and licence: scripts/score/README.md
""",
    )
    parser.add_argument("--audio", action="append", default=[], metavar="PATH",
                        help="WAV file or directory of slices; repeatable, concatenated in order")
    parser.add_argument("--stem", default="", help="stem name, used for the part name")
    parser.add_argument("--title", default="", help="work title in the MusicXML")
    parser.add_argument("--range", default="whole", help="whole (default) or <start>-<end> seconds")
    parser.add_argument("--out", default=str(DEFAULT_OUT_DIR / "score.musicxml"))
    parser.add_argument("--models", default=str(ss2_models.default_models_dir()))
    parser.add_argument("--engine", default="auto", choices=("auto", "service", "model", "download"),
                        help="auto (default): running service → model on disk → download; "
                             "service / model fail loudly instead of falling through")
    parser.add_argument("--service-url", default=None,
                        help="a recogniser to use (also SPLITJAM_SCORE_SERVICE)")
    parser.add_argument("--service-timeout", type=float, default=1800.0,
                        help="how long to wait for a service to finish decoding")
    parser.add_argument("--probe-timeout", type=float, default=0.6,
                        help="health-check timeout in seconds; keep it short")
    parser.add_argument("--head-path", default=None, help="a decoder head already on disk")
    parser.add_argument("--backbone-path", default=None, help="an encoder already on disk")
    parser.add_argument("--discover", action="store_true",
                        help="report which engine would run, then exit — download nothing")
    parser.add_argument("--device", default="auto", help="auto | mps | cuda | cpu")
    parser.add_argument("--track", choices=("instrumental", "vocal"), default="instrumental")
    parser.add_argument("--source", default="external",
                        help="provenance source recorded in the document")
    parser.add_argument("--include-chords", action="store_true",
                        help="also write the model's own chords (the App's chart usually wins)")
    parser.add_argument("--overlap", type=float, default=None, help="window overlap seconds")
    parser.add_argument("--lookahead", type=float, default=None, help="window lookahead seconds")
    parser.add_argument("--accept-license", action="store_true",
                        help="accept the model licence (personal, local, non-commercial)")
    parser.add_argument("--no-download", action="store_true",
                        help="use the local cache only, never touch the network")
    parser.add_argument("--json", default="", help="also write the summary JSON here")
    parser.add_argument("--self-test", action="store_true",
                        help="run the whole chain on a synthetic melody, no model needed")
    args = parser.parse_args(argv)

    if not args.audio and not args.self_test and not args.discover:
        parser.error("--audio is required (or pass --self-test / --discover)")

    try:
        return run(args)
    except SystemExit:
        raise
    except KeyboardInterrupt:
        print("x interrupted; nothing was written", file=sys.stderr)
        return 130


if __name__ == "__main__":
    sys.exit(main())
