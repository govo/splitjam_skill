#!/usr/bin/env python3
"""Vocal stem slices -> enhanced LRC, then optionally straight into the project.

    python3 scripts/lyrics/lyrics_transcribe.py --discover
    python3 scripts/lyrics/lyrics_transcribe.py \
        --audio ~/.cache/splitjam/audio/ --stem vocals \
        --out ~/.cache/splitjam/lyrics/珊瑚海.lrc \
        --apply --project 4f1c… --dry-run

Why it looks like this:

  * **The engine decision comes first, before any audio is read.** `--discover` answers
    "what would run here" with no model loaded and nothing downloaded: a service already
    answering, a model already on disk (reused where it lies), or a download.
  * **Slices keep the song's real time.** The App names them `<project>_<stem>_<start>-<end>`;
    those ranges are used as offsets, and a 2 s overlap is trimmed instead of being
    transcribed twice. Without ranges the slices are placed back to back and the report says
    so — a wrong time base is worse than a warning.
  * **One file per service request.** Times come back relative to that file, so adding the
    slice offset is unambiguous; batching several files would need the service to agree on a
    layout it cannot see.
  * **No ffmpeg, no upload.** Mono 16 kHz float32 is assembled here with soundfile/wave and
    numpy + scipy; Whisper wants exactly that.
  * **The LRC is written by `lrc_writer.py`,** which is pure and self-tested: same file in,
    same sheet out, no model needed.

What it will not do: invent words. Whisper's own word timestamps are kept; when a segment
comes back without them the line is distributed across its characters and the report says
`estimated`, not `recognised`.
"""

from __future__ import annotations

import argparse
import json
import pathlib
import re
import sys
import time
from typing import Any, Sequence

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

import lrc_writer  # noqa: E402
import lyrics_asr  # noqa: E402
import lyrics_engine  # noqa: E402
import lyrics_models  # noqa: E402

SAMPLE_RATE = lyrics_asr.SAMPLE_RATE
DEFAULT_OUT_DIR = pathlib.Path.home() / ".cache" / "splitjam" / "lyrics"

#: `<project>_<stem>_<start>-<end>[_mono].wav` — the App's own naming.
SLICE_PATTERN = re.compile(r"_(\d+(?:\.\d+)?)-(\d+(?:\.\d+)?)(?:_mono)?$")


class TranscribeError(RuntimeError):
    pass


# ---------------------------------------------------------------------- audio


def collect_audio(entries: Sequence[str], stem: str | None = None) -> list[pathlib.Path]:
    """Resolve slices. A directory is expanded in natural order and filtered by stem."""
    files: list[pathlib.Path] = []
    for entry in entries:
        path = pathlib.Path(entry).expanduser()
        if path.is_dir():
            found = sorted(
                (item for item in path.iterdir() if item.suffix.lower() in {".wav", ".flac"}),
                key=_natural_key,
            )
            if not found:
                raise TranscribeError(f"{path} has no .wav files")
            if stem and len(found) > 1:
                matching = [item for item in found if stem.lower() in item.name.lower()]
                if matching:
                    if len(matching) != len(found):
                        print(f"[lyrics] {path.name}: taking {len(matching)} of {len(found)} "
                              f"files that match stem {stem!r}", file=sys.stderr)
                    found = matching
                else:
                    print(f"[lyrics] {path.name}: no file name mentions {stem!r}; taking all "
                          f"{len(found)} — check that they belong to one stem", file=sys.stderr)
            files.extend(found)
        elif path.is_file():
            files.append(path)
        else:
            raise TranscribeError(f"no such file or directory: {path}")
    if not files:
        raise TranscribeError("no audio given")
    return files


def _natural_key(path: pathlib.Path) -> list[Any]:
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
        raise TranscribeError(f"cannot read {path}: {error}") from error

    import wave

    import numpy as np

    try:
        with wave.open(str(path), "rb") as handle:
            channels = handle.getnchannels()
            width = handle.getsampwidth()
            rate = handle.getframerate()
            raw = handle.readframes(handle.getnframes())
    except (OSError, wave.Error) as error:
        raise TranscribeError(
            f"cannot read {path}: {error}\n"
            f"  fix: pip install soundfile (handles float and compressed WAV)"
        ) from error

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
        raise TranscribeError(f"unsupported sample width {width * 8} bit in {path}")

    if channels > 1:
        data = data.reshape(-1, channels).mean(axis=1)
    return data.astype(np.float32, copy=False), int(rate)


