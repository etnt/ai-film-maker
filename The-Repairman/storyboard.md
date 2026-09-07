# Storyboard — "The Repairman: The Mark III Beacon Job"

Adapted from `the-repairman.txt` (the office scene). Machine-readable version:
[`storyboard.json`](storyboard.json) — every shot links its prompt files,
start image and output clip so `run_storyboard.py` (at the repository root)
can automate the whole film.

## Style bible

Retro-futuristic atomic-age sci-fi, 1950s pulp: chrome and walnut executive
office, analog dials, vacuum tubes, warm tungsten light, deep shadows, haze,
cinematic 35mm film look, 16:9. Shared prompt prefix lives in
`prompts/style-guide.txt`; every shot prompt file is self-contained (style +
characters + action) so it works standalone with `generate_video.py`.

**Characters (kept identical in every prompt for consistency):**

| Character | Description |
|---|---|
| THE OLD MAN | Enormously fat, bald senior executive; rosy jowls, tiny bright scheming eyes, thin cruel smile; immaculate midnight-blue suit with brass buttons and company pin. |
| THE REPAIRMAN | Lean wiry man in his 30s; angular stubbled face, tired cynical eyes; scuffed grey utility jumpsuit, rolled sleeves, leather tool belt with chunky chrome tools, compact chromed ray-pistol ("Solar") at his hip. |

## Shot list

All clips: `bytedance/seedance-2.0` (per `storyboard.json`; supports 4–15 s),
1080p, 16:9, with audio. Durations are sized to the restored dialogue —
speech-bearing shots run 10–15 s, action/insert shots stay at 8 s.
Total 107 s. Cost/time breakdown: [`bom.md`](bom.md).

| # | Title | Story beat (source) | Dur |
|---|---|---|---|
| 01 | The Grin | Establishing: office; the Old Man's look of intense glee; the Repairman before the desk. | 8 s |
| 02 | I Quit | "I quit. Don't bother telling me what dirty job you have cooked up…" — bold attack as the best defense; the Old Man chortles. | 10 s |
| 03 | The Contract | "This is your contract… a steel-and-vanadium-bound contract that you couldn't crack with a molecular disruptor."; it slides from the delivery slot. | 8 s |
| 04 | Burned to Ashes | Contract hurled into the air; Solar drawn; wide-angle shot burns it to ashes midair. | 8 s |
| 05 | The Duplicate | "I should have said a duplicate of your contract–like this one here." + 13 credits and a 100-credit Solar fine deducted; secretary plate. | 10 s |
| 06 | Defeated — The Assignment | Slumped defeat; the Old Man fondles the contract: "…you can't quit. Ever… It's a Mark III beacon…" / "What kind of beacon?" | 10 s |
| 07 | The Monstrosity on Paper | "Mark III. Records dug the specs out of their oldest warehouse…" / "It's a monstrosity! … build a new one." | 15 s |
| 08 | Lecture Forty-four | "This department is officially called Maintenance and Repair…" … "The ships must go through! The beacons must operate!" | 12 s |
| 09 | The Detour | Insert: the dead beacon above a rusty planet; freighters making wide detour arcs. | 8 s |
| 10 | The Throw and the Warning | Mark III file thrown across the office; at the door, the Algol II bank-account warning. | 10 s |
| 11 | Down the Hall | Walking the corridor, weak smile; scheming to move the money before the spies catch on. | 8 s |

## Prompt standard (visual-skills compliance)

All prompt files follow the local `video` / `image` skills (`~/git/visual-skills`):

- **Image prompts** start with a verb ("Create …"), use positive framing
  (what the frame *contains*, never "no text / avoid …"), era anchor
  ("1950s atomic-age"), and repeat the identical character identity block.
- **Video prompts** follow the Veo image-to-video skeleton: they open with
  "Maintain the subject from the first frame", describe only motion, one
  camera move, light change and audio (statics live in the start image),
  use explicit `Audio:` / `Says:` / `SFX:` labels, end with an explicit
  final frame ("Ends on …") and a `Duration:` line. Banned filler words
  ("cinematic", "dynamic", "stunning") are absent; every shot carries the
  three-detail trio (environmental pressure, body micro-action, sound anchor).

## Editing notes

- Dialogue is restored nearly verbatim from `the-repairman.txt` in shots 02,
  03, 05, 06, 07, 08 and 10 (the `Says:` lines in each video prompt); clip
  durations were sized to the spoken lines (seedance-2.0 supports 4–15 s).
  Read the film through with `python3 run_storyboard.py --play`.
- Sequence order is the JSON array order; hard cuts throughout.
- Shots 03→04→05 read as one continuous gag — keep the delivery-slot rhythm.
- Shot 09 is a scale/texture insert between the lecture and the exit; it also
  sells "fifteen-light-year detours" without dialogue.
- Audio is generated per clip (dialogue lines, foley, ambience as written in
  each video prompt); normalize levels when concatenating.

## File inventory

```
The-Repairman/
├── the-repairman.txt        source scene text
├── storyboard.md            this document
├── storyboard.json          machine-readable shot list (single source of truth)
├── prompts/
│   ├── style-guide.txt      shared style/character bible
│   ├── shot-NN-image.txt    start-image generation prompt per shot
│   └── shot-NN-video.txt    video generation prompt per shot
├── images/                  generated start images (shot-NN.png)
└── clips/                   generated clips (shot-NN.mp4 + .json sidecars)
```

## Running it

```bash
export OPENROUTER_API_KEY=sk-or-v1-...

# Read the storyboard through, shot by shot (dialogue + audio cues), zero cost
python3 run_storyboard.py --play

# Preview all commands/prompts at no cost
python3 run_storyboard.py --dry-run

# Generate all start images and clips
python3 run_storyboard.py

# Just the start images, or a single shot
python3 run_storyboard.py --images-only
python3 run_storyboard.py --shots shot-04
```

(The runner lives at the repository root; with no `--storyboard` given it
falls back to the single `*/storyboard.json` project file below it.)

Or run any single shot by hand, exactly as listed in each shot's
`video.command` field in `storyboard.json`, e.g.:

```bash
python3 generate_video.py -i The-Repairman/images/shot-01.png \
    -f The-Repairman/prompts/shot-01-video.txt \
    --duration 8 --resolution 768p --aspect-ratio 16:9 \
    -o The-Repairman/clips/shot-01.mp4
```

Concatenate the finished clips (in `storyboard.json` order) with ffmpeg:

```bash
ffmpeg -f concat -safe 0 -i <(for n in 01 02 03 04 05 06 07 08 09 10 11; do
  echo "file 'The-Repairman/clips/shot-$n.mp4'"; done) \
  -c copy The-Repairman/clips/the-repairman-final.mp4
```
