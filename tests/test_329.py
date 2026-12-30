"""v3.29 回歸測試：內顯語音辨識（whisper.cpp Vulkan）做成需要時才下載的加速包。

重點是分擔 CPU：中低階電腦不會因為開著 App 就整天滿載，字也不會等三秒以上才出來；
不預設下載，用得到時才提示（鐵則 U27）。

A 選裝置、提示條件、當機記號的規則（不碰驅動）
B 加速包：下載、驗證、解壓、刪除（假的下載伺服器；壞檔、被改過的 DLL、DLL 正在用刪不掉）
C 引擎怎麼選（設定 × 有沒有 NVIDIA × 加速包狀態）：設定選 CPU 絕不用內顯（U1）；任何失敗都退回 CPU
D 時序：載入前後的當機記號、子行程當掉／卡住／沒有結果、試跑結果只在成功時記住
E 真視窗：提示列（寫清楚大小、按了才下載、「不用了」記住）、設定視窗的「內顯」選項
F 這台電腦真的有內顯加速包時：真的子行程試跑、真的辨識（語音、靜音、鈴聲）、CPU 用量對照
"""
from __future__ import annotations

import hashlib
import io
import json
import os
import sys
import tempfile
import threading
import time
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
os.environ.setdefault("TLT_QUIET_NOTIFY", "1")

import numpy as np  # noqa: E402

import app.config as cfg_mod  # noqa: E402

REAL_PACKS = cfg_mod.OFFLINE_MODELS_DIR  # F 段用真的加速包（開發環境的 offline_models）；其他段都在暫存資料夾
_TMP = Path(tempfile.mkdtemp(prefix="tlt_329_"))
cfg_mod.USER_DATA_DIR = _TMP
cfg_mod.CONFIG_PATH = _TMP / "config.json"

from app import igpu_asr as ig  # noqa: E402
from app import vad_asr as va  # noqa: E402
from app import whisper_cpp as wc  # noqa: E402
from app.config import AppConfig  # noqa: E402

ig.MARKER_PATH = _TMP / "igpu_asr.loading"  # 測試絕不碰真的當機記號
FAILS: list = []
SKIPPED: list = []
RADEON = (1, "AMD Radeon(TM) Graphics", 9000, 16000)
NVIDIA = (0, "NVIDIA GeForce RTX 5070 Ti Laptop GPU", 11000, 12000)
INTEL = (0, "Intel(R) Iris(R) Xe Graphics", 7000, 8000)


def check(name, cond, detail=""):
    print(("  PASS  " if cond else "  FAIL  ") + name + ("" if cond else f"  -> {str(detail)[:500]}"), flush=True)
    if not cond:
        FAILS.append(name)


# ------------------------------------------------------------------ A
def section_rules():
    print("A. 選裝置、提示條件、當機記號（不碰驅動）")
    check("只有 NVIDIA：不用（NVIDIA 走 CUDA）", ig.pick_device([NVIDIA]) is None)
    check("NVIDIA＋內顯：選內顯", ig.pick_device([NVIDIA, RADEON]) == RADEON)
    check("Intel 內顯", ig.pick_device([INTEL]) == INTEL)
    check("軟體模擬的不算", ig.pick_device([(0, "llvmpipe (LLVM 17.0)", 0, 0), (1, "Microsoft Basic Render Driver", 0, 0)]) is None)
    check("設定指定名稱（不分大小寫的一部分）", ig.pick_device([INTEL, RADEON], "radeon") == RADEON)
    check("指定 NVIDIA 也可以（使用者自己選的）", ig.pick_device([NVIDIA, RADEON], "rtx") == NVIDIA)
    check("指定的名稱找不到 → 沒有，不偷換別的", ig.pick_device([INTEL], "radeon") is None)
    check("沒有裝置", ig.pick_device([]) is None)

    check("有內顯、有 Vulkan、沒有 NVIDIA → 值得問", ig.should_offer(["Intel(R) UHD Graphics"], True))
    check("沒有 Vulkan → 不問", not ig.should_offer(["Intel(R) UHD Graphics"], False))
    check("有 NVIDIA 的電腦不主動問（換成內顯是變差）", not ig.should_offer(["NVIDIA GeForce RTX 4060", "AMD Radeon(TM) Graphics"], True))
    check("只有基本顯示驅動 → 不問", not ig.should_offer(["Microsoft Basic Render Driver"], True))
    check("沒有顯示卡名稱 → 不問", not ig.should_offer([], True))
    names = ig.display_adapters()
    check("真的列得出這台的顯示卡名稱（不碰 Vulkan）", isinstance(names, list) and all(isinstance(n, str) and n for n in names), names)

    check("語音模型 small 以上才用 small 包", ig.wants_small("small") and ig.wants_small("large-v3-turbo") and ig.wants_small("medium")
          and not ig.wants_small("base") and not ig.wants_small("tiny") and not ig.wants_small(""))

    mk = _TMP / "a_marker"
    check("沒有記號＝0 次", ig.crash_count(mk) == 0 and not ig.disabled_by_crash(mk))
    check("載入前記一次", ig.mark_loading(mk) == 1 and ig.crash_count(mk) == 1 and not ig.disabled_by_crash(mk))
    check("成功就清掉", (ig.mark_ok(mk), ig.crash_count(mk))[1] == 0)
    ig.mark_loading(mk)
    ig.mark_loading(mk)
    check(f"連續 {ig.CRASH_LIMIT} 次沒清掉＝停用", ig.disabled_by_crash(mk))
    g0 = ig.generation()
    ig.retry(mk)
    check("使用者說再試一次：清掉記號、下一次辨識重新選引擎", not ig.disabled_by_crash(mk) and ig.generation() == g0 + 1)
    mk.write_text("亂七八糟", encoding="utf-8")
    check("記號檔內容壞掉不會當", ig.crash_count(mk) == 0)

    check("編碼長度：短句用下限、長句照句長、不超過 30 秒", wc.audio_ctx_for(16000) == wc.CTX_FLOOR
          and wc.audio_ctx_for(20 * 16000) == 20 * 50 + wc.CTX_PAD and wc.audio_ctx_for(40 * 16000) == wc.CTX_MAX)
    check("詞彙表在前、提示句在後", wc.join_prompt("以下是普通話。", "ASAP, ETA") == "ASAP, ETA 以下是普通話。"
          and wc.join_prompt(None, None) == "" and wc.join_prompt(" ", "A") == "A")
    check("卡在重複的文字壓縮比很高，正常句子不會", wc.compression_ratio("詞曲 " + "曲 " * 80) > 2.4
          and wc.compression_ratio("The quarterly budget review starts at nine tomorrow morning.") < 1.5
          and wc.compression_ratio("好的，我們明天早上九點開會討論預算。") < 1.5 and wc.compression_ratio("") == 0.0)
    check("最多解幾個符號跟著句長（真人最快每秒 7 個；1.4 秒的底噪不再重複到 220 個）",
          wc.max_tokens_for(int(1.4 * 16000)) == 60 and wc.max_tokens_for(5 * 16000) == 132
          and wc.max_tokens_for(5 * 16000) > 3 * 7 * 5 and wc.max_tokens_for(0) == wc.TOKENS_BASE)
    # 中文＋加強氣音辨識、4 分鐘底噪實測冒出的兩句（CPU 引擎同樣條件 0 句）
    short_rep = "詞曲 曲曲 曲 曲 曲 曲 曲 曲"
    check("短短的重複句壓縮比抓不到（所以要另外數）", wc.compression_ratio(short_rep) < 2.2, f"{wc.compression_ratio(short_rep):.2f}")
    check("短短一句幾乎都是同一個字 → 算卡在重複", wc.stuck_repeat(short_rep) and wc.stuck_repeat("no no no no no no no")
          and wc.stuck_repeat("Okay. Okay. Okay. Okay. Okay. Okay."))
    check("真的會講的話不算卡在重複", not any(wc.stuck_repeat(t) for t in (
        "對對對", "對對對對對", "哈哈哈哈哈", "我我我覺得我們應該先看預算", "好的好的好的，那我們開始吧",
        "The quarterly budget review starts at nine tomorrow morning.", "No, no, no, that is not what I said.",
        "that that that is the point", "一二三四五六七八九十", "")))
    zh_prompt = "以下是繁體中文的會議內容。"
    check("把提示句念出來 → 不要", wc.prompt_echo("以下是繁體中文的會議內容。", zh_prompt) and wc.prompt_echo(" 以下是繁體中文的會議內容", zh_prompt)
          and wc.prompt_echo("繁體中文的會議內容。", zh_prompt))
    check("正常的話、很短的重疊、沒有提示句都不算", not any((
        wc.prompt_echo("以下是今天的會議內容。", zh_prompt), wc.prompt_echo("會議內容", zh_prompt), wc.prompt_echo("中文", zh_prompt),
        wc.prompt_echo("以下是繁體中文的會議內容。", None), wc.prompt_echo("", zh_prompt),
        wc.prompt_echo("以下是繁體中文的會議內容，我們先看第一頁。", zh_prompt))))

    class P:  # 結構對不上（欄位位移）時的樣子
        thold_pt, thold_ptsum, temperature_inc, entropy_thold, logprob_thold, no_speech_thold = 0.01, 0.01, 0.2, 2.4, -1.0, 0.6
        n_threads, language, beam_size, greedy_best_of = 4, b"en", 5, 5

    check("結構預設值都對 → 可以用", wc.layout_problem(P, wc.STRATEGY_BEAM) == "" and wc.layout_problem(P, wc.STRATEGY_GREEDY) == "")
    P.entropy_thold = 0.0
    check("預設值不對 → 拒絕用這個 DLL", "entropy_thold" in wc.layout_problem(P, wc.STRATEGY_BEAM))

    for a in (ig.RUNTIME, ig.MODEL_BASE, ig.MODEL_SMALL):
        check(f"寫死的下載：{a.name}（https、固定版本、SHA256）", a.url.startswith("https://") and len(a.sha256) == 64 and a.size > 1_000_000
              and ("api.nuget.org/v3-flatcontainer/whisper.net.runtime.vulkan/1.9.1/" in a.url
                   or "huggingface.co/ggerganov/whisper.cpp/resolve/5359861c739e955e79d9a303bcbc70fb988958b1/" in a.url), a.url)
    check("第一包不到 100 MB（提示上寫的大小）", 85 < ig.IgpuPack.download_mb(ig.PACK_ID) < 100, ig.IgpuPack.download_mb(ig.PACK_ID))
    check("五個 DLL 都有寫死的大小與 SHA256", set(ig.DLLS) == set(wc.DLL_NAMES) and all(len(h) == 64 and s > 0 for s, h in ig.DLLS.values()))


