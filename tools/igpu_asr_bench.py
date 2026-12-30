"""內顯（AMD／Intel）語音辨識加速評測（v3.28，只量測，不改 App）。

問題：沒有 NVIDIA 顯示卡的電腦，App 目前用 faster-whisper base 模型跑 CPU（v3.14）。如果改用 whisper.cpp 的 Vulkan 版，
內顯能不能跑 small／large-v3-turbo，又快又比較準？網路上的數字不能直接套到我們的用法，所以用我們自己的真人語音量：

  * 每一句量兩種解碼：句子講完的那一次（final）與邊講邊出字的那一次（interim）。whisper.cpp 兩種都用 greedy
    （v3.29 起跟 App 一樣：它的 beam search 每一步是照機率抽的，同一段聲音每次結果不同）；faster-whisper 的 final 是 beam 3。
  * 錯字率：英文算詞、中文算字（跟 tools/whisper_voice_bench.py 同一套算法）。
  * 每個引擎一個獨立子行程（驅動當掉、卡住都不會拖垮整個量測；--cores 把子行程限制在前 N 個邏輯核心，模擬輕薄筆電）。
  * --live 秒數：照現場的節奏重播（每隔這個秒數用「講到目前為止」辨識一次，講完再用整句辨識一次，中間照實際時間等），
    量「說話的時候這個行程用掉幾顆核心」與「講完到出字」。標準：內顯的重點是分擔 CPU，
    讓中低階電腦不會整天滿載、字不會三秒以上才出來——所以過關看的是 CPU 佔用與延遲，不是比 CPU 快多少。

引擎寫法（--engines，用逗號分開）：
  fw:base:cpu                       faster-whisper int8、CPU（＝App 現在沒有顯示卡時的做法）
  fw:large-v3-turbo:cuda            faster-whisper float16、NVIDIA（對照用）
  wcpp:ggml-small-q5_1:Radeon       whisper.cpp Vulkan，裝置名稱含「Radeon」的那一張（--list-devices 看名稱）
  wcpp:ggml-small-q5_1:cpu          whisper.cpp 不用顯示卡
  結尾加 +ctx                        whisper.cpp 把編碼長度縮到這一句的長度（audio_ctx；比較快，準確度要量）

需要的檔案（都只放 tests/_artifacts/igpu_bench，不進 git、不打包）：
  runtime/   Whisper.net.Runtime.Vulkan 1.9.1（nuget.org，MIT）裡 build/win-x64 的五個 DLL（whisper.cpp f24588a）
  models/    ggml-*.bin（huggingface.co/ggerganov/whisper.cpp，MIT）
語音素材沿用 tests/_artifacts/whisper_voice（Expresso，CC BY-NC）與 whisper_zh（AISHELL6-Whisper，CC BY-NC-SA）：只在這台量測。

用法：
  .venv\\Scripts\\python.exe -I tools\\igpu_asr_bench.py --list-devices
  .venv\\Scripts\\python.exe -I tools\\igpu_asr_bench.py --engines fw:base:cpu,wcpp:ggml-base-q5_1:Radeon --lang en --limit 5
"""

from __future__ import annotations

import argparse
import ctypes
import json
import math
import os
import statistics
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "tests" / "_artifacts" / "igpu_bench"
RUNTIME = OUT / "runtime"
MODELS = OUT / "models"
SR = 16000

# 達標條件：
# 跟「同一台、同樣核心數、CPU 跑 base（App 現在的做法）」比。
PASS_FINAL_P90_S = 3.0  # 句子講完到辨識出來，90% 的句子在這個秒數內
PASS_INTERIM_MEDIAN_S = 1.5  # 邊講邊出字的那一次，中位數
PASS_CPU_SHARE = 0.5  # 說話時用掉的 CPU 不超過 CPU base 的一半（只有 --live 量得到；分擔 CPU 才算數）
PASS_ERR_SLACK = 1.0  # 錯字率最多比 CPU base 多 1 個百分點（不能為了省 CPU 變不準）
CHILD_TIMEOUT_S = 3 * 3600


