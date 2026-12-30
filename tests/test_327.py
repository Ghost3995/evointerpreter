"""v3.27：加強氣音辨識的斷句——氣音音量有起伏，3.26 的閘門一低下去就關，一句話被切成兩三段
（中文真人氣音 180 句切成 386 段、短於 1 秒的 106 段，Whisper 對碎片把握度低，一半被丟掉）。
改成「開的門檻不變（高過底噪 12 dB、10 個音框裡 8 個），開著之後只要還高過底噪 6 dB（10 個裡 5 個）就不關」。

#53：看影片時很多個聲紋都叫「語者 1」——「出聲的視窗」換來換去，每換一次講者就全部重來；改成同一個程式不因為別的視窗跑到前面就換、
回到原來的影片時原來的講者回來。
#52（量測時發現）：顯示卡驅動暫時異常時，探測的第一步會讓整個程式消失，沒有退回 CPU → 先用接得住的方式問驅動。

執行：.\\.venv\\Scripts\\python.exe tests\\test_327.py   （不需要顯示卡；有 tests\\_artifacts\\whisper_zh 的真人氣音時多跑一段真實素材）
"""
import contextlib
import ctypes
import io
import logging
import os
import subprocess
import sys
import types
from pathlib import Path
from types import SimpleNamespace

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app import config as cfg_mod  # noqa: E402
from app import vad_asr  # noqa: E402

OK = True
N = vad_asr.FRAME_SAMPLES
SR = vad_asr.SAMPLE_RATE
RNG = np.random.default_rng(327)
QUIET, LOUD, SOFT = 0.003, 0.03, 0.0085  # 底噪約 -50 dBFS；氣音大聲的音節 +20 dB、小聲的音節 +9 dB


def check(name, cond, detail=""):
    global OK
    OK &= bool(cond)
    print(f"  {'PASS' if cond else 'FAIL'}  {name}{('  -> ' + str(detail)[:300]) if not cond else ''}", flush=True)


def noise(frames: int, level: float) -> list:
    return [(RNG.standard_normal(N) * level).astype(np.float32) for _ in range(frames)]


def wavy(phrases: int = 4) -> list:
    """有起伏的一句氣音：每個詞開頭大聲（12 個音框），後面大小聲交錯（25 個音框裡大約三分之一大聲，約 0.8 秒）。"""
    out = []
    for _ in range(phrases):
        out += noise(12, LOUD)
        for k in range(25):
            out += noise(1, QUIET if k % 12 == 11 else (LOUD if k % 3 == 0 else SOFT))  # 字跟字之間偶爾一個音框掉到底噪（真的講話都有）
    return out


class DeafVad:
    """Silero 對氣音的反應：幾乎不給分。"""

    def prob(self, frame):
        return 0.05

    def reset_states(self):
        pass


def segmenter(assist: bool):
    cfg = cfg_mod.AppConfig()
    cfg.enable_speaker_diarization = False
    cfg.adaptive_split = False
    cfg.breath_assist = assist
    seg = vad_asr.UtteranceSegmenter(cfg, None)
    seg._vad = DeafVad()
    return seg


def finals_of(seg, frames, t0: float = 100.0):
    out = []
    for i, f in enumerate(frames):
        out += [e for e in seg.push_frame(f, ts=t0 + i * N / SR) if e.is_final]
    return out


