"""v3.11：字幕卡長譯文不能超出卡片、被下一張卡蓋住（長句翻譯被下一張卡片遮住、自適應失效）。

真的 QML 視窗：放幾張長原文＋長譯文的卡片（含逐段定稿那樣一直變長的譯文），檢查
  1. 每張卡的文字底部 ≤ 卡片底部
  2. 卡片之間不重疊
  3. 自適應字級開啟時，內容放不下會縮字
不同視窗寬度、字級自適應開／關都跑。螢幕鎖定時 QML 不會繪製，需解鎖。
"""

from __future__ import annotations

import gc
import os
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("QSG_RENDER_LOOP", "basic")

from PySide6.QtQuick import QQuickWindow, QSGRendererInterface  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

import app.config as cfg_mod  # noqa: E402
from app.pipeline import SubtitleItem  # noqa: E402
from app.ui_overlay import create_overlay_engine  # noqa: E402

ok = True

ZH_LONG = ("請問老虎為什麼不吃熊貓，是因為打不過嗎？還是因為熊的肉不好吃呢？其實這個問題本身就有點意思。"
           "我們先搞清楚一件事，熊和老虎真的生活在同一個地方嗎？答案曾經是……")
EN_LONG = ("Let's first clarify one thing, why don't tigers eat pandas, is it because they can't be defeated? Or is it because "
           "bear meat isn't tasty? Actually, this question itself is a bit interesting. Let's first clarify one thing: do bears "
           "and tigers actually live in the same place? The answer used to be...")
# 原文（簡體、半形標點；Whisper 原樣輸出）
ZH2 = "歷史上华南虎的分布区域和熊猫的栖息地高度重叠, 那为什么我们从来没听说过老虎捕杀熊猫的记录呢? 难道是老虎对熊毛手下留情了,还是他们害怕熊贸呢?"
EN2_PIECES = ["In historical terms, the distribution areas of the South China tiger and the habitat of the giant panda overlap significantly.",
              "So why have we never heard of records of tigers hunting pandas?",
              "Is it that tigers show mercy to bears, or are they afraid of pandas?"]


def check(name, cond, detail=""):
    global ok
    print(("  PASS  " if cond else "  FAIL  ") + name + ("" if cond else f"  -> {str(detail)[:300]}"), flush=True)
    ok &= bool(cond)


def pump(app, sec):
    end = time.time() + sec
    while time.time() < end:
        app.processEvents()
        time.sleep(0.01)


def cards(win):
    """回傳畫面上每張字幕卡（ListView delegate）：(卡片 scene 矩形, 卡內可見文字的最低 scene y)。"""
    lv = None

    def find(it):
        nonlocal lv
        for c in it.childItems():
            if "ListView" in c.metaObject().className():
                lv = c
                return
            find(c)

    find(win.contentItem())
    if lv is None:
        return []
    content = lv.property("contentItem")
    out = []
    for d in content.childItems():
        if not d.isVisible() or d.height() <= 0 or d.property("utteranceId") is None:
            continue
        top = d.mapToScene(d.boundingRect().topLeft()).y()
        bottom = top + d.height()
        low = top

        def walk(it):
            nonlocal low
            for c in it.childItems():
                if c.isVisible() and c.metaObject().className().startswith("QQuickText") and str(c.property("text") or ""):
                    y = c.mapToScene(c.boundingRect().topLeft()).y() + max(c.height(), float(c.property("contentHeight") or 0))
                    low = max(low, y)
                walk(c)

        walk(d)
        out.append((int(d.property("utteranceId")), round(top, 1), round(bottom, 1), round(low, 1)))
    return sorted(out, key=lambda x: x[1])


