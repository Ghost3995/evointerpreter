"""v3.36.1 回歸測試：字幕卡一直停在橘色不定稿（問題清單 #56）、模式切換要無縫（鐵則 U32）、
智慧自動以外不替使用者換來源（U33）、翻譯品質第一（U34：沒有人講話的段落不能留下字、提早出字不影響主字幕）。

現象（3.36，語音辨識用雲端）：字幕一直是橘色沒有定稿，手動選離線翻譯也一樣；看影片時留下沒有人講的話。
重現（假的雲端服務，真的 HTTP，每分鐘 20 次、額度一點一點補回來）：3.25、3.31、3.36 都是 10 句卡 7 句，跟翻譯模式無關。

A 規則：CloudGate（假時鐘）— 被擋之後自己控制次數、定稿優先、冷卻與試探
B 雲端辨識那一次請求：錯誤分類、逾時、不是人聲的段落丟掉；本機備援只在智慧自動、絕不下載
C 管線：定稿辨識失敗／判定不是話／翻譯塞住 → 已經顯示的字幕卡一定有結局；log 不含字幕內容
D 設定組合：備援開關、提早出字預設關與升級、狀態列與英文介面
E 提早出字開或關：主字幕完全一樣（這個選項只影響分享視窗）
F 真視窗：分享視窗開著、提早出字開或關，導讀都一路走到句尾
G 真實管線照實際速度跑（每個情境一個子行程，平行）：雲端辨識各種壞法 × 翻譯模式、智慧自動裡的自動切換、
  手動切換 20 種、像影片的素材（音樂＋真人講話）

共用工具：tests\\seamless_rig.py。執行：.\\.venv\\Scripts\\python.exe tests\\test_3361.py
"""
from __future__ import annotations

import copy
import json
import logging
import os
import queue
import re
import subprocess
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
import quick_exit  # noqa: E402  直接結束行程，不跑 DLL 收尾
os.environ.setdefault("TLT_QUIET_NOTIFY", "1")
os.environ.setdefault("QSG_RENDER_LOOP", "basic")  # 跟程式一樣（app\\entry.py）

import numpy as np  # noqa: E402

OK = True
SR = 16000
SENT = [
    "Good morning everyone, thanks for joining the call today.",
    "We need to review the schedule, and then decide who owns the next step.",
    "The first prototype arrived last week, but two of the units failed the drop test.",
    "I think we should ask the supplier for a new batch before the end of the month.",
    "Can you send me the latest numbers after this meeting?",
    "Marketing wants the launch video ready by Friday, which is a little tight.",
    "Let's move the design review to Wednesday afternoon.",
    "If the firmware is stable, we can start the pilot run next Monday.",
    "Does anyone have questions about the budget?",
    "Okay, that's all for today, thank you very much.",
]
MODES = ["auto_best", "offline_nmt", "free_builtin", "lm_studio", "ollama"]


def check(name, cond, detail=""):
    global OK
    if cond:
        print(f"  PASS  {name}")
    else:
        OK = False
        print(f"  FAIL  {name}  -> {str(detail)[:700]}")
    return bool(cond)


def cjk(s: str) -> bool:
    return any("一" <= c <= "鿿" for c in s)


# ====================================================================== A 規則（假時鐘）
def section_a_gate():
    print("[A] CloudGate：這一次要不要送雲端")
    from app import stt_gate as g

    now = [1000.0]
    gate = g.CloudGate(clock=lambda: now[0])
    for _ in range(200):  # 沒有被擋過的服務（付費方案）：完全不限制
        assert gate.allow(False, True)
        gate.note_sent(False)
        gate.on_ok()
        now[0] += 0.5
    check("沒有被擋過：每一次都送雲端（付費方案不受影響）", gate.budget is None and gate.blocked == 0)

    gate = g.CloudGate(clock=lambda: now[0])
    for _ in range(20):
        gate.allow(False, True)
        gate.note_sent(False)
        gate.on_ok()
        now[0] += 0.5
    gate.allow(False, True)
    gate.note_sent(False)
    cool = gate.on_fail(g.KIND_QUOTA, 3.0)
    check("被每分鐘次數擋住：照服務說的秒數冷卻，記住一分鐘給幾次", cool == 3.0 and gate.budget == 20 and gate.kind == g.KIND_QUOTA,
          (cool, gate.budget, gate.kind))
    check("冷卻中、本機可以接手：暫時結果與定稿都不送雲端", not gate.allow(False, True) and not gate.allow(True, True))
    check("冷卻中、沒有本機、額度類：定稿也不送（送了也是被拒絕）", not gate.allow(True, False))
    now[0] += 3.1
    check("冷卻完、本機可以接手：暫時結果交給本機，定稿送雲端", not gate.allow(False, True) and gate.allow(True, True))
    check("狀態：沒有在冷卻、知道有上限", gate.state() == ("", True), gate.state())

    # 每天的額度用完（retry-after 很久）：最多等 10 分鐘試探一次，不當成每分鐘上限
    gate = g.CloudGate(clock=lambda: now[0])
    gate.note_sent()
    cool = gate.on_fail(g.KIND_QUOTA, 7200.0)
    check("每天的額度用完：冷卻不超過 10 分鐘、不當成每分鐘上限", cool == g.COOL_QUOTA_MAX_S and gate.budget is None, (cool, gate.budget))

    gate = g.CloudGate(clock=lambda: now[0])
    cools = []
    for _ in range(6):
        gate.note_sent()
        cools.append(gate.on_fail(g.KIND_NETWORK))
        now[0] += cools[-1] + 0.1
    check("連不上：冷卻 15 秒起、連續失敗加倍、最多 2 分鐘", cools == [15.0, 30.0, 60.0, 120.0, 120.0, 120.0], cools)
    gate.note_sent()
    gate.on_fail(g.KIND_NETWORK)
    check("連不上的冷卻中、沒有本機：定稿照樣送（只有這個機會）；有本機就交給本機",
          gate.allow(True, False) and not gate.allow(True, True) and not gate.allow(False, False))
    gate.on_ok()
    check("成功一次就恢復", gate.kind == "" and gate.allow(False, True))
    gate.note_sent()
    check("金鑰被拒絕：10 分鐘內不再送（重試也沒用）", gate.on_fail(g.KIND_AUTH) == g.COOL_HARD_S and not gate.allow(True, False))
    check("HTTP 狀態分類", [g.kind_of_status(c) for c in (429, 401, 403, 400, 404, 500, 503)] ==
          [g.KIND_QUOTA, g.KIND_AUTH, g.KIND_AUTH, g.KIND_REQUEST, g.KIND_REQUEST, g.KIND_SERVER, g.KIND_SERVER])
    check("retry-after 看得懂秒數、看不懂的當沒有", g.parse_retry_after("7") == 7.0 and g.parse_retry_after("Wed, 21 Oct") is None
          and g.parse_retry_after(None) is None)

    # 模擬 5 分鐘：服務每分鐘 20 次（一開始 20 次，之後每 3 秒補 1 次），每 0.5 秒一次暫時結果、每 4 秒一句定稿
    def simulate(local_ok: bool, sentence_s: float = 4.0):
        t = [0.0]
        gate = g.CloudGate(clock=lambda: t[0])
        tokens, last = 20.0, 0.0
        out = {"finals": 0, "final_cloud": 0, "final_429": 0, "final_blocked": 0, "interim_cloud": 0, "n429": 0, "late_interims": 0}
        steps = int(300 / 0.5)
        per = int(sentence_s / 0.5)
        for k in range(1, steps + 1):
            t[0] = k * 0.5
            is_final = k % per == 0
            out["finals"] += int(is_final)
            if not gate.allow(is_final, local_ok):
                out["final_blocked"] += int(is_final)
                continue
            gate.note_sent(is_final)
            tokens = min(20.0, tokens + (t[0] - last) * 20 / 60.0)
            last = t[0]
            if tokens >= 1.0:
                tokens -= 1.0
                gate.on_ok()
                out["final_cloud" if is_final else "interim_cloud"] += 1
                out["late_interims"] += int(not is_final and t[0] >= 60)
            else:
                out["n429"] += 1
                out["final_429"] += int(is_final)
                gate.on_fail(g.KIND_QUOTA, max(1.0, (1.0 - tokens) * 3.0))
        return out

    a = simulate(True)
    check("模擬 5 分鐘（智慧自動，本機接手暫時結果）：75 句定稿幾乎都走雲端（其餘由本機做）、被拒絕不超過 3 次",
          a["final_cloud"] >= a["finals"] - 4 and a["n429"] <= 3, a)
    b = simulate(False)
    check("模擬 5 分鐘（沒有本機可用）：定稿被拒絕或沒送不超過 2 句（3.36：大部分被拒絕）",
          b["final_blocked"] + b["final_429"] <= 2 and b["n429"] <= 4, b)
    check("沒有本機可用：剩下的額度還是有分給暫時結果（不是整場都沒有預覽）", b["late_interims"] >= 8, b)
    c = simulate(False, sentence_s=2.0)  # 短句很多：每分鐘 30 句，超過服務給的 20 次
    check("每分鐘 30 句短句（超過服務給的 20 次）：服務給得出來的次數都用在定稿（5 分鐘 100 次裡至少 90 句）、暫時結果不搶",
          c["final_cloud"] >= 90 and c["interim_cloud"] <= 25, c)


# ====================================================================== B 雲端辨識那一次請求
def _cloud_cfg(stt, provider="auto_best", **kw):
    from app.config import AppConfig

    cfg = AppConfig()
    cfg.asr_provider = "openai_compatible_stt"
    cfg.stt_base_url, cfg.stt_api_key, cfg.stt_model = stt.base_url, "k-" + "t" * 8, "whisper-large-v3-turbo"
    cfg.whisper_model, cfg.whisper_device, cfg.whisper_compute_type = "base", "cpu", "int8"
    cfg.source_language, cfg.target_language = "en", "zh-TW"
    cfg.translator_provider = provider
    for k, v in kw.items():
        setattr(cfg, k, v)
    return cfg


