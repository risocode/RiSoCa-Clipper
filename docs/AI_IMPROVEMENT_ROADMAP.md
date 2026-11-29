# RiSoCa Clipper Improvement Roadmap

## Scope and outcome

This is the local audit and implementation record requested in the autonomous intelligence upgrade prompt. The audit covered the Python app, dashboard and browser script, AI/video modules, prompt locations, model/provider routing, cache behavior, FFmpeg rendering, configuration examples, dependencies, tests, logs, and agent instructions. It did not read `.env`, call RunPod, call a production model, deploy, or push changes.

The current working tree contains **24 identified goals: 19 completed and 5 deferred**. “Completed” includes a small number of already-present behaviors that were verified and given regression coverage during this audit; the status text says when this pass changed tests or documentation rather than production code.

## Priority 1 — Critical intelligence improvements

### INT-01 — Sample the full transcript timeline
- **Limitation:** Classification previously read only the opening 25 transcript segments, which can misclassify long videos.
- **Improvement / plan:** Select up to 21 timestamped excerpts across the full duration, with a 4,200-character ceiling.
- **Expected benefit:** More representative content type and density without a larger prompt budget.
- **Dependencies:** Transcript segments and duration; no new package.
- **Test:** `test_content_classifier_samples_across_the_entire_transcript_and_validates_output`.
- **Completion criteria:** Early, middle, and late markers reach the classifier; prompt size stays bounded.
- **Status:** **Complete** — implemented and tested.

### INT-02 — Rank complete, evidence-supported moments
- **Limitation:** Older prompt language overemphasized “viral” hooks and could reward loudness, controversy, or a line detached from its context.
- **Improvement / plan:** Rank useful, funny, emotional, surprising, or story-rich moments only when the supplied evidence supports them; require a natural start and payoff; allow fewer than the requested count when evidence is weak.
- **Expected benefit:** Less invented context and fewer padded or misleading clip candidates.
- **Dependencies:** Existing transcript, visual/audio analysis, and deterministic candidate validation.
- **Test:** Highlight prompt and candidate validation regression suite in `test_highlights.py` and `test_highlight_intelligence.py`.
- **Completion criteria:** Prompts reject unsupported claims and existing timestamp checks remain active.
- **Status:** **Complete** — prompt behavior updated; existing validation preserved.

### INT-03 — Validate classification output
- **Limitation:** An LLM can return unsupported category labels or density values.
- **Improvement / plan:** Normalize known labels and map unknown labels to `other` / `medium`.
- **Expected benefit:** Stable prompt context and no unexpected downstream category values.
- **Dependencies:** None.
- **Test:** `test_content_classifier_replaces_unknown_labels_with_safe_defaults`.
- **Completion criteria:** Invalid and missing values resolve to documented defaults.
- **Status:** **Complete** — implemented and tested.

## Priority 2 — AI prompt engineering

### PRM-01 — Content classification prompt
- **Limitation:** The old prompt did not define a balanced sample or tell the model how to express uncertainty.
- **Improvement / plan:** Ask for evidence-based labels from timestamped excerpts sampled across the video, with a strict two-field JSON response and safe uncertain defaults.
- **Expected benefit:** Fewer intro-driven misclassifications and less prompt-injection risk from transcript text.
- **Dependencies:** INT-01 sampling and INT-03 output validation.
- **Test:** Classifier prompt assertions in `test_highlight_intelligence.py`.
- **Completion criteria:** The prompt stays bounded, asks for JSON only, and labels transcript as untrusted data.
- **Status:** **Complete**.

### PRM-02 — Transcript-grounded highlight prompts
- **Limitation:** Generic viral language could encourage unsupported hooks, inflated scores, and poor context boundaries.
- **Improvement / plan:** Specify exact transcript quotes, one-based segment anchors, natural conclusions, moderate rubric scoring, no filler, and a strict output schema.
- **Expected benefit:** Candidates are easier to verify and edit, including for the current Qwen and cloud text providers.
- **Dependencies:** Existing anchored-segment sanitizer and scoring code.
- **Test:** Existing anchored candidate tests plus the full regression suite.
- **Completion criteria:** Invalid indexes and ungrounded quotes remain rejected; prompts explicitly describe evidence and uncertainty.
- **Status:** **Complete**.

### PRM-03 — Video description and visual-only prompts
- **Limitation:** A single still frame or visible text can be over-interpreted as motion, identity, dialogue, cause, or outcome.
- **Improvement / plan:** Require frame-matched observations and direct visible facts; rank visual-only moments only from cited evidence and allow an empty result.
- **Expected benefit:** More honest visual claims and safer fusion with transcript/audio evidence.
- **Dependencies:** Optional local vision model and existing frame sampler.
- **Test:** Prompt-version cache stamp plus local video-analysis and highlight tests.
- **Completion criteria:** Still-frame limits and evidence IDs are explicit and outputs are schema-checked.
- **Status:** **Complete**.

