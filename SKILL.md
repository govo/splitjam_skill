---
name: splitjam
description: Drive SplitJam / StemsPlayer on macOS over its local MCP server (81 tools): projects (import, separate, refine), tracks (gain/pan/mute/solo/fold), beat grid and tempo markers, sections, chords, scores, chord charts, peaks, WAV slices, lyrics. Lyrics chain — search, pick the recording, word timing, import, offset ("find the lyrics", "搜歌词 / 找歌词", "识别歌词", "逐词歌词 / 歌词打轴", "the lyrics are out of sync", "line 7 is 0.3s early"). Beat chain — diagnose a wrong grid, then repair it with markers ("why is the beat wrong", "it speeds up at 0:52"). Score chain — stem to MusicXML ("扒成谱", "give me the score", "export MusicXML", "import this chord chart"); it asks once whether a stronger model such as GPT-6.3 should listen to the stem itself, and remembers the answer. No ASR in the app: track_audio_slice hands out the stem; scripts/lyrics/, scripts/score/ or the agent's ear recognises it. Also "set the BPM to 92", "mute the bass", "chorus from 1:12 to 1:36". Needs SplitJam running with MCP Server on.
metadata:
  version: "1.8.0"
  app_version: "2.4.5"
  requires: SplitJam 2.4.5 (BUILD 378) or newer, with the MCP server on (schema 3, 81 tools on 2.4.5)
---

# SplitJam over MCP

The app hosts a **Model Context Protocol server** on `127.0.0.1:48321/mcp` (Streamable
HTTP, JSON-RPC 2.0). This document describes **SplitJam 2.4.5 (BUILD 378)**, which exposes
**81 tools** — that is the build the tool list, the version map and every example here were
verified against. Older builds answer fewer; count them with
`mcp.py tools` rather than assuming. There is no CLI to install and no intermediate binary:
an agent that has this server in its config calls the tools directly.

Everything else happens on this Mac. The server only listens on loopback, and access is
decided by one bearer token. Two exceptions worth knowing: `lyrics_search` queries public
lyrics sources from the app, and audio comes in over the app's own `/v1/upload` endpoint
(same port, same token) — no project data leaves the Mac.

**So the app must be running, with the server switched on.** When it is not, nothing
answers and the request never happens — retrying a thousand times changes nothing. That is
not a flaky failure, it is a missing precondition.

## 0. The hard rules

1. **Check the link before working.** One `ping` (or `project_list`) is enough. It proves the
   server answers, the token is accepted, and — with `project_list` — that the project you are
   about to touch actually exists.
2. **If the call cannot connect, stop.** Two cases, two answers:
   - `mcp.py` cannot reach the endpoint (connection refused) → the app is closed, or the
     server switch is off;
   - the handshake returns 401 → the token is stale or missing.

   Both are fixed in the app (**Settings → MCP Server**), by the user. Do **not** launch the
   app, do **not** poll, do **not** read the app's container instead. Say that nothing was
   modified.
3. **Never trust memory for capabilities or entitlements.** The tool list comes from
   `tools/list`; what an op needs comes from `capabilities`; whether the user has Pro comes
   from `entitlement_get`. Never describe "cannot read the purchase state" as "you need to
   pay".
4. **Never touch the app's data by hand.** There is exactly one way to change SplitJam's
   content: these tools. Do not read, edit, or delete files under
   `~/Library/Containers/…`, `~/Library/Application Support/…` or the app's exports folder;
   on macOS 15+ the OS blocks it anyway, and on some versions it does so silently. Route
   everything through tools.
5. **Never ask the user for Full Disk Access.** If something is blocked, the answer is a
   different tool, not a bigger permission.
6. **On `E_PRO_REQUIRED`, stop.** The app has already shown its own upgrade prompt. Do not
   retry the same call, and never dodge the limit — no lower tier, no splitting one
   multi-stem export into ten single-stem ones.
7. **Reading a score costs a credit — read once.** `score_get` spends the same view credit as
   tapping that stem in the UI, so one task gets one read: pick `detail` up front, verify a
   write from the write's own `noteCount` / `barCount` / `revision`, and never loop
   `score_get` over stems. `score_list` is free — start there.
8. **On `E_PRO_PENDING`, wait — do not retry.** A gate is open in the app and the user has to
   decide. Call `gate_wait` and obey the final state: `purchased` → replay the same call
   unchanged, `denied` → stop and say nothing changed, `expired` → stop and ask. There is no
   "continue once" button, and re-issuing the blocked call with different parameters is the
   same dodge as rule 6.

9. **Separation is a job, never a blocking call.** `project_create`, `separation_run` and
   `separation_extension` return a job id in well under a second; the model runs for seconds to
   minutes afterwards. Poll `separation_job` until `state` leaves `running` — do not assume the
   stems exist, and do not re-issue the start call (a second start while one runs is `E_BUSY`).
   The same rule covers the free-plan counters: a finished job is one separation spent.

10. **Ask which model transcribes a score — once per skill version, never per request.**
    Before the first score job, run `scripts/score_pref.py show`. `needsAsk: true` means the
    question is open (nothing recorded yet, or the skill version changed since it was asked):
    ask the user **once**, in this order — (a) do you run a stronger model such as GPT-6.3?
    (b) only if yes: should that model be the one that listens to the stem, instead of the
    local sheet model? Record the answer with `score_pref.py set`, then work. A recorded
    answer is used by every later score job without asking again, and the user may still
    override it for one run ("这次用本地的") or change it ("以后都用 GPT-6.3"). The question
    is about **score transcription only** — never ask it for lyrics, beats or mixing.

## 1. Installing the skill, then connecting

### If this client does not have the skill yet

SplitJam's empty lyrics panel hands the user a prompt that starts "Use the `splitjam` skill
(install it first if this client does not have it)" and carries this repo's URL. The repo is
public: **https://github.com/govo/splitjam_skill**. Install it through this client's skill
manager, or clone it — the repo root **is** the skill (`SKILL.md`, `references/`,
`scripts/`):

