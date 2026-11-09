#!/usr/bin/env python3
"""Two Whisper runtimes behind one interface: faster-whisper and openai-whisper.

They differ in almost every detail — generator vs list, `word` vs `text`, CTranslate2 vs
torch — so the rest of the chain only sees one shape:

    {"segments": [{"start": 1.2, "end": 3.8, "text": "往日的情书",
                   "words": [{"start": 1.2, "end": 1.5, "text": "往"}, ...],
                   "noSpeechProb": 0.02, "avgLogprob": -0.3}],
     "language": "zh"}

Times are **relative to the array that was passed in**; adding the slice offset is the
caller's job. Nothing here downloads: `lyrics_models.ensure()` made sure the weights exist.

Silence handling. Whisper hallucinates a line of lyrics over instrumental sections, and a
vocal stem has plenty of those. Two guards: faster-whisper runs Silero VAD when available
(`vad_filter=True`, the default), and both branches drop segments that the model itself
marked as non-speech (`no_speech_prob > 0.6`) while being short. A long segment is kept even
with a mediocre score — dropping real words is worse than keeping one doubtful line, and the
report lists what was dropped.
"""

from __future__ import annotations

import pathlib
import sys
from typing import Any

SAMPLE_RATE = 16000
SUPPORTED = ("faster-whisper", "openai-whisper")

#: Segments shorter than this with a high non-speech probability are hallucinations.
NO_SPEECH_LIMIT = 0.6
SHORT_SEGMENT_SECONDS = 2.5


class AsrError(RuntimeError):
    """The chosen runtime could not load or run the model."""


def pick_device(requested: str = "auto") -> str:
    if requested and requested != "auto":
        return requested
    try:
        import torch

        if torch.cuda.is_available():
            return "cuda"
    except ImportError:
        pass
    # MPS is deliberately not automatic: openai-whisper hits unsupported ops on some macOS
    # versions, and CTranslate2 has no MPS backend at all. `--device mps` still forces it.
    return "cpu"


def _clean(segments: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], int]:
    out: list[dict[str, Any]] = []
    dropped = 0
    for segment in segments:
        text = str(segment.get("text") or "").strip()
        if not text:
            continue
        start = float(segment.get("start") or 0.0)
        end = float(segment.get("end") or start)
        no_speech = float(segment.get("noSpeechProb") or 0.0)
        if no_speech > NO_SPEECH_LIMIT and (end - start) < SHORT_SEGMENT_SECONDS:
            dropped += 1
            continue
        segment["start"] = round(start, 3)
        segment["end"] = round(max(end, start), 3)
        segment["text"] = text
        out.append(segment)
    return out, dropped


class FasterWhisper:
    """CTranslate2: no torch, int8 on CPU, fastest on this class of machine."""

    name = "faster-whisper"

    def __init__(self, path: str, *, device: str = "auto", vad: bool = True,
                 compute_type: str | None = None):
        self.path = str(pathlib.Path(path).expanduser())
        self.device = pick_device(device)
        self.vad = vad
        self.compute_type = compute_type or ("float16" if self.device == "cuda" else "int8")
        self.model = None

    def load(self) -> None:
        try:
            from faster_whisper import WhisperModel
        except ImportError as error:
            raise AsrError(
                "faster-whisper is not installed: pip install faster-whisper"
            ) from error
        try:
            self.model = WhisperModel(
                self.path,
                device=self.device,
                compute_type=self.compute_type,
                local_files_only=True,
            )
        except TypeError:
            # Older releases have no `local_files_only`; the path is local anyway.
            self.model = WhisperModel(self.path, device=self.device,
                                      compute_type=self.compute_type)
        except Exception as error:
            raise AsrError(f"cannot load {self.path} with faster-whisper: {error}") from error

    def transcribe(self, samples: Any, *, language: str | None = None,
                   offset: float = 0.0) -> dict[str, Any]:
        if self.model is None:
            self.load()
        try:
            iterator, info = self.model.transcribe(
                samples,
                language=language,
                task="transcribe",
                beam_size=5,
                word_timestamps=True,
                vad_filter=self.vad,
                condition_on_previous_text=False,
                temperature=[0.0, 0.2, 0.4, 0.6, 0.8, 1.0],
            )
            raw: list[dict[str, Any]] = []
            for segment in iterator:  # it is a generator: iterate once, fully
                raw.append({
                    "start": float(segment.start or 0.0),
                    "end": float(segment.end or 0.0),
                    "text": segment.text or "",
                    "noSpeechProb": float(getattr(segment, "no_speech_prob", 0.0) or 0.0),
                    "avgLogprob": float(getattr(segment, "avg_logprob", 0.0) or 0.0),
                    "words": [
                        {"start": float(word.start or 0.0),
                         "end": float(word.end or 0.0),
                         "text": word.word or ""}
                        for word in (segment.words or [])
                    ],
                })
        except Exception as error:
            raise AsrError(f"faster-whisper failed on this audio: {error}") from error
        segments, dropped = _clean(raw)
        _shift(segments, offset)
        return {"segments": segments, "language": getattr(info, "language", None),
                "durationSeconds": getattr(info, "duration", None), "dropped": dropped}


