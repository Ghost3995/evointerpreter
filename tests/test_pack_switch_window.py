"""v4.0.10 📦 離線包視窗的欄寬：每種介面語言一打開就看得到「停用／啟用」，不必往右捲；狀態和按鈕的字不被切掉。

要開真視窗：Windows 上 Qt 的無畫面模式找不到系統字型，每個字都算 13 px，量出來的寬度不是使用者看到的
（同一句「Installed (824.1 MB)」真視窗 120 px、無畫面模式 260 px，2026-12-30 檢查員量到）。
所以這裡不改 Qt 的平台設定，run_all 會照真視窗的規則跑（只開在測試用螢幕、不搶焦點）。
不連網、不碰真的離線模型資料夾、不點任何按鈕。

執行：.\\.venv\\Scripts\\python.exe tests\\test_pack_switch_window.py
"""
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import app.config as cfg_mod  # noqa: E402

TMP = Path(tempfile.mkdtemp(prefix="ei_packs_win_"))
PACKS = TMP / "offline_models"
PACKS.mkdir()
cfg_mod.USER_DATA_DIR, cfg_mod.CONFIG_PATH, cfg_mod.OFFLINE_MODELS_DIR = TMP, TMP / "config.json", PACKS

from PySide6.QtWidgets import QApplication  # noqa: E402

from app import i18n, offline_nmt  # noqa: E402
from app import ui_overlay as uo  # noqa: E402

LANGS = ("zh-TW", "zh-CN", "en", "ja", "ko", "vi", "th", "id", "es", "de", "fr", "pt")
OK = True


def check(name, cond, detail=""):
    global OK
    OK = OK and bool(cond)
    print(f"  {'PASS' if cond else 'FAIL'} {name}" + ("" if cond else f"  -> {detail}"))


class Packs(offline_nmt.OfflineNmtManager):
    """真的清單，狀態換成假的：已安裝、停用中、被別包擋住、沒安裝四種輪流，每一種字都量得到。"""

    def list_packs(self):
        rows = super().list_packs()
        for i, p in enumerate(rows):
            if i % 4 != 3:
                p.update(installed=True, downloading=False, installed_mb=1234.5, disabled=i % 4 == 1,
                         blocked_by=rows[0]["title"] if i % 4 == 2 else "")
        return rows


def main() -> int:
    app = QApplication.instance() or QApplication([])

    def settle(sec=0.3):
        end = time.time() + sec
        while time.time() < end:
            app.processEvents()
            time.sleep(0.01)

    print(f"[A] 每種介面語言的欄寬（{app.platformName()}）")
    for lang in LANGS:
        i18n.set_language(lang)
        dlg = uo.OfflinePacksDialog(Packs(PACKS))  # 每次重開：使用者看到的是「一打開」的樣子
        dlg.resize(1000, 540)
        dlg.show()
        settle()
        t, view = dlg.tbl, dlg.tbl.viewport()
        cols = [t.columnWidth(c) for c in range(t.columnCount())]
        sw = [b for b in dlg._switch_btns.values() if b.isVisible()]
        right = max((b.mapTo(view, b.rect().topRight()).x() for b in sw), default=-1)
        check(f"{lang}：「停用／啟用」整個在畫面內、沒有左右捲軸", 0 < right < view.width() and t.horizontalScrollBar().maximum() == 0, (right, view.width(), cols))
        cut = [(w.text(), w.sizeHint().width(), w.width()) for w in [r[1] for r in dlg._row_widgets.values()] + sw if w.sizeHint().width() > w.width()]
        check(f"　{lang}：狀態和按鈕的字沒有被切掉", len(sw) > 0 and not cut, (cut, cols))
        check(f"　{lang}：名稱和說明都還看得到", min(cols[0], cols[1]) >= 100, cols)
        dlg.close()
        dlg.deleteLater()
    i18n.set_language("zh-TW")
    print("ALL_PACK_SWITCH_WINDOW_PASSED" if OK else "PACK_SWITCH_WINDOW_FAILED")
    return 0 if OK else 1


if __name__ == "__main__":
    sys.exit(main())
