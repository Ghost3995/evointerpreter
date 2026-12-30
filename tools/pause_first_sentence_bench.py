"""v3.24 長停頓後第一句會不會漏（停頓太久、特別是字幕 6 秒自動消失後，第一句可能漏聽、沒顯示）。

執行：.\.venv\Scripts\python.exe tools\pause_first_sentence_bench.py [--pause 15] [--device cpu] [--ui]
Windows 中文語音念句子，句子之間放長停頓（全零音框，跟系統沒聲音時收音端補的靜音一樣），照即時速度送進真的管線
（Whisper 照設定的模型；--device cpu 不搶顯示卡），看每一句有沒有定稿字幕。結果寫 tests/_artifacts/pause_first.json。
--ui：同時接上真的字幕視窗（電影模式、字幕 6 秒自動消失），記錄每一句定稿有沒有真的出現在畫面上（U22：自動消失只藏字幕）。
"""
from __future__ import annotations

import argparse
import json
import sys
import tempfile
import time
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))

SR, FRAME = 16000, 512
SENT = ["今天的會議我們先討論新產品的上市時間", "好，我們繼續下一個議題", "對", "這個問題我覺得要請工程部門再確認一次",
        "那就這樣決定了", "大家還有沒有其他問題"]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--pause", type=float, default=15.0)
    ap.add_argument("--device", default="cpu")
    ap.add_argument("--ui", action="store_true")
    args = ap.parse_args()
    import threading

    from PySide6.QtCore import QCoreApplication, Qt

    if args.ui:
        from PySide6.QtWidgets import QApplication

        app = QApplication.instance() or QApplication([])
    else:
        app = QCoreApplication.instance() or QCoreApplication([])
    import lang_speech_bench as lsb

    import app.config as cfg_mod
    from app import pipeline as pl

    cfg = cfg_mod.AppConfig()
    cfg.source_language, cfg.target_language = "zh", "zh-TW"
    cfg.whisper_model, cfg.whisper_device = "large-v3-turbo", args.device
    if args.device == "cpu":
        cfg.whisper_compute_type = "int8"
    cfg.auto_save_transcript = False
    cfg.capture_chat_speaker_names = False
    clips = []
    with tempfile.TemporaryDirectory() as td:
        for s in SENT:
            lsb.SENT["zh"] = [s]
            a = lsb.synth(Path(td), "zh")
            clips.append(a[: len(a) - int(SR * 1.2)])  # synth 句尾帶 1.4 秒停頓
    pipe = pl.TranslationPipeline(cfg)
    pipe._start_audio_capture = lambda: None
    pipe._do_start()
    finals, interims = {}, {}

    def on_item(item):
        (finals if item.is_final else interims)[item.utterance_id] = item.original

    pipe.subtitle_ready.connect(on_item, Qt.ConnectionType.DirectConnection)
    on_screen = {}
    bridge = engine = None
    if args.ui:
        from app.ui_overlay import create_overlay_engine

        ucfg = cfg_mod.AppConfig(subtitle_mode=True, subtitle_auto_clear=True, subtitle_auto_clear_s=6.0)
        engine, bridge = create_overlay_engine(app, ucfg)
        bridge.set_ready_state(True)
        bridge.set_running_state(True)
        pipe.subtitle_ready.connect(bridge.on_subtitle_update, Qt.ConnectionType.QueuedConnection)
        m = bridge._model

        def snap(*_a):
            for r in range(m.rowCount()):
                ix = m.index(r, 0)
                if not m.data(ix, m.HiddenRole):
                    on_screen[m.data(ix, m.UtteranceIdRole)] = m.data(ix, m.OriginalRole)

        for sig in (m.rowsInserted, m.dataChanged):
            sig.connect(snap)

    def wait(sec):
        end = time.monotonic() + sec
        while time.monotonic() < end:
            if args.ui:
                app.processEvents()
            time.sleep(0.01)

    wait(2.0)
    t0 = time.monotonic()
    pos = 0.0
    order = []

    def feed():
        nonlocal pos
        for i, clip in enumerate(clips):
            gap = np.zeros(int(SR * (args.pause if i else 2.0)), np.float32)
            order.append((pos + len(gap) / SR, SENT[i]))
            full = np.concatenate([gap, clip])
            for k in range(0, len(full) - FRAME + 1, FRAME):
                d = t0 + pos + k / SR - time.monotonic()
                if d > 0:
                    time.sleep(d)
                pipe._put_frame((pl.two_way.CH_PEER, full[k:k + FRAME], time.monotonic()))
            pos += len(full) / SR
        tail = np.zeros(SR * 4, np.float32)
        for k in range(0, len(tail) - FRAME + 1, FRAME):
            time.sleep(FRAME / SR)
            pipe._put_frame((pl.two_way.CH_PEER, tail[k:k + FRAME], time.monotonic()))

    th = threading.Thread(target=feed, daemon=True)
    th.start()
    while th.is_alive():
        wait(0.1)
    wait(8)
    pipe.subtitle_ready.disconnect(on_item)
    got = [finals[k] for k in sorted(finals)]
    print(f"pause {args.pause}s: sentences {len(SENT)}, finals {len(got)}")
    for k in sorted(set(finals) | set(interims)):
        print(f"  utt {k}: final={finals.get(k)!r} last interim={interims.get(k)!r}"
              + (f" on_screen={on_screen.get(k)!r}" if args.ui else ""))
    if args.ui:
        shown = sum(1 for k in finals if k in on_screen)
        print(f"UI (cinema, auto-clear 6 s): finals shown on screen {shown}/{len(finals)}")
        bridge.cleanup()
    pipe.shutdown()
    out = {"pause_s": args.pause, "sent": SENT, "finals": got, "interims": interims,
           "on_screen": {str(k): v for k, v in on_screen.items()}}
    (ROOT / "tests/_artifacts/pause_first.json").write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