```bash
git clone https://github.com/govo/splitjam_skill.git
ln -sfn "$PWD/splitjam_skill" ~/.workbuddy/skills/splitjam   # symlink; edits land immediately
# or: cp -R "$PWD/splitjam_skill" ~/.workbuddy/skills/splitjam
```

Use the client's own skills directory when it is not `~/.workbuddy/skills`. The tool layer
needs nothing else: no CLI, no package, no MCP server config — `scripts/mcp.py` is stdlib-only
and the app hosts the server itself. Once installed, **the lyrics chain is §4.1 below**
(details in `references/lyrics.md`); the copied prompt is not a separate workflow, it only
names the project.

The two local recognition chains are the one thing that may need installing, because they run
a model on this machine. Ask `scripts/preflight.py` before assuming anything:

```bash
./scripts/preflight.py            # files, python, app+token, and both chains — reads only
```

| Line says | Meaning | Fix |
| --- | --- | --- |
| `score link  off  runtime no · weights none` | no torch | `pip install -r scripts/score/requirements.txt` in a Python 3.11 venv, then `ss2_models.py --accept-license` (~1.7 GB, CC-BY-NC-4.0) |
| `score link  off  runtime no · weights on disk` | the 1.7 GB is already there | install the packages only — **never** re-download |
| `lyrics link  ok` | whisper runtime + weights | nothing |
| `lyrics link  off  … weights on disk` | weights only | `pip install faster-whisper` (or `openai-whisper`) — no download |
| `lyrics link  off  … weights none` | nothing usable | `pip install faster-whisper`, the weights come on first transcription |

If the user does not want to install anything, both chains still work through a local service
or the agent's own ear — see §4.1 and §4.2. Do not treat an `off` chain as a broken skill: it is
an uninstalled optional feature, and saying which one is off is the whole fix.

Token setup follows.

### Connecting

The app hosts the server; **this skill talks to it**. `scripts/mcp.py` is a ~500-line
stdlib-only client that does the handshake, keeps the session, and calls tools. Nothing goes
into a client config, no JSON to edit, no app restart.

Two values come from **SplitJam → Settings → MCP Server**:

| Value | Where | Shape |
| --- | --- | --- |
| endpoint | status row, **Copy** | `http://127.0.0.1:48321/mcp` |
| token | token row, **Copy** | 64 hex chars; sent as `Authorization: Bearer <token>` |

Store the token once — `mcp.py` looks in three places, first hit wins:

```bash
--token <token>              # one call only
$SPLITJAM_TOKEN              # this shell
~/.config/splitjam/token     # persistent, 0600 — use this by default
```

```bash
mkdir -p ~/.config/splitjam
printf %s '<token>' > ~/.config/splitjam/token && chmod 600 ~/.config/splitjam/token

./scripts/mcp.py doctor          # presence, app, protocol, permission, tools, one verdict
./scripts/mcp.py call project_list
```

`doctor` answers "which part is broken" without guesswork; `health`, `tools`, `call` and
`snapshot` are the other subcommands. `call` also writes any returned audio block to
`~/.cache/splitjam/audio/` and prints the path (`--audio-dir DIR` to move it, `--no-audio` to
drop it) — a shell cannot hand an MCP audio block to a model, and that file is what the lyrics
work in §4.1 listens to. If the user's client speaks MCP natively and they would
rather see typed tools in the sidebar, registering the same URL plus an
`Authorization: Bearer <token>` header also works — but it is optional, and this skill never
depends on it.

Common causes, in the order they actually happen:

| Symptom | Cause | Fix |
| --- | --- | --- |
| connection refused | app closed, or the server is off | open the app, keep it running, turn the switch on |
| 401 on every call | token stale (regenerated, or server toggled) | copy the current token again |
| server fails to start, card says the port is taken | a second SplitJam instance, or another process, holds 48321 | quit whatever holds the port, then toggle **MCP Server** off and on — the port is fixed, there is no port setting to change |
| tools listed but every write returns `E_FORBIDDEN` | permission tier is **Read only** | raise it in the card |

The port does **not** roll forward. 48321 is the only port; if it is taken the app reports the
failure instead of silently moving.

## 2. Arguments every tool shares

| Argument | Applies to | Effect |
| --- | --- | --- |
| `project` | almost all | target project; **omit it when the app has exactly one**. Accepts a UUID, a UUID prefix, an exact name, or a unique substring |
| `dryRun` | every writing tool | validate — entitlement, permission and revision checks all run, nothing is written; the result comes back with `"dryRun": true` |
| `expectRevision` | every writing tool | optimistic lock: fail with `E_CONFLICT_REVISION` if the project changed since the revision you read |
| `confirm` | `section_delete` | required in addition to the tier; deleting a section is irreversible |
| `strict` | `track_gain`, `mixer_speed` | refuse instead of clamping at the free-tier limit |
| `noAppPrompt` | any | do not raise the in-app upsell prompt. Undocumented on purpose: it is for agents that already explained the wall, not for hiding it |

There are no global flags, no exit codes and no `--json`: every tool returns the same JSON
envelope as its single text content. `--json` became the default, `--yes` became
`confirm`, `--dry-run` became `dryRun`, `--expect-revision` became `expectRevision`.

## 3. The loop: read → check → write → read back

Before writing, **read the current state** (`project_get`, `track_list`, `beat_get`,
`section_list`, `chord_get`). Take the revision from that read, then write, then read again
to confirm what actually landed. Never guess an id or a track name.

```
project_list            {}                                  → pick the project id
track_list              { project: "<id>" }                  → see gain / pan / mute / fold
track_pan               { project: "<id>", track: "Lead Guitar", value: -0.3,
                          expectRevision: "<rev>" }          → write
track_get               { project: "<id>", track: "Lead Guitar" }  → read back
```