# ------------------------------------------------------------------ B
def _fake_files():
    dlls = {n: (f"DLL-{n}-".encode() * 50) for n in wc.DLL_NAMES}
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        for n, data in dlls.items():
            zf.writestr(ig.RUNTIME_PREFIX + n, data)
        zf.writestr(ig.RUNTIME_PREFIX + "evil.dll", b"EVIL")
        zf.writestr("build/win-x64/../../../evil.txt", b"EVIL")
        zf.writestr("lib/net8.0/Whisper.net.Runtime.Vulkan.dll", b"MANAGED")
    return dlls, buf.getvalue(), b"BASE-MODEL" * 400, b"SMALL-MODEL" * 900


class _Patched:
    """把寫死的網址與雜湊換成假的小檔案（下載、驗證、解壓的程式碼都是真的）。"""

    def __init__(self):
        self.dlls, self.nupkg, self.base, self.small = _fake_files()
        self.files = {"rt.nupkg": self.nupkg, "base.bin": self.base, "small.bin": self.small}
        self.served: list = []
        self.saved = (ig.RUNTIME, ig.MODEL_BASE, ig.MODEL_SMALL, ig.DLLS)

    def art(self, name):
        data = self.files[name]
        return ig.Artifact(name, f"https://example.invalid/{name}", hashlib.sha256(data).hexdigest(), len(data))

    def __enter__(self):
        ig.RUNTIME, ig.MODEL_BASE, ig.MODEL_SMALL = self.art("rt.nupkg"), self.art("base.bin"), self.art("small.bin")
        ig.DLLS = {n: (len(d), hashlib.sha256(d).hexdigest()) for n, d in self.dlls.items()}
        return self

    def __exit__(self, *_a):
        ig.RUNTIME, ig.MODEL_BASE, ig.MODEL_SMALL, ig.DLLS = self.saved

    def client(self):
        import httpx

        def handler(req):
            name = req.url.path.rsplit("/", 1)[-1]
            self.served.append(name)
            return httpx.Response(200, content=self.files[name])

        return httpx.Client(transport=httpx.MockTransport(handler))

    def install(self, pack, cancel=None):
        with self.client() as cli:
            pack.install(lambda f, s: None, cancel or threading.Event(), client=cli)


