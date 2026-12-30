"""v3.47 求穩版（11 項）。全部可在鎖螢幕跑；3.46 跑會失敗。

A 效能自我檢查：CPU／顯示卡型號、TLT＋子程式的 CPU 與記憶體（第 2 項）
B 資源及格線：超過才提示一次、「改成省資源設定」按了才改、「不用了」記住（第 1 項，真視窗兩種模式）
C LM Studio／Ollama 沒開：馬上提示、「改用智慧自動」按了才切、「不用了」這次不再提（第 10 項，U33）
D AI 離線翻譯被判不能用：記下是哪一種檢查，定稿／預覽分開（第 7 項）
E 📦 清單：開清單、下載中都不在畫面執行緒掃磁碟；容量背景算、安裝／刪除後才重算（第 5 項）
F 閃退防護：上次沒正常結束 → 下次啟動提示可回報；Qt fatal 記成閃退（真的 qFatal 子行程）（第 9 項）
G 鎖螢幕 soak：真視窗照講話速度跑（預設 10 分鐘，TLT_SOAK_MIN 可改），記憶體、畫面回應、Qt 錯誤（第 9 項）
H 新功能介紹：升級後只跳一次；新安裝在精靈介紹糾正記憶（第 11 項）
I Hy-MT3-7B：只在按開始時看剩餘顯存（≥ 6.79 GB）、當掉這場改 1.8B（無縫、說一次）、不自動下載（第 6 項）
J 會議助理：失敗種類＋模型名稱（不含內容）、照 JSON schema、寬鬆讀、prompt 太長縮短（第 8 項）
K 真會議效能紀錄：只有數字、回報問題會附上、安裝資料夾有雙擊檔（第 3 項）
L 計時測試：顯示卡忙／顯存不夠 → 環境不符；新舊交錯比相對差距（第 4 項）
"""
from __future__ import annotations

import gc
import http.server
import json
import logging
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
os.environ.setdefault("TLT_QUIET_NOTIFY", "1")
os.environ.setdefault("QSG_RENDER_LOOP", "basic")

from PySide6.QtCore import QMetaObject  # noqa: E402
from PySide6.QtQuick import QQuickItem  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from app import config as cfg_mod  # noqa: E402
from app import hotkeys as hk  # noqa: E402

_tmp = tempfile.TemporaryDirectory()
TMP = Path(_tmp.name)
cfg_mod.USER_DATA_DIR, cfg_mod.CONFIG_PATH = TMP / "ud", TMP / "ud" / "config.json"
(TMP / "ud").mkdir()
OK = True


def check(name, cond, detail=""):
    global OK
    OK &= bool(cond)
    print(f"  {'PASS' if cond else 'FAIL'}  {name}{('  -> ' + str(detail)[:300]) if not cond else ''}", flush=True)


def pump(sec):
    app = QApplication.instance()
    end = time.time() + sec
    while time.time() < end:
        app.processEvents()
        time.sleep(0.01)


class LogCap(logging.Handler):
    def __init__(self):
        super().__init__(logging.DEBUG)
        self.lines = []

    def emit(self, rec):
        self.lines.append(rec.getMessage())


def capture(name="tlt"):
    h = LogCap()
    lg = logging.getLogger(name)
    lg.addHandler(h)
    lg.setLevel(logging.DEBUG)
    return h


class Win:
    """真的字幕視窗（和 App 一樣）；離開時照 verify_v310 的順序收掉。"""

    def __init__(self, cinema=False, **cfg_kw):
        from app.ui_overlay import create_overlay_engine

        self.app = QApplication.instance() or QApplication(sys.argv)
        cfg = cfg_mod.AppConfig()
        cfg.wizard_done = True
        cfg.whats_new_seen = "3.47"
        cfg.subtitle_mode = cinema
        cfg.hotkeys = {a: "" for a in hk.DEFAULT_HOTKEYS}
        for k, v in cfg_kw.items():
            setattr(cfg, k, v)
        self.engine, self.bridge = create_overlay_engine(self.app, cfg)
        self.win = self.engine.rootObjects()[0]
        self.bridge.set_ready_state(True)
        self.win.show()
        pump(0.3)

    def item(self, name):
        return self.win.findChild(QQuickItem, name)

    def visible(self, name):
        it = self.item(name)
        self.app.processEvents()
        return bool(it is not None and it.isVisible() and it.height() > 0)

    def close(self):
        b = self.bridge
        b.cleanup()
        self.win.hide()
        self.win = None
        pump(0.2)
        self.engine = None
        b.deleteLater()
        self.app.processEvents()
        self.bridge = None
        gc.collect()


