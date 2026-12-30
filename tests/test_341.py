"""v3.41 回歸測試：字幕提速第二輪（翻譯品質第一，U34）。

A 量測：每句記下最後有聲音的時間（定稿＝之後又靜音 vad_silence_ms 才送出），量「講完到譯文」從這裡算；依句長分組
B 短句也有橘字：句尾停頓 0.3 秒的預先辨識（跟定稿同一份音訊、同一套整句過濾）先翻好就當橘字顯示；
  又接著講就不顯示、定稿一定換成白字；關掉（PREFINAL_PREVIEW=False）＝3.40：短句要等定稿才有譯文
C 定稿時把同一句還在排隊、還沒開始翻的段落併進定稿一起翻；正在翻的那段不動；別句的段落不動

假的辨識與翻譯引擎、真的切句與管線、真的時間。執行：.\\.venv\\Scripts\\python.exe tests\\test_341.py
"""
from __future__ import annotations

import os
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
os.environ.setdefault("TLT_QUIET_NOTIFY", "1")

import numpy as np  # noqa: E402

OK = True


def check(name, cond, detail=""):
    global OK
    if cond:
        print(f"  PASS  {name}")
    else:
        OK = False
        print(f"  FAIL  {name}  -> {str(detail)[:700]}")
    return bool(cond)


def wait_for(fn, s):
    end = time.monotonic() + s
    while time.monotonic() < end:
        if fn():
            return True
        time.sleep(0.01)
    return fn()


def section_a_measure():
    print("[A] 量測：最後有聲音的時間、句長分組")
    from app.config import AppConfig
    from app.vad_asr import UtteranceSegmenter

    class FakeVad:
        def __init__(self, probs):
            self.probs = list(probs)

        def prob(self, _frame):
            return self.probs.pop(0) if self.probs else 0.0

    cfg = AppConfig(enable_speaker_diarization=False, speaker_change_split=False, asr_provider="local_whisper")
    seg = UtteranceSegmenter(cfg)
    pat = [0.9] * 40 + [0.0] * 30
    seg._vad = FakeVad(pat)
    rng = np.random.default_rng(3)
    fins = []
    for i in range(len(pat)):
        for e in seg.push_frame(rng.standard_normal(512).astype(np.float32) * 0.1, ts=1000.0 + i * 0.032):
            if e.is_final and not getattr(e, "speculative", False):
                fins.append(e)
    ve = getattr(fins[0], "t_voice_end", None) if fins else None
    check("定稿帶著最後有聲音的時間（第 40 個音框，之後才靜音）",
          len(fins) == 1 and ve is not None and abs(ve - (1000.0 + 39 * 0.032)) < 0.033, (len(fins), ve))
    check("最後有聲音的時間比定稿送出早一個停頓長度（0.75 秒左右）",
          fins and ve is not None and 0.7 <= fins[0].t_end - ve <= 0.8, fins and ve and fins[0].t_end - ve)

    sys.path.insert(0, str(ROOT / "tools"))
    import app_cpu_bench as bench

    lg = getattr(bench, "length_group", None)
    check("句長分組：短（<4 英文詞／<6 中文字）、中、長",
          lg is not None and [lg(t) for t in ("Yes, sure.", "OK so we", "We looked at the numbers today", "好的沒問題",
                                              "我們今天先看第一季的數字", " ".join(["word"] * 13))]
          == ["short", "short", "mid", "short", "mid", "long"],
          lg and [lg(t) for t in ("Yes, sure.", "OK so we", "We looked at the numbers today", "好的沒問題", "我們今天先看第一季的數字")])
    vg = getattr(bench, "voice_groups", None)
    g = vg([("short", 1.0, 0.9, 0.8), ("long", 2.0, 1.5, 0.0), ("short", 3.0, 2.0, 1.0)]) if vg else {}
    check("分組統計：每組句數、中位數", g and g["short"]["n"] == 2 and g["long"]["n"] == 1 and g["all"]["n"] == 3
          and g["mid"]["n"] == 0, g)


