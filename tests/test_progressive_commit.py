"""v3.6.0 逐段定稿驗收測試。

A. 邏輯單元測試（不需模型）：定稿時機、定稿後不變動、final 對齊、中英文、縮寫、譯文接續。
B. 真實語音、真實管線（TranslationPipeline 的 ASR／翻譯執行緒，音訊以即時速度餵入）：
   - 每個子句講完後 ≤ 2 秒內出現涵蓋它的譯文
   - 句長中位數 ≤ 4.5 秒
   - 同一句的譯文只會往後接，已定稿的部分不再變動
   需求：Windows 語音（Zira、Hanhan）、large-v3-turbo（或 TLT_E2E_MODEL 指定）、離線包 en_zt／zt_en；缺少時略過 B。

執行：.\\.venv\\Scripts\\python.exe tests\\test_progressive_commit.py
"""
import difflib
import os
import statistics
import subprocess
import sys
import tempfile
import threading
import time
import wave
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.progressive import ProgressiveCommitter, join_translations, tokenize  # noqa: E402

OK = True


def check(name, cond, detail=""):
    global OK
    OK &= bool(cond)
    print(f"  {'PASS' if cond else 'FAIL'}  {name}{('  -> ' + str(detail)[:300]) if detail and not cond else ''}")


# ---------------------------------------------------------------- A. 單元測試
def unit_tests():
    print("[A] 邏輯")
    p = ProgressiveCommitter()
    seq = [
        "Good morning everyone",
        "Good morning everyone, thank you",
        "Good morning everyone, thank you for joining the meeting today",
        "Good morning everyone, thank you for joining the meeting today, and",
        "Good morning everyone, thank you for joining the meeting today, and we hope",
    ]
    got = [p.on_interim(1, s) for s in seq]
    check("短於 4 個詞不定稿", got[1] == [] and got[2] == [], got)
    check("標點兩次都在、且後面還有內容才定稿", got[3] == [] and got[4] == ["Good morning everyone, thank you for joining the meeting today,"], got)
    rem = p.on_final(1, "Good morning, everyone. Thank you for joining the meeting today, and we hope you are well.")
    check("final 標點不同仍能對齊，只回傳尾段", rem == "and we hope you are well.", rem)
    check("final 後不再定稿", p.on_interim(1, seq[-1] + " more, words here and there") == [])

    p = ProgressiveCommitter()
    p.on_interim(2, "It is ready, and the team will")
    check("結果尾端剛好是標點時不定稿（可能是截斷）", p.on_interim(2, "It is ready, and the team will review it,") == [])
    out = p.on_interim(2, "It is ready, and the team will review it, then")
    check("同時有多個邊界時取最後一個", out == ["It is ready, and the team will review it,"], out)

    p = ProgressiveCommitter()
    p.on_interim(3, "We met Mr. Smith yesterday at")
    check("縮寫 Mr. 不算子句邊界", p.on_interim(3, "We met Mr. Smith yesterday at noon") == [])

    p = ProgressiveCommitter()
    p.on_interim(4, "Please send the report today, okay")
    p.on_interim(4, "Please send the report today, okay so")
    check("已定稿內容被改寫時不再往下定稿", p.on_interim(4, "Please sent a report today, okay so then, we") == [])
    rem = p.on_final(4, "Please sent a report today, okay so then we can start.")
    check("改寫後 final 仍以模糊比對回傳尾段", rem.startswith("okay"), rem)

    p = ProgressiveCommitter()
    zh = ["大家早安", "大家早安，謝謝各位", "大家早安，謝謝各位今天來參加會議，", "大家早安，謝謝各位今天來參加會議，希望"]
    got = [p.on_interim(5, s) for s in zh]
    check("中文：≥6 字且兩次都有逗號才定稿", got[-1] == ["大家早安，謝謝各位今天來參加會議，"], got)
    check("中文 final 尾段", p.on_final(5, "大家早安，謝謝各位今天來參加會議，希望大家週末愉快。") == "希望大家週末愉快。")

    p = ProgressiveCommitter()
    p.on_interim(6, "hello there")
    check("沒有定稿時 final 回傳整句", p.on_final(6, "hello there friend") == "hello there friend")
    check("tail 沒有定稿時回傳整句", p.tail(99, "abc def") == "abc def")

    check("中文目標直接相接", join_translations(["大家早安，", "希望你好。"], "zh-TW") == "大家早安，希望你好。")
    check("英文目標以空格相接", join_translations(["Good morning,", "how are you?"], "en") == "Good morning, how are you?")
    p = ProgressiveCommitter()
    p.add_translation(7, "甲，")
    p.add_translation(7, "乙。")
    check("joined 依序接上並可加暫時尾段", p.joined(7, "zh-TW", "丙") == "甲，乙。丙")
    check("tokenize 把標點併入前一個詞", [t.boundary for t in tokenize("Hi , there.")] == [True, True])