# ---------------------------------------------------------------------------- A
def section_perf_numbers():
    print("[A] 效能自我檢查：型號、CPU 與記憶體（第 2 項）")
    from app import perf_check as pc

    hw = getattr(pc, "hardware_names", lambda: {})()
    check("記下 CPU 型號", bool(hw.get("cpu_name")), hw)
    check("記下顯示卡（含內顯）型號", isinstance(hw.get("gpus"), list) and len(hw.get("gpus", [])) >= 1, hw)
    usage = getattr(pc, "tree_usage", None)
    child = subprocess.Popen([sys.executable, "-c", "import time; b = bytearray(60_000_000); time.sleep(20)"])
    try:
        time.sleep(1.5)
        cpu, mem = usage() if usage else (0, 0)
        import psutil

        own = psutil.Process().memory_info().rss / 1048576
        check("記憶體算進 TLT 開的子程式（AI 離線翻譯伺服器等）", mem > own + 40, (round(mem), round(own)))
    finally:
        child.kill()
    clk = [0.0]
    use = [(0.0, 500.0)]
    sp = pc.SessionPerf(clock=lambda: clk[0], usage=lambda: use[0]) if usage else None
    if sp is None:
        check("SessionPerf 可量記憶體", False)
        return
    for i in range(12):
        clk[0] += 10
        use[0] = (use[0][0] + 6.0, 500.0 + (900.0 if i == 5 else 0.0))
        sp.final(1.0, 0.3, 0.2)
    s = sp.summary(asr_backend="CUDA", mt_backend="x", cores=8, version="3.47.0", hw={"cpu_name": "Fake CPU", "gpus": ["Fake iGPU"]})
    check("平均核心數＝CPU 秒數／時間", abs(s["cpu_cores"] - 0.6) < 0.01, s["cpu_cores"])
    check("記憶體最高點有記到（每 10 句看一次＋結束時）", s.get("mem_peak_mb", 0) >= 500, s.get("mem_peak_mb"))
    check("報告有 CPU 與顯示卡型號", s.get("cpu_name") == "Fake CPU" and s.get("gpus") == ["Fake iGPU"])
    text = pc.describe(s)
    check("診斷文字有記憶體與型號", "記憶體最多" in text and "Fake iGPU" in text, text)
    check("只有數字與型號（沒有句子）", set(s) >= {"cpu_cores", "mem_peak_mb", "cpu_name", "gpus"})
    over = pc.resource_over
    check("及格線：≤ 1 核、≤ 2 GB 不提示", over({"minutes": 30, "cpu_cores": 1.0, "mem_peak_mb": 2048}) == [])
    check("超過 1 核 → cpu", over({"minutes": 30, "cpu_cores": 1.3, "mem_peak_mb": 900}) == ["cpu"])
    check("超過 2 GB → mem", over({"minutes": 30, "cpu_cores": 0.5, "mem_peak_mb": 2500}) == ["mem"])
    check("太短的一場不判斷（載入模型會衝高）", over({"minutes": 1, "cpu_cores": 3.0, "mem_peak_mb": 5000}) == [])
    cfg = cfg_mod.AppConfig()
    cfg.whisper_model, cfg.smart_preview, cfg.translate_interim = "large-v3-turbo", True, True
    before = {k: getattr(cfg, k) for k in ("translator_provider", "target_language", "subtitle_mode", "vad_threshold")}
    changed = pc.lean_settings(cfg)
    check("省資源設定＝換小模型、關預覽", cfg.whisper_model == "small" and not cfg.smart_preview and not cfg.translate_interim, changed)
    check("其他設定不動", before == {k: getattr(cfg, k) for k in before})


# ---------------------------------------------------------------------------- B
def section_resource_notice():
    print("[B] 資源及格線提示（真視窗，兩種模式；第 1 項）")
    heavy = {"minutes": 40, "finals": 200, "cpu_cores": 1.6, "mem_peak_mb": 2600, "delay_p90": 1.0}
    for cinema in (False, True):
        mode = "電影" if cinema else "一般"
        w = Win(cinema=cinema, whisper_model="medium", smart_preview=True)
        try:
            b = w.bridge
            if not hasattr(b, "on_perf_checked"):
                check(f"{mode}：有資源提示", False)
                return
            b.on_perf_checked({"minutes": 40, "finals": 200, "cpu_cores": 0.7, "mem_peak_mb": 1500})
            check(f"{mode}：沒超過不提示", not w.visible("noticeBar"))
            b.on_perf_checked(heavy)
            check(f"{mode}：超過 → 通知列出現", w.visible("noticeBar") and "負擔偏重" in b.noticeText, b.noticeText)
            check(f"{mode}：按鈕是「改成省資源設定」", b.noticeAction == "改成省資源設定", b.noticeAction)
            check(f"{mode}：還沒按 → 設定沒變（U1）", b._cfg.whisper_model == "medium" and b._cfg.smart_preview)
            b.on_perf_checked(heavy)
            check(f"{mode}：同一次執行只提一次", list(b._notice_queue) == [])
            if cinema:
                b.dismissNotice()
                check("「不用了」→ 收起來、記住不再提", not w.visible("noticeBar") and b._cfg.resource_hint_off)
            else:
                b.acceptNotice()
                pump(0.2)
                check("按了 → 換小模型、關預覽", b._cfg.whisper_model == "small" and not b._cfg.smart_preview, b._cfg.whisper_model)
                check("按了 → 通知列收起來", not w.visible("noticeBar"))
        finally:
            w.close()
    w = Win(resource_hint_off=True)
    try:
        w.bridge.on_perf_checked(heavy)
        check("按過「不用了」的人不再提", not w.visible("noticeBar"))
    finally:
        w.close()


