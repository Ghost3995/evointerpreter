@echo off
chcp 65001 >nul
rem v3.47 real Teams meeting log: counts and delays only, never meeting text
tasklist /FI "IMAGENAME eq EvoInterpreter.exe" | find /I "EvoInterpreter.exe" >nul
if not errorlevel 1 (
  echo 譯活已經開著：請先在系統匣的譯活圖示按右鍵「結束」，再雙擊這個檔案。
  echo EvoInterpreter is already running: quit it from the tray icon first, then double-click this file again.
  pause
  exit /b 1
)
start "" "%~dp0EvoInterpreter.exe" --meeting-log
echo 已用「真會議效能紀錄」模式開啟譯活：照平常開會、開始翻譯即可。
echo 紀錄只有次數與秒數（不含會議內容），在：
echo %LOCALAPPDATA%\EvoInterpreter\logs\meeting_log_*.jsonl
echo （從 3.x 升級的電腦在 %LOCALAPPDATA%\TeamsLiveTranslator\logs）
echo 開完會用「回報問題」就會一起附上。
pause
