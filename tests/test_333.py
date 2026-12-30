"""v3.33 回歸測試：定稿的譯文一邊產生一邊顯示。

慢的 CPU 上，AI 離線翻譯翻一句長句要 2–3 秒（時間幾乎都花在產生譯文），3.32 以前整句翻完才出字。
這一版：翻到哪裡就先用橘字顯示到哪裡，整句翻完才變白字。最後的譯文跟以前完全一樣。

A 真的 HTTP（假的 llama-server）：逐塊交出去、只在 CPU 上做、預翻譯不做、逾時
B 規則（真的翻譯器、會一點一點吐字的假引擎）：什麼時候給半成品、什麼時候不給（詞彙表、記過的譯法、剛翻過的、預翻譯）
C 整條流程（真的管線、假辨識）：定稿前橘字一直變長、定稿是白字、橘字不變短、已定稿的白字不動、設定與開關
D 字幕清單（真的 SubtitleListModel）：半成品顯示成橘字，定稿後橘字清掉
E 量測工具：「譯文出現一半／八成」的算法
F 真的 llama.cpp（開發機上有才跑）：半成品真的比整句早到
"""
from __future__ import annotations

import contextlib
import hashlib
import json
import os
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

_TMP = Path(tempfile.mkdtemp(prefix="tlt_333_"))
cfg_mod.USER_DATA_DIR = _TMP
cfg_mod.CONFIG_PATH = _TMP / "config.json"

import httpx  # noqa: E402

import app.translator as tr_mod  # noqa: E402
from app import local_mt  # noqa: E402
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


def has_cjk_simplified(text: str) -> bool:
    return any(c in text for c in "这个结")


# ---------------------------------------------------------------------------
# A 假的 llama-server
# ---------------------------------------------------------------------------
MODEL_BYTES = b"GGUF" + os.urandom(4096)
REAL_MODEL = local_mt.MODEL
FAKE_MODEL = local_mt.Artifact("fake-model.gguf", "https://t.invalid/model.gguf", hashlib.sha256(MODEL_BYTES).hexdigest(), len(MODEL_BYTES))


