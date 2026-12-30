"""畫面上的中文都有翻譯：讀原始碼查對照表，不開視窗（登記表 #115）。

執行：.\\.venv\\Scripts\\python.exe tests\\test_i18n_scan.py
新加的介面文字沒翻時這裡會失敗。真的不是給人看的字，用 tools/i18n_scan.py --write 記到 tools/i18n_not_ui.json。
"""
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))
import i18n_scan  # noqa: E402
from app import i18n  # noqa: E402

LANGS = ("de", "es", "fr", "id", "ja", "ko", "pt", "th", "vi")
ok_all = True


def check(name, cond, detail=""):
    global ok_all
    ok_all &= bool(cond)
    print(f"  {'PASS' if cond else 'FAIL'}  {name}{('  -> ' + str(detail)) if not cond else ''}")


def main() -> int:
    rows = i18n_scan.all_rows()
    check("掃描有讀到介面文字（不是空的）", len(rows) > 1500, len(rows))
    miss = i18n_scan.missing("en")
    check("介面文字漏翻檢查：每句都有英文", not miss, [f"{n}:{ln} {s[:40]}" for n, ln, s in miss[:8]])
    for lang in LANGS:
        miss = i18n_scan.missing(lang)
        check(f"{lang}：英文有的都有", not miss, [f"{n}:{ln} {s[:40]}" for n, ln, s in miss[:8]])

    probe = ROOT / "tests" / "_artifacts" / "i18n_probe.py"
    probe.parent.mkdir(parents=True, exist_ok=True)
    probe.write_text('import logging\nlogging.info("只寫紀錄")\ndef f(w, n):\n    """說明"""\n    w.setText(f"這是新加的 {n} 句")\n', encoding="utf-8")
    got = [s for _n, _l, s in i18n_scan.scan_python(probe)]
    probe.unlink()
    check("新加的中文抓得到；紀錄檔與說明字串不算", got == ["這是新加的 7 句"], got)

    print("樣板寫法")
    for lang in ("en",) + LANGS:
        data = json.loads((ROOT / "app" / f"i18n_{lang}.json").read_text(encoding="utf-8"))
        bad = []
        for pat, fmt in data["templates"]:
            n = re.compile(pat).groups
            try:
                fmt.format(*["x"] * n)
            except (IndexError, KeyError, ValueError):
                bad.append(pat)
        check(f"{lang}：樣板的大括號沒有寫壞", not bad, bad[:3])
    i18n.set_language("de")
    check("德文：下載進度不會讓畫面出錯", not i18n.has_cjk(i18n.t("準備下載 (12.5 MB)…")), i18n.t("準備下載 (12.5 MB)…"))

    print("組出來的句子")
    for lang in ("en",) + LANGS:
        i18n.set_language(lang)
        for s in ("語者 3", "旁白", "旁白 2", "⚠ 音訊裝置「Jabra」中斷",
                  "語音模型 small 還沒下載完（約 486 MB）：連不上下載網站 huggingface.co。確認網路後按「再試一次」",
                  "（翻譯失敗：本機翻譯服務未開啟：x）",
                  "偵測程式：通訊軟體 ｜ 目前發言：無\n擷取與會者名單：尚未抓到對象姓名（可開啟對方視訊／名單或手動輸入）"):
            out = i18n.t(s)
            left = re.findall(r"[\u4e00-\u9fff]", out)
            same = [c for c in s if c in out and re.match(r"[\u4e00-\u9fff]", c)] if lang == "ja" else left
            check(f"{lang}：{s.splitlines()[0][:18]}", out != s and (lang == "ja" or not same), out)
    i18n.set_language("zh")
    check("中文介面原樣", i18n.t("語者 3") == "語者 3")
    print("ALL_I18N_SCAN_PASSED" if ok_all else "FAILED")
    return 0 if ok_all else 1


if __name__ == "__main__":
    raise SystemExit(main())
