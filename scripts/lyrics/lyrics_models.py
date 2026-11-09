#!/usr/bin/env python3
"""Which speech model is already on this machine, and what would a download cost?

The rule is the same one the score chain follows: **look before you download**.

  1. an explicit `--model-path` wins, always;
  2. a model already in the skill's cache, in `~/.cache/whisper`, or in any Hugging Face
     hub cache is used where it lies — nothing is fetched;
  3. only when nothing usable exists is the requested size downloaded.

Two formats are understood, because users end up with one or the other:

| On disk | Format | Runtime |
| --- | --- | --- |
| `*.pt` (`~/.cache/whisper/medium.pt`) | OpenAI Whisper checkpoint | `openai-whisper` (torch) |
| a directory with `config.json` + `model.bin` | CTranslate2 snapshot | `faster-whisper` |

They are **not** interchangeable: a `.pt` cannot be loaded by faster-whisper and a CTranslate2
directory cannot be loaded by openai-whisper. So a model only counts as "reusable" when the
runtime that reads it is installed too; when it is not, the report says which `pip install`
unlocks it and still refuses to download a second copy in the other format.

A directory counts only with both a config **and** a weight file. `models--Systran--…/refs/main`
without `snapshots/` is an interrupted download, and calling it "already here" is how a reuse
path turns into a crash halfway through loading.

Whisper weights are MIT-licensed, so there is no licence gate here (unlike the score models).
The first download is ~75 MB (tiny) to ~3.1 GB (large-v3); `--list` prints the table.

    python3 lyrics_models.py --detect                 # what is here; download nothing
    python3 lyrics_models.py --verify                 # complete and loadable?
    python3 lyrics_models.py --list                   # what a download would cost
    python3 lyrics_models.py                          # fetch only if nothing usable exists
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import pathlib
import sys
import time
import urllib.request
from typing import Any, Sequence

MANIFEST_NAME = "lyrics_models.json"
MANIFEST_SCHEMA = 1
DEFAULT_SIZE = "medium"

#: Requests are served by one of these; the model format decides which.
BACKEND_MODULES = {"faster-whisper": "faster_whisper", "openai-whisper": "whisper"}

#: `faster` is the Hugging Face repo, `pt` the OpenAI checkpoint name. `approx` is the
#: download size, not the resident memory.
SIZES: dict[str, dict[str, str]] = {
    "tiny": {"faster": "Systran/faster-whisper-tiny", "pt": "tiny", "approx": "75 MB"},
    "base": {"faster": "Systran/faster-whisper-base", "pt": "base", "approx": "145 MB"},
    "small": {"faster": "Systran/faster-whisper-small", "pt": "small", "approx": "484 MB"},
    "medium": {"faster": "Systran/faster-whisper-medium", "pt": "medium", "approx": "1.5 GB"},
    "large-v3": {"faster": "Systran/faster-whisper-large-v3", "pt": "large-v3",
                 "approx": "3.1 GB"},
    "large-v3-turbo": {"faster": "Systran/faster-whisper-large-v3-turbo",
                       "pt": "large-v3-turbo", "approx": "1.6 GB"},
}

#: A snapshot is only usable with a config *and* a weight file.
WEIGHT_FILES = {"model.bin", "model.safetensors"}


class ModelError(RuntimeError):
    """No usable model, and the requested branch refuses to go further."""


def default_models_dir() -> pathlib.Path:
    return pathlib.Path.home() / ".cache" / "splitjam" / "models" / "lyrics"


def cache_root(models_dir: str | pathlib.Path) -> pathlib.Path:
    return pathlib.Path(models_dir).expanduser() / "hf"


def pt_root(models_dir: str | pathlib.Path) -> pathlib.Path:
    return pathlib.Path(models_dir).expanduser() / "pt"


def manifest_path(models_dir: str | pathlib.Path) -> pathlib.Path:
    return pathlib.Path(models_dir).expanduser() / MANIFEST_NAME


def read_manifest(models_dir: str | pathlib.Path) -> dict[str, Any]:
    path = manifest_path(models_dir)
    if not path.is_file():
        return {"schema": MANIFEST_SCHEMA, "repos": {}}
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {"schema": MANIFEST_SCHEMA, "repos": {}}
    return payload if isinstance(payload, dict) else {"schema": MANIFEST_SCHEMA, "repos": {}}


def write_manifest(models_dir: str | pathlib.Path, payload: dict[str, Any]) -> pathlib.Path:
    path = manifest_path(models_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return path


# ------------------------------------------------------------------ discovery


def backend_ready(fmt: str) -> bool:
    """Is the runtime that reads this format importable right now?"""
    module = BACKEND_MODULES.get(fmt)
    if not module:
        return False
    try:
        return importlib.util.find_spec(module) is not None
    except (ImportError, ValueError):
        return False


def available_backends() -> list[str]:
    return [name for name in BACKEND_MODULES if backend_ready(name)]


def _size_from_name(name: str) -> str | None:
    """Longest match first: `large-v3-turbo` also contains `large-v3`."""
    lowered = name.lower()
    for size in sorted(SIZES, key=len, reverse=True):
        if size in lowered:
            return size
    return None


def _size_of(path: pathlib.Path) -> str | None:
    """HF snapshots are named after a commit, so look at the repo directory above them."""
    for candidate in (path.name, path.parent.name, path.parent.parent.name):
        size = _size_from_name(candidate)
        if size:
            return size
    return None


def _weight_of(directory: pathlib.Path) -> pathlib.Path | None:
    try:
        for item in directory.iterdir():
            if item.is_file() and item.name in WEIGHT_FILES:
                return item
    except OSError:
        return None
    return None


def classify(path: str | pathlib.Path) -> dict[str, Any] | None:
    """Decide what a path actually is by reading it, not by trusting its name."""
    item = pathlib.Path(path).expanduser()
    if item.is_file() and item.suffix.lower() == ".pt":
        size = _size_from_name(item.stem)
        return {
            "path": str(item),
            "format": "openai-whisper",
            "size": size,
            "backendReady": backend_ready("openai-whisper"),
        }
    if item.is_dir():
        weight = _weight_of(item)
        if weight is None or not (item / "config.json").is_file():
            return None
        # A custom directory is fine: faster-whisper only needs those two files, and the size
        # in the name is a hint for `--discover`, not a requirement.
        return {
            "path": str(item),
            "format": "faster-whisper",
            "size": _size_of(item),
            "weights": weight.name,
            "backendReady": backend_ready("faster-whisper"),
        }
    return None


def hub_caches() -> list[pathlib.Path]:
    """Every Hugging Face cache that could already hold a snapshot."""
    candidates: list[pathlib.Path] = []
    if os.environ.get("HF_HUB_CACHE"):
        candidates.append(pathlib.Path(os.environ["HF_HUB_CACHE"]).expanduser())
    if os.environ.get("HF_HOME"):
        candidates.append(pathlib.Path(os.environ["HF_HOME"]).expanduser() / "hub")
    if os.environ.get("TRANSFORMERS_CACHE"):
        candidates.append(pathlib.Path(os.environ["TRANSFORMERS_CACHE"]).expanduser())
    candidates.append(pathlib.Path.home() / ".cache" / "huggingface" / "hub")
    return _dedupe(candidates)


def whisper_caches() -> list[pathlib.Path]:
    """Where openai-whisper keeps its `.pt` files."""
    candidates: list[pathlib.Path] = []
    if os.environ.get("XDG_CACHE_HOME"):
        candidates.append(pathlib.Path(os.environ["XDG_CACHE_HOME"]).expanduser() / "whisper")
    candidates.append(pathlib.Path.home() / ".cache" / "whisper")
    return _dedupe(candidates)


def _dedupe(items: Sequence[pathlib.Path]) -> list[pathlib.Path]:
    seen: set[str] = set()
    out: list[pathlib.Path] = []
    for item in items:
        key = str(item)
        if key not in seen and item.is_dir():
            seen.add(key)
            out.append(item)
    return out


def _hub_snapshots(cache: pathlib.Path, repo: str) -> list[pathlib.Path]:
    base = cache / ("models--" + repo.replace("/", "--")) / "snapshots"
    if not base.is_dir():
        return []
    try:
        items = [item for item in base.iterdir() if item.is_dir()]
    except OSError:
        return []
    return sorted(items, key=lambda item: item.stat().st_mtime, reverse=True)


def _pt_files(directory: pathlib.Path) -> list[pathlib.Path]:
    if not directory.is_dir():
        return []
    try:
        return sorted(item for item in directory.glob("*.pt") if item.is_file())
    except OSError:
        return []


def find_models(
    models_dir: str | pathlib.Path | None = None,
    *,
    model_path: str | pathlib.Path | None = None,
    size: str = DEFAULT_SIZE,
    extra_roots: Sequence[str | pathlib.Path] = (),
) -> dict[str, Any]:
    """Read-only scan. No network, no writes.

    `chosen` is the entry that would actually load: exact size (or an explicit path) whose
    runtime is installed, then exact size whatever its runtime, then nothing. Another size
    sitting on disk is reported under `available` so `--discover` can mention it, but it is
    not silently substituted for the one the caller asked for.
    """
    models = pathlib.Path(models_dir).expanduser() if models_dir else default_models_dir()
    entries: list[dict[str, Any]] = []
    scanned: list[str] = []

    def add(path: str | pathlib.Path, source: str) -> None:
        entry = classify(path)
        if entry is None:
            return
        resolved = os.path.realpath(entry["path"])
        if any(os.path.realpath(item["path"]) == resolved for item in entries):
            return
        entry["source"] = source
        entry["sizeBytes"] = _size_bytes(entry["path"])
        entries.append(entry)

    explicit = classify(model_path) if model_path else None
    if explicit:
        explicit["source"] = "explicit --model-path"
        explicit["sizeBytes"] = _size_bytes(explicit["path"])
        entries.append(explicit)
    elif model_path:
        raise ModelError(f"--model-path {model_path} is not a Whisper model: expected a .pt "
                         f"file, or a directory holding config.json + model.bin")

    manifest = read_manifest(models)
    for repo, entry in (manifest.get("repos") or {}).items():
        if entry.get("path"):
            add(entry["path"], f"skill manifest ({repo})")

    roots: list[pathlib.Path] = [models]
    for name in ("SPLITJAM_WHISPER_MODELS", "SPLITJAM_ASR_MODELS", "WHISPER_MODELS"):
        value = os.environ.get(name)
        if value:
            roots.append(pathlib.Path(value).expanduser())
    roots.extend(pathlib.Path(item).expanduser() for item in extra_roots)

    # The skill's own cache is reported even before it exists: "scanned" should answer
    # "where did you look", not "which of those happened to exist".
    scanned.append(str(models))
    for root in _dedupe(roots):
        if str(root) not in scanned:
            scanned.append(str(root))
        for size_name, spec in SIZES.items():
            for candidate in (root / spec["faster"].split("/")[-1], root / spec["faster"]):
                if candidate.is_dir():
                    add(candidate, f"directory {candidate}")
            for snapshot in (_hub_snapshots(root, spec["faster"])
                             + _hub_snapshots(root / "hf", spec["faster"])):
                add(snapshot, f"cache {cache_root(root)}")
        for item in _pt_files(root) + _pt_files(root / "pt"):
            add(item, f"directory {item.parent}")

    for cache in whisper_caches():
        if str(cache) in scanned:
            continue
        scanned.append(str(cache))
        for item in _pt_files(cache):
            add(item, f"openai-whisper cache {cache}")

    for cache in hub_caches():
        if str(cache) in scanned:
            continue
        scanned.append(str(cache))
        for spec in SIZES.values():
            for snapshot in _hub_snapshots(cache, spec["faster"]):
                add(snapshot, f"hf cache {cache}")

    matching = [item for item in entries if item["size"] == size or item.get("source") ==
                "explicit --model-path"]
    chosen = (
        next((item for item in matching if item["backendReady"]), None)
        or (matching[0] if matching else None)
    )
    return {
        "modelsDir": str(models),
        "requestedSize": size,
        "available": entries,
        "chosen": chosen,
        "complete": chosen is not None,
        "backends": available_backends(),
        "scanned": scanned,
        "manifest": str(manifest_path(models)),
    }


def _size_bytes(path: str | pathlib.Path) -> int:
    item = pathlib.Path(path)
    try:
        if item.is_file():
            return item.stat().st_size
        return sum(entry.stat().st_size for entry in item.rglob("*") if entry.is_file())
    except OSError:
        return 0


def _human(size: int) -> str:
    value = float(size)
    for unit in ("B", "KB", "MB", "GB"):
        if value < 1024 or unit == "GB":
            return f"{value:.1f} {unit}"
        value /= 1024
    return f"{value:.1f} GB"


# ------------------------------------------------------------------- download


def _require_hub():
    try:
        from huggingface_hub import snapshot_download
    except ImportError as error:
        raise ModelError(
            "huggingface_hub is not installed; it is what fetches a faster-whisper model.\n"
            "  pip install -r scripts/lyrics/requirements.txt"
        ) from error
    return snapshot_download


def _install_hint(fmt: str) -> str:
    package = "faster-whisper" if fmt == "faster-whisper" else "openai-whisper"
    return (f"the model at this path needs `{package}`; it is not installed.\n"
            f"  pip install {package}   # no re-download: the weights are already here")


def _download_faster(repo: str, models_dir: pathlib.Path, *, download: bool,
                     retries: int = 3) -> dict[str, Any]:
    snapshot_download = _require_hub()
    cache = cache_root(models_dir)
    cache.mkdir(parents=True, exist_ok=True)
    last: Exception | None = None
    for attempt in range(1, retries + 1):
        try:
            path = snapshot_download(
                repo_id=repo,
                cache_dir=str(cache),
                local_files_only=not download,
                max_workers=4,
                allow_patterns=["*.json", "*.bin", "*.txt", "*.safetensors"],
            )
        except Exception as error:  # huggingface_hub raises a wide family
            last = error
            if not download or attempt == retries:
                break
            wait = 2 ** attempt
            print(f"[lyrics] {repo}: attempt {attempt}/{retries} failed ({error}); "
                  f"retrying in {wait}s", file=sys.stderr, flush=True)
            time.sleep(wait)
        else:
            snapshot = pathlib.Path(path)
            return {
                "repo": repo,
                "path": str(snapshot),
                "revision": snapshot.name,
                "format": "faster-whisper",
                "size": _size_from_name(repo),
                "files": sorted(item.name for item in snapshot.iterdir() if item.is_file()),
            }
    raise ModelError(
        f"cannot fetch {repo}: {last}\n"
        f"  Check the network, or set HF_ENDPOINT to a mirror (e.g. https://hf-mirror.com)."
    )


def _download_pt(size: str, models_dir: pathlib.Path, *, download: bool) -> dict[str, Any]:
    """Fetch the OpenAI checkpoint without loading it into memory."""
    try:
        import whisper  # noqa: F401  (module is the source of the URL and hash)
    except ImportError as error:
        raise ModelError(_install_hint("openai-whisper")) from error

    target = pt_root(models_dir) / f"{size}.pt"
    if target.is_file() and target.stat().st_size > 1_000_000:
        return {"repo": f"whisper/{size}.pt", "path": str(target), "format": "openai-whisper",
                "size": size, "files": [target.name], "reused": True}

    url = getattr(whisper, "_MODELS", {}).get(size)
    if not url:
        raise ModelError(f"this openai-whisper version has no checkpoint named {size!r}")
    if not download:
        raise ModelError(
            f"{size}.pt is not on this machine and --no-download was given.\n"
            f"  It would be fetched from {url}"
        )

    target.parent.mkdir(parents=True, exist_ok=True)
    partial = target.with_suffix(".pt.part")
    print(f"[lyrics] downloading {url} -> {target}", file=sys.stderr, flush=True)
    request = urllib.request.Request(url, headers={"User-Agent": "splitjam-skill/1.0"})
    with urllib.request.urlopen(request, timeout=60) as response, partial.open("wb") as handle:
        total = int(response.headers.get("Content-Length") or 0)
        done = 0
        last_report = 0
        while True:
            block = response.read(1 << 20)
            if not block:
                break
            handle.write(block)
            done += len(block)
            if total and (done - last_report) > (64 << 20):
                last_report = done
                print(f"[lyrics]   {done * 100 // total}%  ({_human(done)} / {_human(total)})",
                      file=sys.stderr, flush=True)
    partial.replace(target)
    print(f"[lyrics] saved {target} ({_human(target.stat().st_size)})", file=sys.stderr, flush=True)
    return {"repo": f"whisper/{size}.pt", "path": str(target), "format": "openai-whisper",
            "size": size, "files": [target.name]}


def ensure(
    models_dir: str | pathlib.Path | None = None,
    *,
    size: str = DEFAULT_SIZE,
    download: bool = True,
    model_path: str | pathlib.Path | None = None,
    backend: str | None = None,
    reuse: bool = True,
    quiet: bool = False,
) -> dict[str, Any]:
    """Make one loadable model available, reusing whatever is already on disk.

    `reuse=True` is the default and the whole point: a `.pt` in `~/.cache/whisper`, a
    CTranslate2 snapshot in any HF cache, or a path the user named is used in place. Only a
    missing model is fetched, and only in the format whose runtime is installed.
    """
    models = pathlib.Path(models_dir).expanduser() if models_dir else default_models_dir()
    models.mkdir(parents=True, exist_ok=True)
    if size not in SIZES and not model_path:
        raise ModelError(f"unknown model size {size!r}; choose one of {', '.join(SIZES)}")

    found = find_models(models, model_path=model_path, size=size) if reuse else None
    chosen = (found or {}).get("chosen")

    if chosen:
        if not chosen["backendReady"]:
            raise ModelError(_install_hint(chosen["format"]))
        if not quiet:
            print(f"[lyrics] model reused {chosen['path']}  ({chosen['format']}, "
                  f"{_human(chosen['sizeBytes'])}) — nothing downloaded",
                  file=sys.stderr, flush=True)
        entry = dict(chosen, reused=True)
    else:
        fmt = backend or ("faster-whisper" if backend_ready("faster-whisper") else
                          "openai-whisper" if backend_ready("openai-whisper") else None)
        if fmt is None:
            raise ModelError(
                "no Whisper runtime is installed, so downloading a model would be wasted "
                "space.\n  pip install -r scripts/lyrics/requirements.txt\n"
                "  (faster-whisper is the recommended runtime; openai-whisper also works)"
            )
        if fmt not in BACKEND_MODULES:
            raise ModelError(f"unknown backend {fmt!r}; use faster-whisper or openai-whisper")

        if fmt == "faster-whisper":
            entry = _download_faster(SIZES[size]["faster"], models, download=download)
        else:
            entry = _download_pt(size, models, download=download)
        if not quiet:
            print(f"[lyrics] model {entry['path']}  ({_human(_size_bytes(entry['path']))})",
                  file=sys.stderr, flush=True)

    manifest = read_manifest(models)
    repos = dict(manifest.get("repos") or {})
    repos[entry["repo"]] = {
        "path": entry["path"],
        "format": entry["format"],
        "size": entry.get("size") or size,
        "revision": entry.get("revision"),
        "updatedAt": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
    }
    write_manifest(models, {"schema": MANIFEST_SCHEMA, "updatedAt": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
                            "repos": repos})
    return {
        "path": entry["path"],
        "format": entry["format"],
        "size": entry.get("size") or size,
        "backendReady": backend_ready(entry["format"]),
        "reused": bool(entry.get("reused")),
        "sizeBytes": _size_bytes(entry["path"]),
    }


def verify(
    models_dir: str | pathlib.Path | None = None,
    *,
    size: str = DEFAULT_SIZE,
    model_path: str | pathlib.Path | None = None,
) -> dict[str, Any]:
    models = pathlib.Path(models_dir).expanduser() if models_dir else default_models_dir()
    found = find_models(models, model_path=model_path, size=size)
    chosen = found["chosen"]
    return {
        "modelsDir": str(models),
        "requestedSize": size,
        "available": found["available"],
        "chosen": chosen,
        "complete": found["complete"],
        "backends": found["backends"],
        "scanned": found["scanned"],
        "ok": bool(chosen and chosen["backendReady"]),
    }


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Find, download and verify the local Whisper model cache.")
    parser.add_argument("--models", default=str(default_models_dir()))
    parser.add_argument("--model-size", default=os.environ.get("SPLITJAM_WHISPER_SIZE",
                                                               DEFAULT_SIZE))
    parser.add_argument("--model-path", default=None,
                        help="a .pt file or a CTranslate2 directory already on disk")
    parser.add_argument("--detect", action="store_true",
                        help="report what is here; download nothing")
    parser.add_argument("--verify", action="store_true", help="read-only loadability check")
    parser.add_argument("--list", action="store_true", help="what a download would cost")
    parser.add_argument("--no-download", action="store_true", help="cache only, never network")
    parser.add_argument("--no-reuse", action="store_true",
                        help="ignore models found elsewhere and fetch into --models")
    parser.add_argument("--backend", default=None,
                        help="faster-whisper or openai-whisper (default: whichever is installed)")
    args = parser.parse_args(argv)

    if args.list:
        print(json.dumps({
            "sizes": {name: {"approx": spec["approx"], "fasterWhisper": spec["faster"],
                             "openaiWhisper": spec["pt"] + ".pt"}
                      for name, spec in SIZES.items()},
            "default": DEFAULT_SIZE,
            "licence": "MIT (Whisper weights and code)",
            "install": "pip install -r scripts/lyrics/requirements.txt",
            "cache": str(cache_root(args.models)),
            "ptCache": str(pt_root(args.models)),
        }, indent=2))
        return 0

    if args.detect:
        try:
            report = find_models(args.models, model_path=args.model_path, size=args.model_size)
        except ModelError as error:
            print(f"x {error}", file=sys.stderr)
            return 1
        print(json.dumps(report, indent=2, ensure_ascii=False))
        return 0 if report["complete"] else 1

    if args.verify:
        report = verify(args.models, size=args.model_size, model_path=args.model_path)
        print(json.dumps(report, indent=2, ensure_ascii=False))
        return 0 if report["ok"] else 1

    try:
        result = ensure(args.models, size=args.model_size,
                        download=not args.no_download, model_path=args.model_path,
                        backend=args.backend, reuse=not args.no_reuse)
    except ModelError as error:
        print(f"x {error}", file=sys.stderr)
        return 11 if "pip install" in str(error) else 1
    print(json.dumps(result, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
