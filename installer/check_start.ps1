# v4.0.5 (#126): asks the program just installed whether it starts (--install-check), and never waits forever.
# A program with missing files can stop at an error box before any of our code runs, so the limit has to be kept from outside.
# The check itself never shows a window: a window that stays means an error box, and counts as a failure right away.
# Exit code: 100 + the program's own exit code (0-30), 190 = took too long, 191 = stopped at a window, 192 = could not be run,
# 193 = ended in any other way. Anything below 100 means this script itself did not run. For 192 and below 100 the installer
# asks the program directly: 192 also happens when a company policy limits PowerShell, and then says nothing about the program (#127).
param(
    [Parameter(Mandatory = $true)][string]$Exe,
    [string]$Arguments = "--install-check",
    [int]$LimitSeconds = 180,
    [double]$WindowSeconds = 3
)
$ErrorActionPreference = "Stop"
try {
    $info = New-Object System.Diagnostics.ProcessStartInfo $Exe, $Arguments
    $info.WorkingDirectory = Split-Path $Exe -Parent
    $info.UseShellExecute = $false
    $info.CreateNoWindow = $true
    $p = [System.Diagnostics.Process]::Start($info)
} catch { exit 192 }
$clock = [System.Diagnostics.Stopwatch]::StartNew()
$windowSince = $null
$result = 0
while (-not $p.WaitForExit(250)) {
    $window = [IntPtr]::Zero
    try { $p.Refresh(); $window = $p.MainWindowHandle } catch { }
    if ($window -ne [IntPtr]::Zero) {
        if ($null -eq $windowSince) { $windowSince = $clock.Elapsed.TotalSeconds }
        if ($clock.Elapsed.TotalSeconds - $windowSince -ge $WindowSeconds) { $result = 191; break }
    } else { $windowSince = $null }
    if ($clock.Elapsed.TotalSeconds -ge $LimitSeconds) { $result = 190; break }
}
if ($result -ne 0) {
    try { $p.Kill(); [void]$p.WaitForExit(10000) } catch { }
    exit $result
}
if ($p.ExitCode -ge 0 -and $p.ExitCode -le 30) { exit (100 + $p.ExitCode) }
exit 193
