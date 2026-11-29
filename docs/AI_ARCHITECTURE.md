# AI and Video Processing Architecture

## Processing paths

RiSoCa Clipper has two distinct processing modes. The dashboard's local workflow uses `shorts_generator/pipeline.py::_run_local_in_workspace`; API mode uses the separate MuAPI pipeline. This audit changed local shared helpers and kept the existing API contract intact.

### Local / RunPod workflow

1. The dashboard validates a job request and runs it on a background Python thread.
2. `local/downloader.py` validates a YouTube URL, uses yt-dlp to choose the best format up to the selected source-height limit, and reuses only an eligible resolution-aware cache entry.
3. `local/transcriber.py` reuses a transcript cache or runs Faster-Whisper. In `auto` mode it now checks CUDA through CTranslate2, the runtime used by Faster-Whisper; it falls back to CPU when CTranslate2 cannot see CUDA.
4. `local/video_analysis.py` analyzes sampled scenes, visual changes, and audio activity. Optional Ollama vision descriptions add frame-grounded evidence when a vision model is configured.
5. `highlights.py` classifies transcript excerpts, then searches transcript windows for candidates. Local candidate timestamps are derived from transcript segment indexes and validated in Python. A visual-only path is available when there is no usable speech.
6. The app validates candidates, computes the weighted rubric score, removes substantial overlap and semantic duplicates, then selects a diverse set.
7. `local/clipper.py` and FFmpeg cut and render outputs. OpenCV/vision crop tracking may be used for portrait framing; deterministic center and blurred-background framing remain available. Captions and upload metadata are generated from transcript data without a separate AI call.
8. Source, transcript, video-analysis, candidate-research, settings, and output artifacts are stored in their configured local/workspace paths. Research caches include model/provider/prompt identity; candidate windows can be checkpointed.

### API workflow

The legacy API mode calls MuAPI for download, hosted Whisper, highlight generation, and auto-crop. `muapi.py` submits and polls remote jobs. This path remains distinct from the local RunPod workflow and still requires its configured API key.

## Where inference runs

The app sends model requests to `OLLAMA_BASE_URL` (or the selected cloud provider for text generation). The request executes wherever that endpoint is hosted. If the dashboard and Ollama both run in the RunPod pod, loopback `127.0.0.1:11434` keeps the model request inside that pod. If the dashboard runs on Windows, loopback points to Windows; a configured SSH forward or other reachable Ollama URL is required to reach a cloud pod. The PC browser only displays the dashboard and downloads output from the machine running the app. Cloudflare is not required for this local/SSH workflow.

The user previously reported `qwen3:32b-q8_0` available on the RunPod worker. This audit did not connect to that worker, inspect its live state, or benchmark it. The repo's defaults were not changed.

## Model and tool responsibilities

- **Text LLM:** transcript understanding, moment selection, concise reasons, and structured candidate fields.
- **Optional local vision LLM:** visible-frame descriptions and subject boxes for framing; not required for the transcript-only path.
- **Faster-Whisper / CTranslate2:** speech recognition and word timing; CUDA auto-detection follows CTranslate2.
- **OpenCV:** sampled scene/activity and face/person/motion evidence. Measurements are clues and are not treated as semantic proof.
- **FFmpeg:** deterministic trim, scaling, crop/blur framing, and subtitle rendering.
- **Python validators/scorers:** timestamp anchoring, duration enforcement, score weighting, cache identity, and duplicate/diversity selection.

## Caches and job recovery

Research results are reused only when the transcript/video evidence, selected provider/model, depth, and prompt revision match. Source downloads store requested maximum height so a low-resolution file cannot silently satisfy a higher-quality rerun. A completed research result and completed windows can be saved for continuation. The dashboard also persists completed-job history and upload packages. Automatic resumption of an active job after abrupt process exit is not implemented; it remains a separate reliability project requiring restart tests.

## Security and privacy notes

- `.env` was not opened or loaded during this audit. Local test commands set `PYTHON_DOTENV_DISABLED=1`.
- Provider failures now report HTTP status or response field/type shape without echoing response bodies; download/transcription logs omit raw source and signed media URLs.
- API keys remain runtime configuration and are not hardcoded by this change.
- Media processing and inference may still transmit source audio/video or frame data to whichever provider is selected. The README and provider choice are the place to document that data flow; the audit did not make any live requests.
