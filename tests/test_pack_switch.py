"""v4.0.10 📦 離線包「停用／啟用」：檔案留著、只是不用；按得回來、不必重新下載。

A 記號：存進離線包資料夾、重開還在、檔案壞了當作都啟用、寫不進磁碟時這次仍有效；相依的包（7B 要 1.8B 和加速包、內顯 small 要第一包）
B 翻譯：AI 離線翻譯 7B／1.8B／語言包停用後改用什麼；會議中停用（假伺服器）→ 正在翻的那句翻完才關、不掉句（U32）
C 智慧自動：停用 AI 離線翻譯 → 直接走線上；停用的包不會被拿來翻、提示叫人「啟用」不叫人重新下載（U14）
D 顯示卡／內顯加速包：停用後語音辨識和 AI 離線翻譯改用 CPU；啟用後換回來；只在按開始時換
E 辭典、英文語音
F 真的 📦 視窗：按鈕、狀態文字、中英文；停用中不會被當成沒下載
G 主程式：停用後狀態列說什麼、什麼時候生效；不改使用者的翻譯模式（U1）、不再問要不要下載（U27）；要多下載語音模型時先問
H 真的管線：停用加速包後按開始，CPU 模型抓不到 → 說原因、之後還按得動（控制執行緒不能結束）
I 簡報中英對照：真的翻譯流程，只把「送到網路」那一步換成記錄。沒同意之前線上必須 0 次：AI 離線翻譯啟動中、當掉、逾時、
  翻不合格、做到一半停用；同一時間的即時翻譯不受影響（U9）
J 第一次設定精靈：停用中的包不說「已安裝」就算了，要說停用中
全部不連網、不碰真的離線模型資料夾；可在鎖螢幕跑。

執行：.\\.venv\\Scripts\\python.exe tests\\test_pack_switch.py
"""
import json
import os
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("QSG_RENDER_LOOP", "basic")

import app.config as cfg_mod  # noqa: E402

OK = True
TMP = Path(tempfile.mkdtemp(prefix="ei_packs_"))
PACKS = TMP / "offline_models"
PACKS.mkdir()
cfg_mod.USER_DATA_DIR, cfg_mod.CONFIG_PATH, cfg_mod.OFFLINE_MODELS_DIR = TMP, TMP / "config.json", PACKS

from app import cuda_pack, igpu_asr, local_mt, offline_nmt, pack_switch, term_dicts, voice_out  # noqa: E402
from app.config import AppConfig  # noqa: E402

for _m in (cuda_pack, igpu_asr, offline_nmt, term_dicts):
    _m.OFFLINE_MODELS_DIR = PACKS
H, B7, CU = local_mt.HYMT_PACK_ID, local_mt.HYMT7B_PACK_ID, cuda_pack.PACK_ID


def check(name, cond, detail=""):
    global OK
    print(("  PASS " if cond else "  FAIL ") + name + ("" if cond else f"  -> {str(detail)[:300]}"), flush=True)
    OK = OK and bool(cond)


def wait(cond, sec=5.0):
    end = time.time() + sec
    while time.time() < end and not cond():
        time.sleep(0.01)
    return cond()


def plant_argos(base: Path, pid: str) -> None:
    (base / pid / "model").mkdir(parents=True, exist_ok=True)
    (base / pid / "model" / "model.bin").write_bytes(b"x")
    (base / pid / "sentencepiece.model").write_bytes(b"x")


# ---------------------------------------------------------------- A
def section_marks():
    print("[A] 記號")
    base = TMP / "a"
    check("沒有檔案＝都啟用", not pack_switch.is_off(B7, base))
    check("停用有改變；再按一次停用沒有改變", pack_switch.set_off(B7, True, base) and not pack_switch.set_off(B7, True, base))
    check("記在離線包資料夾、只有代號", json.loads((base / pack_switch.FILE_NAME).read_text(encoding="utf-8")) == {"disabled": [B7]})
    pack_switch._CACHE.clear()
    check("重開程式還記得", pack_switch.is_off(B7, base))
    check("別的資料夾不受影響", not pack_switch.is_off(B7, TMP / "a2"))
    pack_switch.set_off(B7, False, base)
    for need, dep in ((H, B7), (CU, B7), (igpu_asr.PACK_ID, igpu_asr.SMALL_PACK_ID)):
        pack_switch.set_off(need, True, base)
        check(f"{need} 停用 → {dep} 也不能用，但它自己沒被改成停用", pack_switch.is_off(dep, base) and not pack_switch.switched_off(dep, base)
              and pack_switch.blocked_by(dep, base) == need)
        pack_switch.set_off(need, False, base)
        check(f"{need} 啟用 → {dep} 跟著能用", not pack_switch.is_off(dep, base))
    ids = {p.pack_id for p in offline_nmt.OFFLINE_PACK_CATALOG}
    check("相依表的代號都在離線包清單裡", all({k, *v} <= ids for k, v in pack_switch.NEEDS.items()), pack_switch.NEEDS)
    (base / pack_switch.FILE_NAME).write_text("{broken", encoding="utf-8")
    pack_switch._CACHE.clear()
    check("檔案壞了 → 當作都啟用，不出錯", not pack_switch.is_off(B7, base))
    (TMP / "blocked").write_text("x", encoding="utf-8")  # 同名的檔案擋著，資料夾建不起來
    check("寫不進磁碟 → 這次執行照樣停用", pack_switch.set_off(B7, True, TMP / "blocked") and pack_switch.is_off(B7, TMP / "blocked"))


# ---------------------------------------------------------------- B
class Srv:
    """假的 llama-server：可以卡住一句，記錄有沒有在翻到一半時被關掉。"""
    made: list = []

    def __init__(self, _cmd, model, *, ngl, threads, env_path):
        self.name, self.ngl, self.up, self.gate, self.busy, self.cut = Path(model).name, ngl, True, None, 0, False
        self.log, self.proc = [], type("P", (), {"poll": lambda s: 0})()
        Srv.made.append(self)

    def alive(self):
        return self.up

    def chat(self, prompt, **_k):
        self.busy += 1
        try:
            if self.gate is not None:
                self.gate.wait(5)
            if not self.up:
                self.cut = True
                raise local_mt.httpx.ConnectError("gone")
            return "七十億版譯文" if "7B" in self.name else "小模型譯文"
        finally:
            self.busy -= 1

    def stop(self):
        self.up = False


def fake_install(base: Path, big: bool = True, rt: str = "cuda") -> None:
    """放一份「看起來裝好了」的檔案（稀疏檔，不占空間）。"""
    small = local_mt.engine_for(base)
    small.installed_runtime = lambda: rt
    small.dir.mkdir(parents=True, exist_ok=True)
    if big:
        d = base / B7
        d.mkdir(parents=True, exist_ok=True)
        with open(d / local_mt.MODEL_7B.name, "wb") as f:
            f.write(b"x")
        (d / "install.json").write_text(json.dumps({"model_sha256": local_mt.MODEL_7B.sha256}), encoding="utf-8")
        eng = local_mt.big_engine_for(base)
        eng.installed_runtime = lambda: "cuda" if local_mt.cublas_dirs() else ""


