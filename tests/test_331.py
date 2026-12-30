"""v3.31 回歸測試：剛翻過的同一段原文不再翻一次（把 CPU 留給使用者）、整條流程 CPU 量測工具。

辨識搬到內顯（3.29）之後，真人會議量到剩下最大的一塊是 AI 離線翻譯（CPU）：150 秒 87 次請求，
其中 42 次定稿有 17 次是把幾秒前剛預翻譯過、一模一樣的原文再翻一遍。3.31 直接沿用那一次的結果。

A 規則（假的引擎）：哪些情況沿用、哪些情況一定重翻（文字不同、詞彙表改了、設定改了、過期、會看上下文的引擎）
B 整條流程（真的辨識＋電腦語音＋假的翻譯引擎）：同一段原文不會送去翻譯兩次，畫面上的譯文仍然對得上原文
C 量測工具 tools/app_cpu_bench.py 的計算
"""
from __future__ import annotations

import os
import re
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

_TMP = Path(tempfile.mkdtemp(prefix="tlt_331_"))
cfg_mod.USER_DATA_DIR = _TMP
cfg_mod.CONFIG_PATH = _TMP / "config.json"

import app.translator as tr_mod  # noqa: E402
from app.config import AppConfig  # noqa: E402
from app.local_mt import HymtUnavailable  # noqa: E402
from app.offline_nmt import HYMT_LABEL  # noqa: E402
from app.translator import LiveTranslator  # noqa: E402

FAILS: list = []


def check(name, cond, detail=""):
    print(("  PASS  " if cond else "  FAIL  ") + name + ("" if cond else f"  -> {str(detail)[:500]}"), flush=True)
    if not cond:
        FAILS.append(name)


class FakeMem:
    """假的「越用越聰明」記憶：tm＝使用者改過的整句譯法、fix＝譯文用詞修正。"""

    def __init__(self):
        self.tm, self.fix = {}, {}

    def tm_lookup(self, src):
        return self.tm.get(src.strip())

    def apply_mt(self, text):
        for a, b in self.fix.items():
            text = text.replace(a, b)
        return text

    def apply_asr(self, text):
        return text


class FakeHymt:
    def __init__(self, owner):
        self._o = owner

    def usable(self):
        return self._o.hymt_ok

    def ready(self):
        return self._o.hymt_ok and self._o.hymt_ready

    def state(self):
        return ("ready" if self.ready() else "starting", "")


class FakeMgr:
    """假的離線翻譯管理員：記下每一次真的「送去翻譯」的原文。AI 離線翻譯回「〔原文〕」，離線語言包回「［原文］」。"""

    def __init__(self):
        self.calls = []  # (引擎, 原文, 是不是預翻譯)
        self.hymt_ok, self.hymt_ready = True, True
        self.fail_next = None
        self.empty_next = False
        self.hymt = FakeHymt(self)
        self.lock = threading.Lock()

    def hymt_usable(self, dst_lang="zh-TW"):
        return self.hymt_ok

    def can_translate(self, src, dst, text_hint=""):
        return True

    def hymt_translate(self, text, src_lang, dst_lang, interim=False):
        if self.fail_next is not None:
            exc, self.fail_next = self.fail_next, None
            raise exc
        if not self.hymt_ready:
            raise HymtUnavailable("starting")
        with self.lock:
            self.calls.append(("hymt", text, bool(interim)))
        if self.empty_next:
            self.empty_next = False
            return ""
        return f"〔{text}〕"

    def translate(self, text, src_lang, dst_lang, *, use_hymt=True, interim=False):
        if use_hymt and self.hymt_ok and self.hymt_ready:
            return self.hymt_translate(text, src_lang, dst_lang, interim=interim), HYMT_LABEL
        with self.lock:
            self.calls.append(("argos", text, bool(interim)))
        return f"［{text}］", "離線語言包"


def make(provider="auto_best", **kw):
    cfg = AppConfig()
    cfg.translator_provider = provider
    cfg.source_language, cfg.target_language = "en", "zh-TW"
    cfg.glossary = {}
    for k, v in kw.items():
        setattr(cfg, k, v)
    mgr = FakeMgr()
    tr = LiveTranslator(cfg, offline_mgr=mgr)
    if provider == "auto_best":  # AI 離線翻譯不能用時的備援固定走離線（不連網、不找本機 LLM）
        tr._resolve_endpoint = lambda c: ("offline", "", "", "offline")
    return cfg, mgr, tr


