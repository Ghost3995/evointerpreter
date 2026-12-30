"""v3.10 AI 離線翻譯（Hy-MT3 + llama-server）回歸測試。

執行：.\\.venv\\Scripts\\python.exe tests\\test_local_mt.py
- 單元：提示詞、輸出長度上限、壞輸出判斷、只解出 llama-server 需要的檔案、顯卡／CPU 版選擇
- 安裝（假的下載伺服器）：成功只留需要的檔、ZIP 路徑穿越被擋、SHA256 不符整包不裝、續傳（Range）、
  伺服器不支援續傳時重下、下載截斷、取消後可續、已下載的檔不重抓、換 CPU／顯卡版會清掉另一版
- 舊離線包完整性：Argos 長度＋CRC＋語言對；下載壞檔不會裝上（NLLB v3.38.2 移除，見 tests/test_3382.py）
- 執行（假的 llama-server）：就緒事件、只綁 127.0.0.1＋隨機 API 金鑰、顯存不足改 CPU、CPU 太慢不採用（記住）、
  啟動失敗只自動重試一次（不會每句重啟）、執行中當掉會通知並可重啟、超時、壞輸出改用其他引擎、啟動中停止、
  app 意外結束時 llama-server 一起結束（Job Object）、刪除時停止
- 路線：智慧自動優先用 AI 離線翻譯、未就緒時不卡住（改用其他引擎並在背景啟動）、沒有離線包時錯誤型別正確、
  Argos 繁中輸出轉繁體
- 真實模型（tests\\_artifacts\\mt_bench 有檔案才跑）：用本機檔案走完整安裝、CPU 版實際翻譯、顯卡版每句 ≤ 1 秒且輸出繁體
"""
from __future__ import annotations

import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import app.config as cfg_mod  # noqa: E402

_TMP = Path(tempfile.mkdtemp(prefix="tlt_localmt_"))
cfg_mod.USER_DATA_DIR = _TMP
cfg_mod.CONFIG_PATH = _TMP / "config.json"

import httpx  # noqa: E402
import psutil  # noqa: E402

from app import local_mt, offline_nmt  # noqa: E402
from app.local_mt import Artifact, HymtEngine, HymtUnavailable  # noqa: E402

FAKE = ROOT / "tests" / "fake_llama_server.py"
BENCH = ROOT / "tests" / "_artifacts" / "mt_bench"
REAL_MODEL = local_mt.MODEL
REAL_RUNTIMES = {k: list(v) for k, v in local_mt.RUNTIMES.items()}

ok = True


def check(name, cond, detail=""):
    global ok
    print(("  PASS  " if cond else "  FAIL  ") + name + ("" if cond else f"  -> {str(detail)[:300]}"))
    ok &= bool(cond)
    return bool(cond)


def sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def zbytes(entries: dict) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for n, data in entries.items():
            zf.writestr(n, data)
    return buf.getvalue()


# ---- 假的下載內容 ----
MODEL_BYTES = b"GGUF" + os.urandom(300_000)
RT_ZIP = zbytes({
    "llama-server.exe": b"MZ-server", "ggml-base.dll": b"d1", "llama-common.dll": b"d2",
    "llama-server-impl.dll": b"d3", "llama-cli-impl.dll": b"x", "llama-bench.exe": b"x", "README.md": b"x",
    "sub/ggml-cuda.dll": b"d4", "../evil.dll": b"evil",
})
CPU_ZIP = zbytes({"llama-server.exe": b"MZ-cpu", "ggml-cpu-x64.dll": b"c1", "llama-cli.exe": b"x"})
WHEEL = zbytes({"nvidia/cuda_runtime/bin/cudart64_12.dll": b"cudart", "nvidia/cuda_runtime/bin/other.dll": b"x",
                "nvidia/x/cudart64_12.dll": b"wrong"})
FILES = {
    "https://t.invalid/model.gguf": MODEL_BYTES,
    "https://t.invalid/rt.zip": RT_ZIP,
    "https://t.invalid/cpu.zip": CPU_ZIP,
    "https://t.invalid/cudart.whl": WHEEL,
}
FAKE_MODEL = Artifact("fake-model.gguf", "https://t.invalid/model.gguf", sha(MODEL_BYTES), len(MODEL_BYTES))
FAKE_RUNTIMES = {
    "cuda": [Artifact("rt.zip", "https://t.invalid/rt.zip", sha(RT_ZIP), len(RT_ZIP)),
             Artifact("cudart.whl", "https://t.invalid/cudart.whl", sha(WHEEL), len(WHEEL),
                      member="nvidia/cuda_runtime/bin/cudart64_12.dll")],
    "cpu": [Artifact("cpu.zip", "https://t.invalid/cpu.zip", sha(CPU_ZIP), len(CPU_ZIP))],
}


def use_fakes():
    local_mt.MODEL = FAKE_MODEL
    local_mt.RUNTIMES.clear()
    local_mt.RUNTIMES.update(FAKE_RUNTIMES)


def use_real():
    local_mt.MODEL = REAL_MODEL
    local_mt.RUNTIMES.clear()
    local_mt.RUNTIMES.update(REAL_RUNTIMES)