def section_translate():
    print("[B] 翻譯：停用之後改用什麼（假伺服器）")
    base = PACKS
    fake_install(base)
    saved = local_mt.LlamaServer, local_mt.cublas_dirs, local_mt._WARMUP, local_mt._CALIBRATE
    local_mt.LlamaServer, local_mt._WARMUP = Srv, ()
    local_mt.cublas_dirs = lambda: [] if cuda_pack.switched_off() else [TMP]
    pipe, ui = offline_nmt.OfflineNmtManager(base), offline_nmt.OfflineNmtManager(base)  # 管線和畫面各有一個管理物件
    try:
        check("沒停用：剩 8 GB → 這場用 7B", pipe.choose_hymt_for_session(20.0) == "7b")
        pipe.hymt_prewarm()
        check("兩個都就緒", wait(lambda: pipe.hymt.ready() and pipe.hymt_big.ready()))
        out = pipe.translate("Hello there", "en", "zh-TW")
        check("翻譯用 7B", out[0] == "七十億版譯文", out)

        big = next(s for s in Srv.made if "7B" in s.name)
        big.gate, got = threading.Event(), []
        t = threading.Thread(target=lambda: got.append(pipe.translate("A sentence in flight", "en", "zh-TW")))
        t.start()
        wait(lambda: big.busy == 1)
        check("會議中在畫面上停用 7B", ui.set_pack_enabled(B7, False))
        nxt = pipe.translate("The next sentence", "en", "zh-TW")
        check("下一句馬上改用 1.8B（無縫）", nxt[0] == "小模型譯文", nxt)
        time.sleep(0.2)
        check("正在翻的那一句還沒翻完 → 7B 還沒關", big.up)
        big.gate.set()
        t.join(5)
        check("正在翻的那一句照樣由 7B 翻完，沒有被切斷", got and got[0][0] == "七十億版譯文" and not big.cut, got)
        check("翻完就關掉 7B、放掉顯存", wait(lambda: not big.up))
        check("檔案沒有動、清單上還是已安裝", (base / B7 / local_mt.MODEL_7B.name).is_file() and ui.is_installed(B7))
        check("停用後按開始：顯存再多也不選 7B", pipe.choose_hymt_for_session(24.0) == "1.8b")
        n = len(Srv.made)
        check("　也不會在背景啟動它", not pipe.hymt_big.start_async() and len(Srv.made) == n)
        ui.set_pack_enabled(B7, True)
        check("啟用後按開始 → 又用 7B，不必下載", pipe.choose_hymt_for_session(20.0) == "7b" and wait(pipe.hymt_big.ready))

        print("  -- 使用者停用 7B 的時候，那一句剛好失敗")
        notices = []
        pipe.on_big_notice, big = notices.append, pipe.hymt_big._server
        big.gate, got = threading.Event(), []
        t = threading.Thread(target=lambda: got.append(pipe.translate("Cut in the middle", "en", "zh-TW")))
        t.start()
        wait(lambda: big.busy == 1)
        ui.set_pack_enabled(B7, False)
        pipe.hymt_big.stop()  # 等太久被關掉、或正好在「還沒開始翻」的空檔關掉
        big.gate.set()
        t.join(5)
        check("那一句改用 1.8B，沒有掉", got and got[0][0] == "小模型譯文", got)
        check("不誤報「7B 這場不能用」", notices == [] and not pipe.big_fallen, notices)
        ui.set_pack_enabled(B7, True)
        pipe.choose_hymt_for_session(20.0)
        wait(pipe.hymt_big.ready)
        big = pipe.hymt_big._server
        big.gate, got = threading.Event(), []
        t = threading.Thread(target=lambda: got.append(pipe.translate("A real crash", "en", "zh-TW")))
        t.start()
        wait(lambda: big.busy == 1)
        big.up = False
        big.gate.set()
        t.join(5)
        check("真的當掉 → 照舊說一次、改用 1.8B", got and got[0][0] == "小模型譯文" and len(notices) == 1, (got, notices))
        pipe.choose_hymt_for_session(20.0)
        wait(pipe.hymt_big.ready)
        pipe.hymt_big._server.up = False
        outs = [pipe.translate(f"Between sentences {i}", "en", "zh-TW")[0] for i in range(3)]
        check("兩句之間當掉 → 也說，而且只說一次", outs == ["小模型譯文"] * 3 and len(notices) == 2 and pipe.big_fallen, (outs, notices))
        pipe.on_big_notice = None

        print("  -- 停用 1.8B（整個 AI 離線翻譯）")
        ui.set_pack_enabled(H, False)
        check("AI 離線翻譯不能用，7B 跟著停", not pipe.hymt_usable("zh-TW") and not pipe.hymt_big.usable())
        check("兩個都關掉", wait(lambda: not any(s.up for s in Srv.made)))
        check("不會自己又啟動", not pipe.hymt_prewarm() and not pipe.hymt_prewarm_for("offline_nmt", "en", "zh-TW"))
        try:
            pipe.translate("Nothing left", "en", "zh-TW")
            msg = "翻出來了"
        except offline_nmt.OfflinePackMissingError as exc:
            msg = str(exc)
        check("指定離線、又沒有別的包 → 說停用中、叫人按「啟用」，不叫人下載", "停用中" in msg and "啟用" in msg and "下載" not in msg, msg)
        check("路線顯示停用中", pipe.describe_route("en", "zh-TW") == "離線包停用中", pipe.describe_route("en", "zh-TW"))

        print("  -- 語言包")
        plant_argos(base, "en_zt")
        plant_argos(base, "ja_en")
        pipe._get_argos = lambda pid: type("A", (), {"translate": lambda s, x: f"{pid}譯文"})()
        check("AI 停用 → 改用語言包", pipe.translate("Hi", "en", "zh-TW")[0] == "en_zt譯文")
        check("日文經英文轉譯", pipe.can_translate("ja", "zh-TW"))
        ui.set_pack_enabled("en_zt", False)
        check("語言包停用 → 直譯和轉譯都不用它", not pipe.can_translate("en", "zh-TW") and not pipe.can_translate("ja", "zh-TW"))
        saved_rt = pipe.hymt.installed_runtime
        pipe.hymt.installed_runtime = lambda: ""  # 沒裝 AI 離線翻譯的電腦
        msg = pipe.missing_message("ja", "zh-TW")
        check("提示說的是停用的那一包、不叫人重新下載", "「英文 → 繁體中文」停用中" in msg and "下載" not in msg, msg)
        check("真的沒下載的方向照舊叫人下載", "尚未下載" in pipe.missing_message("ko", "zh-TW"), pipe.missing_message("ko", "zh-TW"))
        pipe.hymt.installed_runtime = saved_rt
        ui.set_pack_enabled("en_zt", True)
        check("啟用回來", pipe.can_translate("en", "zh-TW"))
        ui.set_pack_enabled(H, True)

        print("  -- NVIDIA 加速包")
        pipe.hymt_prewarm()
        wait(pipe.hymt.ready)
        check("有加速包：1.8B 用顯示卡", pipe.hymt._server.ngl == 99)
        pipe.choose_hymt_for_session(20.0)
        wait(pipe.hymt_big.ready)
        pipe.hymt._save_manifest({**pipe.hymt.manifest(), "cpu_median_s": 9.0})  # 這台以前用 CPU 試翻過、太慢
        ui.set_pack_enabled(CU, False)
        time.sleep(0.2)
        out = pipe.translate("Still on the GPU", "en", "zh-TW")
        check("會議中停用加速包：7B 這場照用（跟畫面說的「下次按開始生效」一致）", out[0] == "七十億版譯文", (out, pipe.big_chosen, pipe.big_fallen, pipe.hymt_big.state()))
        check("　正在用的 1.8B 也不動、不會被「CPU 太慢」的舊紀錄擋掉改送線上", pipe.hymt.ready() and pipe.hymt_usable("zh-TW") and not pipe.hymt.too_slow())
        check("　下次按開始不選 7B", pipe.choose_hymt_for_session(24.0) == "1.8b" and not pipe.hymt_big.ready())
        ui.set_pack_enabled(CU, True)
        check("　會議中又啟用：什麼都不用重來", not pipe.hymt.renew_if_accel_changed() and pipe.hymt.ready())
        ui.set_pack_enabled(CU, False)
        pipe.hymt.stop()
        check("　伺服器關了以後才照 CPU 的紀錄：太慢、平常不用", not pipe.hymt.usable() and pipe.hymt.too_slow())
        pipe.hymt._save_manifest({k: v for k, v in pipe.hymt.manifest().items() if k != "cpu_median_s"})
        ui.set_pack_enabled(CU, True)
        pipe.hymt_prewarm()
        wait(pipe.hymt.ready)
        ui.set_pack_enabled(CU, False)
        local_mt._CALIBRATE = (("x", "en", "zh-TW"),)
        check("下次按開始 → 重新啟動", pipe.hymt.renew_if_accel_changed() and not pipe.hymt.renew_if_accel_changed())
        pipe.hymt_prewarm()
        wait(pipe.hymt.ready)
        check("　改用 CPU", pipe.hymt._server is not None and pipe.hymt._server.ngl == 0)
        pipe.hymt._too_slow = True
        ui.set_pack_enabled(CU, True)
        check("啟用加速包：CPU 試翻「太慢」不算數，下次按開始換回顯示卡", pipe.hymt.usable() and pipe.hymt.renew_if_accel_changed())
        pipe.hymt_prewarm()
        wait(pipe.hymt.ready)
        check("　用顯示卡", pipe.hymt._server.ngl == 99)

        pack_switch.set_off(B7, True, base)
        ui.delete_pack(B7)
        check("停用中刪除 → 真的刪掉，記號也清掉（之後重新下載是啟用的）", not (base / B7).exists() and not pack_switch.switched_off(B7, base))
        check("清單外的代號不理", not ui.set_pack_enabled("no_such_pack", False))
    finally:
        pipe.hymt_release()
        local_mt.LlamaServer, local_mt.cublas_dirs, local_mt._WARMUP, local_mt._CALIBRATE = saved


