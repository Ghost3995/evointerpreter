"""v3.70（藍圖 3.63「同事試用回饋」）：給同事的完整安裝檔＋同事傳回來的回饋怎麼算公開門檻。

公開門檻 (2) 要 3 位同事自己裝好、(3) 沒有 NVIDIA 也能用。
  A 試用摘要（app/trial_summary.py）：版本、天數、閃退、有沒有 NVIDIA、速度；效能紀錄用真的 SessionPerf 產生（#81）；
    不含會議內容、視窗標題、名字、路徑（U15）；install_id 隨機、同一台電腦不變
  B 回報包附試用摘要：一鍵「試用回饋包」不用填標題；回報視窗另存 .zip 勾了 log 也附
  C 公開門檻工具讀同事的回報包：同一台傳兩次算一台、自己的電腦不算、壞的／太大的／路徑怪的檔不讀；
    (3) 沒有 NVIDIA 偏慢的場次真的算得出來（3.49–3.69 讀錯欄位，永遠 0，#81）
  D 工作列「📤 存回報包」：真的 bridge，存到桌面、不阻塞（#70）
  E 打包：app/ 用到的每個模組都列在 launcher.py（QuickUpdate 只換 app/）；有新打包的 exe 時檢查裡面真的有
全部可在鎖螢幕跑。
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ["TLT_QUIET_NOTIFY"] = "1"
os.environ["TLT_NO_EXPLORER"] = "1"

from app import config as cfg_mod  # noqa: E402

TMP = Path(tempfile.mkdtemp(prefix="tlt370_"))
cfg_mod.USER_DATA_DIR = TMP / "user"
cfg_mod.CONFIG_PATH = TMP / "user" / "config.json"
(TMP / "user" / "logs").mkdir(parents=True)

FAILS: list = []
PASSES = 0
SECRET = "Project Kestrel budget is 42 million"  # 會議內容：絕不能進摘要
TITLE = "Weekly sync with Contoso | Microsoft Teams"  # 視窗標題


def check(name, ok, detail=""):
    global PASSES
    if ok:
        PASSES += 1
        print("  PASS  " + name)
    else:
        FAILS.append(name)
        print("  FAIL  " + name + f"  -> {str(detail)[:300]}")
    return bool(ok)


def perf_line(delay: float, n: int = 8, gpus=("AMD Radeon 610M",), asr="CPU int8", when_t=1000.0) -> dict:
    """真的 SessionPerf 產生的一場紀錄（欄位名不能照工具手寫，#81）。"""
    from app import perf_check

    t = [when_t]
    sp = perf_check.SessionPerf(clock=lambda: t[0], usage=lambda: (t[0] * 0.1, 900.0))
    for _ in range(n):
        t[0] += 5
        sp.final(delay, asr_s=delay * 0.6, mt_s=delay * 0.3)
    return sp.summary(asr_backend=asr, mt_backend="Hy-MT3", cores=8, version="3.70.0",
                      hw={"cpu_name": "AMD Ryzen 5 7535HS", "gpus": list(gpus)})


def make_logs(d: Path, perf: list, days=3, crash=False) -> Path:
    d.mkdir(parents=True, exist_ok=True)
    lines = []
    for i in range(days):
        lines += [f"2026-12-0{i + 1} 09:00:00,000 [INFO] [MainThread] tlt: Teams Live Translator start v3.70.0",
                  f"2026-12-0{i + 1} 09:00:01,000 [INFO] [MainThread] tlt: Startup: window loaded",
                  f"2026-12-0{i + 1} 09:05:00,000 [INFO] [Pipeline] tlt: final: {SECRET}",
                  f"2026-12-0{i + 1} 09:05:01,000 [INFO] [UIA] tlt: window {TITLE}"]
    (d / "translator.log").write_text("\n".join(lines) + "\n", encoding="utf-8")
    native = ["=== Session start 2026-12-02T09:00:00 pid=1 ==="]
    if crash:
        native += ["Fatal Python error: Aborted", "", "Windows fatal exception: access violation", ""]
    (d / "crash_native.log").write_text("\n".join(native) + "\n", encoding="utf-8")
    (d / "perf.jsonl").write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in perf), encoding="utf-8")
    return d


