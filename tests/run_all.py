"""一鍵完整驗證：靜態分析 + QML lint + 編譯 + 全部回歸測試，最後輸出總表。

執行：
  .\\.venv\\Scripts\\python.exe tests\\run_all.py           # 全部（約 3～4 分鐘，會短暫移動滑鼠、載入 Whisper）
  .\\.venv\\Scripts\\python.exe tests\\run_all.py --quick   # 略過需要滑鼠／GPU 模型／網路的較慢項目
回傳碼 0 = 全部通過。
"""
import re
import os
import subprocess

os.environ["TLT_QUIET_NOTIFY"] = "1"  # v3.20：測試建立的視窗不跳右下角通知（子行程繼承）
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PY = sys.executable
SCRIPTS = ROOT / ".venv" / "Scripts"
sys.path.insert(0, str(ROOT / "tests"))
import env_check  # noqa: E402  v3.47 顯示卡忙 → 環境不符
import qt_test_screen  # noqa: E402  v3.71.1：測試開的真視窗一律放到測試用螢幕、不搶焦點

qt_test_screen.install()  # .venv 的 .pth：之後從 tests\ tools\ 跑的 Python（含單獨跑一個測試、子行程）都會裝上
os.environ.setdefault(qt_test_screen.ENV, "auto")
import locked_sim  # noqa: E402

import input_watch  # noqa: E402
import listening_guard  # noqa: E402  v3.73（#98）：已安裝的 TLT 正在監聽時不動音訊裝置

# v3.71.1（測試不要打擾正在用電腦的人）：螢幕沒鎖＝有人在用 → 快捷鍵改送 WM_HOTKEY、不搶前景（TLT_SIM_INPUT=1），
# 會移動真的滑鼠的測試略過。要跑真的按鍵／滑鼠：TLT_REAL_INPUT=1（人不在電腦前時）。
# v3.73：沒鎖螢幕時真視窗測試也可以跑，但只開在測試用螢幕，而且不能搶游標和鍵盤焦點：
#   qt_test_screen 把 activateWindow／requestActivate／QCursor.setPos 和 ctypes 的 SetForegroundWindow／SetCursorPos／
#   keybd_event／SendInput／RegisterHotKey 換成什麼都不做的替身；run_all 在每一支前後用 input_watch 檢查（前景、游標、WM_ACTIVATE），
#   有就算失敗。做不到的（LOCK_ONLY、會用 QWidget 版 QTest.mouseMove 的：它在 C++ 裡動真的游標，Python 攔不到）等鎖螢幕再跑。
#   TLT_PRESENT_WINDOWS=0 可退回 3.71.1：沒鎖螢幕一個真視窗都不開。
PRESENT = os.environ.get("TLT_REAL_INPUT") != "1" and not locked_sim.screen_locked()
PRESENT_WINDOWS = os.environ.get("TLT_PRESENT_WINDOWS") != "0"
TEST_SCREEN = qt_test_screen.find_target()[0]
if PRESENT:
    os.environ["TLT_SIM_INPUT"] = "1"
    if TEST_SCREEN is None or not PRESENT_WINDOWS:
        os.environ["TLT_NO_REAL_WINDOWS"] = "1"  # 一個真視窗都不開
REAL_CURSOR_TESTS = {"test_cinema_fade.py", "test_cinema_toolbar_space.py"}
LOCK_ONLY = {
    "test_hotkeys.py": "要真的向 Windows 註冊快捷鍵（有人在用電腦時快捷鍵註冊換成替身，不拿走使用者的組合鍵）",
    # 開 Qt 的彈出選單／下拉清單：Qt 顯示 Popup 視窗時一定把它變成使用中視窗（試過 _q_showWithoutActivating、SWP_NOACTIVATE 都擋不住），
    # 會拿走使用者的鍵盤焦點 → 鎖螢幕才跑（input_watch 抓到的才列進來）
    "test_speaker_merge.py": "開右鍵選單（Qt 的彈出選單一定會變成使用中視窗）",
    "test_popup_padding.py": "打開每一個下拉清單與選單量邊距（Qt 的彈出選單一定會變成使用中視窗）",
    # 第一次沒鎖螢幕全跑時 input_watch 抓到搶前景／WM_ACTIVATE 的（真的打擾了使用者，改成鎖螢幕才跑）
    "test_popup_zorder.py": "開下拉清單、選單、設定視窗看 Windows 的上下順序（彈出視窗與對話框會變成使用中視窗）",
    "test_343.py": "F 在真視窗點名牌開選單（Qt 的彈出選單會變成使用中視窗）",
    "test_328.py": "G 逐頁打開設定視窗的每個下拉清單（彈出視窗會變成使用中視窗）",
    "test_lang_323.py": "開設定視窗與下拉清單（會變成使用中視窗）",
    "test_324.py": "開右鍵選單與對話框（會變成使用中視窗）",
    "test_3361.py": "真視窗那幾段有一次變成使用中視窗（4.0.9 沒鎖螢幕全跑時抓到，哪一段還沒查）",
    # 要真的向 Windows 註冊快捷鍵（測註冊失敗的通知列）；有人在用電腦時快捷鍵是替身，測不到
    "test_353.py": "要真的向 Windows 註冊快捷鍵、看被占用時的通知（有人在用電腦時快捷鍵註冊是替身）",
}
_C_CURSOR_RE = re.compile(r"QTest\.mouseMove\(")


