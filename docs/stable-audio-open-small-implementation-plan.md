# Stable Audio Open Small Ambience Implementation Plan

## Status

Archived after Phase 0. Do not continue with the implementation phases from
this plan.

The pinned experiment generated six technically valid fixed-seed candidates on
MPS, but the project owner rejected all six as underwater mumbling or wind-like
noise rather than usable shot-03 apartment ambience. No production provider,
storyboard schema, or runtime integration was implemented.

The original plan proposed whole-shot ambience generation with
`stabilityai/stable-audio-open-small`. Its listening gate failed, so the
remaining setup, provider, integration, and rollout phases were cancelled.

## Replacement Direction

A separate evaluation found that Stable Audio 3 MLX `sm-sfx` can produce
plausible short, single-event Foley, but remains unreliable for compound scene
prompts and subtle continuous ambience:

- [Stable Audio 3 MLX evaluation](stable-audio-3-mlx-evaluation.md)
- [Stable Audio 3 MLX Foley implementation plan](stable-audio-3-mlx-foley-implementation-plan.md)

The replacement architecture keeps creative decisions explicit:

1. A person identifies one concrete Foley event.
2. Stable Audio 3 MLX generates fixed-seed candidates on demand.
3. A person approves and trims one candidate.
4. The storyboard records the approved file, timestamp, gain, and fades.
5. The existing FFmpeg pipeline mixes approved Foley with dialogue and a
   separately supplied ambience bed.

Normal validation and mixing must never install packages, download weights,
run a model, or select a candidate implicitly.

## Preserved Conclusions

- Pocket TTS Raven remains the dialogue provider.
- FFmpeg remains responsible for normalization, deterministic mixing, and
  muxing.
- Continuous ambience is a separate production concern and requires a manual,
  recorded, library, or independently evaluated source.
- Generated media requires a listening gate even when its duration, format,
  checksum, and clipping measurements are valid.
- No production work should target `stable-audio-open-small` unless a future
  evaluation provides materially different listening evidence.
