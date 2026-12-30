param(
    [switch]$PatchOnly
)

$ErrorActionPreference = "Stop"
Set-Location (Split-Path $PSScriptRoot -Parent)

$iscc = Join-Path $env:LOCALAPPDATA "Programs\Inno Setup 6\ISCC.exe"
if (-not (Test-Path $iscc)) {
    throw "Inno Setup ISCC.exe not found at $iscc"
}

# 版號防呆：common.iss 的 MyAppVersion 必須等於 app\config.py 的 APP_VERSION，
# 否則會以舊版檔名覆寫 release\ 內已發布的安裝檔（v3.7.0 打包時發生過）
$appVer = ([regex]::Match((Get-Content app\config.py -Raw), 'APP_VERSION\s*=\s*"([^"]+)"')).Groups[1].Value
$issVer = ([regex]::Match((Get-Content "installer\common.iss" -Raw), '#define MyAppVersion "([^"]+)"')).Groups[1].Value
if ($issVer -ne $appVer) {
    throw "installer\common.iss MyAppVersion ($issVer) != APP_VERSION ($appVer); update it before building"
}

if (-not $PatchOnly) {
    & "$PSScriptRoot\encoder_stubs\build.ps1"
    .\.venv\Scripts\pyinstaller.exe --noconfirm --clean installer\EvoInterpreter.spec
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
    # v4.0.3：安裝檔裡的每個檔案都要有授權條文（app\licenses），缺一個就不打包
    .\.venv\Scripts\python.exe tools\collect_licenses.py --check dist\EvoInterpreter
    if ($LASTEXITCODE -ne 0) { throw "license texts are missing for bundled files; run tools\collect_licenses.py" }
    & $iscc "installer\setup.iss"
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
}

& $iscc "installer\setup_patch.iss"
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }

Get-ChildItem .\release\*.exe | Select-Object Name, Length, LastWriteTime
