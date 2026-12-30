# -*- coding: utf-8 -*-
"""v4.0.5：4.x 更新 4.x，新版開不起來就自動退回上一版（#125）。鎖螢幕可跑：不執行安裝程式、不開看得到的視窗、不連網路。

A 安裝程式：先把上一版移到旁邊 → 安裝 → 確認開得起來 → 才刪上一版；任何一步沒過都放回去
B 退回以後，上一版重新打開時說一次
C 說明的字 10 種語言都有
D 新版少了檔案或卡住時，檢查一定會結束、算沒過（#126）

真的安裝（成功、開不起來、裝到一半失敗、裝到一半斷電）在 installer/test_install_isolated.ps1 的 -Kind Update*，打包後跑。
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ["TLT_QUIET_NOTIFY"] = "1"
ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "tests")]
TMP = Path(tempfile.mkdtemp(prefix="ei405_"))

from app import diagnostics, i18n  # noqa: E402
from app.config import APP_VERSION, AppConfig  # noqa: E402

PASSES = 0
FAILS: list = []


def check(name: str, ok: bool, info=None) -> None:
    global PASSES
    if ok:
        PASSES += 1
        print(f"  ok   {name}")
    else:
        FAILS.append(name)
        print(f"  FAIL {name}: {info}")


def _block(src: str, start: str) -> str:
    """一個 Pascal 程序的內容（到第一個在行首的 end;）。"""
    s = src[src.index(start):]
    return s[:s.index("\nend;")]


def section_a():
    print("[A] 安裝程式的順序")
    iss = (ROOT / "installer" / "setup.iss").read_text(encoding="utf-8-sig").replace("\r\n", "\n")
    prep = _block(iss, "function PrepareToInstall(")
    order = [prep.index(x) for x in ("CloseRunning(TargetDir)", "BackupMarker) then", "RestorePrevious(TargetDir)", "HadNew := FileExists", "SetPreviousAside(TargetDir)")]
    check("A1 動手前：關掉程式 → 上次中斷的先放回去 → 上一版移到旁邊", order == sorted(order), order)
    check("A2 移不開就不裝，說明原因", prep.count("Result := FilesInUse()") == 2)
    aside = _block(iss, "function SetPreviousAside(")
    check("A3 先寫下 restore.txt 才開始移（中途斷電認得出來）", aside.index("SaveStringToFile(") < aside.index("Result := MoveItem("))
    check("A4 移到一半失敗：馬上放回去", aside.rstrip().endswith("RestorePrevious(Dir);"))
    run = _block(iss, "procedure CurStepChanged(")
    order = [run.index(x) for x in ("CheckFailed := not NewVersionStarts()", "if CheckFailed then\n    Exit;", "DropPrevious()", "AllDone := True", "StartApp(")]
    check("A5 新版開得起來才刪掉上一版", order == sorted(order), order)
    check("A6 有上一版（3.x 或 4.x）就一定檢查", "if (OldDir <> '') or (BackupDir <> '') then\n    CheckFailed := not NewVersionStarts();" in run)
    end = _block(iss, "procedure DeinitializeSetup(")
    order = [end.index(x) for x in ("if AllDone or not RunningClosed then", "LeaveNote()", "RestorePrevious(BackupDir)", "StartApp(AppDir")]
    check("A7 沒裝成（開不起來、失敗、取消）：放回去再打開", order == sorted(order), order)
    check("A8 從 4.x 更新的不會開成舊的 3.x", re.search(r"= 1 then\s+begin[^;]+StartApp\(OldDir[^;]+;\s+end\s+else if PreviousUsable\(AppDir\) then\s+StartApp\(AppDir", end) is not None, end[-600:])
    back = _block(iss, "function RestorePrevious(")
    order = [back.index(x) for x in ("MoveItem(Backup", "uninstall.reg", "DeleteFile(Backup + '\\' + BackupMarker)", "DelTree(Backup")]
    check("A9 全部放回去才拿掉 restore.txt（沒做完下次再做）", order == sorted(order), order)
    own = set(re.findall(r"^    \d: Result := '([^']+)';", _block(iss, "function OwnItem("), re.M))
    top = {m or "_internal" for m in re.findall(r'^Source: "[^"]*?([^"\\*]*)"; DestDir: "\{app\}"; Flags', iss, re.M)}
    top |= set(re.findall(r'DestDir: "\{app\}"; DestName: "([^"]+)"', iss))
    check("A10 安裝檔放在最上層的每個檔案都在清單裡", {"{#MyAppExeName}", "_internal", "unins000.exe", "unins000.dat"} | top <= own, (sorted(top), sorted(own)))
    dist = ROOT / "dist" / "EvoInterpreter"
    if dist.is_dir():
        check("A11 打包資料夾最上層只有 exe 和 _internal", {p.name for p in dist.iterdir()} == {"EvoInterpreter.exe", "_internal"}, [p.name for p in dist.iterdir()])
    check("A12 移除時不留下放在旁邊的上一版", re.search(r"\[UninstallDelete\][^\[]*_previous[^\[]*_remove_", iss) is not None)


def section_d():
    print("[D] 檢查一定會結束")
    fake = TMP / "fake"
    (fake / "PySide6").mkdir(parents=True)
    (fake / "PySide6" / "__init__.py").write_text("", encoding="utf-8")
    core = fake / "PySide6" / "QtQuick.py"  # app.entry 第一個載入的
    temp = TMP / "temp"
    temp.mkdir()
    env = dict(os.environ, PYTHONPATH=str(fake), TEMP=str(temp), TMP=str(temp), LOCALAPPDATA=str(TMP / "lad"))
    cmd = [sys.executable, str(ROOT / "launcher.py"), "--install-check"]
    core.write_text("raise ImportError('DLL load failed while importing QtQuick')\n", encoding="utf-8")
    r = subprocess.run(cmd, env=env, capture_output=True, timeout=100)
    check("D1 核心元件載不進來：回報沒過，不丟錯誤視窗", r.returncode == 3 and b"Traceback" not in r.stderr, (r.returncode, r.stderr[-300:]))
    core.write_text("import time\ntime.sleep(600)\n", encoding="utf-8")
    t0 = time.monotonic()
    r = subprocess.run(cmd, env=dict(env, EI_TEST_CHECK_LIMIT="3"), capture_output=True, timeout=100)
    check("D2 載入時卡住：到時間自己結束", r.returncode == 21 and time.monotonic() - t0 < 30, (r.returncode, time.monotonic() - t0))
    check("D3 兩種都把暫存資料夾清掉", not list(temp.glob("ei_check_*")), list(temp.iterdir()))
    script = ROOT / "installer" / "check_start.ps1"

    def ask(code: str, limit: int = 60) -> tuple:
        py = TMP / "stand_in.py"
        py.write_text(code, encoding="utf-8")
        t = time.monotonic()
        res = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(script),
                              "-Exe", sys.executable, "-Arguments", f'"{py}"', "-LimitSeconds", str(limit)], capture_output=True, timeout=100)
        return res.returncode, time.monotonic() - t

    got = [ask(f"raise SystemExit({n})")[0] for n in (0, 2)]
    check("D4 安裝程式問得到結果（100＋結束代碼）", got == [100, 102], got)
    pid = TMP / "pid.txt"
    rc, took = ask(f"import os, time\nopen({str(pid)!r}, 'w').write(str(os.getpid()))\ntime.sleep(600)\n", limit=5)
    import psutil

    check("D5 一直不結束：到時間就關掉、算沒過", rc == 190 and took < 40 and not psutil.pid_exists(int(pid.read_text())), (rc, took))
    rc = subprocess.run(["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script), "-Exe", str(TMP / "none.exe")], capture_output=True, timeout=60).returncode
    check("D6 程式不見了：指令檔回 192", rc == 192, rc)
    limited = TMP / "limited.ps1"  # 有些公司的政策會讓 PowerShell 進受限模式，指令檔開不了任何程式
    limited.write_text(f"$ExecutionContext.SessionState.LanguageMode = 'ConstrainedLanguage'\n& '{script}' -Exe '{sys.executable}' -Arguments '--version'\nexit $LASTEXITCODE\n", encoding="utf-8-sig")
    rc = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(limited)], capture_output=True, timeout=60).returncode
    check("D9 PowerShell 受限模式：好的程式也問不到，回 192", rc == 192, rc)
    iss = (ROOT / "installer" / "setup.iss").read_text(encoding="utf-8-sig").replace("\r\n", "\n")
    body = _block(iss, "function NewVersionStarts(")
    check("D7 安裝程式用限時的方式問，只有 0 算過", "check_start.ps1" in body and body.index("check_start.ps1") < body.index("'--install-check'") and body.rstrip().endswith("Result := ResultCode = 0;"))
    check("D10 192 不當成新版壞掉，改成直接問", "if (ResultCode >= 100) and (ResultCode <> 192) then\n    ResultCode := ResultCode - 100\n  else if not (FileExists(" in body
          and "  else if not Exec(ExpandConstant('{app}\\{#MyAppExeName}'), '--install-check'" in body)
    direct = body[body.index("ResultCode := ResultCode - 100"):body.index("'--install-check'")]
    names = re.findall(r"_internal\\([\w.]+)'", direct)
    check("D11 直接問之前先看關鍵檔案在不在", sorted(names) == ["base_library.zip", "python311.dll", "vcruntime140.dll"] and f"python{sys.version_info[0]}{sys.version_info[1]}.dll" in names
          and "ResultCode := -1\n" in direct and all(f'#ifnexist "..\\dist\\EvoInterpreter\\_internal\\{n}"' in iss for n in names), names)
    lim = [float(re.search(p, (ROOT / f).read_text(encoding="utf-8-sig")).group(1)) for f, p in (("launcher.py", r"INSTALL_CHECK_LIMIT_S = ([\d.]+)"), ("installer/check_start.ps1", r"LimitSeconds = (\d+)"))]
    check("D8 程式自己先結束，外面的上限比較晚", lim[0] + 10 < lim[1], lim)


def section_b():
    print("[B] 退回後說一次")
    from PySide6.QtWidgets import QApplication

    from app.ui_overlay import OverlayBridge

    note = TMP / "update_failed.txt"
    note.write_text("9.8.7", encoding="ascii")
    check("B1 讀得到沒裝成的版本", diagnostics.take_failed_update(note) == "9.8.7")
    check("B2 只說一次", not note.exists() and diagnostics.take_failed_update(note) == "")
    note.write_text(APP_VERSION, encoding="ascii")
    check("B3 後來自己裝成功了就不說", diagnostics.take_failed_update(note) == "" and not note.exists())
    note.write_text("<b>x</b> 1.2", encoding="ascii")
    check("B4 不是版本號就不顯示", diagnostics.take_failed_update(note) == "" and not note.exists())
    iss = (ROOT / "installer" / "setup.iss").read_text(encoding="utf-8-sig")
    check("B5 安裝程式和 App 用同一個檔名", "'\\logs\\update_failed.txt'" in iss and diagnostics.UPDATE_FAILED_NOTE.name == "update_failed.txt")
    app = QApplication.instance() or QApplication([])
    b = OverlayBridge(AppConfig())
    b.notify_update_failed("")
    check("B6 平常不提", b._notice is None, b._notice)
    b.notify_update_failed("9.8.7")
    check("B7 主畫面說更新沒成功、現在是哪一版", b._notice and "9.8.7" in b.noticeText and APP_VERSION in b.noticeText, b._notice)
    check("B8 只有「知道了」", b.noticeAction == "" and b.NOTICE_DISMISS["update_failed"] == "知道了", b.noticeAction)
    keep = i18n.language()
    try:
        texts = {}
        for lang in i18n.LANGS:
            i18n.set_language(lang)
            texts[lang] = b.noticeText
        zh = {k: v for k, v in texts.items() if k.startswith("zh")}
        rest = {k: v for k, v in texts.items() if k not in zh}
        check("C1 每種語言都翻好、版本號都在", len(rest) == 10 and len(set(rest.values())) == 10
              and all("9.8.7" in v and APP_VERSION in v and "更新到" not in v for v in rest.values()), texts)
    finally:
        i18n.set_language(keep)
    b.dismissNotice()
    check("B9 按了就收起來", b._notice is None, b._notice)
    b.deleteLater()
    app.processEvents()
    entry = (ROOT / "app" / "entry.py").read_text(encoding="utf-8")
    check("B10 啟動時會去看", "bridge.notify_update_failed(_diag.take_failed_update())" in entry)


def main() -> int:
    for fn in (section_a, section_b, section_d):
        try:
            fn()
        except Exception as exc:  # noqa: BLE001 — 舊版沒有這些，也要算失敗而不是中斷
            import traceback

            traceback.print_exc()
            check(f"{fn.__name__} 跑完", False, repr(exc))
    print(f"\n{PASSES} passed, {len(FAILS)} failed")
    print("ALL_V405_PASSED" if not FAILS else f"V405_FAILED: {FAILS}")
    sys.stdout.flush()
    return 1 if FAILS else 0


if __name__ == "__main__":
    import quick_exit  # 直接結束行程，不跑 DLL 收尾

    rc = main()
    shutil.rmtree(TMP, ignore_errors=True)
    quick_exit.end_process(rc)
