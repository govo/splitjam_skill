#!/usr/bin/env python3
"""Decide which recogniser runs this job, cheapest first, and never download twice.

The order is fixed:

  1. **A service that is already running.** A local recogniser may be up on this machine
     (started by the user, by another project, or by the app later). Probing costs a few
     milliseconds; if it answers, the audio is handed to it and no model is loaded here.
  2. **A model that is already on disk.** `ss2_models.find_models()` looks in the skill's own
     cache, the Hugging Face hub caches and any explicit path. Whatever it finds is used in
     place — this is the branch that must never trigger a download.
  3. **Download, then run locally.** Only when neither of the above exists.

`resolve()` returns the decision plus the reason, so a caller can say which branch was taken
instead of guessing. `--engine` overrides the order on purpose: `service` and `model` fail
loudly rather than silently falling through to a 1.4 GB download.

Service contract (loopback HTTP, JSON, no upload off the machine):

    GET  {base}/health   -> {"ok": true, "service": "sheetsage2", "capabilities": ["score.transcribe"]}
    POST {base}/transcribe
         {"audioPaths": ["/abs/a.wav", "/abs/b.wav"], "stem": "leadGuitar",
          "includeChords": true, "sampleRate": 24000,
          "rangeSeconds": [10.0, 70.0]}          # omitted when the whole take is wanted
      -> {"events": [...], "durationSeconds": 187.2, "decodeSeconds": 95.1}
         or {"result": {...}}   or {"document": {...ScoreDocument...}}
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
from typing import Any, Sequence

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

import ss2_models  # noqa: E402

#: Explicit configuration wins over port scanning: a URL here is probed first and reported
#: even when it is down, because a typo in a URL should not look like "no service".
SERVICE_ENV = ("SPLITJAM_SCORE_SERVICE", "SHEETSAGE2_SERVICE_URL", "SPLITJAM_SCORE_URL")
HANDSHAKE = pathlib.Path.home() / ".cache" / "splitjam" / "score_service.json"

#: Loopback ports to try when nothing is configured. 48321 is the app's MCP server, so a
#: recogniser living beside it is likely on the next port up.
DEFAULT_PORTS = (48322, 48323, 48324)

HEALTH_PATHS = ("/health", "/v1/health")
TRANSCRIBE_PATH = "/transcribe"

#: A health payload has to identify itself. `{"ok": true}` alone is not enough — every
#: second dev server on the machine answers that.
SERVICE_MARKERS = ("sheetsage", "score", "sheet", "notation", "transcri")

DEFAULT_PROBE_TIMEOUT = 0.6
DEFAULT_REQUEST_TIMEOUT = 1800.0


class EngineError(RuntimeError):
    """No usable recogniser for the requested engine."""


# ------------------------------------------------------------------ transport


def _request(url: str, payload: dict[str, Any] | None = None, *,
             timeout: float = 5.0) -> tuple[int, bytes]:
    data = None
    headers = {"Accept": "application/json"}
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        headers["Content-Type"] = "application/json"
    request = urllib.request.Request(url, data=data, headers=headers,
                                     method="POST" if data else "GET")
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.status, response.read()
    except urllib.error.HTTPError as error:
        return error.code, error.read()
    except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as error:
        raise EngineError(f"{url} did not answer: {error}") from error


# -------------------------------------------------------------------- service


def probe(base: str, timeout: float = DEFAULT_PROBE_TIMEOUT) -> dict[str, Any] | None:
    """Ask one URL whether it is a score recogniser. None when it is not (or is down)."""
    base = base.rstrip("/")
    for path in HEALTH_PATHS:
        try:
            status, body = _request(base + path, timeout=timeout)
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
        label = " ".join(str(payload.get(key, "")) for key in
                         ("service", "name", "engine", "app", "model")).lower()
        capabilities = [str(item).lower() for item in (payload.get("capabilities") or [])]
        if not any(marker in label for marker in SERVICE_MARKERS) and not any(
                "score" in item or "transcri" in item for item in capabilities):
            continue
        return {
            "url": base,
            "health": payload,
            "capabilities": capabilities,
            "name": payload.get("service") or payload.get("name") or "score service",
        }
    return None


def _handshake_url() -> tuple[str | None, str | None]:
    try:
        payload = json.loads(HANDSHAKE.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None, None
    if not isinstance(payload, dict):
        return None, None
    return payload.get("url") or payload.get("base"), payload.get("token")


def _tcp_reachable(base: str, timeout: float) -> bool:
    """Is anything at all listening? Separates "no /health" from "nothing is there"."""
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
                      ports: Sequence[int] = DEFAULT_PORTS) -> dict[str, Any]:
    """Collect every URL worth probing, then probe them in order. Stops at the first hit."""
    configured: list[tuple[str, str]] = []
    if explicit:
        configured.append((explicit, "--service-url"))
    for name in SERVICE_ENV:
        if os.environ.get(name):
            configured.append((os.environ[name], name))
    handshake_url, _ = _handshake_url()
    if handshake_url:
        configured.append((handshake_url, str(HANDSHAKE)))

    probed: list[dict[str, Any]] = []
    for url, source in configured:
        base = url.rstrip("/")
        hit = probe(base, timeout=timeout)
        probed.append({"url": base, "source": source, "alive": bool(hit),
                       "name": (hit or {}).get("name")})
        if hit:
            hit["source"] = source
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


def transcribe(service: dict[str, Any], audio_paths: Sequence[str | pathlib.Path], *,
               stem: str | None = None, include_chords: bool = True,
               range_seconds: tuple[float, float] | None = None,
               timeout: float = DEFAULT_REQUEST_TIMEOUT) -> dict[str, Any]:
    """Send the slices to a running service and normalise whatever it sends back.

    `range_seconds` is carried in the payload because the trim happens here, not in the file:
    a service that ignores it would score the whole take while the caller expects a window.
    The duration check below makes that visible instead of silently wrong.
    """
    payload: dict[str, Any] = {
        "audioPaths": [str(pathlib.Path(item).expanduser()) for item in audio_paths],
        "stem": stem or "",
        "includeChords": bool(include_chords),
        "sampleRate": 24000,
    }
    if range_seconds:
        payload["rangeSeconds"] = [round(range_seconds[0], 3), round(range_seconds[1], 3)]
    url = service["url"].rstrip("/") + TRANSCRIBE_PATH
    try:
        status, body = _request(url, payload, timeout=timeout)
    except EngineError as error:
        raise EngineError(
            f"{error}\n"
            f"  The service was alive at /health but did not accept the job. Re-run with "
            f"`--engine model` to use the local model instead."
        ) from error

    if status != 200:
        detail = body[:400].decode("utf-8", "replace")
        raise EngineError(f"{url} returned HTTP {status}: {detail}")

    try:
        data = json.loads(body)
    except (json.JSONDecodeError, UnicodeDecodeError) as error:
        raise EngineError(f"{url} returned something that is not JSON: {body[:200]!r}") from error

    result = data.get("result") if isinstance(data.get("result"), dict) else data
    if "document" in result:
        return dict(result, _service=service["url"])
    if not isinstance(result.get("events"), list):
        raise EngineError(
            f"{url} returned neither `events` nor `document`; the service is not speaking the "
            f"contract in scripts/score/README.md."
        )
    result = dict(result)
    if result.get("durationSeconds") and not result.get("duration_seconds"):
        result["duration_seconds"] = result["durationSeconds"]
    if range_seconds and result.get("duration_seconds"):
        span = float(range_seconds[1]) - float(range_seconds[0])
        if float(result["duration_seconds"]) > span * 1.5 + 5.0:
            print(
                f"[ss2] warning: asked {service['url']} for {span:.0f}s but it returned "
                f"{float(result['duration_seconds']):.0f}s — it may ignore `rangeSeconds`. "
                f"The score covers the whole take.",
                file=sys.stderr, flush=True,
            )
    result.setdefault("_decode_seconds", float(result.get("decodeSeconds") or 0.0))
    result["_service"] = service["url"]
    return result


# ------------------------------------------------------------------- decision


def _missing_note(found: dict[str, Any]) -> str:
    """One sentence about what half is missing, or "" when nothing is there at all."""
    head = (found.get("chosen") or {}).get("head")
    backbone = (found.get("chosen") or {}).get("backbone")
    if head and not backbone:
        return (f"the decoder head is already at {head['path']}, so only the encoder "
                f"(~1.1 GB) would be fetched")
    if backbone and not head:
        return (f"the encoder is already at {backbone['path']}, so only the decoder head "
                f"would be fetched")
    return ""


def resolve(*, engine: str = "auto", service_url: str | None = None,
            models_dir: str | None = None,
            head_path: str | None = None, backbone_path: str | None = None,
            probe_timeout: float = DEFAULT_PROBE_TIMEOUT) -> dict[str, Any]:
    """Pick service → local model → download, unless `engine` says otherwise."""
    mode = (engine or "auto").strip().lower()
    if mode not in {"auto", "service", "model", "download"}:
        raise EngineError(f"unknown --engine {engine!r}; use auto, service, model or download")

    found = ss2_models.find_models(models_dir, head_path=head_path,
                                   backbone_path=backbone_path)
    discovered = {"service": None, "probed": []}
    if mode in {"auto", "service"}:
        discovered = discover_services(service_url, timeout=probe_timeout)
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
            # An explicit URL is the user's assertion that something is there. A recogniser
            # without `/health` is still usable — but only if the port is actually listening;
            # a closed port is an empty promise, not an unverified service.
            return {
                "choice": "service",
                "service": {"url": service_url.rstrip("/"), "name": "unverified service",
                            "health": None, "capabilities": [], "source": "--service-url",
                            "unverified": True},
                "models": found,
                "reason": f"--service-url {service_url} did not answer /health; using it anyway "
                          f"because it was named explicitly",
                "probed": discovered["probed"],
            }
        raise EngineError(
            f"--engine service was requested but nothing answered. Probed: {probed}.\n"
            f"  Start the recogniser, or pass --service-url <url>."
        )

    if found["complete"]:
        head = found["chosen"]["head"]
        backbone = found["chosen"]["backbone"]
        return {
            "choice": "local-model",
            "service": None,
            "models": found,
            "reason": f"model already on disk — head {head['path']} ({head['source']}), "
                      f"encoder {backbone['path']} ({backbone['source']}); nothing to download",
            "probed": discovered["probed"],
        }

    if mode == "model":
        missing = [repo for repo, entry in (
            (ss2_models.HEAD_REPO, found["chosen"]["head"]),
            (ss2_models.BACKBONE_REPO, found["chosen"]["backbone"]),
        ) if not entry]
        note = _missing_note(found)
        raise EngineError(
            f"--engine model was requested but the model is incomplete: missing "
            f"{', '.join(missing)}" + (f" — {note}" if note else "") + ".\n"
            f"  Run ss2_models.py --detect to see what was scanned, or drop --engine."
        )

    note = _missing_note(found)
    return {
        "choice": "download",
        "service": None,
        "models": found,
        "reason": ("no recogniser answered and " + note) if note else
                  "no recogniser answered and no model was found on this machine",
        "probed": discovered["probed"],
    }


def describe(resolution: dict[str, Any]) -> str:
    """One line for the transcript: which branch ran, and why."""
    choice = resolution["choice"]
    if choice == "service":
        service = resolution["service"]
        if service.get("unverified"):
            return (f"[ss2] engine: service {service['url']} — named explicitly, no /health; "
                    f"posting anyway")
        return f"[ss2] engine: service {service['url']} — already running, nothing to load"
    if choice == "local-model":
        head = resolution["models"]["chosen"]["head"]
        return f"[ss2] engine: local model {head['path']} — reused, nothing downloaded"
    return f"[ss2] engine: download — {resolution['reason']}"


def summary(resolution: dict[str, Any]) -> dict[str, Any]:
    """The subset worth putting in the script's JSON output."""
    chosen = (resolution.get("models") or {}).get("chosen") or {}
    return {
        "engine": resolution["choice"],
        "reason": resolution["reason"],
        "service": (resolution.get("service") or {}).get("url"),
        "headPath": (chosen.get("head") or {}).get("path"),
        "backbonePath": (chosen.get("backbone") or {}).get("path"),
        # True means this branch would fetch weights; `--discover` reports it and stops, so a
        # caller can warn about 1.4 GB before committing to it.
        "requiresDownload": resolution["choice"] == "download",
    }

def main(argv: Sequence[str] | None = None) -> int:
    import argparse

    parser = argparse.ArgumentParser(
        description="Report which recogniser would run, without running it.")
    parser.add_argument("--engine", default="auto", choices=("auto", "service", "model", "download"))
    parser.add_argument("--service-url", default=None)
    parser.add_argument("--models", default=str(ss2_models.default_models_dir()))
    parser.add_argument("--head-path", default=None)
    parser.add_argument("--backbone-path", default=None)
    parser.add_argument("--probe-timeout", type=float, default=DEFAULT_PROBE_TIMEOUT)
    args = parser.parse_args(argv)

    try:
        resolution = resolve(engine=args.engine, service_url=args.service_url,
                             models_dir=args.models, head_path=args.head_path,
                             backbone_path=args.backbone_path,
                             probe_timeout=args.probe_timeout)
    except EngineError as error:
        print(f"x {error}", file=sys.stderr)
        return 1

    print(json.dumps({
        "choice": resolution["choice"],
        "reason": resolution["reason"],
        "service": resolution.get("service"),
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


if __name__ == "__main__":
    sys.exit(main())