def resample(samples: Any, source_rate: int, target_rate: int = SAMPLE_RATE) -> Any:
    """16 kHz mono is what Whisper expects; do it without shelling out."""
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
        return resample_poly(samples, target_rate // divisor,
                             source_rate // divisor).astype(np.float32)
    except Exception:
        count = max(1, int(round(len(samples) * target_rate / source_rate)))
        grid = np.linspace(0, len(samples) - 1, count)
        return np.interp(grid, np.arange(len(samples)), samples).astype(np.float32)


# --------------------------------------------------------------------- slices


def plan_slices(files: Sequence[pathlib.Path]) -> tuple[list[dict[str, Any]], bool]:
    """Where each slice starts in the song. True means "back to back, no ranges found"."""
    matches = [SLICE_PATTERN.search(path.stem) for path in files]
    named = sum(1 for match in matches if match)
    sequential = named < len(files)
    if named and sequential:
        print("[lyrics] some slice names carry no time range; placing every slice back to "
              "back — check the result if the slices overlap", file=sys.stderr)
    items = []
    for path, match in zip(files, matches):
        items.append({
            "path": path,
            "nominalStart": float(match.group(1)) if (match and not sequential) else None,
            "name": path.name,
        })
    return items, sequential


def trim_overlap(samples: Any, begin: float, previous_end: float) -> tuple[Any, float]:
    """Drop the part of this slice the previous one already covered."""
    if begin is None:
        return samples, previous_end
    overlap = previous_end - begin
    if overlap <= 0.05:
        return samples, max(begin, 0.0)
    cut = min(len(samples), int(overlap * SAMPLE_RATE))
    return samples[cut:], previous_end


# ------------------------------------------------------------------ transcript


def _norm(text: str) -> str:
    return re.sub(r"[\s\W_]+", "", text or "").lower()


def merge_segments(segments: Sequence[dict[str, Any]], tolerance: float = 0.35
                   ) -> tuple[list[dict[str, Any]], int]:
    """Drop the seam: Whisper repeats the last phrase at the start of the next slice.

    The tolerance is deliberately small. A repeated chorus line a second after the previous
    one is a real lyric; the seam duplicate is the same phrase *overlapping* the previous
    segment, so only near-identical timings are dropped.
    """
    ordered = sorted(segments, key=lambda item: float(item.get("start") or 0.0))
    out: list[dict[str, Any]] = []
    dropped = 0
    for segment in ordered:
        text = _norm(segment.get("text") or "")
        if not text:
            dropped += 1
            continue
        if out:
            last = out[-1]
            last_text = _norm(last.get("text") or "")
            overlapping = float(segment["start"]) < float(last["end"]) + tolerance
            if overlapping and text == last_text:
                dropped += 1
                continue
            if (float(segment["start"]) < float(last["end"]) - 0.5
                    and last_text.endswith(text) and len(text) < len(last_text)):
                dropped += 1
                continue
        out.append(segment)
    return out, dropped


def transcribe_slices(items: Sequence[dict[str, Any]], resolution: dict[str, Any], *,
                      language: str | None, device: str, vad: bool,
                      models_dir: str, service_timeout: float,
                      api_key: str | None) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    runtime = None
    if resolution["choice"] == "local-model":
        entry = resolution["models"]["chosen"]
        if not entry.get("backendReady"):
            package = "faster-whisper" if entry["format"] == "faster-whisper" \
                else "openai-whisper"
            raise TranscribeError(
                f"the model is on disk at {entry['path']} but its runtime is not installed.\n"
                f"  pip install {package}\n"
                f"  Nothing will be downloaded again: the weights are already here."
            )
        runtime = lyrics_asr.make(entry, device=device, vad=vad, models_dir=models_dir)
        print(lyrics_asr.describe(runtime), file=sys.stderr, flush=True)

    segments: list[dict[str, Any]] = []
    slices: list[dict[str, Any]] = []
    previous_end = 0.0
    for index, item in enumerate(items, start=1):
        samples, rate = read_mono(item["path"])
        samples = resample(samples, rate)
        nominal = item["nominalStart"]
        begin = previous_end if nominal is None else nominal
        samples, begin = trim_overlap(samples, begin, previous_end)
        seconds = len(samples) / SAMPLE_RATE
        if seconds <= 0.01:
            print(f"[lyrics] {item['name']}: nothing left after trimming the overlap; skipped",
                  file=sys.stderr)
            continue
        peak = float(abs(samples).max()) if len(samples) else 0.0
        if peak > 1e-6:
            samples = (samples * (0.95 / peak)).astype("float32")

        print(f"[lyrics] slice {index}/{len(items)} {item['name']} · {begin:.1f}s + "
              f"{seconds:.1f}s", file=sys.stderr, flush=True)
        if resolution["choice"] == "service":
            try:
                result = lyrics_engine.transcribe(
                    resolution["service"], item["path"], language=language,
                    timeout=service_timeout, api_key=api_key)
            except lyrics_engine.EngineError as error:
                raise TranscribeError(str(error)) from error
            local = result["segments"]
            for segment in local:
                _offset_segment(segment, begin)
        else:
            try:
                result = runtime.transcribe(samples, language=language, offset=begin)
            except lyrics_asr.AsrError as error:
                raise TranscribeError(str(error)) from error
            local = result["segments"]

        segments.extend(local)
        slices.append({
            "file": str(item["path"]),
            "start": round(begin, 3),
            "seconds": round(seconds, 2),
            "segments": len(local),
            "language": result.get("language"),
            "dropped": result.get("dropped", 0),
        })
        previous_end = begin + seconds

    merged, dropped = merge_segments(segments)
    stats = {
        "slices": slices,
        "rawSegments": len(segments),
        "seamDropped": dropped,
        "seconds": round(previous_end, 2),
    }
    return merged, stats


def _offset_segment(segment: dict[str, Any], offset: float) -> None:
    if not offset:
        return
    segment["start"] = round(float(segment.get("start") or 0.0) + offset, 3)
    segment["end"] = round(float(segment.get("end") or 0.0) + offset, 3)
    for word in segment.get("words") or []:
        word["start"] = round(float(word.get("start") or 0.0) + offset, 3)
        word["end"] = round(float(word.get("end") or 0.0) + offset, 3)


# ----------------------------------------------------------------------- app


def apply_to_app(lrc_text: str, *, project: str | None, dry_run: bool,
                 expect_revision: str | None, title: str | None, artist: str | None,
                 offset: float | None, url: str | None, token: str | None) -> dict[str, Any]:
    """Write the sheet through the App's own tool, then read the numbers back."""
    scripts_dir = pathlib.Path(__file__).resolve().parent.parent
    sys.path.insert(0, str(scripts_dir))
    import mcp  # the skill's own client: token lookup, envelopes, exit codes

    client = mcp.Client(url or mcp.DEFAULT_URL, mcp.find_token(token))
    client.timeout = 180.0
    arguments: dict[str, Any] = {"text": lrc_text}
    if project:
        arguments["project"] = project
    if dry_run:
        arguments["dryRun"] = True
    if expect_revision:
        arguments["expectRevision"] = expect_revision
    if title:
        arguments["title"] = title
    if artist:
        arguments["artist"] = artist
    if offset is not None:
        arguments["offset"] = offset

    try:
        result = client.call("lyrics_import", arguments)
    except mcp.Failure as error:
        raise TranscribeError(f"{error.message}\n  {error.hint or ''}".rstrip()) from error
    envelope, texts, _ = mcp.tool_envelope(result)
    body = envelope if envelope is not None else {"text": "\n".join(texts)}
    if result.get("isError"):
        raise TranscribeError(f"lyrics_import refused: {json.dumps(body, ensure_ascii=False)}")
    imported = _unwrap(body)
    applied = {
        "dryRun": dry_run,
        "revision": imported.get("revision"),
        "wordCount": imported.get("wordCount"),
        "lineCount": imported.get("lineCount"),
        "format": imported.get("format"),
    }
    if dry_run:
        return applied

    try:
        readback = client.call("lyrics_get", dict({"format": "json"},
                                                  **({"project": project} if project else {})))
        check, check_texts, _ = mcp.tool_envelope(readback)
        if check is not None or check_texts:
            current = _unwrap(check if check is not None else {"text": "\n".join(check_texts)})
            applied["verified"] = {
                "wordCount": current.get("wordCount"),
                "lineCount": current.get("lineCount"),
                "format": current.get("format"),
            }
    except mcp.Failure as error:
        applied["verified"] = {"error": error.message}
    return applied


def _unwrap(body: dict[str, Any]) -> dict[str, Any]:
    nested = body.get("result") if isinstance(body.get("result"), dict) else None
    return nested or body


# ------------------------------------------------------------------ self-test


def self_test() -> dict[str, Any]:
    """Exercise the writer, the slice planner and the seam merge with no model at all."""
    segments = [
        {"start": 0.5, "end": 2.0, "text": "往日的歌",
         "words": [{"start": 0.5, "end": 0.9, "text": "往日"},
                   {"start": 1.1, "end": 1.6, "text": "的歌"}]},
        {"start": 2.0, "end": 3.2, "text": "还在耳边", "words": []},
        {"start": 3.2, "end": 3.2, "text": "", "words": []},
        {"start": 3.5, "end": 4.4, "text": "hello world",
         "words": [{"start": 3.5, "end": 3.9, "text": "hello"},
                   {"start": 4.0, "end": 4.4, "text": "world"}]},
    ]
    doc = lrc_writer.build_lrc(segments, title="测试", artist="SplitJam")
    problems: list[str] = []
    if doc["lineCount"] != 3:
        problems.append(f"lineCount {doc['lineCount']} != 3")
    # 4 CJK characters + 4 distributed characters + 2 Latin words
    if doc["wordCount"] != 10:
        problems.append(f"wordCount {doc['wordCount']} != 10")
    if doc["format"] != "wordEnhanced":
        problems.append(f"format {doc['format']} != wordEnhanced")
    for line in doc["lines"]:
        for left, right in zip(line["words"], line["words"][1:]):
            if right["start"] < left["start"] - 0.001:
                problems.append(f"word starts go backwards in {line['text']!r}")
        if line["words"] and "".join(word["text"] for word in line["words"]).strip() != line["text"]:
            problems.append(f"joined words != line text for {line['text']!r}")
    latin = next((line for line in doc["lines"] if line["text"].startswith("hello")), None)
    if latin is None or latin["text"] != "hello world":
        problems.append("Latin line text was not preserved")
    elif not latin["words"][0]["text"].endswith(" "):
        problems.append("Latin spacing was lost between the enhanced tags")
    for stamp in re.findall(r"\[(\d+):(\d+\.\d+)\]", doc["text"]):
        if len(stamp[0]) < 2 or len(stamp[1].split(".")[1]) != 2:
            problems.append(f"bad timestamp {stamp}")

    items, sequential = plan_slices([pathlib.Path("/tmp/x_vocals_0-60_mono.wav"),
                                     pathlib.Path("/tmp/x_vocals_58-118_mono.wav")])
    if sequential or items[1]["nominalStart"] != 58.0:
        problems.append("slice ranges were not read from the file names")
    trimmed, begin = trim_overlap([0.0] * (SAMPLE_RATE * 60), 58.0, 60.0)
    if begin != 60.0 or abs(len(trimmed) / SAMPLE_RATE - 58.0) > 0.01:
        problems.append("2 s overlap was not trimmed")
    back_to_back, sequential = plan_slices([pathlib.Path("/tmp/a.wav"),
                                            pathlib.Path("/tmp/b.wav")])
    if not sequential or back_to_back[0]["nominalStart"] is not None:
        problems.append("untimed slices were not placed back to back")

    merged, dropped = merge_segments([
        {"start": 59.0, "end": 61.0, "text": "还在耳边"},
        {"start": 60.2, "end": 62.0, "text": "还在耳边"},
        {"start": 62.0, "end": 63.0, "text": "下一句"},
    ])
    if len(merged) != 2 or dropped != 1:
        problems.append(f"seam duplicate not dropped (kept {len(merged)}, dropped {dropped})")

    return {
        "ok": not problems,
        "problems": problems,
        "lineCount": doc["lineCount"],
        "wordCount": doc["wordCount"],
        "format": doc["format"],
        "lrc": doc["text"],
    }


# ---------------------------------------------------------------------- run


def run(args: argparse.Namespace) -> int:
    started = time.monotonic()
    if args.self_test:
        report = self_test()
        print(json.dumps(report, indent=2, ensure_ascii=False))
        if report["ok"]:
            print("[lyrics] self-test: writer, slice planner and seam merge are consistent",
                  file=sys.stderr)
            return 0
        for problem in report["problems"]:
            print(f"x {problem}", file=sys.stderr)
        return 1

    models_dir = args.models or str(lyrics_models.default_models_dir())
    try:
        resolution = lyrics_engine.resolve(
            engine=args.engine,
            service_url=args.service_url,
            models_dir=models_dir,
            model_size=args.model_size,
            model_path=args.model_path,
            probe_timeout=args.probe_timeout,
            api_key=args.api_key,
        )
    except lyrics_engine.EngineError as error:
        print(f"x {error}", file=sys.stderr)
        return 1

    if args.discover:
        print(json.dumps({
            **lyrics_engine.summary(resolution),
            "probed": resolution.get("probed"),
            "models": {
                "available": resolution["models"]["available"],
                "backends": resolution["models"]["backends"],
                "scanned": resolution["models"]["scanned"],
            },
        }, indent=2, ensure_ascii=False))
        return 0

    print(lyrics_engine.describe(resolution), file=sys.stderr, flush=True)

    if resolution["choice"] == "download":
        try:
            lyrics_models.ensure(models_dir, size=args.model_size,
                                 download=not args.no_download,
                                 model_path=args.model_path,
                                 # `--engine download` means "fetch it", not "reuse whatever
                                 # is there in a format the installed runtime cannot read".
                                 reuse=args.engine != "download")
        except lyrics_models.ModelError as error:
            print(f"x {error}", file=sys.stderr)
            return 11 if "pip install" in str(error) else 1
        # Re-resolve so the freshly fetched model is the one that runs.
        resolution = lyrics_engine.resolve(
            engine="model", service_url=None, models_dir=models_dir,
            model_size=args.model_size, model_path=args.model_path, api_key=args.api_key)

    files = collect_audio(args.audio, args.stem)
    items, sequential = plan_slices(files)
    language = None if (args.language or "auto").lower() in {"auto", ""} else args.language

    try:
        segments, audio_stats = transcribe_slices(
            items, resolution, language=language, device=args.device, vad=args.vad,
            models_dir=models_dir, service_timeout=args.service_timeout,
            api_key=args.api_key)
    except TranscribeError as error:
        print(f"x {error}", file=sys.stderr)
        return 1

    if not segments:
        print("x no speech was recognised in these slices; nothing was written.\n"
              "  Check that this is the vocal stem and not an instrumental mix.",
              file=sys.stderr)
        return 1

    doc = lrc_writer.build_lrc(
        segments,
        title=args.title or None,
        artist=args.artist or None,
        album=args.album or None,
        distribute=not args.no_distribute,
    )

    out = pathlib.Path(args.out).expanduser() if args.out else \
        DEFAULT_OUT_DIR / f"{args.project or files[0].stem}.lrc"
    if out.suffix.lower() != ".lrc":
        out = out.with_suffix(".lrc")
    transcript_path = out.with_suffix(".transcript.json")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(doc["text"], encoding="utf-8")
    transcript_path.write_text(json.dumps({
        "segments": segments,
        "slices": audio_stats["slices"],
        "engine": lyrics_engine.summary(resolution),
        "language": args.language,
    }, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    applied: dict[str, Any] | None = None
    if args.apply:
        try:
            applied = apply_to_app(
                doc["text"], project=args.project, dry_run=args.dry_run,
                expect_revision=args.expect_revision, title=args.title or None,
                artist=args.artist or None, offset=args.offset,
                url=args.url, token=args.token)
        except TranscribeError as error:
            print(f"x {error}", file=sys.stderr)
            print(f"  The sheet is still on disk at {out}; nothing else was changed.",
                  file=sys.stderr)
            return 1

    estimated = any(not segment.get("words") for segment in segments)
    summary = {
        "lrc": str(out),
        "transcript": str(transcript_path),
        "lines": doc["lineCount"],
        "words": doc["wordCount"],
        "format": doc["format"],
        "wordTiming": "estimated" if estimated else "model",
        "language": args.language,
        "seconds": audio_stats["seconds"],
        "slices": len(audio_stats["slices"]),
        "seamDropped": audio_stats["seamDropped"],
        "slicePlan": "named ranges" if not sequential else "back to back",
        "engine": lyrics_engine.summary(resolution),
        "applied": applied,
        "elapsedSeconds": round(time.monotonic() - started, 1),
    }
    if args.json:
        pathlib.Path(args.json).expanduser().write_text(
            json.dumps(summary, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    print(json.dumps(summary, indent=2, ensure_ascii=False))
    print(f"[lyrics] wrote {out} · {summary['lines']} lines · {summary['words']} word tags · "
          f"{summary['seconds']:.0f}s in {summary['elapsedSeconds']:.1f}s",
          file=sys.stderr, flush=True)
    if applied and not args.dry_run:
        print(f"[lyrics] imported into the app; revision {applied.get('revision')}",
              file=sys.stderr, flush=True)
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Transcribe a vocal stem into enhanced LRC (local, no upload).",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Engine order (unless --engine pins one):
  1. a recogniser already answering on this machine  — nothing loaded here
  2. a model already on disk                         — reused where it lies
  3. download only what is missing, then recognise locally

  --discover  print that decision, the URLs probed and the directories scanned.
              Downloads nothing, reads no audio.

  --apply     write the sheet through lyrics_import, then read the counts back.

Models, runtimes and service contracts: scripts/lyrics/README.md
""",
    )
    parser.add_argument("--audio", action="append", default=[], metavar="PATH",
                        help="WAV file or directory of slices; repeatable, in time order")
    parser.add_argument("--stem", default="", help="stem name; filters a shared audio directory")
    parser.add_argument("--out", default="", help="where to write the .lrc")
    parser.add_argument("--title", default="", help="[ti:] metadata")
    parser.add_argument("--artist", default="", help="[ar:] metadata")
    parser.add_argument("--album", default="", help="[al:] metadata")
    parser.add_argument("--language", default="auto",
                        help="auto (default) or a code such as zh / en / yue")
    parser.add_argument("--model-size", default=lyrics_models.DEFAULT_SIZE,
                        choices=tuple(lyrics_models.SIZES))
    parser.add_argument("--models", default=str(lyrics_models.default_models_dir()))
    parser.add_argument("--model-path", default=None,
                        help="a .pt file or CTranslate2 directory already on disk")
    parser.add_argument("--engine", default="auto", choices=("auto", "service", "model", "download"),
                        help="auto (default): running service → model on disk → download; "
                             "service / model fail loudly instead of falling through")
    parser.add_argument("--service-url", default=None,
                        help="a recogniser to use (also SPLITJAM_LYRICS_SERVICE)")
    parser.add_argument("--api-key", default=None, help="Bearer token for the service")
    parser.add_argument("--service-timeout", type=float, default=900.0,
                        help="how long to wait for one slice")
    parser.add_argument("--probe-timeout", type=float, default=0.6,
                        help="health-check timeout in seconds; keep it short")
    parser.add_argument("--device", default="auto", help="auto | cpu | cuda | mps")
    parser.add_argument("--no-vad", dest="vad", action="store_false", default=True,
                        help="disable Silero VAD (faster-whisper only)")
    parser.add_argument("--no-distribute", dest="no_distribute", action="store_true",
                        help="leave lines without word tags when the model returned none")
    parser.add_argument("--discover", action="store_true",
                        help="report which engine would run, then exit — download nothing")
    parser.add_argument("--no-download", action="store_true",
                        help="use the local cache only, never touch the network")
    parser.add_argument("--apply", action="store_true",
                        help="write the result into the project through lyrics_import")
    parser.add_argument("--project", default="", help="project id for --apply (default: the only one)")
    parser.add_argument("--dry-run", action="store_true",
                        help="with --apply: parse and count, change nothing")
    parser.add_argument("--expect-revision", default=None)
    parser.add_argument("--offset", type=float, default=None,
                        help="with --apply: global offset in seconds (-60…60)")
    parser.add_argument("--url", default=None, help="MCP endpoint (default 127.0.0.1:48321/mcp)")
    parser.add_argument("--token", default=None, help="MCP token; prefer $SPLITJAM_TOKEN")
    parser.add_argument("--json", default="", help="also write the summary JSON here")
    parser.add_argument("--self-test", action="store_true",
                        help="run the writer/planner/merge on synthetic data, no model needed")
    args = parser.parse_args(argv)

    if not args.audio and not args.self_test and not args.discover:
        parser.error("--audio is required (or pass --self-test / --discover)")

    try:
        return run(args)
    except TranscribeError as error:
        print(f"x {error}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("x interrupted; nothing was written", file=sys.stderr)
        return 130


if __name__ == "__main__":
    sys.exit(main())