def section_summary():
    print("[A] 試用摘要：只有數字")
    from app import trial_summary as ts

    user = TMP / "pcA"
    logs = make_logs(user / "logs", [perf_line(1.2), perf_line(4.5)], days=3, crash=True)
    cfg = cfg_mod.AppConfig()
    cfg.wizard_done = True
    s = ts.build(cfg, logs, user, has_nvidia=False, app_version="3.70.0", frozen=True)
    text = ts.to_json(s)
    check("格式與版本", s["format"] == ts.FORMAT and s["app_version"] == "3.70.0" and s["installed"] is True, s)
    check("用了幾天、啟動、閃退（app/stability）", s["stability"]["days_used"] == 3 and s["stability"]["starts"] == 3
          and s["stability"]["real_crashes"] == 1, s["stability"])
    check("效能紀錄（真的 SessionPerf）：2 場、16 句、正常 1 場、偏慢 1 場",
          s["sessions"] == 2 and s["finals"] == 16 and s["sessions_ok"] == 1 and s["sessions_slow"] == 1, s)
    check("最後一場的速度與辨識引擎種類", s["last_session"].get("delay_p90") == 4.5 and s["last_session"].get("asr_engine") == "cpu",
          s["last_session"])
    check("有沒有 NVIDIA、精靈做完", s["has_nvidia"] is False and s["wizard_done"] is True, s)
    check("沒有會議內容、視窗標題（U15）", SECRET not in text and "Kestrel" not in text and "Contoso" not in text, text[:400])
    check("沒有使用者資料夾路徑", str(user) not in text and "Users" not in text, text[:400])
    i1 = s["install_id"]
    i2 = ts.install_id(user)
    i3 = ts.install_id(TMP / "pcB")
    check("install_id 是隨機 16 位十六進位、同一台不變、另一台不同",
          len(i1) == 16 and all(c in "0123456789abcdef" for c in i1) and i1 == i2 and i3 != i1, (i1, i2, i3))
    (user / ts.ID_FILE).write_text("../../etc/passwd", encoding="ascii")
    i4 = ts.install_id(user)
    check("代號檔被改壞 → 換一個新的隨機代號", i4 != "../../etc/passwd" and len(i4) == 16, i4)
    empty = ts.build(cfg_mod.AppConfig(), TMP / "nologs", TMP / "pcEmpty", has_nvidia=True, app_version="3.70.0")
    check("沒有任何紀錄的新電腦也做得出摘要", empty["sessions"] == 0 and empty["stability"]["starts"] == 0
          and empty["last_session"] == {}, empty)


def section_bundle():
    print("[B] 回報包附試用摘要")
    from app import feedback

    logs = make_logs(cfg_mod.USER_DATA_DIR / "logs", [perf_line(1.0)], days=2)
    dst = TMP / "out" / "trial.zip"
    path = feedback.save_trial_bundle(cfg_mod.AppConfig(), dst=dst, logs_dir=logs)
    with zipfile.ZipFile(path) as z:
        names = z.namelist()
        summ = json.loads(z.read("trial_summary.json").decode("utf-8")) if "trial_summary.json" in names else {}
        md = z.read("report.md").decode("utf-8") if "report.md" in names else ""
        all_text = "\n".join(z.read(n).decode("utf-8", "replace") for n in names)
    check("一鍵回報包：report.md、log、trial_summary.json", "report.md" in names and "trial_summary.json" in names
          and any(n.startswith("logs/") for n in names), names)
    check("不用填標題（標題是「回報 v版本」）", "回報 v" in md, md[:200])
    check("摘要的版本是這一版", summ.get("app_version") == cfg_mod.APP_VERSION, summ.get("app_version"))
    summ_text = json.dumps(summ, ensure_ascii=False)
    check("包裡的試用摘要沒有會議內容與視窗標題（log 本身照 U15 不記內容，遮蔽規則見 test_feedback）",
          "Kestrel" not in summ_text and "Contoso" not in summ_text and bool(all_text), summ_text[:300])
    check("預設存到桌面，檔名是「回報」", feedback.trial_bundle_path().name.startswith("EvoInterpreter-")
          and ("回報" in feedback.trial_bundle_path().name or "report" in feedback.trial_bundle_path().name),
          feedback.trial_bundle_path())

    from PySide6.QtWidgets import QApplication

    from app.report_dialog import ReportDialog

    QApplication.instance() or QApplication([])
    dlg = ReportDialog(cfg_mod.AppConfig())
    dlg.txt_title.setText("x")
    dlg._diag_cache = "- 版本：test"
    out = dlg._write_zip(TMP / "out" / "report_logs.zip")
    with zipfile.ZipFile(out) as z:
        with_logs = "trial_summary.json" in z.namelist()
    dlg.chk_logs.setChecked(False)
    out2 = dlg._write_zip(TMP / "out" / "report_nologs.zip")
    with zipfile.ZipFile(out2) as z:
        without = "trial_summary.json" in z.namelist()
    check("回報視窗另存回報包：勾了附 log → 附摘要；沒勾 → 不附", with_logs and not without, (with_logs, without))
    dlg.deleteLater()