def lock_only(name: str) -> str:
    """沒鎖螢幕時不能跑的原因（空字串＝可以在測試用螢幕上跑）。"""
    if name in REAL_CURSOR_TESTS:
        return "會移動真的滑鼠"
    if name in LOCK_ONLY:
        return LOCK_ONLY[name]
    try:
        src = (ROOT / "tests" / name).read_text(encoding="utf-8")
    except OSError:
        return ""
    if name != "test_test_screen.py" and _C_CURSOR_RE.search(src):
        return "用 QTest.mouseMove（QWidget 版在 C++ 裡動真的游標）"
    return ""


def screen_rect():
    if TEST_SCREEN is None:
        return None
    x, y, w, h = TEST_SCREEN["rect"]
    return (x, y, x + w, y + h)
PRESENT_HARDWARE = {"test_audio_recovery.py": ["--logic"], "test_teams_audio_target.py": None}
_OFFSCREEN_RE = re.compile(r"QT_QPA_PLATFORM.{0,8}offscreen")


def opens_real_windows(name: str) -> bool:
    """會開真視窗的測試（有人在用電腦時一個真視窗都不要開；螢幕鎖著才跑）。
    用 Qt 但沒設 offscreen、會把平台改成 windows、子行程拿掉 offscreen、用到假播放器（Win32 視窗）的都算。"""
    p = ROOT / "tests" / name
    try:
        src = p.read_text(encoding="utf-8")
    except OSError:
        return False
    if "fake_player_windows" in src:
        return True
    if "PySide6" not in src:
        return False
    if not _OFFSCREEN_RE.search(src):
        return True
    return bool(re.search(r'QT_QPA_PLATFORM"\]\s*=\s*"windows"|k != "QT_QPA_PLATFORM"', src))

