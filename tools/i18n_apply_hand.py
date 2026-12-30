"""v3.40：把人工校過的介面文字（tools/i18n_hand.tsv）寫進 app/i18n_<語言>.json。

i18n_<語言>.json 是 Hy-MT3 依 i18n_en.json 的中文鍵整批機器翻譯出來的；工具列、提示列、選單這些最常看到的短字
由人工校正後放在 i18n_hand.tsv（第一欄是中文鍵，其他欄依表頭的語言代碼）。重新機器翻譯後再跑一次本工具即可。
v3.61：先套 tools/i18n_backfix.tsv（回譯檢查 tools/i18n_backcheck.py --fix 找出明顯翻壞、重翻後回譯分數高 10 分以上的長句），
再套人工校正（人工的永遠最後套，會蓋過 backfix）。
用法：python tools/i18n_apply_hand.py
"""
from __future__ import annotations

import csv
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TSV = ROOT / "tools" / "i18n_hand.tsv"
BACKFIX = ROOT / "tools" / "i18n_backfix.tsv"


def load_hand(path: Path = TSV) -> dict[str, dict[str, str]]:
    if not path.exists():
        return {}
    with path.open(encoding="utf-8", newline="") as f:
        rows = list(csv.reader(f, delimiter="\t"))
    head = rows[0][1:]
    out: dict[str, dict[str, str]] = {lang: {} for lang in head}
    for row in rows[1:]:
        if not row or not row[0]:
            continue
        for lang, val in zip(head, row[1:]):
            if val:
                out[lang][row[0]] = val
    return out


def main() -> None:
    back = load_hand(BACKFIX)
    for lang, pairs in load_hand().items():
        path = ROOT / "app" / f"i18n_{lang}.json"
        data = json.loads(path.read_text(encoding="utf-8"))
        fixes = {k: v for k, v in back.get(lang, {}).items() if k in data["strings"]}
        data["strings"].update(fixes)
        if fixes:
            print(f"{lang}: {len(fixes)} back-check fixes")
        changed = sum(1 for k, v in pairs.items() if data["strings"].get(k) != v)
        data["strings"].update(pairs)
        path.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
        print(f"{lang}: {len(pairs)} hand strings, {changed} changed")


if __name__ == "__main__":
    main()
