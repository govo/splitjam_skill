# Lyrics chain — vocal stem in, enhanced LRC out

Four scripts that turn the vocal stem's WAV slices into a word-timed sheet, and optionally
write it straight into the project. Nothing here uploads anything, and nothing here talks to
SplitJam except the last step (`lyrics_import` / `lyrics_get`).

```text
track_audio_slice ──► lyrics_transcribe.py ──► .lrc + .transcript.json
                            │                          │
                   lyrics_engine.py                   └──► lyrics_import { text }  (--apply)
                   (service → model → download)
                            │
        lyrics_models.py ───┴─── lyrics_asr.py
        (what is on disk)       (faster-whisper / openai-whisper)
```

| Script | Role | Needs a runtime |
| --- | --- | --- |
| `lyrics_engine.py` | decide: running service → model on disk → download; speak both service contracts | no |
| `lyrics_models.py` | find, reuse, download and verify Whisper weights | no |
| `lyrics_asr.py` | one interface over faster-whisper and openai-whisper | yes, on the local branch |
| `lrc_writer.py` | segments → enhanced LRC (word split, distribution, Latin spacing) | no |
| `lyrics_transcribe.py` | slices → 16 kHz mono → recogniser → `.lrc`, then `--apply` | only on the local branch |

`--self-test` exercises the writer, the slice planner and the seam merge with no model, no
audio and no network — that is how this chain is tested on a machine with nothing installed.

## Install

```bash
cd <skill>/scripts/lyrics                     # this directory
python3 -m venv ~/.venvs/splitjam-lyrics
~/.venvs/splitjam-lyrics/bin/pip install -r requirements.txt
```

Then `../preflight.py` confirms it (`lyrics link  ok  runtime yes · weights in place`).

`faster-whisper` is the recommended runtime: CTranslate2, int8 on CPU, no torch. If you
already have `openai-whisper` (or a `.pt` checkpoint from another project), that works too —
the chain picks the runtime that matches the weights it found.

`python3` here means the venv's interpreter; the scripts themselves are plain stdlib plus
numpy/scipy for audio I/O.

## Which recogniser runs — look before you download

`lyrics_transcribe.py` resolves its recogniser in a fixed order, cheapest first, and says
which branch it took:

| Order | Condition | What happens | Cost |
| --- | --- | --- | --- |
| 1 | a recogniser answers `/health` (or `/v1/models`) | slices are POSTed; no model is loaded here | milliseconds to probe |
| 2 | a model **and** the runtime that reads it are on disk | loaded in place, no network at all | nothing |
| 3 | neither | only the missing model is fetched, then local recognition | ~75 MB … 3.1 GB, once |

Ask first, download later:

```bash
python3 scripts/lyrics/lyrics_transcribe.py --discover
```

```jsonc
{
  "engine": "local-model",
  "reason": "model already on disk — /Users/you/.cache/whisper/medium.pt (openai-whisper, …); nothing to download",
  "modelPath": "/Users/you/.cache/whisper/medium.pt",
  "modelFormat": "openai-whisper",
  "requiresDownload": false,
  "probed": [ … every URL, with the reason it was probed … ],
  "models": { "available": [ … ], "backends": ["faster-whisper"], "scanned": [ … ] }
}
```

`--engine` pins one branch and makes the other two fail loudly instead of falling through:

| Flag | Behaviour |
| --- | --- |
| `--engine auto` (default) | service → local model → download |
| `--engine service` | only a service; with `--service-url` that URL is the whole search space |
| `--engine model` | only weights already on disk; never downloads |
| `--engine download` | fails with the install hint if no runtime is present, so a 1.5 GB download is never wasted |

### Never download twice

`lyrics_models.py --detect` is read-only and answers "what is already here":

```bash
python3 scripts/lyrics/lyrics_models.py --detect
python3 scripts/lyrics/lyrics_models.py --verify      # complete *and* loadable
python3 scripts/lyrics/lyrics_models.py --list        # sizes, before committing
```

It scans, in this order: `--model-path`, the skill manifest, `~/.cache/splitjam/models/lyrics`
(including its `hf/` and `pt/`), `$SPLITJAM_WHISPER_MODELS`, `~/.cache/whisper`, and every
Hugging Face cache (`$HF_HUB_CACHE`, `$HF_HOME/hub`, `~/.cache/huggingface/hub`).

