$ErrorActionPreference = 'Stop'
$projectRoot = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
$exeCandidates = @()
if ($env:OLLAMA_EXE) { $exeCandidates += $env:OLLAMA_EXE }
$fromPath = Get-Command ollama -ErrorAction SilentlyContinue
if ($fromPath) { $exeCandidates += $fromPath.Source }
if ($env:LOCALAPPDATA) { $exeCandidates += (Join-Path $env:LOCALAPPDATA 'Programs\Ollama\ollama.exe') }
if ($env:ProgramFiles) { $exeCandidates += (Join-Path $env:ProgramFiles 'Ollama\ollama.exe') }
$projectDriveRoot = [System.IO.Path]::GetPathRoot($projectRoot)
if ($projectDriveRoot) { $exeCandidates += (Join-Path $projectDriveRoot 'Ollama\ollama.exe') }
$exeCandidates += (Join-Path $projectRoot 'Ollama\ollama.exe')
$exe = $null
foreach ($candidate in $exeCandidates) {
    if ($candidate -and (Test-Path -LiteralPath $candidate -PathType Leaf)) {
        $exe = (Resolve-Path -LiteralPath $candidate).Path
        break
    }
}
if (-not $exe) {
    throw 'Ollama was not found. Install Ollama on this computer, then run this launcher again.'
}

$modelStore = Join-Path $projectRoot 'AI\Models\Ollama'
$manifestDir = Join-Path $modelStore 'manifests'
if (-not (Test-Path -LiteralPath $manifestDir -PathType Container)) {
    throw "The SSD model store is missing: $modelStore. Existing model files were left untouched."
}
$serverUri = [uri]'http://127.0.0.1:11435'
$healthUrl = 'http://127.0.0.1:11435/api/tags'
$pidFile = Join-Path $projectRoot 'AI\Temp\clipper-ollama.pid'
$settingsPath = Join-Path $projectRoot 'AI\Config\ai-settings.json'
$required = @()
if (Test-Path -LiteralPath $settingsPath -PathType Leaf) {
    $settings = Get-Content -LiteralPath $settingsPath -Raw | ConvertFrom-Json
    foreach ($name in @($settings.selected_text_model, $settings.selected_vision_model)) {
        if (-not [string]::IsNullOrWhiteSpace([string]$name)) { $required += [string]$name }
    }
}
if ($required.Count -eq 0) { $required = @('qwen2.5:3b') }
New-Item -ItemType Directory -Path (Split-Path -Parent $pidFile) -Force | Out-Null
function Get-ListeningProcessIds([int]$Port) {
    $ids = @(Get-NetTCPConnection -State Listen -LocalPort $Port -ErrorAction SilentlyContinue | Select-Object -ExpandProperty OwningProcess -Unique)
    if ($ids.Count -eq 0) {
        $ids = @(netstat -ano -p tcp | ForEach-Object { if ($_ -match "^\s*TCP\s+\S+:$Port\s+\S+\s+LISTENING\s+(\d+)\s*$") { [int]$Matches[1] } } | Select-Object -Unique)
    }
    return $ids
}
$owners = @(Get-ListeningProcessIds $serverUri.Port)
if ($owners.Count -gt 0) {
    $ownedByLauncher = $false
    if (Test-Path -LiteralPath $pidFile -PathType Leaf) {
        $savedPid = 0
        [void][int]::TryParse((Get-Content -LiteralPath $pidFile -Raw).Trim(), [ref]$savedPid)
        $ownedByLauncher = $savedPid -gt 0 -and $owners.Count -eq 1 -and $owners[0] -eq $savedPid
    }
    if (-not $ownedByLauncher) {
        try {
            $existing = Invoke-RestMethod -Uri $healthUrl -TimeoutSec 3
            $existingNames = @($existing.models | ForEach-Object { if ($_.name) { [string]$_.name } else { [string]$_.model } })
        } catch {
            $existingNames = @()
        }
        $missingExisting = @($required | Where-Object { $_ -notin $existingNames })
        if ($missingExisting.Count -eq 0) {
            Write-Host "Using the existing Ollama server at $($serverUri.AbsoluteUri); the selected Clipper models are available."
            return
        }
        throw "Port 11435 is occupied, but its Ollama model list is missing: $($missingExisting -join ', '). Close that server or choose another local port. The SSD models were not changed."
    }
    try {
        $existing = Invoke-RestMethod -Uri $healthUrl -TimeoutSec 3
        Write-Host "Clipper Ollama is already running at $($serverUri.AbsoluteUri) ($(@($existing.models).Count) models)."
        return
    } catch {
        throw 'The Ollama process started by this project is not responding. Inspect it before retrying.'
    }
}

