---
name: muvid
description: >-
  Use when the user wants to make a music video from a song. Triggers on "make a
  music video", "turn this song into a video", "/muvid", or any work inside a
  muvid project folder (look for project.json with muvid schema_version). Drives
  muvid's NARRATIVE, shot-by-shot pipeline: transcribing the lyrics off the
  audio, aligning them, casting characters, establishing environments, writing
  the script, rendering shots. Also the router to muvid's one-command surfaces —
  song in, video out, no project folder: lyric video, karaoke, kinetic
  typography, concrete poem, CALLIGRAM, audio visualizer, and assembling N phone
  recordings of one gig. If the user has no audio file, muvid cannot make one —
  see "muvid needs a song" below.
---

# muvid — guide a user from song to music video

## First: which half of muvid does this user want?

There are two different things in this package and they share no pipeline.
Choosing wrong is expensive in one direction — `muvid init` is the first command
of the pipeline below, and a user who wanted their lyrics animated has just been
walked into transcription, casting, a script and a fal bill.

**One command, a song in, a finished video out.** No project folder, no
characters, no script, no per-shot renders. Route here whenever the ask is about
the song's own surface:

| the user asks for | go to |
|---|---|
| a lyric video, karaoke, kinetic typography, "put the words on screen" | the `muvid-lyric-video` skill |
| a concrete poem, a **calligram**, shaped text, a poem turned into a video | the same skill — its `calligram` and `shape_fill` archetypes |
| an audio visualizer, or a cover held over the song | the `muvid-visualize` skill |
| cutting N phone recordings of one gig into one video | `muvid-choose-footage-segments`, then `muvid-score-footage` |
| your own videos and photos **put to a song** (a day out, a trip — the footage does not contain the song), a "memories" video, a montage or slideshow to music | the `muvid-montage` skill |

The first two rows are one **subgenre plugin** — `python -m muvid.lyricvid
subgenres` lists the installed ones (today, `lyric-video`) and the whole family
renders through `python -m muvid.lyricvid render`. The other rows are separate
parts of the package with their own entry points; their skills say so.

**The eight-stage pipeline below** is the other thing: a **narrative,
shot-by-shot** music video — characters on screen, environments, a written
script, one AI render per shot. Reach for it when the user wants *scenes*. It
needs API keys and it spends real money.

## muvid needs a song — it cannot make one

Audio is the hard precondition at both doors: the pipeline starts at
`muvid init <root> --song <audio>` and every stage after it is measured against
that file, and `audio` is the only required input to a subgenre. Nothing in
muvid synthesises one.

So when the user brings a poem, a set of lyrics, or just a subject, the song
comes first, from **`arioso`** (`$PP/t/arioso`) — a Python facade over 14 AI
music backends, library only, no CLI. Four of them sing lyrics you supply
(`sunoapi`, `elevenlabs`, `udio`, `yue`); on the other ten `lyrics=` is warned
about and dropped, so the poem does not reach the song at all. Passing `lyrics=`
to Suno also switches it into custom mode, where `title` is required but only
written when you pass it — always pass `title=` alongside `lyrics=`, and
`genre=` for a usable style. On the other ten backends `lyrics=` is dropped
**silently**. This **spends money** (a subscription, with no per-call price and
no cost gate in arioso); say so and get agreement before you call it. Load the
**`arioso`** skill for the full surface; the shortest working snippet is in the
`muvid-lyric-video` skill under "You need a song first".

## Everything below is the narrative pipeline

You are operating an `muvid` project: a folder containing a `project.json`,
a song under `song/`, and progressively-filled-in artifacts under
`lyrics/`, `characters/`, `environments/`, `script/`, `shots/`,
`output/`. The Python package `muvid` exposes every step as a function;
the CLI `muvid <verb>` is a thin dispatcher.

Your job is to **drive that pipeline interactively** — pick the right
next step based on the project's current state, run the command, show
the user what came out, and ask just enough questions to keep moving.

## The pipeline (eight stages, each idempotent)