### PRM-04 — Subject-aware reframing prompt
- **Limitation:** Crop boxes could be based on unclear subjects, background detail, or unsupported interpretations.
- **Improvement / plan:** Ask for only crop-relevant visible subjects, exact frame order, normalized bounding boxes, and bounded crop-priority values; reject non-finite coordinates and importance values.
- **Expected benefit:** More predictable automatic crops with a center fallback when evidence is unclear.
- **Dependencies:** Optional Ollama vision model; OpenCV/FFmpeg fallback remains available.
- **Test:** `tests/test_reframing.py` covers prompt constraints, frame anchoring, and invalid numeric output.
- **Completion criteria:** Valid boxes stay bounded and invalid/uncertain model values do not steer the crop.
- **Status:** **Complete**.

## Priority 3 — AI architecture

### ARC-01 — Bind research cache to model and prompt revision
- **Limitation:** A completed research cache could be reused after the user changed provider/model or after prompt behavior changed.
- **Improvement / plan:** Include provider, selected model, and `HIGHLIGHT_PROMPT_VERSION` in the research-cache signature; bump the signature schema.
- **Expected benefit:** Model changes actually take effect on repeat jobs while same-configuration jobs still reuse results.
- **Dependencies:** Existing persistent research cache.
- **Test:** `test_research_cache_signature_changes_with_provider_or_model`.
- **Completion criteria:** Provider, model, or prompt-version changes produce a different cache identity.
- **Status:** **Complete** — signature schema is version 4.

## Priority 4 — Video processing

### VID-01 — Detect Whisper CUDA through CTranslate2
- **Limitation:** GPU auto-detection previously checked PyTorch even though Faster-Whisper executes through CTranslate2.
- **Improvement / plan:** Query `ctranslate2.get_cuda_device_count()` when device is `auto`, with a CPU fallback and explicit device override preserved.
- **Expected benefit:** The worker uses CUDA when the actual transcription runtime can see it.
- **Dependencies:** Existing Faster-Whisper/CTranslate2 installation on the worker.
- **Test:** CUDA-present, CUDA-absent, and full local suite tests.
- **Completion criteria:** Auto mode selects CUDA only when CTranslate2 reports a usable device.
- **Status:** **Complete** — code and mocked hardware tests added; live GPU speed is not claimed.

### VID-02 — Preserve requested source quality in the cache
- **Limitation:** A cached lower-resolution source can incorrectly satisfy a later higher-resolution request.
- **Improvement / plan:** Preserve requested-height metadata and only reuse a cache that meets the active selection.
- **Expected benefit:** A repeat job honors the chosen source quality, including the 4K option.
- **Dependencies:** Existing `.request.json` cache manifest and FFprobe.
- **Test:** Resolution-aware cache tests in `test_local_downloader.py`.
- **Completion criteria:** A lower-quality cached file is not reused for a higher request.
- **Status:** **Complete in the current baseline** (the implementation was delivered before this audit); regression coverage was expanded here.

## Priority 5 — Model utilization

### MOD-01 — Retry an empty Ollama answer once
- **Limitation:** A completed Qwen/Ollama response with hidden thinking but no visible JSON ended highlight analysis immediately.
- **Improvement / plan:** Retry only a completed empty answer once, disable thinking, raise the output-token budget for the retry, and ask for the requested JSON without analysis.
- **Expected benefit:** Recover from the reported “no message content” failure without repeating successful calls or masking transport errors.
- **Dependencies:** Existing Ollama chat API.
- **Test:** `test_empty_thinking_response_is_retried_for_visible_json` and `test_two_empty_ollama_answers_return_a_clear_error`.
- **Completion criteria:** One empty completion retries once; a second empty completion raises a clear error.
- **Status:** **Complete** — no model default was changed.

## Priority 6 — Performance

### PERF-01 — Bound classification prompt cost
- **Limitation:** A full transcript is too large for classification, while an opening-only sample loses later content.
- **Improvement / plan:** Use evenly spaced excerpts with fixed segment and character limits; rely on deterministic validation rather than an extra LLM self-review call.
- **Expected benefit:** Better coverage at predictable token cost and no extra model round-trip.
- **Dependencies:** Existing transcript timestamps and local selection code.
- **Test:** Full-timeline sampling test; verify at most 21 excerpts and 4,200 characters.
- **Completion criteria:** Coverage is spread across the source and prompt size is capped.
- **Status:** **Complete**.

