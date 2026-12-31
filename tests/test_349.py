"""v3.49 公開前健檢（藍圖：「5 個公開門檻逐項附證據、整個 git 歷史掃金鑰與個資、README 中英＋第三方授權表、新名稱商標檢查」）。
全部鎖螢幕可跑；3.48 跑會失敗。

A README：英文為主、最上面一行「English | 繁體中文 | ไทย | العربية」互連（v4.0.11 起四種語言）；固定的「元件｜用途｜授權」表，
  授權寫死、和 THIRD_PARTY_NOTICES 一致，不用 shields.io 徽章，連到完整授權檔；不寫已經拿掉的功能
B 整個 git 歷史掃描（tools/secret_scan.py --history）：輸出不含找到的東西；不該 commit 的檔名
C 5 個公開門檻的證據（tools/public_readiness.py）：只數數字、不讀會議內容；4 週、閃退一場算一次、內部例外不算
D 交接文件：健檢結果與新名稱商標檢查寫進 HANDOFF
"""
from __future__ import annotations

import json
import re
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))
OK = True


def check(name, cond, detail=""):
    global OK
    OK &= bool(cond)
    print(f"  {'PASS' if cond else 'FAIL'}  {name}{('  -> ' + str(detail)[:300]) if not cond else ''}", flush=True)


CJK = re.compile(r"[㐀-鿿]")


def table_rows(text: str, header: tuple) -> list:
    lines = text.splitlines()
    want = "| " + " | ".join(header) + " |"
    for i, ln in enumerate(lines):
        if ln.strip() == want:
            rows = []
            for r in lines[i + 2:]:
                if not r.startswith("|"):
                    break
                rows.append([c.strip() for c in r.strip().strip("|").split("|")])
            return rows
    return []


def notices_rows() -> list:
    text = (ROOT / "app" / "THIRD_PARTY_NOTICES.md").read_text(encoding="utf-8")
    return [ln for ln in text.splitlines() if ln.startswith("| ") and not ln.startswith("| 元件") and not ln.startswith("| 項目")]


# ---------------------------------------------------------------------------- A
def section_readme():
    print("[A] README 中英＋第三方授權表")
    en_p, zh_p = ROOT / "README.md", ROOT / "README.zh-TW.md"
    if not zh_p.exists():
        check("有 README.zh-TW.md", False)
        return
    en, zh = en_p.read_text(encoding="utf-8"), zh_p.read_text(encoding="utf-8")
    langs = (("English", "README.md"), ("繁體中文", "README.zh-TW.md"), ("ไทย", "README.th.md"), ("العربية", "README.ar.md"))
    texts = {f: (ROOT / f).read_text(encoding="utf-8") if (ROOT / f).exists() else "" for _n, f in langs}
    th, ar = texts["README.th.md"], texts["README.ar.md"]
    for name, f in langs:
        want = " | ".join(n if g == f else f"[{n}]({g})" for n, g in langs)
        got = (texts[f].splitlines() or [""])[0].strip()
        check(f"{f} 第一行可以切換到另外三種語言", got == want, got)
    check("英文 README 的中文只有第一行和連到中文版的那一行簡介", not any(CJK.search(ln) and "(README.zh-TW.md)" not in ln for ln in en.splitlines()[1:]),
          [ln for ln in en.splitlines()[1:] if CJK.search(ln)][:3])
    en_rows = table_rows(en, ("Component", "Purpose", "License"))
    zh_rows = table_rows(zh, ("元件", "用途", "授權"))
    check("英文有「Component | Purpose | License」表", len(en_rows) >= 15, len(en_rows))
    check("中文有「元件｜用途｜授權」表", len(zh_rows) >= 15, len(zh_rows))
    check("兩份的元件和授權一樣", [(r[0], r[2]) for r in en_rows] == [(r[0], r[2]) for r in zh_rows],
          set(map(tuple, en_rows)) ^ set(map(tuple, zh_rows)))
    for label, t, head in (("泰文", th, ("ส่วนประกอบ", "ใช้ทำอะไร", "สัญญาอนุญาต")), ("阿拉伯文", ar, ("المكوّن", "الغرض", "الترخيص"))):
        rows = table_rows(t, head)
        check(f"{label}：元件和授權跟英文一樣", [(r[0], r[2]) for r in en_rows] == [(re.sub(r"<[^>]+>", "", r[0]), r[2]) for r in rows], len(rows))
    check("阿拉伯文：整份由右到左，而且照實說介面還沒有阿拉伯文", ar.count('<div dir="rtl">') == 2 and ar.count("<div") == ar.count("</div>")
          and "واجهة البرنامج ليست بالعربية بعد" in ar)
    from app import i18n

    check("泰文 README 說介面有泰文、阿拉伯文說沒有：跟程式一樣", "th" in i18n.LANGS and "ar" not in i18n.LANGS and "หน้าจอโปรแกรมมีภาษาไทย" in th)
    notices = notices_rows()
    bad = []
    # 授權檔是中文寫的：README 的英文寫法 → 授權檔裡的寫法
    comp_alias = {"Whisper speech models": "Whisper 語音模型", "Argos Translate language packs": "Argos Translate 語言包"}
    lic_alias = {"NVIDIA proprietary": "NVIDIA 專有授權", "Permissive (keep copyright notice)": "寬鬆授權"}
    for comp, _use, lic in en_rows:
        key = comp_alias.get(comp, comp.split(" (")[0].split(" / ")[0])
        row = next((n for n in notices if key.lower() in n.lower()), None)
        if row is None or lic_alias.get(lic, lic.split(" (")[0]) not in row:
            bad.append((comp, lic, (row or "")[:80]))
    check("每個元件都在 THIRD_PARTY_NOTICES，授權和那裡寫的一樣", not bad, bad)
    for name in ("faster-whisper", "PySide6", "espeak-ng", "Hy-MT3-1.8B", "CC-CEDICT"):
        check(f"表裡有 {name}", any(r[0].startswith(name) for r in en_rows))
    for t, label in ((en, "英文"), (zh, "中文"), (th, "泰文"), (ar, "阿拉伯文")):
        check(f"{label}：不用 shields.io 之類會自動抓授權的徽章", "shields.io" not in t and "badge" not in t.lower())
        check(f"{label}：連到完整授權檔", "(app/THIRD_PARTY_NOTICES.md)" in t)
        check(f"{label}：不寫已經拿掉的 NLLB", "NLLB" not in t)
        check(f"{label}：4.0 的新名稱、官方下載處、授權與升級說明都有", all(w in t for w in ("EvoInterpreter", "github.com/Ghost3995/evointerpreter/releases", "(LICENSE)", "3.x"))
              and "teams-live-translator/releases" not in t)
    import secret_scan

    hits = [h for t in texts.values() for h in secret_scan.scan_text(t)]
    check("README 沒有金鑰、信箱、使用者路徑", not hits, hits)


