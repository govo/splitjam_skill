#!/usr/bin/env python3
"""
preflight.py — will this skill work on *this* machine, right now?

Written for the case the README cannot cover: someone else installed the skill and
something is missing. Three things can be absent and each has a different fix, so
guessing wastes the user's time. This prints all of them in one screen.

    ./scripts/preflight.py           # human-readable, exit 0 / 1
    ./scripts/preflight.py --json    # same facts, machine-readable

Checks, in order:

  1. skill files      the two optional chains exist (score/, lyrics/, scores.md)
  2. python           the version the optional chains need
  3. app + token      GET /health, and whether a token is stored
  4. score link       torch / transformers importable, model weights on disk
  5. lyrics link      faster-whisper or openai-whisper importable, weights on disk

Nothing here imports torch or downloads anything: a preflight that takes 30 s and a
gigabyte is not a preflight. Only `importlib.metadata` and file listings are used.

Exit codes: 0 the tool layer is ready · 1 the app or the token is not · 2 usage.
Optional chains being off never fails the run — they are optional by design.
"""

from __future__ import annotations

import argparse
import importlib.metadata
import importlib.util
import json
import pathlib
import platform
import sys

HERE = pathlib.Path(__file__).resolve().parent
SKILL_ROOT = HERE.parent
sys.path.insert(0, str(HERE))

MIN_PY_MCP = (3, 9)
MIN_PY_SCORE = (3, 11)


# ------------------------------------------------------------------ helpers


def _pkg(name: str) -> dict:
    """Importable, plus its installed version. Never imports the package itself."""
    try:
        spec = importlib.util.find_spec(name)
    except (ImportError, ValueError):
        spec = None
    if spec is None:
        return {"present": False, "version": None}
    version = None
    for dist in (name, name.replace("_", "-")):
        try:
            version = importlib.metadata.version(dist)
            break
        except importlib.metadata.PackageNotFoundError:
            continue
    return {"present": True, "version": version}


def _human(size: float | int | None) -> str:
    if not size:
        return "-"
    value = float(size)
    for unit in ("B", "KB", "MB", "GB"):
        if value < 1024 or unit == "GB":
            return f"{value:.0f} {unit}" if unit in {"B", "KB"} else f"{value:.1f} {unit}"
        value /= 1024
    return f"{value:.1f} GB"


def _load(module_dir: pathlib.Path, module: str):
    """Import a sibling chain module by path; None when the file is not in this install."""
    path = module_dir / f"{module}.py"
    if not path.is_file():
        return None
    sys.path.insert(0, str(module_dir))
    try:
        return __import__(module)
    except Exception:  # noqa: BLE001 - a broken optional chain is a finding, not a crash
        return None


# ------------------------------------------------------------------ checks


def check_files() -> dict:
    wanted = {
        "scripts/mcp.py": HERE / "mcp.py",
        "references/scores.md": SKILL_ROOT / "references" / "scores.md",
        "score chain": HERE / "score" / "ss2_transcribe.py",
        "lyrics chain": HERE / "lyrics" / "lyrics_transcribe.py",
    }
    present = {name: path.is_file() for name, path in wanted.items()}
    missing = [name for name, ok in present.items() if not ok]
    return {"ok": not missing, "missing": missing, "root": str(SKILL_ROOT)}


def check_python() -> dict:
    version = sys.version_info
    ok = tuple(version[:2]) >= MIN_PY_MCP
    score_ok = tuple(version[:2]) >= MIN_PY_SCORE
    return {
        "version": platform.python_version(),
        "executable": sys.executable,
        "ok": ok,
        "scoreChainOk": score_ok,
        "needs": f"{'.'.join(map(str, MIN_PY_MCP))}+ for the tool client, "
                 f"{'.'.join(map(str, MIN_PY_SCORE))} for torch",
    }