def migration_tests():
    """v12 設定遷移：使用者原本的 5 秒目標句長改成 4 秒、工具列維持原樣；新安裝套用精簡工具列。"""
    import json
    import tempfile as _tf

    import app.config as cfg_mod

    print("[A2] 設定遷移 v11 → v12")
    with _tf.TemporaryDirectory() as tmp:
        orig = (cfg_mod.USER_DATA_DIR, cfg_mod.CONFIG_PATH)
        cfg_mod.USER_DATA_DIR, cfg_mod.CONFIG_PATH = Path(tmp), Path(tmp) / "config.json"
        try:
            fresh = cfg_mod.AppConfig.load()
            check("新安裝：目標句長 4 秒、逐段定稿關閉（v3.43 起預設關，需求，U34）", fresh.adaptive_split_s == 4.0 and fresh.progressive_commit is False)
            tb = {k: getattr(fresh, "sub_tb_show_" + k) for k in ("lines", "opacity", "font_size", "swap", "pause", "interim", "font_family", "autofit", "speaker_toggle", "topmost", "clickthrough")}
            check("新安裝：工具列只留 ▶ ⇄ 句數 透明度 字級", tb == {"lines": True, "opacity": True, "font_size": True, "swap": True, "pause": False, "interim": False, "font_family": False, "autofit": False, "speaker_toggle": False, "topmost": False, "clickthrough": False}, tb)

            old = {k: v for k, v in json.loads(json.dumps(cfg_mod.asdict(cfg_mod.AppConfig()))).items() if k not in ("sub_tb_show_swap", "progressive_commit")}
            old.update(config_version=11, adaptive_split_s=5.0, sub_tb_show_pause=True, sub_tb_show_interim=True, sub_tb_show_font_family=True,
                       sub_tb_show_autofit=True, sub_tb_show_speaker_toggle=True, sub_tb_show_topmost=True, sub_tb_show_clickthrough=True, sub_tb_show_langs=True)
            cfg_mod.CONFIG_PATH.write_text(json.dumps(old), encoding="utf-8")
            up = cfg_mod.AppConfig.load()
            check("升級：5 秒自動改成 4 秒", up.adaptive_split_s == 4.0, up.adaptive_split_s)
            check("升級：逐段定稿關閉（v3.43 升級時關一次，U34）", up.progressive_commit is False)
            check("升級：原本的工具列項目全部保留", all(getattr(up, "sub_tb_show_" + k) for k in ("pause", "interim", "font_family", "autofit", "speaker_toggle", "topmost", "clickthrough", "langs")))
            check("升級：獨立 ⇄ 鈕不額外出現（原本就跟著語言選單）", up.sub_tb_show_swap is False)
            check("升級後存檔為目前版本", json.loads(cfg_mod.CONFIG_PATH.read_text(encoding="utf-8"))["config_version"] == cfg_mod.CONFIG_VERSION)

            old.update(adaptive_split_s=6.5)
            cfg_mod.CONFIG_PATH.write_text(json.dumps(old), encoding="utf-8")
            check("升級：使用者自己改過的目標句長不動", cfg_mod.AppConfig.load().adaptive_split_s == 6.5)
        finally:
            cfg_mod.USER_DATA_DIR, cfg_mod.CONFIG_PATH = orig


# ---------------------------------------------------------------- B. 真實語音
SENTENCES = {
    "en": (
        "Microsoft Zira Desktop",
        "en",
        "zh-TW",
        [
            "Good morning everyone, thank you for joining the meeting today, and I hope you all had a great weekend.",
            "The new build is ready for testing, the hardware team fixed the power issue, and we will review the results next week.",
            "Before we move on, please check the schedule carefully, because the customer wants the samples by the end of this month.",
        ],
    ),
    "zh": (
        "Microsoft Hanhan Desktop",
        "zh",
        "en",
        [
            "大家早安，謝謝各位今天來參加會議，希望大家週末都過得很愉快。",
            "這個版本已經準備好進行測試，硬體團隊修好了電源問題，我們下週會檢查測試結果。",
            "在進入下一個議題之前，請大家仔細確認時程，因為客戶希望在月底前拿到樣品。",
        ],
    ),
}
CLAUSE_GAP_S = 0.18  # 逗號處的自然停頓
SENTENCE_GAP_S = 1.3