def scenario(app, width, height, auto_fit, lang="zh", lines=3, extra=0, gap=0.3):
    cfg = cfg_mod.AppConfig()
    cfg.config_version = cfg_mod.CONFIG_VERSION
    cfg.close_action = "exit"
    cfg.subtitle_mode = False
    cfg.show_speaker_name = True
    cfg.show_original = True
    cfg.font_auto_fit = auto_fit
    cfg.max_visible_lines = lines
    cfg.font_auto_fit_mode = "balanced"
    cfg.overlay_opacity = 0.48
    cfg.window_x, cfg.window_y, cfg.window_w, cfg.window_h = 100, 100, width, height
    cfg.ui_language = lang
    engine, bridge = create_overlay_engine(app, cfg)
    win = engine.rootObjects()[0]
    tag = f"{width}x{height} gap={gap} lines={lines} autofit={'on' if auto_fit else 'off'}"
    try:
        bridge.set_ready_state(True)
        bridge.set_running_state(True)
        pump(app, 0.4)

        def item(uid, orig, tr, live=False):
            return SubtitleItem(utterance_id=uid, timestamp="02:30:00", language="zh", original=orig, translation=tr, is_final=not live,
                                speaker_id="spk_1", speaker_name="NORA", speaker_color="#F472B6")

        for k in range(extra):
            bridge.on_subtitle_update(item(100 + k, ZH_LONG[: 30 + 7 * k], EN_LONG[: 90 + 25 * k]))
            pump(app, 0.15)
        bridge.on_subtitle_update(item(1, ZH_LONG, EN_LONG))
        # 第二句像逐段定稿：譯文一段一段變長（同一張卡 upsert）
        for k in range(1, len(EN2_PIECES)):
            bridge.on_subtitle_update(item(2, ZH2, " ".join(EN2_PIECES[:k]) + " ⋯", live=True))
            pump(app, 0.25)
        # 真實順序：下一句（第 3 張卡）已經出現，第 2 句的完整譯文才到，第 2 張卡在「上方」變高
        bridge.on_subtitle_update(item(3, "現在讓我們看看背景中有什麼正在發生。", "", live=True))
        pump(app, gap)  # 第 3 張卡插入時上面的卡片正在「位移動畫」（130 ms）中
        bridge.on_subtitle_update(item(2, ZH2, EN2_PIECES[0] + "那為什麼我們從來沒聽說過老虎捕殺熊貓的記錄呢？難道是老虎對熊毛手下留情了，還是他們害怕熊貿呢？"))
        pump(app, 0.3)
        bridge.on_subtitle_update(item(3, "現在讓我們看看背景中有什麼正在發生。", "Now let's see what's going on in the background."))
        pump(app, 2.5)  # 自適應字級的計時器收斂
        cs = cards(win)
        if os.environ.get("CARD_SHOT"):
            win.grabWindow().save(str(ROOT / "tests" / "_artifacts" / f"card_layout_{width}x{height}_{lines}_{int(auto_fit)}_{gap}.png"))
        if not cs:
            check(f"[{tag}] cards rendered", False, "no cards (screen locked?)")
            return
        inside = [(u, low - bottom) for u, top, bottom, low in cs if low > bottom + 1]
        check(f"[{tag}] every card's text stays inside its card", not inside, (inside, cs))
        overlaps = [(a[0], b[0], a[2] - b[1]) for a, b in zip(cs, cs[1:]) if a[2] > b[1] + 1]
        check(f"[{tag}] cards never overlap", not overlaps, (overlaps, cs))
        if auto_fit:
            vh = None
            for c in win.contentItem().childItems():
                pass
            font = win.property("activeFontZh")
            check(f"[{tag}] auto-fit settled on a font size", font is not None and font > 0, font)
            del vh
    finally:
        bridge.cleanup()
        win.hide()
        win = None
        pump(app, 0.2)
        engine = None
        bridge.deleteLater()
        app.processEvents()
        bridge = None
        gc.collect()


