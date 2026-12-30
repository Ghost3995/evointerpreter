"""v3.35 回歸測試：crash_native.log 裡「Windows 自己處理掉的內部例外」不算閃退（問題清單 #55）。

來源：讀這台 2026-11-30 到 12-08 的實際紀錄。crash_native.log 有 36 筆紀錄，診斷畫面全部列成「原生層閃退紀錄」，
回報問題也會附上；其中 27 筆是 Windows 的 COM／RPC 內部例外（0x8001010D、0x800706BA、0x800706BE），
發生時程式沒有中斷。真的閃退 9 筆被蓋過去。

A 真的機制（另開程式）：真的丟一個內部例外 → 真的寫進檔案、程式沒事 → 診斷與回報都不把它當閃退；
  真的 access violation、真的閃退（程式結束）→ 一筆都沒有少；下次啟動把假警報從檔案拿掉
B 規則：哪些代碼算內部例外
C 切段：跟真實紀錄同一種格式的檔案（場次標題、內部例外、閃退緊接在後、截短後的殘段）
D 清檔：內容保留、重複執行不再動、檔案被別的程式開著時不動、沒有東西要清就不寫檔
E 診斷畫面與回報問題：標題只在有真的閃退時出現、路徑照樣遮蔽、只多一行次數
F 時序與花費：啟動後才發生的內部例外（讀的時候過濾）、500 KB 的檔案處理時間

執行：.\\.venv\\Scripts\\python.exe tests\\test_335.py
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

OK = True
PASSES = 0


def check(name, cond, detail="") -> bool:
    global OK, PASSES
    if cond:
        PASSES += 1
    else:
        OK = False
        print(f"[FAIL] {name} {detail}"[:700])
    return bool(cond)


# ------------------------------------------------------------------ 子程式：真的機制
def _child(mode: str, base: str) -> int:
    """在另一個程式裡把診斷的路徑指到暫存資料夾，真的啟動診斷、真的丟例外。最後印一行 JSON。"""
    import ctypes
    import faulthandler
    from ctypes import wintypes

    from app import diagnostics as d
    from app import feedback

    logs = Path(base) / "logs"
    d.LOGS_DIR = logs
    d.LOG_FILE = logs / "translator.log"
    d.CRASH_NATIVE_LOG = logs / "crash_native.log"
    d.HANG_LOG = logs / "hang_watchdog.log"
    d.setup_diagnostics()

    k32 = ctypes.windll.kernel32
    k32.RaiseException.argtypes = [wintypes.DWORD, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p]
    k32.RaiseException.restype = None

    def raise_code(code: int) -> bool:
        try:
            k32.RaiseException(code, 0, 0, None)
        except OSError:
            return True
        return False

    caught = []
    if mode in ("benign", "av"):
        if mode == "av":
            try:
                ctypes.string_at(0)  # 真的 access violation（ctypes 會接住，程式繼續）
            except OSError:
                caught.append("av")
        for code in (0x800706BA, 0x8001010D, 0x800706BA):
            if raise_code(code):
                caught.append(hex(code))
    elif mode == "segv":
        faulthandler._sigsegv()  # 真的閃退：程式到這裡結束
        return 0

    text = d.CRASH_NATIVE_LOG.read_text(encoding="utf-8", errors="replace")
    report = d.read_diagnostics_report()
    fb = feedback.collect_logs(logs)
    out = {
        "alive": True,
        "caught": caught,
        "fh": faulthandler.is_enabled(),
        "file_heads": [ln for ln in text.splitlines() if ln.startswith(("Windows fatal exception", "Fatal Python error"))],
        "file_last_header": [ln for ln in text.splitlines() if ln.startswith("=== ")][-1:],
        "report_heading": "【原生層閃退紀錄" in report,
        "report_has_code": "0x800706ba" in report.split("【Windows", 1)[0].replace("× ", "").lower() and "Windows fatal exception: code" in report,
        "report_has_av": "Windows fatal exception: access violation" in report,
        "report_note": [ln for ln in report.splitlines() if "內部例外" in ln],
        "fb_crash": fb.get("crash_native.log", ""),
        "log_info": [ln for ln in (d.LOG_FILE.read_text(encoding="utf-8", errors="replace").splitlines() if d.LOG_FILE.exists() else [])
                     if "crash_native.log" in ln],
    }
    print("CHILD_JSON " + json.dumps(out, ensure_ascii=False))
    return 0


def run_child(mode: str, base: Path) -> tuple:
    env = dict(os.environ, TLT_QUIET_NOTIFY="1", PYTHONIOENCODING="utf-8")
    p = subprocess.run([sys.executable, str(Path(__file__).resolve()), "--child", mode, str(base)],
                       capture_output=True, text=True, encoding="utf-8", errors="replace", env=env, timeout=120,
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    data = None
    for ln in p.stdout.splitlines():
        if ln.startswith("CHILD_JSON "):
            data = json.loads(ln[len("CHILD_JSON "):])
    return p.returncode, data, (p.stdout + p.stderr)[-500:]


# ------------------------------------------------------------------ 跟真實紀錄同一種格式的素材（路徑是通用的）
APP = "C:\\Program Files\\App\\_internal\\app\\"


def block(head: str, mark: int, cur_file: str = "entry.py", cur_func: str = "main") -> str:
    """faulthandler 寫出來的一筆：標題、空行、幾個執行緒、Current thread。mark 是這一筆獨有的行號。"""
    return (
        f"{head}\n\n"
        f"Thread 0x0000{mark:04x} (most recent call first):\n"
        f'  File "{APP}screen_ocr.py", line {mark} in _reader\n'
        '  File "threading.py", line 982 in run\n'
        '  File "threading.py", line 1045 in _bootstrap_inner\n'
        '  File "threading.py", line 1002 in _bootstrap\n\n'
        f"Thread 0x0001{mark:04x} (most recent call first):\n"
        '  File "threading.py", line 327 in wait\n'
        f'  File "{APP}name_cards.py", line {mark + 1} in _run\n'
        '  File "threading.py", line 982 in run\n\n'
        f"Current thread 0x0002{mark:04x} (most recent call first):\n"
        f'  File "{APP}{cur_file}", line {mark + 2} in {cur_func}\n'
        '  File "launcher.py", line 19 in <module>\n'
    )


def session(ts: str, pid: int) -> str:
    return f"\n=== Session start {ts} pid={pid} ===\n"


BENIGN = ("Windows fatal exception: code 0x8001010d", "Windows fatal exception: code 0x800706be",
          "Windows fatal exception: code 0x800706ba")
S1, S2, S3, S4, S5 = ("2026-01-02T10:00:00.000001", "2026-01-03T11:00:00.000002", "2026-01-04T12:00:00.000003",
                      "2026-01-05T13:00:00.000004", "2026-01-06T14:00:00.000005")


def fixture() -> str:
    return (
        session(S1, 1001) + block(BENIGN[0], 9100) + "\n" + block(BENIGN[1], 9200) + "\n" + block(BENIGN[2], 9300)
        + session(S2, 1002) + block(BENIGN[0], 9400) + "\n"
        + block("Windows fatal exception: access violation", 7100, "audio_capture.py", "_snapshot")
        + session(S3, 1003)
        + "Fatal Python error: Aborted\n\nCurrent thread 0x00007200 (most recent call first):\n"
        + '  File "threading.py", line 7200 in wait\n\n'
        + block("Windows fatal exception: access violation", 7300, "loader.py", "exec_module")
        + session(S4, 1004)
        + session(S5, 1005) + block(BENIGN[2], 9500) + "\n"
        + block("Windows fatal exception: code 0xc0000374", 7400) + "\n" + block(BENIGN[1], 9600)
    )


BENIGN_MARKS = (9100, 9200, 9300, 9400, 9500, 9600)
CRASH_MARKS = (7100, 7200, 7300, 7400)


def has_mark(text: str, mark: int) -> bool:
    return f"line {mark} in" in text


# ------------------------------------------------------------------ A 真的機制
def section_a_real_mechanism():
    print("A. 真的機制（另開程式）")
    with tempfile.TemporaryDirectory() as tmp:
        base = Path(tmp) / "one"
        (base / "logs").mkdir(parents=True)
        rc, r, tail = run_child("benign", base)
        if not check("A 丟了內部例外之後程式還活著（不是閃退）", rc == 0 and r is not None and r["alive"], tail):
            return
        check("A 三次例外都被接住、程式繼續", r["caught"] == ["0x800706ba", "0x8001010d", "0x800706ba"], r["caught"])
        check("A 前提：這種例外真的會被寫進 crash_native.log（寫法跟這台的紀錄一樣）",
              r["file_heads"] == ["Windows fatal exception: code 0x800706ba", "Windows fatal exception: code 0x8001010d",
                                  "Windows fatal exception: code 0x800706ba"], r["file_heads"])
        check("A Windows 自己處理掉的內部例外不算閃退：診斷畫面沒有「原生層閃退紀錄」", not r["report_heading"])
        check("A 診斷畫面不印它的堆疊", not r["report_has_code"])
        check("A 診斷畫面有一行說略過 3 筆、列出代碼",
              len(r["report_note"]) == 1 and "3 筆" in r["report_note"][0] and "0x800706ba × 2" in r["report_note"][0]
              and "0x8001010d × 1" in r["report_note"][0], r["report_note"])
        check("A 回報問題的附件不帶它的堆疊，只有那一行", "Windows fatal exception" not in r["fb_crash"]
              and "Thread 0x" not in r["fb_crash"] and "3 筆" in r["fb_crash"], r["fb_crash"][:200])
        check("A 原生層的錯誤收集還開著（faulthandler）", r["fh"] is True)

        # 下一次啟動：上一場留下的內部例外從檔案拿掉
        before = (base / "logs" / "crash_native.log").read_text(encoding="utf-8", errors="replace")
        check("A 前提：下次啟動之前，那 3 筆還在檔案裡", before.count("Windows fatal exception: code 0x800") == 3)
        rc3, r3, tail3 = run_child("start", base)
        if check("A 下次啟動正常", rc3 == 0 and r3 is not None, tail3):
            check("A 下次啟動把內部例外從檔案拿掉", r3["file_heads"] == [], r3["file_heads"])
            check("A 啟動紀錄寫了清掉幾筆（只有代碼與次數）",
                  len(r3["log_info"]) == 1 and "removed 3 benign" in r3["log_info"][0] and "0x800706ba x2" in r3["log_info"][0],
                  r3["log_info"])
            check("A 清完之後新的場次標題接在最後（檔案還能繼續寫）",
                  bool(r3["file_last_header"]) and r3["file_last_header"][0].startswith("=== Session start"), r3["file_last_header"])
            check("A 清完之後診斷畫面沒有標題也沒有說明", not r3["report_heading"] and r3["report_note"] == [], r3["report_note"])
            check("A 沒有留下暫存檔", not (base / "logs" / "crash_native.log.tmp").exists())

        # 同一個資料夾：真的閃退一次（程式結束），再啟動
        rc2, r2, tail2 = run_child("segv", base)
        text = (base / "logs" / "crash_native.log").read_text(encoding="utf-8", errors="replace")
        check("A 真的閃退：程式結束、沒有正常回報", rc2 != 0 and r2 is None, (rc2, tail2))
        check("A 真的閃退寫進了檔案", "Fatal Python error: Segmentation fault" in text, text[-300:])
        rc4, r4, tail4 = run_child("start", base)
        if check("A 閃退後再啟動正常", rc4 == 0 and r4 is not None, tail4):
            check("A 真的閃退一筆都沒有少（檔案裡還在）", r4["file_heads"] == ["Fatal Python error: Segmentation fault"], r4["file_heads"])
            check("A 真的閃退列在診斷畫面", r4["report_heading"])
            check("A 真的閃退附在回報裡", "Fatal Python error: Segmentation fault" in r4["fb_crash"], r4["fb_crash"][:200])
            check("A 沒有東西要清就不再寫清理紀錄", len(r4["log_info"]) == 1, r4["log_info"])

        # 真的 access violation（被接住，但分不出來 → 留著）＋內部例外
        base2 = Path(tmp) / "two"
        (base2 / "logs").mkdir(parents=True)
        rc5, r5, tail5 = run_child("av", base2)
        if check("A access violation 那一場跑得完", rc5 == 0 and r5 is not None, tail5):
            check("A 前提：access violation 與內部例外都寫進了檔案",
                  r5["file_heads"][:1] == ["Windows fatal exception: access violation"] and len(r5["file_heads"]) == 4, r5["file_heads"])
            check("A access violation 照樣列出來", r5["report_heading"] and r5["report_has_av"])
            check("A 同一場的內部例外不列、只算次數", not r5["report_has_code"] and len(r5["report_note"]) == 1 and "3 筆" in r5["report_note"][0],
                  r5["report_note"])
            check("A 回報裡有 access violation、沒有內部例外的標題",
                  "access violation" in r5["fb_crash"] and "code 0x800" not in r5["fb_crash"].split("（另有")[0], r5["fb_crash"][:300])


# ------------------------------------------------------------------ B 規則
def section_b_rules():
    print("B. 哪些代碼算內部例外")
    from app import diagnostics as d

    for code in ("0x8001010d", "0x800706ba", "0x800706be"):
        check(f"B 這台實際出現的 {code} 是內部例外", d.benign_native_code(f"Windows fatal exception: code {code}") == code)
    check("B 大寫也認得", d.benign_native_code("Windows fatal exception: code 0x800706BA") == "0x800706ba")
    check("B 其他失敗的 HRESULT 也算（0x80070005、0x80040154）",
          all(d.benign_native_code(f"Windows fatal exception: code {c}") for c in ("0x80070005", "0x80040154")))
    real = ("Windows fatal exception: access violation", "Windows fatal exception: stack overflow",
            "Windows fatal exception: int divide by zero", "Windows fatal exception: page error",
            "Windows fatal exception: code 0xc0000005", "Windows fatal exception: code 0xc0000374",
            "Windows fatal exception: code 0xc0000409", "Windows fatal exception: code 0xc000001d",
            "Windows fatal exception: code 0xc06d007e", "Windows fatal exception: code 0x80000003",
            "Windows fatal exception: code 0x80000001", "Windows fatal exception: code 0x80004005",
            "Windows fatal exception: code 0xe0000001", "Fatal Python error: Aborted",
            "Fatal Python error: Segmentation fault")
    for ln in real:
        check(f"B 這個當真的：{ln[-28:]}", d.benign_native_code(ln) == "")
    check("B 堆疊裡碰巧有那串字不算標題", d.benign_native_code('  File "x.py", line 1 in code 0x8001010d') == "")
    check("B 代碼後面多了字不算", d.benign_native_code("Windows fatal exception: code 0x8001010d and more") == "")
    check("B 空字串、亂碼不出錯", d.benign_native_code("") == "" and d.benign_native_code("\ufffd\ufffd") == "")


# ------------------------------------------------------------------ C 切段
def section_c_split():
    print("C. 切段（跟真實紀錄同一種格式）")
    from app import diagnostics as d

    text = fixture()
    segs = d.split_native_log(text)
    kinds = [k for k, _ in segs]
    check("C 五個場次標題", kinds.count("header") == 5, kinds)
    check("C 六筆內部例外、四筆閃退", kinds.count("benign") == 6 and kinds.count("crash") == 4, kinds)
    check("C 每一行都分到某一段（只少空行）",
          [ln for ln in text.splitlines() if ln.strip()] == [ln for _, ls in segs for ln in ls if ln.strip()])
    view, skipped = d.native_crash_view(text, max_lines=1000)
    joined = "\n".join(view)
    check("C Windows 自己處理掉的內部例外不算閃退：六筆的標題與堆疊都不在",
          not any(has_mark(joined, m) or has_mark(joined, m + 1) or has_mark(joined, m + 2) for m in BENIGN_MARKS)
          and "code 0x800" not in joined, joined[:300])
    check("C 真的閃退一筆都沒有少：四筆的每一行都在",
          all(has_mark(joined, m) for m in CRASH_MARKS) and all(has_mark(joined, m + 2) for m in (7100, 7300, 7400))
          and joined.count("Windows fatal exception: access violation") == 2 and "Fatal Python error: Aborted" in joined
          and "Windows fatal exception: code 0xc0000374" in joined)
    check("C 次數", skipped == {"0x8001010d": 2, "0x800706be": 2, "0x800706ba": 2}, skipped)
    check("C 內部例外緊接著閃退：閃退完整、前一筆不混進來",
          joined.index("line 7100 in") > joined.index(S2) and not has_mark(joined, 9400))
    check("C 閃退後面緊接的內部例外不算進那筆閃退（0xc0000374 之後的 9600）", not has_mark(joined, 9600))
    hdrs = [ln for ln in view if ln.startswith("=== ")]
    check("C 只列有閃退的場次，各一次、照順序", [h[18:44] for h in hdrs] == [S2, S3, S5], hdrs)
    check("C 一場兩筆閃退只帶一次場次標題", joined.count(S3) == 1)
    check("C 沒有閃退的場次（只有內部例外、什麼都沒有）不列", S1 not in joined and S4 not in joined)

    only_benign = session(S1, 1) + block(BENIGN[0], 9100) + session(S2, 2) + block(BENIGN[2], 9300)
    v2, s2 = d.native_crash_view(only_benign)
    check("C 只有內部例外：沒有東西可列", v2 == [] and s2 == {"0x8001010d": 1, "0x800706ba": 1}, (v2, s2))
    v3, s3 = d.native_crash_view(session(S1, 1) + session(S2, 2))
    check("C 只有場次標題：什麼都沒有", v3 == [] and s3 == {})
    check("C 空檔案", d.native_crash_view("") == ([], {}))

    # 截短後的檔案：開頭是半筆（分不出是哪一種）
    half = block(BENIGN[0], 9700).split("\n", 6)[6]
    trimmed = "=== (older entries trimmed 2026-01-07T00:00:00, was 600000 bytes) ===\n" + half + session(S2, 2) + block(
        "Windows fatal exception: access violation", 7500)
    segs_t = d.split_native_log(trimmed)
    check("C 截短後開頭的半筆單獨算一段", [k for k, _ in segs_t] == ["header", "orphan", "header", "crash"], [k for k, _ in segs_t])
    v4, s4 = d.native_crash_view(trimmed)
    check("C 半筆不列成閃退、後面的閃退照列", not has_mark("\n".join(v4), 9701) and has_mark("\n".join(v4), 7500) and s4 == {})

    long_view, _ = d.native_crash_view(fixture() * 30)
    check("C 預設最多 60 行", len(long_view) == d.NATIVE_VIEW_LINES == 60, len(long_view))
    check("C 取的是最後面的（最新的）", has_mark("\n".join(long_view), 7400))


# ------------------------------------------------------------------ D 清檔
def section_d_clean():
    print("D. 清檔")
    from app import diagnostics as d

    with tempfile.TemporaryDirectory() as tmp:
        p = Path(tmp) / "crash_native.log"
        text = fixture()
        p.write_bytes(text.replace("\n", "\r\n").encode("utf-8"))  # 真實檔案裡場次標題那幾行是 CRLF
        got = d.clean_native_log(p)
        check("D 回傳拿掉的次數", got == {"0x8001010d": 2, "0x800706be": 2, "0x800706ba": 2}, got)
        after = p.read_text(encoding="utf-8")
        keep = [ln for k, ls in d.split_native_log(text) if k != "benign" for ln in ls if ln.strip()]
        check("D 其他每一行原樣、順序不變", [ln for ln in after.splitlines() if ln.strip()] == keep)
        check("D 內部例外的每一行都不在了", not any(has_mark(after, m) for m in BENIGN_MARKS) and "code 0x800" not in after)
        check("D 五個場次標題都在（沒有閃退的場次也留著）", after.count("=== Session start") == 5)
        check("D 檔案變小", len(after) < len(text) * 0.6, (len(after), len(text)))
        before_bytes, mtime = p.read_bytes(), p.stat().st_mtime_ns
        time.sleep(0.05)
        check("D 再清一次：沒有東西、檔案完全沒動", d.clean_native_log(p) == {} and p.read_bytes() == before_bytes and p.stat().st_mtime_ns == mtime)
        check("D 清過的檔案再切一次結果一樣", d.native_crash_view(after, 1000)[0] == d.native_crash_view(text, 1000)[0])
        check("D 沒有暫存檔", not p.with_suffix(".log.tmp").exists())

        q = Path(tmp) / "none.log"
        raw = (session(S1, 1) + block("Windows fatal exception: access violation", 7100)).replace("\n", "\r\n").encode("utf-8")
        q.write_bytes(raw)
        check("D 沒有內部例外：不寫檔（位元組完全一樣）", d.clean_native_log(q) == {} and q.read_bytes() == raw)
        check("D 檔案不存在不出錯", d.clean_native_log(Path(tmp) / "missing.log") == {})
        e = Path(tmp) / "empty.log"
        e.write_bytes(b"")
        check("D 空檔案不出錯", d.clean_native_log(e) == {} and e.read_bytes() == b"")
        g = Path(tmp) / "garbage.log"
        g.write_bytes(b"\xff\xfe\x00garbage\n" + BENIGN[0].encode() + b"\n\nThread 0x1 (most recent call first):\n")
        check("D 開頭是亂碼也清得掉後面那筆", d.clean_native_log(g) == {"0x8001010d": 1} and b"garbage" in g.read_bytes())

        # 另一個執行中的程式開著這個檔（跟 App 自己開檔的方式一樣）：換不掉 → 不動
        h = Path(tmp) / "held.log"
        h.write_text(fixture(), encoding="utf-8", newline="\n")
        held_before = h.read_bytes()
        with h.open("a", encoding="utf-8", buffering=1) as fh:
            res = d.clean_native_log(h)
            fh.write("\n=== Session start 2026-01-08T00:00:00 pid=9 ===\n")
        check("D 檔案被別的程式開著：不動它、不出錯", res == {} and h.read_bytes().startswith(held_before), res)
        check("D 被開著時沒有留下暫存檔", not h.with_suffix(".log.tmp").exists())
        check("D 放開之後下一次就清得掉", sum(d.clean_native_log(h).values()) == 6)


# ------------------------------------------------------------------ E 診斷畫面與回報問題
def section_e_report():
    print("E. 診斷畫面與回報問題")
    from app import diagnostics as d
    from app import feedback

    saved = (d.LOGS_DIR, d.LOG_FILE, d.CRASH_NATIVE_LOG, d.HANG_LOG)
    with tempfile.TemporaryDirectory() as tmp:
        logs = Path(tmp) / "logs"
        logs.mkdir()
        d.LOGS_DIR, d.LOG_FILE, d.CRASH_NATIVE_LOG, d.HANG_LOG = logs, logs / "translator.log", logs / "crash_native.log", logs / "hang_watchdog.log"
        try:
            crash = logs / "crash_native.log"
            crash.write_text(session(S1, 1) + block(BENIGN[0], 9100) + session(S2, 2) + block(BENIGN[1], 9200), encoding="utf-8")
            rep = d.read_diagnostics_report()
            check("E 只有內部例外：診斷畫面沒有「原生層閃退紀錄」", "【原生層閃退紀錄" not in rep)
            check("E 只有內部例外：堆疊不在診斷畫面", not has_mark(rep, 9100) and "Windows fatal exception" not in rep)
            check("E 有一行說略過 2 筆", sum(1 for ln in rep.splitlines() if "內部例外" in ln and "2 筆" in ln) == 1)
            fb = feedback.collect_logs(logs)
            check("E 只有內部例外：回報的附件只有那一行", fb.get("crash_native.log", "").count("\n") == 0 and "2 筆" in fb.get("crash_native.log", ""),
                  fb.get("crash_native.log", "")[:200])

            crash.write_text(session(S1, 1) + session(S2, 2), encoding="utf-8")
            rep = d.read_diagnostics_report()
            check("E 只有場次標題：沒有標題、沒有說明", "【原生層閃退紀錄" not in rep and "內部例外" not in rep)
            check("E 只有場次標題：回報不附這個檔", "crash_native.log" not in feedback.collect_logs(logs))

            user_path = "C:\\Users\\bob\\AppData\\Local\\Programs\\App\\_internal\\app\\"
            crash.write_text(fixture().replace(APP, user_path), encoding="utf-8")
            rep = d.read_diagnostics_report()
            check("E 有真的閃退：診斷畫面有標題與那幾筆", "【原生層閃退紀錄" in rep and has_mark(rep, 7400) and has_mark(rep, 7300))
            check("E 有真的閃退：內部例外照樣不列", not any(has_mark(rep, m) for m in BENIGN_MARKS))
            check("E 說明那一行只有代碼與次數", any("6 筆" in ln and "0x8001010d × 2" in ln for ln in rep.splitlines()))
            fb = feedback.collect_logs(logs)["crash_native.log"]
            check("E 回報：真的閃退都在、內部例外不在", all(has_mark(fb, m) for m in CRASH_MARKS) and not any(has_mark(fb, m) for m in BENIGN_MARKS))
            check("E 回報：使用者名稱照樣遮蔽", "bob" not in fb and "<user>" in fb, fb[:200])
            check("E 回報：最後一行是略過幾筆", "6 筆" in fb.splitlines()[-1])
            check("E 回報：最多 120 行", len(feedback._native_crash_tail(crash.parent / "crash_native.log", 120).splitlines()) <= 121)
            crash.write_text(fixture() * 20, encoding="utf-8")
            check("E 回報：很多筆時也不超過 120 行＋說明", len(feedback.collect_logs(logs)["crash_native.log"].splitlines()) == 121)

            crash.unlink()
            check("E 沒有檔案：不出錯、沒有標題", "【原生層閃退紀錄" not in d.read_diagnostics_report() and "crash_native.log" not in feedback.collect_logs(logs))
        finally:
            d.LOGS_DIR, d.LOG_FILE, d.CRASH_NATIVE_LOG, d.HANG_LOG = saved

    src = (ROOT / "app" / "diagnostics.py").read_text(encoding="utf-8")
    i_clean, i_open = src.index("clean_native_log(CRASH_NATIVE_LOG)"), src.index('CRASH_NATIVE_LOG.open("a"')
    check("E 啟動時先清、再開檔附加（順序反了就換不掉檔）", i_clean < i_open)
    check("E 還是用 faulthandler 收全部（不關掉收集，只在讀的時候分）", "faulthandler.enable(file=_native_crash_fh, all_threads=True)" in src)
    note = d.native_skipped_note({"0x800706ba": 2, "0x8001010d": 1})
    check("E 說明只有一行、沒有路徑", "\n" not in note and "\\" not in note and "3 筆" in note)
    check("E 沒有略過就沒有說明", d.native_skipped_note({}) == "")


# ------------------------------------------------------------------ F 時序與花費
def section_f_timing():
    print("F. 時序與花費")
    from app import diagnostics as d

    with tempfile.TemporaryDirectory() as tmp:
        p = Path(tmp) / "crash_native.log"
        # 啟動時清過 → 執行中又發生內部例外（附加在後面）→ 還沒重新啟動就開診斷畫面
        p.write_text(fixture(), encoding="utf-8", newline="\n")
        d.clean_native_log(p)
        with p.open("a", encoding="utf-8", newline="\n") as f:
            f.write(session("2026-01-09T09:00:00.000009", 1009) + block(BENIGN[0], 9800) + "\n" + block(BENIGN[2], 9900))
        view, skipped = d.native_crash_view(p.read_text(encoding="utf-8"), 1000)
        check("F 啟動後才發生的內部例外：讀的時候就過濾掉", not has_mark("\n".join(view), 9800) and skipped == {"0x8001010d": 1, "0x800706ba": 1}, skipped)
        check("F 之前的閃退還是列得出來", all(has_mark("\n".join(view), m) for m in CRASH_MARKS))
        check("F 這一場沒有閃退 → 不列這一場的標題", "2026-01-09" not in "\n".join(view))
        # 執行中發生真的閃退之後（下一次啟動）
        with p.open("a", encoding="utf-8", newline="\n") as f:
            f.write("\n" + block("Windows fatal exception: stack overflow", 7600))
        view, _ = d.native_crash_view(p.read_text(encoding="utf-8"), 1000)
        j = "\n".join(view)
        check("F 內部例外之後同一場真的閃退：列出來、帶那一場的標題", has_mark(j, 7600) and "2026-01-09" in j and not has_mark(j, 9900))

        # 花費：檔案上限是 512 KB
        big = Path(tmp) / "big.log"
        unit = fixture()
        big.write_text(unit * (500_000 // len(unit) + 1), encoding="utf-8", newline="\n")
        size = big.stat().st_size
        text = big.read_text(encoding="utf-8")
        t0 = time.perf_counter()
        d.native_crash_view(text)
        t_view = time.perf_counter() - t0
        t0 = time.perf_counter()
        counts = d.clean_native_log(big)
        t_clean = time.perf_counter() - t0
        print(f"   {size // 1024} KB：切段＋挑出閃退 {t_view * 1000:.1f} ms、清檔（讀＋寫）{t_clean * 1000:.1f} ms")
        check("F 500 KB 的檔案切段不到 0.2 秒", t_view < 0.2, t_view)
        check("F 500 KB 的檔案清檔不到 0.5 秒（啟動時只做一次）", t_clean < 0.5 and sum(counts.values()) > 100, (t_clean, counts))

    src = (ROOT / "app" / "diagnostics.py").read_text(encoding="utf-8")
    body = src[src.index("def benign_native_code"):src.index("def get_logger")]
    check("F 沒有計時器、沒有背景執行緒（只在啟動與讀的時候做）", "QTimer" not in body and "Thread(" not in body and "sleep(" not in body)


def main() -> int:
    for section in (section_a_real_mechanism, section_b_rules, section_c_split, section_d_clean, section_e_report, section_f_timing):
        try:
            section()
        except Exception as exc:  # 一段壞掉不要讓後面的都沒跑
            import traceback

            traceback.print_exc()
            check(f"{section.__name__} 跑得完", False, repr(exc))
    print(f"passed {PASSES}")
    print("ALL_V335_PASSED" if OK else "V335_FAILED")
    return 0 if OK else 1


if __name__ == "__main__":
    if len(sys.argv) >= 4 and sys.argv[1] == "--child":
        sys.exit(_child(sys.argv[2], sys.argv[3]))
    sys.exit(main())