When writing several times to the same project, carry the previous response's `revision`
into `expectRevision`. "Someone changed it between my read and my write" then surfaces as
`E_CONFLICT_REVISION` instead of silently overwriting the user's edit.

## 4. Intent → tool

Tool names are the operation ids with `.` replaced by `_`; some clients prefix them with the
server name (`mcp__splitjam__track_gain`). Arguments are shown as JSON.

| The user says | Call | Notes |
| --- | --- | --- |
| "set the BPM to 92" | `beat_get` → if `mode=automatic`: `beat_mode {mode:"tap"}` → `beat_bpm {bpm:92}` → `beat_get` | changing BPM in automatic mode is refused (`E_MODE`) |
| "put the downbeat at 0.35s" | `beat_get` → `beat_anchor {at:"0.35"}` | automatic mode snaps to the nearest beat and fails with `E_ANCHOR_FAR` if it is too far; tap mode places it freely and rebuilds downbeats |
| "3 beats per bar" | `beat_meter {beatsPerBar:3}` | 2…16 |
| "it speeds up at 0:52" / "the bars restart there" | `beat_get` → `beat_marker_add {at:52}` → `beat_get` | a marker starts a new segment: new bar on beat 1, and its `multiplier` doubles/halves the pulse; read back `actualBPM` (already multiplied) |
| "why does the app think the beat is wrong" | `beat_diagnose` | read-only; returns meter hint, tempo changes, pickup bar, unstable intro, low confidence. Fix with `beat_meter` / `beat_multiplier` / `beat_marker_add`, then re-read |
| "hide the guitar" | `track_fold {track:"stem:guitar"}` | **hides the lane, does not mute**; undo with `folded:false` |
| "mute the bass" / "unmute" | `track_mute {track:"stem:bass"}` / `{muted:false}` | |
| "drums only" | `track_solo {track:"stem:drums"}`; for "drums and bass", solo one and mute the rest | solo takes a single track — do not pretend otherwise |
| "pan the lead guitar 30% left" | `track_pan {track:"Lead Guitar", value:-0.3}` | persisted; survives reopening |
| "set the gain to 1.4" | `track_gain {track:"<track>", value:1.4}` | free tier clamps to 1.0 and returns a `W_CLAMPED` warning |
| "chorus from 1:12 to 1:36" | `section_create {start:72, end:96, title:"Chorus"}` | free tier allows 3 sections; the 4th is refused and raises the upgrade prompt |
| "slow the whole song to 0.8" | `mixer_speed {value:0.8}` | free tier clamps into 0.75…1.0 |
| "down two semitones" | `mixer_pitch {semitones:-2}` | free: ±3 semitones, 2 changes per 30 minutes |
| "show me the drums waveform" | `track_audio_peaks {track:"stem:drums", buckets:800}` | |
| "export 12 to 24 seconds" | `track_audio_slice {track:"stem:drums", range:"12-24"}` | the app renders the WAV and returns it **as an audio content block** in the same result (≤8 MB; below that, one result carries both the envelope and the bytes) |
| "what are the chords" / "write Am on bar 2" | `chord_get` / `chord_note_set {bar:2, text:"Am"}` | the note is anchored to the **bar start in seconds**, not the bar number |
| "what's the chord chart" | `chord_sheet_get` | key, meter, segments, sections, bar notes, display; a soft nudge, never a block |
| "change bar 3 to A" / "delete that chord" / "move it one bar later" | `chord_sheet_patch { ops: [{ action:"rename"\|"move"\|"delete"\|"add", … }] }` | a rename costs one rename credit (5/day, 15/week); move/delete/add only count towards the edit nudge |
| "import this chord chart" / "replace the chords with these" | `chord_sheet_set` | equals the UI's import → **Pro**; a free account gets `E_PRO_REQUIRED` before anything is read |
| "give me the score for the lead guitar" / "扒成谱" | see §4.2 — never a bare `score_get` when the stem has no score | one sentence, whole stem, no interview; **run `score_pref.py show` first** and ask the model question only when `needsAsk` (§4.2.1) |
| "read the score" / "how many bars" | `score_get { detail:"measures" }` | costs **one view credit**; `detail:"outline"` costs the same, only less context |
| "export the score" | `score_export { format:"musicxml"\|"pdf"\|"png" }` | MusicXML is Pro; PDF/PNG is the export quota |
| "give me the lyrics" | `lyrics_get {format:"lrc"}` | read-only; `json` / `lrc` / `plain`. `lrc` returns the sheet **in its own format**, word tags included |
| "find lyrics for this song" | see §4.1 — never a bare `lyrics_search` | the search is step 2 of 7, not the answer |
| "import these lyrics" | `lyrics_import {project:"<id>", text:"<lrc>"}` | replaces existing lyrics; supports `dryRun` / `expectRevision` |
| "shift the lyrics 0.3s later" | `lyrics_offset {delta:0.3}` | exactly one of `offset` (absolute), `delta`, `reset:true` |
| "line 7 is 0.3s early" / "just fix this one line" | `lyrics_get` → `lyrics_line_offset {line:7, delta:-0.3}` | moves **only** that line; neighbours stay, overlap is allowed |
| "which file is this track" | `track_audio_file {track:"<track>"}` | |
| "build a project from this file" / "把这个音频建成项目" | `mcp.py upload <file>` → `project_create { upload, name, model }` → poll `separation_job` | `model: "none"` imports without separating |
| "separate this project" / "跑一下分轨" | `separation_run { project, model }` → poll `separation_job` | only for a project imported with `model: "none"` |
| "split the guitar / brass / sax / vocals out" / "细分一下" | `separation_extension { project, stems }` → poll `separation_job` | Pro (`stem_split_pro`); inputs must already exist |
| "can I use high-precision separation" | `entitlement_get` → `stem_split_pro.allowed` | if not, say it is Pro-only and name the free tiers |
| "how many separations left" | `entitlement_get` → `weekly_separation_limit` | report remaining + `resets_at` |
| "what can you do" | `capabilities` | op list with `requires`, `constraint`, `permission`, `allowed` — cheaper and more accurate than guessing |

