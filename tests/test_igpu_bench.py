"""v3.28 內顯評測工具（tools/igpu_asr_bench.py）的測試：工具算錯，「達不達標」的結論就會錯。

A 引擎寫法、編碼長度；B 摘要與達標判定（沒跑完、三秒以上才出字、比 CPU base 不準都不算達標）；
B2 標準是分擔 CPU：照現場節奏重播（假時鐘）、CPU 佔用怎麼算、CPU 沒有少到一半以下不算達標；
C 真的 whisper.dll（有下載才跑）：結構對得上、看得到 Vulkan 裝置、結構對不上時會拒絕量測而不是量出亂數。
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from tools import igpu_asr_bench as ib  # noqa: E402

FAILS = []


def check(name, ok, detail=""):
    print(("  PASS  " if ok else "  FAIL  ") + name + (f"  -> {detail}" if detail and not ok else ""))
    if not ok:
        FAILS.append(name)


def raises(fn, exc=Exception):
    try:
        fn()
    except exc:
        return True
    return False


def rows(spec="wcpp:ggml-small-q5_1:Radeon", n=10, final=1.0, interim=0.5, edits=1, ref=10, done=True, declared=None):
    out = [{"head": True, "spec": spec, "lang": "en", "note": "", "load_s": 1.0, "first_run_s": 2.0, "n": n if declared is None else declared, "cores": 8}]
    out += [{"id": str(i), "dur_s": 3.0, "final_s": final, "interim_s": interim, "ref_n": ref, "edits": edits, "empty": False} for i in range(n)]
    return out + ([{"done": True}] if done else [])


def live_rows(spec="wcpp:ggml-base-q5_1:Radeon", n=10, final=0.5, cpu=1.0, wall=4.0, edits=2, ref=10, cores=8):
    out = [{"head": True, "spec": spec, "lang": "en", "note": "", "load_s": 1.0, "first_run_s": 2.0, "n": n, "cores": cores, "live": 1.2}]
    out += [{"id": str(i), "dur_s": 3.0, "final_s": final, "cpu_s": cpu, "wall_s": wall, "n_interim": 2, "ref_n": ref, "edits": edits, "empty": False}
            for i in range(n)]
    return out + [{"done": True}]


def main() -> int:
    print("A 引擎寫法與編碼長度")
    e = ib.parse_engine("wcpp:ggml-small-q5_1:Radeon+ctx")
    check("whisper.cpp：模型、裝置、+ctx 都讀得出來", (e["kind"], e["model"], e["device"], e["ctx"]) == ("wcpp", "ggml-small-q5_1", "Radeon", True))
    e = ib.parse_engine("fw:base:cpu")
    check("faster-whisper CPU base（App 現在的做法）", (e["kind"], e["model"], e["device"], e["ctx"]) == ("fw", "base", "cpu", False))
    for bad in ("fw:base", "xx:base:cpu", "fw:base:Radeon", "fw:base:cpu+ctx", "wcpp::cpu", "wcpp:m:"):
        check(f"寫錯的引擎「{bad}」會被拒絕", raises(lambda b=bad: ib.parse_engine(b), ValueError))
    check("編碼長度：2 秒的句子不低於下限 256", ib.audio_ctx_for(2 * ib.SR) == 256)
    check("編碼長度：10 秒 → 500 格＋64", ib.audio_ctx_for(10 * ib.SR) == 564)
    check("編碼長度：不超過 30 秒的 1500", ib.audio_ctx_for(40 * ib.SR) == 1500)

    print("B 摘要與達標判定")
    base = ib.summarize(rows("fw:base:cpu", edits=2))
    check("錯字率＝全部錯的字 ÷ 全部參考字", base["err_pct"] == 20.0, base["err_pct"])
    check("90% 的句子：10 句裡第 9 慢的", ib.pct([1, 2, 3, 4, 5, 6, 7, 8, 9, 10], 0.9) == 9)
    good = ib.summarize(rows(edits=1))
    ok, why = ib.verdict(good, base)
    check("夠快、錯字率比較低 → 達標", ok and not why, why)
    ok, why = ib.verdict(ib.summarize(rows(final=ib.PASS_FINAL_P90_S + 0.5)), base)
    check("講完到出字超過三秒 → 不達標（使用者：三秒以上體驗很差）", not ok and "講完到出字" in why[0], why)
    ok, why = ib.verdict(ib.summarize(rows(interim=ib.PASS_INTERIM_MEDIAN_S + 0.5)), base)
    check("邊講邊出字太慢 → 不達標", not ok and "邊講邊出字" in why[0], why)
    ok, why = ib.verdict(ib.summarize(rows(edits=2)), base)
    check("錯字率跟 CPU base 一樣 → 不扣分（內顯的目的是分擔 CPU，不是更準）", ok, why)
    ok, why = ib.verdict(ib.summarize(rows(edits=3, ref=10)), base)
    check("錯字率比 CPU base 多超過 1 個百分點 → 不達標（不能為了省 CPU 變不準）", not ok and "錯字率" in why[0], why)
    ok, why = ib.verdict(ib.summarize(rows(edits=1, done=False)), base)
    check("子行程中途當掉（沒有結束記號）→ 不達標，就算已經量到的都很好", not ok and why == ["沒有跑完"], why)
    ok, why = ib.verdict(ib.summarize(rows(n=6, declared=10, edits=1)), base)
    check("句數比預定的少 → 不達標", not ok and why == ["沒有跑完"], why)
    s = ib.summarize([{"head": True, "spec": "x", "lang": "en", "n": 10}])
    check("一句都沒量到：摘要是 0 句、不會出錯", s["n"] == 0 and not s["complete"])
    check("沒有基準時只看速度", ib.verdict(good, None)[0])

    print("B2 分擔 CPU：現場節奏重播、CPU 佔用、過關判定")
    live_base = ib.summarize(live_rows("fw:base:cpu", cpu=6.0, wall=4.0))
    check("CPU 佔用＝用掉的 CPU 秒數 ÷ 經過的秒數（6 秒 ÷ 4 秒＝1.5 顆核心；8 核心的 19%）",
          (live_base["cpu_cores"], live_base["cpu_pct"]) == (1.5, 18.8), (live_base.get("cpu_cores"), live_base.get("cpu_pct")))
    ok, why = ib.verdict(ib.summarize(live_rows(cpu=2.0, wall=4.0)), live_base)
    check("CPU 少用到一半以下、一樣準、不到三秒 → 達標", ok, why)
    ok, why = ib.verdict(ib.summarize(live_rows(cpu=4.0, wall=4.0)), live_base)
    check("CPU 只少一點（1.0 對 1.5 顆）→ 不達標：沒有真的分擔", not ok and "核心" in why[0], why)
    ok, why = ib.verdict(ib.summarize(live_rows(cpu=0.4, wall=4.0, final=3.4)), live_base)
    check("CPU 幾乎不用但字要 3 秒以上才出來 → 不達標", not ok and "講完到出字" in why[0], why)
    ok, why = ib.verdict(ib.summarize(live_rows(cpu=0.4, wall=4.0, edits=4)), live_base)
    check("CPU 省了但變不準 → 不達標", not ok and "錯字率" in why[0], why)
    ok, why = ib.verdict(ib.summarize(live_rows(cpu=0.4, wall=4.0)), base)
    check("一邊有量 CPU、一邊沒有 → 不達標（不能拿沒量過的當過關）", not ok and "--live" in why[0], why)

    class Clock:  # 假的時鐘：等待與辨識都只是把時間往前撥
        def __init__(self):
            self.t, self.cpu, self.calls = 100.0, 0.0, []

        def now(self):
            return self.t

        def sleep(self, s):
            self.t += s

    def run_live(dur_s, interval, decode_s, cpu_per_decode):
        c = Clock()

        def decode(audio, final):
            c.calls.append((round(len(audio) / ib.SR, 2), final, round(c.t - 100.0, 2)))
            c.t += decode_s
            c.cpu += cpu_per_decode
            return "ok" if final else ""

        res = ib.live_clip(decode, [0.0] * int(dur_s * ib.SR), interval, lambda: c.cpu, clock=c.now, sleep=c.sleep)
        return res, c.calls

    (text, lat, cpu, wall, n), calls = run_live(5.5, 1.2, 0.9, 0.5)
    check("5.5 秒的句子、每 1.2 秒一次：interim 在 1.2／2.4／3.6／4.8 秒各一次，用的是講到那時為止的聲音",
          [c for c in calls if not c[1]] == [(1.2, False, 1.2), (2.4, False, 2.4), (3.6, False, 3.6), (4.8, False, 4.8)], calls)
    check("講完才辨識整句；講完到出字＝等上一次 interim 跑完（5.7 秒）＋整句辨識 0.9 秒＝1.1 秒",
          calls[-1] == (5.5, True, 5.7) and text == "ok" and abs(lat - 1.1) < 1e-6 and n == 4, (calls[-1], lat, n))
    check("CPU 秒數是這一句全部辨識加起來、經過的秒數含等待", abs(cpu - 2.5) < 1e-6 and abs(wall - 6.6) < 1e-6, (cpu, wall))
    (text, lat, cpu, wall, n), calls = run_live(5.0, 1.2, 2.0, 1.0)
    check("辨識比間隔慢（2 秒一次）：不排隊，下一次從「現在講到哪」接下去（1.2 → 3.2 秒），次數變少",
          [c[0] for c in calls if not c[1]] == [1.2, 3.2] and n == 2, calls)
    check("…講完到出字因此變長（上一次 interim 5.2 秒才跑完，再加整句 2 秒）", abs(lat - 2.2) < 1e-6, lat)
    (_r, calls) = run_live(1.0, 1.2, 0.1, 0.1)
    check("比間隔短的句子：沒有 interim，只有整句那一次", calls == [(1.0, True, 1.0)], calls)

    print("C 真的 whisper.dll")
    if not (ib.RUNTIME / "whisper.dll").is_file():
        print("  SKIP  沒有下載 whisper.cpp 執行檔（tests/_artifacts/igpu_bench/runtime）")
    else:
        w = ib.WhisperCpp()
        for strategy, label in ((ib.STRATEGY_BEAM, "beam"), (ib.STRATEGY_GREEDY, "greedy")):
            p = w.lib.whisper_full_default_params_by_ref(strategy).contents
            check(f"預設參數（{label}）讀出來是 whisper.cpp 的預設值＝結構對得上這個 DLL", ib.layout_problem(p, strategy) == "", ib.layout_problem(p, strategy))
        pp = w.params(ib.STRATEGY_BEAM, "zh", 4)
        p = pp.contents
        check("量測用的參數：語言、不帶前文、不重試、beam 3（跟 App 的 final 一樣）",
              (p.language, p.no_context, p.temperature_inc, p.beam_size, p.n_threads) == (b"zh", True, 0.0, 3, 4))
        check("interim：greedy、只取 1 個", w.params(ib.STRATEGY_GREEDY, "en", 4).contents.greedy_best_of == 1)
        devs = w.devices()
        check("看得到至少一個 Vulkan 裝置、名稱不是空的", bool(devs) and all(d[1] for d in devs), devs)
        check("裝置名稱對不到（或對到不只一個）會拒絕，不會默默用錯顯示卡", raises(lambda: w.pick_device("沒有這張卡"), RuntimeError)
              and (len(devs) < 2 or raises(lambda: w.pick_device(""), RuntimeError)))

        class Shifted(ib.ctypes.Structure):  # 假裝 whisper.cpp 改版、前面多了一個欄位
            _fields_ = [("extra", ib.ctypes.c_int)] + list(ib._FullParams._fields_)

        raw = w.lib.whisper_full_default_params_by_ref(ib.STRATEGY_BEAM)
        moved = ib.ctypes.cast(raw, ib.ctypes.POINTER(Shifted)).contents
        fake = ib._FullParams.from_buffer_copy(bytes(moved)[ib.ctypes.sizeof(ib.ctypes.c_int) * 2:] + b"\0" * 8)
        check("結構對不上（欄位位移）時 layout_problem 會講出來", ib.layout_problem(fake, ib.STRATEGY_BEAM) != "")

    print("D 翻譯量測：確認伺服器只看得到指定的顯示卡")
    from tools import igpu_mt_bench as mb

    listing = "Available devices:" + chr(10) + "  Vulkan0: AMD Radeon(TM) Graphics (78788 MiB, 74849 MiB free)" + chr(10)
    check("裝置名稱本身有括號也讀得完整", mb.DEV_RE.findall(listing) == ["AMD Radeon(TM) Graphics"], mb.DEV_RE.findall(listing))
    two = listing + "  Vulkan1: NVIDIA GeForce RTX 5070 Ti Laptop GPU (11944 MiB, 11176 MiB free)" + chr(10)
    check("兩張卡都列出來（量測時看到不只一張就要停）", len(mb.DEV_RE.findall(two)) == 2)
    check("沒有 Vulkan 裝置：空的", mb.DEV_RE.findall("Available devices:" + chr(10)) == [])

    print("ALL_IGPU_BENCH_PASSED" if not FAILS else f"FAILED: {FAILS}")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
