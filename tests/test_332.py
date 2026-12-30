"""v3.32 回歸測試：慢電腦上譯文更快出現。

1. 一句定稿時，這句還在翻的預翻譯就停掉（3.31：它繼續翻完才丟掉，這段時間跟定稿搶翻譯引擎，定稿要花快三倍的時間）。
2. 「這台電腦太慢、不用 AI 離線翻譯」的門檻 2.0 → 1.5 秒；
   太慢不等於不能用：沒有線上、也沒有離線語言包可翻時，照樣用它（慢也比沒有好）。
3. 量測工具 tools/app_cpu_bench.py --slow：把 CPU 調慢。

A 規則（真的 LiveTranslator、會等「取消」的假引擎）
B 真的 HTTP：LlamaServer.chat 逐塊收、中途取消、逾時（假的 llama-server）
C 整條流程（真的管線、假辨識）：定稿到了預翻譯馬上停、定稿不被拖慢；原文一樣的不停；別句的不停
D 門檻與最後手段（假的 llama-server）
E 量測工具：調慢真的有慢、放行比例、組合寫法
F 真的 llama.cpp（開發機上有才跑）：取消之後引擎真的空出來
"""
from __future__ import annotations

import hashlib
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
sys.path.insert(0, str(ROOT / "tests"))
sys.path.insert(0, str(ROOT / "tools"))
os.environ.setdefault("TLT_QUIET_NOTIFY", "1")

import app.config as cfg_mod  # noqa: E402

_TMP = Path(tempfile.mkdtemp(prefix="tlt_332_"))
cfg_mod.USER_DATA_DIR = _TMP
cfg_mod.CONFIG_PATH = _TMP / "config.json"

import httpx  # noqa: E402

import app.translator as tr_mod  # noqa: E402
from app import local_mt, offline_nmt  # noqa: E402
from app.config import AppConfig  # noqa: E402
from app.local_mt import HymtEngine, HymtUnavailable  # noqa: E402
from app.offline_nmt import HYMT_LABEL  # noqa: E402
from app.translator import LiveTranslator  # noqa: E402

FAKE = ROOT / "tests" / "fake_llama_server.py"
FAILS: list = []


def check(name, cond, detail=""):
    print(("  PASS  " if cond else "  FAIL  ") + name + ("" if cond else f"  -> {str(detail)[:500]}"), flush=True)
    if not cond:
        FAILS.append(name)


def wait_for(cond, timeout=3.0, step=0.005):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(step)
    return bool(cond())


class FakeMem:
    def tm_lookup(self, src):
        return None

    def apply_mt(self, text):
        return text

    def apply_asr(self, text):
        return text


class FakeHymt:
    def __init__(self, owner):
        self._o = owner

    def usable(self):
        return True

    def ready(self):
        return True

    def state(self):
        return ("ready", "")


class WaitingMgr:
    """假的離線翻譯管理員。AI 離線翻譯每次要花 preview_s／final_s 秒，期間一直看「取消」的事件（跟真的 LlamaServer.chat 一樣），
    每一次呼叫記下：原文、是不是預翻譯、開始、結束、是不是被取消。"""

    def __init__(self, preview_s=1.2, final_s=0.15):
        self.preview_s, self.final_s = preview_s, final_s
        self.recs: list = []
        self.other: list = []
        self.hymt = FakeHymt(self)
        self.lock = threading.Lock()

    def hymt_usable(self, dst_lang="zh-TW"):
        return True

    def can_translate(self, src, dst, text_hint=""):
        return True

    def hymt_translate(self, text, src_lang, dst_lang, interim=False):
        cur = getattr(local_mt, "current_cancel", None)  # 舊版沒有：當作沒有取消事件（看得到舊版行為）
        ev = cur() if (interim and cur is not None) else None
        rec = {"text": text, "interim": bool(interim), "t0": time.monotonic(), "t1": None, "cancelled": False, "had_event": ev is not None}
        with self.lock:
            self.recs.append(rec)
        end = rec["t0"] + (self.preview_s if interim else self.final_s)
        try:
            while time.monotonic() < end:
                if ev is not None and ev.is_set():
                    rec["cancelled"] = True
                    raise local_mt.PreviewCancelled()
                time.sleep(0.004)
            return f"〔{text}〕"
        finally:
            rec["t1"] = time.monotonic()

    def translate(self, text, src_lang, dst_lang, *, use_hymt=True, interim=False):
        if use_hymt:
            return self.hymt_translate(text, src_lang, dst_lang, interim=interim), HYMT_LABEL
        with self.lock:
            self.other.append(text)
        return f"［{text}］", "離線語言包"


def make(provider="auto_best", preview_s=1.2, final_s=0.15, **kw):
    cfg = AppConfig()
    cfg.translator_provider = provider
    cfg.source_language, cfg.target_language = "en", "zh-TW"
    cfg.glossary = {}
    for k, v in kw.items():
        setattr(cfg, k, v)
    mgr = WaitingMgr(preview_s, final_s)
    tr = LiveTranslator(cfg, offline_mgr=mgr)
    tr._resolve_endpoint = lambda c: ("offline", "", "", "offline")
    return cfg, mgr, tr


S1 = "Does that make sense?"
S2 = "We should update the firmware first."


def run_preview(tr, text):
    """在另一條執行緒送預翻譯；回傳 (執行緒, 結果箱)。結果箱：out、cancelled（那條執行緒自己問 preview_was_cancelled）、secs。"""
    box: dict = {}

    def go():
        t0 = time.monotonic()
        try:
            box["out"] = tr.translate(text, detected_lang="en", is_interim=True)
        except Exception as exc:
            box["exc"] = exc
        box["cancelled"] = tr.preview_was_cancelled()
        box["secs"] = time.monotonic() - t0

    t = threading.Thread(target=go, daemon=True)
    t.start()
    return t, box


