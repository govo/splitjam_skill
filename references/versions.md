# Version map — which build introduced which tool

The authoritative question is always what the *running* app answers: `toolCount` from
`ping` / `doctor`, and `capabilities` for what is actually implemented. This file only
says **when** something appeared, so an agent can explain a missing tool instead of
guessing that it was removed.

Current target: **SplitJam 2.4.5** (BUILD 378), schema 3, **81 tools** (source catalog — when this file was generated the running app was an older build, missing 6 tool(s)).

## App versions

| Version | First build | Date | What it added to the MCP surface |
| --- | --- | --- | --- |
| 2.1.0 | `7b591e04` | 2026-10-16 | app rename to SplitJam; no MCP server yet |
| 2.1.1 | `2b1deb39` | 2026-10-23 | — |
| 2.1.2 | `1d2fb21e` | 2026-10-24 | — |
| 2.1.3 | `c151042b` | 2026-10-30 | — |
| 2.2.0 | `a816d01e` | 2026-10-31 | automatic AAC conversion |
| 2.2.1 | `465e8b06` | 2026-11-03 | — |
| 2.3.0 | `e77f458f` | 2026-11-05 | **MCP server ships** — projects, tracks, beat grid, sections, chords, scores, export, entitlements, lyrics (except import) |
| 2.3.1 | `b1be6ec8` | 2026-11-09 | `lyrics_import` |
| 2.4.0 | `25d4615e` | 2026-11-10 | separation memory work |
| 2.4.1 | `7800aace` | 2026-11-10 | import + separation tools (BUILD 343) |
| 2.4.2 | `3163bc4a` | 2026-11-12 | — |
| 2.4.3 | `3ba0193b` | 2026-11-16 | — |
| 2.4.4 | `47902e57` | 2026-11-19 | — |
| 2.4.5 | `1f81a762` | 2026-11-21 | — |

## Tools by area

`since` is the first app version whose release contained the tool. Two values are not
versions: `uncommitted` means the op is in the source but in no commit yet, and
`<version>+ unreleased` means it is committed but no shipped `MARKETING_VERSION` has it.

### beat grid

| Tool | Op | Since |
| --- | --- | --- |
| `beat_accent` | `beat.accent` | 2.3.0 |
| `beat_anchor` | `beat.anchor` | 2.3.0 |
| `beat_bpm` | `beat.bpm` | 2.3.0 |
| `beat_density` | `beat.density` | 2.3.0 |
| `beat_diagnose` | `beat.diagnose` | uncommitted |
| `beat_get` | `beat.get` | 2.3.0 |
| `beat_lines` | `beat.lines` | 2.3.0 |
| `beat_marker_add` | `beat.marker.add` | uncommitted |
| `beat_marker_delete` | `beat.marker.delete` | uncommitted |
| `beat_marker_move` | `beat.marker.move` | uncommitted |
| `beat_marker_update` | `beat.marker.update` | uncommitted |
| `beat_meter` | `beat.meter` | 2.3.0 |
| `beat_mode` | `beat.mode` | 2.3.0 |
| `beat_multiplier` | `beat.multiplier` | 2.3.0 |
| `beat_reset` | `beat.reset` | 2.3.0 |
| `beat_snap` | `beat.snap` | 2.3.0 |

### capabilities

| Tool | Op | Since |
| --- | --- | --- |
| `capabilities` | `capabilities` | 2.3.0 |

### chords

| Tool | Op | Since |
| --- | --- | --- |
| `chord_display` | `chord.display` | 2.3.0 |
| `chord_get` | `chord.get` | 2.3.0 |
| `chord_key` | `chord.key` | 2.3.0 |
| `chord_note_delete` | `chord.note.delete` | 2.3.0 |
| `chord_note_set` | `chord.note.set` | 2.3.0 |
| `chord_sheet_export` | `chord.sheet.export` | 2.4.2 |
| `chord_sheet_get` | `chord.sheet.get` | 2.4.2 |
| `chord_sheet_patch` | `chord.sheet.patch` | 2.4.2 |
| `chord_sheet_set` | `chord.sheet.set` | 2.4.2 |

### entitlements

| Tool | Op | Since |
| --- | --- | --- |
| `entitlement_get` | `entitlement.get` | 2.3.0 |
| `entitlement_refresh` | `entitlement.refresh` | 2.3.0 |
| `entitlement_restore` | `entitlement.restore` | 2.3.0 |

### gates

| Tool | Op | Since |
| --- | --- | --- |
| `gate_cancel` | `gate.cancel` | 2.4.2 |
| `gate_wait` | `gate.wait` | 2.4.2 |