# ---------------------------------------------------------------------------- C
def section_llm_down():
    print("[C] LM Studio／Ollama 沒開（第 10 項）")
    from app import translator as tr

    if not hasattr(tr, "local_llm_down"):
        check("有本機 LLM 沒開的檢查", False)
        return
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    free_port = s.getsockname()[1]
    s.close()
    cfg = cfg_mod.AppConfig()
    cfg.translator_provider, cfg.translator_base_url = "lm_studio", f"http://127.0.0.1:{free_port}/v1"
    t0 = time.time()
    check("LM Studio 沒開 → 回程式名稱", tr.local_llm_down(cfg) == "LM Studio")
    check("檢查很快（只連一次埠）", time.time() - t0 < 2.0, time.time() - t0)
    srv = socket.socket()
    srv.bind(("127.0.0.1", 0))
    srv.listen(1)
    cfg.translator_base_url = f"http://127.0.0.1:{srv.getsockname()[1]}/v1"
    check("開著 → 不提示", tr.local_llm_down(cfg) == "")
    srv.close()
    cfg.translator_provider = "ollama"
    cfg.translator_base_url = f"http://127.0.0.1:{free_port}/v1"
    check("Ollama 沒開 → Ollama", tr.local_llm_down(cfg) == "Ollama")
    cfg.translator_provider = "auto_best"
    check("智慧自動不檢查（它自己會換）", tr.local_llm_down(cfg) == "")
    from app import pipeline as pl

    check("暖機與開始時都檢查", "self.check_local_llm(cfg)" in Path(pl.__file__).read_text(encoding="utf-8")
          and "self.check_local_llm()" in Path(pl.__file__).read_text(encoding="utf-8"))
    for cinema in (False, True):
        mode = "電影" if cinema else "一般"
        w = Win(cinema=cinema, translator_provider="lm_studio")
        try:
            b = w.bridge
            b.on_local_llm_down("LM Studio")
            check(f"{mode}：馬上在通知列講", w.visible("noticeBar") and "LM Studio 沒有開" in b.noticeText, b.noticeText)
            check(f"{mode}：狀態列也講", "LM Studio 沒有開" in b._status_text)
            check(f"{mode}：按鈕「改用智慧自動」「不用了」", b.noticeAction == "改用智慧自動" and b.noticeDismiss == "不用了")
            check(f"{mode}：沒按之前不換（U33）", b._cfg.translator_provider == "lm_studio")
            if cinema:
                b.dismissNotice()
                b.on_local_llm_down("LM Studio")
                check("「不用了」→ 這次執行不再提、模式不變", not w.visible("noticeBar") and b._cfg.translator_provider == "lm_studio")
            else:
                b.acceptNotice()
                check("按了才換成智慧自動", b._cfg.translator_provider == "auto_best")
        finally:
            w.close()


# ---------------------------------------------------------------------------- D
def section_reject_kinds():
    print("[D] AI 離線翻譯輸出被判不能用的種類（第 7 項）")
    from app import local_mt as lm

    det = []
    r = lm.output_problem("这是一个很长的中文句子没有翻成英文", "這是一個很長的中文句子沒有翻成英文", "en", det) if "detail" in lm.output_problem.__code__.co_varnames else ""
    check("中文留在英文譯文 → cjk_left", r == "untranslated" and det == ["cjk_left"], (r, det))
    det = []
    lm.output_problem("Please send the report to me tomorrow.", "Please send the report to me tomorrow.", "zh-TW", det)
    check("翻成中文卻還是英文 → latin_for_zh", det == ["latin_for_zh"], det)
    det = []
    lm.output_problem("hello world this is long", "hello world this is long", "ja", det)
    check("原封不動 → echo", det == ["echo"], det)
    eng = lm.HymtEngine(TMP / "hy")

    class Srv:
        ngl = 99

        def __init__(self, out):
            self.out = out

        def alive(self):
            return True

        def chat(self, *_a, **_k):
            return self.out

    src = "Please send the quarterly report to the finance team tomorrow."
    eng._server, eng._state = Srv(src), lm.STATE_READY
    h = capture("tlt.localmt")
    h2 = capture("tlt")
    for interim in (False, True, False):
        try:
            eng.translate(src, "en", "zh-TW", interim=interim)
        except lm.HymtUnavailable:
            pass
    rej = getattr(eng, "rejects", {})
    check("定稿與預覽分開記", rej.get("final:untranslated:latin_for_zh") == 2 and rej.get("preview:untranslated:latin_for_zh") == 1, rej)
    lines = [ln for ln in h.lines + h2.lines if "rejected" in ln]
    check("log 寫種類與哪一種檢查", any("final, untranslated by latin_for_zh" in ln for ln in lines), lines[:3])
    check("log 不含句子", not any("quarterly" in ln for ln in h.lines + h2.lines))
    from app import pipeline as pl

    check("效能紀錄附上種類與次數", '"hymt_rejects"' in Path(pl.__file__).read_text(encoding="utf-8"))