def section_gate():
    print("A. 閘門開著之後，音量有起伏也不關（BreathGate）")
    sentence = wavy()
    g = vad_asr.BreathGate()
    opened = [g.step(f) for f in noise(120, QUIET) + sentence + noise(60, QUIET)]
    body = opened[120 + vad_asr.BREATH_NEED: 120 + len(sentence)]
    check("一句有起伏的氣音：打開之後整句都開著（3.26 會在小聲的音節關掉）", all(body), f"{sum(body)}/{len(body)} 個音框開著")
    check("只有底噪時不開", not any(opened[:120]))
    after = opened[120 + len(sentence):]
    check("氣音停了之後幾個音框內關上（不會一直開著）", not any(after[vad_asr.BREATH_WINDOW:]), sum(after))
    g = vad_asr.BreathGate()
    opened = [g.step(f) for f in noise(120, QUIET) + noise(200, SOFT)]
    check("一直只比底噪大 8 dB 的聲音（翻紙、鍵盤）：從來不開（低門檻只用來「不關」，不能用來「開」）", not any(opened), sum(opened))
    g = vad_asr.BreathGate()
    opened = [g.step(f) for f in noise(120, QUIET) + noise(3, LOUD) + noise(60, SOFT)]
    check("很短的一聲（0.1 秒）接著小聲音：不開", not any(opened), sum(opened))
    g = vad_asr.BreathGate()
    opened = [g.step(f) for f in noise(120, QUIET) + noise(30, LOUD) + noise(int(6 * SR / N), SOFT)]
    tail = opened[-int(2 * SR / N):]
    check("氣音之後接著一直不停的小聲音：幾秒內關上（底噪估計追上來），不會整段都送去辨識", not any(tail), sum(tail))
    check("開的門檻沒變（12 dB、10 個裡 8 個）", (vad_asr.BREATH_SNR_DB, vad_asr.BREATH_WINDOW, vad_asr.BREATH_NEED) == (12.0, 10, 8))
    # 一般講話（Silero 自己聽得到）不用低門檻：不然句尾被環境聲拖長，整句被當成「靠補判切出來的」而走嚴格把握度
    frames = noise(120, QUIET) + noise(40, LOUD) + noise(60, SOFT)
    voiced = [False] * 120 + [True] * 40 + [False] * 60
    g = vad_asr.BreathGate()
    opened = [g.step(f, v) for f, v in zip(frames, voiced)]
    check("一般講話（人聲偵測自己聽得到）之後接著小聲音：照 3.26 幾個音框內就關，不被拖長", not any(opened[160 + vad_asr.BREATH_WINDOW:]), sum(opened[160:]))
    g = vad_asr.BreathGate()
    opened = [g.step(f, False) for f in frames]
    check("同樣的聲音但人聲偵測沒聽到（氣音）：小聲的部分還開著一陣子", sum(opened[160:]) > 2 * vad_asr.BREATH_WINDOW, sum(opened[160:]))
    g = vad_asr.BreathGate()
    opened = [g.step(f, i in (125, 131, 140)) for i, f in enumerate(noise(120, QUIET) + wavy() + noise(60, QUIET))]
    check("氣音裡偶爾一兩個音框被當成人聲：不影響（要累積約 0.3 秒才算一般講話）", all(opened[120 + vad_asr.BREATH_NEED: 120 + len(wavy())]))


def section_segmenter():
    print("B. 切句：有起伏的一句氣音是一句，不是好幾段")
    stream = noise(100, QUIET) + wavy() + noise(80, QUIET)
    check("設定關：氣音切不出句子（照舊）", finals_of(segmenter(False), stream) == [])
    got = finals_of(segmenter(True), stream)
    spoken = len(wavy()) * N / SR
    check("設定開：整句切成一句（3.26 切成好幾段）", len(got) == 1, [round(len(e.audio) / SR, 2) for e in got])
    if got:
        check("這一句涵蓋整段氣音", len(got[0].audio) / SR >= spoken * 0.95, (round(len(got[0].audio) / SR, 2), round(spoken, 2)))
        check("算是「靠補判切出來的」（辨識把握度門檻照舊比較嚴）", vad_asr.breath_rescued(True, got[0].breath_s, got[0].silero_s))
    src = (ROOT / "app" / "vad_asr.py").read_text(encoding="utf-8")
    check("切句把人聲偵測的結果交給閘門（一般講話才認得出來）", "self._breath.step(frame_512, is_speech)" in src)
    two = noise(100, QUIET) + wavy(2) + noise(60, QUIET) + wavy(2) + noise(80, QUIET)  # 中間真的停了約 1.9 秒
    got = finals_of(segmenter(True), two)
    check("兩句氣音中間真的停了：還是兩句（不會黏成一句）", len(got) == 2, [round(len(e.audio) / SR, 2) for e in got])


