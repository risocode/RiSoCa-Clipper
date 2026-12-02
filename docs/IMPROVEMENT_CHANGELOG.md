# Improvement Changelog

## 2026-12-02 — Dashboard modules and YouTube Connect

The dashboard server, clip jobs, rerender, and YouTube routes now live in separate modules. The page style and scripts are separate files. YT Connect uses the original YouTube client id and secret in `.env`. Another channel is a test user on that same app, not a second client. Connect shows the channel when YouTube allows it, and disconnect clears the saved sign-in. Scheduling writes `uploading` before the bytes go out, then `scheduled` with the video id or `failed` with the YouTube message. A failed clip can be retried once from YT Scheduler. YT Uploads asks YouTube for processing status when the page opens. Setup is in `docs/YOUTUBE.md`.

## 2026-11-29 — Local intelligence, reliability, and audit pass

This pass follows `AI_IMPROVEMENT_ROADMAP.md`. It is local-only; no server connection, deployment, push, or commit was made.

### Intelligence and prompts

- Reworked transcript classification to sample timestamped excerpts across the whole video, cap prompt size, and validate returned category/density labels.
- Rewrote highlight-selection instructions around evidence, context, real opening quotes, calibrated scores, and empty/fewer results when no good moment exists.
- Tightened the visual-only and frame-description instructions so still images and on-screen text are not treated as proof or instructions.
- Tightened subject-box instructions for crop-relevant subjects and one-based frame/coordinate output.
- Bumped highlight research cache identity to include provider, model, and prompt revision.

### Model, video, and reliability

- Added one retry for an otherwise successful Ollama response with no visible content; transport and non-empty-response failures are not silently retried.
- Switched Faster-Whisper CUDA autodetection from PyTorch to CTranslate2.
- Reject non-finite vision coordinates and crop-importance values.
- Removed full provider response bodies and signed source URLs from targeted error/log paths; diagnostics retain status and response shape.
- Expanded regressions for provider/model cache isolation, full-timeline sampling, retries, GPU detection, source-quality cache behavior, old-clip render settings, reframing, and log redaction.
- Rewrote the existing clipper skill so it describes this repository rather than an obsolete project/workflow.

### Files changed by this pass

- Source: `shorts_generator/downloader.py`, `shorts_generator/highlights.py`, `shorts_generator/local/downloader.py`, `shorts_generator/local/llm.py`, `shorts_generator/local/reframing.py`, `shorts_generator/local/transcriber.py`, `shorts_generator/local/video_analysis.py`, `shorts_generator/muapi.py`, `shorts_generator/pipeline.py`, `shorts_generator/transcriber.py`.
- Tests: `tests/test_dashboard_metadata.py`, `tests/test_highlight_intelligence.py`, `tests/test_local_downloader.py`, `tests/test_ollama_backend.py`, `tests/test_provider_redaction.py`, `tests/test_reframing.py`.
- Guidance: `.claude/skills/youtube-shorts-generator/SKILL.md`.
- Audit docs: the five files in `docs/`.

The prior source-quality and rerender-settings implementation was already present in the workspace before this pass. This pass added regression coverage rather than claiming a second implementation of those fixes.

## Unrelated pre-existing worktree item

`assets/video-demo-thumb.png` was already marked deleted before this audit. It was not restored, staged, or otherwise changed here. Review it separately before creating a commit.
