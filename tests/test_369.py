"""v3.69 公開門檻總驗收（不公開）（藍圖 3.69：「更新 5 個公開門檻的證據、全套回歸、bug 清單反思；
有感改善：「關於」頁看得到這台電腦的穩定紀錄」）。

  A 穩定紀錄的計算（app/stability.py）：哪幾天有用、啟動、沒有正常結束、真的閃退（一場只算一次，Windows 自己處理掉的不算）、
    自動恢復；輪替留下的舊 log 也算；不讀會議內容（U15）
  B 「關於與支持」頁顯示這台的穩定紀錄：在背景讀 log（不卡畫面），英文介面有翻
  C tools/public_readiness.py 用同一份計算；bug 清單反思（照缺哪一層、每天幾筆）
  D 歷史裡 3.64 測試的假金鑰不算問題，但真的像金鑰的照樣抓
全部可在鎖螢幕跑。
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ["TLT_QUIET_NOTIFY"] = "1"

from app import config as cfg_mod  # noqa: E402

TMP = Path(tempfile.mkdtemp(prefix="tlt369_"))
cfg_mod.USER_DATA_DIR = TMP / "user"
cfg_mod.CONFIG_PATH = TMP / "user" / "config.json"
(TMP / "user").mkdir(parents=True)

FAILS: list = []
PASSES = 0
SECRET_TALK = "Kestrel 專案的交期改到三月"  # 會議內容：絕不能出現在結果裡


def check(name, ok, detail=""):
    global PASSES
    if ok:
        PASSES += 1
        print("  PASS  " + name)
    else:
        FAILS.append(name)
        print("  FAIL  " + name + f"  -> {str(detail)[:300]}")
    return bool(ok)


def make_logs(d: Path) -> Path:
    d.mkdir(parents=True, exist_ok=True)

    def ln(day, msg):
        return f"{day} 09:00:00,000 [INFO] [MainThread] tlt.entry: {msg}\n"

    (d / "translator.log.1").write_text(
        ln("2026-11-28", "Teams Live Translator start") + ln("2026-11-28", "Startup: window loaded 1.9 s after process start")
        + ln("2026-11-29", "Startup: ready to translate 5.5 s") + ln("2026-11-29", "Startup: window loaded 2.0 s after process start")
        + ln("2026-11-29", "Previous run did not end normally"), encoding="utf-8")
    (d / "translator.log").write_text(
        ln("2026-11-30", "Teams Live Translator start") + ln("2026-11-30", "Startup: window loaded 1.9 s after process start")
        + ln("2026-11-30", "Final: " + SECRET_TALK) + ln("2026-12-02", "Teams Live Translator start")
        + ln("2026-12-02", "Startup: window loaded 1.8 s after process start") + "a line without a date\n", encoding="utf-8")
    (d / "crash_native.log").write_text(
        "=== Session start 2026-11-29 09:00:00 ===\nWindows fatal exception: code 0x8001010d\n\nThread 0x1 (most recent call first):\n"
        "  File \"x.py\", line 1 in exec\n"
        "=== Session start 2026-12-01 10:00:00 ===\nWindows fatal exception: access violation\n\nThread 0x1:\n  File \"y.py\", line 2\n"
        "Windows fatal exception: access violation\n", encoding="utf-8")
    (d / "recovery.jsonl").write_text("\n".join(json.dumps({"t": "2026-11-30T10:00", "kind": "device", "seconds": 2}) for _ in range(3))
                                      + "\n", encoding="utf-8")
    return d


def section_a():
    print("[A] 穩定紀錄的計算")
    try:
        from app import stability
    except ImportError as e:
        check("app.stability", False, e)
        return
    logs = make_logs(TMP / "logs")
    r = stability.collect(logs)
    check("有用的天數：4 天（含輪替留下的 translator.log.1）", r["days_used"] == 4, r)
    check("從哪天開始、紀錄幾天", r["first_day"] == "2026-11-28" and r["span_days"] == 5, r)
    check("最長連續 3 天（11/28–11/30）", r["longest_streak"] == 3, r)
    check("啟動 4 次", r["starts"] == 4, r)
    check("沒有正常結束 1 次", r["abnormal_ends"] == 1, r)
    check("真的閃退 1 次（一場兩行只算一次；Windows 自己處理掉的 0x8001010D 不算）", r["real_crashes"] == 1
          and r["last_crash"] == "2026-12-01", r)
    check("自動恢復 3 次", r["auto_recoveries"] == 3, r)
    lines = stability.summary_lines(r)
    text = json.dumps(r, ensure_ascii=False) + "\n".join(lines)
    check("不含會議內容（U15）", SECRET_TALK not in text and "Kestrel" not in text)
    check("顯示文字", lines[0] == "從 2026-11-28 起用了 4 天（最長連續 3 天），啟動 4 次"
          and lines[1] == "沒有正常結束 1 次、閃退 1 次、自動恢復 3 次" and lines[2] == "最後一次閃退：2026-12-01", lines)
    empty = stability.summary_lines(stability.collect(TMP / "nothing"))
    check("沒有紀錄的電腦", empty == ["這台電腦還沒有使用紀錄"], empty)


def section_b():
    print("[B] 「關於與支持」頁：這台電腦的穩定紀錄")
    from PySide6.QtWidgets import QApplication, QLabel

    from app import diagnostics, i18n
    from app import ui_overlay as ui

    app = QApplication.instance() or QApplication([])
    try:
        from app import stability
    except ImportError:
        check("app.stability", False)
        return
    logs = make_logs(TMP / "logs_b")
    saved = (diagnostics.LOGS_DIR, stability.collect)
    threads = []

    def spy(path):
        threads.append(threading.current_thread() is threading.main_thread())
        time.sleep(0.3)  # 讀很大的 log 也不能卡住畫面
        return saved[1](path)

    diagnostics.LOGS_DIR = logs
    stability.collect = spy
    try:
        t0 = time.perf_counter()
        dlg = ui.SettingsDialog(cfg_mod.AppConfig())
        built = time.perf_counter() - t0
        lbl = dlg.findChild(QLabel, "lblStability")
        check("「關於與支持」有穩定紀錄", lbl is not None)
        if lbl is None:
            return
        check("一開始顯示「計算中…」（不等 log 讀完）", lbl.text() == "計算中…" and built < 5, (lbl.text(), built))
        end = time.time() + 10
        while lbl.text() == "計算中…" and time.time() < end:
            app.processEvents()
            time.sleep(0.02)
        check("在背景讀 log（不在畫面的執行緒）", threads == [False], threads)
        check("顯示這台的數字", "用了 4 天" in lbl.text() and "閃退 1 次" in lbl.text() and "最後一次閃退：2026-12-01" in lbl.text(),
              lbl.text())
        dlg.deleteLater()
        i18n.set_language("en")
        try:
            got = [i18n.t(x) for x in stability.summary_lines(saved[1](logs))]
            check("英文介面", got == ["Used on 4 days since 2026-11-28 (longest streak 3 days), started 4 times",
                                  "Did not end normally 1 times, crashed 1 times, recovered automatically 3 times",
                                  "Last crash: 2026-12-01"], got)
            check("英文：沒有紀錄", i18n.t("這台電腦還沒有使用紀錄") == "No usage record on this PC yet")
            i18n.set_language("de")
            got = i18n.t("沒有正常結束 1 次、閃退 2 次、自動恢復 3 次")
            check("德文也有翻（數字都在）", not i18n.has_cjk(got) and all(c in got for c in "123"), got)
        finally:
            i18n.set_language("zh")
    finally:
        diagnostics.LOGS_DIR, stability.collect = saved


def section_c():
    print("[C] 公開門檻報告與 bug 清單反思")
    tool = ROOT / "tools" / "public_readiness.py"
    out = subprocess.run([sys.executable, "-I", str(tool), str(make_logs(TMP / "logs_c")), "--json"], capture_output=True,
                         text=True, encoding="utf-8", errors="replace", timeout=600, cwd=str(TMP))
    try:
        r = json.loads(out.stdout)
    except ValueError:
        check("public_readiness --json", False, out.stderr[-300:])
        return
    s1 = r["c1_stability"]
    check("條件 (1) 用同一份計算（數字一樣）", s1["days_used"] == 4 and s1["real_crashes"] == 1 and s1["auto_recoveries"] == 3, s1)
    check("條件 (1)：紀錄不到 28 天 → 證據不足", s1["verdict"].startswith("證據不足"), s1["verdict"])
    b = r.get("bugs")
    check("bug 清單反思：有總數、缺哪一層、每天幾筆", b and b["total"] >= 80 and b["by_layer"] and b["by_day"], b)
    if b:
        # v3.71.1：#86（穿透／拉邊框卡住）先加診斷、還沒修；registry 本身要求沒修的寫明哪一版處理
        check("每一筆都有擋它的測試（還沒修的最多 1 筆，寫了哪一版處理）", b["open"] <= 1 and b["with_test"] == b["total"], b)
    check("報告不含會議內容", SECRET_TALK not in out.stdout)


def section_d():
    print("[D] 假金鑰不算、真的照樣抓")
    sys.path.insert(0, str(ROOT / "tools"))
    import secret_scan as ss

    fake = "s" + "k-" + "old-PC-key-1234567890"
    fake2 = "s" + "k-" + "new-PC-key-0987654321"
    real = "s" + "k-" + "Q7rLm2Vx9TqP4sKd8WnB3hZc"
    check("3.64 測試的假金鑰不算問題", not ss.scan_text(f'k = "{fake}"\nk2 = "{fake2}"'), ss.scan_text(fake + " " + fake2))
    check("看起來真的金鑰照樣抓", any(h.startswith("key/openai") for h in ss.scan_text(f'k = "{real}"')))


def main() -> int:
    section_a()
    section_b()
    section_c()
    section_d()
    print(f"passed {PASSES}, failed {len(FAILS)}")
    if FAILS:
        print("SOME_V369_FAILED")
        return 1
    print("ALL_V369_PASSED")
    return 0


if __name__ == "__main__":
    sys.exit(main())
