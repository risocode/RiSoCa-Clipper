# RiSoCa Clipper master goal

Last updated: 2026-12-01

Verified completion: **58%**

This percentage counts only behavior that has been implemented and checked. A control that exists but has not been used on a real YouTube job is not counted as finished.

## Product vision

RiSoCa Clipper is a local Windows studio that turns one long video into a few portrait clips the owner can review, title, and schedule. The AI runs on this PC. The source file stays on this PC. A restart should explain itself. A finished file should be playable, captioned, and loud enough to publish.

## Current baseline

The dashboard at `http://127.0.0.1:8765` is the live app. It already downloads, transcribes, ranks moments, renders portrait clips, burns captions, and schedules private YouTube uploads. RunPod is stopped and is not part of this work.

Installed local models confirmed on this PC:

- `qwen2.5:3b` for titles and descriptions
- `qwen2.5:7b` for highlight reasoning
- `qwen3-vl:8b` for frames only

## Completed and verified

| Objective | Evidence |
| --- | --- |
| Local model routing | Live plan checked: highlights `qwen2.5:7b`, titles `qwen2.5:3b`, frames `qwen3-vl:8b`. Six unit tests passed. |
| Skip already clipped timestamps | Ledger imported 51 moments from 8 videos. Unit tests passed. |
| Stage progress | The job panel uses real stages and elapsed time. Percentages are not invented for model thinking. |
| Shorter clips | Choices are 15, 30, 45, 60, and 90 seconds. Default remains 60. A 15-second expansion test passed. The Create page shows the control. |
| Caption presets | Clean Minimal, Cinematic, Bold Viral, Modern Creator, Podcast Highlight, and High-Contrast Emphasis update the live preview. Bold Viral was checked in the browser: size 64, bold, yellow. |
| Loudness during render | Encodes use `loudnorm` at -14 LUFS when the source has audio. A 2-second portrait render produced H.264 video and an audio track. The loudness meter itself was not read back. |
| Restart notice | An unfinished job is saved and shown as interrupted after a restart. It does not resume in the middle of FFmpeg. The recovery test passed. |
| Face-aware crop | Automatic framing already uses a face detector, then a person detector, then motion, then the vision model. The Settings label now says so. It was not retested on a face video in this pass. |
| Page spacing | YT Upload, Create, Jobs, Library, AI, and Settings were opened in the browser. The upload page is one header with connection, Improve all, and Schedule. Clip cards put the title beside the publish time and keep the description to about three lines. YouTube stayed connected. Schedule was not clicked. |
| Upload memory | A saved record skips a clip that already has a YouTube video, including after a restart. The unit test passed. A live Schedule click was not run. Uploaded clips show a gold Uploaded mark on YT Upload and in the Library. |

## In progress

- Using a 15-second minimum on a real video job. The control is verified. A full YouTube job with that setting was not started.
- Measuring the rendered loudness instead of only confirming the filter ran.

## Remaining, in priority order

1. Run one real short video through download, transcript, local highlight ranking, caption render, and playback. This is the missing acceptance test.
2. A full visual redesign is still open. Spacing is tighter on every page. The screens still share the existing dark theme. |
3. Resume or retry an interrupted job without redoing finished stages.
4. Show a measured loudness result after render.
5. Retest automatic face tracking on a clip with a visible person.
6. Keep caption presets on the saved settings record, not only in the open page.

## Decisions

- The default shortest clip stays 60 seconds so older jobs do not suddenly get shorter.
- A vision model is never the highlight writer when a text model is installed.
- An interrupted job is marked stopped. It is not treated as finished and it is not restarted automatically.
- RunPod, model files, branding files, and saved clips were not changed.

## Tests this pass

- `tests/test_clip_production.py`: 3 passed. Includes a real FFmpeg render of a 2-second portrait clip with captions and audio.
- Model-routing tests from the previous pass: 6 passed.
- Not run: the full `tests` suite, and a live YouTube-to-clip job.

## Known limitations

- Highlight thinking still has no honest percentage. The stage name and elapsed time are shown instead.
- Automatic framing can miss a face and fall back to center. The warning is already in the clip details when that happens.
- Single-pass loudness is not a measured broadcast report.
- A dashboard restart does not continue a render that was halfway done.
- Clips made before this change keep their old length until they are rendered again.

## Next action

Run one real local clip with **Shortest clip** set to 15 or 30 seconds and confirm the output file plays with audio and captions.
