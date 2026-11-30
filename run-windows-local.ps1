# Run the dashboard on this PC against local Ollama at 127.0.0.1:11434.
# RunPod and the laptop stay unavailable. This does not change the RunPod server.
$ErrorActionPreference = "Stop"
Set-Location -LiteralPath $PSScriptRoot
$env:CLIPPER_LOCAL_STANDALONE = "1"
& (Join-Path $PSScriptRoot ".venv\Scripts\python.exe") -m shorts_generator.dashboard
exit $LASTEXITCODE