# ---------------------------------------------------------------------------- E
def section_pack_sizes():
    print("[E] 📦 清單容量在背景算（第 5 項）")
    from app import offline_nmt as on

    base = TMP / "packs"
    pid = on.OFFLINE_PACK_CATALOG[[s.kind for s in on.OFFLINE_PACK_CATALOG].index("argos")].pack_id
    d = base / pid / "model"
    d.mkdir(parents=True)
    (d / "model.bin").write_bytes(b"\0" * 3_000_000)
    (base / pid / "sentencepiece.model").write_bytes(b"\0" * 1000)
    for i in range(300):
        (base / pid / f"f{i}.txt").write_bytes(b"x" * 100)
    mgr = on.OfflineNmtManager(base)
    main = threading.main_thread()
    scans = []
    orig = Path.rglob

    def spy(self, pattern):
        scans.append(threading.current_thread() is main)
        return orig(self, pattern)

    Path.rglob = spy
    try:
        from app.ui_overlay import OfflinePacksDialog

        app = QApplication.instance()
        dlg = OfflinePacksDialog(mgr)
        dlg.show()
        app.processEvents()
        row = dlg._row_widgets.get(pid)
        first = row[1].text() if row else ""
        check("打開清單：畫面執行緒沒有掃磁碟", not any(scans), scans[:5])
        end = time.time() + 10
        while time.time() < end and (mgr.installed_disk_mb_cached(pid) if hasattr(mgr, "installed_disk_mb_cached") else None) is None:
            pump(0.05)
        pump(0.3)
        txt = row[1].text() if row else ""
        check("容量在背景算好後顯示", "2.9 MB" in txt or "2.9 MB" in row[0].text(), (first, txt, row[0].text() if row else ""))
        check("背景算的", scans and not all(scans))
        n = len(scans)
        for _ in range(5):
            dlg.refresh_rows()  # 下載中進度會一直刷新
        check("刷新（例如下載中）不再掃：用快取", len(scans) == n, len(scans) - n)
        mgr.delete_pack(pid)
        check("刪除後才清快取", mgr.installed_disk_mb_cached(pid) is None and mgr.total_installed_mb_cached() is None)
        dlg.close()
    finally:
        Path.rglob = orig


# ---------------------------------------------------------------------------- F
QFATAL_CHILD = r"""
import sys, os
sys.path.insert(0, sys.argv[1])
from pathlib import Path
from app import config as c
c.USER_DATA_DIR = Path(sys.argv[2]); c.CONFIG_PATH = c.USER_DATA_DIR / "config.json"
from app import diagnostics as d
d.LOGS_DIR = c.USER_DATA_DIR / "logs"; d.LOG_FILE = d.LOGS_DIR / "translator.log"
d.CRASH_NATIVE_LOG = d.LOGS_DIR / "crash_native.log"; d.HANG_LOG = d.LOGS_DIR / "hang_watchdog.log"
d.RUN_MARKER = d.LOGS_DIR / "running.marker"
from PySide6.QtWidgets import QApplication
app = QApplication([])
d.setup_diagnostics()
d.begin_run()
from PySide6.QtCore import qFatal
qFatal("Object destroyed while one of its QML signal handlers is in progress (test)")
"""


def section_crash_guard():
    print("[F] 閃退防護（第 9 項）")
    from app import diagnostics as dg

    if not hasattr(dg, "begin_run"):
        check("有執行記號", False)
        return
    m = TMP / "run.marker"
    check("第一次啟動：沒有上次", dg.begin_run(m) == {})
    dg.end_run(m)
    check("正常結束刪掉記號", not m.exists())
    m.write_text(json.dumps({"pid": 999999, "version": "3.46.0", "started": "2026-12-10T08:00:00"}), encoding="utf-8")
    prev = dg.begin_run(m)
    check("記號還在、那個行程不在 → 上次異常結束", prev.get("version") == "3.46.0", prev)
    m.write_text("{broken", encoding="utf-8")
    check("壞掉的記號也算", dg.begin_run(m) != {})
    dg.end_run(m)
    ud = TMP / "crash_ud"
    ud.mkdir()
    r = subprocess.run([sys.executable, "-c", QFATAL_CHILD, str(ROOT), str(ud)], capture_output=True, timeout=60)
    check("qFatal 讓程式結束（模擬 #70）", r.returncode != 0, r.returncode)
    log = (ud / "logs" / "crash_native.log").read_text(encoding="utf-8", errors="replace") if (ud / "logs" / "crash_native.log").exists() else ""
    check("Qt fatal 寫進閃退紀錄", "Fatal Qt error: " in log, log[-300:])
    view, _benign = dg.native_crash_view(log)
    check("診斷／回報把它當真的閃退", any("Fatal Qt error" in ln for ln in view), view[-3:])
    prev = dg.begin_run(ud / "logs" / "running.marker")
    check("下次啟動知道上次異常結束", prev.get("version") == cfg_mod.APP_VERSION, prev)
    w = Win()
    try:
        b = w.bridge
        opened = []
        b.openReport = lambda: opened.append(1)
        b.notify_last_run_abnormal(prev)
        check("啟動時通知列提示一次", w.visible("noticeBar") and "沒有正常結束" in b.noticeText, b.noticeText)
        check("按鈕「回報問題」「知道了」", b.noticeAction == "回報問題" and b.noticeDismiss == "知道了")
        b.acceptNotice()
        check("按「回報問題」開回報視窗", opened == [1] and not w.visible("noticeBar"))
    finally:
        w.close()
    entry = (ROOT / "app" / "entry.py").read_text(encoding="utf-8")
    check("App 啟動寫記號、正常結束刪掉", "_diag.begin_run()" in entry and "_diag.end_run()" in entry)