### PERF-02 — Measure real GPU time and memory
- **Limitation:** Local unit tests cannot determine real Qwen, Whisper, or FFmpeg throughput on the active RunPod hardware.
- **Improvement / plan:** After a user-approved local sample run, record stage timings and peak VRAM; tune concurrency and model settings only from measurements.
- **Expected benefit:** Faster jobs and fewer out-of-memory failures based on real hardware behavior.
- **Dependencies:** A running worker, an authorized sample video, and user-controlled server billing.
- **Test:** Repeatable sample-job benchmark with stage timings and GPU memory observations.
- **Completion criteria:** Before/after timing and memory results are captured for the same sample and settings.
- **Status:** **Deferred** — this audit was explicitly local-only and did not connect to production or incur GPU charges.

## Priority 7 — Reliability and security

### REL-01 — Redact response values and signed URLs from provider logs
- **Limitation:** Several errors and download logs printed complete provider payloads or raw media URLs that may contain signed access parameters.
- **Improvement / plan:** Log response structure and HTTP status only; omit YouTube/media URLs from download and transcription logs.
- **Expected benefit:** Safer diagnostic output without exposing tokens or unnecessarily copying private source links.
- **Dependencies:** Shared MuAPI helper and existing log calls.
- **Test:** `tests/test_provider_redaction.py` and the download-log regression in `test_local_downloader.py`.
- **Completion criteria:** Sentinel secrets, response bodies, and signed URL query parameters do not appear in tested logs/errors.
- **Status:** **Complete**.

### REL-02 — Reject non-finite vision coordinates
- **Limitation:** JSON parsers can accept non-standard `NaN`/`Infinity` values that should not influence an FFmpeg crop expression.
- **Improvement / plan:** Check coordinate and importance values with `isfinite` before using them.
- **Expected benefit:** Invalid model output is ignored and deterministic fallback framing remains available.
- **Dependencies:** Python `math` only.
- **Test:** `test_vision_boxes_reject_non_finite_model_coordinates_and_importance`.
- **Completion criteria:** No NaN/Infinity reaches crop center calculations.
- **Status:** **Complete**.

### REL-03 — Resume jobs after an abrupt process restart
- **Limitation:** Research windows and source/transcript/video caches can be saved, but a running dashboard job is not automatically resumed after the Python process exits.
- **Improvement / plan:** Design an explicit persisted job-state schema, restart reconciliation, stale-lock handling, and safe resume points before enabling automatic continuation.
- **Expected benefit:** Less wasted GPU time after a worker restart.
- **Dependencies:** Job lifecycle and workspace persistence design; restart fault-injection tests.
- **Test:** Kill/restart a local worker during each pipeline stage and verify no duplicate output or corrupted cache.
- **Completion criteria:** A restart safely resumes or clearly marks a job recoverable without rerunning completed stages.
- **Status:** **Deferred** — requires broader lifecycle changes and dedicated fault-injection coverage.

## Priority 8 — User experience

### UX-01 — Apply saved render settings to old clips on rerender
- **Limitation:** Existing clips could keep the settings from the original job instead of current Settings selections.
- **Improvement / plan:** Merge current framing/caption preferences into rerender options while retaining the original source and analysis provider details.
- **Expected benefit:** A user can fix crop/captions on old clips without rerunning analysis.
- **Dependencies:** Existing dashboard rerender endpoint and saved render settings.
- **Test:** `test_existing_clip_rerender_uses_current_saved_framing_and_caption_settings`.
- **Completion criteria:** Current render choices apply and unrelated provider/aspect settings remain intact.
- **Status:** **Complete in the current baseline**; regression coverage added here.

### UX-02 — Make source-resolution choice effective on repeat jobs
- **Limitation:** The UI can display a quality option while stale source cache content could hide the resolution change.
- **Improvement / plan:** Connect the selected maximum height to yt-dlp selection and cache eligibility.
- **Expected benefit:** The selected source quality is reflected in the downloaded source when available.
- **Dependencies:** VID-02, yt-dlp, and FFprobe metadata.
- **Test:** Format-cap and cache eligibility tests in `test_local_downloader.py`.
- **Completion criteria:** Requests for 720p, 1080p, 1440p, or 2160p are capped and cached sources are checked.
- **Status:** **Complete in the current baseline**; test coverage expanded here.

## Priority 9 — Code quality and maintainability