def section_rules():
    print("[A] 規則（真的翻譯器、會等取消的假引擎）")
    real_shared = tr_mod.learning.shared
    tr_mod.learning.shared = lambda: FakeMem()
    try:
        _section_rules()
    finally:
        tr_mod.learning.shared = real_shared


def _section_rules():
    # A1 沒有預翻譯在跑：取消不做任何事
    cfg, mgr, tr = make()
    check("沒有預翻譯在跑時，取消回 False、什麼都不動", tr.cancel_preview("x") is False and tr.preview_cancels == 0)

    # A2 預翻譯在跑、定稿的原文不同 → 馬上停；不是失敗：不換引擎、不記住
    t, box = run_preview(tr, S1)
    check("預翻譯真的送到引擎了（前提）", wait_for(lambda: len(mgr.recs) == 1 and mgr.recs[0]["had_event"]), mgr.recs)
    t0 = time.monotonic()
    sent = tr.cancel_preview(unless_text=S2)
    t.join(2.0)
    took = time.monotonic() - t0
    check("取消有送出，預翻譯在 0.2 秒內結束（原本要 1.2 秒）", sent is True and not t.is_alive() and took < 0.2, (sent, took))
    check("被取消的預翻譯回空字串、沒有例外", box.get("out") == "" and "exc" not in box, box)
    check("那條執行緒知道是「被取消」不是失敗", box.get("cancelled") is True and tr.preview_cancels == 1, (box, tr.preview_cancels))
    check("被取消不會改用別的引擎（離線語言包沒被叫到）", mgr.other == [], mgr.other)
    check("被取消的不會被記住（之後同一段照樣要翻）", not tr._memo and not tr._memo_inflight, (dict(tr._memo), dict(tr._memo_inflight)))
    out = tr.translate(S1, detected_lang="en")
    check("之後這一段的定稿照常翻譯", out == f"〔{S1}〕" and mgr.recs[-1]["interim"] is False and mgr.recs[-1]["cancelled"] is False, (out, mgr.recs[-1]))

    # A3 定稿的原文跟正在翻的預翻譯一樣 → 不取消，定稿等它、只翻一次（3.31 的沿用不能被打壞）
    cfg, mgr, tr = make(preview_s=0.4)
    t, box = run_preview(tr, S1)
    wait_for(lambda: len(mgr.recs) == 1)
    sent = tr.cancel_preview(unless_text="  " + S1 + " ")
    out = tr.translate(S1, detected_lang="en")
    t.join(2.0)
    check("原文一樣（前後空白不算）：不取消", sent is False and box.get("cancelled") is False and tr.preview_cancels == 0, (sent, box))
    check("定稿等那一次預翻譯的結果，引擎只被叫 1 次", out == f"〔{S1}〕" and len(mgr.recs) == 1 and tr.memo_hits == 1, (out, mgr.recs, tr.memo_hits))

    # A4 定稿翻譯不能被取消
    cfg, mgr, tr = make(final_s=0.3)
    done: dict = {}
    th = threading.Thread(target=lambda: done.update(out=tr.translate(S2, detected_lang="en")), daemon=True)
    th.start()
    wait_for(lambda: len(mgr.recs) == 1)
    sent = tr.cancel_preview(unless_text="anything")
    th.join(2.0)
    check("定稿在翻的時候沒有「可取消」的事件、取消回 False、定稿照常翻完",
          sent is False and mgr.recs[0]["had_event"] is False and done.get("out") == f"〔{S2}〕", (sent, mgr.recs, done))

    # A5 取消之後下一次預翻譯是全新的：不會一開始就被上一次的取消帶走
    cfg, mgr, tr = make(preview_s=0.15)
    t, box = run_preview(tr, S1)
    wait_for(lambda: len(mgr.recs) == 1)
    tr.cancel_preview("other")
    t.join(2.0)
    t2, box2 = run_preview(tr, S2)
    t2.join(2.0)
    check("取消只影響那一次；下一次預翻譯正常翻完", box2.get("out") == f"〔{S2}〕" and box2.get("cancelled") is False, box2)
    check("同一次取消送兩遍只算一次", tr.preview_cancels == 1 and tr.cancel_preview("x") is False, tr.preview_cancels)

    # A6 詞彙表流程（同一句可能送兩次）：取消後不會再送第二次
    cfg, mgr, tr = make(glossary={"ETA": "預計時間（ETA）"})
    t, box = run_preview(tr, "What is the ETA for the firmware?")
    wait_for(lambda: len(mgr.recs) == 1)
    tr.cancel_preview("other")
    t.join(2.0)
    time.sleep(0.05)
    check("有詞彙表時取消：整個流程停下來，不再送第二次", len(mgr.recs) == 1 and box.get("cancelled") is True and box.get("out") == "", (mgr.recs, box))

    # A7 停不下來的引擎（免費線上）：取消只是記號，翻譯照常完成、結果照用，不算被取消
    cfg, mgr, tr = make(provider="free_builtin")
    tr._resolve_endpoint = lambda c: ("online", "", "", "google")
    gate = threading.Event()

    def online(cfg_, text, src, dst, model):
        gate.wait(2.0)
        return f"《{text}》"

    tr._online_with_terms = online
    t, box = run_preview(tr, S1)
    wait_for(lambda: tr._preview_call is not None)
    tr.cancel_preview("other")
    gate.set()
    t.join(2.0)
    check("線上翻譯不會被中斷：譯文照常回來、不算被取消", box.get("out") == f"《{S1}》" and box.get("cancelled") is False and tr.preview_cancels == 0, box)

    # A8 引擎不能用（啟動中）時的預翻譯照 3.31 走備援，不受影響
    cfg, mgr, tr = make()
    real = mgr.hymt_translate
    mgr.hymt_translate = lambda *a, **k: (_ for _ in ()).throw(HymtUnavailable("starting"))
    out = tr.translate(S1, detected_lang="en", is_interim=True)
    mgr.hymt_translate = real
    check("AI 離線翻譯還沒就緒：預翻譯照舊改用其他引擎", out == f"［{S1}］" and tr.preview_was_cancelled() is False, out)