class OpenAIWhisper:
    """torch: needed for `.pt` checkpoints, including the ones already in ~/.cache/whisper."""

    name = "openai-whisper"

    def __init__(self, path: str, *, device: str = "auto", vad: bool = True,
                 models_dir: str | None = None):
        self.path = str(pathlib.Path(path).expanduser())
        self.device = pick_device(device)
        self.vad = vad  # openai-whisper has no VAD; kept for interface parity
        self.models_dir = str(pathlib.Path(models_dir).expanduser()) if models_dir else None
        self.model = None

    def load(self) -> None:
        try:
            import whisper
        except ImportError as error:
            raise AsrError(
                "openai-whisper is not installed: pip install openai-whisper"
            ) from error
        target = self.path if pathlib.Path(self.path).exists() else pathlib.Path(self.path).stem
        try:
            self.model = whisper.load_model(
                target,
                device=self.device,
                download_root=self.models_dir,
            )
        except Exception as error:
            raise AsrError(f"cannot load {self.path} with openai-whisper: {error}") from error

    def transcribe(self, samples: Any, *, language: str | None = None,
                   offset: float = 0.0) -> dict[str, Any]:
        if self.model is None:
            self.load()
        try:
            result = self.model.transcribe(
                samples,
                language=language,
                task="transcribe",
                word_timestamps=True,
                condition_on_previous_text=False,
                fp16=self.device == "cuda",
                verbose=None,
                temperature=(0.0, 0.2, 0.4, 0.6, 0.8, 1.0),
            )
        except Exception as error:
            raise AsrError(f"openai-whisper failed on this audio: {error}") from error

        raw = [{
            "start": float(segment.get("start") or 0.0),
            "end": float(segment.get("end") or 0.0),
            "text": segment.get("text") or "",
            "noSpeechProb": float(segment.get("no_speech_prob") or 0.0),
            "avgLogprob": float(segment.get("avg_logprob") or 0.0),
            "words": [
                {"start": float(word.get("start") or 0.0),
                 "end": float(word.get("end") or 0.0),
                 "text": word.get("word") or word.get("text") or ""}
                for word in (segment.get("words") or [])
            ],
        } for segment in (result.get("segments") or [])]
        segments, dropped = _clean(raw)
        _shift(segments, offset)
        return {"segments": segments, "language": result.get("language"),
                "durationSeconds": None, "dropped": dropped}


def _shift(segments: list[dict[str, Any]], offset: float) -> None:
    """Local times -> absolute song times, in place."""
    if not offset:
        return
    for segment in segments:
        segment["start"] = round(segment["start"] + offset, 3)
        segment["end"] = round(segment["end"] + offset, 3)
        for word in segment.get("words") or []:
            word["start"] = round(word["start"] + offset, 3)
            word["end"] = round(word["end"] + offset, 3)


def make(entry: dict[str, Any], *, device: str = "auto", vad: bool = True,
         models_dir: str | None = None):
    """Build the runtime that matches the model's format."""
    fmt = entry.get("format")
    if fmt == "faster-whisper":
        return FasterWhisper(entry["path"], device=device, vad=vad)
    if fmt == "openai-whisper":
        return OpenAIWhisper(entry["path"], device=device, vad=vad, models_dir=models_dir)
    raise AsrError(f"unknown model format {fmt!r}; expected faster-whisper or openai-whisper")


def describe(runtime: Any) -> str:
    return f"[lyrics] asr: {runtime.name} on {runtime.device} · {runtime.path}"


def summary(runtime: Any) -> dict[str, Any]:
    return {"backend": runtime.name, "device": runtime.device, "modelPath": runtime.path,
            "vad": bool(runtime.vad)}


def warn(message: str) -> None:
    print(f"[lyrics] {message}", file=sys.stderr, flush=True)
