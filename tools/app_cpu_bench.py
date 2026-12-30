"""整條流程的 CPU 用量量測（v3.31）：沒有 NVIDIA 的電腦上，辨識搬到內顯之後還有誰在吃 CPU。

執行：.\\.venv\\Scripts\\python.exe tools\\app_cpu_bench.py [--cores 8] [--seconds 150] [--only igpu:hymt:on ...]
- 真人多人會議錄音（AMI，公開資料）即時餵進完整管線（切句、辨識、語者分辨、翻譯），每個組合一個獨立子行程。
- --cores N：子行程（與它開的 llama-server）只能用前 N 個邏輯核心，執行緒分配也照「N 個邏輯核心、N/2 個實體核心、
  沒有 NVIDIA」的電腦（效能設定照 perf.recommend_profile 選）。單核速度還是這台的，所以是「核心數少」的模擬，不是慢 CPU。
- 組合寫成 辨識:翻譯:語者分辨：
    辨識      igpu（內顯加速包，base）｜cpu（faster-whisper base int8）
    翻譯      none（不翻譯，原文直接當譯文）｜hymt（AI 離線翻譯，llama.cpp CPU 版）｜argos（離線包）｜google（免費線上）
    語者分辨  on｜off
- 量：餵聲音那段時間裡，這個行程與子行程（llama-server）各用掉幾顆核心（cpu_times 的 user＋system ÷ 經過秒數），
  Python 執行緒逐一列出（其餘原生執行緒合成一列），講完到譯文定稿出現的時間。
- 沒有畫面（字幕視窗的繪圖不在裡面）；不錄任何人的聲音；結果寫 tests\\_artifacts\\app_cpu_<cores>.json。
- 本機 LLM 的網址指到沒人聽的埠（要量的是沒有架本機 LLM 的電腦）。
- --slow F（0.3–1）：把 CPU 調慢成原本的 F 倍（v3.32）。做法：主行程每 20 毫秒把子行程與它開的 llama-server 一起暫停
  (1−F)×20 毫秒再放行；在算的東西都慢成 1/F 倍、在等的（內顯、網路、計時）不受影響，跟「每顆核心比較慢的 CPU」一樣。
  不動系統的電源設定。AI 離線翻譯啟動時自己做的「試翻每句幾秒」也是在調慢的狀態下量的，會寫在結果裡
  （App 用這個數字判斷電腦是不是太慢；量測時不管多慢都照樣用 AI 離線翻譯，才量得到「如果還是用它會怎樣」）。
- v3.33「譯文出現的時間」：除了「講完到整句譯文定稿」，另外記每一句從講完到畫面上的譯文（白字＋橘字）達到最後定稿長度
  一半、八成的時間（visible_at）。定稿一邊翻一邊顯示（3.33）改善的是這個，不是整句定稿的時間。--no-stream＝3.32 的做法。
- v3.41「從句尾停頓算」：上面的「講完」是定稿送出的時間（已經又靜音 vad_silence_ms，預設 0.75 秒）。另外記每句最後一個
  有聲音的音框到：整句譯文定稿（voice_final）、畫面上的譯文達到八成（voice_vis80）、第一次有譯文（voice_first）的時間，
  依句長分組（短句：少於 4 個英文詞／6 個中文字；中：到 12 詞／20 字；長），這才是使用者感覺到的等待。
  --prefinal：打開句尾預先辨識（PREFINAL_ASR，預設關）對照；結果記預先辨識跑了幾次、定稿用上幾次。
- v3.51 半句：--half-hold 毫秒（0＝3.50 的做法）、--half-hold-all（不看字、停頓一律多等的對照）；結果記多等幾次（holds）、
  接回同一句幾次（hold_joins），每句記整句定稿時間（final_t）與最後有聲音的時間（ve），給 tools/half_sentence_bench.py pairs 用。
- 對照用的組合：辨識 cuda（這台平常的樣子：NVIDIA、large-v3-turbo，不限制核心）、翻譯 hymtgpu（安裝版的 AI 離線翻譯，NVIDIA）、
  hymtvk（AI 離線翻譯也放內顯，llama.cpp Vulkan 版）。
- AI 離線翻譯的 CPU 版程式用 tests\\_artifacts\\igpu_bench\\llama_cpu（3.28 量測時下載的 llama.cpp b12977 CPU 版），
  模型用使用者安裝版的；不會改安裝版的任何檔案。
"""
from __future__ import annotations

