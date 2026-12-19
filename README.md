# splitjam-skill

Agent skill for **SplitJam** (StemsPlayer) on macOS. This repo **is** the skill — `SKILL.md`,
`references/` and `scripts/` live at the root, so it can be symlinked or copied straight into
`~/.workbuddy/skills/splitjam`.

The skill drives the running app over its **local MCP server**: read projects, set
gain/pan/mute/solo/fold, retune the beat grid, run the metronome, manage practice sections,
edit chords and bar notes, search/read/import lyrics and shift their global offset, export
waveform peaks and WAV slices.

Its lyrics track is written as one chain, not four tools: "find the lyrics", "identify this
song's lyrics", "give me word-by-word", "歌词对不上" all run the same
search → pick the right recording → (catalog text, or transcribe the vocal stem yourself) →
time the words → import → verify → offset sequence. The app has no ASR on purpose — the agent
listens to `track_audio_slice` output and writes the lyrics back — and the output defaults to
word-level.

Scores have **two possible ears**: a stronger model the user already runs (GPT-6.3 and the
like) can listen to the stem itself, or `scripts/score/` runs the sheet model locally. The skill
asks which one once — at the first score job, and again after a skill version bump — records
the answer in `~/.config/splitjam/score-model.json` through `scripts/score_pref.py`, and uses
it by default from then on. A one-off override ("这次用本地的") needs no re-record.

There is nothing else to install for the tool layer: the app hosts the server itself
(`http://127.0.0.1:48321/mcp`, 81 tools on SplitJam 2.4.5, Streamable HTTP) and the skill talks to it through
`scripts/mcp.py` — **no MCP client config to write, nothing to restart**. Registering the same
URL in a client that speaks MCP natively still works, but it is optional.

The two local recognition chains (`scripts/lyrics/`, `scripts/score/`) do have optional Python
dependencies, because they run a model on your machine. They are separate on purpose: a skill
that only reads projects and sets gain never needs torch, and installing 2 GB for a mixing task
is not a reasonable default. `scripts/preflight.py` says which of them are ready here.

## Setup

1. In SplitJam: **Settings → MCP Server** → switch it on.
2. Copy the token from the same card.
3. Store it where `scripts/mcp.py` looks (`--token`, then `$SPLITJAM_TOKEN`, then this file):

```bash
mkdir -p ~/.config/splitjam
printf %s '<token>' > ~/.config/splitjam/token && chmod 600 ~/.config/splitjam/token
./scripts/mcp.py doctor
```

`doctor` names the cause when something is off (app closed, server off, stale token, read-only
tier) and the fix. A healthy one ends with `ok ready to work.`

## Install the skill

Public repo: **https://github.com/govo/splitjam_skill**

```bash
git clone https://github.com/govo/splitjam_skill.git && cd splitjam_skill
```

The repo root is the skill, so point the skill directory straight at this checkout.

### Symlink (development — edits take effect immediately)

```bash
ln -sfn "$PWD" ~/.workbuddy/skills/splitjam
```

### Copy

```bash
cp -R . ~/.workbuddy/skills/splitjam
```

Either way the skill shows up as `splitjam` in the skill settings. `SKILL.md` §1 carries
the same install steps, for an agent that loads the skill without ever reading this README —
the copyable prompt in the app's empty lyrics panel points at that section.

## Optional: the recognition chains

Skip this if the skill only edits projects, tracks, beats and chords — the tool layer above is
complete without it. Two kinds of sentence need a model on this machine: "识别歌词 / transcribe
this stem" (`scripts/lyrics/`) and "扒成谱 / give me the score" (`scripts/score/`). Run the
commands from the skill directory.

```bash
# lyrics — ~75 MB (tiny) to ~1.5 GB (medium) on the first transcription, no torch
python3 -m venv ~/.venvs/splitjam-lyrics
~/.venvs/splitjam-lyrics/bin/pip install -r scripts/lyrics/requirements.txt

# score — torch 2.8 + transformers 4.45.2 on Python 3.11, then ~1.7 GB of weights
python3.11 -m venv ~/.venvs/splitjam-score
~/.venvs/splitjam-score/bin/pip install -r scripts/score/requirements.txt
~/.venvs/splitjam-score/bin/python scripts/score/ss2_models.py --accept-license
```

Both chains look for a running service first, then for weights already on the disk, and only
download when neither exists — see `scripts/lyrics/README.md` and `scripts/score/README.md`.
Point the interpreter at the venv when running them
(`~/.venvs/splitjam-lyrics/bin/python scripts/lyrics/lyrics_transcribe.py …`); the scripts do
not install themselves into it.

The score weights are **CC-BY-NC-4.0** (non-commercial, personal use), which is why the
download is an explicit `--accept-license` and never automatic. The lyrics runtimes are MIT and
carry no such gate.

## The one command to run first

```bash
./scripts/preflight.py
```

It reads only — no torch import, no download, no port sweep — and prints the four things that
can be wrong on a fresh machine: skill files, Python, app + token, and each optional chain.
When a chain is off it names the single fix, and when weights are already on disk it says so
explicitly, so nobody re-downloads 1.5 GB because only the package was missing. `--json` for a
machine, exit 1 when the app or the token is the problem.

