"""v3.8.0 自訂全域快捷鍵驗收測試。

A. 解析／格式化／檢查（不需 GUI）
B. 設定檔：儲存與載入、v13 → v14 遷移、壞值容錯
C. 真實視窗：以自訂組合鍵註冊，再用 keybd_event 送出「真的按鍵」，確認動作被觸發；
   套用新設定後舊組合鍵釋放、新組合鍵生效；系統匣文字與 QML 提示跟著更新；設定頁「快捷鍵」分頁的錄製、
   衝突與占用檢查。測試用 Ctrl+Alt+Shift+F11／F12（不影響使用者原本的快捷鍵），若已被占用則略過 C 的按鍵部分。

執行：.\\.venv\\Scripts\\python.exe tests\\test_hotkeys.py
"""
import ctypes
import gc
import inspect
import json
import os
import sys
import tempfile
import time
from pathlib import Path

os.environ.setdefault("QT_QUICK_CONTROLS_STYLE", "Basic")
os.environ.setdefault("QSG_RENDER_LOOP", "basic")
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

import locked_sim  # noqa: E402
from app import hotkeys as hk  # noqa: E402

SIM = locked_sim.use_sim()  # 螢幕鎖著：真的按鍵到不了這個桌面，改送 Windows 會送的 WM_HOTKEY（見 tests/locked_sim.py）
_BRIDGE = None

OK = True


def check(name, cond, detail=""):
    global OK
    OK &= bool(cond)
    print(f"  {'PASS' if cond else 'FAIL'}  {name}{('  -> ' + str(detail)[:300]) if detail and not cond else ''}", flush=True)


def unit_tests():
    print("[A] 解析與檢查")
    check("parse Ctrl+Alt+T", hk.parse("Ctrl+Alt+T") == (hk.MOD_CONTROL | hk.MOD_ALT, 0x54))
    check("大小寫與順序統一", hk.normalize("alt+ctrl+t") == "Ctrl+Alt+T")
    check("Meta 視為 Win", hk.normalize("Meta+K") == "Win+K")
    check("F 鍵與符號鍵", hk.normalize("ctrl+shift+f9") == "Ctrl+Shift+F9" and hk.normalize("Ctrl+Alt+;") == "Ctrl+Alt+;")
    check("無效字串回傳空", hk.normalize("Ctrl+Foo") == "" and hk.parse("") is None and hk.parse("Ctrl++") is None)
    check("單純字母或只加 Shift 不允許", hk.validate("A") and hk.validate("Shift+A"))
    check("F13～F24 可單獨使用、F5 不行", hk.validate("F13") == "" and hk.validate("F5") != "")
    check("空字串＝不使用（合法）", hk.validate("") == "")
    m = hk.merged({"abort": "ctrl+alt+k", "quick_term": "", "clickthrough": "Shift+Q", "unknown": "Ctrl+Alt+P"})
    check("merged：自訂、停用、無效退回預設、未知動作忽略",
          m["abort"] == "Ctrl+Alt+K" and m["quick_term"] == "" and m["clickthrough"] == "Ctrl+Alt+T" and "unknown" not in m, m)
    check("merged：沒設定的動作用預設", m["toggle_visible"] == "Ctrl+Alt+Z" and m["toggle_running"] == "")
    dup = dict(hk.DEFAULT_HOTKEYS, swap_lang="Ctrl+Alt+T")
    check("conflicts 找出重複指定", hk.conflicts(dup) == [("Ctrl+Alt+T", "clickthrough", "swap_lang")], hk.conflicts(dup))
    regs = hk.registrations(dup)
    check("registrations 略過空白與重複、加上 MOD_NOREPEAT",
          len(regs) == 4 and all(r[2] & hk.MOD_NOREPEAT for r in regs) and [r[0] for r in regs].count("swap_lang") == 0, regs)
    check("熱鍵 id 不重複", len(set(hk.ACTION_IDS.values())) == len(hk.ACTION_IDS))

    from PySide6.QtGui import QKeySequence

    for seq in ("Ctrl+Alt+T", "Ctrl+Shift+F9", "Alt+Win+K", "Ctrl+Alt+PgDown"):
        qt = QKeySequence(hk.to_qt(seq)).toString(QKeySequence.SequenceFormat.PortableText)
        check(f"Qt 往返：{seq}", hk.from_qt_portable(qt) == seq, qt)


