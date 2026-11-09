#!/usr/bin/env python3
"""Decide which lyric recogniser runs this job, cheapest first, and never download twice.

The order is fixed, the same one the score chain uses:

  1. **A service already running on this machine.** Probing costs milliseconds. If it
     answers, the audio goes there and no model is loaded here.
  2. **A model already on disk.** `lyrics_models.find_models()` looks in the skill's cache,
     `~/.cache/whisper`, and every Hugging Face cache, and uses whatever it finds in place.
     This is the branch that must never download — the user may already have a 1.4 GB
     checkpoint from another project.
  3. **Download, then run locally.** Only when neither exists.

`resolve()` returns the decision plus the reason, so a caller can say which branch ran.
`--engine` pins one on purpose: `service` and `model` fail loudly instead of quietly falling
through to a 1.5 GB download.

Two service contracts are understood, because local ASR servers ship one or the other:

**SplitJam contract** — loopback HTTP, JSON, audio stays on the machine:

    GET  {base}/health
      -> {"ok": true, "service": "whisper", "capabilities": ["lyrics.transcribe"]}
    POST {base}/transcribe
         {"audioPaths": ["/abs/slice.wav"], "language": "zh"|"", "wordTimestamps": true}
      -> {"segments": [{"start": 0.4, "end": 2.1, "text": "…",
                        "words": [{"start": 0.4, "end": 0.6, "text": "往"}]}],
          "language": "zh", "durationSeconds": 60.0}

    Times are relative to each file; the caller adds the slice offset. One file per request
    keeps the offset unambiguous.

**OpenAI-compatible contract** — what whisper.cpp's server, faster-whisper-server and
LM Studio expose:

    POST {base}/v1/audio/transcriptions      multipart:
         file=@slice.wav, model=whisper-1, response_format=verbose_json,
         timestamp_granularities[]=word, language=<code>
      -> {"text": "…", "language": "zh",
          "segments": [{"start": .., "end": .., "text": "..",
                        "words": [{"word": "往", "start": .., "end": ..}]}]}

Probe order: `/health`, `/v1/health`, `/healthz`, then `/v1/models` (OpenAI servers usually
have no health route). A plain `{"ok": true}` is not accepted — half the dev servers on a Mac
answer that; the payload has to say it is a speech recogniser.

Remote URLs are allowed when named explicitly with `--service-url` (and `--api-key`), but
nothing is auto-discovered off loopback: pointing this at a cloud API uploads the vocal stem,
which is a different privacy decision than the local path.
"""

from __future__ import annotations

import json
import os
import pathlib
import socket
import sys
import urllib.error
import urllib.parse
import urllib.request
import uuid
from typing import Any, Sequence

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

import lyrics_models  # noqa: E402

SERVICE_ENV = ("SPLITJAM_LYRICS_SERVICE", "SPLITJAM_ASR_SERVICE", "WHISPER_SERVICE_URL")
HANDSHAKE = pathlib.Path.home() / ".cache" / "splitjam" / "lyrics_service.json"

#: 48325+ sits above the score recogniser's ports so both can run side by side. 48322-48324
#: are included because one combined server may serve both capabilities.
DEFAULT_PORTS = (48325, 48326, 48327, 48322, 48323, 48324)

HEALTH_PATHS = ("/health", "/v1/health", "/healthz")
TRANSCRIBE_PATH = "/transcribe"
SERVICE_MARKERS = ("whisper", "asr", "lyrics", "lyric", "speech", "stt", "transcri")

DEFAULT_PROBE_TIMEOUT = 0.6
DEFAULT_REQUEST_TIMEOUT = 900.0
#: An OpenAI-compatible server ignores `model` but requires the field.
DEFAULT_MODEL_FIELD = "whisper-1"


class EngineError(RuntimeError):
    """No usable recogniser for the requested engine."""


# ------------------------------------------------------------------ transport


