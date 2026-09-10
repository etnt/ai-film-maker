# Stable Audio 3 MLX Evaluation

## Decision

Stable Audio 3 MLX `sm-sfx` is approved as a candidate source for isolated,
independently reviewed sound layers. It is not approved as a scene-level sound
designer or for prompts containing multiple ordered events.

Generate one concrete sound per request, review it by ear, and mix only accepted
layers. This includes Foley events and narrowly described ambience components,
such as one city hum or electrical buzz. Do not publish model output
automatically: valid media, fast inference, and low clipping do not establish
prompt fidelity.

This is not a pass for the original compound shot-03 apartment prompt. Later
production split that prompt into low city hum, carpet-muffled movement, and
soft lamp buzz; those separately generated layers were used in shot 03, and the
project owner approved the final balance and dialogue lip sync.

## Evaluation scope

The evaluation followed the failed Stable Audio Open Small ambience experiment.
Stable Audio 3 is a different model family rather than an MLX backend for
`stable-audio-open-small`. Its dedicated `sm-sfx` checkpoint therefore received
a separate listening test.

The test progressed from an abstract ambience prompt to a detailed scene, then
to multiple distinct events, and finally to simple single-event Foley prompts.
Generated WAV files were reviewed by the project owner on 2026-09-09.

## Pinned runtime

| Item | Value |
|---|---|
| Runtime source | `Stability-AI/stable-audio-3` |
| Runtime revision | `779434a908193105335fd8d833418603625b2859` |
| Weight repository | `stabilityai/stable-audio-3-optimized` |
| Weight revision | `da6edc54ddba10bfd79a077102ded687f80e882b` |
| DiT / decoder | `sm-sfx` / `same-s` |
| Python / MLX | Python 3.11 / MLX 0.32.2 |
| Hardware | Apple Silicon, 64 GB unified memory |
| Output | Stereo 44.1 kHz, 16-bit PCM WAV |
| Model license | Stability AI Community License |

The selected bundle required approximately 1.8 GB in the Hugging Face cache:

- `MLX/dit_sm-sfx_f16.npz`
- `MLX/same_s_decoder_f32.npz`
- `MLX/same_s_encoder_f32.npz`
- `MLX/t5gemma_f16.npz`

The target network returned HTTP 403 from Hugging Face's Xet/CAS backend. The
weights downloaded successfully over standard HTTPS with visible progress:

```bash
env -u HF_HUB_DISABLE_PROGRESS_BARS \
  HF_HUB_DISABLE_XET=1 \
  hf download stabilityai/stable-audio-3-optimized \
  --include 'MLX/dit_sm-sfx_f16.npz' \
  --include 'MLX/same_s_decoder_f32.npz' \
  --include 'MLX/same_s_encoder_f32.npz' \
  --include 'MLX/t5gemma_f16.npz' \
  --max-workers 1 \
  --format human
```

## Results

All candidates used the `sm-sfx` DiT, `same-s` decoder, FP16 DiT inference, and
eight ping-pong sampling steps.

| Candidate | Duration | Seed | CFG | Result |
|---|---:|---:|---:|---|
| Abstract apartment ambience | 10 s | 1203 | 3.0 | Rejected as undifferentiated noise |
| Detailed apartment ambience and Foley | 10 s | 1203 | 3.0 | Inconclusive; requested elements were difficult to identify |
| Three ordered Foley events | 10 s | 2203 | 3.0 | Rejected; repeated the strongest door-like cue and blurred the other events |
| Ice cubes dropped into a glass | 5 s | 3203 | 1.0 | Accepted as recognizable and plausible |
| Person sitting in a leather armchair | 5 s | 4203 | 1.0 | Accepted as plausible |

The abstract ambience candidate had no clipped samples. The detailed candidate
had 0.087188% clipped samples, and the ordered-events candidate had 0.001134%.
Both accepted single-event candidates had no clipped samples.

A warm five-second single-event run completed in approximately one second and
used about 1.62 GB peak unified memory. Performance is suitable for offline
batch generation.

## Tested prompts

Abstract ambience:

```text
low city hum, carpet-muffled movement, soft lamp buzz.
```

Detailed ambience and Foley:

```text
Interior apartment at night. Continuous low distant city traffic hum through
closed windows, faint steady electrical lamp buzz, one person rising and taking
two soft muffled steps on thick carpet. Realistic dry cinematic ambience and
Foley. No music, no speech, no voices.
```

Ordered events:

```text
Dry interior apartment room tone at night. Three clearly separated realistic
Foley events: first, a door latch clicks shut; then, exactly two soft footsteps
cross thick carpet; finally, a small metal keyring is placed on a wooden table
with a distinct metallic jingle. Quiet background, close perspective, natural
dynamics, no reverb.
```

Accepted single events:

```text
ice cubes dropped in to a drinking glass
```

```text
the creaking sound of a heavy man sitting down in a leather arm chair
```

## Recommended profile

Use a short, literal, single-event prompt with CFG 1.0 and no negative prompt.
Five seconds provided enough room for the tested transient events without
encouraging an extended or repeated scene.

```bash
./sa3 \
  --prompt 'ice cubes dropped in to a drinking glass' \
  --dit sm-sfx \
  --decoder same-s \
  --seconds 5 \
  --steps 8 \
  --seed 3203 \
  --cfg 1.0 \
  --out candidate.wav
```

Treat the seed as a candidate selector, not as a universal quality setting.
Generate alternatives when needed and retain only cues that pass listening
review.

## Production guidance

- Request one independently reviewable sound layer at a time.
- Prefer literal descriptions of the physical source and action.
- Keep transient-event generations short, starting with five seconds.
- Do not ask the model to place several events in temporal order.
- Treat continuous layers as candidates, not dependable prompt-faithful output.
- Inspect format, duration, peak level, and clipping before listening.
- Review every cue for recognizability, unwanted voices or music, repetition,
  distortion, and suitability beneath dialogue.
- Trim accepted events and place them explicitly on the storyboard audio
  timeline.
- Build scene ambience from separately reviewed layers rather than one compound
  generation.

## Relationship to the original plan

The earlier Stable Audio Open Small evaluation remains a failed ambience gate.
No `stable-audio-open-small` production provider or storyboard schema changes
should be implemented from that plan. Stable Audio 3 MLX supports the narrower
capability demonstrated in shot 03: independently generated and reviewed sound
layers, not complete scene soundscapes.