def section_pack():
    print("B. 加速包：下載、驗證、解壓、刪除（假的下載伺服器）")
    with _Patched() as fx:
        base_dir = _TMP / "packs1"
        pack = ig.IgpuPack(base_dir, ig.PACK_ID)
        small = ig.IgpuPack(base_dir, ig.SMALL_PACK_ID)
        check("還沒裝", not pack.is_installed() and ig.model_for("base", base_dir) == (None, ""))
        g0 = ig.generation()
        fx.install(pack)
        check("裝好了", pack.is_installed())
        check("抓了推論程式與 base 模型，沒抓 small", sorted(fx.served) == ["base.bin", "rt.nupkg"], fx.served)
        got = sorted(p.name for p in pack.runtime_dir.iterdir())
        check("解出來的只有寫死的五個 DLL", got == sorted(wc.DLL_NAMES), got)
        check("壓縮檔裡多的檔案、路徑跳脫都不解", not any(p.name.startswith("evil") for p in base_dir.rglob("*"))
              and not (_TMP / "evil.txt").exists() and not (_TMP.parent / "evil.txt").exists())
        check("下載暫存清掉、有安裝紀錄", not (pack.dir / ".download").exists() and pack.manifest().get("runtime_sha256") == ig.RUNTIME.sha256)
        check("裝好＝下一次辨識會重新選引擎", ig.generation() == g0 + 1)
        check("只裝第一包：內顯用 base（不管設定的模型多大）", ig.model_for("large-v3-turbo", base_dir)[1] == "base"
              and ig.model_for("base", base_dir)[0].model_path == pack.model_path)
        fx.served.clear()
        fx.install(small)
        check("small 包只抓 small 模型", fx.served == ["small.bin"] and small.is_installed(), fx.served)
        check("設定的模型是 small 以上 → 用 small；base → 還是 base", ig.model_for("small", base_dir)[1] == "small"
              and ig.model_for("large-v3-turbo", base_dir)[0].model_path == small.model_path and ig.model_for("base", base_dir)[1] == "base")

        # DLL 正在用（Windows 刪不掉）時刪包：要立刻算沒裝；再裝一次驗過雜湊就沿用留下來的 DLL，不用重抓、不用重開
        held = open(pack.runtime_dir / "whisper.dll", "rb")  # noqa: SIM115
        try:
            pack.uninstall()
            check("刪除：先刪安裝紀錄，DLL 被占用也算已移除", not pack.is_installed() and (pack.runtime_dir / "whisper.dll").exists())
            fx.served.clear()
            fx.install(pack)
            check("再裝一次：被占用的 DLL 內容一樣就留著，裝得起來", pack.is_installed() and "base.bin" in fx.served, fx.served)
            # 被占用的 DLL 內容不一樣（換了版本）→ 換不掉，要請使用者重開，不可以裝成半套
            pack.uninstall()
            ig.DLLS = dict(ig.DLLS, **{"whisper.dll": (ig.DLLS["whisper.dll"][0], "0" * 64)})
            err = ""
            try:
                fx.install(pack)
            except RuntimeError as e:
                err = str(e)
            check("被占用的舊 DLL 內容不同 → 失敗並說明，不算安裝", ("SHA256" in err or "重新啟動" in err) and not pack.is_installed(), err)
        finally:
            held.close()

    with _Patched() as fx:
        fx.files["base.bin"] = b"TAMPERED!!" + fx.files["base.bin"][10:]  # 同大小、內容被改
        p2 = ig.IgpuPack(_TMP / "packs2", ig.PACK_ID)
        err = ""
        try:
            fx.install(p2)
        except RuntimeError as e:
            err = str(e)
        check("模型 SHA256 不符 → 失敗、不算安裝、壞檔刪掉", "SHA256" in err and not p2.is_installed() and not p2.model_path.exists(), err)

    with _Patched() as fx:
        ig.DLLS = dict(ig.DLLS, **{"ggml-vulkan-whisper.dll": (ig.DLLS["ggml-vulkan-whisper.dll"][0], "f" * 64)})
        p3 = ig.IgpuPack(_TMP / "packs3", ig.PACK_ID)
        err = ""
        try:
            fx.install(p3)
        except RuntimeError as e:
            err = str(e)
        check("壓縮檔裡的 DLL 跟寫死的雜湊不同 → 失敗、不放進推論程式資料夾", "推論程式驗證失敗" in err and not p3.is_installed()
              and not (p3.runtime_dir / "ggml-vulkan-whisper.dll").exists(), err)

    with _Patched() as fx:
        p4 = ig.IgpuPack(_TMP / "packs4", ig.PACK_ID)
        ev = threading.Event()
        ev.set()
        err = None
        try:
            fx.install(p4, ev)
        except BaseException as e:  # noqa: BLE001
            err = e
        check("取消下載 → 不算安裝", err is not None and not p4.is_installed(), err)

    with _Patched() as fx:
        from app import offline_nmt as on

        mgr = on.OfflineNmtManager(_TMP / "packs5")
        rows = {r["pack_id"]: r for r in mgr.list_packs()}
        check("📦 清單裡有兩個內顯加速包（未下載）", ig.PACK_ID in rows and ig.SMALL_PACK_ID in rows
              and not rows[ig.PACK_ID]["installed"] and "未下載" in rows[ig.PACK_ID]["status_text"], list(rows))
        check("清單標題與說明講清楚用途", "內顯" in rows[ig.PACK_ID]["title"] and "CPU" in rows[ig.PACK_ID]["note"]
              and "先裝" in rows[ig.SMALL_PACK_ID]["note"], rows[ig.PACK_ID])
        ok = mgr.download_pack(ig.SMALL_PACK_ID)
        st = next(r for r in mgr.list_packs() if r["pack_id"] == ig.SMALL_PACK_ID)["status_text"]
        check("沒有第一包就下載 small → 失敗並說要先下載哪一包", ok is False and "請先下載" in st and not mgr.is_installed(ig.SMALL_PACK_ID), st)
        real_install = ig.IgpuPack.install
        ig.IgpuPack.install = lambda self, prog, cancel, client=None: real_install(self, prog, cancel, client=fx.client())
        try:
            ok = mgr.download_pack(ig.PACK_ID)
        finally:
            ig.IgpuPack.install = real_install
        check("從清單下載第一包", ok is True and mgr.is_installed(ig.PACK_ID))
        mgr.delete_pack(ig.PACK_ID)
        check("從清單刪除", not mgr.is_installed(ig.PACK_ID))


# ------------------------------------------------------------------ C
class FakeFw:
    loads: list = []
    cuda_error = ""

    def __init__(self, model, device="auto", compute_type="default", cpu_threads=0, **_kw):
        FakeFw.loads.append((model, device))
        if device == "cuda" and FakeFw.cuda_error:
            raise RuntimeError(FakeFw.cuda_error)
        self.model, self.device = model, device

    def transcribe(self, *_a, **_kw):
        return iter(()), None


class FakeIgpuModel:
    def __init__(self, size):
        self.size = size

    def transcribe(self, *_a, **_kw):
        return [], wc.Info("en")


