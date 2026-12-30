"""v3.20 工具列一鍵設定：62 個「顯示哪些按鈕」開關收成 精簡／會議／完整／出廠預設。

執行：.\\.venv\\Scripts\\python.exe tests\\test_toolbar_presets.py
- 預設內容：各組數量、互不相同、出廠預設＝AppConfig() 預設值、沒動過的使用者顯示「出廠預設」。
- 設定頁：選一組 → 下面 62 個勾選跟著變、按確定才存；手動改一個 → 顯示「自訂」；載入時認得目前是哪一組。
- 首次設定精靈：新安裝開會／雙向＝會議、看影片＝精簡；重跑精靈（不是新安裝）不動使用者的勾選。
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication, QMessageBox  # noqa: E402

from app import config as cfg_mod  # noqa: E402

ok = True


def check(name, cond, detail=""):
    global ok
    print(("  PASS  " if cond else "  FAIL  ") + name + ("" if cond else f"  -> {str(detail)[:300]}"))
    ok &= bool(cond)


def section_presets():
    print("[預設內容]")
    try:
        from app import toolbar_presets as tbp
    except ImportError as exc:
        check("有 app.toolbar_presets", False, exc)
        return None
    mk, ck = tbp.main_keys(), tbp.cinema_keys()
    check("主視窗 25 個（v3.26 加了句數、原文、導讀、字級、字型、停頓、原文週期；v3.37 加了查字典）＋電影模式 27 個（v3.26 加了導讀、v3.37 查字典）＋v3.39 兩邊各加 🔒 排列鎖、📋、📺（原本共用一個勾選）＋v3.44 兩邊各加 🗒 💬＋v3.50 兩邊各加 🔍＝64 個開關", (len(mk), len(ck)) == (31, 33), (len(mk), len(ck)))
    counts = {n: tbp.visible_count(tbp.preset_values(n)) for n, _ in tbp.CHOICES}
    check("精簡 < 會議 < 完整（主視窗、電影模式都是）",
          counts["minimal"][0] < counts["meeting"][0] < counts["full"][0]
          and counts["minimal"][1] < counts["meeting"][1] < counts["full"][1], counts)
    check("完整＝全部顯示", counts["full"] == (31, 33), counts["full"])
    vals = [tuple(sorted(tbp.preset_values(n).items())) for n, _ in tbp.CHOICES]
    check("四組都不一樣", len(set(vals)) == 4)
    for n, _ in tbp.CHOICES:
        check(f"「{n}」認得自己", tbp.match_preset(tbp.preset_values(n)) == n)
    check("沒動過設定的使用者＝出廠預設", tbp.match_preset(tbp.config_values(cfg_mod.AppConfig())) == tbp.FACTORY)
    v = tbp.preset_values(tbp.MEETING)
    v["tb_show_level"] = not v["tb_show_level"]
    check("改一個就是自訂", tbp.match_preset(v) == tbp.CUSTOM)
    check("每組都留著開始翻譯要用的：音訊來源、語言、電影模式",
          all(tbp.preset_values(n)[k] for n, _ in tbp.CHOICES for k in ("tb_show_audio_source", "tb_show_langs", "tb_show_subtitle_mode")))
    check("會議組有講者、鎖定視窗", v["tb_show_speakers"] and v["tb_show_window_picker"])
    return tbp


def section_dialog(tbp):
    print("[設定頁]")
    from app import ui_overlay as uo

    QMessageBox.question = staticmethod(lambda *a, **k: QMessageBox.StandardButton.No)
    sd = uo.SettingsDialog(cfg_mod.AppConfig())
    cmb = getattr(sd, "cmb_tb_preset", None)
    check("設定頁有「工具列一鍵設定」", cmb is not None)
    if cmb is None or tbp is None:
        return
    check("打開時認得出廠預設", cmb.currentData() == tbp.FACTORY, cmb.currentText())
    check("顯示按鈕數（v3.37 兩邊都多了 📚 查字典、v3.39 🔒 排列鎖，預設顯示）", "18" in sd.lbl_tb_preset.text() and "7" in sd.lbl_tb_preset.text(), sd.lbl_tb_preset.text())
    cmb.setCurrentIndex(cmb.findData(tbp.MINIMAL))
    cmb.activated.emit(cmb.currentIndex())
    want = tbp.preset_values(tbp.MINIMAL)
    got = {a: c.isChecked() for a, c in list(sd._tb_checks.items()) + list(sd._sub_tb_checks.items())}
    check("選「精簡」→ 62 個勾選照著變", got == want, [k for k in want if got.get(k) != want[k]])
    check("選完仍顯示「精簡」", cmb.currentData() == tbp.MINIMAL, cmb.currentText())
    new = sd.build_updated_config()
    check("按確定存的就是精簡那組", tbp.match_preset(tbp.config_values(new)) == tbp.MINIMAL)
    sd._tb_checks["tb_show_level"].setChecked(True)
    check("手動多勾一個 → 顯示「自訂」", cmb.currentData() == tbp.CUSTOM, cmb.currentText())
    cmb.setCurrentIndex(cmb.findData(tbp.CUSTOM))
    cmb.activated.emit(cmb.currentIndex())
    check("選「自訂」不動勾選", sd._tb_checks["tb_show_level"].isChecked())
    sd.close()
    sd.deleteLater()

    cfg = cfg_mod.AppConfig()
    tbp.apply_to_config(cfg, tbp.MEETING)
    sd2 = uo.SettingsDialog(cfg)
    check("載入「會議」的設定 → 下拉選單顯示會議", sd2.cmb_tb_preset.currentData() == tbp.MEETING, sd2.cmb_tb_preset.currentText())
    sd2.close()
    sd2.deleteLater()


def section_wizard(tbp):
    print("[首次設定精靈]")
    from app import first_run_wizard as wz

    base = cfg_mod.AppConfig()
    m = wz.apply_wizard_choices(base, "meeting", "en", "zh-TW", first_run=True)
    v = wz.apply_wizard_choices(base, "video", "en", "zh-TW", first_run=True)
    t = wz.apply_wizard_choices(base, "two_way", "en", "zh-TW", first_run=True)
    if tbp is None:
        check("新安裝套用工具列預設", False, "no toolbar_presets")
        return
    check("新安裝選「開會」→ 會議組", tbp.match_preset(tbp.config_values(m)) == tbp.MEETING)
    check("新安裝選「看影片」→ 精簡組", tbp.match_preset(tbp.config_values(v)) == tbp.MINIMAL)
    check("新安裝選「雙向對話」→ 會議組", tbp.match_preset(tbp.config_values(t)) == tbp.MEETING)
    mine = cfg_mod.AppConfig()
    mine.tb_show_level = False
    mine.sub_tb_show_history = True
    again = wz.apply_wizard_choices(mine, "video", "en", "zh-TW", first_run=False)
    check("重跑精靈不動使用者自己的勾選", tbp.config_values(again) == tbp.config_values(mine))
    check("精靈仍擷取系統音訊（Teams 專屬音訊評估後不當預設）", m.audio_mode == "system_loopback", m.audio_mode)


def main():
    app = QApplication.instance() or QApplication(sys.argv)  # noqa: F841
    tbp = section_presets()
    section_dialog(tbp)
    section_wizard(tbp)
    print("ALL_TOOLBAR_PRESETS_PASSED" if ok else "SOME_TOOLBAR_PRESETS_FAILED")
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