def _zip(path: Path, summary=None, member="trial_summary.json", raw: bytes = b""):
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w") as z:
        z.writestr("report.md", "# x")
        if summary is not None:
            z.writestr(member, json.dumps(summary))
        if raw:
            z.writestr(member, raw)


def section_readiness():
    print("[C] 公開門檻工具讀同事的回報包")
    from app import trial_summary as ts
    import public_readiness as pr

    folder = TMP / "colleagues"
    cfg = cfg_mod.AppConfig()

    def pc(name, nvidia, perf, days=2, crash=False):
        u = TMP / "pcs" / name
        return ts.build(cfg, make_logs(u / "logs", perf, days=days, crash=crash), u, has_nvidia=nvidia, app_version="3.70.0")

    a = pc("amy", False, [perf_line(1.1), perf_line(1.4)])  # 沒有 NVIDIA、正常
    b = pc("ben", False, [perf_line(4.2)], crash=True)  # 沒有 NVIDIA、偏慢
    c = pc("cat", True, [perf_line(0.7, gpus=("NVIDIA GeForce RTX 3060",), asr="CUDA float16")])
    d = pc("dan", None, [], days=1)  # 裝好、開過，還沒翻過
    mine = pc("me", True, [perf_line(0.6, gpus=("NVIDIA GeForce RTX 4070",))], days=5)
    _zip(folder / "amy_1.zip", a)
    a2 = dict(a, stability=dict(a["stability"], starts=a["stability"]["starts"] + 4), finals=a["finals"] + 10)
    _zip(folder / "amy_2.zip", a2)
    _zip(folder / "ben.zip", b)
    _zip(folder / "cat.zip", c)
    _zip(folder / "dan.zip", d)
    _zip(folder / "mine.zip", mine)
    (folder / "cat_summary.json").write_text(json.dumps(c), encoding="utf-8")  # 解開的摘要檔也讀（同一台）
    (folder / "broken.zip").write_bytes(b"PK\x03\x04 not a zip")
    _zip(folder / "path.zip", dict(a, install_id="0123456789abcdef"), member="../trial_summary.json")
    _zip(folder / "huge.zip", raw=b"{" + b" " * (ts.MAX_MEMBER_BYTES + 10) + b"}")
    _zip(folder / "other.zip", {"format": "something-else", "install_id": "fedcba9876543210"})
    _zip(folder / "badid.zip", dict(a, install_id="not-an-id"))
    (folder / "notes.txt").write_text("hi", encoding="utf-8")

    pcs = ts.collect_folder(folder)
    check("同一台傳兩次算一台、解開的摘要也算同一台；壞的、太大、路徑怪、格式不對、代號不對的都不讀",
          sorted(pcs) == sorted({a["install_id"], b["install_id"], c["install_id"], d["install_id"], mine["install_id"]}),
          sorted(pcs))
    check("同一台取最新的一份（啟動次數多的）", pcs[a["install_id"]]["finals"] == a2["finals"], pcs[a["install_id"]].get("finals"))
    n = ts.colleague_numbers(pcs, own_ids=[mine["install_id"]])
    check("自己的電腦不算同事：4 台、自己的 1 台略過", n["pcs"] == 4 and n["own_pcs_skipped"] == 1, n)
    check("(2) 裝好 4 台、開始翻譯 3 台", n["installed"] == 4 and n["translated"] == 3, n)
    check("(3) 沒有 NVIDIA 2 台：正常 1 台、只有偏慢 1 台", n["no_nvidia"] == 2 and n["no_nvidia_ok"] == 1 and n["no_nvidia_slow"] == 1, n)
    check("同事電腦真的閃退共 1 次", n["crashes"] == 1, n)

    logs = make_logs(TMP / "devlogs", [perf_line(0.8, gpus=("NVIDIA GeForce RTX 4070",)), perf_line(1.5), perf_line(3.6)])
    r = pr.report(logs, folder, [mine["install_id"]])
    check("報告 (2)：3 台開始翻譯 → 達到 3 位（「不用幫忙」要使用者確認）", r["c2_colleagues"]["translated"] == 3
          and "要你確認" in r["c2_colleagues"]["verdict"], r["c2_colleagues"]["verdict"])
    check("報告 (3)：這台的效能紀錄沒有 NVIDIA 偏慢的場次算得出來（#81：以前永遠 0）",
          r["c3_no_nvidia"]["no_nvidia_sessions"] == 2 and r["c3_no_nvidia"]["slow"] == 1, r["c3_no_nvidia"])
    check("報告 (3)：同事沒有 NVIDIA 的電腦寫進結果", r["c3_no_nvidia"].get("colleague_pcs") == 2
          and "同事沒有 NVIDIA 的電腦 2 台" in r["c3_no_nvidia"]["verdict"], r["c3_no_nvidia"]["verdict"])
    md = pr.markdown(r)
    check("報告表格有每台同事電腦一列（只有代號前 6 碼，沒有名字）", md.count("| 3.70.0 |") == 4 and "amy" not in md
          and mine["install_id"][:6] not in md, md[-800:])
    r0 = pr.report(logs, None, [])
    check("沒給資料夾：(2) 照舊寫「要你回報」", "要你回報" in r0["c2_colleagues"]["verdict"], r0["c2_colleagues"])
    check("命令列 --colleagues 的資料夾不會被當成 logs 資料夾", _cli_ok(folder, logs), "")


