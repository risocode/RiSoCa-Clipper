# First-time Windows setup. SETUP-RISOCA-CLIPPER.bat runs this twice:
#   -Step Prepare : check this computer, install missing tools, create folders and .env
#   -Step Model   : download the AI model chosen for this computer (only if it is missing)
# A failure prints numbered steps to finish that part by hand. Nothing is deleted,
# .env is never overwritten, and no other program is stopped.
param(
    [ValidateSet('Prepare', 'Model')]
    [string]$Step = 'Prepare'
)
$ErrorActionPreference = 'Stop'
$ProjectRoot = $PSScriptRoot
$SetupScript = Join-Path $ProjectRoot 'shorts_generator\machine_setup.py'

function Stop-WithSteps {
    param([string]$Title, [string[]]$Steps)
    Write-Host ''
    Write-Host "FAILED: $Title" -ForegroundColor Red
    Write-Host 'Do these steps by hand, then run SETUP-RISOCA-CLIPPER.bat again:'
    for ($index = 0; $index -lt $Steps.Count; $index++) {
        Write-Host ("  {0}. {1}" -f ($index + 1), $Steps[$index])
    }
    exit 1
}

function Update-SessionPath {
    # A program installed a moment ago is not on this window's PATH until it is refreshed.
    $machine = [Environment]::GetEnvironmentVariable('Path', 'Machine')
    $user = [Environment]::GetEnvironmentVariable('Path', 'User')
    $env:Path = (@($env:Path, $machine, $user) | Where-Object { $_ }) -join ';'
}

function Test-Internet {
    foreach ($name in @('ollama.com', 'pypi.org', 'github.com')) {
        try {
            [System.Net.Dns]::GetHostEntry($name) | Out-Null
            return $true
        } catch { }
    }
    return $false
}

function Find-Python {
    $previous = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    $candidates = @()
    try {
        $launcher = Get-Command py -ErrorAction SilentlyContinue
        if ($launcher) {
            foreach ($version in '3.12', '3.13', '3.11', '3.10') {
                $found = & $launcher.Source "-$version" -c "import sys; print(sys.executable)" 2>$null
                if ($LASTEXITCODE -eq 0 -and $found) { return ([string]$found).Trim() }
            }
        }
        $python = Get-Command python -ErrorAction SilentlyContinue
        if ($python) { $candidates += $python.Source }
        foreach ($base in @($env:LOCALAPPDATA, $env:ProgramFiles, ${env:ProgramFiles(x86)})) {
            if (-not $base) { continue }
            foreach ($version in 'Python312', 'Python313', 'Python311', 'Python310') {
                $candidates += (Join-Path $base "Programs\Python\$version\python.exe")
                $candidates += (Join-Path $base "$version\python.exe")
            }
        }
        foreach ($candidate in $candidates) {
            if (-not $candidate -or -not (Test-Path -LiteralPath $candidate -PathType Leaf)) { continue }
            $found = & $candidate -c "import sys; print(sys.executable if sys.version_info >= (3, 10) else '')" 2>$null
            if ($LASTEXITCODE -eq 0 -and $found) {
                $directory = Split-Path -Parent ([string]$found).Trim()
                if ($env:Path -notlike "*$directory*") { $env:Path = "$directory;$env:Path" }
                return ([string]$found).Trim()
            }
        }
    } finally {
        $ErrorActionPreference = $previous
    }
    return $null
}

function Find-FfmpegTool {
    param([string]$Name)
    $command = Get-Command $Name -ErrorAction SilentlyContinue
    if ($command) { return $command.Source }
    $roots = @(
        (Join-Path $env:LOCALAPPDATA 'Microsoft\WinGet\Packages'),
        (Join-Path $env:ProgramFiles 'ffmpeg')
    )
    foreach ($root in $roots) {
        if (-not (Test-Path -LiteralPath $root)) { continue }
        $found = Get-ChildItem -LiteralPath $root -Filter "$Name.exe" -Recurse -ErrorAction SilentlyContinue |
            Select-Object -First 1
        if ($found) {
            $directory = $found.DirectoryName
            if ($env:Path -notlike "*$directory*") { $env:Path = "$directory;$env:Path" }
            return $found.FullName
        }
    }
    return $null
}

function Find-Ollama {
    $fromPath = Get-Command ollama -ErrorAction SilentlyContinue
    if ($fromPath) { return $fromPath.Source }
    foreach ($candidate in @(
        $(if ($env:LOCALAPPDATA) { Join-Path $env:LOCALAPPDATA 'Programs\Ollama\ollama.exe' }),
        $(if ($env:ProgramFiles) { Join-Path $env:ProgramFiles 'Ollama\ollama.exe' })
    )) {
        if ($candidate -and (Test-Path -LiteralPath $candidate -PathType Leaf)) {
            $directory = Split-Path -Parent $candidate
            if ($env:Path -notlike "*$directory*") { $env:Path = "$directory;$env:Path" }
            return $candidate
        }
    }
    return $null
}