def _build(pl, t332, preview_s=0.1, final_s=0.1, start_final=True):
    from PySide6.QtCore import Qt

    from app.config import AppConfig

    cfg = AppConfig(translator_provider="auto_best", progressive_commit=True, translate_interim=False, target_language="zh-TW",
                    source_language="en", asr_provider="local_whisper")
    cfg.glossary = {}
    pipe = pl.TranslationPipeline(cfg)
    mgr = t332.WaitingMgr(preview_s, final_s)
    tr = t332.LiveTranslator(cfg, offline_mgr=mgr)
    tr._resolve_endpoint = lambda c: ("offline", "", "", "offline")
    pipe._translator = tr
    script = {"text": ""}
    pipe._asr.transcribe = lambda audio, is_final=False, language=None, voiced_s=-1.0, **k: (script["text"], "en")
    pipe._resolve_speaker = lambda ev, text, commit=True: ("spk_1", "A", "#fff")
    pipe._channel_speaker = lambda ch: ("spk_1", "A", "#fff")
    pipe._append_transcript_file = lambda item: None
    got: list = []
    pipe.subtitle_ready.connect(lambda it: got.append((time.monotonic(), it)), Qt.ConnectionType.DirectConnection)
    pipe._stop_event.clear()
    threads = [threading.Thread(target=pipe._interim_translator_worker, daemon=True)]
    final_t = threading.Thread(target=pipe._final_translator_worker, daemon=True)
    threads.append(final_t)
    threads[0].start()
    if start_final:
        final_t.start()

    from app.vad_asr import SegmentedEvent

    def say(text, final=False, n=16000, spec=False, utt=1, tail=0, voice_end=0.0):
        script["text"] = text
        ev = SegmentedEvent(utt, np.zeros(n, np.float32), final or spec, 0.0, 1.0, speculative=spec, tail_silence=tail)
        if voice_end:
            ev.t_voice_end = voice_end
        pipe._handle_event("peer", ev, False, False)

    def close():
        pipe._stop_event.set()
        pipe._interim_event.set()
        for t in threads:
            if t.is_alive():
                t.join(timeout=2)

    return pipe, mgr, got, say, close, final_t