Two formats are understood, and **they are not interchangeable**:

| On disk | Format | Runtime |
| --- | --- | --- |
| `*.pt` (`~/.cache/whisper/medium.pt`) | OpenAI checkpoint | `openai-whisper` (torch) |
| dir with `config.json` + `model.bin` | CTranslate2 snapshot (`Systran/faster-whisper-*`) | `faster-whisper` |

A directory counts only with both a config **and** a weight file: `models--Systran--…/refs/main`
without `snapshots/` is an interrupted download, not a model. A model whose runtime is missing
is still reported as "on disk, no download needed" — the fix is `pip install <package>`, not a
second copy in the other format.

| Size | First download | Notes |
| --- | --- | --- |
| `tiny` | ~75 MB | smoke tests only |
| `small` | ~484 MB | fast, noticeably rougher on Chinese |
| `medium` (default) | ~1.5 GB | the usual quality/size trade-off |
| `large-v3` | ~3.1 GB | best on dense mixes, slow on CPU |
| `large-v3-turbo` | ~1.6 GB | near-large quality, much faster |

Whisper weights and code are MIT-licensed; there is no licence gate and no attribution
requirement attached to the sheet. They run in your own Python environment and are not part
of the SplitJam app.

## Service contracts

Both are loopback HTTP. Times are **relative to each file**; the caller adds the slice offset,
which is why one file goes per request.

**SplitJam contract** — JSON in, JSON out, the service reads the file path itself:

```text
GET  {base}/health
  -> {"ok": true, "service": "whisper", "capabilities": ["lyrics.transcribe"]}

POST {base}/transcribe
     {"audioPaths": ["/abs/x_vocals_0-60_mono.wav"], "language": "zh", "wordTimestamps": true}
  -> {"segments": [{"start": 0.4, "end": 2.1, "text": "往日的歌",
                    "words": [{"start": 0.4, "end": 0.9, "text": "往日"}]}],
      "language": "zh", "durationSeconds": 60.0}
```

**OpenAI-compatible contract** — what whisper.cpp's server, `faster-whisper-server` and
LM Studio expose. No health route is required; `/v1/models` is enough to recognise it:

```text
POST {base}/v1/audio/transcriptions      multipart/form-data
     file=@x.wav, model=whisper-1, response_format=verbose_json,
     timestamp_granularities[]=word, language=zh
  -> {"text": "…", "language": "zh",
      "segments": [{"start": …, "end": …, "text": "…",
                    "words": [{"word": "往", "start": …, "end": …}]}]}
```

Word timestamps need `verbose_json` (and `timestamp_granularities[]=word` where supported).
A server that returns line times only is still usable: the line is then distributed across
its characters and the report says `estimated`.

Discovery: `--service-url`, then `$SPLITJAM_LYRICS_SERVICE` / `$SPLITJAM_ASR_SERVICE` /
`$WHISPER_SERVICE_URL`, then `~/.cache/splitjam/lyrics_service.json` (`{"url": …, "token": …}`),
then loopback ports 48325–48327 and 48322–48324. A health payload has to say it is a speech
recogniser; `{"ok": true}` alone is rejected because every second dev server answers that.

**A remote URL is never auto-discovered.** Naming one with `--service-url` (plus `--api-key`)
is a deliberate choice to upload the vocal stem — a different privacy decision from the local
path, and worth saying out loud before doing it.

## Output: one shape, enhanced LRC

```
[ti:羽毛鳞刺]
[ar:Dear Jane]
[00:12.34]<00:12.34>往<00:12.56>日<00:12.78>的<00:13.00>歌
```

- One `<` anywhere makes the App's importer use the enhanced parser for the whole file, so
  every line is written enhanced — mixing the `[..]`-per-word shape in would drop those rows.
- A Chinese "word" from Whisper is often a whole phrase. It is split into characters and the
  phrase's span is shared out by character weight, so the highlight follows the syllable.
- Punctuation gets a fifth of a character's weight; it never takes a full beat.
- Latin words keep their space **inside the previous tag**, because text belongs to the tag
  before it: a space between tags would become part of the earlier word anyway, and the joined
  line text has to match the sheet.
