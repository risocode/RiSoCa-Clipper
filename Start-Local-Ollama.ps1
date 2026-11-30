$ErrorActionPreference = 'Stop'
$ProjectRoot = $PSScriptRoot
$ModelStore = Join-Path $ProjectRoot 'AI\Models\Ollama'
$HealthUrl = 'http://127.0.0.1:11434/api/tags'
$PidFile = Join-Path $ProjectRoot 'AI\Temp\clipper-ollama-local.pid'

if (-not (Test-Path -LiteralPath (Join-Path $ModelStore 'manifests') -PathType Container)) {
    throw "The model folder is missing: $ModelStore. No model was downloaded or moved."
}

function Get-OllamaExecutable {
    $candidates = @()
    if ($env:OLLAMA_EXE) { $candidates += $env:OLLAMA_EXE }
    $fromPath = Get-Command ollama -ErrorAction SilentlyContinue
    if ($fromPath) { $candidates += $fromPath.Source }
    $driveRoot = [System.IO.Path]::GetPathRoot($ProjectRoot)
    if ($driveRoot) { $candidates += (Join-Path $driveRoot 'Ollama\ollama.exe') }
    if ($env:LOCALAPPDATA) { $candidates += (Join-Path $env:LOCALAPPDATA 'Programs\Ollama\ollama.exe') }
    if ($env:ProgramFiles) { $candidates += (Join-Path $env:ProgramFiles 'Ollama\ollama.exe') }
    foreach ($candidate in $candidates) {
        if ($candidate -and (Test-Path -LiteralPath $candidate -PathType Leaf)) {
            return (Resolve-Path -LiteralPath $candidate).Path
        }
    }
    throw 'Ollama was not found. Install it on this PC, then run the launcher again.'
}

function Get-OllamaModelNames {
    try {
        $inventory = Invoke-RestMethod -Uri $HealthUrl -TimeoutSec 3
    } catch {
        return $null
    }
    return @($inventory.models | ForEach-Object { if ($_.name) { [string]$_.name } else { [string]$_.model } } | Where-Object { $_ })
}

$already = Get-OllamaModelNames
if ($null -ne $already) {
    if ($already.Count -eq 0) {
        throw 'Ollama is already running at http://127.0.0.1:11434, but it has no models. The launcher did not replace it or download models.'
    }
    Write-Host "Ollama is already running at http://127.0.0.1:11434."
    Write-Host "Models: $($already -join ', ')"
    return
}

$listener = Get-NetTCPConnection -LocalPort 11434 -State Listen -ErrorAction SilentlyContinue
if ($listener) {
    throw 'Port 11434 is already in use, but Ollama did not answer. The launcher did not stop that program.'
}

$exe = Get-OllamaExecutable
$logRoot = Join-Path $ProjectRoot 'AI\Logs'
New-Item -ItemType Directory -Path $logRoot -Force | Out-Null
New-Item -ItemType Directory -Path (Split-Path -Parent $PidFile) -Force | Out-Null
$stamp = Get-Date -Format 'yyyyMMdd-HHmmss'
$stdoutLog = Join-Path $logRoot "ollama-local-$stamp.stdout.log"
$stderrLog = Join-Path $logRoot "ollama-local-$stamp.stderr.log"
$previousModels = $env:OLLAMA_MODELS
$previousHost = $env:OLLAMA_HOST
try {
    $env:OLLAMA_MODELS = $ModelStore
    $env:OLLAMA_HOST = '127.0.0.1:11434'
    $process = Start-Process -FilePath $exe -ArgumentList 'serve' -WorkingDirectory $ProjectRoot -WindowStyle Hidden -PassThru -RedirectStandardOutput $stdoutLog -RedirectStandardError $stderrLog
} finally {
    $env:OLLAMA_MODELS = $previousModels
    $env:OLLAMA_HOST = $previousHost
}

$names = $null
for ($attempt = 0; $attempt -lt 40; $attempt++) {
    Start-Sleep -Milliseconds 500
    $names = Get-OllamaModelNames
    if ($null -ne $names) { break }
}
if ($null -eq $names) {
    throw "Ollama did not answer at http://127.0.0.1:11434. Check AI\Logs\ollama-local-$stamp.stderr.log."
}
Set-Content -LiteralPath $PidFile -Value $process.Id -Encoding ASCII
Write-Host 'Ollama is ready at http://127.0.0.1:11434.'
Write-Host "Model folder: $ModelStore"
Write-Host "Models: $($names -join ', ')"