def config_tests():
    import app.config as cfg_mod

    print("[B] 設定檔")
    with tempfile.TemporaryDirectory() as tmp:
        orig = (cfg_mod.USER_DATA_DIR, cfg_mod.CONFIG_PATH)
        cfg_mod.USER_DATA_DIR, cfg_mod.CONFIG_PATH = Path(tmp), Path(tmp) / "config.json"
        try:
            c = cfg_mod.AppConfig.load()
            check("新安裝：設定版本是最新的、hotkeys 空（全部用預設）", c.config_version == cfg_mod.CONFIG_VERSION >= 14 and c.hotkeys == {})
            c.hotkeys = {"abort": "Ctrl+Alt+K", "quick_term": ""}
            c.save()
            c2 = cfg_mod.AppConfig.load()
            check("儲存與載入", c2.hotkeys == {"abort": "Ctrl+Alt+K", "quick_term": ""}, c2.hotkeys)
            old = json.loads(cfg_mod.CONFIG_PATH.read_text(encoding="utf-8"))
            old.pop("hotkeys")
            old.pop("two_way_echo_guard")
            old["config_version"] = 13
            cfg_mod.CONFIG_PATH.write_text(json.dumps(old), encoding="utf-8")
            up = cfg_mod.AppConfig.load()
            check("v13 → v14：快捷鍵沿用預設、防回音預設開", up.hotkeys == {} and up.two_way_echo_guard is True and up.config_version == cfg_mod.CONFIG_VERSION)
            check("升級後存檔為 v14", json.loads(cfg_mod.CONFIG_PATH.read_text(encoding="utf-8"))["config_version"] == cfg_mod.CONFIG_VERSION)
            old.update(hotkeys="Ctrl+Alt+K", audio_mode="bogus")
            cfg_mod.CONFIG_PATH.write_text(json.dumps(old), encoding="utf-8")
            bad = cfg_mod.AppConfig.load()
            check("壞值容錯：hotkeys 型別錯→空、未知音源→系統音訊", bad.hotkeys == {} and bad.audio_mode == "system_loopback")
        finally:
            cfg_mod.USER_DATA_DIR, cfg_mod.CONFIG_PATH = orig


# ---------------------------------------------------------------- C. 真實視窗與按鍵
VK = {"Ctrl": 0x11, "Alt": 0x12, "Shift": 0x10, "Win": 0x5B}
KEYEVENTF_KEYUP = 0x0002


def press(seq):
    """以 keybd_event 送出真實按鍵（系統層級的 RegisterHotKey 會攔截）。
    螢幕鎖著（SIM）：確認這個組合鍵真的向 Windows 註冊在 App 的視窗上，再把 Windows 會送的 WM_HOTKEY 送進 App 的訊息迴圈。"""
    if SIM and _BRIDGE is not None:
        hwnd = int(_BRIDGE._window.winId())
        regs = {label: (hk_id, mods, vk) for _a, hk_id, mods, vk, label in hk.registrations(hk.merged(_BRIDGE._cfg.hotkeys))}
        hk_id, mods, vk = regs[seq]
        assert (hwnd, hk_id) in _BRIDGE._registered_hotkeys and not hk.is_available(seq), f"{seq} 沒有真的註冊"
        assert locked_sim.post_hotkey(hwnd, hk_id, mods, vk)
        return
    mods, vk = hk.parse(seq)
    names = [n for bit, n in ((hk.MOD_CONTROL, "Ctrl"), (hk.MOD_ALT, "Alt"), (hk.MOD_SHIFT, "Shift"), (hk.MOD_WIN, "Win")) if mods & bit]
    u = ctypes.windll.user32
    try:
        for n in names:
            u.keybd_event(VK[n], 0, 0, 0)
        u.keybd_event(vk, 0, 0, 0)
        u.keybd_event(vk, 0, KEYEVENTF_KEYUP, 0)
    finally:
        for n in reversed(names):
            u.keybd_event(VK[n], 0, KEYEVENTF_KEYUP, 0)


