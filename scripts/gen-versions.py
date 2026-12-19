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
import sys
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


def implemented_from_source() -> set[str]:
    """Ops the source says it implements — the fallback when no app is running.

    `tools/list` is still the better source (it is the only thing that knows what *this build*
    ships), but requiring a running app made the script unusable during ordinary doc work.
    A source scan answers the same question one step earlier: `implemented: false` entries
    are never projected into `tools/list`, so everything else is.
    """
    names = set()
    for match in re.finditer(r"\bop\(", src):
        if src[: match.start()].rstrip().endswith("func"):
            continue
        depth, i, in_str = 0, match.end() - 1, False
        while i < len(src):
            ch = src[i]
            if in_str:
                if ch == "\\":
                    i += 2
                    continue
                if ch == '"':
                    in_str = False
            elif ch == '"':
                in_str = True
            elif ch == "(":
                depth += 1
            elif ch == ")":
                depth -= 1
                if depth == 0:
                    break
            i += 1
        call = src[match.end(): i]
        head = re.match(r'\s*"([a-zA-Z][a-zA-Z0-9._]+)"', call)
        if head and "implemented: false" not in call:
            names.add(head.group(1).replace(".", "_"))
    return names


try:
    live = json.loads(subprocess.run(
        ["python3", str(SKILL / "scripts/mcp.py"), "tools"],
        cwd=str(SKILL), capture_output=True, text=True, check=True).stdout)
    live_names = {t["name"] for t in live}
    tool_source = "running app"
except Exception:
    live_names = set()
    tool_source = "source catalog — app not reachable"

source_names = implemented_from_source()
missing_from_running_app = source_names - live_names
if live_names and source_names - live_names:
    # 最常见的情况：正在开发，源码已经加了工具但还没构建。以源码为准，
    # 否则刚写完的工具会在版本表里“不存在”，正是这次要修的问题。
    tool_source = (
        f"source catalog — when this file was generated the running app was an older build, "
        f"missing {len(missing_from_running_app)} tool(s)"
    )
    live_names = source_names
elif live_names - source_names:
    # 运行中的 App 有源码里没有的工具：多半是另一个分支的构建，不能拿来当清单。
    print(
        f"warning: {len(live_names - source_names)} tool(s) only in the running app; using source",
        file=sys.stderr,
    )
    live_names = source_names
    tool_source = "source catalog"
elif not live_names:
    live_names = source_names
    tool_source = "source catalog — app not reachable"

pbx_now = (REPO / PBX).read_text()
current_version = re.search(r"MARKETING_VERSION = ([0-9.]+)", pbx_now)
current_build = re.search(r"CURRENT_PROJECT_VERSION = ([0-9]+)", pbx_now)
target = f"**SplitJam {current_version.group(1) if current_version else '?'}**"
if current_build:
    target += f" (BUILD {current_build.group(1)})"

rows = []
for op in ops:
    tool = op_tool[op]
    if tool not in live_names:
        continue
    commits = git("log", "--format=%h", "--reverse", "-S", f'op("{op}"', "--", CONTRACTS).split()
    if not commits:
        # 代码里刚写的工具，还没进任何提交：版本表只能如实说“未提交”。
        since = "uncommitted"
    else:
        r = after(commits[0])
        since = None
        for c, v, d in timeline:
            if after(c) < r:
                since = v
                break
        # 没有“下一个版本”可指：工具已经进源码，但还没随任何 MARKETING_VERSION 发布。
        since = since or f"{current_version.group(1) if current_version else '?'}+ unreleased"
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
out.append(f"Current target: {target}, schema 3, **{len(live_names)} tools**"
           f" ({tool_source}).\n")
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
out.append("`since` is the first app version whose release contained the tool. Two values are not")
out.append("versions: `uncommitted` means the op is in the source but in no commit yet, and")
out.append("`<version>+ unreleased` means it is committed but no shipped `MARKETING_VERSION` has it.\n")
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