def _cli_ok(folder: Path, logs: Path) -> bool:
    import subprocess

    p = subprocess.run([sys.executable, "-I", str(ROOT / "tools" / "public_readiness.py"), str(logs), "--colleagues", str(folder),
                        "--json"], capture_output=True, text=True, encoding="utf-8", timeout=300)
    try:
        r = json.loads(p.stdout)
    except ValueError:
        print(p.stderr[-500:])
        return False
    return r.get("logs") == "指定的 logs" and r["c2_colleagues"].get("pcs", 0) >= 4


def section_tray():
    print("[D] 工作列「📤 存回報包」（真的 bridge）")
    from PySide6.QtGui import QAction
    from PySide6.QtWidgets import QApplication, QMessageBox

    from app import feedback
    from app import hotkeys as hk
    from app import ui_overlay as ui

    app = QApplication.instance() or QApplication([])
    cfg = cfg_mod.AppConfig()
    cfg.hotkeys = {a: "" for a in hk.DEFAULT_HOTKEYS}
    engine, bridge = ui.create_overlay_engine(app, cfg)
    dst = TMP / "desktop" / "EvoInterpreter-回報-test.zip"
    saved = feedback.trial_bundle_path
    feedback.trial_bundle_path = lambda: dst
    try:
        act = bridge.findChild(QAction, "trayTrialBundle")
        check("工作列選單有「📤 存回報包」", act is not None and "回報包" in act.text(), act and act.text())
        if act is not None:
            act.trigger()
        app.processEvents()
        check("按了就存到桌面（不用填任何東西）", dst.exists(), dst)
        box = getattr(bridge, "_trial_box", None)
        check("存好顯示怎麼傳的訊息，而且不阻塞（open，不是 exec，#70）", isinstance(box, QMessageBox) and box.isVisible()
              and "GitHub" in box.text(), box and box.text())
        if dst.exists():
            with zipfile.ZipFile(dst) as z:
                check("包裡有試用摘要", "trial_summary.json" in z.namelist(), z.namelist())
        if box is not None:
            box.close()
        en = __import__("app.i18n", fromlist=["t"])
        en.set_language("en")
        try:
            t1 = en.t(act.text())
            t2 = en.t(feedback.HOW_TO_SEND)
        finally:
            en.set_language("zh")
        check("英文介面：選單和訊息都有英文（沒有中文字）", not any("\u4e00" <= ch <= "\u9fff" for ch in t1 + t2) and "GitHub" in t2, (t1, t2))
    finally:
        feedback.trial_bundle_path = saved
        bridge.cleanup()
        del engine
        bridge.deleteLater()
        app.processEvents()