TESTS = [
    # (檔名, 是否屬於較慢／需要真實滑鼠、模型或實機裝置的測試[, --quick 時改用的參數（只跑不需硬體的部分）])
    ("test_test_screen.py", False),  # v3.71.1：先確認測試視窗會開在測試用螢幕（Windows 讀回），再跑其他會開視窗的測試
    ("test_quick_features.py", False),
    ("test_adaptive_split.py", False),
    ("test_stt_errors.py", False),
    ("test_llm_fallback.py", False),
    ("test_local_mt.py", True, ["--no-real"]),  # v3.10：AI 離線翻譯安裝驗證／續傳、假 llama-server 當掉與重啟、Job Object、路線；完整版跑真實模型
    ("test_subtitle_export.py", False),
    ("test_feedback.py", False),
    ("test_i18n.py", False),
    ("test_i18n_runtime.py", False),
    ("test_perf_profiles.py", False),
    ("test_first_run_wizard.py", False),
    ("verify_v310.py", False),
    ("verify_v311.py", False),
    ("test_hotkeys.py", False),
    ("test_window_resize.py", False),  # v3.9.0：各寬度工具列不得超出視窗或重疊
    ("test_same_language.py", False),  # v3.9.0：中文講者＋繁中目標不重翻
    ("test_teams_speakers.py", False),  # v3.9.0：Teams 字幕比對（簡繁、中文逐字）、會議標題不當人名、聲紋綁定
    ("test_speaker_merge.py", False),  # v3.11：同名／聲音收斂自動合併、手動合併、別名、改名成同名、逐字稿匯出、右鍵選單（QML）
    ("test_popup_zorder.py", False),  # v3.11：下拉清單（獨立視窗）不可被「鎖定最上層」的主視窗蓋住（QML 需解鎖螢幕）
    ("test_asr_hallucination.py", False),  # v3.11：「Thank you very much」幻覺過濾看串流 VAD 語音秒數；真的說謝謝不被吃掉
    ("test_mt_terms.py", False),  # v3.12：AI 離線翻譯詞彙表（名詞代號＋中文譯法的詞讓模型排語序再補註解；中文間不留空白）
    ("test_meeting_summary.py", False),  # v3.13：會後摘要（只用已設定的 LLM、雲端每次確認、挑 ≥7B 模型、串流可取消、log 不含會議內容）
    ("test_user_reports_313.py", False),  # v3.13：說話者管理下拉選單不被更新關掉、介面字樣不當人名、字幕匯出直接存 .srt／.ass
    ("test_cinema_manual_font.py", False),  # v3.13：電影模式手動字級時視窗長高、不切字、不超出螢幕（QML 需解鎖螢幕）
    ("test_cinema_pin_chip.py", False),  # v3.13：電影模式右上角「鎖定最上層」小圖示（與工具列同步；下拉選單上下層不回歸；QML 需解鎖螢幕）
    ("test_display_pacing.py", False),  # v3.14：白字停留到讀完、不擠掉白字、講太密多一行、短句合併、原文顏色導讀（倍速模擬）
    ("test_smart_preview.py", False),  # v3.14：聰明預翻譯（只翻新增子句、付費雲端不預翻譯）、白字／橘字分開送、句末標點穩定兩次變白字
    ("test_health_fixes_314.py", False),  # v3.14：健檢核對後的 5 項小修正（快速加詞、改名框、列舉視窗、Teams 短讀、Hy-MT 代號）
    ("test_cpu_backlog.py", False),  # v3.14：沒有顯卡、辨識比即時慢時跳過即時辨識，定稿不被拖住（tools\cpu_latency_bench.py）
    ("test_learning.py", False),  # v3.15：越用越聰明，右鍵「修正這句」記住辨識錯字／譯法並自動套用（app/learning.py）
    ("test_term_lookup.py", False),  # v3.25：加詞視窗線上查譯名（假的 Wikidata／維基百科，不連網）
    ("test_326.py", False),  # v3.26：加強氣音辨識（預設關）、講者名字不可以是播放器名或片名（#49）、本機 LLM 逾時整場不再用、啟動分段計時
    ("test_327.py", False),  # v3.27：加強氣音辨識的斷句（閘門開著之後音量有起伏也不關）
    ("test_igpu_bench.py", False),  # v3.28：內顯評測工具自己的測試（達標判定、結構對不上就拒絕量測）
    ("test_331.py", False),  # v3.31：剛翻過的同一段不再翻一次（沿用與一定重翻的規則、同時翻同一段、整條流程不重複送）、整條流程 CPU 量測工具
    ("test_332.py", False),  # v3.32：定稿時停掉這句過時的預翻譯（規則、真的 HTTP 中途取消、整條流程）、太慢門檻 1.5 秒與最後手段、調慢 CPU 的量測
    ("test_333.py", False),  # v3.33：定稿的譯文一邊產生一邊顯示（真的 HTTP 逐塊、什麼時候給半成品的規則、整條流程橘字變長再變白、字幕清單、量測的算法）
    ("test_334.py", False),  # v3.34：給對方看（複製最新一句的譯文、字幕分享視窗：規則、排版、真視窗像素與樣式、設定組合、QML 按鈕、時序）
    ("test_335.py", False),  # v3.35：crash_native.log 裡 Windows 自己處理掉的內部例外不算閃退（真的丟例外／真的閃退、規則、切段、清檔、診斷與回報、時序）
    ("test_3361.py", False),  # v3.36.1：雲端辨識被限制／拒絕時每一句都定稿、模式切換無縫（真實管線照實際速度，子行程平行）、智慧自動以外不換來源、像影片的素材不留下沒講的話、提早出字不影響主字幕與導讀
    ("test_337.py", False),  # v3.37：雲端辨識的導讀拿到每個詞的時間（真實會議錄音量落後）、字幕自動消失不藏還在等譯文的那句（真視窗）
    ("test_338.py", False),  # v3.38：雲端辨識也送提示句與詞彙表（#63；假的雲端服務看真的請求，服務不認得時拿掉再送）
    ("test_3381.py", False),  # v3.38.1：PotPlayer 全螢幕後置頂浮不上來（#64，另一個行程的假播放器）、電影模式切回一般模式八句只看到六句（#65，真的 QML 視窗）
    ("test_3382.py", False),  # v3.38.2：拿掉 NLLB；已下載的只能在 📦 清單刪
    ("test_339.py", False),  # v3.39：工具列 🔒 解鎖後拖曳排列、右上角 × 拿掉、記住順序（真的 QML 視窗、QTest 滑鼠）；📋 📺 各模式各自勾選
    ("test_3391.py", False),  # v3.39.1：拉視窗邊框卡 1 秒（#66，D3D11 frame latency 等待；螢幕解鎖時真視窗一次 1 px 慢慢拉）
    ("test_3392.py", False),  # v3.39.2：長句裡橘字（預翻譯）在定句前消失（#67，真管線即時速度）
    ("test_3393.py", False),
    ("test_340.py", False),  # v3.40：介面語言 12 種（對照表、简体轉換、Windows 語言、語言清單、精靈、真視窗放得下）  # v3.39.3：提示列按鈕在 Windows 淺色模式下看不到（#68，五種配色 × 兩種模式 × 淺色／深色的對比）
    ("test_341.py", False),  # v3.41：字幕提速第二輪（最後有聲音的時間、短句橘字、排隊段落併進定稿）
    ("test_342.py", False),  # v3.42：會前一鍵備詞（議程、簡報、邀請 → 勾選加入詞彙表，排最前面讓辨識用得到）
    ("test_343.py", False),  # v3.43：逐段定稿預設關（升級關一次）、同一句整場同譯
    ("test_344.py", False),  # v3.44：會議小幫手（被點名提示、剛剛講了什麼、快速回話）
    ("test_345.py", False),  # v3.45：開會自動開始（Teams 用麥克風＝在會議裡）、效能自我檢查
    ("test_346.py", False),  # v3.46：影片檔雙語字幕（拖入影片 → 同名 .srt）
    ("test_347.py", False),  # v3.47：求穩版 11 項（含 10 分鐘鎖螢幕 soak）
    ("test_348.py", False),  # v3.48：會議生詞本
    ("test_349.py", False),  # v3.49：公開前健檢（README、整段歷史、5 個門檻）
    ("test_3491.py", False),  # v3.49.1：自動偵測不再帶繁體提示句（#73）
    ("test_371.py", False),
    ("test_3711.py", False),
    ("test_372_teams_pick.py", False),  # v3.72：Teams 聲音歸屬、開會中挑視窗、關鍵字整字、組織名、一般程式不給名字、靈敏度提示
    ("test_372_window_style.py", False),  # v3.72：真視窗樣式讀回（#86 防禦；只在鎖螢幕）
    ("test_375.py", False),  # v3.75：一鍵更新（簽章、下載、視窗、流程）、#104 設定讀不到時不連網、#105 BOM
    ("test_400.py", False),  # v4.0：改名、NVIDIA 元件需要時才下載、從 3.x 升級的安裝程式、贊助視窗
    ("test_402.py", False),  # v4.0.2：安裝檔不放 x264／x265，讀影片聲音的結果不變
    ("test_403.py", False),  # v4.0.3：公開前清查的修正（雲端模型、金鑰分家、單一執行、模型下載、精靈語言）
    ("test_409.py", False),  # v4.0.9：真實 Teams 會議收不到聲音（#133）、字幕按鈕被當成字幕區（#132）、短句沒有名字（#134）
    ("test_406.py", False),  # v4.0.6：設定檔壞掉時不上網（#129）、每個模組的紀錄都寫進紀錄檔（#128）
    ("test_405.py", False),  # v4.0.5：更新後開不起來就自動退回上一版（安裝程式的順序、退回後說一次）
    ("test_pack_switch.py", False),  # v4.0.10：📦 離線包停用／啟用（檔案留著、會議中停用不掉句、不叫人重新下載）
    ("test_pack_switch_window.py", False),  # v4.0.10：📦 視窗每種介面語言一打開就看得到「停用／啟用」（真視窗：要量真的字型）
    ("test_thai_asr.py", False),  # 泰文：防重複設定（#138）、內顯／雲端把正常長句當成重複（#139）、每句白等 0.4 秒（#140）
    ("test_arabic.py", False),  # 阿拉伯文：來源與目標、翻譯檢查、由右到左的畫面與匯出、聽不準的提醒（真視窗）
    ("test_i18n_scan.py", False),  # v4.0.3：每一句介面文字 10 種語言都有（掃描原始碼，不開視窗）
    ("test_names_106.py", False),  # #106：UI Automation 開不成會重試＋記錄、忙碌時字幕一次讀完、字幕在變的 Teams 視窗優先、健康紀錄、真實面板結構
    ("test_374.py", False),  # v3.74：4.0 前除錯（#102 資料檔被鎖住不蓋掉、#103 智慧自動備援全部組合）
    ("test_373.py", False),  # v3.73：3.72 檢查報告修正（#91–#94、已知失敗清單）
    ("test_370.py", False),  # v3.70：回報包（摘要、算公開門檻、打包清單）
    ("test_369.py", False),  # v3.69：公開門檻總驗收（「關於」頁穩定紀錄、bug 清單反思）
    ("test_368.py", False),  # v3.68：英文學習（間隔複習、念發音只從自己的喇叭、匯出 Anki）
    ("test_367.py", False),  # v3.67：啟動與閒置資源（模型在電腦上不連網、小模型同時載、載畫面時就準備）
    ("test_366.py", False),  # v3.66：影片字幕工作室（校對表格、一起改、存回 .srt 與逐字稿、記進糾正記憶、三種格式）
    ("test_365.py", False),  # v3.65：語者分辨第二輪（號碼重用、低／中靈敏度開新語者與小語者回收；AMI 量）
    ("test_364.py", False),  # v3.64：團隊詞彙包＋搬到新電腦（設定、詞彙表、糾正記憶、生詞本；API 金鑰不帶走）
    ("test_362.py", False),  # v3.62：問這場會議（逐字稿中心用已設定的 LLM 回答附出處，沒有 LLM 用關鍵字）
    ("test_361.py", False),  # v3.61：介面語言第二輪（12 種語言設定視窗版面、回譯檢查、#77 #78）＋高對比配色
    ("test_360.py", False),  # v3.60：會前簡報預習（.pptx／.docx 整份翻成中英對照 Word）、#76 做完只通知一次
    ("test_359.py", False),  # v3.59：長片與長會（翻譯子程式不留句子快取 #75、影片字幕剩餘時間、關程式下次接著做）
    ("test_358.py", False),  # v3.58：會後紀錄包（Word、可貼文字、我的待辦 .ics）
    ("test_357.py", False),  # v3.57：沒有 NVIDIA 的電腦上，本機 LLM 的定稿譯文邊產生邊顯示
    ("test_356.py", False),  # v3.56：會議錄影轉逐字稿（.srt＋逐字稿中心的一場、分講者、摘要與待辦）
    ("test_355.py", False),  # v3.55：拔掉電源時提示一次「改成省電設定」（按了才改）
    ("test_354.py", False),  # v3.54：被問到時給建議回答（「❓ 問你」按一下：保守句＋LLM 兩句，沒有 LLM 列常用片語）
    ("test_353.py", False),  # v3.53：快捷鍵被別的程式占用 → 通知列提一次、按了換成沒被占用的組合（#74）
    ("test_352.py", False),  # v3.52：按住說話（雙向對話：按住快捷鍵才收我的聲音，放開念英文給對方）
    ("test_351.py", False),  # v3.51：半句（沒講完就多等 0.4 秒，又開口接成同一句、整句一起翻）
    ("test_350.py", False),  # v3.50：框選翻譯（凍結螢幕框選、本機 OCR、分段翻譯、術語加入詞彙表、兩種模式工具列 🔍）
    ("test_336.py", False),  # v3.36：字幕分享視窗講到一半先顯示已定稿的段落（規則、收音方式 × 開關 × 自動複製、真視窗像素、時序；真實語音那段在 test_progressive_commit）
    ("test_330.py", False),  # v3.30：內顯引擎每個詞的時間（DTW 對齊；符號→詞的規則、導讀開著才要、真的內顯量誤差）
    ("test_329.py", False),  # v3.29：內顯語音辨識加速包（選引擎、下載驗證、子行程試跑、當機保護、提示列、真的內顯）
    ("test_328.py", False),  # v3.28：#54 翻譯模型下拉選單關掉設定再打開拉不出來；設定視窗每個下拉選單都不能是空的
    ("test_term_dicts.py", False),  # v3.26：本機辭典（國教院學術名詞、CC-CEDICT）先查、維基補充；不自動下載（U27；假的下載端，不連網）
    ("test_name_cards.py", False),  # v3.25：影片名牌自動填講者（真的 Windows OCR、真的視窗擷取、假的壞掉子行程）
    ("test_misheard_suggest.py", False),  # v3.25：加詞視窗「常誤聽為」候選勾選框（本機比對）
    ("test_term_suggest.py", False),  # v3.15：常聽到的縮寫／Teams 名單名字建議加入專有名詞（app/term_suggest.py，真的 QML 視窗）
    ("test_health_315.py", False),  # v3.15：停擺偵測看語音偵測、雙向兩路分開；即時預覽不改語者資料
    ("test_proofread_marks.py", False),  # v3.15：右鍵 👍／👎 輕量選單寫進逐字稿、會後校對（預設只勾標過的、雲端先問）
    ("test_meeting_assistant.py", False),  # v3.17：會議助理（假 LLM：整理時機、只送新句子、合併、雲端每場先問、複製／Email、存檔、log 不含內容）
    ("test_health_318.py", False),  # v3.18：會卡畫面的查詢移到背景（更新檢查、找 AI 模型、診斷、離線包容量）、log 大小上限
    ("test_long_meeting.py", False),  # v3.18：4.5 小時會議模擬，不能越來越慢、記憶體不能一直長
    ("test_transcript_center.py", False),  # v3.19：逐字稿中心（場次、跨場搜尋、複製不含時間、Word／SRT、卡片右鍵複製）
    ("test_counting_halluc.py", False),  # v3.19：Whisper 數數幻覺丟掉、純數字不翻、譯文重複迴圈截掉
    ("test_toolbar_presets.py", False),  # v3.20：工具列一鍵設定（精簡／會議／完整／出廠預設）、首次精靈依用途套用
    ("test_health_320.py", False),  # v3.20：自我檢查的顯示卡探測在建引擎之前（不跟背景準備搶顯示卡）
    ("test_zh_original_tw.py", False),  # v3.20.1：中文原文一律轉繁體（目標繁中，不管來源怎麼選）、中文不重翻
    ("test_media_switch.py", False),  # v3.20.1：換看別的影片 → 講者從頭來、片名去掉 2160p／DTS 並轉繁體
    ("test_voice_out.py", False),  # v3.21：念給對方聽（Kokoro 語音包、音標、聲音路由、佇列、介面；有語音包時實測，會開播放裝置播靜音）
    ("test_secrets_dpapi.py", False),  # v3.22：API 金鑰 DPAPI 加密保存、舊明文自動轉換、解不開不壞設定
    ("test_secret_scan.py", False),  # v3.22：repo 沒有真金鑰／真實信箱／本機使用者路徑，私人資料檔不進 git
    ("test_third_party_notices.py", False),  # v3.22：第三方授權聲明涵蓋所有打包套件與離線包、NLLB 非商業、GPL 註明
    ("test_lang_323.py", False),  # v3.23：日韓來源／英日韓目標（詞彙表、韓文合併、LLM 翻錯語言退件）＋隱藏時省電
    ("test_324.py", False),  # v3.24：成語／英文片語校正（U25）、中文被聽成英文再聽一次、简体「复」轉繁、夾英文句要翻
    ("test_popup_padding.py", False),  # v3.24：所有下拉清單與選單上下留白相同（QML 需解鎖螢幕）
    ("test_settings_matrix.py", False),  # v3.24.1：設定組合×時序矩陣（句數×停留×合併×自動消失 × 7 種情境）＋真視窗 24 種組合＋開關按兩次設定不變
    ("test_bug_registry.py", False),  # v3.24.1：回報過的 bug 總表（每筆都有擋它的測試且在 run_all；補詞彙表回音、下拉不被切）
    ("test_user_rules.py", False),  # v3.23：使用者設定鐵則（CLAUDE.md User rules 每條都有測試；雙行原文、導讀不回退、不輪詢）
    ("test_health_316.py", False),  # v3.16：顯示卡不能用時語音辨識暫用 base＋提示＋按開始重試；AI 離線翻譯啟動失敗原因與藏顯卡的 CPU 重試
    ("test_split_verify.py", False),  # v4.0（#107）：同一個人不會被切碎、預覽出現過的字定稿不能不見
    ("test_speaker_split_point.py", False),  # v3.14：換人切點不切太晚（AMI 評測，tools\split_bench.py）
    ("test_card_layout.py", False),  # v3.11：長譯文卡片不超出卡片、不被下一張蓋住（含串流情境；QML 需解鎖螢幕）
    ("test_uia_zone_cache.py", False),  # v3.9.0：真實 UIA 樹，字幕區／名單容器快取
    ("test_meeting_probe.py", False),
    ("test_teams_audio_target.py", True),  # v3.9.0：Teams 專屬音訊鎖定播放 Teams 聲音的程序（孫行程），播放測試音  # v3.9.0：會議探測工具的強制設定不得寫回使用者的 config.json
    ("test_auto_recovery.py", False),  # v3.9.0：停擺救回、睡眠喚醒、恢復提示／30 秒通知、恢復紀錄、Teams 重開、斷網、本機 LLM 關閉
    ("test_watchdog.py", True),
    ("test_cuda_probe_retry.py", True),
    ("test_cinema_fade.py", True),
    ("test_cinema_toolbar_space.py", True),  # v3.20.1：電影模式工具列淡出後字幕撐滿視窗（會移動滑鼠）
    ("test_e2e_speech.py", True),
    ("test_progressive_commit.py", True),
    ("test_two_way.py", True),
    ("test_updater.py", True),
    ("test_audio_recovery.py", True, ["--logic"]),  # 完整版會切換／停用再啟用預設播放裝置（結束後還原）
]


