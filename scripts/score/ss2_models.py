#!/usr/bin/env python3
"""Model manifest, local discovery, download, integrity check and licence gate.

Two Hugging Face repos are needed, and the second one's revision is not a free choice: the
decoder head's `config.json` names its parent (`base_model_name_or_path`) and pins the exact
commit (`base_model_revision`) plus the weight hash (`base_model_sha256`). We read those from
the head instead of hard-coding them, because a hand-copied hash is a silent way to load
mismatched weights.

**Nothing here downloads before it looks.** `find_models()` scans the skill's own cache, the
Hugging Face hub cache (the default one, `HF_HOME/hub`, `HF_HUB_CACHE`), any directory given
with `--head-path` / `--backbone-path` or `SPLITJAM_SS2_MODELS`, and classifies what it finds
as `head` or `backbone` by reading each `config.json`. A directory only counts when it holds
both a config **and** a weight file: `models--m-a-p--SheetSage2/refs/main` with no
`snapshots/` is an aborted download, and reporting it as "already here" is how a reuse path
turns into a crash halfway through loading.

Licence: both repos are **CC-BY-NC-4.0 (non-commercial)**. This script is a personal tool:
it downloads to the user's own machine, runs in the user's own Python environment, does not
ship with the SplitJam app, does not go through any app server, and uploads nothing. The
first run prints the notice once and needs `--accept-license`.

    python3 ss2_models.py --detect                  # what is on this machine, download nothing
    python3 ss2_models.py --verify                  # is it complete and intact
    python3 ss2_models.py --list                    # what would be downloaded
    python3 ss2_models.py --accept-license          # download only the missing pieces
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import pathlib
import re
import sys
import time
from typing import Any, Sequence

HEAD_REPO = "m-a-p/SheetSage2"
BACKBONE_REPO = "m-a-p/MERT-v2-FullSong"
MANIFEST_NAME = "manifest.json"
LICENSE_MARKER = ".license_accepted"
MANIFEST_SCHEMA = 2

#: A snapshot is only usable with a config *and* a weight file. `refs/` alone means the
#: download never produced a file.
WEIGHT_SUFFIXES = {".safetensors", ".bin"}
COMMIT_PATTERN = re.compile(r"^[0-9a-f]{40}$")

LICENCE_NOTICE = """\
This skill uses a third-party research model, downloaded by you, onto your own machine:

  * m-a-p/SheetSage2 and m-a-p/MERT-v2-FullSong are licensed CC-BY-NC-4.0
    (Attribution-NonCommercial). No commercial use.
  * It runs locally, in your own Python environment. It is not part of the SplitJam app,
    is not bundled with it, is not called by it and sends no audio anywhere.
  * This is a personal tool on your own computer, not a distribution of the model.