# ---------------------------------------------------------------------------- G
def section_soak():
    minutes = float(os.environ.get("TLT_SOAK_MIN", "10"))
    print(f"[G] 鎖螢幕 soak {minutes:g} 分鐘（第 9 項）")
    r = subprocess.run([sys.executable, str(ROOT / "tests" / "soak_347.py"), "--minutes", str(minutes)],
                       capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=minutes * 60 + 240)
    line = next((ln for ln in r.stdout.splitlines() if ln.startswith("SOAK_RESULT ")), "")
    check("soak 跑完沒有閃退", r.returncode == 0 and line, (r.returncode, r.stdout[-300:], r.stderr[-300:]))
    if not line:
        return
    res = json.loads(line.split(" ", 1)[1])
    print(f"      {res}")
    check("一直有句子進來", res["finals"] >= minutes * 12, res["finals"])
    check("記憶體沒有一直長（暖機後 ≤ 80 MB）", res["rss_growth_mb"] <= 80, res["rss_growth_mb"])
    check("畫面一直有回應（主執行緒最久 < 2 秒）", res["max_ui_gap_s"] < 2.0, res["max_ui_gap_s"])
    check("沒有 Qt fatal／critical", res["qt"]["fatal"] == 0 and res["qt"]["critical"] == 0, res["qt"])


# ---------------------------------------------------------------------------- H
def section_whats_new():
    print("[H] 新功能介紹只跳一次（第 11 項）")
    w = Win()
    try:
        b = w.bridge
        if not hasattr(b, "maybe_show_whats_new"):
            check("有新功能介紹", False)
            return
        b._cfg.whats_new_seen = ""
        check("升級的人第一次開啟 → 跳", b.maybe_show_whats_new() and w.visible("noticeBar"))
        check("內容介紹糾正記憶（修正這句）", "修正這句" in b.noticeText, b.noticeText)
        check("只有「知道了」", b.noticeAction == "" and b.noticeDismiss == "知道了")
        check("存起來：看過了", cfg_mod.AppConfig.load().whats_new_seen == b.WHATS_NEW_VERSION)
        b.dismissNotice()
        check("第二次開啟不跳", not b.maybe_show_whats_new() and not w.visible("noticeBar"))
        b._cfg.whats_new_seen, b._cfg.wizard_done = "", False
        check("新安裝（還沒走精靈）不跳", not b.maybe_show_whats_new())
    finally:
        w.close()
    from app import first_run_wizard as fw

    new = fw.apply_wizard_choices(cfg_mod.AppConfig(), fw.USAGE_MEETING, "en", "zh-TW", True, None)
    check("走完精靈＝看過介紹（不再跳）", new.whats_new_seen == fw.WHATS_NEW_VERSION >= "3.47")
    check("精靈介紹糾正記憶", "修正這句" in getattr(fw, "LEARN_TIP", ""))
    src = (ROOT / "app" / "first_run_wizard.py").read_text(encoding="utf-8")
    check("精靈頁面放了這段", "self.lbl_learn = QLabel(LEARN_TIP)" in src)
    import dataclasses

    tb = [f.name for f in dataclasses.fields(cfg_mod.AppConfig) if f.name.startswith(("tb_show_", "sub_tb_show_"))]
    check("沒有加工具列按鈕（使用者：只在精靈介紹）", not any("learn" in n or "correct" in n for n in tb), [n for n in tb if "learn" in n or "correct" in n])