# ---------------------------------------------------------------- C
def section_auto_best():
    print("[C] 智慧自動")
    from app import translator as tr

    calls = []

    class Mgr(offline_nmt.OfflineNmtManager):
        def hymt_translate(self, *a, **k):
            calls.append("hymt")
            return "離線譯文"

    base = TMP / "c"
    base.mkdir()
    local_mt.engine_for(base).installed_runtime = lambda: "cpu"
    mgr = Mgr(base)
    t = tr.LiveTranslator(AppConfig(translator_provider="auto_best", source_language="en", target_language="zh-TW"), mgr)
    t._resolve_endpoint = lambda cfg: ("online", "", "", "auto_online")
    t._online_with_terms = lambda *a, **k: calls.append("online") or "線上譯文"
    check("沒停用：先用 AI 離線翻譯", t.translate("Good morning everyone") == "離線譯文" and calls == ["hymt"], calls)
    calls.clear()
    mgr.set_pack_enabled(H, False)
    out = t.translate("Good afternoon everyone")
    check("停用：直接走線上，不碰 AI 離線翻譯", out == "線上譯文" and calls == ["online"], (out, calls))
    calls.clear()
    mgr.set_pack_enabled(H, True)
    check("啟用：回到 AI 離線翻譯", t.translate("Good evening everyone") == "離線譯文" and calls == ["hymt"], calls)


# ---------------------------------------------------------------- D
class FakeFw:
    loads: list = []

    def __init__(self, model, device="cpu", compute_type="int8", **_k):
        FakeFw.loads.append((model, device))

    def transcribe(self, *_a, **_k):
        return iter(()), type("I", (), {"language": "en", "language_probability": 1.0})()