import argparse
import json
import os
import statistics
import subprocess
import sys
import threading
import time
import wave
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
SR = 16000
FRAME = 512
TAIL_S = 8.0  # 最後一格聲音之後再等這麼久（讓最後一句定稿、翻完），也算在量測時間裡
ART = ROOT / "tests" / "_artifacts"
LLAMA_CPU = ART / "igpu_bench" / "llama_cpu" / "llama-server.exe"
LLAMA_VK = ART / "igpu_bench" / "llama_vulkan" / "llama-server.exe"
DEFAULT_WAV = ART / "ami" / "EN2002a.Mix-Headset.wav"
DEFAULT_SPECS = ("cpu:hymt:on", "igpu:hymt:on", "igpu:argos:on", "igpu:google:on", "igpu:none:on", "igpu:none:off")
ASR_KINDS, MT_KINDS, SPK_KINDS = ("igpu", "cpu", "cuda"), ("none", "hymt", "argos", "google", "hymtgpu", "hymtvk", "lms"), ("on", "off")
LMS_URL = "http://127.0.0.1:1234/v1"  # v3.57：LM Studio 上已經載入的模型（不載入、不卸載任何模型）
HYMT_KINDS = ("hymt", "hymtgpu", "hymtvk")
THROTTLE_PERIOD_S = 0.02


def parse_spec(spec: str) -> tuple:
    parts = spec.split(":")
    if len(parts) != 3 or parts[0] not in ASR_KINDS or parts[1] not in MT_KINDS or parts[2] not in SPK_KINDS:
        raise ValueError(f"組合要寫成 辨識:翻譯:語者分辨，例如 igpu:hymt:on（收到 {spec!r}）")
    return parts[0], parts[1], parts[2]


def load_wav(path: Path, offset: float, seconds: float) -> np.ndarray:
    with wave.open(str(path), "rb") as w:
        if w.getframerate() != SR or w.getsampwidth() != 2:
            raise ValueError("要 16 kHz、16 bit 的 wav")
        ch = w.getnchannels()
        w.setpos(int(offset * SR))
        raw = w.readframes(int(seconds * SR))
    a = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
    return a.reshape(-1, ch).mean(axis=1) if ch > 1 else a


def cores_used(cpu_s: float, wall_s: float) -> float:
    return round(cpu_s / wall_s, 3) if wall_s > 0 else 0.0


def thread_table(before: dict, after: dict, names: dict, wall_s: float, top: int = 8) -> list:
    """每個執行緒在這段時間用掉幾顆核心。names：native id → Python 執行緒名稱；沒名字的原生執行緒合成一列。"""
    named, other = {}, 0.0
    for tid, cpu in after.items():
        d = cpu - before.get(tid, 0.0)
        if d <= 0:
            continue
        nm = names.get(tid)
        if nm:
            named[nm] = named.get(nm, 0.0) + d
        else:
            other += d
    rows = sorted(named.items(), key=lambda kv: -kv[1])[:top]
    out = [[nm, cores_used(c, wall_s)] for nm, c in rows if cores_used(c, wall_s) >= 0.001]
    if other > 0:
        out.append(["（模型運算的原生執行緒）", cores_used(other, wall_s)])
    return out


def visible_at(history: list, total: int, frac: float, fallback: float) -> float:
    """畫面上的譯文第一次達到最後長度的 frac 倍是什麼時候。history：[(時間, 當時畫面上譯文的字數), ...]。"""
    need = frac * total
    for t, n in history:
        if n >= need:
            return t
    return fallback


def med_p90(values: list) -> tuple:
    vals = sorted(values or [])
    if not vals:
        return None, None
    return round(statistics.median(vals), 2), round(vals[min(len(vals) - 1, int(0.9 * (len(vals) - 1)))], 2)