Re-run with --accept-license to continue.\
"""


class ModelError(RuntimeError):
    pass


def default_models_dir() -> pathlib.Path:
    return pathlib.Path.home() / ".cache" / "splitjam" / "models"


def cache_root(models_dir: str | pathlib.Path) -> pathlib.Path:
    return pathlib.Path(models_dir).expanduser() / "hf"


def manifest_path(models_dir: str | pathlib.Path) -> pathlib.Path:
    return pathlib.Path(models_dir).expanduser() / MANIFEST_NAME


def read_manifest(models_dir: str | pathlib.Path) -> dict[str, Any]:
    path = manifest_path(models_dir)
    if not path.is_file():
        return {"schema": MANIFEST_SCHEMA, "repos": {}}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {"schema": MANIFEST_SCHEMA, "repos": {}}


def write_manifest(models_dir: str | pathlib.Path, payload: dict[str, Any]) -> pathlib.Path:
    path = manifest_path(models_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return path


def license_accepted(models_dir: str | pathlib.Path) -> bool:
    return (pathlib.Path(models_dir).expanduser() / LICENSE_MARKER).is_file()


def accept_license(models_dir: str | pathlib.Path) -> pathlib.Path:
    marker = pathlib.Path(models_dir).expanduser() / LICENSE_MARKER
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.write_text(
        "Accepted CC-BY-NC-4.0 for m-a-p/SheetSage2 and m-a-p/MERT-v2-FullSong.\n"
        "Personal, local, non-commercial use on this machine.\n",
        encoding="utf-8",
    )
    return marker


# --------------------------------------------------------------- discovery


def _config_of(path: pathlib.Path) -> dict[str, Any] | None:
    try:
        return json.loads((path / "config.json").read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None


def _weight_files(path: pathlib.Path) -> list[pathlib.Path]:
    try:
        return [item for item in path.iterdir()
                if item.is_file() and item.suffix in WEIGHT_SUFFIXES]
    except OSError:
        return []


def classify(path: str | pathlib.Path) -> str | None:
    """`head`, `backbone`, or None — decided from the directory itself, not from its name.

    A folder named `SheetSage2` that only holds a README is common (a clone, an aborted
    download); the config plus a weight file is what makes it loadable.
    """
    directory = pathlib.Path(path).expanduser()
    if not directory.is_dir():
        return None
    config = _config_of(directory)
    if config is None or not _weight_files(directory):
        return None
    architectures = " ".join(str(name) for name in (config.get("architectures") or []))
    model_type = str(config.get("model_type") or "")
    if "SheetSage2" in architectures or "sheetsage" in model_type:
        return "head"
    if "MERT" in architectures.upper() or "mert" in model_type:
        return "backbone"
    return None


def _revision_of(path: str | pathlib.Path) -> str | None:
    """HF snapshot directories are named after the commit; anything else has no revision."""
    name = pathlib.Path(path).name
    return name if COMMIT_PATTERN.match(name) else None


def hub_caches() -> list[pathlib.Path]:
    """Every Hugging Face cache that could already hold the model, most specific first."""
    candidates: list[pathlib.Path] = []
    if os.environ.get("HF_HUB_CACHE"):
        candidates.append(pathlib.Path(os.environ["HF_HUB_CACHE"]).expanduser())
    if os.environ.get("HF_HOME"):
        candidates.append(pathlib.Path(os.environ["HF_HOME"]).expanduser() / "hub")
    if os.environ.get("TRANSFORMERS_CACHE"):  # deprecated upstream, still set by older setups
        candidates.append(pathlib.Path(os.environ["TRANSFORMERS_CACHE"]).expanduser())
    candidates.append(pathlib.Path.home() / ".cache" / "huggingface" / "hub")

    seen: set[str] = set()
    out: list[pathlib.Path] = []
    for cache in candidates:
        key = str(cache)
        if key not in seen and cache.is_dir():
            seen.add(key)
            out.append(cache)
    return out


def _hub_snapshots(cache: pathlib.Path, repo: str) -> list[pathlib.Path]:
    base = cache / ("models--" + repo.replace("/", "--")) / "snapshots"
    if not base.is_dir():
        return []
    try:
        items = [item for item in base.iterdir() if item.is_dir()]
    except OSError:
        return []
    # Newest first: a second download of a newer commit should win over a stale snapshot.
    return sorted(items, key=lambda item: item.stat().st_mtime, reverse=True)


def _dirs_for(root: pathlib.Path, repo: str) -> list[pathlib.Path]:
    short = repo.split("/")[-1]
    return [root, root / short, root / repo]


def find_models(
    models_dir: str | pathlib.Path | None = None,
    *,
    head_path: str | pathlib.Path | None = None,
    backbone_path: str | pathlib.Path | None = None,
    extra_roots: Sequence[str | pathlib.Path] = (),
) -> dict[str, Any]:
    """Scan for a usable model. Read-only, no network, no writes.

    Order of preference: explicit paths, then the skill manifest, then `--models` / env roots,
    then the Hugging Face hub caches. The first entry of each list is the one that will be
    used, so a user who points at a specific directory always gets that one.
    """
    models = pathlib.Path(models_dir).expanduser() if models_dir else default_models_dir()
    heads: list[dict[str, Any]] = []
    backbones: list[dict[str, Any]] = []
    scanned: list[str] = []

    def add(path: str | pathlib.Path, source: str) -> None:
        kind = classify(path)
        if kind is None:
            return
        bucket = heads if kind == "head" else backbones
        resolved = str(pathlib.Path(path).expanduser())
        if any(item["path"] == resolved for item in bucket):
            return
        bucket.append({
            "path": resolved,
            "source": source,
            "revision": _revision_of(resolved),
            "size": _size(resolved),
        })

    if head_path:
        add(head_path, "explicit --head-path")
    if backbone_path:
        add(backbone_path, "explicit --backbone-path")

    manifest = read_manifest(models)
    for repo, entry in (manifest.get("repos") or {}).items():
        path = entry.get("path")
        if path:
            add(path, f"skill manifest ({repo})")

    roots: list[pathlib.Path] = [models]
    for name in ("SPLITJAM_SS2_MODELS", "SHEETSAGE2_MODELS", "SPLITJAM_MODELS"):
        value = os.environ.get(name)
        if value:
            roots.append(pathlib.Path(value).expanduser())
    roots.extend(pathlib.Path(item).expanduser() for item in extra_roots)

    for root in roots:
        if str(root) in scanned:
            continue
        scanned.append(str(root))
        for repo in (HEAD_REPO, BACKBONE_REPO):
            for candidate in _dirs_for(root, repo):
                if candidate.is_dir():
                    add(candidate, f"directory {candidate}")
            # The skill's own layout keeps the HF cache one level down, under `hf/`.
            for snapshot in _hub_snapshots(root, repo) + _hub_snapshots(root / "hf", repo):
                add(snapshot, f"cache {cache_root(root)}")

    for cache in hub_caches():
        if str(cache) in scanned:
            continue
        scanned.append(str(cache))
        for repo in (HEAD_REPO, BACKBONE_REPO):
            for snapshot in _hub_snapshots(cache, repo):
                add(snapshot, f"hf cache {cache}")

    return {
        "modelsDir": str(models),
        "licenseAccepted": license_accepted(models),
        "manifest": str(manifest_path(models)),
        "heads": heads,
        "backbones": backbones,
        "chosen": {"head": heads[0] if heads else None,
                   "backbone": backbones[0] if backbones else None},
        "complete": bool(heads and backbones),
        "scanned": scanned,
    }


def _require_hub():
    try:
        from huggingface_hub import snapshot_download
    except ImportError as error:
        raise ModelError(
            "huggingface_hub is not installed. Create the venv from scripts/score/README.md "
            "and `pip install -r requirements.txt`."
        ) from error
    return snapshot_download


def _snapshot(snapshot_download, repo: str, revision: str | None, models_dir: pathlib.Path,
              *, retries: int, download: bool) -> dict[str, Any]:
    """Download (or resolve) one repo into the skill's own HF cache, with retries."""
    cache = cache_root(models_dir)
    cache.mkdir(parents=True, exist_ok=True)
    last: Exception | None = None
    for attempt in range(1, retries + 1):
        try:
            path = snapshot_download(
                repo_id=repo,
                revision=revision,
                cache_dir=str(cache),
                local_files_only=not download,
                max_workers=8,
            )
            snapshot = pathlib.Path(path)
            return {
                "repo": repo,
                "path": str(snapshot),
                # snapshot dirs are named after the commit; keep it so the next run is pinned
                "revision": snapshot.name,
                "resolvedRevision": revision,
                "files": sorted(item.name for item in snapshot.iterdir() if item.is_file()),
            }
        except Exception as error:  # huggingface_hub raises a wide family of errors
            last = error
            if not download or attempt == retries:
                break
            wait = 2 ** attempt
            print(f"[ss2] {repo}: attempt {attempt}/{retries} failed ({error}); retrying in {wait}s",
                  file=sys.stderr, flush=True)
            time.sleep(wait)
    hint = (
        "Check the network, or set HF_ENDPOINT to a mirror (for example "
        "https://hf-mirror.com) and retry."
    )
    raise ModelError(f"cannot fetch {repo} at revision {revision or 'latest'}: {last}\n{hint}")