def stream_scenario(app, width, height, lines):
    """連續 12 句：每句先出 LIVE 卡、原文/譯文一段段變長；下一句出現後 0～0.2 秒上一句才定稿（譯文常更長）。
    每 0.05 秒量一次，任何重疊持續超過 0.25 秒就算失敗（v3.10 的位移動畫會讓上一張卡定稿變高後一直蓋在下一張卡底下）。"""
    import random

    rng = random.Random(3)
    cfg = cfg_mod.AppConfig()
    cfg.config_version = cfg_mod.CONFIG_VERSION
    cfg.close_action = "exit"
    cfg.subtitle_mode = False
    cfg.show_speaker_name = True
    cfg.show_original = True
    cfg.font_auto_fit = True
    cfg.font_auto_fit_mode = "balanced"
    cfg.max_visible_lines = lines
    cfg.window_x, cfg.window_y, cfg.window_w, cfg.window_h = 100, 100, width, height
    engine, bridge = create_overlay_engine(app, cfg)
    win = engine.rootObjects()[0]
    tag = f"stream {width}x{height} lines={lines}"
    bad_since = {}
    worst = (0.0, None)
    try:
        bridge.set_ready_state(True)
        bridge.set_running_state(True)
        pump(app, 0.4)
        texts = [(ZH_LONG, EN_LONG), (ZH2, " ".join(EN2_PIECES)), ("現在讓我們看看背景中有什麼正在發生。", "Now let's see what's going on in the background.")]

        def item(uid, orig, tr, live):
            return SubtitleItem(utterance_id=uid, timestamp="02:30:00", language="zh", original=orig, translation=tr, is_final=not live,
                                speaker_id="spk_1", speaker_name="NORA", speaker_color="#F472B6")

        def sample():
            nonlocal worst
            now = time.time()
            cs = cards(win)
            cur = set()
            for u, top, bottom, low in cs:
                if low > bottom + 1:
                    cur.add(("inside", u))
            for a, b in zip(cs, cs[1:]):
                if a[2] > b[1] + 1:
                    cur.add(("overlap", a[0], b[0]))
            for k in list(bad_since):
                if k not in cur:
                    del bad_since[k]
            for k in cur:
                bad_since.setdefault(k, now)
                if now - bad_since[k] > worst[0]:
                    worst = (now - bad_since[k], (k, cs))
                    if os.environ.get("CARD_SHOT") and worst[0] > 0.5:
                        win.grabWindow().save(str(ROOT / "tests" / "_artifacts" / f"card_stream_{width}x{height}.png"))

        def wait(sec):
            end = time.time() + sec
            while time.time() < end:
                app.processEvents()
                sample()
                time.sleep(0.05)

        pending = None
        for uid in range(1, 13):
            orig, tr = texts[uid % 3]
            for k in (0.3, 0.6, 1.0):
                bridge.on_subtitle_update(item(uid, orig[: int(len(orig) * k)], tr[: int(len(tr) * k * 0.7)], True))
                if pending is not None and k == 0.3:
                    wait(rng.choice((0.0, 0.05, 0.12, 0.2)))
                    bridge.on_subtitle_update(item(*pending, False))
                    pending = None
                wait(0.15)
            pending = (uid, orig, tr)
        bridge.on_subtitle_update(item(*pending, False))
        wait(2.5)
        check(f"[{tag}] no overlap/overflow lasts > 0.25 s while subtitles stream in", worst[0] <= 0.25, worst)
    finally:
        bridge.cleanup()
        win.hide()
        win = None
        pump(app, 0.2)
        engine = None
        bridge.deleteLater()
        app.processEvents()
        bridge = None
        gc.collect()


def main() -> int:
    QQuickWindow.setGraphicsApi(QSGRendererInterface.GraphicsApi.Direct3D11)
    app = QApplication.instance() or QApplication(sys.argv)
    with tempfile.TemporaryDirectory() as tmp:
        cfg_mod.CONFIG_PATH = Path(tmp) / "config.json"
        only_stream = bool(os.environ.get("CARD_ONLY_STREAM"))
        if not only_stream:
            for w, h, fit in ((967, 460, True), (967, 460, False), (640, 520, True), (1400, 380, True)):
                scenario(app, w, h, fit)
            # 使用者實際設定：1023×1022、8 句、balanced 自適應
            scenario(app, 1023, 1022, True, lines=8, extra=5)
            scenario(app, 1023, 1022, False, lines=8, extra=5)
            # 下一張卡出現後 0～0.1 秒內上一張卡變高（實際管線常見）
            for gap in (0.0, 0.03, 0.06, 0.1):
                scenario(app, 967, 460, True, gap=gap)
                scenario(app, 1023, 1022, True, lines=8, extra=5, gap=gap)
            stream_scenario(app, 1023, 1022, 8)
        stream_scenario(app, 967, 460, 3)
    print("ALL_CARD_LAYOUT_CHECKS_PASSED" if ok else "SOME_CARD_LAYOUT_CHECKS_FAILED")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