- Word starts are clamped into the line and never go backwards.
- `format` in the summary is `wordEnhanced` when any word tag was written, `lrc` otherwise.

The summary says where the timing came from: `wordTiming: "model"` when the recogniser
returned word times, `"estimated"` when a line had to be distributed. Both are honest; only
the first is "recognised syllable by syllable".

## Slices, overlaps and the seam

The App names slices `<project>_<stem>_<start>-<end>[_mono].wav` and caps an inline audio
block at 8 MiB, so a 4-minute stem arrives as several files. Those ranges are the time base:

- a slice is placed at its named start, not appended blindly;
- a 2 s overlap with the previous slice is trimmed before recognition — otherwise the seam
  phrase is transcribed twice and lands twice;
- a gap between slices is kept as a gap: the song did not get shorter;
- when the names carry no range, slices are placed back to back and the summary says
  `slicePlan: "back to back"` — check the sheet if that is not what you wanted;
- after all slices, identical segments that overlap within 0.35 s are dropped (Whisper repeats
  the previous phrase at the start of the next slice), and the count is reported as
  `seamDropped`. The window is small on purpose: a repeated chorus line a second later is a
  real lyric, not a seam.

Audio is read with `soundfile`, falling back to stdlib `wave`; resampling to 16 kHz uses
torchaudio, then scipy, then linear interpolation. **No ffmpeg is required.**

## Writing it into the project

```bash
python3 scripts/lyrics/lyrics_transcribe.py --audio … --stem vocals --apply --project <id> --dry-run
python3 scripts/lyrics/lyrics_transcribe.py --audio … --stem vocals --apply --project <id>
```

- `--dry-run` goes through the App's real parser and returns `lineCount` / `wordCount` /
  `format` without changing anything. Do this first when replacing a sheet.
- On success the sheet is read back with `lyrics_get { format: "json" }` and the counts are
  compared; the import's `revision` is carried into any later `lyrics_offset` call as
  `expectRevision`.
- If the App is not running, or the project is ambiguous, the LRC is still on disk and the
  error says what to fix. Nothing is half-written.

## Failures worth knowing

| Result | Meaning | Move |
| --- | --- | --- |
| `no speech was recognised` | instrumental mix, wrong stem, or silence | check it is `stem:vocals`; nothing was written |
| `its runtime is not installed` | weights exist, package does not | `pip install faster-whisper` (or `openai-whisper`) — do not re-download |
| `no Whisper runtime is installed…` | download branch with no reader | install first; the message names the package |
| `--engine service … nothing answered` | service down or URL wrong | start it, or use `--engine model` |
| `HTTP 404` on `/v1/audio/transcriptions` | server is not OpenAI-compatible | use the SplitJam contract, or point at the right base URL |
| `E_INVALID_ARG` from `lyrics_import` | the App could not parse the text | the hint names the reason; the `.lrc` on disk is the input |
| `E_FORBIDDEN` | permission tier is Read only | the user raises it in Settings → MCP Server |
| `E_CONFLICT_REVISION` | the project changed after your read | re-read `project_get`, then write with the fresh revision |

## Measured on this machine

Only what was actually run, on an Apple-silicon Mac with no GPU:

| Case | Result |
| --- | --- |
| `--self-test` (writer + planner + merge) | 3 lines, 10 word tags, `wordEnhanced`, 0.1 s |
| fake SplitJam-contract service, 2 slices of 3 s with 2 s overlap | 4 lines, 16 tags, 5.0 s timeline, 1.0 s |
| fake OpenAI-contract service, same input | 4 lines, 16 tags, 0.8 s |
| `lyrics_import --dryRun` of that sheet in the real App | 4 lines, 16 words, `wordEnhanced` |
| `faster-whisper` + `tiny`, 4.9 s of Chinese speech, CPU | 74.6 MB fetched in 6 s; 1 line, 22 word tags, `wordTiming: "model"`, 9.6 s total |
| the same file again | model reused from the skill cache — `reused, nothing downloaded` |
| real result through `lyrics_import --dryRun` | 1 line, 22 words, `wordEnhanced` |

No `medium`/`large` timing is quoted: it depends on the size, the machine and the number of
slices, and a made-up number is worse than none. The script prints real `elapsedSeconds` and
the recognised language on every run.
