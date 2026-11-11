#!/usr/bin/env python3
"""Emit references/versions.md — which app build introduced which tool.

Walks the SplitJam source repository's git history: for every automation op it finds
the commit that introduced it, then the first version bump after that commit, because a
"2.3.0" commit *is* the 2.3.0 release — work landing afterwards ships in the next one.
The tool list itself comes from the running app, so a tool that is not in `tools/list`
never appears in the table.

    SPLITJAM_REPO=~/path/to/demucs python3 scripts/gen-versions.py
"""

import json
import os
import re
import subprocess
from collections import defaultdict
from pathlib import Path

REPO = Path(os.environ.get("SPLITJAM_REPO", Path.home() / "Documents/Work/cursor/demucs")).expanduser()
SKILL = Path(__file__).resolve().parent.parent
CONTRACTS = "SplitJam/StemsPlayer/Features/Automation/AutomationContracts.swift"
PBX = "SplitJam/StemsPlayer.xcodeproj/project.pbxproj"

CATEGORY_OF = {
    "ping": "ping", "schema": "schema", "version": "version",
    "capabilities": "capabilities", "entitlement": "entitlements",
    "project": "projects", "track": "tracks", "beat": "beat grid",
    "section": "sections", "chord": "chords", "score": "scores",
    "lyrics": "lyrics", "export": "export", "bundle": "export",
    "mixer": "mixer", "metronome": "metronome", "transcribe": "transcription",
    "separation": "separation", "gate": "gates",
}


def git(*args) -> str:
    return subprocess.run(["git"] + list(args), cwd=str(REPO), capture_output=True, text=True).stdout


def after(commit: str) -> int:
    return int(git("rev-list", "--count", f"{commit}..HEAD").strip() or 0)


def version_at(commit: str) -> str | None:
    m = re.search(r"MARKETING_VERSION = ([0-9.]+)", git("show", f"{commit}:{PBX}"))
    return m.group(1) if m else None


timeline = []
for c in git("log", "--format=%h", "--reverse", "-G", r"MARKETING_VERSION = [0-9]", "--", PBX).split():
    v = version_at(c)
    if v and (not timeline or timeline[-1][1] != v):
        timeline.append((c, v, git("log", "-1", "--format=%ad", "--date=short", c).strip()))

src = (REPO / CONTRACTS).read_text()
ops = sorted(set(re.findall(r'op\("([a-zA-Z][a-zA-Z0-9._]+)"', src)))
op_tool = {op: op.replace(".", "_") for op in ops}

live = json.loads(subprocess.run(
    ["python3", str(SKILL / "scripts/mcp.py"), "tools"],
    cwd=str(SKILL), capture_output=True, text=True).stdout)
live_names = {t["name"] for t in live}

rows = []
for op in ops:
    tool = op_tool[op]
    if tool not in live_names:
        continue
    commits = git("log", "--format=%h", "--reverse", "-S", f'op("{op}"', "--", CONTRACTS).split()
    if not commits:
        since = "?"
    else:
        r = after(commits[0])
        since = None
        for c, v, d in timeline:
            if after(c) < r:
                since = v
                break
        since = since or "2.4.1 (BUILD 343)"
    rows.append((op, tool, since))

rows.sort(key=lambda x: (x[0],))
by_cat = defaultdict(list)
for op, tool, since in rows:
    by_cat[CATEGORY_OF.get(op.split(".")[0], op.split(".")[0])].append((op, tool, since))

out = []
out.append("# Version map — which build introduced which tool\n")
out.append("The authoritative question is always what the *running* app answers: `toolCount` from")
out.append("`ping` / `doctor`, and `capabilities` for what is actually implemented. This file only")
out.append("says **when** something appeared, so an agent can explain a missing tool instead of")
out.append("guessing that it was removed.\n")
out.append(f"Current target: **SplitJam 2.4.1** (BUILD 343), schema 3, **{len(live_names)} tools**.\n")
out.append("## App versions\n")
out.append("| Version | First build | Date | What it added to the MCP surface |")
out.append("| --- | --- | --- | --- |")
notes = {
    "2.1.0": "app rename to SplitJam; no MCP server yet",
    "2.1.1": "—",
    "2.1.2": "—",
    "2.1.3": "—",
    "2.2.0": "automatic AAC conversion",
    "2.2.1": "—",
    "2.3.0": "**MCP server ships** — projects, tracks, beat grid, sections, chords, scores, export, entitlements, lyrics (except import)",
    "2.3.1": "`lyrics_import`",
    "2.4.0": "separation memory work",
    "2.4.1": "import + separation tools (BUILD 343)",
}
for c, v, d in timeline:
    out.append(f"| {v} | `{c}` | {d} | {notes.get(v, '—')} |")
out.append("")
out.append("## Tools by area\n")
out.append("`since` is the first app version whose release contained the tool.\n")
for cat in sorted(by_cat):
    out.append(f"### {cat}\n")
    out.append("| Tool | Op | Since |")
    out.append("| --- | --- | --- |")
    for op, tool, since in by_cat[cat]:
        out.append(f"| `{tool}` | `{op}` | {since} |")
    out.append("")

versions = sorted({s for _, _, s in rows})
out.append("## Summary\n")
out.append("| Since | Tools |")
out.append("| --- | --- |")
for v in versions:
    n = sum(1 for _, _, s in rows if s == v)
    out.append(f"| {v} | {n} |")
out.append("")
out.append("## Catalog entries the app does not implement\n")
out.append("These exist in `AutomationCatalog` but are never projected into `tools/list`, so they")
out.append("have no version: `capabilities` reports them as `implemented: false`. Asking for one")
out.append("returns the catalog entry, not a result.\n")
missing = sorted(op for op in ops if op_tool[op] not in live_names)
out.append("`" + "`, `".join(missing) + "`\n")

(SKILL / "references" / "versions.md").write_text("\n".join(out))
print(f"wrote {SKILL / 'references' / 'versions.md'} — {len(rows)} tools, {len(versions)} versions")
print("by version:", {v: sum(1 for _, _, s in rows if s == v) for v in versions})