def section_b_cloud_call():
    print("[B] 雲端辨識那一次請求、本機備援")
    import seamless_rig as rig
    from app import stt_gate as g
    from app import vad_asr as va

    reply = {"v": "hello everyone this is a test"}
    stt = rig.FakeStt(lambda audio: reply["v"])
    audio = (np.random.default_rng(1).standard_normal(SR * 2) * 0.05).astype(np.float32)
    saved = (va.CLOUD_INTERIM_TIMEOUT_S, va.CLOUD_QUICK_INTERIM_TIMEOUT_S)
    try:
        asr = va.WhisperASR(_cloud_cfg(stt), on_status=lambda _m: None)
        cfg = asr._cfg
        check("正常：拿到文字與語言代碼", asr._transcribe_cloud(audio, cfg, 1.5) == ("hello everyone this is a test", "en"))

        def fail_of(mode, **kw):
            stt.mode = mode
            try:
                asr._transcribe_cloud(audio, cfg, 1.5, **kw)
            except va.CloudSttError as exc:
                return exc
            finally:
                stt.mode = "ok"
            return None

        e = fail_of("status:429")
        check("429 → 額度類，帶服務說的秒數", e is not None and e.kind == g.KIND_QUOTA and e.status == 429 and e.retry_after == 2.0,
              e and (e.kind, e.status, e.retry_after))
        e = fail_of("status:401")
        check("401 → 金鑰被拒絕", e is not None and e.kind == g.KIND_AUTH)
        e = fail_of("status:500")
        check("500 → 服務異常", e is not None and e.kind == g.KIND_SERVER)
        e = fail_of("close")
        check("直接斷線 → 連不上", e is not None and e.kind == g.KIND_NETWORK)
        va.CLOUD_INTERIM_TIMEOUT_S, va.CLOUD_QUICK_INTERIM_TIMEOUT_S = 0.6, 0.3
        t0 = time.monotonic()
        e = fail_of("hang", is_final=False)
        took = time.monotonic() - t0
        check("收了不回 → 暫時結果照逾時放棄（不會卡半分鐘）", e is not None and e.kind == g.KIND_NETWORK and took < 1.5, took)
        t0 = time.monotonic()
        e = fail_of("hang", is_final=False, quick=True)
        took_q = time.monotonic() - t0
        check("本機已經可以接手時等得更短", e is not None and took_q < took and took_q < 1.0, (took_q, took))
        check("本機可以接手時的逾時比平常短（設定值）", saved[1] < saved[0] and va.CLOUD_QUICK_FINAL_TIMEOUT_S < va.CLOUD_FINAL_TIMEOUT_S)
        asr2 = va.WhisperASR(_cloud_cfg(stt, stt_api_key=""), on_status=lambda _m: None)
        try:
            asr2._transcribe_cloud(audio, asr2._cfg, 1.5)
            e = None
        except va.CloudSttError as exc:
            e = exc
        check("沒有填金鑰 → 金鑰類（不會送出去）", e is not None and e.kind == g.KIND_AUTH)

        # 不是人聲的段落（音樂、音效被寫成字）：跟本機辨識同一個標準丟掉
        seg = lambda text, nsp, lp=-0.3: {"text": text, "no_speech_prob": nsp, "avg_logprob": lp}  # noqa: E731
        f = va.cloud_segments_filter
        check("每一段都是人聲：文字原封不動", f("Hello there. How are you?", [seg(" Hello there.", 0.02), seg(" How are you?", 0.1)])[0]
              == "Hello there. How are you?")
        check("其中一段不是人聲：只丟那一段", f("Hello there. Satellite over.", [seg(" Hello there.", 0.02), seg(" Satellite over.", 0.93)])[0]
              == "Hello there.")
        check("全部不是人聲：整句不要", f("DNA profiling.", [seg(" DNA profiling.", 0.97)])[0] == "")
        check("服務沒有給每一段的資料：照舊（文字不動）", f("Hello.", None) == ("Hello.", -0.2) and f("Hello.", []) == ("Hello.", -0.2)
              and f("Hello.", ["x"]) == ("Hello.", -0.2))
        check("把握度是留下來的段落的平均", abs(f("a b", [seg(" a", 0.1, -0.2), seg(" b", 0.1, -0.6)])[1] + 0.4) < 1e-9)
        reply["v"] = {"text": "Thanks. DNA profiling.", "language": "english",
                      "segments": [seg(" Thanks.", 0.95), seg(" DNA profiling.", 0.91)]}
        check("整個請求：雲端說每一段都不是人聲 → 這次沒有字", asr._transcribe_cloud(audio, cfg, 1.5)[0] == "")
        reply["v"] = {"text": "We ship on Friday. Satellite over.", "language": "english",
                      "segments": [seg(" We ship on Friday.", 0.03), seg(" Satellite over.", 0.9)]}
        check("整個請求：只留是人聲的那一段", asr._transcribe_cloud(audio, cfg, 1.5)[0] == "We ship on Friday.")
        reply["v"] = "hello everyone this is a test"

        # --- 本機備援只在「智慧自動」而且沒有關掉時（設定組合）
        combos = []
        for prov in MODES:
            for on in (True, False):
                for asr_p in ("openai_compatible_stt", "local_whisper"):
                    a = va.WhisperASR(_cloud_cfg(stt, prov, stt_local_fallback=on, asr_provider=asr_p), on_status=lambda _m: None)
                    want = asr_p != "local_whisper" and prov == "auto_best" and on
                    combos.append((prov, on, asr_p, a._fallback_on(a._cfg) == want))
        check("本機備援：5 種翻譯模式 × 開關 × 2 種辨識，只有「雲端＋智慧自動＋開著」會接手（20 種組合）",
              len(combos) == 20 and all(c[3] for c in combos), [c for c in combos if not c[3]])

        def routed(prov, local_ready, is_final, mode="status:429", **kw):
            a = va.WhisperASR(_cloud_cfg(stt, prov, **kw), on_status=lambda _m: None)
            a._local_ready = lambda c: local_ready
            a.preload_fallback = lambda: False
            stt.mode = mode
            try:
                return a, a._route_cloud(audio, a._cfg, is_final, 1.5)
            except va.CloudSttError as exc:
                return a, exc
            finally:
                stt.mode = "ok"

        a, out = routed("auto_best", True, True)
        check("智慧自動、本機已載好、雲端被拒絕 → 這一次就由本機做", out is None and a.route_counts["local"] == 1, out)
        for prov in MODES[1:]:
            a, out = routed(prov, True, True)
            check(f"{prov}：雲端被拒絕也不改用本機辨識（U33），定稿回報失敗", isinstance(out, va.CloudSttError) and a.route_counts["local"] == 0, out)
        a, out = routed("lm_studio", True, False)
        check("單一模式的暫時結果被拒絕：這次沒有字，不丟例外", isinstance(out, va.CloudSttError) or out == ("", "en"), out)
        a, out = routed("auto_best", True, True, stt_local_fallback=False)
        check("智慧自動但使用者關掉備援（U1）：不改用本機", isinstance(out, va.CloudSttError) and a.route_counts["local"] == 0)

        # --- 備援絕不下載（U27）：這台沒有模型就不載；有的話只用本機的檔案
        real_on_disk, real_ensure = va.whisper_model_on_disk, va.WhisperASR._ensure_model
        calls = []
        try:
            va.whisper_model_on_disk = lambda name: False
            va.WhisperASR._ensure_model = lambda self, status_cb=None: calls.append("load") or (_ for _ in ()).throw(RuntimeError("x"))
            a = va.WhisperASR(_cloud_cfg(stt), on_status=lambda _m: None)
            seen = []
            a.on_route = lambda info: seen.append(info["fallback"])
            started = a.preload_fallback()
            a._fb_thread.join(timeout=5)
            check("這台沒有下載過語音模型：備援不載入、不下載，狀態是「沒有模型」", started and a.fallback_state == "missing" and not calls,
                  (started, a.fallback_state, calls))
            check("沒有模型不會一直重試（同一場只試一次）", a.preload_fallback() is False)
            a.new_session()
            check("重新按開始才再給一次機會", a.preload_fallback() is True)
            a._fb_thread.join(timeout=5)
        finally:
            va.whisper_model_on_disk, va.WhisperASR._ensure_model = real_on_disk, real_ensure
        import faster_whisper

        real_model = faster_whisper.WhisperModel
        kwargs_seen = []

        class Spy:
            def __init__(self, *a, **k):
                kwargs_seen.append(k)
                raise RuntimeError("local_files_only spy")

        try:
            faster_whisper.WhisperModel = Spy
            va.whisper_model_on_disk = lambda name: True
            a = va.WhisperASR(_cloud_cfg(stt), on_status=lambda _m: None)
            a.preload_fallback()
            a._fb_thread.join(timeout=10)
            check("備援載入模型時一律「只用這台已經有的檔案」（不會連出去下載）",
                  bool(kwargs_seen) and all(k.get("local_files_only") is True for k in kwargs_seen), kwargs_seen)
            va.whisper_model_on_disk = lambda name: False  # v3.67：模型已在電腦上就只用本機；這裡測的是「還沒有」時
            a2 = va.WhisperASR(_cloud_cfg(stt, asr_provider="local_whisper"), on_status=lambda _m: None)
            kwargs_seen.clear()
            try:
                a2._ensure_model()
            except Exception:  # noqa: BLE001
                pass
            check("使用者自己選本機 Whisper 時照舊可以下載（沒有被改到）",
                  bool(kwargs_seen) and all(k.get("local_files_only") is False for k in kwargs_seen), kwargs_seen)
        finally:
            faster_whisper.WhisperModel = real_model
            va.whisper_model_on_disk = real_on_disk
    finally:
        va.CLOUD_INTERIM_TIMEOUT_S, va.CLOUD_QUICK_INTERIM_TIMEOUT_S = saved
        stt.close()


# ====================================================================== C 管線：已經顯示的字幕卡一定有結局
SECRET_TEXT = "the quarterly forecast is confidential zebra"