# ---------------------------------------------------------------- whisper.cpp（ctypes）
sys.path.insert(0, str(ROOT))
# v3.29：結構與「對不上就拒絕」的檢查跟 App 用同一份（app/whisper_cpp.py），量測工具與 App 不會各改各的
from app.whisper_cpp import STRATEGY_BEAM, STRATEGY_GREEDY, _CtxParams, _FullParams, layout_problem  # noqa: E402, F401


class WhisperCpp:
    """whisper.dll 的最小包裝。結構超過 8 位元組，Win64 呼叫慣例本來就是傳指標，所以直接把 *_by_ref 拿到的指標交給函式。"""

    def __init__(self, runtime: Path = RUNTIME):
        if not (runtime / "whisper.dll").is_file():
            raise FileNotFoundError(f"找不到 {runtime / 'whisper.dll'}（見檔頭「需要的檔案」）")
        os.add_dll_directory(str(runtime))
        self.vk = ctypes.CDLL(str(runtime / "ggml-vulkan-whisper.dll"))
        self.lib = lib = ctypes.CDLL(str(runtime / "whisper.dll"))
        lib.whisper_context_default_params_by_ref.restype = ctypes.POINTER(_CtxParams)
        lib.whisper_full_default_params_by_ref.restype = ctypes.POINTER(_FullParams)
        lib.whisper_full_default_params_by_ref.argtypes = [ctypes.c_int]
        lib.whisper_init_from_file_with_params.restype = ctypes.c_void_p
        lib.whisper_init_from_file_with_params.argtypes = [ctypes.c_char_p, ctypes.c_void_p]
        lib.whisper_full.restype = ctypes.c_int
        lib.whisper_full.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.POINTER(ctypes.c_float), ctypes.c_int]
        lib.whisper_full_n_segments.restype = ctypes.c_int
        lib.whisper_full_n_segments.argtypes = [ctypes.c_void_p]
        lib.whisper_full_get_segment_text.restype = ctypes.c_char_p
        lib.whisper_full_get_segment_text.argtypes = [ctypes.c_void_p, ctypes.c_int]
        lib.whisper_free.argtypes = [ctypes.c_void_p]
        lib.whisper_print_system_info.restype = ctypes.c_char_p
        self.ctx = None
        self._keep: list = []

    def devices(self) -> list:
        """whisper.cpp 看到的 Vulkan 裝置：[(編號, 名稱, 可用 MB, 全部 MB)]。"""
        vk = self.vk
        vk.ggml_backend_vk_get_device_count.restype = ctypes.c_int
        vk.ggml_backend_vk_get_device_description.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_size_t]
        vk.ggml_backend_vk_get_device_memory.argtypes = [ctypes.c_int, ctypes.POINTER(ctypes.c_size_t), ctypes.POINTER(ctypes.c_size_t)]
        out = []
        for i in range(vk.ggml_backend_vk_get_device_count()):
            buf = ctypes.create_string_buffer(256)
            vk.ggml_backend_vk_get_device_description(i, buf, 256)
            free, total = ctypes.c_size_t(0), ctypes.c_size_t(0)
            vk.ggml_backend_vk_get_device_memory(i, ctypes.byref(free), ctypes.byref(total))
            out.append((i, buf.value.decode("utf-8", "replace"), free.value >> 20, total.value >> 20))
        return out

    def pick_device(self, want: str) -> tuple:
        hits = [d for d in self.devices() if want.lower() in d[1].lower()]
        if len(hits) != 1:
            raise RuntimeError(f"裝置名稱含「{want}」的有 {len(hits)} 個（要剛好 1 個）：{[d[1] for d in self.devices()]}")
        return hits[0]

    def load(self, model: Path, gpu_device: int | None) -> None:
        cp = self.lib.whisper_context_default_params_by_ref()
        cp.contents.use_gpu = gpu_device is not None
        cp.contents.gpu_device = gpu_device or 0
        self.ctx = self.lib.whisper_init_from_file_with_params(str(model).encode("utf-8"), cp)
        if not self.ctx:
            raise RuntimeError(f"模型載入失敗：{model.name}")

    def params(self, strategy: int, lang: str, threads: int):
        pp = self.lib.whisper_full_default_params_by_ref(strategy)
        p = pp.contents
        bad = layout_problem(p, strategy)
        if bad:
            raise RuntimeError(f"whisper_full_params 的結構對不上這個 DLL：{bad}")
        lang_b = lang.encode("ascii")
        self._keep.append(lang_b)
        p.n_threads = threads
        p.language = lang_b
        p.no_context = True  # ＝App 的 condition_on_previous_text=False
        p.no_timestamps = True
        p.print_progress = p.print_realtime = p.print_timestamps = p.print_special = False
        p.temperature = 0.0
        p.temperature_inc = 0.0  # App 的 temperature=0.0：不重試
        if strategy == STRATEGY_BEAM:
            p.beam_size = 3  # App 的 final
        else:
            p.greedy_best_of = 1  # App 的 interim
        return pp

    def transcribe(self, pp, audio, audio_ctx: int = 0) -> str:
        pp.contents.audio_ctx = audio_ctx
        buf = audio.ctypes.data_as(ctypes.POINTER(ctypes.c_float))
        rc = self.lib.whisper_full(self.ctx, pp, buf, len(audio))
        if rc != 0:
            raise RuntimeError(f"whisper_full 回傳 {rc}")
        n = self.lib.whisper_full_n_segments(self.ctx)
        return "".join((self.lib.whisper_full_get_segment_text(self.ctx, i) or b"").decode("utf-8", "replace") for i in range(n)).strip()