### 4.0 Beat grid: diagnose first, then repair with the smallest write

"the beat is wrong" is not one problem. `beat_get` tells you the shape of the grid (`mode`,
`grid.bpm`, `grid.beatsPerBar`, `grid.tempoMarkers`), `beat_diagnose` tells you what looks off,
and then exactly one tool is the right fix:

| `beat_diagnose` says | Fix |
| --- | --- |
| `meterHint` differs from the user's ear | `beat_meter {beatsPerBar:…}` |
| `tempoEvents` (slower / faster / meterShift at t) | `beat_marker_add {at:t}` — optionally `bpm`/`multiplier`; this is "it changes at 0:52" |
| a marker is at the wrong time or wrong speed | `beat_marker_move {id, at}` / `beat_marker_update {id, bpm\|multiplier}` |
| `pickup: true` | move the first beat (`beat_anchor`) — do not delete the pickup bar |
| `intro: true` / `isLowConfidence: true` | say so before rewriting anything; a wrong intro is usually better left as-is than "fixed" into a wrong grid |
| one bar drifts and nothing else | `beat_marker_add` at the drift, then `beat_marker_delete` the old one if it existed |

Four rules that keep this honest:

- **`beat_bpm` does nothing to a grid with markers.** Tap mode keeps its segments; the call
  returns the grid's real `bpm` plus `requestedBPM`, and appends `W_SIDE_EFFECT`. Report both
  numbers instead of claiming the tempo changed.
- **A marker governs its left side too.** The first marker sets the pulse from 0 up to itself;
  every marker starts a new bar on beat 1. Adding one at 0:52 also changes 0:00–0:52.
- **`multiplier` vs `bpm`.** `multiplier` doubles/halves the detected pulse (2 = twice as fast);
  `bpm` is absolute. Read back `actualBPM` — it is what the metronome will click.
- **`beat_reset` deletes every marker** as well as the grid. Snapshot first (§5) if the user
  only wanted the BPM back.

Re-read `beat_get` after every write; the whole chain is in `references/beats.md`.

### 4.1 Lyrics: one sentence in, a finished sheet out

Any of "find the lyrics", "identify this song's lyrics", "搜歌词 / 找歌词 / 识别歌词", "get me
word-by-word", "逐词歌词 / 卡拉OK歌词 / 歌词打轴", or "the lyrics are out of sync" is **one job
with one default chain**. Do not interview the user about the source, the result or the
format — the choices are already made. Five routes, in order, stop at the first that lands
word-level.

**The app has no ASR — transcribing is your job.** It gives you the isolated vocal stem and
takes back whatever lyrics text you write.

| Route | When | Cost |
| --- | --- | --- |
| L0 | `lyrics_get` already has `wordCount > 0` | one call — report, do not replace |
| L1 | `lyrics_search` returns `wordEnhanced` / `wordStandard` | two calls |
| L2 | catalog has the words at line level → **keep its text, time it yourself** from the stem | a few audio calls |
| L3 | nothing usable online → transcribe the vocal stem (local recogniser first, own ear as fallback) | one 60 s slice per minute; a model download only when none is on disk |
| L4 | no audio path at all (client drops audio blocks) and nothing online is timed | honest line-level, say why |

```text
lyrics_get    { format: "json" }
lyrics_search { project: "<id>", limit: 10 }
lyrics_search { project: "<id>", index: <best> }        # text + detectedFormat
track_audio_slice { track: "stem:vocals", range: "0-60", mono: true }   # 60 s, 2 s overlap
lyrics_transcribe.py --discover                         # L3: service / model on disk / download
lyrics_transcribe.py --audio <dir> --stem vocals --out <lrc>           # L3: the sheet
lyrics_import { project: "<id>", text: "<lrc>", dryRun: true }          # only when replacing
lyrics_import { project: "<id>", text: "<lrc>" }
lyrics_get    { project: "<id>", format: "json" }       # verify wordCount / format
lyrics_offset { project: "<id>", delta: -0.4, expectRevision: "<rev>" } # only if timing is off
```

- **Try the local recogniser before using your own ear.** `scripts/lyrics/lyrics_transcribe.py
  --discover` settles it cheapest first: a recogniser already answering on this machine → the
  weights already on disk (reused where they lie) → only then one download. Say which one in a
  clause ("用本机已有的识别服务" / "复用已下载的模型，不重新下载"), never quote the model name,
  and never fetch a second copy when `requiresDownload` is false. `--apply` imports the result
  and reads the counts back.
- **Word-level is the default output, and the report names its provenance** — `searched`,
  `transcribed locally`, `transcribed by the agent`, or `catalog text, agent-timed`.
- **Slices are capped at 8 MiB inline**: 60 s mono is safe (~5.3 MB), 2 minutes is not. Overlap
  consecutive slices by 2 s, drop the duplicated seam line, and add the slice start to every
  local time. `mcp.py call` writes the WAV to `~/.cache/splitjam/audio/` and prints the path —
  that file (or the native `audio` block) is what you listen to.
- **Line times come from the transcriber, word times are computed.** Distributing a line across
  its characters is the baseline; snapping the starts to `track_audio_peaks` is the upgrade.
  The report says `aligned`, never "recognised syllable by syllable".
- **Never fabricate a line-level sheet into word tags** to make `wordCount` non-zero, and never
  silently replace hand-timed lyrics (existing `wordCount > 0` + no "redo / replace" in the
  request → report and stop).
