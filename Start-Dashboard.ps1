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
        if (-not $created) {
            Write-Host ''
            Write-Host 'FAILED: No Python 3.10 to 3.13 was found.' -ForegroundColor Red
            Write-Host 'Do these steps by hand:'
            Write-Host '  1. Install Python 3.12 from https://www.python.org/downloads/'
            Write-Host '  2. Tick Add python.exe to PATH.'
            Write-Host '  3. Close this window, open a new one, and run: py -3.12 --version'
            Write-Host '  4. Run SETUP-RISOCA-CLIPPER.bat again.'
            exit 1
        }
    } else {
        $PythonLauncher = Get-Command python -ErrorAction SilentlyContinue
        if (-not $PythonLauncher) {
            Write-Host ''
            Write-Host 'FAILED: Python was not found.' -ForegroundColor Red
            Write-Host 'Do these steps by hand:'
            Write-Host '  1. Install Python 3.12 from https://www.python.org/downloads/'
            Write-Host '  2. Tick Add python.exe to PATH.'
            Write-Host '  3. Open a new PowerShell window and run: py -3.12 --version'
            Write-Host '  4. Run SETUP-RISOCA-CLIPPER.bat again.'
            exit 1
        }
        & $PythonLauncher.Source -m venv $EnvironmentRoot
    }
    if ($LASTEXITCODE -ne 0 -or -not (Test-Path -LiteralPath $Python -PathType Leaf)) {
        Write-Host ''
        Write-Host "FAILED: Could not create this computer's Python environment at $EnvironmentRoot." -ForegroundColor Red
        Write-Host 'Do these steps by hand:'
        Write-Host '  1. Open PowerShell in this project folder.'
        Write-Host "  2. Run: py -3.12 -m venv `"$EnvironmentRoot`""
        Write-Host '  3. If that reports an error, delete that .venv folder and run the command again.'
        Write-Host '  4. Run SETUP-RISOCA-CLIPPER.bat again.'
        exit 1
    }
}

$RequirementsFile = Join-Path $ProjectRoot 'requirements-local.txt'
$SetupMarker = Join-Path $EnvironmentRoot '.clipper-dependencies-installed'
$RequirementsHash = (Get-FileHash -LiteralPath $RequirementsFile -Algorithm SHA256).Hash
$InstalledHash = if (Test-Path -LiteralPath $SetupMarker -PathType Leaf) { (Get-Content -LiteralPath $SetupMarker -Raw).Trim() } else { '' }
if ($InstalledHash -ne $RequirementsHash) {
    Write-Host "Preparing Python packages for $env:COMPUTERNAME. This runs when dependencies change."
    & $Python -m pip install -r $RequirementsFile
    if ($LASTEXITCODE -ne 0) {
        Write-Host ''
        Write-Host 'FAILED: The Python packages did not install.' -ForegroundColor Red
        Write-Host 'Do these steps by hand:'
        Write-Host '  1. Confirm this computer is online.'
        Write-Host "  2. Open PowerShell in this folder: $ProjectRoot"
        Write-Host "  3. Run: & '$Python' -m pip install -r requirements-local.txt"
        Write-Host '  4. Wait until pip finishes without an error.'
        Write-Host '  5. Run SETUP-RISOCA-CLIPPER.bat again.'
        exit 1
    }
    Set-Content -LiteralPath $SetupMarker -Value $RequirementsHash -Encoding ASCII
}
Set-Location -LiteralPath $ProjectRoot

function Get-ClipperStatus {
    param([int]$TimeoutSec = 8)
    $status = $null
    try {
        $status = Invoke-RestMethod -Uri "$DashboardUrl/api/status" -TimeoutSec $TimeoutSec
    }
    catch {
        $status = $null
    }
    return $status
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
    Write-Host ''
    Write-Host "FAILED: Another app is already using $DashboardUrl." -ForegroundColor Red
    Write-Host 'Do these steps by hand. This setup does not close that app:'
    Write-Host '  1. Close the other program that is using port 8765.'
    Write-Host '  2. If it is an old Clipper window, close that window.'
    Write-Host '  3. Run SETUP-RISOCA-CLIPPER.bat again.'
    exit 1
}
$listener = Get-NetTCPConnection -LocalPort 8765 -State Listen -ErrorAction SilentlyContinue
if ($listener) {
    Write-Host ''
    Write-Host 'FAILED: Port 8765 is already occupied by another program.' -ForegroundColor Red
    Write-Host 'Do these steps by hand. This setup does not stop that program:'
    Write-Host '  1. Open Task Manager and end the program using port 8765.'
    Write-Host '  2. Or open PowerShell and run: netstat -ano | findstr :8765'
    Write-Host '  3. Note the PID at the end of the line, then end that process in Task Manager.'
    Write-Host '  4. Run SETUP-RISOCA-CLIPPER.bat again.'
    exit 1
}

New-Item -ItemType Directory -Path $AiLogs -Force | Out-Null
$stderr = Join-Path $AiLogs 'dashboard-errors.log'
$env:CLIPPER_LOCAL_STANDALONE = '1'
$dashboard = @{
    FilePath = $Python
    ArgumentList = @('-m', 'shorts_generator.dashboard')
    WorkingDirectory = $ProjectRoot
    WindowStyle = 'Hidden'
    RedirectStandardOutput = Join-Path $AiLogs 'dashboard-startup.log'
    RedirectStandardError = $stderr
}
Start-Process @dashboard | Out-Null

$ready = $false
for ($attempt = 0; $attempt -lt 25; $attempt++) {
    Start-Sleep -Milliseconds 400
    $status = Get-ClipperStatus -TimeoutSec 1
    if ($status.app -eq 'risoca-clipper-dashboard') {
        $ready = $true
        break
    }
}
if (-not $ready) {
    $detail = ''
    if (Test-Path -LiteralPath $stderr) { $detail = (Get-Content -LiteralPath $stderr -Tail 8) -join "`n" }
    Write-Host ''
    Write-Host 'FAILED: The dashboard did not start.' -ForegroundColor Red
    Write-Host 'The error log is AI\Logs\dashboard-errors.log'
    if ($detail) { Write-Host $detail }
    Write-Host 'Do these steps by hand:'
    Write-Host "  1. Open PowerShell in this folder: $ProjectRoot"
    Write-Host "  2. Run: & '$Python' -m shorts_generator.dashboard"
    Write-Host '  3. Read the error that command prints.'
    Write-Host '  4. Fix that error, then run SETUP-RISOCA-CLIPPER.bat again.'
    exit 1
}
Write-Host "RiSoCa AI Clipper is ready: $DashboardUrl"
Start-Process $DashboardUrl
