"""v3.38.2：拿掉 NLLB 離線包。

NLLB-200 是 CC-BY-NC（不能商用），涵蓋的語言 Hy-MT3 都有。使用者的意思照最保守的讀法（L6）：
- 不再提供下載、不再用來翻譯（離線翻譯的順序只剩 Hy-MT3 → Argos 語言包）。
- 已經下載過的人：檔案是使用者的，不自動刪；📦 清單列出「已停止支援」＋刪除鈕，使用者點了才刪，刪完就不再列。
- 沒下載過的人：清單上看不到它；缺語言包的提示不再叫人去下載 NLLB。
A 邏輯（真的 OfflineNmtManager，暫存資料夾裡放一個假的 NLLB 資料夾）；B 真的 📦 視窗（中英文介面）。
網路一律換成假傳輸（舊版會真的去下載）。

執行：.\\.venv\\Scripts\\python.exe tests\\test_3382.py
"""
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import httpx  # noqa: E402

import app.config as cfg_mod  # noqa: E402

OK = True
NLLB = "nllb_200_int8"
_TMP = Path(tempfile.mkdtemp(prefix="tlt_3382_"))
cfg_mod.USER_DATA_DIR, cfg_mod.CONFIG_PATH = _TMP, _TMP / "config.json"

from app import offline_nmt  # noqa: E402


def check(name, cond, detail=""):
    global OK
    print(("  PASS " if cond else "  FAIL ") + name + ("" if cond else f"  -> {str(detail)[:300]}"))
    if not cond:
        OK = False


def plant(base: Path) -> Path:
    d = base / NLLB
    d.mkdir(parents=True, exist_ok=True)
    (d / "model.bin").write_bytes(b"M" * 300_000)
    (d / "tokenizer.json").write_text("{}", encoding="utf-8")
    (d / "config.json").write_text("{}", encoding="utf-8")
    return d


_real_client = httpx.Client


def _no_network(**kw):
    kw.pop("transport", None)
    return _real_client(transport=httpx.MockTransport(lambda req: httpx.Response(404)), **kw)


def section_a_logic():
    print("[A] 邏輯：不再下載、不再翻譯，已下載的只能刪")
    offline_nmt.httpx.Client = _no_network
    try:
        ids = {p.pack_id for p in offline_nmt.OFFLINE_PACK_CATALOG}
        kinds = {p.kind for p in offline_nmt.OFFLINE_PACK_CATALOG}
        check("目錄裡沒有 NLLB", NLLB not in ids and "nllb" not in kinds, sorted(ids)[:5])
        check("不能再下載 NLLB", NLLB not in getattr(offline_nmt, "_PACK_BY_ID", {}))

        base = _TMP / "with_nllb"
        d = plant(base)
        mgr = offline_nmt.OfflineNmtManager(base)
        check("只有 NLLB 時日文→繁中不算能翻", not mgr.can_translate("ja", "zh-TW"), mgr.describe_route("ja", "zh-TW"))
        check("路線顯示「離線包未下載」", mgr.describe_route("ja", "zh-TW") == "離線包未下載", mgr.describe_route("ja", "zh-TW"))
        try:
            out = mgr.translate("こんにちは、元気ですか", "ja", "zh-TW")
            err = f"翻出了 {out}"
        except offline_nmt.OfflinePackMissingError as exc:
            err = str(exc)
        except Exception as exc:  # 舊版會去載 NLLB 模型（假檔案 → 失敗）
            err = f"{type(exc).__name__}: {exc}"
        check("翻譯不用 NLLB：照「缺語言包」提示", "離線語言包" in err and "NLLB" not in err, err)
        msg = mgr.missing_message("ja", "zh-TW")
        check("缺語言包的提示不再叫人下載 NLLB", "NLLB" not in msg and "「日文 → 英文」" in msg, msg)

        if hasattr(mgr, "warm_disk_cache"):  # v3.47：清單只讀快取，容量在背景算（視窗打開時做的事）
            mgr.warm_disk_cache()
        rows = [p for p in mgr.list_packs() if p["pack_id"] == NLLB]
        check("已下載的 NLLB 還列在清單上（給使用者刪）", len(rows) == 1, len(rows))
        if rows:
            r = rows[0]
            check("標成停止支援", r.get("retired") is True and r["status_text"] == getattr(offline_nmt, "RETIRED_STATUS", "?"), r)
            check("顯示佔用多少", r["installed"] and r["installed_mb"] > 0, r)
        check("停止支援的不算「已安裝的離線包」", mgr.installed_pack_count() == 0, mgr.installed_pack_count())
        try:
            res = mgr.download_pack(NLLB)
            dl = f"download_pack 回 {res}"
        except ValueError:
            dl = ""
        check("下載 NLLB 會被拒絕（不連網）", dl == "", dl)
        check("沒點刪除前檔案都還在（不自動刪）", (d / "model.bin").is_file())
        mgr.delete_pack(NLLB)
        check("刪除後資料夾不見", not d.exists())
        check("刪除後清單不再列出", not any(p["pack_id"] == NLLB for p in mgr.list_packs()))

        empty = offline_nmt.OfflineNmtManager(_TMP / "no_nllb")
        check("沒下載過：清單上看不到", not any(p["pack_id"] == NLLB for p in empty.list_packs()))
        check("其他包照常列出（Argos、Hy-MT3）", {"en_zt", "hymt3"} <= {p["pack_id"] for p in empty.list_packs()})
    finally:
        offline_nmt.httpx.Client = _real_client