# ---------------------------------------------------------------------------- I
def section_7b():
    print("[I] Hy-MT3-7B（第 6 項）")
    from app import local_mt as lm
    from app import offline_nmt as on

    if not hasattr(lm, "choose_hymt_size"):
        check("有 7B", False)
        return
    check("剩 6.79 GB 以上才用 7B", lm.choose_hymt_size(True, 6.79) == "7b" and lm.choose_hymt_size(True, 6.78) == "1.8b")
    check("沒裝 7B → 1.8B", lm.choose_hymt_size(False, 11.0) == "1.8b")
    check("讀不到顯存 → 1.8B", lm.choose_hymt_size(True, None) == "1.8b")
    spec = next((s for s in on.OFFLINE_PACK_CATALOG if s.pack_id == lm.HYMT7B_PACK_ID), None)
    check("📦 清單有 7B 包（按了才下載）", spec is not None and spec.kind == "hymt7b")
    check("7B 檔案固定版本與 SHA256", lm.MODEL_7B.sha256 and "/resolve/" in lm.MODEL_7B.url and lm.MODEL_7B.size > 5e9)
    from app import first_run_wizard as fw

    check("精靈不會下載 7B（U27）", all(lm.HYMT7B_PACK_ID not in fw.wizard_packs(u, "en", "zh-TW")
                                    for u in (fw.USAGE_MEETING, fw.USAGE_TWO_WAY, fw.USAGE_VIDEO)))

    class Eng:
        def __init__(self, name, ready=True, usable=True):
            self.name, self._ready, self._usable = name, ready, usable
            self.state_ = lm.STATE_READY if ready else lm.STATE_IDLE
            self.calls, self.started, self.stopped, self.fail = 0, 0, 0, None

        def usable(self):
            return self._usable

        def ready(self):
            return self._ready

        def state(self):
            return self.state_, ""

        def installed_runtime(self):
            return "cuda"

        def start_async(self, **_k):
            self.started += 1
            return True

        def stop(self):
            self.stopped += 1
            self._ready = False

        def translate(self, text, s, d, interim=False):
            self.calls += 1
            if self.fail:
                self._ready = False
                self.state_ = lm.STATE_FAILED
                raise lm.HymtUnavailable(self.fail)
            return f"[{self.name}] {text}"

    mgr = on.OfflineNmtManager(TMP / "p7")
    small, big = Eng("1.8b"), Eng("7b", ready=False)
    mgr.hymt, mgr.hymt_big = small, big
    notes = []
    mgr.on_big_notice = notes.append
    check("剩 6.5 GB → 這場 1.8B", mgr.choose_hymt_for_session(6.5) == "1.8b" and big.started == 0)
    small._ready = False
    check("1.8B 還沒載入時先扣掉它要的 1.9 GB（8.0 → 6.1）", mgr.choose_hymt_for_session(8.0) == "1.8b")
    small._ready = True
    check("剩 8 GB → 這場 7B，背景啟動", mgr.choose_hymt_for_session(8.0) == "7b" and big.started == 1)
    out = mgr.hymt_translate("hello", "en", "zh-TW")
    check("7B 還沒好 → 先用 1.8B（無縫）", out.startswith("[1.8b]"), out)
    big._ready, big.state_ = True, lm.STATE_READY
    out = mgr.hymt_translate("hello", "en", "zh-TW")
    check("7B 好了 → 用 7B", out.startswith("[7b]"), out)
    big.fail = "server: ConnectError"
    out = mgr.hymt_translate("hello", "en", "zh-TW")
    check("7B 當掉 → 這句照樣翻出來（1.8B）", out.startswith("[1.8b]"), out)
    check("狀態列講一次", len(notes) == 1 and "1.8B" in notes[0], notes)
    big.fail, big._ready, big.state_ = None, True, lm.STATE_READY
    out = mgr.hymt_translate("hello", "en", "zh-TW")
    check("這場不再換回 7B（會議中不換）", out.startswith("[1.8b]") and len(notes) == 1, out)
    mgr.choose_hymt_for_session(8.0)
    check("下一場開始再看一次", mgr.big_chosen and not mgr.big_fallen)
    mgr.hymt_release()
    check("停止釋放兩個", small.stopped >= 1 and big.stopped >= 1)
    from app import pipeline as pl

    src = Path(pl.__file__).read_text(encoding="utf-8")
    check("只在按開始時決定（_do_start）", "choose_hymt_for_session(perf.free_vram_gb())" in src)
    check("停止就放掉 7B 的顯存", "self._offline_nmt.hymt_big.stop()" in src)


# ---------------------------------------------------------------------------- J
class _LLM(http.server.BaseHTTPRequestHandler):
    replies: list = []
    payloads: list = []
    forever_done = ""

    def log_message(self, *a):
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])) or b"{}")
        type(self).payloads.append(body)
        status, text = type(self).replies.pop(0) if type(self).replies else (200, '{"points": [], "todos": []}')
        if text == "__forever__":  # 小模型重複迴圈：一直串流、不結束（最多 20 秒，連線被關就停）
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            end = time.time() + 20
            try:
                while time.time() < end:
                    chunk = json.dumps({"choices": [{"delta": {"content": "重點重點重點重點重點" * 10}}]})
                    self.wfile.write(("data: " + chunk + "\n\n").encode())
                    self.wfile.flush()
                    time.sleep(0.01)
                type(self).forever_done = "timeout"
            except OSError:
                type(self).forever_done = "closed"
            return
        if status != 200:
            raw = text.encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)
            return
        raw = json.dumps({"choices": [{"message": {"content": text}}]}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)


