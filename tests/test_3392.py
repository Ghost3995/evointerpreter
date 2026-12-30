"""v3.39.2 測試：橘字（預翻譯）在定句前從白字後面消失（#67）。

原因（真管線重現）：
1. 一個子句講完先出現橘字；下一次辨識結果那個子句「逐段定稿」了，但它的白字還在翻譯。這時橘字的原文已經不是尾段開頭，
   _emit_live 判定橘字失效馬上收掉，白字還沒來 → 譯文縮回去。
2. 同一次辨識結果已經為新的尾段排了預翻譯（_preview_src = 新原文），_emit_live 收掉舊橘字時連新的 _preview_src 一起刪掉，
   新的預翻譯翻完被當成過期丟掉 → 橘字一直不回來。辨識改寫尾段的字（Whisper 常常這樣）也一樣。
3. 聰明預翻譯讓路給白字：段落譯文在佇列裡就跳過，等下一次「不一樣的」辨識結果才再試；長句一直有段落在翻，
   翻譯比較慢的引擎（AI 離線翻譯在 CPU、本機 LLM）整句講完都輪不到，講者停頓時辨識結果不變，也不會再試 → 一直到定句。

這裡跑真的 TranslationPipeline（假 ASR、有延遲的假翻譯器、真的兩條翻譯執行緒、即時速度），長句每 0.5 秒多兩個詞，
每次畫面更新都檢查：
A 橘字在定句前不會不見，除非同一次更新白字變長（橘字變成白字）。英文長句、中文長句、翻譯快／慢。
B 翻譯慢的引擎講長句：講話期間就看得到橘字（舊版整句講完才有）。
C 辨識改寫了橘字那個子句的一個字：橘字不消失，新的預翻譯翻完會換上（舊版被丟掉）。
D 橘字永遠不重複白字（U16），定句後整句白字、沒有橘字。
"""
from __future__ import annotations

import os
import re
import sys
import threading
import time
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("TLT_QUIET_NOTIFY", "1")

FAILS: list = []
PASSES = 0


def check(name, cond, detail=""):
    global PASSES
    if cond:
        PASSES += 1
        print(f"[PASS] {name}")
    else:
        FAILS.append(name)
        print(f"[FAIL] {name} {detail}"[:900])


EN = ("So the thing about this design is that it has two sides, the visible one and the hidden one, "
      "and the hidden one does not need a person to start it, it follows a schedule to run, "
      "sometimes it even crashes, and then you have to restart the whole thing from scratch, "
      "which is why we decided to keep both of them running at the same time")
ZH = ("不過這套系統有前台和後台，前後台可以各自更新，後台的部分不需要人操作，依照排程自動執行，"
      "有時候甚至還會當機，當機之後就要整個重新開始，所以我們決定讓兩邊同時在跑，這樣比較保險")


class FakeTranslator:
    """翻得出來就包一層〈〉：畫面上看得出哪段譯文是哪段原文。"""

    def __init__(self, piece_s, preview_s):
        self.piece_s, self.preview_s = piece_s, preview_s

    def translate(self, text, detected_lang="auto", is_interim=False):
        time.sleep(self.preview_s if is_interim else self.piece_s)
        return "〈" + text + "〉"

    def cfg_target_language(self):
        return "en"

    def current_backend_label(self):
        return "fake"


def run(steps, lang, target, piece_s, preview_s, gap=0.5, **cfg_over):
    """steps：每次辨識結果的文字（依序，每 gap 秒一次）；最後一個再送一次（停頓）然後定句。回傳畫面更新紀錄。"""
    from PySide6.QtCore import QCoreApplication

    app = QCoreApplication.instance() or QCoreApplication([])
    from app import pipeline as pl
    from app.config import AppConfig
    from app.vad_asr import SegmentedEvent

    kw = dict(translator_provider="auto_best", progressive_commit=True, translate_interim=False,
              target_language=target, smart_preview=True)
    kw.update(cfg_over)
    cfg = AppConfig(**kw)
    pipe = pl.TranslationPipeline(cfg)
    pipe._translator = FakeTranslator(piece_s, preview_s)
    cur = {"text": ""}
    pipe._asr.transcribe = lambda audio, is_final=False, language=None, voiced_s=-1.0, **k: (cur["text"], lang)
    pipe._resolve_speaker = lambda ev, text, commit=True: ("spk_1", "A", "#fff")
    log = []
    t0 = time.monotonic()
    pipe.subtitle_ready.connect(lambda it: log.append((time.monotonic() - t0, it.translation, it.pending, it.is_final, it.original)))
    pipe._stop_event.clear()
    threads = [threading.Thread(target=pipe._final_translator_worker, daemon=True),
               threading.Thread(target=pipe._interim_translator_worker, daemon=True)]
    for t in threads:
        t.start()

    def pump(sec):
        end = time.monotonic() + sec
        while time.monotonic() < end:
            app.processEvents()
            time.sleep(0.01)

    def say(text, final=False):
        cur["text"] = text
        pipe._handle_event("peer", SegmentedEvent(1, np.zeros(1600, np.float32), final, 0.0, 1.0), False, False)

    spoke_until = 0.0
    said = []
    try:
        for s in steps:
            said.append((time.monotonic() - t0, s))
            say(s)
            pump(gap)
        spoke_until = time.monotonic() - t0 - gap
        say(steps[-1])  # 講者停頓：辨識結果不變
        pump(0.6)
        say(steps[-1], final=True)
        pump(max(1.5, piece_s * 2 + 0.5))
    finally:
        pipe._stop_event.set()
        pipe._interim_event.set()
        for t in threads:
            t.join(timeout=3)
    run.said = said
    return log, spoke_until


