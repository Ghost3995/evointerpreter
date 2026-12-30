# -*- coding: utf-8 -*-
"""v3.74：4.0 前的除錯（檢查員 2026-12-22 報告）。全部鎖螢幕可跑（不開視窗、不連外、不用顯示卡）。

A #102 開啟時資料檔被別的程式鎖住：這次讀不到，不能拿空的／預設值去蓋掉原檔（設定、糾正記憶、生詞本、視窗位置、搬家包）
B #103 智慧自動：任何一種失敗，只要還有別的翻譯可用就要接上（AI 離線 × 本機 LLM × 線上 × 語言包的全部組合）
C 新介面字 12 種語言要齊

舊版（3.73.0）跑這支要失敗。
"""
from __future__ import annotations

import ctypes
import itertools
import json
import logging
import os
import socket
import struct
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

FAILS: list = []
PASSES = 0


def check(name, cond, detail=""):
    global PASSES
    if cond:
        PASSES += 1
        print(f"  PASS  {name}")
    else:
        FAILS.append(name)
        print(f"  FAIL  {name}  -> {detail!r}"[:500])


class Locked:
    """像備份／同步程式那樣鎖住檔案。share=0：別人連讀都不行；share=1：別人可以讀、不能寫。"""

    def __init__(self, path: Path, share: int = 0) -> None:
        k = ctypes.WinDLL("kernel32", use_last_error=True)
        k.CreateFileW.restype = ctypes.c_void_p
        k.CreateFileW.argtypes = [ctypes.c_wchar_p, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p,
                                  ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p]
        k.CloseHandle.argtypes = [ctypes.c_void_p]
        self._k = k
        self._h = k.CreateFileW(str(path), 0x80000000, share, None, 3, 0, None)
        assert self._h not in (None, ctypes.c_void_p(-1).value), f"lock failed {ctypes.get_last_error()}"

    def release(self) -> None:
        if self._h:
            self._k.CloseHandle(self._h)
            self._h = None

    def __enter__(self):
        return self

    def __exit__(self, *a) -> None:
        self.release()


def attempt(fn) -> str:
    """使用者的動作（存檔）。舊版在檔案鎖住時會丟錯，不影響「原檔有沒有被蓋掉」的判斷。"""
    try:
        fn()
        return ""
    except OSError as exc:
        return type(exc).__name__


def section_config():
    print("A1. #102 設定檔")
    from app import config as C

    d = Path(tempfile.mkdtemp(prefix="t374_cfg_"))
    C.USER_DATA_DIR, C.CONFIG_PATH = d, d / "config.json"
    mine = C.AppConfig(glossary={"Kestrel": "紅隼"}, font_size_zh=33, wizard_done=True, perf_profile="custom", target_language="ja")
    mine.save()
    before = C.CONFIG_PATH.read_bytes()

    lock = Locked(C.CONFIG_PATH)
    t0 = time.monotonic()
    cfg = C.AppConfig.load()
    dt = time.monotonic() - t0
    check("A1 鎖著開啟：不跳首次設定精靈", cfg.wizard_done is True, cfg.wizard_done)
    check("A1 等待有上限（不到 UI 監看的 3.5 秒）", dt < 3.5, dt)
    check("A1 程式知道這次讀不到", getattr(C, "config_busy", lambda: False)())
    lock.release()  # 其他程式放開之後，程式照平常存檔（視窗位置、改設定）
    attempt(cfg.save)
    check("A1 放開之後存檔：原本的設定一個字都沒變", C.CONFIG_PATH.read_bytes() == before)
    again = C.AppConfig.load()
    check("A1 重開：詞彙表、字級、目標語言都在", (again.glossary, again.font_size_zh, again.target_language) == ({"Kestrel": "紅隼"}, 33, "ja"),
          (again.glossary, again.font_size_zh, again.target_language))
    again.font_size_zh = 30
    again.save()
    check("A1 重開之後存檔恢復正常", C.AppConfig.load().font_size_zh == 30)

    lock = Locked(C.CONFIG_PATH)
    threading.Timer(0.6, lock.release).start()
    got = C.AppConfig.load()
    check("A2 只鎖一下（0.6 秒）：等一下就讀到原本的設定", got.glossary == {"Kestrel": "紅隼"}, got.glossary)

    raw = json.loads(C.CONFIG_PATH.read_text(encoding="utf-8"))
    raw["config_version"] = 16  # 升級：讀得到、但寫不進去（別人開著、只允許讀）
    C.CONFIG_PATH.write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")
    with Locked(C.CONFIG_PATH, share=1):
        got = C.AppConfig.load()
    check("A3 升級時寫不進去：設定照用，不換成預設值", got.glossary == {"Kestrel": "紅隼"} and got.font_size_zh == 30, (got.glossary, got.font_size_zh))

    C.CONFIG_PATH.write_text("{broken", encoding="utf-8")
    got = C.AppConfig.load()
    check("A4 真的壞掉：照舊用預設值並留備份", got.wizard_done is False and len(list(d.glob("config.broken-*.json"))) >= 1)
    got.save()
    check("A4 真的壞掉：可以存檔", json.loads(C.CONFIG_PATH.read_text(encoding="utf-8"))["config_version"] == C.CONFIG_VERSION)
    C.CONFIG_PATH.unlink()
    C.AppConfig.load()
    check("A5 全新安裝：照舊建立設定檔", C.CONFIG_PATH.exists())


