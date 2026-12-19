# Score chain — stem audio in, MusicXML out

Seven scripts that turn one stem's WAV slices into a score the App can show, and stop there.
Nothing here talks to SplitJam except the two places noted below (`track_audio_slice` for the
input, `score_set` / `chord_get` for the round trip); everything else is local files.

This is the **local** route. When the user has recorded a stronger model (GPT-6.3 and the
like) as the one that should listen — `scripts/score_pref.py`, `SKILL.md` §4.2.1 — none of
these scripts run: the model reads the same slices and the notes go back through
`score_set --mode events --source ai` (`references/scores.md` §13). Nothing here downloads
anything on that route either.

```text
track_audio_slice ──► ss2_transcribe.py ──► .musicxml + .score.json
                                              │
                        score_merge.py ◄──────┘   (App's grid and chords win)
                                              │
                       chord_from_app.py ◄────┘   (chart lands on bars/ticks)
                                              │
                                          score_set { mode: "document" }
```

| Script | Role | Needs torch |
| --- | --- | --- |
| `score_engine.py` | decide: running service → model on disk → download | no |
| `ss2_models.py` | find, download, hash-check, licence gate | no |
| `ss2_transcribe.py` | slices → 24 kHz mono → recogniser → `.musicxml` + `.score.json` | only on the local branch |
| `ss2_decode.py` | model events → `ScoreDocument` (bars, ticks, key) | yes (loads lazily) |
| `musicxml_writer.py` | `ScoreDocument` → MusicXML | no |
| `score_merge.py` | transcription + App's score → merged document | no |
| `chord_from_app.py` | `chord_get` chart → chords on bars/ticks | no |

Five of the seven run with a bare Python 3 — that is what `--self-test` and the offline cases
exercise, and it is how the chain is tested when no model is downloaded.

## Which recogniser runs — look before you download

`ss2_transcribe.py` resolves its recogniser in a fixed order, cheapest first, and says which
branch it took:

| Order | Condition | What happens | Cost |
| --- | --- | --- | --- |
| 1 | a recogniser answers `GET /health` | slices are POSTed to `/transcribe`; no model is loaded here | milliseconds to probe |
| 2 | decoder head **and** encoder are already on disk | loaded in place, no network at all | nothing |
| 3 | neither | only the missing piece is fetched, then local decoding | ~1.4 GB first time |

Ask first, download later:

```bash
python3 ss2_transcribe.py --discover
```

```jsonc
{
  "engine": "local-model",
  "reason": "model already on disk — head /…/SheetSage2 (directory …), encoder /…/MERT-v2-FullSong (hf cache …); nothing to download",
  "headPath": "/…/SheetSage2", "backbonePath": "/…/MERT-v2-FullSong",
  "requiresDownload": false,
  "probed": [ { "url": "http://127.0.0.1:48322", "alive": false } ]
}
```

`--discover` neither downloads nor decodes. It prints the decision, every URL it probed and
every directory it scanned, so "why did it fetch that again" has an answer.

Search order for the model: `--head-path` / `--backbone-path`, the skill manifest, `--models`
and `$SPLITJAM_SS2_MODELS`, then the Hugging Face caches (`$HF_HUB_CACHE`, `$HF_HOME/hub`,
`~/.cache/huggingface/hub`). A directory only counts when it holds a `config.json` **and** a
weight file — a `models--m-a-p--SheetSage2/refs/main` left by an aborted download is not a
model, and treating it as one is exactly how reuse turns into a crash mid-load.

Point at a service or at weights explicitly:

```bash
python3 ss2_transcribe.py --audio … --service-url http://127.0.0.1:48322
python3 ss2_transcribe.py --audio … --head-path ~/models/SheetSage2 \
                                          --backbone-path ~/models/MERT-v2-FullSong
```

`--engine service|model|download` pins one branch. `service` and `model` fail loudly rather than
falling through to a download: a typo in a URL should not cost 1.4 GB. A URL named explicitly is
used even when it has no `/health` — the port only has to be listening; discovery by port scan
still requires `/health`, because sending audio to an unidentified server is not a guess worth
making.

The service contract is in `score_engine.py`'s docstring — loopback HTTP, `GET /health` to be
discoverable, `POST /transcribe` with `audioPaths`, `stem`, `includeChords`, `sampleRate`, plus
`rangeSeconds` when only a window is wanted. A returned `document` is used as-is; `events` go
through the same document builder as the local branch.

## Install

Python 3.11, in a virtualenv, because the pins do not build on 3.13:

```bash
SKILL=~/.workbuddy/skills/splitjam        # wherever this skill is installed
cd "$SKILL/scripts/score"
python3.11 -m venv .venv
. .venv/bin/activate
pip install -r requirements.txt
```