def _sha256(path: pathlib.Path, chunk: int = 1 << 20) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(chunk), b""):
            digest.update(block)
    return digest.hexdigest()


def _head_config(head_snapshot: pathlib.Path) -> dict[str, Any]:
    config_path = head_snapshot / "config.json"
    if not config_path.is_file():
        raise ModelError(f"head snapshot has no config.json ({head_snapshot})")
    return json.loads(config_path.read_text(encoding="utf-8"))


def _reused_entry(repo: str, entry: dict[str, Any]) -> dict[str, Any]:
    path = pathlib.Path(entry["path"])
    try:
        files = sorted(item.name for item in path.iterdir() if item.is_file())
    except OSError:
        files = []
    return {
        "repo": repo,
        "path": str(path),
        "revision": entry.get("revision") or path.name,
        "files": files,
        "reused": True,
        "foundBy": entry.get("source"),
    }


def ensure(
    models_dir: str | pathlib.Path | None = None,
    *,
    accept: bool = False,
    download: bool = True,
    revision: str | None = None,
    retries: int = 3,
    quiet: bool = False,
    reuse: bool = True,
    head_path: str | pathlib.Path | None = None,
    backbone_path: str | pathlib.Path | None = None,
) -> dict[str, Any]:
    """Make both repos available, reusing anything already on disk.

    `reuse=True` (the default) means: whatever `find_models()` finds is used in place, and
    only the missing half is fetched. That is what keeps a second run from downloading 1.4 GB
    again — including the case where the head came from a git clone and only the encoder is
    missing.
    """
    models = pathlib.Path(models_dir).expanduser() if models_dir else default_models_dir()
    models.mkdir(parents=True, exist_ok=True)

    if not license_accepted(models) and not accept:
        raise ModelError(LICENCE_NOTICE)
    if accept and not license_accepted(models):
        accept_license(models)

    manifest = read_manifest(models)
    repos: dict[str, Any] = dict(manifest.get("repos") or {})

    found = find_models(models, head_path=head_path, backbone_path=backbone_path) if reuse else None
    chosen = (found or {}).get("chosen") or {}
    head_entry = chosen.get("head")
    backbone_entry = chosen.get("backbone")

    if head_entry:
        head = _reused_entry(HEAD_REPO, head_entry)
        if not quiet:
            print(f"[ss2] head     reused {head['path']}  ({head_entry.get('size')})",
                  file=sys.stderr, flush=True)
    else:
        snapshot_download = _require_hub()
        head_revision = revision or (repos.get(HEAD_REPO) or {}).get("revision")
        head = _snapshot(snapshot_download, HEAD_REPO, head_revision, models,
                         retries=retries, download=download)
        if not quiet:
            print(f"[ss2] head     {HEAD_REPO} @ {head['revision'][:12]}  ({_size(head['path'])})",
                  file=sys.stderr, flush=True)
    repos[HEAD_REPO] = head

    config = _head_config(pathlib.Path(head["path"]))
    backbone_repo = config.get("base_model_name_or_path") or BACKBONE_REPO
    backbone_revision = config.get("base_model_revision") or revision

    if backbone_entry:
        backbone = _reused_entry(backbone_repo, backbone_entry)
        if not quiet:
            print(f"[ss2] backbone reused {backbone['path']}  ({backbone_entry.get('size')})",
                  file=sys.stderr, flush=True)
    else:
        snapshot_download = _require_hub()
        backbone = _snapshot(snapshot_download, backbone_repo, backbone_revision, models,
                             retries=retries, download=download)
        if not quiet:
            print(f"[ss2] backbone {backbone['repo']} @ {backbone['revision'][:12]}  "
                  f"({_size(backbone['path'])})", file=sys.stderr, flush=True)
    repos[backbone_repo] = backbone

    expected = config.get("base_model_sha256")
    weights = pathlib.Path(backbone["path"]) / "model.safetensors"
    checks: dict[str, Any] = {"weightsPresent": weights.is_file()}
    if weights.is_file() and expected:
        previous = manifest.get("checks") or {}
        # Hashing 1.1 GB on every run is waste; the result is cached against path + mtime.
        cached = (
            previous.get("weightsPath") == str(weights)
            and previous.get("weightsMtime") == weights.stat().st_mtime
            and previous.get("weightsSha256") == expected
        )
        checks["weightsPath"] = str(weights)
        checks["weightsMtime"] = weights.stat().st_mtime
        checks["expectedSha256"] = expected
        if cached:
            checks["weightsSha256"] = expected
            checks["weightsMatch"] = True
            checks["verifiedBy"] = "previous run"
        else:
            actual = _sha256(weights)
            checks["weightsSha256"] = actual
            checks["weightsMatch"] = actual == expected
            if actual != expected:
                raise ModelError(
                    f"backbone weights do not match the head's pinned hash "
                    f"({actual[:12]}… != {expected[:12]}…). Delete {weights.parent} and re-download."
                )

    manifest = {
        "schema": MANIFEST_SCHEMA,
        "updatedAt": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "license": "CC-BY-NC-4.0",
        "repos": repos,
        "checks": checks,
    }
    write_manifest(models, manifest)
    return manifest


