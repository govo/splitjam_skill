# Tool reference

Generated from `tools/list` (62 tools, schema negotiated at handshake).
**Do not edit by hand** — run `scripts/gen-tools.sh` against a running app.

Tool names are the operation ids with `.` replaced by `_` (`track.audio.slice` →
`track_audio_slice`). Some MCP clients prefix them with the server name, e.g.
`mcp__splitjam__track_gain`.

Every tool also accepts `project` (omit when the app has exactly one project).
Writing tools accept `dryRun` and `expectRevision`.

## Projects

| Tool | Description | Parameters |
| --- | --- | --- |
| `project_create` | Import one audio/video file as a new project and (optionally) separate it in the same run. Writes to the project; pass `dryRun: true` to validate without writing. Requires: conditional (free: 3 draft imports + 3 separations per 7 days; high-precision / guitarist / refinements are Pro). Category: project. | `dryRun?` (boolean)<br>`expectRevision?` (string)<br>`model?` (4-stem \| 6-stem \| hybrid \| high-precision \| guitarist \| none)<br>`name?` (string)<br>`path?` (string)<br>`quality?` (fast \| precise)<br>`stems?` (string)<br>`upload?` (string) |
| `project_get` | Project metadata, tracks, beat, sections and chords. Read-only. Category: project. | `project?` (string) |
| `project_list` | List projects with id, name, duration and revision. Read-only. Category: project. | — |
| `project_note` | Set or clear the project note. Writes to the project; pass `dryRun: true` to validate without writing. Category: project. | `dryRun?` (boolean)<br>`expectRevision?` (string)<br>`project?` (string)<br>`text` (string) |
| `project_rename` | Rename a project. Writes to the project; pass `dryRun: true` to validate without writing. Category: project. | `dryRun?` (boolean)<br>`expectRevision?` (string)<br>`name` (string)<br>`project?` (string) |
| `project_star` | Star or unstar a project. Writes to the project; pass `dryRun: true` to validate without writing. Category: project. | `dryRun?` (boolean)<br>`expectRevision?` (string)<br>`project?` (string)<br>`starred?` (boolean) |

## Tracks

| Tool | Description | Parameters |
| --- | --- | --- |
| `track_audio_file` | Audio file path with format and duration. Read-only. Category: track. | `project?` (string)<br>`track` (string) |
| `track_audio_peaks` | Normalized peak buckets for a track. Read-only. Category: track. | `buckets?` (integer 8...20000)<br>`channel?` (both \| left \| right)<br>`project?` (string)<br>`track` (string) |
| `track_audio_slice` | Export a time range of one track as WAV. Read-only. Category: track. | `mono?` (boolean)<br>`out?` (string)<br>`project?` (string)<br>`range` (string)<br>`track` (string) |
| `track_extension` | Show or hide a refined extension stem. Writes to the project; pass `dryRun: true` to validate without writing. Requires: pro (stem_split_pro). Category: track. | `dryRun?` (boolean)<br>`expectRevision?` (string)<br>`project?` (string)<br>`track` (string)<br>`visible?` (boolean) |
| `track_fold` | Hide a track lane on the timeline (does not mute). Writes to the project; pass `dryRun: true` to validate without writing. Category: track. | `dryRun?` (boolean)<br>`expectRevision?` (string)<br>`folded?` (boolean)<br>`project?` (string)<br>`track` (string) |
| `track_gain` | Set linear gain 0...2. Writes to the project; pass `dryRun: true` to validate without writing. Requires: conditional (free clamps to 1.0 (boosted_stem_volume)). Category: track. | `dryRun?` (boolean)<br>`expectRevision?` (string)<br>`project?` (string)<br>`strict?` (boolean)<br>`track` (string)<br>`value` (number 0...2) |
| `track_get` | One track by ref. Read-only. Category: track. | `project?` (string)<br>`track` (string) |
| `track_list` | All tracks of a project with gain, pan, mute, solo, fold. Read-only. Category: track. | `project?` (string) |
| `track_move` | Move a track after another track. Writes to the project; pass `dryRun: true` to validate without writing. Category: track. | `after?` (string)<br>`dryRun?` (boolean)<br>`expectRevision?` (string)<br>`project?` (string)<br>`track` (string) |
| `track_mute` | Mute or unmute a track. Writes to the project; pass `dryRun: true` to validate without writing. Category: track. | `dryRun?` (boolean)<br>`expectRevision?` (string)<br>`muted?` (boolean)<br>`project?` (string)<br>`track` (string) |
| `track_pan` | Set stereo pan -1...+1. Writes to the project; pass `dryRun: true` to validate without writing. Category: track. | `dryRun?` (boolean)<br>`expectRevision?` (string)<br>`project?` (string)<br>`track` (string)<br>`value` (number -1...1) |
| `track_solo` | Solo or unsolo a track. Writes to the project; pass `dryRun: true` to validate without writing. Category: track. | `dryRun?` (boolean)<br>`expectRevision?` (string)<br>`project?` (string)<br>`soloed?` (boolean)<br>`track` (string) |