def clause_waits(log, said, sentence):
    """每個講完的子句（後面接了逗號／句號）從出現在辨識結果，到它的譯文（白字或橘字）出現在畫面上，等了幾秒。"""
    waits = []
    for c in [x.strip() for x in re.split(r"[,，。.]", sentence)[:-1] if x.strip()]:
        t_said = next((t for t, txt in said if c in txt and re.search(re.escape(c) + r"\s*[,，。.]", txt)), None)
        if t_said is None:
            continue
        t_seen = next((t for t, tr, pend, fin, _o in log if t >= t_said and c in (tr or "") + (pend or "")), None)
        if t_seen is None:
            continue
        waits.append((round(t_seen - t_said, 2), c[:16]))
    return waits


def vanished(log):
    """定句前橘字不見、而且白字沒有變長的那幾次更新。"""
    bad, prev = [], None
    for t, tr, pend, fin, _o in log:
        if fin:
            break
        if prev is not None and prev[2] and not pend and len(tr) <= len(prev[1]):
            bad.append(round(t, 2))
        prev = (t, tr, pend)
    return bad


def repeats_white(log):
    """橘字裡的某一段原文已經在白字裡（U16：橘字不重複白字）。"""
    bad = []
    for t, tr, pend, fin, _o in log:
        for seg in re.findall(r"〈([^〈〉]+)〉", pend or ""):
            head = seg.strip()[:25]  # 夠長才不會把句子裡重複的短語（the hidden one）當成重複
            if head and head in (tr or ""):
                bad.append(round(t, 2))
    return bad


def final_ok(log, words):
    fin = [x for x in log if x[3]]
    return bool(fin) and fin[-1][2] == "" and words in fin[-1][1]


def en_steps():
    w = EN.split()
    return [" ".join(w[:i]) for i in range(3, len(w) + 1, 2)] + [EN]


def zh_steps():
    return [ZH[:i] for i in range(5, len(ZH) + 1, 3)] + [ZH]


def section_a():
    print("A 長句：橘字在定句前不會不見（除非同一次更新變成白字）")
    for name, steps, lang, target, piece, prev in (
        ("英文長句、翻譯快", en_steps(), "en", "zh-TW", 0.6, 0.4),
        ("英文長句、翻譯慢", en_steps(), "en", "zh-TW", 1.5, 1.0),
        ("中文長句、翻譯快", zh_steps(), "zh", "en", 0.6, 0.4),
        ("中文長句、翻譯慢", zh_steps(), "zh", "en", 1.5, 1.0),
    ):
        log, spoke = run(steps, lang, target, piece, prev)
        bad = vanished(log)
        check(f"{name}：橘字沒有在白字還沒接上時消失", not bad, f"消失的時間 {bad}")
        check(f"{name}：橘字不重複白字（U16）", not repeats_white(log), repeats_white(log)[:5])
        check(f"{name}：定句後整句白字、沒有橘字", final_ok(log, "〈"), log[-1][1:4] if log else None)
        waits = clause_waits(log, run.said, EN if lang == "en" else ZH)
        worst = max(waits) if waits else (0, "")
        print(f"    子句講完到看得到譯文：最久 {worst[0]} 秒（{worst[1]}），{len(waits)} 個子句")
        limit = piece * 2 + 0.6  # 舊版：快 1.1／0.4 秒、慢 2.5／2.0 秒；重排預翻譯不能拖慢白字
        check(f"{name}：每個講完的子句 {limit:.1f} 秒內看得到譯文（白字或橘字）", len(waits) >= 5 and worst[0] <= limit, waits)
        orange_t = sum(1 for x in log if x[2] and not x[3])
        print(f"    （畫面更新 {len(log)} 次，其中有橘字 {orange_t} 次）")


def section_c():
    print("C 辨識改寫了橘字那個子句的一個字")
    base = "We need to check the compressor settings before Friday,"
    rew = base.replace("compressor", "compression")
    steps = [
        "We need to check the compressor",
        base,  # 子句講完 → 排預翻譯
        base,  # 等橘字出來
        rew,  # 辨識改寫了橘字那個子句的一個詞（後面還沒有新的字）
        rew,
        rew,
    ]
    log, _ = run(steps, "en", "zh-TW", 0.6, 0.4, gap=0.6)
    bad = vanished(log)
    check("改寫一個詞：橘字不會先消失再出現", not bad, f"消失的時間 {bad}")
    live = [x for x in log if not x[3]]
    newest = [x for x in live if "compression" in (x[2] or "") or "compression" in (x[1] or "")]
    check("改寫後新的預翻譯翻完有換上（沒有被當成過期丟掉）", bool(newest),
          [(round(x[0], 2), x[1][-30:], x[2][-40:]) for x in live[-6:]])


def main():
    section_a()
    section_c()
    print(f"\n{PASSES} passed, {len(FAILS)} failed")
    if FAILS:
        sys.exit(1)
    print("ALL_V3392_PASSED")


if __name__ == "__main__":
    main()