def section_assistant():
    print("[J] 會議助理失敗種類與修正（第 8 項）")
    import httpx

    from app import meeting_assistant as ma
    from app import meeting_summary as ms
    from app.pipeline import SubtitleItem

    if not hasattr(ma, "failure_kind"):
        check("有失敗種類", False)
        return
    check("HTTP 錯", ma.failure_kind(ms.LlmApiError("x", 500)) == "http_500")
    check("逾時", ma.failure_kind(httpx.ReadTimeout("t")) == "timeout")
    check("連不上", ma.failure_kind(httpx.ConnectError("c")) == "connect")
    check("推理模型只回思考", ma.failure_kind(ms.NoAnswerError("n")) == "thinking_only")
    check("不是 JSON", ma.reply_problem("好的，以下是重點：預算 25 歐元") == "no_json")
    check("JSON 壞掉", ma.reply_problem('{"points": [不是字串]}') == "bad_json")
    check("缺欄位", ma.reply_problem('{"summary": "x"}') == "missing_fields")
    check("空的", ma.reply_problem("") == "empty")
    n = ma.parse_notes('{"points": ["預算 25 歐元"]}')
    check("少 todos 也讀（實測 3B 模型常漏）", n is not None and n.points == ["預算 25 歐元"], n)
    n = ma.parse_notes('{"key_points": ["Budget is 25 euros"], "action_items": [{"task": "Send the spec", "owner": "Ann", "due": ""}]}')
    check("別名欄位也讀", n is not None and n.points == ["Budget is 25 euros"] and n.todos and n.todos[0].owner == "Ann", n)
    n = ma.parse_notes('{"points": ["預算 25 歐元", "下週交設計')
    check("寫到一半被截斷 → 補括號讀", n is not None and "預算 25 歐元" in n.points, n)
    check("型別不對仍不算", ma.parse_notes('{"points": "x"}') is None)

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _LLM)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    ep = ms.SummaryEndpoint(f"http://127.0.0.1:{srv.server_address[1]}/v1", "", "fake-3b", "本機：fake-3b", False)
    try:
        _LLM.replies[:] = [(200, '{"points": ["預算 25 歐元"], "todos": []}')]
        ms._chat(ep, "p", None, ma.NOTES_SCHEMA)
        rf = _LLM.payloads[-1].get("response_format", {})
        check("請伺服器照 JSON schema 產生", rf.get("type") == "json_schema" and rf["json_schema"]["schema"] == ma.NOTES_SCHEMA, rf)
        ep2 = ms.SummaryEndpoint(ep.base_url, "", "old-server", "x", False)
        _LLM.replies[:] = [(400, '{"error": "Unrecognized field response_format"}'), (200, '{"points": [], "todos": []}')]
        out = ms._chat(ep2, "p", None, ma.NOTES_SCHEMA)
        check("伺服器不支援 → 不帶它重送一次", out.startswith("{") and "response_format" not in _LLM.payloads[-1])
        _LLM.replies[:] = [(200, '{"points": [], "todos": []}')]
        ms._chat(ep2, "p", None, ma.NOTES_SCHEMA)
        check("記住：同一個伺服器＋模型不再送", "response_format" not in _LLM.payloads[-1])
        _LLM.replies[:] = [(400, '{"error": "server error"}')]
        try:
            ms._chat(ep, "p")
            err = None
        except Exception as exc:  # noqa: BLE001
            err = exc
        check("雲端／伺服器原始錯誤訊息不改", isinstance(err, ms.LlmApiError) and "摘要 API 錯誤 (400)" in str(err) and "server error" in str(err))

        h = capture("tlt.assistant")
        now = [0.0]
        a = ma.LiveAssistant(lambda: ep, lambda: "zh-TW", clock=lambda: now[0])
        a.enable(True)
        secret = "Zebrafish budget meeting line"

        def feed(k):
            now[0] += 100
            a.feed(SubtitleItem(k, "", "en", f"{secret} {k} with enough words here", "", True, t_start=1.7e9 + k))

        _LLM.replies[:] = [(200, "好的，以下是重點")] + [(200, '{"points": ["預算 25 歐元"]}')] * 5
        for k in range(ma.UPDATE_SENTENCES):
            feed(k)
        a.thread.join(10)
        check("不是 JSON 記成 no_json", a.failures.get("no_json") == 1, a.failures)
        for k in range(100, 100 + ma.UPDATE_SENTENCES):
            feed(k)
        a.thread.join(10)
        check("下一次照樣整理成功", a.successes == 1 and "預算 25 歐元" in a.notes.points, (a.successes, a.notes.points))
        _LLM.replies[:] = [(400, '{"error": "This model maximum context length is 8192 tokens"}'),
                           (200, '{"points": ["交貨日期延後到下個月底"], "todos": []}')]
        n0 = len(_LLM.payloads)
        for k in range(200, 200 + ma.UPDATE_SENTENCES * 2):
            feed(k)
            if a.thread.is_alive():
                break
        a.thread.join(10)
        sent = [len(p["messages"][-1]["content"]) for p in _LLM.payloads[n0:n0 + 2]]
        check("prompt 太長 → 只送後一半再試一次", "交貨日期延後到下個月底" in a.notes.points and len(sent) == 2 and sent[1] < sent[0],
              (a.failures, a.notes.points, sent))
        _LLM.replies[:] = [(500, '{"error": "boom"}')]
        for k in range(300, 300 + ma.UPDATE_SENTENCES):
            feed(k)
        a.thread.join(10)
        check("HTTP 錯記成 http_500", a.failures.get("http_500") == 1, a.failures)
        _LLM.forever_done = ""
        _LLM.replies[:] = [(200, "__forever__")]
        t0 = time.time()
        for k in range(400, 400 + ma.UPDATE_SENTENCES):
            feed(k)
        a.thread.join(15)
        check("一直寫停不下來 → 斷線、記成 runaway（不會整場卡在整理中）",
              a.failures.get("runaway") == 1 and not a._busy and time.time() - t0 < 10, (a.failures, round(time.time() - t0, 1)))
        end = time.time() + 5
        while not _LLM.forever_done and time.time() < end:
            time.sleep(0.05)
        check("伺服器那邊連線被關（停止產生）", _LLM.forever_done == "closed", _LLM.forever_done)
        fail_lines = [ln for ln in h.lines if "failed: kind=" in ln]
        check("log：種類＋模型名稱", any("kind=no_json, model=fake-3b" in ln for ln in fail_lines)
              and any("kind=http_500, model=fake-3b" in ln for ln in fail_lines), fail_lines)
        check("log 不含會議內容", not any("Zebrafish" in ln for ln in h.lines))
    finally:
        srv.shutdown()