# 在 Windows 是另外一個 .pyd 檔、在 Linux 卻內建的模組：不寫死的話，在 Linux 跑這一項會漏看（阿拉伯文那次就漏了 unicodedata）
WINDOWS_PYD = frozenset({"pyexpat", "select", "unicodedata", "winsound"})


def app_imports() -> set:
    import ast

    std = sys.stdlib_module_names
    mods = set()
    for p in (ROOT / "app").glob("*.py"):
        for n in ast.walk(ast.parse(p.read_text(encoding="utf-8"))):
            if isinstance(n, ast.Import):
                mods |= {a.name for a in n.names}
            elif isinstance(n, ast.ImportFrom) and n.module and n.level == 0:
                mods.add(n.module)
    keep = set()
    for m in mods:
        top = m.split(".")[0]
        if top == "app" or (top not in WINDOWS_PYD and (m in sys.builtin_module_names or top in sys.builtin_module_names)):
            continue
        if top in std and top.startswith("_"):
            continue
        keep.add(m)
    return keep


def section_packaging():
    print("[E] 打包：app/ 用到的模組都會收進安裝檔")
    import ast

    tree = ast.parse((ROOT / "launcher.py").read_text(encoding="utf-8"))
    listed = set()
    for n in ast.walk(tree):
        if isinstance(n, ast.If) and isinstance(n.test, ast.Constant) and n.test.value is False:
            for m in ast.walk(n):
                if isinstance(m, ast.Import):
                    listed |= {a.name for a in m.names}
                elif isinstance(m, ast.ImportFrom) and m.module:
                    listed |= {f"{m.module}.{a.name}" for a in m.names} | {m.module}
    need = app_imports()
    missing = sorted(m for m in need if m not in listed and not (m.split(".")[0] == "xml" and "etree" in m))
    check("launcher.py 的打包清單列了 app/ 用到的每個模組（內建在 python311.dll 的除外）", not missing, missing)
    exe = ROOT / "dist" / "EvoInterpreter" / "EvoInterpreter.exe"
    if not exe.exists() or exe.stat().st_mtime < (ROOT / "launcher.py").stat().st_mtime:
        print("  SKIP  沒有比 launcher.py 新的打包（發版時做完整安裝檔後會檢查）")
        return
    try:
        from PyInstaller.archive.readers import CArchiveReader
    except ImportError:
        print("  SKIP  沒有 PyInstaller")
        return
    r = CArchiveReader(str(exe))
    pyz = r.open_embedded_archive(next(n for n in r.toc if n.upper().startswith("PYZ")))
    have = set(pyz.toc) | set(r.toc)  # struct 等開機用的模組在 exe 本身的封存裡
    base = exe.parent / "_internal" / "base_library.zip"
    if base.exists():
        have |= {n[:-4].replace("/", ".").removesuffix(".__init__") for n in zipfile.ZipFile(base).namelist() if n.endswith(".pyc")}
    pyd = {p.name.split(".")[0] for p in (exe.parent / "_internal").glob("*.pyd")}
    lost = sorted(m for m in need if m not in have and m.split(".")[0] not in pyd
                  and not (m.split(".")[0] == "xml" and "etree" in m) and not m.startswith("PySide6"))
    check("打包好的程式裡真的有這些模組", not lost, lost)
    check("打包好的程式裡沒有 app（app/ 放在外面給 QuickUpdate 換）", not any(m == "app" or m.startswith("app.") for m in have),
          [m for m in have if m.startswith("app")][:5])


def main() -> int:
    section_summary()
    section_bundle()
    section_readiness()
    section_tray()
    section_packaging()
    print(f"\npassed {PASSES}, failed {len(FAILS)}")
    if FAILS:
        print("SOME_V370_FAILED")
        return 1
    print("ALL_V370_PASSED")
    return 0


if __name__ == "__main__":
    sys.exit(main())