# 跑比較久的測試（預設每支 600 秒）。test_3361：21 個真實管線情境照實際速度跑，一次 5 個，大約 5 分鐘，加上前面幾段
TIMEOUTS = {"test_3361.py": 1200, "test_337.py": 1500, "test_347.py": 1200}
# v3.47：要用 CUDA、會量時間的測試（剩餘顯存 GB）。顯示卡忙或顯存不夠 → 「環境不符」（ENV），不算失敗
GPU_TIMING_TESTS = {"test_local_mt.py": 2.5, "test_e2e_speech.py": 3.0, "test_two_way.py": 3.0, "test_progressive_commit.py": 3.0, "test_3361.py": 3.0}


# v3.73（Release gate，3.72 檢查報告）：紅燈不能用「上一版也一樣紅」放行。只有寫在這裡（原因＋誰負責＋哪幾項）的失敗可以帶著發版；
# 一支測試的每一行 FAIL 都要對到 checks 裡的一段字才算「已知」，多一行沒列的就是 FAIL。目標是這個清單是空的。
# 格式：{"test_x.py": {"reason": "…", "owner": "…", "checks": ["FAIL 行裡的一段字", …]}}
KNOWN_FAILURES: dict = {}


def known_failure(name: str, fails: list, known: dict | None = None) -> bool:
    """這支測試的失敗是不是全部都在已知失敗清單上（純邏輯，test_373 測）。"""
    entry = (KNOWN_FAILURES if known is None else known).get(name.split(" ")[0])
    if not entry or not fails or not entry.get("reason") or not entry.get("owner"):
        return False
    marks = [m for m in entry.get("checks", []) if m]
    return bool(marks) and all(any(m in f for m in marks) for f in fails)


