# Playbooks

Each playbook is a complete chain, including the failure branches. Arguments are JSON as a
tool would receive them; `project` is omitted in a single-project setup.

## A. Build a practice version from scratch

Goal: 92 BPM, downbeat at 0.35 s, keep drums and bass, cut one chorus section.

```
ping                                                  # 1 precondition: server up, token ok
project_list          {}                              # 2 find the project id
project_get           { project: "<id>" }             # 3 tracks, and whether a grid exists

beat_get              { project: "<id>" }             # 4 check mode
beat_mode             { project: "<id>", mode: "tap" }
beat_bpm              { project: "<id>", bpm: 92 }
beat_anchor           { project: "<id>", at: "0.35" }
beat_get              { project: "<id>" }             # 5 verify applied.bpm

track_mute            { project: "<id>", track: "stem:guitar" }
track_mute            { project: "<id>", track: "stem:vocals" }
# mute the rest the same way; do not fake multi-solo

section_create        { project: "<id>", start: 72, end: 96, title: "Chorus" }
project_get           { project: "<id>" }             # 6 final revision for the report
```

Failure branches:
- step 4 shows `mode` already `tap` → skip the mode call;
- `beat_bpm` returns `E_MODE` → still in automatic mode, go back one step;
- `beat_anchor` returns `E_ANCHOR_FAR` → the time is too far from a beat; pick a closer one
  or stay in tap mode;
- `section_create` returns `E_PRO_REQUIRED` → **stop**, report per §5 of SKILL.md, never
  delete existing sections to make room.

## B. Cut several sections

```
beat_get        { project: "<id>" }                                   # bar length = 60/bpm*beatsPerBar
section_list    { project: "<id>" }                                   # how many are used (free tier: 3)
section_create  { project: "<id>", start: 72, end: 84, title: "Chorus 1", dryRun: true }
section_create  { project: "<id>", start: 72, end: 84, title: "Chorus 1" }
```

Always `dryRun` first. Overlapping sections are neither merged nor rejected — compute the
ranges yourself and mention any overlap in the report so the user is not surprised later.
Deleting is different: `section_delete` needs `confirm: true` **and** the Edit + delete tier.

## C. Mixer-only changes

```
track_list    { project: "<id>" }
track_pan     { project: "<id>", track: "Lead Guitar", value: -0.3 }
track_gain    { project: "<id>", track: "stem:drums", value: 1.4 }
track_get     { project: "<id>", track: "Lead Guitar" }
```

When `track_gain` returns `W_CLAMPED`, the report must carry both numbers: "you asked for
1.4, the free tier caps at 1.0, 1.0 was written". Never say "set to 1.4".

## D. Export a slice for an external tool

```
track_audio_file   { project: "<id>", track: "stem:drums" }               # does the asset exist
track_audio_peaks  { project: "<id>", track: "stem:drums", buckets: 800 }
track_audio_slice  { project: "<id>", track: "stem:drums", range: "12-24" }
```

