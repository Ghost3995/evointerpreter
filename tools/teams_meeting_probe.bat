@echo off
chcp 65001 >nul
cd /d "%~dp0.."
echo ============================================================
echo  Teams 會議實測（v3.9.0）
echo  1. 請在開會中執行，並先在 Teams 開啟「即時字幕」
echo     （會議工具列 … 更多 → 語言與語音 → 開啟即時字幕）
echo  2. 開發版會自動開始翻譯，並記錄 Teams 畫面結構 2 分鐘，時間到自動關閉
echo  3. 結果只存在本機 tests\_artifacts\teams_probe_*（不會上傳；含與會者姓名，分析完可刪）
echo  4. 探測用的設定只套用在暫時副本，不會改動你的 config.json
echo ============================================================
echo  這次實測用哪種收音模式？（只套用在暫時副本）
echo    1 = Teams 專屬音訊（只收 Teams 通話聲音，不收音樂）
echo    2 = 雙向對話（耳機＝對方、麥克風＝我，會顯示你的名字）
echo    3 = 沿用目前設定
choice /c 123 /n /m "請按 1、2 或 3："
set MODE=
if errorlevel 3 goto run
if errorlevel 2 (
  set MODE=--audio-mode two_way
  goto run
)
set MODE=--audio-mode teams_process
:run
".venv\Scripts\python.exe" tools\teams_meeting_probe.py --seconds 120 --interval 0.5 %MODE%
echo.
pause
