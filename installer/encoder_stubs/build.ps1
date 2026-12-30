# v4.0.2：PyAV 內附的 FFmpeg 會連到 libx264／libx265（別人的 GPL 程式，只用來編碼影片）。App 從不編碼影片，
# 所以安裝檔放這兩個空的替身，不放 x264／x265。需要 Visual Studio Build Tools（C++）。輸出在 build\encoder_stubs\。
$ErrorActionPreference = "Stop"
$root = Split-Path (Split-Path $PSScriptRoot -Parent) -Parent
$out = Join-Path $root "build\encoder_stubs"
$vswhere = Join-Path ${env:ProgramFiles(x86)} "Microsoft Visual Studio\Installer\vswhere.exe"
$vs = & $vswhere -latest -products * -requires Microsoft.VisualStudio.Component.VC.Tools.x86.x64 -property installationPath
if (-not $vs) { throw "Visual Studio Build Tools with C++ not found" }
New-Item -ItemType Directory -Force $out | Out-Null
$vcvars = Join-Path $vs "VC\Auxiliary\Build\vcvars64.bat"
$cmds = @("@call `"$vcvars`" >nul 2>nul", "@cd /d `"$out`"", "rc /nologo /fo version.res `"$PSScriptRoot\version.rc`" || exit /b 1")
foreach ($n in "no_x264", "no_x265") {
    $cmds += "cl /nologo /O2 /MT /LD /Brepro `"$PSScriptRoot\$n.c`" version.res /Fe:$n.dll /link /Brepro || exit /b 1"
}
$bat = Join-Path $out "build.bat"
Set-Content -Path $bat -Value $cmds -Encoding ascii
& cmd.exe /d /c "`"$bat`""
if ($LASTEXITCODE -ne 0) { throw "building the encoder placeholders failed" }
