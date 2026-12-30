"""自適應斷句回歸測試（以腳本化 VAD 取代 Silero，結果可重現）。

執行：.\\.venv\\Scripts\\python.exe tests\\test_adaptive_split.py
"""
import sys
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.config import AppConfig  # noqa: E402
from app.vad_asr import FRAME_SAMPLES, SAMPLE_RATE, UtteranceSegmenter  # noqa: E402

FRAME_S = FRAME_SAMPLES / SAMPLE_RATE  # 0.032 s


class ScriptedVAD:
    def __init__(self, flags):
        self.flags = flags
        self.i = 0

    def prob(self, _frame):
        p = 0.95 if self.flags[self.i] else 0.02
        self.i += 1
        return p

    def reset_states(self):
        pass


def frames_for(pattern):
    """pattern: [(秒數, 是否語音, 能量)] -> (frames, flags)"""
    frames, flags = [], []
    t = np.arange(FRAME_SAMPLES) / SAMPLE_RATE
    for secs, speech, amp in pattern:
        for _ in range(int(round(secs / FRAME_S))):
            sig = (amp * np.sin(2 * np.pi * 220 * t)).astype(np.float32) if amp > 0 else np.zeros(FRAME_SAMPLES, np.float32)
            frames.append(sig)
            flags.append(speech)
    return frames, flags


def run(pattern, adaptive, target=5.0, max_s=12.0, silence_ms=750):
    cfg = AppConfig()
    cfg.enable_speaker_diarization = False
    cfg.speaker_change_split = False
    cfg.adaptive_split = adaptive
    cfg.adaptive_split_s = target
    cfg.max_utterance_s = max_s
    cfg.vad_silence_ms = silence_ms
    seg = UtteranceSegmenter(cfg)
    frames, flags = frames_for(pattern)
    seg._vad = ScriptedVAD(flags)
    finals = []
    for i, f in enumerate(frames):
        for ev in seg.push_frame(f):
            if ev.is_final:
                finals.append((round(i * FRAME_S, 2), round(len(ev.audio) / SAMPLE_RATE, 2)))
    return finals


def check(name, cond, detail=""):
    print(f"  {'PASS' if cond else 'FAIL'}  {name}{('  -> ' + str(detail)) if detail and not cond else ''}")
    return bool(cond)


def main() -> int:
    ok = True
    # 1) 連續講話：每 1.2 秒有 250 ms 的短停頓，共約 10 秒，最後靜音 1.2 秒
    talk = []
    for _ in range(8):
        talk += [(0.95, True, 0.3), (0.25, False, 0.0)]
    talk += [(1.2, False, 0.0)]
    off = run(talk, adaptive=False)
    on = run(talk, adaptive=True)
    print("[continuous talk with short gaps]")
    print(f"  INFO  off: {off}")
    print(f"  INFO  on : {on}")
    ok &= check("without adaptive: one long ~9.6 s sentence", len(off) == 1 and off[0][1] > 9.0, off)
    ok &= check("with adaptive: split into several sentences", len(on) >= 2, on)
    # v3.6.0：剛超過 5 秒目標時，回頭切在最近一次停頓（4.6～4.9 秒處），不再等下一個停頓
    ok &= check("first adaptive sentence ends at the last pause before the 5 s target (4.5–5.0 s)", on and 4.5 <= on[0][1] <= 5.0, on)
    ok &= check("adaptive sentences stay short (all ≤ 6 s)", on and all(d <= 6.0 for _, d in on), on)
    ok &= check("no audio lost (total length similar)", abs(sum(d for _, d in on) - sum(d for _, d in off)) < 1.0, (sum(d for _, d in on), sum(d for _, d in off)))

    # 2) 完全不停的 15 秒長句，11.3～11.5 秒有一段低能量（字與字之間），測硬上限切點
    nonstop = [(11.3, True, 0.3), (0.2, True, 0.01), (3.5, True, 0.3), (1.2, False, 0.0)]
    on2 = run(nonstop, adaptive=True)
    off2 = run(nonstop, adaptive=False)
    print("[nonstop 15 s speech]")
    print(f"  INFO  off: {off2}")
    print(f"  INFO  on : {on2}")
    ok &= check("hard cap cuts at the quiet point (11.3–11.6 s), not mid-word at 12 s", on2 and 11.2 <= on2[0][1] <= 11.6, on2)
    ok &= check("remainder carried into the next sentence (nothing dropped)", len(on2) == 2 and abs(sum(d for _, d in on2) - 15.0) < 0.5, on2)
    ok &= check("legacy behaviour still cuts at exactly 12 s when adaptive is off", off2 and abs(off2[0][1] - 12.0) < 0.1, off2)

    # 3) 正常短句（2 秒 + 0.9 秒停頓）：開不開自適應結果應完全相同
    short = [(2.0, True, 0.3), (0.9, False, 0.0)] * 4
    ok &= check("short sentences unaffected", run(short, True) == run(short, False), (run(short, True), run(short, False)))

    # 4) 目標長度設為 3 秒：更早斷句
    on3 = run(talk, adaptive=True, target=3.0)
    ok &= check("shorter target splits earlier", on3 and on3[0][1] < on[0][1], (on3[:1], on[:1]))

    # 5) 回頭切：目標 4 秒，3.0～3.2 秒有一次 200 ms 停頓、之後不停講到 7 秒 → 應切在 3.2 秒，而不是等到硬上限
    late = [(3.0, True, 0.3), (0.2, False, 0.0), (4.0, True, 0.3), (1.2, False, 0.0)]
    on5 = run(late, adaptive=True, target=4.0)
    print(f"  INFO  lookback: {on5}")
    ok &= check("lookback cut at the pause just before the target (3.1–3.3 s)", on5 and 3.1 <= on5[0][1] <= 3.3, on5)
    ok &= check("lookback keeps all audio", len(on5) == 2 and abs(sum(d for _, d in on5) - 7.2) < 0.5, on5)
    # 6) 停頓太早（0.8 秒處，切了會留下太短的句子）→ 不回頭切
    early = [(0.8, True, 0.3), (0.2, False, 0.0), (6.0, True, 0.3), (1.2, False, 0.0)]
    on6 = run(early, adaptive=True, target=4.0)
    ok &= check("no lookback cut when the only pause is too early", on6 and on6[0][1] > 4.0, on6)

    print("ALL_ADAPTIVE_SPLIT_CHECKS_PASSED" if ok else "ADAPTIVE_SPLIT_CHECKS_FAILED")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
