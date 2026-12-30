# 隔離測試安裝檔，不影響本機真實安裝與使用者的資料。只在螢幕鎖著時跑（會開真的視窗）。
#
#   powershell -NoProfile -ExecutionPolicy Bypass -File .\installer\test_install_isolated.ps1 -Kind Setup -Version 4.0.0
#   ... -Kind QuickUpdate -Version 4.0.1      （先裝同一版的完整安裝檔當基底：-BaseVersion 4.0.0）
#   ... -Kind Upgrade -Version 4.0.0          （先裝真的 3.70 完整檔＋3.75.1 更新檔，再用 4.0 一鍵升級）
#   ... -Kind Upgrade -OldSetup 3.24.1 -OldPatch "" -Manual  （3.74 以前不能一鍵更新：直接執行 4.0 安裝檔）
#   ... -Kind UpgradeFail -Version 4.0.0      （同上，但讓 4.0 開不起來：要自己移除並把 3.x 開回來）
#   4.x 更新 4.x（v4.0.5，#125；上一版用 -BaseVersion 4.0.4）：
#   ... -Kind Update                          （成功：換成新版並開起來，上一版清乾淨）
#   ... -Kind UpdateFail                      （新版開不起來：上一版一個檔案都不差地回來，並重新打開）
#   ... -Kind UpdateBroken -BreakFile "PySide6\Qt6Core.dll"  （新版少了關鍵檔案：同上，而且不會停在錯誤視窗；再用 python311.dll 跑一次）
#   ... -Kind UpdateStuck                     （新版開不起來，上一版又被占住放不回去：不打開不完整的程式；放手後再執行一次就恢復）
#   ... -Kind UpdateBlocked                   （裝到一半有檔案寫不進去：同上）
#   ... -Kind UpdateInterrupted               （上次裝到一半斷電，再執行一次又開不起來：同上）
#
# 做法：資料夾用環境變數 LOCALAPPDATA 換成暫存的；安裝目錄用 /DIR（3.x 的位置寫在登錄檔，4.0 安裝程式就找到測試的那份）。
# 會被動到的只有「開始」選單、釘選、桌面捷徑和兩個解除安裝機碼：先備份，測完逐一還原並比對（2026-12-03 實測 /NOICONS 擋不住完整安裝檔）。
param(
    [ValidateSet("Setup", "QuickUpdate", "Upgrade", "UpgradeFail", "Update", "UpdateFail", "UpdateBroken", "UpdateStuck", "UpdateBlocked", "UpdateInterrupted")][string]$Kind = "Setup",
    [Parameter(Mandatory = $true)][string]$Version,
    [string]$BaseVersion = "4.0.0",
    [string]$BreakFile = "PySide6\Qt6Core.dll",
    [string]$OldSetup = "3.70.0",
    [string]$OldPatch = "3.75.1",
    [switch]$Manual
)
$ErrorActionPreference = "Stop"
$proj = Split-Path $PSScriptRoot -Parent
$rel = Join-Path $proj "release"
$un = "HKCU\Software\Microsoft\Windows\CurrentVersion\Uninstall"
$keys = @{ old = "$un\{8F5E3B4A-4C91-4E2F-9A67-7C9D1B3E2F10}_is1"; new = "$un\{2C7A5E19-6B0D-4F3C-9E58-41D7A0B3C8F6}_is1" }
$realLocal = $env:LOCALAPPDATA
$realDirs = @("$realLocal\Programs\TeamsLiveTranslator", "$realLocal\Programs\EvoInterpreter") | Where-Object { Test-Path $_ }
$work = Join-Path $env:TEMP ("ei_install_test_" + [guid]::NewGuid().ToString("N").Substring(0, 8))
$newDir = Join-Path $work "new app"
$oldDir = Join-Path $work "old app"
$data = Join-Path $work "LocalAppData"
New-Item -ItemType Directory -Force "$work\lnk", $data | Out-Null