def check_app(url: str | None, token: str | None) -> dict:
    try:
        import mcp
    except Exception as error:  # noqa: BLE001
        return {"ok": False, "reason": f"scripts/mcp.py could not be imported ({error})"}

    health_url = (url or mcp.DEFAULT_HEALTH)
    if health_url.endswith("/mcp"):
        health_url = health_url[: -len("/mcp")] + "/health"
    result: dict = {"url": health_url, "token": "present" if token else "missing"}
    try:
        status, _headers, payload = mcp.http(health_url, None, None, timeout=4.0)
    except mcp.Failure as error:
        result.update({"ok": False, "reason": error.message, "fix": error.hint})
        return result

    body = {}
    try:
        body = json.loads(payload.decode("utf-8", "replace") or "{}")
    except json.JSONDecodeError:
        body = {}
    result.update({
        "ok": status == 200,
        "status": status,
        "schema": body.get("schemaVersion"),
        "protocol": body.get("protocolVersion"),
        "permission": body.get("permission"),
        "tools": body.get("toolCount"),
    })
    if status != 200:
        result["reason"] = f"/health answered HTTP {status}"
    elif result["token"] == "missing":
        result["fix"] = ("store the token from Settings \u2192 MCP Server: "
                         "printf %s '<token>' > ~/.config/splitjam/token && chmod 600 it")
    return result


def check_score() -> dict:
    packages = {name: _pkg(name) for name in ("torch", "transformers", "huggingface_hub",
                                              "soundfile")}
    runtime = packages["torch"]["present"] and packages["transformers"]["present"]
    module = _load(HERE / "score", "ss2_models")
    models: dict = {"available": False, "onDisk": False}
    if module is not None:
        try:
            found = module.find_models()
            heads = found.get("heads") or []
            backbones = found.get("backbones") or []
            models = {
                "available": bool(found.get("complete")),
                "onDisk": bool(heads or backbones),
                "partial": bool(heads) != bool(backbones),
                "head": (found.get("chosen", {}).get("head") or {}).get("path"),
                "backbone": (found.get("chosen", {}).get("backbone") or {}).get("path"),
                "licenseAccepted": found.get("licenseAccepted"),
                "modelsDir": found.get("modelsDir"),
                "scanned": found.get("scanned"),
            }
        except Exception as error:  # noqa: BLE001
            models = {"available": False, "onDisk": False, "reason": str(error)}

    if runtime and models.get("available"):
        state, fix = "ready", None
    elif runtime:
        state, fix = "off", ("no weights yet: run `./scripts/score/ss2_models.py "
                             "--accept-license` (CC-BY-NC-4.0, ~1.7 GB)")
    elif models.get("onDisk"):
        missing = [name for name in ("torch", "transformers") if not packages[name]["present"]]
        note = " (partial: only one half of the pair is here)" if models.get("partial") else ""
        state, fix = "off", (f"weights already on disk{note} — do not download again, just "
                             f"`pip install -r scripts/score/requirements.txt` "
                             f"(missing: {', '.join(missing)})")
    else:
        missing = [name for name in ("torch", "transformers") if not packages[name]["present"]]
        state, fix = "off", (f"pip install -r scripts/score/requirements.txt "
                             f"(missing: {', '.join(missing)}); the weights follow on first run")
    return {"state": state, "runtime": runtime, "packages": packages,
            "models": models, "fix": fix}


def check_lyrics() -> dict:
    packages = {name: _pkg(name) for name in ("faster_whisper", "whisper")}
    runtime = packages["faster_whisper"]["present"] or packages["whisper"]["present"]
    module = _load(HERE / "lyrics", "lyrics_models")
    models: dict = {"available": False, "onDisk": False, "found": 0}
    if module is not None:
        try:
            found = module.find_models()
            entries = found.get("available", [])
            ready = [item for item in entries if item.get("backendReady")]
            chosen = (ready or entries or [{}])[0]
            models = {
                "available": bool(ready),
                "onDisk": bool(entries),
                "chosen": chosen.get("path"),
                "format": chosen.get("format"),
                "size": chosen.get("size"),
                "found": len(entries),
                "sizes": sorted({item.get("size") for item in entries if item.get("size")}),
                "modelsDir": str(getattr(module, "default_models_dir", lambda: "")()),
            }
        except Exception as error:  # noqa: BLE001
            models = {"available": False, "onDisk": False, "found": 0, "reason": str(error)}

    # A `.pt` counts as weights too: openai-whisper loads it directly, no second download.
    weights = models.get("onDisk") or bool(models.get("found"))
    if runtime and weights:
        state, fix = "ready", None
    elif runtime:
        state, fix = "off", ("no weights yet: `./scripts/lyrics/lyrics_transcribe.py "
                             "--audio <file> --engine download` (~1.5 GB for medium; "
                             "or `--model-size small`)")
    elif weights:
        package = ("faster-whisper" if models.get("format") != "openai-whisper"
                   else "openai-whisper")
        state, fix = "off", (f"weights already on disk ({models.get('size') or 'unknown size'}) "
                             f"— do not download again, just `pip install {package}` "
                             f"(or {('openai-whisper' if package == 'faster-whisper' else 'faster-whisper')} "
                             f"to read the same files)")
    else:
        state, fix = "off", ("pip install faster-whisper soundfile "
                             "(or openai-whisper to reuse a .pt you already have)")
    return {"state": state, "runtime": runtime, "packages": packages,
            "models": models, "fix": fix}