# 真的 entry.main()，只把畫面、翻譯流程和事件迴圈換成替身；設定檔由這個子行程自己鎖著，視窗「開好」之後放開並存檔
_MAIN_CHILD = r"""
import json, logging, sys
from pathlib import Path
from unittest.mock import MagicMock
root, d = Path(sys.argv[1]), Path(sys.argv[2])
sys.path[:0] = [str(root), str(root / "tests")]
from app import config as C
C.USER_DATA_DIR, C.CONFIG_PATH = d, d / "config.json"
import app.diagnostics as D
D.begin_run = lambda *a, **k: {}
D.end_run = lambda *a, **k: None
from app import entry as E, i18n
from test_374 import Locked, attempt
lang = sys.argv[3]
i18n.windows_ui_language = lambda: lang
E._register_instance_mutex = lambda: None
E.setup_diagnostics = lambda: logging.getLogger("t374")
E.UIHangWatchdog = E.TranslationPipeline = MagicMock()
E._log_first_frame = lambda *a: None
bridge, seen = MagicMock(), {}
lock = Locked(C.CONFIG_PATH)
def overlay(app, cfg, before_qml=None):
    seen["cfg"] = cfg
    i18n.set_language(cfg.ui_language)
    if before_qml:
        before_qml(bridge)
    return MagicMock(), bridge
E.create_overlay_engine = overlay
def fake_exec(self=None):
    lock.release()
    attempt(seen["cfg"].save)
    return 0
E.QApplication.exec = fake_exec
sys.argv = ["x"]
rc = E.main()
print("RESULT " + json.dumps({"rc": rc, "notes": [list(c.args) for c in bridge.notify_tray.call_args_list],
    "wizard": bridge.openFirstRunWizard.called, "news": bridge.maybe_show_whats_new.called}))
"""


def section_real_start():
    print("A1b. #102 真的走一次程式開啟的流程（entry.main）")
    import subprocess

    from app import i18n

    d = Path(tempfile.mkdtemp(prefix="t374_main_"))
    p = d / "config.json"
    raw = json.dumps({"config_version": 17, "font_size_zh": 33, "wizard_done": True, "glossary": {"Kestrel": "紅隼"}}, ensure_ascii=False)
    p.write_text(raw, encoding="utf-8")
    i18n_en = json.loads((ROOT / "app" / "i18n_en.json").read_text(encoding="utf-8"))["strings"]
    r = subprocess.run([sys.executable, "-X", "utf8", "-c", _MAIN_CHILD, str(ROOT), str(d), "en"], capture_output=True, text=True,
                       encoding="utf-8", timeout=90, env={**os.environ, "QT_QPA_PLATFORM": "offscreen"})
    line = next((ln for ln in r.stdout.splitlines() if ln.startswith("RESULT ")), "")
    got = json.loads(line[7:]) if line else {}
    check("A15 設定檔鎖著也開得起來", got.get("rc") == 0, (r.stdout + r.stderr)[-400:])
    want = i18n_en.get("設定檔正被其他程式使用，這次先用預設值，改的設定不會存檔；你原本的設定沒有被更動。請關閉程式再開一次")
    want = f"{want}\n{i18n_en.get('這次只用這台電腦上的翻譯，文字不會送到網路上。')}"  # v3.75（#104）
    check("A15 跳出說明，而且照介面語言（英文）", [n[1] for n in got.get("notes", [])] == [want], got.get("notes"))
    check("A15 不跳首次設定精靈、不跳新功能介紹", got.get("wizard") is False and got.get("news") is False, got)
    check("A15 關閉後設定檔一個字都沒變", p.read_text(encoding="utf-8") == raw)


