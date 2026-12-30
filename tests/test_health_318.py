"""v3.18 Tick：會卡住畫面的查詢移到背景（app/ui_async.py）。

每一項都在「查詢故意變慢」時量畫面主執行緒的心跳（QTimer 每 50 ms 一次）：
以前（3.17）這些查詢直接在主執行緒跑，等待期間心跳是 0。
- 設定「立即檢查更新」（連不上 GitHub 實測卡 7 秒）
- 會後摘要找 AI 模型（resolve_endpoint）
- 會議助理打開時找 AI 模型
- 設定「複製診斷資訊」、診斷視窗、回報問題的診斷資訊
- 離線包按鈕文字（沒有快取時要掃整個資料夾）
"""
from __future__ import annotations

import os
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

FAILS: list[str] = []
SLOW_S = 0.8


def check(name: str, ok: bool, detail="") -> None:
    print(("  PASS  " if ok else "  FAIL  ") + name + (f"  -> {detail}" if detail != "" and not ok else (f"  ({detail})" if detail != "" else "")))
    if not ok:
        FAILS.append(name)


class Heartbeat:
    """量一段程式執行期間主執行緒處理了幾次 50 ms 計時器。"""

    def __init__(self) -> None:
        from PySide6.QtCore import QTimer

        self.n = 0
        self.t = QTimer()
        self.t.setInterval(50)
        self.t.timeout.connect(self._tick)

    def _tick(self) -> None:
        self.n += 1

    def run(self, fn):
        self.n = 0
        self.t.start()
        t0 = time.perf_counter()
        try:
            out = fn()
        finally:
            self.t.stop()
        return out, self.n, time.perf_counter() - t0


def responsive(beats: int, secs: float) -> bool:
    return secs >= SLOW_S * 0.9 and beats >= int(secs / 0.05 * 0.5)


def slow(value=None, exc: Exception | None = None):
    threads: list[str] = []

    def fn(*_a, **_k):
        threads.append(threading.current_thread().name)
        time.sleep(SLOW_S)
        if exc is not None:
            raise exc
        return value

    fn.threads = threads
    return fn


def section_helper(app) -> None:
    print("A. run_off_ui")
    from app import ui_async

    hb = Heartbeat()
    fn = slow(42)
    out, beats, secs = hb.run(lambda: ui_async.run_off_ui(fn, name="t-offload"))
    check("回傳背景結果", out == 42)
    check("在背景執行緒跑", fn.threads == ["t-offload"], fn.threads)
    check("等待期間畫面主執行緒照常處理事件", responsive(beats, secs), f"{beats} 次心跳 / {secs:.2f}s")
    try:
        ui_async.run_off_ui(slow(exc=ValueError("boom")))
        raised = None
    except ValueError as exc:
        raised = str(exc)
    check("例外原樣帶回", raised == "boom", raised)
    check("做完後不再是忙碌狀態", not ui_async.busy())
    quick = ui_async.run_off_ui(lambda: "fast")
    check("很快做完也能正常回傳（不會卡在事件迴圈）", quick == "fast")
    box = {}
    th = threading.Thread(target=lambda: box.setdefault("v", ui_async.run_off_ui(lambda: threading.current_thread().name)), name="worker-x")
    th.start()
    th.join(5)
    check("不在主執行緒時直接呼叫", box.get("v") == "worker-x", box)


def section_settings(app) -> None:
    print("B. 設定：立即檢查更新、複製診斷資訊")
    from PySide6.QtWidgets import QMessageBox

    from app import config as cfg_mod
    from app import feedback, updater
    from app import ui_overlay as uo

    shown: list[str] = []
    orig_info, orig_q = QMessageBox.information, QMessageBox.question
    QMessageBox.information = staticmethod(lambda *a, **k: shown.append(str(a[2]) if len(a) > 2 else ""))
    QMessageBox.question = staticmethod(lambda *a, **k: QMessageBox.StandardButton.No)
    orig_check, orig_diag = updater.check_for_update, feedback.build_diagnostics
    try:
        sd = uo.SettingsDialog(cfg_mod.AppConfig())
        updater.check_for_update = slow(exc=updater.UpdateCheckError("無法連線到 GitHub（ConnectTimeout）"))
        hb = Heartbeat()
        states = []
        hb.t.timeout.connect(lambda: states.append((sd.btn_check_update.isEnabled(), sd.btn_check_update.text())))
        _, beats, secs = hb.run(sd._check_update_now)
        check("連不上 GitHub 時畫面不卡", responsive(beats, secs), f"{beats} 次心跳 / {secs:.2f}s")
        check("檢查時按鈕停用並顯示「檢查中…」", bool(states) and states[0][0] is False and states[0][1] in ("檢查中…", "Checking…"), states[:2])
        check("檢查完按鈕恢復", sd.btn_check_update.isEnabled() and sd.btn_check_update.text() in ("立即檢查更新", "Check now"))
        check("連不上時照樣告訴使用者原因", shown and "ConnectTimeout" in shown[-1], shown)
        updater.check_for_update = slow(None)
        shown.clear()
        sd._check_update_now()
        check("已是最新版本時照舊提示", shown and "最新版本" in shown[-1], shown)

        feedback.build_diagnostics = slow("DIAG-TEXT")
        txt, beats, secs = hb.run(sd._diagnostics_text)
        check("複製診斷資訊：收集時畫面不卡", responsive(beats, secs) and txt == "DIAG-TEXT", f"{beats} / {secs:.2f}s / {txt!r}")
        sd.deleteLater()
    finally:
        updater.check_for_update, feedback.build_diagnostics = orig_check, orig_diag
        QMessageBox.information, QMessageBox.question = orig_info, orig_q