## Structure

```
splitjam_skill/                 # the repo root is the skill
├── SKILL.md                    # the part read every session (hard rules, intents, reporting)
├── references/
│   ├── tools.md                # all 81 tools with parameters — mirrors tools/list
│   ├── versions.md             # which app version introduced which tool
│   ├── contracts.md            # transport, auth, permission tiers, envelopes, error codes
│   ├── tracks.md               # reference resolution, clamping, fold vs mute
│   ├── beats.md                # the four beat layers
│   ├── lyrics.md               # the whole lyrics chain: capability boundary, picking a result, word-level grammar, estimation, offsets
│   ├── scores.md               # the score + chord-chart chains: data model, engine decision, tick maths
│   └── recipes.md              # copy-paste playbooks
└── scripts/
    ├── mcp.py                  # handshake + tools/call; audio slices land in ~/.cache/splitjam/audio
    ├── preflight.py            # what works on this machine — stdlib only, downloads nothing
    ├── score_pref.py           # which model transcribes a score: show / set / clear (stdlib only)
    ├── doctor.sh               # health check rendered as plain language
    ├── snapshot.sh             # JSON snapshot of a project before changing it
    ├── gen-tools.sh            # regenerate references/tools.md from a running app
    ├── gen-tools-from-source.py # …or from the Swift catalog, when that app is an older build
    ├── gen-versions.py         # regenerate references/versions.md from the app repo's git history
    ├── lyrics/                 # service → local weights → download; ASR → enhanced LRC → import
    │   ├── lyrics_transcribe.py  # the chain: discover, slice, recognise, write, --apply
    │   ├── lyrics_engine.py      # which recogniser runs, and why
    │   ├── lyrics_models.py      # find / reuse / verify / download weights
    │   ├── lyrics_asr.py         # faster-whisper and openai-whisper behind one interface
    │   ├── lrc_writer.py         # segments → word-level enhanced LRC
    │   └── requirements.txt      # MIT runtimes; no licence gate
    └── score/                  # stem → MusicXML; same three-way engine decision
        ├── ss2_transcribe.py     # the chain: discover, slice, transcribe, merge, write
        ├── score_engine.py       # service / local weights / download
        ├── ss2_models.py         # find / reuse / verify / download, CC-BY-NC gate
        ├── ss2_decode.py         # tensors → ScoreDocument
        ├── musicxml_writer.py    # ScoreDocument → MusicXML
        ├── score_merge.py        # several takes → one document, tie splitting
        ├── chord_from_app.py     # chord chart JSON ↔ app project
        └── requirements.txt      # torch 2.8 / transformers 4.45.2, Python 3.11
```

## Maintenance

**Do not hand-write the tool table.** It is derived from the app's single catalog, and the
same table is what `tools/list` returns:

```bash
./scripts/gen-tools.sh                  # token from ~/.config/splitjam/token
./scripts/gen-tools-from-source.py      # when the app in the Dock is an older build
```

`gen-tools.sh` compares its result against the source catalog and refuses to publish a
shorter list — that is exactly how a tool that exists in code vanishes from the docs. When
it refuses, either build the app or run the source generator; never edit the table by hand.

When editing `SKILL.md`, keep two rules:

1. Only what must be remembered goes in `SKILL.md`; details go to `references/`.
2. Every tool named there must actually exist in the build the skill targets. Check with
   `scripts/mcp.py tools | grep <name>` instead of memory. The catalog deliberately keeps
   some ops as `implemented: false` (`beat.analyze`, `chord.recognize`, `export.stems`,
   `project.delete`, …) — writing "just call `beat_analyze`" makes an agent burn turns on
   `E_UNSUPPORTED`. The full list is at the end of `references/versions.md`.

## A release must be a working install

The repo **is** the skill, so anything not committed is not installed. Before publishing:

```bash
git status --short          # nothing under scripts/ or references/ may be untracked
./scripts/preflight.py      # run it from a fresh clone, not from the working tree
```

`py_compile` only proves syntax; a chain whose files never left this machine fails at
`No such file or directory`, which reads like a broken skill rather than a forgotten `git add`.

One more release check — the frontmatter `description` is what clients index for triggering, and
1000 characters is the size tools actually honour. Past that it gets truncated, and the words
that disappear are the ones at the end (the score triggers):

```bash
python3 -c "import re,pathlib; d=re.search(r'^description: (.*)$', pathlib.Path('SKILL.md').read_text(), re.M).group(1); print(len(d), 'chars')"
```

## Version

`SKILL.md`'s `metadata.version` tracks the app's automation contract. Current: **SplitJam
2.4.5 (BUILD 378)**, schema 3, MCP protocol 2025-06-18, 81 tools, permission tiers
`read` / `edit` / `own`. Per-tool introduction versions, and which app versions shipped
what, are in `references/versions.md`.

The floor matters. `scripts/doctor.sh` reads `/health` fields (`protocolVersion`,
`schemaVersion`, `permission`, `toolCount`) that only exist on the MCP build, and the whole
skill assumes business errors arrive as `isError: true` tool results rather than process exit
codes. Against the older HTTP-service build every call here fails.
