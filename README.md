# AI YouTube Shorts Generator

[![Powered by MuAPI](https://img.shields.io/badge/Powered%20by-MuAPI-6366f1?style=flat-square&logo=data:image/svg+xml;base64,PHN2ZyB4bWxucz0iaHR0cDovL3d3dy53My5vcmcvMjAwMC9zdmciIHZpZXdCb3g9IjAgMCAyNCAyNCI+PHBhdGggZmlsbD0id2hpdGUiIGQ9Ik0xMiAyQzYuNDggMiAyIDYuNDggMiAxMnM0LjQ4IDEwIDEwIDEwIDEwLTQuNDggMTAtMTBTMTcuNTIgMiAxMiAyem0tMSAxNHYtNGgtMnYtMmg0djZoLTJ6bTAtOFY2aDJ2MmgtMnoiLz48L3N2Zz4=)](https://muapi.ai?utm_source=github&utm_medium=badge&utm_campaign=ai-youtube-shorts-generator)


**The open-source alternative to Opus Clip, Vidyo.ai, Klap, SubMagic, 2short.ai, and other AI clipping tools.** Drop in any long-form YouTube video and get back ranked, viral-ready 9:16 shorts â€” for free, with no per-clip credits, no watermarks, and full control over the highlight algorithm.

Built for creators, agencies, and developers who don't want to pay $20â€“$300/month or be capped on minutes processed. Uses GPT-class LLM highlight detection and Whisper transcription to extract the most viral-worthy moments and auto-crop them vertically for TikTok, Reels, and Shorts.

<p align="center"><a href="https://www.youtube.com/watch?v=4Pt0RAlfvBg"><img src="https://i.ytimg.com/vi/4Pt0RAlfvBg/maxresdefault.jpg" width="720"></a></p>
<p align="center"><a href="https://www.youtube.com/watch?v=4Pt0RAlfvBg"><b>â–¶  Watch: Best AI for hacking </b></a></p>

> **Building your own Opus Clipâ€“style SaaS?** Skip the infra and ship on the same APIs that power this repo:
> - [AI Clipping API](https://muapi.ai/playground/ai-clipping?utm_source=github&utm_medium=readme&utm_campaign=ai-youtube-shorts-generator) â€” end-to-end clip selection + render
> - [Auto-Crop API](https://muapi.ai/playground/autocrop?utm_source=github&utm_medium=readme&utm_campaign=ai-youtube-shorts-generator) â€” vertical reframing only

![longshorts](https://github.com/user-attachments/assets/3f5d1abf-bf3b-475f-8abf-5e253003453a)

<p align="center">
  <a href="https://github.com/Anil-matcha/awesome-generative-ai-apps">
    <img src="https://img.shields.io/badge/Part%20of-Awesome%20Generative%20AI%20Apps-FFD700?style=for-the-badge&logo=github&logoColor=black" alt="Awesome Generative AI Apps">
  </a>
</p>

> ðŸŽ¨ **[Explore 50+ more open-source AI apps â†’](https://github.com/Anil-matcha/awesome-generative-ai-apps)**

## Why Use This Instead of Opus Clip / Vidyo.ai / Klap?

| | This repo | Opus Clip / Vidyo.ai / Klap / SubMagic |
|---|---|---|
| **Price** | Free + open source (pay only for API usage) | $20â€“$300/month subscriptions |
| **Per-clip credits** | None â€” process unlimited videos | Monthly minute caps, overage fees |
| **Watermarks** | Never | On free tiers |
| **Highlight algorithm** | Fully editable virality framework | Black box |
| **Output format** | Any aspect ratio, any resolution | Locked presets |
| **Batch processing** | `xargs` an entire URL list | Manual upload one-by-one |
| **JSON / API output** | Built-in (`--output-json`) | Limited or paid tier only |
| **Self-hostable** | Yes â€” runs on your machine or server | SaaS only, your videos sit on their servers |
| **White-label / embeddable** | Yes â€” MIT licensed, import as Python lib | No |

## Features

- **ðŸŽ¬ YouTube In, Vertical Out**: Hand it any YouTube URL â€” get back N viral-ready 9:16 mp4s
- **ðŸ”€ Two Modes â€” API or Local**: Default `--mode api` uses MuAPI; `--mode local` uses `yt-dlp`, `faster-whisper`, FFmpeg, and OpenCV, with Ollama, OpenAI, or Gemini for highlight ranking
- **ðŸ¤– Virality-Aware Highlight Selection**: Clips ranked on hooks, emotional peaks, opinion bombs, revelation moments, conflict, quotable lines, story peaks, and practical value â€” not just generic "interesting"
- **ðŸ“ˆ Score + Hook + Reason for Every Clip**: Each highlight comes with a viral score, an opening hook line, and a one-sentence explanation of why it works
- **ðŸŽ¤ Whisper Transcription, Your Choice**: Cloud (`/openai-whisper` via MuAPI) or local (`faster-whisper`, CPU or CUDA) â€” same downstream output shape
- **ðŸ§© Long-Video Aware**: Videos over 30 minutes are auto-chunked with overlap so nothing gets missed
- **â™»ï¸ Smart Dedupe**: Overlapping highlights are collapsed by score so you never get two near-duplicate clips
- **ðŸŽ¯ Smart Vertical Crop**: API mode uses MuAPI's auto-crop; local mode runs OpenCV face tracking with motion smoothing
- **ðŸ“± Any Aspect Ratio**: 9:16 for TikTok/Reels/Shorts, 1:1 for square, anything else by flag
- **ðŸ§° CLI + Python Library**: Use it from the shell or import `generate_shorts(...)` into your own pipeline
- **ðŸ“¦ JSON Output**: `--output-json` dumps the full result (transcript + every candidate highlight + final clip URLs/paths) for downstream automation

## One-button start on any computer

Clone the repository, then use two files on Windows:

- `SETUP-RISOCA-CLIPPER.bat` is the first-time button. It checks the computer and installs whatever is missing (Python, FFmpeg, Ollama, the Python packages). It reads the RAM and GPU memory, then downloads the largest Ollama model that fits (for example `qwen3:32b-q8_0` on a 48 GB GPU, `qwen2.5:3b` on a small PC). It creates `.env` with defaults for that computer, only if `.env` does not exist yet, and creates a `Youtube-Clip` folder outside the project for finished clips (`D:\Youtube-Clip` when the project is on `D:`). Then it starts Ollama and the dashboard.
- `START-RISOCA-CLIPPER.bat` is the everyday button. It only starts Ollama and the dashboard. It does not install tools or download a model.

On Linux or macOS, `bash start.sh` does the first-time setup. The first setup run downloads several gigabytes; later starts only open the app.

Gemini, OpenAI, and Grok stay available. Paste a key into `.env` to turn one on. The RunPod server keeps using the scripts in `runpod/`.

## Windows Dashboard (Recommended for RiSoCa Cliper)

1. For a Windows dashboard, copy `.env.example` to `.env` and configure the provider. For the RunPod server, use the dedicated setup below. On first Windows use, `Start-Dashboard.ps1` creates a separate Python environment, installs packages, and opens http://127.0.0.1:8765.
2. Paste a public YouTube link, choose 3â€“15 clips, video shape, source quality, AI provider/model, analysis depth, crop position, and captions, then choose **Create clips**.
3. Follow the real download, transcription, video reconnaissance, highlight research, and rendering updates. The analysis panel reports scene and candidate counts. Play clips in the page, inspect researched alternatives, or open the job's output folder.
4. Open **Jobs** to browse finished work, view its clips, reopen its output folder, or clip the same video again. **New clipping** starts a fresh job for another link.
5. To stop the background dashboard, run `.\Stop-Dashboard.ps1`. Stopping the dashboard does not stop unrelated Python, FFmpeg, or Ollama processes. A running job can be stopped from **Stop job** in the page.

The Windows dashboard binds to 127.0.0.1:8765. If Windows runs the pipeline while Ollama runs on RunPod, forward the pod Ollama port to local port 11435 over SSH. For the full pipeline on RunPod, follow the server setup below; keep model weights and generated files on the server volume.

New dashboard jobs are saved under Output\Clips inside the SSD project folder. Existing clip folders are not moved or overwritten; if a title folder already exists, a number is added. Job history and caches stay under AI\History and AI\Cache on the SSD.

New dashboard clips are at least **60 seconds** long, with no maximum by default. The AI keeps the complete natural event when it runs longer than a minute. A shorter moment is extended only with surrounding context and is marked for review; source videos under one minute cannot meet the minimum. Timing edits may be any length of 1:00 or longer, up to the source video end. Set `MAX_CLIP_DURATION` in `.env` only if you want an upper limit. Previously created clips remain unchanged and appear in history when their saved upload package is available.

After clips finish, each preview includes the highlight category, score, explanation, and evidence summary. Edit its start/end time and render a new version that replaces the previous file; accept or reject clips, and render researched alternatives for review. Upload suggestions include an editable title, hashtags, and description. Save your choices with **Save upload details**. **YT Connect** signs in a YouTube channel. **YT Scheduler** sends private videos with a publish time. **YT Uploads** lists clips that already have a YouTube video id. See [docs/YOUTUBE.md](docs/YOUTUBE.md).

### Project layout

The dashboard stays one local Python process, `python -m shorts_generator.dashboard`.

- `shorts_generator/dashboard.py` starts the server and keeps job, settings, and AI routes.
- `shorts_generator/dashboard_http.py` checks that requests come from this computer and sends responses.
- `shorts_generator/dashboard_jobs.py` runs a clip job and reads saved history.
- `shorts_generator/dashboard_render.py` rerenders one clip and refreshes titles.
- `shorts_generator/dashboard_youtube.py` serves the queue, schedule, and account routes.
- `shorts_generator/youtube_oauth.py` keeps each account's sign-in.
- `shorts_generator/youtube_publish.py` uploads one private video and reads processing status.
- `shorts_generator/youtube_schedule.py` spaces the lineup one hour apart.
- `shorts_generator/web/dashboard.html` is the page. `dashboard.css` and `web/js/` are the style and page scripts.
- Highlight selection, the pipeline, and clip rendering stay in `highlights.py`, `pipeline.py`, and `local/clipper.py`.

Settings, history, and YouTube tokens stay in JSON files under `AI/`. There is no separate database.

### Why the old sample looked soft

The cached sample input was **854Ã—480, AV1, 30 fps, about 0.82 Mbps**. A 9:16 crop from that landscape frame contains only **270Ã—480 source pixels**. The old output was **720Ã—1280, H.264, 30 fps, about 3.70 Mbps**, so it enlarged the crop by 2.67Ã— in each direction. The higher output bitrate could not restore detail missing from the crop.

This sample is available from YouTube at up to 1920x1080, 60 fps. The local dashboard now lets you select a maximum source quality up to 4K (2160p), preserves the source frame rate, crops and encodes each clip in one FFmpeg pass at CRF 18, and does not enlarge the crop. From a 1920x1080 landscape source, a 9:16 clip is therefore about **608x1080**; from a 3840x2160 landscape source, it is about **1215x2160**. The clip card shows the actual output dimensions. If YouTube has no 4K version, the best available source below the selected limit is used, so the result may stay at 1080p or lower. 480p, 720p, 1080p, and 1440p remain selectable for smaller downloads.

The old crop was a steady center crop when no face was detected, which is common for gameplay and slides. The dashboard exposes left, center, and right crop positions. It also offers **Full frame · blurred background** to keep the complete landscape image sharp in the center and fill unused portrait space with a dim, blurred version of the same footage. Captions use word-level Whisper timestamps and burn in with a moving spoken-word highlight; choose yellow or red. Source downloads, transcripts, detailed visual/audio sampling, scene analysis, sampled frame previews, and verified highlight candidates are kept in the project cache for reuse. Cache retention defaults to **keep until cleared**; `LOCAL_CACHE_RETENTION_DAYS` can be set to a positive number to enable expiry for RiSoCa-owned cache folders. Final videos and upload metadata stay in their job folders.

To make more clips from a previously processed video, submit the same URL. Cached research stays on the SSD; completed clips are kept in Output\Clips.

If Gemini or OpenAI temporarily returns a quota, rate-limit, timeout, or service-unavailable error, the running job can continue highlight analysis with the selected Ollama text model when the configured Ollama endpoint is available. A failed cloud job also offers **Continue with Ollama**; this creates a new job with the same video and clip settings, and uses saved source/transcript/video scan and highlight checkpoints. No paid cloud provider is selected automatically.

Caption lines wrap to a readable width and use a smaller outlined font on portrait clips so a long sentence does not cover most of the picture. Local analysis samples the complete source for scene, visual-change, and loud-audio events, then uses optional Ollama vision descriptions and transcript-anchored Qwen reasoning to discover, verify, score, and diversify candidates. OpenCV motion and loudness measurements are clues only; they do not prove a specific event happened. The app does not invent extra moments to fill the requested count.

## Quick Start (No Setup)

Don't want to self-host? The [AI Clipping API](https://muapi.ai/playground/ai-clipping?utm_source=github&utm_medium=readme&utm_campaign=ai-youtube-shorts-generator) gives you the same Opus Clipâ€“style pipeline as a single HTTP call â€” no Python, no dependencies, pay-per-clip instead of monthly subscriptions.

---

## Installation (Self-Hosted)

### Prerequisites

- Python 3.10+
- For **API mode (default)**: a MuAPI key â€” powers download, transcription, highlight ranking, and clipping in a single dependency
- For **Local mode** (`--mode local`): FFmpeg on PATH and an Ollama endpoint reachable at `OLLAMA_BASE_URL`, or an OpenAI/Gemini API key. For RunPod, use an SSH tunnel; do not download models to this PC.

### Steps

1. **Clone the repository:**
   ```bash
   git clone https://github.com/risocode/RiSoCa-Clipper.git
   cd RiSoCa-Clipper
   ```

2. **Create and activate a virtual environment:**
   ```bash
   python3.10 -m venv venv
   source venv/bin/activate
   ```

3. **Install Python dependencies:**
   ```bash
   pip install -r requirements.txt
   # Only if you plan to use --mode local:
   pip install -r requirements-local.txt
   ```

4. **Set up environment variables:**

   Copy the template and edit `.env` with your provider keys and service settings. Keep `.env` private; it is ignored by Git.
   ```bash
   cp .env.example .env
   ```

## Usage

### RunPod GPU server (no Cloudflare)

The RunPod deployment runs downloading, transcription, Ollama, and FFmpeg on the GPU pod. Keep Git code and Python packages on `/opt/RiSoCa-Clipper` (native Linux filesystem); use `/workspace` only for persistent model files, caches, settings, logs, and rendered clips. The dashboard binds to `127.0.0.1` and must be reached through SSH port forwarding.

From the RunPod shell, after the repository exists at `/opt/RiSoCa-Clipper`:

```bash
cd /opt/RiSoCa-Clipper
git pull --ff-only origin main
./runpod/setup.sh
./runpod/start-ollama.sh
./runpod/start-dashboard.sh
```

Setup installs FFmpeg, Python dependencies, and Ollama if its server binary is missing. It creates `.env.runpod` from `.env.runpod.example` only if needed. It does not edit `.env`, delete existing `/workspace` contents, install a model, or use Cloudflare. Ollama uses `/workspace/risoca-ai/models`; project cache and settings, source downloads, logs, and clips use other folders under `/workspace/risoca-ai`. If the selected model is not available in that existing model store, the script stops without downloading anything.

To open the dashboard on your PC, use the pod's **SSH over exposed TCP** IP/port from RunPod and keep this PowerShell connection open, then visit `http://127.0.0.1:8765`:

```powershell
ssh -N -L 8765:127.0.0.1:8765 -p <POD_SSH_PORT> -i "$env:USERPROFILE\.ssh\runpod_risoca_pc" root@<POD_PUBLIC_IP>
```

Stop only the dashboard process with `./runpod/stop-dashboard.sh`. That does not stop RunPod billing; stop the pod in the RunPod Console when you are finished. Do not expose port 8765 publicly.

### Windows dashboard using RunPod Ollama

This option runs downloading, transcription, and FFmpeg locally on Windows while sending model requests to Ollama on RunPod. From PowerShell, use the pod's current exposed TCP IP and port:

```powershell
ssh -N -L 11435:127.0.0.1:11434 -p <POD_SSH_PORT> -i "$env:USERPROFILE\.ssh\runpod_risoca_pc" root@<POD_PUBLIC_IP>
```

Keep that connection open and set `OLLAMA_BASE_URL=http://127.0.0.1:11435` for the Windows dashboard. No Cloudflare Tunnel or Access token is needed. Cloudflare R2 is a separate optional integration and remains disabled unless explicitly configured.

The full RunPod dashboard and Windows dashboard are two separate ways to run the pipeline; this repository does not currently provide a separate worker API service. The server scripts above run the existing complete pipeline directly on the pod.

### Single video (API mode â€” default)

```bash
python main.py "https://www.youtube.com/watch?v=VIDEO_ID"
```

Run the complete local pipeline on a YouTube URL:

```powershell
.\.venv-$env:COMPUTERNAME\Scripts\python.exe .\main.py "https://www.youtube.com/watch?v=VIDEO_ID" --mode local --num-clips 3 --aspect-ratio 9:16 --format 480
```

Dashboard clips are saved under `D:\Youtube Clips` by default. Change the output folder in the dashboard's Settings page; the absolute destination is saved for future sessions. Existing clips are never moved or overwritten.

### Single video (Local mode)

```bash
python main.py "https://www.youtube.com/watch?v=VIDEO_ID" --mode local
```

Local dashboard mode writes rendered shorts to `D:\Youtube Clips\<AI clip title>\` by default (change it in Settings or override `CLIP_OUTPUT_DIR`).

### Security notes

- Replace the example API key values in `.env.example` before running a mode that uses them. The app rejects empty, placeholder, and short keys before it starts downloading or processing a video; OpenAI and Gemini keys are also checked for their provider prefix.
- Remote video URLs must use HTTPS and an exact YouTube or `youtu.be` hostname. Local mode also accepts a local path or `file://` URL for trusted, single-user use.
- If you expose this library through a web service, validate user input at the service boundary: accept only approved YouTube URLs and do not pass user-supplied paths or `file://` URLs to local mode. The library intentionally supports local files for CLI use.
- `MUAPI_BASE_URL` must use HTTPS and the host `api.muapi.ai`. Other hosts are rejected because requests include the configured `MUAPI_API_KEY`.

### With options

```bash
python main.py "https://www.youtube.com/watch?v=VIDEO_ID" \
    --mode api \
    --num-clips 5 \
    --aspect-ratio 9:16 \
    --output-json result.json
```

### Local file or path

In `--mode local`, you can pass a `file://` URL or a direct filesystem path and skip YouTube entirely:

```bash
python main.py "/Users/you/Videos/input.mp4" --mode local
python main.py "file:///Users/you/Videos/input.mp4" --mode local
```

The Python API works the same way:

```python
from shorts_generator import generate_shorts

result = generate_shorts(
    "/Users/you/Videos/input.mp4",
    num_clips=5,
    aspect_ratio="9:16",
    mode="local",
)
for short in result["shorts"]:
    print(short["score"], short["title"], short["clip_url"])
```

Local transcription is cached as an `.srt` file in `LOCAL_OUTPUT_DIR` using the
video's base name. If the cache already exists and is newer than the source
file, the app reuses it instead of running Whisper again.

Run the project checks from the repository root with:

    .\.venv-$env:COMPUTERNAME\Scripts\python.exe -m unittest discover -s tests -v

Local downloads are also cached in `LOCAL_OUTPUT_DIR` as
`source_<youtube_id>.mp4` when the input is a YouTube URL. If that file already
exists, the app skips `yt-dlp` and reuses the cached video.

### Batch processing

Create a `urls.txt` file with one URL per line, then:

```bash
xargs -a urls.txt -I{} python main.py "{}"
```

### CLI flags

| Flag | Default | Notes |
|------|---------|-------|
| `--mode` | `api` | `api` (MuAPI, fast, no setup) or `local` (remote URL, `file://`, or local path + faster-whisper + LLM provider + ffmpeg) |
| `--num-clips` | `3` | How many shorts to render |
| `--aspect-ratio` | `9:16` | Any ratio; `9:16` for TikTok/Reels, `1:1` for square |
| `--format` | `1080` | Maximum source download resolution: `360` / `480` / `720` / `1080` / `1440` / `2160` (up to 4K) |
| `--language` | auto | Force Whisper language code (e.g. `en`) |
| `--output-json` | â€” | Dump the full result (transcript + all candidates) to a file |

### API mode vs Local mode

| Step | API mode (`--mode api`) | Local mode (`--mode local`) |
|---|---|---|
| Download | MuAPI `/youtube-download` | `yt-dlp` for remote URLs, direct file path for local inputs |
| Transcription | MuAPI `/openai-whisper` | `faster-whisper` (CPU or CUDA) |
| Highlight LLM | MuAPI `gpt-5-mini` | Dashboard selects Ollama, Gemini, or OpenAI per job; CLI uses `LLM_PROVIDER` and its configured model |
| Vertical crop | MuAPI `/autocrop` | `ffmpeg` + OpenCV face tracking |
| Output | hosted URLs | local mp4 paths |
| Required keys | `MUAPI_API_KEY` | No API key for Ollama; OpenAI/Gemini need their own key (+ `ffmpeg` on PATH) |

## How It Works

1. **Download**: Fetches the source video from YouTube
2. **Transcribe**: MuAPI `/openai-whisper` produces a timestamped transcript (verbose_json segments)
3. **Detect content type**: An LLM classifies the video (podcast, interview, tutorial, vlog, etc.) and density, so the prompt can be tuned per content style
4. **Long-video chunking**: Videos > 30 min are split into 20-min overlapping chunks
5. **Highlight ranking**: An LLM scans the transcript through a virality framework â€” hook moments, emotional peaks, opinion bombs, revelations, conflict, quotables, story peaks, practical value â€” and emits ranked candidates with scores 0â€“100
6. **Dedupe**: Overlapping candidates are collapsed by score (>50% overlap â†’ keep the higher score)
7. **Top-N selection**: The top `--num-clips` candidates are selected
8. **Auto-crop**: Each highlight is rendered as a vertical short at the requested aspect ratio

**Output**: a list of mp4 URLs plus, for each clip, its title, viral score, hook sentence, and a one-line reason explaining why it should perform.

## Output

Console output looks like:

```
========================================================================
Highlights:    7 candidates â†’ kept top 3
========================================================================

#1  score=92  124.3s â†’ 187.6s
     title:  The one mistake that cost me $50K
     hook:   "Nobody talks about this, but it killed my first startup..."
     clip:   https://.../short_1.mp4

#2  score=88  ...
```

`--output-json result.json` produces:

```json
{
  "source_video_url": "...",
  "transcript": { "duration": 1873.4, "segments": [...] },
  "highlights": [ {...}, {...}, ... ],
  "shorts": [
    {
      "title": "...",
      "start_time": 124.3,
      "end_time": 187.6,
      "score": 92,
      "hook_sentence": "...",
      "virality_reason": "...",
      "clip_url": "https://.../short_1.mp4"
    }
  ]
}
```

## Configuration

### Highlight selection criteria
Edit `shorts_generator/highlights.py`:
- **Virality framework**: `VIRALITY_CRITERIA` â€” the ranked list of signals the LLM optimizes for
- **System prompt**: `HIGHLIGHT_SYSTEM_PROMPT` â€” duration sweet spot, hook rules, JSON schema
- **Chunk size**: `CHUNK_SIZE_SECONDS` (default 1200) â€” chunk length for long videos
- **Long-video threshold**: `LONG_VIDEO_THRESHOLD` (default 1800) â€” videos longer than this are chunked
- **Chunk overlap**: `CHUNK_OVERLAP_SECONDS` (default 60) â€” overlap between chunks so cross-boundary clips aren't missed

### Polling / timeout
Edit `shorts_generator/config.py` (or set env vars):
- `MUAPI_POLL_INTERVAL` (default 5s) â€” seconds between job-status polls
- `MUAPI_POLL_TIMEOUT` (default 1800s) â€” give up after this long

### Whisper transcription
Audio is transcribed by MuAPI's `/openai-whisper` endpoint (server-side `whisper-1`). Pass `--language <code>` to lock the recognition to a specific language; otherwise it auto-detects.

## Project Structure

```
AI-Youtube-Shorts-Generator/
â”œâ”€â”€ main.py                       CLI entry point
â”œâ”€â”€ requirements.txt              core deps (api mode)
â”œâ”€â”€ requirements-local.txt        optional deps for --mode local
â”œâ”€â”€ .env.example
â””â”€â”€ shorts_generator/
    â”œâ”€â”€ config.py                 env / settings (MuAPI + local LLM + Whisper)
    â”œâ”€â”€ muapi.py                  generic submit + poll wrapper
    â”œâ”€â”€ downloader.py             API mode: YouTube download via MuAPI
    â”œâ”€â”€ transcriber.py            API mode: MuAPI /openai-whisper client
    â”œâ”€â”€ highlights.py             shared LLM virality ranking (pluggable backend)
    â”œâ”€â”€ clipper.py                API mode: MuAPI /autocrop
    â”œâ”€â”€ pipeline.py               mode dispatcher (api â†” local)
    â””â”€â”€ local/                    --mode local backends (offline)
        â”œâ”€â”€ downloader.py         yt-dlp download
        â”œâ”€â”€ transcriber.py        faster-whisper transcription
        â”œâ”€â”€ llm.py                OpenAI or Gemini client selector
        â””â”€â”€ clipper.py            ffmpeg cut + OpenCV vertical crop
```

## Troubleshooting

### Whisper produced no segments
The video may have no detectable speech, or it may be in a language Whisper struggles with. Try passing `--language en` (or the correct ISO-639-1 code) to skip auto-detection.

### Looking for better results?
The [AI Clipping API](https://muapi.ai/playground/ai-clipping?utm_source=github&utm_medium=readme&utm_campaign=ai-youtube-shorts-generator) uses an improved algorithm that produces higher-quality clips with better highlight detection.

## Contributing

Contributions are welcome! Please fork the repository and submit a pull request.

## License

This project is licensed under the MIT License.

## Related Projects

- [awesome-vibecoded-saas](https://github.com/Anil-matcha/awesome-vibecoded-saas) â€” broader catalog of open-source SaaS alternatives featuring this Shorts workflow.
- [Muapi open-source alternatives](https://muapi.ai/open-source/alternative) â€” compare the Shorts workflow with the paid creator tools it targets.
- [AI Influencer Generator](https://github.com/SamurAIGPT/AI-Influencer-Generator)
- [Text to Video AI](https://github.com/SamurAIGPT/Text-To-Video-AI)
- [Faceless Video Generator](https://github.com/SamurAIGPT/Faceless-Video-Generator)
- [AI B-roll Generator](https://github.com/Anil-matcha/AI-B-roll)
- [No-code YouTube Shorts Generator](https://www.vadoo.tv/clip-youtube-video)
- [ai-creator-academy](https://github.com/Anil-matcha/ai-creator-academy) â€” free curriculum teaching creators how to monetize AI-generated shorts and video content