1. **init** — `muvid init <root> --song <audio>`. Fresh project, song
   probed. For `<root>`, ask muvid: `root="$(muvid project-root <song-stem>)"`
   — never hand-write a path (see "When the user starts from scratch" below).
2. **transcribe** — `muvid transcribe <root>`. ElevenLabs Scribe writes
   `lyrics/transcript.json` and a draft `lyrics/lyrics.md`.
3. **edit lyrics** — *user task*. The user opens `lyrics/lyrics.md`,
   fixes mishears (singing transcripts always have some), and adds
   real `[section]` headers like `[verse 1]`, `[chorus]`, `[bridge]`.
4. **align** — `muvid align <root>`. Builds `lyrics/alignment.annot` (a
   `lacing` SqliteStore) with three tiers: sections / lines / words.
   Also syncs the parsed sections into `project.json`.
   *Aligner choice:* `--aligner=scribe-greedy` (default), `token-match`,
   `user`, `whisperx-lite`, or `stars` (stub). The default is right for most
   cases; try `token-match` when a repeated chorus lands on the wrong one,
   `whisperx-lite` for offline runs and `user` when
   you've authored line timings yourself. The alignment store is the
   SSOT for word timings — animation renders read it directly instead
   of letting `an` re-transcribe.
5. **cast characters** — for each character:
   - `muvid character <root> <name> --description "..."`
   - `muvid character-images <root> <name> path1 path2 ...` (drop user
     photos) or `muvid character-generate <root> <name> --n 6` (use fal
     to generate variants).
   - `muvid character-curate <root> <name> --k 8` (lookbook picks the
     best diverse subset). When the user wants a say in which
     specific images survive, use
     `muvid character-curate-interactive <root> <name> --decisions <file>`
     where the decisions file is a JSON list of
     `{"keep": ["<image_id>"], "reject": [...], "stop": false}`
     records (one per round).
6. **establish environments** — `muvid environment <root> <name>
   --description "..." --time-of-day "..."` then
   `muvid environment-render <root> <name>`.
7. **write the script** — author `script/script.md` (you can draft this
   from lyrics + characters + environments; the user edits). Then
   `muvid script-apply <root>` to upsert sections+shots into the SSOT.
