"""CUDA 探測重試邏輯回歸測試。

執行：.\\.venv\\Scripts\\python.exe tests\\test_cuda_probe_retry.py
前半段以假的 _probe_cuda_once 驗證重試／不重試的判斷；後半段在真實 GPU 上驗證
nvcuda argtypes、探測與 WhisperASR GPU 載入（無 NVIDIA GPU 時自動略過）。
"""
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import app.vad_asr as va  # noqa: E402

FAST = (0.01, 0.02)
OK = (True, "CUDA OK", False)
AV = (False, "CUDA 驅動存取例外 (exception: access violation reading 0x0000000000000008)", True)
VRAM = (False, "可用顯存不足 (100 MB < 1700 MB)", False)


def run_seq(seq, delays=FAST):
    calls, retries = [], []
    it = iter(seq)
    orig = va._probe_cuda_once
    va._probe_cuda_once = lambda m, c: (calls.append((m, c)), next(it))[1]
    try:
        result = va.probe_cuda_whisper_safe("large-v3-turbo", "int8_float16", retry_delays_s=delays, on_retry=retries.append)
    finally:
        va._probe_cuda_once = orig
    return result, len(calls), retries


def check(name, cond, detail=""):
    print(f"  {'PASS' if cond else 'FAIL'}  {name}{('  -> ' + detail) if detail and not cond else ''}")
    return cond


def main() -> int:
    ok = True
    print("[logic]")
    (r, n, rt) = run_seq([OK])
    ok &= check("first try OK -> no retry, reason unchanged", r == (True, "CUDA OK") and n == 1 and not rt, f"{r} n={n}")
    (r, n, rt) = run_seq([AV, OK])
    ok &= check("transient then OK -> True on attempt 2", r[0] and n == 2 and len(rt) == 1 and "第 2 次" in r[1], f"{r} n={n}")
    (r, n, rt) = run_seq([AV, AV, OK])
    ok &= check("two transients then OK -> True on attempt 3", r[0] and n == 3 and len(rt) == 2, f"{r} n={n}")
    (r, n, rt) = run_seq([AV, AV, AV])
    ok &= check("all transient -> False after 3 attempts", (not r[0]) and n == 3 and "已重試 2 次" in r[1], f"{r} n={n}")
    (r, n, rt) = run_seq([VRAM])
    ok &= check("non-transient (VRAM) -> no retry", (not r[0]) and n == 1 and not rt and "已重試" not in r[1], f"{r} n={n}")
    (r, n, rt) = run_seq([AV, VRAM])
    ok &= check("transient then non-transient -> stop at 2", (not r[0]) and n == 2 and "顯存不足" in r[1], f"{r} n={n}")
    (r, n, rt) = run_seq([AV], delays=())
    ok &= check("retries disabled -> single attempt", (not r[0]) and n == 1, f"{r} n={n}")

    print("[hardware]")
    # v3.27 #52：驅動異常時 ctranslate2.get_cuda_device_count() 會讓整個測試程序當掉，改用不會當掉的函式；-1 = 驅動現在不正常
    gpu_count = va.cuda_device_count_safe()
    if gpu_count < 0:
        r = va.probe_cuda_whisper_safe("large-v3-turbo", "int8_float16", retry_delays_s=(0.5,))
        ok &= check("driver unavailable right now: probe answers False instead of crashing", r[0] is False, str(r))
        print("  SKIP  CUDA driver unavailable right now - real-GPU checks not run")
    elif gpu_count == 0:
        print("  SKIP  no CUDA device")
    else:
        va.ensure_nvidia_dll_paths()
        nv = va._load_nvcuda()
        ok &= check("nvcuda argtypes configured", nv.cuDevicePrimaryCtxRetain.argtypes is not None and nv.cuMemGetInfo_v2.restype is not None)
        r = va.probe_cuda_whisper_safe("large-v3-turbo", "int8_float16")
        ok &= check("real probe large-v3-turbo int8_float16", r == (True, "CUDA OK"), str(r))

        import app.config as cfg_mod
        with tempfile.TemporaryDirectory() as tmp:
            orig_dir, orig_path = cfg_mod.USER_DATA_DIR, cfg_mod.CONFIG_PATH
            cfg_mod.USER_DATA_DIR, cfg_mod.CONFIG_PATH = Path(tmp), Path(tmp) / "config.json"
            try:
                cfg = cfg_mod.AppConfig()
                cfg.whisper_model, cfg.whisper_device, cfg.whisper_compute_type = "tiny", "auto", "int8_float16"
                msgs = []
                asr = va.WhisperASR(cfg, on_status=msgs.append)
                asr.warmup(status_cb=msgs.append)
                ok &= check("WhisperASR warmup lands on GPU", asr.backend_label.startswith("CUDA"), f"{asr.backend_label} {msgs[-3:]}")
                asr.close()
            finally:
                cfg_mod.USER_DATA_DIR, cfg_mod.CONFIG_PATH = orig_dir, orig_path

    print("ALL_CUDA_PROBE_RETRY_CHECKS_PASSED" if ok else "CUDA_PROBE_RETRY_CHECKS_FAILED")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