class Server:
    """httpx 假傳輸：可設定支援 Range、竄改內容、截斷、某些網址拒絕；記錄每個請求。"""

    def __init__(self, files=None, *, ranges=True, corrupt=(), truncate=(), refuse=()):
        self.files = dict(files or FILES)
        self.ranges, self.corrupt, self.truncate, self.refuse = ranges, set(corrupt), set(truncate), set(refuse)
        self.log = []

    def __call__(self, req: httpx.Request) -> httpx.Response:
        url = str(req.url)
        self.log.append((url, req.headers.get("range", "")))
        if url in self.refuse or url not in self.files:
            return httpx.Response(404)
        data = self.files[url]
        if url in self.corrupt:
            data = bytes([data[0] ^ 0xFF]) + data[1:]
        if url in self.truncate:
            data = data[: len(data) // 2]
        rng = req.headers.get("range", "")
        if rng and self.ranges:
            start = int(rng.split("=")[1].split("-")[0])
            if start >= len(data):
                return httpx.Response(416)
            return httpx.Response(206, content=data[start:])
        return httpx.Response(200, content=data)

    def client(self):
        return httpx.Client(transport=httpx.MockTransport(self))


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


def fake_env(mode="ok", delay=0.0, die_after=0, argv_file: Path | None = None):
    os.environ["FAKE_LLAMA_MODE"] = mode
    os.environ["FAKE_LLAMA_DELAY"] = str(delay)
    os.environ["FAKE_LLAMA_DIE_AFTER"] = str(die_after)
    if argv_file is None:
        os.environ.pop("FAKE_LLAMA_ARGV", None)
    else:
        os.environ["FAKE_LLAMA_ARGV"] = str(argv_file)


def server_pid(eng: HymtEngine) -> int:
    srv = eng._server
    return srv.proc.pid if srv is not None else 0


def wait_until(pred, timeout: float) -> bool:
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if pred():
            return True
        time.sleep(0.05)
    return pred()


def section_units():
    print("[units]")
    p = local_mt.build_prompt("Hello", "en", "zh-TW")
    check("prompt: Chinese target uses the Chinese template", p.startswith("将以下文本翻译为繁体中文") and p.endswith("\n\nHello"), p)
    p = local_mt.build_prompt("你好", "zh", "en")
    check("prompt: Chinese source uses the Chinese template", p.startswith("将以下文本翻译为英语"), p)
    p = local_mt.build_prompt("Hello", "en", "ja")
    check("prompt: non-Chinese pair uses the English template", p.startswith("Translate the following text into Japanese."), p)
    check("max_tokens: floor 48 / cap 600", local_mt.max_tokens_for("") == 48 and local_mt.max_tokens_for("x" * 2000) == 600)
    check("output_problem: empty", local_mt.output_problem("  ", "Hello there") == "empty")
    check("output_problem: runaway repetition", local_mt.output_problem("好" * 200, "OK fine") == "too_long")
    src = "Please send me the report tomorrow."
    check("output_problem: untranslated echo", local_mt.output_problem(src.upper(), src) == "untranslated")
    check("output_problem: normal output passes", local_mt.output_problem("請明天把報告寄給我。", src) == "")
    # v3.11：實測（3.10）中→英譯文後半段直接留中文；翻成英文卻留一大段中文 → 換引擎重翻
    zh = "历史上华南虎的分布区域和熊猫的栖息地高度重叠, 那为什么我们从来没听说过老虎捕杀熊猫的记录呢?"
    half = "In historical terms, the habitats overlap significantly.那為什麼我們從來沒聽說過老虎捕殺熊貓的記錄呢？"
    check("output_problem: English target but half the output is still Chinese -> untranslated",
          local_mt.output_problem(half, zh, "en") == "untranslated", local_mt.output_problem(half, zh, "en"))
    check("output_problem: Chinese target but the English source came back unchanged in English -> untranslated",
          local_mt.output_problem("Please send the report to me tomorrow.", src, "zh-TW") == "untranslated")
    check("output_problem: English output keeping a Chinese name passes",
          local_mt.output_problem("I talked with 王小明 about the shipment schedule for next week.", "我跟王小明談了下週的出貨時程。", "en") == "")
    check("output_problem: Chinese output keeping product names passes",
          local_mt.output_problem("請把 ZP342 Pro 的 firmware 更新到最新版本。", "Please update the ZP342 Pro firmware to the latest version.", "zh-TW") == "")
    check("output_problem: Japanese target may use kanji", local_mt.output_problem("報告書を明日送ってください。", src, "ja") == "")
    want = {n: local_mt._runtime_file_wanted(n) for n in
            ("llama-server.exe", "ggml-cuda.dll", "llama-server-impl.dll", "llama-cli-impl.dll", "llama-bench.exe", "README.md")}
    check("runtime filter keeps only llama-server and its DLLs", want == {
        "llama-server.exe": True, "ggml-cuda.dll": True, "llama-server-impl.dll": True,
        "llama-cli-impl.dll": False, "llama-bench.exe": False, "README.md": False}, want)
    check("pick_runtime: no NVIDIA -> cpu", local_mt.pick_runtime(False) == "cpu")
    check("pick_runtime: NVIDIA -> cuda (runs on the CPU until the acceleration pack is there)", local_mt.pick_runtime(True) == "cuda")
    spec = offline_nmt._PACK_BY_ID[local_mt.HYMT_PACK_ID]
    check("catalog: AI pack listed first (after the NVIDIA pack), size = model + CUDA runtime",
          next(p for p in offline_nmt.OFFLINE_PACK_CATALOG if p.kind != "cuda") is spec and abs(spec.size_mb - HymtEngine.download_mb("cuda")) < 0.1)
    check("catalog: pinned model revision (no /resolve/main) and llama.cpp build in URLs",
          "/resolve/main" not in REAL_MODEL.url and all(local_mt.LLAMA_BUILD in a.url for a in REAL_RUNTIMES["cpu"]))


def section_install():
    print("[install via fake download server]")
    use_fakes()
    base = _TMP / "inst"
    eng = HymtEngine(base)
    srv = Server()
    prog = []
    eng.install("cuda", lambda p, s: prog.append(p), threading.Event(), client=srv.client())
    rt = base / "hymt3" / "cuda"
    got = sorted(p.name for p in rt.iterdir())
    check("cuda install: only server exe + DLLs + cudart extracted (flattened)", got == sorted(
        ["llama-server.exe", "ggml-base.dll", "llama-common.dll", "llama-server-impl.dll", "ggml-cuda.dll", "cudart64_12.dll"]), got)
    check("cuda install: wheel member taken from the exact path", (rt / "cudart64_12.dll").read_bytes() == b"cudart")
    check("zip path traversal entry not written anywhere", not list(_TMP.rglob("evil.dll")))
    check("installed_runtime == cuda, download dir removed", eng.installed_runtime() == "cuda" and not (base / "hymt3" / ".download").exists())
    check("progress is monotonic and reaches extraction", prog == sorted(prog) and prog[-1] >= 0.98, prog[-5:])

    n_before = len(srv.log)
    eng.install("cpu", lambda p, s: None, threading.Event(), client=Server(refuse={FAKE_MODEL.url}).client())
    check("switch to CPU: model not re-downloaded, cuda dir removed", eng.installed_runtime() == "cpu" and not rt.exists(), n_before)

    # SHA256 不符
    base2 = _TMP / "inst_bad"
    eng2 = HymtEngine(base2)
    err = ""
    try:
        eng2.install("cpu", lambda p, s: None, threading.Event(), client=Server(corrupt={FAKE_MODEL.url}).client())
    except RuntimeError as exc:
        err = str(exc)
    check("tampered model (same size) rejected by SHA256", "SHA256" in err and not eng2.is_installed()
          and not (base2 / "hymt3" / FAKE_MODEL.name).exists(), err)

    # 續傳
    base3 = _TMP / "inst_resume"
    eng3 = HymtEngine(base3)
    (base3 / "hymt3").mkdir(parents=True)
    half = len(MODEL_BYTES) // 2
    (base3 / "hymt3" / (FAKE_MODEL.name + ".part")).write_bytes(MODEL_BYTES[:half])
    s3 = Server()
    eng3.install("cpu", lambda p, s: None, threading.Event(), client=s3.client())
    rng = [r for u, r in s3.log if u == FAKE_MODEL.url]
    check("resume: model request continues from .part with Range", rng == [f"bytes={half}-"] and eng3.is_installed(), rng)

    # 伺服器不支援續傳：.part 是垃圾也不能接在後面
    base4 = _TMP / "inst_norange"
    eng4 = HymtEngine(base4)
    (base4 / "hymt3").mkdir(parents=True)
    (base4 / "hymt3" / (FAKE_MODEL.name + ".part")).write_bytes(b"junk" * 1000)
    eng4.install("cpu", lambda p, s: None, threading.Event(), client=Server(ranges=False).client())
    check("server without Range support: restarts download from zero", eng4.is_installed())

    # 截斷
    base5 = _TMP / "inst_trunc"
    eng5 = HymtEngine(base5)
    err = ""
    try:
        eng5.install("cpu", lambda p, s: None, threading.Event(), client=Server(truncate={FAKE_MODEL.url}, ranges=False).client())
    except RuntimeError as exc:
        err = str(exc)
    check("truncated download reported, not installed", "不完整" in err and not eng5.is_installed(), err)

    # 取消後可續
    base6 = _TMP / "inst_cancel"
    eng6 = HymtEngine(base6)
    cancel = threading.Event()
    err = ""
    try:
        eng6.install("cpu", lambda p, s: cancel.set(), cancel, client=Server().client())
    except InterruptedError as exc:
        err = str(exc)
    check("cancel stops install without installing", err != "" and not eng6.is_installed(), err)
    eng6.install("cpu", lambda p, s: None, threading.Event(), client=Server().client())
    check("install after cancel succeeds", eng6.is_installed())

    # 刪除
    eng6.delete()
    check("delete removes the folder", not (base6 / "hymt3").exists() and not eng6.is_installed())


def section_pack_integrity():
    print("[offline pack integrity (Argos)]")
    if not hasattr(offline_nmt, "verify_argos_archive"):
        check("integrity helpers exist", False, "offline_nmt has no verify_argos_archive / verify_file")
        return
    p = _TMP / "hello.txt"
    p.write_bytes(b"hello\n")
    check("git blob sha1 matches `git hash-object`", offline_nmt.file_digest(p, "git_sha1") == "ce013625030ba8dba906f756967f9e9ca394464a")

    def raises(fn):
        try:
            fn()
        except offline_nmt.PackIntegrityError as exc:
            return str(exc) or "error"
        return ""

    check("verify_file: size mismatch", raises(lambda: offline_nmt.verify_file(p, 7, "git_sha1", "x")))
    check("verify_file: hash mismatch", raises(lambda: offline_nmt.verify_file(p, 6, "sha256", "0" * 64)))
    check("verify_file: good file passes", not raises(lambda: offline_nmt.verify_file(p, 6, "sha256", sha(b"hello\n"))))

    spec = offline_nmt._PACK_BY_ID["en_zt"]
    meta = json.dumps({"from_code": "en", "to_code": "zt"}).encode()
    good = zbytes({"translate-en_zt-1_9/metadata.json": meta, "translate-en_zt-1_9/model/model.bin": os.urandom(5000),
                   "translate-en_zt-1_9/sentencepiece.model": b"sp"})
    arc = _TMP / "a.argosmodel"
    arc.write_bytes(good)
    check("argos: good archive passes", not raises(lambda: offline_nmt.verify_argos_archive(arc, len(good), spec)))
    check("argos: shorter than server-declared length", raises(lambda: offline_nmt.verify_argos_archive(arc, len(good) + 10, spec)))
    stored = io.BytesIO()
    with zipfile.ZipFile(stored, "w", zipfile.ZIP_STORED) as zf:
        zf.writestr("translate-en_zt-1_9/metadata.json", meta)
        zf.writestr("translate-en_zt-1_9/model/model.bin", b"A" * 4000)
    bad = bytearray(stored.getvalue())
    i = bad.find(b"A" * 100)
    bad[i + 50] = ord("B")
    arc.write_bytes(bytes(bad))
    check("argos: corrupted member caught by CRC", raises(lambda: offline_nmt.verify_argos_archive(arc, len(bad), spec)))
    arc.write_bytes(zbytes({"translate-en_ja-1_1/metadata.json": json.dumps({"from_code": "en", "to_code": "ja"})}))
    check("argos: wrong language pair rejected", raises(lambda: offline_nmt.verify_argos_archive(arc, 0, spec)))
    arc.write_bytes(b"<html>error page</html>")
    check("argos: non-zip (e.g. error page) rejected", raises(lambda: offline_nmt.verify_argos_archive(arc, 0, spec)))
    arc.write_bytes(zbytes({"x/model.bin": b"1"}))
    check("argos: missing metadata rejected", raises(lambda: offline_nmt.verify_argos_archive(arc, 0, spec)))

    # 透過 download_pack 實際走一次（假傳輸）
    real_client = offline_nmt.httpx.Client
    files = {spec.url: good}

    def run_dl(pack_id, srv):
        offline_nmt.httpx.Client = lambda **kw: real_client(transport=httpx.MockTransport(srv), **kw)
        try:
            mgr = offline_nmt.OfflineNmtManager(_TMP / f"packs_{pack_id}_{len(srv.corrupt)}_{len(srv.truncate)}")
            res = mgr.download_pack(pack_id)
            return mgr, res
        finally:
            offline_nmt.httpx.Client = real_client

    mgr, res = run_dl("en_zt", Server(files, ranges=False, corrupt={spec.url}))
    st = mgr._dl_states["en_zt"]["status"]
    check("argos download: corrupted file not installed, stage removed", not res and not mgr.is_installed("en_zt")
          and st.startswith("失敗") and not list(mgr.base_dir.glob(".*downloading")), st)
    mgr, res = run_dl("en_zt", Server(files, ranges=False))
    check("argos download: good file installed", res and mgr.is_installed("en_zt"), mgr._dl_states["en_zt"])



def section_engine():
    print("[engine with fake llama-server]")
    use_fakes()
    argv_file = _TMP / "argv.json"

    # CPU 正常
    eng = fake_install(_TMP / "e_cpu", "cpu")
    states = []
    eng.on_state = lambda s, d: states.append((s, d))
    fake_env(argv_file=argv_file)
    t0 = time.monotonic()
    check("start_async starts once", eng.start_async(2) and not eng.start_async(2))
    ready = eng.wait_ready(30)
    check("cpu: ready via 'listening' line, warmup + calibration done", ready and states[-1] == ("ready", "cpu")
          and isinstance(eng.manifest().get("cpu_median_s"), float), (states, eng.manifest()))
    print(f"        (fake start+warmup {time.monotonic() - t0:.1f}s)")
    args = json.loads(argv_file.read_text(encoding="utf-8"))
    key = args[args.index("--api-key") + 1]
    check("server bound to 127.0.0.1 with a random API key, absolute model path, ngl 0",
          args[args.index("--host") + 1] == "127.0.0.1" and len(key) >= 24 and Path(args[args.index("-m") + 1]).is_absolute()
          and args[args.index("-ngl") + 1] == "0", args)
    out = eng.translate("Hello world, this is a test.", "en", "zh-TW")
    check("zh-TW output normalized to Traditional", out == "這個結果：Hello world, this is a test.", out)
    out = eng.translate("Hello world, this is a test.", "en", "zh-CN")
    check("zh-CN output left Simplified", out.startswith("这个结果"), out)
    err = ""
    try:
        eng.translate("Hello", "en", "xx-YY")
    except HymtUnavailable as exc:
        err = str(exc)
    check("unsupported target -> HymtUnavailable", "unsupported" in err, err)
    pid = server_pid(eng)
    eng.delete()
    check("delete(): server stopped, folder removed, state idle",
          wait_until(lambda: not psutil.pid_exists(pid), 5) and not eng.dir.exists() and eng.state()[0] == "idle")

    # 顯卡版：ngl 99；顯存不足 → 同一套改 CPU
    eng = fake_install(_TMP / "e_cuda", "cuda")
    fake_env(argv_file=argv_file)
    eng.start_async(2)
    ready = eng.wait_ready(30)
    args = json.loads(argv_file.read_text(encoding="utf-8"))
    check("cuda: offloads all layers (ngl 99), no CPU calibration", ready and args[args.index("-ngl") + 1] == "99"
          and eng.state() == ("ready", "cuda") and "cpu_median_s" not in eng.manifest(), (eng.state(), args))
    eng.stop()
    states = []
    eng.on_state = lambda s, d: states.append((s, d))
    fake_env("oom_gpu")
    eng.start_async(2)
    check("cuda out of memory -> retried on CPU (ngl 0) and calibrated", eng.wait_ready(30) and states[-1] == ("ready", "cpu")
          and "cpu_median_s" in eng.manifest(), states)

    # 超時（顯卡版免校正，暖機每句 0.6 秒）
    eng.stop()
    fake_env(delay=0.6)
    saved = local_mt.INTERIM_TIMEOUT_S
    local_mt.INTERIM_TIMEOUT_S = 0.2
    try:
        eng.start_async(2)
        eng.wait_ready(30)
        t0 = time.monotonic()
        err = ""
        try:
            eng.translate("Hello world, this is a test.", "en", "zh-TW", interim=True)
        except HymtUnavailable as exc:
            err = str(exc)
        dt = time.monotonic() - t0
        check("interim request times out fast -> HymtUnavailable", err == "timeout" and dt < 1.0, (err, dt))
        out = eng.translate("Hello world, this is a test.", "en", "zh-TW")
        check("final request still succeeds after an interim timeout", out.startswith("這個結果"), out)
    finally:
        local_mt.INTERIM_TIMEOUT_S = saved
    eng.stop()

    # 壞輸出
    for mode, why in (("echo", "untranslated"), ("empty", "empty")):
        fake_env(mode)
        eng.start_async(2)
        eng.wait_ready(30)
        err = ""
        try:
            eng.translate("Please send me the latest report before Friday.", "en", "zh-TW")
        except HymtUnavailable as exc:
            err = str(exc)
        check(f"bad output ({mode}) -> HymtUnavailable so another engine is used", err == f"output {why}", err)
        eng.stop()

    # CPU 太慢：不採用，而且記住（下次開 app 也不再啟動）
    eng = fake_install(_TMP / "e_slow", "cpu")
    states = []
    eng.on_state = lambda s, d: states.append((s, d))
    fake_env(delay=0.25)
    saved = local_mt.CPU_MAX_MEDIAN_S
    local_mt.CPU_MAX_MEDIAN_S = 0.1
    try:
        eng.start_async(2)
        eng.wait_ready(30)
        check("slow CPU -> too_slow state, not usable", states[-1][0] == "too_slow" and not eng.usable() and not eng.ready(), states)
        check("too_slow: server process stopped", eng._server is None)
        again = HymtEngine(_TMP / "e_slow")
        check("too_slow remembered by a fresh engine (manifest)", not again.usable() and not again.start_async(2))
    finally:
        local_mt.CPU_MAX_MEDIAN_S = saved

    # 啟動失敗：只自動重試一次，不會每句重啟
    eng = fake_install(_TMP / "e_crash", "cuda")
    states = []
    eng.on_state = lambda s, d: states.append((s, d))
    fake_env("crash_start")
    eng.start_async(2)
    eng.wait_ready(30)
    check("start failure -> failed state reported (with reason)", states and states[-1][0] == "failed" and "failed to load model" in states[-1][1], states)
    first = eng.start_async(2)
    eng.wait_ready(30)
    attempts = [eng.start_async(2) for _ in range(5)]
    check("after failure: one automatic retry, then no restart loop", first and not any(attempts), (first, attempts))
    eng.stop()
    fake_env()
    check("stop() (user restarts translation) allows a fresh start", eng.start_async(2) and eng.wait_ready(30))
    eng.stop()

    # 執行中當掉：通知、改用其他引擎、可重啟一次
    eng = fake_install(_TMP / "e_die", "cuda")
    states = []
    eng.on_state = lambda s, d: states.append((s, d))
    fake_env(die_after=len(local_mt._WARMUP) + 1)
    eng.start_async(2)
    eng.wait_ready(30)
    pid = server_pid(eng)
    eng.translate("Hello world, this is a test.", "en", "zh-TW")
    wait_until(lambda: not psutil.pid_exists(pid), 5)
    err = ""
    try:
        eng.translate("Hello world, this is a test.", "en", "zh-TW")
    except HymtUnavailable as exc:
        err = str(exc)
    check("server died mid-meeting -> HymtUnavailable", err != "", err)
    check("server death reported through on_state (status bar)", states[-1] == ("failed", "server exited"), states)
    check("one automatic restart after a crash", eng.start_async(2) and eng.wait_ready(30))
    eng.stop()

    # 啟動中被停止：舊執行緒不能把狀態改回 ready／failed，也不能留下行程
    eng = fake_install(_TMP / "e_stopstart", "cuda")
    fake_env(delay=0.5, argv_file=argv_file)
    eng.start_async(2)
    time.sleep(1.2)  # 行程已啟動、正在暖機
    eng.stop()
    t = eng._start_thread
    t.join(30)
    procs = [p for p in psutil.process_iter(["cmdline"]) if p.info["cmdline"] and str(FAKE) in " ".join(p.info["cmdline"])]
    check("stop during warmup: state stays idle, no ready server", eng.state()[0] == "idle" and not eng.ready(), eng.state())
    check("stop during warmup: no fake server process left", wait_until(lambda: not [
        p for p in psutil.process_iter(["cmdline"]) if p.info["cmdline"] and str(FAKE) in " ".join(p.info["cmdline"])], 5), procs)

    # 啟動逾時
    fake_env("never_ready")
    err = ""
    srv = None
    t0 = time.monotonic()
    try:
        srv = local_mt.LlamaServer([sys.executable, str(FAKE)], _TMP / "x.gguf", ngl=0, threads=1, env_path=[], ready_timeout=1.5)
    except HymtUnavailable as exc:
        err = str(exc)
    check("never-ready server -> timeout error after ready_timeout, process killed", "timeout" in err and srv is None
          and time.monotonic() - t0 < 10, err)

    # Job Object：app 意外結束（不走 stop），llama-server 也要跟著結束
    code = (
        "import sys, os, json; sys.path.insert(0, sys.argv[1]); sys.path.insert(0, sys.argv[1] + '/tests');"
        "import test_local_mt as T; T.use_fakes(); eng = T.fake_install(T.Path(sys.argv[2]), 'cuda'); T.fake_env();"
        "eng.start_async(1); assert eng.wait_ready(30); print(T.server_pid(eng), flush=True); os._exit(0)"
    )
    env = dict(os.environ, TLT_LOCALMT_CHILD="1")
    r = subprocess.run([sys.executable, "-c", code, str(ROOT), str(_TMP / "e_job")], capture_output=True, text=True, timeout=90, env=env)
    pid = int((r.stdout.strip().splitlines() or ["0"])[-1] or 0)
    check("app crash: llama-server killed with it (Job Object)", pid > 0 and wait_until(lambda: not psutil.pid_exists(pid), 5),
          (pid, r.stdout[-200:], r.stderr[-400:]))


def section_routing():
    print("[routing: manager + translator]")
    use_fakes()
    from app.config import AppConfig
    from app.translator import LiveTranslator

    fake_env()
    base = _TMP / "route"
    fake_install(base, "cuda")
    mgr = offline_nmt.OfflineNmtManager(base)
    mgr.hymt.cmd_override = [sys.executable, str(FAKE)]
    check("manager: AI pack installed, usable for zh-TW, not for unknown targets",
          mgr.is_installed("hymt3") and mgr.hymt_usable("zh-TW") and not mgr.hymt_usable("xx-YY"))
    check("manager: can translate without any Argos pack; route label", mgr.can_translate("en", "zh-TW")
          and mgr.describe_route("en", "zh-TW") == offline_nmt.HYMT_LABEL)
    row = [p for p in mgr.list_packs() if p["pack_id"] == "hymt3"] if isinstance(mgr.list_packs(), list) else []
    check("manager: list_packs shows AI pack as installed", row and row[0].get("installed"), row)

    cfg = AppConfig()
    cfg.translator_provider = "auto_best"
    cfg.source_language, cfg.target_language = "auto", "zh-TW"
    tr = LiveTranslator(cfg, offline_mgr=mgr)
    tr._resolve_endpoint = lambda c: ("offline", "", "", "")  # 備援固定走離線包（不連網）
    t0 = time.monotonic()
    try:
        out = tr.translate("Hello world, this is a test.", detected_lang="en")
    except offline_nmt.OfflinePackMissingError as exc:  # 備援（離線包）沒裝：代表沒有等 AI 引擎、直接走備援
        out = f"fallback: {exc}"
    dt = time.monotonic() - t0
    check("auto_best while AI engine not started: does not block (falls back), starts it in background",
          dt < 2.0 and not out.startswith("這個結果") and mgr.hymt.state()[0] in ("starting", "ready"), (dt, out, mgr.hymt.state()))
    check("engine becomes ready", mgr.hymt.wait_ready(30))
    out = tr.translate("Hello world, this is a test.", detected_lang="en")
    check("auto_best uses the AI offline translation once ready", out == "這個結果：Hello world, this is a test.", out)
    check("status label shows the AI engine", tr.current_backend_label() == offline_nmt.HYMT_LABEL, tr.current_backend_label())

    out, lbl = mgr.translate("Hello world, this is a test.", "en", "zh-TW")
    check("offline_nmt provider path also uses the AI engine", lbl == offline_nmt.HYMT_LABEL and out.startswith("這個結果"), (out, lbl))
    out, lbl = mgr.translate("Hello", "en", "en")
    check("same language: returned unchanged", (out, lbl) == ("Hello", "原文同語種"))

    # AI 引擎輸出壞掉、又沒有 Argos：要丟「離線包」錯誤（翻譯器會處理），不能把 HymtUnavailable 漏出去
    mgr.hymt.stop()
    fake_env("echo")
    mgr.hymt.start_async(2)
    mgr.hymt.wait_ready(30)
    err = None
    try:
        mgr.translate("Please send me the latest report before Friday.", "en", "zh-TW")
    except Exception as exc:
        err = exc
    check("AI output unusable + no Argos -> OfflinePackMissingError (not a leaked HymtUnavailable)",
          isinstance(err, offline_nmt.OfflinePackMissingError), repr(err))
    mgr.hymt.stop()

    # 需求：都沒下載才提醒下載離線包；已裝 AI 離線翻譯卻不能用 → 說明原因，不叫人下載小包
    def failed_with(detail):
        mgr.hymt.stop()
        mgr.hymt._set_state(local_mt.STATE_FAILED, detail)
        mgr.hymt._auto_restarts_left = 0

    failed_with("llama-server 啟動失敗（exited）：ggml_backend_cuda_buffer_type_alloc_buffer: cudaMalloc failed: out of memory")
    err = None
    try:
        mgr.translate("Please send me the latest report before Friday.", "en", "zh-TW")
    except Exception as exc:
        err = exc
    msg = str(err)
    check("AI pack installed but failed to start (VRAM full) → says so, does not ask to download a small pack",
          isinstance(err, offline_nmt.OfflinePackMissingError) and "AI 離線翻譯啟動失敗" in msg and "顯示卡記憶體不足" in msg
          and "下載" not in msg and "en_zt" not in msg, msg)
    try:
        mgr.hymt_translate("x", "en", "zh-TW")
        st = ""
    except local_mt.HymtUnavailable as exc:
        st = str(exc)
    check("failed engine with no restarts left reports 'failed', not 'starting'", st == local_mt.STATE_FAILED, st)
    tr2 = LiveTranslator(cfg, offline_mgr=mgr)
    tr2._resolve_endpoint = lambda c: ("offline", "", "", "")
    try:
        tr2.translate("Please send me the latest report before Friday.", detected_lang="en")
        msg = ""
    except offline_nmt.OfflinePackMissingError as exc:
        msg = str(exc)
    check("smart-auto falling back while the AI engine is down: same explanation (no download prompt)",
          "AI 離線翻譯啟動失敗" in msg and "下載" not in msg, msg)
    failed_with("weird crash")
    check("unknown failure reason shown briefly", "啟動失敗（weird crash）" in mgr.missing_message("en", "zh-TW"),
          mgr.missing_message("en", "zh-TW"))
    mgr.hymt.stop()
    mgr.hymt._set_state(local_mt.STATE_STARTING, "")
    check("engine still starting → says it is starting", "正在啟動" in mgr.missing_message("en", "zh-TW") and
          "下載" not in mgr.missing_message("en", "zh-TW"), mgr.missing_message("en", "zh-TW"))
    mgr.hymt._set_state(local_mt.STATE_TOO_SLOW, "")
    check("engine too slow on this PC → says so (no download prompt)", "太慢" in mgr.missing_message("en", "zh-TW")
          and "下載" not in mgr.missing_message("en", "zh-TW"), mgr.missing_message("en", "zh-TW"))
    mgr.hymt.stop()
    mgr.hymt._set_state(local_mt.STATE_IDLE, "")

    empty = offline_nmt.OfflineNmtManager(_TMP / "route_nothing")
    msg = empty.missing_message("en", "zh-TW")
    check("nothing downloaded → download prompt with the name shown in the pack list (not 'en_zt')",
          "「英文 → 繁體中文」" in msg and "📦 離線包" in msg and "en_zt" not in msg, msg)
    msg = empty.missing_message("ja", "zh-TW")
    check("nothing downloaded, Japanese → both pack names (no removed NLLB pack, v3.38.2)",
          "「日文 → 英文」" in msg and "「英文 → 繁體中文」" in msg and "NLLB" not in msg and "ja_en" not in msg, msg)
    try:
        empty.translate("Hello there", "en", "zh-TW")
        msg = ""
    except offline_nmt.OfflinePackMissingError as exc:
        msg = str(exc)
    check("nothing downloaded → translate raises the friendly download prompt", "「英文 → 繁體中文」" in msg, msg)

    # Argos 繁中輸出夾簡體 → 轉繁體；簡中目標不轉
    mgr2 = offline_nmt.OfflineNmtManager(_TMP / "route_argos")
    mgr2._translate_argos = lambda clean, s, d, sl, dl: ("这个统一软件", f"離線 NMT ({s}→{d})")
    out, _ = mgr2.translate("This unified software", "en", "zh-TW")
    check("Argos zh-TW output converted to Traditional", out == "這個統一軟件", out)
    out, _ = mgr2.translate("This unified software", "en", "zh-CN")
    check("Argos zh-CN output untouched", out == "这个统一软件", out)


def section_real():
    print("[real model]")
    use_real()
    smoke = BENCH / "engine_smoke"
    model_src = BENCH / "models" / REAL_MODEL.name
    cpu_zip = BENCH / "dl" / REAL_RUNTIMES["cpu"][0].name
    if not (model_src.is_file() and cpu_zip.is_file()):
        print("  SKIP  real model files not present in tests/_artifacts/mt_bench")
        return
    # 1) 用本機檔案（假傳輸）走完整安裝：模型以硬連結放好 → 不重抓但仍驗 SHA256
    base = _TMP / "real_cpu"
    (base / "hymt3").mkdir(parents=True)
    try:
        os.link(model_src, base / "hymt3" / REAL_MODEL.name)
    except OSError:
        shutil.copy2(model_src, base / "hymt3" / REAL_MODEL.name)
    files = {REAL_RUNTIMES["cpu"][0].url: cpu_zip.read_bytes()}
    eng = HymtEngine(base)
    t0 = time.monotonic()
    eng.install("cpu", lambda p, s: None, threading.Event(), client=Server(files, refuse={REAL_MODEL.url}).client())
    check("real CPU runtime installs from the official zip (SHA256 verified)", eng.installed_runtime() == "cpu",
          sorted(p.name for p in (base / "hymt3").rglob("*"))[:20])
    print(f"        (install+verify {time.monotonic() - t0:.1f}s)")
    eng.start_async(4)
    t0 = time.monotonic()
    ready = eng.wait_ready(180)
    med = eng.manifest().get("cpu_median_s")
    print(f"        (CPU start+warmup+calibration {time.monotonic() - t0:.1f}s, median {med}s, state {eng.state()})")
    if ready:
        out = eng.translate("Can you share your screen?", "en", "zh-TW")
        check("real CPU translation: Traditional Chinese output", out and "这" not in out and any("一" <= c <= "鿿" for c in out), out)
    else:
        check("real CPU engine ready or correctly marked too slow", eng.state()[0] == "too_slow", eng.state())
    eng.delete()

    # 2) 顯卡版（基準測試時解好的 CUDA 版）
    if not (smoke / "hymt3" / "install.json").is_file() or not local_mt.cublas_dirs():
        print("  SKIP  no CUDA smoke install / cublas")
        return
    eng = HymtEngine(smoke)
    if eng.installed_runtime() != "cuda":
        print("  SKIP  CUDA smoke install incomplete")
        return
    eng.start_async(4)
    t0 = time.monotonic()
    check("real CUDA engine ready", eng.wait_ready(180), eng.state())
    print(f"        (CUDA start+warmup {time.monotonic() - t0:.1f}s)")
    cases = [
        ("Okay, let's take a quick break and come back in ten minutes.", "en", "zh-TW"),
        ("The firmware update should fix the echo problem on the speakerphone.", "en", "zh-TW"),
        ("我們下禮拜再跟客戶確認出貨時間。", "zh", "en"),
        ("Could you please send the meeting notes to everyone after the call?", "en", "zh-TW"),
        ("這個問題我們還在追，週五前會給你更新。", "zh", "en"),
    ]
    worst = 0.0
    outs = []
    for text, s, d in cases:
        t1 = time.perf_counter()
        out = eng.translate(text, s, d)
        worst = max(worst, time.perf_counter() - t1)
        outs.append(out)
    zh_outs = [o for (_, _, d), o in zip(cases, outs) if d == "zh-TW"]
    en_outs = [o for (_, _, d), o in zip(cases, outs) if d == "en"]
    check(f"real CUDA: every sentence <= 1.0 s (worst {worst:.2f}s)", worst <= 1.0, outs)
    check("real CUDA: zh-TW outputs are Traditional", all(o and "这" not in o and "们" not in o for o in zh_outs), zh_outs)
    check("real CUDA: zh->en outputs are English", all(o and o.isascii() for o in en_outs), en_outs)
    eng.stop()


def main():
    t0 = time.time()
    try:
        section_units()
        section_install()
        section_pack_integrity()
        section_engine()
        section_routing()
        if "--no-real" not in sys.argv:
            section_real()
    finally:
        use_real()
        local_mt.shutdown_all()
        shutil.rmtree(_TMP, ignore_errors=True)
    print(f"({time.time() - t0:.1f}s)")
    print("ALL_LOCAL_MT_CHECKS_PASSED" if ok else "SOME_LOCAL_MT_CHECKS_FAILED")
    return 0 if ok else 1


if __name__ == "__main__" and not os.environ.get("TLT_LOCALMT_CHILD"):
    sys.exit(main())
