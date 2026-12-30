"""v3.7.0 首次啟動精靈驗收測試：離線包路線、設定套用、設定遷移、精靈 GUI 流程、背景下載通知、重新執行入口。

執行：.\\.venv\\Scripts\\python.exe tests\\test_first_run_wizard.py
（不開啟真實音訊裝置、不連網：收音與下載皆以假物件模擬；設定檔隔離到暫存目錄）
"""
import json
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import app.config as cfg_mod  # noqa: E402

_tmp = tempfile.mkdtemp()
cfg_mod.USER_DATA_DIR = Path(_tmp)
cfg_mod.CONFIG_PATH = Path(_tmp) / "config.json"

from PySide6.QtCore import QtMsgType, qInstallMessageHandler  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

_qt_warnings = []


def _qt_handler(mode, ctx, msg):
    if mode in (QtMsgType.QtWarningMsg, QtMsgType.QtCriticalMsg, QtMsgType.QtFatalMsg):
        _qt_warnings.append(msg)


def check(name, cond, detail=""):
    print(f"  {'PASS' if cond else 'FAIL'}  {name}{('  -> ' + str(detail)[:200]) if detail and not cond else ''}")
    return bool(cond)


class FakeCapture:
    """取代 WasapiPyAudioCapture：不開真實裝置，啟動時回報裝置名稱。"""

    instances = []

    def __init__(self, mode, device_index, on_frame, on_level, on_status, on_error):
        self.mode = mode
        self.on_level = on_level
        self.on_status = on_status
        self.stopped = False
        FakeCapture.instances.append(self)

    def start(self):
        label = "系統音訊" if self.mode == "system_loopback" else "麥克風"
        self.on_status(f"{label}：Fake Device {self.mode}（即時收音中）")

    def stop(self):
        self.stopped = True


class FakeMgr:
    def __init__(self, installed=()):
        self.installed = set(installed)
        self.calls = []
        self.fail = set()

    def is_installed(self, pid):
        return pid in self.installed

    def list_packs(self):
        from app.offline_nmt import OFFLINE_PACK_CATALOG

        out = []
        for s in OFFLINE_PACK_CATALOG:
            inst = s.pack_id in self.installed
            out.append({
                "pack_id": s.pack_id, "title": s.title, "installed": inst, "downloading": False,
                "progress": 1.0 if inst else 0.0, "installed_mb": s.size_mb if inst else 0.0, "size_mb": s.size_mb,
                "status_text": "失敗：network" if s.pack_id in self.fail else ("已安裝" if inst else "未下載"),
                "note": "", "src_code": s.src_code, "dst_code": s.dst_code,
            })
        return out

    def download_pack(self, pid, on_update=None):
        self.calls.append(pid)
        if on_update:
            on_update()
        if pid in self.fail:
            return False
        self.installed.add(pid)
        if on_update:
            on_update()
        return True


def pump(qapp, cond, timeout=3.0):
    t0 = time.monotonic()
    while time.monotonic() - t0 < timeout:
        qapp.processEvents()
        if cond():
            return True
        time.sleep(0.01)
    return cond()


