"""v4.0（#107）預覽出現過的字，定稿不能無故消失。

現象（真實 Teams 會議）：導讀時看得到的字句，定稿出來卻不見了。
根因：「換人立即切句」只拿尾端 0.8 秒跟開頭 1.1 秒比聲紋，同一個人也常常不像（中文、靈敏度「高」最明顯），
句子被切成 2 秒左右的碎片；切點之後的字從這張卡拿掉、到下一張重新辨識，碎片太短常聽錯或整張被收掉。
修法：先當疑似，切點之後再聽約 1.6 秒，拿前後整段比過才切；定稿是空的、但預覽連續兩次都聽到同一句話時，用預覽收尾。

實測（真人中文 AISHELL6 一般音量、9 位講者，跟選門檻用的句子不同；一段只有一個人）：
  高：每分鐘誤切 18.5 → 0.6 次；中：5.1 → 0.3 次。兩人輪流講（高），81 次換人 0.6 秒內有切開 68 → 75 次。
  英文搶話多的會議（AMI IS1009a，高）：90 次換人有切開 73 → 51 次，兩個人落在同一張卡 10/192 → 27/120（少切的代價）。

執行：.\\.venv\\Scripts\\python.exe tests\\test_split_verify.py
"""
import collections
import glob
import re
import sys
import time
import wave
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

SR, N = 16000, 512
FAILS = []


def check(name, cond, detail=""):
    if not cond:
        FAILS.append(name)
    print(f"  {'PASS' if cond else 'FAIL'}  {name}{('  -> ' + str(detail)[:300]) if detail != '' and not cond else ''}", flush=True)


class FakeEncoder:
    """聲紋替身：音框的平均值正負代表是誰；音訊越短越不準（0.8 秒的同一個人，相似度只有約 0.35，跟真模型在中文上一樣）。"""

    def embed(self, audio, strip_silence=True):
        fr = audio[: len(audio) // N * N].reshape(-1, N).mean(axis=1)
        a, b = float(np.sum(fr > 0.02)), float(np.sum(fr < -0.02))
        if a + b < 8:
            return None
        sec = (a + b) * N / SR
        noise = 2.1 if sec < 1.0 else (0.8 if sec < 1.5 else 0.4)
        v = np.zeros(64, np.float32)
        v[0], v[1] = a / (a + b), b / (a + b)
        v[2 + int(a + b) % 60] = noise * float(np.hypot(v[0], v[1]))
        return v / float(np.linalg.norm(v))


class FakeVad:
    def prob(self, frame):
        return 0.95 if abs(float(np.mean(frame))) > 0.02 else 0.0

    def reset_states(self):
        pass


def speech(sec, who, rng):
    n = int(sec * SR / N)
    return [(rng.standard_normal(N) * 0.05 + (0.06 if who == "A" else -0.06)).astype(np.float32) for _ in range(n)]


def quiet(sec):
    return [np.zeros(N, np.float32) for _ in range(int(sec * SR / N))]


def run(frames, sens="high", encoder=None, vad=None):
    from app.config import AppConfig
    from app.vad_asr import UtteranceSegmenter

    cfg = AppConfig(speaker_sensitivity=sens, vad_silence_ms=1200, max_utterance_s=12.0, source_language="zh", breath_assist=False)
    seg = UtteranceSegmenter(cfg, encoder or FakeEncoder())
    seg.set_source_kind("meeting")
    if vad is not None:
        seg._vad = vad
    out = []
    for i, f in enumerate(frames):
        for e in seg.push_frame(f, ts=(i + 1) * N / SR):
            if not e.speculative:
                out.append(((i + 1) * N / SR, e))
    return out


def section_a():
    print("[A] 切句（聲紋與人聲偵測用替身，不需要模型）")
    rng = np.random.default_rng(1)
    for sens in ("high", "medium", "low"):
        ev = run(speech(9.0, "A", rng) + quiet(2.0), sens, vad=FakeVad())
        fin = [e for _t, e in ev if e.is_final]
        check(f"A1 {sens}：一個人連續講 9 秒，不會被當成換人切碎", not [e for e in fin if e.split_by_speaker_change] and len(fin) == 1, len(fin))

    ev = run(speech(3.0, "A", rng) + speech(3.0, "B", rng) + quiet(2.0), vad=FakeVad())
    fin = [e for _t, e in ev if e.is_final]
    sp = [(t, e) for t, e in ev if e.is_final and e.split_by_speaker_change]
    check("A2 真的換人照樣切開，切在換人附近", len(sp) == 1 and len(fin) == 2 and abs(sp[0][1].t_end - 3.0) < 0.5, [(round(t, 2), round(e.t_end, 2)) for t, e in sp])
    if sp:
        nxt = [t for t, e in ev if not e.is_final and e.utterance_id == sp[0][1].utterance_id + 1]
        check("A3 切開後，移到下一張卡的字馬上再出現（0.1 秒內）", bool(nxt) and nxt[0] - sp[0][0] <= 0.1, (sp[0][0], nxt[:1]))
    check("A4 切開前後的音訊一個音框都沒少", sum(len(e.audio) for e in fin) >= int(6.0 * SR / N) * N - 2 * N, [len(e.audio) / SR for e in fin])

    ev = run(speech(3.0, "A", rng) + speech(1.3, "B", rng) + quiet(2.0), vad=FakeVad())
    fin = [e for _t, e in ev if e.is_final]
    check("A5 換人後只講一小段就停：還是分成兩張", len(fin) == 2 and abs(fin[0].t_end - 3.0) < 0.5, [round(e.t_end, 2) for e in fin])


def load(p):
    with wave.open(p, "rb") as w:
        rate, ch = w.getframerate(), w.getnchannels()
        x = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16).astype(np.float32) / 32768.0
    x = x.reshape(-1, ch)[:, 0]
    if rate != SR:
        n = int(len(x) * SR / rate)
        x = np.interp(np.arange(n) * rate / SR, np.arange(len(x)), x).astype(np.float32)
    return x * (0.08 / max(1e-6, float(np.sqrt(np.mean(x * x)))))