def n_calls(mgr, text=None, engine=None):
    return sum(1 for e, t, _i in mgr.calls if (text is None or t == text) and (engine is None or e == engine))


S1 = "Does that make sense?"
S2 = "We should update the firmware first."


def section_rules():
    print("[A] 規則（假的引擎）")
    real_shared = tr_mod.learning.shared
    try:
        _section_rules()
    finally:
        tr_mod.learning.shared = real_shared  # 後面的整條流程要用真的（辨識結果也會經過它）


def _section_rules():
    mem = FakeMem()
    tr_mod.learning.shared = lambda: mem

    # A1 預翻譯過、定稿時原文一模一樣 → 不再送一次
    cfg, mgr, tr = make()
    p = tr.translate(S1, detected_lang="en", is_interim=True)
    f = tr.translate(S1, detected_lang="en", is_interim=False)
    check("預翻譯過的同一段，定稿不再送去翻譯（引擎只被叫 1 次）", n_calls(mgr, S1) == 1, mgr.calls)
    check("定稿拿到的就是剛剛那一次的譯文", p == f == f"〔{S1}〕", (p, f))
    check("沿用次數有記下來（量測用）", getattr(tr, "memo_hits", 0) == 1, getattr(tr, "memo_hits", None))
    check("沿用的定稿一樣會進上下文（之後給本機 LLM 參考）", list(tr._context)[-1:] == [(S1, f"〔{S1}〕")], list(tr._context))
    check("狀態列仍然顯示 AI 離線翻譯", tr._last_offline_label == HYMT_LABEL and tr._hymt_active)

    # A2 文字不同（就算只差句尾標點）→ 一定重翻
    tr.translate(S2, detected_lang="en", is_interim=True)
    out = tr.translate(S2.rstrip("."), detected_lang="en")
    check("原文只差句尾標點：照樣重翻，不沿用", n_calls(mgr, S2.rstrip(".")) == 1 and out == f"〔{S2.rstrip('.')}〕", mgr.calls)
    out = tr.translate("Something completely different.", detected_lang="en")
    check("沒翻過的原文：送去翻譯", n_calls(mgr, "Something completely different.") == 1)

    # A3 定稿之後同一句再出現（會議裡常講的短句）也沿用；預翻譯同理
    before = len(mgr.calls)
    tr.translate("Something completely different.", detected_lang="en")
    tr.translate("Something completely different.", detected_lang="en", is_interim=True)
    check("一分鐘內同一句又出現：沿用", len(mgr.calls) == before, mgr.calls[before:])

    # A4 詞彙表改了（原地改同一個 dict）→ 重翻
    cfg, mgr, tr = make()
    tr.translate(S1, detected_lang="en", is_interim=True)
    cfg.glossary["sense"] = "道理"
    tr.translate(S1, detected_lang="en")
    check("詞彙表原地多了一個詞：重翻（指紋不同）", any(not i for _e, _t, i in mgr.calls) and tr.memo_hits == 0, mgr.calls)
    check("詞彙表指紋：內容一樣就一樣、內容不同就不同、順序無關",
          tr_mod.glossary_fingerprint({"a": "1", "b": "2"}) == tr_mod.glossary_fingerprint({"b": "2", "a": "1"})
          and tr_mod.glossary_fingerprint({"a": "1"}) != tr_mod.glossary_fingerprint({"a": "2"})
          and tr_mod.glossary_fingerprint(None) == tr_mod.glossary_fingerprint({}))

    # A5 設定改了（目標語言、引擎…）→ 之前的全部不算
    cfg, mgr, tr = make()
    tr.translate(S1, detected_lang="en", is_interim=True)
    cfg2 = AppConfig()
    cfg2.translator_provider, cfg2.source_language, cfg2.target_language, cfg2.glossary = "auto_best", "en", "ja", {}
    tr.update_config(cfg2)
    tr._resolve_endpoint = lambda c: ("offline", "", "", "offline")
    tr.translate(S1, detected_lang="en")
    check("改了目標語言：重翻", len(mgr.calls) == 2, mgr.calls)
    tr.update_config(cfg2)
    tr._resolve_endpoint = lambda c: ("offline", "", "", "offline")
    tr.translate(S1, detected_lang="en")
    check("任何一次套用設定都清掉記住的譯文", len(mgr.calls) == 3, mgr.calls)

    # A6 過期、容量
    cfg, mgr, tr = make()
    tr.translate(S1, detected_lang="en", is_interim=True)
    with tr._lock:
        for k, (t, z) in list(tr._memo.items()):
            tr._memo[k] = (t - tr_mod.MEMO_TTL_S - 1.0, z)
    tr.translate(S1, detected_lang="en")
    check(f"超過 {tr_mod.MEMO_TTL_S:g} 秒：重翻", len(mgr.calls) == 2, mgr.calls)
    for i in range(tr_mod.MEMO_MAX + 20):
        tr.translate(f"Sentence number {i} is here.", detected_lang="en", is_interim=True)
    check(f"最多記 {tr_mod.MEMO_MAX} 段（舊的先丟）", len(tr._memo) == tr_mod.MEMO_MAX, len(tr._memo))
    before = len(mgr.calls)
    tr.translate("Sentence number 0 is here.", detected_lang="en")
    tr.translate(f"Sentence number {tr_mod.MEMO_MAX + 19} is here.", detected_lang="en")
    check("被丟掉的重翻、還留著的沿用", len(mgr.calls) == before + 1, mgr.calls[before:])

    # A7 失敗或空的結果不記
    cfg, mgr, tr = make()
    mgr.empty_next = True
    tr.translate(S1, detected_lang="en", is_interim=True)
    tr.translate(S1, detected_lang="en")
    check("預翻譯回空字串：不記，定稿照常翻", n_calls(mgr, S1) == 2, mgr.calls)
    cfg, mgr, tr = make()
    mgr.fail_next = HymtUnavailable("http 500")
    out1 = tr.translate(S1, detected_lang="en", is_interim=True)
    out2 = tr.translate(S1, detected_lang="en")
    check("預翻譯時 AI 離線翻譯出錯改用離線語言包：那個結果不沿用，定稿用 AI 離線翻譯",
          out1 == f"［{S1}］" and out2 == f"〔{S1}〕", (out1, out2, mgr.calls))

    # A8 新的一場、清上下文 → 清掉
    cfg, mgr, tr = make()
    tr.translate(S1, detected_lang="en", is_interim=True)
    tr.new_session()
    tr.translate(S1, detected_lang="en")
    tr.reset_context()
    tr.translate(S1, detected_lang="en")
    check("開始新的一場、清上下文都會清掉", n_calls(mgr, S1) == 3, mgr.calls)

    # A9 按了中斷：不記
    cfg, mgr, tr = make()
    tr._abort_flag.set()
    tr._memo_put(tr._memo_key(cfg, tr_mod.MEMO_HYMT, S1, "en", "zh-TW"), "x")
    check("中斷中不記東西", len(tr._memo) == 0)
    tr._abort_flag.clear()

    # A10 使用者改過的譯法優先；用詞修正在沿用時照樣套用
    cfg, mgr, tr = make()
    tr.translate(S1, detected_lang="en", is_interim=True)
    mem.fix["〔"] = "【"
    out = tr.translate(S1, detected_lang="en")
    check("沿用的譯文一樣會套用使用者之後加的用詞修正", out == f"【{S1}〕" and n_calls(mgr, S1) == 1, out)
    mem.tm[S1] = "使用者自己的譯法"
    out = tr.translate(S1, detected_lang="en")
    check("使用者改過整句譯法：用使用者的，不用記住的", out == "使用者自己的譯法", out)
    mem.tm.clear()
    mem.fix.clear()

    # A11 離線翻譯（設定選離線）：AI 離線翻譯的結果沿用；離線語言包的不記
    cfg, mgr, tr = make("offline_nmt")
    tr.translate(S1, detected_lang="en", is_interim=True)
    out = tr.translate(S1, detected_lang="en")
    check("選「離線翻譯」：AI 離線翻譯翻過的沿用", n_calls(mgr, S1) == 1 and out == f"〔{S1}〕", mgr.calls)
    cfg, mgr, tr = make("offline_nmt")
    mgr.hymt_ready = False  # AI 離線翻譯還在啟動：預翻譯先用離線語言包
    out1 = tr.translate(S1, detected_lang="en", is_interim=True)
    mgr.hymt_ready = True
    out2 = tr.translate(S1, detected_lang="en")
    check("預翻譯是離線語言包翻的、定稿時 AI 離線翻譯好了：定稿用 AI 離線翻譯，不沿用語言包的結果",
          out1 == f"［{S1}］" and out2 == f"〔{S1}〕", (out1, out2))
    cfg, mgr, tr = make("offline_nmt")
    mgr.hymt_ok = False
    tr.translate(S1, detected_lang="en", is_interim=True)
    tr.translate(S1, detected_lang="en")
    check("只有離線語言包：不記（它本來就快），兩次都照常翻", n_calls(mgr, S1, "argos") == 2 and len(tr._memo) == 0, mgr.calls)

    # A12 免費線上：沿用；換一家服務就不沿用
    cfg, mgr, tr = make("google_gtx")
    sent = []

    def fake_online(text, src, dst, service):
        sent.append((service, text))
        return f"〈{service}:{text}〉"

    tr._translate_online = fake_online
    p = tr.translate(S1, detected_lang="en", is_interim=True)
    f = tr.translate(S1, detected_lang="en")
    check("免費線上：預翻譯過的同一段不再送一次（少一次連線）", len(sent) == 1 and p == f, sent)
    cfg3 = AppConfig()
    cfg3.translator_provider, cfg3.source_language, cfg3.target_language, cfg3.glossary = "mymemory", "en", "zh-TW", {}
    tr.update_config(cfg3)
    out = tr.translate(S1, detected_lang="en")
    check("換一家線上服務：重翻", len(sent) == 2 and out.startswith("〈mymemory:"), sent)

    # A13 會看上下文的引擎（本機 LLM／雲端 API）：預翻譯與定稿都要真的送
    cfg, mgr, tr = make("lm_studio")
    mgr.hymt_ok = False
    posts = []

    class Resp:
        status_code = 200
        text = ""

        @staticmethod
        def json():
            return {"choices": [{"message": {"content": "這樣說得通嗎？"}}]}

    class Client:
        def post(self, url, **kw):
            posts.append(kw["json"]["max_tokens"])
            return Resp()

        def close(self):
            pass

    tr._client = Client()
    tr._resolve_endpoint = lambda c: ("openai_compat", "http://llm.invalid/v1", "", "some-model")
    p = tr.translate(S1, detected_lang="en", is_interim=True)
    f = tr.translate(S1, detected_lang="en")
    check("本機 LLM／雲端 API：預翻譯與定稿各送一次（定稿會帶上下文，不沿用）", posts == [180, 320] and p and f and len(tr._memo) == 0,
          (posts, p, f, len(tr._memo)))

    # A15 預翻譯還沒回來、同一段的定稿就到了：等那一次，不再送一次
    def slow_engine(mgr, delay, fail_first=False):
        real = mgr.hymt_translate
        state = {"n": 0}

        def f(text, src_lang, dst_lang, interim=False):
            state["n"] += 1
            time.sleep(delay)
            if fail_first and state["n"] == 1:
                raise HymtUnavailable("http 500")
            return real(text, src_lang, dst_lang, interim=interim)

        mgr.hymt_translate = f

    def race(tr, first_interim=True, gap=0.1, second_text=S1):
        out = {}

        def run(name, text, interim):
            t0 = time.perf_counter()
            out[name] = (tr.translate(text, detected_lang="en", is_interim=interim), time.perf_counter() - t0)

        a = threading.Thread(target=run, args=("first", S1, first_interim))
        b = threading.Thread(target=run, args=("second", second_text, not first_interim))
        t0 = time.perf_counter()
        a.start()
        time.sleep(gap)
        b.start()
        a.join(20)
        b.join(20)
        return out, time.perf_counter() - t0

    cfg, mgr, tr = make()
    slow_engine(mgr, 0.5)
    out, total = race(tr)
    check("預翻譯還在翻、同一段的定稿到了：只送一次，定稿等到同一個結果",
          n_calls(mgr, S1) == 1 and out["first"][0] == out["second"][0] == f"〔{S1}〕" and tr.memo_hits == 1, (mgr.calls, out))
    check("等的那一邊沒有多花時間（比自己再翻一次快）", out["second"][1] < 0.5 and total < 0.8, (out, total))
    check("等完之後不留下「正在翻」的記號", not tr._memo_inflight, tr._memo_inflight)

    cfg, mgr, tr = make()
    slow_engine(mgr, 0.4)
    out, total = race(tr, second_text=S2)
    check("不同的原文同時翻：互不等待（兩個都送、總時間跟一個差不多）", len(mgr.calls) == 2 and total < 0.75, (mgr.calls, total))

    cfg, mgr, tr = make()
    slow_engine(mgr, 0.3, fail_first=True)
    out, total = race(tr)
    check("先送的那一次失敗了：等的那一邊自己送，照樣拿到 AI 離線翻譯的譯文",
          out["second"][0] == f"〔{S1}〕" and out["first"][0] == f"［{S1}］", out)

    cfg, mgr, tr = make()
    slow_engine(mgr, 1.2)
    keep_wait = tr_mod.MEMO_WAIT_S
    tr_mod.MEMO_WAIT_S = 0.3
    try:
        out, total = race(tr)
    finally:
        tr_mod.MEMO_WAIT_S = keep_wait
    check("先送的那一次太久沒回來：等到上限就自己送，不會一直卡著", n_calls(mgr, S1) == 2 and out["second"][0] == f"〔{S1}〕", (mgr.calls, out))
    check(f"等待上限比預翻譯的逾時長一點、比定稿的逾時短（{tr_mod.MEMO_WAIT_S:g} 秒）", 4.0 < tr_mod.MEMO_WAIT_S < 8.0)

    cfg, mgr, tr = make()
    slow_engine(mgr, 1.0)
    res = {}

    def waiter():
        t0 = time.perf_counter()
        res["out"] = tr.translate(S1, detected_lang="en")
        res["dt"] = time.perf_counter() - t0

    a = threading.Thread(target=lambda: tr.translate(S1, detected_lang="en", is_interim=True))
    b = threading.Thread(target=waiter)
    a.start()
    time.sleep(0.1)
    b.start()
    time.sleep(0.1)
    tr._abort_flag.set()
    b.join(5)
    a.join(5)
    tr._abort_flag.clear()
    check("等的時候使用者按了中斷：馬上放手，不送、不回譯文", res.get("out") == "" and res.get("dt", 9) < 0.5, res)

    # A14 兩條翻譯執行緒同時用（預翻譯一條、定稿一條）不會出錯
    cfg, mgr, tr = make()
    errs = []

    def worker(interim):
        try:
            for i in range(300):
                tr.translate(f"Line {i % 40} goes here.", detected_lang="en", is_interim=interim)
        except Exception as exc:  # pragma: no cover
            errs.append(repr(exc))

    ts = [threading.Thread(target=worker, args=(b,)) for b in (True, False, True)]
    [t.start() for t in ts]
    [t.join(30) for t in ts]
    texts = [t for _e, t, _i in mgr.calls]
    check("三條執行緒同時翻 900 次：沒有例外、記的數量不超過上限", not errs and len(tr._memo) <= tr_mod.MEMO_MAX, errs[:2])
    check("同時翻的時候大部分都沿用（40 種原文，送出去的遠少於 900 次）", len(texts) < 200, len(texts))


