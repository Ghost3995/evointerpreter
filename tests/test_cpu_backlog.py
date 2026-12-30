"""v3.14 沒有顯卡的電腦：辨識比即時慢時不能越積越多（不需要模型）。

tools\\cpu_latency_bench.py（隱藏 CUDA、限 4 核 8 緒）：small 模型每次辨識 1.5～2 秒（Whisper 固定補到 30 秒，短句也一樣慢），
比原文更新週期 1.2 秒還久；舊版每次「即時辨識中」都照做，音訊佇列越積越多，譯文 10～16 秒才出現，佇列滿了還丟掉約一半的聲音。
v3.14：落後即時超過 INTERIM_MAX_LAG_S 時跳過那次即時辨識（定稿照做）。
這裡用真的 ASR 執行緒＋假切句器（每 1.2 秒一次即時辨識、最後一個定稿）＋假 ASR（每次 1.6 秒），即時餵 12 秒音框。

執行：.\\.venv\\Scripts\\python.exe tests\\test_cpu_backlog.py
"""
import sys
import threading
import time
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.config import AppConfig  # noqa: E402

OK = True
FRAME_S = 512 / 16000
FEED_S = 12.0
ASR_COST_S = 1.6


def check(name, cond, detail=""):
    global OK
    OK &= bool(cond)
    print(f"  {'PASS' if cond else 'FAIL'}  {name}{('  -> ' + str(detail)[:300]) if detail and not cond else ''}", flush=True)


def main():
    from PySide6.QtCore import QCoreApplication

    QCoreApplication.instance() or QCoreApplication([])
    from app import pipeline as pl
    from app.vad_asr import SegmentedEvent

    cfg = AppConfig(translator_provider="offline_nmt", progressive_commit=True, translate_interim=False)
    pipe = pl.TranslationPipeline(cfg)
    total = int(FEED_S / FRAME_S)
    final_at = total - 1
    seen = {"n": 0, "final_lag": None, "interims": 0}
    fed_ts = {}

    class FakeSegmenter:
        last_frame_speech = True

        def push_frame(self, frame, ts=None):
            k = seen["n"]
            seen["n"] += 1
            if k == final_at:
                return [SegmentedEvent(1, np.zeros(16000, np.float32), True, 0.0, FEED_S)]
            if k and k % 38 == 0:
                return [SegmentedEvent(1, np.zeros(16000, np.float32), False, 0.0, k * FRAME_S)]
            return []

    def fake_transcribe(audio, is_final=False, language=None, voiced_s=-1.0):
        if is_final:
            seen["final_lag"] = time.monotonic() - fed_ts[final_at]
        else:
            seen["interims"] += 1
        time.sleep(ASR_COST_S)
        return ("", "en")

    pipe._segmenter = FakeSegmenter()
    pipe._asr.transcribe = fake_transcribe
    pipe._asr.needs_model_load = lambda: False
    pipe._stop_event.clear()
    th = threading.Thread(target=pipe._asr_worker, daemon=True)
    th.start()
    t0 = time.monotonic()
    for k in range(total):
        target = t0 + k * FRAME_S
        delay = target - time.monotonic()
        if delay > 0:
            time.sleep(delay)
        fed_ts[k] = time.monotonic()
        pipe._audio_queue.put((pl.two_way.CH_PEER, np.zeros(512, np.float32), fed_ts[k]))
    end = time.monotonic() + 15
    while seen["final_lag"] is None and time.monotonic() < end:
        time.sleep(0.05)
    pipe._stop_event.set()
    th.join(timeout=3)

    lag = seen["final_lag"]
    print(f"  INFO  即時辨識 {seen['interims']} 次、跳過 {getattr(pipe, 'interim_skipped', '–')} 次；定稿在講完後 {lag if lag is None else round(lag, 2)} 秒開始辨識")
    check("每次辨識 1.6 秒、更新週期 1.2 秒時，定稿在講完後 1.5 秒內開始辨識（不被積壓的即時辨識拖住）", lag is not None and lag <= 1.5 + 0.2, lag)
    check("所有音框都有送進切句器（沒有丟聲音）", seen["n"] == total, (seen["n"], total))
    check("辨識跟得上時仍有做即時辨識（不是全部跳過）", seen["interims"] >= 3, seen["interims"])
    print("ALL_CPU_BACKLOG_PASSED" if OK else "CPU_BACKLOG_FAILED")
    return 0 if OK else 1


if __name__ == "__main__":
    sys.exit(main())