UNLOCKED_RC = -2


def locked_main_screen() -> bool:
    """預設 False＝鎖著也開在測試用螢幕。TLT_LOCKED_SCREEN=main 而且鎖著才開在主螢幕（
    後來量到紅燈是螢幕關掉造成的、跟哪一台無關，所以不需要，預設不用）。"""
    return os.environ.get("TLT_LOCKED_SCREEN") == "main" and locked_sim.screen_locked()


def run(cmd, timeout=600, stop_if_unlocked=False, env=None):
    """stop_if_unlocked：螢幕鎖著才開跑的真視窗測試，跑到一半有人解鎖就立刻停掉（視窗不留在使用者眼前），回 UNLOCKED_RC。
    看鎖螢幕是每秒查一次（只在 run_all 這個開發工具裡，不在 app）。"""
    t0 = time.monotonic()
    if not stop_if_unlocked:
        try:
            p = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True, encoding="utf-8", errors="replace",
                               timeout=timeout, env=env)
            return p.returncode, p.stdout + p.stderr, time.monotonic() - t0
        except subprocess.TimeoutExpired:
            return -1, "TIMEOUT", time.monotonic() - t0
    import tempfile as _tf

    with _tf.TemporaryFile() as buf:
        p = subprocess.Popen(cmd, cwd=ROOT, stdout=buf, stderr=subprocess.STDOUT, env=env)
        rc = None
        while rc is None:
            try:
                rc = p.wait(timeout=1.0)
            except subprocess.TimeoutExpired:
                if time.monotonic() - t0 > timeout:
                    _kill_tree(p.pid)
                    p.wait()
                    rc = -1
                elif not locked_sim.screen_locked():
                    _kill_tree(p.pid)
                    p.wait()
                    rc = UNLOCKED_RC
        buf.seek(0)
        out = buf.read().decode("utf-8", errors="replace")
    if rc == -1:
        out = "TIMEOUT\n" + out
    return rc, out, time.monotonic() - t0