def _request(url: str, payload: dict[str, Any] | None = None, *,
             timeout: float = 5.0, api_key: str | None = None,
             body: bytes | None = None, content_type: str | None = None) -> tuple[int, bytes]:
    headers = {"Accept": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    data = body
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"
    elif content_type:
        headers["Content-Type"] = content_type
    request = urllib.request.Request(url, data=data, headers=headers,
                                     method="POST" if data else "GET")
    # A loopback request must not go through a proxy that some shell exported globally.
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(request, timeout=timeout) as response:
            return response.status, response.read()
    except urllib.error.HTTPError as error:
        return error.code, error.read()
    except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as error:
        raise EngineError(f"{url} did not answer: {error}") from error


def _multipart(fields: dict[str, str], *, field: str, filename: str,
               content: bytes, mime: str) -> tuple[bytes, str]:
    boundary = "----splitjam" + uuid.uuid4().hex
    chunks: list[bytes] = []
    for name, value in fields.items():
        chunks.append(
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"{name}\"\r\n\r\n"
            f"{value}\r\n".encode("utf-8")
        )
    chunks.append(
        f"--{boundary}\r\nContent-Disposition: form-data; name=\"{field}\"; "
        f"filename=\"{filename}\"\r\nContent-Type: {mime}\r\n\r\n".encode("utf-8")
    )
    chunks.append(content)
    chunks.append(f"\r\n--{boundary}--\r\n".encode("utf-8"))
    return b"".join(chunks), f"multipart/form-data; boundary={boundary}"


# -------------------------------------------------------------------- service


def _label(payload: dict[str, Any]) -> str:
    keys = ("service", "name", "engine", "app", "model", "backend")
    return " ".join(str(payload.get(key, "")) for key in keys).lower()


def _capabilities(payload: dict[str, Any]) -> list[str]:
    return [str(item).lower() for item in (payload.get("capabilities") or [])]


def probe(base: str, timeout: float = DEFAULT_PROBE_TIMEOUT,
          api_key: str | None = None) -> dict[str, Any] | None:
    """Ask one URL whether it is a lyric recogniser. None when it is not (or is down)."""
    base = base.rstrip("/")
    for path in HEALTH_PATHS:
        try:
            status, body = _request(base + path, timeout=timeout, api_key=api_key)
        except EngineError:
            return None
        if status != 200:
            continue
        try:
            payload = json.loads(body)
        except (json.JSONDecodeError, UnicodeDecodeError):
            continue
        if not isinstance(payload, dict) or payload.get("ok") is False:
            continue
        capabilities = _capabilities(payload)
        if not any(marker in _label(payload) for marker in SERVICE_MARKERS) and not any(
                "lyric" in item or "transcri" in item or "speech" in item or "asr" in item
                for item in capabilities):
            continue
        return {
            "url": base,
            "health": payload,
            "capabilities": capabilities,
            "name": payload.get("service") or payload.get("name") or "lyrics service",
            "contract": "openai" if str(payload.get("contract", "")).lower() == "openai" else
                        "splitjam",
        }

    # No health route: an OpenAI-compatible server announces itself with /v1/models.
    for prefix in ("/v1", ""):
        try:
            status, body = _request(base + prefix + "/models", timeout=timeout, api_key=api_key)
        except EngineError:
            return None
        if status != 200:
            continue
        try:
            payload = json.loads(body)
        except (json.JSONDecodeError, UnicodeDecodeError):
            continue
        if isinstance(payload, dict) and isinstance(payload.get("data"), list):
            names = " ".join(str(item.get("id", "")) for item in payload["data"]
                             if isinstance(item, dict)).lower()
            if any(marker in names for marker in SERVICE_MARKERS) or not names:
                return {"url": base, "health": payload, "capabilities": ["lyrics.transcribe"],
                        "name": "openai-compatible speech server", "contract": "openai"}
    return None


def _handshake() -> tuple[str | None, str | None]:
    try:
        payload = json.loads(HANDSHAKE.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None, None
    if not isinstance(payload, dict):
        return None, None
    return payload.get("url") or payload.get("base"), payload.get("token") or payload.get("apiKey")


def _tcp_reachable(base: str, timeout: float) -> bool:
    parsed = urllib.parse.urlsplit(base if "://" in base else "http://" + base)
    host = parsed.hostname or "127.0.0.1"
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def discover_services(explicit: str | None = None,
                      timeout: float = DEFAULT_PROBE_TIMEOUT,
                      ports: Sequence[int] = DEFAULT_PORTS,
                      api_key: str | None = None) -> dict[str, Any]:
    """Probe what is configured first, then the loopback ports. Stops at the first hit."""
    configured: list[tuple[str, str]] = []
    if explicit:
        configured.append((explicit, "--service-url"))
    for name in SERVICE_ENV:
        if os.environ.get(name):
            configured.append((os.environ[name], name))
    handshake_url, handshake_key = _handshake()
    if handshake_url:
        configured.append((handshake_url, str(HANDSHAKE)))

    probed: list[dict[str, Any]] = []
    for url, source in configured:
        base = url.rstrip("/")
        hit = probe(base, timeout=timeout, api_key=api_key or handshake_key)
        probed.append({"url": base, "source": source, "alive": bool(hit),
                       "name": (hit or {}).get("name")})
        if hit:
            hit["source"] = source
            if handshake_key and not api_key:
                hit["apiKey"] = handshake_key
            return {"service": hit, "probed": probed}

    for port in ports:
        base = f"http://127.0.0.1:{port}"
        hit = probe(base, timeout=timeout)
        probed.append({"url": base, "source": "port scan", "alive": bool(hit),
                       "name": (hit or {}).get("name")})
        if hit:
            hit["source"] = "port scan"
            return {"service": hit, "probed": probed}

    return {"service": None, "probed": probed}


def _normalise_segments(payload: dict[str, Any], api_key: str | None = None) -> dict[str, Any]:
    """Accept the shapes both contracts return and flatten them to one."""
    segments = payload.get("segments")
    if not isinstance(segments, list):
        raise EngineError("the service returned no `segments`; it is not speaking either "
                          "contract in scripts/lyrics/README.md")
    out: list[dict[str, Any]] = []
    for segment in segments:
        if not isinstance(segment, dict):
            continue
        words = []
        for word in segment.get("words") or []:
            if not isinstance(word, dict):
                continue
            words.append({
                "start": float(word.get("start") or 0.0),
                "end": float(word.get("end") or 0.0),
                "text": str(word.get("word") or word.get("text") or ""),
            })
        out.append({
            "start": float(segment.get("start") or 0.0),
            "end": float(segment.get("end") or 0.0),
            "text": str(segment.get("text") or ""),
            "noSpeechProb": float(segment.get("no_speech_prob")
                                  or segment.get("noSpeechProb") or 0.0),
            "words": words,
        })
    return {"segments": out, "language": payload.get("language"),
            "durationSeconds": payload.get("duration") or payload.get("durationSeconds")}


def transcribe(service: dict[str, Any], audio_path: str | pathlib.Path, *,
               language: str | None = None, timeout: float = DEFAULT_REQUEST_TIMEOUT,
               api_key: str | None = None) -> dict[str, Any]:
    """One slice -> normalised segments. Times are relative to that slice."""
    path = pathlib.Path(audio_path).expanduser()
    url = service["url"].rstrip("/")
    key = api_key or service.get("apiKey")

    if service.get("contract") == "openai":
        raw = path.read_bytes()
        fields = {
            "model": str((service.get("health") or {}).get("model") or DEFAULT_MODEL_FIELD),
            "response_format": "verbose_json",
            "timestamp_granularities[]": "word",
            "temperature": "0",
        }
        if language:
            fields["language"] = language
        body, content_type = _multipart(fields, field="file", filename=path.name,
                                        content=raw, mime="audio/wav")
        endpoint = url + "/audio/transcriptions"
        if not url.endswith("/v1"):
            endpoint = url + "/v1/audio/transcriptions"
        try:
            status, payload = _request(endpoint, body=body, content_type=content_type,
                                       timeout=timeout, api_key=key)
        except EngineError as error:
            raise EngineError(f"{error}\n  Re-run with `--engine model` to use the local model."
                              ) from error
    else:
        endpoint = url + TRANSCRIBE_PATH
        try:
            status, payload = _request(endpoint, {
                "audioPaths": [str(path)],
                "language": language or "",
                "wordTimestamps": True,
            }, timeout=timeout, api_key=key)
        except EngineError as error:
            raise EngineError(f"{error}\n  Re-run with `--engine model` to use the local model."
                              ) from error

    if status != 200:
        detail = payload[:400].decode("utf-8", "replace")
        raise EngineError(f"{endpoint} returned HTTP {status}: {detail}")

    try:
        data = json.loads(payload)
    except (json.JSONDecodeError, UnicodeDecodeError) as error:
        raise EngineError(f"{endpoint} returned something that is not JSON: "
                          f"{payload[:200]!r}") from error
    result = data.get("result") if isinstance(data.get("result"), dict) else data
    normalised = _normalise_segments(result)
    normalised["_service"] = url
    return normalised


# ------------------------------------------------------------------- decision


def resolve(*, engine: str = "auto", service_url: str | None = None,
            models_dir: str | None = None, model_size: str = lyrics_models.DEFAULT_SIZE,
            model_path: str | None = None, probe_timeout: float = DEFAULT_PROBE_TIMEOUT,
            api_key: str | None = None) -> dict[str, Any]:
    """Pick service -> local model -> download, unless `engine` says otherwise."""
    mode = (engine or "auto").strip().lower()
    if mode not in {"auto", "service", "model", "download"}:
        raise EngineError(f"unknown --engine {engine!r}; use auto, service, model or download")

    try:
        found = lyrics_models.find_models(models_dir, model_path=model_path, size=model_size)
    except lyrics_models.ModelError as error:
        raise EngineError(str(error)) from error

    discovered = {"service": None, "probed": []}
    if mode in {"auto", "service"}:
        # With `--engine service` and a named URL, that URL is the whole search space: falling
        # back to a scanned port would run somewhere the caller did not point at.
        ports = () if (mode == "service" and service_url) else DEFAULT_PORTS
        discovered = discover_services(service_url, timeout=probe_timeout, ports=ports,
                                       api_key=api_key)
        if discovered["service"]:
            service = discovered["service"]
            return {
                "choice": "service",
                "service": service,
                "models": found,
                "reason": f"a recogniser is already running at {service['url']} "
                          f"({service['name']}, found via {service['source']})",
                "probed": discovered["probed"],
            }

    probed = "; ".join(
        f"{item['url']} ({item['source']}) {'answered' if item['alive'] else 'no'}"
        for item in discovered["probed"]
    ) or "no URL configured, ports " + ", ".join(str(port) for port in DEFAULT_PORTS) + " silent"

    if mode == "service":
        if service_url and _tcp_reachable(service_url, probe_timeout):
            return {
                "choice": "service",
                "service": {"url": service_url.rstrip("/"), "name": "unverified service",
                            "health": None, "capabilities": [], "source": "--service-url",
                            "contract": "splitjam", "unverified": True},
                "models": found,
                "reason": f"--service-url {service_url} did not answer /health; using it anyway "
                          f"because it was named explicitly",
                "probed": discovered["probed"],
            }
        raise EngineError(
            f"--engine service was requested but nothing answered. Probed: {probed}.\n"
            f"  Start the recogniser, or pass --service-url <url>."
        )

    chosen = found["chosen"]
    if chosen and mode != "download":
        ready = bool(chosen["backendReady"])
        detail = (f"model already on disk — {chosen['path']} ({chosen['format']}, "
                  f"{chosen['source']})")
        if not ready:
            package = "faster-whisper" if chosen["format"] == "faster-whisper" \
                else "openai-whisper"
            detail += (f"; its runtime is not installed (`pip install {package}`). "
                       f"No download is needed — the weights are already here")
            usable = next((item for item in found["available"]
                           if item["backendReady"] and item["path"] != chosen["path"]), None)
            if usable:
                detail += (f". A {usable['size']} model at {usable['path']} is loadable right "
                           f"now — pass --model-size {usable['size']} to use it instead")
        else:
            detail += "; nothing to download"
        return {
            "choice": "local-model",
            "service": None,
            "models": found,
            "reason": detail,
            "backendReady": ready,
            "probed": discovered["probed"],
        }

    if mode == "model":
        other = ", ".join(sorted({f"{item['size']} ({item['format']})"
                                  for item in found["available"] if item.get("size")})) or "none"
        raise EngineError(
            f"--engine model was requested but no {model_size} model is on this machine. "
            f"Found instead: {other}.\n"
            f"  Run lyrics_models.py --detect to see every directory scanned, or drop "
            f"--engine to allow a download."
        )

    if mode == "download":
        note = (f" (a {chosen['format']} copy at {chosen['path']} is deliberately not used)"
                if chosen else "")
        reason = (f"--engine download was requested: fetching {model_size} in the runtime "
                  f"that is installed{note}")
    else:
        reason = (f"no recogniser answered and no {model_size} model was found on this "
                  f"machine (first download "
                  f"~{lyrics_models.SIZES.get(model_size, {}).get('approx', '?')})")
    return {
        "choice": "download",
        "service": None,
        "models": found,
        "reason": reason,
        "probed": discovered["probed"],
    }


def describe(resolution: dict[str, Any]) -> str:
    choice = resolution["choice"]
    if choice == "service":
        service = resolution["service"]
        contract = service.get("contract") or "splitjam"
        if service.get("unverified"):
            return (f"[lyrics] engine: service {service['url']} — named explicitly, no /health; "
                    f"posting anyway")
        return (f"[lyrics] engine: service {service['url']} — already running ({contract} "
                f"contract), nothing to load")
    if choice == "local-model":
        chosen = resolution["models"]["chosen"]
        suffix = "" if chosen["backendReady"] else " — runtime missing"
        return f"[lyrics] engine: local model {chosen['path']} — reused, nothing downloaded{suffix}"
    return f"[lyrics] engine: download — {resolution['reason']}"


def summary(resolution: dict[str, Any]) -> dict[str, Any]:
    chosen = (resolution.get("models") or {}).get("chosen") or {}
    # Only the local-model branch actually loads a path; in the download branch `chosen` is
    # whatever the scan happened to find, which is not what would run.
    local = resolution["choice"] == "local-model"
    return {
        "engine": resolution["choice"],
        "reason": resolution["reason"],
        "service": (resolution.get("service") or {}).get("url"),
        "serviceContract": (resolution.get("service") or {}).get("contract"),
        "modelPath": chosen.get("path") if local else None,
        "modelFormat": chosen.get("format") if local else None,
        "modelSize": chosen.get("size") if local else None,
        "backendReady": chosen.get("backendReady", False) if (chosen and local) else None,
        "requiresDownload": resolution["choice"] == "download",
    }