def section_learned():
    print("A2. #102 糾正記憶")
    from app.learning import Change, LearnedMemory

    p = Path(tempfile.mkdtemp(prefix="t374_learn_")) / "learned.json"
    m = LearnedMemory(p)
    m.learn([Change("asr_fixes", "紅損", "紅隼"), Change("tm", "ship it", "出貨")])
    m.dismiss_terms(["Foo"])
    lock = Locked(p)
    m2 = LearnedMemory(p)
    lock.release()
    attempt(lambda: m2.learn([Change("asr_fixes", "凱斯", "凱思")]))
    m3 = LearnedMemory(p)
    check("A6 鎖著開啟、放開後又學一條：舊的都在、新的也在", m3.items("asr_fixes") == {"紅損": "紅隼", "凱斯": "凱思"} and m3.items("tm") == m.items("tm"),
          (m3.items("asr_fixes"), m3.items("tm")))
    check("A6 「不用了」的詞也在", m3.dismissed_terms() == ["Foo"], m3.dismissed_terms())

    before = p.read_bytes()
    with Locked(p):
        m4 = LearnedMemory(p)
        attempt(lambda: m4.learn([Change("mt_fixes", "甲方", "客戶")]))
    check("A7 一直鎖著：原檔不動", p.read_bytes() == before)
    check("A7 這次學到的還在記憶體裡", m4.items("mt_fixes") == {"甲方": "客戶"})
    getattr(m4, "recover", lambda: None)()
    m5 = LearnedMemory(p)
    check("A7 放開後（開始監聽／結束程式時）併好存檔", m5.items("mt_fixes") == {"甲方": "客戶"} and len(m5.items("asr_fixes")) == 2,
          (m5.items("mt_fixes"), m5.items("asr_fixes")))
    lock = Locked(p)
    m6 = LearnedMemory(p)
    lock.release()
    m6.clear()
    check("A8 使用者按清空：真的清空，不會併回來", LearnedMemory(p).counts() == {k: 0 for k in m6.counts()}, LearnedMemory(p).counts())


def section_vocab():
    print("A3. #102 生詞本")
    from app.vocab_book import VocabBook

    p = Path(tempfile.mkdtemp(prefix="t374_vocab_")) / "vocab_book.json"
    b = VocabBook(p)
    b.add_sentence("The titanium intuition was kinetic.", "一")
    b.set_known("titanium")
    old = set(b.words)
    check("A9 前置：收到至少兩個字", len(old) >= 2, old)
    lock = Locked(p)
    b2 = VocabBook(p)
    lock.release()
    b2.add_sentence("The procurement had intuition.", "二")
    attempt(b2.save)
    b3 = VocabBook(p)
    check("A9 鎖著開啟、放開後存檔：原本的字都在", old <= set(b3.words), sorted(old - set(b3.words)))
    check("A9 新收的字也在", "procurement" in b3.words, sorted(b3.words))
    check("A9 學會的標記、兩邊的次數和例句都併起來", b3.words.get("titanium", {}).get("known") is True
          and b3.words.get("intuition", {}).get("count") == 2 and len(b3.words["intuition"]["examples"]) == 2, b3.words.get("intuition"))
    before = p.read_bytes()
    with Locked(p):
        b4 = VocabBook(p)
        b4.add_sentence("The transcription was majestic.", "三")
        attempt(b4.save)
    check("A10 一直鎖著：原檔不動", p.read_bytes() == before)
    attempt(b4.save)
    check("A10 放開後再存：全部都在", (old | set(b4.words)) <= set(VocabBook(p).words) and "transcription" in VocabBook(p).words)
    p.write_text("{broken", encoding="utf-8")
    b5 = VocabBook(p)
    b5.save()
    check("A11 真的壞掉：留一份 .broken.json", (p.parent / "vocab_book.broken.json").exists())