def section_real():
    print("C. 真實素材：中文真人氣音（只在有 tests\\_artifacts\\whisper_zh 的電腦上跑）")
    if not (ROOT / "tests" / "_artifacts" / "whisper_zh" / "audio").exists():
        print("  SKIP  這台沒有素材")
        return
    from tools import whisper_voice_bench as b

    b.LANG = "zh"
    whisper, normal = b.load_clips_zh("whisper", 5), b.load_clips_zh("normal", 5)
    g = 10.0 ** ((-26.0 - float(np.mean([b.db(b.rms(a)) for _i, _t, a in normal]))) / 20.0)  # 一般講話平均 -26 dBFS 的實際音量
    whisper = [(i, t, np.clip(a * g, -1.0, 1.0).astype(np.float32)) for i, t, a in whisper]
    noise_bed = b.meeting_noise(60.0)
    noise_bed = (noise_bed * 10.0 ** ((-60.0 - b.db(b.rms(noise_bed))) / 20.0)).astype(np.float32)
    cfg = cfg_mod.AppConfig()
    cfg.source_language, cfg.glossary = "zh", {}
    stream, spans = b.build_stream(whisper, 1.0, noise_bed)
    finals, _rescued = b.segment(stream, cfg, {"app": True})
    per, cov = [], []
    for _cid, _ref, c0, c1 in spans:
        hit = [(max(f[0], c0), min(f[1], c1)) for f in finals if min(f[1], c1) - max(f[0], c0) > 0.05]
        per.append(len(hit))
        cov.append(min(1.0, sum(e - s for s, e in hit) / (c1 - c0)))
    single, short = sum(1 for n in per if n == 1), sum(1 for f in finals if f[1] - f[0] < 1.0)
    print(f"  {len(spans)} 句 → {len(finals)} 段；剛好一段 {single} 句、沒切到 {per.count(0)} 句；涵蓋 {100 * float(np.mean(cov)):.1f}%；短於 1 秒 {short} 段")
    check("每一句都有切到", per.count(0) == 0, per.count(0))
    check("七成以上的句子是完整一段（3.26：約兩成）", single >= 0.7 * len(spans), (single, len(spans)))
    check("涵蓋九成以上的講話時間（3.26：約 79%）", float(np.mean(cov)) >= 0.90, round(100 * float(np.mean(cov)), 1))
    check("短於 1 秒的碎片不到一成（3.26：約四分之一）", short <= 0.1 * len(finals), (short, len(finals)))


class FakeNv:
    """假的 nvcuda.dll：照設定回傳，或丟出 ctypes 把存取違規轉成的 OSError。"""

    def __init__(self, init=0, free_mb=8000.0, boom=None):
        self.init, self.free_mb, self.boom = init, free_mb, boom

    def cuInit(self, _flags):
        if self.boom is not None:
            raise self.boom
        return self.init

    def cuDeviceGet(self, _dev, _idx):
        return 0

    def cuDevicePrimaryCtxRetain(self, _ctx, _dev):
        return 0

    def cuCtxSetCurrent(self, _ctx):
        return 0

    def cuMemGetInfo_v2(self, free_b, tot_b):
        free_b._obj.value = int(self.free_mb * 1048576)
        tot_b._obj.value = 12288 * 1048576
        return 0

    def cuDevicePrimaryCtxRelease_v2(self, _dev):
        return 0


@contextlib.contextmanager
def fake_cuda(nv=None, load_error=None, count=1):
    """換掉 nvcuda 與 ctranslate2；回傳的清單記下 ctranslate2 被問了幾次（真的那個在驅動異常時會讓整個程序當掉）。"""
    asked: list = []
    ct2 = types.ModuleType("ctranslate2")
    ct2.get_cuda_device_count = lambda: (asked.append(1), count)[1]
    orig_load, orig_ct2 = vad_asr._load_nvcuda, sys.modules.get("ctranslate2")

    def load():
        if load_error is not None:
            raise load_error
        return nv

    vad_asr._load_nvcuda = load
    sys.modules["ctranslate2"] = ct2
    try:
        yield asked
    finally:
        vad_asr._load_nvcuda = orig_load
        if orig_ct2 is None:
            sys.modules.pop("ctranslate2", None)
        else:
            sys.modules["ctranslate2"] = orig_ct2