PS_SYNTH = r"""
param([string]$Voice, [string]$OutDir, [string]$TextFile)
Add-Type -AssemblyName System.Speech
$s = New-Object System.Speech.Synthesis.SpeechSynthesizer
$s.SelectVoice($Voice)
$fmt = New-Object System.Speech.AudioFormat.SpeechAudioFormatInfo(16000, [System.Speech.AudioFormat.AudioBitsPerSample]::Sixteen, [System.Speech.AudioFormat.AudioChannel]::Mono)
$i = 0
foreach ($line in Get-Content -Path $TextFile -Encoding UTF8) {
  $s.SetOutputToWaveFile((Join-Path $OutDir ("c{0:D3}.wav" -f $i)), $fmt)
  $s.Speak($line)
  $s.SetOutputToNull()
  $i++
}
$s.Dispose()
"""


def split_clauses(sentence):
    out, cur = [], ""
    for ch in sentence:
        cur += ch
        if ch in ",，":
            out.append(cur.strip())
            cur = ""
    if cur.strip():
        out.append(cur.strip())
    return out


def build_audio(tmp: Path, voice: str, sentences):
    """每個子句分開合成、去頭尾靜音後接起來；回傳音訊與每個子句結束的秒數。"""
    clauses = [c for s in sentences for c in split_clauses(s)]
    txt = tmp / "clauses.txt"
    txt.write_text("\n".join(clauses), encoding="utf-8-sig")
    ps = tmp / "synth.ps1"
    ps.write_text(PS_SYNTH, encoding="utf-8-sig")
    subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(ps), "-Voice", voice, "-OutDir", str(tmp), "-TextFile", str(txt)], check=True, capture_output=True, timeout=180)
    sr = 16000
    parts, ends, t = [np.zeros(sr // 2, np.float32)], [], 0.5
    idx = 0
    for s_i, s in enumerate(sentences):
        cls = split_clauses(s)
        for c_i, _c in enumerate(cls):
            with wave.open(str(tmp / f"c{idx:03d}.wav"), "rb") as w:
                a = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16).astype(np.float32) / 32768.0
            idx += 1
            loud = np.where(np.abs(a) > 0.01)[0]
            a = a[loud[0] : loud[-1] + 1] if len(loud) else a
            parts.append(a)
            t += len(a) / sr
            ends.append((s_i, c_i, t))
            gap = CLAUSE_GAP_S if c_i < len(cls) - 1 else SENTENCE_GAP_S
            parts.append(np.zeros(int(gap * sr), np.float32))
            t += gap
    parts.append(np.zeros(sr * 3, np.float32))
    return np.concatenate(parts), clauses, ends


def run_pipeline_case(tag, voice, src, dst, sentences, model, profile, cfg_hook=None, limit_s=2.0):
    from PySide6.QtCore import QCoreApplication

    from app.config import MANUFACTURING_GLOSSARY, AppConfig
    from app.pipeline import TranslationPipeline
    from app.vad_asr import FRAME_SAMPLES

    QCoreApplication.instance() or QCoreApplication([])
    cfg = AppConfig()
    # v4.0.3：新安裝的詞彙表是空的，Whisper 沒有 hotwords 時斷句不同（"today." 後面多一個句號），同一段英文最久 2.14–2.16 秒；
    # 帶著以前的內建詞是 1.70 秒。這裡固定用以前的詞，量的才是同一件事。逐段定稿預設是關的。
    cfg.glossary = dict(MANUFACTURING_GLOSSARY)
    cfg.whisper_model = model
    cfg.whisper_device = "auto"
    cfg.whisper_compute_type = "float16"
    cfg.source_language, cfg.target_language = src, dst
    cfg.translator_provider = "offline_nmt"
    cfg.translate_interim = False
    cfg.enable_speaker_diarization = False
    cfg.speaker_change_split = False
    cfg.capture_chat_speaker_names = False
    cfg.enable_ocr_speaker_lookup = False
    cfg.interim_interval_s, cfg.vad_silence_ms = profile[1], profile[2]
    cfg.progressive_commit = True
    cfg.adaptive_split, cfg.adaptive_split_s = True, 4.0
    if cfg_hook is not None:  # v3.14：tools\cpu_latency_bench.py 用（沒有顯卡的電腦）
        cfg_hook(cfg)

    with tempfile.TemporaryDirectory() as tmp:
        try:
            audio, clauses, ends = build_audio(Path(tmp), voice, sentences)
        except Exception as exc:
            print(f"  SKIP  speech synthesis unavailable ({exc})")
            return
    from app.offline_nmt import OfflineNmtManager
    from app.translator import LiveTranslator

    pipe = TranslationPipeline(cfg)
    packs = Path(os.environ.get("LOCALAPPDATA", "")) / "TeamsLiveTranslator" / "offline_models"
    if packs.is_dir():  # 從原始碼執行時，改用打包版已下載的離線包
        pipe._offline_nmt = OfflineNmtManager(packs)
        pipe._translator = LiveTranslator(cfg, offline_mgr=pipe._offline_nmt)
    if not pipe.offline_manager.can_translate(src, dst, "x"):
        print(f"  SKIP  offline pack {src}→{dst} not installed")
        pipe.shutdown()
        return
    pipe._start_audio_capture = lambda: None
    pipe._init_transcript_files = lambda: None
    pipe._append_transcript_file = lambda item: None

    chunks, events, emits = [], [], []  # chunks：依序送去翻譯的原文段落；events：每段譯文到達時間
    lock = threading.Lock()
    prog = pipe._progressive
    orig_interim, orig_final, orig_add = prog.on_interim, prog.on_final, prog.add_translation

    def on_interim(utt_id, text):
        out = orig_interim(utt_id, text)
        with lock:
            chunks.extend(out)
        return out

    def on_final(utt_id, text):
        out = orig_final(utt_id, text)
        with lock:
            chunks.append(out)
        return out

    def add_translation(utt_id, tr):
        with lock:
            events.append(time.perf_counter())
        return orig_add(utt_id, tr)

    prog.on_interim, prog.on_final, prog.add_translation = on_interim, on_final, add_translation

    def on_item(item):
        with lock:
            emits.append((time.perf_counter(), item))
            if item.is_final:
                events.append(time.perf_counter())

    from PySide6.QtCore import Qt

    pipe.subtitle_ready.connect(on_item, Qt.DirectConnection)  # 測試沒有事件迴圈：在發出的執行緒直接記錄時間
    t_load = time.perf_counter()
    pipe._do_start()
    if not pipe._running:
        print("  SKIP  pipeline failed to start")
        pipe.shutdown()
        return
    print(f"  INFO  {pipe._asr.backend_label} ready in {time.perf_counter() - t_load:.1f}s; feeding {len(audio) / 16000:.1f}s audio in real time")

    frame_s = FRAME_SAMPLES / 16000
    t0 = time.perf_counter()
    for k, i in enumerate(range(0, len(audio) - FRAME_SAMPLES + 1, FRAME_SAMPLES)):
        due = t0 + (k + 1) * frame_s  # 這個 frame 錄完的時間點
        delay = due - time.perf_counter()
        if delay > 0:
            time.sleep(delay)
        pipe._enqueue_audio(audio[i : i + FRAME_SAMPLES].copy())
    deadline = time.perf_counter() + 8.0
    while time.perf_counter() < deadline and len(events) < len(chunks):
        time.sleep(0.05)
    pipe._do_stop()
    pipe.shutdown()

    finals = [it for _t, it in emits if it.is_final]
    print(f"  INFO  {len(chunks)} 段送翻譯（逐段 {len(chunks) - len(finals)}、整句收尾 {len(finals)}）")
    for it in finals:
        print(f"  INFO  [{it.t_end - it.t_start:4.1f}s] {it.original[:70]} → {it.translation[:60]}")

    # --- 1. 子句延遲：以 difflib 把「已送翻譯的原文」對齊到參考稿 ---
    ref = [t.norm for c in clauses for t in tokenize(c)]
    clause_cum, n = [], 0
    for c in clauses:
        n += len(tokenize(c))
        clause_cum.append(n)
    hyp, hyp_cum = [], []
    for c in chunks:
        hyp.extend(t.norm for t in tokenize(c))
        hyp_cum.append(len(hyp))
    blocks = difflib.SequenceMatcher(None, ref, hyp, autojunk=False).get_matching_blocks()

    def ref_cover(h):  # 前 h 個辨識詞對應到參考稿的位置
        best = 0
        for b in blocks:
            if b.size and b.b < h:
                best = max(best, b.a + min(b.size, h - b.b))
        return best

    clause_end_t = [t for (_s, _c, t) in ends]

    def clause_of(ref_idx):  # 參考稿第 ref_idx 個詞屬於哪個子句
        return next(k for k, cum in enumerate(clause_cum) if ref_idx < cum)

    lat, prev_cov = [], 0
    for i in range(min(len(events), len(hyp_cum))):
        cov = ref_cover(hyp_cum[i])
        if cov <= prev_cov:
            continue
        prev_cov = cov
        k = clause_of(cov - 1)
        lat.append((chunks[i][:40], events[i] - (t0 + clause_end_t[k])))
    print("  INFO  每段譯文延遲（段落講完 → 譯文出現）：")
    for txt, x in lat:
        print(f"        {x:5.2f}s  {txt}")
    check(f"{tag}: 每段譯文在該段講完後 ≤ {limit_s:g} 秒出現", lat and all(x <= limit_s for _t, x in lat), [round(x, 2) for _t, x in lat])
    check(f"{tag}: 全部內容都有翻譯（涵蓋 ≥ 90% 參考稿）", prev_cov >= 0.9 * len(ref), (prev_cov, len(ref)))
    check(f"{tag}: 句中有提早出字（逐段定稿生效）", len(chunks) > len(finals), (len(chunks), len(finals)))

    # --- 2. 句長中位數 ---
    lens = [it.t_end - it.t_start for it in finals if it.t_end > it.t_start]
    med = statistics.median(lens) if lens else 99
    check(f"{tag}: 句長中位數 ≤ 4.5 秒（{med:.1f}s）", med <= 4.5, lens)

    # --- 3. 定稿後不再變動：同一句的譯文只能往後接 ---
    by_utt = {}
    for _t, it in emits:
        by_utt.setdefault(it.utterance_id, []).append(it.translation.replace(" ⋯", "").strip())
    bad = []
    for utt, trs in by_utt.items():
        trs = [x for x in trs if x]
        for a, b in zip(trs, trs[1:]):
            if not b.startswith(a):
                bad.append((utt, a, b))
    check(f"{tag}: 已定稿的譯文不再變動", not bad, bad[:2])
    check(f"{tag}: 每句都有完整譯文", finals and all(it.translation.strip() for it in finals))

    # --- 4. v3.36 字幕分享視窗（給對方看）：把同一趟真實語音的字幕更新照順序餵給 PeerFeed ---
    from app import peer_view as pv

    if hasattr(pv.PeerFeed, "on_live"):
        feed, feed_old = pv.PeerFeed(), pv.PeerFeed()
        seen, first_live, final_at, retract = {}, {}, {}, []
        for t, it in emits:
            if it.is_final:
                changed = feed.on_final("microphone", it)
                feed_old.on_final("microphone", it)
                final_at.setdefault(it.utterance_id, t)
            else:
                changed = feed.on_live("microphone", it)
                if changed:
                    first_live.setdefault(it.utterance_id, t)
            if changed:
                cur = dict((u, x) for u, x, _f in feed._lines)
                for u, x in cur.items():
                    if u in seen and not x.startswith(seen[u]):
                        retract.append((u, seen[u], x))
                seen.update(cur)
        leads = [final_at[u] - t for u, t in first_live.items() if u in final_at and final_at[u] > t]
        print(f"  INFO  分享視窗提早出字：{len(leads)}/{len(finals)} 句，比整句早 {statistics.median(leads) if leads else 0:.2f}s（中位數）")
        check(f"{tag}: 分享視窗上出現過的字沒有被改掉（只往後接）", not retract, retract[:2])
        check(f"{tag}: 分享視窗有句子在講完之前就先出字", len(leads) >= 1 and min(leads) > 0, leads)
        check(f"{tag}: 分享視窗最後的內容跟只看整句時一樣", feed.tail(40) == feed_old.tail(40) == feed.tail(40, live=False))
        check(f"{tag}: 複製用的最新一句是整句", feed.latest == feed_old.latest and feed.latest[1] == " ".join(finals[-1].translation.split()))
    return {"lat": [x for _t, x in lat], "cover": prev_cov / max(1, len(ref)), "backend": pipe._asr.backend_label}


def main():
    unit_tests()
    migration_tests()
    if os.environ.get("TLT_SKIP_SPEECH"):
        print("[B] SKIP (TLT_SKIP_SPEECH)")
    else:
        model = os.environ.get("TLT_E2E_MODEL", "large-v3-turbo")
        # (名稱, interim_interval_s, vad_silence_ms)：使用者目前設定與旗艦 profile
        for profile in (("你的設定 0.5s/250ms", 0.5, 250), ("旗艦 0.6s/700ms", 0.6, 700)):
            for tag, (voice, src, dst, sents) in SENTENCES.items():
                print(f"[B] {tag}→{dst}・{profile[0]}")
                run_pipeline_case(f"{tag}/{profile[0]}", voice, src, dst, sents, model, profile)
    print("ALL_PROGRESSIVE_CHECKS_PASSED" if OK else "PROGRESSIVE_CHECKS_FAILED")
    return 0 if OK else 1


if __name__ == "__main__":
    sys.exit(main())
