"""v3.15 健檢兩項（3.14 健檢核對時排到 3.15）：

A. 停擺偵測改看語音偵測：放音樂（大聲但不是人聲）不會一直觸發「有聲音但沒有辨識結果 → 重接音訊」；
   雙向對話兩路分開計算（以前兩路共用，各講 30% 的時間加起來就被當成一直有聲音）。
B. 即時預覽（interim）只查語者、不改語者資料：不在預覽時新增語者、加聲紋樣本、重複投名字票。

執行：.\\.venv\\Scripts\\python.exe tests\\test_health_315.py   （不需要模型與音訊裝置）
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

OK = True


def check(name, cond, detail=""):
    global OK
    OK &= bool(cond)
    print(f"  {'PASS' if cond else 'FAIL'}  {name}{('  -> ' + str(detail)[:300]) if detail and not cond else ''}", flush=True)


class Cmds:
    def __init__(self):
        self.items = []

    def put(self, item, *a, **k):
        self.items.append(item)


def make_pipe(**cfg_kw):
    from app import pipeline as pl
    from app.config import AppConfig
    from app.recovery import StallDetector

    p = pl.TranslationPipeline(AppConfig(translator_provider="offline_nmt", **cfg_kw))
    p._stall = StallDetector(stall_s=3.0, backoff=(3.0, 6.0))
    if hasattr(p, "_stall_me"):
        p._stall_me = StallDetector(stall_s=3.0, backoff=(3.0, 6.0))
    p._cmd_queue = Cmds()
    p._running = True
    return p


def feed(p, seconds, chans, loud, vad=None, worker_alive=True, t0=1000.0):
    """模擬收音回呼：每 32 ms 一個音框；loud(ch, t)→是否大聲；vad(ch, t)→語音偵測是否判定人聲。"""
    from app import two_way

    frame_loud = np.full(512, 0.08, np.float32)
    frame_quiet = np.zeros(512, np.float32)
    t = t0
    while t < t0 + seconds:
        for ch in chans:
            if worker_alive:
                p._worker_beat = time.monotonic()
                if vad is not None and vad(ch, t) and hasattr(p, "_vad_speech_ts"):
                    p._vad_speech_ts[ch] = t
            p._put_frame((ch, frame_loud if loud(ch, t) else frame_quiet, t))
        t += 0.032
    while not p._audio_queue.empty():
        p._audio_queue.get_nowait()
    return [c for c in p._cmd_queue.items if c[0] == "RESCUE"]


def section_stall():
    from app import two_way

    print("A. 停擺偵測")
    P, M = two_way.CH_PEER, two_way.CH_ME
    p = make_pipe()
    r = feed(p, 10, [P], lambda ch, t: True, vad=lambda ch, t: False)
    check("放音樂（一直大聲、語音偵測說不是人聲）→ 不重接", r == [], r)
    p = make_pipe()
    r = feed(p, 4, [P], lambda ch, t: True, vad=lambda ch, t: True)
    check("有人在講話卻沒有辨識結果 → 照樣重接", len(r) == 1, r)
    p = make_pipe()
    r = feed(p, 4, [P], lambda ch, t: True, vad=None, worker_alive=False)
    check("辨識執行緒卡住（沒在取音框）→ 退回看音量，照樣重接", len(r) == 1, r)
    p = make_pipe(audio_mode="two_way")
    r = feed(p, 10, [P, M], lambda ch, t: (t % 1.0) < 0.3, vad=lambda ch, t: (t % 1.0) < 0.3)
    check("雙向：兩路各有 30% 時間在講 → 不會加起來被當成一直有聲音", r == [], r)
    p = make_pipe(audio_mode="two_way")
    r = feed(p, 4, [P, M], lambda ch, t: ch == M, vad=lambda ch, t: ch == M)
    check("雙向：麥克風一直有人講卻沒結果 → 仍會偵測到", len(r) == 1, r)


def section_speaker():
    from app.vad_asr import SegmentedEvent

    print("B. 即時預覽不改語者資料")
    p = make_pipe(enable_speaker_diarization=True, capture_chat_speaker_names=False, audio_mode="system_loopback")
    reg = p._speaker_registry
    emitted = []
    p.speakers_changed.connect(lambda profs: emitted.append(len(profs)))
    rng = np.random.default_rng(3)
    a = rng.standard_normal(192).astype(np.float32)
    b = -a + 0.05 * rng.standard_normal(192).astype(np.float32)  # 跟 a 完全不像
    audio = np.zeros(16000 * 3, np.float32)
    s1 = p._resolve_speaker(SegmentedEvent(1, audio, True, 0.0, 3.0, speaker_emb_hint=a), "first sentence")
    prof = reg._profiles[s1[0]]
    n0, votes0, ex0 = prof.sample_count, dict(prof.name_votes), len(prof.exemplars)
    emitted.clear()
    got = []
    for _ in range(4):
        got.append(p._resolve_speaker(SegmentedEvent(2, audio, False, 3.0, 6.0, speaker_emb_hint=b), "partial", commit=False)[0])
    check("預覽時不新增語者", len(reg._profiles) == 1, list(reg._profiles))
    check("預覽沿用上一位講者顯示", set(got) == {s1[0]}, got)
    check("預覽不加樣本、不投票", prof.sample_count == n0 and prof.name_votes == votes0 and len(prof.exemplars) == ex0,
          (prof.sample_count, n0, len(prof.exemplars), ex0))
    check("預覽不發「語者清單變了」", emitted == [], emitted)
    s2 = p._resolve_speaker(SegmentedEvent(2, audio, True, 3.0, 6.0, speaker_emb_hint=b), "full sentence")
    check("定稿才建立新語者", s2[0] != s1[0] and len(reg._profiles) == 2, (s1, s2, list(reg._profiles)))
    s3 = p._resolve_speaker(SegmentedEvent(3, audio, False, 6.0, 8.0, speaker_emb_hint=a), "partial", commit=False)
    check("預覽聲音像誰就顯示誰（不只是上一位）", s3[0] == s1[0], (s3, s1))
    empty = make_pipe(enable_speaker_diarization=True, capture_chat_speaker_names=False, audio_mode="system_loopback")
    s0 = empty._resolve_speaker(SegmentedEvent(9, audio, False, 0.0, 3.0, speaker_emb_hint=a), "partial", commit=False)
    check("還沒有任何語者時預覽不建立（定稿再決定）", s0[0] == "" and not empty._speaker_registry._profiles, s0)


def main():
    from PySide6.QtCore import QCoreApplication

    QCoreApplication.instance() or QCoreApplication([])
    try:
        section_stall()
        section_speaker()
    except TypeError as exc:  # 舊版沒有 commit 參數
        check("v3.15 介面存在", False, exc)
    print("ALL_HEALTH_315_PASSED" if OK else "HEALTH_315_FAILED")
    return 0 if OK else 1


if __name__ == "__main__":
    sys.exit(main())