def main() -> int:
    ok = True
    qapp = QApplication.instance() or QApplication(sys.argv)
    qInstallMessageHandler(_qt_handler)
    from app import i18n
    from app.offline_nmt import packs_for_route
    import app.audio_capture as ac
    import app.first_run_wizard as wz
    import app.ui_overlay as ui

    print("[offline pack routes]")
    ok &= check("en -> zh-TW uses en_zt", packs_for_route("en", "zh-TW") == ["en_zt"], packs_for_route("en", "zh-TW"))
    ok &= check("auto -> zh-TW assumes English", packs_for_route("auto", "zh-TW") == ["en_zt"])
    ok &= check("ja -> zh-TW pivots via English", packs_for_route("ja", "zh-TW") == ["ja_en", "en_zt"], packs_for_route("ja", "zh-TW"))
    ok &= check("zh-TW -> en direct", packs_for_route("zh-TW", "en") == ["zt_en"])
    ok &= check("same language -> nothing", packs_for_route("en", "en") == [])
    ok &= check("two-way en<->zh-TW suggests both directions", wz.wizard_packs("two_way", "en", "zh-TW") == ["en_zt", "zt_en"], wz.wizard_packs("two_way", "en", "zh-TW"))
    ok &= check("two-way auto source treats other side as English", wz.reverse_language("auto", "zh-TW") == ("zh", "en"))
    ok &= check("meeting only suggests forward pack", wz.wizard_packs("meeting", "en", "zh-TW") == ["en_zt"])

    print("[apply choices]")
    base = cfg_mod.AppConfig()
    base.translator_provider = "offline_nmt"
    base.subtitle_mode = False
    v = wz.apply_wizard_choices(base, "video", "en", "zh-TW", first_run=True)
    ok &= check("video -> cinema subtitle mode", v.subtitle_mode is True and v.usage_mode == "video")
    ok &= check("first run -> smart auto translation engine", v.translator_provider == "auto_best" and v.online_service == "auto_online")
    ok &= check("wizard_done set, input not mutated", v.wizard_done is True and base.wizard_done is False and base.translator_provider == "offline_nmt")
    m = wz.apply_wizard_choices(v, "meeting", "ja", "zh-CN", first_run=False)
    ok &= check("meeting -> HUD + speaker names", m.subtitle_mode is False and m.show_speaker_name is True)
    ok &= check("languages applied, last_zh_target remembered", (m.source_language, m.target_language, m.last_zh_target) == ("ja", "zh-CN", "zh-CN"))
    base.translator_provider = "lm_studio"
    r = wz.apply_wizard_choices(base, "meeting", "en", "zh-TW", first_run=False)
    ok &= check("re-run keeps user's translation engine", r.translator_provider == "lm_studio")

    print("[config migration]")
    cfg_mod.CONFIG_PATH.unlink(missing_ok=True)
    fresh = cfg_mod.AppConfig.load()
    ok &= check("fresh install -> wizard not done", fresh.wizard_done is False and fresh.config_version == cfg_mod.CONFIG_VERSION)
    old = json.loads(cfg_mod.CONFIG_PATH.read_text(encoding="utf-8"))
    old["config_version"] = 12
    old.pop("wizard_done", None)
    old.pop("usage_mode", None)
    cfg_mod.CONFIG_PATH.write_text(json.dumps(old), encoding="utf-8")
    up = cfg_mod.AppConfig.load()
    ok &= check("upgrade from v12 -> wizard treated as done", up.wizard_done is True and up.config_version == cfg_mod.CONFIG_VERSION)
    ok &= check("upgrade persisted", json.loads(cfg_mod.CONFIG_PATH.read_text(encoding="utf-8")).get("wizard_done") is True)
    fresh.save()
    ok &= check("finished-later fresh config stays not-done", cfg_mod.AppConfig.load().wizard_done is False)

    print("[wizard GUI flow]")
    import app.offline_nmt as onmt

    onmt._HAS_NVIDIA = False  # 既有流程以「沒有 NVIDIA 顯卡」驗證（AI 離線翻譯不預設勾選）；GPU 情境見下方 v3.10 段落
    ac.WasapiPyAudioCapture = FakeCapture  # 精靈在 _start_capture 內才 import，因此替換模組屬性即可
    mgr = FakeMgr()
    started = []

    def fake_start(pid, on_update):
        started.append(pid)
        return True

    i18n.set_language("zh")
    cfg = cfg_mod.AppConfig()
    dlg = wz.FirstRunWizard(cfg, offline_mgr=mgr, start_download=fake_start, first_run=True)
    dlg.show()
    qapp.processEvents()
    ok &= check("opens on step 1 with meeting preselected", dlg.stack.currentIndex() == 0 and dlg.usage() == "meeting")
    ok &= check("back disabled on first step", not dlg.btn_back.isEnabled())
    dlg._usage_btns["video"].click()
    ok &= check("usage cards are exclusive", dlg.usage() == "video" and not dlg._usage_btns["meeting"].isChecked())
    dlg.btn_next.click()
    ok &= check("step 2 defaults English -> Traditional Chinese", dlg.languages() == ("en", "zh-TW"))
    ok &= check("offline pack checkbox pre-checked with size", dlg.chk_pack.isVisibleTo(dlg) and dlg.chk_pack.isChecked() and "67.5 MB" in dlg.chk_pack.text(), dlg.chk_pack.text())
    ok &= check("engine note explains smart auto", "智慧自動" in dlg.lbl_engine.text())
    ok &= check("reverse direction hidden for video", not dlg.lbl_reverse.isVisibleTo(dlg))
    ok &= check("no NVIDIA -> AI offline translation offered but unchecked, CPU warning", dlg.chk_ai.isVisibleTo(dlg) and not dlg.chk_ai.isChecked() and "CPU" in dlg.lbl_ai_hint.text(), dlg.lbl_ai_hint.text())
    dlg.btn_next.click()
    ok &= check("leaving step 2 starts pack download", started == ["en_zt"], started)
    ok &= check("step 3 starts speaker capture only", dlg.stack.currentIndex() == 2 and set(dlg._captures) == {"speaker"})
    ok &= check("device name shown", pump(qapp, lambda: "Fake Device" in dlg._dev_speaker.text()), dlg._dev_speaker.text())
    ok &= check("mic meter hidden for video", not dlg._box_mic.isVisibleTo(dlg))
    dlg._captures["speaker"].on_level(0.05)
    pump(qapp, lambda: dlg._bar_speaker.value() == 5)
    ok &= check("quiet level does not confirm", "✅" not in dlg._st_speaker.text())
    dlg._captures["speaker"].on_level(0.6)
    ok &= check("level >= 0.3 confirms audio", pump(qapp, lambda: "✅" in dlg._st_speaker.text()) and dlg._bar_speaker.value() == 60)
    ok &= check("finish button on last step", dlg.btn_next.text() == "完成")
    dlg.btn_back.click()
    ok &= check("going back stops capture", not dlg._captures and FakeCapture.instances[-1].stopped)
    dlg.btn_next.click()
    ok &= check("pack not re-downloaded when passing step 2 again", started == ["en_zt"], started)
    cap = dlg._captures.get("speaker")
    dlg.btn_next.click()
    res = dlg.result_config()
    ok &= check("finish returns video config", res is not None and res.usage_mode == "video" and res.subtitle_mode and res.wizard_done)
    ok &= check("finish stops capture", cap is not None and cap.stopped)
    dlg.deleteLater()

    print("[two-way + skip + already installed]")
    started.clear()
    mgr2 = FakeMgr(installed={"en_zt"})
    dlg2 = wz.FirstRunWizard(cfg, offline_mgr=mgr2, start_download=fake_start, first_run=True)
    dlg2.show()
    dlg2._usage_btns["two_way"].click()
    dlg2.btn_next.click()
    ok &= check("two-way shows my direction", dlg2.lbl_reverse.isVisibleTo(dlg2) and "我說的話" in dlg2.lbl_reverse.text(), dlg2.lbl_reverse.text())
    ok &= check("only missing pack offered", dlg2.selected_packs() == ["zt_en"] and "繁體中文 → 英文" in dlg2.chk_pack.text(), dlg2.chk_pack.text())
    dlg2.chk_pack.setChecked(False)
    dlg2.btn_next.click()
    ok &= check("unchecked -> no download", started == [])
    ok &= check("two-way tests speaker + mic", set(dlg2._captures) == {"speaker", "mic"} and dlg2._box_mic.isVisibleTo(dlg2))
    ok &= check("two-way headphone warning", "請戴耳機" in dlg2.lbl_headphone.text())
    dlg2.btn_skip.click()
    sk = dlg2.result_config()
    ok &= check("skip -> only wizard_done changes", sk is not None and sk.wizard_done and sk.usage_mode == "" and sk.subtitle_mode == cfg.subtitle_mode)
    ok &= check("skip stops captures", all(c.stopped for c in FakeCapture.instances))
    dlg2.deleteLater()

    mgr3 = FakeMgr(installed={"en_zt"})
    dlg3 = wz.FirstRunWizard(cfg, offline_mgr=mgr3, start_download=fake_start, first_run=True)
    dlg3.btn_next.click()
    ok &= check("pack already installed -> checkbox hidden, note shown", not dlg3.chk_pack.isVisibleTo(dlg3) and "已安裝" in dlg3.lbl_pack_hint.text())
    dlg3.deleteLater()

    print("[UI language switch inside wizard]")
    dlg4 = wz.FirstRunWizard(cfg, offline_mgr=FakeMgr(), start_download=fake_start, first_run=True)
    dlg4.show()
    qapp.processEvents()
    dlg4.cmb_ui_lang.setCurrentIndex(1)
    qapp.processEvents()
    en_title = dlg4.windowTitle()
    en_next = dlg4.btn_next.text()
    en_step = dlg4.lbl_step.text()
    en_card = dlg4._usage_btns["meeting"].text()
    ok &= check("English: no CJK on step 1", not any(i18n.has_cjk(s) for s in (en_title, en_next, en_step, en_card)), (en_title, en_next, en_step, en_card))
    dlg4.btn_next.click()
    texts = [dlg4.chk_pack.text(), dlg4.lbl_engine.text(), dlg4.lbl_pack_hint.text(), dlg4.lbl_src.text(), dlg4.chk_ai.text(), dlg4.lbl_ai_hint.text()]
    ok &= check("English: no CJK on step 2", not any(i18n.has_cjk(s) for s in texts), texts)
    dlg4.btn_next.click()
    texts = [dlg4.lbl_headphone.text(), dlg4._st_speaker.text(), dlg4.btn_next.text(), dlg4.btn_beep.text()]
    ok &= check("English: no CJK on step 3", not any(i18n.has_cjk(s) for s in texts), texts)
    dlg4.cmb_ui_lang.setCurrentIndex(0)
    qapp.processEvents()
    ok &= check("switch back to Chinese restores text", dlg4.btn_next.text() == "完成" and dlg4.lbl_step.text() == "步驟 3 / 3", (dlg4.btn_next.text(), dlg4.lbl_step.text()))
    dlg4.reject()
    dlg4.deleteLater()
    i18n.set_language("zh")

    print("[v3.10 AI offline translation in wizard]")
    onmt._HAS_NVIDIA = True
    started.clear()
    dlg5 = wz.FirstRunWizard(cfg, offline_mgr=FakeMgr(), start_download=fake_start, first_run=True)
    dlg5.show()
    dlg5.btn_next.click()
    ok &= check("NVIDIA -> AI offline translation pre-checked with GB size", dlg5.chk_ai.isChecked() and "GB" in dlg5.chk_ai.text() and "NVIDIA" in dlg5.lbl_ai_hint.text(), (dlg5.chk_ai.text(), dlg5.lbl_ai_hint.text()))
    ok &= check("engine note says AI offline translation goes first", "AI 離線翻譯" in dlg5.lbl_engine.text())
    dlg5.btn_next.click()
    ok &= check("small pack first, AI model last", started == ["en_zt", "hymt3"], started)
    dlg5.reject()
    dlg5.deleteLater()
    started.clear()
    dlg6 = wz.FirstRunWizard(cfg, offline_mgr=FakeMgr(installed={"en_zt"}), start_download=fake_start, first_run=True)
    dlg6.btn_next.click()
    dlg6.chk_ai.setChecked(False)
    dlg6.btn_next.click()
    ok &= check("AI unchecked -> nothing downloaded", started == [], started)
    dlg6.reject()
    dlg6.deleteLater()
    dlg7 = wz.FirstRunWizard(cfg, offline_mgr=FakeMgr(installed={"en_zt", "hymt3"}), start_download=fake_start, first_run=True)
    dlg7.btn_next.click()
    ok &= check("AI installed -> checkbox hidden, note shown", not dlg7.chk_ai.isVisibleTo(dlg7) and "已安裝" in dlg7.lbl_ai_hint.text() and dlg7.selected_packs() == [])
    dlg7.reject()
    dlg7.deleteLater()
    onmt._HAS_NVIDIA = False

    print("[bridge background download + notifications]")
    bridge = ui.OverlayBridge(cfg_mod.AppConfig())
    fm = FakeMgr()
    bridge.set_offline_manager(fm)
    notes = []
    bridge.notify_tray = lambda title, msg, delay_ms=0: notes.append((title, msg))
    ok &= check("start_pack_download returns True", bridge.start_pack_download("en_zt") is True)
    ok &= check("success -> tray notification", pump(qapp, lambda: len(notes) == 1) and "下載完成" in notes[0][1], notes)
    ok &= check("installed pack not downloaded again", bridge.start_pack_download("en_zt") is False and fm.calls == ["en_zt"])
    fm.fail.add("zt_en")
    bridge.start_pack_download("zt_en")
    ok &= check("failure -> tray failure notice", pump(qapp, lambda: len(notes) == 2) and "失敗" in notes[1][0], notes)

    print("[settings re-run entry]")
    sd = ui.SettingsDialog(cfg_mod.AppConfig())
    ok &= check("settings has re-run wizard button", hasattr(sd, "btn_wizard") and sd.rerun_wizard is False)
    sd.show()
    qapp.processEvents()
    sd.btn_wizard.click()
    ok &= check("button closes settings and flags re-run", sd.rerun_wizard is True and not sd.isVisible())
    sd.deleteLater()
    bridge.cleanup()
    qapp.processEvents()

    relevant = [w for w in _qt_warnings if "propagateSizeHints" not in w]
    ok &= check("no Qt warnings", not relevant, relevant[:3])

    print("ALL_FIRST_RUN_WIZARD_CHECKS_PASSED" if ok else "FIRST_RUN_WIZARD_CHECKS_FAILED")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