CTX_FLOOR, CTX_PAD = 256, 64


def audio_ctx_for(n_samples: int, floor: int = 0, pad: int = -1) -> int:
    """這一句需要的編碼長度（每 20 ms 一格，整個 30 秒是 1500），多留 pad 格；太短 whisper.cpp 會亂掉，最少 floor 格。"""
    floor, pad = floor or CTX_FLOOR, CTX_PAD if pad < 0 else pad
    return int(min(1500, max(floor, math.ceil(n_samples / SR * 50) + pad)))


# ---------------------------------------------------------------- 引擎
def parse_engine(spec: str) -> dict:
    ctx = spec.endswith("+ctx")
    parts = spec[:-4].split(":") if ctx else spec.split(":")
    if len(parts) != 3 or parts[0] not in ("fw", "wcpp") or not parts[1] or not parts[2]:
        raise ValueError(f"引擎寫法不對：{spec}（例：fw:base:cpu、wcpp:ggml-small-q5_1:Radeon）")
    kind, model, device = parts
    if kind == "fw" and (device not in ("cpu", "cuda") or ctx):
        raise ValueError(f"faster-whisper 只有 cpu／cuda，也沒有 +ctx：{spec}")
    return {"spec": spec, "kind": kind, "model": model, "device": device, "ctx": ctx}


def load_material(lang: str, limit: int) -> list:
    sys.path.insert(0, str(ROOT))
    from tools import whisper_voice_bench as b

    b.LANG = lang
    if lang == "zh":
        import numpy as np

        clips = b.load_clips_zh("normal", limit)
        # 這組錄音音量很小，跟 whisper_voice_bench --level -26 一樣整組調到一般講話的音量
        g = 10.0 ** ((-26.0 - float(np.mean([b.db(b.rms(a)) for _i, _t, a in clips]))) / 20.0)
        return [(i, t, np.clip(a * g, -1.0, 1.0).astype(np.float32)) for i, t, a in clips]
    return b.load_clips("default", limit)