# ---------------------------------------------------------------------------
# 假的 llama-server
# ---------------------------------------------------------------------------
MODEL_BYTES = b"GGUF" + os.urandom(4096)
REAL_MODEL = local_mt.MODEL
FAKE_MODEL = local_mt.Artifact("fake-model.gguf", "https://t.invalid/model.gguf", hashlib.sha256(MODEL_BYTES).hexdigest(), len(MODEL_BYTES))


def fake_install(base: Path, runtime: str, extra: dict | None = None) -> HymtEngine:
    """假的安裝（模型換成小檔）。呼叫前 local_mt.MODEL 要是 FAKE_MODEL（section_http／section_threshold 自己換、自己還原）。"""
    d = base / local_mt.HYMT_PACK_ID
    (d / runtime).mkdir(parents=True, exist_ok=True)
    (d / runtime / "llama-server.exe").write_bytes(b"MZ")
    (d / FAKE_MODEL.name).write_bytes(MODEL_BYTES)
    m = {"runtime": runtime, "llama_build": local_mt.LLAMA_BUILD, "model": FAKE_MODEL.name, "model_sha256": FAKE_MODEL.sha256}
    m.update(extra or {})
    (d / "install.json").write_text(json.dumps(m), encoding="utf-8")
    eng = HymtEngine(base)
    eng.cmd_override = [sys.executable, str(FAKE)]
    return eng


def fake_env(mode="ok", delay=0.0, chunk_delay=0.02, events: Path | None = None):
    os.environ["FAKE_LLAMA_MODE"] = mode
    os.environ["FAKE_LLAMA_DELAY"] = str(delay)
    os.environ["FAKE_LLAMA_DIE_AFTER"] = "0"
    os.environ["FAKE_LLAMA_CHUNK_DELAY"] = str(chunk_delay)
    os.environ.pop("FAKE_LLAMA_ARGV", None)
    if events is None:
        os.environ.pop("FAKE_LLAMA_EVENTS", None)
    else:
        os.environ["FAKE_LLAMA_EVENTS"] = str(events)


def events_of(path: Path) -> list:
    return path.read_text(encoding="utf-8").split("\n")[:-1] if path.is_file() else []


def section_http():
    local_mt.MODEL = FAKE_MODEL
    try:
        _section_http()
    finally:
        local_mt.MODEL = REAL_MODEL
        fake_env()


