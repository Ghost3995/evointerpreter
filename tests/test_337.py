"""v3.37 回歸測試：雲端辨識時導讀落後（問題清單 #61）、字幕自動消失後第一句被跳過（#60）。

A 雲端回來的每個詞的時間 → 對到畫面上的原文（英文、標點、中文、對不上就不要）
B 雲端辨識那一次請求：只有暫時結果、導讀開著才要詞時間；服務不認得這個參數 → 自動不要、不算錯誤、之後不再要
C 真的管線走雲端（假的服務、真的 HTTP、原始 Whisper 回答）：導讀拿到詞時間；定稿跟不要詞時間時一字不差
D 真實素材：AMI 真人會議錄音 150 秒走雲端，導讀落後量起來要跟本機辨識同一級（3.36.1 中位數 1.85 秒）
E 真視窗（電影模式）：自動消失開或關，停頓 12 秒後的第一句出現時間一樣；譯文晚到超過自動消失秒數，那句照樣看得到

共用工具：tests\\seamless_rig.py。執行：.\\.venv\\Scripts\\python.exe tests\\test_337.py
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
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
AMI = ROOT / "tests" / "_artifacts" / "ami" / "EN2002a.Mix-Headset.wav"


def check(name, cond, detail=""):
    global OK
    if cond:
        print(f"  PASS  {name}")
    else:
        OK = False
        print(f"  FAIL  {name}  -> {str(detail)[:700]}")
    return bool(cond)


def _cloud_cfg(stt, **kw):
    from app.config import AppConfig

    cfg = AppConfig()
    cfg.asr_provider = "openai_compatible_stt"
    cfg.stt_base_url, cfg.stt_api_key, cfg.stt_model = stt.base_url, "k-" + "t" * 8, "whisper-large-v3-turbo"
    cfg.whisper_model, cfg.whisper_device, cfg.whisper_compute_type = "base", "cpu", "int8"
    cfg.source_language, cfg.target_language = "en", "zh-TW"
    cfg.translator_provider = "offline_nmt"
    cfg.translator_base_url = "http://127.0.0.1:9/v1"  # 不碰這台真的 LM Studio
    cfg.translate_interim = False
    cfg.enable_speaker_diarization = False
    cfg.speaker_change_split = False
    cfg.capture_chat_speaker_names = False
    cfg.enable_ocr_speaker_lookup = False
    cfg.interim_interval_s, cfg.vad_silence_ms = 0.5, 750
    for k, v in kw.items():
        setattr(cfg, k, v)
    return cfg


# ------------------------------------------------------------------ A
def section_a_align():
    print("[A] 雲端回來的每個詞的時間 → 畫面上的原文")
    from app import vad_asr as va

    w = lambda *xs: [{"word": a, "start": b, "end": c} for a, b, c in xs]  # noqa: E731
    text = "Text-to-speech is great, right?"
    got = va.cloud_words(text, w(("Text-to-speech", 0.0, 0.58), ("is", 0.6, 0.7), ("great", 0.72, 1.0), ("right", 1.1, 1.4)))
    check("雲端詞時間對齊：英文、詞不帶空白（Groq 的樣子）", got is not None and len(got) == 4 and got[1][0] == " is", got)
    check("雲端詞時間對齊：每段接起來就是整段文字（含句尾標點）", got is not None and "".join(p for p, _s, _e in got) == text, got)
    check("雲端詞時間對齊：時間照服務給的", got is not None and got[-1][1:] == (1.1, 1.4), got)
    got = va.cloud_words(" Hello world.", w((" Hello", 0.0, 0.3), (" world.", 0.3, 0.8)))
    check("詞帶空白與標點（OpenAI 的樣子）也對得上", got is not None and "".join(p for p, _s, _e in got) == " Hello world.", got)
    zh = "我們今天開會。"
    got = va.cloud_words(zh, w(("我們", 0.0, 0.3), ("今天", 0.3, 0.6), ("開會", 0.6, 1.0)))
    check("中文也對得上", got is not None and "".join(p for p, _s, _e in got) == zh, got)
    check("詞跟文字對不上（服務改寫過）→ 不要", va.cloud_words("We meet today.", w(("tomorrow", 0.0, 0.5))) is None)
    check("中間跳過一大段 → 不要", va.cloud_words("We will absolutely definitely meet today.", w(("We", 0, 0.2), ("today", 2, 2.4))) is None)
    check("後面還有一大段沒有時間 → 不要", va.cloud_words("Hello there my good friend.", w(("Hello", 0, 0.3))) is None)
    check("時間往回 → 不要", va.cloud_words("one two", w(("one", 1.0, 1.4), ("two", 0.2, 0.5))) is None)
    check("缺欄位 → 不要", va.cloud_words("one two", [{"word": "one"}, {"word": "two", "start": 1, "end": 2}]) is None)
    check("沒有給詞 → 不要", va.cloud_words("one", None) is None and va.cloud_words("one", []) is None)


# ------------------------------------------------------------------ B
def section_b_request():
    print("[B] 雲端辨識那一次請求：什麼時候要詞時間、服務不認得時")
    import seamless_rig as rig
    from app import vad_asr as va

    def rec(audio, words=False):
        res = {"text": "Hello everyone, this is a test.", "language": "english",
               "segments": [{"text": " Hello everyone, this is a test.", "no_speech_prob": 0.01, "avg_logprob": -0.2}]}
        if words:
            res["words"] = [{"word": t, "start": i * 0.3, "end": i * 0.3 + 0.25} for i, t in enumerate("Hello everyone this is a test".split())]
        return res

    rec.words = True
    stt = rig.FakeStt(rec)
    audio = (np.random.default_rng(1).standard_normal(SR * 2) * 0.05).astype(np.float32)
    asr = va.WhisperASR(_cloud_cfg(stt), on_status=lambda _m: None)
    cfg = asr._cfg
    asr.want_words = True
    text, _lang = asr._transcribe_cloud(audio, cfg, 2.0, is_final=False)
    check("導讀開著、暫時結果：跟服務要每個詞的時間", stt.word_asks == 1, stt.word_asks)
    check("導讀開著、暫時結果：拿到詞時間，接起來就是文字", asr.last_words is not None
          and "".join(p for p, _s, _e in asr.last_words) == text, (text, asr.last_words))
    asr._transcribe_cloud(audio, cfg, 2.0, is_final=True)
    check("定稿那一次不要詞時間（回應小、定稿不受影響）", stt.word_asks == 1, stt.word_asks)
    asr.want_words = False
    asr._transcribe_cloud(audio, cfg, 2.0, is_final=False)
    check("導讀關著：不要詞時間（鐵則 U19）", stt.word_asks == 1 and asr.last_words is None, (stt.word_asks, asr.last_words))

    # 有些 OpenAI 相容的服務不認得這個參數，回 400
    strict = rig.FakeStt(rec)
    strict.strict_words = True
    asr2 = va.WhisperASR(_cloud_cfg(strict), on_status=lambda _m: None)
    asr2.want_words = True
    try:
        text2, _l = asr2._transcribe_cloud(audio, asr2._cfg, 2.0, is_final=False)
        err = None
    except va.CloudSttError as exc:
        text2, err = "", exc
    check("服務不認得詞時間參數：自動改成不要，照樣拿到文字（不算錯誤）", err is None and text2 == "Hello everyone, this is a test.", (err, text2))
    check("服務不認得：導讀照速度前進（沒有詞時間）", asr2.last_words is None)
    asks = strict.word_asks
    asr2._transcribe_cloud(audio, asr2._cfg, 2.0, is_final=False)
    check("服務不認得：之後不再要（不會每一句多打一次）", strict.word_asks == asks, (strict.word_asks, asks))
    check("服務不認得：沒有任何一次被當成失敗", all(c[1] == 200 for c in strict.calls), strict.calls)
    strict3 = rig.FakeStt(rec)
    strict3.strict_words = True
    asr4 = va.WhisperASR(_cloud_cfg(strict3), on_status=lambda _m: None)
    asr4.want_words = True
    t4, _l = asr4.transcribe(audio, is_final=False)  # 走完整的路（次數控制、冷卻都在這條路上）
    check("服務不認得：不會被當成金鑰或額度問題（沒有冷卻、狀態列沒有警告）",
          t4 == "Hello everyone, this is a test." and not asr4._gate.cooling() and asr4._gate.state()[0] == "", (t4, asr4._gate.state()))

    # 段落過濾改了文字（丟掉不是人聲的一段）→ 詞時間對不上原文，不要
    def rec_mixed(audio, words=False):
        res = {"text": "Hello there. Satellite over.", "language": "english",
               "segments": [{"text": " Hello there.", "no_speech_prob": 0.02, "avg_logprob": -0.2},
                            {"text": " Satellite over.", "no_speech_prob": 0.95, "avg_logprob": -0.2}]}
        if words:
            res["words"] = [{"word": t, "start": i * 0.3, "end": i * 0.3 + 0.25} for i, t in enumerate(["Hello", "there", "Satellite", "over"])]
        return res

    rec_mixed.words = True
    stt3 = rig.FakeStt(rec_mixed)
    asr3 = va.WhisperASR(_cloud_cfg(stt3), on_status=lambda _m: None)
    asr3.want_words = True
    t3, _l = asr3._transcribe_cloud(audio, asr3._cfg, 2.0, is_final=False)
    check("過濾掉不是人聲的一段之後：不用那份詞時間（寧可沒有也不要錯的）", t3 == "Hello there." and asr3.last_words is None, (t3, asr3.last_words))


# ------------------------------------------------------------------ C
SENT = ["We need to review the schedule before Friday.", "Then we decide who owns the next step.",
        "Can you send the latest numbers after this meeting?"]


def section_c_pipeline():
    print("[C] 真的管線走雲端：導讀拿到詞時間，定稿不變")
    import seamless_rig as rig

    audio, ends = rig.synth(SENT)
    audio = np.concatenate([audio.astype(np.float32), np.zeros(SR * 2, np.float32)])
    rec = rig.raw_recognizer("base")
    out = {}
    for mode in ("words", "nowords"):
        stt = rig.FakeStt(rec)
        stt.strict_words = mode == "nowords"
        cfg = _cloud_cfg(stt, source_reading_guide=True)

        def setup(pipe):
            pipe._translator._translate_engine = lambda text, detected_lang="auto", is_interim=False: "譯〔" + str(len(text)) + "〕"

        r = rig.run_stream(cfg, audio, setup=setup, tail_s=6, sentence_ends=ends)
        marks = [it for _t, it in r.emits if not it.is_final and it.word_marks]
        out[mode] = {"marks": len(marks), "interims": sum(1 for _t, it in r.emits if not it.is_final),
                     "finals": [f[3] for f in rig.finals_of(r)], "asks": stt.word_asks}
    w, n = out["words"], out["nowords"]
    check("雲端辨識：導讀拿到每個詞的時間（暫時結果帶導讀節點）", w["marks"] >= max(3, w["interims"] // 3), w)
    check("雲端辨識、服務不認得：導讀照速度前進，沒有錯誤", n["marks"] == 0 and len(n["finals"]) == len(SENT), n)
    check("雲端辨識要詞時間：定稿跟不要時一字不差", w["finals"] == n["finals"] and len(w["finals"]) == len(SENT), (w["finals"], n["finals"]))


# ------------------------------------------------------------------ D
def section_d_real_material():
    print("[D] 真實素材：AMI 真人會議錄音走雲端，導讀落後")
    if not AMI.exists():
        check("AMI 素材在這台（tests\\_artifacts\\ami）", False, "沒有素材：這一段沒有量")
        return
    env = dict(os.environ, TLT_QUIET_NOTIFY="1")
    p = subprocess.run([sys.executable, "-u", str(ROOT / "tools" / "guide_live_bench.py"), "--cloud", "words", "--model", "base"],
                       capture_output=True, text=True, encoding="utf-8", errors="replace", env=env, timeout=1200, cwd=str(ROOT))
    path = ROOT / "tests" / "_artifacts" / "guide_live_new_cloud_words_base.json"
    if not check("導讀量測跑得完", p.returncode == 0 and path.exists(), (p.returncode, (p.stdout or "")[-400:], (p.stderr or "")[-600:])):
        return
    data = json.loads(path.read_text(encoding="utf-8"))
    res = {r["policy"]: r for r in data["results"]}
    now = res.get("new-p50") or {}
    check("雲端辨識真的拿到詞時間", int(data.get("updates_with_words") or 0) >= 50, data.get("updates_with_words"))
    check("雲端辨識的導讀落後（中位數）≤ 1.1 秒（3.36.1 是 1.85 秒，本機辨識 0.6–0.9 秒）", (now.get("lag_median_ms") or 9e9) <= 1100, now)
    check("最慢的一成 ≤ 1.8 秒（3.36.1 是 2.65 秒）", (now.get("lag_p90_ms") or 9e9) <= 1800, now)
    check("漏掉的詞 ≤ 1%（3.36.1 是 3.3%）", (now.get("missed_pct") if now.get("missed_pct") is not None else 100) <= 1.0, now)


# ------------------------------------------------------------------ E
def section_e_auto_clear():
    print("[E] 真視窗：字幕自動消失之後的第一句")
    import tempfile

    from PySide6.QtCore import QMetaObject
    from PySide6.QtWidgets import QApplication

    from app import config as cfg_mod
    from app import hotkeys as hk
    from app.pipeline import SubtitleItem
    from app.ui_overlay import create_overlay_engine

    app = QApplication.instance()
    tmp = tempfile.mkdtemp()
    cfg_mod.USER_DATA_DIR, cfg_mod.CONFIG_PATH = Path(tmp), Path(tmp) / "config.json"
    # (id, 開始, 原文, 講完, 定稿送到的時間, 譯文)：第 2 句在停頓 12 秒之後；第 3 句的譯文晚 7.5 秒才到（本機 LLM 久沒用重新載入、線上翻譯慢）
    S = [(1, 0.0, "We need to review the schedule today", 2.4, 2.7, "我們今天需要檢視時程。"),
         (2, 15.0, "Okay let us start again with the budget", 17.4, 17.7, "好，我們從預算重新開始。"),
         (3, 19.0, "The numbers look fine to me now", 21.4, 28.9, "數字我看起來沒問題。")]
    END = 36.5

    def run(auto_clear: bool):
        cfg = cfg_mod.AppConfig()
        cfg.wizard_done = True
        cfg.subtitle_mode = True
        cfg.subtitle_auto_clear, cfg.subtitle_auto_clear_s = auto_clear, 6.0
        cfg.hotkeys = {a: "" for a in hk.DEFAULT_HOTKEYS}
        engine, bridge = create_overlay_engine(app, cfg)
        win = engine.rootObjects()[0]
        bridge.set_ready_state(True)
        bridge.set_running_state(True)
        win.show()
        t_end = time.time() + 0.5
        while time.time() < t_end:
            app.processEvents()
            time.sleep(0.005)
        lv = win.findChild(object, "subtitleList")
        events = []
        for uid, t0, text, t_fin, t_final, zh in S:
            words, k, t = text.split(), 0, t0
            while t < t_fin:
                k = min(len(words), k + 2)
                events.append((t, SubtitleItem(uid, "", "en", " ".join(words[:k]), "", False, speaker_id="s", speaker_name="語者 1",
                                               speaker_color="#fff", pending="")))
                t += 0.5
            events.append((t_final, SubtitleItem(uid, "", "en", text, zh, True, speaker_id="s", speaker_name="語者 1", speaker_color="#fff")))
        events.sort(key=lambda e: e[0])
        first_sent, seen_at, final_seen = {}, {}, {}
        final_sent = {}
        base = time.time()
        i = 0
        while time.time() - base < END:
            now = time.time() - base
            while i < len(events) and events[i][0] <= now:
                it = events[i][1]
                first_sent.setdefault(it.utterance_id, now)
                if it.is_final:
                    final_sent[it.utterance_id] = now
                bridge.on_subtitle_update(it)
                i += 1
            app.processEvents()
            if lv is not None:
                QMetaObject.invokeMethod(lv, "forceLayout")
                vh = float(lv.property("height"))
                hidden = {bridge._model.data(bridge._model.index(r, 0), bridge._model.UtteranceIdRole)
                          for r in range(bridge._model.rowCount()) if bridge._model.data(bridge._model.index(r, 0), bridge._model.HiddenRole)}
                stack = list(lv.childItems())
                while stack:
                    n = stack.pop()
                    stack.extend(n.childItems())
                    uid = n.property("utteranceId")
                    if uid is None or not isinstance(uid, int) or uid in hidden:
                        continue
                    if not n.property("visible") or float(n.property("height") or 0) <= 1 or float(n.property("opacity") or 0) < 0.5:
                        continue
                    p = n.mapToItem(lv, 0, 0)
                    h = float(n.property("height"))
                    if p.y() >= -1 and p.y() + h <= vh + 1:
                        seen_at.setdefault(uid, now)
                        if uid in final_sent:
                            final_seen.setdefault(uid, now)
            time.sleep(0.01)
        hidden_end = sum(1 for r in range(bridge._model.rowCount()) if bridge._model.data(bridge._model.index(r, 0), bridge._model.HiddenRole))
        bridge.cleanup()
        win.hide()
        for _ in range(20):
            app.processEvents()
        bridge.deleteLater()
        app.processEvents()
        return {"delay": {u: (round(seen_at[u] - first_sent[u], 2) if u in seen_at else None) for u in first_sent},
                "final_shown": {u: (round(final_seen[u] - final_sent[u], 2) if u in final_seen else None) for u in final_sent},
                "hidden_end": hidden_end}

    off, on = run(False), run(True)
    print("   auto_clear off", off)
    print("   auto_clear on ", on)
    d_on, d_off = on["delay"].get(2), off["delay"].get(2)
    check("停頓 12 秒後的第一句：自動消失開著也看得到", d_on is not None, on)
    check("停頓 12 秒後的第一句：自動消失開或關，出現時間差 ≤ 0.2 秒", d_on is not None and d_off is not None and abs(d_on - d_off) <= 0.2,
          (d_on, d_off))
    check("譯文晚到超過自動消失秒數：那句的譯文照樣看得到（#60）", on["final_shown"].get(3) is not None and on["final_shown"][3] <= 0.5, on)
    check("每一句的定稿都看得到（自動消失開著）", all(v is not None for v in on["final_shown"].values()), on)
    check("最後一句講完 6 秒後照樣自動消失", on["hidden_end"] >= 1, on)
    check("自動消失關著：不會藏任何一句", off["hidden_end"] == 0, off)
    src = (ROOT / "app" / "pipeline.py").read_text(encoding="utf-8") + (ROOT / "app" / "vad_asr.py").read_text(encoding="utf-8")
    check("自動消失只動畫面：辨識、翻譯的程式不讀這個設定", "subtitle_auto_clear" not in src)


# ------------------------------------------------------------------ F
def section_f_window_memory():
    print("[F] 開過的視窗記住大小與位置（鐵則 U35）")
    import ast
    import tempfile

    from PySide6.QtCore import QRect
    from PySide6.QtGui import QGuiApplication
    from PySide6.QtWidgets import QApplication

    from app import window_memory as wm

    app = QApplication.instance()

    # 規則：app 裡每一個對話框都有記（或自己有記的那三個）
    missing = []
    for p in sorted((ROOT / "app").glob("*.py")):
        tree = ast.parse(p.read_text(encoding="utf-8"))
        for node in tree.body:
            if not isinstance(node, ast.ClassDef) or not any(isinstance(b, ast.Name) and b.id == "QDialog" for b in node.bases):
                continue
            init = next((f for f in node.body if isinstance(f, ast.FunctionDef) and f.name == "__init__"), None)
            body = ast.unparse(init) if init else ""
            own = node.name in wm.OWN_MEMORY and "_apply_saved_dialog_geometry" in body
            if "window_memory.track(self" not in body and not own:
                missing.append(f"{p.name}:{node.name}")
    check("每一個對話框都會記住大小與位置（新加的對話框也要）", not missing, missing)
    peer = (ROOT / "app" / "peer_view.py").read_text(encoding="utf-8")
    check("字幕分享視窗本來就記（geometry_tuple ＋ 螢幕檢查）", "def geometry_tuple" in peer and "on_any_screen" in peer)

    tmp = Path(tempfile.mkdtemp())
    store = tmp / "window_geometry.json"
    wm.reset_for_tests(store)

    def pump(n=15):
        for _ in range(n):
            app.processEvents()
            time.sleep(0.01)

    from app.correction_dialog import CorrectionDialog, LearnedDialog
    from app.learning import LearnedMemory
    from app.proofread import ProofOptionsDialog
    from app.quick_term import QuickTermDialog
    from app.transcript_center import TranscriptCenter
    from app.ui_overlay import CloseConfirmDialog, SpeakerRenameDialog

    mem = LearnedMemory(tmp / "learned.json")
    makers = {
        "QuickTermDialog（加詞彙）": lambda: QuickTermDialog({}, lambda *a: None, original="Hello world", translation="你好世界"),
        "CorrectionDialog（修正這句）": lambda: CorrectionDialog(mem, "Hello world", "你好世界", lambda *a: None),
        "TranscriptCenter（逐字稿中心）": lambda: TranscriptCenter(tmp),
        "LearnedDialog（學到的修正）": lambda: LearnedDialog(mem),
        "ProofOptionsDialog（校對選項）": lambda: ProofOptionsDialog(1, 3),
        "SpeakerRenameDialog（語者改名）": lambda: SpeakerRenameDialog("語者 1", []),
        "CloseConfirmDialog（關閉確認）": lambda: CloseConfirmDialog(),
    }
    avail = (QGuiApplication.primaryScreen() or QGuiApplication.screens()[0]).availableGeometry()

    def on_screen(d) -> bool:
        fg = d.frameGeometry()
        return any(s.availableGeometry().adjusted(-2, -2, 2, 2).contains(fg) for s in QGuiApplication.screens())

    for label, make in makers.items():
        d = make()
        key = d.property("tltWindowMemoryKey")
        d.show()
        pump()
        fixed = d.minimumSize() == d.maximumSize()
        w0, h0 = d.width(), d.height()
        nw, nh = (w0, h0) if fixed else (min(avail.width() - 80, max(d.minimumWidth(), w0) + 90), min(avail.height() - 120, max(d.minimumHeight(), h0) + 60))
        nx, ny = avail.x() + 60, avail.y() + 90
        d.setGeometry(nx, ny, nw, nh)  # 使用者拖過、拉大過
        pump()
        want = (d.x(), d.y(), d.width(), d.height())
        d.close()
        pump()
        d.deleteLater()
        pump()
        wm.reset_for_tests(store)  # 像重開程式：從檔案讀
        d2 = make()
        d2.show()
        pump()
        got = (d2.x(), d2.y(), d2.width(), d2.height())
        check(f"{label}：關掉再打開（重開程式也一樣）在同一個位置、同樣大小", all(abs(a - b) <= 2 for a, b in zip(got, want)), (got, want, key))
        # 螢幕被拔掉：記住的位置在現在沒有的螢幕上
        d2.close()
        pump()
        d2.deleteLater()
        data = json.loads(store.read_text(encoding="utf-8"))
        data[key] = [avail.x() + avail.width() + 3000, avail.y() + 200, want[2], want[3]]
        store.write_text(json.dumps(data), encoding="utf-8")
        wm.reset_for_tests(store)
        d3 = make()
        d3.show()
        pump()
        check(f"{label}：記住的螢幕被拔掉 → 出現在還在的螢幕上，整個看得到", on_screen(d3), (d3.frameGeometry(), [s.availableGeometry() for s in QGuiApplication.screens()]))
        check(f"{label}：搬回來時大小照記住的（放得下的話）", abs(d3.width() - want[2]) <= 2 and abs(d3.height() - want[3]) <= 2, (d3.size(), want))
        d3.close()
        pump()
        d3.deleteLater()

    # 沒動過就不記；超出螢幕的部分收回來；比螢幕大就縮
    wm.reset_for_tests(tmp / "untouched.json")
    d = makers["ProofOptionsDialog（校對選項）"]()
    d.show()
    pump()
    d.close()
    pump()
    check("打開又關掉、沒有動過：不記（不寫檔）", not (tmp / "untouched.json").exists())
    r = wm.fit_to_screens(avail.right() - 100, avail.bottom() - 50, 600, 400)
    check("一半跑到螢幕外：整個收回螢幕裡，大小不變", QRect(r[0], r[1] - wm.TITLE_BAR_PX, r[2], r[3] + wm.TITLE_BAR_PX).intersected(avail).size()
          == QRect(0, 0, r[2], r[3] + wm.TITLE_BAR_PX).size() and r[2:] == (600, 400), (r, avail))
    r = wm.fit_to_screens(avail.x() + 40, avail.y() + 80, avail.width() + 900, avail.height() + 900)
    check("比螢幕大：縮到放得下（含標題列）", any(s.availableGeometry().contains(QRect(r[0], r[1] - wm.TITLE_BAR_PX, r[2], r[3] + wm.TITLE_BAR_PX))
                                       for s in QGuiApplication.screens()), (r, avail))
    r = wm.fit_to_screens(-30000, -30000, 500, 300)
    check("座標完全不在任何螢幕：放到主螢幕中間", avail.contains(QRect(r[0], r[1], r[2], r[3])), (r, avail))
    src = (ROOT / "app" / "window_memory.py").read_text(encoding="utf-8")
    check("不輪詢（U11）：只有打開那一刻的單次計時", "setInterval" not in src and "QTimer(" not in src and src.count("singleShot") == 1)
    wm.reset_for_tests(None)


# ------------------------------------------------------------------ G
def section_g_select_and_dictionary():
    print("[G] 真視窗：字幕可以反白、跟拖曳區分開；工具列最右邊 📋 📺 📚（兩種模式，鐵則 U36）")
    import copy
    import tempfile

    from PySide6.QtCore import QEvent, QPoint, QPointF, Qt
    from PySide6.QtGui import QMouseEvent
    from PySide6.QtQuick import QQuickItem
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication

    from app import config as cfg_mod
    from app import hotkeys as hk
    from app import toolbar_presets as tp
    from app import ui_overlay as uo
    from app.pipeline import SubtitleItem

    base = cfg_mod.AppConfig()
    check("兩種模式都有「📚 線上查字典」可以勾，預設顯示", getattr(base, "tb_show_dictionary", None) is True
          and getattr(base, "sub_tb_show_dictionary", None) is True)
    check("沒動過的設定仍是「出廠預設」那一組", tp.match_preset(tp.config_values(base)) == tp.FACTORY)
    sd_src = (ROOT / "app" / "ui_overlay.py").read_text(encoding="utf-8")
    check("設定視窗兩個工具列清單都有「📚 線上查字典」", '("tb_show_dictionary"' in sd_src and '("sub_tb_show_dictionary"' in sd_src)

    # 字典網址
    u = uo.dictionary_url("look up", "zh-TW")
    check("英文片語 → 劍橋英漢（繁體）", u.startswith("https://dictionary.cambridge.org/") and "english-chinese-traditional" in u and "look%20up" in u, u)
    check("前後的標點、「⋯」不算", uo.dictionary_url(" budget. ⋯", "zh-TW").endswith("q=budget"), uo.dictionary_url(" budget. ⋯"))
    check("中文 → 萌典", uo.dictionary_url("預算", "zh-TW").startswith("https://www.moedict.tw/"))
    check("日文 → Google 翻譯成目標語言", "translate.google.com" in uo.dictionary_url("こんにちは", "zh-TW") and "tl=zh-TW" in uo.dictionary_url("こんにちは", "zh-TW"))
    check("沒有反白 → 不開網頁", uo.dictionary_url("  ", "zh-TW") == "" and uo.dictionary_url("⋯", "zh-TW") == "")

    opened = []
    saved_open = uo._open_url
    uo._open_url = lambda url: opened.append(url)
    app = QApplication.instance()
    tmp = tempfile.mkdtemp()
    cfg_mod.USER_DATA_DIR, cfg_mod.CONFIG_PATH = Path(tmp), Path(tmp) / "config.json"

    def pump(sec=0.3):
        end = time.time() + sec
        while time.time() < end:
            app.processEvents()
            time.sleep(0.01)

    def scene_pt(item, x, y):
        p = item.mapToScene(QPointF(x, y))
        return QPoint(int(round(p.x())), int(round(p.y())))

    def move_pressed(win, pt):
        ev = QMouseEvent(QEvent.Type.MouseMove, QPointF(pt), QPointF(win.mapToGlobal(pt)), Qt.MouseButton.NoButton,
                         Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
        QApplication.sendEvent(win, ev)

    def tree(root):
        out, stack = [], [root]
        while stack:
            n = stack.pop()
            out.append(n)
            stack.extend(n.childItems())
        return out

    ORIG = "We need to review the budget before Friday"
    for cinema in (False, True):
        mode = "電影模式" if cinema else "一般模式"
        cfg = cfg_mod.AppConfig()
        cfg.wizard_done = True
        cfg.subtitle_mode = cinema
        cfg.peer_buttons = True
        # v3.39：📋 📺 各模式各自勾選
        cfg.tb_show_peer_copy = cfg.tb_show_peer_window = cfg.sub_tb_show_peer_copy = cfg.sub_tb_show_peer_window = True
        cfg.show_original = True
        cfg.font_auto_fit = cfg.subtitle_font_auto_fit = False  # 字級固定：螢幕鎖著時畫面更新慢，自適應改了字級版面要等好幾個畫面
        cfg.hotkeys = {a: "" for a in hk.DEFAULT_HOTKEYS}
        engine, bridge = uo.create_overlay_engine(app, cfg)
        win = engine.rootObjects()[0]
        bridge.set_ready_state(True)
        win.show()
        win.resize(900, 420)
        pump(0.6)
        bridge.on_subtitle_update(SubtitleItem(1, "", "en", ORIG, "我們需要在星期五前檢視預算", True, speaker_id="s", speaker_name="", speaker_color="#fff"))
        pump(0.3)
        from PySide6.QtCore import QMetaObject as _QMO

        for it in tree(win.contentItem()):
            if it.objectName() == "subtitleList":
                _QMO.invokeMethod(it, "forceLayout")
        pump(0.5)
        sel = [it for it in tree(win.contentItem()) if it.objectName() == "selOriginal" and it.property("visible")]
        if not check(f"{mode}：原文上有可以反白的那一層", len(sel) == 1, len(sel)):
            continue
        so = sel[0]
        t_end = time.time() + 4.0  # 自適應字級改了之後，版面要下一個畫面才排好（螢幕鎖著時畫面更新比較慢）
        while time.time() < t_end and abs(so.height() - float(so.parentItem().property("implicitHeight") or 0)) > 3:
            pump(0.1)
        src_t = so.parentItem()
        check(f"{mode}：反白層跟畫面上的字一樣大（字級改了也跟著）", abs(so.height() - float(src_t.property("implicitHeight") or 0)) <= 3
              and abs(so.width() - src_t.width()) <= 1, (so.height(), src_t.property("implicitHeight"), so.width(), src_t.width()))
        r = so.property("text")
        check(f"{mode}：反白層的字跟畫面上的原文一樣", r == ORIG, r)
        # 雙擊「budget」→ 選到這個詞
        i = ORIG.index("budget") + 2
        rect = None
        from PySide6.QtCore import Q_ARG, Q_RETURN_ARG, QMetaObject, QRectF

        rect = QMetaObject.invokeMethod(so, "positionToRectangle", Q_RETURN_ARG(QRectF), Q_ARG(int, i))
        pt = scene_pt(so, rect.x() + 2, rect.y() + rect.height() / 2)
        QTest.mouseDClick(win, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, pt)
        pump(0.3)
        check(f"{mode}：雙擊一個詞 → 反白那個詞", str(so.property("selectedText")).strip() == "budget", so.property("selectedText"))
        check(f"{mode}：反白的字記下來給 📚 查", win.property("lookupText").strip() == "budget", win.property("lookupText"))
        # 按住從第一個字拖到最後一個字 → 整句
        r0 = QMetaObject.invokeMethod(so, "positionToRectangle", Q_RETURN_ARG(QRectF), Q_ARG(int, 0))
        r1 = QMetaObject.invokeMethod(so, "positionToRectangle", Q_RETURN_ARG(QRectF), Q_ARG(int, len(ORIG)))
        p0 = scene_pt(so, r0.x() + 1, r0.y() + r0.height() / 2)
        p1 = scene_pt(so, r1.x() - 1, r1.y() + r1.height() / 2)
        QTest.mousePress(win, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, p0)
        for k in range(1, 9):
            move_pressed(win, QPoint(p0.x() + (p1.x() - p0.x()) * k // 8, p0.y() + (p1.y() - p0.y()) * k // 8))
            pump(0.03)
        QTest.mouseRelease(win, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, p1)
        pump(0.3)
        got = str(so.property("selectedText"))
        check(f"{mode}：在字上按住拖曳 → 反白一段（片語）", len(got) >= len(ORIG) - 2, got)
        # 右鍵點在字上：照舊跳出卡片選單（👍／👎、修正這句、加入專有名詞）
        menus = []
        bridge.build_card_menu = lambda *a, _m=menus, **k: _m.append(a) and None
        QTest.mouseClick(win, Qt.MouseButton.RightButton, Qt.KeyboardModifier.NoModifier, pt)
        pump(0.3)
        check(f"{mode}：右鍵點在字上 → 照舊是卡片選單", len(menus) == 1 and menus[0][1] == ORIG, menus)
        # 字上 vs 字旁邊的空白
        drag = win.findChild(QQuickItem, "cinemaBodyDragArea")
        glyph_local = QPointF(rect.x() + 2, rect.y() + rect.height() / 2)
        end_rect = QMetaObject.invokeMethod(so, "positionToRectangle", Q_RETURN_ARG(QRectF), Q_ARG(int, len(ORIG)))
        blank_local = QPointF(end_rect.x() + 60, end_rect.y() + end_rect.height() / 2) if not cinema else \
            QPointF(max(2.0, r0.x() - 60), r0.y() + r0.height() / 2)
        check(f"{mode}：滑鼠在字上 → 反白層接", so.contains(glyph_local), (glyph_local, rect, so.width(), so.height(), so.property("enabled"), so.property("length"), so.parentItem().property("visible")))
        check(f"{mode}：滑鼠在字旁邊的空白 → 反白層不接（留給拖曳／捲動）", not so.contains(blank_local), (blank_local, so.width()))
        if cinema and drag is not None:
            dg = drag.mapFromScene(so.mapToScene(glyph_local))
            db = drag.mapFromScene(so.mapToScene(blank_local))
            check("電影模式：字上不拖曳視窗（讓給反白）", drag.property("enabled") and not drag.contains(dg), dg)
            check("電影模式：字旁邊的空白照樣拖曳視窗", drag.contains(db), db)
            bottom = drag.mapFromScene(so.mapToScene(QPointF(so.width() / 2, so.height() + 200)))
            check("電影模式：字幕以外的空白照樣拖曳視窗", drag.contains(QPointF(bottom.x(), min(bottom.y(), drag.height() - 2))))
        # 穿透模式：不接
        bridge._is_click_through = True
        bridge.prefsChanged.emit()
        bridge.state_changed.emit()
        pump(0.2)
        check(f"{mode}：滑鼠穿透時不能反白（點到後面的視窗）", not so.contains(glyph_local) or not so.property("enabled"))
        bridge._is_click_through = False
        bridge.prefsChanged.emit()
        bridge.state_changed.emit()
        pump(0.2)

        # 工具列：📋 📺 在右邊，📚 在最右邊
        if cinema:
            win.setProperty("cinFadeTarget", 1.0) if win.property("cinFadeTarget") is not None else None
            QTest.mouseMove(win, QPoint(20, 20))
            pump(0.6)
            names = ["cinemaTbPeerCopy", "cinemaTbPeerWin", "cinemaTbDict"]
            flow = win.findChild(QQuickItem, "cinemaToolbarCard")
        else:
            names = ["peerCopyBtn", "peerWinBtn", "normalTbDict"]
            flow = win.findChild(QQuickItem, "controlDeck")
        btns = [win.findChild(QQuickItem, n) for n in names]
        if not check(f"{mode}：工具列有 📋 📺 📚 三個", all(b is not None for b in btns) and flow is not None, [n for n, b in zip(names, btns) if b is None]):
            engine.deleteLater()
            continue
        check(f"{mode}：三個都顯示", all(b.property("visible") for b in btns), [b.property("visible") for b in btns])
        vis = [it for it in flow.findChildren(QQuickItem) if it.property("visible") and it.width() > 4 and it.height() > 4
               and (it.objectName() in names or it.inherits("QQuickAbstractButton") or it.objectName().startswith(("normalTb", "cinemaTb")))]

        def key(it):
            p = it.mapToScene(QPointF(0, 0))
            return (round(p.y() / 10), p.x())

        order = [it.objectName() for it in sorted(vis, key=key)]
        last = [n for n in order if n][-3:]
        check(f"{mode}：📋 📺 在右邊、📚 在最右邊（工具列最後三個）", last == names, order[-6:])
        # 按 📚 → 用反白的字開線上字典
        opened.clear()
        win.setProperty("lookupText", "budget")
        c = btns[2].mapToScene(QPointF(btns[2].width() / 2, btns[2].height() / 2))
        QTest.mouseClick(win, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, QPoint(int(c.x()), int(c.y())))
        pump(0.3)
        check(f"{mode}：按 📚 → 用瀏覽器開線上字典查反白的字", len(opened) == 1 and "budget" in opened[0], opened)
        opened.clear()
        win.setProperty("lookupText", "")
        bridge.lookupDictionary("")
        check(f"{mode}：沒有反白就按 📚 → 不開網頁，狀態列說要先反白", not opened and "反白" in bridge._status_text, bridge._status_text)
        # 取消勾選就不顯示（一次只動這一項）
        new = copy.deepcopy(bridge._cfg)
        setattr(new, "sub_tb_show_dictionary" if cinema else "tb_show_dictionary", False)
        bridge._apply_new_config(new)
        pump(0.3)
        check(f"{mode}：設定裡取消勾選 → 📚 不顯示", not btns[2].property("visible"))
        bridge.cleanup()
        win.hide()
        pump(0.2)
        engine.deleteLater()
        pump(0.2)
    uo._open_url = saved_open


# ------------------------------------------------------------------ H
def section_h_menu_vs_bubble():
    print("[H] 下拉選單拉開時說明氣泡照跳、選單不能被關掉、氣泡不蓋住選項（#62，真視窗：設定視窗每一個下拉選單、兩種模式工具列）")
    import re
    import tempfile

    from PySide6.QtCore import QEvent, QObject, QPoint, QPointF, Qt
    from PySide6.QtGui import QHelpEvent
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication, QComboBox, QScrollArea, QStackedWidget, QTabWidget

    from app import config as cfg_mod
    from app import hotkeys as hk
    from app import ui_overlay as uo

    app = QApplication.instance()
    tmp = tempfile.mkdtemp()
    cfg_mod.USER_DATA_DIR, cfg_mod.CONFIG_PATH = Path(tmp), Path(tmp) / "config.json"

    def pump(s=0.2):
        e = time.time() + s
        while time.time() < e:
            app.processEvents()
            time.sleep(0.01)

    dlg = uo.SettingsDialog(cfg_mod.AppConfig())
    dlg.show()
    pump(0.6)
    filt = dlg.findChildren(uo._SettingsTipFilter)[0]
    tried, no_tip, closed, covers, no_open, stays, not_above, downs = [], [], [], [], [], [], [], []
    buried, owned = [], []  # v3.43（#69）

    import ctypes
    u32 = ctypes.windll.user32
    u32.GetWindow.restype = ctypes.c_void_p
    u32.GetWindow.argtypes = [ctypes.c_void_p, ctypes.c_uint]
    u32.GetTopWindow.restype = ctypes.c_void_p
    u32.GetTopWindow.argtypes = [ctypes.c_void_p]

    def z_above(a: int, b: int):
        """真的 Windows 視窗上下順序（螢幕鎖著也讀得到）：a 在 b 上面？"""
        h, order = u32.GetTopWindow(None), []
        while h:
            order.append(int(h))
            h = u32.GetWindow(h, 2)  # GW_HWNDNEXT
        return order.index(a) < order.index(b) if a in order and b in order else None

    def try_visible():
        for c in dlg.findChildren(QComboBox):
            if not c.isVisible() or not c.isEnabled() or c.count() == 0 or id(c) in seen:
                continue
            seen.add(id(c))
            for sa in dlg.findChildren(QScrollArea):
                if sa.isAncestorOf(c):
                    sa.ensureWidgetVisible(c)
            for _ in range(3):  # 上一個選單剛收起來時，Qt 會忽略緊接著的拉開
                c.showPopup()
                pump(0.25)
                if c.view().isVisible():
                    break
            if not c.view().isVisible():
                no_open.append(c.currentText()[:16])
                continue
            name = c.currentText()[:16]
            vp = c.view().viewport()
            active0 = QApplication.activeWindow()
            # 滑鼠停在拉開的清單上：Qt 送提示事件（真的滑鼠停 0.7 秒時就是這個）
            QApplication.sendEvent(vp, QHelpEvent(QEvent.Type.ToolTip, QPoint(10, 8), vp.mapToGlobal(QPoint(10, 8))))
            pump(0.35)
            tried.append(c)
            if not c.toolTip().strip():
                pass  # 沒有說明的選單本來就不跳
            elif not filt._popup.isVisible():
                no_tip.append(name)
            elif filt._popup.frameGeometry().intersects(c.view().window().frameGeometry()):
                covers.append(name)
            else:
                box_top = c.mapToGlobal(QPoint(0, 0)).y()
                lst = c.view().window().frameGeometry()
                if lst.top() >= box_top + c.height() // 2:
                    downs.append(name)
                    if filt._popup.frameGeometry().bottom() > box_top:
                        not_above.append(name)  # 使用者指定：往下開 → 氣泡在下拉框上方
            if not c.view().isVisible() or QApplication.activeWindow() is not active0:
                closed.append(name)
            if filt._popup.isVisible():
                # #69：Qt 說清單開著不算數；要看 Windows 的視窗順序：清單要在設定視窗上面（沒被蓋住）、氣泡在最上面
                lh, dh, bh = int(c.view().window().winId()), int(dlg.winId()), int(filt._popup.winId())
                if z_above(lh, dh) is not True or z_above(bh, lh) is not True:
                    buried.append(name)
                if u32.GetWindow(bh, 4):  # GW_OWNER
                    owned.append(name)
            c.hidePopup()
            pump(0.15)
            if filt._popup.isVisible():
                stays.append(name)
            filt.hide_popup()
            pump(0.1)

    seen: set = set()
    try_visible()
    for tw in dlg.findChildren(QTabWidget):
        for i in range(tw.count()):
            tw.setCurrentIndex(i)
            pump(0.2)
            try_visible()
    for sw in dlg.findChildren(QStackedWidget):
        for i in range(sw.count()):
            sw.setCurrentIndex(i)
            pump(0.2)
            try_visible()
    # 看得到、可用、有選項的下拉選單（各分頁加起來）每一個都要拉得開、都試過
    check("設定視窗：每一個下拉選單都拉開試過", len(tried) >= 8 and not no_open, (len(tried), no_open))
    check("設定視窗：選單拉開時，滑鼠停在清單上 → 說明氣泡照樣跳出來（告訴使用者怎麼選）", not no_tip, no_tip)
    check("設定視窗：氣泡跳出來時選單還開著、焦點沒有被搶走（不會把選單關掉）", not closed, closed)
    check("設定視窗：氣泡不蓋住任何一個選項", not covers, covers)
    check("設定視窗：氣泡跳出來後，Windows 視窗順序裡清單仍在設定視窗上面、沒被蓋住（#69；只看 Qt 的 isVisible 抓不到）",
          not buried, buried)
    check("設定視窗：說明氣泡沒有擁有者視窗（被擁有的視窗放最上層會把設定視窗一起搬上來蓋住清單，#69）", not owned, owned)
    check("設定視窗：選單往下開 → 氣泡在下拉框的上方", downs and not not_above, (len(downs), not_above))
    check("設定視窗：選單收起來，氣泡跟著收", not stays, stays)
    c0 = tried[0] if tried else None
    if c0 is not None:
        QApplication.sendEvent(c0, QHelpEvent(QEvent.Type.ToolTip, QPoint(5, 5), c0.mapToGlobal(QPoint(5, 5))))
        pump(0.2)
        check("設定視窗：選單沒拉開時，說明氣泡照常跳在滑鼠旁邊", filt._popup.isVisible())
        filt.hide_popup()
    src = (ROOT / "app" / "ui_overlay.py").read_text(encoding="utf-8")
    m = re.search(r"def show_tip\(.*?\n    def |def show_tip\(.*?(?=\nclass )", src, re.S)
    check("說明氣泡不呼叫 raise_()（Windows 上會變成作用中視窗、把拉開的選單收掉）", m is not None and "raise_()" not in m.group(0))
    dlg.hide()
    dlg.deleteLater()
    pump(0.2)

    # 主視窗工具列（QML）：選單拉開、滑鼠停著（說明氣泡要跳的時間過了）→ 選單還開著
    for cinema in (False, True):
        mode = "電影模式" if cinema else "一般模式"
        cfg = cfg_mod.AppConfig()
        cfg.wizard_done = True
        cfg.subtitle_mode = cinema
        cfg.sub_tb_show_audio_source = cfg.sub_tb_show_langs = True
        cfg.hotkeys = {a: "" for a in hk.DEFAULT_HOTKEYS}
        engine, bridge = uo.create_overlay_engine(app, cfg)
        win = engine.rootObjects()[0]
        bridge.set_ready_state(True)
        win.show()
        pump(0.6)
        if cinema:
            QTest.mouseMove(win, QPoint(30, 12))
            pump(0.6)
        stack, combos = [win.contentItem()], []
        while stack:
            n = stack.pop()
            stack.extend(n.childItems())
            if n.inherits("QQuickComboBox") and n.property("visible") and n.width() > 4:
                combos.append(n)
        ok = []
        for c in combos[:3]:
            ctr = c.mapToScene(QPointF(c.width() / 2, c.height() / 2))
            pt = QPoint(int(ctr.x()), int(ctr.y()))
            QTest.mouseMove(win, pt)
            QTest.mouseClick(win, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, pt)
            pump(0.3)
            pop = c.findChild(QObject, "scPopup")
            opened = bool(pop and pop.property("opened"))
            QTest.mouseMove(win, QPoint(pt.x() + 1, pt.y()))
            pump(0.8)  # 說明氣泡平常 0.42 秒後跳
            still = bool(pop and pop.property("opened"))
            if pop and pop.property("opened"):
                pop.close()
            pump(0.3)
            ok.append((opened, still))
        check(f"{mode}：工具列下拉選單拉開、滑鼠停著過了氣泡時間 → 選單還開著", ok and all(o[0] and o[1] for o in ok), ok)
        bridge.cleanup()
        win.hide()
        engine.deleteLater()
        pump(0.2)


def section_i_speedups():
    """I 三項提速（v3.37，使用者同意排進這一版；每一項都不能改變定稿的內容，也不能多顯示沒有人講的字，鐵則 U34）。
    ① 原文一出來就上畫面，不等預翻譯；② 句尾預先辨識：停頓 0.3 秒先辨識（跟定稿完全同一份音訊），停滿才顯示；
    ③ 譯文邊翻邊顯示：3.33 已做（CPU 上的 AI 離線翻譯），見 test_333。"""
    print("[I] 三項提速：原文不等預翻譯、句尾預先辨識（假的辨識與翻譯引擎、真的切句與管線）")
    import threading

    import app.config as cfg_mod
    from app import pipeline as pl
    from app import vad_asr
    from app.config import AppConfig
    from app.vad_asr import SegmentedEvent, UtteranceSegmenter

    # ---- 切句：預先辨識那份音訊跟定稿那份一模一樣 ----
    class FakeVad:
        def __init__(self, probs):
            self.probs = list(probs)

        def prob(self, _frame):
            return self.probs.pop(0) if self.probs else 0.0

    def run_seg(pattern, prefinal=True):
        cfg = AppConfig(enable_speaker_diarization=False, speaker_change_split=False, asr_provider="local_whisper")
        seg = UtteranceSegmenter(cfg)
        seg.prefinal = prefinal
        seg._vad = FakeVad(pattern)
        rng = np.random.default_rng(7)
        evs = []
        for i, _p in enumerate(pattern):
            evs += [(i, e) for e in seg.push_frame(rng.standard_normal(512).astype(np.float32) * 0.1, ts=1000.0 + i * 0.032)]
        return evs

    pat = [0.9] * 40 + [0.0] * 30
    evs = run_seg(pat)
    spec = [(i, e) for i, e in evs if getattr(e, "speculative", False)]
    fin = [(i, e) for i, e in evs if e.is_final and not getattr(e, "speculative", False)]
    check("停頓 0.3 秒：先送一份預先辨識（只有一份）", len(spec) == 1 and spec[0][0] == 39 + vad_asr.prefinal_frames(),
          [(i, len(e.audio)) for i, e in spec])
    check("停滿 0.75 秒才定稿（時間沒有變）", len(fin) == 1 and fin[0][0] == 39 + 23, [i for i, _e in fin])
    check("預先辨識的音訊跟定稿的音訊一模一樣（所以辨識結果一樣，不是猜的）",
          spec and fin and np.array_equal(spec[0][1].audio, fin[0][1].audio) and spec[0][1].voiced_s == fin[0][1].voiced_s
          and spec[0][1].utterance_id == fin[0][1].utterance_id)
    pat2 = [0.9] * 40 + [0.0] * 12 + [0.9] * 30 + [0.0] * 30
    evs2 = run_seg(pat2)
    spec2 = [e for _i, e in evs2 if getattr(e, "speculative", False)]
    fin2 = [e for _i, e in evs2 if e.is_final and not getattr(e, "speculative", False)]
    after = [e for i, e in evs2 if not e.is_final and 52 <= i < 82]
    check("停頓後又講話：定稿那份比預先辨識的長（預先辨識那份作廢）",
          len(spec2) == 2 and len(fin2) == 1 and len(fin2[0].audio) > len(spec2[0].audio) and np.array_equal(spec2[1].audio, fin2[0].audio),
          (len(spec2), [len(e.audio) for e in spec2], [len(e.audio) for e in fin2]))
    check("又講話之後的暫時結果帶著「句尾靜音不到 0.3 秒」（管線靠這個把預先辨識作廢）",
          after and all(e.tail_silence < vad_asr.prefinal_frames() for e in after), [e.tail_silence for e in after])
    evs3 = run_seg(pat, prefinal=False)
    check("關掉（3.36 的做法）：沒有預先辨識，定稿一樣", not any(getattr(e, "speculative", False) for _i, e in evs3)
          and np.array_equal([e for _i, e in evs3 if e.is_final][0].audio, fin[0][1].audio))
    cfg_c = AppConfig(enable_speaker_diarization=False, speaker_change_split=False, asr_provider="openai_compatible_stt")
    seg_c = UtteranceSegmenter(cfg_c)
    seg_c.prefinal = True
    seg_c._vad = FakeVad(pat)
    out_c = []
    for _ in pat:
        out_c += seg_c.push_frame(np.zeros(512, np.float32), ts=1.0)
    check("雲端辨識不做預先辨識（按次計費、每分鐘有上限）", not any(getattr(e, "speculative", False) for e in out_c))

    # ---- 管線 ----
    from PySide6.QtCore import Qt

    saved_dir = (cfg_mod.USER_DATA_DIR, cfg_mod.CONFIG_PATH)
    import test_332 as t332  # 會等「取消」的假 AI 離線翻譯

    cfg_mod.USER_DATA_DIR, cfg_mod.CONFIG_PATH = saved_dir
    tr_mod = t332.tr_mod
    real_shared = tr_mod.learning.shared
    tr_mod.learning.shared = lambda: t332.FakeMem()
    pl_shared = pl.learning.shared
    pl.learning.shared = lambda: t332.FakeMem()

    def build(preview_s=0.3, final_s=0.3, two_way=False):
        cfg = AppConfig(translator_provider="auto_best", progressive_commit=True, translate_interim=False, target_language="zh-TW",
                        source_language="en", asr_provider="local_whisper")
        cfg.glossary = {}
        pipe = pl.TranslationPipeline(cfg)
        mgr = t332.WaitingMgr(preview_s, final_s)
        tr = t332.LiveTranslator(cfg, offline_mgr=mgr)
        tr._resolve_endpoint = lambda c: ("offline", "", "", "offline")
        pipe._translator = tr
        script = {"text": "", "calls": []}

        def fake_transcribe(audio, is_final=False, language=None, voiced_s=-1.0, **k):
            script["calls"].append((len(audio), is_final, k.get("record", True)))
            return script["text"], "en"

        pipe._asr.transcribe = fake_transcribe
        pipe._resolve_speaker = lambda ev, text, commit=True: ("spk_1", "A", "#fff")
        pipe._channel_speaker = lambda ch: ("spk_1", "A", "#fff")
        pipe._append_transcript_file = lambda item: None
        got: list = []
        pipe.subtitle_ready.connect(lambda it: got.append((time.monotonic(), it)), Qt.ConnectionType.DirectConnection)
        pipe._stop_event.clear()
        threads = [threading.Thread(target=pipe._final_translator_worker, daemon=True),
                   threading.Thread(target=pipe._interim_translator_worker, daemon=True)]
        for t in threads:
            t.start()

        def say(text, final=False, n=16000, spec=False, utt=1, tail=0):
            script["text"] = text
            ev = SegmentedEvent(utt, np.zeros(n, np.float32), final or spec, 0.0, 1.0, speculative=spec, tail_silence=tail)
            pipe._handle_event("peer", ev, two_way, False)

        def close():
            pipe._stop_event.set()
            pipe._interim_event.set()
            for t in threads:
                t.join(timeout=2)

        return pipe, mgr, got, say, close, script

    def wait_for(fn, s):
        end = time.monotonic() + s
        while time.monotonic() < end:
            if fn():
                return True
            time.sleep(0.01)
        return fn()

    saved = (pl.ORIGINAL_FIRST, pl.PREFINAL_ASR, getattr(pl, "PREFINAL_PREVIEW", None))
    # v3.41 起預先辨識的譯文可以先當橘字（PREFINAL_PREVIEW，test_341 B）；這一段量的是 3.37 的約定（預先辨識本身不動畫面）
    pl.PREFINAL_PREVIEW = False
    try:
        # ② 預先辨識被定稿採用：不再辨識一次、翻譯也沿用，定稿一到就有譯文
        pl.ORIGINAL_FIRST, pl.PREFINAL_ASR = True, True
        pipe, mgr, got, say, close, script = build()
        try:
            say("Good morning everyone")
            time.sleep(0.05)
            n_before = len(got)
            say("Good morning everyone, thanks for coming.", n=24000, spec=True)
            check("預先辨識：辨識一次、不記進「最近幾句」（那句可能還沒講完）", script["calls"][-1] == (24000, True, False), script["calls"][-1])
            ok = wait_for(lambda: any(r["interim"] and r["t1"] for r in mgr.recs), 1.0)
            check("預先辨識：那句先送翻譯（免費翻譯引擎）", ok and mgr.recs[-1]["text"] == "Good morning everyone, thanks for coming.", mgr.recs)
            check("預先辨識：畫面上什麼都沒變（停滿才顯示）", len(got) == n_before, [it.original for _t, it in got[n_before:]])
            calls0, recs0 = len(script["calls"]), len(mgr.recs)
            t_fin = time.monotonic()
            say("THIS TEXT MUST NOT BE USED", final=True, n=24000)
            ok = wait_for(lambda: any(it.is_final for _t, it in got), 1.0)
            fin_items = [(t, it) for t, it in got if it.is_final]
            check("定稿（同一份音訊）：直接用預先辨識的結果，不再辨識", ok and len(script["calls"]) == calls0
                  and fin_items[0][1].original == "Good morning everyone, thanks for coming.", (script["calls"][calls0:], fin_items and fin_items[0][1].original))
            check("定稿：翻譯沿用先翻好的（不再翻一次），定稿一到 0.1 秒內就有譯文",
                  fin_items and len(mgr.recs) == recs0 and fin_items[0][1].translation == "〔Good morning everyone, thanks for coming.〕"
                  and fin_items[0][0] - t_fin < 0.1, (len(mgr.recs) - recs0, fin_items and fin_items[0][0] - t_fin))
            check("計數：跑了 1 次、用了 1 次、先翻 1 次", (pipe.prefinal_runs, pipe.prefinal_used, pipe.prefinal_trans) == (1, 1, 1),
                  (pipe.prefinal_runs, pipe.prefinal_used, pipe.prefinal_trans))
        finally:
            close()

        # ② 預先辨識之後又講話：作廢，定稿照常辨識
        pipe, mgr, got, say, close, script = build()
        try:
            say("We should")
            time.sleep(0.05)
            say("We should.", n=20000, spec=True)
            wait_for(lambda: all(r["t1"] for r in mgr.recs), 1.0)
            say("We should check the numbers", n=30000, tail=2)
            calls0 = len(script["calls"])
            say("We should check the numbers again.", final=True, n=40000)
            ok = wait_for(lambda: any(it.is_final for _t, it in got), 1.5)
            fin_items = [it for _t, it in got if it.is_final]
            check("又講話了：定稿照常辨識，用的是完整的那句", ok and len(script["calls"]) == calls0 + 1 and script["calls"][-1] == (40000, True, True)
                  and fin_items[0].original == "We should check the numbers again.", (script["calls"][calls0:], fin_items and fin_items[0].original))
            check("又講話了：預先辨識沒有被採用", pipe.prefinal_used == 0 and pipe.prefinal_runs == 1, (pipe.prefinal_runs, pipe.prefinal_used))
            check("又講話了：定稿的譯文是完整那句的", fin_items and fin_items[0].translation == "〔We should check the numbers again.〕",
                  fin_items and fin_items[0].translation)
        finally:
            close()

        # ② 雙向對話不先翻（麥克風那頭要先過防回音）；設定換了就不沿用
        pipe, mgr, got, say, close, script = build(two_way=True)
        try:
            pipe._echo.note_peer_text = lambda *a, **k: None
            say("Hello there")
            say("Hello there, nice to meet you.", n=20000, spec=True)
            time.sleep(0.3)
            check("雙向對話：預先辨識不先送翻譯", pipe.prefinal_trans == 0 and pipe.prefinal_runs == 1, (pipe.prefinal_runs, pipe.prefinal_trans))
        finally:
            close()
        pipe, mgr, got, say, close, script = build()
        try:
            say("Hello")
            say("Hello again.", n=20000, spec=True)
            wait_for(lambda: all(r["t1"] for r in mgr.recs), 1.0)
            pipe._cfg = AppConfig(**{**pipe._cfg.__dict__})  # 中間按了設定的確定（設定物件換了）
            calls0 = len(script["calls"])
            say("Hello again.", final=True, n=20000)
            check("設定換過：不沿用預先辨識，重新辨識", len(script["calls"]) == calls0 + 1 and pipe.prefinal_used == 0, script["calls"][calls0:])
        finally:
            close()

        # ① 原文不等預翻譯
        for first in (True, False):
            pl.ORIGINAL_FIRST, pl.PREFINAL_ASR = first, True
            pipe, mgr, got, say, close, script = build(preview_s=0.8)
            try:
                t0 = time.monotonic()
                say("Good morning to everyone, thank you for")
                wait_for(lambda g=got: any(it.original.startswith("Good morning to everyone, thank") for _t, it in g), 1.5)
                first_t = next((t for t, it in got if it.original.startswith("Good morning to everyone, thank")), None)
                if first:
                    check("① 原文一辨識出來 0.1 秒內就上畫面（預翻譯要 0.8 秒，不等它）", first_t is not None and first_t - t0 < 0.1,
                          first_t and first_t - t0)
                    time.sleep(0.2)
                    say("Good morning to everyone, thank you for joining us")  # 預翻譯還在翻的時候又多了字
                    ok = wait_for(lambda g=got: any(it.pending or it.translation for _t, it in g), 1.5)
                    with_tr = [it for _t, it in got if it.pending or it.translation]
                    check("① 預翻譯翻完補上橘字時，原文是最新的那次（不會退回舊的）",
                          ok and with_tr[0].original == "Good morning to everyone, thank you for joining us", with_tr and with_tr[0].original)
                    origs = [it.original for _t, it in got]
                    check("① 畫面上的原文只會變長、不會退回", all(len(b) >= len(a) for a, b in zip(origs, origs[1:])), origs)
                else:
                    check("對照（3.36 的做法）：原文要等預翻譯翻完才出現（≥ 0.7 秒）", first_t is not None and first_t - t0 >= 0.7,
                          first_t and first_t - t0)
            finally:
                close()
    finally:
        pl.ORIGINAL_FIRST, pl.PREFINAL_ASR = saved[0], saved[1]
        if saved[2] is not None:
            pl.PREFINAL_PREVIEW = saved[2]
        tr_mod.learning.shared = real_shared
        pl.learning.shared = pl_shared


def main():
    from PySide6.QtQuick import QQuickWindow, QSGRendererInterface
    from PySide6.QtWidgets import QApplication

    QApplication.instance() or QApplication(sys.argv)
    QQuickWindow.setGraphicsApi(QSGRendererInterface.GraphicsApi.Direct3D11)
    sys.path.insert(0, str(ROOT / "tests"))
    import qt_test_screen

    cursor_back = qt_test_screen.cursor_to_test_screen()  # v3.73：氣泡與對話框照游標所在的螢幕決定位置
    pick = os.environ.get("T337_SECTIONS", "")
    for section in (section_a_align, section_b_request, section_e_auto_clear, section_f_window_memory, section_g_select_and_dictionary, section_h_menu_vs_bubble, section_i_speedups, section_c_pipeline, section_d_real_material):
        if pick and section.__name__.split("_")[1] not in pick.split(","):
            continue
        try:
            section()
        except Exception as exc:  # 一段壞掉不要讓後面的都沒跑
            import traceback

            traceback.print_exc()
            check(f"{section.__name__} 跑得完", False, repr(exc))
    cursor_back()
    print("ALL_V337_PASSED" if OK else "V337_FAILED")
    sys.stdout.flush()
    quick_exit.end_process(0 if OK else 1)


if __name__ == "__main__":
    sys.exit(main())
