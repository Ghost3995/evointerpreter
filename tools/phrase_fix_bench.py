"""v3.24 成語／片語校正量測：誤改率（正常文字被改了幾次）與抓錯率（模擬聽錯能改回幾成）。

執行：.\.venv\Scripts\python.exe -I tools\phrase_fix_bench.py <chinese-xinhua data 資料夾>
- 中文誤改：新華字典成語的解釋與例句、詞語解釋（大量正常中文），加上 App 介面的中文字串。
- 中文抓錯：每個成語放進句子，把一個字換成同音字（規則 1），或把 B 成語最後一字換成任意字（規則 2），看能不能改回。
- 英文誤改：Python 標準函式庫的說明文字＋App 英文介面字串；英文抓錯：每個片語換掉一個詞成發音相近的拼法。
- 結果寫 tests\_artifacts\phrase_fix.json。
"""
from __future__ import annotations

import ast
import json
import random
import re
import sys
import sysconfig
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from app import phrase_fix as pf  # noqa: E402


def main() -> int:
    src = Path(sys.argv[1])
    zh = pf._get_zh()
    rnd = random.Random(7)
    texts = []
    for e in json.loads((src / "idiom.json").read_text(encoding="utf-8")):
        texts.append(str(e.get("explanation", "")))
        texts.append(str(e.get("example", "")).replace("～", e["word"]))
    for e in json.loads((src / "ci.json").read_text(encoding="utf-8")):
        texts.append(str(e.get("explanation", "")))
    i18n = json.loads((ROOT / "app" / "i18n_en.json").read_text(encoding="utf-8"))["strings"]
    from app.zh_script import to_simplified
    texts += [to_simplified(k) for k in i18n]
    chars = sum(len(t) for t in texts)
    t0 = time.perf_counter()
    fps = []
    for t in texts:
        for i, idiom in zh.fix(t):
            fps.append((t[max(0, i - 6):i + 10], t[i:i + 4], idiom))
    dt = time.perf_counter() - t0
    print(f"zh corpus {chars} chars, {len(fps)} changes = {len(fps) / chars * 1e4:.2f} per 10k chars, {dt / chars * 1e6:.1f} us/char")
    by_rule = {"homophone": 0, "bound": 0}
    for ctx, bad, good in fps:
        k = next(k for k in range(4) if bad[k] != good[k])
        by_rule["homophone" if zh.sounds_like(bad[k], good[k], zh.idioms[good][k]) else "bound"] += 1
    print("  by rule", by_rule)
    for ctx, bad, good in rnd.sample(fps, min(25, len(fps))):
        print("   ", bad, "->", good, "|", ctx)
    # 抓錯
    by_syl = {}
    for c, rs in zh.readings.items():
        for r in rs:
            by_syl.setdefault(r, []).append(c)
    ok_h = tot_h = ok_b = tot_b = 0
    for idiom in rnd.sample(sorted(zh.idioms), 3000):
        k = rnd.randrange(4)
        syl = pf._fold_syllable(zh.idioms[idiom][k])
        alts = [c for c in by_syl.get(syl, []) if c != idiom[k] and "\u4e00" <= c <= "\u9fff"]
        if not alts:
            continue
        bad = idiom[:k] + rnd.choice(alts) + idiom[k + 1:]
        if bad in zh.idioms:
            continue
        tot_h += 1
        s = "我们觉得" + bad + "比较好"
        ok_h += any(s[i:i + 4] == bad and w == idiom for i, w in zh.fix(s))
    bound_dom = sorted(w for w in zh.bound if w[:3] in zh.prefix3 and w[:2] in zh.words2)  # 規則 2 管得到的成語
    for idiom in rnd.sample(bound_dom, min(2000, len(bound_dom))):
        bad = idiom[:3] + rnd.choice("效果存力行事情理用法")
        if bad in zh.idioms or bad == idiom:
            continue
        tot_b += 1
        s = "那我们" + bad + "吧"
        ok_b += any(w == idiom for _, w in zh.fix(s))
    # 現代中文（本 repo 的註解與文件，非成語辭典）：誤改率應該接近 0
    modern = []
    for f in list((ROOT / "app").rglob("*.py")) + list((ROOT / "app").rglob("*.qml")) + list((ROOT / "tools").rglob("*.py")) + [ROOT / "HANDOFF.md", ROOT / "CLAUDE.md"]:
        if "data" not in f.parts and f.name != "phrase_fix.py" and f.exists():
            modern += [to_simplified(x) for x in re.findall(r"[一-鿿，。、：；「」！？（）]{4,}", f.read_text(encoding="utf-8", errors="ignore"))]
    m_chars = sum(map(len, modern))
    m_fx = [(t[max(0, i - 4):i + 8], t[i:i + 4], w) for t in modern for i, w in zh.fix(t)]
    print(f"modern zh {m_chars} chars, {len(m_fx)} changes = {len(m_fx) / max(1, m_chars) * 1e4:.2f} per 10k", m_fx[:10])
    print(f"zh recall: homophone {ok_h}/{tot_h} = {ok_h / max(1, tot_h):.0%}, bound-last-char {ok_b}/{tot_b} = {ok_b / max(1, tot_b):.0%}")
    # 英文
    en = pf._get_en()
    lib = Path(sysconfig.get_paths()["stdlib"])
    docs = []
    for f in sorted(lib.glob("*.py"))[:400]:
        try:
            tree = ast.parse(f.read_text(encoding="utf-8", errors="ignore"))
        except SyntaxError:
            continue
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.ClassDef, ast.Module, ast.AsyncFunctionDef)):
                d = ast.get_docstring(node)
                if d:
                    docs.append(d)
    docs += list(i18n.values())
    try:
        data = json.loads((ROOT / "tests" / "_artifacts" / "guide_live_new.json").read_text(encoding="utf-8"))
        docs.append(" ".join(w for w, _s, _e in data["ref"]))
    except (OSError, ValueError, KeyError):
        pass
    words = sum(len(d.split()) for d in docs)
    en_fp = []
    t0 = time.perf_counter()
    for d in docs:
        out = en.fix(d)
        if out != d:
            for a, b in zip(re.findall(r"\S+", d), re.findall(r"\S+", out)):
                if a != b:
                    en_fp.append((a, b))
    dt = time.perf_counter() - t0
    print(f"en corpus {words} words, {len(en_fp)} changes = {len(en_fp) / words * 1e4:.2f} per 10k words, {dt / words * 1e6:.1f} us/word")
    for a, b in en_fp[:25]:
        print("   ", a, "->", b)
    res = {"zh_chars": chars, "zh_changes": len(fps), "zh_per_10k": round(len(fps) / chars * 1e4, 3), "zh_by_rule": by_rule,
           "modern_zh_chars": m_chars, "modern_zh_changes": len(m_fx), "zh_recall_homophone": round(ok_h / max(1, tot_h), 3), "zh_recall_bound": round(ok_b / max(1, tot_b), 3),
           "en_words": words, "en_changes": len(en_fp), "en_examples": en_fp[:50], "zh_examples": fps[:200]}
    (ROOT / "tests" / "_artifacts" / "phrase_fix.json").write_text(json.dumps(res, ensure_ascii=False, indent=1), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