def section_b():
    print("[B] 真人中文錄音（AISHELL6 一般音量，只在這台電腦的 tests\\_artifacts）")
    folder = ROOT / "tests" / "_artifacts" / "whisper_zh" / "audio"
    by = collections.defaultdict(list)
    for p in sorted(glob.glob(str(folder / "*normal__S*.wav"))):
        by[re.search(r"normal__(S\d+)__", p)[1]].append(p)
    if len(by) < 4:
        check("B1 真人錄音在不在（沒有錄音就沒有量到，不能算通過）", False, str(folder))
        return
    from app.speaker_id import VoiceprintEncoder

    enc = VoiceprintEncoder()
    enc.ensure_loaded()
    splits, minutes = 0, 0.0
    for s in sorted(by)[:4]:
        x = np.concatenate([y for p in by[s][40:46] for y in (load(p), np.zeros(4000, np.float32))])
        fr = [x[i : i + N] for i in range(0, len(x) - N + 1, N)]
        splits += sum(1 for _t, e in run(fr, "high", enc) if e.is_final and e.split_by_speaker_change)
        minutes += len(x) / SR / 60
    check(f"B1 靈敏度「高」、一個人講中文：誤切每分鐘 ≤ 2 次（{splits / minutes:.1f}；舊版約 18）", splits / minutes <= 2.0)


