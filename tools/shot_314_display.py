"""v3.14 顯示效果截圖（需要解鎖的螢幕）：白字／橘字、原文顏色導讀、講太密時多一行（半透明）。
輸出：tests/_artifacts/shots_314/*.png（gitignored）。用暫存設定，不動使用者的 config.json。
用法：.venv\\Scripts\\python.exe tools\\shot_314_display.py
"""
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

from PySide6.QtQuick import QQuickWindow, QSGRendererInterface  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from app.config import AppConfig  # noqa: E402
from app.pipeline import SubtitleItem  # noqa: E402

OUT = ROOT / "tests" / "_artifacts" / "shots_314"


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    QQuickWindow.setGraphicsApi(QSGRendererInterface.GraphicsApi.Direct3D11)
    app = QApplication(sys.argv)
    from app.ui_overlay import create_overlay_engine

    cfg = AppConfig()
    cfg.close_action = "exit"
    cfg.source_reading_guide = True
    cfg.display_pace_dwell = True
    cfg.display_merge_short = False
    engine, bridge = create_overlay_engine(app, cfg)
    win = engine.rootObjects()[0]
    win.setWidth(1100)
    win.setHeight(520)

    def pump(sec):
        end = time.time() + sec
        while time.time() < end:
            app.processEvents()
            time.sleep(0.01)

    def shot(name):
        pump(0.5)
        path = OUT / f"{name}.png"
        win.grabWindow().save(str(path))
        print("saved", path, flush=True)

    try:
        pump(1.0)
        bridge.on_subtitle_update(SubtitleItem(1, "10:00:00", "en", "Good morning everyone, thank you for joining the meeting today.",
                                               "大家早安，感謝各位今天參加會議。", True, speaker_id="spk_1", speaker_name="Alice", speaker_color="#4FC3F7"))
        pump(0.3)
        live = SubtitleItem(2, "10:00:04", "en", "The new build is ready for testing, and the hardware team fixed the power",
                            "新版本已經可以測試了，", False, speaker_id="spk_2", speaker_name="Bob", speaker_color="#FFB74D",
                            pending="硬體團隊修好了電源")
        bridge.on_subtitle_update(live)
        pump(0.2)
        live2 = SubtitleItem(2, "10:00:04", "en", "The new build is ready for testing, and the hardware team fixed the power issue so we",
                             "新版本已經可以測試了，", False, speaker_id="spk_2", speaker_name="Bob", speaker_color="#FFB74D",
                             pending="硬體團隊修好了電源問題，所以我們")
        bridge.on_subtitle_update(live2)
        shot("1_white_orange_reading_guide")
        for k in range(3, 7):
            bridge.on_subtitle_update(SubtitleItem(k, "10:00:1%d" % k, "en", f"Sentence number {k} arrives quickly.", f"第 {k} 句很快就來了。", True,
                                                   speaker_id="spk_1", speaker_name="Alice", speaker_color="#4FC3F7"))
            pump(0.15)
        shot("2_fast_speech_extra_faded_line")
    finally:
        bridge.cleanup()
        win.hide()
        win = None
        pump(0.2)
        del engine
        bridge.deleteLater()
        app.processEvents()
    return 0


if __name__ == "__main__":
    sys.exit(main())