def verify(
    models_dir: str | pathlib.Path | None = None,
    *,
    deep: bool = False,
    head_path: str | pathlib.Path | None = None,
    backbone_path: str | pathlib.Path | None = None,
) -> dict[str, Any]:
    """Read-only: what is on this machine, is the pair complete, do the weights line up."""
    models = pathlib.Path(models_dir).expanduser() if models_dir else default_models_dir()
    found = find_models(models, head_path=head_path, backbone_path=backbone_path)
    head = found["chosen"]["head"]
    backbone = found["chosen"]["backbone"]

    report: dict[str, Any] = {
        "modelsDir": str(models),
        "licenseAccepted": found["licenseAccepted"],
        "manifest": found["manifest"],
        "repos": {},
        "missing": [],
        "complete": found["complete"],
        "heads": found["heads"],
        "backbones": found["backbones"],
        "scanned": found["scanned"],
        "ok": False,
    }
    for repo, entry in ((HEAD_REPO, head), (BACKBONE_REPO, backbone)):
        if not entry:
            report["missing"].append(repo)
            continue
        report["repos"][repo] = {
            "path": entry["path"],
            "revision": entry["revision"],
            "present": True,
            "size": entry["size"],
            "source": entry["source"],
        }

    if deep and backbone:
        weights = pathlib.Path(backbone["path"]) / "model.safetensors"
        if weights.is_file() and head:
            expected = _head_config(pathlib.Path(head["path"])).get("base_model_sha256")
            if expected:
                actual = _sha256(weights)
                report["weightsMatch"] = actual == expected
                report["expectedSha256"] = expected
                report["actualSha256"] = actual

    report["ok"] = bool(
        found["complete"] and report["licenseAccepted"] and report.get("weightsMatch", True)
    )
    return report