def pump(app, cond, timeout=2.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        app.processEvents()
        if cond():
            return True
        time.sleep(0.01)
    app.processEvents()
    return cond()


def gui_tests():
    from PySide6.QtCore import QMessageLogContext, QtMsgType, qInstallMessageHandler
    from PySide6.QtGui import QKeySequence, QSurfaceFormat
    from PySide6.QtQuick import QQuickWindow, QSGRendererInterface
    from PySide6.QtWidgets import QApplication, QTabWidget

    import app.config as cfg_mod
    from app.config import AppConfig
    from app.ui_overlay import SettingsDialog, create_overlay_engine

    print("[C] 真實視窗與按鍵")
    warnings_seen = []

    def handler(mode, ctx: QMessageLogContext, msg: str) -> None:
        if mode in (QtMsgType.QtWarningMsg, QtMsgType.QtCriticalMsg) and any(
            t in msg for t in ("QML", "SubtitleOverlay", "ReferenceError", "TypeError", "Binding loop", "Unable to assign", "file:///")
        ):
            warnings_seen.append(msg)

    qInstallMessageHandler(handler)
    QQuickWindow.setGraphicsApi(QSGRendererInterface.GraphicsApi.Direct3D11)
    fmt = QSurfaceFormat()
    fmt.setAlphaBufferSize(8)
    QSurfaceFormat.setDefaultFormat(fmt)
    app = QApplication.instance() or QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)

    K1, K2 = "Ctrl+Alt+Shift+F12", "Ctrl+Alt+Shift+F11"
    keys_free = hk.is_available(K1) and hk.is_available(K2)
    if not keys_free:
        print(f"  SKIP  {K1}／{K2} 已被其他程式占用，略過真實按鍵部分")

    tmp = tempfile.TemporaryDirectory()
    orig = (cfg_mod.USER_DATA_DIR, cfg_mod.CONFIG_PATH)
    cfg_mod.USER_DATA_DIR, cfg_mod.CONFIG_PATH = Path(tmp.name), Path(tmp.name) / "config.json"
    engine = bridge = None
    try:
        cfg = AppConfig()
        cfg.wizard_done = True
        # 只用測試專用組合鍵，其餘停用：不跟正在執行的正式版搶 Ctrl+Alt+Z／T／X／G
        cfg.hotkeys = {a: "" for a in hk.DEFAULT_HOTKEYS}
        cfg.hotkeys["clickthrough"] = K1
        cfg.hotkeys["toggle_running"] = "Ctrl+Alt+Shift+F10"  # 只顯示用（截圖的提示列）
        engine, bridge = create_overlay_engine(app, cfg)
        globals()["_BRIDGE"] = bridge
        if SIM:
            print("  （螢幕鎖著：按鍵改送 Windows 會送的 WM_HOTKEY，剪貼簿改記 App 交出去的內容；見 tests/locked_sim.py）")
        win = engine.rootObjects()[0]
        win.show()
        pump(app, lambda: False, 0.4)

        # 雙向對話字幕卡（對方／我 標籤與顏色）截圖
        from app import two_way
        from app.pipeline import SubtitleItem

        bridge.setQuickAudioMode("two_way")
        bridge.set_ready_state(True)
        bridge.set_running_state(True)
        for uid, (spk, color, orig_t, tr_t, fin) in enumerate(
            [
                ("對方", two_way.PEER_COLOR, "Could you check the schedule and tell me when the samples will be ready?", "你能確認一下時程，告訴我樣品什麼時候會準備好嗎？", True),
                ("我", two_way.ME_COLOR, "好的，我會確認時程，樣品下週五可以準備好。", "Okay, I will check the schedule. The samples can be ready next Friday.", True),
                ("對方", two_way.PEER_COLOR, "Great, thank you, please send me the test report", "太好了，謝謝，請把測試報告寄給我 ⋯", False),
            ],
            start=1,
        ):
            if spk == "我":
                uid += two_way.ME_UTT_OFFSET
            bridge.on_subtitle_update(SubtitleItem(uid, "10:00:0%d" % (uid % 10), "en", orig_t, tr_t, fin, f"two_way_{spk}", spk, color))
        pump(app, lambda: False, 0.6)
        art = ROOT / "tests" / "_artifacts" / "two_way"
        art.mkdir(parents=True, exist_ok=True)
        win.grabWindow().save(str(art / "hud_two_way.png"))
        bridge.toggleSubtitleMode()
        pump(app, lambda: False, 0.6)
        win.grabWindow().save(str(art / "cinema_two_way.png"))
        bridge.toggleSubtitleMode()
        pump(app, lambda: False, 0.3)
        check("雙向對話：切入時講者標籤開啟（一般＋電影）", bridge._cfg.show_speaker_name and bridge._cfg.subtitle_show_speaker_name)
        bridge.setQuickAudioMode("system_loopback")
        check("v3.11 離開雙向對話：電影模式名字還原為切入前（預設關閉）", bridge._cfg.subtitle_show_speaker_name is False
              and bridge._cfg.show_speaker_name is True and bridge._cfg.pre_two_way_names == [], (bridge._cfg.subtitle_show_speaker_name, bridge._cfg.pre_two_way_names))
        bridge.setQuickAudioMode("two_way")
        bridge._cfg.show_speaker_name = False  # 雙向期間使用者自己關掉一般模式名字
        bridge.setQuickAudioMode("system_loopback")
        check("v3.11 雙向期間自己關掉的名字，離開後維持關閉", bridge._cfg.show_speaker_name is False and bridge._cfg.subtitle_show_speaker_name is False)
        bridge._cfg.show_speaker_name = True

        labels = bridge.hotkeyLabels
        check("hotkeyLabels：自訂與停用", labels.get("clickthrough") == K1 and labels.get("abort") == "", labels)
        tray_text = bridge._tray_hk_actions["clickthrough"][0].text()
        check("系統匣顯示目前組合鍵", tray_text.endswith(f"({K1})"), tray_text)
        check("停用的動作系統匣不顯示按鍵", "(" not in bridge._tray_hk_actions["abort"][0].text())

        if keys_free:
            check(f"{K1} 已向 Windows 註冊", not hk.is_available(K1))
            before = bridge._is_click_through
            press(K1)
            check("按下 K1 → 切換滑鼠穿透", pump(app, lambda: bridge._is_click_through != before), bridge._is_click_through)
            press(K1)
            check("再按一次 → 切回", pump(app, lambda: bridge._is_click_through == before))

            new_cfg = AppConfig(**{**cfg_mod.asdict(bridge._cfg)})
            new_cfg.hotkeys = dict(new_cfg.hotkeys, clickthrough=K2, two_way=K1)
            bridge._apply_new_config(new_cfg)
            pump(app, lambda: False, 0.2)
            check("套用新設定：K2 改為穿透、K1 改為雙向對話", bridge.hotkeyLabels.get("clickthrough") == K2 and bridge.hotkeyLabels.get("two_way") == K1)
            before = bridge._is_click_through
            press(K2)
            check("按下 K2 → 切換滑鼠穿透", pump(app, lambda: bridge._is_click_through != before))
            bridge.toggleClickThrough() if bridge._is_click_through != before else None
            mode0 = bridge._cfg.audio_mode
            press(K1)
            check("按下 K1 → 切換為雙向對話並開啟講者標籤",
                  pump(app, lambda: bridge._cfg.audio_mode == "two_way") and bridge._cfg.show_speaker_name and bridge._cfg.subtitle_show_speaker_name)
            press(K1)
            check("再按一次 → 回到原本的音源", pump(app, lambda: bridge._cfg.audio_mode == mode0), bridge._cfg.audio_mode)

            # v3.34：「複製最新一句的譯文」綁上組合鍵 → 真的按下去 → 真的剪貼簿裡是那句譯文（只有譯文）
            from app.pipeline import SubtitleItem

            clip = QApplication.clipboard()
            clip_before = clip.text()
            rec = locked_sim.ClipboardRecorder().__enter__() if SIM else None  # 鎖著時剪貼簿打不開：記下 App 交給剪貼簿的內容
            cp_cfg = AppConfig(**{**cfg_mod.asdict(bridge._cfg)})
            cp_cfg.hotkeys = dict(cp_cfg.hotkeys, clickthrough="", copy_last=K2)
            bridge._apply_new_config(cp_cfg)
            pump(app, lambda: False, 0.2)
            bridge.on_subtitle_update(SubtitleItem(93401, "10:00:00", "zh", "我們下週出貨", "We will ship next week.", True, speaker_name="我"))
            clip.setText("before-334")
            press(K2)
            if rec is not None:
                check("v3.34 按下「複製最新一句的譯文」的組合鍵 → 交給剪貼簿的就是那句譯文（沒有原文、名字、時間）（螢幕鎖著：模擬按鍵與剪貼簿）",
                      pump(app, lambda: rec.last_text == "We will ship next week."), rec.texts)
                rec.__exit__(None, None, None)
            else:
                check("v3.34 按下「複製最新一句的譯文」的組合鍵 → 剪貼簿真的是那句譯文（沒有原文、名字、時間）",
                      pump(app, lambda: clip.text() == "We will ship next week."), clip.text())
                clip.setText(clip_before)
            bridge._apply_new_config(new_cfg)
            pump(app, lambda: False, 0.2)

            # 設定頁開著時快捷鍵暫停（模擬 openSettings 的流程）
            bridge._unregister_hotkeys()
            check("暫停後 K1、K2 已釋放", hk.is_available(K1) and hk.is_available(K2))
            bridge._register_hotkeys()
            check("恢復後重新註冊", not hk.is_available(K1) and not hk.is_available(K2))

        # 設定頁「快捷鍵」分頁
        sd = SettingsDialog(bridge._cfg)
        tabs = sd.findChild(QTabWidget)
        names = [tabs.tabText(i) for i in range(tabs.count())]
        check("設定頁有「快捷鍵」分頁", "快捷鍵" in names, names)
        if "快捷鍵" in names:
            tabs.setCurrentIndex(names.index("快捷鍵"))
            sd.show()
            pump(app, lambda: False, 0.4)
            sd.grab().save(str(ROOT / "tests" / "_artifacts" / "two_way" / "settings_hotkeys.png"))
        check("分頁載入目前設定", sd._hotkey_widget_values()["clickthrough"] == bridge.hotkeyLabels["clickthrough"])
        sd._hk_edits["swap_lang"].setKeySequence(QKeySequence(hk.to_qt(sd._hotkey_widget_values()["clickthrough"])))
        check("重複指定時提示衝突", "同時指定" in sd.lbl_hk_status.text(), sd.lbl_hk_status.text())
        if keys_free:
            check("被占用的組合鍵會提示（此時 K2 由主視窗持有）", "已被其他程式占用" in sd.lbl_hk_status.text(), sd.lbl_hk_status.text())
        sd._hk_edits["swap_lang"].setKeySequence(QKeySequence("Shift+A"))
        check("無效組合鍵提示", "需搭配" in sd.lbl_hk_status.text(), sd.lbl_hk_status.text())
        saved = sd.build_hotkeys_config()
        check("無效組合鍵不儲存（沿用原設定）", saved.get("swap_lang", hk.DEFAULT_HOTKEYS["swap_lang"]) == hk.merged(bridge._cfg.hotkeys)["swap_lang"], saved)
        sd.btn_hk_reset.click()
        check("全部恢復預設後只存與預設不同的項目（空）", sd.build_hotkeys_config() == {}, sd.build_hotkeys_config())
        sd._hk_edits["toggle_running"].setKeySequence(QKeySequence("Ctrl+Alt+P"))
        check("build_updated_config 帶入快捷鍵", sd.build_updated_config().hotkeys == {"toggle_running": "Ctrl+Alt+P"})
        idx = sd.cmb_audio_mode.findData("two_way")
        check("音源選單有雙向對話", idx >= 0)
        sd.close()
        sd.deleteLater()
        pump(app, lambda: False, 0.2)

        # v3.26（#50）：走真的 openSettings()（不是自己照順序模擬）。設定的快捷鍵頁說四組都「已被其他程式占用」，
        # 其實其中兩組是本程式自己正在用的（先建設定視窗、後暫停自己的快捷鍵，檢查時還占著）。
        if keys_free:
            import ctypes

            from PySide6.QtWidgets import QDialog

            from app import i18n

            K3, probe_id = "Ctrl+Alt+Shift+F9", 0xBF10
            u32 = ctypes.windll.user32
            mods3, vk3 = hk.parse(K3)
            # 測試自己扮演「別的程式」：用另一個 id 把 K3 占住（主視窗就註冊不到 K3）
            held = hk.is_available(K3) and bool(u32.RegisterHotKey(None, probe_id, ctypes.c_uint(mods3), ctypes.c_uint(vk3)))
            seen = {}
            orig_exec, orig_notify = SettingsDialog.exec, type(bridge).notify_tray
            type(bridge).notify_tray = lambda self, *a, **k: None  # 測試時不跳右下角通知

            def fake_exec(dlg):
                seen["built"] = dlg.lbl_hk_status.text()
                seen["own_released"] = hk.is_available(K1) and hk.is_available(K2)
                dlg.show()
                pump(app, lambda: False, 0.2)
                seen["shown"] = dlg.lbl_hk_status.text()
                dlg.hide()
                return QDialog.DialogCode.Rejected

            try:
                if held:
                    cfg3 = AppConfig(**{**cfg_mod.asdict(bridge._cfg)})
                    cfg3.hotkeys = dict(cfg3.hotkeys, abort=K3)
                    bridge._apply_new_config(cfg3)
                    check("K3 被別人占住時主視窗註冊不到（前提）", K3 in bridge._hotkey_failures, bridge._hotkey_failures)
                check("開設定前 K1、K2 是本程式自己在用（前提）", not hk.is_available(K1) and not hk.is_available(K2))
                SettingsDialog.exec = fake_exec
                bridge.openSettings()
            finally:
                SettingsDialog.exec, type(bridge).notify_tray = orig_exec, orig_notify
                if held:
                    u32.UnregisterHotKey(None, probe_id)
            pump(app, lambda: False, 0.2)
            for when in ("built", "shown"):
                text = seen.get(when, "（沒開到設定視窗）")
                check(f"#50 自己正在用的組合鍵不會被說成被其他程式占用（{'剛建好' if when == 'built' else '顯示後'}）",
                      f"{K1} 已被其他程式占用" not in text and f"{K2} 已被其他程式占用" not in text, text)
                if held:
                    check(f"真的被別的程式占住的 {K3} 照樣提示（{'剛建好' if when == 'built' else '顯示後'}）", f"{K3} 已被其他程式占用" in text, text)
            check("設定開著時本程式的快捷鍵是暫停的（錄得到目前在用的組合鍵）", seen.get("own_released") is True, seen.get("own_released"))
            check("關掉設定後自己的快捷鍵恢復註冊", not hk.is_available(K1) and not hk.is_available(K2))
            if held:
                bridge._register_hotkeys()
                check("別的程式放掉 K3 之後，重新註冊就拿得到", K3 not in bridge._hotkey_failures and not hk.is_available(K3), bridge._hotkey_failures)
            for line in (f"⚠ {K3} 已被其他程式占用（強制中斷目前辨識與翻譯不會生效，請換一組）",
                         f"⚠ {K1} 同時指定給「切換滑鼠穿透」與「切換雙向對話（對方＋我）」，只有前者會生效"):
                en = i18n.t_en(line)
                check(f"英文介面：{line[:22]}…", not any("\u4e00" <= c <= "\u9fff" for c in en), en)
            src = inspect.getsource(SettingsDialog._refresh_hotkey_status)
            check("狀態文字每次重算都照介面語言（改了某一組之後也不會變回中文）", "i18n.t(" in src)
    finally:
        if bridge is not None:
            bridge.cleanup()
        if engine is not None:
            del engine
        if bridge is not None:
            bridge.deleteLater()
            app.processEvents()
            del bridge
        gc.collect()
        cfg_mod.USER_DATA_DIR, cfg_mod.CONFIG_PATH = orig
        tmp.cleanup()
    check("清理後測試組合鍵全部釋放", hk.is_available(K1) and hk.is_available(K2) if keys_free else True)
    check("0 個 QML 警告", not warnings_seen, warnings_seen[:3])


def main():
    unit_tests()
    config_tests()
    gui_tests()
    print("ALL_HOTKEY_CHECKS_PASSED" if OK else "HOTKEY_CHECKS_FAILED", flush=True)
    return 0 if OK else 1


if __name__ == "__main__":
    sys.exit(main())