def section_c_pipeline():
    print("[C] 管線：定稿那一次沒有結果時，已經顯示的字幕卡一定有結局")
    from PySide6.QtCore import QCoreApplication, Qt

    from app import pipeline as pl
    from app import vad_asr as va
    from app.config import AppConfig
    from app.vad_asr import SegmentedEvent

    QCoreApplication.instance() or QCoreApplication([])
    records = []

    class Grab(logging.Handler):
        def emit(self, record):
            try:
                records.append(record.getMessage())
            except Exception:  # noqa: BLE001
                records.append(str(record.msg))

    grab = Grab(level=logging.DEBUG)
    logging.getLogger().addHandler(grab)
    old_level = logging.getLogger().level
    logging.getLogger().setLevel(logging.DEBUG)

    def build(workers=True):
        cfg = AppConfig(translator_provider="free_builtin", progressive_commit=True, translate_interim=False, target_language="zh-TW",
                        source_language="en", asr_provider="openai_compatible_stt", stt_api_key="k-" + "t" * 8)
        cfg.glossary = {}
        pipe = pl.TranslationPipeline(cfg)
        pipe._translator._translate_engine = lambda text, detected_lang="auto", is_interim=False: "譯文：" + str(len(text))
        script = {"out": ("", "en")}

        def fake_transcribe(audio, is_final=False, language=None, voiced_s=-1.0, **k):
            out = script["out"]
            if isinstance(out, Exception):
                raise out
            return out

        pipe._asr.transcribe = fake_transcribe
        pipe._resolve_speaker = lambda ev, text, commit=True: ("spk_1", "A", "#fff")
        pipe._append_transcript_file = lambda item: None
        got, gone, errs, stall = [], [], [], []
        direct = Qt.ConnectionType.DirectConnection
        pipe.subtitle_ready.connect(lambda it: got.append(it), direct)
        pipe.subtitle_removed.connect(lambda u: gone.append(int(u)), direct)
        pipe.error_occurred.connect(lambda m: errs.append(str(m)), direct)
        real_on_result = pipe._stall.on_result
        pipe._stall.on_result = lambda: (stall.append(1), real_on_result())[1]
        pipe._stop_event.clear()
        threads = []
        if workers:
            threads = [threading.Thread(target=pipe._final_translator_worker, daemon=True),
                       threading.Thread(target=pipe._interim_translator_worker, daemon=True)]
            for t in threads:
                t.start()

        def say(out, final=False, utt=1, wait=0.0):
            script["out"] = out
            pipe._handle_event("peer", SegmentedEvent(utt, np.zeros(SR, np.float32), final, time.time() - 1.0, time.time(), voiced_s=0.8), False, False)
            if wait:
                time.sleep(wait)

        def close():
            pipe._stop_event.set()
            pipe._interim_event.set()
            for t in threads:
                t.join(timeout=2)
            pipe.shutdown()

        return pipe, say, got, gone, errs, stall, close

    try:
        # 1 暫時結果已經顯示，定稿那一次辨識失敗（雲端被拒絕）
        pipe, say, got, gone, errs, stall, close = build()
        say((SECRET_TEXT, "en"), utt=1)
        shown = [it for it in got if it.utterance_id == 1 and not it.is_final]
        n_stall = len(stall)
        say(va.CloudSttError("雲端 STT 錯誤 (429)：rate limit", "quota", 429, 3.0), final=True, utt=1, wait=0.6)
        fin = [it for it in got if it.utterance_id == 1 and it.is_final]
        check("定稿辨識失敗：已經顯示的字幕卡不會停在未完成", bool(shown) and len(fin) == 1 and fin[0].original == SECRET_TEXT
              and fin[0].translation.startswith("譯文"), (len(shown), [(i.original, i.translation) for i in fin]))
        check("用最後一次暫時結果收尾有記數", pipe.finals_recovered == 1 and pipe.finals_abandoned == 0)
        check("辨識失敗不會被當成「有聲音沒有結果」去重接音訊", len(stall) > n_stall)
        check("有回報一次錯誤，內容沒有字幕文字", len(errs) == 1 and SECRET_TEXT not in errs[0], errs)

        # 2 暫時結果已經顯示，定稿判定這段不是話（雜訊、音樂）→ 卡片收掉，不會留一張沒有人講的話
        say(("Satellite over.", "en"), utt=2)
        say(("", "en"), final=True, utt=2, wait=0.3)
        check("定稿判定不是話：已經顯示的未完成卡片從畫面收掉", gone == [2] and not [it for it in got if it.utterance_id == 2 and it.is_final], gone)
        n = len(got)
        say(("Satellite over again.", "en"), utt=2, wait=0.2)
        check("收掉之後晚到的暫時結果不會把它放回來", len(got) == n, [(i.utterance_id, i.original) for i in got[n:]])
        check("收掉有記數", pipe.finals_abandoned == 1)

        # 3 從來沒有顯示過、定稿又失敗：沒有卡片可以卡，也不會出例外
        n = len(got)
        say(va.CloudSttError("x", "quota", 429, 3.0), final=True, utt=3, wait=0.2)
        check("沒有顯示過的句子定稿失敗：畫面不變", len(got) == n and gone == [2])

        # 4 辨識失敗但沒有任何暫時結果、卡片卻已經顯示（預翻譯先到）→ 一樣收掉
        say(("Brief words here.", "en"), utt=4)
        with pipe._interim_lock:
            pipe._last_interim_text.pop(4, None)
        say(va.CloudSttError("x", "network"), final=True, utt=4, wait=0.3)
        check("辨識失敗、手上沒有任何文字：卡片收掉", 4 in gone)
        close()

        # 5 翻譯佇列塞滿：這句直接定稿並說明，不會丟掉變成永遠未完成
        pipe, say, got, gone, errs, stall, close = build(workers=False)
        while True:
            try:
                pipe._final_trans_queue.put_nowait(pl._TransJob(900, "", "en", "x", "s", "A", "#fff", 0.0, 0.0, "x", "final"))
            except queue.Full:
                break
        say(("Please finalize this sentence.", "en"), utt=5)
        t0 = time.monotonic()
        say(("Please finalize this sentence now.", "en"), final=True, utt=5)
        fin = [it for it in got if it.utterance_id == 5 and it.is_final]
        check("翻譯佇列塞滿：這句照樣定稿並寫明原因", len(fin) == 1 and fin[0].translation.startswith("（翻譯失敗") and time.monotonic() - t0 < 3.0,
              [(i.is_final, i.translation) for i in got if i.utterance_id == 5])
        close()

        # 6 換翻譯模式的那一刻剛好在翻的句子：用新的設定再翻一次（不顯示翻譯失敗）
        pipe, say, got, gone, errs, stall, close = build()
        state = {"n": 0}

        def engine(text, detected_lang="auto", is_interim=False):
            state["n"] += 1
            if state["n"] == 1:
                pipe._applied_trans_key = ("changed",)  # 翻到一半使用者換了模式
                raise RuntimeError("old source went away")
            return "新來源的譯文"

        pipe._translator._translate_engine = engine
        say(("Switch while translating this one.", "en"), final=True, utt=6, wait=0.6)
        fin = [it for it in got if it.utterance_id == 6 and it.is_final]
        check("切換的那一刻正在翻的句子：用新的設定重翻一次，不顯示失敗", len(fin) == 1 and fin[0].translation == "新來源的譯文"
              and pipe.finals_retried == 1, [(i.translation) for i in fin])
        close()

        leaked = [m for m in records if SECRET_TEXT in m or "Satellite over" in m or "Please finalize" in m]
        check("log 裡沒有任何字幕內容（鐵則 U15）", not leaked, leaked[:2])
        check("log 有記下發生了什麼（辨識失敗、佇列塞滿）", any("queue full" in m.lower() for m in records), [m for m in records if "ueue" in m][:3])
    finally:
        logging.getLogger().removeHandler(grab)
        logging.getLogger().setLevel(old_level)


# ====================================================================== D 設定、狀態列、英文介面
def section_d_settings():
    print("[D] 設定組合、狀態列、英文介面")
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QApplication

    from app import config as cfg_mod
    from app import i18n
    from app import pipeline as pl
    from app import stt_gate as g
    from app import vad_asr as va

    app = QApplication.instance() or QApplication(sys.argv)
    saved_paths = (cfg_mod.USER_DATA_DIR, cfg_mod.CONFIG_PATH)
    tmp = tempfile.TemporaryDirectory()
    cfg_mod.USER_DATA_DIR, cfg_mod.CONFIG_PATH = Path(tmp.name), Path(tmp.name) / "config.json"
    try:
        base = cfg_mod.AppConfig()
        check("雲端辨識備援：預設開（智慧自動就要自動接手）", base.stt_local_fallback is True)
        check("分享視窗提早出字：預設關（品質第一，U34）", base.peer_win_live is False)
        check("設定版本 ≥ 15（v3.39 是 16）", cfg_mod.CONFIG_VERSION >= 15 and base.config_version == cfg_mod.CONFIG_VERSION)
        old = asdict(cfg_mod.AppConfig())
        old.update(config_version=14, peer_win_live=True, stt_local_fallback=True)
        for k in cfg_mod.SECRET_FIELDS:
            old.pop(k, None)
        cfg_mod.CONFIG_PATH.write_text(json.dumps(old, ensure_ascii=False), encoding="utf-8")
        up = cfg_mod.AppConfig.load()
        check("從 3.36 升級：提早出字關一次（3.36 預設開，分不出是不是自己開的）", up.peer_win_live is False and up.config_version == cfg_mod.CONFIG_VERSION)
        up.peer_win_live = True
        up.save()
        again = cfg_mod.AppConfig.load()
        check("升級之後自己打開：之後不會再被關掉（U1）", again.peer_win_live is True)
        again.stt_local_fallback = False
        again.save()
        check("備援關掉存得進去、讀得回來", cfg_mod.AppConfig.load().stt_local_fallback is False)

        from app.ui_overlay import SettingsDialog

        sd = SettingsDialog(cfg_mod.AppConfig())
        try:
            check("設定視窗有「雲端辨識備援」勾選，預設勾著", hasattr(sd, "chk_stt_fallback") and sd.chk_stt_fallback.isChecked())
            check("設定視窗的「提早出字」預設沒有勾", not sd.chk_peer_live.isChecked())
            before = asdict(sd.build_updated_config())
            sd.chk_stt_fallback.setChecked(False)
            out = sd.build_updated_config()
            changed = {k for k, v in asdict(out).items() if before.get(k) != v}
            check("取消勾選按確定：只改這一項", changed == {"stt_local_fallback"} and out.stt_local_fallback is False, changed)
            texts = [sd.chk_stt_fallback.text(), sd.chk_stt_fallback.toolTip(), "雲端辨識備援："]
            for text in texts:
                for line in [ln.strip() for ln in text.split("\n") if ln.strip()]:
                    en = i18n.t_en(line)
                    check(f"英文介面：{line[:18]}…", not cjk(en), en)
        finally:
            sd.deleteLater()
            app.processEvents()

        # 狀態列那一行（ASR: …）照實寫現在是誰在辨識
        class Stt:
            base_url = "http://127.0.0.1:9/v1"

        asr = va.WhisperASR(_cloud_cfg(Stt()), on_status=lambda _m: None)
        labels = {"正常": asr.backend_label}
        asr._local_ready = lambda c: True
        asr._gate.note_sent()
        asr._gate.on_fail(g.KIND_QUOTA, 30.0)
        labels["被擋＋本機接手"] = asr.backend_label
        asr._local_ready = lambda c: False
        labels["被擋＋沒有本機"] = asr.backend_label
        asr._gate._cool_until = 0.0
        labels["有上限＋沒有本機"] = asr.backend_label
        asr._local_ready = lambda c: True
        labels["有上限＋本機"] = asr.backend_label
        check("引擎那一行照實寫：正常／被擋由本機接手／被擋／次數有限",
              labels["正常"] == "雲端 STT API" and "先用本機辨識" in labels["被擋＋本機接手"] and "額度用完" in labels["被擋＋沒有本機"]
              and "本機" not in labels["被擋＋沒有本機"] and "次數有限" in labels["有上限＋沒有本機"] and "＋本機辨識" in labels["有上限＋本機"], labels)
        for name, text in labels.items():
            check(f"英文介面：引擎標示（{name}）", not cjk(i18n.t_en(text)), i18n.t_en(text))

        # 狀態列訊息：每一種原因 × 備援狀態
        pipe = pl.TranslationPipeline(_cloud_cfg(Stt()))
        msgs = []
        pipe.status_changed.connect(lambda m: msgs.append(str(m)), Qt.ConnectionType.DirectConnection)
        pipe._running = True
        try:
            for kind in (g.KIND_QUOTA, g.KIND_AUTH, g.KIND_REQUEST, g.KIND_SERVER, g.KIND_NETWORK):
                for fb in ("ready", "loading", "missing", "failed", "off"):
                    pipe._on_asr_route({"kind": kind, "limited": False, "fallback": fb, "prev": None})
            pipe._cfg.translator_provider = "lm_studio"
            pipe._on_asr_route({"kind": g.KIND_QUOTA, "limited": True, "fallback": "off", "prev": None})
            only_auto = msgs[-1]
            pipe._cfg.translator_provider = "auto_best"
            pipe._on_asr_route({"kind": "", "limited": True, "fallback": "ready", "prev": ("quota", False, "ready")})
            pipe._on_asr_route({"kind": "", "limited": True, "fallback": "off", "prev": ("quota", False, "off")})
            pipe._on_asr_route({"kind": "", "limited": False, "fallback": "ready", "prev": ("network", False, "ready")})
        finally:
            pipe._running = False
            pipe.shutdown()
        check("每一種原因 × 備援狀態都有說明（25 種＋上限＋恢復）", len(msgs) == 29, len(msgs))
        check("單一模式被擋時說清楚：智慧自動才會自動改用本機", "智慧自動" in only_auto, only_auto)
        check("恢復時說一聲", msgs[-1] == "✅ 雲端語音辨識恢復了", msgs[-1])
        bad = [(m, i18n.t_en(m)) for m in msgs if cjk(i18n.t_en(m))]
        check("英文介面：這些狀態訊息全部有英文", not bad, bad[:2])
        for text in ("（翻譯失敗：翻譯忙不過來，這句先略過）", "雲端 STT 逾時（4 秒沒有回應）", "雲端 STT 連不上（ConnectError）",
                     "雲端語音辨識暫時不能用（額度用完），本機辨識也還不能接手",
                     "LM Studio 連不上或不能用。這個模式不會自動改用別的翻譯；要自動切換請改選「智慧自動」",
                     "Ollama 沒有在時間內回應。這個模式不會自動改用別的翻譯；要自動切換請改選「智慧自動」"):
            check(f"英文介面：{text[:20]}…", not cjk(i18n.t_en(text)), i18n.t_en(text))

        # 換成用不到 AI 離線翻譯的模式：不馬上關（使用者切回來不用重新等它啟動）
        pipe = pl.TranslationPipeline(_cloud_cfg(Stt(), "lm_studio"))
        released = []
        pipe._offline_nmt.hymt_release = lambda: released.append(1)
        try:
            pipe._hymt_release_gen = 3
            pipe._hymt_release_due(2)
            check("延後關閉：中途又換過模式 → 舊的那一次不關", not released)
            pipe._cfg.translator_provider = "auto_best"
            pipe._hymt_release_due(3)
            check("延後關閉：已經換回需要它的模式 → 不關", not released)
            pipe._cfg.translator_provider = "lm_studio"
            pipe._hymt_release_due(3)
            check("延後關閉：一直沒有換回來 → 時間到才關（釋放顯存）", released == [1] and pl.HYMT_RELEASE_GRACE_S >= 60)
        finally:
            pipe.shutdown()
    finally:
        cfg_mod.USER_DATA_DIR, cfg_mod.CONFIG_PATH = saved_paths
        tmp.cleanup()