SENTENCES = (
    "Does that make sense?",
    "We should update the firmware first, and then we test the camera again.",
    "I think the search works as well.",
    "Please send me the report before Friday.",
    "Does that make sense?",
)


def section_pipeline():
    print("[B] 整條流程：真的辨識＋電腦語音＋會數次數的假翻譯引擎")
    if os.environ.get("TLT_SKIP_SPEECH"):
        print("  SKIP  (TLT_SKIP_SPEECH)")
        return
    import numpy as np
    from PySide6.QtCore import QCoreApplication, Qt

    import test_progressive_commit as tpc
    from app.offline_nmt import OfflineNmtManager
    from app.pipeline import TranslationPipeline
    from app.vad_asr import FRAME_SAMPLES

    QCoreApplication.instance() or QCoreApplication([])
    with tempfile.TemporaryDirectory() as tmp:
        try:
            audio, _clauses, _ends = tpc.build_audio(Path(tmp), "Microsoft Zira Desktop", list(SENTENCES))
        except Exception as exc:
            print(f"  SKIP  speech synthesis unavailable ({exc})")
            return
    cfg = AppConfig()
    cfg.whisper_model, cfg.whisper_device, cfg.whisper_compute_type = "base", "auto", "float16"
    cfg.source_language, cfg.target_language = "en", "zh-TW"
    cfg.translator_provider = "offline_nmt"
    cfg.translate_interim, cfg.smart_preview, cfg.progressive_commit = False, True, True
    cfg.enable_speaker_diarization = False
    cfg.speaker_change_split = False
    cfg.capture_chat_speaker_names = False
    cfg.enable_ocr_speaker_lookup = False
    cfg.auto_save_transcript = False
    cfg.interim_interval_s, cfg.vad_silence_ms = 0.6, 700
    cfg.glossary = {}
    pipe = TranslationPipeline(cfg)
    packs = Path(os.environ.get("LOCALAPPDATA", "")) / "TeamsLiveTranslator" / "offline_models"
    if packs.is_dir():
        pipe._offline_nmt = OfflineNmtManager(packs)
    pipe._offline_nmt.hymt_prewarm = lambda *a, **k: False  # 這個測試不開真的 llama-server
    pipe._offline_nmt.can_translate = lambda *a, **k: True
    mgr = FakeMgr()
    slow = 0.25  # 假引擎每次花 0.25 秒（像 CPU 上的 AI 離線翻譯）
    real_hymt = mgr.hymt_translate

    def slow_hymt(text, src_lang, dst_lang, interim=False):
        time.sleep(slow)
        return real_hymt(text, src_lang, dst_lang, interim=interim)

    mgr.hymt_translate = slow_hymt
    tr = LiveTranslator(cfg, offline_mgr=mgr)
    pipe._translator = tr
    pipe._start_audio_capture = lambda: None
    pipe._init_transcript_files = lambda: None
    pipe._append_transcript_file = lambda item: None
    items = []
    pipe.subtitle_ready.connect(lambda it: items.append(it), Qt.DirectConnection)
    pipe._do_start()
    if not pipe._running:
        print("  SKIP  pipeline failed to start")
        pipe.shutdown()
        return
    try:  # 先讓辨識模型載好（顯示卡滿了改用 CPU 也在這裡發生），再開始餵聲音
        pipe._asr.transcribe(np.zeros(16000, np.float32), is_final=False)
    except Exception as exc:
        print(f"  INFO  warm-up: {exc!r}")
    time.sleep(1.0)
    mgr.calls.clear()
    frame_s = FRAME_SAMPLES / 16000
    t0 = time.perf_counter()
    for k, i in enumerate(range(0, len(audio) - FRAME_SAMPLES + 1, FRAME_SAMPLES)):
        delay = t0 + (k + 1) * frame_s - time.perf_counter()
        if delay > 0:
            time.sleep(delay)
        pipe._enqueue_audio(np.asarray(audio[i : i + FRAME_SAMPLES]).copy())
    time.sleep(6.0)
    pipe._do_stop()
    pipe.shutdown()

    calls = list(mgr.calls)
    previews = [t for _e, t, i in calls if i]
    finals_sent = [t for _e, t, i in calls if not i]
    hits = getattr(tr, "memo_hits", 0)
    print(f"  INFO  {pipe._asr.backend_label}；送去翻譯 {len(calls)} 次（預翻譯 {len(previews)}、定稿 {len(finals_sent)}），沿用 {hits} 次")
    for _e, t, i in calls:
        print(f"        {'預' if i else '定'}  {t[:80]}")
    check("辨識有出字（前提）", len(items) >= 3, len(items))
    check("這段有預翻譯發生（前提）", len(previews) >= 1, calls)
    # 第 5 句跟第 1 句一樣、相隔不到一分鐘：也算「剛翻過」
    texts = [t for _e, t, _i in calls]
    dup = sorted({t for t in texts if texts.count(t) > 1})
    check("同一段原文不會送去翻譯兩次", not dup, dup)
    check("真的有沿用（至少 1 次）", hits >= 1, hits)
    done = [it for it in items if it.is_final and (it.translation or "").strip()]
    by_utt = {it.utterance_id: it for it in done}
    norm = lambda s: re.sub(r"[\W_]+", "", s).lower()  # noqa: E731
    bad = []
    for it in by_utt.values():
        inner = "".join(re.findall(r"〔(.*?)〕", it.translation))
        if norm(inner) != norm(it.original):
            bad.append((it.original, it.translation))
    check("每一句定稿的譯文都對得上自己的原文（沿用沒有接錯句）", len(by_utt) >= 3 and not bad, (len(by_utt), bad[:2]))
    check("每一句都有譯文", len(by_utt) >= 4, [it.original for it in by_utt.values()])