def section_choice():
    print("C. 引擎怎麼選（設定 × 有沒有 NVIDIA × 加速包狀態）")
    import faster_whisper

    saved = (va.probe_cuda_whisper_safe, va.cuda_device_count_safe, faster_whisper.WhisperModel, ig.load_model)
    faster_whisper.WhisperModel = FakeFw
    calls: list = []
    mode = {"igpu": "ok", "cuda": True, "nvidia": 1}

    def fake_probe_cuda(*_a, **_k):
        return (True, "CUDA OK") if mode["cuda"] else (False, "找不到 NVIDIA 顯示卡" if mode["nvidia"] == 0 else "CUDA failed: out of memory")

    def fake_load(whisper_model, threads, want_device="", notify=None, **_k):
        calls.append((whisper_model, want_device))
        if mode["igpu"] == "ok":
            size = "small" if ig.wants_small(whisper_model) else "base"
            return FakeIgpuModel(size), f"內顯 Vulkan（AMD Radeon(TM) Graphics，{size}）"
        if mode["igpu"] == "boom":
            raise ValueError("沒料到的錯")
        raise ig.IgpuUnavailable({"missing": "內顯加速包還沒下載", "crashed": "已停用", "failed": "內顯試跑時程式結束（停在 devices，退出碼 0xC0000005）",
                                  "no_device": "沒有找到可以用的內顯"}[mode["igpu"]], mode["igpu"])

    va.probe_cuda_whisper_safe = fake_probe_cuda
    va.cuda_device_count_safe = lambda: mode["nvidia"]
    ig.load_model = fake_load

    def run(device, model="base", igpu="ok", cuda=True, nvidia=1, ctype="int8_float16"):
        mode.update(igpu=igpu, cuda=cuda, nvidia=nvidia)
        calls.clear()
        FakeFw.loads.clear()
        status: list = []
        asr = va.WhisperASR(AppConfig(asr_provider="local_whisper", whisper_model=model, whisper_device=device,
                                      whisper_compute_type=ctype), status.append)
        asr.warmup()
        return asr, status

    try:
        asr, st = run("igpu")
        check("設定選內顯、加速包可用 → 用內顯", isinstance(asr._model, FakeIgpuModel) and asr.backend_label.startswith("內顯 Vulkan")
              and FakeFw.loads == [] and not asr.gpu_fallback and asr.igpu_problem is None, (asr.backend_label, FakeFw.loads))
        check("狀態列說明用的是哪張顯示卡", any("Radeon" in s for s in st), st)
        check("內顯正常時按開始不會重新載入", asr.retry_gpu() is False)

        asr, st = run("cpu")
        check("設定選 CPU → 絕不用內顯（U1：設定大於自動邏輯）", calls == [] and asr._model.device == "cpu" and asr.backend_label == "CPU int8",
              (calls, asr.backend_label))
        asr, st = run("cuda")
        check("設定選 CUDA → 不碰內顯", calls == [] and asr._model.device == "cuda")
        asr, st = run("auto", model="large-v3-turbo")
        check("自動、NVIDIA 正常 → CUDA，不碰內顯", calls == [] and asr._model.device == "cuda" and asr._model.model == "large-v3-turbo")
        asr, st = run("auto", model="large-v3-turbo", cuda=False, nvidia=1)
        check("自動、有 NVIDIA 但暫時不能用 → 照舊退回 CPU base、下次再試顯示卡，不改走內顯",
              calls == [] and asr._model.device == "cpu" and asr._model.model == "base" and bool(asr.gpu_fallback), (calls, asr.backend_label))
        asr, st = run("auto", cuda=False, nvidia=-1)
        check("自動、驅動現在不正常（不知道有沒有 NVIDIA）→ 不走內顯", calls == [] and asr._model.device == "cpu")
        asr, st = run("auto", cuda=False, nvidia=0)
        check("自動、沒有 NVIDIA、加速包可用 → 用內顯，不再說「顯示卡不能用」", isinstance(asr._model, FakeIgpuModel) and not asr.gpu_fallback
              and asr.retry_gpu() is False, (asr.backend_label, asr.gpu_fallback))
        g = ig.generation()
        check("這時加速包裝好／刪掉 → 下一次辨識重新選引擎", not asr.needs_model_load() and (ig._bump(), asr.needs_model_load())[1]
              and ig.generation() == g + 1)
        asr, st = run("auto", cuda=False, nvidia=0, igpu="missing")
        check("自動、沒有 NVIDIA、沒裝加速包 → 跟以前一樣跑 CPU，不多說話", asr._model.device == "cpu" and "內顯" not in asr.backend_label
              and not any("內顯" in s for s in st), (asr.backend_label, st))
        check("…而且沒有偷偷下載", calls == [("base", "")])

        asr, st = run("igpu", igpu="missing")
        check("選了內顯但沒裝加速包 → CPU，說明寫清楚", asr._model.device == "cpu" and "內顯加速包還沒下載" in asr.backend_label
              and asr.igpu_problem[0] == "missing" and asr.retry_gpu() is False, asr.backend_label)
        asr, st = run("igpu", igpu="failed")
        check("內顯試跑失敗（子行程當掉）→ CPU，說明寫清楚", asr._model.device == "cpu" and "內顯這次不能用" in asr.backend_label
              and any("改用 CPU" in s for s in st), (asr.backend_label, st))
        mode["igpu"] = "ok"
        check("…下次按開始再試一次，好了就改回內顯", asr.retry_gpu() is True and (asr.warmup(), isinstance(asr._model, FakeIgpuModel))[1])
        asr, st = run("igpu", igpu="crashed")
        check("連續當機已停用 → CPU，不會每次按開始都重試", asr._model.device == "cpu" and "內顯已停用" in asr.backend_label
              and asr.retry_gpu() is False, asr.backend_label)
        asr, st = run("igpu", igpu="no_device")
        check("找不到可用的內顯 → CPU", asr._model.device == "cpu" and "找不到可用的內顯" in asr.backend_label, asr.backend_label)
        asr, st = run("igpu", igpu="boom")
        check("載入時任何沒料到的錯 → 也是退回 CPU，辨識不停擺", asr._model.device == "cpu" and asr.igpu_problem is not None, asr.backend_label)
        asr, st = run("igpu", model="large-v3-turbo", igpu="failed")
        check("內顯不能用而設定的是大模型 → CPU 暫用 base（大模型在 CPU 跟不上）", asr._model.model == "base" and "暫用 base" in asr.backend_label,
              asr.backend_label)
        check("不改使用者的設定", asr._cfg.whisper_model == "large-v3-turbo" and asr._cfg.whisper_device == "igpu")
        asr, st = run("igpu", model="small")
        check("設定的模型傳給內顯（small 以上用 small 包）", calls == [("small", "")] and "small" in asr.backend_label, calls)
        asr, st = run("igpu", ctype="ultra_low_mem")
        check("極省記憶體模式照舊（CPU），不碰內顯", calls == [] and "極省記憶體" in asr.backend_label)
        mode.update(igpu="ok")
        calls.clear()
        cfg = AppConfig(asr_provider="local_whisper", whisper_model="base", whisper_device="igpu", igpu_device="Arc")
        asr = va.WhisperASR(cfg, lambda *_: None)
        asr.warmup()
        check("設定指定的顯示卡名稱傳下去", calls == [("base", "Arc")], calls)
        asr.transcribe(np.zeros(16000, np.float32), is_final=False)
        check("引擎沒給每個詞的時間 → 導讀退回照速度前進（last_words 是 None）", asr.last_words is None)
    finally:
        va.probe_cuda_whisper_safe, va.cuda_device_count_safe, faster_whisper.WhisperModel, ig.load_model = saved


# ------------------------------------------------------------------ D
PY = sys.executable


def _child(code):
    """假的子行程：python -c <code> <結果檔>。"""
    return lambda out: [PY, "-c", code, str(out)]