def live_clip(decode, audio, interval: float, cpu_now, clock=time.perf_counter, sleep=time.sleep) -> tuple:
    """照現場的節奏重播一句：每 interval 秒用「講到目前為止」辨識一次（interim），講完用整句辨識（final），中間照實際時間等。
    辨識比間隔慢的時候，下一次從「現在講到哪」接下去（App 也是跳過趕不上的那幾次，不會排隊）。
    回傳（final 文字, 講完到出字的秒數, 這一句用掉的 CPU 秒數, 這一句經過的秒數, interim 次數）。"""
    dur = len(audio) / SR
    c0, t0 = cpu_now(), clock()
    n, next_t = 0, interval
    while next_t < dur - 0.2:
        wait = t0 + next_t - clock()
        if wait > 0:
            sleep(wait)
        decode(audio[: int(next_t * SR)], False)
        n += 1
        next_t = max(next_t + interval, clock() - t0)
    wait = t0 + dur - clock()
    if wait > 0:
        sleep(wait)
    text = decode(audio, True)
    done = clock()
    return text, done - (t0 + dur), cpu_now() - c0, done - t0, n


def run_child(spec: str, lang: str, limit: int, cores: int, out_path: str, ctx_floor: int = 0, ctx_pad: int = -1, live: float = 0.0) -> int:
    """一個引擎、一種語言：載入、暖機，每一句量 final 與 interim；每句寫一行 JSON（中途當掉也留得住）。
    live > 0：改成照現場節奏重播（live_clip），量 CPU 佔用與講完到出字。"""
    eng = parse_engine(spec)
    if eng["device"] != "cuda":
        os.environ["CUDA_VISIBLE_DEVICES"] = "-1"
    import psutil

    me = psutil.Process()
    me.cpu_affinity(list(range(min(cores, psutil.cpu_count()))))

    def cpu_now() -> float:  # 這個行程到目前為止用掉的 CPU 秒數（所有執行緒，含顯示卡驅動在行程裡跑的部分）
        t = me.cpu_times()
        return t.user + t.system

    import numpy as np

    clips = load_material(lang, limit)
    from tools import whisper_voice_bench as b

    out = open(out_path, "w", encoding="utf-8")

    def emit(obj: dict) -> None:
        out.write(json.dumps(obj, ensure_ascii=False) + "\n")
        out.flush()

    t0 = time.perf_counter()
    if eng["kind"] == "fw":
        from faster_whisper import WhisperModel

        from app import config as cfg_mod
        from app import perf

        cfg = cfg_mod.AppConfig()
        perf.apply_profile(cfg, "standard")
        cfg.cpu_thread_budget = cores
        threads = perf.thread_plan(cfg).whisper_cpu if eng["device"] == "cpu" else perf.thread_plan(cfg).whisper_gpu_host
        model = WhisperModel(eng["model"], device=eng["device"], compute_type="int8" if eng["device"] == "cpu" else "float16", cpu_threads=threads)
        note = f"faster-whisper {eng['model']} {eng['device']}，{threads} 個執行緒"

        def decode(audio, final: bool) -> str:
            # 跟 app/vad_asr.py _run_whisper 同樣的參數（沒有詞彙表、沒有提示句）
            segs, _info = model.transcribe(audio, language=lang, beam_size=3 if final else 1, best_of=1, temperature=0.0, repetition_penalty=1.15,
                                           no_repeat_ngram_size=3, compression_ratio_threshold=2.2, condition_on_previous_text=False,
                                           vad_filter=False, no_speech_threshold=0.65)
            return "".join(s.text for s in segs).strip()
    else:
        w = WhisperCpp()
        threads = max(1, min(cores // 2, 8))
        dev = None if eng["device"] == "cpu" else w.pick_device(eng["device"])
        w.load(MODELS / f"{eng['model']}.bin", None if dev is None else dev[0])
        p_final, p_interim = w.params(STRATEGY_GREEDY, lang, threads), w.params(STRATEGY_GREEDY, lang, threads)
        note = (f"whisper.cpp {eng['model']}，" + ("不用顯示卡" if dev is None else f"Vulkan 裝置 {dev[0]}「{dev[1]}」") + f"，{threads} 個執行緒"
                + (f"，編碼長度照句長（最少 {ctx_floor or CTX_FLOOR} 格、多留 {CTX_PAD if ctx_pad < 0 else ctx_pad} 格）" if eng["ctx"] else ""))

        def decode(audio, final: bool) -> str:
            return w.transcribe(p_final if final else p_interim, audio, audio_ctx_for(len(audio), ctx_floor, ctx_pad) if eng["ctx"] else 0)
    load_s = time.perf_counter() - t0
    t0 = time.perf_counter()
    decode(np.ascontiguousarray(clips[0][2]), True)  # 第一次會編譯著色器／配置記憶體，不算進去
    first_s = time.perf_counter() - t0
    emit({"head": True, "spec": spec, "lang": lang, "note": note, "load_s": round(load_s, 2), "first_run_s": round(first_s, 2), "n": len(clips),
          "cores": cores, "live": live})
    print(f"[{spec}/{lang}] {note}；載入 {load_s:.1f}s、第一次 {first_s:.1f}s、{len(clips)} 句" + (f"；現場節奏、每 {live} 秒辨識一次" if live > 0 else ""), flush=True)
    if live > 0:
        decode(np.ascontiguousarray(clips[0][2][: SR]), False)  # interim 的那一種解碼也先跑一次
    for k, (cid, ref, audio) in enumerate(clips):
        audio = np.ascontiguousarray(audio, dtype=np.float32)
        if live > 0:
            text, lat_s, cpu_s, wall_s, n_itm = live_clip(decode, audio, live, cpu_now)
            rw, hw = b.words(ref), b.words(text)
            emit({"id": cid, "dur_s": round(len(audio) / SR, 2), "final_s": round(lat_s, 3), "cpu_s": round(cpu_s, 3), "wall_s": round(wall_s, 3),
                  "n_interim": n_itm, "ref_n": len(rw), "edits": b.edits(rw, hw), "empty": not hw})
            if (k + 1) % 20 == 0:
                print(f"[{spec}/{lang}] {k + 1}/{len(clips)}", flush=True)
            continue
        c0, t0 = cpu_now(), time.perf_counter()
        text = decode(audio, True)
        final_s, final_cpu = time.perf_counter() - t0, cpu_now() - c0
        c0, t0 = cpu_now(), time.perf_counter()
        decode(audio, False)
        interim_s, interim_cpu = time.perf_counter() - t0, cpu_now() - c0
        rw, hw = b.words(ref), b.words(text)
        emit({"id": cid, "dur_s": round(len(audio) / SR, 2), "final_s": round(final_s, 3), "interim_s": round(interim_s, 3), "ref_n": len(rw),
              "edits": b.edits(rw, hw), "empty": not hw, "final_cpu_s": round(final_cpu, 3), "interim_cpu_s": round(interim_cpu, 3)})
        if (k + 1) % 20 == 0:
            print(f"[{spec}/{lang}] {k + 1}/{len(clips)}", flush=True)
    emit({"done": True})
    out.close()
    return 0


# ---------------------------------------------------------------- 彙整
def pct(xs: list, q: float) -> float:
    xs = sorted(xs)
    return xs[min(len(xs) - 1, int(math.ceil(q * len(xs))) - 1)] if xs else 0.0


def summarize(rows: list) -> dict:
    """一個引擎一種語言的每句結果 → 摘要。沒跑完（沒有 done 那一行）也算，但會標出來。"""
    head = next((r for r in rows if r.get("head")), {})
    clips = [r for r in rows if "final_s" in r]
    if not clips:
        return {"spec": head.get("spec"), "lang": head.get("lang"), "n": 0, "complete": False, "note": head.get("note", "")}
    fin = [r["final_s"] for r in clips]
    dur = sum(r["dur_s"] for r in clips)
    s = {
        "spec": head.get("spec"), "lang": head.get("lang"), "note": head.get("note", ""), "n": len(clips),
        "complete": any(r.get("done") for r in rows) and len(clips) == head.get("n"),
        "load_s": head.get("load_s"), "first_run_s": head.get("first_run_s"), "cores": head.get("cores"),
        "final_median_s": round(statistics.median(fin), 2), "final_p90_s": round(pct(fin, 0.9), 2), "final_max_s": round(max(fin), 2),
        "rtf_final": round(sum(fin) / dur, 2), "clip_median_s": round(statistics.median(r["dur_s"] for r in clips), 1),
        "err_pct": round(100.0 * sum(r["edits"] for r in clips) / max(1, sum(r["ref_n"] for r in clips)), 1),
        "empty": sum(1 for r in clips if r["empty"]),
    }
    if all("cpu_s" in r for r in clips):  # 現場節奏：說話的時候平均有幾顆核心在忙＝用掉的 CPU 秒數 ÷ 經過的秒數
        busy = sum(r["cpu_s"] for r in clips) / max(1e-9, sum(r["wall_s"] for r in clips))
        s.update({"live": head.get("live"), "cpu_cores": round(busy, 2), "cpu_pct": round(100.0 * busy / max(1, head.get("cores") or 1), 1),
                  "interims_per_clip": round(sum(r["n_interim"] for r in clips) / len(clips), 1)})
    else:
        itm = [r["interim_s"] for r in clips]
        s.update({"interim_median_s": round(statistics.median(itm), 2), "interim_p90_s": round(pct(itm, 0.9), 2)})
        if all("final_cpu_s" in r for r in clips):  # 每次辨識用掉的 CPU 秒數（中位數）
            s.update({"final_cpu_s": round(statistics.median(r["final_cpu_s"] for r in clips), 2),
                      "interim_cpu_s": round(statistics.median(r["interim_cpu_s"] for r in clips), 2)})
    return s


def verdict(s: dict, base: dict | None) -> tuple:
    """(達標?, [沒達標的原因])。base＝同一語言、同樣核心數 CPU 跑 base 的摘要；沒有就只看速度。沒跑完一律不算達標。
    標準：字不能三秒以上才出來、要真的分擔 CPU、不能變不準。CPU 佔用只有 --live 量得到，
    兩邊都有才比；只是比較快、CPU 沒有少用，不算達標。"""
    why = []
    if not s.get("complete"):
        return False, ["沒有跑完"]
    if s["final_p90_s"] > PASS_FINAL_P90_S:
        why.append(f"講完到出字 90% 的句子要 {s['final_p90_s']} 秒（門檻 {PASS_FINAL_P90_S}）")
    if s.get("interim_median_s", 0) > PASS_INTERIM_MEDIAN_S:
        why.append(f"邊講邊出字每次 {s['interim_median_s']} 秒（門檻 {PASS_INTERIM_MEDIAN_S}）")
    if base and base.get("complete"):
        if s["err_pct"] > base["err_pct"] + PASS_ERR_SLACK:
            why.append(f"錯字率 {s['err_pct']}% 比 CPU base 的 {base['err_pct']}% 多超過 {PASS_ERR_SLACK} 個百分點")
        if "cpu_cores" in s and "cpu_cores" in base:
            if s["cpu_cores"] > base["cpu_cores"] * PASS_CPU_SHARE:
                why.append(f"說話時用掉 {s['cpu_cores']} 顆核心，CPU base 是 {base['cpu_cores']} 顆，沒有少到一半以下")
        elif "cpu_cores" in base or "cpu_cores" in s:
            why.append("CPU 佔用只有一邊有量（兩邊都要用 --live）")
    return not why, why


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--list-devices", action="store_true")
    ap.add_argument("--engines", default="fw:base:cpu")
    ap.add_argument("--lang", default="en", choices=("en", "zh", "both"))
    ap.add_argument("--limit", type=int, default=10, help="每位講者用幾句")
    ap.add_argument("--cores", type=int, default=8, help="把量測行程限制在前 N 個邏輯核心（8＝4 核 8 緒的筆電）")
    ap.add_argument("--tag", default="", help="結果檔名加這段字")
    ap.add_argument("--ctx-floor", type=int, default=0, help="+ctx 的編碼長度下限（格，20 ms 一格；預設 256）")
    ap.add_argument("--ctx-pad", type=int, default=-1, help="+ctx 在句長之外多留幾格（預設 64）")
    ap.add_argument("--live", type=float, default=0.0, help="照現場節奏重播、量 CPU 佔用：每幾秒辨識一次（App 的標準設定是 1.2，入門 1.6）；0＝不用")
    ap.add_argument("--child", nargs=3, metavar=("SPEC", "LANG", "OUT"))
    args = ap.parse_args()
    if args.child:
        return run_child(args.child[0], args.child[1], args.limit, args.cores, args.child[2], args.ctx_floor, args.ctx_pad, args.live)
    if args.list_devices:
        for i, name, free, total in WhisperCpp().devices():
            print(f"  {i}: {name}（可用 {free} MB／{total} MB）")
        return 0
    specs = [parse_engine(s.strip())["spec"] for s in args.engines.split(",") if s.strip()]
    langs = ("en", "zh") if args.lang == "both" else (args.lang,)
    (OUT / "runs").mkdir(parents=True, exist_ok=True)
    results = []
    for lang in langs:
        for spec in specs:
            stem = f"{spec.replace(':', '_').replace('+', '_')}_{lang}" + (f"_{args.tag}" if args.tag else "")
            rows_path, log_path = OUT / "runs" / f"{stem}.jsonl", OUT / "runs" / f"{stem}.log"
            rows_path.unlink(missing_ok=True)
            cmd = [sys.executable, "-I", str(Path(__file__).resolve()), "--child", spec, lang, str(rows_path), "--limit", str(args.limit),
                   "--cores", str(args.cores), "--ctx-floor", str(args.ctx_floor), "--ctx-pad", str(args.ctx_pad), "--live", str(args.live)]
            t0 = time.time()
            with open(log_path, "w", encoding="utf-8") as log:  # whisper.cpp 的載入訊息（用了哪個裝置）都在這個檔
                try:
                    rc = subprocess.run(cmd, stdout=sys.stdout, stderr=log, timeout=CHILD_TIMEOUT_S, cwd=str(ROOT)).returncode
                except subprocess.TimeoutExpired:
                    rc = -1
            rows = [json.loads(x) for x in rows_path.read_text(encoding="utf-8").splitlines()] if rows_path.is_file() else []
            s = summarize(rows)
            s.update({"spec": spec, "lang": lang, "exit": rc, "wall_s": round(time.time() - t0)})
            results.append(s)
            print(f"  → 結束碼 {rc}（{'0x%08X' % (rc & 0xFFFFFFFF) if rc else 'ok'}），{s.get('n', 0)} 句", flush=True)
    out_json = OUT / ("results" + (f"_{args.tag}" if args.tag else "") + ".json")
    out_json.write_text(json.dumps(results, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"\n限制 {args.cores} 個邏輯核心；每位講者 {args.limit} 句。結果：{out_json}")
    for lang in langs:
        base = next((r for r in results if r["lang"] == lang and r["spec"] == "fw:base:cpu"), None)
        print(f"\n【{lang}】句長中位數 {next((r.get('clip_median_s') for r in results if r['lang'] == lang and r.get('n')), '?')} 秒")
        if args.live > 0:
            print(f"  {'引擎':<34}{'句數':>5}{'講完→出字 中位/90%/最長':>26}{'說話時用掉的 CPU':>20}{'錯字率':>8}{'空白':>5}  達標")
        else:
            print(f"  {'引擎':<34}{'句數':>5}{'講完→出字 中位/90%/最長':>26}{'邊講邊出字 中位/90%':>22}{'錯字率':>8}{'空白':>5}  達標")
        for r in (x for x in results if x["lang"] == lang):
            if not r.get("n"):
                print(f"  {r['spec']:<34}  沒有結果（結束碼 {r['exit']}，看 runs 裡的 .log）")
                continue
            ok, why = verdict(r, base if r is not base else None)
            mark = "基準" if r is base else ("是" if ok else "否：" + "；".join(why))
            mid = (f"{r['cpu_cores']:>10.2f} 顆（{r['cpu_pct']:.0f}%）" if "cpu_cores" in r
                   else f"{r['interim_median_s']:>14.2f}/{r['interim_p90_s']:.2f}s")
            print(f"  {r['spec']:<34}{r['n']:>5}{r['final_median_s']:>10.2f}/{r['final_p90_s']:.2f}/{r['final_max_s']:.2f}s"
                  f"{mid}{r['err_pct']:>9.1f}%{r['empty']:>5}  {mark}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