def section_cuda_probe():
    print("D. #52 顯示卡驅動異常時不能讓整個程式消失（先用接得住的方式問驅動，正常才問 ctranslate2）")
    violation = OSError("exception: access violation writing 0x000000000000293C")  # 這台實際看到的訊息
    with fake_cuda(FakeNv(boom=violation)) as asked:
        r = vad_asr._probe_cuda_once("large-v3-turbo", "int8_float16")
        check("驅動存取違規：不呼叫 ctranslate2（3.26 第一步就呼叫，整個程式消失）", asked == [], len(asked))
        check("驅動存取違規：回報失敗、算暫時性（值得重試）", r[0] is False and r[2] is True, r)
    with fake_cuda(FakeNv(boom=violation)) as asked:
        retries: list = []
        r = vad_asr.probe_cuda_whisper_safe("large-v3-turbo", "int8_float16", retry_delays_s=(0.0, 0.0), on_retry=retries.append)
        check("驅動一直異常：重試兩次後回報不能用（接著退回 CPU），全程沒碰 ctranslate2", r[0] is False and len(retries) == 2 and asked == [], (r, len(retries), len(asked)))
    try:
        ctypes.WinDLL("tlt_no_such_nvcuda_327.dll")
        missing = None
    except OSError as exc:
        missing = exc  # 沒有 NVIDIA 顯示卡的電腦載入 nvcuda.dll 時真的會丟出的例外
    with fake_cuda(load_error=missing) as asked:
        r = vad_asr._probe_cuda_once("large-v3-turbo", "int8_float16")
        check("沒有 NVIDIA 驅動（找不到 nvcuda.dll）：馬上回報沒有顯示卡，不重試、不碰 ctranslate2", r == (False, "無 CUDA GPU 裝置", False) and asked == [], (r, len(asked)))
    with fake_cuda(FakeNv(init=100)) as asked:
        r = vad_asr._probe_cuda_once("large-v3-turbo", "int8_float16")
        check("驅動說沒有裝置（cuInit 回 100）：不重試", r == (False, "無 CUDA GPU 裝置", False) and asked == [], (r, len(asked)))
    with fake_cuda(FakeNv(init=999)) as asked:
        r = vad_asr._probe_cuda_once("large-v3-turbo", "int8_float16")
        check("驅動回其他錯誤碼：算暫時性", r[0] is False and r[2] is True and asked == [], (r, len(asked)))
    with fake_cuda(FakeNv(free_mb=500.0)) as asked:
        r = vad_asr._probe_cuda_once("large-v3-turbo", "int8_float16")
        check("顯示卡記憶體不夠：照舊回報不夠、不重試", r[0] is False and "顯存不足" in r[1] and r[2] is False, r)
    with fake_cuda(FakeNv()) as asked:
        r = vad_asr._probe_cuda_once("large-v3-turbo", "int8_float16")
        check("驅動正常：可以用，而且 ctranslate2 是在驅動確認正常之後才問", r == (True, "CUDA OK", False) and len(asked) == 1, (r, len(asked)))
    with fake_cuda(FakeNv(), count=0) as asked:
        r = vad_asr._probe_cuda_once("large-v3-turbo", "int8_float16")
        check("驅動正常但 ctranslate2 說沒有裝置（沒有 CUDA 版）：不能用、不重試", r == (False, "無 CUDA GPU 裝置", False), r)
    count_safe = getattr(vad_asr, "cuda_device_count_safe", None)
    check("有不會當掉的「顯示卡數量」函式（自我檢查與測試用）", callable(count_safe))
    if callable(count_safe):
        with fake_cuda(FakeNv(boom=violation)) as asked:
            check("數量：驅動異常回 -1，不碰 ctranslate2", count_safe() == -1 and asked == [], len(asked))
        with fake_cuda(load_error=missing) as asked:
            check("數量：沒有驅動回 0", count_safe() == 0 and asked == [], len(asked))
        with fake_cuda(FakeNv(), count=2) as asked:
            check("數量：驅動正常時回 ctranslate2 的數字", count_safe() == 2)
    callers = [p.name for p in sorted((ROOT / "app").glob("*.py")) if "get_cuda_device_count(" in p.read_text(encoding="utf-8")]
    check("app 裡只有 vad_asr 會問 ctranslate2 顯示卡數量（自我檢查改用不會當掉的函式）", callers == ["vad_asr.py"], callers)
    src = (ROOT / "app" / "vad_asr.py").read_text(encoding="utf-8")
    body = src[src.index("def _probe_cuda_once("):src.index("def probe_cuda_whisper_safe(")]
    check("探測裡先問驅動、後問 ctranslate2", 0 <= body.rfind("_probe_driver(") < body.rfind("get_cuda_device_count("), (body.rfind("_probe_driver("), body.rfind("get_cuda_device_count(")))
    code = ("import sys; sys.path.insert(0, sys.argv[1]); from app import vad_asr as v; v.ensure_nvidia_dll_paths(); "
            "print('RESULT', v.probe_cuda_whisper_safe('large-v3-turbo', 'int8_float16', retry_delays_s=(0.3,))[0])")
    proc = subprocess.run([sys.executable, "-c", code, str(ROOT)], capture_output=True, text=True, encoding="utf-8", errors="replace",
                          timeout=180, creationflags=0x08000000 if os.name == "nt" else 0)
    print(f"  這台現在：{proc.stdout.strip()[-40:] or '（沒有輸出）'}，退出碼 {proc.returncode}")
    check("真的顯示卡：新開一個程序問一次，一定有答案、程序沒有當掉（不管顯示卡現在能不能用）",
          proc.returncode == 0 and "RESULT" in proc.stdout, (proc.returncode, proc.stdout[-200:], proc.stderr[-300:]))