def section_window_and_pack():
    print("A4. #102 視窗位置、搬家包")
    from app import team_pack as tp
    from app import window_memory as wm

    d = Path(tempfile.mkdtemp(prefix="t374_pack_"))
    p = d / "window_geometry.json"
    p.write_text(json.dumps({"A": [1, 2, 300, 400], "B": [5, 6, 700, 800]}), encoding="utf-8")
    wm.reset_for_tests(p)
    lock = Locked(p)
    wm.saved("A")
    lock.release()
    wm._load()["C"] = [9, 9, 99, 99]
    wm._save()
    got = json.loads(p.read_text(encoding="utf-8"))
    check("A12 視窗位置：原本記住的都在", set(got) == {"A", "B", "C"}, got)
    wm.reset_for_tests(None)

    import inspect

    fields = inspect.signature(tp.Places).parameters
    here = d / "here"
    here.mkdir()
    kw = {"config": here / "config.json", "learned": here / "learned.json", "vocab": here / "vocab_book.json", "backup_root": here / "bk"}
    places = tp.Places(**{k: v for k, v in kw.items() if k in fields})
    (here / "config.json").write_text(json.dumps({"config_version": 17, "font_size_zh": 31}), encoding="utf-8")
    (here / "learned.json").write_text(json.dumps({"version": 1, "asr_fixes": {"紅損": "紅隼"}}, ensure_ascii=False), encoding="utf-8")
    (here / "vocab_book.json").write_text(json.dumps({"version": 2, "words": {"titanium": {"word": "titanium"}}}), encoding="utf-8")
    before = {n: (here / n).read_bytes() for n in ("config.json", "learned.json", "vocab_book.json")}
    with Locked(here / "learned.json"):
        try:
            tp.export_move(d / "x.tltmove", places)
            r = "exported"
        except tp.TeamPackError as exc:
            r = str(exc)
    check("A13 匯出時糾正記憶讀不到：說清楚，不要默默少一份", "其他程式使用" in r, r)
    pack = tp.MovePack(**{k: v for k, v in {"files": {"config.json": {"font_size_zh": 20}, "learned.json": {"asr_fixes": {"a1": "b1"}}},
                                            "manifest": {}, "path": d / "x"}.items() if k in inspect.signature(tp.MovePack).parameters})
    with Locked(here / "vocab_book.json"):
        try:
            tp.apply_move(pack, places)
            r = "imported"
        except (tp.TeamPackError, OSError) as exc:
            r = str(exc) if isinstance(exc, tp.TeamPackError) else type(exc).__name__
    check("A14 匯入時有檔案讀不到：說清楚", "其他程式使用" in r, r)
    check("A14 匯入沒做成：三個檔都沒動（不會只匯入一半）", all((here / n).read_bytes() == b for n, b in before.items()))


# ---------------------------------------------------------------- B
MODES = ["off", "ok", "400", "500", "hang", "drop", "drop_mid", "badjson", "nochoices", "empty", "nullcontent", "wronglang"]
SENTENCES = ("We will ship the first batch on Friday.", "Please check the budget before the meeting.")
HY, PACK, ONLINE, LLM = "離線翻好的句子", "語言包翻好的句子", "線上翻好的句子", "本機模型翻好的句子"
state = {"mode": "ok"}


class FakeLLM(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def _send(self, code, obj, raw=None, ctype="application/json"):
        b = raw if raw is not None else json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def do_GET(self):
        self._send(200, {"object": "list", "data": [{"id": "qwen-7b", "object": "model"}]})

    def do_POST(self):
        self.rfile.read(int(self.headers.get("Content-Length") or 0))
        m = state["mode"]
        texts = {"ok": LLM, "empty": "", "nullcontent": None, "wronglang": "This is just English again, sorry."}
        if m in texts:
            self._send(200, {"choices": [{"message": {"content": texts[m]}}]})
        elif m in ("400", "500"):
            self._send(int(m), {"error": {"message": "No models loaded"}})
        elif m == "hang":
            time.sleep(6)
            self.close_connection = True
        elif m == "drop":
            self.connection.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("hh", 1, 0))
            self.connection.close()
            self.close_connection = True
        elif m in ("drop_mid", "sse_drop"):
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream" if m == "sse_drop" else "application/json")
            self.send_header("Content-Length", "5000")
            self.end_headers()
            body = 'data: {"choices":[{"delta":{"content":"本機模型翻到一半"}}]}\n\n' if m == "sse_drop" else '{"cho'
            self.wfile.write(body.encode())
            self.wfile.flush()
            self.connection.shutdown(socket.SHUT_RDWR)
            self.close_connection = True
        elif m == "badjson":
            self._send(200, None, b"<html>oops</html>")
        elif m == "nochoices":
            self._send(200, {"choices": []})

    def handle_one_request(self):
        try:
            super().handle_one_request()
        except (OSError, ValueError):
            self.close_connection = True

    def finish(self):
        try:
            super().finish()
        except (OSError, ValueError):
            pass


