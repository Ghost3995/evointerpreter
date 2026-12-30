"""v3.18：4 小時以上的長會議不能越開越慢、記憶體不能一直長。

模擬 4.5 小時（每分鐘 20 句、6 位講者、每句前 3 個未定稿）逐句餵給真的 OverlayBridge
（字幕卡片模型、逐字稿視窗、專有名詞建議、會議助理），量：
- 每 500 句的處理時間：最後一段不能比第一段慢太多；
- Python 記憶體（tracemalloc）：前 1000 句之後的增加量要小；
- 內部的表（卡片、計時、已定稿）不能跟著句數一直長。
不需要畫面（不建立 QML 視窗），螢幕鎖定也能跑。
"""
from __future__ import annotations

import gc
import os
import sys
import tempfile
import time
import tracemalloc
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

FAILS: list[str] = []
MINUTES = 270
PER_MIN = 20
N = MINUTES * PER_MIN  # 5400 句
SPEAKERS = ["王小明", "Alice", "陳大華", "Bob", "林美玲", "Carol"]


def check(name: str, ok: bool, detail: str = "") -> None:
    print(("  PASS  " if ok else "  FAIL  ") + name + (f"  -> {detail}" if detail and not ok else (f"  ({detail})" if detail else "")))
    if not ok:
        FAILS.append(name)


def sentence(i: int) -> tuple[str, str]:
    topics = ["budget", "schedule", "remote control", "battery", "design review", "supplier", "test plan", "launch"]
    t = topics[i % len(topics)]
    return (f"We need to talk about the {t} item {i % 97} before the next sprint, okay?",
            f"我們要在下個衝刺前討論{t}第 {i % 97} 項，好嗎？")


def section_logs() -> None:
    print("D. crash_native.log／hang_watchdog.log 大小上限")
    from app import diagnostics as dg

    tmp = Path(tempfile.mkdtemp())
    small = tmp / "small.log"
    small.write_text("a\nb\n", encoding="utf-8")
    check("小檔不動", not dg.trim_log(small) and small.read_text(encoding="utf-8") == "a\nb\n")
    big = tmp / "big.log"
    lines = [f"line {i:06d} 中文 {'x' * 40}" for i in range(20000)]
    big.write_text("\n".join(lines) + "\n", encoding="utf-8")
    before = big.stat().st_size
    ok = dg.trim_log(big, max_bytes=200_000, keep_bytes=50_000)
    text = big.read_text(encoding="utf-8")
    body = text.splitlines()
    check("超過上限會截短", ok and big.stat().st_size < 60_000, f"{before} -> {big.stat().st_size}")
    check("留下最後一行", body[-1] == lines[-1])
    check("從完整的一行開始（不切斷中文）", body[0].startswith("=== (older entries trimmed") and body[1] in lines)
    check("截短後再呼叫不動", not dg.trim_log(big, max_bytes=200_000, keep_bytes=50_000))
    check("檔案不存在不出錯", not dg.trim_log(tmp / "missing.log"))
    import inspect

    src = inspect.getsource(dg.setup_diagnostics) + inspect.getsource(dg.UIHangWatchdog._watch)
    check("啟動與寫入卡頓紀錄前都會檢查大小", src.count("trim_log(") >= 3)


