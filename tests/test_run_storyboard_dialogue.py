import contextlib
import copy
import io
import json
import tempfile
import unittest
import wave
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import run_storyboard


class RunStoryboardDialogueTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary_directory = tempfile.TemporaryDirectory()
        self.base = Path(self.temporary_directory.name)
        self.project = self.base / "Project"
        (self.project / "voices").mkdir(parents=True)
        (self.project / "prompts").mkdir()
        with wave.open(str(self.project / "voices" / "voice.wav"), "wb") as output:
            output.setnchannels(1)
            output.setsampwidth(2)
            output.setframerate(24_000)
            output.writeframes(b"\x00\x00" * 2_400)
        (self.project / "prompts" / "shot.txt").write_text(
            'Says: "Ready."\n', encoding="utf-8"
        )
        self.storyboard_path = self.project / "storyboard.json"
        self.storyboard = {
            "project": {
                "voices": {
                    "speaker": {
                        "provider": "pocket_tts_raven",
                        "voice_id": "speaker-v1",
                        "reference_audio": "Project/voices/voice.wav",
                        "consent": {"basis": "owner"},
                    }
                }
            },
            "shots": [
                {
                    "id": "shot-01",
                    "dialogue": [
                        {
                            "id": "shot-01-line-01",
                            "character": "speaker",
                            "text": "Ready.",
                            "start_seconds": 0.25,
                            "output_file": "Project/audio/dialogue/line.wav",
                        }
                    ],
                    "audio": {
                        "mode": "postproduction",
                        "mix_file": "Project/audio/mixes/shot-01.wav",
                        "output_file": "Project/clips/final/shot-01.mp4",
                    },
                    "video": {
                        "audio": False,
                        "duration": 3,
                        "prompt_file": "Project/prompts/shot.txt",
                        "output_file": "Project/clips/raw/shot-01.mp4",
                    },
                }
            ],
        }
        self.storyboard_path.write_text(json.dumps(self.storyboard), encoding="utf-8")

    def tearDown(self) -> None:
        self.temporary_directory.cleanup()

    def test_validate_dialogue_needs_no_openrouter_key(self) -> None:
        output = io.StringIO()
        with mock.patch.dict("os.environ", {}, clear=True), contextlib.redirect_stdout(output):
            run_storyboard.main(
                [
                    "--storyboard",
                    str(self.storyboard_path),
                    "--base-dir",
                    str(self.base),
                    "--validate-dialogue",
                ]
            )

        self.assertIn("1 dialogue line", output.getvalue())
        self.assertIn("1 voice", output.getvalue())

    def test_review_deck_requires_openrouter_key_before_startup(self) -> None:
        error = io.StringIO()
        with mock.patch.dict("os.environ", {}, clear=True), \
                mock.patch.object(run_storyboard, "serve_review_deck") as serve, \
                contextlib.redirect_stderr(error), \
                self.assertRaises(SystemExit) as raised:
            run_storyboard.main([
                "--storyboard", str(self.storyboard_path),
                "--base-dir", str(self.base),
                "--review-deck", "--no-open-browser",
            ])

        self.assertEqual(raised.exception.code, 1)
        self.assertIn("No API key found", error.getvalue())
        serve.assert_not_called()

    def test_create_deck_remains_available_without_openrouter_key(self) -> None:
        with mock.patch.dict("os.environ", {}, clear=True), \
                mock.patch.object(run_storyboard, "create_deck") as create:
            run_storyboard.main([
                "--storyboard", str(self.storyboard_path),
                "--base-dir", str(self.base),
                "--create-deck",
            ])

        create.assert_called_once()

    def test_validate_audio_is_preferred_offline_alias(self) -> None:
        output = io.StringIO()
        with mock.patch.dict("os.environ", {}, clear=True), contextlib.redirect_stdout(output):
            run_storyboard.main(
                [
                    "--storyboard",
                    str(self.storyboard_path),
                    "--base-dir",
                    str(self.base),
                    "--validate-audio",
                ]
            )

        self.assertIn("Audio validation passed", output.getvalue())
        self.assertIn("1 dialogue line", output.getvalue())

    def test_validate_dialogue_reports_unknown_selected_shot(self) -> None:
        errors = io.StringIO()
        with contextlib.redirect_stderr(errors), self.assertRaises(SystemExit) as raised:
            run_storyboard.main(
                [
                    "--storyboard",
                    str(self.storyboard_path),
                    "--base-dir",
                    str(self.base),
                    "--validate-dialogue",
                    "--shots",
                    "missing-shot",
                ]
            )

        self.assertEqual(raised.exception.code, 1)
        self.assertIn("unknown shot id", errors.getvalue())

    def test_voices_only_needs_no_openrouter_key_and_stages_one_batch(self) -> None:
        installation = SimpleNamespace(
            raven_revision="revision",
            onnx_runtime_version="1.23.2",
            model_manifest_sha256="a" * 64,
        )
        provider = mock.MagicMock()
        provider.base_url = None
        provider.__enter__.return_value = provider
        generation = SimpleNamespace(generated=1, reused=0)
        output = io.StringIO()
        with (
            mock.patch.dict("os.environ", {}, clear=True),
            mock.patch.object(run_storyboard, "load_raven_installation", return_value=installation),
            mock.patch.object(run_storyboard, "PocketTtsRavenProvider", return_value=provider),
            mock.patch.object(run_storyboard, "generate_dialogue_audio", return_value=generation),
            contextlib.redirect_stdout(output),
        ):
            run_storyboard.main(
                [
                    "--storyboard", str(self.storyboard_path),
                    "--base-dir", str(self.base),
                    "--voices-only",
                ]
            )

        provider.stage_voice.assert_called_once_with(
            "speaker-v1", (self.project / "voices" / "voice.wav").resolve()
        )
        self.assertIn("1 generated, 0 reused", output.getvalue())

    def test_audio_only_generates_dialogue_and_mix_without_openrouter_key(self) -> None:
        generation = SimpleNamespace(generated=1, reused=0)
        mix = SimpleNamespace(
            reused=False,
            output_path=self.project / "audio" / "mixes" / "shot-01.wav",
        )
        with (
            mock.patch.dict("os.environ", {}, clear=True),
            mock.patch.object(
                run_storyboard, "generate_managed_dialogue", return_value=generation
            ) as generate,
            mock.patch.object(run_storyboard, "build_shot_mix", return_value=mix) as build,
        ):
            run_storyboard.main(
                [
                    "--storyboard", str(self.storyboard_path),
                    "--base-dir", str(self.base),
                    "--audio-only",
                    "--force-audio",
                ]
            )

        generate.assert_called_once()
        build.assert_called_once_with(
            self.storyboard["shots"][0], self.base.resolve(), force=True
        )

    def test_mix_audio_builds_and_muxes_existing_assets_without_generation(self) -> None:
        mix_path = self.project / "audio" / "mixes" / "shot-01.wav"
        mix = SimpleNamespace(output_path=mix_path, reused=True)
        mux = SimpleNamespace(
            reused=False,
            output_path=self.project / "clips" / "final" / "shot-01.mp4",
        )
        with (
            mock.patch.dict("os.environ", {}, clear=True),
            mock.patch.object(run_storyboard, "build_shot_mix", return_value=mix) as build,
            mock.patch.object(run_storyboard, "mux_shot_video", return_value=mux) as mux_video,
            mock.patch.object(run_storyboard, "generate_managed_dialogue") as generate,
            mock.patch.object(run_storyboard, "generate_reference_anchors") as references,
            mock.patch.object(run_storyboard, "render_clip") as render,
        ):
            run_storyboard.main(
                [
                    "--storyboard", str(self.storyboard_path),
                    "--base-dir", str(self.base),
                    "--mix-audio",
                ]
            )

        build.assert_called_once_with(self.storyboard["shots"][0], self.base.resolve())
        mux_video.assert_called_once_with(
            self.storyboard["shots"][0], self.base.resolve(), mix_path
        )
        generate.assert_not_called()
        references.assert_not_called()
        render.assert_not_called()

    def test_selects_sfx_only_managed_shot(self) -> None:
        shot = self.storyboard["shots"][0]
        shot["dialogue"] = []
        shot["audio"]["sfx"] = [{"id": "cue"}]

        self.assertEqual(
            run_storyboard.selected_managed_shots(self.storyboard, None),
            [shot],
        )

    def test_audio_dry_run_reports_sfx_and_force_rebuild(self) -> None:
        sfx = self.project / "audio" / "sfx" / "chair-creak.wav"
        sfx.parent.mkdir(parents=True)
        with wave.open(str(sfx), "wb") as output_file:
            output_file.setnchannels(1)
            output_file.setsampwidth(2)
            output_file.setframerate(24_000)
            output_file.writeframes(b"\x00\x00" * 2_400)
        self.storyboard["shots"][0]["audio"]["sfx"] = [
            {
                "id": "chair-creak",
                "file": "Project/audio/sfx/chair-creak.wav",
                "start_seconds": 0.4,
                "gain_db": -10.0,
            }
        ]
        self.storyboard_path.write_text(json.dumps(self.storyboard), encoding="utf-8")
        output = io.StringIO()

        with mock.patch.dict("os.environ", {}, clear=True), contextlib.redirect_stdout(output):
            run_storyboard.main(
                [
                    "--storyboard", str(self.storyboard_path),
                    "--base-dir", str(self.base),
                    "--audio-only",
                    "--dry-run",
                    "--force-audio",
                ]
            )

        self.assertIn("chair-creak", output.getvalue())
        self.assertIn("0.4s", output.getvalue())
        self.assertIn("-10dB", output.getvalue())

    def test_deck_shows_dialogue_voice_timing_and_media_status(self) -> None:
        image = self.project / "images" / "shot-01.png"
        image.parent.mkdir()
        image.write_bytes(b"image")
        self.storyboard["shots"][0]["start_image"] = {
            "output_file": "Project/images/shot-01.png"
        }
        self.storyboard["shots"][0]["title"] = "First shot"
        dialogue = self.project / "audio" / "dialogue" / "line.wav"
        dialogue.parent.mkdir(parents=True)
        dialogue.write_bytes(b"wave")
        dialogue.with_suffix(".json").write_text("{}", encoding="utf-8")
        mix = self.project / "audio" / "mixes" / "shot-01.wav"
        mix.parent.mkdir(parents=True)
        mix.write_bytes(b"mix")

        deck = self.project / "deck"
        run_storyboard.create_deck(self.storyboard, self.base.resolve(), deck, None)
        page = (deck / "shot-01.html").read_text(encoding="utf-8")
        studio = (deck / "index.html").read_text(encoding="utf-8")
        shot_floor = (deck / "shots.html").read_text(encoding="utf-8")

        self.assertIn("Production studio", studio)
        self.assertIn("Production path", studio)
        self.assertIn("Build the visual anchors", studio)
        self.assertIn("Produce dialogue", studio)
        self.assertIn("Build the soundtrack", studio)
        self.assertIn("Fine-tune and finish", studio)
        self.assertNotIn('href="shot-01.html"', studio)
        self.assertNotIn("Shot floor</h2>", studio)
        self.assertIn('href="shots.html">Shot Floor</a>', studio)
        self.assertIn('href="shots.html" aria-current="page">Shot Floor</a>', shot_floor)
        self.assertIn('href="shot-01.html"', shot_floor)
        self.assertIn("Shot floor</h2>", shot_floor)
        self.assertNotIn("Production path</h2>", shot_floor)
        self.assertIn("1 of 1 start frames ready", studio)
        self.assertIn("1 of 1 dialogue lines ready", studio)
        self.assertIn("1 of 1 shot mixes ready", studio)
        self.assertIn("0 of 1 final clips ready", studio)
        self.assertNotIn('class="action-button"', studio)
        self.assertNotIn("Budget desk", studio)
        self.assertIn("Dialogue &amp; audio", page)
        self.assertIn("speaker-v1", page)
        self.assertIn("on screen", page)
        self.assertIn("0.25 s", page)
        self.assertIn("Dialogue cached", page)
        self.assertIn("Mix ready", page)
        self.assertIn("Final clip missing", page)
        self.assertIn("<audio controls", page)
        self.assertIn('<a href="index.html">Studio</a>', page)

        run_storyboard.create_deck(
            self.storyboard,
            self.base.resolve(),
            deck,
            None,
            review_token="test-token",
        )
        review_page = (deck / "shot-01.html").read_text(encoding="utf-8")
        self.assertIn('data-layer-kind="dialogue"', review_page)
        self.assertIn('data-field="gain_db"', review_page)
        self.assertIn('data-field="end_seconds"', review_page)
        self.assertIn('data-field="room_size"', review_page)
        self.assertIn('data-field="reverb_amount"', review_page)
        self.assertIn('data-field="distance"', review_page)
        self.assertIn('data-field="position"', review_page)
        self.assertIn('data-field="wall_material"', review_page)
        self.assertIn("Room size", review_page)
        self.assertIn("Reverb amount", review_page)
        self.assertIn("Wall material", review_page)
        self.assertIn('id="render-mix"', review_page)
        self.assertIn("test-token", review_page)
        self.assertIn('data-action="render-clips"', review_page)
        self.assertIn('data-action="build-finals"', review_page)
        self.assertIn('data-blocked="false" disabled', review_page)
        self.assertIn("Review server unavailable.", review_page)
        self.assertIn("fetchShotActionStatus().catch(presentReviewServerError)", review_page)
        self.assertIn("Connecting to review server...", review_page)
        self.assertNotIn('data-action="generate-dialogue"', review_page)
        self.assertNotIn('data-action="build-mixes"', review_page)
        self.assertIn('...(button.dataset.soundId ? {sound_id: button.dataset.soundId} : {})', review_page)
        review_studio = (deck / "index.html").read_text(encoding="utf-8")
        for action in (
            "validate-audio",
            "generate-images",
            "generate-dialogue",
            "render-clips",
            "build-mixes",
            "build-finals",
        ):
            self.assertIn(f'data-action="{action}"', review_studio)
        self.assertIn("/api/actions/current", review_studio)
        self.assertIn("test-token", review_studio)
        media_start = review_page.index('<section class="media-column">')
        audio_start = review_page.index('<section class="audio-review">')
        media_end = review_page.index("</section>", audio_start) + len("</section>")
        article_start = review_page.index("<article>")
        self.assertLess(media_start, audio_start)
        self.assertLess(media_end, article_start)

    def test_voice_over_prompt_prevents_visible_lip_sync(self) -> None:
        shot = self.storyboard["shots"][0]
        line = shot["dialogue"][0]
        line["speaker"] = line.pop("character")
        line["delivery"] = "voice_over"
        (self.project / "prompts" / "shot.txt").write_text(
            "A technician studies a dark console.\n", encoding="utf-8"
        )

        prompt = run_storyboard.effective_video_prompt(shot, self.base)

        self.assertIn("A technician studies a dark console.", prompt)
        self.assertIn("speaker: voice-over narration", prompt)
        self.assertIn("no visible character mouths or lip-syncs", prompt)
        self.assertNotIn("Ready.", prompt)

    def test_render_clip_passes_effective_voice_over_prompt_file(self) -> None:
        shot = self.storyboard["shots"][0]
        line = shot["dialogue"][0]
        line["speaker"] = line.pop("character")
        line["delivery"] = "voice_over"
        shot["video"]["start_image"] = "Project/images/shot-01.png"

        with mock.patch.object(run_storyboard.subprocess, "run") as run:
            run_storyboard.render_clip(shot, self.base, [], False)

        command = run.call_args.args[0]
        self.assertNotIn("--prompt", command)
        prompt_path = Path(command[command.index("--prompt-file") + 1])
        self.assertEqual(prompt_path.name, "shot-01.prompt.txt")
        self.assertIn("voice-over narration", prompt_path.read_text(encoding="utf-8"))

    def test_deck_shows_muted_raw_video_alongside_final(self) -> None:
        image = self.project / "images" / "shot-01.png"
        image.parent.mkdir()
        image.write_bytes(b"image")
        self.storyboard["shots"][0]["start_image"] = {
            "output_file": "Project/images/shot-01.png"
        }
        self.storyboard["shots"][0]["title"] = "First shot"
        raw_video = self.project / "clips" / "raw" / "shot-01.mp4"
        raw_video.parent.mkdir(parents=True)
        raw_video.write_bytes(b"raw video")
        final_video = self.project / "clips" / "final" / "shot-01.mp4"
        final_video.parent.mkdir(parents=True)
        final_video.write_bytes(b"final video")

        deck = self.project / "deck"
        run_storyboard.create_deck(
            self.storyboard, self.base.resolve(), deck, None,
            review_token="test-token",
        )
        page = (deck / "shot-01.html").read_text(encoding="utf-8")

        self.assertIn(
            '<input id="raw-video-muted" type="checkbox" checked>', page
        )
        self.assertIn("Mute raw video", page)
        self.assertIn("rawVideo.muted = rawVideoMute.checked", page)
        self.assertIn('id="raw-video" controls muted', page)
        self.assertIn('src="../clips/raw/shot-01.mp4"', page)
        self.assertIn('id="final-video" controls', page)
        self.assertIn('src="../clips/final/shot-01.mp4"', page)
        self.assertIn(">Regenerate raw clip</button>", page)
        self.assertIn(
            "Replace the existing raw clip with a newly generated video?",
            page,
        )
        self.assertIn("Start frame for First shot", page)
        self.assertLess(page.index("Start frame for First shot"), page.index('id="raw-video"'))
        self.assertLess(page.index('<section class="audio-review">'), page.index('id="raw-video"'))

    def test_deck_starts_with_missing_production_assets(self) -> None:
        self.storyboard["project"].update({
            "title": "Studio Test",
            "logline": "A storyboard enters production.",
        })
        self.storyboard["shots"][0]["title"] = "First shot"
        self.storyboard["shots"][0]["synopsis"] = "The opening image is still pending."
        self.storyboard["shots"][0]["start_image"] = {
            "output_file": "Project/images/shot-01.png"
        }

        deck = self.project / "deck"
        run_storyboard.create_deck(self.storyboard, self.base.resolve(), deck, None)

        studio = (deck / "index.html").read_text(encoding="utf-8")
        shot_floor = (deck / "shots.html").read_text(encoding="utf-8")
        shot_page = (deck / "shot-01.html").read_text(encoding="utf-8")
        self.assertIn("Studio Test", studio)
        self.assertIn("A storyboard enters production.", studio)
        self.assertIn("0 of 1 start frames ready", studio)
        self.assertNotIn("Start frame pending", studio)
        self.assertIn("Start frame pending", shot_floor)
        self.assertIn("Start frame pending", shot_page)

    def test_review_shot_offers_only_missing_asset_actions(self) -> None:
        self.storyboard["shots"][0]["title"] = "First shot"
        self.storyboard["shots"][0]["video"]["model"] = "minimax/hailuo-3"
        self.storyboard["shots"][0]["video"]["duration"] = 8
        self.storyboard["shots"][0]["start_image"] = {
            "output_file": "Project/images/shot-01.png"
        }
        deck = self.project / "deck"

        run_storyboard.create_deck(
            self.storyboard, self.base.resolve(), deck, None,
            review_token="test-token",
        )
        page = (deck / "shot-01.html").read_text(encoding="utf-8")

        self.assertIn("Shot actions", page)
        self.assertIn('data-action="generate-dialogue"', page)
        self.assertIn('data-action="render-clips" data-confirm="true"', page)
        self.assertIn('<option value="minimax/hailuo-3" selected>', page)
        self.assertIn('<option value="kwaivgi/kling-v3.0-std">', page)
        self.assertIn('<option value="google/veo-3.1-fast">', page)
        self.assertNotIn("bytedance/seedance-2.0", page)
        self.assertIn("payload.video_model", page)
        self.assertIn(
            ".shot-action-status.running { color: #f2c94c; font-size: 1rem; font-weight: 700; }",
            page,
        )
        self.assertIn('data-action="build-mixes" data-confirm="false" data-blocked="true" disabled', page)
        self.assertIn('data-action="build-finals" data-confirm="false" data-blocked="true" disabled', page)
        self.assertIn('id="render-mix" type="button" disabled', page)

    def test_review_shot_can_use_previous_final_frame(self) -> None:
        previous = json.loads(json.dumps(self.storyboard["shots"][0]))
        previous["id"] = "shot-00"
        previous["title"] = "Previous shot"
        previous["synopsis"] = "The preceding moment."
        previous["start_image"] = {
            "output_file": "Project/images/shot-00.png"
        }
        previous["video"]["output_file"] = "Project/clips/raw/shot-00.mp4"
        self.storyboard["shots"].insert(0, previous)
        previous_clip = self.project / "clips" / "raw" / "shot-00.mp4"
        previous_clip.parent.mkdir(parents=True)
        previous_clip.write_bytes(b"previous clip")
        self.storyboard["shots"][1]["start_image"] = {
            "output_file": "Project/images/shot-01.png"
        }
        self.storyboard["shots"][1]["title"] = "Current shot"
        self.storyboard["shots"][1]["synopsis"] = "The next moment."
        deck = self.project / "deck"

        run_storyboard.create_deck(
            self.storyboard, self.base.resolve(), deck, None,
            review_token="test-token",
        )
        page = (deck / "shot-01.html").read_text(encoding="utf-8")

        self.assertIn('data-action="use-previous-final-frame"', page)
        self.assertIn(">Use previous final frame</button>", page)
        self.assertIn(
            "Replace this shot&#x27;s start image with the last frame of shot-00?",
            page,
        )

    def test_review_shot_disables_models_with_incompatible_duration(self) -> None:
        self.storyboard["shots"][0]["title"] = "First shot"
        self.storyboard["shots"][0]["video"].update({
            "duration": 10,
            "model": "minimax/hailuo-3",
        })
        self.storyboard["shots"][0]["start_image"] = {
            "output_file": "Project/images/shot-01.png",
        }
        deck = self.project / "deck"

        run_storyboard.create_deck(
            self.storyboard, self.base.resolve(), deck, None,
            review_token="test-token",
        )
        page = (deck / "shot-01.html").read_text(encoding="utf-8")

        self.assertIn(
            '<option value="google/veo-3.1-fast" disabled>', page
        )
        self.assertIn("requires 4, 6, 8s", page)
        self.assertNotIn("bytedance/seedance-2.0", page)

    def test_reference_explorer_is_on_separate_library_page(self) -> None:
        current = self.storyboard["shots"][0]
        current["id"] = "shot-02"
        current["title"] = "Second shot"
        current["start_image"] = {
            "output_file": "Project/images/shot-02.png",
        }
        previous = copy.deepcopy(current)
        previous["id"] = "shot-01"
        previous["title"] = "First shot"
        previous["start_image"]["output_file"] = "Project/images/shot-01.png"
        previous["video"]["output_file"] = "Project/clips/raw/shot-01.mp4"
        self.storyboard["shots"].insert(0, previous)
        previous_clip = self.project / "clips" / "raw" / "shot-01.mp4"
        previous_clip.parent.mkdir(parents=True)
        previous_clip.write_bytes(b"video")
        canonical = self.project / "images" / "ref-suite.png"
        canonical.parent.mkdir(parents=True)
        canonical.write_bytes(b"image")
        self.storyboard["project"]["reference_images"] = {
            "suite": {
                "output_file": "Project/images/ref-suite.png",
                "aspect_ratio": "16:9",
            }
        }
        current["start_image"]["references"] = [{"ref": "suite"}]
        version = self.project / "images" / "versions" / "references" / \
            "suite" / "frame-20260914T120000Z-123456789abc.png"
        version.parent.mkdir(parents=True)
        version.write_bytes(b"version")
        motion = self.project / "images" / "candidates" / "references" / \
            "suite" / "motion" / "motion-20260914T120000Z.mp4"
        motion.parent.mkdir(parents=True)
        motion.write_bytes(b"motion")

        deck = self.project / "deck"
        run_storyboard.create_deck(
            self.storyboard, self.base.resolve(), deck, None,
            review_token="test-token",
        )
        studio_page = (deck / "index.html").read_text(encoding="utf-8")
        reference_page = (deck / "references.html").read_text(encoding="utf-8")
        shot_page = (deck / "shot-02.html").read_text(encoding="utf-8")

        self.assertIn("Reference library", studio_page)
        self.assertIn("1/1", studio_page)
        self.assertIn("1</strong> motion clips", studio_page)
        self.assertNotIn('data-action="generate-reference-motion"', studio_page)
        self.assertNotIn('class="reference-source-preview"', studio_page)
        self.assertIn('href="references.html"', studio_page)
        self.assertIn('aria-label="Studio navigation"', studio_page)
        self.assertIn('href="index.html" aria-current="page">Production Path</a>', studio_page)
        self.assertIn('href="shots.html">Shot Floor</a>', studio_page)
        self.assertIn('href="bom.html">BOM</a>', studio_page)
        self.assertIn("Reference gallery", reference_page)
        self.assertIn('href="references.html" aria-current="page">Reference Library</a>', reference_page)
        self.assertIn('data-action="generate-reference-motion"', reference_page)
        self.assertIn('data-action="save-reference-frame"', reference_page)
        self.assertIn("trucks substantially farther to the right", reference_page)
        self.assertIn("frame-20260914T120000Z-123456789abc", reference_page)
        self.assertIn("motion-20260914T120000Z.mp4", reference_page)
        self.assertIn('class="reference-source-preview"', reference_page)
        self.assertIn('data-preview-url="../images/versions/references/suite/', reference_page)
        self.assertIn("preview.src = option.dataset.previewUrl", reference_page)
        self.assertIn("Create reference image", reference_page)
        self.assertIn('name="reference_prompt"', reference_page)
        self.assertIn("create-reference-image", reference_page)
        self.assertIn("Add reference image", reference_page)
        self.assertIn('name="reference_image" type="file"', reference_page)
        self.assertIn("add-reference-image", reference_page)
        self.assertIn("reference_image_data: referenceImageData", reference_page)
        self.assertIn("remove-reference-image", reference_page)
        self.assertIn('data-reference-id="suite" disabled', reference_page)
        self.assertIn("Existing media files will be retained", reference_page)
        self.assertIn("Checking Studio action status", reference_page)
        self.assertIn("fetchCurrentJob()", reference_page)
        self.assertIn("monitorStudioJobs();", reference_page)
        self.assertIn("elapsed_seconds", reference_page)
        self.assertNotIn("if (job.status === 'running') monitorRunningJob()", reference_page)
        self.assertIn("position:sticky", reference_page)
        self.assertNotIn("continuity-frame", shot_page)
        self.assertNotIn("Use selected frame", shot_page)

    def test_review_shot_offers_supported_sound_candidates_only(self) -> None:
        self.storyboard["shots"][0]["title"] = "First shot"
        self.storyboard["shots"][0]["start_image"] = {
            "output_file": "Project/images/shot-01.png"
        }
        self.storyboard["shots"][0]["sound_requests"] = [
            {
                "id": "ice-shift",
                "kind": "foley",
                "provider": "stable_audio_3_mlx",
                "prompt": "ice shifts once in a heavy glass stein",
                "target_file": "Project/audio/sfx/shot-01-ice-shift.wav",
                "output_dir": "Project/audio/candidates/shot-01-ice-shift",
                "duration_seconds": 2,
                "seed": 4101,
                "candidate_count": 3,
            },
            {
                "id": "city-hum",
                "kind": "ambience",
                "provider": "external",
                "prompt": "continuous muffled casino city hum",
                "target_file": "Project/audio/ambience/shot-01-city-hum.wav",
            },
        ]
        deck = self.project / "deck"

        run_storyboard.create_deck(
            self.storyboard, self.base.resolve(), deck, None,
            review_token="test-token",
        )
        page = (deck / "shot-01.html").read_text(encoding="utf-8")

        self.assertIn("Sound requests", page)
        self.assertIn("ice shifts once", page)
        self.assertIn('data-action="generate-sound-candidates"', page)
        self.assertIn('data-sound-id="ice-shift"', page)
        self.assertIn("No automatic candidate generator configured", page)
        self.assertIn("Add a reviewed source at the request&#x27;s target file", page)

    def test_review_shot_can_listen_approve_and_regenerate_candidates(self) -> None:
        self.storyboard["shots"][0]["title"] = "First shot"
        self.storyboard["shots"][0]["start_image"] = {
            "output_file": "Project/images/shot-01.png"
        }
        self.storyboard["shots"][0]["sound_requests"] = [{
            "id": "ice-shift",
            "kind": "foley",
            "provider": "stable_audio_3_mlx",
            "prompt": "ice shifts once in a heavy glass stein",
            "target_file": "Project/audio/sfx/shot-01-ice-shift.wav",
            "output_dir": "Project/audio/candidates/shot-01-ice-shift",
            "duration_seconds": 2,
            "seed": 4101,
            "candidate_count": 2,
        }]
        candidates = self.project / "audio" / "candidates" / "shot-01-ice-shift"
        candidates.mkdir(parents=True)
        (candidates / "report.json").write_text("{}", encoding="utf-8")
        for index in (1, 2):
            (candidates / f"candidate-{index:02d}.wav").write_bytes(b"wav")

        deck = self.project / "deck"
        run_storyboard.create_deck(
            self.storyboard, self.base.resolve(), deck, None,
            review_token="test-token",
        )
        page = (deck / "shot-01.html").read_text(encoding="utf-8")

        self.assertEqual(page.count('data-action="approve-sound-candidate"'), 2)
        self.assertIn('data-candidate-file="candidate-01.wav"', page)
        self.assertIn('class="candidate-trim-start"', page)
        self.assertIn('class="candidate-trim-end"', page)
        self.assertIn('class="sound-reviewer"', page)
        self.assertIn('data-action="generate-sound-candidates"', page)
        self.assertIn("Generate new candidates", page)
        self.assertIn("Review server returned ${kind}", page)
        self.assertIn("Reload this page from the active review-server URL.", page)
        self.assertIn('id="video-description-form"', page)
        self.assertIn('name="video_prompt"', page)
        self.assertIn('id="save-video-description"', page)
        self.assertIn("update-video-prompt", page)
        self.assertIn("fetchShotActionStatus(refreshOnSuccess = false)", page)
        self.assertIn("fetchShotActionStatus(true)", page)
        self.assertIn("refreshOnSuccess && job.status === 'succeeded'", page)

    def test_studio_summarizes_bom_and_recorded_spend(self) -> None:
        image = self.project / "images" / "shot-01.png"
        image.parent.mkdir()
        image.write_bytes(b"image")
        self.storyboard["shots"][0]["start_image"] = {
            "output_file": "Project/images/shot-01.png"
        }
        self.storyboard["shots"][0]["title"] = "First shot"
        sidecar = self.project / "clips" / "raw" / "shot-01.mp4.json"
        sidecar.parent.mkdir(parents=True)
        sidecar.write_text(
            json.dumps({"usage": {"cost": 1.25}}), encoding="utf-8"
        )
        (self.project / "bom.md").write_text(
            """# BOM

| Scenario | Images | Video | Grand total |
|---|---|---|---|
| **Workhorse 1080p** (recommended) | $1 | $10 | **≈ $12.34** |
| Budget 720p | $1 | $3 | **≈ $4.56** |

| Stage | Total (est.) |
|---|---|
| **Wall clock, serial** | **≈ 30 min** |

Pricing verified 2026-09-10.
""",
            encoding="utf-8",
        )

        deck = self.project / "deck"
        run_storyboard.create_deck(self.storyboard, self.base.resolve(), deck, None)
        studio = (deck / "index.html").read_text(encoding="utf-8")
        bom = (deck / "bom.html").read_text(encoding="utf-8")

        self.assertNotIn("Budget desk", studio)
        self.assertIn('href="bom.html">BOM</a>', studio)
        self.assertIn("Budget desk", bom)
        self.assertIn("≈ $12.34", bom)
        self.assertIn("≈ $4.56", bom)
        self.assertIn("≈ 30 min", bom)
        self.assertIn("$1.25 across 1 recorded clip", bom)
        self.assertIn("Pricing verified 2026-09-10", bom)
        self.assertIn('href="../bom.md"', bom)
        self.assertIn('href="bom.html" aria-current="page">BOM</a>', bom)

    def test_studio_prefers_machine_readable_bom(self) -> None:
        self.storyboard["shots"][0]["title"] = "First shot"
        self.storyboard["shots"][0]["start_image"] = {
            "output_file": "Project/images/shot-01.png"
        }
        (self.project / "bom.md").write_text(
            """# BOM

| Scenario | Grand total |
|---|---|
| **Workhorse 1080p** (recommended) | **≈ $99.99** |
| Budget 720p | **≈ $88.88** |

| Stage | Total (est.) |
|---|---|
| **Wall clock, serial** | **≈ 9 hours** |

Pricing verified 2020-01-01.
""",
            encoding="utf-8",
        )
        (self.project / "bom.json").write_text(
            json.dumps(
                {
                    "schema_version": 1,
                    "pricing_verified": "2026-09-10",
                    "estimates": {
                        "recommended": {"total_usd": 12.34},
                        "budget": {"total_usd": 4.56},
                        "serial_time": {
                            "min_minutes": 30,
                            "max_minutes": 30,
                            "typical_minutes": 30,
                        },
                        "concurrent_time": {
                            "jobs": 3,
                            "min_minutes": 12,
                            "max_minutes": 25,
                        },
                    },
                    "project": {
                        "shot_count": 1,
                        "video_duration_seconds": 8,
                        "reference_anchor_count": 2,
                    },
                    "models": {
                        "start_images": {
                            "id": "openai/gpt-image-2",
                            "quality": "medium",
                            "estimated_unit_cost_usd": 0.033,
                        },
                        "video": {
                            "id": "minimax/hailuo-3",
                            "resolution": "2K",
                            "duration_cost_usd_per_second": 0.13,
                        },
                    },
                    "line_items": [{
                        "shot_id": "shot-01",
                        "title": "First shot",
                        "duration_seconds": 8,
                        "image_cost_usd": 0.033,
                        "video_cost_usd": {"2K": 1.08},
                    }],
                    "totals": {
                        "shot_images_cost_usd": 0.03,
                        "reference_anchors_cost_usd": 0.07,
                        "images_cost_usd": 0.10,
                        "video_cost_usd": {"2K": 1.08},
                    },
                    "exclusions": ["final edit", "dedicated music track"],
                }
            ),
            encoding="utf-8",
        )

        deck = self.project / "deck"
        run_storyboard.create_deck(self.storyboard, self.base.resolve(), deck, None)
        studio = (deck / "index.html").read_text(encoding="utf-8")
        bom = (deck / "bom.html").read_text(encoding="utf-8")

        self.assertNotIn("Budget desk", studio)
        self.assertIn("≈ $12.34", bom)
        self.assertIn("≈ $4.56", bom)
        self.assertIn("≈ 30–30 min (typ. ~30 min)", bom)
        self.assertIn("Pricing verified 2026-09-10", bom)
        self.assertNotIn("$99.99", bom)
        self.assertIn('href="../bom.md"', bom)
        self.assertIn("Project inventory", bom)
        self.assertIn("Models and pricing", bom)
        self.assertIn("openai/gpt-image-2", bom)
        self.assertIn("Line items", bom)
        self.assertIn('href="shot-01.html"', bom)
        self.assertIn("Cost totals", bom)
        self.assertIn("Concurrent production", bom)
        self.assertIn("3 jobs at a time", bom)
        self.assertIn("Scope exclusions", bom)
        self.assertIn("dedicated music track", bom)


if __name__ == "__main__":
    unittest.main()