# Scores and chord charts

Two artefacts, two data models, one rule: **write the data, never the view**. A score is notes
plus a grid; a chord chart is timed chord segments. Everything you see on screen is derived from
those two, in the app, from the same code path — so a write from here and a write from the UI
cannot disagree.

## 0. What exists and what does not

| | Exists | Does not |
| --- | --- | --- |
| Score | read a stem's score, write notes/whole score, delete, export | **run the app's recogniser** — that is the in-app button only |
| Chord sheet | read the whole sheet, replace it, patch one chord at a time, export | recognise chords — in-app button only |
| Melody transcription | a local script chain that turns a stem into MusicXML, then writes it back | recognition inside the app |

The recogniser stays on the button because it is a long UI-bound task: it reports progress into
the panel, runs one model at a time, and `tools/call` cannot hang for minutes. Transcription
that *you* run is different — it happens in a shell, on a file the app handed you.

## 1. Tools

Eleven tools for scores and charts, plus two for gates. Until `references/tools.md` is
regenerated against a build that has them, treat this table as the reference.

| Tool | Kind | Tier | What it does |
| --- | --- | --- | --- |
| `score_list` | read | read | which stems have a score, its range, source, note count, algorithm version |
| `score_get` | read | read | one score: `doc`, `events`, `provenance`, `offsets`, `policy`; `format` can return MusicXML or alphaTex text |
| `score_set` | write | own | write notes or a whole document (including MusicXML); destructive |
| `score_import` | write | own | import a MusicXML / alphaTex / Guitar Pro file as that stem's score; destructive |
| `score_offset` | write | edit | set the whole-score time offset (seconds) of one notation for one stem |
| `score_delete` | write | own | drop a stem's score (override, imported file and cache) back to "never recognised" |
| `score_export` | write | edit | MusicXML / PDF / PNG / alphaTex, gated by `ScoreAccessStore`; alphaTex comes back inline as `text` |
| `chord_sheet_get` | read | read | whole chart: key, meter, segments, sections, bar notes, display |
| `chord_sheet_set` | write | own | replace the whole chart (= the UI's "import chord data") |
| `chord_sheet_patch` | write | edit | rename / move / delete / add one segment (= the UI's edit mode) |
| `chord_sheet_export` | write | edit | `.splitjamchords` / PDF / text |
| `gate_wait` | read | — | long-poll a gate to its final state (≤60 s per call) |
| `gate_cancel` | write | — | abandon a gate; also dismisses the card in the app |

### Parameters

```text
score_list    { project? }
score_get     { project?, track, range?: "whole"|"abLoop"|"<start>-<end>",
                detail?: "outline"|"measures"|"events"|"full" (default measures),
                format?: "json"|"musicxml"|"alphatex" (default json),
                fromBar?: int, toBar?: int, pageToken? }
score_set     { project?, track, range?, mode: "events"|"document"|"musicxml",
                events?: [ { start, end, midi, velocity? } ],
                document?: { bpm, beatsPerBar, beatUnit, keyFifths, measures[], boundaries[] },
                musicxml?: string,              // ≤ 2 MB
                source?: "ai"|"external"|"manual"|"merged", replaceAll?, dryRun?, expectRevision? }
score_import  { project?, track, range?, format: "musicxml"|"alphatex"|"guitarpro",
                payload: string,                // text, or base64 for Guitar Pro; ≤ 8 MB
                fileName?, source?: "ai"|"external"|"user" (default ai), model?,
                dryRun?, expectRevision? }
score_offset  { project?, track, notation: "staff"|"jianpu"|"tab",
                offsetSeconds: number,          // -10...10, default 0
                dryRun?, expectRevision? }
score_delete  { project?, track, range?, confirm: true }
score_export  { project?, track, range?, format: "musicxml"|"pdf"|"png"|"alphatex",
                notation?: "staff"|"jianpu"|"tab" (default staff) }

chord_sheet_get    { project?, includeSections? (true), includeBarNotes? (true), checkView? (true) }
chord_sheet_set    { project?, segments: [ { start, end, label, degreeOverride? } ],
                     sections?: [ { title, start } ], notes?: [ { bar, text } ],
                     display?: { degreeMode?, barsPerSystem? },
                     song?: { title?, duration?, beatsPerBar?, key? },
                     audioFingerprintMismatch?: "reject"|"warn" (default warn),
                     dryRun?, expectRevision? }
chord_sheet_patch  { project?, ops: [ { action: "rename"|"move"|"delete"|"add",
                                       id?, start?, end?, label?, degreeOverride? } ],
                     dryRun?, expectRevision? }
chord_sheet_export { project?, format: "chordData"|"pdf"|"text" }

gate_wait     { id, timeoutMs? (default 30000, max 60000) }
gate_cancel   { id }
```

`score_set` has **no quota** and no `ProFeature`, on purpose: the in-app recogniser is free and
unlimited, so a write from an agent must be too. Abuse is bounded by the `own` tier, `dryRun`,
and hard validation — not by a counter the UI does not have. Do not invent
`ai_score_write_daily_limit`. `score_import` follows the same rule.

### 1.1 Importing a score file (`score_import`)

Use it when the user hands you a **file** (MusicXML, alphaTex, Guitar Pro) rather than notes.
The file becomes that stem's score and stays until it is removed (`score_delete`, or the app's
"Remove Imported Score") or the stem is recognised again.

- The payload is the file itself: text for MusicXML / alphaTex, **base64** for Guitar Pro.
- The imported score is **playable**: its bars are mapped onto the project's own bar lines, so
  the cursor follows the app's beat grid. Fine alignment is not attempted — that is what
  `score_offset` is for.
- If the file carries string/fret data, the app keeps it as the authoritative fingering and
  does not re-derive it; `score_import` reports `hasFingering`.
- Chords and lyrics are **not** taken from the file: the app re-attaches the project's own
  chord chart and lyrics, exactly as it does for a `score_set` document.
- A multi-track Guitar Pro file imports its **first track only**.
- `score_get` reports `provenance.imported` and the file name through `score_list`.

### 1.2 Whole-score offset (`score_offset`)

Each notation has its own offset, in seconds, default 0: positive = the score sits **later**
than the audio. Read the current values from `score_get` (`offsets`) — do not guess them.
The offset changes playback alignment only; exported files are unaffected.

## 2. `ScoreDocument` — the score's view model

```jsonc
{
  "bpm": 96, "beatsPerBar": 4, "beatUnit": 4, "keyFifths": -1,
  "measureBoundaries": [0, 2.5, 5.0, …],     // seconds, length = measures + 1
  "measureDurations":  [2.5, 2.5, …],
  "staves": [{
    "stemRaw": "leadGuitar", "clef": "treble", "noteCount": 842,
    "measures": [{
      "notes":  [ { "tick": 0, "durationTicks": 4, "midi": 69,
                    "tieToNext": false, "tieFromPrevious": false, "amplitude": 0.82 } ],
      "chords": [ { "tick": 0, "name": "Am" } ],
      "lyrics": []
    }]
  }]
}
```

- **`tick` is a 16th-note grid index inside the measure** (4 ticks per quarter). Never send
  seconds here — seconds belong to `events`.
- `keyFifths` is a MusicXML key signature: negative = flats (-1 = F major / D minor).
- The document is **computed, never stored**. `score_get` builds it from the note cache (or an
  override) plus the project's beat grid, chords and lyrics. Change the BPM and the document is
  simply recomputed — the notes are untouched.

### Where a score actually lives

| Layer | Content | Stored | Notes |
| --- | --- | --- | --- |
| note cache | `start / end / pitch / amplitude` + stem + range | `<recordID>_score.json` | invalidated wholesale when `algorithmVersion` changes; rebuildable |
| override | a whole document + provenance | `<recordID>_score_override.json` | **only** produced by an external write; wins over the cache |
| document | what you read | nowhere | derived per request |

Priority: `override > cache`. A `score_delete` removes the override and, if asked for the whole
range, the cache entry too — the stem goes back to "never recognised".

### Modes of `score_set`

| mode | Input | What the app does | When |
| --- | --- | --- | --- |
| `events` | note events in seconds | existing cache + quantiser (same path as the in-app recogniser) | you only have a note stream |
| `document` | measures, 16th ticks, boundaries in seconds | writes an override, no re-quantisation | the source already has bar structure and must not be re-gridded |
| `musicxml` | MusicXML text | parsed in-app → `Score` → `document` | a human or another tool hands over a score |

`events` does not need a beat grid. The app builds the document from the project's own analysis
(`scoreBuildContext`); when the project has none it falls back to its defaults — 120 BPM, 4 beats
per bar, evenly spaced bars — and still writes. So a project without analysis does not fail, it
writes against a grid that is not the song's: read `beat_get` first and say so in the report.
(Older notes in this file claimed `E_NO_BEAT_GRID` here; that code is raised by the beat and
section tools, never by `score_set`.)

What `events` does enforce, per write: `start < end`, MIDI 0…127, every note inside the
requested `range` (±1 s), and at most `max(120, rangeSeconds × 8)` notes — a brake on
hallucination, not a quota. Over the cap, split the range; never thin the notes to fit.

## 3. `.splitjamchords` — the chord chart's exchange format

UTF-8 JSON, `format: "splitjam.chords"`, `version: 2`:

| Key | Content |
| --- | --- |
| `song` | title, duration, beatsPerBar, key |
| `audio` | fingerprint (duration + a coarse envelope); a mismatch **warns**, never blocks |
| `segments` | `[{ start, end, label, degreeOverride?, isCustomLabel?, isEdited? }]` — the single source of truth |
| `sections` | `[{ title, start }]` — same as the project's practice sections |
| `notes` | `[{ bar, text }]` — one bar note per bar, anchored to the **bar start in seconds** |
| `display` | `{ degreeMode, barsPerSystem }` |

`chord_sheet_set` takes exactly these five keys with the same names, so a file and a tool call
are the same structure — no second mapping table.

The chord truth is `record.chordSegments`, laid out on real time, unrelated to bar lines. Never
write a second copy of it, and never let an external model overwrite it.

### 3.1 Putting the chart on bars (only when a score needs it)

A `ScoreDocument` stores chords as `measures[i].chords[{ tick, name }]`, and a tick is a 16th
inside that measure. The translation from a segment is mechanical:

```text
bar   = the measure whose [boundary, nextBoundary) contains segment.start
tick  = round((start − boundary) / beatSeconds × 4)      # 4 ticks per quarter
    clamp into 0 … ticksPerMeasure−1                     # a start on the line belongs to the next bar
```

`scripts/score/chord_from_app.py` is that translation, and it is the only place to do it. A
segment spanning several bars gets **one** mark on its first bar — a renderer already holds a
chord until the next one, and repeating it prints the same symbol four times.

This copy is a snapshot for rendering, not the chart: the app re-attaches `chordSegments` on
write, so editing these chords changes nothing about the chart itself.

## 4. Decision tables

### 4.1 Reading a score — which `detail`

| You need | `detail` | Cost |
| --- | --- | --- |
| "does this stem have anything" | `outline` | one view credit |
| measure/note layout, enough to reason about bars | `measures` (default) | one view credit |
| exact note seconds (merge, re-timing) | `events` | one view credit |
| everything (debugging) | `full` + `toBar` required | one view credit |

All four cost the **same** one credit. `outline` is not cheaper in entitlement terms — it is
only cheaper in context and latency. So pick the smallest detail that answers the question,
once.

### 4.2 Writing a score — which `mode`

| Source of truth you have | `mode` |
| --- | --- |
| note list with seconds, and a beat grid to quantise against (another tool's MIDI dump) | `events` |
| measures + 16th positions + bar boundaries in seconds (this chain's `.score.json`) | `document` |
| a MusicXML file a human handed over | `musicxml` |

Always `dryRun` first. For a transcription chain the order is
`document --dryRun` → `document` → check the returned `noteCount` / `barCount` / `revision`.
`events` would re-quantise bars that are already correct, which is how a score ends up half a
beat off. **Do not read the score back** to verify — that costs a second view credit for
information the write already returned.

### 4.3 Chord chart — whole replacement or one segment

| The user's intent | Tool | Why |
| --- | --- | --- |
| "import this chord chart", "replace the chords with these" | `chord_sheet_set` | equals the UI's import — **Pro only** |
| "change bar 3 to A", "move that to the next bar", "delete this one" | `chord_sheet_patch` | equals the UI's edit mode |
| "what chords are in here" | `chord_sheet_get` (or `chord_get` for a quick look) | |

## 5. Entitlement, mapped one-to-one to the UI

Nothing here invents a threshold. Each row calls the same function the UI calls.

### Score

| Action | App's check | Feature | Gate | Credit | Result |
| --- | --- | --- | --- | --- | --- |
| `score_list` | — | — | — | no | success |
| `score_get`, first look at a stem | `ScoreAccessStore.requestView` | `score_track_limit` | hard | no | `E_PRO_REQUIRED` + pending |
| `score_get`, daily/weekly | same | `score_view_daily_limit` / `_weekly_limit` | quota | no | `E_PRO_REQUIRED` (**week before day**) |
| `score_get`, stem already unlocked | `viewCredit` | same | quota | **yes** | success |
| `score_get`, view nudge | `SheetUsageStore.noteScoreOpened` | `score_view_nudge` | soft | — | success + `appPrompt` |
| `score_set` / `score_delete` | none | — | — | no | success (needs `own`) |
| `score_export` musicxml | `exportBlockReason(isMusicXML: true)` | `score_musicxml_export` | hard | no | `E_PRO_REQUIRED` + pending |
| `score_export` pdf/png | same, `isMusicXML: false` | `score_export_daily_limit` / `_weekly_limit` | quota | after success | `E_PRO_REQUIRED` or success |

Two orders must be copied exactly, or the prompt lies: **week is checked before day**, and
**"2 stems per project" is checked before the day/week counters**.

### Chord sheet

| Action | App's check | Feature | Gate | Credit | Result |
| --- | --- | --- | --- | --- | --- |
| `chord_sheet_get` | `SheetUsageStore.recordChordView` | `sheet_view_nudge` | soft | — | success + `appPrompt` |
| `chord_sheet_set` | `requirePro(.chordSheetImport)` | `chord_sheet_import` | hard | no | `E_PRO_REQUIRED` + pending |
| `chord_sheet_patch` rename | `requestRename(isProUser:)` | `chord_rename_daily_limit` / `_weekly_limit` | quota | yes, per name | `E_PRO_REQUIRED` when out |
| `chord_sheet_patch` move/delete/add | `recordChordEdit` only | `chord_edit_nudge` | soft | — | success (maybe `appPrompt`) |
| `chord_sheet_export` | `chordSheetExport` | `chord_sheet_export` | hard | no | `E_PRO_REQUIRED` |

**The mapping that matters**: an agent bulk-loading an external chart is the UI's "import" =
Pro. An agent fixing one chord name is the UI's "rename" = free, counted. If the user has no
Pro, `chord_sheet_set` fails immediately and nothing is read from the payload.

## 6. `E_PRO_PENDING` and gates

Four gate shapes, and they are not interchangeable:

| Shape | Meaning | What comes back |
| --- | --- | --- |
| soft | a reminder, the action was always allowed | success + `appPrompt: "shown"` |
| quota | free allowance exhausted | `E_PRO_REQUIRED`, `reason=quota`, `limit` |
| hard | Pro-only feature | `E_PRO_REQUIRED`, `reason=entitlement` |
| pending | the user must decide first | `E_PRO_PENDING` + `gate` |

```json
{ "id": "gate_9c1f2e", "kind": "purchase_required", "state": "pending",
  "op": "score_export", "track": "stem:leadGuitar", "feature": "score_musicxml_export",
  "reason": "entitlement",
  "message": "The free plan exports scores as PDF and images. Upgrade to Pro to export MusicXML for MuseScore.",
  "createdAt": "2026-11-09T20:31:02+08:00", "expiresAt": "2026-11-09T20:34:02+08:00",
  "appPrompt": "shown",
  "resume": { "tool": "score_export", "paramsDigest": "sha256:4f1c…" } }
```

Three final states, no fourth:

| The user did | Gate | You do |
| --- | --- | --- |
| upgraded / restored a purchase | `purchased` | **replay the blocked call unchanged** — same tool, same parameters. It goes through |
| dismissed the card | `denied` | stop. Say nothing changed |
| nothing within 180 s | `expired` | stop, ask whether to try again |

The app's prompt card has exactly two exits — upgrade and close. **There is no "continue once"
button and there never will be**; do not look for one, do not ask the user to look for one, and
do not work around `denied` by re-issuing the call with different parameters. A gate whose
`paramsDigest` does not match your request cannot be used to resume it.

`gate_wait` long-polls, so give the shell room: `mcp.py call gate_wait id=gate_9c1f2e --timeout 80`
(the script already widens the timeout for `gate_wait`, but a shorter client timeout still
kills it). If it returns `pending`, you may wait again or stop and ask the user — both are
honest; silently retrying the original tool is not.

## 7. The view-credit discipline (hard rule)

`score_get` costs a view credit, exactly like tapping that stem in the UI. The UI does not read
back automatically; an agent tends to read before writing and again after. That burns two
credits for one job. So:

1. **One read per task.** If you need the outline and later the notes, that is still one read —
   choose `measures`/`events` up front.
2. **Verify writes from the write's own response** (`revision`, `noteCount`, `barCount`), never
   by calling `score_get` again.
3. Same stem, same day, already viewed → say so: "this stem was already opened today, editing it
   does not cost another view credit", and edit directly.
4. `score_list` is free and tells you whether a score exists — start there, not with
   `score_get` on every stem.
5. Never loop `score_get` over stems to "see what is there". That is one credit per stem.

## 8. MusicXML boundary

What round-trips reliably:

| Element | Supported |
| --- | --- |
| note / rest / chord / tie | yes |
| time, key, tempo | yes |
| harmony (chord symbols) | yes, `root` + `kind`; unknown vocabularies fall back to text |
| lyrics | yes (attached from the project, not from the file) |
| grace notes, nested voices, tuplets, articulations, dynamics | **simplified** — flattened to the main voice |
| parts other than the stem's own | dropped on import |

So: a file from MuseScore generally imports; a file relying on tuplets or three voices will lose
detail. Say which case happened instead of claiming a clean import. On export the same limits
apply in reverse — PDF/PNG are pictures of the same simplified view.

## 9. Size and paging

A four-minute dense song is hundreds of KB of JSON at `detail: full`.

- `measures` returns only measures that have content;
- `fromBar` / `toBar` / `pageToken` page, ≤ 200 measures per response;
- `events` and `doc` are never both returned unless `detail: full`, and `full` requires `toBar`.

If a response is truncated, it carries `pageToken` — pass it back, do not re-request the same
range hoping for more.

## 10. Turning a stem into a score (the transcription chain)

Audio comes from the app, notes go back through `score_set`. Nothing is uploaded, no new export
tool is needed.

Two ears can do the listening — the local sheet model (§10.3) or a stronger model the user
already runs (§13). **Which one runs is the user's recorded choice**: run
`scripts/score_pref.py show` before the first score job and ask only when it says `needsAsk`.
The slicing budget (§10.1) and the range rule (§10.2) are the same on both routes.

### 10.1 Audio has to be sliced at 80 s

`track_audio_slice` caps a single `range` at 5 minutes, but the real limit is the **8 MiB inline
payload**:

| Rate (mono 16-bit) | 8 MiB buys | Safe slice |
| --- | --- | --- |
| 44.1 kHz | ≈ 95 s | **80 s** (≈ 7.1 MB) |
| 48 kHz | ≈ 87 s | **80 s** (≈ 7.7 MB) |

Use 80 s, not 90 s — at 48 kHz, 90 s is 8.64 MB and comes back as a text note instead of audio,
which looks like a silent failure. `mcp.py call` writes the WAV to `~/.cache/splitjam/audio/`
and prints the path; collect the slices in order.

### 10.2 Range: whole by default

| Duration | Behaviour |
| --- | --- |
| ≤ 5 min | **do not ask** — transcribe the whole stem |
| > 5 min | ask **once**: "this stem is 7:20, a full run takes a while — whole thing, or a section first?" |

Never interrogate the user about BPM, key or meter: the project already has those, and the merge
step takes the project's values as authoritative.

### 10.3 Chain

```text
① score_list                          → does a score exist, what is its source
② score_get  --detail outline         → density check (one view credit, the only one in this chain)
③ ss2_transcribe.py --discover        → service running / model on disk / download needed
④ track_audio_slice × N               → 80 s slices, mono, into ~/.cache/splitjam/audio/
⑤ scripts/score/ss2_transcribe.py     → concat → 24 kHz → decode → MusicXML + .score.json
⑥ scripts/score/score_merge.py        → merge with the app's score (§10.4), --harmony-from app
⑦ scripts/score/chord_from_app.py     → only when the chart has to land on a document that
                                        carries none: chord_get → bars + ticks (§3.1)
⑧ score_set --mode document --dryRun
⑨ score_set --mode document
⑩ verify from ⑨'s response (noteCount / barCount / revision) — no second read
```

③ is a real gate, not a formality. The script takes the cheapest path that exists and says
which one it took:

| Found | What runs | Cost |
| --- | --- | --- |
| a recogniser answering `GET /health` on this machine | slices are handed to it | nothing to load |
| decoder head **and** encoder already on disk | loaded in place, no network | nothing |
| neither | only the missing piece is fetched | ~1.4 GB the first time |

`--discover` downloads nothing and decodes nothing; it prints the decision, every URL probed and
every directory scanned. If the model lives somewhere unusual, point at it with `--head-path` /
`--backbone-path` or `SPLITJAM_SS2_MODELS` rather than letting a second copy be fetched — a
re-download while a model exists is a fault, not a cost. Only the `download` branch is worth
warning the user about before it starts.

`mode: document` is not a preference here: ⑤ already produced bars and ticks, and `events` mode
would re-quantise them against the project's grid. `mode: musicxml` is for a file a human hands
over, not for this chain.

Run ⑤ in the background and report progress: it is an offline batch job, minutes not seconds.
Say the cost before starting ("this will take roughly N minutes, I will hand you the score when
it is done"), then read the output and report. Never promise a fixed duration — the script
prints the real `load / decode / total` timings, quote those.

### 10.4 Who transcribes what

| Stem / content | Primary | Why |
| --- | --- | --- |
| lead guitar (incl. distorted), other single lines, vocal melody | the script (melody track) | it predicts melody tokens, not per-frame pitch: steadier on long notes and slides |
| chords (whole song) | **the app (BTC)** | one truth already exists, with per-segment edits and `degreeOverride`; an external chord track would fight the user's edits |
| polyphony (piano, strings, pads, clean strumming) | **the app (BasicPitch)** | per-instrument band shaping and thresholds already tuned; a single melody line loses voices |
| bass | both, app by default | the low register is not the script's strength |
| drums | **neither** | no drum tokens; the score panel routes drums to the Drum AI entry |

Merge rules live in `score_merge.py` as flags, not as prose:
`--melody-from ss2` · `--harmony-from app` · `--polyphony-from app` ·
`--note-conflict match` · `--keep-app-measures N`.

Output `provenance.source = "merged"`, and tell the user which notes were added by the
transcription — that is the difference between "your score, filled in" and "a different score".

## 11. What to say when it fails

| Situation | Say |
| --- | --- |
| `E_PRO_PENDING` + gate | "The app is showing an upgrade prompt — pick one: upgrade, restore purchase, or close. I will wait 30 seconds and continue automatically." then `gate_wait` |
| `E_PRO_REQUIRED` + `reason=entitlement` | "MusicXML export is a Pro feature. The app has already shown its prompt." **No prices, no pushing, no buying for them** |
| `E_PRO_REQUIRED` + `reason=quota` | "The free allowance is used up (5 score views / 2 exports / 5 renames a day). It resets at midnight, or Pro lifts it." |
| gate `denied` | "You closed the prompt in the app, so nothing ran. Nothing was changed." |
| gate `expired` | "The prompt timed out. Want to try again?" |
| `E_ENTITLEMENT_UNKNOWN` | "The purchase state could not be read — that does not mean you have to pay." unchanged wording |
| `E_NO_BEAT_GRID` | Raised by beat / section tools only. A `score_set --mode events` write never raises it: without a beat analysis the app falls back to 120 BPM, 4 beats per bar, evenly spaced bars — so say the notes were quantised on the app's defaults, not on the song's grid |
| `E_INVALID_ARG` on a score write | The payload failed validation (empty, `start >= end`, MIDI outside 0…127, a note outside the requested range, or over the per-second note ceiling). The message names the offending item — quote it; do not retry the same payload. There is no `E_INVALID_SCORE` code |

## 12. Undo

| Wrote | Undo |
| --- | --- |
| a score (`score_set`) | `score_delete { track, range }` → back to the prior state; then re-run the in-app recogniser if the user wants the app's own version |
| a whole chord chart (`chord_sheet_set`) | re-import the previous `.splitjamchords` (export before replacing — that is why `chord_sheet_export` exists) |
| one chord (`chord_sheet_patch`) | patch it back with the previous label |
| anything at all | every write returns `snapshotId`; the app can roll back to it |

Report the undo call with its arguments, so the user can run it without you.

## 13. The stronger-model route, and the recorded choice

A stem can be transcribed by the local sheet model (§10.3) or by a stronger model the user
already runs — GPT-6.3 and the like — which reads the stem audio itself. The second is usually
more accurate, and it costs no download, so the skill asks once and remembers.

### 13.1 The record

`scripts/score_pref.py` owns one small file, `~/.config/splitjam/score-model.json` (0600):

```jsonc
{
  "schemaVersion": 1,
  "askedAtSkillVersion": "1.8.0",          // the skill version the question was asked for
  "strongModel": { "available": true, "name": "GPT-6.3" },
  "prefer": "strong",                       // "strong" | "local"
  "updatedAt": "2026-12-19T04:01:11+00:00"
}
```

| Command | Does |
| --- | --- |
| `score_pref.py show` | JSON: `needsAsk`, `reason`, `route`, `strongModel`, `skillVersion`. Reads only |
| `score_pref.py show --brief` | the same in one line, for a report |
| `score_pref.py set --strong-model "GPT-6.3" --prefer strong` | the user runs that model and wants it to listen |
| `score_pref.py set --strong-model "GPT-6.3" --prefer local` | the model exists, the local sheet model still transcribes |
| `score_pref.py set --no-strong-model` | no stronger model in use — the local route, no second question |
| `score_pref.py clear` | forget it; the next score job asks again |

`needsAsk` is true when nothing is recorded, when the file is unreadable, when the record is
incomplete, **or when `askedAtSkillVersion` differs from `SKILL.md`'s `metadata.version`** —
that last one is what re-opens the question after a skill update.

Rules that keep it from becoming an interview:

- ask **only** when a score has to be produced from audio, and only when `needsAsk` is true;
- ask the two questions in order, and the second only if the first was answered yes;
- a one-off override ("这次用本地的") applies to that job and is **not** recorded — only
  "以后都用 X" is a `set`;
- never ask it for lyrics, beats, mixing or chord charts.

### 13.2 How the audio reaches the model

The app has no ASR, so the model has to be handed the stem:

| Client | What happens | What the model needs |
| --- | --- | --- |
| native MCP client | `track_audio_slice` returns the WAV as an `audio` content block in the same result | audio input in context |
| this skill's CLI | `mcp.py call track_audio_slice …` writes the WAV to `~/.cache/splitjam/audio/` and prints the path (`--audio-dir` moves it, `--no-audio` drops it) | the ability to read an audio file |

Slicing is the same budget as §10.1 — **80 s, mono, 8 MiB inline cap**. If neither path can
deliver audio to the model, say so and fall back to the local route. Writing notes nobody
heard is the one thing this route must never do.

### 13.3 Writing what was heard

`mode: "events"` is the right write for this route: the model produces note times, the app
quantises them onto the project's own grid, and chords and lyrics stay the app's.

```text
① score_list                                   # free — does a score already exist
② score_pref.py show                            # route: "strong"
③ track_audio_file { track }                    # E_NOT_FOUND = the project was never separated
④ track_audio_slice { track, range: "0-80", mono: true }   # × N, contiguous
⑤ listen → [{ start, end, midi, velocity? }] in project seconds
⑥ score_set { track, mode: "events", source: "ai", events: [...], dryRun: true }
⑦ score_set { … dryRun removed … }              # keep the revision it returns
⑧ verify from ⑦ — noteCount / barCount / revision, never a second score_get
```

| Rule | Value | Why |
| --- | --- | --- |
| time base | **absolute project seconds**; `slice start + local time` | the app stores notes relative to the range start and re-shifts them |
| `start` / `end` | `start < end`, both finite | otherwise `E_INVALID_ARG` names the event |
| `midi` | 0…127 | outside → `E_INVALID_ARG` |
| range | every note inside the requested `range`, ±1 s | pass `range: "start-end"` when writing one section |
| density | ≤ `max(120, rangeSeconds × 8)` notes per write | split the range; never thin notes silently |
| `source` | `"ai"` | the enum is `ai` / `external` / `manual` / `merged`; no model name goes into the app |
| permission | **Edit + delete** tier | `score_set` is destructive by contract |
| side effect | an `events` write clears an override on that stem + range | a hand-written `document` for the same range is replaced |
| no beat analysis | still writes, on the app's defaults (120 BPM, 4/4, even bars) | read `beat_get` first and say which grid was used |

Overlap between slices duplicates notes at the seam — use contiguous ranges, or drop the
duplicate explicitly. Drums have no score on this route either; the app routes them to Drum AI.