### lyrics

| Tool | Op | Since |
| --- | --- | --- |
| `lyrics_get` | `lyrics.get` | 2.3.0 |
| `lyrics_import` | `lyrics.import` | 2.3.1 |
| `lyrics_line_offset` | `lyrics.line.offset` | uncommitted |
| `lyrics_offset` | `lyrics.offset` | 2.3.0 |
| `lyrics_search` | `lyrics.search` | 2.3.0 |

### metronome

| Tool | Op | Since |
| --- | --- | --- |
| `metronome_firstBeat` | `metronome.firstBeat` | 2.3.0 |
| `metronome_set` | `metronome.set` | 2.3.0 |

### mixer

| Tool | Op | Since |
| --- | --- | --- |
| `mixer_masterPan` | `mixer.masterPan` | 2.3.0 |
| `mixer_masterVolume` | `mixer.masterVolume` | 2.3.0 |
| `mixer_pitch` | `mixer.pitch` | 2.3.0 |
| `mixer_speed` | `mixer.speed` | 2.3.0 |

### ping

| Tool | Op | Since |
| --- | --- | --- |
| `ping` | `ping` | 2.3.0 |

### projects

| Tool | Op | Since |
| --- | --- | --- |
| `project_create` | `project.create` | 2.4.2 |
| `project_get` | `project.get` | 2.3.0 |
| `project_list` | `project.list` | 2.3.0 |
| `project_note` | `project.note` | 2.3.0 |
| `project_rename` | `project.rename` | 2.3.0 |
| `project_star` | `project.star` | 2.3.0 |

### schema

| Tool | Op | Since |
| --- | --- | --- |
| `schema` | `schema` | 2.3.0 |

### scores

| Tool | Op | Since |
| --- | --- | --- |
| `score_delete` | `score.delete` | 2.4.2 |
| `score_export` | `score.export` | 2.4.2 |
| `score_get` | `score.get` | 2.4.2 |
| `score_list` | `score.list` | 2.4.2 |
| `score_method_get` | `score.method.get` | 2.4.5+ unreleased |
| `score_method_set` | `score.method.set` | 2.4.5+ unreleased |
| `score_set` | `score.set` | 2.4.2 |

### sections

| Tool | Op | Since |
| --- | --- | --- |
| `section_activate` | `section.activate` | 2.3.0 |
| `section_create` | `section.create` | 2.3.0 |
| `section_deactivate` | `section.deactivate` | 2.3.0 |
| `section_delete` | `section.delete` | 2.3.0 |
| `section_list` | `section.list` | 2.3.0 |
| `section_lock` | `section.lock` | 2.3.0 |
| `section_update` | `section.update` | 2.3.0 |

### separation

| Tool | Op | Since |
| --- | --- | --- |
| `separation_cancel` | `separation.cancel` | 2.4.2 |
| `separation_extension` | `separation.extension` | 2.4.2 |
| `separation_job` | `separation.job` | 2.4.2 |
| `separation_run` | `separation.run` | 2.4.2 |

### tracks

| Tool | Op | Since |
| --- | --- | --- |
| `track_audio_file` | `track.audio.file` | 2.3.0 |
| `track_audio_peaks` | `track.audio.peaks` | 2.3.0 |
| `track_audio_slice` | `track.audio.slice` | 2.3.0 |
| `track_extension` | `track.extension` | 2.3.0 |
| `track_fold` | `track.fold` | 2.3.0 |
| `track_gain` | `track.gain` | 2.3.0 |
| `track_get` | `track.get` | 2.3.0 |
| `track_list` | `track.list` | 2.3.0 |
| `track_move` | `track.move` | 2.3.0 |
| `track_mute` | `track.mute` | 2.3.0 |
| `track_pan` | `track.pan` | 2.3.0 |
| `track_solo` | `track.solo` | 2.3.0 |

### version

| Tool | Op | Since |
| --- | --- | --- |
| `version` | `version` | 2.3.0 |

## Summary

| Since | Tools |
| --- | --- |
| 2.3.0 | 56 |
| 2.3.1 | 1 |
| 2.4.2 | 16 |
| 2.4.5+ unreleased | 2 |
| uncommitted | 6 |

## Catalog entries the app does not implement

These exist in `AutomationCatalog` but are never projected into `tools/list`, so they
have no version: `capabilities` reports them as `implemented: false`. Asking for one
returns the catalog entry, not a result.

`beat.analyze`, `chord.recognize`, `chord.segments.set`, `export.mix`, `export.stems`, `project.compress`, `project.delete`, `section.analyze`, `track.audio.set`, `track.create`