def section_diag_dialogs(app) -> None:
    print("C. 診斷視窗、回報問題")
    from app import config as cfg_mod
    from app import feedback
    from app import report_dialog as rd
    from app import ui_overlay as uo

    orig_read, orig_diag = uo.read_diagnostics_report, feedback.build_diagnostics
    try:
        uo.read_diagnostics_report = slow("LOG-REPORT")
        hb = Heartbeat()
        dlg, beats, secs = hb.run(lambda: uo.DiagnosticsDialog(cfg_mod.AppConfig()))
        check("診斷視窗讀 log 時畫面不卡", responsive(beats, secs), f"{beats} / {secs:.2f}s")
        check("診斷視窗內容正確", dlg._editor.toPlainText() == "LOG-REPORT")
        dlg.deleteLater()

        feedback.build_diagnostics = slow("DIAG")
        r = rd.ReportDialog(cfg_mod.AppConfig())
        r.chk_diag.setChecked(True)
        r._diag_cache = None
        txt, beats, secs = hb.run(r._diagnostics)
        check("回報問題收集診斷資訊時畫面不卡", responsive(beats, secs) and txt == "DIAG", f"{beats} / {secs:.2f}s")
        txt2, _, secs2 = hb.run(r._diagnostics)
        check("第二次用快取（不再收集）", txt2 == "DIAG" and secs2 < 0.2, f"{secs2:.2f}s")
        r.deleteLater()
    finally:
        uo.read_diagnostics_report, feedback.build_diagnostics = orig_read, orig_diag


def section_llm_lookup(app) -> None:
    print("D. 會後摘要、會議助理找 AI 模型")
    from PySide6.QtWidgets import QWidget

    from app import meeting_summary as ms
    from app import ui_overlay as uo
    from app.config import AppConfig
    from app.summary_dialog import NO_LLM_TEXT, SummaryRunner

    tmp = Path(tempfile.mkdtemp())
    tr = tmp / "t.jsonl"
    tr.write_text('{"t_start": 1700000000, "t_end": 1700000004, "original": "我們討論交付時程。", '
                  '"translation": "We discussed the schedule.", "speaker": "A", "language": "zh"}\n', encoding="utf-8")
    parent = QWidget()
    notes: list = []

    def none(c):
        time.sleep(SLOW_S)
        raise ms.SummaryUnavailable("no_llm")

    r = SummaryRunner(parent, AppConfig(), pick_file=lambda: tr, resolver=none, notify=lambda t, m, e: notes.append(m),
                      show_progress=False)
    hb = Heartbeat()
    started, beats, secs = hb.run(r.start)
    check("會後摘要找模型時畫面不卡", responsive(beats, secs), f"{beats} / {secs:.2f}s")
    check("找不到模型照舊說明怎麼設定", started is False and bool(notes) and notes[-1] == NO_LLM_TEXT, notes)

    uo.TRANSCRIPTS_DIR = tmp
    bridge = uo.OverlayBridge(AppConfig())
    a = bridge._assistant
    LOCAL = ms.SummaryEndpoint("http://127.0.0.1:1/v1", "", "qwen2.5-7b", "LM Studio：qwen2.5-7b", False)
    a._resolve = slow(LOCAL)
    problem, beats, secs = hb.run(lambda: a.enable(True))
    check("會議助理打開時找模型畫面不卡", responsive(beats, secs) and problem == "" and a.enabled, f"{beats} / {secs:.2f}s / {problem!r}")
    a.enable(False)
    bridge.cleanup() if hasattr(bridge, "cleanup") else None