## Mixer

| Tool | Description | Parameters |
| --- | --- | --- |
| `mixer_masterPan` | Master pan -1...+1. Writes to the project; pass `dryRun: true` to validate without writing. Category: mixer. | `dryRun?` (boolean)<br>`expectRevision?` (string)<br>`project?` (string)<br>`value` (number -1...1) |
| `mixer_masterVolume` | Master volume 0...1. Writes to the project; pass `dryRun: true` to validate without writing. Category: mixer. | `dryRun?` (boolean)<br>`expectRevision?` (string)<br>`project?` (string)<br>`value` (number 0...1) |
| `mixer_pitch` | Pitch shift in semitones or cents. Writes to the project; pass `dryRun: true` to validate without writing. Requires: conditional (free: +-3 semitones, 2 changes / 30 min). Category: mixer. | `cents?` (integer -100...100)<br>`dryRun?` (boolean)<br>`expectRevision?` (string)<br>`project?` (string)<br>`semitones?` (integer -12...12) |
| `mixer_speed` | Playback speed 0.1...2.0. Writes to the project; pass `dryRun: true` to validate without writing. Requires: conditional (free clamps to 0.75...1.0 (advanced_speed)). Category: mixer. | `dryRun?` (boolean)<br>`expectRevision?` (string)<br>`project?` (string)<br>`strict?` (boolean)<br>`value` (number 0.1...2) |

## Beat grid

| Tool | Description | Parameters |
| --- | --- | --- |
| `beat_accent` | Toggle downbeat accent (rebuilds beat track in auto mode). Writes to the project; pass `dryRun: true` to validate without writing. Category: beat. | `dryRun?` (boolean)<br>`enabled?` (boolean)<br>`expectRevision?` (string)<br>`project?` (string) |
| `beat_anchor` | Set or clear the downbeat anchor. Writes to the project; pass `dryRun: true` to validate without writing. Category: beat. | `at?` (string)<br>`clear?` (boolean)<br>`dryRun?` (boolean)<br>`expectRevision?` (string)<br>`project?` (string) |
| `beat_bpm` | Set manual BPM (tap mode only, 30...300). Writes to the project; pass `dryRun: true` to validate without writing. Category: beat. | `bpm` (number 30...300)<br>`dryRun?` (boolean)<br>`expectRevision?` (string)<br>`project?` (string) |
| `beat_density` | Set auto beat density (power of two). Writes to the project; pass `dryRun: true` to validate without writing. Category: beat. | `dryRun?` (boolean)<br>`expectRevision?` (string)<br>`project?` (string)<br>`value` (number) |
| `beat_get` | Beat grid split into source / applied / render / metronome. Read-only. Category: beat. | `includeBeats?` (boolean)<br>`project?` (string) |
| `beat_lines` | Toggle Beat Lines (also changes scrub step and ruler mode). Writes to the project; pass `dryRun: true` to validate without writing. Category: beat. | `dryRun?` (boolean)<br>`enabled?` (boolean)<br>`expectRevision?` (string)<br>`project?` (string) |
| `beat_meter` | Set beats per bar 2...16. Writes to the project; pass `dryRun: true` to validate without writing. Category: beat. | `beatsPerBar` (integer 2...16)<br>`dryRun?` (boolean)<br>`expectRevision?` (string)<br>`project?` (string) |
| `beat_mode` | Switch tap / automatic beat mode. Writes to the project; pass `dryRun: true` to validate without writing. Category: beat. | `dryRun?` (boolean)<br>`expectRevision?` (string)<br>`mode` (tap \| automatic)<br>`project?` (string) |
| `beat_multiplier` | Set beat tempo multiplier 0.5 / 1 / 2 (auto only). Writes to the project; pass `dryRun: true` to validate without writing. Category: beat. | `dryRun?` (boolean)<br>`expectRevision?` (string)<br>`project?` (string)<br>`value` (number) |
| `beat_reset` | Reset grid correction or manual grid. Writes to the project; pass `dryRun: true` to validate without writing. Category: beat. | `dryRun?` (boolean)<br>`expectRevision?` (string)<br>`project?` (string)<br>`target?` (correction \| manual) |
| `beat_snap` | Toggle snap to measure (independent from Beat Lines). Writes to the project; pass `dryRun: true` to validate without writing. Category: beat. | `dryRun?` (boolean)<br>`enabled?` (boolean)<br>`expectRevision?` (string)<br>`project?` (string) |