def _size(path: str | pathlib.Path) -> str:
    try:
        total = sum(item.stat().st_size for item in pathlib.Path(path).rglob("*") if item.is_file())
    except OSError:
        return "unreadable"
    value = float(total)
    for unit in ("B", "KB", "MB", "GB"):
        if value < 1024 or unit == "GB":
            return f"{value:.1f} {unit}"
        value /= 1024
    return f"{value:.1f} GB"


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Find, download and verify the local model cache.")
    parser.add_argument("--models", default=str(default_models_dir()),
                        help="the skill's cache root (manifest, marker, `hf/`)")
    parser.add_argument("--head-path", default=None, help="a decoder head already on disk")
    parser.add_argument("--backbone-path", default=None, help="an encoder already on disk")
    parser.add_argument("--accept-license", action="store_true",
                        help="accept CC-BY-NC-4.0 (personal, local, non-commercial use)")
    parser.add_argument("--detect", action="store_true",
                        help="report what is already on this machine; download nothing")
    parser.add_argument("--verify", action="store_true", help="read-only check, download nothing")
    parser.add_argument("--deep", action="store_true",
                        help="with --verify: also hash the encoder weights (slow, one-off)")
    parser.add_argument("--list", action="store_true", help="print what would be downloaded")
    parser.add_argument("--no-download", action="store_true", help="resolve from cache only")
    parser.add_argument("--no-reuse", action="store_true",
                        help="ignore models found elsewhere and fetch into --models")
    parser.add_argument("--revision", default=None, help="pin the head repo revision")
    args = parser.parse_args(argv)

    if args.list:
        print(json.dumps({
            "head": {"repo": HEAD_REPO, "note": "decoder head + tokenizer + code"},
            "backbone": {"repo": BACKBONE_REPO,
                         "note": "encoder; revision pinned by the head's base_model_revision"},
            "licence": "CC-BY-NC-4.0 (non-commercial)",
            "firstDownload": "~1.3-1.5 GB",
            "cache": str(cache_root(args.models)),
        }, indent=2))
        return 0

    if args.detect:
        report = find_models(args.models, head_path=args.head_path,
                             backbone_path=args.backbone_path)
        print(json.dumps(report, indent=2, ensure_ascii=False))
        return 0 if report["complete"] else 1

    if args.verify:
        report = verify(args.models, deep=args.deep, head_path=args.head_path,
                        backbone_path=args.backbone_path)
        print(json.dumps(report, indent=2, ensure_ascii=False))
        return 0 if report["ok"] else 1

    try:
        manifest = ensure(
            args.models,
            accept=args.accept_license,
            download=not args.no_download,
            revision=args.revision,
            reuse=not args.no_reuse,
            head_path=args.head_path,
            backbone_path=args.backbone_path,
        )
    except ModelError as error:
        print(f"x {error}", file=sys.stderr)
        return 11 if "CC-BY-NC" in str(error) else 1
    print(json.dumps(manifest, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