def section_asr():
    print("[D] 語音辨識：加速包停用／啟用")
    import faster_whisper

    from app import vad_asr as va

    saved = (faster_whisper.WhisperModel, va._probe_cuda_once, va.cuda_device_count_safe, cuda_pack.dll_dirs, cuda_pack.MEMBERS,
             va.whisper_model_on_disk, igpu_asr.IgpuPack.is_installed)
    faster_whisper.WhisperModel = FakeFw
    va._probe_cuda_once = lambda *_a: (True, "CUDA OK", False)
    va.cuda_device_count_safe = lambda: 1
    va.whisper_model_on_disk = lambda _n: True
    cuda_pack.MEMBERS, cuda_pack.dll_dirs = (), lambda: [TMP]  # 檔案都在（也代表 3.x 包在程式裡的那一份）
    try:
        for dev in ("auto", "cuda"):
            pack_switch.set_off(CU, False)
            FakeFw.loads.clear()
            status: list = []
            asr = va.WhisperASR(AppConfig(asr_provider="local_whisper", whisper_model="large-v3-turbo", whisper_device=dev), status.append)
            asr.warmup()
            check(f"{dev}：啟用時用顯示卡", FakeFw.loads == [("large-v3-turbo", "cuda")], FakeFw.loads)
            check("　沒有變動：按開始不重新載入", not asr.drop_if_packs_switched())
            pack_switch.set_off(CU, True)
            FakeFw.loads.clear()
            asr.warmup()
            check("　停用後、還沒按開始：正在用的模型不動", FakeFw.loads == [])
            check("　按開始 → 重新選引擎", asr.drop_if_packs_switched())
            asr.warmup()
            check("　改用 CPU，一次都沒載顯示卡版", FakeFw.loads and all(d == "cpu" for _m, d in FakeFw.loads), FakeFw.loads)
            check("　引擎列說「停用中」，不說沒下載或顯示卡壞掉", cuda_pack.OFF in asr.backend_label and not asr.gpu_fallback
                  and not any("還沒下載" in s for s in status), (asr.backend_label, status))
            check("　不問要不要下載", not asr.retry_gpu())
            pack_switch.set_off(CU, False)
            FakeFw.loads.clear()
            again = asr.drop_if_packs_switched()
            asr.warmup()
            check("　啟用後按開始 → 換回顯示卡", again and FakeFw.loads[-1] == ("large-v3-turbo", "cuda"), FakeFw.loads)
        asr = va.WhisperASR(AppConfig(asr_provider="local_whisper", whisper_model="base", whisper_device="auto"), lambda s: None)
        asr.warmup()
        pack_switch.set_off(igpu_asr.PACK_ID, True)
        check("自動、有 NVIDIA：切內顯包不重新載入語音模型", not asr.drop_if_packs_switched())
        va.cuda_device_count_safe = lambda: 0
        check("自動、沒有 NVIDIA：切內顯包要重新選", asr.drop_if_packs_switched())
        va.cuda_device_count_safe = lambda: 1
        pack_switch.set_off(igpu_asr.PACK_ID, False)

        va.whisper_model_on_disk = lambda n: n == "large-v3-turbo"  # 有顯示卡的電腦通常只下載過大模型
        def need(pid, nv=True, **k):
            return va.cpu_model_to_download(AppConfig(**{"asr_provider": "local_whisper", "whisper_model": "large-v3-turbo", "whisper_device": "auto", **k}), pid, nv)
        check("停用 NVIDIA 包、CPU 用的 base 還沒下載 → 說得出來", need(CU) == "base" and need(CU, whisper_device="cuda") == "base")
        check("　選 CPU、雲端辨識、極省記憶體 → 不用下載", not any((need(CU, whisper_device="cpu"), need(CU, asr_provider="openai_compatible_stt"),
                                                      need(CU, whisper_compute_type="ultra_low_mem"))))
        check("　內顯包：真的在用內顯才算", need(igpu_asr.PACK_ID) == "" and need(igpu_asr.PACK_ID, nv=False) == "base" and need(igpu_asr.PACK_ID, whisper_device="igpu") == "base")
        check("　跟語音無關的包不用", need(H) == "" and need(igpu_asr.SMALL_PACK_ID, whisper_device="igpu") == "")
        va.whisper_model_on_disk = lambda _n: True
        check("　已經有 base → 不用問", need(CU) == "")

        asr = va.WhisperASR(AppConfig(asr_provider="local_whisper", whisper_model="small", whisper_device="cpu"), lambda s: None)
        asr.warmup()
        pack_switch.set_off(CU, True)
        check("設定選 CPU：停用加速包完全沒影響", not asr.drop_if_packs_switched())
        pack_switch.set_off(CU, False)

        igpu_asr.IgpuPack.is_installed = lambda self: True
        check("內顯：兩包都啟用、選 small → 用 small", igpu_asr.model_for("small")[1] == "small")
        pack_switch.set_off(igpu_asr.SMALL_PACK_ID, True)
        check("　停用 small 那包 → 用 base", igpu_asr.model_for("small")[1] == "base")
        pack_switch.set_off(igpu_asr.PACK_ID, True)
        check("　停用第一包 → 不用內顯", igpu_asr.model_for("small") == (None, ""))
        asr = va.WhisperASR(AppConfig(asr_provider="local_whisper", whisper_model="small", whisper_device="igpu"), lambda s: None)
        asr.warmup()
        check("　引擎列說停用中", "內顯加速包停用中" in asr.backend_label, asr.backend_label)
        pack_switch.set_off(igpu_asr.PACK_ID, False)
        check("　啟用後按開始 → 重新選引擎", asr.drop_if_packs_switched())
        pack_switch.set_off(igpu_asr.SMALL_PACK_ID, False)
    finally:
        (faster_whisper.WhisperModel, va._probe_cuda_once, va.cuda_device_count_safe, cuda_pack.dll_dirs, cuda_pack.MEMBERS,
         va.whisper_model_on_disk, igpu_asr.IgpuPack.is_installed) = saved
    src = (ROOT / "app" / "pipeline.py").read_text(encoding="utf-8")
    start = src[src.index("def _do_start"):src.index("def _do_stop")]
    check("只在按開始時換（_do_start）", start.count("drop_if_packs_switched()") == 1 and start.count("renew_if_accel_changed()") == 1
          and src.count("drop_if_packs_switched()") == 1)


# ---------------------------------------------------------------- E
def section_dict_voice():
    print("[E] 辭典、英文語音")
    import sqlite3

    base = PACKS
    pid = term_dicts.CEDICT_PACK_ID
    (base / pid).mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(base / pid / term_dicts.DB_NAME)
    con.executescript("CREATE TABLE meta(k,v);CREATE TABLE c(id INTEGER,trad,simp,defs);CREATE TABLE g(id INTEGER,k,pos,tw);")
    con.execute("INSERT INTO meta VALUES('schema',?)", (term_dicts.SCHEMA,))
    con.execute("INSERT INTO c VALUES(1,'電腦','电脑','computer')")
    con.commit()
    con.close()
    check("辭典查得到", [c.text for c in term_dicts.lookup("電腦", "en")] == ["computer"], term_dicts.lookup("電腦", "en"))
    pack_switch.set_off(pid, True)
    check("停用 → 不查它；還是算下載過（不會再問要不要下載）", term_dicts.lookup("電腦", "en") == [] and term_dicts.usable() == [] and term_dicts.installed() == [pid])
    pack_switch.set_off(pid, False)
    check("啟用 → 又查得到", len(term_dicts.lookup("電腦", "en")) == 1 and term_dicts.usable() == [pid])
    v = voice_out.VoicePack(base)
    v.is_installed = lambda: True
    check("英文語音可以用", v.usable())
    pack_switch.set_off(voice_out.VOICE_PACK_ID, True)
    check("停用 → 不念", not v.usable() and v.is_installed())
    pack_switch.set_off(voice_out.VOICE_PACK_ID, False)


