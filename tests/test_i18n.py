"""介面語言（中文／English）回歸測試。

執行：.\\.venv\\Scripts\\python.exe tests\\test_i18n.py
- 查表／樣板／多行／HTML／缺翻譯回退
- QML 主視窗即時切換（不必重開）與切回中文
- 設定頁等 Qt 對話框顯示時整棵翻譯，切回中文還原原文
- 英文模式截圖：tests/_artifacts/i18n_en_*.png
"""
import json
import os
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("QSG_RENDER_LOOP", "basic")

import app.config as cfg_mod  # noqa: E402

tmp = tempfile.mkdtemp()
cfg_mod.USER_DATA_DIR = Path(tmp)
cfg_mod.CONFIG_PATH = Path(tmp) / "config.json"

from PySide6.QtCore import Q_ARG, Q_RETURN_ARG, QMetaObject  # noqa: E402
from PySide6.QtQuick import QQuickWindow, QSGRendererInterface  # noqa: E402
from PySide6.QtWidgets import QApplication, QTabWidget  # noqa: E402

QQuickWindow.setGraphicsApi(QSGRendererInterface.GraphicsApi.Direct3D11)
from app import i18n  # noqa: E402


def check(name, cond, detail=""):
    print(f"  {'PASS' if cond else 'FAIL'}  {name}{('  -> ' + str(detail)) if detail and not cond else ''}")
    return bool(cond)


def main() -> int:
    ok = True
    print("[lookup]")
    data = json.loads((ROOT / "app" / "i18n_en.json").read_text(encoding="utf-8"))
    ok &= check("translation table loads (>600 strings, templates)", len(data["strings"]) > 600 and len(data["templates"]) > 20)
    i18n.set_language("zh")
    ok &= check("zh: passthrough", i18n.t("▶ 開始翻譯") == "▶ 開始翻譯")
    i18n.set_language("en")
    ok &= check("en: exact", i18n.t("▶ 開始翻譯") == "▶ Start", i18n.t("▶ 開始翻譯"))
    ok &= check("en: surrounding spaces kept", i18n.t(" 取消 ") == " Cancel ", repr(i18n.t(" 取消 ")))
    ok &= check("en: template with number", i18n.t("👥 語者 (3)") == "👥 Speakers (3)", i18n.t("👥 語者 (3)"))
    ok &= check("en: nested template", i18n.t("步驟 3/4：正在載入語音模型 large-v3-turbo…") == "Step 3/4: Loading speech model large-v3-turbo…", i18n.t("步驟 3/4：正在載入語音模型 large-v3-turbo…"))
    ok &= check("en: multi-line", i18n.t("取消\n確定") == "Cancel\nOK", repr(i18n.t("取消\n確定")))
    # v3.22：補齊收音中斷原因、快捷鍵被占用（不帶 ⚠ 的版本）
    for zh, en in (("Teams 行程已重啟", "Teams process restarted"), ("找不到音訊裝置", "Audio device not found"),
                   ("音訊裝置開啟失敗", "Failed to open the audio device"), ("電腦睡眠喚醒", "PC woke from sleep"),
                   ("LLM 輸出夾帶翻譯說明文字", "LLM output included translator notes")):
        ok &= check(f"en v3.22: {en}", i18n.t(zh) == en, i18n.t(zh))
    s = i18n.t("Ctrl+Alt+Z 已被其他程式占用（隱藏／顯示字幕視窗不會生效，請換一組）")
    ok &= check("en v3.22: hotkey taken (no ⚠)", not i18n.has_cjk(s) and s.startswith("Ctrl+Alt+Z is already used"), s)
    s = i18n.t("Ctrl+Alt+T, Ctrl+Alt+G 已被其他程式占用，可到 ⚙ 設定 →「快捷鍵」更換")
    ok &= check("en v3.22: several hotkeys taken", not i18n.has_cjk(s), s)
    src = (ROOT / "app/ui_overlay.py").read_text(encoding="utf-8")
    ok &= check("en v3.22: tray hotkey list not joined with 、 in English (v3.40: only zh / zh-CN / ja use 、)",
                '("、" if i18n.is_cjk_ui() else ", ").join(failed)' in src
                and not i18n.is_cjk_ui("en") and not i18n.is_cjk_ui("de") and i18n.is_cjk_ui("ja"))
    ok &= check("en: rich text keeps tags", i18n.t("<b>取消</b>") == "<b>Cancel</b>", i18n.t("<b>取消</b>"))
    ok &= check("en: unknown text falls back to Chinese", i18n.t("這句不存在對照表") == "這句不存在對照表")
    ok &= check("en: no CJK untouched", i18n.t("large-v3-turbo") == "large-v3-turbo")
    i18n.set_language("zh")

    print("[live UI switch]")
    app = QApplication(sys.argv)
    from app.ui_overlay import SettingsDialog, create_overlay_engine

    cfg = cfg_mod.AppConfig()
    cfg.close_action = "exit"
    engine, bridge = create_overlay_engine(app, cfg)
    win = engine.rootObjects()[0]

    def qml_tx(text):
        return QMetaObject.invokeMethod(win, "tx", Q_RETURN_ARG("QVariant"), Q_ARG("QVariant", text))

    def pump(sec):
        end = time.time() + sec
        while time.time() < end:
            app.processEvents()
            time.sleep(0.01)

    out = ROOT / "tests" / "_artifacts"
    out.mkdir(parents=True, exist_ok=True)
    try:
        pump(0.8)
        ok &= check("starts in Chinese", bridge.uiLang == "zh" and win.property("title") == "譯活 EvoInterpreter")
        zh_status = bridge.statusText
        bridge.toggleUiLanguage()
        pump(0.6)
        ok &= check("toggle -> en, persisted", bridge.uiLang == "en" and cfg_mod.AppConfig.load().ui_language == "en")
        ok &= check("bridge text translated", not i18n.has_cjk(bridge.statusText) or bridge.statusText == zh_status, bridge.statusText)
        ok &= check("QML tr() live", qml_tx("▶ 開始翻譯") == "▶ Start", qml_tx("▶ 開始翻譯"))
        ok &= check("window title does not change with the language (own-window detection)", win.property("title") == "譯活 EvoInterpreter")
        win.grabWindow().save(str(out / "i18n_en_hud.png"))
        bridge.toggleSubtitleMode()
        pump(0.8)
        win.grabWindow().save(str(out / "i18n_en_cinema.png"))
        bridge.toggleSubtitleMode()
        pump(0.4)

        sd = SettingsDialog(bridge._cfg)
        sd.resize(900, 640)
        sd.show()
        pump(0.4)
        tabs = sd.findChild(QTabWidget)
        names = [tabs.tabText(i) for i in range(tabs.count())]
        ok &= check("settings tabs in English", names[0] == "Audio, recognition and speakers" and names[-1] == "About and Support", names)
        sd.grab().save(str(out / "i18n_en_settings.png"))
        bridge.setUiLanguage("zh")
        pump(0.3)
        names_zh = [tabs.tabText(i) for i in range(tabs.count())]
        ok &= check("open dialog switches back to Chinese", names_zh[0] == "音訊、辨識與語者", names_zh)
        ok &= check("QML back to Chinese", qml_tx("▶ 開始翻譯") == "▶ 開始翻譯")
        sd.close()
        sd.deleteLater()
    finally:
        bridge.cleanup()
        del engine
        bridge.deleteLater()
        app.processEvents()

    print("ALL_I18N_CHECKS_PASSED" if ok else "I18N_CHECKS_FAILED")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