def section_timing():
    print("D. 時序：當機記號、子行程當掉／卡住、試跑結果的記憶")
    rt, model = _TMP / "rt", _TMP / "m.bin"
    ok_code = "import sys,json;open(sys.argv[1],'w',encoding='utf-8').write(json.dumps({'stage':'done','ok':True,'device':1,'name':'AMD Radeon(TM) Graphics','load_s':0.1,'decode_s':0.2}))"
    ig._PROBE_OK.clear()
    r = ig.probe(rt, model, cmd=_child(ok_code))
    check("子行程正常 → 可以用，帶回裝置名稱", r.get("ok") is True and r.get("name") == "AMD Radeon(TM) Graphics", r)
    n = {"runs": 0}

    def counting(out):
        n["runs"] += 1
        return [PY, "-c", ok_code, str(out)]

    ig.probe(rt, model, cmd=counting)
    check("成功的結果同一次執行不重複試", n["runs"] == 0)
    ig._bump()
    ig.probe(rt, model, cmd=counting)
    check("加速包換過之後會重新試", n["runs"] == 1)

    ig._PROBE_OK.clear()
    r = ig.probe(rt, model, cmd=_child("import os;os._exit(5)"))
    check("子行程一開始就死 → 不能用，說明有退出碼", r.get("ok") is False and "0x00000005" in r.get("reason", "") and "沒有開始" in r["reason"], r)
    die = "import sys,json,os;open(sys.argv[1],'w',encoding='utf-8').write(json.dumps({'stage':'devices'}));os._exit(-1073741819)"
    r = ig.probe(rt, model, cmd=_child(die))
    check("子行程列顯示卡時當掉（存取違規）→ 不能用，說明停在哪一步", r.get("ok") is False and "devices" in r.get("reason", "")
          and "0xC0000005" in r["reason"], r)
    r2 = ig.probe(rt, model, cmd=counting)
    check("失敗不會被記住（下次還會再試）", n["runs"] == 2 and r2.get("ok") is True)
    ig._PROBE_OK.clear()
    t0 = time.time()
    r = ig.probe(rt, model, timeout=1.5, cmd=_child("import time;time.sleep(30)"))
    check("子行程卡住 → 逾時算失敗，不會一直等", r.get("ok") is False and "沒有回應" in r.get("reason", "") and time.time() - t0 < 10, r)
    r = ig.probe(rt, model, cmd=_child("pass"))
    check("子行程正常結束卻沒有結果 → 不能用", r.get("ok") is False, r)
    nodev = "import sys,json;open(sys.argv[1],'w',encoding='utf-8').write(json.dumps({'stage':'pick','ok':False,'kind':'no_device','reason':'沒有找到可以用的內顯'}))"
    r = ig.probe(rt, model, cmd=_child(nodev))
    check("子行程說沒有可用的顯示卡", r.get("ok") is False and r.get("kind") == "no_device", r)
    r = ig.probe(rt, model, cmd=lambda out: [str(_TMP / "不存在的程式.exe")])
    check("子行程啟動不了 → 不能用（不丟例外）", r.get("ok") is False, r)

    # 真的 run_probe_child，但推論程式資料夾是空的：例外寫回結果檔、不當掉
    out = _TMP / "child.json"
    rc = ig.run_probe_child([str(out), str(_TMP / "no_runtime"), str(model), "-"])
    data = json.loads(out.read_text(encoding="utf-8"))
    check("子行程裡出例外 → 寫回原因（父行程退回 CPU）", rc != 0 and data.get("ok") is False and data.get("stage") == "load_dll", data)

    # load_model：記號檔在「App 自己載入」那一段前後的樣子
    with _Patched() as fx:
        base_dir = _TMP / "packs_d"
        fx.install(ig.IgpuPack(base_dir, ig.PACK_ID))
        mk = _TMP / "d_marker"
        seen: dict = {}

        class FakeLib:
            def devices(self):
                return seen.get("devices", [NVIDIA, RADEON])

        class FakeModel:
            def __init__(self, lib, path, dev, threads=4, device_name=""):
                seen["marker_during_load"] = ig.crash_count(mk)
                seen["dev"] = (dev, device_name, threads)
                if seen.get("boom"):
                    raise RuntimeError("out of device memory")

            def transcribe(self, *_a, **_k):
                seen["marker_during_first_decode"] = ig.crash_count(mk)
                return [], wc.Info("en")

        probes: list = []

        def probe_ok(runtime, model_path, want):
            probes.append(want)
            return {"ok": True, "device": 1, "name": RADEON[1], "load_s": 0.1, "decode_s": 0.2}

        saved = (wc.lib_for, wc.WhisperCppModel)
        wc.lib_for, wc.WhisperCppModel = (lambda _rt: FakeLib()), FakeModel
        try:
            m, label = ig.load_model("base", 3, "", None, base_dir=base_dir, marker=mk, probe_fn=probe_ok)
            check("載入與第一次辨識期間記號在、成功後清掉", seen["marker_during_load"] == 1 and seen["marker_during_first_decode"] == 1
                  and ig.crash_count(mk) == 0, seen)
            check("載入到試跑選的那張顯示卡，說明文字有名稱與模型", seen["dev"] == (1, RADEON[1], 3) and "Radeon" in label and "base" in label, (seen, label))
            seen["boom"] = True
            kind = ""
            try:
                ig.load_model("base", 3, "", None, base_dir=base_dir, marker=mk, probe_fn=probe_ok)
            except ig.IgpuUnavailable as e:
                kind = e.kind
            check("接得住的載入失敗不算當機（記號清掉、下次可再試）", kind == "failed" and ig.crash_count(mk) == 0)
            seen["boom"] = False
            seen["devices"] = [NVIDIA, INTEL]
            kind = ""
            try:
                ig.load_model("base", 3, "", None, base_dir=base_dir, marker=mk, probe_fn=probe_ok)
            except ig.IgpuUnavailable as e:
                kind = e.kind
            check("顯示卡清單跟試跑時不一樣 → 不用（不會載到別張卡）", kind == "failed" and ig.crash_count(mk) == 0)
            seen["devices"] = [NVIDIA, RADEON]

            ig.mark_loading(mk)  # 上一次開著 App 載入時整個行程死掉：記號留著
            probes.clear()
            ig.load_model("base", 3, "", None, base_dir=base_dir, marker=mk, probe_fn=probe_ok)
            check("當過一次：還會再試一次，成功就清掉", probes == [""] and ig.crash_count(mk) == 0)
            ig.mark_loading(mk)
            ig.mark_loading(mk)  # 連續兩次死在載入中
            probes.clear()
            kind = ""
            try:
                ig.load_model("base", 3, "", None, base_dir=base_dir, marker=mk, probe_fn=probe_ok)
            except ig.IgpuUnavailable as e:
                kind = e.kind
            check("連續當兩次 → 停用：不試跑、不載入", kind == "crashed" and probes == [])
            ig.retry(mk)
            ig.load_model("base", 3, "", None, base_dir=base_dir, marker=mk, probe_fn=probe_ok)
            check("使用者在設定重新選內顯 → 再試", probes == [""])

            probes.clear()
            kind = ""
            try:
                ig.load_model("base", 3, "", None, base_dir=base_dir, marker=mk,
                              probe_fn=lambda *_a: {"ok": False, "kind": "failed", "reason": "內顯試跑時程式結束"})
            except ig.IgpuUnavailable as e:
                kind = e.kind
            check("試跑失敗 → 根本不在 App 裡載入（記號沒動）", kind == "failed" and ig.crash_count(mk) == 0)
            kind = ""
            try:
                ig.load_model("base", 3, "", None, base_dir=_TMP / "nothing_here", marker=mk, probe_fn=probe_ok)
            except ig.IgpuUnavailable as e:
                kind = e.kind
            check("沒裝加速包 → missing，不試跑", kind == "missing")
        finally:
            wc.lib_for, wc.WhisperCppModel = saved