# ---------------------------------------------------------------- F
def section_window():
    print("[F] 真的 📦 視窗")
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    from app import i18n
    from app import ui_overlay as uo

    base = TMP / "f"
    for pid in ("en_zt", "ja_en"):
        plant_argos(base, pid)
    fake_install(base)
    offline_nmt._HAS_NVIDIA = True
    mgr = offline_nmt.OfflineNmtManager(base)
    seen = []
    dlg = uo.OfflinePacksDialog(mgr, on_switched=lambda pid, on: seen.append((pid, on)))
    dlg.show()

    def settle():
        end = time.time() + 0.3
        while time.time() < end:
            app.processEvents()
            time.sleep(0.01)

    settle()

    def row(pid):
        _s, st, _b, act = dlg._row_widgets[pid]
        sw = dlg._switch_btns[pid]
        return st.text(), act.text(), sw.text() if sw.isVisible() else ""

    check("已安裝的有「停用」、也還有「刪除」", row("en_zt")[1:] == ("刪除", "停用"), row("en_zt"))
    check("沒安裝的只有「下載」", row("de_en")[1:] == ("下載", ""), row("de_en"))
    check("每一包都有自己的按鈕", set(dlg._switch_btns) == {p["pack_id"] for p in mgr.list_packs()})
    sw = dlg._switch_btns["en_zt"]
    check("按鈕沒有被格子切掉", sw.width() >= sw.sizeHint().width() and sw.height() <= dlg.tbl.rowHeight(0), (sw.size(), sw.sizeHint()))
    dlg._switch_btns["en_zt"].click()
    settle()
    check("按「停用」：不跳視窗、狀態寫停用中、按鈕變「啟用」、還能刪除", row("en_zt") == ("⏸ 停用中（檔案還在）", "刪除", "啟用"), row("en_zt"))
    check("通知主程式", seen == [("en_zt", False)], seen)
    check("別的包不受影響", row("ja_en")[2] == "停用" and "已安裝" in row("ja_en")[0], row("ja_en"))
    dlg._switch_btns[H].click()
    settle()
    check("停用 1.8B → 7B 那一列說明被哪一包擋住，它自己的按鈕仍是「停用」", "暫停" in row(B7)[0] and "Hy-MT3" in dlg._row_widgets[B7][1].toolTip() and row(B7)[2] == "停用", row(B7))
    i18n.set_language("en")
    dlg.refresh_rows()
    settle()
    check("英文介面沒有漏翻", row("en_zt") == ("⏸ Off (files kept)", "Delete", "Turn on") and not any("\u4e00" <= c <= "\u9fff" for c in "".join(row(B7))), (row("en_zt"), row(B7)))
    shot = os.environ.get("EI_SHOT_DIR")
    if shot:
        dlg.grab().save(str(Path(shot) / "packs_en.png"))
    i18n.set_language("zh-TW")
    dlg.refresh_rows()
    settle()
    if shot:
        dlg.grab().save(str(Path(shot) / "packs_zh.png"))
    print("  -- 欄寬（每種介面語言放不放得下要量真的字型，在 test_pack_switch_window.py）")
    check("放不下的名稱，滑鼠移上去看得到整句", all(dlg.tbl.item(r, c).toolTip() == dlg.tbl.item(r, c).text() for r in range(dlg.tbl.rowCount()) for c in (0, 1)))
    dlg.tbl.setColumnWidth(0, 180)
    dlg.refresh_rows()
    settle()
    check("使用者自己拉過的欄寬，重新整理時不會跳回去", dlg.tbl.columnWidth(0) == 180, dlg.tbl.columnWidth(0))
    i18n.set_language("zh-TW")
    dlg.refresh_rows()
    settle()
    dlg._switch_btns["en_zt"].click()
    dlg._switch_btns[H].click()
    settle()
    check("按「啟用」回到原樣", "已安裝" in row("en_zt")[0] and row("en_zt")[2] == "停用" and "已安裝" in row(B7)[0], (row("en_zt"), row(B7)))
    dlg.close()


# ---------------------------------------------------------------- G
def section_bridge():
    print("[G] 主程式")
    from PySide6.QtWidgets import QApplication

    _app = QApplication.instance() or QApplication([])
    from app import ui_overlay as uo

    base = TMP / "g"
    plant_argos(base, "en_zt")
    fake_install(base)
    mgr = offline_nmt.OfflineNmtManager(base)
    b = uo.OverlayBridge(AppConfig(translator_provider="offline_nmt", source_language="en", target_language="zh-TW", voice_out_enabled=False))
    b._offline_mgr = mgr
    try:
        b.openOfflinePacks()
        dlg = b._offline_packs_dlg
        dlg._switch_btns[H].click()
        check("停用 1.8B、還有語言包：說檔案還在", "已停用，檔案還在" in b._status_text, b._status_text)
        dlg._switch_btns["en_zt"].click()
        check("指定離線翻譯、把最後一包也停用 → 提醒要啟用，不叫人下載", b._status_text.startswith("⚠") and "啟用" in b._status_text and "下載" not in b._status_text, b._status_text)
        check("使用者選的翻譯模式沒有被改", b._cfg.translator_provider == "offline_nmt")
        b._cfg.translator_provider = "auto_best"
        dlg._switch_btns[H].click()
        dlg._switch_btns[H].click()
        check("智慧自動停用 1.8B：說接下來改用什麼、線上會送到網路", "本機 LLM 或線上翻譯" in b._status_text and "送到網路" in b._status_text, b._status_text)
        b._cfg.translator_provider = "offline_nmt"
        dlg._switch_btns["en_zt"].click()
        dlg._switch_btns[H].click()
        check("啟用：說已啟用", "已啟用" in b._status_text and mgr.can_translate("en", "zh-TW"), b._status_text)
        b._is_running = True
        dlg._switch_btns[B7].click()
        check("會議中停用 7B：馬上生效，不說要等下次", "已停用，檔案還在" in b._status_text, b._status_text)
        dlg._switch_btns[B7].click()
        check("會議中啟用 7B：說下次按開始才生效", "下次按" in b._status_text, b._status_text)
        n = []
        mgr.download_pack = lambda *a, **k: n.append(a)
        mgr.set_pack_enabled("en_zt", False)
        check("停用中的包不會被重新下載", b.start_pack_download("en_zt") is False and n == [])
        from PySide6.QtWidgets import QMessageBox

        from app import vad_asr as va
        on_disk, rows, need_rows = va.whisper_model_on_disk, mgr.list_packs, []
        va.whisper_model_on_disk = lambda _n: False
        mgr.list_packs = lambda: need_rows
        need_rows.append({"pack_id": CU, "installed": True, "downloading": False, "disabled": False})
        dlg.refresh_rows = lambda: None
        b._cfg.asr_provider, b._cfg.whisper_model, b._cfg.whisper_device = "local_whisper", "large-v3-turbo", "auto"
        try:
            for answer, off in ((QMessageBox.StandardButton.No, False), (QMessageBox.StandardButton.Yes, True)):
                dlg._on_switch_clicked(CU)
                box = next(w for w in dlg.findChildren(QMessageBox) if w.isVisible())
                asked = box.text()
                before = pack_switch.switched_off(CU, base)
                box.done(int(answer))
                check(f"停用加速包要多下載語音模型 → 先問、說名稱和大小；按{'是' if off else '否'}＝{'停用' if off else '不動'}",
                      "base" in asked and "148 MB" in asked and not before and pack_switch.switched_off(CU, base) is off, (asked, before))
                _app.processEvents()
                _app.sendPostedEvents(None, 52)  # DeferredDelete：問過的視窗收掉
        finally:
            va.whisper_model_on_disk, mgr.list_packs = on_disk, rows
            pack_switch.set_off(CU, False, base)
        cuda_ok = b._cuda_offer_ok, mgr.is_installed
        b._cfg.whisper_device, b._backend_info, b._cuda_offer_ok = "auto", "ASR: CPU int8", True
        mgr.is_installed = lambda pid: True
        mgr.set_pack_enabled(CU, False)
        check("停用 NVIDIA 加速包後用 CPU：不跳「要不要下載加速包」", not b._want_cuda_hint(mgr))
        mgr.is_installed = cuda_ok[1]
        b._is_running = False
        dlg.close()
    finally:
        b.cleanup()