def _kill_tree(pid: int) -> None:
    subprocess.run(["taskkill", "/F", "/T", "/PID", str(pid)], capture_output=True)


def main() -> int:
    display = locked_sim.DisplayOn()
    try:
        return _main(display)
    finally:
        display.close()


def _main(display) -> int:
    quick = "--quick" in sys.argv
    display.wake()
    rows = []

    # v3.71.1：測試視窗沒放到測試用螢幕就不跑（會跳到使用者的主螢幕上）
    with input_watch.InputWatch(screen_rect() if PRESENT_WINDOWS else None) as iw:
        rc, out, _ = run([PY, str(ROOT / "tests" / "test_test_screen.py")])
    if PRESENT and iw.problems:
        rc, out = 1, out + "\n" + "\n".join("FAIL 打擾使用者：" + p for p in iw.problems)
    if rc != 0:
        print("測試視窗沒辦法放到測試用螢幕，不跑會開視窗的測試：")
        print("\n".join(out.strip().splitlines()[-12:]))
        print("（要照舊放在 Qt 預設的位置，設 TLT_TEST_SCREEN=off 再跑）")
        return 2

    rc, out, dt = run([str(SCRIPTS / "ruff.exe"), "check", ".", "--output-format", "concise"]) if (SCRIPTS / "ruff.exe").exists() else (None, "ruff not installed (uv pip install ruff)", 0)
    rows.append(("ruff 靜態分析", rc == 0 if rc is not None else None, dt, "" if rc == 0 else out.strip().splitlines()[-1:]))

    lint = SCRIPTS / "pyside6-qmllint.exe"
    if lint.exists():
        rc, out, dt = run([str(lint), "app/qml/SubtitleOverlay.qml"])
        real = [ln for ln in out.splitlines() if re.search(r"Warning|Error", ln) and "[unqualified]" not in ln]
        rows.append(("QML lint（排除 bridge 注入物件的 unqualified）", not real, dt, real[:3]))

    rc, out, dt = run([PY, "-m", "compileall", "-q", "app", "launcher.py", "tools", "tests"])
    rows.append(("Python 編譯", rc == 0, dt, out.strip().splitlines()[-2:] if rc else ""))

    started_locked = not PRESENT
    for name, slow, *quick_args in TESTS:
        args = []
        real = opens_real_windows(name)
        # v3.73：每一支開真視窗的測試開跑前再看一次鎖螢幕（跑到一半有人解鎖 → 之後都照「有人在用電腦」的規則）
        present_now = PRESENT or (os.environ.get("TLT_REAL_INPUT") != "1" and real and not locked_sim.screen_locked())
        if present_now and not PRESENT:
            os.environ["TLT_SIM_INPUT"] = "1"
        why_lock = lock_only(name) if present_now else ""
        if present_now and real and not why_lock and TEST_SCREEN is None:
            why_lock = "這台沒有測試用螢幕"
        if present_now and real and not why_lock and not PRESENT_WINDOWS:
            why_lock = "會開真視窗（設了 TLT_PRESENT_WINDOWS=0）"
        if present_now and why_lock:
            if started_locked:  # 鎖著開始、中途被解鎖：這次不算全過
                rows.append((name, "UNRUN", 0, f"沒跑：螢幕剛被解鎖（有人在用電腦），{why_lock}，要鎖螢幕再跑"))
            else:
                rows.append((name, None, 0, f"skipped（有人在用電腦：{why_lock}；鎖螢幕才跑）"))
            continue
        if PRESENT and name in PRESENT_HARDWARE:  # 有人在用電腦：不切播放裝置、不播測試音
            if PRESENT_HARDWARE[name] is None:
                rows.append((name, None, 0, "skipped（有人在用電腦：會播測試音，螢幕鎖著才跑）"))
                continue
            args = list(PRESENT_HARDWARE[name])
        elif quick and slow:
            if not quick_args:
                rows.append((name, None, 0, "skipped (--quick)"))
                continue
            args = quick_args[0]
        need = GPU_TIMING_TESTS.get(name)
        why = env_check.gpu_busy(need) if need else ""
        if why:
            rows.append((name, "ENV", 0, why))
            continue
        watch = present_now and real
        if real and not present_now:
            # 鎖著開跑：先讓螢幕亮著（關掉時 Qt 不畫、不排版），一解鎖就停（UNRUN）
            display.wake()
            env = dict(os.environ)
            if locked_main_screen():
                env["TLT_TEST_SCREEN"] = "off"
            rc, out, dt = run([PY, str(ROOT / "tests" / name), *args], timeout=TIMEOUTS.get(name, 600),
                              stop_if_unlocked=os.environ.get("TLT_REAL_INPUT") != "1", env=env)
            if rc == UNLOCKED_RC:
                rows.append((name, "UNRUN", dt, "沒跑完：跑到一半螢幕被解鎖，已立刻停掉，要鎖螢幕再跑"))
                continue
        elif watch:
            with input_watch.InputWatch(screen_rect()) as iw:
                rc, out, dt = run([PY, str(ROOT / "tests" / name), *args], timeout=TIMEOUTS.get(name, 600))
            if iw.problems:  # 有人在用電腦時搶了焦點或動了游標：不管測試本身過沒過都算失敗
                rows.append((name, False, dt, ["打擾使用者：" + p for p in iw.problems]))
                continue
        else:
            rc, out, dt = run([PY, str(ROOT / "tests" / name), *args], timeout=TIMEOUTS.get(name, 600))
        if args:
            name = f"{name} {' '.join(args)}"
        passed = rc == 0 and re.search(r"ALL_\w+_PASSED", out) is not None
        fails = [ln.strip() for ln in out.splitlines() if ln.strip().startswith("FAIL")]
        if not passed and not fails:  # 沒有 FAIL 行（例外、崩潰、逾時）：印出最後幾行與結束碼
            fails = [f"exit code {rc}"] + out.strip().splitlines()[-4:]
        if not passed and need:
            why = env_check.gpu_busy(need)  # 跑完才變忙（別的程式中途載入模型）：也是環境
            if why:
                rows.append((name, "ENV", dt, [why] + fails[:4]))
                continue
        if not passed and known_failure(name, fails):
            rows.append((name, "KNOWN", dt, [f"已知失敗（{KNOWN_FAILURES[name.split(' ')[0]]['reason']}）"] + fails[:4]))
            continue
        rows.append((name, passed, dt, fails[:5] if not passed else ""))
        hw = listening_guard.skipped_reason(out)
        if hw:  # 邏輯段照上一列的結果；實機段沒跑，另外列一列寫原因
            rows.append((f"{name} 實機段", None, 0, f"skipped（{hw}；TLT 沒在監聽時再跑）"))

    print()
    print(f"{'項目':48s} {'結果':6s} {'秒':>6s}")
    print("-" * 64)
    for name, res, dt, detail in rows:
        mark = "SKIP" if res is None else (res if res in ("ENV", "KNOWN", "UNRUN") else ("PASS" if res else "FAIL"))
        print(f"{name:48s} {mark:6s} {dt:6.1f}")
        if res in (None, False, "ENV", "KNOWN", "UNRUN") and detail:
            for d in (detail if isinstance(detail, list) else [detail]):
                print(f"    {str(d)[:150]}")
    failed = [r for r in rows if r[1] is False or r[1] == "UNRUN"]
    env = [r for r in rows if r[1] == "ENV"]
    known = [r for r in rows if r[1] == "KNOWN"]
    print("-" * 64)
    if env:
        print(f"環境不符（不算失敗，要在顯示卡空著時再跑）：{', '.join(r[0] for r in env)}")
    skipped = [r[0] for r in rows if r[1] is None]
    if skipped:
        print(f"略過（沒跑，不算通過）：{', '.join(skipped)}")
    if known:
        print(f"已知失敗清單上的（KNOWN_FAILURES，有原因與負責人）：{', '.join(r[0] for r in known)}")
    print("RUN_ALL_PASSED" if not failed else f"RUN_ALL_FAILED ({len(failed)} failed)")
    return 0 if not failed else 1


if __name__ == "__main__":
    sys.exit(main())
