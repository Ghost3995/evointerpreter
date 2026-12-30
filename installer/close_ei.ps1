# v3.71 (#82): before the installer closes a running app it leaves a note ("closed by the installer", pid only),
# so the next start does not report a crash. Only programs inside -TargetDir are closed (4.x and 3.x names).
param([Parameter(Mandatory = $true)][string]$TargetDir)
$ErrorActionPreference = 'SilentlyContinue'
$prefix = $TargetDir.TrimEnd('\') + '\'
$procs = @(Get-Process EvoInterpreter, TeamsLiveTranslator, TeamsAudioCapture |
    Where-Object { $_.Path -and $_.Path.StartsWith($prefix, [System.StringComparison]::OrdinalIgnoreCase) })
$app = @($procs | Where-Object { $_.Name -ne 'TeamsAudioCapture' })
if ($app.Count -gt 0) {
    # Same rule as pick_user_data_dir in app/config.py: people who came from 3.x keep the old data folder.
    $new = Join-Path $env:LOCALAPPDATA 'EvoInterpreter'
    $old = Join-Path $env:LOCALAPPDATA 'TeamsLiveTranslator'
    $data = $new
    if (-not (Test-Path (Join-Path $new 'config.json')) -and
        ((Test-Path (Join-Path $old 'config.json')) -or (Test-Path (Join-Path $old 'offline_models')))) { $data = $old }
    $logs = Join-Path $data 'logs'
    New-Item -ItemType Directory -Force -Path $logs | Out-Null
    Set-Content -Encoding ascii -Path (Join-Path $logs 'closed_by_installer.txt') -Value (($app | ForEach-Object { $_.Id }) -join ',')
}
$procs | Stop-Process -Force
exit 0