class FakeHymt:
    """AI 離線翻譯：ok／reject（這句翻不出來）／starting（一直沒好）／warming（等一下就好）。"""

    def __init__(self, st):
        self.st = st
        self.waited = 0

    def ready(self):
        return self.st in ("ok", "reject")

    def usable(self):
        return True

    def too_slow(self):
        return False

    def installed_runtime(self):
        return "cpu"

    def state(self):
        return ("ready" if self.ready() else "starting"), ""

    def start_async(self, *a, **k):
        return True

    def wait_ready(self, timeout):
        self.waited += 1
        if self.st == "warming":
            self.st = "ok"
        return self.st == "ok"

    def translate(self, text, src, dst, *, interim=False):
        from app.local_mt import HymtUnavailable

        if self.st == "ok":
            return HY
        raise HymtUnavailable("output untranslated" if self.st == "reject" else "starting")

    def release(self, *a, **k):
        pass


def make_mgr(st, pack):
    """真的 OfflineNmtManager（判斷有沒有路可走的程式就是出錯的地方，不能用假的），只換掉引擎和語言包檔案。"""
    from app.offline_nmt import OfflineNmtManager, OfflinePackMissingError

    mgr = OfflineNmtManager(Path(tempfile.gettempdir()) / "t374_no_packs")
    mgr.hymt = FakeHymt(st)
    mgr._big_for_sentence = lambda: None
    mgr._argos_route_exists = lambda s, d: pack
    real_installed = mgr.is_installed
    mgr.is_installed = lambda pid: pack if pid == "en_zt" else real_installed(pid)

    def argos(*_a):
        if pack:
            return PACK, "離線 NMT"
        raise OfflinePackMissingError("no route")

    mgr._translate_argos = argos
    return mgr


def run_one(hy, online, pack, marked, llm_off=False, provider="auto_best", url="", stream=False):
    from app import config as C
    from app import translator as T

    cfg = C.AppConfig(translator_provider=provider, source_language="en", target_language="zh-TW", glossary={}, llm_timeout_s=3.0)
    if url:
        cfg.translator_base_url, cfg.translator_model = url, "qwen-7b"
    mgr = make_mgr(hy, pack)
    tr = T.LiveTranslator(cfg, offline_mgr=mgr)
    calls = [0]
    if llm_off:
        tr._llm_skip_until = time.monotonic() + 999

    def fake_online(text, a, b, svc):
        calls[0] += 1
        if online:
            return ONLINE
        raise ConnectionError("offline")

    tr._translate_online = fake_online
    if marked:
        tr._online_down_until = time.monotonic() + 60
    out = []
    for s in SENTENCES:
        t0 = time.perf_counter()
        try:
            if stream:
                with tr.partial_sink(lambda _t: None):
                    r = tr.translate(s, detected_lang="en") or "EMPTY"
            else:
                r = tr.translate(s, detected_lang="en") or "EMPTY"
        except Exception as exc:  # noqa: BLE001
            r = f"FAIL {type(exc).__name__}: {exc}"
        out.append((r, round(time.perf_counter() - t0, 2)))
    tr.close()
    return out, calls[0], mgr


