import faulthandler
import gc
import os
import sys
import tempfile
from pathlib import Path

faulthandler.enable()
faulthandler.dump_traceback_later(15, repeat=False)

os.environ.setdefault("QT_QUICK_CONTROLS_STYLE", "Basic")
os.environ.setdefault("QSG_RENDER_LOOP", "basic")
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PySide6.QtCore import QMessageLogContext, QtMsgType, QTimer, qInstallMessageHandler
from PySide6.QtGui import QSurfaceFormat
from PySide6.QtQuick import QQuickItem, QQuickWindow, QSGRendererInterface
from PySide6.QtWidgets import QApplication

import app.config as cfg_mod
from app.config import APP_VERSION, SKIN_PRESETS, AppConfig, get_skin_palette
from app.offline_nmt import OfflineNmtManager
from app.pipeline import SubtitleItem
from app.translator import LiveTranslator
from app.ui_overlay import (
    CloseConfirmDialog,
    DiagnosticsDialog,
    OfflinePacksDialog,
    SettingsDialog,
    SpeakerManagerDialog,
    SpeakerRenameDialog,
    build_dialog_stylesheet,
    create_overlay_engine,
)

warnings_seen: list[str] = []


def _qt_handler(mode, ctx: QMessageLogContext, msg: str) -> None:
    if mode in (QtMsgType.QtWarningMsg, QtMsgType.QtCriticalMsg, QtMsgType.QtFatalMsg):
        if any(
            tok in msg
            for tok in (
                "QML",
                "SubtitleOverlay",
                "ReferenceError",
                "TypeError",
                "Binding loop",
                "Unable to assign",
                "qrc:",
                "file:///",
            )
        ):
            warnings_seen.append(f"[{mode}] {msg}")


qInstallMessageHandler(_qt_handler)


