"""回報機制回歸測試：遮蔽、GitHub 網址長度、回報包內容、回報視窗、實機 log 不外洩。

執行：.\\.venv\\Scripts\\python.exe tests\\test_feedback.py
"""
import os
import re
import sys
import tempfile
import zipfile
from pathlib import Path
from urllib.parse import parse_qs, urlparse

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app import feedback  # noqa: E402
from app.config import AppConfig  # noqa: E402


def has_word(text, word):
    """以完整單字比對（避免 ROG 誤中 Programs 這類子字串）。"""
    return bool(word) and re.search(r"(?<![A-Za-z0-9])" + re.escape(word) + r"(?![A-Za-z0-9])", text, re.I) is not None


def check(name, cond, detail=""):
    print(f"  {'PASS' if cond else 'FAIL'}  {name}{('  -> ' + str(detail)[:200]) if detail and not cond else ''}")
    return bool(cond)


def main() -> int:
    ok = True
    user = os.environ.get("USERNAME", "")
    pc = os.environ.get("COMPUTERNAME", "")
    print("[sanitize]")
    raw = "\n".join(
        [
            r'File "C:\Users\%s\AppData\Local\Programs\TeamsLiveTranslator\_internal\app\pipeline.py", line 3' % (user or "alice"),
            "/c/Users/%s/AI/x.py" % (user or "alice"),
            "Rate limit reached in organization `org_00example00example00example00` key sk-ABCDEF1234567890abcd",
            'header Authorization: Bearer eyJhbGciOiJIUzI1NiJ9.abc.def and "api_key": "gsk_123456789012345678"',
            "contact me at someone.name@example.co for details",
            "tlt.ui: Restored last source (exact): chrome.exe | Secret Board Meeting - YouTube - Google Chrome",
            "Final translation queue full; dropped utterance 42: our revenue target is ten million",
            "🎯 已自動鎖回上次來源（同一視窗）：私人會議",
            f"host {pc} user {user}",
        ]
    )
    out = feedback.sanitize_text(raw)
    leaks = [s for s in ("org_00example", "sk-ABCDEF", "eyJhbGci", "gsk_1234", "someone.name@", "Secret Board", "revenue target", "私人會議") if s in out]
    ok &= check("keys / org id / bearer / email / titles / speech masked", not leaks, leaks)
    if user:
        ok &= check("Windows username masked everywhere", not has_word(out, user), out)
    if pc:
        ok &= check("computer name masked", not has_word(out, pc))
    ok &= check("paths keep structure", r"C:\Users\<user>\AppData" in out and "/c/Users/<user>/AI" in out, out.splitlines()[:2])
    ok &= check("non-sensitive text untouched", feedback.sanitize_text("Pipeline stopped (aborted=True).") == "Pipeline stopped (aborted=True).")

    print("[issue url]")
    body = "中文描述" * 3000
    url = feedback.issue_url("標題", body, repo="owner/repo")
    q = parse_qs(urlparse(url).query)
    ok &= check("long CJK body fits URL limit", len(url) <= 7500 and q["body"][0].endswith("完整 log 請見回報包 .zip）"), len(url))
    ok &= check("short body unchanged", parse_qs(urlparse(feedback.issue_url("t", "短內容", repo="o/r")).query)["body"][0] == "短內容")
    ok &= check("no repo -> empty", feedback.issue_url("t", "b", repo="") == "")

    print("[report markdown + bundle]")
    logs = {"translator.log": "2026-12-03 13:13:20 [WARNING] [X] tlt.translator: Online translator google_gtx failed after 5.0s\nINFO line"}
    md = feedback.build_report_markdown("bug", "翻譯停止", "電影模式下停止", "line: abc", "- 版本：x", logs, ["a.png"], full_logs=True)
    ok &= check("markdown has all sections", all(s in md for s in ("# [錯誤回報] 翻譯停止", "## 描述", "## 聯絡方式", "## 診斷資訊", "## 附件", "## translator.log")), md[:120])
    short = feedback.build_report_markdown("idea", "t", "d", "", "", logs, [], full_logs=False)
    ok &= check("issue body only keeps warnings/errors", "Online translator google_gtx failed" in short and "INFO line" not in short)
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        z = feedback.write_bundle(tmp / "r.zip", md, logs, [("shot 1.png", b"\x89PNG fake")])
        with zipfile.ZipFile(z) as zf:
            names = zf.namelist()
        ok &= check("bundle layout", names == ["report.md", "logs/translator.txt", "screenshots/01_shot_1.png"], names)

        ld = tmp / "logs"
        ld.mkdir()
        (ld / "translator.log").write_text("line with sk-ABCDEFGHIJKLMNOPQRST and C:\\Users\\bob\\x\n" * 5, encoding="utf-8")
        (tmp / "self_test.log").write_text("app_version=3.3.1\n", encoding="utf-8")
        got = feedback.collect_logs(ld)
        ok &= check("collect_logs masks file content", "sk-ABC" not in got["translator.log"] and "<user>" in got["translator.log"] and "self_test.log" in got, list(got))

    print("[dialog]")
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication(sys.argv)
    from app.report_dialog import ReportDialog

    cfg = AppConfig()
    dlg = ReportDialog(cfg)
    dlg.txt_title.setText("測試標題")
    dlg.txt_desc.setPlainText("測試描述")
    dlg._images.append(("x.png", b"\x89PNG"))
    with tempfile.TemporaryDirectory() as tmp:
        z = dlg._write_zip(Path(tmp) / "d.zip")
        with zipfile.ZipFile(z) as zf:
            rep = zf.read("report.md").decode("utf-8")
            zip_names = zf.namelist()
        ok &= check("dialog builds bundle with report + screenshot", "測試標題" in rep and "screenshots/01_x.png" in zip_names)
        ok &= check("dialog diagnostics attached", "## 診斷資訊" in rep and "EvoInterpreter v" in rep)
        dlg.chk_diag.setChecked(False)
        dlg.chk_logs.setChecked(False)
        rep2 = dlg._markdown(full_logs=True)
        ok &= check("unchecked diagnostics/logs are left out", "## 診斷資訊" not in rep2 and ".log（" not in rep2)
    # v3.24.1：專案沒公開時按「在 GitHub 送出」只看到 404 → 按鈕上方有說明。v4.0.3：專案會公開，改說「需要帳號、任何人都看得到、先看預覽」
    hint = getattr(dlg, "lbl_github_hint", None)
    ok &= check("GitHub 404 說明：回報視窗上有這行字", hint is not None)
    if hint is not None:
        txt = hint.text()
        ok &= check("GitHub 404 說明：講到要帳號、任何人都看得到、先預覽、怎麼附回報包", all(k in txt for k in ("GitHub 帳號", "任何人都看得到", "預覽內容", ".zip")), txt)
        ok &= check("GitHub 404 說明：跟著「在 GitHub 送出」按鈕一起顯示／隱藏", hint.isHidden() == dlg.btn_github.isHidden())
        ok &= check("GitHub 404 說明：會換行（窄視窗不被切）", hint.wordWrap())
        lay = dlg.layout()
        idx = {lay.itemAt(i).widget(): i for i in range(lay.count()) if lay.itemAt(i).widget() is not None}
        btn_row = next((i for i in range(lay.count()) if lay.itemAt(i).layout() is not None
                        and lay.itemAt(i).layout().indexOf(dlg.btn_github) >= 0), -1)
        ok &= check("GitHub 404 說明：就在按鈕那一列的正上方", hint in idx and btn_row == idx[hint] + 1, (idx.get(hint), btn_row))
        from app import i18n

        en = i18n.en_map().get(txt, "")
        ok &= check("GitHub 404 說明：英文介面有翻譯", "account" in en and "Anyone can see" in en and not i18n.has_cjk(en), en)
        ok &= check("GitHub 按鈕的提示也講到需要帳號", "帳號" in dlg.btn_github.toolTip(), dlg.btn_github.toolTip())
    dlg.deleteLater()
    app.processEvents()

    print("[this machine: real logs]")
    packaged = Path(os.environ.get("LOCALAPPDATA", "")) / "TeamsLiveTranslator" / "logs"
    real = feedback.collect_logs(packaged if packaged.is_dir() else None)
    blob = "\n".join(real.values())
    if not blob:
        print("  SKIP  no packaged logs found")
    else:
        leaked = [s for s in (user, pc) if s and len(s) >= 3 and has_word(blob, s)]
        ok &= check(f"real logs ({', '.join(real)}) contain no username / PC name", not leaked, leaked)
        ok &= check("real logs contain no Users\\<name> path", "Users\\" + user not in blob and "Users/" + user not in blob)

    print("ALL_FEEDBACK_CHECKS_PASSED" if ok else "FEEDBACK_CHECKS_FAILED")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
