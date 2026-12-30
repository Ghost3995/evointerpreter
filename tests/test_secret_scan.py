r"""v3.22 公開前健檢：repo 追蹤的檔案沒有真的金鑰、真實信箱、本機使用者路徑；私人資料檔不進 git。

執行：.\.venv\Scripts\python.exe tests\test_secret_scan.py
- tools/secret_scan.py 掃 git ls-files 的文字檔，要 0 個問題。
- 掃描器本身要抓得到植入的假問題（看起來像真的金鑰、公司信箱、別人的使用者資料夾路徑），測試用假資料（含 test／example）不算。
- config.json（有金鑰）、learned*.json、marks*.jsonl、逐字稿不能被 git 追蹤。
"""
from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))

import secret_scan  # noqa: E402

ok = True


def check(name, cond, detail=""):
    global ok
    print(("  PASS  " if cond else "  FAIL  ") + name + ("" if cond else f"  -> {str(detail)[:400]}"))
    ok &= bool(cond)


def main() -> int:
    print("[1] 掃描器抓得到")
    # 植入的假問題在執行時才拼出來，原始碼本身不含（不然 repo 掃描會掃到這個測試檔）
    body = "Q7wLm2Rt9VbXk3Nd8Hs4Jp6Yc1Fg5Ze0AbCd"
    planted = {
        "openai": "key = s" + "k-proj-" + body,
        "groq": "gs" + "k_" + body,
        "google": "AI" + "za" + body[:35],
        "github": "gh" + "p_" + body,
        "huggingface": "h" + "f_" + body,
        "private-key": "-----BEGIN RSA PRIVATE" + " KEY-----",
        "email": "寄給 Jane.Doe" + "@" + "realcompany.com.tw",
        "user-path": "C:" + chr(92) + "Users" + chr(92) + "janedoe" + chr(92) + "AppData",
    }
    for kind, text in planted.items():
        hits = secret_scan.scan_text(text)
        check(f"抓到 {kind}", any(kind in h for h in hits), hits)

    print("[2] 不誤報")
    benign = [
        "api_key = sk-test-0123456789abcdefSTT",
        "Co-Authored-By: Claude <noreply@anthropic.com>",
        "alex.chen@contoso.com、mia.lin@example.com",
        r"%LOCALAPPDATA%\TeamsLiveTranslator 或 C:\Users\Public\Documents、C:\Users\<user>\AppData",
        "npm i some-pkg@1.2.3",
    ]
    for text in benign:
        hits = secret_scan.scan_text(text)
        check(f"不算問題：{text[:40]}", not hits, hits)

    print("[3] repo 追蹤的檔案")
    problems = secret_scan.scan_repo()
    check("tracked files：0 個金鑰／信箱／使用者路徑", not problems, "\n".join(problems[:20]))

    tracked = subprocess.run(["git", "ls-files"], cwd=ROOT, capture_output=True, text=True, encoding="utf-8").stdout.splitlines()
    bad = [p for p in tracked if Path(p).name == "config.json" and not p.startswith(("tests/", "tools/"))
           or Path(p).name.startswith(("learned", "marks")) and p.endswith((".json", ".jsonl"))
           or p.startswith("tests/_artifacts/")]
    check("config.json／learned／marks／測試產物都沒進 git", not bad, bad)
    gi = (ROOT / ".gitignore").read_text(encoding="utf-8")
    check(".gitignore 擋 config.json", "config.json" in gi)

    print("[4] v3.49 整個 git 歷史（刪掉的東西舊版本裡還在）")
    if not hasattr(secret_scan, "scan_history"):
        check("有 --history 掃整個歷史", False)
    else:
        import tempfile

        with tempfile.TemporaryDirectory() as td:
            repo = Path(td)

            def git(*a):
                subprocess.run(["git", "-c", "user.name=T", "-c", "user.email=t@example.com", *a], cwd=repo,
                               capture_output=True, check=True)

            git("init", "-q")
            (repo / "notes.md").write_text("contact " + "Jane.Doe" + "@" + "realcompany.com.tw\n", encoding="utf-8")
            (repo / "config.json").write_text('{"stt_api_key": "' + "gs" + "k_" + body + '"}\n', encoding="utf-8")
            git("add", "-A")
            git("commit", "-q", "-m", "first")
            (repo / "notes.md").write_text("contact alex.chen@contoso.com\n", encoding="utf-8")
            git("rm", "-q", "--cached", "config.json")
            (repo / "config.json").unlink()
            git("add", "-A")
            git("commit", "-q", "-m", "clean up; ask " + "bob" + "@" + "realcompany.com.tw")
            git("tag", "-a", "v1", "-m", "release")
            check("現在的檔案乾淨", not secret_scan.scan_repo(repo), secret_scan.scan_repo(repo))
            hist = secret_scan.scan_history(repo)
            joined = "\n".join(hist)
            check("歷史：舊版本裡的真信箱抓得到", any(h.startswith("notes.md@") and "email" in h for h in hist), hist)
            check("歷史：commit 過的 config.json 抓得到（檔名）", any(h.startswith("config.json@") and "forbidden-file" in h for h in hist), hist)
            check("歷史：config.json 裡的金鑰抓得到", any(h.startswith("config.json@") and "key/groq" in h for h in hist), hist)
            check("歷史：commit 訊息裡的信箱抓得到", any(h.startswith("commit ") and "message" in h for h in hist), hist)
            check("輸出不含找到的信箱和金鑰本身", "Jane" not in joined and "realcompany" not in joined and body not in joined, joined)
            check("example.com 的作者信箱不算問題", not any("author" in h or "tag v1" in h for h in hist), hist)
        rc = subprocess.run([sys.executable, "-I", str(ROOT / "tools" / "secret_scan.py"), "--history"], cwd=ROOT,
                            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=300)
        last = (rc.stdout.strip().splitlines() or [""])[-1]
        check("這個 repo 的整段歷史掃得完（結果寫在公開前健檢報告）", last.startswith("secret_scan --history:"), last)
        check("掃描輸出沒有任何完整信箱", not re.search(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+\.[A-Za-z]{2,}", rc.stdout), rc.stdout[-300:])

    print("ALL_SECRET_SCAN_CHECKS_PASSED" if ok else "SECRET_SCAN_CHECKS_FAILED")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
