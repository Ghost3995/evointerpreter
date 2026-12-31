# 3.39.1 之後每一版改了什麼（給「回到穩定基準」用）

**v3.39.1** 是長期使用確認最穩的版本。git 標籤 **`stable-base-3.39.1`** 指在它上面（跟 `v3.39.1` 同一個 commit，沒有改任何東西）。
如果之後的版本不好用，可以從這個標籤開新分支做 4.0，再從下面的清單逐項挑要搬回去的修正。

每版發布後都要更新這份清單（CLAUDE.md 有寫）。

公開的 repo 從 4.0.9 開始，沒有更早的 commit 和標籤；下面的 git 指令要在維護者自己的完整歷史裡才能用。

## 怎麼用

- 從基準開分支：`git switch -c base-4.0 stable-base-3.39.1`
- 搬一個修正：找到那一版的 commit（`git log --oneline v3.39.1..master`），`git cherry-pick <commit>` 或只拿相關檔案；每個修正都有自己的測試檔，搬過去要連測試一起搬，並在基準上確認「沒搬之前測試失敗、搬了之後通過」。
- 每一項都標了類型：**修 bug**（3.39.1 本身有的問題）、**新功能**（3.39.1 沒有，不搬也不會壞）、**行為改變**（3.39.1 已有的功能改了做法或預設值，最可能讓人覺得「改壞」的就是這類）、**只有工具或文件**（App 不受影響）。

## 設定檔相容性（降版要注意）

| 版本 | CONFIG_VERSION | 升級時做的事 |
| --- | --- | --- |
| 3.39.1（基準） | 16 | — |
| 3.43 起 | 17 | 「逐段定稿」改成預設關，升級時關一次 |
| 4.0.3 起 | 18 | API 金鑰每一家各存一把（降版時目前那一家的照常可用）；官方停用的雲端預設模型換成現行的 |

- 3.39.1 讀到 17 版的設定檔：不認得的欄位會略過，不會壞；只是已經關掉的「逐段定稿」會維持關（跟 3.43 起一樣）。
- 新版本新增的使用者資料檔（`vocab_book.json`、`logs/perf.jsonl`、`logs/running.marker`、`logs/meeting_log_*.jsonl`）3.39.1 不會讀，留著無害。
- API 金鑰從 3.22 起就是 DPAPI 加密，3.39.1 讀得到，不用重填。

## 逐版清單