$oldModels = $env:OLLAMA_MODELS
$oldHost = $env:OLLAMA_HOST
$oldCudaDevices = $env:CUDA_VISIBLE_DEVICES
$oldVulkan = $env:OLLAMA_VULKAN
$oldMaxModels = $env:OLLAMA_MAX_LOADED_MODELS
$oldParallel = $env:OLLAMA_NUM_PARALLEL
$machineTag = ($env:COMPUTERNAME -replace '[^A-Za-z0-9_-]', '_')
if ([string]::IsNullOrWhiteSpace($machineTag)) { $machineTag = 'Windows' }
$runtimeSettingsPath = Join-Path $projectRoot ".venv-$machineTag\ollama-runtime.json"
$forceCpu = $false
if (Test-Path -LiteralPath $runtimeSettingsPath -PathType Leaf) {
    $runtimeSettings = Get-Content -LiteralPath $runtimeSettingsPath -Raw | ConvertFrom-Json
    $forceCpu = [bool]$runtimeSettings.force_cpu
}
$logRoot = Join-Path $projectRoot 'AI\Logs'
New-Item -ItemType Directory -Path $logRoot -Force | Out-Null
$logStamp = Get-Date -Format 'yyyyMMdd-HHmmss'
$stdoutLog = Join-Path $logRoot "ollama-$machineTag-$logStamp.stdout.log"
$stderrLog = Join-Path $logRoot "ollama-$machineTag-$logStamp.stderr.log"
try {
    $env:OLLAMA_MODELS = $modelStore
    $env:OLLAMA_HOST = '127.0.0.1:11435'
    $env:OLLAMA_MAX_LOADED_MODELS = '1'
    $env:OLLAMA_NUM_PARALLEL = '1'
    if ($forceCpu) {
        $env:CUDA_VISIBLE_DEVICES = '-1'
        $env:OLLAMA_VULKAN = 'false'
    }
    $process = Start-Process -FilePath $exe -ArgumentList 'serve' -WorkingDirectory $projectRoot -WindowStyle Hidden -PassThru -RedirectStandardOutput $stdoutLog -RedirectStandardError $stderrLog
} finally {
    $env:OLLAMA_MODELS = $oldModels
    $env:OLLAMA_HOST = $oldHost
    $env:CUDA_VISIBLE_DEVICES = $oldCudaDevices
    $env:OLLAMA_VULKAN = $oldVulkan
    $env:OLLAMA_MAX_LOADED_MODELS = $oldMaxModels
    $env:OLLAMA_NUM_PARALLEL = $oldParallel
}
$ready = $false
for ($attempt = 0; $attempt -lt 60; $attempt++) {
    Start-Sleep -Milliseconds 500
    try {
        $inventory = Invoke-RestMethod -Uri $healthUrl -TimeoutSec 2
        $ready = $true
        break
    } catch { }
}
if (-not $ready) { throw "Ollama did not become ready on $($serverUri.AbsoluteUri). Check the Ollama installation." }

$names = @($inventory.models | ForEach-Object { if ($_.name) { [string]$_.name } else { [string]$_.model } })
$missing = @($required | Where-Object { $_ -notin $names })
if ($missing.Count -gt 0) {
    Stop-Process -Id $process.Id -ErrorAction SilentlyContinue
    throw "Ollama started, but these existing SSD models are not visible: $($missing -join ', '). No model was downloaded."
}
Set-Content -LiteralPath $pidFile -Value $process.Id -Encoding ASCII
Write-Host 'Clipper Ollama is ready at http://127.0.0.1:11435.'
Write-Host "Shared model folder: $modelStore"
Write-Host "Available models: $($names -join ', ')"