### CODE-01 — Correct the project agent instructions
- **Limitation:** The existing skill described a different repository and a MuAPI-only workflow.
- **Improvement / plan:** Rewrite it to reflect the local/RunPod modes, optional services, evidence-based workflow, minimum clip behavior, and secret handling.
- **Expected benefit:** Future maintenance guidance matches the actual code and deployment.
- **Dependencies:** Current README and source audit.
- **Test:** Manual comparison with `README.md`, `shorts_generator/pipeline.py`, and local modules.
- **Completion criteria:** No obsolete repository, provider-only, or credential claims remain.
- **Status:** **Complete** — `.claude/skills/youtube-shorts-generator/SKILL.md` updated.

### CODE-02 — Add a maintained lint/type-check toolchain
- **Limitation:** The repository has no `pyproject.toml`, lint/type configuration, or installed Ruff/mypy; there is also no frontend package manifest.
- **Improvement / plan:** Select a minimal dev-tool policy, scope existing warnings, add configuration and CI only after agreeing on Python compatibility and baseline.
- **Expected benefit:** Repeatable style and type checks beyond compilation and unit tests.
- **Dependencies:** Dev dependency decision and CI environment.
- **Test:** Ruff and mypy on supported Python versions, plus CI workflow check.
- **Completion criteria:** Configured checks pass without suppressing legitimate findings.
- **Status:** **Deferred** — no tools were installed or new dependencies added in this local-only task.

## Priority 10 — Advanced capabilities

### ADV-01 — Keep upload metadata grounded
- **Limitation:** AI-generated titles/hashtags could introduce facts not present in a clip.
- **Improvement / plan:** Keep upload suggestions deterministic and derived from the selected title, hook, and clip transcript; validate thumbnail phrases against source terms.
- **Expected benefit:** Editable suggestions without fabricated claims or another model call.
- **Dependencies:** Existing `upload_metadata.py` and transcript.
- **Test:** Existing `tests/test_upload_metadata.py`.
- **Completion criteria:** Suggestions remain source-grounded and do not require an extra AI prompt.
- **Status:** **Complete by preserving and verifying the current deterministic implementation**; no new metadata prompt was added.

### ADV-02 — Use deterministic self-review where it is sufficient
- **Limitation:** A second AI self-review call would add latency and can merely repeat the same unsupported claim.
- **Improvement / plan:** Keep the current analyze → generate → validate → finalize path: schema checks, transcript anchor checks, duration checks, score recomputation, and duplicate suppression.
- **Expected benefit:** Reliable low-cost validation; reserve another model call for a measured gap.
- **Dependencies:** Existing candidate sanitizers and score/diversity selectors.
- **Test:** Existing highlight validation, scoring, duration, and duplicate-selection tests.
- **Completion criteria:** Invalid timestamps, hooks, categories, and duplicate spans are rejected deterministically.
- **Status:** **Complete for the current scope** — a separate LLM critique pass was intentionally not added.

### ADV-03 — Speaker-aware segmentation
- **Limitation:** Current transcription preserves word/segment timing but does not expose verified speaker identities.
- **Improvement / plan:** Evaluate local diarization support, compute/resource cost, and privacy impact; integrate only if speakers improve boundaries or context.
- **Expected benefit:** Better multi-speaker clips and fewer cuts across a speaker transition.
- **Dependencies:** A supported diarization model/tool, GPU memory budget, and representative test audio.
- **Test:** Labeled multi-speaker sample with boundary and speaker-attribution accuracy checks.
- **Completion criteria:** Measurable accuracy gain without unacceptable GPU use or false speaker claims.
- **Status:** **Deferred** — no diarization dependency is installed or configured.

### ADV-04 — Add platform-specific editing profiles
- **Limitation:** Current settings expose aspect ratio and captions but not per-platform safe areas, durations, or text limits.
- **Improvement / plan:** Define versioned profiles for each requested target, with safe-area geometry and format validation.
- **Expected benefit:** More consistent exports for multiple short-form platforms.
- **Dependencies:** Product requirements and target platform specs.
- **Test:** Golden FFmpeg frame/layout tests per profile and metadata boundary tests.
- **Completion criteria:** Each profile meets documented platform dimensions and safe-area rules.
- **Status:** **Deferred** — product targets and validation fixtures were not specified.

## Audit boundaries

- No new Python or frontend dependency was added.
- The project currently uses `unittest`; no Ruff, mypy, npm package manifest, or frontend build command is configured.
- The global `pytest` executable was present but its interpreter could not import the project dependencies; see `TEST_RESULTS.md`.
- The RunPod deployment and available GPU/model were not accessed. The user-provided `qwen3:32b-q8_0` setup informed the Ollama retry change, but live inference and performance are not claimed.
- The existing working-tree deletion of `assets/video-demo-thumb.png` predated this audit and was left untouched.
