# Beat grid: four layers

The beat grid is the easiest part of this surface to get wrong. **"Downbeat" is not
writable data; it is a render/audible switch.** `beat_get` reports four layers separately so
a switch never looks like a data change.

```
source          automatic analysis or manual tapping
   ↓ multiplier + correction (beatsPerBar / downbeatAnchorTime / tempoMarkers)
applied         the bpm, beats, downbeat candidates and measure lines actually in force
   ↓ render and audible switches
render          beatLines / accent / density / snapToMeasure
metronome       enabled / volume / firstBeatTime / beatsPerMeasure
```

Tempo markers live in `correction`, so they change `applied` — not the render layer.
`beat_get` reports them under `grid.tempoMarkers`.

## Which tool touches which layer

| Tool | Layer | Constraint |
| --- | --- | --- |
| `beat_mode { mode: "tap" \| "automatic" }` | selects the source | switching to tap builds a grid from the current BPM if no manual grid exists |
| `beat_bpm { bpm }` | manual source | **tap mode only**; 30…300; automatic mode returns `E_MODE`; inert when markers exist (see below) |
| `beat_meter { beatsPerBar }` | correction | 2…16, changes how measures are divided |
| `beat_multiplier { value }` | applied tempo multiplier | automatic only; 0.5 / 1 / 2 |
| `beat_density { value }` | render | auto beat density, normalized to a power of two |
| `beat_anchor { at }` | correction | automatic mode **snaps** to the nearest beat; tap mode places it freely and rebuilds downbeats |
| `beat_anchor { clear: true }` | correction | removes the anchor |
| `beat_marker_add { at, bpm?, multiplier? }` | correction | adds a segment; snaps to a beat within 0.12 s |
| `beat_marker_move { id, at }` | correction | snaps to a beat, then clamps between its neighbours |
| `beat_marker_update { id, bpm?, multiplier? }` | correction | changes this segment only |
| `beat_marker_delete { id \| all }` | correction | destructive: needs the "Edit + delete" tier |
| `beat_diagnose` | read-only | what the app's "Beat check" card would say |
| `beat_lines { enabled }` | render | also changes the scrub step and the ruler mode |
| `beat_accent { enabled }` | render | **only changes track line thickness**, never the data |
| `beat_snap { enabled }` | render | snap to measure |
| `beat_reset { target: "correction" \| "manual" }` | reset | `correction` clears meter, anchor **and markers**; `manual` clears the tapped grid and returns to automatic |

## Tempo markers

A marker is "from here on, everything is different". Semantics, in order:

- **The first marker also governs everything before it** (back to 0:00). A marker at 0:52
  does not leave 0:00–0:52 unmanaged.
- Every marker **starts a new bar on beat 1**, so it is also what makes a downbeat land on a
  specific beat.
- In **automatic** mode the beats themselves still come from detection: a marker re-groups
  them (downbeat phase) and applies its `multiplier`. It does not invent beats.
- In **tap** mode the marker's `bpm` literally generates that segment's beats, so moving or
  editing a marker changes real beat positions.

```jsonc
// beat_get → grid
"hasTempoMarkers": true,
"tempoMarkers": [
  { "id": "B1C2…", "time": 52.0, "bpm": 70, "multiplier": 2, "actualBPM": 140 }
]
```

`bpm` is the segment's source tempo; **`actualBPM` is what you hear** (`bpm × multiplier` in
automatic mode, plain `bpm` in tap mode). Do not multiply again in your answer.

Adding a marker is the right move when the user says "it speeds up here" or "the bars should
restart here":

```
beat_get                              → read mode + existing marker ids
beat_marker_add { at: 52 }            → inherits the tempo already in force
beat_marker_update { id, multiplier: 2 }   // only when the pulse doubles
beat_get                              → verify time, actualBPM and applied.beatCount
```

Three traps, all observed:

- **`beat_bpm` does nothing once markers exist.** Every segment keeps its own marker BPM, so
  the requested BPM is reported back as `requestedBPM` next to the grid's real `bpm`, plus a
  `W_SIDE_EFFECT` warning. Change the markers, or delete them first.
- **A marker snaps, then clamps.** Adding snaps to a beat within 0.12 s (reply carries
  `W_CLAMPED` when it moved). Moving also stops 0.08 s short of a neighbour and warns.
  Never assume the time you sent is the time stored — read it back.