8. **render** — `muvid render <root>` (all shots) or `muvid render <root>
   --shot s02`. Per-shot strategies: `lipsync`, `image_to_video`,
   `text_to_video`, `animation`, `still`. *Cost gate:* pass
   `--budget 2.50` to refuse to start if the estimate exceeds the
   given USD budget — **or if anything could not be priced at all**, since an
   unpriceable item counts as $0 in the total and would otherwise clear any cap
   (muvid#47). The abort names what it could not price; `--allow-unpriced`
   proceeds anyway. Note `--budget=0` is a **$0 cap**, the strictest possible
   gate; `--budget=-1` (the default) is the off switch. The gate is whole-project:
   `--shot ID` **refuses** the budget flags rather than pretending to honour them.
   Use `muvid estimate-cost <root>` to preview the
   rollup before committing — and `muvid estimate-cost <root> --force` before a
   `render --force`, since under `--force` nothing is cached and the unforced
   preview would show $0.00 for a fully-rendered project (muvid#52). "Pending"
   is the renderer's own rule (content hash + force), so an edited shot whose
   old `output.mp4` still exists is priced, not skipped.
9. **compose** — `muvid compose <root>`. Concatenates shots, overlays
   the original song.

## Always start by reading state

Before doing anything, run `muvid status <root>` (or
`muvid status --json <root>` when you want to grep into it). The
output shows stage progression, per-shot render state, alignment
quality (lines / words / confidence histogram), and an estimated USD
remaining-render cost. Pick the next stage where a flag is False or
a count is zero. **Never** re-run a stage that's already done unless
the user asks — every stage is idempotent but they cost API calls
(Scribe, fal).

## Lyric editing — the part that needs you most

Step 3 (editing `lyrics/lyrics.md`) is the highest-leverage human
input. The format:

```
[intro]
(instrumental)

[verse 1]
I came down to the river       // 12.5
to wash my soul                // 16.2

[chorus]
hold my hand
when the night comes calling
```

- `[label]` headers tag sections. Use what fits the song
  (intro/verse/chorus/bridge/outro/breakdown/etc.).
- `(parenthesized)` lines are non-vocal placeholders.
- `// 12.5` after a line is an optional manual start anchor in
  seconds. Useful for sections where Scribe got the timing wrong;
  not required.
- The order of lines must match the song.

After editing, run `muvid align` and read the resulting alignment
quickly: lines whose `start_s` look obviously wrong (out of order,
or in the middle of an instrumental break) are usually mishears
that need a fix. Re-edit, re-align.

> **Background**: the trade-offs around different alignment
> approaches (Scribe + greedy match vs. WhisperX CTC vs. singing-grade
> systems like STARS) are summarized in
> `misc/docs/alignment_references.md`. v0 deliberately uses the
> cheapest path because the user is the source of truth for the
> lyric text anyway.

## Choosing render strategies

For each shot, pick:

- `lipsync` — character is singing on screen. Needs a curated
  character image. Calls `falaw.animate_face` (image+audio →
  talking-head). Best for verses/choruses with the singer in frame.
- `image_to_video` — cinematic shot. Uses the environment image as
  the i2v seed (or generates a fresh storyboard still). Great for
  intro/outro establishing shots and instrumental passages.
- `text_to_video` — pure prompt → video, no anchor image. Use
  sparingly (no character/location consistency).
- `animation` — hand off to the `an` package for stylized 2D cutout
  animation. Best for lyric-video passages or surreal sequences.
  **Needs `an` installed** (`pip install an`) — it is deliberately in no muvid
  extra. Without it the shot renders as a `still` and says so: a warning, plus
  `requested_strategy` and `fallback_reason` on the shot's `render_shot` entry in
  `.muvid/decisions.jsonl`. A degraded shot is **not** cached — any existing
  cache entry is invalidated too — so it re-renders (and re-warns) until `an` is
  there. If `an` IS installed and refuses the scene,
  the render **fails loudly** with every validation finding rather than quietly
  producing a freeze frame (muvid#46).
- `still` — single image held for the duration. Cheapest. Good for
  title cards, transitions.

When proposing a script, default to a sensible mix:
- 1 establishing `image_to_video` per major section
- `lipsync` for verses/chorus when a character is featured
- `still` or `animation` for short bridges and outros

## When you draft the script for the user

Read the project: `muvid status`, then read `lyrics/lyrics.md`,
character cards (`characters/<name>/card.json`), environment cards
(`environments/<name>/card.json`). Write `script/script.md` in this
shape:

```markdown
# <project title> — script

## [intro] 0.00 → 12.50

### s01 | 0.00-12.50 | image_to_video
**env**: park_bench  **camera**: slow push-in
A wide of the empty park bench at golden hour. Leaves drifting.

## [verse 1] 12.50 → 35.00

### s02 | 12.50-22.00 | lipsync
**env**: park_bench  **chars**: maya
Medium close on Maya. She begins to sing, looking off-camera.

### s03 | 22.00-35.00 | image_to_video
**env**: park_bench  **chars**: maya
Push in to a tight close-up. She closes her eyes on the last word.
```

Rules:
- Shot ids are `s01`, `s02`, ... in timeline order.
- Each shot's `[start-end]` MUST fit inside the section that contains
  it. Shots within a section MUST cover its span without gaps or
  overlap (or there will be silent / black gaps in the final video).
- Never propose a `lipsync` shot that doesn't reference a character
  with at least one curated image — check before suggesting it.
- `**camera**` is free prose and reaches the image prompts verbatim, but the
  `animation` strategy has to translate it into `an`'s closed move vocabulary,
  and a direction it cannot name renders the shot **locked off**. The phrases
  it recognises (case- and hyphen-insensitive; combine them with anything):

    `static` · `hold` · `locked` / `locked off` / `lock off` · `no movement`
    · `push in` / `push into` · `dolly in` · `pull out` / `pull back` ·
    `dolly out` · `zoom in` · `zoom out` · `pan left` · `pan right` ·
    `tilt up` / `crane up` · `tilt down` / `crane down`

  The first move you write wins ("pan left, then push in" pans), and a move you
  negate is refused ("static, no push-in" holds). Anything else — "handheld",
  "truck left", "dolly zoom" — holds the camera and emits a warning; write one
  of the phrases above if the move matters. The list is
  `muvid.renderers.animation.AN_CAMERA_MOVE_PHRASES`.

After writing the markdown, **show the user the diff** (or just the
content) and ask "edit anything before I apply this?" before running
`muvid script-apply`.

## Render walk

When the user says "render it", default to:
1. Confirm with `muvid status` that all stages 1–7 are done.
2. Render shot-by-shot (`muvid render --shot s01`, then `s02`, ...) so
   if one fails the others aren't lost. Show the user each output as
   it lands.
3. After all shots succeed: `muvid compose`.
4. Print the final mp4 path and recommend they open it.

If a shot's render strategy fails (fal API error, no character
image), explain the failure and offer the smallest fix (different
strategy, generate the missing image, etc.) — don't just retry.

## Things to never do

- Never re-run `muvid transcribe` after the user has edited
  `lyrics/lyrics.md` — it would clobber the transcript that the
  alignment depends on. (The lyrics.md only gets clobbered if it
  doesn't already exist, but transcript.json gets overwritten.)
- Never auto-edit `lyrics/lyrics.md`. The user is the source of
  truth for what the song actually says.
- Never call `muvid render` with `--force` unless the user explicitly
  asks; renders cost real money on fal.
- Never compose before all shots have rendered outputs.

## Useful inspection commands

- `muvid status <root>` — human-readable summary (stages, render bar,
  alignment quality, estimated remaining cost).
- `muvid status --json <root>` — same data structured. Pipe through
  `jq '.stages.render'` etc.
- `muvid estimate-cost <root>` — preview the per-shot USD rollup
  before committing to `muvid render` (add `--force` to preview a
  `render --force`; the output's `skipped` list names every unpriced item).
- `cat <root>/project.json | jq` — the SSOT.
- `cat <root>/lyrics/lyrics.md` — the user's lyrics.
- `ls <root>/shots/` — see the per-shot work dirs. An `output.mp4` alone
  does NOT mean done: a shot is rendered only if its `output.hash` matches
  the current shot definition (`muvid status` applies that real rule).
- `cat <root>/.muvid/decisions.jsonl` — append-only log of every
  pipeline action.
- `tail -f <root>/.muvid/fal_events.jsonl` — live falaw progress
  events (one JSON per line) emitted during any fal-touching run.

## When the user starts from scratch

If the user just says "make a music video from `~/Downloads/song.mp3`"
and there's no project yet:

1. Pick a project root. **Ask muvid where it goes — never write the path
   by hand:** `root="$(muvid project-root <song-stem>)"`, which is
   `~/.local/share/muvid/projects/<song-stem>` (`$MUVID_DATA_HOME` relocates
   the root). Only use somewhere else if the user names it.

   This line used to say `~/muvid/<song-stem>`, and that is how 36 MB of a
   real project — two generated song takes, three rendered videos, the
   source texts — ended up in an app-named directory under `$HOME` that no
   tool, deploy or backup owns. An app directory holds code and build
   output; data lives under `~/.local/share/<project>/`. The command exists
   so this instruction computes the path instead of restating it, because a
   path restated in prose is a path that drifts from the code.
2. `muvid init <root> --song <path>` — show the resulting folder.
3. `muvid transcribe <root>` — show the draft `lyrics.md`.
4. Pause. Tell the user: "Open `<root>/lyrics/lyrics.md`, fix any
   mishears, and add real section tags. Tell me when it's done."
5. When they confirm, `muvid align <root>` → show them how many
   sections/lines/words got aligned.
6. Walk them through casting (one character at a time), then
   environments, then drafting the script, then rendering.

Move at the user's pace; offer the next step but never run more
than one stage of the pipeline without checking in.