def unit(v):
    return v / np.linalg.norm(v)


class NoEncoder:
    def embed(self, _audio):
        return None


AUDIO3 = np.zeros(SR * 3, dtype=np.float32)


def say(reg, voice, kind="media_host"):
    sid, name, _color, _new = reg.identify_utterance(AUDIO3, "system_loopback", source_kind=kind, emb_hint=voice)
    return sid, name


def section_speakers():
    print("E. #53 同一部影片不會因為視窗來回切換就一直冒出新的「語者 1」（回到原來的影片，原來的講者回來）")
    from app.pipeline import TranslationPipeline as TP
    from app.speaker_id import SpeakerRegistry

    v1, v2, v3 = (unit(RNG.standard_normal(192)) for _ in range(3))
    reg = SpeakerRegistry(NoEncoder())
    switch = getattr(reg, "switch_media", None)
    check("講者資料有「換影片／回到原來影片」的做法（switch_media）", callable(switch))
    if not callable(switch):
        return
    (a1, n1), (a2, n2) = say(reg, v1), say(reg, v2)
    check("影片 A：語者 1、旁白", (n1, n2) == ("語者 1", "旁白"), (n1, n2))
    r = switch("A", "B")
    check("換到影片 B：A 的兩位退場", r == (2, 0) and reg.list_profiles() == [], (r, len(reg.list_profiles())))
    b1, nb = say(reg, v3)
    check("影片 B 的人從語者 1 開始、是新的講者（3.20.1 的規則照舊）", nb == "語者 1" and b1 not in (a1, a2), (b1, nb))
    r = switch("B", "A")
    names = [p["display_name"] for p in reg.list_profiles()]
    check("回到影片 A：A 的兩位回來（3.26：清單是空的，同一個人變成新的語者 1）", r == (1, 2) and names == ["語者 1", "旁白"], (r, names))
    check("回來之後同一個聲音還是原來那位（同一個代號）", say(reg, unit(v1 + 0.05 * v3))[0] == a1 and say(reg, v2)[0] == a2)
    r = switch("A", "B")
    check("再換到 B：B 的那位也回來", r == (2, 1) and say(reg, v3)[0] == b1, r)
    reg = SpeakerRegistry(NoEncoder())
    ids, key = set(), "A"
    for _ in range(20):
        ids.add(say(reg, unit(v1 + 0.03 * unit(RNG.standard_normal(192))))[0])
        key = "B" if key == "A" else "A"
        reg.switch_media("A" if key == "B" else "B", key)
    check("同一個人、兩個視窗來回切 20 次：最多 2 個代號（3.26：20 個都叫語者 1）", len(ids) <= 2, len(ids))
    reg = SpeakerRegistry(NoEncoder())
    first = say(reg, v1)[0]
    for i in range(12):
        reg.switch_media(f"K{i}", f"K{i + 1}")
        say(reg, unit(RNG.standard_normal(192)))
    r = reg.switch_media("K12", "K0")
    check("只記最近幾部：很久以前那部不會回來（也不會出錯）", r[1] == 0 and first not in [p["speaker_id"] for p in reg.list_profiles()], r)
    check("剛剛那部回得來", reg.switch_media("K0", "K12")[1] == 1)
    reg = SpeakerRegistry(NoEncoder())
    (a1, _), (a2, _) = say(reg, v1), say(reg, v2)
    reg.switch_media("A", "B")
    reg._profiles.pop(a2)  # 這位後來不在了（被合併掉）
    r = reg.switch_media("B", "A")
    check("回來時已經不在的講者略過", r[1] == 1 and [p["speaker_id"] for p in reg.list_profiles()] == [a1], r)
    reg = SpeakerRegistry(NoEncoder())
    say(reg, v1)
    check("沒有給視窗的舊用法（retire_remote）照舊：全部退場", reg.retire_remote() == 1 and reg.list_profiles() == [])

    # 字幕流程：這台實際看到的樣子（瀏覽器影片安靜的瞬間，模擬器有一點聲音 → 換過去又換回來）；標題是編的
    reg = SpeakerRegistry(NoEncoder())
    video, game = ("media_host", "chrome.exe|某部影片的標題 - YouTube"), ("general_app", "hd-player.exe|BlueStacks 模擬器視窗")
    seq: list = []
    fake = SimpleNamespace(_uia_monitor=SimpleNamespace(media_context=lambda a, b: seq[-1]), _speaker_registry=reg, _media_ctx=None, _name_cards=None)
    ev = SimpleNamespace(t_start=0.0, t_end=1.0)
    buf = io.StringIO()
    handler, lg = logging.StreamHandler(buf), logging.getLogger("tlt.pipeline")
    old_level = lg.level
    lg.addHandler(handler)
    lg.setLevel(logging.INFO)
    seen = {video: set(), game: set()}
    try:
        for ctx, voice in [(video, v1), (game, v3), (video, v1), (video, v2), (game, v3), (video, v1), (game, v3), (video, v2)]:
            seq.append(ctx)
            TP._check_media_change(fake, ev)
            seen[ctx].add(say(reg, unit(voice + 0.03 * unit(RNG.standard_normal(192))), ctx[0])[0])
    finally:
        lg.removeHandler(handler)
        lg.setLevel(old_level)
    check("影片 ↔ 別的程式來回 6 次：影片裡的兩個人一直是同樣兩個代號（3.26：每次回來都是新的）", len(seen[video]) == 2, len(seen[video]))
    check("別的程式那邊的人也一直是同一位", len(seen[game]) == 1, len(seen[game]))
    logged = buf.getvalue()
    check("紀錄寫了換了幾次、是不是同一個程式，但沒有標題、也沒有程式名", logged.count("Media source changed") == 6 and "other program" in logged
          and not any(w in logged for w in ("某部影片", "BlueStacks", "YouTube", "chrome", "hd-player")), logged[:300])
    import hashlib
    import re

    tags = re.findall(r"(media_host|general_app)#([0-9a-f]{6})", logged)
    by_kind = {k: {t for kk, t in tags if kk == k} for k in ("media_host", "general_app")}
    check("紀錄裡每個來源有一個短代號：同一個來源每次都一樣、不同來源不一樣（看得出是在兩個來源之間來回切）",
          len(tags) == 12 and len(by_kind["media_host"]) == 1 and len(by_kind["general_app"]) == 1 and by_kind["media_host"] != by_kind["general_app"], tags[:4])
    plain = {hashlib.sha1(video[1].encode()).hexdigest()[:6], hashlib.md5(video[1].encode()).hexdigest()[:6],
             hashlib.blake2s(video[1].encode(), digest_size=3).hexdigest(), hashlib.sha256(video[1].encode()).hexdigest()[:6]}
    check("短代號加了每次啟動都不同的隨機值（不能拿標題去對）", not (by_kind["media_host"] & plain), by_kind["media_host"])


