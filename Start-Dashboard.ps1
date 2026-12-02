$ErrorActionPreference = 'Stop'
$ProjectRoot = $PSScriptRoot
$AiLogs = Join-Path $ProjectRoot 'AI\Logs'
$machineTag = ($env:COMPUTERNAME -replace '[^A-Za-z0-9_-]', '_')
if ([string]::IsNullOrWhiteSpace($machineTag)) { $machineTag = 'Windows' }
$EnvironmentRoot = Join-Path $ProjectRoot ".venv-$machineTag"
$Python = Join-Path $EnvironmentRoot 'Scripts\python.exe'
$DashboardUrl = 'http://127.0.0.1:8765'

if (-not (Test-Path -LiteralPath $Python -PathType Leaf)) {
    $PythonLauncher = Get-Command py -ErrorAction SilentlyContinue
    if ($PythonLauncher) {
        # Prefer 3.12, then any other supported version the launcher knows about.
        $created = $false
        foreach ($version in '3.12', '3.13', '3.11', '3.10') {
            $previousPreference = $ErrorActionPreference
            $ErrorActionPreference = 'Continue'
            & $PythonLauncher.Source "-$version" -m venv $EnvironmentRoot 2>$null
            $exit = $LASTEXITCODE
            $ErrorActionPreference = $previousPreference
            if ($exit -eq 0) { $created = $true; break }
        }
        if (-not $created) { throw 'No Python 3.10 to 3.13 was found. Run START-RISOCA-CLIPPER.bat so it can install Python.' }
    } else {
        $PythonLauncher = Get-Command python -ErrorAction SilentlyContinue
        if (-not $PythonLauncher) { throw 'Install Python 3.10 or newer, then run this launcher again.' }
        & $PythonLauncher.Source -m venv $EnvironmentRoot
    }
    if ($LASTEXITCODE -ne 0 -or -not (Test-Path -LiteralPath $Python -PathType Leaf)) {
        throw "Could not create this computer's Python environment at $EnvironmentRoot."
    }
}

$RequirementsFile = Join-Path $ProjectRoot 'requirements-local.txt'
$SetupMarker = Join-Path $EnvironmentRoot '.clipper-dependencies-installed'
$RequirementsHash = (Get-FileHash -LiteralPath $RequirementsFile -Algorithm SHA256).Hash
$InstalledHash = if (Test-Path -LiteralPath $SetupMarker -PathType Leaf) { (Get-Content -LiteralPath $SetupMarker -Raw).Trim() } else { '' }
if ($InstalledHash -ne $RequirementsHash) {
    Write-Host "Preparing Python packages for $env:COMPUTERNAME. This runs when dependencies change."
    & $Python -m pip install -r $RequirementsFile
    if ($LASTEXITCODE -ne 0) { throw 'Python package setup failed. Check the network connection and try again.' }
    Set-Content -LiteralPath $SetupMarker -Value $RequirementsHash -Encoding ASCII
}
Set-Location -LiteralPath $ProjectRoot

function Get-ClipperStatus {
    param([int]$TimeoutSec = 8)
    try {
        return Invoke-RestMethod -Uri "$DashboardUrl/api/status" -TimeoutSec $TimeoutSec
    } catch {
        return $null
    }
}

$existing = Get-ClipperStatus
if (-not $existing) {
    $listener = Get-NetTCPConnection -LocalPort 8765 -State Listen -ErrorAction SilentlyContinue
    if ($listener) { $existing = Get-ClipperStatus -TimeoutSec 15 }
}
if ($existing.app -eq 'risoca-clipper-dashboard') {
    Write-Host "RiSoCa AI Clipper is already running at $DashboardUrl"
    Start-Process $DashboardUrl
    exit 0
}
if ($existing) {
    throw "Another app is already using $DashboardUrl. Close it yourself, then run this launcher again."
}
$listener = Get-NetTCPConnection -LocalPort 8765 -State Listen -ErrorAction SilentlyContinue
if ($listener) {
    throw "Port 8765 is already occupied by another program. The launcher did not stop or change it."
}

New-Item -ItemType Directory -Path $AiLogs -Force | Out-Null
$stdout = Join-Path $AiLogs 'dashboard-startup.log'
$stderr = Join-Path $AiLogs 'dashboard-errors.log'
$env:CLIPPER_LOCAL_STANDALONE = '1'
Start-Process -FilePath $Python -ArgumentList '-m','shorts_generator.dashboard' `
    -WorkingDirectory $ProjectRoot -WindowStyle Hidden `
    -RedirectStandardOutput $stdout -RedirectStandardError $stderr | Out-Null

$ready = $false
for ($attempt = 0; $attempt -lt 25; $attempt++) {
    Start-Sleep -Milliseconds 400
    try {
        $status = Invoke-RestMethod -Uri "$DashboardUrl/api/status" -TimeoutSec 1
        if ($status.app -eq 'risoca-clipper-dashboard') { $ready = $true; break }
    } catch { }
}
if (-not $ready) {
    $detail = ''
    if (Test-Path -LiteralPath $stderr) { $detail = (Get-Content -LiteralPath $stderr -Tail 8) -join "`n" }
    throw "The dashboard did not start. Check AI\Logs\dashboard-errors.log. $detail"
}
Write-Host "RiSoCa AI Clipper is ready: $DashboardUrl"
Start-Process $DashboardUrl