# ------------------------------------------------------------------ E
def section_window():
    print("E. 真視窗：提示列與設定視窗")
    from PySide6.QtCore import QMetaObject, QObject
    from PySide6.QtQuick import QQuickItem
    from PySide6.QtWidgets import QApplication

    from app import offline_nmt as on
    from app import ui_overlay as uo

    app = QApplication.instance() or QApplication([])

    def pump(sec):
        end = time.time() + sec
        while time.time() < end:
            app.processEvents()
            time.sleep(0.01)

    def click(btn):
        QMetaObject.invokeMethod(btn, "clicked")  # 跟滑鼠按下去走同一個 onClicked

    saved_offer = ig.should_offer
    offer = {"v": True}
    ig.should_offer = lambda *a, **k: offer["v"]
    cfg = AppConfig(asr_provider="local_whisper", whisper_model="base", whisper_device="cpu", whisper_compute_type="int8")
    engine, bridge = uo.create_overlay_engine(app, cfg)
    win = engine.rootObjects()[0]
    downloads: list = []
    trays: list = []
    emitted: list = []
    try:
        mgr = on.OfflineNmtManager(_TMP / "packs_e")
        bridge._offline_mgr = mgr
        bridge._ensure_offline_mgr = lambda: mgr
        bridge.start_pack_download = lambda pid, on_update=None: (downloads.append(pid), True)[1]
        bridge.notify_tray = lambda t, m, delay_ms=0: trays.append((t, m))
        bridge.config_updated.connect(lambda c: emitted.append(c.whisper_device))
        bar = win.findChild(QQuickItem, "igpuHintBar")
        check("視窗裡有提示列", bar is not None)
        if bar is None:
            return
        cpu_info = "UI: D3D11 GPU | ASR: CPU int8 | 譯: Google | 聲紋: 關閉"
        bridge.set_ready_state(True)
        bridge.set_backend_info(cpu_info)
        pump(0.3)
        check("還沒開始監聽：不問（啟動、準備好都不問）", not bar.property("visible") and bridge.igpuHintText == "")
        bridge.set_running_state(True)
        pump(0.3)
        check("開始監聽、用 CPU 跑、這台有內顯 → 提示列出現", bool(bar.property("visible")) and bar.height() > 20, bridge.igpuHintText)
        check("提示寫了大小與退回 CPU", "92 MB" in bridge.igpuHintText and "CPU" in bridge.igpuHintText and bridge.igpuHintAction == "下載並啟用",
              (bridge.igpuHintText, bridge.igpuHintAction))
        check("提示出現不等於下載：還沒按之前什麼都沒抓（U27）", downloads == [])
        accept = win.findChild(QObject, "igpuHintAccept")
        dismiss = win.findChild(QObject, "igpuHintDismiss")
        check("有「下載並啟用」與「不用了」兩個按鈕", accept is not None and dismiss is not None
              and accept.property("text") == "下載並啟用" and dismiss.property("text") == "不用了")

        click(dismiss)
        pump(0.2)
        check("按「不用了」→ 收起來、存檔記住", not bar.property("visible") and bridge._cfg.igpu_hint_off is True
              and AppConfig.load().igpu_hint_off is True and downloads == [])
        bridge.set_running_state(False)
        bridge.set_running_state(True)
        bridge.set_backend_info(cpu_info)
        pump(0.2)
        check("之後再開始監聽都不再問", not bar.property("visible"))

        bridge._cfg.igpu_hint_off = False
        for name, setup in (
            ("這台沒有內顯／有 NVIDIA", lambda: (offer.update(v=False), setattr(bridge, "_igpu_offer_ok", None))),
            ("語音辨識不是用 CPU 跑（CUDA）", lambda: bridge.set_backend_info("UI: D3D11 GPU | ASR: CUDA float16 (GPU) | 譯: Google | 聲紋: 關閉")),
            ("已經在用內顯", lambda: bridge.set_backend_info("UI: D3D11 GPU | ASR: 內顯 Vulkan（AMD Radeon(TM) Graphics，base） | 譯: Google | 聲紋: 關閉")),
            ("雲端語音辨識", lambda: setattr(bridge._cfg, "asr_provider", "openai_compatible_stt")),
            ("極省記憶體模式", lambda: setattr(bridge._cfg, "whisper_compute_type", "ultra_low_mem")),
        ):
            offer["v"] = True
            bridge._igpu_offer_ok = None
            bridge._cfg.asr_provider, bridge._cfg.whisper_compute_type = "local_whisper", "int8"
            bridge._backend_info = cpu_info
            setup()
            bridge._igpu_hint_check()
            pump(0.1)
            check(f"不問：{name}", not bar.property("visible"), bridge.igpuHintText)
        offer["v"] = True
        bridge._igpu_offer_ok = None
        bridge._cfg.asr_provider, bridge._cfg.whisper_compute_type = "local_whisper", "int8"
        bridge.set_backend_info(cpu_info)
        pump(0.2)
        check("條件回來 → 提示列再出現", bool(bar.property("visible")))

        # 按「下載並啟用」：這時才開始下載；下載完把推理裝置改成內顯
        click(accept)
        pump(0.2)
        check("按了才開始下載，抓的是第一包", downloads == [ig.PACK_ID] and not bar.property("visible"), downloads)
        check("下載中不會改設定", bridge._cfg.whisper_device == "cpu" and emitted == [])
        with _Patched() as fx:
            fx.install(mgr.igpu[ig.PACK_ID])
            bridge._on_pack_dl_finished(ig.PACK_ID, True)
            pump(0.2)
            check("下載完成 → 推理裝置改成內顯並通知辨識流程（使用者按的是「下載並啟用」）", bridge._cfg.whisper_device == "igpu"
                  and emitted == ["igpu"] and AppConfig.load().whisper_device == "igpu", (bridge._cfg.whisper_device, emitted))
            check("通知講清楚", any("內顯" in t and "CPU" in m for t, m in trays), trays)
            check("裝好之後不再出現提示", not bar.property("visible"))

            # 從 📦 清單自己下載（沒按「下載並啟用」）：不可以自動改設定（U1）
            mgr.delete_pack(ig.PACK_ID)
            bridge._cfg.whisper_device = "cpu"
            bridge._cfg.igpu_hint_off = True
            emitted.clear()
            trays.clear()
            fx.install(mgr.igpu[ig.PACK_ID])
            bridge._on_pack_dl_finished(ig.PACK_ID, True)
            check("從清單下載完：設定不動，只告訴使用者去哪裡選", bridge._cfg.whisper_device == "cpu" and emitted == []
                  and any("推理裝置" in m for _t, m in trays), (bridge._cfg.whisper_device, trays))
            mgr.delete_pack(ig.PACK_ID)

        # 下載失敗：設定不動、說明可以重試
        bridge._cfg.igpu_hint_off = False
        bridge._igpu_hint_check()
        click(accept)
        trays.clear()
        emitted.clear()
        bridge._on_pack_dl_finished(ig.PACK_ID, False)
        check("下載失敗 → 設定不動、通知可以重試、照舊用 CPU", bridge._cfg.whisper_device == "cpu" and emitted == []
              and any("失敗" in t and "CPU" in m for t, m in trays), trays)

        # 設定選了內顯卻沒有加速包：一定要說（另一種提示），「不用了」只管這次開著
        bridge._cfg.whisper_device = "igpu"
        bridge._cfg.igpu_hint_off = True
        bridge.set_backend_info("UI: D3D11 GPU | ASR: CPU int8（內顯加速包還沒下載） | 譯: Google | 聲紋: 關閉")
        pump(0.2)
        check("設定選了內顯但沒有加速包 → 提示（按過「不用了」也要說）", bool(bar.property("visible")) and "還沒下載" in bridge.igpuHintText
              and bridge.igpuHintAction == "下載", (bridge.igpuHintText, bridge.igpuHintAction))
        click(dismiss)
        pump(0.1)
        check("這個提示按「不用了」只收起來，不動「不再問」以外的設定", not bar.property("visible") and bridge._cfg.whisper_device == "igpu")

        # 英文介面
        from app import i18n

        i18n.set_language("en")
        try:
            bridge._igpu_need_dismissed = False
            bridge._igpu_hint_check()
            txt_need, act_need = bridge.igpuHintText, bridge.igpuHintAction
            bridge._cfg.whisper_device, bridge._cfg.igpu_hint_off = "cpu", False
            bridge._backend_info = cpu_info
            bridge._igpu_hint_check()
            txt_offer, act_offer = bridge.igpuHintText, bridge.igpuHintAction
            cjk = [s for s in (txt_need, act_need, txt_offer, act_offer) if any("一" <= ch <= "鿿" for ch in s)]
            check("英文介面：提示列沒有中文（U13）", txt_need and txt_offer and not cjk, cjk)
            en_rows = [i18n.t(r["title"]) + i18n.t(r["note"]) for r in mgr.list_packs() if r["pack_id"] in ig.PACK_IDS]
            check("英文介面：清單裡兩個包的標題與說明沒有中文", all(not any("一" <= ch <= "鿿" for ch in s) for s in en_rows), en_rows)
            labels = ["內顯 Vulkan（AMD Radeon(TM) Graphics，base）", "CPU int8（內顯加速包還沒下載）", "CPU int8（內顯已停用）",
                      "CPU int8（找不到可用的內顯）", "CPU int8（內顯這次不能用）", "CPU int8（內顯這次不能用，暫用 base）"]
            bad = [i18n.t(s) for s in labels if any("一" <= ch <= "鿿" for ch in i18n.t(s))]
            check("英文介面：辨識引擎的說明沒有中文", not bad, bad)
        finally:
            i18n.set_language("zh")
    finally:
        ig.should_offer = saved_offer
        bridge.cleanup()
        win.close()
        pump(0.2)

    # 設定視窗：有「內顯」選項、選了按確定就是 igpu；連續當機停用後重新選一次＝再試
    dlg = uo.SettingsDialog(AppConfig(whisper_device="cpu"))
    try:
        cmb = dlg.cmb_whisper_device
        datas = [cmb.itemData(i) for i in range(cmb.count())]
        check("推理裝置有四個選項（含內顯）", datas == ["auto", "cuda", "igpu", "cpu"], datas)
        check("內顯選項的文字講清楚要加速包", "內顯" in cmb.itemText(datas.index("igpu")) and "加速包" in cmb.itemText(datas.index("igpu")))
        cmb.setCurrentIndex(datas.index("igpu"))
        check("選內顯按確定 → 設定是 igpu", dlg.build_updated_config().whisper_device == "igpu")
    finally:
        dlg.close()
        dlg.deleteLater()
        pump(0.1)
    dlg = uo.SettingsDialog(AppConfig(whisper_device="igpu"))
    try:
        check("重開設定：選項還在內顯", dlg.cmb_whisper_device.currentData() == "igpu")
    finally:
        dlg.close()
        dlg.deleteLater()
        pump(0.1)