# ---------------------------------------------------------------- H
def section_start_failure():
    print("[H] 真的管線：重新載入語音模型失敗")
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QApplication

    _app = QApplication.instance() or QApplication([])
    from app.pipeline import TranslationPipeline
    from app.whisper_download import ModelDownloadError

    def run(case, how):
        pipe = TranslationPipeline(AppConfig(asr_provider="local_whisper", translator_provider="offline_nmt", auto_save_transcript=False))
        failed, errors, warm = [], [], []
        pipe.prepare_failed.connect(failed.append, Qt.DirectConnection)
        pipe.error_occurred.connect(errors.append, Qt.DirectConnection)
        pipe._asr.drop_if_packs_switched = pipe._asr.retry_gpu = lambda: False

        def warmup(status_cb=None, _w=warm):
            _w.append(1)
            raise ModelDownloadError("語音模型 base 還沒下載完（約 148 MB）：連不上下載網站")

        pipe._asr.warmup = warmup
        setattr(pipe._asr, how, lambda: True)
        prepared = []
        pipe._do_prepare = lambda force_reload=False, _p=prepared: _p.append(1) and False
        ctl = pipe._ctrl_thread
        try:
            pipe._ready = True
            pipe.start()
            check(f"{case}：說得出原因", wait(lambda: failed) and "還沒下載完" in failed[0] and errors == failed, (failed, errors))
            check("　沒有卡在忙碌、沒有假裝在翻譯", wait(lambda: not pipe._busy) and not pipe._running and not pipe._ready)
            check("　控制執行緒還活著", ctl.is_alive())
            pipe.start()
            check("　再按一次有反應：重新準備", wait(lambda: prepared) and len(warm) == 1, (prepared, warm))
            pipe._do_set_locked_window = lambda _t: 1 / 0
            pipe._cmd_queue.put(("SET_LOCKED_WINDOW", None))
            pipe.start()
            check("　別的命令出沒料到的錯也一樣：說一聲、下一個命令照做", wait(lambda: len(prepared) == 2) and len(errors) == 2 and ctl.is_alive(), (prepared, errors))
        finally:
            pipe.shutdown()
        check("　關得掉", wait(lambda: not ctl.is_alive()))

    run("停用加速包", "drop_if_packs_switched")
    run("再試一次顯示卡", "retry_gpu")

    pipe = TranslationPipeline(AppConfig(asr_provider="local_whisper", translator_provider="offline_nmt", auto_save_transcript=False))
    running, errors = [], []
    pipe.running_changed.connect(running.append, Qt.DirectConnection)
    pipe.error_occurred.connect(errors.append, Qt.DirectConnection)
    pipe._asr.drop_if_packs_switched = pipe._asr.retry_gpu = pipe._asr.preload_fallback = pipe._asr.needs_model_load = lambda *a: False

    def boom():
        raise OSError("no audio device")

    pipe._start_audio_capture = boom
    try:
        pipe._ready = True
        pipe.start()
        check("開始到一半出錯：說原因、收拾乾淨", wait(lambda: errors) and "no audio device" in errors[0] and not pipe._running and running == [False], (errors, running))
        threads = (pipe._asr_thread, pipe._trans_final_thread, pipe._trans_interim_thread)
        check("　工作執行緒都停了、沒有卡在忙碌", wait(lambda: not any(t.is_alive() for t in threads)) and not pipe._busy)
        pipe.start()
        check("　再按一次有反應", wait(lambda: len(errors) == 2) and pipe._ctrl_thread.is_alive(), errors)
    finally:
        pipe.shutdown()


