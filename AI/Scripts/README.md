# RiSoCa Clipper setup for an external SSD

Use the same project folder on the SSD on both computers. In PowerShell, change to that folder and run:

    .\Start-Dashboard.ps1

The first run on each computer creates a separate .venv-<computer name> Python environment and installs dependencies. The project runs its own Ollama service at http://127.0.0.1:11435, separate from the Ollama tray app on port 11434, and points it directly at the shared SSD model folder. The dashboard opens at http://127.0.0.1:8765.

The existing qwen2.5:3b, qwen2.5:7b, and qwen3-vl:8b files stay on the SSD. Do not run RiSoCa Clipper from both computers at the same time. Install Python 3.12 and Ollama on the other computer before its first launch. The old .venv is left untouched; each new computer uses its own environment.

If Ollama's GPU runner crashes on a computer, that computer can use a local override at .venv-<computer name>\ollama-runtime.json with this content:

    {"force_cpu": true}

This setting is per computer. The laptop currently uses CPU inference because its GTX 1050 runner crashed; CPU processing is slower. The other computer keeps its own automatic GPU setting.

To stop the dashboard use .\Stop-Dashboard.ps1. To stop the project-launched Ollama process use .\AI\Scripts\stop-server.ps1. The existing Ollama app on port 11434 is left running.

Existing files and outputs are kept. New clip jobs default to Output\Clips on the SSD. The dashboard and Clipper's Ollama service stay bound to loopback ports 8765 and 11435. After the Ollama fix, submit the failed source URL as a new clip job; existing source and transcript caches are retained.