| 版本 | 日期 | 類型 | 內容 | 問題清單 | 測試 |
| --- | --- | --- | --- | --- | --- |
| 4.0.0 | 2026-12-24（試用版，沒有公開） | 行為改變＋新功能 | 改名譯活 EvoInterpreter（新的安裝資料夾與識別碼；從 3.x 升級的人沿用原本的資料夾、設定和模型）；NVIDIA 元件不再包在安裝檔裡，按了才下載（完整安裝檔 802 → 202 MB），沒下載時用 CPU，從 3.x 升級的電腦直接沿用；安裝程式確認 4.0 開得起來才移除 3.x，失敗就把 3.x 開回來；贊助視窗；授權 GPL-3.0；預設詞彙表不再帶公司名稱（已經在用的人不變）；修 bug：同一個人講話不再被當成換人切碎、預覽出現過的字定稿不再不見（#107；代價：英文快速搶話時換人切得比較少）；真實 Teams 會議抓得到講者名字（#106：讀畫面的功能開不成會重試並記錄、字幕一次讀完、字幕在變的 Teams 視窗優先、字幕晚 5 秒內到會補上名字；尚未在真實會議驗證） | #106、#107 | `tests/test_400.py`、`tests/test_split_verify.py`、`tests/test_names_106.py` |
| 4.0.1 | 2026-12-24（試用版，沒有公開） | 修 bug | 換人切開而且上一句的定稿是空的時，上一張卡只留切點之前聽到的話，不再重複出現下一位的話（4.0.0 的 #107 修正帶來的）。授權文件照實寫出安裝檔裡的 NVIDIA cuDNN 載入器、Intel OpenMP 和 Intel oneMKL，並附上條文（`app\licenses`） | — | `tests/test_split_verify.py`（C7–C10）、`tests/test_third_party_notices.py` |
| 4.0.2 | 未發布 | 只有打包 | 安裝檔不再含 x264／x265（GPL，只用來編碼影片，App 用不到），換成同名的空檔案；讀影片聲音的結果不變。GPL 附加條款補上：Intel、NVIDIA 元件的條款不准逆向工程 | — | `tests/test_402.py` |
| 4.0.3 | 2026-12-25（試用版，沒有公開） | 修 bug＋行為改變 | 公開前清查的 15 項：停用的雲端預設模型換新並自動改舊設定；API 金鑰一家一把；同時只開一個 EI；第一次下載語音模型看得到大小與進度、失敗可再試一次；新安裝翻成介面語言、詞彙表是空的（製造業詞彙改成一鍵加入）；漏翻的介面文字補齊 10 種語言；回報預覽列出每個檔、有空格的使用者名稱也遮；智慧自動跳過沒開的本機位址；較舊的 Windows 10 說清楚要用系統音訊；每個元件附授權全文；拿掉用不到的 GPL Qt 模組；README 補未簽章與 SHA-256 說明 | #108–#119 | `test_403`、`test_i18n_scan` |
| 4.0.4 | 2026-12-25（試用版，沒有公開） | 修 bug | 錄音小程式重編，不再帶開發電腦的路徑，打包時檢查每個檔案；先貼金鑰再改網址時金鑰歸到對的那一家；「參數 deprecated」不再說成模型停用 | #120–#122 | `test_403` |
| 4.0.5 | 2026-12-25（試用版，沒有公開） | 修 bug | Groq 網址下先貼 sk- 金鑰再改網址，金鑰留著、Groq 那把不被蓋掉；帶反斜線引號的「模型停用」訊息認得出來；4.x 更新後開不起來、裝到一半失敗或斷電，自動退回上一版並說明 | #123–#126 | `test_403`、`test_405`、`test_install_isolated.ps1 -Kind Update*` |
| 4.0.6 | 2026-12-26（試用版，沒有公開） | 修 bug | 公司政策限制 PowerShell 的電腦，更新時不會再把好的新版當成開不起來而退回。設定檔壞掉、換成預設值時，翻譯先只用這台電腦上的（以前是智慧自動，可能會上網），主畫面會說明。約 10 個模組的紀錄以前沒寫進 `translator.log`，現在都有 | #127–#129 | `test_405`、`test_406` |
| 4.0.11 | 2026-12-31 | 修 bug＋新功能 | 泰文辨識比較準：同一個詞再出現不會被寫錯（公開語料 39 句，large-v3-turbo 錯字率 14.7% → 11.1%；只有 small 以上的模型改，base 維持原樣；沒有人講話時冒出的字沒有變多）；用內顯辨識時，泰文整句不見的情況少了很多（公開語料 44 句：small 從 11 句降到 1 句，base 從 18 句降到 7 句）；用雲端辨識並帶詞彙表時，正常的泰文長句不再被當成重複而丟掉（只用模擬測過，沒有用真的雲端服務）；泰文每句定稿快 0.4 秒。新增阿拉伯文：來源與目標、AI 離線翻譯、離線包（按了才下載）、線上翻譯，字幕、分享視窗、字幕檔、Word 都由右到左；沒有人講話時冒出的「請訂閱頻道」會丟掉；阿拉伯文、泰文遇到 small 以下的語音模型時提醒一次聽不準（公開語料：阿拉伯文 base 錯 48%、small 錯 31%、large-v3-turbo 錯 12%） | #138–#140 | `tests/test_thai_asr.py`、`tests/test_arabic.py` |
| 4.0.10 | 2026-12-30 | 新功能＋修 bug＋行為改變 | 📦 離線包每一包多了「停用／啟用」：停用後檔案留著，離線翻譯和智慧自動都不用它，按「啟用」就能再用，不必重新下載。停用 7B 或 1.8B 從下一句生效（停用 1.8B 時 7B 也暫停），顯示卡與內顯加速包下次按開始才生效；停用加速包後 CPU 要多下載語音模型時會先問。修 bug：智慧自動用這台電腦翻簡報中英對照時，AI 離線翻譯還在啟動、逾時或某一段翻不合格，文字會沒問就送到線上翻譯；現在同意之前一個字都不送。按過「強制中斷」後，到下次按開始之前，中英對照、影片字幕、框選翻譯和快速回話不再是空白。**行為改變**：中英對照在這台電腦上翻不出來的段落，檔案裡會寫「（翻譯失敗…）」，做好的通知會說有幾段，不再悄悄改用線上翻譯補上。 | #136、#137 | `tests/test_pack_switch.py`；CONFIG_VERSION 不變 |
| 4.0.9 | 2026-12-30（第一個公開版） | 修 bug | 鎖定 Teams 會議視窗或選 Teams 專屬時收得到聲音：Windows 不讓別的程式單獨擷取通話的聲音，發現這種情況就改收 Teams 用的播放裝置，別的程式單獨出聲的時段換成無聲（Teams 有人講話的同時也在播的聲音會一起收進來）。會議一開始就讀得到字幕上的名字，不再先卡在「輔助字幕」按鈕 60 秒。還沒有名字的講者只講了「好。」「沒問題」這種短句，說完約 5 秒會先顯示字幕上的名字，之後的長句配到別的名字就改掉。按開始後會自動到每個 Teams 視窗找字幕，主視窗在前面、字幕晚一點才開也讀得到名字，不必鎖定會議視窗 | #132–#135 | `test_409`（A–D）、`test_teams_audio_target` C、`test_names_106` B0 |
| 4.0.8 | 2026-12-27（試用版，沒有公開） | 調整 | 贊助視窗的街口、支付寶掃碼圖中間改成譯活圖示，條碼內容不變。程式註解、測試和說明裡的範例型號改成虛構的，功能不變。關於頁、README、附加條款和安裝檔加上著作權行 | — | `test_400` G9–G11 |
| 4.0.7 | 2026-12-26（試用版，沒有公開） | 修 bug | 設定檔壞掉後把首次設定精靈按 X 關掉，下次開啟再做完精靈，翻譯不再變回可能上網的智慧自動；自己選過翻譯方式的人也一樣。PowerShell 受限的電腦，新版少了關鍵檔案時直接退回上一版，不會停在錯誤視窗 | #130、#131 | `test_406`、`test_405` |
| 3.75.1 | 2026-12-23 | 修正 | 一鍵更新：安裝程式啟動後到關掉 EI 之間，開始監聽（含會議自動開始）和開設定先擋住並說明，安裝沒做完就恢復；正在啟動監聽時也不安裝；下載好的安裝檔不見了（被防毒移走）會說要重新下載。`app/signed_update.py`、`app/update_dialog.py`、`app/ui_overlay.py` | 無（3.75.0 複查時提出，不擋發布） | `tests/test_375.py` D21、E9；CONFIG_VERSION 17 不變 |
| 3.75.0 | 2026-12-23 | 新功能＋修 bug（3.39.1 也有） | 過渡版：之後能在程式裡一鍵更新到 4.0。檢查更新先看新 repo 有沒有簽章過的新版，按「下載並更新」才下載（可取消、可續傳），核對簽章、大小、SHA-256 都對才安裝，裝好自動重新開啟；監聽或製作影片字幕時不更新；新 repo 還沒公開時和以前一樣。#104 設定檔被別的程式鎖住、讀不到的那一次，只用這台電腦上的翻譯，文字不送到網路（以前用預設的智慧自動，可能送到線上翻譯）。#105 設定檔被別的編輯器存成帶 BOM 的 UTF-8 不再當成壞掉。CONFIG_VERSION 不變（17）。`app/signed_update.py`、`app/self_update.py`、`app/update_dialog.py`（新） | #104–#105 | `tests/test_375.py`；CONFIG_VERSION 17 不變 |
| 3.74.0 | 2026-12-22 | 修 bug（3.39.1 也有） | 4.0 前複查找到的兩個問題。#102 開啟時資料檔被別的程式鎖住：以前當成壞掉，之後存檔把設定、糾正記憶、生詞本、視窗位置蓋成預設值／空的；現在先等一下，還是讀不到就不寫回（設定檔會通知，糾正記憶與生詞本讀得到時併好再寫），搬家包讀不到就不匯入／不匯出並說明；升級時寫不進去也不再換成預設值。#103 智慧自動還有別的翻譯可用時不再顯示翻譯失敗：剛試過的 AI 離線翻譯不算進備援、還在啟動時定稿等它、本機 LLM 回到一半斷線或回覆讀不懂也接備援；指定 LM Studio／Ollama 照舊不換來源。開啟時的系統匣通知照介面語言。`app/safe_file.py`（新）、`app/config.py`、`app/learning.py`、`app/vocab_book.py`、`app/window_memory.py`、`app/team_pack.py`、`app/translator.py`、`app/offline_nmt.py`、`app/entry.py` | #102–#103 | `tests/test_374.py`；CONFIG_VERSION 17 不變 |
| 3.73.0 | 2026-12-19 | 修正 | 3.72.0 檢查報告的修正。#91 英文介面「Chat | 公司名 | …」與日文、韓文等聊天頁：聊天頁第二段是租用戶／組織名、email 或不像人名就不當一對一對象，各語言的聊天分頁名都認得；#92 影音標題漏判：英文關鍵字允許複數（Podcasts）、加 Spotify 與 TEDx（只看開頭）、live 要整字且同時有直播台特徵（CNN Live TV、NHK WORLD-JAPAN Live）；#93 3.72 新加的 3 句介面字補齊 9 種語言，test_340 新規則：凍結清單外缺一句就失敗；#94 講者監看的「Teams 在用麥克風＝通話中」要連續 4 秒才算（裝置測試、會前預覽不算）；#96 法／西／葡文在 100 % 縮放螢幕上詞彙表按鈕被截字 → 會前備詞自己一排；#97 一般模式開窗停在工具列還沒排好時的高度（存 340 開出約 615，切模式還存回去）→ 排好後回到存的高度。測試工具：#95 測試視窗搬到 100 % 的外接螢幕時大小照 DPI 換算（17 支真視窗測試紅燈的主因）、看不見的視窗不搬；run_all 已知失敗清單（KNOWN_FAILURES，要原因與負責人）、每支真視窗測試前再確認鎖螢幕；沒鎖螢幕模式的防打擾替身（不搶焦點、不動游標、不送鍵鼠、不拿走快捷鍵）與前後檢查（input_watch）；沒鎖螢幕時真視窗開在測試用螢幕；鎖著跑時讓螢幕保持亮著（關掉時 Qt 不畫、不排版，測試會紅）、一解鎖就停掉；#98 已安裝的 TLT 正在監聽時不跑會切換播放裝置、播測試音的實機段。#99 live 標題只認「電視台名＋Live」、複數只給 podcast（world、news、Teds、slacks 等不再誤判）；#100 Teams 標題帳號 email 的前一段就是租用戶，不靠名稱像不像公司；#101 test_367 用了不存在的翻譯引擎名稱，結果取決於 LM Studio 有沒有開。`app/uia_speakers.py`、`app/ui_overlay.py`、`app/qml/SubtitleOverlay.qml`、`app/i18n_{ja,ko,vi,th,id,es,de,fr,pt}.json`、`tools/i18n_hand.tsv`；測試工具 `tests/qt_test_screen.py`、`tests/run_all.py`、`tests/input_watch.py` | #91–#101 | `tests/test_373.py`、`tests/test_340.py`、`tests/test_test_screen.py`、`tests/test_372_teams_pick.py` |
| 3.72.0 | 2026-12-16 | 修正 | #87 開 Teams 會議抓不到講者名字：Teams 的聲音（WebView2 孫行程、modulehost）算給 Teams 視窗，一輪只拍一次行程快照（音量查詢 38 → 5.5 ms）；Teams 在用麥克風（通話中）時會議視窗優先；來源切換與會議中名字來源次數有紀錄。#88 瀏覽器標題英文關鍵字要整個字對到（Started 不是 TED）；#89 一般程式（Outlook…）的標題／畫面字不當講者、不在背景截圖 OCR；#90 Teams 標題的公司名稱不是一對一對象、通話中聊天頁的對象不當講者。靈敏度「高」開會中提示一次可改成「中」（按了才改）。#86 防禦：切穿透／置頂、拉邊框失敗、螢幕重排後讀回視窗樣式，不一致就重套並記前後旗標（根因未定）。`app/audio_sessions.py`、`app/uia_speakers.py`、`app/pipeline.py`、`app/ui_overlay.py`、`app/entry.py`、`app/config.py`、`app/i18n_en.json`；工具 `tools/uia_poll_bench.py` | #87–#90（#86 仍開著） | `tests/test_372_teams_pick.py`、`tests/test_372_window_style.py`、`tests/test_327.py` |
| 3.71.1 | 2026-12-16 | 修正 | #83 螢幕關閉／喚醒、外接螢幕拔插後主視窗整個放大（Qt 留著別台螢幕的縮放比例）：螢幕事件合併後比對 Windows 說的螢幕與縮放，走切模式同一條路重新套用；位置一起存螢幕名。#84 來源自動偵測時短句不改標題列語言；#85 一句翻譯失敗的警告下一句翻好就拿掉；#86 滑鼠穿透／拉邊框卡住：先加診斷紀錄（還沒修）。新增測試層 L7 螢幕排列與縮放。工具：測試視窗一律開在測試用螢幕，有人用電腦時不開真視窗，鎖螢幕時自動跑會開視窗的測試、解鎖就停（`tests/qt_test_screen.py`、`tests/run_when_locked.py`）。`app/screen_sync.py`、`app/ui_overlay.py`、`app/config.py`、`app/team_pack.py`、`app/qml/SubtitleOverlay.qml` | #83–#86 | `tests/test_3711.py`、`tests/test_test_screen.py` |
| 3.71.0 | 2026-12-15 | 新功能＋修正 | 設定「翻譯中不讓電腦睡眠、螢幕不關閉」（預設關，只在監聽中）；#82 安裝程式關掉開著的 TLT 後，下次啟動不再誤報「可能閃退」（安裝程式先留紙條、Windows 關機當正常結束、只有真的有閃退紀錄才說閃退）。`app/keep_awake.py`、`app/diagnostics.py`、`app/ui_overlay.py`、`app/config.py`、`installer/close_tlt.ps1`、`installer/setup*.iss`、10 語言表 | #82 | `tests/test_371.py` |
| 3.70.0 | 2026-12-13 | 新功能＋修正 | 回報包：系統匣「📤 存試用回饋包」、回報包附只有數字的試用摘要、公開門檻工具讀收到的回報包；#81 門檻 (3) 讀錯欄位；打包清單列出 app/ 用到的模組。`app/trial_summary.py`、`app/feedback.py`、`app/report_dialog.py`、`app/ui_overlay.py`、`launcher.py`、`tools/public_readiness.py`、10 語言表 | #81 | `tests/test_370.py` |
| 3.69.0 | 2026-12-12 | 新功能 | 「關於與支持」顯示這台電腦的穩定紀錄（`app/stability.py`）；公開門檻報告加 bug 清單反思；歷史掃描認得 3.64 測試的假金鑰。`app/ui_overlay.py`、`tools/public_readiness.py`、`tools/secret_scan.py`、12 語言表 | — | `tests/test_369.py` |
| 3.68.0 | 2026-12-12 | 新功能 | 生詞本：間隔複習（今天該複習幾個）、🔊 用本機英文語音念單字和例句（只從自己的喇叭）、匯出 Anki 帶例句。`app/vocab_book.py`、`app/vocab_dialog.py`、`app/voice_out.py`、`app/ui_overlay.py`、12 語言表 | — | `tests/test_368.py` |
| 3.67.0 | 2026-12-12 | 行為改變 | 啟動加快：模型已在電腦上就不連 Hugging Face、小模型跟辨識模型同時載、載畫面時就開始準備（就緒 7.0 → 5.4 秒）。`app/vad_asr.py`、`app/pipeline.py`、`app/entry.py`、`tools/startup_idle_bench.py` | — | `tests/test_367.py` |
| 3.66.0 | 2026-12-12 | 新功能 | 影片字幕工作室：翻完在雙語表格校對、同一個錯字全部一起改、存回 .srt 與逐字稿、改過的字記進糾正記憶；字幕檔格式三選一。`app/subtitle_review.py`、`app/video_subs.py`、`app/video_subs_dialog.py` | — | `tests/test_366.py` |
| 3.65.0 | 2026-12-12 | 行為改變＋修正 | 會議的「語者 N」重用被併掉的號碼（4 人的會議不再編到語者 60）；低／中靈敏度開新語者要 ≥ 1.6 秒、小語者早點回收（高不變）。`app/speaker_id.py`；`tools/spk_bench.py --fresh` | #80 | `tests/test_365.py` |
| 3.64.0 | 2026-12-12 | 新功能＋修正 | 團隊詞彙包（設定 → 專業詞彙表分享／匯入，自己的寫法優先、加在後面）；系統匣「🚚 搬到新電腦」（設定、詞彙表、糾正記憶、生詞本；API 金鑰不帶走）。修 #79 泰文大字設定頁要左右捲。`app/team_pack.py`、`app/team_pack_dialog.py` | #79 | `tests/test_364.py` |
| 3.62.0 | 2026-12-12 | 新功能 | 逐字稿中心「💬 問這場會議」：用已設定的大型語言模型回答，附出處句，點了跳到那句；沒有模型或雲端不同意時用關鍵字找。`app/meeting_qa.py`、`TranscriptCenter.ask_current`；工具 `tools/meeting_qa_check.py` | — | `tests/test_362.py` |
| 3.61.0 | 2026-12-12 | 問題修正＋新功能 | 設定視窗在德文、英文、泰文、日文…不用再左右捲（長勾選框自動換行、放不下的列換行、快捷鍵頁可捲動）；開著的視窗在兩個非中文語言之間切換會重翻；泰文、日文 3 句翻壞的長句修正（回譯檢查找出）；新配色「高對比黑」「高對比白」，北歐霜白辨識中原文顏色加深。`i18n_qt`、`SettingsDialog._fit_texts`、`SKIN_PRESETS`；工具 `tools/settings_layout_probe.py`、`tools/i18n_backcheck.py` | #77 #78 | `tests/test_361.py` |
| 3.60.0 | 2026-12-12 | 新功能＋問題修正 | 「📋 會前備詞」讀了英文 .pptx／.docx → 「📖 做中英對照 Word」：背景整份翻好，存成原檔旁邊的 _雙語.docx（每張投影片一個兩欄表格、備忘稿也翻；會送到網路的先問）。影片字幕做完時系統匣不再重複通知。`app/deck_preview.py`、`TermPrepDialog`、`OverlayBridge.start_deck_preview`；工具 `tools/deck_preview_check.py` | #76 | `tests/test_360.py` |
| 3.59.0 | 2026-12-12 | 問題修正＋新功能 | 4 小時會議實跑：AI 離線翻譯子程式記憶體 +74%（llama-server 句子快取）→ 一律 `--cache-ram 0`（速度一樣）。影片字幕顯示大約還要多久；關掉程式下次接著做（啟動時問，按了才做）。`app/local_mt.py`、`app/video_subs.py`、`app/video_subs_dialog.py`、`OverlayBridge.offer_video_resume`；工具 `tools/long_run_bench.py`、`tools/llama_cache_bench.py`、`tools/hymt7b_soak.ps1`；九種介面語言補翻譯 | #75 | `tests/test_359.py` |
| 3.58.0 | 2026-12-11 | 新功能 | 逐字稿中心「📦 會後紀錄包」：一鍵做出 Word（重點、決議、交代給我的事、待辦、雙語逐字稿）、可以直接貼的文字，交代給我、有期限的事存成 .ics 加進行事曆。`app/meeting_pack.py`、`app/pack_dialog.py`、`transcript_store.docx_package` | — | `tests/test_358.py` |
| 3.57.0 | 2026-12-11 | 行為改變 | 沒有 NVIDIA 的電腦上，LM Studio／Ollama 翻定稿時譯文邊產生邊用橘字顯示（跟 AI 離線翻譯一樣；定稿文字不變）。實測模型在 CPU 上第一次看到譯文早約 2 秒；有 NVIDIA 的電腦不變（沒過門檻）。`translator.llm_stream_on`、`tools/app_cpu_bench.py` 加 `lms` | — | `tests/test_357.py` |
| 3.56.0 | 2026-12-11 | 新功能 | 會議錄影／影片拖進來做雙語字幕時，同時存成逐字稿中心的一場（🎬 檔名、分講者「語者 N」，可搜尋、匯出、做摘要與待辦）；影片視窗加「🗂 逐字稿中心」「📝 摘要與待辦…」。`video_subs.write_transcript`、`tools/video_speaker_bench.py` | — | `tests/test_356.py` |
| 3.55.0 | 2026-12-11 | 新功能 | 拔掉電源（或用電池開始監聽）時通知列提一次「改成省電設定」，按了才改（語音辨識模型小一號、關掉翻譯預覽）；「不用了」記住。實測 CPU 少用 25–36%。`perf_check.on_battery`、設定 `battery_hint_off`；`tools/app_cpu_bench.py --lean` | — | `tests/test_355.py` |
| 3.54.0 | 2026-12-11 | 新功能 | 被問到時給建議回答：卡片上「❓ 問你 💡」、熱鍵 `suggest_reply`（預設不綁）、系統匣 →「💡 建議回答」視窗（保守句＋已設定的 LLM 兩句；沒有 LLM 列常用片語）；快速回話加「⭐ 存成常用片語」。`helper_dialogs.SuggestReplyDialog`、`meeting_helper.suggest_prompt/parse_suggestions/phrase_list`、設定 `helper_reply_phrases`、`pipeline.reply_language` | — | `tests/test_354.py` |
| 3.53.0 | 2026-12-11 | bug 修正 | 快捷鍵被別的程式占用：啟動時通知列提一次（不再每次跳系統匣），按「換成沒被占用的組合」才改成同一個鍵的另一組；「不用了」記住不再提；設定頁寫出可以改成哪一組。`hotkeys.suggest_free`、設定 `hotkey_conflicts_dismissed` | #74 | `tests/test_353.py` |
| 3.52.0 | 2026-12-11 | 新功能 | 按住說話（雙向對話）：按住快捷鍵才收我的聲音，放開馬上定稿並念英文給對方；開著時不轉送真麥克風。新檔 `app/push_to_talk.py`；`pipeline._mic_events`／`ptt_hold`、`GlobalHotkeyFilter` 收 WM_INPUT、`VoiceRouter.mic_allowed`、設定 `ptt_enabled`（預設關）、快捷鍵 `push_to_talk`（預設不綁）。不搬也不影響其他功能 | — | `tests/test_352.py` |
| 3.51.0 | 2026-12-11 | 行為改變 | 半句：停頓時辨識到的字還沒講完（英文沒句尾或停在 and/the/to…；中文只看逗號與「的、因為…」）就多等 0.4 秒，又開口就接成同一句、整句一起翻（FLORES chrF +2、盲評 40:2；定稿延遲中位數 +0.04 秒）。新檔 `app/half_sentence.py`；`UtteranceSegmenter.half_hold_ms`／`hold_check`、`pipeline.HALF_HOLD_MS`（0＝3.50）。不搬也不影響其他功能 | — | `tests/test_351.py` |
| 3.50.0 | 2026-12-11 | 新功能 | 🔍 框選翻譯：框住螢幕任一塊（簡報、聊天、網頁）→ 本機 Windows OCR → 分段翻譯；框到的術語勾選加入詞彙表。新檔 `app/region_translate.py`、`app/region_dialogs.py`；`translator.LiveTranslator.detached()`、`pipeline.translate_text`；兩種模式工具列 🔍（預設不顯示）、系統匣、快捷鍵。不搬不影響其他功能 | — | `tests/test_350.py` |
| 3.49.1 | 2026-12-11 | 修 bug（3.39.1 也有） | 來源「自動偵測」時不再送繁體提示句給 Whisper（英文句被寫成中文：AMI 150 句 84 → 0）；自動偵測聽到的中文改在顯示前照慣用字體轉。改 `app/vad_asr.py` `_build_initial_prompt`、`app/pipeline.py` `_normalize_chinese` | #73 | `tests/test_3491.py` |
| 3.49.0 | 2026-12-10 | 只有工具或文件 | 公開前健檢：`tools/secret_scan.py --history`、`tools/public_readiness.py`、README 中英。`app/` 沒有改 | — | `tests/test_349.py` |
| 3.48.0 | 2026-12-10 | 新功能 | 會議生詞本（`app/vocab_book.py`、`app/vocab_dialog.py`，托盤「📓 生詞本」），升級後第一次開啟的新功能介紹改成逐版列表 | — | `tests/test_348.py` |
| 3.47.0 | 2026-12-10 | 修 bug＋新功能＋行為改變 | 修：會議助理失敗原因看不出來、回答不是 JSON（#71）；Qt 中止程式沒寫進閃退紀錄（#72）。新：資源及格線提示（按了才改）、效能紀錄加欄位、`MeetingPerfLog.cmd`、Hy-MT3-7B 按需下載包（開發機沒真跑過）、LM Studio／Ollama 沒開時提示、「上次沒有正常結束」提示。行為改變：📦 清單容量改成背景計算；會議助理改用 JSON 格式要求 | #71 #72 | `tests/test_347.py` |
| 3.46.0 | 2026-12-10 | 新功能 | 影片檔拖進字幕視窗 → 存成同名雙語 .srt（`app/video_subs.py`） | — | `tests/test_346.py` |
| 3.45.0 | 2026-12-10 | 新功能 | 開會自動開始（預設關，精靈問一次）、效能自我檢查寫 `logs/perf.jsonl`（`app/meeting_watch.py`、`app/perf_check.py`）。真的 Teams 會議沒驗證 | — | `tests/test_345.py` |
| 3.44.0 | 2026-12-10 | 新功能 | 會議小幫手：被點名提示、「剛剛講了什麼」、快速回話（`app/meeting_helper.py`、`app/helper_dialogs.py`）。卡片多一個 `alert` 角色 | — | `tests/test_344.py` |
| 3.43.0 | 2026-12-10 | 修 bug＋行為改變 | 修：設定下拉選單被提示氣泡收回（#69）；3.42 閃退（字幕卡片點名牌時刪掉自己，#70）。行為改變：逐段定稿預設關並在升級時關一次（CONFIG 17，分段翻比整句翻少 1.7 分）；同一句原文整場翻成同一種說法（翻譯記憶留整場） | #69 #70 | `tests/test_343.py` |
| 3.42.0 | 2026-12-09 | 新功能 | 會前一鍵備詞：讀邀請、議程、簡報挑專有名詞（`app/term_prep.py`、`app/term_prep_dialog.py`）；勾選的詞放到詞彙表最前面 | — | `tests/test_342.py` |
| 3.41.0 | 2026-12-09 | 行為改變（速度） | 預先定稿辨識改成預設開（`PREFINAL_ASR`）、短句的橘字預覽、定稿時合併排隊中的分段。實測最後有聲音到譯文完成中位數 1.40 → 1.16 秒；U34 檢查音樂空檔 0 句 | — | `tests/test_341.py`、`tests/test_337.py` I |
| 3.40.0 | 2026-12-09 | 新功能 | 介面語言 12 種（新語言表是機器翻譯）；新安裝依 Windows 顯示語言，舊設定不變 | — | `tests/test_340.py`、`tests/test_i18n.py` |
| 3.39.3 | 2026-12-09 | 修 bug（3.39.1 也有） | 提示列按鈕在 Windows 淺色模式下看不到（`HintBtn`） | #68 | `tests/test_3393.py` |
| 3.39.2 | 2026-12-09 | 修 bug（3.39.1 也有） | 長句裡的橘字在定句前消失 | #67 | `tests/test_3392.py` |

最可能讓人覺得「改壞」的是**行為改變**那幾版（3.41 速度、3.43 逐段定稿與翻譯記憶、3.47 會議助理），回國試用時優先比較這幾項。
**修 bug（3.39.1 也有）**的三項（3.39.2、3.39.3、3.49.1）不依賴新功能，搬回基準最單純。3.74.0 的兩項 3.39.1 也有，但生詞本、搬家包、視窗位置的部分是後來才有的功能，搬回去時只拿設定檔、糾正記憶與翻譯備援。