def section_window_pick():
    print("F. #53 同一個程式的另一個視窗跑到最上層，不算換了出聲的視窗（會議視窗除外）")
    from app import uia_speakers as us

    pot, chrome, teams = "potplayermini64.exe", "chrome.exe", "ms-teams.exe"
    state = {"wins": [], "fg": 0}
    orig_enum, orig_fg = us._enumerate_desktop_windows, getattr(us, "_foreground_hwnd", None)
    us._enumerate_desktop_windows = lambda _self_pid, include_minimized=False, snapshot=None: list(state["wins"])
    us._foreground_hwnd = lambda: state["fg"]

    def pick(mon, wins, fg, peaks):
        state["wins"], state["fg"] = wins, fg
        got = mon._select_target_window(peaks)
        return got[0] if got else 0

    try:
        film, panel = (1, 500, 500, pot, "某部電影.mkv - PotPlayer", "w"), (2, 500, 500, pot, "PotPlayer", "w")
        mon = us.ChatAppSpeakerMonitor(enabled=True, ocr_enabled=False)
        check("播放器：一開始選最上層的影片視窗", pick(mon, [film, panel], 1, {500: 0.2}) == 1)
        check("同一個播放器的另一個視窗跑到最上層：還是原來那個（3.26：換過去，講者全部重來）", pick(mon, [panel, film], 2, {500: 0.2}) == 1)
        check("原來那個視窗關了：換到還在的那個", pick(mon, [panel], 2, {500: 0.2}) == 2)
        docs, yt1, yt2 = (11, 700, 700, chrome, "季報 - Google 文件 - Google Chrome", "w"), \
            (12, 700, 700, chrome, "某場演講 - YouTube - Google Chrome", "w"), (13, 700, 700, chrome, "另一部 - YouTube - Google Chrome", "w")
        mon = us.ChatAppSpeakerMonitor(enabled=True, ocr_enabled=False)
        check("瀏覽器只有文件視窗：選它", pick(mon, [docs], 11, {700: 0.2}) == 11)
        check("同一個瀏覽器開了影片視窗：換到影片視窗（影片頁比一般頁像是出聲的那個）", pick(mon, [docs, yt1], 11, {700: 0.2}) == 12)
        check("文件視窗又回到最上層：還是影片視窗", pick(mon, [docs, yt1], 11, {700: 0.2}) == 12)
        check("又開了第二個影片視窗在最上層：還是原來那個影片視窗（分不出是哪個在出聲，就不換）", pick(mon, [yt2, docs, yt1], 13, {700: 0.2}) == 12)
        game = (31, 800, 800, "hd-player.exe", "BlueStacks 模擬器視窗", "w")
        check("瀏覽器沒聲音、別的程式有聲音：換到那個程式", pick(mon, [yt2, game, docs, yt1], 13, {800: 0.2}) == 31)
        check("瀏覽器又有聲音：回到之前那個影片視窗，不是現在最上層的那個", pick(mon, [yt2, game, docs, yt1], 13, {700: 0.2}) == 12)
        main_win, meet = (21, 900, 900, teams, "聊天 | Microsoft Teams", "w"), (22, 900, 900, teams, "週會 | Microsoft Teams", "w")
        # v3.72（#87）：Teams 的聲音其實在 ms-teams.exe → msedgewebview2 → msedgewebview2 這個孫行程（以前假音量直接放在 900 上）
        from app.audio_sessions import peaks_from_sessions

        tree = [(900, 4, teams), (901, 900, "msedgewebview2.exe"), (902, 901, "msedgewebview2.exe")]
        tpk = peaks_from_sessions([(902, 0.2, 1)], tree, us.CHAT_PROCESS_APPS)
        mon = us.ChatAppSpeakerMonitor(enabled=True, ocr_enabled=False)
        check("會議軟體：先選到主視窗（聲音在 WebView2 孫行程）", pick(mon, [main_win], 21, tpk) == 21)
        check("會議視窗開在最上層：跟著換過去（會議不套用「不換」，名單與字幕要看最上層那個）", pick(mon, [meet, main_win], 22, tpk) == 22)
    finally:
        us._enumerate_desktop_windows = orig_enum
        if orig_fg is None:
            del us._foreground_hwnd
        else:
            us._foreground_hwnd = orig_fg


def main():
    section_gate()
    section_segmenter()
    section_real()
    section_cuda_probe()
    section_speakers()
    section_window_pick()
    print("ALL_V327_PASSED" if OK else "V327_FAILED")
    return 0 if OK else 1


if __name__ == "__main__":
    sys.exit(main())