## Metronome

| Tool | Description | Parameters |
| --- | --- | --- |
| `metronome_firstBeat` | Set, clear or auto the metronome first beat. Writes to the project; pass `dryRun: true` to validate without writing. Category: metronome. | `at` (string)<br>`dryRun?` (boolean)<br>`expectRevision?` (string)<br>`project?` (string) |
| `metronome_set` | Metronome enabled / volume / beats per measure. Writes to the project; pass `dryRun: true` to validate without writing. Category: metronome. | `beatsPerMeasure?` (integer 2...16)<br>`dryRun?` (boolean)<br>`enabled?` (boolean)<br>`expectRevision?` (string)<br>`project?` (string)<br>`volume?` (number 0...1) |

## Sections

| Tool | Description | Parameters |
| --- | --- | --- |
| `section_activate` | Activate a section as the A/B loop. Writes to the project; pass `dryRun: true` to validate without writing. Category: section. | `dryRun?` (boolean)<br>`expectRevision?` (string)<br>`id` (string)<br>`project?` (string) |
| `section_create` | Create a practice section. Writes to the project; pass `dryRun: true` to validate without writing. Requires: conditional (free up to 3 (multiple_sections)). Category: section. | `dryRun?` (boolean)<br>`end` (number)<br>`expectRevision?` (string)<br>`project?` (string)<br>`start` (number)<br>`title?` (string) |
| `section_deactivate` | Clear the A/B loop. Writes to the project; pass `dryRun: true` to validate without writing. Category: section. | `dryRun?` (boolean)<br>`expectRevision?` (string)<br>`project?` (string) |
| `section_delete` | Delete a practice section. Writes to the project; pass `dryRun: true` to validate without writing. Destructive: needs the "Edit + delete" permission tier. Category: section. | `confirm?` (boolean)<br>`dryRun?` (boolean)<br>`expectRevision?` (string)<br>`id` (string)<br>`project?` (string) |
| `section_list` | Practice sections of a project. Read-only. Category: section. | `project?` (string) |
| `section_lock` | Lock or unlock a section. Writes to the project; pass `dryRun: true` to validate without writing. Category: section. | `all?` (boolean)<br>`dryRun?` (boolean)<br>`expectRevision?` (string)<br>`id?` (string)<br>`locked?` (boolean)<br>`project?` (string) |
| `section_update` | Update a section range or title. Writes to the project; pass `dryRun: true` to validate without writing. Category: section. | `dryRun?` (boolean)<br>`end?` (number)<br>`expectRevision?` (string)<br>`id` (string)<br>`project?` (string)<br>`start?` (number)<br>`title?` (string) |

## Chords

| Tool | Description | Parameters |
| --- | --- | --- |
| `chord_display` | Toggle degree display. Writes to the project; pass `dryRun: true` to validate without writing. Category: chord. | `degree?` (boolean)<br>`dryRun?` (boolean)<br>`expectRevision?` (string)<br>`project?` (string) |
| `chord_get` | Chord segments, key and bar notes. Read-only. Category: chord. | `project?` (string) |
| `chord_key` | Set or auto the displayed key. Writes to the project; pass `dryRun: true` to validate without writing. Category: chord. | `auto?` (boolean)<br>`dryRun?` (boolean)<br>`expectRevision?` (string)<br>`mode?` (major \| minor)<br>`project?` (string)<br>`root?` (string) |
| `chord_note_delete` | Delete a chord bar note. Writes to the project; pass `dryRun: true` to validate without writing. Destructive: needs the "Edit + delete" permission tier. Category: chord. | `dryRun?` (boolean)<br>`expectRevision?` (string)<br>`id` (string)<br>`project?` (string) |
| `chord_note_set` | Set the chord note of a bar. Writes to the project; pass `dryRun: true` to validate without writing. Category: chord. | `bar` (integer)<br>`dryRun?` (boolean)<br>`expectRevision?` (string)<br>`project?` (string)<br>`text` (string) |

## Lyrics