def fake_install(base: Path, runtime: str, extra: dict | None = None) -> HymtEngine:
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
    print("[A] 真的 HTTP：譯文逐塊交出去（假的 llama-server）")
    pv = getattr(local_mt, "partial_view", None)
    check("暫時顯示的樣子：最後一個字先不給、前後空白去掉", pv is not None and pv("  你好吗", "zh-CN") == "你好" and pv("你", "zh-TW") == "" and pv("", "zh-TW") == "")
    check("暫時顯示的樣子：目標繁中就轉繁體，其他語言不動", pv is not None and pv("这个结果很好。", "zh-TW") == "這個結果很好" and pv("这个结果很好。", "zh-CN") == "这个结果很好"
          and pv("Hello there.", "en") == "Hello there")

    events = _TMP / "events_a.txt"
    fake_env(chunk_delay=0.03, events=events)
    eng = fake_install(_TMP / "a_cpu", "cpu")
    eng.start_async(2)
    if not eng.wait_ready(30):
        check("假的 llama-server（CPU 版）啟動（前提）", False, eng.state())
        return
    srv = eng._server
    text = "The quick brown fox jumps over the lazy dog near the river bank today."
    prompt = local_mt.build_prompt(text, "en", "zh-TW")
    try:
        plain = srv.chat(prompt, max_tokens=64, timeout=5.0)
        n_ev = len(events_of(events))
        got: list = []
        t0 = time.monotonic()
        stamps: list = []
        out = srv.chat(prompt, max_tokens=64, timeout=5.0, on_delta=lambda acc: (got.append(acc), stamps.append(time.monotonic() - t0)))
        took = time.monotonic() - t0
        check("逐塊收：最後回傳的整句跟一次收完的一模一樣", out == plain and len(plain) > 20, (plain, out))
        check("每多一塊就交出「到目前為止的整段」：一段比一段長、每段都是整句的開頭、最後一段就是整句",
              len(got) >= 5 and all(len(b) > len(a) for a, b in zip(got, got[1:])) and all(plain.startswith(g) for g in got) and got[-1] == plain,
              (len(got), got[:3]))
        check("半成品真的比整句早到（第一段在整句時間的三成以內）", stamps and stamps[0] < 0.3 * took and took > 0.3, (stamps[:2], took))
        wait_for(lambda: len(events_of(events)) > n_ev, 2.0)
        check("這種請求走逐塊回應", events_of(events)[n_ev:][0].startswith("stream_done"), events_of(events))

        def boom(acc):
            raise RuntimeError("display broke")

        check("顯示那一頭出錯，這句照樣翻得出來", srv.chat(prompt, max_tokens=64, timeout=5.0, on_delta=boom) == plain)

        cancel = threading.Event()
        threading.Timer(0.15, cancel.set).start()
        err = None
        got2: list = []
        try:
            srv.chat(prompt, max_tokens=64, timeout=5.0, cancel=cancel, on_delta=got2.append)
        except Exception as exc:
            err = exc
        check("可以同時逐塊交出去又可以取消（3.32 的取消沒被打壞）", isinstance(err, local_mt.PreviewCancelled) and 0 < len(got2) < len(got), (repr(err), len(got2)))

        # 引擎這一層：定稿＋有人要半成品＋跑在 CPU → 給；給的是畫面看的樣子（繁體、少最後一個字）
        views: list = []
        with local_mt.streaming(views.append):
            final = eng.translate(text, "en", "zh-TW")
        check("引擎（CPU）：定稿一邊翻一邊交出去", len(views) >= 5, len(views))
        check("交出去的是繁體（整句照舊也是繁體）", "這個結果" in final and all(not has_cjk_simplified(v) for v in views) and any("這個結果" in v for v in views), views[:4])
        check("半成品一段比一段長、每段都是整句的開頭、都比整句短", all(len(b) > len(a) for a, b in zip(views, views[1:])) and all(final.startswith(v) and len(v) < len(final) for v in views),
              (views[-1], final))
        check("離開 with 之後就不再給", local_mt.current_stream() is None)

        n_ev = len(events_of(events))
        quiet: list = []
        with local_mt.streaming(quiet.append):
            pre = eng.translate(text, "en", "zh-TW", interim=True)
        time.sleep(0.15)
        check("預翻譯不交半成品（整段回來才顯示，照舊），也不走逐塊", quiet == [] and pre == final and len(events_of(events)) == n_ev, (quiet[:2], events_of(events)[n_ev:]))
        plain_final = eng.translate(text, "en", "zh-TW")
        time.sleep(0.15)
        check("沒有人要半成品時定稿照舊一次收完", plain_final == final and len(events_of(events)) == n_ev, events_of(events)[n_ev:])
    finally:
        eng.stop()

    # 顯示卡上不做（一句 0.1–0.3 秒，沒有差別）；開關打開才做
    fake_env(chunk_delay=0.01, events=events)
    eng = fake_install(_TMP / "a_cuda", "cuda")
    eng.start_async(2)
    if eng.wait_ready(30):
        try:
            n_ev = len(events_of(events))
            views = []
            with local_mt.streaming(views.append):
                out = eng.translate(text, "en", "zh-TW")
            time.sleep(0.15)
            check("跑在顯示卡上：不交半成品、不走逐塊，譯文照舊", views == [] and "這個結果" in out and len(events_of(events)) == n_ev and eng._server.ngl > 0,
                  (views[:2], eng._server.ngl))
            saved = local_mt.STREAM_ON_CPU_ONLY
            local_mt.STREAM_ON_CPU_ONLY = False
            try:
                with local_mt.streaming(views.append):
                    eng.translate(text, "en", "zh-TW")
            finally:
                local_mt.STREAM_ON_CPU_ONLY = saved
            check("（對照）把「只在 CPU」關掉才會給", len(views) >= 3, len(views))
        finally:
            eng.stop()
    else:
        check("假的 llama-server（顯示卡版）啟動（前提）", False, eng.state())

    # 逐塊交出去也守得住逾時
    fake_env(chunk_delay=0.25, events=None)
    eng = fake_install(_TMP / "a_slow", "cpu")
    eng.start_async(2)
    if eng.wait_ready(60):
        try:
            t0 = time.monotonic()
            err = None
            part: list = []
            try:
                eng._server.chat(prompt, max_tokens=64, timeout=0.7, on_delta=part.append)
            except Exception as exc:
                err = exc
            check("逐塊交出去的請求超過總時間上限會逾時", isinstance(err, httpx.TimeoutException) and time.monotonic() - t0 < 1.6 and len(part) >= 1, (repr(err), len(part)))
        finally:
            eng.stop()
    else:
        check("慢的假 llama-server 啟動（前提）", False, eng.state())