# ---------------------------------------------------------------- I
def section_deck():
    print("[I] 簡報中英對照：做到一半變成要送到網路")
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance() or QApplication([])
    from app import deck_preview as dp
    from app import ui_overlay as uo

    dp.ASK_RECHECK_S = 0.05
    folder = TMP / "deck"
    folder.mkdir()

    def make(name, n=6):
        p = folder / name
        import zipfile

        with zipfile.ZipFile(p, "w") as z:
            body = "".join(f"<w:p><w:r><w:t>Line number {i} of {name}</w:t></w:r></w:p>" for i in range(n))
            z.writestr("word/document.xml", '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body>'
                       + body + "</w:body></w:document>")
        return p

    base = TMP / "i"
    base.mkdir()
    from app import translator as tr
    from app.pipeline import _FileEngine

    hymt = local_mt.engine_for(base)
    hymt.installed_runtime = lambda: "cuda"
    mgr = offline_nmt.OfflineNmtManager(base)
    cfg = AppConfig(translator_provider="auto_best", source_language="en", target_language="zh-TW", voice_out_enabled=False)
    net: list = []  # 真的會送到網路的那一步：每次記一筆原文
    llm: list = []  # 送給本機 LLM 的
    script = {"start_s": 0.0, "bad": None, "timeout": None, "crash": None, "crash_left": 0}

    class Server(Srv):
        """假的 llama-server：可以慢慢啟動、某一句翻不合格／逾時／當掉。"""

        def __init__(self, *a, **k):
            time.sleep(script["start_s"])
            super().__init__(*a, **k)

        def chat(self, prompt, **k):
            if script["bad"] and script["bad"] in prompt:
                return ""
            if script["timeout"] and script["timeout"] in prompt:
                raise local_mt.httpx.ReadTimeout("slow")
            if script["crash"] and script["crash"] in prompt and script["crash_left"] > 0:
                script["crash_left"] -= 1
                self.up = False
                raise local_mt.httpx.ConnectError("gone")
            return super().chat(prompt, **k)

    def translator():
        t = tr.LiveTranslator(cfg, mgr)
        for n in ("_call_google_gtx", "_call_google_clients5", "_call_mymemory"):
            setattr(t, n, lambda text, _s, _d: net.append(text) or "線上譯文")

        def post(_client, base_url, _h, payload, _t, is_local):
            text = payload["messages"][-1]["content"]
            (llm if is_local else net).append(text)
            return tr.httpx.Response(200, json={"choices": [{"message": {"content": "模型譯文"}}]})

        t._llm_post = post
        return t

    class Eng(_FileEngine):
        """真的 _FileEngine＋真的 LiveTranslator，只多記「翻了第幾句」。"""

        def __init__(self):
            super().__init__(type("P", (), {"_cfg": cfg, "_translator": translator()})())
            self.n, self.at, self.hook = 0, 0, None

        def _count(self, out):
            self.n += 1
            if self.hook is not None and self.n == self.at:
                self.hook()
            return out

        def translate(self, text, lang):
            return self._count(super().translate(text, lang))

        def translate_local(self, text, lang, stop):
            return self._count(super().translate_local(text, lang, stop))

    saved = local_mt.LlamaServer, local_mt.cublas_dirs, local_mt._WARMUP, tr.fetch_available_models, tr.reachable_local_url
    local_mt.LlamaServer, local_mt.cublas_dirs, local_mt._WARMUP = Server, lambda: [TMP], ()
    tr.fetch_available_models = lambda *a, **k: ([], None)  # 這台沒開 LM Studio／Ollama
    b = uo.OverlayBridge(cfg)
    b._offline_mgr = mgr
    b._is_ready = True

    def until(cond, sec=8.0):
        end = time.time() + sec
        while time.time() < end and not cond():
            app.processEvents()
            time.sleep(0.01)
        return bool(cond())

    def run(name, extra=(), off_at=2, **how):
        eng = Eng()
        eng.at, eng.hook = off_at, lambda: mgr.set_pack_enabled(H, False)
        mgr.set_pack_enabled(H, True)
        hymt.stop()  # 每一份都從「AI 離線翻譯還沒啟動」開始
        script.update({"start_s": 0.0, "bad": None, "timeout": None, "crash": None, "crash_left": 0, **how})
        net.clear()
        llm.clear()
        if b._deck_queue is not None:
            b._deck_queue.close()
            b._deck_queue = None
        until(lambda: False, 0.05)
        b._notice, b._notice_queue = None, []
        b.set_file_engine(lambda: eng)
        paths = [make(name), *(make(x) for x in extra)]
        b.start_deck_preview([str(p) for p in paths], confirm=lambda *a: (_ for _ in ()).throw(AssertionError("開始時不會送網路，不該問")))
        return eng, b._deck_queue

    try:
        eng, q = run("a.docx", ("b.docx",))
        check("停用後停下來問，寫出送去哪裡", until(lambda: "送到免費線上翻譯" in b.noticeText) and q.jobs[0].state == "ask", (b.noticeText, q.jobs[0].state))
        check("　按鈕：送到網路翻譯／不用了", b.noticeAction == "送到網路翻譯" and b.noticeDismiss == "不用了", (b.noticeAction, b.noticeDismiss))
        until(lambda: False, 0.4)
        check("　沒回答之前一句都沒送", net == [] and eng.n == 2 and q.busy(), (net, eng.n))
        b.dismissNotice()
        check("按「不用了」：整批取消、什麼都沒送、不留半個檔", until(lambda: not q.busy()) and net == [] and all(j.state == "cancelled" for j in q.jobs)
              and not list(folder.glob("*_雙語*")) and b.noticeText == "", ([j.state for j in q.jobs], net, b.noticeText))

        eng, q = run("c.docx")
        until(lambda: "送到免費線上翻譯" in b.noticeText)
        mgr.set_pack_enabled(H, True)
        check("不回答、改按「啟用」→ 自己接著翻完，提示收掉，沒有送出", until(lambda: q.jobs[0].state == "done") and net == []
              and until(lambda: b._notice is not None and b._notice[0] == "deck_done"), (q.jobs[0].state, net, b._notice))
        b.dismissNotice()

        eng, q = run("d.docx", ("e.docx",))
        until(lambda: "送到免費線上翻譯" in b.noticeText)
        b.acceptNotice()
        check("按「送到網路翻譯」→ 翻完，後面排隊的不再問", until(lambda: all(j.state == "done" for j in q.jobs)) and len(net) == 10, ([j.state for j in q.jobs], len(net)))
        until(lambda: False, 0.1)
        check("　提示收掉", b._notice is None or b._notice[0] != "deck_cloud", b._notice)
        b.dismissNotice()

        eng, q = run("f.docx")
        until(lambda: "送到免費線上翻譯" in b.noticeText)
        q.set_gate(listening=True)
        b.acceptNotice()
        until(lambda: q.jobs[0].state == "paused")
        check("同意的時候正在監聽 → 還是先暫停", q.jobs[0].state == "paused" and eng.n == 2 and net == [], (q.jobs[0].state, eng.n))
        t0 = time.time()
        q.close()
        check("等回答／暫停時關程式不會卡住", time.time() - t0 < 2)
        eng, q = run("g.docx")
        until(lambda: "送到免費線上翻譯" in b.noticeText)
        t0 = time.time()
        q.close()
        check("　正在問的時候關程式：不送、不卡", time.time() - t0 < 2 and net == [] and not (folder / "g_雙語.docx").exists())

        def text_of(name):
            import zipfile

            with zipfile.ZipFile(folder / name) as z:
                return z.read("word/document.xml").decode("utf-8")

        def finished(name, **how):
            eng, q = run(name + ".docx", off_at=0, **how)
            ok = until(lambda: q.jobs[0].state in ("done", "ask"))
            return eng, q.jobs[0], ok

        print("  -- 沒同意上網，AI 離線翻譯出各種狀況（真的翻譯流程）")
        eng, job, _ok = finished("h1", start_s=0.6)
        check("還在啟動 → 等它好，每一段都在這台電腦翻，線上 0 次", job.state == "done" and net == [] and job.stats["failed"] == 0 and job.stats["translated"] == 6, (job.state, net, job.stats))
        real = mgr.hymt_translate

        def just_ready(*a, **k):  # 丟出「啟動中」之後、檢查之前，伺服器剛好啟動好
            mgr.hymt_translate = real
            mgr.hymt_prewarm()
            wait(hymt.ready)
            raise local_mt.HymtUnavailable("starting")

        mgr.hymt_translate = just_ready
        eng, job, _ok = finished("h1b")
        check("　剛好在檢查前一刻啟動好 → 那一段照樣翻", job.state == "done" and net == [] and job.stats["failed"] == 0, (job.state, net, job.stats))
        check("　文件的文字沒有放進即時翻譯的前後文", list(eng._p._translator._context) == [], list(eng._p._translator._context))
        eng, job, _ok = finished("h2", bad="Line number 3")
        until(lambda: "沒翻出來" in b.noticeText)
        check("一段翻不合格 → 那一段標失敗、其他照翻，線上 0 次", job.state == "done" and net == [] and job.stats["failed"] == 1 and job.stats["translated"] == 5
              and "沒有送到網路" in text_of("h2_雙語.docx"), (job.state, net, job.stats))
        check("　做好的通知說有幾段沒翻出來", "1 段沒翻出來" in b.noticeText, b.noticeText)
        eng, job, _ok = finished("h3", timeout="Line number 2")
        check("一段逾時 → 一樣，線上 0 次", job.state == "done" and net == [] and job.stats["failed"] == 1, (job.state, net, job.stats))
        eng, job, _ok = finished("h4", crash="Line number 2", crash_left=1)
        check("當掉一次 → 重開後同一段再翻，沒有少，線上 0 次", job.state == "done" and net == [] and job.stats["failed"] == 0, (job.state, net, job.stats))
        eng, job, _ok = finished("h5", crash="Line number 2", crash_left=99)
        until(lambda: "送到免費線上翻譯" in b.noticeText)
        check("一直當 → 停下來問，線上 0 次；沒停用就不叫人按「啟用」", job.state == "ask" and net == [] and "啟用" not in b.noticeText, (job.state, net, b.noticeText))
        b.acceptNotice()
        check("　同意 → 從那一段接著翻完", until(lambda: job.state == "done") and job.stats["failed"] == 0 and "Line number 0" not in "".join(net) and len(net) >= 1, (job.state, job.stats, net))

        plant_argos(base, "en_zt")
        argos = offline_nmt.OfflineNmtManager._get_argos
        offline_nmt.OfflineNmtManager._get_argos = lambda self, pid: type("A", (), {"translate": lambda s, x: "語言包譯文"})()
        try:
            eng, job, _ok = finished("h6", bad="Line number 3")
            check("翻不合格、有離線語言包 → 用語言包，線上 0 次", job.state == "done" and net == [] and job.stats["failed"] == 0 and "語言包譯文" in text_of("h6_雙語.docx"), (job.state, net, job.stats))
        finally:
            offline_nmt.OfflineNmtManager._get_argos = argos
            mgr.delete_pack("en_zt")
        tr.fetch_available_models = lambda prov, *a, **k: (["m"], "m") if prov == "lm_studio" else ([], None)
        tr.reachable_local_url = lambda u, *a, **k: u
        eng, job, _ok = finished("h7", bad="Line number 3")
        check("翻不合格、有開本機 LLM → 用它，線上 0 次", job.state == "done" and net == [] and len(llm) == 1 and job.stats["failed"] == 0, (job.state, net, len(llm), job.stats))
        tr.fetch_available_models = lambda *a, **k: ([], None)
        cfg.translator_api_key, cfg.translator_base_url, cfg.translator_model = "k", "https://api.example.com/v1", "m"
        eng, job, _ok = finished("h8", bad="Line number 3")
        check("翻不合格、智慧自動有填雲端金鑰 → 也不送，線上 0 次", job.state == "done" and net == [] and job.stats["failed"] == 1, (job.state, net, job.stats))
        cfg.translator_api_key, cfg.translator_base_url, cfg.translator_model = "", "", ""

        eng, q = run("h9.docx", off_at=0, start_s=0.6)
        until(lambda: hymt.state()[0] == local_mt.STATE_STARTING)
        check("啟動中，即時翻譯照舊先走線上（不受文件影響）", eng._p._translator.translate("A live sentence", "en") == "線上譯文" and net == ["A live sentence"], net)
        mgr.set_pack_enabled(H, False)
        until(lambda: "送到免費線上翻譯" in b.noticeText)
        check("啟動到一半停用 → 停下來問，文件的字一個都沒送", q.jobs[0].state == "ask" and net == ["A live sentence"], (q.jobs[0].state, net))
        print("  -- 監聽中按過「強制中斷」，停止之後才做的文件、影片（中斷的旗標到下次按開始才清）")
        eng, q = run("k1.docx", off_at=0)
        t = eng._p._translator
        t.abort_inflight()
        until(lambda: q.jobs[0].state in ("done", "ask"))
        job = q.jobs[0]
        check("中英對照：每一段都有譯文，不是空白；線上 0 次", job.state == "done" and job.stats["translated"] == 6 and net == []
              and text_of("k1_雙語.docx").count("小模型譯文") == 6, (job.state, job.stats))
        check("影片字幕同一條路：也有譯文", eng.translate("A video line", "en") == "小模型譯文", eng.translate("A video line", "en"))
        check("　即時的句子還是照樣中斷（旗標沒有被清掉）", t.translate("An aborted live line", "en") == "")
        from app.pipeline import TranslationPipeline

        host = type("H", (), {"_translator": t, "_cfg": cfg, "_peer_lang_seen": "en", "_reverse": lambda self: t})()
        check("　框選翻譯、快速回話也不會變成空白", TranslationPipeline.translate_text(host, "Selected words", "en") == "小模型譯文"
              and TranslationPipeline.translate_reply(host, "A quick reply")[0] == "小模型譯文")
        check("文件的文字沒有留在即時翻譯的前後文裡", not any("k1.docx" in s for s, _z in t._context), list(t._context))
        t.close()
        check("程式要關了：都停", eng.translate("After close", "en").startswith("（翻譯失敗"), eng.translate("After close", "en"))
        t2 = Eng()
        t2._p._translator.translate = lambda *a, **k: ""
        check("真的翻出空白 → 寫明翻譯失敗，不留空白", t2.translate("x", "en").startswith("（翻譯失敗") and t2.translate_local("x", "en", lambda: False).startswith("（翻譯失敗"))

        cfg.translator_provider, tr.reachable_local_url = "lm_studio", lambda *a, **k: None
        eng, job, _ok = finished("k2")
        body = text_of("k2_雙語.docx") if job.state == "done" else ""
        check("指定 LM Studio、沒開 → 保留原本的說明，線上 0 次", "LM Studio 連不上或不能用" in body and net == [], (job.state, body[-300:], net))
        cfg.translator_provider = "auto_best"

        eng, q = run("h10.docx", off_at=0, start_s=3.0)
        until(lambda: hymt.state()[0] == local_mt.STATE_STARTING)
        t0 = time.time()
        q.close()
        check("等啟動的時候關程式 → 馬上停，不送", time.time() - t0 < 2 and net == [] and not (folder / "h10_雙語.docx").exists(), (time.time() - t0, net))
    finally:
        hymt.stop()
        local_mt.LlamaServer, local_mt.cublas_dirs, local_mt._WARMUP, tr.fetch_available_models, tr.reachable_local_url = saved
        mgr.set_pack_enabled(H, True)
        b.cleanup()