def section_b_dialog():
    print("[B] 真的 📦 視窗")
    from PySide6.QtWidgets import QAbstractButton, QApplication, QLabel, QMessageBox

    from app import i18n
    from app.i18n_qt import translate_widget_tree
    from app.ui_overlay import OfflinePacksDialog

    app = QApplication.instance() or QApplication([])
    title = offline_nmt.pack_title(NLLB)

    def find_row(dlg):
        for r in range(dlg.tbl.rowCount()):
            it = dlg.tbl.item(r, 0)
            if it is not None and ("NLLB" in it.text()):
                return r
        return -1

    base = _TMP / "dlg"
    d = plant(base)
    mgr = offline_nmt.OfflineNmtManager(base)
    dlg = OfflinePacksDialog(mgr)
    dlg.show()
    app.processEvents()
    r = find_row(dlg)
    check("清單上有這一列", r >= 0, title)
    if r >= 0:
        wrap = dlg.tbl.cellWidget(r, 3)
        st = wrap.findChild(QLabel).text() if wrap else ""
        btn = dlg.tbl.cellWidget(r, 4)
        check("狀態寫「已停止支援」", "停止支援" in st, st)
        check("按鈕是「刪除」（不是下載）", btn is not None and btn.text() == "刪除", btn.text() if btn else None)
        check("說明寫不會再用來翻譯", "不會再用來翻譯" in dlg.tbl.item(r, 1).text(), dlg.tbl.item(r, 1).text())
        check("上方統計不把它算成已安裝", "<b>0</b>" in dlg.lbl_summary.text(), dlg.lbl_summary.text())
        n_before = dlg.tbl.rowCount()
        asked = []
        orig_q = QMessageBox.question
        QMessageBox.question = staticmethod(lambda *a, **k: (asked.append(a[2] if len(a) > 2 else ""), QMessageBox.StandardButton.No)[1])
        try:
            btn.click()
            app.processEvents()
            check("按刪除會先問，回答「否」就不刪", asked and d.exists(), asked)
            QMessageBox.question = staticmethod(lambda *a, **k: QMessageBox.StandardButton.Yes)
            btn.click()
            app.processEvents()
        finally:
            QMessageBox.question = orig_q
        check("回答「是」：資料夾刪掉", not d.exists())
        check("這一列從清單消失", find_row(dlg) < 0 and dlg.tbl.rowCount() == n_before - 1, dlg.tbl.rowCount())
    dlg.close()
    dlg.deleteLater()
    app.processEvents()

    plant(base)
    i18n.set_language("en")
    try:
        dlg = OfflinePacksDialog(mgr)
        dlg.show()
        app.processEvents()
        dlg.refresh_rows()
        translate_widget_tree(dlg)
        app.processEvents()
        r = find_row(dlg)
        bad = []
        if r >= 0:
            for c in range(dlg.tbl.columnCount()):
                it = dlg.tbl.item(r, c)
                if it is not None and i18n.has_cjk(it.text()):
                    bad.append(it.text())
                w = dlg.tbl.cellWidget(r, c)
                if w is not None:
                    for x in [w] + w.findChildren(QLabel) + w.findChildren(QAbstractButton):
                        t = x.text() if hasattr(x, "text") else ""
                        if t and i18n.has_cjk(t):
                            bad.append(t)
        check("英文介面：這一列沒有中文", r >= 0 and not bad, bad or r)
        dlg.close()
        dlg.deleteLater()
        app.processEvents()
    finally:
        i18n.set_language("zh")


def main():
    section_a_logic()
    section_b_dialog()
    print("ALL_V3382_PASSED" if OK else "V3382_FAILED")
    return 0 if OK else 1


if __name__ == "__main__":
    sys.exit(main())
