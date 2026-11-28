$ErrorActionPreference = 'Stop'
$DashboardUrl = 'http://127.0.0.1:8765'
try {
    $status = Invoke-RestMethod -Uri "$DashboardUrl/api/status" -TimeoutSec 2
    if ($status.app -ne 'risoca-clipper-dashboard') {
        throw 'Port 8765 is not the RiSoCa Clipper dashboard. No process was stopped.'
    }
    if ($status.active_job) {
        throw 'A clipping job is still running. Use Stop job in the dashboard and wait for it to stop before closing the dashboard.'
    }
    Invoke-RestMethod -Method Post -Uri "$DashboardUrl/api/shutdown" -ContentType 'application/json' -Body '{}' -TimeoutSec 3 | Out-Null
    Write-Host 'RiSoCa AI Clipper dashboard stopped.'
} catch {
    if ($_.Exception.Message -like '*No process was stopped*' -or $_.Exception.Message -like '*A clipping job is still running*') { throw }
    Write-Host 'The RiSoCa AI Clipper dashboard is not running.'
}