- **Match the recording, not just the title.** Rank results by duration first (≤5 s off the
  project's), then exact title (skip `live` / `cover` / `remix` / `instrumental`), then source.
- **One offset correction per session.** "0.4 s late" means the words move earlier:
  `delta: -0.4`. Two rounds means the time base is wrong — re-check the slice start instead.

Report four lines: what landed (format, line count, word count), the project, where the words
and the timing came from, the undo. Full decision tables, the word-level grammar, the slicing
budget, the timing recipe and the failure branches live in `references/lyrics.md`.

### A prompt copied from the app's empty lyrics panel

When a project has no lyrics, the app offers a copyable prompt. It starts "Use the `splitjam`
skill …" and carries a `Project:` line with a quoted name, an optional `id <UUID>` and an
optional duration. **Treat it as this same job, not as a new specification** — those lines
only supply the target project; they deliberately do not restate the chain, the word-level
grammar or the slice budget.

- `id <UUID>` → pass that UUID as `project` on every call. No id (a prompt copied on
  iPhone) → `project_list`, then match by exact name; duration breaks ties. The phone and
  the Mac keep separate libraries with different ids, so never carry an iPhone id across and
  never ask the user for one.
- Run the chain above **as written**: `lyrics_get` first, then `lyrics_search`, then the
  vocal stem. Do not start at `project_get` + `track_audio_slice` because an older prompt
  spelled out tool calls — that skips the catalog routes L1/L2 and forces a full transcription.
- End with `lyrics_import` writing word-level lyrics into that project, then verify and
  report. If the app is not running or the server is off, say so per §5; nothing was modified.
- If this client has no `splitjam` skill, the prompt asks for it — install per §1 first.

### 4.2 Scores and chord charts: one stem in, a written score out

"Give me the score for the lead guitar" / "把这轨扒成谱" / "read the score" / "import this chord
chart" are **one job each**, with the choices already made. Details, field tables and failure
branches live in `references/scores.md`.

**Reading and writing a score.** `score_list` (free) → `score_get` (**one view credit per task**)
→ write → `score_export` if they want a file. Verify a write from its own `revision` /
`noteCount` / `barCount`; **never read the score back** — the UI does not either, and that second
read spends another credit.

```text
score_list   { project: "<id>" }                                  # free: which stems have a score
score_get    { project: "<id>", track: "stem:leadGuitar",
               detail: "measures" }                               # the only read in the task
score_set    { project: "<id>", track: "stem:leadGuitar", mode: "document",
               document: <the .score.json>, source: "external", dryRun: true }
score_set    { … same, dryRun removed … }                         # keep the revision it returns
score_export { project: "<id>", track: "stem:leadGuitar", format: "musicxml" }
```

A file a human hands over (a MuseScore export, an old `.musicxml`) goes in as
`mode: "musicxml"` — same tool, different input. Anything this chain produced itself goes in as
`document`, because it already has bars and must not be re-quantised.

#### 4.2.1 Who transcribes — ask once, then remember

Transcribing a stem is done by **one of two ears**, and the choice belongs to the user:

| Route | Who listens | When it is the default |
| --- | --- | --- |
| **strong** | a stronger model the user already runs (GPT-6.3 and the like) — it reads the stem audio itself and writes the notes | the user said so |
| **local** | `scripts/score/` runs the sheet model on this machine | the user said so, or no stronger model is in use |

**Before the first score job, run this — it is the whole gate:**

```bash
./scripts/score_pref.py show          # {"needsAsk": true|false, "route": "strong"|"local"|null, …}
```

- `needsAsk: true` → ask the user **once**, in this order, and nothing else:
  1. "你现在用的是不是类似 GPT-6.3 这种更强的模型？"
  2. only if yes: "要不要优先用这个模型本身来听这段音频扒谱？它通常比本地 sheet 模型更准。"

  Then record the answer and work:

  ```bash
  ./scripts/score_pref.py set --strong-model "GPT-6.3" --prefer strong   # yes + yes
  ./scripts/score_pref.py set --strong-model "GPT-6.3" --prefer local    # yes + no
  ./scripts/score_pref.py set --no-strong-model                          # no
  ```

- `needsAsk: false` → **do not ask again**; use `route` as the default for this job. It is also
  `true` after a skill version bump (the record carries `askedAtSkillVersion`), which is exactly
  the "ask again after this skill updates" the user asked for.
- **A per-run override is not a re-record.** "这次用本地的" / "这次用 GPT-6.3" changes this job
  only. Only "以后都用 X" is a `score_pref.py set`. `score_pref.py clear` forgets the answer, and
  `show --brief` is the one line to quote in a report.
- The question is about **score transcription only**. Lyrics, beats, mixing and chord charts
  never trigger it.

#### 4.2.2 Route "strong" — the model listens to the stem itself

The app has no ASR, so the audio has to reach *the model*. Take it from MCP, listen to it, write
back note events — nothing is uploaded anywhere else.

```text
① score_list                          → no score → transcribe
② score_pref.py show                  → route: "strong"
③ track_audio_file                    → the stem must exist (E_NOT_FOUND = never separated)
④ track_audio_slice × N               → 80 s, mono, contiguous (native audio block, or the WAV
                                        mcp.py wrote to ~/.cache/splitjam/audio/)
⑤ listen, and write notes as { start, end, midi } in **project seconds**
⑥ score_set { mode: "events", source: "ai", events: [...], dryRun: true }
⑦ score_set { … dryRun removed … }    → ⑧ verify from ⑦ (noteCount / barCount / revision)
```

- **The audio must actually arrive.** A native MCP client puts the `audio` content block in
  context; the CLI path writes the WAV and prints its path — read that file with a model that
  accepts audio. If neither works, say so plainly and fall back to the local route: **never
  write notes nobody heard**.
- **Absolute time = slice start + what was heard in that slice.** Contiguous slices, no overlap;
  a duplicated note at a seam is a wrong score, not a harmless extra.
- **`mode: "events"` is the right mode here** — the app quantises the notes against the
  project's own grid and keeps chords and lyrics its own. Hard limits, all enforced by the app:
  `start < end`, MIDI 0…127, every note inside the requested `range` (±1 s), and at most 8 notes
  per second of range (never fewer than 120). Over the cap → split the range; do not thin notes
  silently.
- **A project with no beat analysis still writes** — the app falls back to its own defaults
  (120 BPM, 4 beats per bar, evenly spaced bars). Say that in the report instead of claiming it
  followed the song's grid.
- **Write `source: "ai"`.** The document carries no model name; the report may say the notes came
  from the stronger model the user chose.
- **Drums still have no score**, on either route.

#### 4.2.3 Route "local" — the sheet model on this machine

**When there is no score yet** — transcribe it yourself, locally:

```text
① score_list                         → no score → transcribe
② ss2_transcribe.py --discover       → service running / model on disk / download needed
③ track_audio_slice × N              → 80 s slices, mono, in order (~/.cache/splitjam/audio/)
④ scripts/score/ss2_transcribe.py    → slices → MusicXML + .score.json (background; minutes)
⑤ scripts/score/score_merge.py       → merge with the app's melody/chords
⑥ score_set --mode document --dryRun → ⑦ score_set --mode document → ⑧ verify from ⑦
```

- **Look before you download.** Step ② settles it, cheapest first: a recogniser already
  answering on this machine → the model already on disk (reused where it lies) → only then a
  download. Say which one in a clause ("用本机已有的识别服务" / "复用已下载的模型，不重新下载").
  A second download while a model exists is a bug: run `--discover`, it lists every URL probed
  and every directory scanned, then point at the right one with `--head-path` /
  `--backbone-path` or `SPLITJAM_SS2_MODELS`.
- **Whole stem by default.** ≤5 minutes: do not ask about the range. >5 minutes: ask **once**
  ("whole thing, or a section first?"). Never ask about BPM, key or meter — the project has them.
- **Slice at 80 s, never 90.** 8 MiB is the inline cap; at 48 kHz, 90 s already exceeds it and
  comes back as text instead of audio.
- **Say the cost before starting**, in minutes, without promising a fixed number: it is an
  offline batch job, not a second-long call. Run it in the background and report when it lands.
  `--discover` already told you whether that includes a ~1.4 GB first download — mention it
  **before** it starts, not after.
- **Chords stay the app's.** A transcription supplies melody; the chord track, bar notes and
  lyrics are re-attached by the app from `chordSegments`. Report `provenance: merged` and say
  which notes were added.
- **Drums have no score.** Neither side transcribes them; the score panel routes drums to Drum AI.

**Chord charts.** `chord_sheet_set` = the UI's *import* = Pro. `chord_sheet_patch` = the UI's
*edit mode* = free, and a rename costs a rename credit. Bulk-loading a chart for a free account
fails immediately — that is the same wall the UI puts up, not a bug to route around.

Report four lines: what landed (stem, range, note/bar count, key), where it came from
(`app recognised` / `AI transcription` / `merged` — **never a model name**), the cost in minutes,
and the undo (`score_delete` + re-recognise). Add one clause naming the route that ran
(`strong` / `local`) — the user chose it and may want to change it for the next run.

### 4.3 Projects that do not exist yet, and stems that do not exist yet

Three writes create real work, and all three are **jobs, not instant results** — they
arrived in **SplitJam 2.4.1 (BUILD 343)**, so a 57-tool build has none of them:

| Op | What it does |
| --- | --- |
| `project_create` | imports one audio/video file as a new project, and optionally separates it in the same run |
| `separation_run` | separates a project that was imported without separation (`model: "none"`) |
| `separation_extension` | refines a separated project into instrument sub-stems |

```text
mcp.py upload "song.wav"                                  → upload id
mcp.py call project_create upload=<id> name="Song" model=6-stem stems="brass,saxophone"
mcp.py call separation_job id=<job>                       → stage / progress / projectId
mcp.py call separation_extension project=<id> stems="bowedStrings" quality=fast
mcp.py call separation_cancel id=<job>                    # only if the user asks
```

- **Audio gets in by upload, not by path.** The app is sandboxed: it cannot read
  `~/Documents/...` even though the agent can. `mcp.py upload` POSTs the bytes to `/v1/upload`
  (same port, same token) and prints an id; pass that id as `upload`. `path` works only for
  files the app already sees — and the sandbox blocks `open()`, not `stat()`, so a path can
  look fine in `dryRun` and still fail on the real call; trust the upload channel instead.
  An upload is consumed by the import that uses it.
- **64 MB per file.** A full-length lossless WAV does not fit; trim it first. Over the limit
  the transport answers `413` with `E_INVALID_ARG` and writes nothing (`mcp.py upload` refuses
  it client-side with the same message). This is a transport limit, not a plan limit — Pro
  does not lift it.
- **One separation at a time.** A second `separation_run` / `separation_extension` while a job
  is running returns `E_BUSY`: nothing is queued and nothing is started. Batch work is a loop —
  start, poll `separation_job` until it settles, then start the next one.
- **Refinement keys are what the user says, not model names**: `leadRhythm`, `acoustic`,
  `bowedStrings`, `synth`, `brass`, `saxophone`, `backVocal`, `maleFemale`, `guitarExtract`.
  `quality: "precise"` adds the extra model for lead/rhythm (slower, better separation).
  A job payload echoes the plan back as `requestedStems`, so one `separation_job` response
  tells you what was asked for and what actually landed (`stems`).
- **Inputs must already exist.** brass / saxophone / bowedStrings / synth read `other`,
  backVocal / maleFemale read `vocals`, acoustic and leadRhythm read `guitar`. A 4-stem project
  has no guitar, so it cannot give you `acoustic` — the tool says which input is missing instead
  of running an empty pass. This is the whole reason `6-stem` is the default.
- **Free-plan limits are the app's own, in the app's order**: 3 imports per window
  (`draft_trim_limit`), then 3 separations per 7 days (`weekly_separation_limit`), then Pro for
  high-precision / guitarist / any refinement (`stem_split_pro`). `E_PRO_REQUIRED` with
  `reason=quota` carries `limit.free/used/remaining/resetsAt`; a blocked call changes nothing and
  the app shows its own upgrade prompt. Do not retry, do not split one job into smaller ones.
- **A missing model is `E_MODEL_MISSING`, not a silent download.** Name the model and the size,
  and tell the user to fetch it in Settings → Models. Nothing was started.
- **The app shows what it is doing.** A finished separation opens the project in the player; that
  is expected, not a bug to apologise for.
- **A finished job's `revision` is already stale on a fresh import.** Importing triggers
  beat analysis, so the revision a `project_create` payload carries differs from the one
  `project_list` reports a second later. Read the revision again before passing
  `expectRevision`; do not reuse the job's value in a follow-up write.
- Report four lines: what landed (project, stems, model), where it came from (`imported` /
  `separated` / `refined`), how long the job took, and the undo. The undo is honest: this build
  has no `project.deleted` tool, so removing a project is a user action in the app; a refinement
  can only be added to (hiding it is `track_extension` with `visible: false`).

### 4.4 Project and track references

**Project**: full UUID → UUID prefix → exact name → unique substring. Omit it when only one
project exists. Ambiguity returns candidates (`E_INVALID_ARG` with a hint) instead of picking
one — writing to the wrong project costs more than one extra call.

**Track**: `stem:drums` or the track name, case-insensitive and tolerant of spaces, hyphens
and underscores (`lead-guitar`, `LeadGuitar`, `stem:Lead Guitar` all resolve the same way).
Only the fixed `Stem` names resolve; `stem:guit` is not a prefix match and returns the list
of valid names. The recording track is read-only.

## 5. What to say when blocked

Every tool returns the same envelope — `{ ok, requestId, result, error, warnings, revision,
schemaVersion }` — and a business failure arrives with `isError: true` (not as a JSON-RPC
error, so the code is always visible). Branch on `error.code`:

| Situation | What to say |
| --- | --- |
| nothing answers / connection refused | "SplitJam is **not running** (nothing is listening on 127.0.0.1:48321), so I cannot operate it. Open the app, turn on **Settings → MCP Server**, and I will retry — nothing was modified." **Never say "I will open it for you"** |
| `401` on the handshake | "The MCP server rejected the token. Copy the current token from **Settings → MCP Server** again (regenerating it invalidates the old one), update `~/.config/splitjam/token`, then retry. Nothing was modified." |
| `E_SCHEMA` | "This client and the app speak different automation schemas. Update whichever is older, then retry. Nothing was modified." |
| `E_FORBIDDEN` | "SplitJam's permission is too narrow for this call — **Read only** blocks every write, and deleting needs **Edit + delete**. Ask the user to raise Permission in **Settings → MCP Server**. This is not a paywall: do not suggest upgrading, and nothing was modified." |
| `E_PRO_REQUIRED` + `reason=entitlement` | "This (high-precision separation / multi-stem export / a 4th section) is a Pro feature and this account has no Pro entitlement. The app has already shown its upgrade prompt. **Do not quote prices, do not push, do not buy for them.**" |
| `E_PRO_REQUIRED` + `reason=quota` | "The free quota is used up (3 separations per 7 days / 3 sections / 3 slices per hour). Next available at X, or Pro lifts the limit." |
| `E_PRO_PENDING` + `gate` | "The app is showing an upgrade prompt — pick upgrade, restore purchase, or close. I will wait 30 seconds and continue by myself if you upgrade." Then `gate_wait`: `purchased` → replay the same call unchanged, `denied` → "you closed it, nothing was changed", `expired` → ask whether to retry. **There is no "continue once" option; do not look for one** |
| `E_INVALID_ARG` on a score write | The score payload failed validation (no notes, `start >= end`, MIDI outside 0…127, a note outside the range, or over the per-second note ceiling). The message names the offending item — quote it, do not resend the same payload. (There is no `E_INVALID_SCORE`; the app reports these as `E_INVALID_ARG`.) |
| `E_NO_BEAT_GRID` | Raised by the **beat and section** tools, not by `score_set`: "this project has no automatic beat grid to snap to — set the BPM / downbeat first". A `score_set --mode events` write never raises it; without an analysis the app falls back to 120 BPM and 4 beats per bar, so say that instead of claiming the notes were quantised to the song's grid. |
| `E_ENTITLEMENT_UNKNOWN` | "**The purchase state for this account could not be read** (offline or the store service unavailable), so this cannot run. **That does not mean you have to pay.** Retry after `entitlement_refresh`." |
| `E_CONFLICT_REVISION` | Report the current revision, re-read with `project_get`, then write again. Do not blindly replay the same call. |
| `E_APP_NOT_FOREGROUND` | Only `entitlement_restore` needs the app in front. Ask the user to bring it forward, then retry. |
| `E_LYRICS_SOURCE` | The online lyrics source failed (`lyrics_search`). Say it is a network/source problem, not a paywall; check the connection, try another `source`, or import text directly. Nothing was written. |
| `E_BUSY` / `E_CANCELLED` / `E_MODEL_MISSING` / `E_NO_BEAT_GRID` | Translate honestly and name the in-app action that fixes it. |

## 6. How to report back

Four lines are enough:

```
done       set "Lead Guitar" pan to -0.3 (30% left)
project    Midnight Drive (a1b2c3d4)
state      revision 7f3a91c2 · written to disk, still there after reopening
undo       track_pan { track: "Lead Guitar", value: 0 }
```

For a score or chord-chart job, add one line — where the content came from:

```
provenance app recognised · AI transcription · merged (melody added here, chords from the app)
```

Undo is the inverse call, quoted so the user can run it themselves. Do not paste large JSON
blobs at the user — the envelope is for you, the four lines are for them. If a warning came
back (`W_CLAMPED`), the report must carry both numbers: "you asked for 1.4, the free tier
caps at 1.0, 1.0 was written".

## 7. Not supported in this version (2.4.5)

These exist in the catalog as `implemented: false`, so they are **not exposed as tools**.
Say so instead of improvising:

- mix / stem export, audio-to-MIDI, user track creation, nested tracks, asset replacement —
  import and separation **are** supported now (`project_create`, `separation_run`,
  `separation_extension`)
- project deletion and stem compression — still app-only (`project.delete` / `project.compress`
  are not implemented)
- transcription inside the app — there is no ASR in the app and no agent-triggered recogniser
  **inside it**. Transcribe outside it instead: `track_audio_slice` hands out the stem, and
  `scripts/lyrics/` (service → weights already on disk → one download) or your own ear turns it
  into lyrics, which `lyrics_import` writes back. Lyrics: §4.1. Score: §4.2 — the local sheet
  model, or the stronger model the user chose, which listens to the same slices
- chord recognition from audio — only the in-app button triggers it. Reading and **editing** an
  existing chart does work (`chord_sheet_get` / `patch` / `set` / `export`); what is missing is
  "listen to this stem and produce a chart"
- PDF/PNG rendering of a score outside `score_export` — the app renders it
- playback transport (play / pause / seek) and recording capture
- beat re-analysis — the in-app analysis button only. The agent-side remedy is **not** a re-run:
  it is `beat_diagnose` to say what is wrong, then `beat_marker_*` to repair it by hand (§4.0)

`capabilities` is the authority: anything not in `tools/list` cannot be called.

**Version skew is normal, and it has one correct answer.** This skill documents schema 3 with
81 tools on SplitJam 2.4.5 (BUILD 378), but the installed app decides what exists. Read
`toolCount` once — `ping`, `project_list`, `scripts/mcp.py doctor`, or `scripts/preflight.py`
all report it. Per-tool "since which version" lives in `references/versions.md`.

| `toolCount` | Build | What it means | What to do |
| --- | --- | --- | --- |
| 81 | **2.4.5, BUILD 378** | this build: everything, incl. `beat_diagnose`, `beat_marker_*`, `lyrics_line_offset` | work normally |
| 75 | 2.4.5, BUILD ≤ 377 | has `score_method_*`, no tempo-marker tools, no `beat_diagnose`, no `lyrics_line_offset` | a wrong grid can only be corrected globally (`beat_bpm` / `beat_anchor` / `beat_mode`); per-line lyrics can only be shifted with the global `lyrics_offset` |
| 73 | 2.4.2 – 2.4.4 | no `score_method_*`; everything else in the score/chart/separation chain is there | skip §4.2's method row |
| 62 | 2.4.1, BUILD 343 | no `score_*`, no `chord_sheet_*`, no `gate_*` | separation chain works as written; skip §4.2 |
| 57 | 2.3.x | **no `separation_*` and no `project_create`** | import and separation are UI-only there: say so instead of improvising |
| other | not this skill's contract | treat as unknown and report the number | |

Calling one of the missing tools returns `E_UNSUPPORTED` with `Unknown tool "<name>"` — that is
a version gap, not a bug in the request and not something to retry with different arguments.
Never invent a score result when the tool is absent: the honest report is "this build has no
score tools; update SplitJam and I will transcribe the stem".

## 8. References

- `references/tools.md` — all 81 tools of this build grouped by category, with parameters
- `references/versions.md` — **which app version introduced which tool**; the version timeline
  (2.1.0 → 2.4.5) and all 81 tools grouped by the build that first shipped them
- `references/contracts.md` — transport, auth, permission tiers, envelopes, error codes, warnings, revisions
- `references/tracks.md` — reference resolution, gain clamping, fold vs mute
- `references/beats.md` — the four beat layers, the tempo-marker model, the traps and the diagnose→fix table
- `references/lyrics.md` — the whole lyrics chain: what is possible, how to pick a result, the two word-level grammars, the estimation recipe, offset semantics, failure branches
- `scripts/lyrics/` — the local transcription chain: `--discover` (service → weights on disk → one download), slice time base, enhanced-LRC writer, `--apply` through `lyrics_import`. Setup and contracts: `scripts/lyrics/README.md`
- `references/scores.md` — the score and chord-chart chain: both data models, the read/write decisions, the entitlement table copied from the UI, gates, the view-credit rule, MusicXML limits, the transcription chain and the merge policy
- `scripts/score_pref.py` — which model transcribes a score: `show` (does it need asking?), `set`, `clear`; re-asks by itself after a skill version bump. Stdlib only, touches nothing but `~/.config/splitjam/score-model.json`
- `references/recipes.md` — copy-paste playbooks (retime a song, cut sections, start from scratch, transcribe a stem, import a chord chart)
- `scripts/preflight.py` — what works on this machine, in one screen (files, python, app+token, both recognition chains); stdlib only, downloads nothing
- `scripts/doctor.sh` — one-shot health check translated into plain language
- `scripts/snapshot.sh` — save a JSON snapshot of a project before changing it
- `scripts/gen-tools.sh` — regenerate `references/tools.md` from a running app
- `scripts/gen-tools-from-source.py` — the same file from the Swift catalog, for when the
  app in the Dock is older than the source tree (the check in `gen-tools.sh` refuses to
  publish a shorter list, because that is how a new tool disappears from the docs)
- `scripts/gen-versions.py` — regenerate `references/versions.md` from the app repo's git
  history (`SPLITJAM_REPO=…` to point at another checkout)
- `scripts/mcp.py` — the caller behind those three; `health` / `tools` / `call` / `snapshot`
- `scripts/score/` — the local transcription chain (`score_engine.py` decides service → model on disk → download, `ss2_transcribe.py` → MusicXML, `score_merge.py`, `chord_from_app.py`); setup, models and licence live in its own `README.md`