# ------------------------------------------------------------------ F
def section_real():
    print("F. 這台電腦真的內顯加速包（真的子行程、真的辨識）")
    pack = ig.IgpuPack(REAL_PACKS, ig.PACK_ID)
    if not pack.is_installed():
        SKIPPED.append("F：這台沒有裝內顯加速包（開發環境的 offline_models/asr_igpu），真的 DLL／顯示卡沒有跑到")
        print("  SKIP  這台沒有裝內顯加速包")
        return
    ig._PROBE_OK.clear()
    t0 = time.time()
    res = ig.probe(pack.runtime_dir, pack.model_path)
    if not res.get("ok") and res.get("kind") == "no_device":
        SKIPPED.append("F：這台沒有 NVIDIA 以外的 Vulkan 顯示卡，真的內顯辨識沒有跑到")
        print("  SKIP  這台沒有可用的內顯")
        return
    check("真的子行程試跑（launcher.py --igpu-probe）：列顯示卡、載入、辨識都過", res.get("ok") is True and res.get("stage") == "done"
          and not ig.is_nvidia(res.get("name", "NVIDIA")), res)
    print(f"        顯示卡：{res.get('name')}；子行程 {time.time() - t0:.1f} 秒（載入 {res.get('load_s')}、第一次辨識 {res.get('first_s')}、之後 {res.get('decode_s')}）")

    import test_e2e_speech as e2e

    try:
        speech = e2e.synth(_TMP, "Microsoft Zira Desktop", ["The quarterly budget review meeting starts at nine tomorrow morning."], "en329")
    except Exception as exc:  # noqa: BLE001
        SKIPPED.append(f"F：這台沒有 Windows 英文語音（{type(exc).__name__}），真的語音辨識沒有跑到")
        print("  SKIP  沒有 Windows 英文語音")
        return
    speech = np.ascontiguousarray(speech, dtype=np.float32)
    rng = np.random.default_rng(3)
    silence = np.zeros(3 * 16000, np.float32)
    hiss = (rng.standard_normal(4 * 16000) * 0.004).astype(np.float32)
    t = np.arange(5 * 16000, dtype=np.float32) / 16000.0
    ring = (0.05 * (np.sin(2 * np.pi * 880 * t) + np.sin(2 * np.pi * 1320 * t)) * (np.sin(2 * np.pi * 2 * t) > 0)).astype(np.float32)

    def mk(device):
        cfg = AppConfig(asr_provider="local_whisper", whisper_model="base", whisper_device=device, whisper_compute_type="int8",
                        source_language="en")
        cfg.glossary = {"Kubernetes": "Kubernetes", "ETA": "預計時間"}
        asr = va.WhisperASR(cfg, lambda *_: None)
        asr.warmup()
        return asr

    asr = mk("igpu")
    check("App 的辨識流程選到內顯", asr.backend_label.startswith("內顯 Vulkan") and asr.igpu_problem is None, (asr.backend_label, asr.igpu_problem))
    check("當機記號用完就清掉", ig.crash_count() == 0)
    text, lang = asr.transcribe(speech, is_final=True, voiced_s=4.0)
    low = text.lower()
    check("真的語音：定稿認得出內容", all(w in low for w in ("budget", "meeting", "morning")), text)
    text_i, _ = asr.transcribe(speech[: len(speech) // 2], is_final=False)
    check("真的語音：講到一半的暫時結果有字", len(text_i.split()) >= 3, text_i)
    check("導讀沒開（want_words 關）→ 不算每個詞的時間，last_words 是 None", asr.last_words is None)
    for name, a in (("靜音", silence), ("嘶嘶底噪", hiss), ("鈴聲", ring)):
        out = [asr.transcribe(a, is_final=True, voiced_s=0.0)[0], asr.transcribe(a, is_final=False)[0]]
        check(f"{name}：定稿與暫時結果都不冒字", out == ["", ""], out)
    m = asr._model
    segs, info = m.transcribe(speech, language=None, beam_size=1)
    check("自動偵測語言：英文", info.language == "en" and info.language_probability > 0.5 and dict(info.all_language_probs).get("en", 0) > 0.5,
          (info.language, info.language_probability))
    check("真人語音的 no_speech 機率很低", segs and segs[0].no_speech_prob < 0.2 and segs[0].avg_logprob > -1.0,
          [(s.no_speech_prob, s.avg_logprob) for s in segs])
    raw, _ = m.transcribe(silence, language="en", beam_size=1, no_speech_threshold=None, compression_ratio_threshold=None)
    check("靜音的 no_speech 機率很高（whisper.cpp 自己回報的是 0，這是 App 自己算的）", (not raw) or raw[0].no_speech_prob > 0.6,
          [(s.text, s.no_speech_prob) for s in raw])
    check("0.05 秒的聲音不會當掉", m.transcribe(np.zeros(800, np.float32), language="en")[0] == [])

    # 同一段聲音每次結果要一樣、前一句不能影響下一句（實測 whisper.cpp 的 beam search 每一步是照機率抽的，
    # 底噪上每次冒出不同的字；它自己的「沒人講話就跳過」用的是上一次解碼留下的數值）
    rng = np.random.default_rng(329)
    murmur = (rng.standard_normal(wc.SR * 3) * 0.02).astype(np.float32)
    murmur *= (0.5 + 0.5 * np.sin(np.arange(wc.SR * 3) / wc.SR * 2 * np.pi * 3.0)).astype(np.float32)  # 忽大忽小的雜音：模型最容易亂猜
    clips = {"語音": speech, "雜音": murmur, "鈴聲": ring}
    seen: dict = {k: [] for k in clips}
    passed: list = []
    real_full = m._lib.lib.whisper_full

    def spy_full(ctx, pp, buf, n):
        passed.append((int(pp.contents.strategy), float(pp.contents.no_speech_thold), float(pp.contents.temperature_inc),
                       int(pp.contents.max_tokens), int(n)))
        return real_full(ctx, pp, buf, n)

    m._lib.lib.whisper_full = spy_full
    try:
        for _round in range(3):
            for k, a in clips.items():
                segs, _ = m.transcribe(a, language="zh", beam_size=3, initial_prompt="以下是繁體中文的會議內容。",
                                       no_speech_threshold=None, compression_ratio_threshold=None)
                seen[k].append(tuple((s.text, round(s.avg_logprob, 4)) for s in segs))
            for k in ("雜音", "雜音", "語音"):  # 順序換一下：前一句是什麼都不能影響結果
                segs, _ = m.transcribe(clips[k], language="zh", beam_size=3, initial_prompt="以下是繁體中文的會議內容。",
                                       no_speech_threshold=None, compression_ratio_threshold=None)
                seen[k].append(tuple((s.text, round(s.avg_logprob, 4)) for s in segs))
    finally:
        m._lib.lib.whisper_full = real_full
    for k, outs in seen.items():
        check(f"{k}：連續辨識 {len(outs)} 次（前一句各不相同），每次結果一模一樣", len(set(outs)) == 1, [o[:1] for o in set(outs)][:3])
    check("定稿要求 beam 3 也是用 greedy 解碼（beam 每次結果不一樣）", passed and all(p[0] == wc.STRATEGY_GREEDY for p in passed), passed[:2])
    check("whisper.cpp 自己的「沒人講話就跳過」關掉、不重試", all(p[1] > 1.0 and p[2] == 0.0 for p in passed), passed[:2])
    check("每次都有給符號上限，而且跟著句長", all(p[3] == wc.max_tokens_for(p[4]) and 0 < p[3] < 220 for p in passed), passed[:2])
    L = m._lib.lib
    t0 = time.perf_counter()
    m.transcribe(murmur, language="zh", initial_prompt="以下是繁體中文的會議內容。", no_speech_threshold=None, compression_ratio_threshold=None)
    dt_noise = time.perf_counter() - t0
    n_tok = sum(L.whisper_full_n_tokens(m._ctx, i) for i in range(L.whisper_full_n_segments(m._ctx)))
    check("雜音上解出來的符號不超過上限（不會一路重複到 220 個）", n_tok <= wc.max_tokens_for(len(murmur)) + 1, (n_tok, round(dt_noise, 2)))

    if ig.IgpuPack(REAL_PACKS, ig.SMALL_PACK_ID).is_installed():
        cfg_s = AppConfig(asr_provider="local_whisper", whisper_model="small", whisper_device="igpu", whisper_compute_type="int8",
                          source_language="en")
        asr_s = va.WhisperASR(cfg_s, lambda *_: None)
        asr_s.warmup()
        t0 = time.perf_counter()
        ts, _ = asr_s.transcribe(speech, is_final=True, voiced_s=4.0)
        dt = time.perf_counter() - t0
        check("設定的模型選 small、裝了 small 包 → 內顯跑 small，認得出內容", "small" in asr_s.backend_label
              and all(w in ts.lower() for w in ("budget", "meeting", "morning")), (asr_s.backend_label, ts))
        check("small 每次定稿 3 秒內", dt < 3.0, dt)
        asr_s.close()
    else:
        SKIPPED.append("F：這台沒有裝 small 模型包，內顯跑 small 沒有跑到")

    # 中文使用者名稱的資料夾（模型路徑有中文）
    cjk_dir = _TMP / "王小明 的資料夾"
    cjk_dir.mkdir()
    dst = cjk_dir / pack.model_path.name
    try:
        os.link(pack.model_path, dst)
    except OSError:
        import shutil

        shutil.copy2(pack.model_path, dst)
    m2 = wc.WhisperCppModel(wc.lib_for(pack.runtime_dir), dst, None, threads=2)
    s2, _ = m2.transcribe(speech, language="en", beam_size=1)
    check("模型放在中文名稱的資料夾也載得起來", "budget" in " ".join(s.text for s in s2).lower())
    m2.close()

    # 使用者要的：把工作從 CPU 搬走。同一段語音各辨識 6 次，比這個行程用掉的 CPU 秒數
    def cpu_cost(a):
        a.transcribe(speech, is_final=True, voiced_s=4.0)
        c0, w0 = time.process_time(), time.perf_counter()
        for _ in range(6):
            a.transcribe(speech, is_final=True, voiced_s=4.0)
        return time.process_time() - c0, time.perf_counter() - w0

    ci, wi = cpu_cost(asr)
    cpu = mk("cpu")
    cc, wcpu = cpu_cost(cpu)
    print(f"        6 次定稿：內顯用 CPU {ci:.2f} 秒（共 {wi:.1f} 秒）；CPU 引擎用 CPU {cc:.2f} 秒（共 {wcpu:.1f} 秒）")
    check("內顯辨識用掉的 CPU 不到 CPU 引擎的一半", ci < 0.5 * cc, (ci, cc))
    check("每次定稿 3 秒內", wi / 6 < 3.0, wi / 6)
    asr.close()
    cpu.close()


def main() -> int:
    section_rules()
    section_pack()
    section_choice()
    section_timing()
    section_window()
    section_real()
    for s in SKIPPED:
        print("SKIPPED:", s)
    if FAILS:
        print(f"FAILED {len(FAILS)}: {FAILS}")
        return 1
    print("ALL_V329_PASSED")
    return 0


if __name__ == "__main__":
    sys.exit(main())
