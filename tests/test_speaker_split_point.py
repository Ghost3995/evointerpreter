"""v3.14 換人切點（不需要模型）。

講者切換時切在句中，新講者的「Thank you, everyone」變成上一句的尾巴＋「everyone.」。
AMI 4 場會議評測（tools\\split_bench.py）：舊切點範圍 [total-18 .. total-8] 中位數晚 0.40 秒、58% 切太晚。
新範圍 [total-28 .. total-14]：觸發換人時（尾端 0.8 秒已經是新講者），兩人之間的短暫低谷約在 0.5～0.9 秒前。

執行：.\\.venv\\Scripts\\python.exe tests\\test_speaker_split_point.py
"""
import sys
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.speaker_id import SpeakerChangeDetector  # noqa: E402

OK = True


def check(name, cond, detail=""):
    global OK
    OK &= bool(cond)
    print(f"  {'PASS' if cond else 'FAIL'}  {name}{('  -> ' + str(detail)[:300]) if detail and not cond else ''}", flush=True)


def frames_with_gap(total, gap_at, rng):
    out = []
    for k in range(total):
        amp = 0.002 if k in (gap_at, gap_at + 1) else 0.1
        out.append((rng.standard_normal(512) * amp).astype(np.float32))
    return out


def main():
    det = SpeakerChangeDetector(encoder=None)
    rng = np.random.default_rng(0)
    total = 90
    for back in (22, 26):  # 兩人之間的停頓在觸發點前 0.7～0.85 秒
        fr = frames_with_gap(total, total - back, rng)
        idx = det._cut_index(fr, [True] * total, total)
        check(f"停頓在 {back} 個音框前（約 {back * 0.032:.2f} 秒）時切在停頓", abs(idx - (total - back)) <= 1, (idx, total - back))
    fr = frames_with_gap(total, total - 10, rng)
    idx = det._cut_index(fr, [True] * total, total)
    check("不會切到最後 0.45 秒內（那段已經是新講者）", idx <= total - 14, idx)
    print("ALL_SPEAKER_SPLIT_POINT_PASSED" if OK else "SPEAKER_SPLIT_POINT_FAILED")
    return 0 if OK else 1


if __name__ == "__main__":
    sys.exit(main())