- **`beat_reset { target: "correction" }` deletes the markers** and reports
  `removedTempoMarkers`. That is the app's own "reset correction" behavior, not a bug.

## `beat_diagnose` (read-only)

Runs the same rules as the in-app "Beat check" card on the automatic analysis, without
re-running the model. Use it to explain a suspicious grid, then fix it with a write tool:

| Field | Means | Fix |
| --- | --- | --- |
| `meterHint.detected` / `.candidates` | detected as 3 or 6 beats per bar, and what it might really be | confirm with the user, then `beat_meter` |
| `tempoEvents[]` (`kind`, `time`, `fromBPM`, `toBPM`, `barLengths`) | one segment-level speed change or a meter change inside a bar | `beat_marker_add` / `beat_marker_update` at `time` |
| `tempoFeel` (`half` / `double`) | the detected pulse is 2× or 0.5× what people count | `beat_multiplier { value: 0.5 \| 2 }` |
| `pickup` (`beats`, `downbeatTime`) | the opening bar is incomplete; the first strong beat lands on beat N | `beat_marker_add { at: downbeatTime }` |
| `intro` (`steadyStartTime`, `seconds`) | the intro has no steady pulse | mention it; place the first marker at `steadyStartTime` if the user agrees |
| `lowConfidence` | the analysis itself is unsure | say so; do not sell a grid change as a fix |

`isEmpty: true` means nothing looked off — do not invent a problem to fix.

## Three traps

**1. Changing BPM in automatic mode always fails.** Call `beat_mode { mode: "tap" }` first.
The order is `mode` → `bpm` → `anchor`; doing it backwards silently blocks the BPM write.

**2. Anchor snapping refuses rather than placing.** Automatic mode requires the anchor to be
within `max(0.08s, min(0.35s, median beat interval × 0.35))` of a beat. Outside that you get
`E_ANCHOR_FAR` and **nothing is written**. Either pass a time closer to a beat, or switch to
tap mode.

**3. `rulerUsesDownbeats` is always `true`.** With accent off, track lines become evenly
weighted, but the ruler and the "bar.beat" readout still follow downbeats. That is an
existing inconsistency in the app, not a broken switch — `beat_get` says so in
`render.note`. Do not try to "fix" it from here.

## A typical retime

```
beat_get        { project: "<id>" }                       → look at mode and grid first
beat_mode       { project: "<id>", mode: "tap" }
beat_bpm        { project: "<id>", bpm: 92 }
beat_anchor     { project: "<id>", at: "0.35" }
beat_get        { project: "<id>" }                        → verify applied.bpm == 92
```

`at` accepts a number as a string or a number, and `"current"` when the project is open in
the player. Do not pass the string `"auto"` to `beat_anchor`: auto is a mode, not a value.

If the user describes the whole thing ("76 BPM, but it doubles at 0:52"), do it in one pass:
`beat_bpm` (or `beat_mode` first), then `beat_marker_add { at: 52, multiplier: 2 }`, then read
`beat_get` and report `actualBPM` per segment.

## Metronome

Two tools, deliberately separate from the grid:

```
metronome_set        { project: "<id>", enabled: true, volume: 0.6, beatsPerMeasure: 4 }
metronome_firstBeat  { project: "<id>", at: "0.5" }     // or "current" / "auto"
```

`metronome_firstBeat` is not the downbeat anchor. Changing the grid does not move the
metronome's first beat, and vice versa — say which one you changed. In tap mode with markers,
the grid's downbeats come from the markers, so `firstBeatTime` in the reply is the value the
grid actually uses, not necessarily the one you passed.

## Not available: `beat_analyze`

Re-running automatic analysis depends on the player's live audio session (`isSeparated`
plus an async analysis pass), which is not reliable headless. The app therefore does **not**
expose `beat.analyze` as a tool, and no error hint points at it. If the grid needs a re-run,
ask the user to do it in the app — then read the result with `beat_get` / `beat_diagnose`.

A re-run also **drops a custom beats-per-bar override**: the new detection's meter replaces
it, because the old override refers to an analysis that no longer exists. Say that out loud
when you ask the user to re-run.