def section_pack_badge(app) -> None:
    print("E. 離線包按鈕文字")
    from app import ui_overlay as uo
    from app.config import AppConfig
    from app.offline_nmt import OfflineNmtManager

    tmp = Path(tempfile.mkdtemp())
    (tmp / "pack").mkdir()
    (tmp / "pack" / "f.bin").write_bytes(b"x" * 2_000_000)
    mgr = OfflineNmtManager(base_dir=tmp)
    check("沒算過時 usage_cached() 回 None（不在這裡掃）", mgr.usage_cached() is None)
    def slow_mb():
        time.sleep(SLOW_S)
        mgr._usage_mb_cache = 1.9
        return 1.9

    def count():
        mgr._count_cache = 1
        return 1

    mgr.total_installed_mb = slow_mb
    mgr.installed_pack_count = count
    bridge = uo.OverlayBridge(AppConfig())
    bridge._offline_mgr = mgr
    t0 = time.perf_counter()
    text = bridge.offlinePackBadgeText
    took = time.perf_counter() - t0
    check("沒有快取時按鈕文字立刻回傳（掃描在背景）", took < 0.1, f"{took:.3f}s")
    check("先顯示上一次的文字", text == "📦 離線包", text)
    changed = []
    bridge.state_changed.connect(lambda: changed.append(1))
    end = time.time() + 5
    while not changed and time.time() < end:
        app.processEvents()
        time.sleep(0.02)
    check("算完通知畫面更新", bool(changed))
    check("更新後顯示包數與容量", bridge.offlinePackBadgeText == "📦 離線包 (1·2MB)", bridge.offlinePackBadgeText)
    mgr.invalidate_usage_cache()
    check("下載／刪除後快取清掉，又在背景重算", mgr.usage_cached() is None and bridge.offlinePackBadgeText == "📦 離線包 (1·2MB)")
    bridge.cleanup() if hasattr(bridge, "cleanup") else None


def section_source_icons() -> None:
    print("F. 音訊來源選單的小圖示（系統音訊＝喇叭、麥克風、Teams）")
    import re
    import subprocess

    qml = (ROOT / "app" / "qml" / "SubtitleOverlay.qml").read_text(encoding="utf-8")
    m = re.search(r"readonly property var mSources: \[(.*?)\n    \]", qml, re.S)
    rows = {v: line for line in (m.group(1).splitlines() if m else []) for v in re.findall(r'value: "(\w+)"', line)}
    bs = chr(92)  # QML 原始碼裡寫的是跳脫字碼（反斜線 u + 四位數）
    want = {"system_loopback": bs + "ue995", "microphone": bs + "ue720", "teams_process": bs + "ue716"}
    for val, code in want.items():
        check(f"{val} 有圖示 {code}", code in rows.get(val, ""), rows.get(val, ""))
    check("鎖定視窗、雙向對話維持原本的 emoji", "🎯" in rows.get("locked_window", "") and "🔁" in rows.get("two_way", ""))
    check("選單項目與目前選取都會畫圖示", qml.count("font.family: rootWin.iconFont") >= 2)
    check("不內嵌 Teams 官方 logo 圖檔", not re.search(r"teams[^\n]*\.(png|svg|ico)", qml, re.I))
    # 字型要真的有這幾個字（offscreen 看不到系統字型，用一般平台另開程序查）
    code = ("from PySide6.QtWidgets import QApplication; from PySide6.QtGui import QFont, QFontMetrics, QFontDatabase;"
            "a=QApplication([]); f=[x for x in ('Segoe Fluent Icons','Segoe MDL2 Assets') if x in QFontDatabase.families()];"
            "m=QFontMetrics(QFont(f[0])) if f else None;"
            "print(f[0] if f else '-', all(m.inFont(chr(c)) for c in (0xE995,0xE716,0xE720)) if m else False)")
    env = {k: v for k, v in os.environ.items() if k != "QT_QPA_PLATFORM"}
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, env=env, timeout=60).stdout.strip()
    check("Windows 圖示字型有這三個圖示", out.endswith("True"), out)


def main() -> None:
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    section_helper(app)
    section_settings(app)
    section_diag_dialogs(app)
    section_llm_lookup(app)
    section_pack_badge(app)
    section_source_icons()
    for _ in range(20):
        app.processEvents()
        time.sleep(0.02)
    print("ALL_HEALTH_318_PASSED" if not FAILS else f"HEALTH_318_FAILED ({len(FAILS)})")
    sys.exit(1 if FAILS else 0)


if __name__ == "__main__":
    main()