def main() -> int:
    print("STEP 1: Init QApplication (Direct3D11)", flush=True)
    QQuickWindow.setGraphicsApi(QSGRendererInterface.GraphicsApi.Direct3D11)
    fmt = QSurfaceFormat()
    fmt.setAlphaBufferSize(8)
    QSurfaceFormat.setDefaultFormat(fmt)

    app = QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)

    assert tuple(map(int, APP_VERSION.split("."))) >= (3, 1, 1), f"Expected >= 3.1.1, got {APP_VERSION}"
    assert len(SKIN_PRESETS) >= 5, f"Expected >= 5 skins (5 Stitch + v3.61 high contrast), got {len(SKIN_PRESETS)}"

    for sid in SKIN_PRESETS:
        pal = get_skin_palette(sid)
        for key in ("bg_base", "bg_header", "bg_card", "text_primary", "accent", "accent_deep", "accent_text"):
            assert key in pal and pal[key], f"Missing {key} in skin {sid}"
        qss = build_dialog_stylesheet(sid, 13)
        assert pal["bg_base"] in qss and pal["accent"] in qss, f"Stylesheet missing tokens for {sid}"
    print("STEP 2: Skin palette & QSS helper OK", flush=True)

    with tempfile.TemporaryDirectory() as tmp_cfg_dir:
        orig_cfg_path = cfg_mod.CONFIG_PATH
        orig_user_data = cfg_mod.USER_DATA_DIR
        cfg_mod.USER_DATA_DIR = Path(tmp_cfg_dir)
        cfg_mod.CONFIG_PATH = Path(tmp_cfg_dir) / "config.json"
        engine = None
        bridge = None
        win = None
        try:
            cfg = AppConfig()
            cfg.config_version = cfg_mod.CONFIG_VERSION
            cfg.window_x = 120
            cfg.window_y = 200
            cfg.window_w = 1080
            cfg.window_h = 340
            cfg.subtitle_mode = False

            engine, bridge = create_overlay_engine(app, cfg)
            win = engine.rootObjects()[0]
            assert isinstance(win, QQuickWindow)
            print("STEP 3: QML loaded OK", flush=True)

            bridge.set_ready_state(True)
            bridge.set_running_state(True)
            bridge.set_audio_level(0.72)
            bridge.on_subtitle_update(
                SubtitleItem(
                    utterance_id=1,
                    original="Welcome to the Teams Live Translator v3.1 Stitch Studio.",
                    translation="歡迎使用 Teams 即時翻譯字幕 v3.1 Stitch 設計版。",
                    language="en",
                    timestamp="16:20:01",
                    is_final=True,
                    speaker_id="spk_1",
                    speaker_name="Alex Chen",
                    speaker_color="#4EDEA3",
                )
            )
            bridge.on_subtitle_update(
                SubtitleItem(
                    utterance_id=2,
                    original="We can switch skins and enter Cinema Subtitle Mode anytime.",
                    translation="我們可以隨時切換皮膚或縮成電影字幕條。",
                    language="en",
                    timestamp="16:20:05",
                    is_final=False,
                    speaker_id="spk_2",
                    speaker_name="Grace Lin",
                    speaker_color="#7BD0FF",
                )
            )

            shot_dir = Path(__file__).resolve().parents[1] / "tests" / "_artifacts"; shot_dir.mkdir(parents=True, exist_ok=True)
            step_state = {"done": False, "err": None}

            def _step_obsidian() -> None:
                try:
                    assert not bridge.subtitleMode, "Expected normal HUD initially"
                    assert win.width() >= 520 and win.height() >= 220
                    win.grabWindow().save(str(shot_dir / "v310_hud_obsidian.png"))
                    print("STEP 4: Obsidian screenshot OK; switching to Nordic Frost", flush=True)
                    bridge.setQuickThemeSkin("nordic_frost")
                    QTimer.singleShot(120, _step_nordic_and_skins)
                except BaseException as exc:
                    step_state["err"] = exc
                    app.quit()

            def _step_nordic_and_skins() -> None:
                try:
                    win.grabWindow().save(str(shot_dir / "v310_hud_nordic_frost.png"))
                    for sid in SKIN_PRESETS:
                        bridge.setQuickThemeSkin(sid)
                        app.processEvents()
                        assert bridge.themeSkin == sid
                        assert bridge.skinPalette["id"] == sid

                    bridge.setQuickThemeSkin("obsidian_studio")
                    bridge.cycleThemeSkin()
                    assert bridge.themeSkin == "nordic_frost", f"Cycle failed: {bridge.themeSkin}"
                    bridge.setQuickThemeSkin("cinema_noir")
                    print("STEP 5: All 5 skin live switches OK; entering Cinema Mode", flush=True)
                    bridge.toggleSubtitleMode()
                    QTimer.singleShot(160, _step_cinema)
                except BaseException as exc:
                    step_state["err"] = exc
                    app.quit()

            def _step_cinema() -> None:
                try:
                    assert bridge.subtitleMode is True
                    win.grabWindow().save(str(shot_dir / "v310_cinema_mode.png"))
                    # v3.9.0：工具列顯示時最小高度要容得下（換行後的）工具列，不再把它切在視窗外；
                    # 收起工具列（👁）後仍可縮到 340×64
                    card = win.findChild(QQuickItem, "cinemaToolbarCard")
                    assert win.minimumWidth() == 340 and win.minimumHeight() >= max(64, int(card.implicitHeight())), (
                        f"Unexpected cinema minimums with toolbar: {win.minimumWidth()}x{win.minimumHeight()}"
                    )
                    bridge.toggleSubtitleToolbarVisible()
                    app.processEvents()
                    assert win.minimumWidth() == 340 and win.minimumHeight() == 64, (
                        f"Unexpected cinema minimums: {win.minimumWidth()}x{win.minimumHeight()}"
                    )

                    win.resize(340, 64)
                    app.processEvents()
                    assert win.width() == 340 and win.height() == 64, f"Failed shrink to 340x64: {win.width()}x{win.height()}"
                    bridge.scheduleSaveGeometry(win.x(), win.y(), 340, 64)
                    bridge._flush_geometry()
                    assert cfg.subtitle_w == 340 and cfg.subtitle_h == 64, (
                        f"Subtitle bounds not saved: {cfg.subtitle_w}x{cfg.subtitle_h}"
                    )
                    print("STEP 6: Cinema 340x64 shrink + persistence OK; restoring HUD", flush=True)
                    bridge.toggleSubtitleToolbarVisible()
                    app.processEvents()
                    bridge.toggleSubtitleMode()
                    QTimer.singleShot(160, _step_restored_and_dialogs)
                except BaseException as exc:
                    step_state["err"] = exc
                    app.quit()

            def _step_restored_and_dialogs() -> None:
                try:
                    assert bridge.subtitleMode is False
                    assert win.minimumWidth() >= 520 and win.width() == 1080 and win.height() == 340, (
                        f"HUD restore mismatch: {win.width()}x{win.height()} min={win.minimumWidth()}"
                    )
                    print("STEP 7: HUD restore 1080x340 OK; checking Qt dialogs", flush=True)

                    sd = SettingsDialog(cfg)
                    assert hasattr(sd, "cmb_theme_skin") and hasattr(sd, "chk_subtitle_mode")
                    idx = sd.cmb_theme_skin.findData("amber_master")
                    assert idx >= 0
                    sd.cmb_theme_skin.setCurrentIndex(idx)
                    sd.chk_subtitle_mode.setChecked(True)
                    sd_cfg = sd.build_updated_config()
                    assert sd_cfg.config_version == cfg_mod.CONFIG_VERSION
                    assert sd_cfg.theme_skin == "amber_master"
                    assert sd_cfg.subtitle_mode is True
                    sd.close()
                    sd.deleteLater()

                    mgr = OfflineNmtManager()
                    assert len(mgr.list_packs()) >= 1
                    opd = OfflinePacksDialog(mgr, skin_id="amber_master")
                    opd.apply_theme("botanical_sage", 14)
                    opd.close()
                    opd.deleteLater()

                    smd = SpeakerManagerDialog(lambda s, n: None, lambda: None, lambda: None, skin_id="nordic_frost")
                    smd.apply_theme("obsidian_studio", 13)
                    smd.close()
                    smd.deleteLater()

                    srd = SpeakerRenameDialog("Alice", ["Alice", "Bob"], skin_id="cinema_noir")
                    srd.close()
                    srd.deleteLater()

                    dd = DiagnosticsDialog(cfg)
                    dd.close()
                    dd.deleteLater()

                    ccd = CloseConfirmDialog(skin_id="amber_master")
                    ccd.close()
                    ccd.deleteLater()

                    tr = LiveTranslator(cfg)
                    tr.close()

                    step_state["done"] = True
                    print("STEP 8: All dialogs & checks OK", flush=True)
                except BaseException as exc:
                    step_state["err"] = exc
                finally:
                    app.quit()

            QTimer.singleShot(250, _step_obsidian)
            app.exec()

            faulthandler.cancel_dump_traceback_later()
            if step_state["err"] is not None:
                raise step_state["err"]
            assert step_state["done"], "Test event loop exited prematurely"
        finally:
            if bridge is not None:
                bridge.cleanup()
            if win is not None:
                win.hide()
                win = None
            if engine is not None:
                del engine
            if bridge is not None:
                bridge.deleteLater()
                app.processEvents()
                del bridge
            gc.collect()
            cfg_mod.CONFIG_PATH = orig_cfg_path
            cfg_mod.USER_DATA_DIR = orig_user_data

    del app
    gc.collect()
    assert not warnings_seen, "QML warnings detected:\n" + "\n".join(warnings_seen)
    print("ALL_V310_UI_CHECKS_PASSED", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