def _section_http():
    print("[B] 真的 HTTP：逐塊收、中途取消、逾時（假的 llama-server）")
    events = _TMP / "events_b.txt"
    fake_env(chunk_delay=0.03, events=events)
    eng = fake_install(_TMP / "b_fast", "cuda")
    eng.start_async(2)
    if not eng.wait_ready(30):
        check("假的 llama-server 啟動（前提）", False, eng.state())
        return
    srv = eng._server
    text = "The quick brown fox jumps over the lazy dog near the river bank today."
    prompt = local_mt.build_prompt(text, "en", "zh-TW")
    try:
        plain = srv.chat(prompt, max_tokens=64, timeout=5.0)
        n0 = len(events_of(events))
        streamed = srv.chat(prompt, max_tokens=64, timeout=5.0, cancel=threading.Event())
        ev_now = events_of(events)
        check("可取消的請求逐塊收，拼起來跟一次收完的一模一樣", streamed == plain and len(plain) > 20, (plain, streamed))
        wait_for(lambda: len(events_of(events)) >= 1, 2.0)  # 伺服器送完最後一塊才記一筆，可能比用戶端收完晚一點
        ev_now = events_of(events)
        check("沒給取消事件的請求不走逐塊（定稿、校正照舊）", n0 == 0 and len(ev_now) == 1 and ev_now[0].startswith("stream_done"), (n0, ev_now))

        # 中途取消：0.15 秒後喊停 → 很快丟 PreviewCancelled，伺服器看到對方斷線、沒把整句送完
        cancel = threading.Event()
        threading.Timer(0.15, cancel.set).start()
        t0 = time.monotonic()
        err = None
        try:
            srv.chat(prompt, max_tokens=64, timeout=5.0, cancel=cancel)
        except Exception as exc:
            err = exc
        took = time.monotonic() - t0
        full_s = len(plain) / 2 * 0.03
        check("中途取消：丟 PreviewCancelled，而且比整句收完快很多", isinstance(err, local_mt.PreviewCancelled) and took < min(0.5, full_s * 0.6), (repr(err), took, full_s))
        check("伺服器看到連線斷了、沒把整句送完（真的 llama-server 就是靠這個停下來）",
              wait_for(lambda: any(e.startswith("disconnect") for e in events_of(events)), 3.0), events_of(events))
        sent = [int(e.split()[1]) for e in events_of(events) if e.startswith("disconnect")]
        check("斷線時只送了一部分", sent and sent[0] < len(plain) // 2, (sent, len(plain)))

        # 還沒送就已經取消：不送
        n1 = len(events_of(events))
        pre = threading.Event()
        pre.set()
        err = None
        try:
            srv.chat(prompt, max_tokens=64, timeout=5.0, cancel=pre)
        except Exception as exc:
            err = exc
        time.sleep(0.1)
        check("送出之前就取消了：不送請求", isinstance(err, local_mt.PreviewCancelled) and len(events_of(events)) == n1, (repr(err), events_of(events)))

        # 取消之後同一個伺服器照常服務下一個請求
        again = srv.chat(prompt, max_tokens=64, timeout=5.0)
        check("取消之後下一個請求正常", again == plain, again)

        # 引擎這一層：只有「預翻譯＋有人給了取消事件」才逐塊；定稿永遠不逐塊
        n2 = len(events_of(events))
        a = eng.translate("Hello there.", "en", "zh-TW", interim=True)
        with local_mt.cancellable(threading.Event()):
            b = eng.translate("Hello there.", "en", "zh-TW", interim=True)
            c = eng.translate("Hello there.", "en", "zh-TW", interim=False)
        wait_for(lambda: len(events_of(events)) > n2, 2.0)
        time.sleep(0.1)
        evs = events_of(events)[n2:]
        check("引擎：有取消事件的預翻譯才逐塊收；定稿不逐塊；三次譯文一樣", a == b == c and len(evs) == 1 and evs[0].startswith("stream_done"), (a, b, c, evs))
        check("取消事件只在 with 區塊裡有效", local_mt.current_cancel() is None)

        # 引擎這一層的取消：丟 PreviewCancelled，不是「引擎不能用」；引擎狀態不變、不會被重啟
        cancel = threading.Event()
        threading.Timer(0.1, cancel.set).start()
        err = None
        try:
            with local_mt.cancellable(cancel):
                eng.translate(text, "en", "zh-TW", interim=True)
        except Exception as exc:
            err = exc
        check("引擎：取消丟的是 PreviewCancelled（不是 HymtUnavailable），引擎還是就緒",
              isinstance(err, local_mt.PreviewCancelled) and not isinstance(err, HymtUnavailable) and eng.ready(), (repr(err), eng.state()))
    finally:
        eng.stop()

    # 逐塊收也守得住逾時：每塊很慢、總時間超過上限 → 逾時（引擎轉成「這句不能用」，跟以前一樣）
    fake_env(chunk_delay=0.25, events=None)
    eng = fake_install(_TMP / "b_slow", "cuda")
    eng.start_async(2)
    if eng.wait_ready(60):
        srv = eng._server
        t0 = time.monotonic()
        err = None
        try:
            srv.chat(prompt, max_tokens=64, timeout=0.6, cancel=threading.Event())
        except Exception as exc:
            err = exc
        took = time.monotonic() - t0
        check("逐塊收的請求超過總時間上限會逾時（不會一直等）", isinstance(err, httpx.TimeoutException) and took < 1.5, (repr(err), took))
        saved = local_mt.INTERIM_TIMEOUT_S
        local_mt.INTERIM_TIMEOUT_S = 0.5
        err = None
        try:
            with local_mt.cancellable(threading.Event()):
                eng.translate(text, "en", "zh-TW", interim=True)
        except Exception as exc:
            err = exc
        finally:
            local_mt.INTERIM_TIMEOUT_S = saved
        check("引擎：逐塊收逾時 → HymtUnavailable(timeout)，照舊改用其他引擎", isinstance(err, HymtUnavailable) and str(err) == "timeout", repr(err))
    else:
        check("慢的假 llama-server 啟動（前提）", False, eng.state())
    eng.stop()
    fake_env()


# ---------------------------------------------------------------------------
# 整條流程
# ---------------------------------------------------------------------------
def overlap(a, b):
    return max(0.0, min(a["t1"], b["t1"]) - max(a["t0"], b["t0"]))


def section_pipeline():
    print("[C] 整條流程（真的管線與翻譯器、假辨識、會等取消的假引擎）")
    import numpy as np
    from PySide6.QtCore import QCoreApplication, Qt

    from app import pipeline as pl
    from app.vad_asr import SegmentedEvent

    QCoreApplication.instance() or QCoreApplication([])
    real_shared = tr_mod.learning.shared
    tr_mod.learning.shared = lambda: FakeMem()

    def build(cancel_on=True, preview_s=1.2, final_s=0.2):
        cfg = AppConfig(translator_provider="auto_best", progressive_commit=True, translate_interim=False, target_language="zh-TW",
                        source_language="en")
        cfg.glossary = {}
        pipe = pl.TranslationPipeline(cfg)
        mgr = WaitingMgr(preview_s, final_s)
        tr = LiveTranslator(cfg, offline_mgr=mgr)
        tr._resolve_endpoint = lambda c: ("offline", "", "", "offline")
        pipe._translator = tr
        script = {"text": ""}
        pipe._asr.transcribe = lambda audio, is_final=False, language=None, voiced_s=-1.0, **k: (script["text"], "en")
        pipe._resolve_speaker = lambda ev, text, commit=True: ("spk_1", "A", "#fff")
        pipe._append_transcript_file = lambda item: None
        got: list = []
        pipe.subtitle_ready.connect(lambda it: got.append((time.monotonic(), it)), Qt.ConnectionType.DirectConnection)
        pipe._stop_event.clear()
        threads = [threading.Thread(target=pipe._final_translator_worker, daemon=True),
                   threading.Thread(target=pipe._interim_translator_worker, daemon=True)]
        for t in threads:
            t.start()

        def say(text, final=False, wait=0.0, utt=1):
            script["text"] = text
            pipe._handle_event("peer", SegmentedEvent(utt, np.zeros(1600, np.float32), final, 0.0, 1.0), False, False)
            if wait:
                time.sleep(wait)

        def close():
            pipe._stop_event.set()
            pipe._interim_event.set()
            for t in threads:
                t.join(timeout=2)

        return pipe, mgr, tr, got, say, close

    saved_flag = getattr(pl, "PREVIEW_CANCEL", None)  # 舊版沒有這個開關：照樣跑，看得到行為上的差別
    try:
        # C1 預翻譯還在翻（要 1.2 秒），這句就定稿了、原文不一樣 → 預翻譯馬上停，定稿自己用引擎
        pl.PREVIEW_CANCEL = True
        pipe, mgr, tr, got, say, close = build()
        try:
            say("Good morning to everyone, thank you for")
            ok = wait_for(lambda: any(r["interim"] for r in mgr.recs), 2.0)
            check("子句講完就開始預翻譯（前提）", ok and mgr.recs[0]["text"] == "Good morning to everyone,", mgr.recs)
            time.sleep(0.15)
            t_final = time.monotonic()
            say("Good morning to everybody, thank you for joining us today.", final=True)
            pre = mgr.recs[0]
            check("這句定稿了：還在翻的預翻譯 0.15 秒內停下來（3.31 會翻完 1.2 秒）",
                  wait_for(lambda: pre["t1"] is not None, 1.0) and pre["cancelled"] and pre["t1"] - t_final < 0.15,
                  (pre, pre["t1"] and pre["t1"] - t_final))
            ok = wait_for(lambda: any(it.is_final and it.utterance_id == 1 for _t, it in got), 3.0)
            fin = [r for r in mgr.recs if not r["interim"]]
            done = [(t, it) for t, it in got if it.is_final and it.utterance_id == 1]
            check("定稿有翻出來、譯文是整句定稿的", ok and done and done[0][1].translation == "〔Good morning to everybody, thank you for joining us today.〕",
                  done and done[0][1].translation)
            check("定稿在翻的時候，預翻譯沒有同時在跑（重疊不到 0.05 秒）", fin and all(overlap(f, pre) < 0.05 for f in fin), (fin, pre))
            check("定稿在講完後 0.45 秒內出現（引擎 0.2 秒；被預翻譯拖著的話要更久）", done and done[0][0] - t_final < 0.45, done and done[0][0] - t_final)
            check("被取消的預翻譯不會變成橘字、也不會蓋掉定稿", all(not it.pending for _t, it in got if it.utterance_id == 1) and got[-1][1].is_final,
                  [(it.is_final, it.pending) for _t, it in got])
            check("取消次數記了 1 次", tr.preview_cancels == 1, tr.preview_cancels)

            # C2 接著下一句：預翻譯照常運作、原文沒變的定稿沿用它（沒有被上一句的取消影響）
            mgr.preview_s = 0.25
            n0 = len(mgr.recs)
            say("Does that make sense?", utt=2)
            wait_for(lambda: len(mgr.recs) > n0, 2.0)
            say("Does that make sense?", final=True, utt=2)
            ok = wait_for(lambda: any(it.is_final and it.utterance_id == 2 for _t, it in got), 3.0)
            new = mgr.recs[n0:]
            check("原文跟預翻譯一樣的定稿：不取消、等它的結果、只翻一次",
                  ok and len(new) == 1 and new[0]["interim"] and not new[0]["cancelled"] and tr.preview_cancels == 1 and tr.memo_hits >= 1,
                  (new, tr.preview_cancels, tr.memo_hits))
            it2 = [it for _t, it in got if it.is_final and it.utterance_id == 2]
            check("那句的譯文正確", it2 and it2[0].translation == "〔Does that make sense?〕", it2 and it2[0].translation)

            # C3 別句定稿不會停掉這句的預翻譯（它的橘字還要顯示）
            mgr.preview_s = 0.5
            n0 = len(mgr.recs)
            say("The second speaker starts here, and continues", utt=4)
            wait_for(lambda: len(mgr.recs) > n0, 2.0)
            say("Okay.", final=True, utt=3)
            wait_for(lambda: any(it.utterance_id == 4 and it.pending for _t, it in got), 3.0)
            pre4 = mgr.recs[n0]
            orange = [it.pending for _t, it in got if it.utterance_id == 4 and it.pending]
            check("別句定稿：這句的預翻譯不停，橘字照常出現", pre4["interim"] and not pre4["cancelled"] and orange == orange and bool(orange)
                  and orange[-1] == "〔The second speaker starts here,〕" and tr.preview_cancels == 1, (pre4, orange, tr.preview_cancels))
        finally:
            close()

        # C4 對照：關掉（3.31 的做法）→ 預翻譯翻完才結束，定稿跟它同時跑
        pl.PREVIEW_CANCEL = False
        pipe, mgr, tr, got, say, close = build()
        try:
            say("Good morning to everyone, thank you for")
            wait_for(lambda: any(r["interim"] for r in mgr.recs), 2.0)
            time.sleep(0.15)
            say("Good morning to everybody, thank you for joining us today.", final=True)
            wait_for(lambda: any(it.is_final for _t, it in got), 3.0)
            pre = mgr.recs[0]
            wait_for(lambda: pre["t1"] is not None, 3.0)
            fin = [r for r in mgr.recs if not r["interim"]]
            check("對照（關掉時）：預翻譯沒被取消、跟定稿重疊（這就是 3.31 白做的工）",
                  not pre["cancelled"] and pre["t1"] - pre["t0"] > 1.0 and fin and overlap(fin[0], pre) > 0.1 and tr.preview_cancels == 0,
                  (pre, fin))
        finally:
            close()
    finally:
        pl.PREVIEW_CANCEL = saved_flag
        tr_mod.learning.shared = real_shared
    check("出廠是開著的", getattr(pl, "PREVIEW_CANCEL", None) is True)


# ---------------------------------------------------------------------------
# 門檻與最後手段
# ---------------------------------------------------------------------------
def section_threshold():
    local_mt.MODEL = FAKE_MODEL
    try:
        _section_threshold()
    finally:
        local_mt.MODEL = REAL_MODEL
        fake_env()


def _section_threshold():
    print("[D] 門檻 1.5 秒、太慢的電腦沒有別的翻譯可用時照樣用 AI 離線翻譯")
    check("門檻是 1.5 秒", local_mt.CPU_MAX_MEDIAN_S == 1.5, local_mt.CPU_MAX_MEDIAN_S)
    fake_env()
    for med, want_usable in ((0.84, True), (1.39, True), (1.5, True), (1.59, False), (1.9, False), (2.4, False)):
        e = fake_install(_TMP / f"d_med_{med}", "cpu", {"cpu_median_s": med})
        check(f"試翻每句 {med} 秒的電腦：{'平常就用' if want_usable else '平常不用（太慢）'}",
              e.usable() is want_usable and e.too_slow() is (not want_usable), (e.usable(), e.too_slow()))
    e = fake_install(_TMP / "d_cuda", "cuda", {"cpu_median_s": 9.0})
    check("NVIDIA 版不看這個門檻", e.usable() and not e.too_slow())
    e = HymtEngine(_TMP / "d_none")
    check("沒安裝：不是「太慢」，也不能強制啟動", not e.too_slow() and not e.usable() and e.start_async(2, force=True) is False)

    # 引擎：太慢的平常不啟動；force 才啟動，就緒時說明是 cpu_slow，而且仍然算「平常不用」
    eng = fake_install(_TMP / "d_slow", "cpu", {"cpu_median_s": 1.9})
    states: list = []
    eng.on_state = lambda s, d: states.append((s, d))
    check("太慢：一般啟動不動作", eng.start_async(2) is False and eng.state()[0] == "idle")
    check("太慢：強制啟動（最後手段）會啟動", eng.start_async(2, force=True) is True)
    ok = eng.wait_ready(30)
    check("強制啟動後就緒，說明是 cpu_slow", ok and eng.state() == ("ready", "cpu_slow") and states[-1] == ("ready", "cpu_slow"), (eng.state(), states))
    check("就緒了仍然算「平常不用」（有別的翻譯時不會挑它）", not eng.usable() and eng.too_slow())
    check("強制啟動不重新校正、不改記錄", eng.manifest().get("cpu_median_s") == 1.9, eng.manifest())
    out = eng.translate("Hello there.", "en", "zh-TW")
    check("翻得出來", "Hello there." in out, out)
    eng.stop()
    check("停止後回到閒置、仍然記得太慢", eng.state()[0] == "idle" and eng.too_slow() and not eng.usable())

    # 這次執行才校正出太慢（沒有 manifest 可記的情況也要記得）→ 之後可以強制啟動
    eng = fake_install(_TMP / "d_calib", "cpu")
    fake_env(delay=0.25)
    saved = local_mt.CPU_MAX_MEDIAN_S
    local_mt.CPU_MAX_MEDIAN_S = 0.1
    try:
        eng._save_manifest = lambda data: None
        eng.start_async(2)
        eng.wait_ready(30)
        check("校正出太慢：停掉、不採用", eng.state()[0] == "too_slow" and eng._server is None and not eng.usable() and eng.too_slow(), eng.state())
        fake_env()
        check("之後強制啟動可以", eng.start_async(2, force=True) and eng.wait_ready(30) and eng.state() == ("ready", "cpu_slow") and not eng.usable(), eng.state())
        eng.stop()
    finally:
        local_mt.CPU_MAX_MEDIAN_S = saved
        fake_env()

    # 管理員：沒有離線語言包 → 定稿用它（預翻譯不用）；有語言包 → 用語言包，引擎不啟動
    base = _TMP / "d_mgr"
    fake_install(base, "cpu", {"cpu_median_s": 1.9})
    mgr = offline_nmt.OfflineNmtManager(base)
    mgr.hymt.cmd_override = [sys.executable, str(FAKE)]
    check("管理員：平常不用、但是最後手段可用；不支援的目標語言不算",
          not mgr.hymt_usable("zh-TW") and mgr.hymt_last_resort("zh-TW") and not mgr.hymt_last_resort("xx-YY"))
    check("管理員：開始翻譯時不會先啟動（智慧自動有網路時用不到）",
          mgr.hymt_prewarm() is False and mgr.hymt_prewarm_for("auto_best", "en", "zh-TW") is False and mgr.hymt.state()[0] == "idle")
    msg = mgr.hymt_problem("zh-TW")
    check("說明文字：講清楚是太慢、門檻 1.5 秒、什麼時候還是會用", "太慢" in msg and "1.5 秒" in msg and "都沒有時才用它" in msg, msg)
    err = None
    try:
        mgr.translate("Hello there.", "en", "zh-TW", interim=True)
    except Exception as exc:
        err = exc
    check("預翻譯不用最後手段（不啟動引擎）", isinstance(err, offline_nmt.OfflinePackMissingError) and mgr.hymt.state()[0] == "idle", (repr(err), mgr.hymt.state()))
    out, lbl = mgr.translate("Hello there.", "en", "zh-TW")
    check("沒有離線語言包：定稿用 AI 離線翻譯（慢也比沒有好）", "Hello there." in out and lbl == HYMT_LABEL and mgr.hymt.state() == ("ready", "cpu_slow"),
          (out, lbl, mgr.hymt.state()))
    check("用著的時候沒有「不能用」的訊息", mgr.hymt_problem("zh-TW") == "", mgr.hymt_problem("zh-TW"))
    mgr.hymt.stop()

    base = _TMP / "d_mgr_pack"
    fake_install(base, "cpu", {"cpu_median_s": 1.9})
    mgr = offline_nmt.OfflineNmtManager(base)
    mgr.hymt.cmd_override = [sys.executable, str(FAKE)]
    mgr._argos_route_exists = lambda s, d: True
    mgr._translate_argos = lambda clean, s, d, src, dst: (f"［{clean}］", "離線 NMT")
    out, lbl = mgr.translate("Hello there.", "en", "zh-TW")
    check("有離線語言包：用語言包，太慢的 AI 離線翻譯不啟動", out == "［Hello there.］" and lbl != HYMT_LABEL and mgr.hymt.state()[0] == "idle", (out, lbl, mgr.hymt.state()))
    check("使用者指定「離線翻譯」而且有語言包：也不先啟動", mgr.hymt_prewarm_for("offline_nmt", "en", "zh-TW") is False)

    base = _TMP / "d_mgr_offline"
    fake_install(base, "cpu", {"cpu_median_s": 1.9})
    mgr = offline_nmt.OfflineNmtManager(base)
    mgr.hymt.cmd_override = [sys.executable, str(FAKE)]
    check("使用者指定「離線翻譯」、沒有語言包：一開始就先啟動（最後手段）",
          mgr.hymt_prewarm_for("offline_nmt", "en", "zh-TW") is True and mgr.hymt.wait_ready(30) and mgr.hymt.state() == ("ready", "cpu_slow"), mgr.hymt.state())
    mgr.hymt.stop()

    # 翻譯器（智慧自動）：線上可以用 → 用線上，引擎不啟動；線上失敗、沒有語言包 → 定稿用 AI 離線翻譯
    real_shared = tr_mod.learning.shared
    tr_mod.learning.shared = lambda: FakeMem()
    try:
        base = _TMP / "d_tr"
        fake_install(base, "cpu", {"cpu_median_s": 1.9})
        mgr = offline_nmt.OfflineNmtManager(base)
        mgr.hymt.cmd_override = [sys.executable, str(FAKE)]
        cfg = AppConfig()
        cfg.translator_provider, cfg.source_language, cfg.target_language, cfg.glossary = "auto_best", "en", "zh-TW", {}
        tr = LiveTranslator(cfg, offline_mgr=mgr)
        tr._resolve_endpoint = lambda c: ("online", "", "", "google")
        net = {"up": True}

        def online(cfg_, text, src, dst, model):
            if not net["up"]:
                raise httpx.ConnectError("no network")
            return f"《{text}》"

        tr._online_with_terms = online
        out = tr.translate(S1, detected_lang="en")
        check("有網路：太慢的電腦用線上翻譯，AI 離線翻譯不啟動", out == f"《{S1}》" and mgr.hymt.state()[0] == "idle", (out, mgr.hymt.state()))
        net["up"] = False
        err, out = None, None
        try:
            out = tr.translate(S2, detected_lang="en", is_interim=True)
        except Exception as exc:
            err = exc
        check("沒網路、沒語言包：預翻譯不動用最後手段", not out and mgr.hymt.state()[0] == "idle", (out, repr(err), mgr.hymt.state()))
        out = tr.translate(S2, detected_lang="en")
        check("沒網路、沒語言包：定稿照樣翻得出來（AI 離線翻譯，慢也比沒有好）", S2 in out and mgr.hymt.state() == ("ready", "cpu_slow"), (out, mgr.hymt.state()))
        net["up"] = True
        tr._memo.clear()
        # v3.36.1：線上連不上之後，接下來 5 秒直接走離線（不是每一句都先等線上逾時）；時間到了由下一句帶動在背景試一次，通了才切回
        out = tr.translate("Still inside the retry window.", detected_lang="en")
        check("網路剛回來、還沒到重試的時間：這一句還是離線翻的（沒有先去等線上）", "《" not in out and bool(out), out)
        tr._translate_online = lambda *a, **k: "ok"  # 背景試探用的呼叫：測試不連真的網路
        tr._online_down_until = time.monotonic() - 0.01  # 當作 5 秒到了
        tr.translate("This sentence starts the background probe.", detected_lang="en")
        t_end = time.monotonic() + 3.0
        while tr._online_down_until and time.monotonic() < t_end:
            time.sleep(0.02)
        tr._memo.clear()
        out = tr.translate("Back online now.", detected_lang="en")
        check("網路回來：又改回線上翻譯", out == "《Back online now.》", out)
        mgr.hymt.stop()
    finally:
        tr_mod.learning.shared = real_shared

    # 畫面上的字（中、英）
    from app import i18n

    for zh in ("✅ 沒有其他翻譯可用，先用 AI 離線翻譯（在這台電腦上比較慢）", msg, "⚠ " + msg):
        en = i18n.t_en(zh)
        check(f"英文介面有翻：{zh[:18]}…", en != zh and not i18n.has_cjk(en), en)
    check("英文說明裡的秒數跟門檻一致", "1.5" in i18n.t_en(msg), i18n.t_en(msg))
    src = (ROOT / "app" / "pipeline.py").read_text(encoding="utf-8")
    check("狀態列：最後手段就緒時說清楚是「沒有其他翻譯可用」", 'detail == "cpu_slow"' in src and "沒有其他翻譯可用，先用 AI 離線翻譯" in src)


# ---------------------------------------------------------------------------
# 量測工具
# ---------------------------------------------------------------------------
def section_bench():
    print("[E] 量測工具：把 CPU 調慢")
    import psutil

    import app_cpu_bench as b

    check("放行／暫停的時間：一半 → 各 10 毫秒；七成 → 14／6", b.duty(0.5) == (0.01, 0.01) and b.duty(0.7) == (0.014, 0.006), (b.duty(0.5), b.duty(0.7)))
    check("不合理的倍數會被夾住（不會整個停住、也不會超過原速）", b.duty(0.0)[0] > 0 and b.duty(3.0) == (0.02, 0.0), (b.duty(0.0), b.duty(3.0)))
    check("新的對照組合寫法", b.parse_spec("cuda:hymtgpu:on") == ("cuda", "hymtgpu", "on") and b.parse_spec("igpu:hymtvk:on")[1] == "hymtvk")
    s = b.summarize({"spec": "igpu:hymt:on", "cores": 8, "self_cores": 0.2, "child_cores": 0.5, "finals": 3, "latency_s": [1.0, 2.0, 4.0],
                     "slow": 0.5, "slow_measured": 0.53, "calib_s": 1.59})
    check("結果列帶著調慢的倍數與試翻秒數", s["slow"] == 0.5 and s["slow_measured"] == 0.53 and s["calib_s"] == 1.59, s)
    src = (ROOT / "tools" / "app_cpu_bench.py").read_text(encoding="utf-8")
    check("量測時再慢也照樣用 AI 離線翻譯（才量得到「如果還是用它」）、不寫回安裝版", "CPU_MAX_MEDIAN_S = 99.0" in src and "_save_manifest = lambda data: calib.update(data)" in src)

    # 真的調慢一個算個不停的子行程：它用掉的 CPU 時間要跟著倍數降
    def cpu_share(frac):
        proc = subprocess.Popen([sys.executable, "-c", "while True: pass"])
        try:
            p = psutil.Process(proc.pid)
            time.sleep(0.5)

            def used():  # .venv 的 python.exe 只是啟動器，真的在算的是它的子行程 → 整棵一起算
                total = 0.0
                for q in [p, *p.children(recursive=True)]:
                    try:
                        total += sum(q.cpu_times()[:2])
                    except psutil.Error:
                        pass
                return total

            stop, got = threading.Event(), {}
            th = None
            if frac < 1:
                th = threading.Thread(target=lambda: got.update(f=b.throttle(proc, frac, stop)), daemon=True)
                th.start()
            c0, t0 = used(), time.monotonic()
            time.sleep(1.5)
            c1, t1 = used(), time.monotonic()
            stop.set()
            if th is not None:
                th.join(3)
            time.sleep(0.1)
            status = [q.status() for q in [p, *p.children(recursive=True)]]
            return (c1 - c0) / (t1 - t0), got.get("f"), status
        finally:
            for q in psutil.Process(proc.pid).children(recursive=True):
                q.kill()
            proc.kill()

    full, _f, _s = cpu_share(1.0)
    half, f_half, status = cpu_share(0.5)
    check("沒調慢時那個子行程吃滿一顆核心（前提）", full > 0.85, full)
    check("調成一半：它用掉的 CPU 降到四到六成", 0.38 * full <= half <= 0.65 * full, (half, full))
    check("回報的實際放行比例跟量到的差不多", f_half is not None and full > 0 and abs(f_half - half / full) < 0.12, (f_half, half, full))
    check("停止調慢後子行程不會被留在暫停狀態", status and psutil.STATUS_STOPPED not in status, status)


# ---------------------------------------------------------------------------
# 真的 llama.cpp（開發機）
# ---------------------------------------------------------------------------
def section_real():
    print("[F] 真的 llama.cpp CPU 版：取消之後引擎真的空出來")
    exe = ROOT / "tests" / "_artifacts" / "igpu_bench" / "llama_cpu" / "llama-server.exe"
    model = Path(os.environ.get("LOCALAPPDATA", "")) / "TeamsLiveTranslator" / "offline_models" / local_mt.HYMT_PACK_ID / local_mt.MODEL.name
    if os.environ.get("TLT_SKIP_REAL_LLAMA") or not exe.is_file() or not model.is_file():
        print("  SKIP  沒有 llama.cpp CPU 版或模型（只在開發機上跑）")
        return
    try:
        srv = local_mt.LlamaServer([str(exe)], model, ngl=0, threads=2, env_path=[exe.parent])
    except Exception as exc:
        print(f"  SKIP  真的 llama-server 起不來（{exc!r}）")
        return
    long_src = ("So what I was thinking is that we could take the remote control design from last week, change the layout of the buttons "
                "so that the volume keys are easier to reach, and then ask the marketing team whether the yellow colour still fits the brand, "
                "because the feedback from the user test was not very clear about that and we do not want to redo the moulds twice.")
    short_src = "Does that make sense to everyone here?"
    p_long = local_mt.build_prompt(long_src, "en", "zh-TW")
    p_short = local_mt.build_prompt(short_src, "en", "zh-TW")
    try:
        srv.chat(p_short, max_tokens=64, timeout=60.0)  # 暖機
        streamed = srv.chat(p_short, max_tokens=64, timeout=30.0, cancel=threading.Event())
        plain = srv.chat(p_short, max_tokens=64, timeout=30.0)
        # v3.33 補：這個模型每次用字可能有一點不同（取樣；長句量到過兩次不一樣），不比內容，只看都是中文、長度差不多
        han = lambda x: any("一" <= c <= "鿿" for c in x)  # noqa: E731
        check("真的伺服器：逐塊收的譯文是中文、跟一次收完的長度差不多", han(streamed) and han(plain) and 0.5 * len(plain) <= len(streamed) <= 2 * len(plain), (plain, streamed))

        def final_secs():
            t0 = time.monotonic()
            srv.chat(p_short, max_tokens=64, timeout=30.0)
            return time.monotonic() - t0

        alone = min(final_secs() for _ in range(3))

        def with_preview(do_cancel):
            cancel = threading.Event()
            box: dict = {}

            def pre():
                t0 = time.monotonic()
                try:
                    srv.chat(p_long, max_tokens=local_mt.max_tokens_for(long_src), timeout=60.0, cancel=cancel)
                    box["done"] = True
                except local_mt.PreviewCancelled:
                    box["cancelled"] = True
                box["secs"] = time.monotonic() - t0

            th = threading.Thread(target=pre, daemon=True)
            th.start()
            time.sleep(0.4)  # 預翻譯已經在產生譯文
            if do_cancel:
                cancel.set()
            secs = final_secs()
            th.join(90)
            return secs, box

        runs_c = [with_preview(False) for _ in range(2)]  # 各量兩次取快的那次：背景有別的程式在跑時比較穩
        runs_f = [with_preview(True) for _ in range(2)]
        contended, box_c = min(runs_c, key=lambda r: r[0])
        freed, box_f = min(runs_f, key=lambda r: r[0])
        print(f"  INFO  定稿單獨 {alone:.2f} 秒；跟預翻譯同時 {contended:.2f} 秒；預翻譯取消後 {freed:.2f} 秒；長的預翻譯整句 {box_c.get('secs', 0):.2f} 秒、取消的 {box_f.get('secs', 0):.2f} 秒")
        check("取消的那一次很快結束（不到整句的一半）", box_f.get("cancelled") and box_f["secs"] < 0.5 * box_c.get("secs", 0), (box_f, box_c))
        check("跟預翻譯同時跑時定稿明顯變慢（前提：這就是要解決的事）", contended > alone * 1.3, (alone, contended))
        check("取消之後定稿的時間回到接近單獨跑（比同時跑快、不超過單獨的 1.5 倍＋0.2 秒）",
              freed < contended and freed <= alone * 1.5 + 0.2, (alone, contended, freed))
    finally:
        srv.stop()


def main() -> int:
    for section in (section_rules, section_http, section_pipeline, section_threshold, section_bench, section_real):
        try:
            section()
        except Exception as exc:  # 一段壞掉不擋後面幾段（拿舊版程式來跑時看得到每一段各自的結果）
            check(f"{section.__name__} 跑完沒有例外", False, repr(exc))
    print("ALL_V332_PASSED" if not FAILS else f"V332_FAILED: {FAILS}")
    return 0 if not FAILS else 1


if __name__ == "__main__":
    sys.exit(main())
