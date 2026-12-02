# One-button setup for Windows. START-RISOCA-CLIPPER.bat runs this twice:
#   -Step Prepare : check this computer, install missing tools, create folders and .env
#   -Step Model   : download the AI model chosen for this computer (only if it is missing)
# Nothing here deletes files, overwrites .env, or stops another program.
param(
    [ValidateSet('Prepare', 'Model')]
    [string]$Step = 'Prepare'
)
$ErrorActionPreference = 'Stop'
$ProjectRoot = $PSScriptRoot
$SetupScript = Join-Path $ProjectRoot 'shorts_generator\machine_setup.py'

function Update-SessionPath {
    # Programs installed a moment ago are not on this window's PATH until it is refreshed.
    $machine = [Environment]::GetEnvironmentVariable('Path', 'Machine')
    $user = [Environment]::GetEnvironmentVariable('Path', 'User')
    $env:Path = "$env:Path;$machine;$user"
}

function Find-Python {
    $previous = $ErrorActionPreference
    $ErrorActionPreference = 'Continue'
    try {
        $launcher = Get-Command py -ErrorAction SilentlyContinue
        if ($launcher) {
            foreach ($version in '3.12', '3.13', '3.11', '3.10') {
                $found = & $launcher.Source "-$version" -c "import sys; print(sys.executable)" 2>$null
                if ($LASTEXITCODE -eq 0 -and $found) { return ([string]$found).Trim() }
            }
        }
        $python = Get-Command python -ErrorAction SilentlyContinue
        if ($python) {
            # The Microsoft Store shortcut named python.exe opens the Store, so it must be tested.
            $found = & $python.Source -c "import sys; print(sys.executable if sys.version_info >= (3, 10) else '')" 2>$null
            if ($LASTEXITCODE -eq 0 -and $found) { return ([string]$found).Trim() }
        }
    } finally {
        $ErrorActionPreference = $previous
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
        if ($candidate -and (Test-Path -LiteralPath $candidate -PathType Leaf)) { return $candidate }
    }
    return $null
}

function Test-Internet {
    try {
        [System.Net.Dns]::GetHostEntry('ollama.com') | Out-Null
        return $true
    } catch {
        return $false
    }
}

function Install-WithWinget {
    param([string]$Id, [string]$Label, [string]$ManualUrl)
    if (-not (Get-Command winget -ErrorAction SilentlyContinue)) {
        throw "$Label is missing and winget is not available. Install $Label from $ManualUrl, then run this button again."
    }
    if (-not (Test-Internet)) {
        throw "$Label is missing and this computer is offline. Connect to the internet, then run this button again."
    }
    Write-Host "Installing $Label. Windows may ask for permission..."
    & winget install --id $Id -e --silent --accept-package-agreements --accept-source-agreements
    Update-SessionPath
}

Set-Location -LiteralPath $ProjectRoot

if ($Step -eq 'Prepare') {
    Write-Host 'Checking what this computer needs...'

    $python = Find-Python
    if (-not $python) {
        Install-WithWinget -Id 'Python.Python.3.12' -Label 'Python 3.12' -ManualUrl 'https://www.python.org/downloads/'
        $python = Find-Python
    }
    if (-not $python) { throw 'Python 3.10 or newer is still missing. Install it from https://www.python.org/downloads/ and run this button again.' }

    if (-not (Get-Command ffmpeg -ErrorAction SilentlyContinue) -or -not (Get-Command ffprobe -ErrorAction SilentlyContinue)) {
        Install-WithWinget -Id 'Gyan.FFmpeg' -Label 'FFmpeg' -ManualUrl 'https://www.gyan.dev/ffmpeg/builds/'
    }
    if (-not (Get-Command ffmpeg -ErrorAction SilentlyContinue) -or -not (Get-Command ffprobe -ErrorAction SilentlyContinue)) {
        throw 'FFmpeg is still missing. Install it from https://www.gyan.dev/ffmpeg/builds/, add it to PATH, and run this button again.'
    }

    if (-not (Find-Ollama)) {
        Install-WithWinget -Id 'Ollama.Ollama' -Label 'Ollama' -ManualUrl 'https://ollama.com/download'
    }
    if (-not (Find-Ollama)) { throw 'Ollama is still missing. Install it from https://ollama.com/download and run this button again.' }

    & $python $SetupScript prepare
    if ($LASTEXITCODE -ne 0) { throw 'Setup could not finish. Read the lines above, fix the item shown, and run this button again.' }
    return
}

$python = Find-Python
if (-not $python) { throw 'Python 3.10 or newer was not found. Run this button again so it can install Python.' }
& $python $SetupScript model
if ($LASTEXITCODE -ne 0) { throw 'The AI model is not ready. Read the lines above, then run this button again.' }
