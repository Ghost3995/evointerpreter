"""v3.14 健檢核對後的 5 項小修正（不需要模型；改名對話框需要 QApplication，不顯示視窗）。

1. 快速加詞抓到畫面上最舊的一句（新句子插在 index 0，舊版倒著找）。
2. 語者改名對話框一打開，原本的名字被名單第一個人蓋掉（先 setCurrentText 再 addItem）。
3. 列舉視窗時先讀標題才排除自己的程式（GetWindowText 讀同程式視窗會送 WM_GETTEXT 給主執行緒）。
4. TeamsAudioCapture 以 bufsize=0 讀取，讀到不足一個立體聲樣本時 np.frombuffer 出錯、左右聲道錯位。
5. Hy-MT3 把詞彙表代號 Zxa 算成英文字，全是縮寫的句子被誤判「沒翻譯」；AI 離線翻譯好好的卻提示去下載離線包。

執行：.\\.venv\\Scripts\\python.exe tests\\test_health_fixes_314.py
"""
import inspect
import sys
from pathlib import Path
from types import SimpleNamespace

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

OK = True


def check(name, cond, detail=""):
    global OK
    OK &= bool(cond)
    print(f"  {'PASS' if cond else 'FAIL'}  {name}{('  -> ' + str(detail)[:300]) if detail and not cond else ''}", flush=True)


def main():
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    from app import audio_capture, local_mt, offline_nmt, uia_speakers
    from app.pipeline import SubtitleItem
    from app.ui_overlay import OverlayBridge, SpeakerRenameDialog

    print("1. 快速加詞抓最新一句")
    newest = SubtitleItem(2, "", "en", "Newest sentence.", "最新的一句。", True)
    older = SubtitleItem(1, "", "en", "Older sentence.", "比較舊的一句。", True)
    live = SubtitleItem(3, "", "en", "Still talking", "", False)
    fake = SimpleNamespace(_model=SimpleNamespace(_items=[live, newest, older]))
    got = OverlayBridge._latest_final_pair(fake)
    check("抓到最新的定稿句（跳過還在講的那句）", got == ("Newest sentence.", "最新的一句。"), got)

    print("2. 改名對話框")
    dlg = SpeakerRenameDialog("Alice", ["Bob", "Carol"])
    check("打開時保留原本的名字", dlg.cmb_name.currentText() == "Alice", dlg.cmb_name.currentText())
    check("名單仍可選", [dlg.cmb_name.itemText(i) for i in range(dlg.cmb_name.count())] == ["Bob", "Carol"])
    dlg.deleteLater()
    app.processEvents()

    print("3. 列舉視窗先排除自己")
    src = inspect.getsource(uia_speakers)
    cb = src.find("def _cb(hwnd, _lp):")  # 列舉所有視窗（背景執行緒）的 EnumWindows 回呼
    i_title = src.find("GetWindowTextW(hwnd, buf", cb)
    i_pid = src.find("GetWindowThreadProcessId(hwnd", cb)
    check("先查行程 ID、排除自己，再讀視窗標題", 0 <= i_pid < i_title, (i_pid, i_title))

    print("4. Teams 音訊短讀")
    split = getattr(audio_capture, "split_stereo16_frames", None)
    check("有 split_stereo16_frames", split is not None)
    if split:
        stream = np.arange(960 * 2, dtype=np.int16).tobytes()  # 960 個立體聲樣本
        reads = [stream[:1001], stream[1001:2003], stream[2003:]]  # 故意讀到奇數長度
        carry, out = b"", []
        for r in reads:
            ok_bytes, carry = split(carry + r)
            out.append(ok_bytes)
            check(f"每次交出的長度是 4 的倍數（{len(ok_bytes)}）", len(ok_bytes) % 4 == 0)
            np.frombuffer(ok_bytes, dtype=np.int16).reshape(-1, 2)  # 不出錯、左右聲道成對
        joined = b"".join(out) + carry
        check("湊回來的內容與原始資料完全一樣、沒有剩下", joined == stream and carry == b"", len(carry))

    print("5. Hy-MT3 縮寫句與提示文字")
    p = local_mt.output_problem("Zxa, Zxb, Zxc.", "Zxa, Zxb, Zxc.", "zh-TW")
    check("全是詞彙表代號的句子不算沒翻譯", p == "", p)
    p = local_mt.output_problem("Zxa 和 Zxb 已經準備好。", "Zxa and Zxb are ready.", "zh-TW")
    check("一般句子仍正常", p == "", p)
    p = local_mt.output_problem("Zxa and the build are ready now.", "Zxa and the build are ready now.", "zh-TW")
    check("真的沒翻（英文原樣回來）仍判沒翻譯", p == "untranslated", p)

    mgr = offline_nmt.OfflineNmtManager.__new__(offline_nmt.OfflineNmtManager)
    mgr.hymt = SimpleNamespace(installed_runtime=lambda: "cuda", usable=lambda: True, state=lambda: (local_mt.STATE_READY, ""))
    msg = mgr.missing_message("en", "zh-TW", "hello")
    check("AI 離線翻譯就緒、只是這句失敗時，不叫使用者下載離線包", "下載" not in msg and "離線包" not in msg, msg)
    mgr.hymt = SimpleNamespace(installed_runtime=lambda: None, usable=lambda: False, state=lambda: (local_mt.STATE_IDLE, ""))
    msg = mgr.missing_message("en", "zh-TW", "hello")
    check("沒裝 AI 離線翻譯時仍提示下載", "下載" in msg, msg)

    print("ALL_HEALTH_FIXES_314_PASSED" if OK else "HEALTH_FIXES_314_FAILED")
    return 0 if OK else 1


if __name__ == "__main__":
    sys.exit(main())