| Tool | Description | Parameters |
| --- | --- | --- |
| `lyrics_get` | Lyrics as json, lrc or plain text. Read-only. Category: lyrics. | `format?` (json \| lrc \| plain)<br>`project?` (string) |
| `lyrics_import` | Parse and save LRC, word-by-word or plain lyrics text to a project. Writes to the project; pass `dryRun: true` to validate without writing. Category: lyrics. | `album?` (string)<br>`artist?` (string)<br>`dryRun?` (boolean)<br>`expectRevision?` (string)<br>`keepOffset?` (boolean)<br>`offset?` (number -60...60)<br>`project?` (string)<br>`text` (string)<br>`title?` (string) |
| `lyrics_offset` | Set, adjust or reset the global lyrics offset. Writes to the project; pass `dryRun: true` to validate without writing. Category: lyrics. | `delta?` (number -60...60)<br>`dryRun?` (boolean)<br>`expectRevision?` (string)<br>`offset?` (number -60...60)<br>`project?` (string)<br>`reset?` (boolean) |
| `lyrics_search` | Search online lyrics sources (Karalyr / LRCLIB / Lyrics.ovh). Read-only, but uses the network. Read-only. Category: lyrics. | `album?` (string)<br>`artist?` (string)<br>`index?` (integer)<br>`limit?` (integer 1...50)<br>`project?` (string)<br>`query?` (string)<br>`source?` (all \| karalyr \| lrclib \| lyricsOvh)<br>`track?` (string) |

## Entitlement

| Tool | Description | Parameters |
| --- | --- | --- |
| `entitlement_get` | Current entitlement snapshot (no network). Read-only. Category: entitlement. | — |
| `entitlement_refresh` | Refresh customer info, then return snapshot. Read-only. Category: entitlement. | — |
| `entitlement_restore` | Restore purchases. Requires the app in foreground. Read-only. Category: entitlement. | — |

## Capabilities

| Tool | Description | Parameters |
| --- | --- | --- |
| `capabilities` | Operation catalog with entitlement requirements. Read-only. Category: capabilities. | — |

## Ping

| Tool | Description | Parameters |
| --- | --- | --- |
| `ping` | Round-trip health check. Read-only. Category: ping. | — |

## Schema

| Tool | Description | Parameters |
| --- | --- | --- |
| `schema` | Full operation catalog with parameters. Read-only. Category: schema. | — |

## Separation

| Tool | Description | Parameters |
| --- | --- | --- |
| `separation_cancel` | Cancel the running separation job. Writes to the project; pass `dryRun: true` to validate without writing. Category: separation. | `dryRun?` (boolean)<br>`expectRevision?` (string)<br>`id?` (string) |
| `separation_extension` | Refine a separated project into instrument sub-stems (guitar, brass, sax, strings, synth, vocals...). Writes to the project; pass `dryRun: true` to validate without writing. Requires: pro (stem_split_pro). Category: separation. | `dryRun?` (boolean)<br>`expectRevision?` (string)<br>`project?` (string)<br>`quality?` (fast \| precise)<br>`stems` (string) |
| `separation_job` | Poll a separation job: stage, progress, resulting project. Read-only. Category: separation. | `id?` (string) |
| `separation_run` | Separate a project that was imported without separation. Writes to the project; pass `dryRun: true` to validate without writing. Requires: conditional (free: 3 separations per 7 days). Category: separation. | `dryRun?` (boolean)<br>`expectRevision?` (string)<br>`model?` (4-stem \| 6-stem \| hybrid \| high-precision \| guitarist)<br>`project?` (string)<br>`quality?` (fast \| precise)<br>`stems?` (string) |

## Version

| Tool | Description | Parameters |
| --- | --- | --- |
| `version` | App version, schema version and transport. Read-only. Category: version. | — |

`?` marks an optional parameter. Required ones have no marker.


## Transport: `POST /v1/upload` (not a tool)

`project_create` needs audio, and MCP parameters cannot carry megabytes, so the app
also serves a raw upload endpoint on the same loopback port with the same bearer token:

```bash
curl -X POST "http://127.0.0.1:48321/v1/upload?name=song.wav" \
  -H "Authorization: Bearer $SPLITJAM_TOKEN" \
  -H "Content-Type: application/octet-stream" \
  --data-binary @song.wav
# → {"ok":true,"upload":"<uuid>","fileName":"song.wav","bytes":5642972}
```

Then pass `upload: "<uuid>"` to `project_create`. Rules, all verified against a live app:

| Rule | Behaviour |
| --- | --- |
| Size cap | 64 MB per file. Over it: `413` with `E_INVALID_ARG`, nothing written. Pro does not lift it. |
| Lifetime | An upload is consumed by the import that uses it; a second use is `E_NOT_FOUND`. Unused ones are swept after 6 hours. |
| Sandbox | This is the only way in. `path` reaches files the app already sees; the sandbox blocks `open()`, not `stat()`. |
| Error shape | Same envelope as the JSON-RPC tools: `{ok:false, error:{code,message,hint}}`. |

`mcp.py upload <file>` wraps all of this and prints the id.

## Since which version

This file lists what exists. Which build introduced each tool — plus the app's version
timeline — is in `versions.md`, generated by `scripts/gen-versions.py`.
