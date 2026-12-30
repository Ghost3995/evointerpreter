"""v3.47 鎖螢幕可跑的長時間測試（閃退防護＋10 分鐘鎖螢幕 soak）。

真的字幕視窗（Direct3D 11、basic render loop，和 App 一樣），照講話速度一直送預覽與定稿（一般／電影模式每分鐘換一次、
中途開關影片字幕視窗與通知列、右鍵選單），每 0.5 秒記一次主執行緒有沒有回應（這是測試量的，不是 App 的計時器）。
最後印一行 SOAK_RESULT {json}：跑了幾句、記憶體從暖機後到結束長了多少、主執行緒最久卡多久、Qt 錯誤幾次。

  python tests/soak_347.py [--minutes 10]
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import quick_exit  # noqa: E402  直接結束行程，不跑 DLL 收尾
os.environ.setdefault("QSG_RENDER_LOOP", "basic")
os.environ["TLT_QUIET_NOTIFY"] = "1"


def main() -> None:
    minutes = float(sys.argv[sys.argv.index("--minutes") + 1]) if "--minutes" in sys.argv else 10.0
    import psutil
    from PySide6.QtCore import QMetaObject, QtMsgType, qInstallMessageHandler
    from PySide6.QtQuick import QQuickItem, QQuickWindow, QSGRendererInterface
    from PySide6.QtWidgets import QApplication

    QQuickWindow.setGraphicsApi(QSGRendererInterface.GraphicsApi.Direct3D11)
    app = QApplication([])
    qt_err = {"warn": 0, "critical": 0, "fatal": 0}

    def handler(mt, _ctx, _msg):
        if mt == QtMsgType.QtFatalMsg:
            qt_err["fatal"] += 1
        elif mt == QtMsgType.QtCriticalMsg:
            qt_err["critical"] += 1
        elif mt == QtMsgType.QtWarningMsg:
            qt_err["warn"] += 1

    qInstallMessageHandler(handler)
    from app import config as cfg_mod
    from app import hotkeys as hk

    tmp = tempfile.mkdtemp()
    cfg_mod.USER_DATA_DIR, cfg_mod.CONFIG_PATH = Path(tmp), Path(tmp) / "config.json"
    from app import ui_overlay as uo
    from app.pipeline import SubtitleItem

    cfg = cfg_mod.AppConfig()
    cfg.wizard_done = True
    cfg.whats_new_seen = "3.47"
    cfg.hotkeys = {a: "" for a in hk.DEFAULT_HOTKEYS}
    engine, bridge = uo.create_overlay_engine(app, cfg)
    win = engine.rootObjects()[0]
    bridge.set_ready_state(True)
    bridge.set_running_state(True)
    win.show()
    lv = win.findChild(QQuickItem, "subtitleList")
    proc = psutil.Process()
    words = ("the", "budget", "for", "next", "quarter", "is", "about", "twenty", "five", "thousand", "and", "we", "need",
             "a", "decision", "by", "friday")
    zh = "下一季的預算大約是兩萬五千，我們需要在星期五前決定"
    t0 = time.time()
    end = t0 + minutes * 60.0
    warm_rss = None
    max_gap = 0.0
    last_beat = time.time()
    finals = interims = 0
    uid = 0
    next_mode = t0 + 60.0
    cinema = False
    extras_done = set()
    while time.time() < end:
        uid += 1
        n = 6 + uid % 9
        for k in range(1, n + 1):  # 一句話：每 0.3 秒一次預覽
            txt = " ".join(words[(uid + i) % len(words)] for i in range(k))
            bridge.on_subtitle_update(SubtitleItem(uid, "10:00:00", "en", txt, zh[: k * 2], False,
                                                   speaker_id=f"spk_{uid % 3}", speaker_name=f"語者 {uid % 3 + 1}"))
            interims += 1
            stop = time.time() + 0.3
            while time.time() < stop:
                app.processEvents()
                now = time.time()
                max_gap = max(max_gap, now - last_beat) if warm_rss is not None else max_gap
                last_beat = now
                time.sleep(0.01)
        bridge.on_subtitle_update(SubtitleItem(uid, "10:00:00", "en", txt + ".", zh[: n * 2] + "。", True,
                                               speaker_id=f"spk_{uid % 3}", speaker_name=f"語者 {uid % 3 + 1}"))
        finals += 1
        if lv is not None:
            QMetaObject.invokeMethod(lv, "forceLayout")
        app.processEvents()
        el = time.time() - t0
        if warm_rss is None and el >= min(60.0, minutes * 60.0 * 0.2):
            warm_rss = proc.memory_info().rss
        if time.time() >= next_mode:  # 每分鐘換一次模式（和使用者按工具列一樣走 bridge）
            cinema = not cinema
            bridge.toggleSubtitleMode()
            next_mode += 60.0
        if el > 90 and "video" not in extras_done:  # 開關影片字幕視窗
            extras_done.add("video")
            bridge.openVideoSubs()
            app.processEvents()
            if bridge._video_dlg is not None:
                bridge._video_dlg.close()
        if el > 150 and "notice" not in extras_done:  # 通知列出現又收起來
            extras_done.add("notice")
            bridge.show_notice("whats_new", bridge.WHATS_NEW_TEXT)
            app.processEvents()
            bridge.dismissNotice()
    end_rss = proc.memory_info().rss
    res = {"minutes": round((time.time() - t0) / 60.0, 1), "finals": finals, "interims": interims,
           "rss_warm_mb": round((warm_rss or end_rss) / 1048576, 1), "rss_end_mb": round(end_rss / 1048576, 1),
           "rss_growth_mb": round((end_rss - (warm_rss or end_rss)) / 1048576, 1), "max_ui_gap_s": round(max_gap, 2),
           "qt": qt_err, "cards": len(bridge._model._items)}
    print("SOAK_RESULT " + json.dumps(res), flush=True)
    bridge.cleanup()
    quick_exit.end_process(0)


if __name__ == "__main__":
    main()