def main() -> None:
    from PySide6.QtWidgets import QApplication

    from app import ui_overlay as uo
    from app.config import AppConfig
    from app.pipeline import SubtitleItem

    app = QApplication.instance() or QApplication([])
    uo.TRANSCRIPTS_DIR = Path(tempfile.mkdtemp())
    bridge = uo.OverlayBridge(AppConfig())
    t0 = 1_700_000_000.0
    clock = [1000.0]  # 假時鐘：每句 3 秒（真的會議裡語速統計只看最近 20 秒；跑太快會把整場都算進去）
    bridge._model._clock = lambda: clock[0]

    def feed(i: int) -> None:
        en, zh = sentence(i)
        spk = SPEAKERS[(i // 3) % len(SPEAKERS)]
        ts = time.strftime("%H:%M:%S", time.localtime(t0 + i * 3))
        clock[0] += 3.0
        for k in (1, 2, 3):
            cut = len(en) * k // 4
            bridge.on_subtitle_update(SubtitleItem(i, ts, "en", en[:cut], "", False, speaker_name=spk, t_start=t0 + i * 3))
        bridge.on_subtitle_update(SubtitleItem(i, ts, "en", en, zh, True, speaker_name=spk, t_start=t0 + i * 3, t_end=t0 + i * 3 + 2.5))
        if i % 50 == 0:
            app.processEvents()

    print(f"A. 模擬 {MINUTES / 60:.1f} 小時（{N} 句定稿、{N * 3} 次未定稿）")
    seg = 500
    times: list[float] = []
    mem_at: dict[int, int] = {}
    # v3.23：計時那一輪不開 tracemalloc（追蹤本身會隨配置數變慢，計時會被它拖慢、誤判成 app 變慢）；
    # 記憶體在後面同一場會議再多開 3000 句時量（前面已經 5400 句，表都已經到上限）
    for i in range(N):
        if i % seg == 0:
            start = time.perf_counter()
        feed(i)
        if i % seg == seg - 1:
            times.append(time.perf_counter() - start)
    tracemalloc.start()
    for i in range(N, N + 3000):
        if i == N + 1:
            gc.collect()
            mem_at[1000] = tracemalloc.get_traced_memory()[0]
        feed(i)
    gc.collect()
    mem_at[N - 1] = tracemalloc.get_traced_memory()[0]
    tracemalloc.stop()
    first, last = times[0], times[-1]
    print(f"     每 {seg} 句：第一段 {first * 1000:.0f} ms、最後一段 {last * 1000:.0f} ms；"
          f"全部 {[round(t * 1000) for t in times]}")
    check("最後 500 句不比第一段慢超過 1.6 倍", last <= first * 1.6 + 0.05, f"{first:.3f}s -> {last:.3f}s")
    grow_mb = (mem_at[N - 1] - mem_at[1000]) / 1e6
    per_sentence = (mem_at[N - 1] - mem_at[1000]) / 2999
    print(f"     5400 句之後再 3000 句 Python 記憶體增加 {grow_mb:.2f} MB（每句 {per_sentence:.0f} bytes）")
    check("1000 句之後每句增加的 Python 記憶體 < 200 bytes（3.17 是 573）", per_sentence < 200, f"{per_sentence:.0f} bytes/句")

    print("B. 內部的表不跟著句數長")
    model = bridge._model
    sizes = {
        "卡片": len(model._items),
        "_last_touch": len(model._last_touch),
        "_final_at": len(model._final_at),
        "_finals_seen": len(model._finals_seen),
        "_groups": len(model._groups),
        "_member_head": len(model._member_head),
        "_fresh": len(model._fresh),
        "_guide": len(model._guide),
    }
    for k, v in sizes.items():
        check(f"字幕模型 {k} 有上限", v <= 450, f"{v}")
    bridge_sets = {"_finalized_ids": len(bridge._finalized_ids), "_recorded_ids": len(bridge._recorded_ids)}
    # v3.25：加詞視窗找「常誤聽為」候選用的最近原文，只留最近 300 句，而且是最新的那些
    check("最近原文（常誤聽為候選用）有上限", len(bridge._recent_originals) == uo.RECENT_ORIGINALS_MAX == 300, f"{len(bridge._recent_originals)}")
    check("最近原文留的是最新的句子", bridge._recent_originals[-1] == sentence(N + 2999)[0] and bridge._recent_originals[0] == sentence(N + 2700)[0])
    for k, v in bridge_sets.items():
        check(f"bridge {k} 有上限", v <= 2000, f"{v}")
    check("會議助理沒開時累積的句子有上限", len(bridge._assistant.pending) <= 80, f"{len(bridge._assistant.pending)}")
    drawer_blocks = bridge._drawer._editor.document().blockCount()
    check("逐字稿視窗保留整場（使用者要能複製全部）", drawer_blocks >= N * 3, f"{drawer_blocks} 行")

    print("C. 最近 id 集合")
    ids = uo.RecentIds(cap=3)
    for k in (1, 2, 3, 2, 4):
        ids.add(k)
    check("超過上限丟最早加入的", 1 not in ids and all(k in ids for k in (2, 3, 4)) and len(ids) == 3)
    big = 1_000_000 + 5  # 雙向模式我說的話 id 很大：不能因為 id 大小就把別人的句子先丟掉
    ids2 = uo.RecentIds(cap=2)
    for k in (big, 7, 8):
        ids2.add(k)
    check("依加入順序、不依 id 大小", big not in ids2 and 7 in ids2 and 8 in ids2)
    ids2.clear()
    check("clear() 清空", len(ids2) == 0)

    section_logs()

    bridge.cleanup() if hasattr(bridge, "cleanup") else None
    bridge = None  # noqa: F841
    app.processEvents()
    print("ALL_LONG_MEETING_PASSED" if not FAILS else f"LONG_MEETING_FAILED ({len(FAILS)})")
    sys.exit(1 if FAILS else 0)


if __name__ == "__main__":
    main()