# ====================================================================== E 提早出字開或關：主字幕完全一樣
def _live_sequence(SubtitleItem):
    """一句話從開始講到定稿的字幕更新（有逐段定稿的白字、橘字、詞時間），再加一句被收掉的。"""
    words = "We need to review the schedule and then decide who owns the next step before the end of this month".split()
    zh = ["我們需要檢視時程，", "然後決定下一步由誰負責，", "在這個月底以前。"]
    seq = []
    for utt in (1, 2):
        for k in range(3, len(words) + 1, 3):
            orig = " ".join(words[:k])
            pieces = "".join(zh[: (k * len(zh)) // (len(words) + 1)])
            seq.append(SubtitleItem(utt, "", "en", orig, pieces, False, speaker_id="spk_1", speaker_name="語者 1", speaker_color="#fff",
                                    pending="（預翻）"))
        seq.append(SubtitleItem(utt, "", "en", " ".join(words), "".join(zh), True, speaker_id="spk_1", speaker_name="語者 1",
                                speaker_color="#fff"))
    seq.append(SubtitleItem(3, "", "en", "Satellite over.", "", False, speaker_id="spk_1", speaker_name="語者 1", speaker_color="#fff",
                            pending="衛星結束。"))
    return seq


def section_e_option_ab():
    print("[E] 提早出字開或關：主字幕完全一樣")
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QApplication

    import test_334 as t4
    from app.pipeline import SubtitleItem

    QApplication.instance() or QApplication(sys.argv)
    srcs = {name: (ROOT / "app" / name).read_text(encoding="utf-8") for name in
            ("pipeline.py", "vad_asr.py", "translator.py", "stt_gate.py", "progressive.py", "display_pacing.py")
            if (ROOT / "app" / name).exists()}
    check("辨識、翻譯、逐段定稿、導讀規劃的程式完全不讀這個選項", len(srcs) >= 4 and not [n for n, s in srcs.items() if "peer_win_live" in s],
          [n for n, s in srcs.items() if "peer_win_live" in s])
    qml = (ROOT / "app" / "qml" / "SubtitleOverlay.qml").read_text(encoding="utf-8")
    check("主字幕的畫面（QML）也不讀這個選項", "peer_win_live" not in qml and "peerWinLive" not in qml)

    def run(live_on, with_window):
        b, _clips = t4.make_bridge(peer_win_live=live_on, source_reading_guide=True)
        try:
            if with_window:
                b.togglePeerWindow()
            m = b.subtitle_model
            for it in _live_sequence(SubtitleItem):
                b.on_subtitle_update(it)
            b.on_subtitle_removed(3)
            rows = []
            roles = m.roleNames()
            skip = {bytes(v).decode() for v in roles.values()} & {"guideMarks", "freshFrom"}
            for r in range(m.rowCount()):
                idx = m.index(r, 0)
                rows.append({bytes(name).decode(): m.data(idx, role) for role, name in roles.items()
                             if bytes(name).decode() not in skip})
            shown = b._peer_win.shown_texts() if b._peer_win is not None else None
            return rows, shown
        finally:
            if b._peer_win is not None:
                b._peer_win.close()
            t4.drop_bridge(b)

    rows_off, _ = run(False, False)
    rows_on, _ = run(True, False)
    rows_on_win, shown_on = run(True, True)
    rows_off_win, shown_off = run(False, True)
    check("提早出字開或關：主字幕的內容完全一樣", bool(rows_off) and rows_off == rows_on == rows_on_win == rows_off_win,
          [(a, b) for a, b in zip(rows_off, rows_on_win) if a != b][:1])
    check("主字幕：兩句定稿、被收掉的那一句不在", len(rows_off) == 2 and all("Satellite" not in str(r) for r in rows_off), len(rows_off))
    check("分享視窗：被收掉的句子不會留在上面（開或關都一樣）", shown_on is not None and all("衛星" not in t for t in shown_on + shown_off),
          (shown_on, shown_off))
    assert Qt  # noqa: S101


# ====================================================================== F 真視窗：導讀
GUIDE_MIN_STEPS = 8  # 導讀從頭到尾至少經過這麼多個不同的位置（「可以跑快、可以跑慢，但不能完全沒有跑」）


def section_f_guide_window():
    print("[F] 真視窗：分享視窗開著、提早出字開或關，導讀照樣走")
    import gc

    from PySide6.QtCore import QMetaObject
    from PySide6.QtQuick import QQuickWindow, QSGRendererInterface
    from PySide6.QtWidgets import QApplication

    from app import config as cfg_mod
    from app import hotkeys as hk
    from app.pipeline import SubtitleItem
    from app.ui_overlay import create_overlay_engine

    app = QApplication.instance() or QApplication(sys.argv)
    try:
        QQuickWindow.setGraphicsApi(QSGRendererInterface.GraphicsApi.Direct3D11)  # 跟程式一樣
    except Exception:  # noqa: BLE001 — 已經有視窗建立過就不能再設，照現有的
        pass
    saved_paths = (cfg_mod.USER_DATA_DIR, cfg_mod.CONFIG_PATH)
    tmp = tempfile.TemporaryDirectory()
    cfg_mod.USER_DATA_DIR, cfg_mod.CONFIG_PATH = Path(tmp.name), Path(tmp.name) / "config.json"
    tag = re.compile(r"<[^>]+>")
    words = "We need to review the schedule and then decide who owns the next step before the end of this month".split()
    full = " ".join(words)
    zh = ["我們需要檢視時程，", "然後決定下一步由誰負責，", "在這個月底以前。"]

    def pump(sec):
        end = time.time() + sec
        while time.time() < end:
            app.processEvents()
            time.sleep(0.005)

    def run(peer_open, live_on, with_words):
        cfg = cfg_mod.AppConfig()
        cfg.wizard_done, cfg.subtitle_mode = True, False
        cfg.hotkeys = {a: "" for a in hk.DEFAULT_HOTKEYS}
        cfg.source_reading_guide, cfg.show_original, cfg.peer_win_live = True, True, live_on
        engine, bridge = create_overlay_engine(app, cfg)
        win = engine.rootObjects()[0]
        try:
            bridge.set_ready_state(True)
            win.show()
            pump(0.4)
            if peer_open:
                bridge.togglePeerWindow()
                pump(0.2)

            def cards():
                out, lv = [], None
                stack = [win.contentItem()]
                while stack:
                    n = stack.pop()
                    if lv is None and "ListView" in n.metaObject().className():
                        lv = n
                    if n.objectName() == "cardOriginal":
                        out.append(n)
                    stack.extend(n.childItems())
                if lv is not None:
                    QMetaObject.invokeMethod(lv, "forceLayout")  # 螢幕鎖定時也排版
                return out

            t0 = time.time()
            step, per = 0.4, 3
            n_steps = len(words) // per + (1 if len(words) % per else 0)
            final_at = t0 + step * (n_steps + 1)
            end = final_at + 1.6
            k, nxt, done, seen, guide_on = 0, t0, False, [], []
            while time.time() < end:
                now = time.time()
                if not done and now >= nxt:
                    k = min(len(words), k + per)
                    marks, pos = [], 0
                    if with_words:
                        for i, w in enumerate(words[:k]):
                            pos += len(w) + (1 if i else 0)
                            marks.append((pos, t0 + 0.3 + (i + 1) * step / per))
                    fin = now >= final_at
                    bridge.on_subtitle_update(SubtitleItem(
                        1, "", "en", " ".join(words[:k]), "".join(zh) if fin else "".join(zh[: (k * len(zh)) // (len(words) + 1)]), fin,
                        speaker_id="spk_1", speaker_name="語者 1", speaker_color="#fff", pending="" if fin else "（預翻）",
                        word_marks=() if fin else tuple(marks)))
                    done, nxt = fin, nxt + step
                for c in cards():
                    if tag.sub("", str(c.property("text") or "")).startswith(words[0]):
                        seen.append(float(c.property("guideShown") or 0.0))
                        guide_on.append(bool(c.property("guide")))
                app.processEvents()
                time.sleep(0.008)
            shown = bridge._peer_win.shown_texts() if bridge._peer_win is not None else None
            return seen, guide_on, shown
        finally:
            bridge.cleanup()
            if bridge._peer_win is not None:
                bridge._peer_win.close()
            win.hide()
            pump(0.15)
            engine = None  # noqa: F841
            bridge.deleteLater()
            app.processEvents()
            gc.collect()

    try:
        res = {}
        for with_words in (True, False):
            for peer_open in (False, True):
                for live_on in (False, True):
                    seen, guide_on, shown = run(peer_open, live_on, with_words)
                    adv = sum(1 for a, b in zip(seen, seen[1:]) if b > a + 1e-6)
                    res[(with_words, peer_open, live_on)] = {
                        "distinct": len(set(round(v, 2) for v in seen)), "max": round(max(seen), 1) if seen else -1.0,
                        "adv": round(adv / max(1, len(seen) - 1), 2), "on": any(guide_on), "n": len(seen), "peer": shown,
                        "jump": round(max((b - a for a, b in zip(seen, seen[1:])), default=0.0), 1),
                        "back": round(min((b - a for a, b in zip(seen, seen[1:])), default=0.0), 2)}
        # 判斷用「有沒有一路走到句尾、是不是一段一段走（不是一次跳到底）、有沒有往回」。
        # 不用「量到幾格動畫」當門檻：螢幕鎖著或關著的時候，每秒畫幾格差很多（同一份程式 10:48 量到 180 個位置、11:12 只有 14–74 個）。
        ok_all = all(r["distinct"] >= GUIDE_MIN_STEPS and r["max"] >= len(full) - 0.01 and r["on"] for r in res.values())
        check("分享視窗開著、提早出字開或關：導讀都一路走到句尾", len(res) == 8 and ok_all,
              {str(k): (v["distinct"], v["max"], v["on"]) for k, v in res.items()})
        check("導讀是一段一段往前走的：沒有一次跳過大半句，也沒有往回走", all(r["jump"] <= len(full) * 0.6 and r["back"] >= -1.0 for r in res.values()),
              {str(k): (v["jump"], v["back"]) for k, v in res.items()})
        for with_words in (True, False):
            a = res[(with_words, True, False)]
            b = res[(with_words, True, True)]
            check(f"提早出字開著跟關著一樣：走到句尾、一段一段走（{'有' if with_words else '沒有'}詞時間：關 {a['distinct']} 個位置／開 {b['distinct']} 個）",
                  b["max"] >= len(full) - 0.01 and b["distinct"] >= GUIDE_MIN_STEPS and b["jump"] <= len(full) * 0.6, (a["distinct"], b["distinct"], b["jump"]))
        print("  INFO  導讀量測（有詞時間, 分享視窗開著, 提早出字）→ 不同位置數／走到哪／在走的比例／取樣次數／最大一步／最大往回：",
              {str(k): (v["distinct"], v["max"], v["adv"], v["n"], v["jump"], v["back"]) for k, v in res.items()})
    finally:
        cfg_mod.USER_DATA_DIR, cfg_mod.CONFIG_PATH = saved_paths
        tmp.cleanup()


# ====================================================================== G 子行程：真實管線照實際速度跑
def _base_cfg(provider="auto_best", stt=None, **kw):
    from app.config import AppConfig

    cfg = AppConfig()
    cfg.whisper_model, cfg.whisper_device, cfg.whisper_compute_type = "base", "cpu", "int8"
    cfg.source_language, cfg.target_language = "en", "zh-TW"
    cfg.translator_provider = provider
    cfg.translate_interim = False
    cfg.enable_speaker_diarization = False
    cfg.speaker_change_split = False
    cfg.capture_chat_speaker_names = False
    cfg.enable_ocr_speaker_lookup = False
    cfg.interim_interval_s, cfg.vad_silence_ms = 0.5, 750
    if stt is not None:
        cfg.asr_provider = "openai_compatible_stt"
        cfg.stt_base_url, cfg.stt_api_key, cfg.stt_model = stt.base_url, "k-" + "t" * 8, "whisper-large-v3-turbo"
    else:
        cfg.asr_provider = "local_whisper"
    for k, v in kw.items():
        setattr(cfg, k, v)
    return cfg


def _stub_translate(pipe):
    pipe._translator._translate_engine = lambda text, detected_lang="auto", is_interim=False: "譯〔" + str(len(text)) + "〕"


def _act(desc, fn):
    def run(pipe, r):
        r.signals.append((round(time.perf_counter() - r.t0, 3), "ACTION", desc))
        fn()

    return run


def _result(rig, r, **extra):
    s = rig.summarize(r)
    end_t = next((x[0] for x in r.signals if x[1] == "END"), 1e9)
    fins = rig.finals_of(r)
    asr = r.pipe._asr
    removed = {u for _t, u in r.removed}
    cards = {}
    for t, it in r.emits:
        c = cards.setdefault(it.utterance_id, {"first": t, "final": False, "text": ""})
        c["final"] = c["final"] or bool(it.is_final)
        c["text"] = it.original or c["text"]
    out = {
        "audio_s": round(r.audio_s, 1), "utts": s["utts"], "finals": s["finals"], "stuck": s["stuck"], "removed": s["removed"],
        "empty_tr": s["empty_tr"], "failed_tr": s["failed_tr"],
        "stopped": [[x[0], x[1]] for x in s["stopped"] if x[0] < end_t],
        "prepare": [[x[0], str(x[2])[:40]] for x in r.signals if x[1] == "prepare" and 0 <= x[0] < end_t],
        "busy": [x[0] for x in r.signals if x[1] == "busy_changed" and x[2] is True and 0 <= x[0] < end_t],
        "errors": [str(e[2])[:140] for e in s["errors"]],
        "fin": [[t, te, tr[:70], o] for t, te, tr, o in fins],
        "waits": [round(t - te, 2) for t, te, _tr, _o in fins if te > 0],
        "status": [[x[0], str(x[2])[:110]] for x in r.signals if x[1] == "status_changed" and x[0] >= 0],
        "labels": [[x[0], str(x[2]).split("|")[1].strip()] for x in r.signals if x[1] == "backend_changed" and "|" in str(x[2])],
        "route": dict(getattr(asr, "route_counts", {})), "info": asr.route_info() if hasattr(asr, "route_info") else {},
        "recovered": getattr(r.pipe, "finals_recovered", 0), "abandoned": getattr(r.pipe, "finals_abandoned", 0),
        "retried": getattr(r.pipe, "finals_retried", 0),
        "actions": [[x[0], str(x[2])] for x in r.signals if x[1] in ("ACTION", "MODE")],
        "cards": [[round(c["first"], 1), c["final"], u in removed, c["text"][:60]] for u, c in sorted(cards.items())],
    }
    out.update(extra)
    return out


def _stt_stats(stt):
    return {"calls": stt.count(), "ok": stt.count(200), "n429": stt.count(429), "max_per_min": stt.max_per_minute()}


def _use_fake_url(cfg):
    """單一模式一開始就指到假的服務（預設網址是這台真的 LM Studio／Ollama，測試不能碰）。"""
    from app.translator import PROVIDER_PRESETS

    preset = PROVIDER_PRESETS.get(cfg.translator_provider) or PROVIDER_PRESETS["lm_studio"]
    cfg.translator_base_url = preset.get("base_url") or PROVIDER_PRESETS["lm_studio"]["base_url"]
    return cfg


def _cloud_case(rig, tmp, audio, ends, provider, rpm=None, start_mode="ok", actions=(), prepare=None, real_translate=False, raw=False,
                tail_s=8.0, more=None, **cfg_kw):
    """雲端辨識的情境。prepare(va)：開始之前要動的手腳（例：假裝這台沒有本機語音模型）。more：要一起放進結果的資料。"""
    from app import vad_asr as va

    # 假的雲端服務用最小的模型辨識（同時跑好幾個情境，回得太慢會被當成雲端逾時）；像影片的素材要真的會出幻覺的原始 Whisper
    helper = rig.raw_recognizer("base") if raw else rig.helper_recognizer("tiny" if getattr(va, "whisper_model_on_disk", lambda _m: False)("tiny") else "base")
    stt = rig.FakeStt(helper, rpm=rpm, bucket=True)
    stt.mode = start_mode
    st = rig.Stack(tmp, hymt=False)
    extra = dict(more or {})
    if prepare is not None:
        extra.update(prepare(va) or {})
    cfg = _use_fake_url(_base_cfg(provider, stt, **cfg_kw))

    def setup(pipe):
        st.attach(pipe)
        if not real_translate:
            _stub_translate(pipe)

    acts = [(t, _act(f"stt:{m}", lambda m=m: setattr(stt, "mode", m))) for t, m in actions]
    r = rig.run_stream(cfg, audio, actions=acts, setup=setup, sentence_ends=ends, tail_s=tail_s)
    out = _result(rig, r, stt=_stt_stats(stt), **{k: (v() if callable(v) else v) for k, v in extra.items()})
    st.close()
    return out


def case_rpm_auto(rig, d, tmp):
    return _cloud_case(rig, tmp, d["audio"], d["ends"], "auto_best", rpm=20)


def case_rpm_modes(rig, d, tmp):
    """雲端辨識每分鐘 20 次 × 五種翻譯模式（中途手動換過每一種）：每一句都要定稿。"""
    audio = np.concatenate([d["audio"], d["audio"]])
    ends = list(d["ends"]) + [e + len(d["audio"]) / SR for e in d["ends"]]
    from app import vad_asr as va

    helper = rig.helper_recognizer("tiny" if getattr(va, "whisper_model_on_disk", lambda _m: False)("tiny") else "base")
    stt = rig.FakeStt(helper, rpm=20, bucket=True)
    st = rig.Stack(tmp, hymt=True)
    cfg = _use_fake_url(_base_cfg("offline_nmt", stt))  # 手動選離線翻譯時，橘字也要定稿
    order = ["lm_studio", "free_builtin", "ollama", "auto_best"]
    step = (len(audio) / SR - 6) / 5
    acts = [(step * (i + 1), rig.switch_mode(m)) for i, m in enumerate(order)]
    r = rig.run_stream(cfg, audio, actions=acts, setup=st.attach, sentence_ends=ends, tail_s=9)
    out = _result(rig, r, stt=_stt_stats(stt))
    st.close()
    return out


def case_dead_auto(rig, d, tmp):
    return _cloud_case(rig, tmp, d["audio7"], d["ends7"], "auto_best", start_mode="status:429")


def case_hang_auto(rig, d, tmp):
    return _cloud_case(rig, tmp, d["audio7"], d["ends7"], "auto_best", start_mode="hang")


def case_flap_auto(rig, d, tmp):
    return _cloud_case(rig, tmp, d["audio"], d["ends"], "auto_best", actions=[(9.0, "close"), (16.0, "ok")], tail_s=12)


def case_auth_auto(rig, d, tmp):
    return _cloud_case(rig, tmp, d["audio7"], d["ends7"], "auto_best", start_mode="status:401")


def case_nomodel_auto(rig, d, tmp):
    def prepare(va):
        loads = []
        real = va.WhisperASR._ensure_model
        va.whisper_model_on_disk = lambda name: False
        va.WhisperASR._ensure_model = lambda self, status_cb=None: (
            loads.append(1) if self._cfg.asr_provider != "local_whisper" else None, real(self, status_cb))[1]  # 只算受測的那一個
        return {"model_loads": lambda: len(loads)}

    return _cloud_case(rig, tmp, d["audio"], d["ends"], "auto_best", actions=[(12.0, "status:429")], prepare=prepare)


def case_off_auto(rig, d, tmp):
    return _cloud_case(rig, tmp, d["audio"], d["ends"], "auto_best", actions=[(12.0, "status:429")], stt_local_fallback=False)


def case_dead_single(rig, d, tmp):
    return _cloud_case(rig, tmp, d["audio"], d["ends"], "offline_nmt", actions=[(12.0, "status:429")])


def _trans_case(rig, tmp, audio, ends, provider, hymt, plan, argos_dir=None, tail_s=9.0, **cfg_kw):
    """本機辨識＋整組假的翻譯來源。plan(st) → [(秒, 說明, 動作)]。"""
    st = rig.Stack(tmp, hymt=hymt, argos_dir=argos_dir)
    cfg = _use_fake_url(_base_cfg(provider, None, **cfg_kw))
    acts = [(t, _act(desc, fn)) for t, desc, fn in plan(st)]
    r = rig.run_stream(cfg, audio, actions=acts, setup=st.attach, sentence_ends=ends, tail_s=tail_s)
    tr = r.pipe._translator
    out = _result(rig, r, online_calls=len(st.online.calls), online_skipped=getattr(tr, "online_skipped", 0),
                  lms_calls=len(st.lms.calls), oll_calls=len(st.oll.calls),
                  lms_hang_calls=sum(1 for c in st.lms.calls if c[1] == "hang"))
    return out


def _real_pack(d, tmp):
    """這台有沒有真的英→繁中離線語言包（開發用的資料夾或安裝版的資料夾）。有就複製一份到暫存資料夾用，不動原本的。"""
    import shutil

    for base in (Path(d["real_packs"]), Path(os.environ.get("LOCALAPPDATA", "")) / "TeamsLiveTranslator" / "offline_models"):
        if (base / "en_zt").is_dir():
            dst = Path(tmp) / "real_packs"
            shutil.copytree(base / "en_zt", dst / "en_zt")
            return dst
    return None


def case_t_hymt_kill(rig, d, tmp):
    os.environ["FAKE_LLAMA_START_DELAY"] = "2.5"  # 真的 AI 離線翻譯在這台啟動要 1.7～2.9 秒
    return _trans_case(rig, tmp, d["audio"], d["ends"], "auto_best", True, lambda st: [(14.0, "kill_hymt", st.kill_hymt)])


def case_t_llm_hang(rig, d, tmp):
    return _trans_case(rig, tmp, d["audio"], d["ends"], "auto_best", False,
                       lambda st: [(12.0, "lms:hang", lambda: setattr(st.lms, "mode", "hang"))], llm_timeout_s=3.0)


def case_t_llm_down(rig, d, tmp):
    return _trans_case(rig, tmp, d["audio"], d["ends"], "auto_best", False, lambda st: [(12.0, "lms:down", st.lms.down)])


def _online_plan(mode_at, back_at=None):
    def plan(st):
        st.lms.down()
        st.oll.down()
        acts = [(mode_at[0], f"online:{mode_at[1]}", lambda: setattr(st.online, "mode", mode_at[1]))]
        if back_at is not None:
            acts.append((back_at, "online:ok", lambda: setattr(st.online, "mode", "ok")))
        return acts

    return plan


def case_t_online_down(rig, d, tmp):
    packs = _real_pack(d, tmp)
    if packs is None:
        return {"skip": "這台沒有英→繁中的離線語言包"}
    return _trans_case(rig, tmp, d["audio"], d["ends"], "auto_best", False, _online_plan((DROP_AT_S, "fail"), 30.0), argos_dir=packs)


def case_t_online_hang(rig, d, tmp):
    packs = _real_pack(d, tmp)
    if packs is None:
        return {"skip": "這台沒有英→繁中的離線語言包"}
    return _trans_case(rig, tmp, d["audio"], d["ends"], "auto_best", False, _online_plan((12.0, "hang")), argos_dir=packs)


def case_u33_lms(rig, d, tmp):
    return _trans_case(rig, tmp, d["audio"], d["ends"], "lm_studio", True, lambda st: [(12.0, "lms:down", st.lms.down)])


def case_u33_online(rig, d, tmp):
    return _trans_case(rig, tmp, d["audio"], d["ends"], "free_builtin", True,
                       lambda st: [(12.0, "online:fail", lambda: setattr(st.online, "mode", "fail"))], argos_dir=_real_pack(d, tmp))


def case_matrix(rig, d, tmp):
    """手動切換五種翻譯模式：20 種「從 A 切到 B」各一次（跟工具列選單同一條路）。"""
    os.environ["FAKE_LLAMA_START_DELAY"] = "2.5"
    audio = np.concatenate([d["audio"], d["audio"]])
    ends = list(d["ends"]) + [e + len(d["audio"]) / SR for e in d["ends"]]
    edges = {m: [n for n in MODES if n != m] for m in MODES}
    path, stack_ = [], ["auto_best"]
    while stack_:
        v = stack_[-1]
        if edges[v]:
            stack_.append(edges[v].pop())
        else:
            path.append(stack_.pop())
    path.reverse()
    step = (len(audio) / SR - 6) / (len(path) - 1)
    acts = [(2.0 + step * (i - 1) + (0.0 if i % 2 else 1.1), rig.switch_mode(m)) for i, m in enumerate(path) if i]
    st = rig.Stack(tmp)
    cfg = _base_cfg(path[0])
    r = rig.run_stream(cfg, audio, actions=acts, setup=st.attach, sentence_ends=ends, tail_s=10)
    out = _result(rig, r, path=path)
    st.close()
    return out


def _video(d):
    if "video" not in d:
        return None
    return d["video"], [tuple(x) for x in d["video_music"]]


def case_v_local(rig, d, tmp):
    v = _video(d)
    if v is None:
        return {"skip": "這台沒有像影片的素材"}
    st = rig.Stack(tmp, hymt=False)
    cfg = _use_fake_url(_base_cfg("offline_nmt"))

    def setup(pipe):
        st.attach(pipe)
        _stub_translate(pipe)

    r = rig.run_stream(cfg, v[0], setup=setup, tail_s=8)
    return _result(rig, r, music=v[1])


def case_v_cloud_auto(rig, d, tmp):
    v = _video(d)
    if v is None:
        return {"skip": "這台沒有像影片的素材"}
    return _cloud_case(rig, tmp, v[0], None, "auto_best", rpm=20, raw=True, more={"music": v[1]})


def case_v_cloud_single(rig, d, tmp):
    v = _video(d)
    if v is None:
        return {"skip": "這台沒有像影片的素材"}
    return _cloud_case(rig, tmp, v[0], None, "lm_studio", rpm=20, raw=True, real_translate=True, more={"music": v[1]})


def case_v_cloud_free(rig, d, tmp):
    """雲端辨識沒有次數限制（付費方案）：每一次暫時結果都走雲端，音樂段的幻覺全靠過濾。"""
    v = _video(d)
    if v is None:
        return {"skip": "這台沒有像影片的素材"}
    return _cloud_case(rig, tmp, v[0], None, "offline_nmt", rpm=None, raw=True, more={"music": v[1]})


CASES = {name[5:]: fn for name, fn in list(globals().items()) if name.startswith("case_") and callable(fn)}


def child(name: str, data_path: str) -> None:
    tmp = Path(tempfile.mkdtemp(prefix="tlt_3361_"))
    import app.config as cfg_mod

    real_packs = cfg_mod.OFFLINE_MODELS_DIR
    cfg_mod.USER_DATA_DIR, cfg_mod.CONFIG_PATH = tmp, tmp / "config.json"
    import app.offline_nmt as on_mod

    on_mod.OFFLINE_MODELS_DIR = tmp / "packs"  # 測試不碰真的離線模型資料夾（不會啟動真的 AI 離線翻譯）
    import seamless_rig as rig

    data = dict(np.load(data_path, allow_pickle=False))
    d = {k: v for k, v in data.items()}
    d["ends"] = [float(x) for x in d["ends"]]
    d["ends7"] = [float(x) for x in d["ends7"]]
    d["real_packs"] = str(real_packs)
    try:
        out = CASES[name](rig, d, tmp)
    except Exception as exc:  # noqa: BLE001
        import traceback

        out = {"crash": repr(exc), "trace": traceback.format_exc()[-1500:]}
    print("RESULT " + json.dumps(out, ensure_ascii=False, default=str))
    quick_exit.end_process(0)


def _run_children(names, data_path, workers):
    def one(name):
        t0 = time.monotonic()
        try:
            p = subprocess.run([sys.executable, str(Path(__file__).resolve()), "--case", name, "--data", data_path], cwd=str(ROOT),
                               capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=330)
        except subprocess.TimeoutExpired:
            return name, {"crash": "timeout"}, time.monotonic() - t0
        for line in reversed(p.stdout.splitlines()):
            if line.startswith("RESULT "):
                return name, json.loads(line[7:]), time.monotonic() - t0
        return name, {"crash": "no result", "trace": (p.stderr or p.stdout)[-1200:]}, time.monotonic() - t0

    with ThreadPoolExecutor(max_workers=workers) as ex:
        return {name: (res, took) for name, res, took in ex.map(one, names)}


ALONE = ("t_online_down",)
DROP_AT_S = 12.0  # t_online_down 斷網的時間
HARD_WAIT_S = 6.5  # 任何情況下，講完到定稿譯文都不能超過這麼久


def _seamless(name, r, max_wait, allow_failed=0, slow_ok=1):
    """「使用者不會覺得停下來」的共同條件：每一句都有結局、沒有停止／準備中、等的時間有上限。
    slow_ok：可以超過 max_wait 的句數（切換發生的那一句；同時跑好幾個情境時電腦也會偶爾慢一句），但都不能超過 HARD_WAIT_S。"""
    if not check(f"{name}：跑得完", "crash" not in r, r.get("trace") or r.get("crash")):
        return False
    ok = check(f"{name}：每一句都定稿，沒有一張卡停在未完成（{r['finals']}/{r['utts']} 句定稿、收掉 {r['removed']}）",
               not r["stuck"] and r["finals"] + r["removed"] >= r["utts"] and r["finals"] >= 1, (r["stuck"], r["finals"], r["utts"]))
    ok &= check(f"{name}：沒有出現停止、未就緒或準備中", not r["stopped"] and not r["prepare"], (r["stopped"], r["prepare"]))
    slow = [w for w in r["waits"] if w > max_wait]
    ok &= check(f"{name}：講完到定稿譯文最久 {max(r['waits']) if r['waits'] else 0} 秒（上限 {max_wait}，超過的 {len(slow)} 句）",
                len(slow) <= slow_ok and (not r["waits"] or max(r["waits"]) <= HARD_WAIT_S), sorted(r["waits"])[-4:])
    ok &= check(f"{name}：翻譯失敗 {r['failed_tr']} 句、空白 {r['empty_tr']} 句", r["failed_tr"] <= allow_failed and r["empty_tr"] == 0,
                [f for f in r["fin"] if f[2].startswith("（翻譯失敗")][:2])
    return ok


def section_g_streams():
    print("[G] 真實管線照實際速度跑（子行程平行）")
    import seamless_rig as rig

    tmp = Path(tempfile.mkdtemp(prefix="tlt_3361_data_"))
    audio, ends = rig.synth(SENT)
    cut = int((ends[6] + 1.2) * SR)
    data = {"audio": audio, "ends": np.array(ends), "audio7": audio[:cut], "ends7": np.array(ends[:7])}
    video = rig.video_like(ROOT)
    if video is not None:
        data["video"], data["video_music"] = video[0], np.array(video[1])
    data_path = str(tmp / "data.npz")
    np.savez(data_path, **data)
    names = list(CASES)
    only = os.environ.get("T3361_ONLY", "")
    if only:
        names = [n for n in names if n in only.split(",")]
    workers = max(2, min(5, (os.cpu_count() or 8) // 4))  # 太多個一起跑，電腦忙到辨識回得慢，量到的等待時間不準
    t0 = time.monotonic()
    # v4.0.3：斷網這一個自己跑。5 個同時跑時搶 CPU，等待時間量到 2.9–3.8 秒（單獨跑最久 1.96 秒），上限 3.5 秒會時過時不過
    alone = [n for n in names if n in ALONE]
    res = _run_children([n for n in names if n not in ALONE], data_path, workers)
    res.update(_run_children(alone, data_path, 1))
    print(f"  INFO  {len(names)} 個情境、同時 {workers} 個，共 {time.monotonic() - t0:.0f} 秒")
    art = ROOT / "tests" / "_artifacts"
    if art.is_dir():
        (art / "t3361_streams.json").write_text(json.dumps({k: v[0] for k, v in res.items()}, ensure_ascii=False, indent=1), encoding="utf-8")
    R = {k: v[0] for k, v in res.items()}

    def has(name):
        if name not in R:
            return False
        if R[name].get("skip"):
            print(f"  SKIP  {name}：{R[name]['skip']}")
            return False
        return True

    def after(r, t):
        return [f for f in r["fin"] if f[1] >= t]

    # ---- 雲端辨識
    if has("rpm_auto"):
        r = R["rpm_auto"]
        _seamless("智慧自動＋雲端每分鐘 20 次", r, 3.5)
        check("雲端辨識每分鐘 20 次上限：每一句都定稿", r["finals"] >= len(SENT) - 1 and not r["stuck"], (r["finals"], r["stuck"]))
        check("被擋過之後自己控制次數：整場被拒絕不超過 3 次（3.36：幾十次）", r["stt"]["n429"] <= 3, r["stt"])
        check("暫時結果改由本機做（即時預覽沒有停）", r["route"].get("local", 0) >= 10 and r["route"].get("cloud", 0) >= 10, r["route"])
        check("狀態列有說次數有限、引擎那一行跟著改", any("次數有限" in s[1] for s in r["status"]) and any("本機" in x[1] for x in r["labels"]),
              (r["status"][:3], r["labels"][-2:]))
    if has("rpm_modes"):
        r = R["rpm_modes"]
        _seamless("雲端每分鐘 20 次 × 五種翻譯模式", r, 4.0, slow_ok=2)
        marks = {"offline_nmt": rig.HYMT_MARK, "lm_studio": "【LMS】", "free_builtin": rig.ONLINE_MARK, "ollama": "【OLL】"}
        seen = {m for m, mark in marks.items() if any(mark in f[2] for f in r["fin"])}
        check("五種翻譯模式都有句子定稿（手動選離線翻譯也一樣）", seen == set(marks) and r["finals"] >= 18, (seen, r["finals"]))
        ts = [a[0] for a in r["actions"]]
        local_single = r["route"].get("local", 0)
        check("智慧自動以外的四種模式期間沒有改用本機辨識（最後切到智慧自動才有）",
              local_single == 0 or (len(ts) >= 4 and any("本機" in x[1] for x in r["labels"] if x[0] >= ts[3])), (r["route"], r["labels"][-3:]))
    if has("dead_auto"):
        r = R["dead_auto"]
        _seamless("智慧自動＋雲端一開始就拒絕", r, 3.5)
        check("雲端從頭到尾不能用：本機辨識接手，7 句都定稿", r["finals"] >= 6 and r["route"].get("local", 0) >= 10, (r["finals"], r["route"]))
        check("狀態列說明已經自動改用本機辨識", any("已自動改用本機辨識" in s[1] for s in r["status"]), r["status"][:4])
    if has("hang_auto"):
        r = R["hang_auto"]
        _seamless("智慧自動＋雲端收了不回", r, 3.5, slow_ok=2)
        check("雲端卡住：7 句都定稿，只有碰到逾時的那一句比較慢", r["finals"] >= 6, (r["finals"], r["waits"]))
    if has("flap_auto"):
        r = R["flap_auto"]
        _seamless("智慧自動＋雲端中途斷線又恢復", r, 4.0)
        check("中途斷線：10 句都定稿", r["finals"] >= len(SENT) - 1, r["finals"])
        check("斷線時說改用本機、恢復時說恢復了、最後回到雲端",
              any("已自動改用本機辨識" in s[1] for s in r["status"]) and any("恢復了" in s[1] for s in r["status"])
              and r["labels"] and r["labels"][-1][1].endswith("雲端 STT API"), (r["status"], r["labels"][-2:]))
    if has("auth_auto"):
        r = R["auth_auto"]
        _seamless("智慧自動＋金鑰被拒絕", r, 3.5)
        check("金鑰被拒絕：本機接手、狀態列寫明是金鑰", r["finals"] >= 6 and any("金鑰被拒絕" in s[1] for s in r["status"]), r["status"][:3])
        check("金鑰被拒絕不會一直重送（整場不超過 2 次）", r["stt"]["calls"] <= 2, r["stt"])
    if has("nomodel_auto"):
        r = R["nomodel_auto"]
        check("這台沒有本機語音模型：沒有一張卡停在未完成", "crash" not in r and not r["stuck"], (r.get("crash"), r.get("stuck")))
        check("沒有載入也沒有下載任何模型（U27）", r.get("model_loads") == 0 and r["route"].get("local", 0) == 0, (r.get("model_loads"), r["route"]))
        check("狀態列說明沒有模型可以接手、怎麼辦", any("還沒有下載過本機語音模型" in s[1] for s in r["status"]), r["status"])
        check("沒有出現停止或準備中", not r["stopped"] and not r["prepare"], (r["stopped"], r["prepare"]))
    if has("off_auto"):
        r = R["off_auto"]
        check("備援關掉（U1）：不改用本機辨識，也沒有卡片停在未完成", "crash" not in r and not r["stuck"] and r["route"].get("local", 0) == 0,
              (r.get("stuck"), r.get("route")))
    if has("dead_single"):
        r = R["dead_single"]
        check("離線翻譯＋雲端被拒絕：不改用本機辨識（U33），沒有卡片停在未完成",
              "crash" not in r and not r["stuck"] and r["route"].get("local", 0) == 0, (r.get("stuck"), r.get("route")))
        check("狀態列說明：智慧自動才會自動改用本機", any("智慧自動" in s[1] for s in r["status"]), r["status"])
        check("沒有出現停止或準備中，也沒有去重接音訊", not r["stopped"] and not r["prepare"] and not any("重新連接" in s[1] or "重接" in s[1] for s in r["status"]),
              (r["stopped"], r["status"]))

    # ---- 智慧自動裡的自動切換（翻譯）
    if has("t_hymt_kill"):
        r = R["t_hymt_kill"]
        _seamless("智慧自動：AI 離線翻譯執行中當掉", r, 3.5)
        later = after(r, 14.0)
        check("當掉之後的句子由其他來源接手（沒有等它重啟）", bool(later) and any("【" in f[2] for f in later), [f[2][:16] for f in later])
        check("當掉之前用的是 AI 離線翻譯", any(rig.HYMT_MARK in f[2] for f in r["fin"] if f[1] < 14.0), [f[2][:12] for f in r["fin"][:3]])
    if has("t_llm_hang"):
        r = R["t_llm_hang"]
        _seamless("智慧自動：本機 LLM 卡住", r, 3.2, slow_ok=1)
        later = after(r, 12.0)
        # v3.43：逐段定稿預設關以後，卡住的那一次常常是預翻譯而不是段落定稿；之後的定稿改用另一個本機 LLM（Ollama）或線上都對
        # （智慧自動的順序：AI 離線 → 本機 LLM → 線上），重點是不再送給卡住的 LM Studio、只有碰到的那一句等
        check("卡住之後改用其他來源（Ollama 或線上），只有碰到的那一句等到逾時",
              bool(later) and all("【LMS】" not in f[2] for f in later)
              and sum(1 for f in later if rig.ONLINE_MARK in f[2] or "【OLL】" in f[2]) >= len(later) - 1
              and max(r["waits"]) <= 6.5, ([f[2][:10] for f in later], r["waits"]))
        check("之後的句子不再去等卡住的 LLM（卡住之後只送過它 1 句）", r["lms_hang_calls"] <= 2, (r["lms_hang_calls"], r["lms_calls"]))
    if has("t_llm_down"):
        r = R["t_llm_down"]
        _seamless("智慧自動：LM Studio 中途關掉", r, 3.2)
        later = after(r, 12.5)
        check("關掉之後自動改用其他來源", bool(later) and all("【LMS】" not in f[2] and f[2] for f in later)
              and any("【OLL】" in f[2] or rig.ONLINE_MARK in f[2] for f in later), [f[2][:10] for f in later])
    if has("t_online_down"):
        r = R["t_online_down"]
        if "crash" not in r:  # 只算斷網以後定稿的句子：之前的跟斷網無關
            r["waits"] = [round(f[0] - f[1], 2) for f in r["fin"] if f[1] > 0 and f[0] >= DROP_AT_S]
        _seamless("智慧自動：網路中途斷掉又恢復（真的離線語言包）", r, 3.5, slow_ok=0)
        mid = [f for f in r["fin"] if 13.5 <= f[1] < 29.0]
        late = [f for f in r["fin"] if f[1] >= 37.0]
        check("斷網期間改用離線語言包（有譯文、不是線上的）", bool(mid) and all(rig.ONLINE_MARK not in f[2] and f[2] for f in mid), [f[2][:14] for f in mid])
        check("斷網期間不是每一句都先等線上逾時", r["online_skipped"] >= 1, r["online_skipped"])
        check("網路恢復後自動回到線上", bool(late) and any(rig.ONLINE_MARK in f[2] for f in late), [f[2][:14] for f in late])
    if has("t_online_hang"):
        r = R["t_online_hang"]
        _seamless("智慧自動：線上翻譯卡住不回（真的離線語言包）", r, 3.5, slow_ok=2)
        check("只有第一句等到逾時（3.36：5 秒，現在 3 秒），之後直接走離線", sum(1 for w in r["waits"] if w > 4.2) == 0 and r["online_skipped"] >= 2,
              (r["waits"], r["online_skipped"]))

    # ---- 智慧自動以外：不替使用者換來源（U33）
    if has("u33_lms"):
        r = R["u33_lms"]
        later = after(r, 13.0)
        check("LM Studio 模式、LM Studio 關掉：每一句照樣定稿（沒有卡片停在未完成），沒有出現停止",
              "crash" not in r and not r["stuck"] and not r["stopped"] and bool(later), (r.get("stuck"), r.get("stopped")))
        check("不會自己改用別的翻譯來源：之後的句子寫明 LM Studio 連不上", bool(later) and all(f[2].startswith("（翻譯失敗") and "LM Studio" in f[2] for f in later),
              [f[2][:40] for f in later])
        check("沒有任何一句是別的來源翻的", not [f for f in later if rig.ONLINE_MARK in f[2] or rig.HYMT_MARK in f[2] or "【OLL】" in f[2]]
              and r["online_calls"] == 0, r["online_calls"])
        check("失敗的說明有告訴使用者怎麼辦（改選智慧自動）", any("智慧自動" in f[2] for f in later), [f[2] for f in later][:1])
    if has("u33_online"):
        r = R["u33_online"]
        later = after(r, 13.0)
        check("免費線上模式、網路斷掉：不會自己改用離線翻譯（之後的句子寫明翻譯失敗），沒有卡片停在未完成",
              "crash" not in r and not r["stuck"] and bool(later) and all(f[2].startswith("（翻譯失敗") for f in later), [f[2][:30] for f in later])

    # ---- 手動切換（使用者自己換模式也要無縫）
    if has("matrix"):
        r = R["matrix"]
        ok = _seamless("手動切換五種翻譯模式（20 種切換）", r, 3.5)
        check("切換的那幾秒沒有出現停止或準備中", ok and len(r["actions"]) == 20 and not r["stopped"] and not r["prepare"],
              (len(r["actions"]), r["stopped"], r["prepare"]))
        check("20 句都定稿、沒有一句翻譯失敗", r["finals"] >= 19 and r["failed_tr"] == 0, (r["finals"], r["failed_tr"]))
        used = {m for m, marks in rig.MODE_MARKS.items() if any(mk in f[2] for f in r["fin"] for mk in marks)}
        check("四種有記號的來源都真的翻過句子（不是都被同一個來源代勞）", used == set(rig.MODE_MARKS), used)
        gaps = [b[0] - a[0] for a, b in zip(r["fin"], r["fin"][1:])]
        check(f"兩句定稿之間最久隔 {max(gaps) if gaps else 0:.1f} 秒（沒有哪一段整段沒有字）", bool(gaps) and max(gaps) <= 9.0, max(gaps) if gaps else None)

    # ---- 像影片的素材：音樂（沒有人講話）＋真人講話
    def music_cards(r):
        """音樂段裡第一次出現、而且留在畫面上的卡片。雲端次數有限時預覽很少，音樂開始前講完的那一句可能到定稿才第一次出現
        （晚 1–2 秒），所以看的是那句的聲音在哪裡結束：音樂開始前就結束的是真的講過的話，不算。
        （2026-12-23 這一句「in the shared folder, having said that」用 large-v3-turbo 單獨聽過，確實有人講。）"""
        ends = {f[3][:60]: f[1] for f in r["fin"]}  # 定稿原文 → 那句聲音結束的時間

        def before(c, a):
            return 0 < ends.get(c[3], 1e9) <= a + 0.1

        return [c for c in r["cards"] if not c[2] and any(a - 0.2 <= c[0] <= b + 1.5 and not before(c, a) for a, b in r["music"])]

    if has("v_local") and has("v_cloud_auto") and has("v_cloud_single") and has("v_cloud_free"):
        ref = R["v_local"]
        n_ref = ref["finals"]
        check("參考（本機辨識）：真人講話的那一段有字、音樂段沒有", n_ref >= 3 and not music_cards(ref), (n_ref, music_cards(ref)))
        for key, label in (("v_cloud_auto", "智慧自動＋雲端每分鐘 20 次"), ("v_cloud_single", "LM Studio＋雲端每分鐘 20 次"),
                           ("v_cloud_free", "離線翻譯＋雲端不限次數")):
            r = R[key]
            if not check(f"影片（{label}）：跑得完", "crash" not in r, r.get("trace")):
                continue
            check(f"影片（{label}）：沒有一張卡停在未完成", not r["stuck"], [c for c in r["cards"] if not c[1] and not c[2]])
            check(f"影片（{label}）：真人講話的那一段有定稿（{r['finals']} 句，本機參考 {n_ref} 句）", r["finals"] >= max(2, n_ref - 2), r["finals"])
        left = {k: music_cards(R[k]) for k in ("v_cloud_auto", "v_cloud_single", "v_cloud_free")}
        check("沒有人講話的音樂段：畫面上沒有留下任何字幕卡", not any(left.values()), left)
        print("  INFO  影片素材留在畫面上的字幕卡：", {k: [(c[0], c[1], c[3][:30]) for c in R[k]["cards"] if not c[2]] for k in left})
    waits = {k: (max(v["waits"]) if v.get("waits") else None) for k, v in R.items() if isinstance(v, dict) and "waits" in v}
    print("  INFO  各情境「講完到定稿譯文」最久幾秒：", waits)


def _own_process(key: str) -> None:
    """這一段在自己的行程裡跑（跟程式一樣：一個行程一個視窗）。量的是動畫每一格的位置，
    前面幾段留在同一個行程裡的管線執行緒會搶時間，量到的格數就不準（整支一起跑時不同位置數只剩一半）。"""
    global OK
    env = dict(os.environ, PYTHONIOENCODING="utf-8")
    p = subprocess.run([sys.executable, "-u", str(Path(__file__).resolve()), "--section", key], cwd=str(ROOT), env=env,
                       capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=420)
    lines = (p.stdout or "").splitlines()
    for line in lines:
        if line.startswith(("[", "  PASS", "  FAIL", "  INFO")):
            print(line)
    if p.returncode != 0 or "SECTION_DONE" not in lines:
        OK = False
        if not any(line.startswith("  FAIL") for line in lines):
            print(f"  FAIL  這一段沒有跑完（結束碼 {p.returncode}）  -> {(p.stderr or '')[-600:]}")


def main():
    if "--case" in sys.argv:
        child(sys.argv[sys.argv.index("--case") + 1], sys.argv[sys.argv.index("--data") + 1])
        return 0
    from PySide6.QtWidgets import QApplication

    QApplication.instance() or QApplication(sys.argv)  # 先建好：後面有的段落要真的視窗（QCoreApplication 不夠）
    if "--section" in sys.argv:  # 只跑一段（給 _own_process 用）
        globals()[{"f": "section_f_guide_window"}[sys.argv[sys.argv.index("--section") + 1]]]()
        print("SECTION_DONE")
        quick_exit.end_process(0 if OK else 1)
    sections = [section_a_gate, section_b_cloud_call, section_c_pipeline, section_d_settings, section_e_option_ab, section_f_guide_window,
                section_g_streams]
    pick = os.environ.get("T3361_SECTIONS", "")
    for section in sections:
        if pick and section.__name__.split("_")[1] not in pick.split(","):
            continue
        try:
            if section is section_f_guide_window:
                _own_process("f")
            else:
                section()
        except Exception as exc:  # 一段壞掉不要讓後面的都沒跑
            import traceback

            traceback.print_exc()
            check(f"{section.__name__} 跑得完", False, repr(exc))
    print("ALL_V3361_PASSED" if OK else "V3361_FAILED")
    quick_exit.end_process(0 if OK else 1)


if __name__ == "__main__":
    assert copy and asdict  # noqa: S101
    sys.exit(main())