# ---------------------------------------------------------------------------- B
def section_history():
    print("[B] 整個 git 歷史掃描")
    import secret_scan

    check("有 scan_history／--history", hasattr(secret_scan, "scan_history"))
    if not hasattr(secret_scan, "scan_history"):
        return
    for name in ("config.json", "app/learned.json", "marks_2026.jsonl", "window_geometry.json", "vocab_book.json", "x/.env"):
        check(f"不該 commit 的檔名：{name}", secret_scan.FORBIDDEN_FILES.search(name) is not None)
    for name in ("app/config.py", "tests/config_example.md", "app/i18n_en.json"):
        check(f"一般檔名不算：{name}", secret_scan.FORBIDDEN_FILES.search(name) is None)
    m = secret_scan.mask("email: " + "Jane.Doe" + "@" + "realcompany.com.tw")
    check("遮掉信箱", "Jane" not in m and "realcompany" not in m and m.startswith("email: J***"), m)
    check("遮掉金鑰", secret_scan.mask("key/groq: gsk_AbCdEfGhIj…") == "key/groq: ***")
    check("保留給文件的網域不算（contoso.example）", not secret_scan.scan_text("a@contoso.example b@x.invalid"))


# ---------------------------------------------------------------------------- C
def fake_logs(tmp: Path, days: int, abnormal: int = 0, crash: bool = False, benign: bool = True) -> Path:
    logs = tmp / f"logs_{days}_{abnormal}_{crash}"
    logs.mkdir()
    lines = []
    for i in range(days):
        d = f"2026-11-{i + 1:02d}" if i < 30 else f"2026-12-{i - 29:02d}"
        lines.append(f"{d} 09:00:00,000 [INFO] [MainThread] tlt: === Teams Live Translator start")
        lines.append(f"{d} 09:00:02,000 [INFO] [MainThread] tlt: Startup: window loaded 1.7 s after process start")
        lines.append(f"{d} 09:00:09,000 [INFO] [MainThread] tlt: Startup: ready to translate 8.0 s after process start")
        lines.append(f"{d} 09:30:00,000 [INFO] [Pipeline] tlt: SECRET_MEETING_SENTENCE about the merger")
    for i in range(abnormal):
        lines.append(f"2026-11-0{i + 2} 09:00:01,000 [WARNING] [MainThread] tlt: Previous run did not end normally (v3.48.0, started x)")
    (logs / "translator.log").write_text("\n".join(lines) + "\n", encoding="utf-8")
    native = ["=== Session start 2026-11-03T09:00:00 pid=1 ==="]
    if benign:
        native += ["Windows fatal exception: code 0x8001010d", "", "Thread 0x01 (most recent call first):", '  File "x.py", line 1 in y', ""]
    if crash:
        native += ["=== Session start 2026-11-04T09:00:00 pid=2 ===", "Fatal Python error: Aborted", "",
                   "Windows fatal exception: access violation", "", "Thread 0x02 (most recent call first):", '  File "x.py", line 1 in y', ""]
    (logs / "crash_native.log").write_text("\n".join(native) + "\n", encoding="utf-8")
    (logs / "recovery.jsonl").write_text('{"kind": "device", "reason": "x", "seconds": 1.0, "t": 1}\n', encoding="utf-8")
    # v3.70（#81）：欄位名和 app/perf_check.SessionPerf.summary() 一樣（以前寫成不存在的 p90_s，跟著工具一起錯）
    perf = [{"gpus": ["NVIDIA GeForce RTX 4070"], "delay_p90": 1.0}, {"gpus": ["AMD Radeon 610M"], "delay_p90": 2.0},
            {"gpus": ["Intel UHD Graphics"], "delay_p90": 3.5}]
    (logs / "perf.jsonl").write_text("".join(json.dumps(r) + "\n" for r in perf), encoding="utf-8")
    return logs