def section_b_short_preview(pl, t332):
    print("[B] 短句也有橘字：停頓 0.3 秒的預先辨識先翻好就顯示（同一份音訊、同一套整句過濾）")
    saved = (pl.PREFINAL_ASR, getattr(pl, "PREFINAL_PREVIEW", None))
    try:
        pl.PREFINAL_ASR = True
        pl.PREFINAL_PREVIEW = True
        pipe, mgr, got, say, close, _ = _build(pl, t332, preview_s=0.1, final_s=0.1)
        try:
            say("Yes")
            time.sleep(0.05)
            say("Yes, sure.", n=20000, spec=True)
            ok = wait_for(lambda: any(not it.is_final and it.pending for _t, it in got), 1.0)
            pend = [it for _t, it in got if not it.is_final and it.pending]
            check("短句：停頓 0.3 秒後就有橘字（還沒定稿），原文同時換成預先辨識那份（譯文對得上原文）",
                  ok and pend[0].pending == "〔Yes, sure.〕" and pend[0].original == "Yes, sure.",
                  [(it.original, it.pending, it.is_final) for _t, it in got])
            check("計數：先當橘字 1 次", getattr(pipe, "prefinal_shown", None) == 1, getattr(pipe, "prefinal_shown", None))
            calls0 = len(mgr.recs)
            say("Yes, sure.", final=True, n=20000, voice_end=123.5)
            ok = wait_for(lambda: any(it.is_final for _t, it in got), 1.0)
            fin = [it for _t, it in got if it.is_final]
            check("定稿：白字是同一份譯文，翻譯不再跑一次", ok and fin[0].translation == "〔Yes, sure.〕" and len(mgr.recs) == calls0,
                  (fin and fin[0].translation, len(mgr.recs) - calls0))
            time.sleep(0.2)
            last = got[-1][1]
            check("定稿之後沒有暫時字幕卡再蓋回去（U32：橘字一定被換掉）", last.is_final, [(it.is_final, it.pending) for _t, it in got[-3:]])
            check("記下這句最後有聲音的時間（量測用）", getattr(pipe, "voice_end_ts", {}).get(1) == 123.5, getattr(pipe, "voice_end_ts", None))
        finally:
            close()

        # 預先辨識之後又講話：那份譯文翻完也不顯示（那段原文已經不是句尾了）
        pipe, mgr, got, say, close, _ = _build(pl, t332, preview_s=0.4, final_s=0.1)
        try:
            say("We should")
            time.sleep(0.05)
            say("We should.", n=20000, spec=True)
            wait_for(lambda: any(r["interim"] for r in mgr.recs), 1.0)
            say("We should check", n=30000, tail=2)
            wait_for(lambda: all(r["t1"] for r in mgr.recs), 1.5)
            time.sleep(0.1)
            check("又講話了：預先辨識的譯文不當橘字（U34）", not any(it.pending == "〔We should.〕" for _t, it in got),
                  [(it.original, it.pending) for _t, it in got])
        finally:
            close()

        # 預先辨識的譯文比定稿晚回來：不能再出現在畫面上
        pipe, mgr, got, say, close, _ = _build(pl, t332, preview_s=0.5, final_s=0.05)
        try:
            say("Fine")
            time.sleep(0.05)
            say("Fine, thanks.", n=20000, spec=True)
            wait_for(lambda: any(r["interim"] for r in mgr.recs), 1.0)
            say("Fine, thanks a lot.", final=True, n=26000)
            wait_for(lambda: any(it.is_final for _t, it in got), 1.5)
            wait_for(lambda: all(r["t1"] for r in mgr.recs), 1.5)
            time.sleep(0.15)
            fin_i = next((i for i, (_t, it) in enumerate(got) if it.is_final), None)
            check("定稿之後回來的預先譯文不顯示", fin_i is not None and all(it.is_final for _t, it in got[fin_i:])
                  and got[fin_i][1].translation == "〔Fine, thanks a lot.〕", [(it.is_final, it.pending, it.translation) for _t, it in got])
        finally:
            close()

        # 對照：關掉＝3.40（短句沒有橘字，等定稿）
        pl.PREFINAL_PREVIEW = False
        pipe, mgr, got, say, close, _ = _build(pl, t332, preview_s=0.1, final_s=0.1)
        try:
            say("Yes")
            time.sleep(0.05)
            say("Yes, sure.", n=20000, spec=True)
            time.sleep(0.4)
            check("對照（3.40）：短句定稿前沒有橘字", not any(it.pending for _t, it in got), [(it.original, it.pending) for _t, it in got])
        finally:
            close()
    finally:
        pl.PREFINAL_ASR, pl.PREFINAL_PREVIEW = saved[0], (saved[1] if saved[1] is not None else True)


S1 = "We looked at the numbers for the first quarter, and they were good."
S2 = "Then we checked the second quarter, which was a lot worse."
S3 = "So now we plan the third quarter."