# ---------------------------------------------------------------------------
# B 規則
# ---------------------------------------------------------------------------
class FakeMem:
    def __init__(self):
        self.tm: dict = {}
        self.fix: dict = {}

    def tm_lookup(self, src):
        return self.tm.get(src)

    def apply_mt(self, text):
        for a, b in self.fix.items():
            text = text.replace(a, b)
        return text

    def apply_asr(self, text):
        return text


class FakeHymt:
    def usable(self):
        return True

    def ready(self):
        return True

    def state(self):
        return ("ready", "cpu")


class TypingMgr:
    """假的離線翻譯管理員：AI 離線翻譯像真的一樣一點一點產生譯文（每 2 個字一塊），有人要半成品就給（少最後一個字，
    跟 local_mt.partial_view 一樣）。記下每次呼叫。"""

    def __init__(self, final_s=0.6, preview_s=0.2):
        self.final_s, self.preview_s = final_s, preview_s
        self.recs: list = []
        self.other: list = []
        self.hymt = FakeHymt()
        self.fail_after = 0  # >0：吐了這麼多塊之後壞掉（HymtUnavailable）
        self.lock = threading.Lock()

    def hymt_usable(self, dst_lang="zh-TW"):
        return True

    def can_translate(self, src, dst, text_hint=""):
        return True

    def hymt_translate(self, text, src_lang, dst_lang, interim=False):
        cur = getattr(local_mt, "current_stream", None)  # 舊版沒有：當作沒人要半成品（看得到舊版行為）
        sink = cur() if (cur is not None and not interim) else None
        cancel_of = getattr(local_mt, "current_cancel", None)
        ev = cancel_of() if (interim and cancel_of is not None) else None
        out = f"〔{text}〕"
        rec = {"text": text, "interim": bool(interim), "sink": sink is not None, "t0": time.monotonic(), "t1": None, "parts": 0}
        with self.lock:
            self.recs.append(rec)
        steps = max(1, (len(out) + 1) // 2)
        gap = (self.preview_s if interim else self.final_s) / steps
        try:
            for i in range(steps):
                time.sleep(gap)
                if ev is not None and ev.is_set():
                    raise local_mt.PreviewCancelled()
                if sink is not None:
                    view = out[: (i + 1) * 2][:-1]
                    if view:
                        sink(view)
                        rec["parts"] += 1
                if self.fail_after and i + 1 >= self.fail_after:
                    raise HymtUnavailable("output empty")
            return out
        finally:
            rec["t1"] = time.monotonic()

    def translate(self, text, src_lang, dst_lang, *, use_hymt=True, interim=False):
        if use_hymt:
            return self.hymt_translate(text, src_lang, dst_lang, interim=interim), HYMT_LABEL
        with self.lock:
            self.other.append(text)
        return f"［{text}］", "離線語言包"


def make(provider="auto_best", final_s=0.3, **kw):
    cfg = AppConfig()
    cfg.translator_provider = provider
    cfg.source_language, cfg.target_language = "en", "zh-TW"
    cfg.glossary = {}
    for k, v in kw.items():
        setattr(cfg, k, v)
    mgr = TypingMgr(final_s=final_s)
    tr = LiveTranslator(cfg, offline_mgr=mgr)
    tr._resolve_endpoint = lambda c: ("offline", "", "", "offline")
    return cfg, mgr, tr


LONG = "So what I was thinking is that we could take the remote control design from last week and change the layout."
S2 = "We should update the firmware first."


def with_sink(tr, text, **kw):
    """用 partial_sink 翻一句；回傳 (譯文, 收到的半成品清單)。"""
    got: list = []
    with tr.partial_sink(got.append):
        out = tr.translate(text, detected_lang="en", **kw)
    return out, got


def section_rules():
    print("[B] 規則（真的翻譯器、會一點一點吐字的假引擎）")
    mem = FakeMem()
    real_shared = tr_mod.learning.shared
    tr_mod.learning.shared = lambda: mem
    try:
        _section_rules(mem)
    finally:
        tr_mod.learning.shared = real_shared


def _section_rules(mem):
    cfg, mgr, tr = make()
    plain = tr.translate(S2, detected_lang="en")
    check("沒有人要半成品：照舊整句回傳，引擎那邊也不會被要求給", plain == f"〔{S2}〕" and mgr.recs[-1]["sink"] is False and tr.stream_sentences == 0, (plain, mgr.recs[-1]))

    out, got = with_sink(tr, LONG)
    check("定稿：譯文一邊產生一邊交出來，最後回傳的整句不變", out == f"〔{LONG}〕" and len(got) >= 10, (out, len(got)))
    check("半成品一段比一段長、每段都是整句的開頭", all(len(b) > len(a) for a, b in zip(got, got[1:])) and all(out.startswith(g) for g in got), got[:3])
    check("記了 1 句是一邊翻一邊顯示的", tr.stream_sentences == 1, tr.stream_sentences)

    out2, got2 = with_sink(tr, LONG)
    check("剛翻過的同一段（60 秒內）：直接沿用，沒有半成品也不再叫引擎", out2 == out and got2 == [] and len([r for r in mgr.recs if r["text"] == LONG]) == 1, (got2[:2], len(mgr.recs)))

    out3, got3 = with_sink(tr, "A different sentence that is only a preview for now,", is_interim=True)
    check("預翻譯：不給半成品（整段回來才顯示，照舊）", out3.startswith("〔A different") and got3 == [] and mgr.recs[-1]["sink"] is False, (out3, got3[:2]))

    with_sink(tr, "One more final sentence to be translated right now.")
    check("離開 with 之後不再給", getattr(tr._tls, "partial", None) is None and tr.translate("And another one after the block ends.", detected_lang="en") and mgr.recs[-1]["sink"] is False)

    # 詞彙表：這句用到詞彙表 → 不給（流程裡會換代號、可能整句重翻）；詞彙表裡的詞沒出現在這句 → 照給
    for label, glossary, text in (
        ("名詞（保護成代號）", {"Teams": "Teams"}, "Please open Teams and share the remote control design with everyone."),
        ("有中文譯法的詞", {"ETA": "預計時間（ETA）"}, "What is the ETA for the new remote control design this week?"),
    ):
        cfg, mgr, tr = make(glossary=glossary)
        out, got = with_sink(tr, text)
        check(f"這句用到詞彙表（{label}）：不給半成品，譯文照舊", out and got == [] and all(not r["sink"] for r in mgr.recs) and tr.stream_sentences == 0, (out, got[:2]))
        out, got = with_sink(tr, LONG)
        check(f"詞彙表裡有詞、但這句沒用到（{label}）：照給", out == f"〔{LONG}〕" and len(got) >= 10, len(got))

    # 「修正這句」教過的：整句記過的直接用（沒有半成品）；用詞修正也套在半成品上
    cfg, mgr, tr = make()
    mem.tm[S2] = "我們應該先更新韌體。"
    out, got = with_sink(tr, S2)
    check("使用者改過譯法的句子：直接用他的，沒有半成品、不叫引擎", out == "我們應該先更新韌體。" and got == [] and mgr.recs == [], (out, got))
    mem.tm.clear()
    mem.fix["remote control"] = "遙控器"
    out, got = with_sink(tr, LONG)
    check("使用者教過的用詞修正：整句與半成品都套用", "遙控器" in out and any("遙控器" in g for g in got) and all("remote control" not in g for g in got), (out, got[-1]))
    mem.fix.clear()

    # 顯示那一頭出錯、引擎翻到一半壞掉
    cfg, mgr, tr = make()

    def boom(text):
        raise RuntimeError("display broke")

    with tr.partial_sink(boom):
        out = tr.translate(LONG, detected_lang="en")
    check("顯示那一頭出錯：這句照樣翻得出來", out == f"〔{LONG}〕", out)

    cfg, mgr, tr = make()
    mgr.fail_after = 4
    out, got = with_sink(tr, LONG)
    check("引擎給了幾段之後壞掉：改用其他引擎，整句照樣有譯文（半成品只是暫時顯示）", out == f"［{LONG}］" and 1 <= len(got) <= 4, (out, len(got)))

    # 使用者選「離線翻譯」那條路也一樣
    cfg, mgr, tr = make(provider="offline_nmt")
    out, got = with_sink(tr, LONG)
    check("翻譯方式選「離線翻譯」：AI 離線翻譯翻的定稿一樣一邊翻一邊交出來", out == f"〔{LONG}〕" and len(got) >= 10, (out, len(got)))
    mgr.hymt_usable = lambda dst="zh-TW": False
    mgr.translate = lambda text, s, d, *, use_hymt=True, interim=False: (f"［{text}］", "離線語言包")
    out, got = with_sink(tr, "This one goes to the offline language pack instead.")
    check("離線語言包翻的：沒有半成品（它本來就快）", out.startswith("［This one") and got == [], (out, got[:2]))

    # 只給開口要的那條執行緒
    cfg, mgr, tr = make(final_s=0.4)
    other: dict = {}
    th = threading.Thread(target=lambda: other.update(out=tr.translate(S2, detected_lang="en")), daemon=True)
    got = []
    with tr.partial_sink(got.append):
        th.start()
        out = tr.translate(LONG, detected_lang="en")
    th.join(3)
    rec_other = [r for r in mgr.recs if r["text"] == S2]
    check("同時有別的執行緒在翻別句：只有開口要的那條拿到半成品", other.get("out") == f"〔{S2}〕" and rec_other and rec_other[0]["sink"] is False and got and all(S2[:8] not in g for g in got),
          (other, rec_other))


# ---------------------------------------------------------------------------
# C 整條流程
# ---------------------------------------------------------------------------
def section_pipeline():
    print("[C] 整條流程（真的管線與翻譯器、假辨識、會一點一點吐字的假引擎）")
    import numpy as np
    from PySide6.QtCore import QCoreApplication, Qt

    from app import pipeline as pl
    from app.vad_asr import SegmentedEvent

    QCoreApplication.instance() or QCoreApplication([])
    mem = FakeMem()
    real_shared = tr_mod.learning.shared
    tr_mod.learning.shared = lambda: mem

    def build(final_s=1.0, preview_s=0.15, **cfg_kw):
        cfg = AppConfig(translator_provider="auto_best", progressive_commit=True, translate_interim=False, target_language="zh-TW",
                        source_language="en")
        cfg.glossary = {}
        for k, v in cfg_kw.items():
            setattr(cfg, k, v)
        pipe = pl.TranslationPipeline(cfg)
        mgr = TypingMgr(final_s=final_s, preview_s=preview_s)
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

    def of(got, utt):
        return [(t, it) for t, it in got if it.utterance_id == utt]

    flag = getattr(pl, "STREAM_FINALS", None)  # 舊版沒有這個開關：照樣跑，看得到行為上的差別
    kept: dict = {}
    try:
        # C1 一句長句定稿，引擎要 1 秒：這 1 秒裡橘字一直變長，翻完變白字
        pl.STREAM_FINALS = True
        pipe, mgr, tr, got, say, close = build(final_s=1.0)
        try:
            t_final = time.monotonic()
            say(LONG, final=True)
            ok = wait_for(lambda: any(it.is_final for _t, it in got), 4.0)
            items = of(got, 1)
            live = [(t, it) for t, it in items if not it.is_final]
            orange = [(t, it.pending) for t, it in live if it.pending]
            fin = [(t, it) for t, it in items if it.is_final]
            check("定稿有翻出來（前提）", ok and fin and fin[0][1].translation == f"〔{LONG}〕", fin and fin[0][1].translation)
            check("整句翻完之前，畫面上的橘字出現過至少 3 次、一次比一次長", len(orange) >= 3 and all(len(b) > len(a) for (_x, a), (_y, b) in zip(orange, orange[1:])),
                  [len(p) for _t, p in orange])
            check("橘字是整句譯文的開頭（不是別的東西）", orange and all(f"〔{LONG}〕".startswith(p) for _t, p in orange), orange[:2])
            check("第一批字在講完後 0.6 秒內出現（整句要 1 秒以上）", orange and orange[0][0] - t_final < 0.6 and fin[0][0] - t_final > 0.9,
                  (orange and orange[0][0] - t_final, fin and fin[0][0] - t_final))
            half = next((t for t, p in orange if len(p) >= 0.5 * len(f"〔{LONG}〕")), None)
            check("譯文出現一半的時間明顯早於整句（不到整句的七成五）", half is not None and (half - t_final) < 0.75 * (fin[0][0] - t_final), (half and half - t_final, fin[0][0] - t_final))
            gaps = [b - a for (a, _p), (b, _q) in zip(orange, orange[1:])]
            check("畫面更新有節制：兩次之間至少隔 0.2 秒、1 秒內不超過 6 次", gaps and min(gaps) >= 0.2 and len(orange) <= 6, (gaps, len(orange)))
            check("還沒翻完時原文照常顯示、白字是空的（還沒有定稿的段落）", all(it.original == LONG and it.translation == "" for _t, it in live if it.pending), [(it.translation) for _t, it in live][:3])
            check("定稿那一筆：整句白字、沒有橘字", fin[0][1].pending == "" and fin[0][1].translation == f"〔{LONG}〕")
            check("定稿之後這一句沒有再送出別的更新", items[-1][1].is_final and sum(1 for _t, it in items if it.is_final) == 1, [(it.is_final, len(it.pending)) for _t, it in items][-3:])
            check("管線記了送到畫面幾次、翻譯器記了 1 句", pipe.stream_updates == len(orange) and tr.stream_sentences == 1, (pipe.stream_updates, tr.stream_sentences))
            kept["items"] = [it for _t, it in items]
        finally:
            close()

        # C2 畫面上已經有預翻譯的橘字：半成品比它短的時候先不換（橘字不變短）
        pipe, mgr, tr, got, say, close = build(final_s=1.0, preview_s=0.1)
        try:
            say("So what I was thinking is that we could take the remote control design from last week, and")
            pre_ok = wait_for(lambda: any(it.pending for _t, it in of(got, 1)), 3.0)
            pre_len = max((len(it.pending) for _t, it in of(got, 1)), default=0)
            say("So what I was thinking is that we could take the remote control design from last week, and change the layout.", final=True)
            wait_for(lambda: any(it.is_final for _t, it in got), 4.0)
            seq = [len(it.pending) for _t, it in of(got, 1) if not it.is_final]
            after = seq[seq.index(pre_len):] if pre_len in seq else []
            check("先有預翻譯的橘字（前提）", pre_ok and pre_len > 20, (pre_ok, pre_len))
            check("定稿開始翻之後橘字沒有變短過，後來比預翻譯更長", after and all(b >= a for a, b in zip(after, after[1:])) and after[-1] > pre_len, (pre_len, seq))
        finally:
            close()

        # C3 已經逐段定稿的白字不動：半成品只接在後面當橘字（U16）
        pipe, mgr, tr, got, say, close = build(final_s=0.8, preview_s=0.1)
        try:
            say("Good morning to everyone, thank you for", wait=0.3)
            say("Good morning to everyone, thank you for joining", wait=0.3)
            say("Good morning to everyone, thank you for joining us", wait=0.1)
            white_ok = wait_for(lambda: any(it.translation for _t, it in of(got, 1)), 4.0)
            white = next((it.translation for _t, it in of(got, 1) if it.translation), "")
            say("Good morning to everyone, thank you for joining us today and for taking the time to review the remote control design.", final=True)
            wait_for(lambda: any(it.is_final for _t, it in got), 4.0)
            live = [it for _t, it in of(got, 1) if not it.is_final and it.pending and it.translation]
            fin = [it for _t, it in of(got, 1) if it.is_final]
            check("前半句先逐段定稿成白字（前提）", white_ok and white == "〔Good morning to everyone,〕", white)
            check("後半句翻到一半時：白字還是原來那段，橘字是後半句的譯文開頭", len(live) >= 2 and all(it.translation == white for it in live)
                  and all(it.pending.startswith("〔thank you for joining us today") for it in live[-2:]), [(it.translation, it.pending[:14]) for it in live][-3:])
            check("定稿：兩段接起來的整句白字", fin and fin[0].translation.startswith(white) and "review the remote control design" in fin[0].translation and fin[0].pending == "",
                  fin and fin[0].translation)
        finally:
            close()

        # C4 使用者的設定與開關
        for label, kw, setup in (
            ("預翻譯兩個都關掉的人（不想看還沒定稿的譯文）", {"smart_preview": False, "translate_interim": False}, None),
            ("視窗隱藏省電中（沒有人在看）", {}, "hidden"),
            ("開關關掉（3.32 的做法）", {}, "off"),
        ):
            pl.STREAM_FINALS = setup != "off"
            pipe, mgr, tr, got, say, close = build(final_s=0.5, **kw)
            if setup == "hidden":
                pipe._display_active = False
            try:
                say(LONG, final=True)
                ok = wait_for(lambda g=got: any(it.is_final for _t, it in g), 4.0)
                fin = [it for _t, it in got if it.is_final]
                check(f"{label}：沒有半成品橘字，定稿照舊", ok and fin and fin[0].translation == f"〔{LONG}〕" and not any(it.pending for _t, it in got) and getattr(pipe, "stream_updates", 0) == 0
                      and all(not r["sink"] for r in mgr.recs), ([len(it.pending) for _t, it in got], mgr.recs))
            finally:
                close()
        pl.STREAM_FINALS = True

        # C5 逐字預翻譯（translate_interim）開著的人也有
        pipe, mgr, tr, got, say, close = build(final_s=0.8, smart_preview=False, translate_interim=True)
        try:
            say(LONG, final=True)
            wait_for(lambda: any(it.is_final for _t, it in got), 4.0)
            check("只開「逐字預翻譯」的人：定稿一樣一邊翻一邊顯示", sum(1 for _t, it in got if it.pending and not it.is_final) >= 2, [len(it.pending) for _t, it in got])
        finally:
            close()

        # C6 這句用到詞彙表：不顯示半成品，定稿照舊
        pipe, mgr, tr, got, say, close = build(final_s=0.5, glossary={"ETA": "預計時間（ETA）"})
        try:
            say("What is the ETA for the new remote control design that we talked about this week?", final=True)
            ok = wait_for(lambda: any(it.is_final for _t, it in got), 4.0)
            check("這句用到詞彙表：沒有半成品橘字，定稿有譯文", ok and not any(it.pending for _t, it in got), [len(it.pending) for _t, it in got])
        finally:
            close()
    finally:
        if flag is None:
            with contextlib.suppress(AttributeError):
                del pl.STREAM_FINALS
        else:
            pl.STREAM_FINALS = flag
        tr_mod.learning.shared = real_shared
    check("出廠是開著的", getattr(pl, "STREAM_FINALS", None) is True and getattr(local_mt, "STREAM_ON_CPU_ONLY", None) is True)
    return kept.get("items") or []


# ---------------------------------------------------------------------------
# D 字幕清單
# ---------------------------------------------------------------------------
def section_model(items):
    print("[D] 字幕清單（真的 SubtitleListModel）：半成品是橘字，定稿後清掉")
    from PySide6.QtCore import QCoreApplication

    from app.ui_overlay import SubtitleListModel

    QCoreApplication.instance() or QCoreApplication([])
    if not items:
        check("有整條流程送出來的更新可以重播（前提）", False)
        return
    m = SubtitleListModel(2)
    seen = []
    for it in items:
        m.upsert(it)
        idx = m.index(m.rowCount() - 1, 0)
        seen.append((m.rowCount(), m.data(idx, m.TranslationRole) or "", m.data(idx, m.PendingRole) or "", bool(it.is_final)))
    live = [s for s in seen if not s[3] and s[2]]
    check("同一句從頭到尾只有一張卡", all(s[0] == 1 for s in seen), [s[0] for s in seen])
    check("翻到一半：卡片的橘字欄位一次比一次長、白字欄位是空的", len(live) >= 3 and all(len(b[2]) > len(a[2]) for a, b in zip(live, live[1:])) and all(s[1] == "" for s in live),
          [(len(s[1]), len(s[2])) for s in seen])
    check("定稿：白字是整句、橘字清掉", seen[-1][3] and seen[-1][1] == f"〔{LONG}〕" and seen[-1][2] == "", seen[-1])


# ---------------------------------------------------------------------------
# E 量測工具
# ---------------------------------------------------------------------------
def section_bench():
    print("[E] 量測工具：「譯文出現一半／八成」")
    import app_cpu_bench as b

    hist = [(10.0, 0), (10.4, 8), (11.0, 20), (11.6, 31), (12.0, 40)]
    check("出現一半＝第一次達到最後長度一半的時間", b.visible_at(hist, 40, 0.5, 99.0) == 11.0 and b.visible_at(hist, 40, 0.8, 99.0) == 12.0, (b.visible_at(hist, 40, 0.5, 99.0), b.visible_at(hist, 40, 0.8, 99.0)))
    check("預翻譯已經先顯示了一半以上：算它出現的那一刻", b.visible_at([(5.0, 30), (9.0, 40)], 40, 0.5, 99.0) == 5.0)
    check("一直沒達到：用定稿的時間", b.visible_at([(5.0, 3)], 40, 0.5, 9.0) == 9.0 and b.visible_at([], 40, 0.5, 9.0) == 9.0)
    check("中位數與九成", b.med_p90([1.0, 2.0, 3.0, 4.0, 10.0]) == (3.0, 4.0) and b.med_p90([]) == (None, None), b.med_p90([1.0, 2.0, 3.0, 4.0, 10.0]))
    s = b.summarize({"spec": "igpu:hymt:on", "cores": 8, "self_cores": 0.2, "child_cores": 0.5, "finals": 3, "latency_s": [1.0, 2.0, 4.0],
                     "vis50_s": [0.5, 1.0, 2.0], "vis80_s": [0.8, 1.5, 3.0], "stream_updates": 12, "stream_sentences": 3})
    check("結果列帶著出現一半／八成的時間與一邊翻一邊顯示的句數", s["vis50_s"] == (1.0, 1.0) and s["vis80_s"] == (1.5, 1.5) and s["stream_updates"] == 12 and s["stream_sentences"] == 3, s)
    src = (ROOT / "tools" / "app_cpu_bench.py").read_text(encoding="utf-8")
    check("量測工具有 --no-stream（3.32 的做法，對照用）", '"--no-stream"' in src and "STREAM_FINALS = False" in src)


# ---------------------------------------------------------------------------
# F 真的 llama.cpp（開發機）
# ---------------------------------------------------------------------------
def section_real():
    print("[F] 真的 llama.cpp CPU 版：半成品真的比整句早到")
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
                "so that the volume keys are easier to reach, and then ask the marketing team whether the yellow colour still fits the brand.")
    prompt = local_mt.build_prompt(long_src, "en", "zh-TW")
    try:
        srv.chat(local_mt.build_prompt("Hello there.", "en", "zh-TW"), max_tokens=32, timeout=60.0)  # 暖機
        plain = srv.chat(prompt, max_tokens=local_mt.max_tokens_for(long_src), timeout=60.0)
        views: list = []
        t0 = time.monotonic()
        out = srv.chat(prompt, max_tokens=local_mt.max_tokens_for(long_src), timeout=60.0,
                       on_delta=lambda acc: views.append((time.monotonic() - t0, local_mt.partial_view(acc, "zh-TW"))))
        total = time.monotonic() - t0
        shown = [(t, v) for t, v in views if v]
        final = local_mt.partial_view(out + "。", "zh-TW")  # 整句轉繁體的樣子（多墊一個字給它拿掉）
        half = next((t for t, v in shown if len(v) >= 0.5 * len(final)), None)
        print(f"  INFO  整句 {total:.2f} 秒、{len(final)} 個字；第一批字 {shown[0][0] if shown else -1:.2f} 秒；出現一半 {half if half is not None else -1:.2f} 秒；共 {len(shown)} 段")
        # 這個模型每次用字會有一點不同（取樣），所以不比兩次的內容；只看都是中文、長度差不多、最後一段半成品就是這次的整句
        check("真的伺服器：一邊翻一邊交出去的整句是中文、跟一次收完的長度差不多、最後一段就是整句",
              any("一" <= c <= "鿿" for c in out) and 0.6 * len(plain) <= len(out) <= 1.6 * len(plain) and views and local_mt.partial_view(out + "。", "zh-TW").startswith(shown[-1][1]),
              (plain, out))
        check("半成品有很多段、一段比一段長（或一樣長）", len(shown) >= 8 and all(len(b[1]) >= len(a[1]) for a, b in zip(shown, shown[1:])), len(shown))
        check("第一批字在整句時間的三成五以內出現", shown and shown[0][0] < 0.35 * total, (shown and shown[0][0], total))
        check("出現一半的時間不到整句的七成五", half is not None and half < 0.75 * total, (half, total))
    finally:
        srv.stop()


def main() -> int:
    items: list = []
    for section in (section_http, section_rules, section_pipeline, section_bench, section_real):
        try:
            res = section()
            if section is section_pipeline:
                items = res or []
        except Exception as exc:  # 一段壞掉不擋後面幾段（拿舊版程式來跑時看得到每一段各自的結果）
            check(f"{section.__name__} 跑完沒有例外", False, repr(exc))
    try:
        section_model(items)
    except Exception as exc:
        check("section_model 跑完沒有例外", False, repr(exc))
    print("ALL_V333_PASSED" if not FAILS else f"V333_FAILED: {FAILS}")
    return 0 if not FAILS else 1


if __name__ == "__main__":
    sys.exit(main())
