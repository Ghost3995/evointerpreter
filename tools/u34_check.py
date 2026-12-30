"""U34 檢查（v3.41）：比較 app_cpu_bench 在 music_mix.wav 上的結果（舊版做法 vs 新版做法）。

- 只有音樂的空檔裡（tests/_artifacts/music_mix_gaps.json；空檔開始 GRACE_S 秒後才算，前一句的字還在路上）有沒有新的句子上畫面
- 有譯文卻沒有定稿的句子（畫面上留著沒收掉的猜測）、被移除的句子
- 定稿原文跟對照組一不一樣（每一句比；新增或少掉的句子也列出）

用法：python tools/u34_check.py 對照.json 新版.json [更多新版.json ...]
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
GRACE_S = 2.5


def load(p: str) -> dict:
    return json.loads(Path(p).read_text(encoding="utf-8"))


def report(rec: dict, gaps: list) -> dict:
    utts = rec.get("utts") or {}
    in_gap = [(k, u["first"]) for k, u in utts.items() if u.get("first") is not None
              and any(a + GRACE_S <= u["first"] <= b for a, b in gaps)]
    stray = [k for k, u in utts.items() if u.get("trans") is not None and not u.get("final") and not u.get("removed")]
    removed = [k for k, u in utts.items() if u.get("removed")]
    return {"sentences": sum(1 for u in utts.values() if u.get("final")), "in_gap": in_gap, "stray": stray, "removed": removed}


def main() -> int:
    if len(sys.argv) < 3:
        print(__doc__)
        return 2
    gaps = json.loads((ROOT / "tests" / "_artifacts" / "music_mix_gaps.json").read_text(encoding="utf-8"))["gaps"]
    base = load(sys.argv[1])
    bt = {k: (v or [None])[0] for k, v in (base.get("final_texts") or {}).items()}
    bad = False
    for path in sys.argv[1:]:
        rec = load(path)
        r = report(rec, gaps)
        ft = {k: (v or [None])[0] for k, v in (rec.get("final_texts") or {}).items()}
        diff = sorted(k for k in set(bt) | set(ft) if bt.get(k) != ft.get(k))
        print(f"{Path(path).name}: 定稿 {r['sentences']} 句；空檔裡上畫面的句子 {len(r['in_gap'])} {r['in_gap'][:5]}；"
              f"有譯文沒定稿 {len(r['stray'])}；移除 {len(r['removed'])}；定稿原文跟對照不同 {len(diff)}")
        for k in diff[:6]:
            print(f"    #{k}: 對照 {str(bt.get(k))[:90]!r}\n         這次 {str(ft.get(k))[:90]!r}")
        bad = bad or bool(r["stray"])
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main())