$lnkRoots = @("$env:APPDATA\Microsoft\Windows\Start Menu\Programs", [Environment]::GetFolderPath("Desktop"),
    "$env:APPDATA\Microsoft\Internet Explorer\Quick Launch\User Pinned")
function Get-Links { foreach ($r in $lnkRoots) { if (Test-Path $r) { Get-ChildItem $r -Recurse -Filter *.lnk -ErrorAction SilentlyContinue | Where-Object Name -match "Teams Live|TeamsLiveTranslator|EvoInterpreter" } } }
function Get-LinkState { ((Get-Links) | Sort-Object FullName | ForEach-Object { "$($_.FullName)|$((Get-FileHash $_.FullName).Hash)" }) -join "`n" }
function Get-RealState { ($realDirs | ForEach-Object { Get-ChildItem $_ -Recurse -File | Where-Object { $_.FullName -notmatch "__pycache__" } | ForEach-Object { "$($_.FullName)|$($_.Length)|$($_.LastWriteTimeUtc.Ticks)" } }) -join "`n" }
function Invoke-Reg([string[]]$a) { $o = $ErrorActionPreference; $ErrorActionPreference = "Continue"; & reg.exe @a 2>&1 | Out-Null; $c = $LASTEXITCODE; $ErrorActionPreference = $o; $c }
function Get-Running([string]$dir) { @(Get-Process EvoInterpreter, TeamsLiveTranslator, TeamsAudioCapture -ErrorAction SilentlyContinue | Where-Object { $_.Path -like "$dir\*" }) }
# 2026-12-23 出過事：QuickUpdate 先裝 4.0 當基底時，登錄檔還指著真的 3.75.1，4.0 就把它當成要升級的舊版移除了。
# 所以每次執行安裝程式之前都確認：兩個機碼都沒有指到測試資料夾以外的地方，不然就停。
function Assert-Isolated {
    foreach ($k in $keys.Values) {
        $p = Get-ItemProperty ("Registry::" + ($k -replace "^HKCU", "HKEY_CURRENT_USER")) -ErrorAction SilentlyContinue
        foreach ($v in @($p.InstallLocation, $p."Inno Setup: App Path")) {
            if ($v -and -not $v.StartsWith("$work\", [System.StringComparison]::OrdinalIgnoreCase)) { throw "停止：登錄檔還指著真的安裝 $v" }
        }
    }
}
function Install([string]$exe, [string]$dir, [string]$log, [string[]]$more, [scriptblock]$during) {
    if (-not (Test-Path $exe)) { throw "找不到 $exe" }
    Assert-Isolated
    $a = @("/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART", "/SP-", "/LOG=`"$work\$log`"") + $more
    if ($dir) { $a += "/DIR=`"$dir`"" }
    # 不用 -Wait：它會等到安裝程式開起來的 App 也關掉為止
    $p = Start-Process $exe -ArgumentList $a -PassThru; $null = $p.Handle; if ($during) { & $during $p | Out-Null }; $p.WaitForExit(); $p.ExitCode
}
function Get-Tree([string]$dir) { (Get-ChildItem $dir -Recurse -File | Where-Object { $_.FullName -notmatch "__pycache__" } | ForEach-Object { "$($_.FullName)|$($_.Length)" }) -join "`n" }
function Get-HashTree([string]$dir) { (Get-ChildItem $dir -Recurse -File | Where-Object { $_.FullName -notmatch "__pycache__" } | Sort-Object FullName | ForEach-Object { "$($_.FullName)|$((Get-FileHash $_.FullName).Hash)" }) -join "`n" }
function Get-Version([string]$dir) { (Select-String "$dir\_internal\app\config.py" -Pattern '^APP_VERSION').Line }

$r = [ordered]@{ kind = $Kind }
$had = @{}
foreach ($k in $keys.Keys) { $had[$k] = (Invoke-Reg @("export", $keys[$k], "$work\$k.reg", "/y")) -eq 0 }
$linkMap = @{}; $i = 0
foreach ($l in Get-Links) { $i++; $dst = "$work\lnk\$i.lnk"; Copy-Item $l.FullName $dst; $linkMap[$l.FullName] = $dst }
$linksBefore = Get-LinkState
$realBefore = Get-RealState
$realRunning = ($realDirs | ForEach-Object { (Get-Running $_).Id }) -join ","
try {
    $env:LOCALAPPDATA = $data
    # 任何安裝程式執行之前，先把真的 3.x／4.x 機碼拿開（測完還原）
    foreach ($k in $keys.Values) { Invoke-Reg @("delete", $k, "/f") | Out-Null }
    if ($Kind -like "Upgrade*") {
        $d = "$data\TeamsLiveTranslator"
        New-Item -ItemType Directory -Force "$d\transcripts" | Out-Null
        Set-Content "$d\transcripts\keep.txt" "keep me" -Encoding utf8
        $r.old_setup_exit = Install "$rel\TeamsLiveTranslator-Setup-v$OldSetup.exe" $oldDir "old_setup.log" @()
        if ($OldPatch) { $r.old_patch_exit = Install "$rel\TeamsLiveTranslator-QuickUpdate-v$OldPatch.exe" "" "old_patch.log" @() }
        $from = if ($OldPatch) { $OldPatch } else { $OldSetup }
        [string[]]$upArgs = @(); if (-not $Manual) { $upArgs = @("/UPDATEFROM=$from") }
        $r.old_version = Get-Version $oldDir
        # 開過一次 3.x：有真的設定檔，而且升級當下 App 是開著的
        Start-Process "$oldDir\TeamsLiveTranslator.exe" -WorkingDirectory $oldDir
        for ($n = 0; $n -lt 120 -and -not (Test-Path "$d\config.json"); $n++) { Start-Sleep -Milliseconds 500 }
        Start-Sleep 5
        $r.old_running_before = (Get-Running $oldDir).Count
        $cfgBefore = Get-Content "$d\config.json" -Raw | ConvertFrom-Json
        $oldTree = Get-Tree $oldDir
        if ($Kind -eq "UpgradeFail") { $env:EI_TEST_FAIL_CHECK = "1" }
        $t0 = Get-Date
        $r.exit = Install "$rel\EvoInterpreter-Setup-v$Version.exe" $newDir "install.log" $upArgs
        $r.seconds = [math]::Round(((Get-Date) - $t0).TotalSeconds)
        $env:EI_TEST_FAIL_CHECK = $null
        Start-Sleep 12
        $r.new_running = (Get-Running $newDir).Count
        $r.old_running_after = (Get-Running $oldDir).Count
        $r.old_exe_exists = Test-Path "$oldDir\TeamsLiveTranslator.exe"
        $r.new_exe_exists = Test-Path "$newDir\EvoInterpreter.exe"
        $r.old_files_unchanged = (Test-Path $oldDir) -and ((Get-Tree $oldDir) -eq $oldTree)
        $r.leftover_old_files = if (Test-Path $oldDir) { @(Get-ChildItem $oldDir -Recurse -File).Count } else { 0 }
        $r.transcript_kept = (Get-Content "$d\transcripts\keep.txt" -Raw).Trim() -eq "keep me"
        $cfgAfter = Get-Content "$d\config.json" -Raw | ConvertFrom-Json
        $r.settings_lost = @($cfgBefore.PSObject.Properties.Name | Where-Object { $_ -notin $cfgAfter.PSObject.Properties.Name }) -join ","
        $r.new_data_folder_created = Test-Path "$data\EvoInterpreter"
        $r.cuda_files = @(Get-ChildItem "$d\offline_models\cuda12" -Filter *.dll -ErrorAction SilentlyContinue).Count
        $r.old_uninstall_key = (Invoke-Reg @("query", $keys.old)) -eq 0
        $r.new_uninstall_key = (Invoke-Reg @("query", $keys.new)) -eq 0
        $r.links = (Get-Links | ForEach-Object { $_.Name }) -join ", "
        $r.log = ((Select-String "$d\logs\translator.log" -Pattern "closed by the installer|did not end normally" -ErrorAction SilentlyContinue).Line | Select-Object -Last 2) -join " | "
    }
    elseif ($Kind -like "Update*") {
        $d = "$data\EvoInterpreter"
        New-Item -ItemType Directory -Force "$d\transcripts" | Out-Null
        Set-Content "$d\transcripts\keep.txt" "keep me" -Encoding utf8
        $r.base_exit = Install "$rel\EvoInterpreter-Setup-v$BaseVersion.exe" $newDir "base.log" @()
        $r.base_version = Get-Version $newDir
        Set-Content "$newDir\my own file.txt" "not ours" -Encoding utf8
        # 開過一次：有真的設定檔，而且更新當下 App 是開著的
        Start-Process "$newDir\EvoInterpreter.exe" -WorkingDirectory $newDir
        for ($n = 0; $n -lt 120 -and -not (Test-Path "$d\config.json"); $n++) { Start-Sleep -Milliseconds 500 }
        Start-Sleep 5
        $r.base_running_before = (Get-Running $newDir).Count
        $cfgBefore = Get-Content "$d\config.json" -Raw | ConvertFrom-Json
        $treeBefore = Get-HashTree $newDir
        Invoke-Reg @("export", $keys.new, "$work\base_key.reg", "/y") | Out-Null
        $linksBase = (Get-Links | ForEach-Object { $_.Name } | Sort-Object) -join ", "
        if ($Kind -eq "UpdateInterrupted") {
            # 停在最糟的地方：上一版已經移開，新版只裝了一點點
            Get-Running $newDir | Stop-Process -Force; Start-Sleep 2
            New-Item -ItemType Directory "$newDir\_previous" | Out-Null
            Set-Content "$newDir\_previous\restore.txt" "x"
            Copy-Item "$work\base_key.reg" "$newDir\_previous\uninstall.reg"
            foreach ($i in "_internal", "EvoInterpreter.exe", "unins000.exe", "unins000.dat") { Move-Item "$newDir\$i" "$newDir\_previous\$i" }
            New-Item -ItemType Directory "$newDir\_internal\app" | Out-Null
            Set-Content "$newDir\_internal\app\config.py" "half"
        }
        $during = $null
        if ($Kind -eq "UpdateBlocked") {
            # 上一版一移開就占住一個還沒裝到的檔案；安裝程式放棄、開始收拾時才放手
            $during = {
                param($p)
                while (-not $p.HasExited -and -not (Test-Path "$newDir\_previous\MeetingPerfLog.cmd")) { Start-Sleep -Milliseconds 20 }
                $fs = [IO.File]::Open("$newDir\MeetingPerfLog.cmd", "OpenOrCreate", "ReadWrite", "None")
                while (-not $p.HasExited -and -not (Select-String "$work\install.log" -Pattern "Rolling back changes" -Quiet -ErrorAction SilentlyContinue)) { Start-Sleep -Milliseconds 500 }
                Start-Sleep 3
                $fs.Dispose()
            }
        }
        if ($Kind -eq "UpdateBroken") {
            # 最後一個檔案裝好就刪掉一個關鍵檔案，趕在檢查之前
            $during = {
                param($p)
                while (-not $p.HasExited -and -not ((Test-Path "$newDir\_previous\unins000.dat") -and (Test-Path "$newDir\LICENSE-EXCEPTION.md"))) { Start-Sleep -Milliseconds 10 }
                [IO.File]::Delete("$newDir\_internal\$BreakFile")
                $script:broke = -not (Test-Path "$newDir\_internal\$BreakFile")
            }
        }
        if ($Kind -eq "UpdateStuck") {
            $during = {
                param($p)
                while (-not $p.HasExited -and -not (Test-Path "$newDir\_previous\unins000.dat")) { Start-Sleep -Milliseconds 20 }
                $fs = [IO.File]::Open("$newDir\_previous\_internal\base_library.zip", "Open", "Read", "ReadWrite")
                $p.WaitForExit()
                $fs.Dispose()
            }
        }
        if ($Kind -in "UpdateFail", "UpdateInterrupted", "UpdateStuck") { $env:EI_TEST_FAIL_CHECK = "1" }
        $t0 = Get-Date
        $r.exit = Install "$rel\EvoInterpreter-Setup-v$Version.exe" "" "install.log" @("/UPDATEFROM=$BaseVersion") $during
        $r.seconds = [math]::Round(((Get-Date) - $t0).TotalSeconds)
        if ($Kind -eq "UpdateStuck") {
            Start-Sleep 5
            $r.stuck_running = (Get-Running $newDir).Count
            $r.stuck_marker_kept = Test-Path "$newDir\_previous\restore.txt"
            $r.second_exit = Install "$rel\EvoInterpreter-Setup-v$Version.exe" $newDir "install2.log" @("/UPDATEFROM=$BaseVersion")
        }
        $env:EI_TEST_FAIL_CHECK = $null
        if ($Kind -eq "UpdateBroken") { $r.deleted = "$BreakFile $broke"; $r.check = ((Select-String "$work\install.log" -Pattern "check_start exit code|--install-check exit code").Line | ForEach-Object { $_.Substring(26) }) -join " | " }
        Start-Sleep 12
        $r.running_after = (Get-Running $newDir).Count
        $r.version_after = Get-Version $newDir
        $r.windows_app_list_version = (Get-ItemProperty ("Registry::" + ($keys.new -replace "^HKCU", "HKEY_CURRENT_USER")) -ErrorAction SilentlyContinue).DisplayVersion
        if ($Kind -ne "Update") {
            $treeAfter = Get-HashTree $newDir
            $r.previous_files_identical = $treeAfter -eq $treeBefore
            if (-not $r.previous_files_identical) { $r.differences = (Compare-Object ($treeBefore -split "`n") ($treeAfter -split "`n") | Select-Object -First 5 | ForEach-Object { "$($_.SideIndicator) $($_.InputObject)" }) -join " ; " }
            Invoke-Reg @("export", $keys.new, "$work\base_key_after.reg", "/y") | Out-Null
            $r.previous_key_identical = (Get-FileHash "$work\base_key.reg").Hash -eq (Get-FileHash "$work\base_key_after.reg").Hash
            $r.failed_note = Get-Content "$d\logs\update_failed.txt" -ErrorAction SilentlyContinue
        }
        $r.leftover_folders = @(Get-ChildItem $newDir -Directory | Where-Object Name -match "^_previous|^_remove").Count
        $r.other_file_kept = Test-Path "$newDir\my own file.txt"
        $r.transcript_kept = (Get-Content "$d\transcripts\keep.txt" -Raw).Trim() -eq "keep me"
        $cfgAfter = Get-Content "$d\config.json" -Raw | ConvertFrom-Json
        $r.settings_lost = @($cfgBefore.PSObject.Properties.Name | Where-Object { $_ -notin $cfgAfter.PSObject.Properties.Name }) -join ","
        $r.shortcuts_same = $linksBase -eq ((Get-Links | ForEach-Object { $_.Name } | Sort-Object) -join ", ")
        $r.log = ((Select-String "$d\logs\translator.log" -Pattern "closed by the installer|did not end normally" -ErrorAction SilentlyContinue).Line | Select-Object -Last 2) -join " | "
        Get-Running $newDir | Stop-Process -Force; Start-Sleep 2
        $r.uninstall_exit = (Start-Process "$newDir\unins000.exe" -ArgumentList "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART" -Wait -PassThru).ExitCode
        Start-Sleep 3
        $r.left_after_uninstall = (Get-ChildItem $newDir -Recurse -File -ErrorAction SilentlyContinue | Select-Object -First 4 | ForEach-Object { $_.FullName.Substring($newDir.Length + 1) }) -join ", "
    }
    else {
        if ($Kind -eq "QuickUpdate") { $r.base_exit = Install "$rel\EvoInterpreter-Setup-v$BaseVersion.exe" $newDir "base.log" @() }
        $dirArg = if ($Kind -eq "Setup") { $newDir } else { "" }
        $t0 = Get-Date
        $r.exit = Install "$rel\EvoInterpreter-$Kind-v$Version.exe" $dirArg "install.log" @()
        $r.seconds = [math]::Round(((Get-Date) - $t0).TotalSeconds)
    }
    if (Test-Path "$newDir\_internal\app\config.py") {
        $r.installed_version = Get-Version $newDir
        $src = Get-ChildItem "$proj\app" -Recurse -File | Where-Object { $_.FullName -notmatch "__pycache__" } | ForEach-Object { $_.FullName.Substring($proj.Length + 5) + "|" + (Get-FileHash $_.FullName).Hash }
        $dst = Get-ChildItem "$newDir\_internal\app" -Recurse -File | Where-Object { $_.FullName -notmatch "__pycache__" } | ForEach-Object { $_.FullName.Substring("$newDir\_internal\app".Length + 1) + "|" + (Get-FileHash $_.FullName).Hash }
        $r.app_files_identical_to_source = -not (Compare-Object $src $dst)
        $r.install_check = (Start-Process "$newDir\EvoInterpreter.exe" -ArgumentList "--install-check" -Wait -PassThru).ExitCode
    }
}
catch { $r.error = "$_" }
finally {
    foreach ($p in (Get-Running $work)) { Stop-Process -Id $p.Id -Force -ErrorAction SilentlyContinue }
    $env:LOCALAPPDATA = $realLocal
    foreach ($k in $keys.Keys) {
        Invoke-Reg @("delete", $keys[$k], "/f") | Out-Null
        if ($had[$k]) {
            Invoke-Reg @("import", "$work\$k.reg") | Out-Null
            Invoke-Reg @("export", $keys[$k], "$work\$k.after.reg", "/y") | Out-Null
            $r["key_${k}_restored"] = (Get-FileHash "$work\$k.reg").Hash -eq (Get-FileHash "$work\$k.after.reg").Hash
        }
    }
    foreach ($l in Get-Links) { if (-not $linkMap.ContainsKey($l.FullName)) { $dir = $l.DirectoryName; Remove-Item $l.FullName -Force; if ($dir -match "EvoInterpreter$" -and -not (Get-ChildItem $dir)) { Remove-Item $dir } } }
    foreach ($k in $linkMap.Keys) { New-Item -ItemType Directory -Force (Split-Path $k) | Out-Null; Copy-Item $linkMap[$k] $k -Force }
    $r.shortcuts_restored = $linksBefore -eq (Get-LinkState)
    $r.real_install_unchanged = $realBefore -eq (Get-RealState)
    $r.real_app_same_process = $realRunning -eq (($realDirs | ForEach-Object { (Get-Running $_).Id }) -join ",")
    $logDir = Join-Path $proj "tests\_artifacts\install_test"
    New-Item -ItemType Directory -Force $logDir | Out-Null
    Copy-Item "$work\*.log" $logDir -Force -ErrorAction SilentlyContinue
    Start-Sleep 2
    Remove-Item $work -Recurse -Force -ErrorAction SilentlyContinue
    $r.sandbox_removed = -not (Test-Path $work)
    $r.GetEnumerator() | ForEach-Object { "{0,-32} {1}" -f $_.Key, $_.Value }
}
if ($r.error -or -not $r.real_install_unchanged) { "ISOLATION_FAILED: 測試中止，或真的安裝被動到了"; exit 1 }