def section_matrix():
    print("B. #103 智慧自動：只要還有一種翻譯可用就不能翻譯失敗")
    from app import config as C
    from app import learning
    from app import translator as T

    d = Path(tempfile.mkdtemp(prefix="t374_mx_"))
    C.USER_DATA_DIR, C.CONFIG_PATH = d, d / "config.json"
    learning._shared = learning.LearnedMemory(d / "learned.json")
    srv = ThreadingHTTPServer(("127.0.0.1", 0), FakeLLM)
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        dead = s.getsockname()[1]
    url = f"http://127.0.0.1:{srv.server_address[1]}/v1"
    T.LMSTUDIO_AUTO_URL, T.OLLAMA_AUTO_URL = url, f"http://127.0.0.1:{dead}/v1"
    good = {HY, PACK, ONLINE, LLM}
    total = 0
    with ThreadPoolExecutor(8) as pool:
        for llm in MODES:
            state["mode"] = llm
            combos = [(h, o, p, mk) for h, o, p, mk in itertools.product(("ok", "reject", "starting", "warming"), (True, False), (True, False), (False, True))
                      if not (h == "ok" and llm != "off") and not (mk and llm != "off")]
            # ok：一次跑一個。8 條連線同時擠這個假伺服器會碰到 0.3 秒連線上限（3.75.1 檢查：同時 8 個 1440 句失敗 30 句，一次 1 個 720 句 0 句），那是測試的問題，不是翻譯程式
            run_all = map if llm == "ok" else pool.map
            res = list(run_all(lambda c, off=llm == "off": run_one(*c, llm_off=off), combos))
            total += len(combos)
            bad = []
            for (h, o, p, mk), (out, n, _m) in zip(combos, res):
                possible = h in ("ok", "warming") or llm == "ok" or o or p
                for i, (r, dt) in enumerate(out):
                    # 完全沒有別的翻譯可用時：說翻譯失敗；LLM 有回但不像譯文（empty／wronglang）照 3.9 的規則顯示清理後的字（空的就只有原文）
                    told = r.startswith("FAIL") or llm in ("empty", "wronglang")
                    if (possible and r not in good) or (not possible and not told) or dt > 4.5:
                        bad.append(f"AI離線={h} 線上={'通' if o else '斷'} 語言包={'有' if p else '無'} 標記斷線={mk} 第{i + 1}句：{r[:60]} {dt}s")
            check(f"B1 本機 LLM「{llm}」：{len(combos)} 種組合，有路可走就翻得出來、不超過 4.5 秒", not bad, bad[:3])
        check("B1 組合數沒有縮水", total >= 112, total)

        state["mode"] = "ok"
        out, n, _ = run_one("reject", True, False, True, llm_off=True)
        check("B2 檢查報告的原例：AI 離線這句翻不出來、線上剛被標成斷線、沒有語言包 → 真的去試線上", [r for r, _ in out] == [ONLINE] * 2 and n == 2, (out, n))
        out, n, mgr = run_one("reject", False, True, False, llm_off=True)
        check("B3 線上真的斷了、有語言包：第二句直接走語言包，不再等線上", [r for r, _ in out] == [PACK] * 2 and n == 1, (out, n))

        T.llm_stream_on = lambda: True
        state["mode"] = "sse_drop"
        out, n, _ = run_one("reject", True, False, False, stream=True)
        check("B4 本機 LLM 一邊回一邊斷線：改用線上，不留半句", [r for r, _ in out] == [ONLINE] * 2, out)

        for m in ("drop", "drop_mid", "badjson", "nochoices"):
            state["mode"] = m
            out, n, mgr = run_one("ok", True, True, False, provider="lm_studio", url=url)
            check(f"B5 指定 LM Studio「{m}」：說清楚、不自己換來源（U33）",
                  all(r.startswith("FAIL RuntimeError: LM Studio") and "智慧自動" in r for r, _ in out) and n == 0, (out, n))
    srv.shutdown()


def section_i18n():
    print("C. 新介面字")
    from app import i18n

    src = "\n".join((ROOT / "app" / f).read_text(encoding="utf-8") for f in ("entry.py", "team_pack.py", "translator.py"))
    texts = ("設定檔正被其他程式使用，這次先用預設值，改的設定不會存檔；你原本的設定沒有被更動。請關閉程式再開一次",
             "這台的資料檔正被其他程式使用，請稍後再試。", "翻譯服務回的內容讀不出譯文")
    check("C1 三句都真的用在程式裡", all(t in src for t in texts))
    for lang in ("en", "ja", "ko", "vi", "th", "id", "es", "de", "fr", "pt"):
        table = json.loads((ROOT / "app" / f"i18n_{lang}.json").read_text(encoding="utf-8"))["strings"]
        check(f"C2 {lang}：3 句都有翻譯", all(table.get(t) for t in texts))
    check("C3 簡中自動轉換", "设置" in i18n.to_cn(texts[0]) or "设定" in i18n.to_cn(texts[0]), i18n.to_cn(texts[0]))
    entry = (ROOT / "app" / "entry.py").read_text(encoding="utf-8")
    check("C4 開啟時的系統匣通知照介面語言（以前英文介面也顯示中文）", "i18n.t(first_run_notice)" in entry and ', first_run_notice, delay' not in entry)


def main() -> int:
    logging.disable(logging.CRITICAL)
    for fn in (section_config, section_real_start, section_learned, section_vocab, section_window_and_pack, section_matrix, section_i18n):
        t0 = time.monotonic()
        try:
            fn()
        except Exception as exc:  # noqa: BLE001
            import traceback

            traceback.print_exc()
            check(f"{fn.__name__} ran without exceptions", False, repr(exc))
        print(f"  ({time.monotonic() - t0:.1f} s)")
    print(f"passed {PASSES}, failed {len(FAILS)}")
    if FAILS:
        print("SOME_374_CHECKS_FAILED")
        return 1
    print("ALL_374_PASSED")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
