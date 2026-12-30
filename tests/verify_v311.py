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

from PySide6.QtCore import QMessageLogContext, QObject, QtMsgType, QTimer, qInstallMessageHandler
from PySide6.QtGui import QSurfaceFormat
from PySide6.QtQuick import QQuickItem, QQuickWindow, QSGRendererInterface
from PySide6.QtWidgets import QApplication

import app.config as cfg_mod
from app.config import APP_VERSION, SKIN_PRESETS, AppConfig
from app.pipeline import SubtitleItem
from app.ui_overlay import SettingsDialog, create_overlay_engine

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
    QQuickWindow.setGraphicsApi(QSGRendererInterface.GraphicsApi.Direct3D11)
    fmt = QSurfaceFormat()
    fmt.setAlphaBufferSize(8)
    QSurfaceFormat.setDefaultFormat(fmt)

    app = QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)

    assert tuple(map(int, APP_VERSION.split("."))) >= (3, 1, 1), f"Expected >= 3.1.1, got {APP_VERSION}"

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
            assert cfg.config_version == cfg_mod.CONFIG_VERSION
            assert cfg.subtitle_overlay_opacity == 0.05
            assert cfg.subtitle_font_auto_fit is True
            assert cfg.subtitle_max_visible_lines == 2
            assert cfg.subtitle_show_speaker_name is False
            assert cfg.subtitle_toolbar_visible is True

            cfg.window_x = 120
            cfg.window_y = 200
            cfg.window_w = 1080
            cfg.window_h = 340
            cfg.subtitle_mode = False

            engine, bridge = create_overlay_engine(app, cfg)
            win = engine.rootObjects()[0]
            assert isinstance(win, QQuickWindow)

            bridge.set_ready_state(True)
            bridge.set_running_state(True)
            bridge.set_audio_level(0.65)
            for idx, (orig_t, tr_t, spk, live) in enumerate(
                [
                    ("First sentence on Teams call.", "第一句會議字幕（一般模式可顯示 3 句）。", "Alice", False),
                    ("Second sentence discussing architecture.", "第二句討論系統架構設計。", "Alex Chen", False),
                    ("Third live sentence in Cinema test.", "第三句即時翻譯：進入電影字幕預設 5% 透明＋2 句。", "Grace Lin", True),
                ],
                start=1,
            ):
                bridge.on_subtitle_update(
                    SubtitleItem(
                        utterance_id=idx,
                        original=orig_t,
                        translation=tr_t,
                        language="en",
                        timestamp=f"02:40:0{idx}",
                        is_final=not live,
                        speaker_id=f"spk_{idx}",
                        speaker_name=spk,
                        speaker_color="#4EDEA3" if idx != 3 else "#7BD0FF",
                    )
                )

            shot_dir = Path(__file__).resolve().parents[1] / "tests" / "_artifacts"; shot_dir.mkdir(parents=True, exist_ok=True)
            step_state = {"done": False, "err": None}

            def _check_hud_then_enter_cinema() -> None:
                try:
                    assert not bridge.subtitleMode
                    assert bridge.overlayOpacityPct == 88
                    assert bridge.maxVisibleLines == 3
                    assert bridge.showSpeakerName is True
                    assert bridge.subtitle_model.rowCount() == 3

                    print("STEP 1: HUD baseline (88%, 3 lines, speaker ON) OK; toggling Cinema Mode", flush=True)
                    bridge.toggleSubtitleMode()
                    QTimer.singleShot(180, _check_cinema_defaults_and_drag)
                except BaseException as exc:
                    step_state["err"] = exc
                    app.quit()

            def _check_cinema_defaults_and_drag() -> None:
                try:
                    assert bridge.subtitleMode is True
                    assert bridge.overlayOpacityPct == 5, f"Expected 5%, got {bridge.overlayOpacityPct}"
                    assert bridge.fontAutoFit is True
                    assert bridge.maxVisibleLines == 2, f"Expected 2 lines, got {bridge.maxVisibleLines}"
                    assert bridge.subtitle_model.rowCount() == 2, (
                        f"Expected 2 visible items in Cinema mode, got {bridge.subtitle_model.rowCount()}"
                    )
                    assert bridge.showSpeakerName is False
                    assert bridge.subtitleToolbarVisible is True

                    ctb = bridge.cinemaToolbarPrefs
                    assert ctb["visible"] is True
                    assert ctb["lines"] is True
                    assert ctb["opacity"] is True
                    # v3.6.0 起新安裝工具列精簡為一行：自適／講者名稱改到設定裡勾選
                    assert ctb["font_size"] is True and ctb["swap"] is True
                    assert ctb["autofit"] is False and ctb["speaker_toggle"] is False

                    def _walk(item):
                        res = [item]
                        for ch in item.childItems():
                            res.extend(_walk(ch))
                        return res

                    items = _walk(win.contentItem())
                    sv_it = next((i for i in items if i.objectName() == "subViewport"), None)
                    drag_it = next((i for i in items if i.objectName() == "cinemaBodyDragArea"), None)
                    tb_it = next((i for i in items if i.objectName() == "cinemaToolbarCard"), None)
                    list_it = next((i for i in items if i.metaObject().className().startswith("QQuickListView")), None)
                    print(
                        f"  GEOM: win={win.width()}x{win.height()} tb={tb_it.width()}x{tb_it.height()} "
                        f"sv={sv_it.width()}x{sv_it.height()} drag={drag_it.width()}x{drag_it.height()} "
                        f"en={drag_it.isEnabled()} vis={drag_it.isVisible()} list_int={list_it.property('interactive')}",
                        flush=True,
                    )
                    assert drag_it is not None and drag_it.isEnabled() and drag_it.isVisible() and drag_it.width() > 200 and drag_it.height() > 20
                    assert list_it is not None and list_it.property("interactive") is False
                    assert tb_it is not None and tb_it.isVisible() and tb_it.height() >= 24

                    win.grabWindow().save(str(shot_dir / "v311_cinema_default.png"))
                    print("STEP 2: Cinema defaults (5%, 2 lines, speaker OFF, toolbar ON, full drag) OK", flush=True)

                    # Customize Cinema Mode settings & verify persistence + history buffer restore
                    bridge.setQuickMaxVisibleLines(3)
                    app.processEvents()
                    assert cfg.subtitle_max_visible_lines == 3
                    assert bridge.subtitle_model.rowCount() == 3, "Buffered 3rd sentence should reappear when set to 3 lines!"

                    bridge.setQuickMaxVisibleLines(1)
                    app.processEvents()
                    assert cfg.subtitle_max_visible_lines == 1
                    assert bridge.subtitle_model.rowCount() == 1

                    bridge.setQuickOpacityPct(22)
                    bridge._flush_opacity()
                    assert cfg.subtitle_overlay_opacity == 0.22
                    assert cfg.overlay_opacity == 0.88, "HUD opacity must remain independent!"

                    bridge.toggleFontAutoFit()
                    assert cfg.subtitle_font_auto_fit is False
                    assert cfg.font_auto_fit is True, "HUD autofit must remain independent!"

                    bridge.toggleShowSpeakerName()
                    assert cfg.subtitle_show_speaker_name is True
                    assert cfg.show_speaker_name is True

                    print("STEP 3: Cinema independent tweaks & line buffer OK; toggling back to HUD", flush=True)
                    bridge.toggleSubtitleMode()
                    QTimer.singleShot(160, _check_hud_restore_and_reenter)
                except BaseException as exc:
                    step_state["err"] = exc
                    app.quit()

            def _check_hud_restore_and_reenter() -> None:
                try:
                    assert bridge.subtitleMode is False
                    assert bridge.overlayOpacityPct == 88
                    assert bridge.maxVisibleLines == 3
                    assert bridge.subtitle_model.rowCount() == 3
                    assert bridge.fontAutoFit is True
                    assert bridge.showSpeakerName is True

                    # Re-enter Cinema Mode and verify customized Cinema state WAS remembered
                    bridge.toggleSubtitleMode()
                    QTimer.singleShot(160, _check_memory_and_settings_reset)
                except BaseException as exc:
                    step_state["err"] = exc
                    app.quit()

            def _check_memory_and_settings_reset() -> None:
                try:
                    assert bridge.subtitleMode is True
                    assert bridge.overlayOpacityPct == 22, f"Remembered cinema opacity failed: {bridge.overlayOpacityPct}"
                    assert bridge.maxVisibleLines == 1, f"Remembered cinema lines failed: {bridge.maxVisibleLines}"
                    assert bridge.fontAutoFit is False, "Remembered cinema autofit failed!"
                    assert bridge.showSpeakerName is True, "Remembered cinema speaker toggle failed!"

                    # Test SettingsDialog Cinema section & factory reset
                    sd = SettingsDialog(cfg)
                    assert sd.spn_sub_max_lines.value() == 1
                    assert sd.sld_sub_opacity.value() == 22
                    assert sd.chk_sub_autofit.isChecked() is False
                    assert sd.chk_sub_show_speaker.isChecked() is True
                    assert sd.chk_sub_toolbar_visible.isChecked() is True

                    sd._sub_tb_checks["sub_tb_show_status"].setChecked(True)
                    sd._sub_tb_checks["sub_tb_show_history"].setChecked(True)
                    sd.spn_sub_max_lines.setValue(3)
                    sd.sld_sub_opacity.setValue(35)
                    updated = sd.build_updated_config()
                    assert updated.sub_tb_show_status is True
                    assert updated.sub_tb_show_history is True
                    assert updated.subtitle_max_visible_lines == 3
                    assert updated.subtitle_overlay_opacity == 0.35

                    # Factory defaults restore Cinema defaults while keeping window/subtitle positions
                    cfg.subtitle_x, cfg.subtitle_y, cfg.subtitle_w, cfg.subtitle_h = 333, 444, 777, 128
                    reset_cfg = AppConfig.factory_defaults(preserve_from=cfg)
                    assert reset_cfg.subtitle_overlay_opacity == 0.05
                    assert reset_cfg.subtitle_font_auto_fit is True
                    assert reset_cfg.subtitle_max_visible_lines == 2
                    assert reset_cfg.subtitle_show_speaker_name is False
                    assert reset_cfg.subtitle_toolbar_visible is True
                    assert reset_cfg.sub_tb_show_status is False
                    assert reset_cfg.subtitle_x == 333 and reset_cfg.subtitle_w == 777
                    sd.close()
                    sd.deleteLater()

                    step_state["done"] = True
                    print("STEP 4: Cinema memory, Settings customization, and Factory Defaults reset OK", flush=True)
                except BaseException as exc:
                    step_state["err"] = exc
                finally:
                    app.quit()

            QTimer.singleShot(250, _check_hud_then_enter_cinema)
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
    print("ALL_V311_CINEMA_CHECKS_PASSED", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