# ---------------------------------------------------------------- J
def section_wizard():
    print("[J] 第一次設定精靈")
    from PySide6.QtWidgets import QApplication

    _app = QApplication.instance() or QApplication([])
    from app.first_run_wizard import FirstRunWizard

    base = TMP / "j"
    plant_argos(base, "en_zt")
    local_mt.engine_for(base).installed_runtime = lambda: "cpu"
    mgr = offline_nmt.OfflineNmtManager(base)
    for off in (False, True):
        mgr.set_pack_enabled("en_zt", not off)
        mgr.set_pack_enabled(H, not off)
        w = FirstRunWizard(AppConfig(source_language="en", target_language="zh-TW"), offline_mgr=mgr)
        a, p = w.lbl_ai_hint.text(), w.lbl_pack_hint.text()
        check("停用中：說停用中、去哪裡啟用，不叫人下載" if off else "沒停用：說已安裝", ("停用" in a and "停用" in p and "啟用" in a) if off
              else (a.startswith("✅") and p.startswith("✅")), (a, p))
        check("　不會勾選重新下載", w.selected_packs() == [], w.selected_packs())
        w.close()


def main() -> int:
    for sec in (section_marks, section_translate, section_auto_best, section_asr, section_dict_voice, section_window, section_bridge,
                section_start_failure, section_deck, section_wizard):
        try:
            sec()
        except Exception as exc:  # noqa: BLE001
            import traceback

            traceback.print_exc()
            check(f"{sec.__name__} 跑得完", False, repr(exc))
    print("ALL_PACK_SWITCH_PASSED" if OK else "PACK_SWITCH_FAILED")
    return 0 if OK else 1


if __name__ == "__main__":
    sys.exit(main())