# ------------------------------------------------------------------ render


def collect(url: str | None = None, token: str | None = None) -> dict:
    return {
        "files": check_files(),
        "python": check_python(),
        "app": check_app(url, token),
        "score": check_score(),
        "lyrics": check_lyrics(),
    }


def verdict(report: dict) -> tuple[str, int]:
    if not report["files"]["ok"]:
        return (f"this install is incomplete ({', '.join(report['files']['missing'])}) — "
                f"it cannot run the chains it documents", 1)
    if not report["app"]["ok"]:
        return ("the app side is not reachable — the tool layer cannot work until it is", 1)
    if report["app"].get("token") == "missing":
        return ("the app answers but no token is stored — every call will be 401", 1)
    off = [name for name in ("score", "lyrics") if report[name]["state"] != "ready"]
    if not off:
        return ("everything this skill documents is ready on this machine", 0)
    return (f"tools ready; optional chains off: {', '.join(off)} — "
            f"each line above names its own fix", 0)


def render(report: dict) -> None:
    files = report["files"]
    mark = "ok  " if files["ok"] else "FAIL"
    print(f"skill files   {mark} {files['root']}")
    for name in files["missing"]:
        print(f"              missing: {name}")

    py = report["python"]
    print(f"python        {'ok  ' if py['ok'] else 'FAIL'} {py['version']}  ({py['executable']})")
    if not py["scoreChainOk"]:
        print(f"              the score chain wants {'.'.join(map(str, MIN_PY_SCORE))}+")

    app = report["app"]
    if app.get("ok"):
        print(f"app server    ok   {app['url']}  schema {app.get('schema')}  "
              f"{app.get('tools')} tools  permission {app.get('permission')}")
    else:
        print(f"app server    FAIL {app['url']}  {app.get('reason', '')}")
        if app.get("fix"):
            print(f"              fix: {app['fix']}")
    print(f"token         {'ok  ' if app.get('token') == 'present' else 'MISS'} "
          f"{'~/.config/splitjam/token or $SPLITJAM_TOKEN' if app.get('token') == 'present' else 'not found'}")

    for label, key in (("score link", "score"), ("lyrics link", "lyrics")):
        block = report[key]
        state = {"ready": "ok  ", "off": "off "}.get(block["state"], "?   ")
        models = block["models"]
        if models.get("available"):
            weights = "in place"
        elif models.get("onDisk"):
            weights = "on disk"
        elif models.get("found"):
            weights = "on disk"
        else:
            weights = "none"
        print(f"{label}    {state} runtime {'yes' if block['runtime'] else 'no '} · "
              f"weights {weights}")
        if block["state"] != "ready":
            print(f"              fix: {block['fix']}")

    line, code = verdict(report)
    print(f"verdict       {line}")
    if code:
        sys.exit(code)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Check whether this skill can work on this machine. Reads only; "
                    "downloads nothing.")
    parser.add_argument("--json", action="store_true", help="the same facts, machine-readable")
    parser.add_argument("--url", default=None, help="MCP endpoint (default 127.0.0.1:48321)")
    parser.add_argument("--token", default=None, help="token; default $SPLITJAM_TOKEN or "
                                                      "~/.config/splitjam/token")
    args = parser.parse_args()

    token = args.token
    if token is None:
        try:
            import mcp
            token = mcp.find_token(None)
        except Exception:  # noqa: BLE001
            token = None

    report = collect(args.url, token)
    if args.json:
        line, code = verdict(report)
        report["verdict"] = line
        print(json.dumps(report, indent=2, ensure_ascii=False))
        return code
    render(report)
    return 0


if __name__ == "__main__":
    sys.exit(main())
