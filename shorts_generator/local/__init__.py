"""Local-mode backends — no MuAPI calls, runs on your machine.

Used when the pipeline is invoked with mode="local". Requires the optional
dependencies in requirements-local.txt (yt-dlp, faster-whisper, openai,
google-genai, and opencv) plus either a local Ollama server or a configured
OpenAI/Gemini API key for highlight ranking.
"""