def section_bench_math():
    print("[C] 量測工具的計算")
    import app_cpu_bench as b

    check("組合寫法：辨識:翻譯:語者分辨", b.parse_spec("igpu:hymt:on") == ("igpu", "hymt", "on") and b.parse_spec("cpu:none:off") == ("cpu", "none", "off"))
    bad = 0
    for s in ("igpu", "igpu:hymt", "gpu:hymt:on", "igpu:llm:on", "igpu:hymt:yes", "igpu:hymt:on:x"):
        try:
            b.parse_spec(s)
        except ValueError:
            bad += 1
    check("寫錯的組合會被拒絕", bad == 6, bad)
    check("預設的組合都合法、有 CPU 對照組", all(b.parse_spec(s) for s in b.DEFAULT_SPECS) and any(s.startswith("cpu:") for s in b.DEFAULT_SPECS))
    check("幾顆核心＝CPU 秒數 ÷ 經過秒數", b.cores_used(30.0, 150.0) == 0.2 and b.cores_used(1.0, 0) == 0.0)
    rows = b.thread_table({1: 1.0, 2: 5.0, 3: 0.0}, {1: 4.0, 2: 5.0, 3: 6.0, 4: 1.5}, {1: "ASRWorker", 2: "Idle"}, 10.0)
    check("執行緒表：有名字的逐一列、沒用 CPU 的不列、沒名字的合成一列",
          rows == [["ASRWorker", 0.3], ["（模型運算的原生執行緒）", 0.75]], rows)
    s = b.summarize({"spec": "igpu:hymt:on", "cores": 8, "self_cores": 0.35, "child_cores": 0.72, "finals": 35, "translated": 35,
                     "memo_hits": 17, "latency_s": [0.5, 1.0, 1.5, 2.0, 9.0], "threads": []})
    check("一列的合計、百分比、延遲", s["total_cores"] == 1.07 and s["total_pct"] == 13.4 and s["latency_median_s"] == 1.5
          and s["latency_p90_s"] == 2.0 and s["memo_hits"] == 17, s)
    s0 = b.summarize({"spec": "igpu:none:on", "cores": 4, "self_cores": 0.25, "child_cores": 0.0, "finals": 0, "translated": 0, "latency_s": []})
    check("沒有任何定稿時不會出錯", s0["latency_median_s"] is None and s0["total_cores"] == 0.25, s0)
    src = (ROOT / "tools" / "app_cpu_bench.py").read_text(encoding="utf-8")
    check("量測工具不會寫回安裝版的檔案、不找這台的本機 LLM", "_save_manifest = lambda data: calib.update(data)" in src and "LMSTUDIO_AUTO_URL" in src)


def main() -> int:
    section_rules()
    section_bench_math()
    section_pipeline()
    print("ALL_V331_PASSED" if not FAILS else f"V331_FAILED: {FAILS}")
    return 0 if not FAILS else 1


if __name__ == "__main__":
    sys.exit(main())
