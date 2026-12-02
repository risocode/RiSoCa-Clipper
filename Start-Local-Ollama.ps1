$ErrorActionPreference = 'Stop'
$ProjectRoot = $PSScriptRoot
$ModelStore = Join-Path $ProjectRoot 'AI\Models\Ollama'
$HealthUrl = 'http://127.0.0.1:11434/api/tags'
$PidFile = Join-Path $ProjectRoot 'AI\Temp\clipper-ollama-local.pid'

# A new computer has no model folder yet. Create it; the next setup step downloads the model.
New-Item -ItemType Directory -Path $ModelStore -Force | Out-Null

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
    Write-Host ''
    Write-Host 'FAILED: Ollama was not found.' -ForegroundColor Red
    Write-Host 'Do these steps by hand, then run SETUP-RISOCA-CLIPPER.bat again:'
    Write-Host '  1. Open https://ollama.com/download and install Ollama for Windows.'
    Write-Host '  2. Start Ollama from the Start menu.'
    Write-Host '  3. Open a new PowerShell window and run: ollama --version'
    Write-Host '  4. When that prints a version, run the setup button again.'
    exit 1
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
    Write-Host "Ollama is already running at http://127.0.0.1:11434."
    if ($already.Count -eq 0) {
        Write-Host 'It has no models yet. The next step downloads one.'
    } else {
        Write-Host "Models: $($already -join ', ')"
    }
    return
}

$listener = Get-NetTCPConnection -LocalPort 11434 -State Listen -ErrorAction SilentlyContinue
if ($listener) {
    Write-Host ''
    Write-Host 'FAILED: Port 11434 is already in use, but Ollama did not answer.' -ForegroundColor Red
    Write-Host 'Do these steps by hand. This setup does not close the other program for you:'
    Write-Host '  1. Open Task Manager.'
    Write-Host '  2. End the program that is using port 11434, or end an old Ollama process.'
    Write-Host '  3. Open PowerShell and run: ollama serve'
    Write-Host '  4. Leave that window open and run SETUP-RISOCA-CLIPPER.bat again.'
    exit 1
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
    Write-Host ''
    Write-Host 'FAILED: Ollama did not answer at http://127.0.0.1:11434.' -ForegroundColor Red
    Write-Host "The error log is AI\Logs\ollama-local-$stamp.stderr.log"
    Write-Host 'Do these steps by hand:'
    Write-Host '  1. Open that log and read the last lines.'
    Write-Host '  2. Open PowerShell in this project folder.'
    Write-Host '  3. Run: ollama serve'
    Write-Host '  4. Leave that window open. When it stays running, run SETUP-RISOCA-CLIPPER.bat again.'
    exit 1
}
Set-Content -LiteralPath $PidFile -Value $process.Id -Encoding ASCII
Write-Host 'Ollama is ready at http://127.0.0.1:11434.'
Write-Host "Model folder: $ModelStore"
Write-Host "Models: $($names -join ', ')"