def section_readiness():
    print("[C] 5 個公開門檻的證據")
    try:
        import public_readiness as pr
    except ImportError:
        check("有 tools/public_readiness.py", False)
        return
    with tempfile.TemporaryDirectory() as td:
        tmp = Path(td)
        ok = pr.stability(fake_logs(tmp, 30))
        check("30 天都有用、沒有異常 → 達到", ok["verdict"] == "達到" and ok["days_used"] == 30 and ok["longest_streak"] == 30, ok)
        check("Windows 自己處理掉的內部例外不算閃退", ok["real_crashes"] == 0, ok)
        short = pr.stability(fake_logs(tmp, 10))
        check("只有 10 天 → 證據不足（不說達到）", short["verdict"].startswith("證據不足"), short)
        bad = pr.stability(fake_logs(tmp, 30, abnormal=1, crash=True))
        check("有沒有正常結束、有閃退 → 未達", bad["verdict"].startswith("未達") and bad["abnormal_ends"] == 1, bad)
        check("一次閃退（好幾行）只算一次，記日期", bad["real_crashes"] == 1 and bad["last_crash"] == "2026-11-04", bad)
        nv = pr.no_nvidia(fake_logs(tmp, 3, abnormal=0, crash=False, benign=False))
        check("沒有 NVIDIA 的場次（AMD、Intel 內顯）", nv["sessions"] == 3 and nv["no_nvidia_sessions"] == 2 and nv["slow"] == 1, nv)
        logs = fake_logs(tmp, 31)
        r = pr.report(logs)
        md = pr.markdown(r)
        check("報告 5 列（每個條件一列）", md.count("\n| (") == 5, md)
        check("報告不含會議內容", "SECRET_MEETING_SENTENCE" not in md and "merger" not in json.dumps(r, ensure_ascii=False))
        check("條件 2、4 要使用者決定（不假裝有證據）", "要你回報" in md and "你決定" in md)
    rc = subprocess.run([sys.executable, "-I", str(ROOT / "tools" / "public_readiness.py")], cwd=ROOT, capture_output=True,
                        text=True, encoding="utf-8", errors="replace", timeout=600)
    check("這台電腦的真紀錄跑得出報告", rc.returncode == 0 and rc.stdout.count("\n| (") == 5, (rc.returncode, rc.stdout[-200:], rc.stderr[-300:]))
    check("報告沒有完整信箱", not re.search(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+\.[A-Za-z]{2,}", rc.stdout))


# ---------------------------------------------------------------------------- D
def section_handoff():
    print("[D] 交接文件")
    if not (ROOT / "HANDOFF.md").is_file():  # 公開的 repo 不含維護者自己的工作紀錄
        print("  INFO  沒有 HANDOFF.md（公開版本來就沒有），這段不適用")
        return
    h = (ROOT / "HANDOFF.md").read_text(encoding="utf-8")
    check("HANDOFF 有 3.49 公開前健檢結果", "3.49 完成：公開前健檢" in h)
    check("寫了新名稱的商標／同名檢查", "EvoInterpreter" in h and "商標" in h and "智慧財產局" in h)
    check("寫了歷史改寫要使用者同意", "改寫歷史" in h and "強制推送" in h)


def main():
    for section in (section_readme, section_history, section_readiness, section_handoff):
        try:
            section()
        except Exception as exc:  # noqa: BLE001
            import traceback

            traceback.print_exc()
            check(f"{section.__name__} 跑得完", False, repr(exc))
    print("ALL_V349_PASSED" if OK else "V349_FAILED")
    return 0 if OK else 1


if __name__ == "__main__":
    sys.exit(main())
