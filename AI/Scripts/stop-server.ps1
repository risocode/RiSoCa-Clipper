$ErrorActionPreference = 'Stop'
$projectRoot = Split-Path -Parent (Split-Path -Parent $PSScriptRoot)
$pidFile = Join-Path $projectRoot 'AI\Temp\clipper-ollama.pid'
if (-not (Test-Path -LiteralPath $pidFile -PathType Leaf)) {
    Write-Host 'No Ollama server started by this project is recorded; no process was stopped.'
    return
}
$serverPid = 0
if (-not [int]::TryParse((Get-Content -LiteralPath $pidFile -Raw).Trim(), [ref]$serverPid)) {
    throw 'The saved Ollama process record is invalid. No process was stopped.'
}
$process = Get-Process -Id $serverPid -ErrorAction SilentlyContinue
if (-not $process) {
    Remove-Item -LiteralPath $pidFile
    Write-Host 'The recorded Ollama server is already stopped.'
    return
}
if ($process.ProcessName -ne 'ollama') {
    throw 'The saved process is not an Ollama server. No process was stopped.'
}
$exeCandidates = @()
if ($env:OLLAMA_EXE) { $exeCandidates += $env:OLLAMA_EXE }
$fromPath = Get-Command ollama -ErrorAction SilentlyContinue
if ($fromPath) { $exeCandidates += $fromPath.Source }
if ($env:LOCALAPPDATA) { $exeCandidates += (Join-Path $env:LOCALAPPDATA 'Programs\Ollama\ollama.exe') }
if ($env:ProgramFiles) { $exeCandidates += (Join-Path $env:ProgramFiles 'Ollama\ollama.exe') }
$projectDriveRoot = [System.IO.Path]::GetPathRoot($projectRoot)
if ($projectDriveRoot) { $exeCandidates += (Join-Path $projectDriveRoot 'Ollama\ollama.exe') }
$knownExecutables = @($exeCandidates | Where-Object { Test-Path -LiteralPath $_ -PathType Leaf } | ForEach-Object { (Resolve-Path -LiteralPath $_).Path })
if ($knownExecutables.Count -gt 0 -and $process.Path -notin $knownExecutables) {
    throw 'The saved PID is not the Ollama executable installed for this computer. No process was stopped.'
}
$owners = @(Get-NetTCPConnection -State Listen -LocalPort 11435 -ErrorAction SilentlyContinue | Select-Object -ExpandProperty OwningProcess -Unique)
if ($owners.Count -eq 0) {
    $owners = @(netstat -ano -p tcp | ForEach-Object { if ($_ -match '^\s*TCP\s+\S+:11435\s+\S+\s+LISTENING\s+(\d+)\s*$') { [int]$Matches[1] } } | Select-Object -Unique)
}
if ($owners.Count -gt 0 -and @($owners | Where-Object { $_ -ne $serverPid }).Count -gt 0) {
    throw 'Port 11435 also belongs to another process. Nothing was stopped.'
}
$taskkill = Join-Path $env:SystemRoot 'System32\taskkill.exe'
$killOutput = & $taskkill /PID $serverPid /T /F 2>&1
$killExitCode = $LASTEXITCODE
if ($killExitCode -ne 0 -and (Get-Process -Id $serverPid -ErrorAction SilentlyContinue)) {
    throw "Windows could not stop the recorded Clipper Ollama process. $killOutput"
}
for ($attempt = 0; $attempt -lt 40; $attempt++) {
    $stillRunning = Get-Process -Id $serverPid -ErrorAction SilentlyContinue
    $owners = @(Get-NetTCPConnection -State Listen -LocalPort 11435 -ErrorAction SilentlyContinue | Select-Object -ExpandProperty OwningProcess -Unique)
    if ($owners.Count -eq 0) {
        $owners = @(netstat -ano -p tcp | ForEach-Object { if ($_ -match '^\s*TCP\s+\S+:11435\s+\S+\s+LISTENING\s+(\d+)\s*$') { [int]$Matches[1] } } | Select-Object -Unique)
    }
    if (-not $stillRunning -and $owners.Count -eq 0) { break }
    Start-Sleep -Milliseconds 250
}
if (Get-Process -Id $serverPid -ErrorAction SilentlyContinue) {
    throw 'The Clipper Ollama process is still running. Its process record was kept.'
}
if ($owners.Count -gt 0) {
    throw 'Port 11435 is still in use. The saved process record was kept.'
}
Remove-Item -LiteralPath $pidFile
Write-Host 'Clipper Ollama stopped.'