def length_group(text: str) -> str:
    """句長分組（v3.41）：短＝少於 4 個英文詞／6 個中文字（跟預翻譯的門檻一樣），中＝到 12 詞／20 字，其餘長。"""
    import re

    t = (text or "").strip()
    cjk = len(re.findall(r"[㐀-鿿぀-ヿ가-힯]", t))
    if cjk >= max(1, len(t) // 3):
        return "short" if cjk < 6 else ("mid" if cjk <= 20 else "long")
    n = len(t.split())
    return "short" if n < 4 else ("mid" if n <= 12 else "long")


def voice_groups(per: list) -> dict:
    """[(組, 定稿, 八成, 第一次有譯文), ...] → {組: {句數, 定稿 中位／九成, 八成 中位／九成, 第一次 中位／九成}}"""
    out = {}
    for g in ("short", "mid", "long", "all"):
        rows = [r for r in per if g == "all" or r[0] == g]
        out[g] = {"n": len(rows), "final": med_p90([r[1] for r in rows]), "vis80": med_p90([r[2] for r in rows]),
                  "first": med_p90([r[3] for r in rows])}
    return out


def summarize(rec: dict) -> dict:
    """一個組合的結果 → 表格的一列。"""
    lat = sorted(rec.get("latency_s") or [])
    q = lambda p: round(lat[min(len(lat) - 1, int(p * (len(lat) - 1)))], 2) if lat else None  # noqa: E731
    return {"spec": rec["spec"], "backend": rec.get("backend", ""), "mt": rec.get("mt_note", ""),
            "self_cores": rec.get("self_cores"), "child_cores": rec.get("child_cores"),
            "total_cores": round((rec.get("self_cores") or 0) + (rec.get("child_cores") or 0), 3),
            "total_pct": round(100.0 * ((rec.get("self_cores") or 0) + (rec.get("child_cores") or 0)) / max(1, rec.get("cores") or 1), 1),
            "finals": rec.get("finals"), "translated": rec.get("translated"), "memo_hits": rec.get("memo_hits", 0),
            "latency_median_s": round(statistics.median(lat), 2) if lat else None, "latency_p90_s": q(0.9),
            "threads": rec.get("threads") or [], "slow": rec.get("slow", 1.0), "slow_measured": rec.get("slow_measured"),
            "calib_s": rec.get("calib_s"), "vis50_s": med_p90(rec.get("vis50_s")), "vis80_s": med_p90(rec.get("vis80_s")),
            "stream_updates": rec.get("stream_updates", 0), "stream_sentences": rec.get("stream_sentences", 0),
            "voice": voice_groups(rec.get("voice_per") or []), "prefinal": rec.get("prefinal"),
            "prefinal_runs": rec.get("prefinal_runs", 0), "prefinal_used": rec.get("prefinal_used", 0),
            "prefinal_shown": rec.get("prefinal_shown", 0), "pieces_merged": rec.get("pieces_merged", 0),
            "stray": sum(1 for u in (rec.get("utts") or {}).values() if u.get("trans") is not None and not u.get("final"))}


def duty(frac: float, period: float = THROTTLE_PERIOD_S) -> tuple:
    """調慢成 frac 倍：每個週期放行幾秒、暫停幾秒。"""
    f = min(1.0, max(0.05, float(frac)))
    return round(period * f, 6), round(period * (1.0 - f), 6)


def throttle(proc, frac: float, stop: threading.Event) -> float:
    """把 proc 與它的子行程調慢成 frac 倍，直到 proc 結束或 stop。回傳實際放行的時間比例。"""
    import psutil

    on_s, off_s = duty(frac)
    try:
        root = psutil.Process(proc.pid)
    except psutil.Error:
        return 1.0
    procs, t_scan, ran, held = [root], 0.0, 0.0, 0.0
    try:
        while proc.poll() is None and not stop.is_set():
            t0 = time.monotonic()
            if t0 - t_scan > 0.5:
                try:
                    procs = [root] + root.children(recursive=True)
                except psutil.Error:
                    pass
                t_scan = t0
            time.sleep(on_s)
            t1 = time.monotonic()
            for p in procs:
                try:
                    p.suspend()
                except psutil.Error:
                    pass
            time.sleep(off_s)
            for p in procs:
                try:
                    p.resume()
                except psutil.Error:
                    pass
            t2 = time.monotonic()
            ran += t1 - t0
            held += t2 - t1
    finally:
        for p in procs:
            try:
                p.resume()
            except psutil.Error:
                pass
    return round(ran / (ran + held), 3) if ran + held > 0 else 1.0


def run_child(spec: str, cores: int, wav: str, offset: float, seconds: float, out_path: str, mt_threads: int = 0) -> int:
    import psutil

    asr, mt, spk = parse_spec(spec)
    me = psutil.Process()
    real = asr == "cuda"  # 這台平常的樣子：不限制核心、不改執行緒分配、看得到 NVIDIA
    n = (psutil.cpu_count() or 1) if real else max(1, min(cores, psutil.cpu_count() or 1))
    if not real:
        me.cpu_affinity(list(range(n)))

    from PySide6.QtCore import QCoreApplication, Qt

    QCoreApplication.instance() or QCoreApplication([])
    import app.config as cfg_mod
    import app.offline_nmt as onmt
    from app import perf

    installed = Path(os.environ.get("LOCALAPPDATA", "")) / "TeamsLiveTranslator"
    onmt.OFFLINE_MODELS_DIR = installed / "offline_models"
    from app import local_mt
    from app import pipeline as pl

    local_mt.CPU_MAX_MEDIAN_S = 99.0  # 量的是「如果還是用 AI 離線翻譯會怎樣」：再慢也不讓它自己退出
    cfg = cfg_mod.AppConfig()
    if real:
        profile = "這台平常的樣子"
        cfg.whisper_device, cfg.whisper_model, cfg.whisper_compute_type, cfg.asr_provider = "auto", "large-v3-turbo", "float16", "local_whisper"
    else:
        plan0 = perf.thread_plan
        perf.thread_plan = lambda cfg=None, logical=None, physical=None: plan0(cfg, logical=n, physical=max(1, n // 2))
        onmt.has_nvidia = lambda: False
        profile = perf.recommend_profile(perf.HardwareInfo(ram_gb=16.0, logical_cores=n, physical_cores=max(1, n // 2)))
        perf.apply_profile(cfg, profile)
        cfg.whisper_device, cfg.whisper_model, cfg.whisper_compute_type, cfg.asr_provider = asr, "base", "int8", "local_whisper"
    if os.environ.get("TLT_BENCH_LEAN") == "1":  # v3.55：量「改成省資源設定」省多少（perf_check.lean_settings，跟 App 按鈕同一套）
        from app import perf_check

        profile += "＋省資源設定（" + "、".join(perf_check.lean_settings(cfg)) + "）"
    cfg.source_language, cfg.target_language = "en", "zh-TW"
    cfg.auto_save_transcript = False
    cfg.capture_chat_speaker_names = False
    cfg.enable_speaker_diarization = spk == "on"
    cfg.glossary = {}
    import app.translator as tr

    tr.LMSTUDIO_AUTO_URL = tr.OLLAMA_AUTO_URL = "http://127.0.0.1:9/v1"  # 這台有開 LM Studio；要量的電腦沒有本機 LLM（智慧自動連不上就跳過）
    cfg.translator_provider = {"none": "offline_nmt", "argos": "offline_nmt", "google": "free_builtin", "lms": "lm_studio"}.get(mt, "auto_best")
    if mt == "lms":  # v3.57：使用者自己選 LM Studio（用現在已經載入的那個模型）
        import httpx

        loaded = [m["id"] for m in httpx.get(LMS_URL.replace("/v1", "/api/v0/models"), timeout=5).json()["data"] if m.get("state") == "loaded"]
        if not loaded:
            print(f"[{spec}] LM Studio 沒有載入模型，不量。", flush=True)
            return 2
        want = os.environ.get("TLT_BENCH_LMS_MODEL", "")  # 指定量哪一個已載入的模型（例如另外載在 CPU 上的）
        if want and want not in loaded:
            print(f"[{spec}] LM Studio 沒有載入 {want}，不量。", flush=True)
            return 2
        cfg.translator_base_url, cfg.translator_model = LMS_URL, want or loaded[0]
        if os.environ.get("TLT_BENCH_NO_LLM_STREAM") == "1":
            tr.LLM_STREAM_FINALS = False
        else:
            tr.LLM_STREAM_NO_NVIDIA_ONLY = False  # 這台有 NVIDIA：量「如果串流」的樣子

    pipe = pl.TranslationPipeline(cfg)
    pipe._start_audio_capture = lambda: None
    eng = pipe._offline_nmt.hymt
    mt_note = mt
    calib: dict = {}
    if mt in HYMT_KINDS:
        exe = {"hymt": LLAMA_CPU, "hymtvk": LLAMA_VK}.get(mt)
        if (exe is not None and not exe.is_file()) or not eng.model_path.is_file():
            print(f"[{spec}] 缺 llama.cpp 程式或 Hy-MT3 模型，不量。", flush=True)
            return 2
        eng._save_manifest = lambda data: calib.update(data)  # 校正結果只記在這裡，不寫回安裝版
        if mt == "hymt":
            eng.cmd_override = [str(LLAMA_CPU)]
            eng.installed_runtime = lambda: "cpu"
        elif mt == "hymtvk":  # 翻譯也放內顯：Vulkan 版只看得到那一張內顯
            from igpu_mt_bench import vulkan_index

            vk_idx, vk_name = vulkan_index("Radeon")
            eng.cmd_override = [str(LLAMA_VK)]
            eng.installed_runtime = lambda: "cuda"  # 只是讓它把模型整個放上顯示卡（-ngl 99）
            init0 = local_mt.LlamaServer.__init__

            def init_vk(self, *a, **k):
                os.environ["GGML_VK_VISIBLE_DEVICES"] = str(vk_idx)
                try:
                    init0(self, *a, **k)
                finally:
                    os.environ.pop("GGML_VK_VISIBLE_DEVICES", None)

            local_mt.LlamaServer.__init__ = init_vk
        if mt == "hymt" and mt_threads > 0:  # 量「翻譯給幾個執行緒」用；0＝照 App 自己的分配
            start0 = eng.start_async
            eng.start_async = lambda threads=4: start0(threads=mt_threads)
    else:
        eng.usable = lambda: False
    if mt == "none":
        pipe._translator.translate = lambda text, detected_lang="auto", is_interim=False: text
    pipe._do_start()
    if mt in HYMT_KINDS:
        ok = eng.wait_ready(400)
        st = eng.state()
        srv = getattr(eng, "_server", None)
        cmd = list(getattr(getattr(srv, "proc", None), "args", []) or [])
        n_thr = cmd[cmd.index("-t") + 1] if "-t" in cmd else "?"
        where = {"hymt": "CPU 版", "hymtgpu": "安裝版（NVIDIA）", "hymtvk": "Vulkan 版（內顯）"}[mt]
        if "cpu_median_s" not in calib and srv is not None:  # 顯示卡上的不會自己校正：照同一套句子量一次，數字才能比
            try:
                calib["cpu_median_s"] = round(eng._calibrate(srv), 3)
            except Exception:
                pass
        mt_note = f"Hy-MT3 {where}，{n_thr} 個執行緒，試翻每句中位數 {calib.get('cpu_median_s', '?')} 秒，狀態 {st[0]} {st[1]}"
        if not ok:
            print(f"[{spec}] AI 離線翻譯沒有就緒（{st}），不量。", flush=True)
            pipe.shutdown()
            return 2
    time.sleep(3.0)

    audio = load_wav(Path(wav), offset, seconds)
    finals, lat, seen_final = {}, [], set()
    shown, vis50, vis80 = {}, [], []
    voice_per = []  # v3.41：(句長組, 最後有聲音 → 定稿, → 八成, → 第一次有譯文)
    seen = {}  # v3.41（U34）：每句第一次上畫面、第一次有譯文的時間（從開始餵聲音算）、有沒有定稿、有沒有被移除
    t0e = [0.0]

    def on_item(it):
        now = time.time()
        rec_u = seen.setdefault(it.utterance_id, {"first": round(now - t0e[0], 2), "trans": None, "final": False, "orig": ""})
        if rec_u["trans"] is None and ((it.translation or "").strip() or (getattr(it, "pending", "") or "").strip()):
            rec_u["trans"] = round(now - t0e[0], 2)
        if it.is_final:
            rec_u["final"], rec_u["orig"] = True, it.original
        if it.utterance_id not in seen_final:  # 畫面上這一句的譯文目前有幾個字（白字＋橘字）
            n = len((it.translation or "").strip()) + len((getattr(it, "pending", "") or "").strip())
            shown.setdefault(it.utterance_id, []).append((now, n))
        if it.is_final and it.utterance_id not in seen_final and (it.translation or "").strip():
            seen_final.add(it.utterance_id)
            finals[it.utterance_id] = (it.original, it.translation)
            rec_u["final_t"] = round(now - t0e[0], 3)  # v3.51：整句譯文定稿的時間（從開始餵聲音算）
            ve0 = pipe.voice_end_ts.get(it.utterance_id)
            if ve0:
                rec_u["ve"] = round(float(ve0) - t0e[0], 3)  # 這句最後有聲音的時間
            if it.t_end:
                lat.append(now - float(it.t_end))
                total = len(it.translation.strip())
                hist = shown.pop(it.utterance_id, [])
                vis50.append(max(0.0, visible_at(hist, total, 0.5, now) - float(it.t_end)))
                vis80.append(max(0.0, visible_at(hist, total, 0.8, now) - float(it.t_end)))
                ve = pipe.voice_end_ts.get(it.utterance_id)
                if ve:
                    first = next((t for t, n_ in hist if n_ > 0), now)
                    voice_per.append((length_group(it.original), round(max(0.0, now - ve), 3),
                                      round(max(0.0, visible_at(hist, total, 0.8, now) - ve), 3), round(max(0.0, first - ve), 3)))

    pipe.subtitle_ready.connect(on_item, Qt.ConnectionType.DirectConnection)
    pipe.subtitle_removed.connect(lambda u: seen.setdefault(u, {}).update(removed=True), Qt.ConnectionType.DirectConnection)

    def snap():
        th = {t.id: t.user_time + t.system_time for t in me.threads()}
        ct = me.cpu_times()
        kids = {}
        for c in me.children(recursive=True):
            try:
                k = c.cpu_times()
                kids[c.pid] = (c.name(), k.user + k.system)
            except psutil.Error:
                pass
        return ct.user + ct.system, th, kids

    full = np.concatenate([audio, np.zeros(int(SR * 1.5), np.float32)])
    cpu0, th0, kids0 = snap()
    t0m = time.monotonic()
    t0e[0] = time.time()
    feeder = threading.current_thread()
    feeder.name = "BenchFeeder"
    for k in range(0, len(full) - FRAME + 1, FRAME):
        due = t0m + (k + FRAME) / SR
        d = due - time.monotonic()
        if d > 0:
            time.sleep(d)
        pipe._put_frame((pl.two_way.CH_PEER, full[k : k + FRAME], due))
    time.sleep(TAIL_S)
    wall = time.monotonic() - t0m
    cpu1, th1, kids1 = snap()
    names = {t.native_id: t.name for t in threading.enumerate() if t.native_id}
    child_cpu = sum(v[1] - kids0.get(pid, (v[0], 0.0))[1] for pid, v in kids1.items())
    rec = {"spec": spec, "cores": n, "profile": profile, "plan": perf.active_plan().describe(), "backend": pipe._asr.backend_label,
           "mt_note": mt_note, "wall_s": round(wall, 1), "self_cores": cores_used(cpu1 - cpu0, wall),
           "child_cores": cores_used(child_cpu, wall), "children": sorted({v[0] for v in kids1.values()}),
           "threads": thread_table(th0, th1, names, wall), "finals": len(finals),
           "translated": sum(1 for o, t in finals.values() if t.strip() and t.strip() != o.strip()),
           "memo_hits": int(getattr(pipe._translator, "memo_hits", 0)), "preview_cancels": int(getattr(pipe._translator, "preview_cancels", 0)),
           "preview_cancel": bool(getattr(pl, "PREVIEW_CANCEL", False)), "calib_s": calib.get("cpu_median_s"), "latency_s": [round(x, 3) for x in lat],
           "vis50_s": [round(x, 3) for x in vis50], "vis80_s": [round(x, 3) for x in vis80],
           "stream": bool(getattr(pl, "STREAM_FINALS", False)), "stream_updates": int(getattr(pipe, "stream_updates", 0)),
           "stream_sentences": int(getattr(pipe._translator, "stream_sentences", 0)),
           "orig_first": bool(getattr(pl, "ORIGINAL_FIRST", False)), "prefinal": bool(getattr(pl, "PREFINAL_ASR", False)),
           "orig_lag_s": [round(x, 3) for x in getattr(pipe, "orig_lags", [])],
           "prefinal_runs": int(getattr(pipe, "prefinal_runs", 0)), "prefinal_used": int(getattr(pipe, "prefinal_used", 0)),
           "half_hold_ms": int(getattr(pl, "HALF_HOLD_MS", 0)), "holds": int(getattr(pipe._segmenter, "holds", 0)),
           "hold_joins": int(getattr(pipe._segmenter, "hold_joins", 0)),
           "prefinal_trans": int(getattr(pipe, "prefinal_trans", 0)), "voice_per": voice_per,
           "prefinal_shown": int(getattr(pipe, "prefinal_shown", 0)), "pieces_merged": int(getattr(pipe, "pieces_merged", 0)),
           "merge": bool(getattr(pl, "MERGE_QUEUED_PIECES", False)), "prefinal_preview": bool(getattr(pl, "PREFINAL_PREVIEW", False)), "utts": {str(k): v for k, v in seen.items()},
           "final_texts": {str(k): v for k, v in finals.items()}, "wav": Path(wav).name, "offset": offset, "seconds": seconds}
    pipe.shutdown()
    if asr == "igpu" and not str(rec["backend"]).startswith("內顯"):
        print(f"[{spec}] 內顯現在不能用（{rec['backend']}），不算。", flush=True)
        return 2
    Path(out_path).write_text(json.dumps(rec, ensure_ascii=False), encoding="utf-8")
    return 0


def print_table(rows: list, cores: int) -> None:
    print(f"\n限制 {cores} 個邏輯核心。CPU 用量＝餵聲音那段時間平均用掉幾顆核心（括號是占這 {cores} 個的百分比）。")
    print("（--slow 調慢時，CPU 用量是暫停以外的時間裡用掉的，會比真的慢 CPU 低，只看「講完到譯文」。）" if any((r.get("slow") or 1) < 1 for r in rows) else "")
    print(f"{'組合':<16}{'合計':>16}{'App 自己':>10}{'翻譯子行程':>10}{'定稿句':>7}{'講完到譯文 中位／九成':>20}")
    for r in rows:
        lat = f"{r['latency_median_s']}／{r['latency_p90_s']} 秒" if r["latency_median_s"] is not None else "—"
        print(f"{r['spec']:<18}{r['total_cores']:>8.2f} 顆（{r['total_pct']:>4.1f}%）{r['self_cores']:>10.2f}{r['child_cores']:>12.2f}{r['finals']:>9}{lat:>22}")
    for r in rows:
        top = "、".join(f"{nm} {c:.2f}" for nm, c in r["threads"][:6])
        print(f"  {r['spec']}：{r['backend']}；{r['mt']}；沿用剛翻過的 {r.get('memo_hits', 0)} 次；{top}")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--cores", type=int, default=8, help="限制在前 N 個邏輯核心（8＝4 核 8 緒的筆電）")
    ap.add_argument("--wav", default=str(DEFAULT_WAV))
    ap.add_argument("--offset", type=float, default=60)
    ap.add_argument("--seconds", type=float, default=150)
    ap.add_argument("--only", nargs="*", default=[], help="只量這些組合")
    ap.add_argument("--mt-threads", type=int, default=0, help="AI 離線翻譯給幾個執行緒（0＝照 App 自己的分配）")
    ap.add_argument("--tag", default="", help="結果檔名後面加的標記")
    ap.add_argument("--slow", type=float, default=1.0, help="把 CPU 調慢成原本的幾倍（0.3–1；1＝不調）")
    ap.add_argument("--no-preview-cancel", action="store_true", help="定稿時不停掉還在翻的預翻譯（3.31 的做法，對照用）")
    ap.add_argument("--no-stream", action="store_true", help="定稿不要一邊翻一邊顯示（3.32 的做法，對照用）")
    ap.add_argument("--no-orig-first", action="store_true", help="原文等預翻譯翻完才一起出現（3.36 的做法，對照用）")
    ap.add_argument("--no-prefinal", action="store_true", help="不做句尾預先辨識（3.36 的做法，對照用）")
    ap.add_argument("--prefinal", action="store_true", help="打開句尾預先辨識（PREFINAL_ASR，預設關）")
    ap.add_argument("--no-prefinal-preview", action="store_true", help="預先辨識的結果不當橘字顯示（3.40 的做法）")
    ap.add_argument("--no-merge", action="store_true", help="定稿時不把排隊的段落併進來（3.40 的做法）")
    ap.add_argument("--half-hold-all", action="store_true", help="v3.51 對照：不看辨識到的字，停頓夠了一律多等")
    ap.add_argument("--half-hold", type=int, default=-1, help="v3.51 半句多等幾毫秒（-1＝照 App 的 HALF_HOLD_MS；0＝不等）")
    ap.add_argument("--no-llm-stream", action="store_true", help="v3.57 對照：LM Studio 定稿整句回來才顯示（3.56 的做法）")
    ap.add_argument("--lean", action="store_true", help="v3.55：先套用「改成省資源設定」（perf_check.lean_settings）再量")
    ap.add_argument("--child", nargs=2, metavar=("SPEC", "OUT"), help=argparse.SUPPRESS)
    args = ap.parse_args()
    if args.child:
        if args.no_prefinal_preview or args.no_merge:
            import app.pipeline as pl_v341

            pl_v341.PREFINAL_PREVIEW = not args.no_prefinal_preview
            pl_v341.MERGE_QUEUED_PIECES = not args.no_merge
        if args.no_stream:
            import app.pipeline as pl_stream

            pl_stream.STREAM_FINALS = False
        if args.no_preview_cancel:
            import app.pipeline as pl_mod

            pl_mod.PREVIEW_CANCEL = False
        if args.half_hold >= 0:
            import app.pipeline as pl_v351

            pl_v351.HALF_HOLD_MS = int(args.half_hold)
            if args.half_hold_all:  # 對照：不看字，停頓夠了一律多等
                import app.half_sentence as hs

                hs.unfinished = lambda text: bool((text or "").strip())
        if args.no_orig_first or args.no_prefinal or args.prefinal:
            import app.pipeline as pl_v337

            pl_v337.ORIGINAL_FIRST = not args.no_orig_first
            pl_v337.PREFINAL_ASR = bool(args.prefinal) and not args.no_prefinal
        return run_child(args.child[0], args.cores, args.wav, args.offset, args.seconds, args.child[1], args.mt_threads)
    specs = list(args.only) or list(DEFAULT_SPECS)
    for s in specs:
        parse_spec(s)
    if not Path(args.wav).is_file():
        print(f"找不到 {args.wav}")
        return 2
    if args.lean:
        os.environ["TLT_BENCH_LEAN"] = "1"  # 子行程看這個
    if args.no_llm_stream:
        os.environ["TLT_BENCH_NO_LLM_STREAM"] = "1"
    runs = ART / "app_cpu_runs"
    runs.mkdir(parents=True, exist_ok=True)
    rows, raw = [], []
    for s in specs:
        out = runs / (s.replace(":", "_") + f"_{args.cores}{('_' + args.tag) if args.tag else ''}.json")
        out.unlink(missing_ok=True)
        cmd = [sys.executable, str(Path(__file__).resolve()), "--cores", str(args.cores), "--wav", args.wav,
               "--offset", str(args.offset), "--seconds", str(args.seconds), "--mt-threads", str(args.mt_threads),
               *(["--no-preview-cancel"] if args.no_preview_cancel else []), *(["--no-stream"] if args.no_stream else []),
               *(["--no-orig-first"] if args.no_orig_first else []), *(["--no-prefinal"] if args.no_prefinal else []),
               *(["--prefinal"] if args.prefinal else []), *(["--no-prefinal-preview"] if args.no_prefinal_preview else []),
               *(["--no-merge"] if args.no_merge else []), "--half-hold", str(args.half_hold), *(["--half-hold-all"] if args.half_hold_all else []), "--child", s, str(out)]
        proc = subprocess.Popen(cmd)
        stop, got = threading.Event(), {}
        thr = None
        if args.slow < 1.0:
            thr = threading.Thread(target=lambda p=proc, st=stop, g=got: g.update(f=throttle(p, args.slow, st)), name="Throttle", daemon=True)
            thr.start()
        try:
            rc = proc.wait(timeout=args.seconds + 900)
        except subprocess.TimeoutExpired:
            rc = -1
        stop.set()
        if thr is not None:
            thr.join(5)
        if rc == -1:
            proc.kill()
        if rc != 0 or not out.is_file():
            print(f"[{s}] 沒有結果（結束碼 {rc}）", flush=True)
            continue
        rec = json.loads(out.read_text(encoding="utf-8"))
        rec["slow"], rec["slow_measured"] = args.slow, got.get("f")
        raw.append(rec)
        rows.append(summarize(rec))
        r = rows[-1]
        print(f"[{s}] 完成：合計 {r['total_cores']} 顆；講完到譯文 {r['latency_median_s']}／{r['latency_p90_s']} 秒；"
              f"譯文出現一半 {r['vis50_s'][0]}／{r['vis50_s'][1]} 秒、八成 {r['vis80_s'][0]}／{r['vis80_s'][1]} 秒；試翻每句 {r['calib_s']} 秒；"
              f"調慢 {r['slow']}（實際 {r['slow_measured']}）", flush=True)
        vg = r["voice"]
        print("    從最後有聲音算（中位／九成，秒）：" + "；".join(
            f"{ {'short': '短句', 'mid': '中句', 'long': '長句', 'all': '全部'}[g]} {vg[g]['n']} 句 定稿 {vg[g]['final'][0]}／{vg[g]['final'][1]}"
            f" 八成 {vg[g]['vis80'][0]}／{vg[g]['vis80'][1]} 第一次 {vg[g]['first'][0]}／{vg[g]['first'][1]}" for g in ("short", "mid", "long", "all"))
              + f"；預先辨識 {r['prefinal_runs']} 次、用上 {r['prefinal_used']} 次、先當橘字 {r['prefinal_shown']} 次、併進定稿的段落 {r['pieces_merged']}；"
              f"有譯文卻沒定稿的句子 {r['stray']}", flush=True)
    dst = ART / f"app_cpu_{args.cores}{('_' + args.tag) if args.tag else ''}.json"
    dst.write_text(json.dumps({"cores": args.cores, "rows": rows, "raw": raw}, ensure_ascii=False, indent=1), encoding="utf-8")
    print_table(rows, args.cores)
    print("written", dst)
    return 0 if rows else 1


if __name__ == "__main__":
    sys.exit(main())