def section_c_merge(pl, t332):
    print("[C] 定稿時把還在排隊的段落併進來一起翻；正在翻的那段不動")
    saved = getattr(pl, "MERGE_QUEUED_PIECES", None)
    results = {}
    try:
        for merge in (True, False):
            pl.MERGE_QUEUED_PIECES = merge
            pipe, mgr, got, say, close, _ = _build(pl, t332, preview_s=0.05, final_s=0.5)
            pipe._cfg.smart_preview = False  # 只看定稿那條佇列
            try:
                say(S1 + " Then")
                say(S1 + " Then we checked")  # 第一段（S1）定稿 → 開始翻（0.5 秒）
                wait_for(lambda m=mgr: any(not r["interim"] for r in m.recs), 1.0)
                say(S1 + " " + S2 + " So")
                say(S1 + " " + S2 + " So now")  # 第二段（S2）排隊，第一段還在翻
                time.sleep(0.05)
                say(S1 + " " + S2 + " " + S3, final=True, n=48000)
                ok = wait_for(lambda g=got: any(it.is_final for _t, it in g), 3.0)
                fin = [it for _t, it in got if it.is_final]
                finals = [r["text"] for r in mgr.recs if not r["interim"]]
                results[merge] = (ok, fin and fin[0].translation, finals, getattr(pipe, "pieces_merged", None))
            finally:
                close()
    finally:
        pl.MERGE_QUEUED_PIECES = saved if saved is not None else True
    ok, tr, finals, merged = results[True]
    check("正在翻的第一段照常翻完（不動它）", finals[:1] == [S1], finals)
    check("排隊的第二段跟句尾併成一次翻（少翻一次）", finals[1:] == [S2 + " " + S3] and merged == 1, (finals, merged))
    check("定稿譯文完整：第一段＋併起來那段", ok and tr == f"〔{S1}〕〔{S2} {S3}〕", tr)
    ok0, tr0, finals0, _ = results[False]
    check("對照（3.40）：三段各翻一次", finals0 == [S1, S2, S3] and tr0 == f"〔{S1}〕〔{S2}〕〔{S3}〕", (finals0, tr0))


def section_d_merge_other_utt(pl, t332):
    print("[D] 別句的段落不動")
    from app.pipeline import _TransJob

    saved = getattr(pl, "MERGE_QUEUED_PIECES", None)
    pl.MERGE_QUEUED_PIECES = True
    pipe, mgr, got, say, close, final_t = _build(pl, t332, preview_s=0.05, final_s=0.05, start_final=False)
    try:
        other = _TransJob(7, 0.0, "en", "Other sentence piece.", "spk_1", "A", "#fff", 0.0, 1.0, "Other sentence piece.", "piece")
        pipe._final_trans_queue.put(other)
        mine = _TransJob(1, 0.0, "en", S1, "spk_1", "A", "#fff", 0.0, 1.0, S1, "piece")
        pipe._final_trans_queue.put(mine)
        pipe._progressive.on_interim(1, S1 + " Then")
        pipe._progressive.on_interim(1, S1 + " Then we")
        say(S1 + " " + S2, final=True, n=40000)
        q = list(pipe._final_trans_queue.queue)
        check("別句（7）的段落還在佇列裡、順序不變；這句只剩一個定稿工作",
              [(j.utt_id, j.kind) for j in q] == [(7, "piece"), (1, "final")] and q[1].text == S1 + " " + S2,
              [(j.utt_id, j.kind, j.text) for j in q])
    finally:
        close()
        pl.MERGE_QUEUED_PIECES = saved if saved is not None else True


def main() -> int:
    section_a_measure()
    import test_332 as t332
    from app import pipeline as pl

    check("預設：句尾預先辨識開、短句橘字開、排隊段落併進定稿開（v3.41 量過：真素材變快、U34 沒有退步）",
          (pl.PREFINAL_ASR, getattr(pl, "PREFINAL_PREVIEW", None), getattr(pl, "MERGE_QUEUED_PIECES", None)) == (True, True, True),
          (pl.PREFINAL_ASR, getattr(pl, "PREFINAL_PREVIEW", None), getattr(pl, "MERGE_QUEUED_PIECES", None)))
    tr_mod = t332.tr_mod
    real_shared = tr_mod.learning.shared
    tr_mod.learning.shared = lambda: t332.FakeMem()
    pl_shared = pl.learning.shared
    pl.learning.shared = lambda: t332.FakeMem()
    try:
        section_b_short_preview(pl, t332)
        section_c_merge(pl, t332)
        section_d_merge_other_utt(pl, t332)
    finally:
        tr_mod.learning.shared = real_shared
        pl.learning.shared = pl_shared
    print("ALL_341_PASSED" if OK else "SOME_341_FAILED")
    return 0 if OK else 1


if __name__ == "__main__":
    raise SystemExit(main())
