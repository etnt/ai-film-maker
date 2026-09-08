# Third-party notices

This project pins Pocket TTS Raven as source under
`vendor/pocket-tts-raven`. Raven is licensed under the MIT License; its license
text is retained at `vendor/pocket-tts-raven/LICENSE`.

Raven's own `vendor/pocket-tts-raven/THIRD_PARTY_NOTICES.md` is the
authoritative inventory for its vendored and build-time dependencies, including
ONNX Runtime, SentencePiece, and dr_libs. Those components remain under their
respective licenses.

Pocket TTS model weights are not distributed by this repository. The setup
workflow downloads hash-pinned upstream artifacts only after explicit user
acceptance. The weights are subject to their upstream license, attribution, and
prohibited-use terms. Users are responsible for reviewing and complying with
the current model card before installation or use.