# ---------------------------------------------------------------------------- K
def section_meeting_log():
    print("[K] 真會議效能紀錄（第 3 項）")
    try:
        from app import meeting_log as ml
    except ImportError:
        check("有會議紀錄", False)
        return
    check("--meeting-log 才開", ml.wanted(["x", "--meeting-log"]) and not ml.wanted(["x"]))
    clk = [100.0]
    cpu = [10.0]
    teams = [50.0]
    log = ml.MeetingLog(TMP / "mlogs", usage=lambda: (cpu[0], 800.0), teams_cpu=lambda: teams[0], clock=lambda: clk[0])
    log.start("3.47.0", {"cpu_name": "Fake CPU", "gpus": ["Fake iGPU"]})
    for i in range(3):
        clk[0] += 10
        cpu[0] += 5
        teams[0] += 2
        log.final(1.2, 0.3, 0.4)
    log.note("audio_dropped")
    log.stop({"delay_med": 1.2, "delay_p90": 1.3, "cpu_cores": 0.5, "mem_peak_mb": 800, "asr_backend": "CUDA"})
    recs = [json.loads(x) for x in log.path.read_text(encoding="utf-8").splitlines()]
    check("開始、每句、結束各一行", [r.get("event") for r in recs] == ["start", None, None, None, "stop"], recs)
    check("每句：延遲、辨識、翻譯、TLT 與 Teams 的核心數、記憶體",
          recs[1] == {"t": 10.0, "delay": 1.2, "asr": 0.3, "mt": 0.4, "tlt_cores": 0.5, "teams_cores": 0.2, "tlt_mem_mb": 800}, recs[1])
    check("結束：次數與總結", recs[-1]["finals"] == 3 and recs[-1]["counts"] == {"audio_dropped": 1} and recs[-1]["summary"]["delay_p90"] == 1.3)
    allowed = {"event", "session", "v", "when", "cpu_name", "gpus", "cores", "t", "delay", "asr", "mt", "tlt_cores",
               "teams_cores", "tlt_mem_mb", "finals", "counts", "minutes", "summary"}
    check("只有數字與型號（沒有句子、名字、標題）", all(set(r) <= allowed for r in recs), [set(r) - allowed for r in recs])
    from app import feedback

    logs = TMP / "fb_logs"
    logs.mkdir()
    (logs / "meeting_log_20261210_090000.jsonl").write_text('{"t": 1}\n', encoding="utf-8")
    got = feedback.collect_logs(logs) if hasattr(feedback, "collect_logs") else {}
    check("回報問題附上最近一次紀錄", "meeting_log_20261210_090000.jsonl" in got, list(got))
    cmd = ROOT / "installer" / "MeetingPerfLog.cmd"
    check("安裝資料夾有雙擊檔，用 --meeting-log 開", cmd.exists() and "--meeting-log" in cmd.read_text(encoding="utf-8"))
    for iss in ("setup.iss", "setup_patch.iss"):
        check(f"{iss} 會裝上它", "MeetingPerfLog.cmd" in (ROOT / "installer" / iss).read_text(encoding="utf-8-sig"))


# ---------------------------------------------------------------------------- L
def section_env():
    print("[L] 計時測試：顯示卡忙 → 環境不符；新舊交錯（第 4 項）")
    try:
        import env_check as ec
    except ImportError:
        check("有環境檢查", False)
        return
    check("空著 → 可以測", ec.judge([(5, 8.0), (3, 8.0), (10, 8.0)], 3.0) == "")
    check("使用率高 → 環境不符", ec.judge([(95, 8.0), (90, 8.0), (10, 8.0)], 3.0).startswith("環境不符"))
    check("顯存不夠 → 環境不符", "只剩" in ec.judge([(5, 1.2), (5, 1.2), (5, 1.2)], 3.0))
    check("沒有 NVIDIA → 不算忙", ec.judge([], 3.0) == "")
    rows = iter([["97", "9000"], ["96", "9000"], ["95", "9000"]])
    check("讀 nvidia-smi 的數字", ec.gpu_busy(2.0, query=lambda f: [next(rows)]).startswith("環境不符"))
    gap = ec.relative_gap([1.0, 2.0, 1.5], [1.1, 2.2, 1.65])
    check("新舊交錯比相對差距（整台變慢也不影響）", gap is not None and abs(gap - 0.1) < 1e-9, gap)
    src = (ROOT / "tests" / "run_all.py").read_text(encoding="utf-8")
    check("run_all：要顯示卡的計時測試先檢查", "GPU_TIMING_TESTS" in src and '"ENV"' in src and "test_e2e_speech.py" in src)


def main():
    QApplication.instance() or QApplication(sys.argv)
    secs = [section_perf_numbers, section_resource_notice, section_llm_down, section_reject_kinds, section_pack_sizes,
            section_crash_guard, section_whats_new, section_7b, section_assistant, section_meeting_log, section_env,
            section_soak]
    if "--no-soak" in sys.argv:
        secs.remove(section_soak)
    for section in secs:
        try:
            section()
        except Exception as exc:  # 一段壞掉不要讓後面的都沒跑
            import traceback

            traceback.print_exc()
            check(f"{section.__name__} 跑得完", False, repr(exc))
    print("ALL_V347_PASSED" if OK else "V347_FAILED")
    return 0 if OK else 1


if __name__ == "__main__":
    sys.exit(main())