function Install-WithWinget {
    param([string]$Id, [string]$Label, [string[]]$ManualSteps)
    if (-not (Get-Command winget -ErrorAction SilentlyContinue)) {
        Stop-WithSteps "$Label is missing and Windows winget is not available." $ManualSteps
    }
    if (-not (Test-Internet)) {
        Stop-WithSteps "$Label is missing and this computer is offline." @(
            'Connect this computer to the internet.',
            'Run SETUP-RISOCA-CLIPPER.bat again.'
        ) + $ManualSteps
    }
    Write-Host "Installing $Label. Windows may ask for permission..."
    $previous = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    & winget install --id $Id -e --disable-interactivity --accept-package-agreements --accept-source-agreements
    $exit = $LASTEXITCODE
    $ErrorActionPreference = $previous
    Update-SessionPath
    # winget uses -1978335189 when the package is already installed.
    if ($exit -ne 0 -and $exit -ne -1978335189) {
        Stop-WithSteps "Windows could not install $Label (winget code $exit)." $ManualSteps
    }
}

Set-Location -LiteralPath $ProjectRoot
if (-not (Test-Path -LiteralPath $SetupScript -PathType Leaf)) {
    Stop-WithSteps 'The setup program is missing from this folder.' @(
        "Confirm this file is inside the RiSoCa Clipper folder: $SetupScript",
        'Download the project again from GitHub if that file is gone.',
        'Run SETUP-RISOCA-CLIPPER.bat from the project folder, not from a copy on the Desktop.'
    )
}

if ($Step -eq 'Prepare') {
    Write-Host 'Checking what this computer needs...'
    try {
        $python = Find-Python
        if (-not $python) {
            Install-WithWinget -Id 'Python.Python.3.12' -Label 'Python 3.12' -ManualSteps @(
                'Open https://www.python.org/downloads/ and install Python 3.12.',
                'On the first installer page, tick Add python.exe to PATH.',
                'Close this window and open a new one.',
                'Run SETUP-RISOCA-CLIPPER.bat again.'
            )
            $python = Find-Python
        }
        if (-not $python) {
            Stop-WithSteps 'Python 3.10 or newer is still missing.' @(
                'Open https://www.python.org/downloads/ and install Python 3.12.',
                'Tick Add python.exe to PATH during install.',
                'Close every Command Prompt and PowerShell window, then open a new one.',
                'Run: py -3.12 --version',
                'When that prints a version, run SETUP-RISOCA-CLIPPER.bat again.'
            )
        }

        if (-not (Find-FfmpegTool 'ffmpeg') -or -not (Find-FfmpegTool 'ffprobe')) {
            Install-WithWinget -Id 'Gyan.FFmpeg' -Label 'FFmpeg' -ManualSteps @(
                'Open PowerShell and run: winget install --id Gyan.FFmpeg -e',
                'Close this window so Windows reloads PATH.',
                'Run: ffmpeg -version',
                'When that prints a version, run SETUP-RISOCA-CLIPPER.bat again.'
            )
        }
        if (-not (Find-FfmpegTool 'ffmpeg') -or -not (Find-FfmpegTool 'ffprobe')) {
            Stop-WithSteps 'FFmpeg is still missing.' @(
                'Open PowerShell and run: winget install --id Gyan.FFmpeg -e',
                'If winget fails, download the full build from https://www.gyan.dev/ffmpeg/builds/',
                'Unzip it and add its bin folder to the Windows PATH.',
                'Open a new window and run: ffmpeg -version',
                'Also run: ffprobe -version',
                'When both print a version, run SETUP-RISOCA-CLIPPER.bat again.'
            )
        }

        if (-not (Find-Ollama)) {
            Install-WithWinget -Id 'Ollama.Ollama' -Label 'Ollama' -ManualSteps @(
                'Open https://ollama.com/download and install Ollama for Windows.',
                'Open Ollama once from the Start menu and leave it running.',
                'Open a new PowerShell window and run: ollama --version',
                'When that prints a version, run SETUP-RISOCA-CLIPPER.bat again.'
            )
        }
        if (-not (Find-Ollama)) {
            Stop-WithSteps 'Ollama is still missing.' @(
                'Open https://ollama.com/download and install Ollama for Windows.',
                'If the installer asks for administrator permission, allow it.',
                'Start Ollama from the Start menu.',
                'Open a new PowerShell window and run: ollama --version',
                'When that prints a version, run SETUP-RISOCA-CLIPPER.bat again.'
            )
        }

        & $python $SetupScript prepare
        if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
    } catch {
        Stop-WithSteps $_.Exception.Message @(
            'Read the red error above this list.',
            'Fix that item using the steps it names.',
            'Run SETUP-RISOCA-CLIPPER.bat again. Finished steps are skipped.'
        )
    }
    return
}

try {
    $python = Find-Python
    if (-not $python) {
        Stop-WithSteps 'Python disappeared before the model download.' @(
            'Open a new PowerShell window.',
            'Run: py -3.12 --version',
            'If that fails, install Python 3.12 from https://www.python.org/downloads/ and tick Add python.exe to PATH.',
            'Run SETUP-RISOCA-CLIPPER.bat again.'
        )
    }
    & $python $SetupScript model
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
} catch {
    Stop-WithSteps $_.Exception.Message @(
        'Confirm this computer is online.',
        'Open PowerShell and run: ollama pull qwen2.5:3b',
        'Use the model name printed above if it is different.',
        'Wait until the download finishes, then run SETUP-RISOCA-CLIPPER.bat again.'
    )
}