At most 300 seconds per call, 8 MB inline. For a whole song, state the plan first ("N
slices, each X long"), then do it. The WAV arrives as an `audio` content block; `file` and
`path` in the envelope are names inside the app's container, not a path you can open.

## E. Handling a free-tier wall

```
entitlement_get   {}
# look at weekly_separation_limit / stem_split_pro / multi_stem_export / multiple_sections
section_create    { project: "<id>", start: 0, end: 10, title: "A" }
# if it returns E_PRO_REQUIRED
entitlement_get   {}          # confirm reason: entitlement or quota
```

Then do exactly one thing: state the conclusion and stop.

- `entitlement` → "this is a Pro feature, the app already showed its prompt, retry after
  upgrading"
- `quota` → "the free quota is used up, next available at X"

No retrying with different parameters, no splitting one operation into several to dodge a
limit, no pushing the upgrade.

## F. Revision conflict

```
track_pan    { project: "<id>", track: "stem:bass", value: 0.2, expectRevision: "7f3a91c2" }
# E_CONFLICT_REVISION; error.hint carries the current revision
project_get  { project: "<id>" }          # re-read and see what changed
# write again with the new revision
```

A conflict means someone changed the project after your read — usually the user, in the UI.
Do **not** drop `expectRevision` and write anyway; that overwrites their edit.

## G. "Find the lyrics" — one sentence, finished sheet

The user says "帮我找这首歌的歌词" / "identify the lyrics" / "I want word-by-word". No
questions back: the defaults below are the answer. Target output is **word-level** — from the
catalog when it has word tags, otherwise written by you from the vocal stem. Line-level is
what you report when no audio path exists at all, and you say why.

```text
ping                                                          # 0 server alive
project_list         {}                                       # 1 which project (omit project when one)
lyrics_get           { project: "<id>", format: "json" }      # 2 L0: wordCount > 0 → report, stop
lyrics_search        { project: "<id>", limit: 10 }           # 3 L1: name = query, duration = anchor
lyrics_search        { project: "<id>", index: 3 }            # 4 text + detectedFormat

# --- L2 / L3: no word tags anywhere — local recogniser first, your own ear second ---
track_audio_file     { project: "<id>", track: "stem:vocals" }          # 5 the stem must exist
track_audio_slice    { project: "<id>", track: "stem:vocals",
                       range: "0-60", mono: true }                      # 6 WAV path printed on stdout

scripts/lyrics/lyrics_transcribe.py --discover                          # 6b service / disk / download
scripts/lyrics/lyrics_transcribe.py --audio ~/.cache/splitjam/audio \
    --stem vocals --out <lrc>                                           # 6c the sheet (J)

track_audio_peaks    { project: "<id>", track: "stem:vocals",
                       buckets: 9600 }                                  # 7 optional: snap onsets

lyrics_import        { project: "<id>", text: "<lrc>",
                       dryRun: true }                                   # 8 only when replacing
lyrics_import        { project: "<id>", text: "<lrc>" }                 # 9 write, keep revision
lyrics_get           { project: "<id>", format: "json" }                # 10 verify wordCount
lyrics_offset        { project: "<id>", delta: -0.4,
                       expectRevision: "<rev>" }                        # 11 only if timing is off
```

Decision table — already answered, do not ask:

| Fork | Take |
| --- | --- |
| project already has `wordCount > 0` | report it (`lines`, `words`, `offset`) and stop. Replace only on "redo / replace / another version" |
| project has line-level lyrics, user wants word-level | replacing is allowed — that is an upgrade, still `dryRun` first |
| project name is "Untitled" / "demo 3" | ask for **track + artist** once (the only unavoidable question), then search with those two fields |
| several results, same title | closest `duration` wins; ≤5 s off the project, skip `live` / `cover` / `remix` / `instrumental` |
| `detectedFormat: "lrc"` | one more pass: `source: "karalyr"`, then `index` on results 1–2. Still no word tags → **keep that text as the transcript** and time it from the stem (§4 of `lyrics.md`) |
| `detectedFormat: "plainText"` | no timing at all — usable as a transcript for L2, never imported as-is while a stem exists |
| no usable result (`E_LYRICS_SOURCE`, or nothing matches) | L3: transcribe the vocal stem yourself, then time it |
| the client cannot take audio blocks | L4: line-level, or hand-built timing if the user insists — and the report says which |
| `E_NOT_FOUND` from `track_audio_file` | the project was never separated; that happens in the app, no MCP call creates stems |
| `E_LYRICS_SOURCE` | read `statuses`, report network not paywall, retry once or switch `source`, or ask for the LRC text |
| user says "0.4s late" | `delta: -0.4` (words move earlier). One correction only |

Failure branches:
- `E_FORBIDDEN` → permission tier is Read only; the user raises it, nothing was written;
- `E_CONFLICT_REVISION` → `project_get`, then re-import with the fresh revision — do not drop
  `expectRevision` and write anyway;
- import returns `wordCount: 0` although the text had word tags → the tags were malformed
  (see `lyrics.md` §1: word standard needs ≥2 tags per line, enhanced needs `<mm:ss.xx>`),
  fix the text and re-import; do not report success.

Slicing budget for L2 / L3 — state it before you start on a long song:

```
duration 240s → 5 slices: 0-60, 58-118, 116-176, 174-234, 232-240
each call : mono: true · ~5.3 MB · printed as ~/.cache/splitjam/audio/<id>_vocals_<range>_mono.wav
merge     : absolute time = slice start + local time; drop the duplicated seam line
```

Never exceed 60 s or drop `mono` — 8 MiB of raw WAV is the inline cap, and an oversized slice
comes back as a text note instead of audio, which reads like a silent failure.

Exporting instead of importing:

```
lyrics_get { project: "<id>", format: "lrc" }   # sheet in its own format — word tags survive
```

Search results can belong to a different recording (live, remaster, different take). When the
whole sheet is uniformly off, adjust once with `lyrics_offset { delta: … }`; when the drift
grows through the song, the sheet is for another take — re-search by duration rather than
rewriting every line.

## H. "Put the lead guitar into a score" — one sentence, finished MusicXML

Target: notes for that stem written into the App, chords taken from the App's own chart, and
MusicXML only when the user asks for a file. **Step 0 decides who listens** — a stronger model
the user already runs, or the local sheet model — and that choice is recorded, not re-asked.

```text
ping
project_list      {}                                   # project (omit when there is one)
project_get       { project: "<id>" }                  # stem names, duration, existing grid
score_list        { project: "<id>" }                  # already recognised? this becomes a replace
beat_get          { project: "<id>" }                  # which grid will quantise the notes

# 0. the one question, once per skill version
python3 scripts/score_pref.py show
# → "needsAsk": true   → ask: (a) do you run a stronger model such as GPT-6.3?
#                              (b) if yes — should it listen to the stem instead of the local model?
#                        then record it and continue:
#                        score_pref.py set --strong-model "GPT-6.3" --prefer strong | local
#                        score_pref.py set --no-strong-model
# → "needsAsk": false  → use "route": "strong" | "local"; do not ask again
```

### H.1 Route `local` — the sheet model on this machine

Transcription runs on the user's machine under `scripts/score/`, so there is one long step in
this chain — say that once at the start, not every minute, and never promise how long it takes.

```
# before slicing: which recogniser would run on this machine? downloads nothing, decodes nothing
python3 scripts/score/ss2_transcribe.py --discover
# → "engine": "service"      a recogniser is already up; nothing to load
# → "engine": "local-model"  head + encoder already on disk; nothing to download
# → "engine": "download"     genuinely nothing here; ~1.4 GB, say so before starting

track_audio_file  { project: "<id>", track: "stem:leadGuitar" }
track_audio_slice { project: "<id>", track: "stem:leadGuitar", range: "0-80", mono: true }
track_audio_slice { project: "<id>", track: "stem:leadGuitar", range: "80-160", mono: true }
# … one call per 80 s, contiguous ranges: 0-80, 80-160, … never overlapping, because the
# slices are concatenated end to end and an overlap would shift every bar after it

# local, one command: slices are concatenated in natural name order. Many stems share the
# audio directory, so --stem also filters the files whose names mention it.
python3 scripts/score/ss2_transcribe.py \
  --audio ~/.cache/splitjam/audio --stem leadGuitar --range whole \
  --out ~/.cache/splitjam/scores/<project>_leadGuitar.musicxml

score_set { project: "<id>", track: "stem:leadGuitar", mode: "document",
            document: <the .score.json>, replaceAll: true, dryRun: true }
score_set { project: "<id>", track: "stem:leadGuitar", mode: "document",
            document: <the .score.json>, replaceAll: true }
# verify from the write's return value (noteCount, measures, warnings) — do not score_get again
```

### H.2 Route `strong` — the model listens to the stem itself

Same slices, no download, no batch job: the audio goes to the model, the notes come back as
events. Details and limits: `references/scores.md` §13.

```
track_audio_file  { project: "<id>", track: "stem:leadGuitar" }
track_audio_slice { project: "<id>", track: "stem:leadGuitar", range: "0-80", mono: true }
# native MCP client → the `audio` content block is in context; CLI → mcp.py prints the WAV path
# listen, then write notes in project seconds (slice start + local time), contiguous slices

score_set { project: "<id>", track: "stem:leadGuitar", mode: "events", source: "ai",
            events: [ { "start": 0.42, "end": 0.91, "midi": 64 }, … ], dryRun: true }
score_set { … dryRun removed … }
# verify from the write's return value (noteCount / barCount / revision) — no second read
```

If the audio cannot reach the model at all, say so and fall back to H.1. Never write notes
nobody heard.

Decision table — already answered, do not ask:

| Fork | Take |
| --- | --- |
| `score_pref.py show` says `needsAsk: true` | ask the two questions once, record with `set`, then continue; do not ask anything else about the model |
| `score_pref.py show` says `needsAsk: false` | use the recorded `route`; a per-run override ("这次用本地的") needs no `set` |
| `--discover` says `service` | hand the slices to it; if the job dies mid-way, re-run with `--engine model` rather than retrying the same service |
| `--discover` says `local-model` | reuse it where it lies and quote the path — a second download here is a fault, not a slow start |
| `--discover` says `download` | mention the one-off ~1.4 GB **before** starting, then continue; do not ask permission for it |
| the model lives outside the scanned roots | `--head-path` / `--backbone-path`, or `SPLITJAM_SS2_MODELS=<dir>`; `--discover` lists what it scanned |
| `E_NOT_FOUND` from `track_audio_file` | the project was never separated; that happens in the app, no tool creates stems |
| project has no beat grid | `mode: "document"` carries its own bars; `mode: "events"` still writes, on the app's defaults (120 BPM, 4/4, even bars) — say which grid was used |
| stem is longer than 5 minutes | mention it once, then continue whole; narrowing the range is the user's call, not a default |
| a score already exists for that stem | replacing is destructive — `dryRun` first, and say which version is being replaced |
| a chord chart exists | local route: merge first (`score_merge.py --harmony-from app`, then `chord_from_app.py`); strong route: write events only — the app re-attaches the chart itself |
| `events` write exceeds `max(120, rangeSeconds × 8)` notes | split the write by `range: "start-end"`; never thin the notes to fit |
| vocals | local route: `--track vocal`. A polyphonic mix gives noise, not a melody — say that rather than promising a tune |
| drums, percussion | not this chain: pitch notation has nothing to write for an unpitched stem |
| the user asks for staff or tab | MusicXML is the output; the app renders it, this skill does not layout tab |
| `E_PRO_PENDING` on a score read or export | `gate_wait { id }` (≤60 s per call), then: `purchased` → retry once, `denied` → stop, `expired` → report and stop |

Report: bars, notes, key, where the notes came from (local transcription / App / merged / the
stronger model the user chose), which route ran, which engine ran on the local route
(already-running service / reused local model / fresh download — no model name), the saved
`.musicxml` and `.score.json` paths on the local route, and any writer diagnostics in plain
words.

## I. Import or fix a chord chart

Whole chart — this equals the UI's "import chord data" and is Pro only:

```
ping
project_list      {}
chord_sheet_get   { project: "<id>", includeSections: true, includeBarNotes: true }
chord_sheet_set   { project: "<id>", segments: [ … ], sections: [ … ], notes: [ … ],
                    dryRun: true }
# E_PRO_REQUIRED → stop, the app has already shown its prompt and nothing was read
chord_sheet_set   { project: "<id>", segments: [ … ], sections: [ … ], notes: [ … ] }
chord_sheet_export { project: "<id>", format: "text" }     # to show it, not to edit it
```

One chord or a few:

```
chord_sheet_patch { project: "<id>", ops: [ { action: "rename", id: "<seg-id>", label: "A7" } ] }
```

| Fork | Take |
| --- | --- |
| "these are the chords for the song" / a whole new chart | `chord_sheet_set` (Pro; free → `E_PRO_REQUIRED` immediately) |
| "bar 3 should be A, not Am" | `chord_sheet_patch` rename — this one is counted, daily limit before weekly |
| "move that chord", "delete it", "add one here" | `chord_sheet_patch` move / delete / add — soft nudge, no quota |
| the user wants Roman numerals | `degreeOverride` on the segment; never rewrite `label` to fake a degree |
| the chart drifts after a tempo change | segments live on real time; re-set them from the audio's timestamps, do not nudge bar by bar |
| fingerprint mismatch warning | warn and continue — never reject on it; confirm the chart is for this recording |
| several chords per bar, none on the bar line | that is legal: one segment each, `start` in seconds |
| "put these chords on the score too" | `chord_from_app.py` onto the document, then `score_set --mode document`; the chart itself stays the truth |

Never write the chart into a score document and call that the source. `score_set` chords are a
snapshot for rendering; `record.chordSegments` is the only chart, and the app re-attaches it on
every write.

## J. Transcribe the vocal stem locally — service first, download last

"识别歌词 / 把这首歌唱的词写出来 / 自动打轴" with no usable catalog entry. Same target as G,
different engine: `scripts/lyrics/` does the listening on this machine, and `--apply` writes
the sheet back. Audio never leaves the Mac on either local branch.

```text
ping
project_list          {}                                    # which project
lyrics_get            { project: "<id>", format: "json" }   # wordCount > 0 → report, stop
track_audio_slice     { project: "<id>", track: "stem:vocals",
                        range: "0-60", mono: true }         # → ~/.cache/splitjam/audio/*.wav

scripts/lyrics/lyrics_transcribe.py --discover              # NEVER skip: look before downloading
scripts/lyrics/lyrics_transcribe.py --audio ~/.cache/splitjam/audio --stem vocals \
    --out ~/.cache/splitjam/lyrics/<name>.lrc --title "<title>" --artist "<artist>"

scripts/lyrics/lyrics_transcribe.py --audio … --stem vocals \
    --apply --dry-run --project <id>                        # parse with the App's own importer
scripts/lyrics/lyrics_transcribe.py --audio … --stem vocals --apply --project <id>

lyrics_get            { project: "<id>", format: "json" }   # wordCount / lineCount / format
```

Fork table — read `--discover`'s `engine`, `requiresDownload` and `backendReady`:

| `--discover` says | Take |
| --- | --- |
| `engine: "service"` | use it, say "用本机已有的识别服务". Do not start a model locally |
| `engine: "local-model"`, `requiresDownload: false`, `backendReady: true` | weights reused in place; say "复用已下载的模型，不重新下载" |
| `engine: "local-model"`, `backendReady: false` | the weights exist, the runtime does not: `pip install faster-whisper` (or `openai-whisper`). **Never** download the other format |
| `engine: "download"` | say the size once (`~1.5 GB` for the default `medium`), then let it fetch. `--engine download` refuses when no runtime is installed, which is the point |
| `--engine model` and nothing on disk | it fails with what was found instead; do not drop the flag silently — ask whether to download |
| user says "don't download anything" | pass `--engine model` (or `--no-download`). If it cannot run, say so and use your own ear |
| no Python / no permission to install | fall back to G's manual listening; if the client also drops audio, L4 line-level with the reason |
| 5 min+ stem | ask **once** about the range; 60 s slices, 2 s overlap, mono |
| summary says `slicePlan: "back to back"` | the file names carried no ranges — check the first line's time before importing |
| summary says `wordTiming: "estimated"` | report `timing estimated`, never "recognised word by word" |
| `--apply` fails and the `.lrc` exists | the sheet is safe on disk; fix the App/project and re-run only `--apply` |
| existing lyrics are hand-timed | `dryRun` first; replacing is a regression unless the user asked for a redo |

Report: lines, word tags, which branch ran (service / reused weights / one download), whether
the timing was returned by the recogniser or estimated, the `.lrc` path, and the import
revision. Undo is `lyrics_import` with the previous sheet, or `lyrics_offset { reset: true }`.
