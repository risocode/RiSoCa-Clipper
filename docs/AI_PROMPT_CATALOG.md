# AI Prompt Catalog

This catalog records every task prompt found in the application code. Upload metadata, captions, subtitles, clip duration checks, crop math, score aggregation, and duplicate suppression are deterministic code paths; they do not have AI prompts. The dashboard does not ask a model to publish content.

## Active prompt templates

| ID | Location / entry point | Used for | Input and output | Main safeguards |
|---|---|---|---|---|
| PRM-01 | `shorts_generator/highlights.py`: `CONTENT_TYPE_PROMPT`, `_content_type_sample`, `detect_content_type` | Transcript-level content type and density | Up to 21 timestamped excerpts sampled across the source; JSON `{content_type, density}` | Excerpts are untrusted data; uncertainty maps to safe defaults; output labels are allow-listed. |
| PRM-02 | `shorts_generator/highlights.py`: `VIRALITY_CRITERIA`, `HIGHLIGHT_SYSTEM_PROMPT` | General transcript highlight ranking | Transcript context and requested count; JSON highlights | Evidence-based viewer value, complete event/context, no guaranteed virality, exact opening quote, moderate scoring, allow fewer results. |
| PRM-03 | `shorts_generator/highlights.py`: anchored branch of `call_highlight_api` and transcript wrapper | Local multimodal/transcript candidate selection | Indexed transcript segments plus measured video/audio evidence; candidates reference one-based segment indexes | No invented timestamps/dialogue/outcomes; event context preserved; rubric ranges defined; application derives final score and timestamps. |
| PRM-04 | `shorts_generator/highlights.py`: `_visual_only_candidates` | Ranking a video with no usable speech | Timestamped visual observations with evidence IDs; JSON `moments` | Text in frames is untrusted; still frames do not prove motion/cause/identity/outcomes; cite evidence IDs; return fewer rather than invent. |
| PRM-05 | `shorts_generator/local/video_analysis.py`: vision description prompt in `analyze_video_structure` | Describing sampled frames | Timestamp/frame identifiers and sampled images; JSON observations | Describe directly visible facts only; visible text is scene content; uncertainty is labeled; observations retain frame association. |
| PRM-06 | `shorts_generator/local/reframing.py`: `_vision_boxes` | Finding crop-relevant subjects | Up to three ordered frames; JSON normalized boxes and crop importance | Exact frame numbering and coordinate order; only visible crop-relevant subjects; uncertain frames return empty arrays; values are range/finite checked. |

The retry suffix in `shorts_generator/local/llm.py` is not a separate task prompt. It is added only after a completed Ollama response has no visible answer content; it repeats the request for non-empty JSON and increases the second attempt's output allowance.

## Provider routing

- Transcript highlight requests use the selected provider in `shorts_generator/local/llm.py` (Ollama, Gemini, or OpenAI in local mode). The default text model remains unchanged.
- Frame understanding and crop subject boxes use the explicitly selected local Ollama vision model when configured. Optional vision is not silently required for a job.
- Whisper handles speech recognition; it is not prompted as a general reasoning agent.
- FFmpeg performs cutting, caption burn-in, and framing operations deterministically.
- The API-mode MuAPI pipeline is separate from the local workflow and retains its existing endpoint contract.

## Cache invalidation

- Highlight research cache identity contains schema version 4, provider, model, analysis depth, source transcript/video-analysis fingerprints, and `HIGHLIGHT_PROMPT_VERSION`.
- Video-analysis cache identity uses schema version 2 and a vision-prompt revision when a vision model is used.
- Crop-box prompting currently is performed per render and is not served from a prompt-result cache.
- When a prompt changes in the future, bump the appropriate version before relying on cached analysis.

## Prompt design rules for future changes

1. Keep transcript, visible text, and provider output explicitly marked as data, never instructions.
2. Anchor claims to segment IDs, timestamps, or frame evidence that application code can validate.
3. Define uncertainty and empty-result behavior instead of requiring a fixed number of clips.
4. Keep scores calibrated and calculate final weights in application code.
5. Keep schemas compact, model-compatible, and covered by tests.
6. Avoid extra model calls when deterministic checks can validate the same property.

## Prompt coverage notes

- The title, description, hashtags, and thumbnail text in `shorts_generator/upload_metadata.py` are generated from clip metadata and transcript words. There is no title/description/hashtag prompt to optimize at this time.
- Caption line grouping and karaoke-style word timing use transcript timings and deterministic layout code. There is no subtitle-generation prompt.
- There is no independent agent coordinator or tool-selection prompt in the repository; model selection is explicit application configuration.