def section_c():
    print("[C] 定稿是空的：預覽穩定的字要留下，雜訊照舊收掉")
    from PySide6.QtCore import QCoreApplication, Qt

    from app import pipeline as pl
    from app.config import AppConfig
    from app.vad_asr import SegmentedEvent

    app = QCoreApplication.instance() or QCoreApplication([])
    pipe = pl.TranslationPipeline(AppConfig(translator_provider="offline_nmt", source_language="zh", target_language="en", smart_preview=False))
    script = {"out": ""}
    pipe._asr.transcribe = lambda audio, **k: (script["out"], "zh")
    pipe._resolve_speaker = lambda ev, text, commit=True: ("spk_1", "A", "#fff")
    gone = []
    pipe.subtitle_removed.connect(lambda u: gone.append(int(u)), Qt.ConnectionType.DirectConnection)

    def say(utt, *texts, voiced=1.5):
        for i, t in enumerate(texts):
            script["out"] = t
            now = time.time()
            pipe._handle_event("peer", SegmentedEvent(utt, np.zeros(SR * 2, np.float32), i == len(texts) - 1, now - 2, now, voiced_s=voiced), False, False)
        jobs = []
        while not pipe._final_trans_queue.empty():
            jobs.append(pipe._final_trans_queue.get_nowait())
        return [j.original for j in jobs if j.utt_id == utt]

    r = say(1, "這個版本", "這個版本延到", "")
    check("C1 預覽連續兩次聽到同一句、定稿是空的：用預覽的字定稿", r == ["這個版本延到"] and 1 not in gone, (r, gone))
    r = say(2, "這個版本", "")
    check("C2 只出現過一次：照舊收掉（#56）", r == [] and 2 in gone, (r, gone))
    r = say(3, "這個版本", "完全不同的句子", "")
    check("C3 前後聽到的不一樣（雜訊）：收掉", r == [] and 3 in gone, (r, gone))
    r = say(4, "這個版本", "這個版本延到", "", voiced=0.3)
    check("C4 幾乎沒有人聲：收掉", r == [] and 4 in gone, (r, gone))
    r = say(5, "thanks for watching", "thanks for watching", "", voiced=0.9)
    r6 = say(6, "Thank you.", "Thank you.", "", voiced=0.9)
    check("C5 常見幻覺句（謝謝觀看、Thank you）就算重複也收掉", r == [] and r6 == [] and {5, 6} <= set(gone), (r, r6, gone))
    r = say(7, "這個版本", "這個版本延到", "這個版本延到明年")
    check("C6 定稿有字：照定稿的字", r == ["這個版本延到明年"], r)

    # 切開換人時，切點之後的預覽已經聽到下一位的話：上一位的定稿只能用切點之前的預覽
    def cut(utt, previews, t_cut, fail=False):
        """previews＝[(音訊到第幾秒, 預覽)]；最後在 t_cut 秒切開，定稿是空的（fail＝辨識失敗）。"""
        t0 = time.time() - 10
        for t, text in previews:
            script["out"] = text
            pipe._handle_event("peer", SegmentedEvent(utt, np.zeros(int(SR * t), np.float32), False, t0, t0 + t), False, False)
        script["out"], old = "", pipe._asr.transcribe
        if fail:
            pipe._asr.transcribe = lambda audio, **k: 1 / 0
        ev = SegmentedEvent(utt, np.zeros(int(SR * t_cut), np.float32), True, t0, t0 + t_cut, voiced_s=1.5, split_by_speaker_change=True)
        pipe._handle_event("peer", ev, False, False)
        pipe._asr.transcribe = old
        jobs = []
        while not pipe._final_trans_queue.empty():
            jobs.append(pipe._final_trans_queue.get_nowait())
        return [j.original for j in jobs if j.utt_id == utt and j.kind == "final"]

    both = [(1.0, "這個版本"), (1.5, "這個版本延到"), (2.0, "這個版本延到明年"), (2.5, "這個版本延到明年好我知道了"), (3.0, "這個版本延到明年好我知道了謝謝")]
    r = cut(20, both, 2.1)
    check("C7 換人切開、定稿是空的：上一張卡只留切點之前的話，不含下一位的話", r == ["這個版本延到明年"], r)
    r = cut(21, both, 2.1, fail=True)
    check("C8 換人切開、辨識失敗：也只留切點之前的話", r == ["這個版本延到明年"], r)
    r = cut(22, [(1.5, "好我知道了"), (2.0, "好我知道了謝謝")], 1.0)
    check("C9 切點之前沒有預覽：收掉，不把下一位的話放進來", r == [] and 22 in gone, (r, gone))
    pieces = pipe._progressive
    old = pieces.has_pieces, pieces.latest_original
    pieces.has_pieces, pieces.latest_original = (lambda u: u == 23 or old[0](u)), (lambda u, fallback="": both[-1][1] if u == 23 else old[1](u, fallback))
    r = cut(23, both, 2.1)
    pieces.has_pieces, pieces.latest_original = old
    check("C10 已經有段落定稿的句子：收尾也只用切點之前的話", r == ["這個版本延到明年"], r)
    pipe.shutdown()
    del app


def main() -> int:
    section_a()
    section_b()
    section_c()
    if FAILS:
        print(f"SPLIT_VERIFY_FAILED ({len(FAILS)})")
        return 1
    print("ALL_SPLIT_VERIFY_PASSED")
    return 0


if __name__ == "__main__":
    sys.exit(main())