Then check the whole skill, not just this directory:

```bash
"$SKILL/scripts/preflight.py"    # names the one missing piece, if any
```

`requirements.txt` mirrors the model repository's own pins. Do not "upgrade to latest" — the
decoder head loads with `trust_remote_code=True` and was measured against those versions.

## Models: find first, download last

```bash
python3 ss2_models.py --detect               # what is already here; downloads nothing, exit 1 if incomplete
python3 ss2_models.py --list                 # what and how big, downloads nothing
python3 ss2_models.py --accept-license       # fetch only what is missing, ~1.3-1.5 GB the first time
python3 ss2_models.py --verify               # complete and licence accepted?
python3 ss2_models.py --verify --deep        # …and hash the encoder (1.1 GB, one-off)
```

- Two Hugging Face repositories: `m-a-p/SheetSage2` (the decoder head) and
  `m-a-p/MERT-v2-FullSong` (its backbone). The head's `config.json` names the
  backbone commit (`base_model_revision`) and weight hash (`base_model_sha256`); those are read
  from the head rather than hard-coded, because a hand-copied hash is a silent way to load
  mismatched weights.
- **Reuse before fetch.** Anything `--detect` finds is used where it lies — a clone, another
  project's cache, a directory you point at. If only the head is there, only the encoder is
  fetched; if only the encoder is there, only the head is. A second run with a complete model
  makes no network call, and `ensure()` does not even import `huggingface_hub`.
- The resolved pair is written to `<models>/manifest.json`, so later runs reproduce the same
  commit even if the upstream repo moves. Reused directories record `reused: true` and where
  they were found, instead of pretending they were downloaded here.
- The weight hash is cached against the file's path and mtime: 1.1 GB is hashed once, not on
  every run. Delete the manifest (or pass `--deep`) to force a re-check.
- Default location `~/.cache/splitjam/models`. Override with `--models DIR`. `HF_HOME`,
  `HF_HUB_CACHE` and `HF_ENDPOINT` are respected, so a mirror works.
- `--no-download` resolves from what is on disk only, never touching the network.
- `--no-reuse` ignores models found elsewhere and fetches into `--models` anyway (rarely what
  you want; it exists so a broken shared cache can be bypassed).
- `--detect` and `--verify` exit non-zero and name what is missing; they do not traceback. An
  empty cache is a normal state, not an error to debug.

Licence: both repositories are **CC-BY-NC-4.0** (Attribution-NonCommercial). This is a personal
tool: it downloads onto your own machine, runs in your own virtualenv, is not bundled with the
SplitJam app, is not called by it, and uploads no audio. The first run prints the notice and
requires `--accept-license`. Nothing produced by this chain carries the model's name into the
App — the document records `provenance.engine = "local-transcription"` and nothing more.

## Running a transcription

```bash
python3 ss2_transcribe.py \
  --audio ~/.cache/splitjam/audio/<project>_leadGuitar/ \
  --stem leadGuitar --range whole \
  --out ~/.cache/splitjam/scores/<project>_leadGuitar.musicxml \
  --device auto
```

- `--audio` may be repeated or point at a directory. The App hands out 80 s slices (a tool
  result is capped at 8 MiB inline), so a 4-minute stem arrives as three or four files; they
  are concatenated in natural name order before anything else happens. Ranges must be
  contiguous — an overlap would shift every bar after the seam.
- The first line on stderr says which branch ran, before any audio is read:

  ```text
  [ss2] engine: service http://127.0.0.1:48322 — already running, nothing to load
  [ss2] engine: local model /…/SheetSage2 — reused, nothing downloaded
  [ss2] engine: download — nothing usable on this machine — no service answered and …
  ```

  Quote that line when reporting back; it is the difference between "took a minute" and
  "fetched 1.4 GB first".
- A shared audio directory holds several stems. With `--stem`, files whose names mention it
  (the App writes `<project>_<track>_<range>.wav`) are the only ones taken; if none match, the
  script says so and takes everything.
- Input is normalised here: mono, 24 kHz, peak-normalised, with `soundfile` and a small
  in-file resampler. **No ffmpeg** — the machine may not have it.
- `--range whole` is the default. A stem under five minutes is transcribed whole without
  asking; narrowing the range is a decision made with the user, not a default. Over five
  minutes the script mentions it once and continues.
- Output is `<out>.musicxml` plus a sibling `.score.json` — a `ScoreDocument` that can go
  straight into `score_set --mode document`, no re-quantisation.

### Timing: read it, do not predict it

Decoding is autoregressive — one token per forward pass — so wall time scales with how much
the model has to say, not just with track length. Every run measures itself and prints one
line on stderr plus an `elapsedSeconds` block in the JSON:

```text
[ss2] wrote /…/leadGuitar.musicxml · 842 notes · 96 bars · load 12.4s decode 213.7s total 226.1s
```

```jsonc
"elapsedSeconds": { "load": 12.4, "decode": 213.7, "notation": 0.02, "total": 226.1 }
```

`decode` is the number worth quoting; `load` is the one-time model read and is paid again on
every fresh process. Quote the figures from your own machine — with the same track, the same
device and a warm cache — or none at all. Nothing in this directory promises a duration for a
given song.

## Merging with what the App already has

The App owns the grid (`bpm / beatsPerBar`) and the chord chart. The transcription owns the
notes. `score_merge.py` keeps it that way:

```bash
python3 score_merge.py \
  --ss2 ~/.cache/splitjam/scores/<project>_leadGuitar.score.json \
  --app app_score.json \
  --out merged.score.json --musicxml merged.musicxml \
  --melody-from ss2 --harmony-from app
```

- Grid and chords come from the App; melody from the transcription. With no usable App
  document the grid falls back to the transcription's own and says so.
- Ties are re-joined before placing, so a note cut at a bar line is one note again — the count
  is conserved (`placed` counts source notes, `fragments` counts the pieces they became).
- Same tick and same pitch on both sides: the melody source wins, the other side adds
  `amplitude` weight instead of creating a duplicate.
- `--keep-app-measures N` leaves the first N bars exactly as the App had them.
- Output carries `provenance.source = "merged"` and lists where each part came from.

## Putting the chord chart back on the bars

```bash
# offline, from a saved chord_get payload
python3 chord_from_app.py --app-json chords.json --doc merged.score.json \
  --out final.score.json --musicxml final.musicxml

# live, straight from the running app
python3 chord_from_app.py --project "Midnight Drive" --doc merged.score.json --out final.score.json
```

The chart is timed on real time and knows nothing about bar lines; this is the one place the
two are reconciled. The chart replaces the document's chords by default (the chart is the
truth). A segment spanning several bars gets one mark on its first bar; `--repeat-spanning`
repeats it per bar for text exports. Labels the writer cannot parse are reported in
`unparsedChords` instead of being silently dropped, and `N.C.` counts as `noChord`, not as a
parse failure.

## Self-test, no model and no app

```bash
python3 ss2_transcribe.py --discover                       # which branch, no download, no audio
python3 ss2_transcribe.py --self-test --out /tmp/sj/self.musicxml
python3 ss2_models.py --models /tmp/sj/models --detect     # names what is missing
python3 score_merge.py --ss2 /tmp/sj/self.score.json --app app_score.json \
  --out /tmp/sj/merged.score.json --musicxml /tmp/sj/merged.musicxml
python3 chord_from_app.py --app-json chords.json --doc /tmp/sj/merged.score.json \
  --out /tmp/sj/final.score.json --musicxml /tmp/sj/final.musicxml
```

`--self-test` builds a synthetic melody, runs the same document builder and writes real
MusicXML, so the whole chain except the model itself is covered on a machine with no torch.

## Troubleshooting

| Symptom | Cause | Fix |
| --- | --- | --- |
| `--discover` says `download` although a model exists | it is not in a scanned root | `--head-path` / `--backbone-path`, or `export SPLITJAM_SS2_MODELS=<dir>` |
| It downloaded again after a previous install | that install lives in another cache | `--detect` lists every root it scanned; point at the old one or move it under `--models` |
| `--detect` sees an HF folder but reports nothing usable | only `refs/main`, no `snapshots/` — aborted download | delete that `models--…` folder, then re-run; it will fetch once |
| Service answers `/health` but `/transcribe` returns 4xx | not speaking the contract in this file | fix the service, or use `--engine model` |
| `E_NO_BEAT_GRID` from `score_set --mode events` | the project has no beat grid | write `--mode document` instead, or set `beat_mode`/`beat_bpm` first |
| Run dies on the GPU path (MPS) | some macOS/torch pairs | `--device cpu`; it is slower, not wrong |
| `--verify` lists missing files | cache incomplete or first run | `ss2_models.py --accept-license`, or point `--models` at the right cache |
| Model load raises about a remote module | transformers pinned wrong | `pip install -r requirements.txt` in the venv; do not mix system torch |
| Download stalls behind a mirror | `HF_ENDPOINT` not set for the process | `export HF_ENDPOINT=https://hf-mirror.com` before running |
| Notes land one bar late | the App's grid changed after the slices were exported | re-export the slices, or merge with `--keep-app-measures 0` |
| Chord symbols missing in MuseScore | label is not a chord (`N.C.`, a rehearsal mark) | expected: `unparsedChords` in the report lists them |
| MusicXML opens with wrong clef | `clef` comes from the document's staff | set it on the document before writing; there is no per-note clef |
