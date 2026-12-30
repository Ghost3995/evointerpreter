"""氣音／小聲講話的辨識評測。

App 不會把收到的聲音再播出來，所以下面所有加強都只改「送進人聲偵測與 Whisper 的那份音訊」，使用者聽到的完全不變。

素材（只放 tests/_artifacts/whisper_voice/，不進版控）：
  - Expresso（Meta，CC BY-NC 4.0）read 設定：4 位配音員真人錄的氣音（style=whisper）與一般講話（style=default），附逐字稿。
    用 Hugging Face datasets-server 一句一句抓，不用下載整包。
  - AMI 會議沒人講話的片段（鍵盤、紙張、呼吸、遠處笑聲）：看加強後會不會多冒出沒人說的句子。
流程跟 App 一樣：512 取樣音框 → UtteranceSegmenter（Silero 人聲偵測、切句）→ WhisperASR.transcribe()（含幻覺過濾）。

用法：
  .venv\\Scripts\\python.exe tools\\whisper_voice_bench.py --fetch 30     每位配音員抓 30 句氣音＋30 句一般
  .venv\\Scripts\\python.exe tools\\whisper_voice_bench.py --probe        只看人聲偵測分數（不用顯示卡）
  .venv\\Scripts\\python.exe tools\\whisper_voice_bench.py                現況 vs App 的「加強氣音辨識」，結果寫 results_en.json
  .venv\\Scripts\\python.exe tools\\whisper_voice_bench.py --lang zh      中文：AISHELL6-Whisper 測試集（CC BY-NC-SA，需使用者自己登入
                                                                   Hugging Face 同意條款；只放 tests/_artifacts/whisper_zh/）
  .venv\\Scripts\\python.exe tools\\whisper_voice_bench.py --prototypes   v3.24.1 評估過、沒採用的做法（放大音量、降門檻…）也一起跑

v3.26：App 已內建（設定 breath_assist，預設關；vad_asr.BreathGate / breath_rescued）。這支工具量的就是 App 裡那份實作。
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import urllib.parse
import urllib.request
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app import config as cfg_mod  # noqa: E402
from app import vad_asr  # noqa: E402
from app.speaker_id import VoiceprintEncoder  # noqa: E402
from tools.spk_bench import DATA, SR, _StreamClock, load_rttm, load_wav  # noqa: E402

OUT = ROOT / "tests" / "_artifacts" / "whisper_voice"
ZH = ROOT / "tests" / "_artifacts" / "whisper_zh"
LANG = "en"
API = "https://datasets-server.huggingface.co/filter"
SPEAKERS = ("ex01", "ex02", "ex03", "ex04")
N = vad_asr.FRAME_SAMPLES
GAP_S = 1.5


# ---------------------------------------------------------------- 素材
def fetch(per_speaker: int) -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    meta = []
    for style in ("whisper", "default"):
        (OUT / style).mkdir(exist_ok=True)
        for spk in SPEAKERS:
            q = urllib.parse.urlencode({
                "dataset": "ylacombe/expresso", "config": "read", "split": "train",
                "where": f"\"style\"='{style}' AND \"speaker_id\"='{spk}'", "offset": 0, "length": per_speaker,
            })
            req = urllib.request.Request(f"{API}?{q}", headers={"User-Agent": "dataset-fetch"})
            rows = json.load(urllib.request.urlopen(req, timeout=60)).get("rows", [])
            for r in rows:
                row = r["row"]
                dst = OUT / style / f"{row['id']}.wav"
                if not dst.exists():
                    areq = urllib.request.Request(row["audio"][0]["src"], headers={"User-Agent": "dataset-fetch"})
                    dst.write_bytes(urllib.request.urlopen(areq, timeout=60).read())
                meta.append({"id": row["id"], "style": style, "speaker": spk, "text": row["text"]})
            print(f"  {style} {spk}: {len(rows)}", flush=True)
    (OUT / "meta.jsonl").write_text("".join(json.dumps(m, ensure_ascii=False) + "\n" for m in meta), encoding="utf-8")
    size = sum(f.stat().st_size for f in OUT.rglob("*.wav")) / 1e6
    print(f"共 {len(meta)} 句，{size:.0f} MB → {OUT}")
    return 0


def load_clips(style: str, limit: int) -> list:
    from faster_whisper.audio import decode_audio

    rows = [json.loads(x) for x in (OUT / "meta.jsonl").read_text(encoding="utf-8").splitlines() if x.strip()]
    out = []
    per: dict = {}
    for r in rows:
        if r["style"] != style or per.get(r["speaker"], 0) >= limit:
            continue
        per[r["speaker"]] = per.get(r["speaker"], 0) + 1
        a = decode_audio(str(OUT / style / f"{r['id']}.wav"), sampling_rate=SR).astype(np.float32)
        out.append((r["id"], r["text"], a))
    return out


def load_clips_zh(style: str, limit: int) -> list:
    """AISHELL6-Whisper：style = whisper／normal；只用兩種講法都有的講者，每人 limit 句（照檔名排序，固定）。"""
    from faster_whisper.audio import decode_audio

    text = dict(x.split(" ", 1) for x in (ZH / "meta" / "text_sentence").read_text(encoding="utf-8").splitlines() if " " in x)
    files: dict = {}
    for f in sorted((ZH / "audio").glob("*.wav")):
        parts = f.name.split("__")  # test__audio__hfm__whisper__S0189__S0189_M-0189-2_057112-057588.wav
        if len(parts) == 6:
            files.setdefault(parts[3], {}).setdefault(parts[4], []).append(f)
    both = sorted(set(files.get("whisper", {})) & set(files.get("normal", {})))
    out = []
    for spk in both:
        for f in files[style][spk][:limit]:
            ref = text.get(f.name.split("__")[5][:-4])
            if ref:
                out.append((f.stem, ref, decode_audio(str(f), sampling_rate=SR).astype(np.float32)))
    return out


def ringtones(seconds: float, level: float = 0.05) -> np.ndarray:
    """Windows 內建的鈴聲、鬧鐘音樂接起來，中間是純 0（系統播放沒聲音時就是純 0）：加強後會不會把音樂當成講話。"""
    from faster_whisper.audio import decode_audio

    media = Path(r"C:\Windows\Media")
    parts, total = [], 0.0
    for f in sorted(list(media.glob("Ring*.wav")) + list(media.glob("Alarm*.wav"))):
        a = decode_audio(str(f), sampling_rate=SR).astype(np.float32)
        a = a * (level / max(rms(a), 1e-6))
        parts += [np.zeros(int(GAP_S * SR), dtype=np.float32), np.clip(a, -1.0, 1.0)]
        total += GAP_S + len(a) / SR
        if total >= seconds:
            break
    return np.concatenate(parts)[: int(seconds * SR)] if parts else np.zeros(int(seconds * SR), dtype=np.float32)


def meeting_noise(seconds: float) -> np.ndarray:
    """AMI 會議裡沒人講話的片段接起來（真實的會議室底噪與雜音）。"""
    parts, total = [], 0.0
    for m in ("ES2004a", "IS1009a", "EN2002a", "ES2004c"):
        audio = load_wav(DATA / f"{m}.Mix-Headset.wav")
        end = 0.0  # 到目前為止所有人講話的最晚結束時間（有人的話還沒講完就不算空檔）
        for s0, s1, _ in sorted(load_rttm(DATA / f"{m}.rttm")):
            if end and s0 - end >= 2.0:
                seg = audio[int((end + 0.5) * SR): int((s0 - 0.5) * SR)]
                parts.append(seg)
                total += len(seg) / SR
                if total >= seconds:
                    return np.concatenate(parts)[: int(seconds * SR)]
            end = max(end, s1)
    return np.concatenate(parts)


def rms(x: np.ndarray) -> float:
    return float(np.sqrt(np.mean(np.square(x, dtype=np.float64)) + 1e-12))


def db(x: float) -> float:
    return 20.0 * np.log10(max(x, 1e-9))


def build_stream(clips: list, gain: float, noise: np.ndarray) -> tuple:
    """每句前面留 GAP_S 秒；會議底噪全程墊在下面（不跟著講話音量變小：離麥克風遠的人講氣音就是這樣）。"""
    parts, spans, pos = [], [], 0
    for cid, text, a in clips:
        gap = np.zeros(int(GAP_S * SR), dtype=np.float32)
        parts += [gap, a * gain]
        pos += len(gap)
        spans.append((cid, text, pos / SR, (pos + len(a)) / SR))
        pos += len(a)
    parts.append(np.zeros(int(GAP_S * SR), dtype=np.float32))
    stream = np.concatenate(parts)
    reps = int(np.ceil(len(stream) / len(noise)))
    return stream + np.tile(noise, reps)[: len(stream)], spans


# ---------------------------------------------------------------- 只給模型聽的加強（原型）
class StreamAgc:
    """自動增益：跟著最近講話的音量把小聲的拉到標準音量；沒人講話時不把底噪拉大。逐音框、只看過去（可即時）。"""

    TARGET = 0.08      # 講話音框的目標音量（約 -22 dBFS）
    MAX_GAIN = 20.0    # 最多 +26 dB
    NOISE_CEIL = 0.004  # 放大後的底噪不超過約 -48 dBFS
    RELEASE = 0.995    # 每音框（32 ms）：約 15 秒適應 20 dB 的音量落差

    def __init__(self) -> None:
        self.level = self.TARGET
        self.noise = 1e-3
        self.gain = 1.0

    def process(self, frame: np.ndarray) -> np.ndarray:
        r = rms(frame)
        self.noise = min(self.noise * 1.003, max(r, 1e-5))  # 底噪：往下立刻跟、往上慢慢升
        if r > self.noise * 2.5:  # 明顯高過底噪才算「有聲音」，用來估講話音量
            self.level = max(r, self.level * self.RELEASE)
        g = min(self.MAX_GAIN, max(1.0, self.TARGET / max(self.level, 1e-5)))
        g = max(1.0, min(g, self.NOISE_CEIL / self.noise))
        ramp = np.linspace(self.gain, g, len(frame), dtype=np.float32)  # 音框內線性過渡，沒有接縫
        self.gain = g
        return np.clip(frame * ramp, -1.0, 1.0)


class BreathVad:
    """氣音補判：Silero 對沒有聲帶振動的氣音幾乎不給分（實測只有 5% 音框過門檻，放大音量也一樣）。
    音量明顯高過底噪、而且連續一段時間都這樣 → 先當成有人講話，切出來後由 Whisper 的把握度決定留不留（見 accept_breath）。"""

    def __init__(self, inner, thr: float, snr_db: float, need: int = 5, window: int = 8) -> None:
        self._inner, self._thr, self._snr = inner, thr, snr_db
        self._need, self._hist = need, [False] * window
        self._noise = 1e-3
        self.silero_flags: list = []

    def reset_states(self) -> None:
        self._inner.reset_states()

    def prob(self, frame: np.ndarray) -> float:
        p = self._inner.prob(frame)
        self.silero_flags.append(p >= self._thr)
        r = rms(frame)
        self._noise = min(self._noise * 1.003, max(r, 1e-5))
        self._hist = self._hist[1:] + [db(r) - db(self._noise) >= self._snr]
        if p < self._thr and sum(self._hist) >= self._need:
            return self._thr + 0.01
        return p


def normalize_utterance(a: np.ndarray, target: float = 0.08, max_gain: float = 20.0) -> np.ndarray:
    """整句調到標準音量再給 Whisper（用較大聲那一半音框估音量，不被句子裡的停頓拉低）。"""
    fr = a[: len(a) // N * N].reshape(-1, N)
    if len(fr) == 0:
        return a
    e = np.sqrt(np.mean(np.square(fr, dtype=np.float64), axis=1))
    loud = float(np.mean(np.sort(e)[len(e) // 2:]))
    g = min(max_gain, max(1.0, target / max(loud, 1e-5)))
    g = min(g, 0.95 / max(float(np.max(np.abs(a))), 1e-5))
    return (a * max(1.0, g)).astype(np.float32)


CONDITIONS = [
    ("現況", {}),
    ("加強氣音辨識（App 設定開）", {"app": True}),
]
PROTOTYPES = [
    ("整句調到標準音量再辨識", {"norm": True}),
    ("偵測前自動增益", {"agc": True}),
    ("人聲門檻 0.45→0.30", {"thr": 0.30}),
    ("自動增益＋門檻 0.30", {"agc": True, "thr": 0.30}),
    ("氣音補判（音量高過底噪 8 dB）", {"breath": 8.0}),
    ("氣音補判（高過底噪 12 dB）", {"breath": 12.0}),
    ("氣音補判 12 dB、要連續 0.26 秒", {"breath": 12.0, "need": 8, "window": 10}),
]
BREATH_SILERO_S = 0.4  # Silero 自己聽到的人聲不到這麼多秒 = 靠補判切出來的句子
BREATH_MIN_LOGPROB = -0.75  # 靠補判切出來的句子：Whisper 平均把握度低於這個就不要（一般句子的門檻寬很多）


def segment(stream: np.ndarray, cfg, opt: dict) -> tuple:
    clock = _StreamClock()
    real = vad_asr.time
    vad_asr.time = clock
    out, rescued = [], 0
    try:
        old_assist = getattr(cfg, "breath_assist", False)
        cfg.breath_assist = bool(opt.get("app"))
        seg = vad_asr.UtteranceSegmenter(cfg, VoiceprintEncoder())
        seg.set_source_kind("meeting")
        seg.ensure_vad_loaded()
        if seg._vad is None:
            seg._vad = vad_asr.StreamingSileroVAD()
        if opt.get("breath"):
            seg._vad = BreathVad(seg._vad, cfg.vad_threshold, float(opt["breath"]), opt.get("need", 5), opt.get("window", 8))
        agc = StreamAgc() if opt.get("agc") else None
        for i in range(0, len(stream) - N + 1, N):
            frame = stream[i: i + N]
            if agc is not None:
                frame = agc.process(frame)
            clock.now = (i + N) / SR
            for ev in seg.push_frame(frame):
                if ev.is_final:
                    out.append([ev.t_end - len(ev.audio) / SR, ev.t_end, ev.audio, ev.voiced_s, 99.0, ev.breath_s, ev.silero_s])
                    rescued += vad_asr.breath_rescued(True, ev.breath_s, ev.silero_s)
        flags = getattr(seg._vad, "silero_flags", None)
        if flags is not None:  # 每一句裡 Silero 自己判為人聲的秒數：很少 = 這句是靠補判切出來的
            for f in out:
                a, b = int(f[0] * SR) // N, max(int(f[0] * SR) // N + 1, int(f[1] * SR) // N)
                f[4] = sum(flags[a:b]) * N / SR
                rescued += f[4] < BREATH_SILERO_S
    finally:
        vad_asr.time = real
        cfg.breath_assist = old_assist
    return out, rescued


_NUM = {"0": "zero", "1": "one", "2": "two", "3": "three", "4": "four", "5": "five", "6": "six", "7": "seven", "8": "eight",
        "9": "nine", "10": "ten"}


def words(text: str) -> list:
    if LANG == "zh":  # 中文算字：繁簡統一、標點空白不算
        from app.zh_script import to_simplified

        return re.findall(r"[\u4e00-\u9fff]|[a-z0-9]+", to_simplified(text).lower())
    t = re.sub(r"[^a-z0-9' ]+", " ", text.lower().replace("-", " ").replace("’", "'"))
    return [_NUM.get(w, w).strip("'") for w in t.split() if w.strip("'")]


def edits(ref: list, hyp: list) -> int:
    prev = list(range(len(hyp) + 1))
    for i, r in enumerate(ref, 1):
        cur = [i]
        for j, h in enumerate(hyp, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (r != h)))
        prev = cur
    return prev[-1]


def recognize(asr, cfg, finals: list, opt: dict, log: list) -> list:
    texts = []
    for _t0, _t1, a, voiced, silero_s, breath_s, app_silero_s in finals:
        audio = normalize_utterance(a) if opt.get("norm") else a
        if opt.get("app"):  # App 的實作：跟 pipeline 一樣把 breath_s／silero_s 交給 transcribe
            t = asr.transcribe(audio, True, voiced_s=voiced, breath_s=breath_s, silero_s=app_silero_s)[0]
            if vad_asr.breath_rescued(True, breath_s, app_silero_s):
                log.append((0.0, t[:60], bool(t.strip())))
            texts.append(t)
            continue
        if silero_s >= BREATH_SILERO_S:
            texts.append(asr.transcribe(audio, True, voiced_s=voiced)[0])
            continue
        merged, avg_lp, _info = asr._run_whisper(asr._ensure_model(), audio, cfg, True, None)
        # 幻覺過濾用 Silero 聽到的秒數：沒有真的人聲卻只吐出「Thank you」這類客套話 → 丟掉（補判的音框不算人聲）
        ok = bool(merged) and avg_lp >= BREATH_MIN_LOGPROB and not vad_asr._is_hallucination(merged, len(a) / SR, avg_lp, silero_s)
        log.append((round(avg_lp, 2), merged[:60], ok))
        texts.append(merged if ok else "")
    return texts


def oracle(asr, clips: list, gain: float, noise: np.ndarray, norm: bool) -> dict:
    """假設切句完全正確（整句直接給 Whisper）：看辨識模型本身聽氣音的能力，以及放大音量有沒有幫助。"""
    err = total = lost = 0
    pad = int(0.3 * SR)
    for k, (_cid, ref, a) in enumerate(clips):
        x = np.concatenate([np.zeros(pad, dtype=np.float32), a * gain, np.zeros(pad, dtype=np.float32)])
        off = (k * 7919) % max(1, len(noise) - len(x))
        x = x + noise[off: off + len(x)]
        text = asr.transcribe(normalize_utterance(x) if norm else x, True, voiced_s=len(a) / SR)[0]
        r, h = words(ref), words(text)
        err += edits(r, h)
        total += len(r)
        lost += not h
    return {"wer": round(100.0 * err / max(1, total), 1), "lost": lost, "n": len(clips)}


def score(spans: list, finals: list, texts: list) -> dict:
    hyp = {s[0]: [] for s in spans}
    covered = {s[0]: 0.0 for s in spans}
    stray = 0
    for (t0, t1, *_rest), text in zip(finals, texts):
        best, best_ov = None, 0.0
        for cid, _ref, c0, c1 in spans:
            ov = min(t1, c1) - max(t0, c0)
            if ov > best_ov:
                best, best_ov = cid, ov
        if best is None:
            stray += bool(text.strip())
            continue
        covered[best] += best_ov
        if text.strip():
            hyp[best].append(text)
    err = total = lost = 0
    cov = []
    for cid, ref, c0, c1 in spans:
        r, h = words(ref), words(" ".join(hyp[cid]))
        err += edits(r, h)
        total += len(r)
        lost += not h
        cov.append(min(1.0, covered[cid] / (c1 - c0)))
    # v3.27：「整段錯字率」＝全部參考句照順序接起來，跟全部辨識結果照時間接起來比。上面的逐句算法把一段辨識結果整段記給重疊最多的那一句，
    # 兩句被併成一段時（中間停頓短、環境吵）一句多字、一句少字，兩邊都算錯；整段算法不受切句方式影響，比較切句做法時看這個。
    ref_all = [w for _cid, ref, _c0, _c1 in spans for w in words(ref)]
    hyp_all = [w for _t0, text in sorted(((f[0], t) for f, t in zip(finals, texts)), key=lambda x: x[0]) for w in words(text)]
    return {"wer": round(100.0 * err / max(1, total), 1), "lost": lost, "n": len(spans), "coverage": round(100.0 * float(np.mean(cov)), 1),
            "stray": stray, "wer_stream": round(100.0 * edits(ref_all, hyp_all) / max(1, len(ref_all)), 1)}


def probe(sets: dict, noise: np.ndarray) -> None:
    """Silero 對每個音框的分數：氣音／一般講話裡「有聲音的音框」有多少比例過門檻。"""
    print("人聲偵測分數（只算句子裡有聲音的音框）：")
    for name, (clips, gain) in sets.items():
        for label, use_agc in (("原樣", False), ("自動增益後", True)):
            stream, spans = build_stream(clips, gain, noise)
            vad = vad_asr.StreamingSileroVAD()
            agc = StreamAgc() if use_agc else None
            probs = []
            for i in range(0, len(stream) - N + 1, N):
                f = stream[i: i + N]
                probs.append(vad.prob(agc.process(f) if agc is not None else f))
            probs = np.array(probs)
            keep = []
            for _cid, _t, c0, c1 in spans:
                a, b = int(c0 * SR) // N, int(c1 * SR) // N
                e = np.array([rms(stream[k * N: (k + 1) * N]) for k in range(a, b)])
                keep += [a + k for k in np.nonzero(e > np.max(e) * 0.1)[0]]
            p = probs[keep]
            gaps = np.ones(len(probs), dtype=bool)
            for _cid, _t, c0, c1 in spans:
                gaps[max(0, int(c0 * SR) // N - 3): int(c1 * SR) // N + 12] = False
            g = probs[gaps]
            print(f"  {name:<14}{label:<7} ≥0.45: {100 * np.mean(p >= 0.45):5.1f}%  ≥0.30: {100 * np.mean(p >= 0.30):5.1f}%"
                  f"  ≥0.12: {100 * np.mean(p >= 0.12):5.1f}%  中位數 {np.median(p):.2f}"
                  f" ｜句間底噪 ≥0.45: {100 * np.mean(g >= 0.45):4.1f}%  ≥0.12: {100 * np.mean(g >= 0.12):4.1f}%", flush=True)


class _SkipIdle(Exception):
    pass


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--fetch", type=int, default=0)
    ap.add_argument("--probe", action="store_true")
    ap.add_argument("--limit", type=int, default=30, help="每位配音員每種講法用幾句")
    ap.add_argument("--only", default="", help="只跑名稱含這段字的條件")
    ap.add_argument("--model", default="large-v3-turbo")
    ap.add_argument("--lang", default="en", choices=("en", "zh"))
    ap.add_argument("--prototypes", action="store_true", help="沒採用的做法也跑")
    ap.add_argument("--skip-oracle", action="store_true", help="不跑「切句完全正確時」那一段（省時間）")
    ap.add_argument("--level", type=float, default=None,
                    help="把整組素材一起調到『一般講話平均這個 dBFS』（氣音跟一般講話的音量差不變；錄音音量很小的素材用）")
    ap.add_argument("--noise-db", type=float, default=None, help="底噪調到這個 dBFS（預設用會議錄音原本的音量）")
    ap.add_argument("--tag", default="", help="結果檔名加這段字（results_{語言}_{tag}.json）")
    ap.add_argument("--device", default="auto", choices=("auto", "cpu", "igpu"),
                    help="cpu = 顯示卡不能用時改用 CPU int8 跑同一個模型（很慢、低優先權；數字只拿來比較新舊做法，不等於使用者平常的顯示卡結果）")
    ap.add_argument("--sets", default="", help="只跑名稱含這段字的素材組（例如「氣音（原音量）」）")
    ap.add_argument("--no-hold", action="store_true", help="關掉 3.27 的「開著之後用低門檻」＝3.26 的閘門（比較用）")
    ap.add_argument("--skip-idle", action="store_true", help="不跑「沒人講話」「鈴聲」各 4 分鐘")
    args = ap.parse_args()
    if args.fetch:
        return fetch(args.fetch)
    global LANG
    LANG = args.lang
    if LANG == "zh":
        if not (ZH / "audio").exists():
            print("還沒有中文素材（tests/_artifacts/whisper_zh）")
            return 1
        whisper, normal = load_clips_zh("whisper", args.limit), load_clips_zh("normal", args.limit)
    elif not (OUT / "meta.jsonl").exists():
        print("還沒有素材：先跑 --fetch 30")
        return 1
    else:
        whisper, normal = load_clips("whisper", args.limit), load_clips("default", args.limit)
    noise = meeting_noise(60.0)
    if args.level is not None:
        g = 10.0 ** ((args.level - float(np.mean([db(rms(a)) for _i, _t, a in normal]))) / 20.0)
        whisper = [(i, t, np.clip(a * g, -1.0, 1.0).astype(np.float32)) for i, t, a in whisper]
        normal = [(i, t, np.clip(a * g, -1.0, 1.0).astype(np.float32)) for i, t, a in normal]
        print(f"整組素材放大 {20.0 * np.log10(g):+.1f} dB", flush=True)
    noise_gain = 1.0 if args.noise_db is None else 10.0 ** ((args.noise_db - db(rms(noise))) / 20.0)
    noise = (noise * noise_gain).astype(np.float32)
    wl, nl = np.mean([db(rms(a)) for _i, _t, a in whisper]), np.mean([db(rms(a)) for _i, _t, a in normal])
    print(f"素材：氣音 {len(whisper)} 句（平均 {wl:.1f} dBFS）、一般 {len(normal)} 句（平均 {nl:.1f} dBFS）；"
          f"會議底噪 {db(rms(noise)):.1f} dBFS", flush=True)
    sets = {
        "氣音（原音量）": (whisper, 1.0),
        "氣音（小 20 dB）": (whisper, 0.1),
        "一般（原音量）": (normal, 1.0),
        "一般（小 20 dB）": (normal, 0.1),
    }
    if args.sets:
        sets = {k: v for k, v in sets.items() if args.sets in k}
    if args.no_hold:
        vad_asr.BREATH_HOLD_NEED = vad_asr.BREATH_WINDOW + 1  # 永遠達不到 → 一低下去就關（3.26）
        print("閘門：3.26（沒有低門檻）", flush=True)
    if args.probe:
        probe(sets, noise)
        return 0
    cfg = cfg_mod.AppConfig()
    cfg.whisper_model, cfg.whisper_compute_type, cfg.whisper_device = args.model, "float16", "auto"  # 使用者電腦上的設定
    if args.device == "igpu":  # v3.29：內顯加速包（要先裝好；App 的設定選「內顯」時走的同一條路）
        cfg.whisper_compute_type, cfg.whisper_device = "int8", "igpu"
    if args.device == "cpu":
        cfg.whisper_compute_type, cfg.whisper_device = "int8", "cpu"
        import ctypes

        ctypes.windll.kernel32.SetPriorityClass(ctypes.windll.kernel32.GetCurrentProcess(), 0x00004000)  # 低於一般：不要拖慢使用者正在用的程式
    cfg.source_language = LANG
    cfg.glossary = {}
    asr = vad_asr.WhisperASR(cfg, lambda *_: None)
    asr._ensure_model()
    if args.device == "cpu":
        print(f"用 CPU 跑（{asr.backend_label}）：數字只拿來比較新舊做法", flush=True)
    elif args.device == "igpu":
        if not asr.backend_label.startswith("內顯"):
            print(f"內顯現在不能用（{asr.backend_label}），不量。", flush=True)
            return 2
        print(f"用內顯跑（{asr.backend_label}）", flush=True)
    elif "CUDA" not in asr.backend_label:
        # v3.27：顯示卡不能用時 App 會退回 CPU 的 base，量出來的數字跟使用者平常用的模型無關，不要當成結果
        print(f"顯示卡現在不能用（{asr.backend_label}），不量。等顯示卡能用再跑。", flush=True)
        return 2
    print("model:", cfg.whisper_model, cfg.whisper_compute_type, flush=True)
    quiet = (meeting_noise(240.0) * noise_gain).astype(np.float32)  # 沒人講話的 4 分鐘：加強後多冒出幾句？
    rings = ringtones(240.0)  # 鈴聲／鬧鐘音樂 4 分鐘（中間純 0）
    results = {}
    print("【切句完全正確時，辨識模型本身的錯字率】（原樣 → 整句調到標準音量）", flush=True)
    results["oracle"] = {}
    for sname, (clips, gain) in ({} if args.skip_oracle else sets).items():
        o0, o1 = oracle(asr, clips, gain, noise, False), oracle(asr, clips, gain, noise, True)
        results["oracle"][sname] = {"raw": o0, "norm": o1}
        print(f"  {sname:<14} 錯字率 {o0['wer']:5.1f}% → {o1['wer']:5.1f}%   整句沒出來 {o0['lost']}/{o0['n']} → {o1['lost']}/{o1['n']}", flush=True)
    for cname, opt in CONDITIONS + (PROTOTYPES if args.prototypes else []):
        if args.only and args.only not in cname:
            continue
        c = cfg
        old_thr = c.vad_threshold
        c.vad_threshold = opt.get("thr", old_thr)
        row = {}
        try:
            for sname, (clips, gain) in sets.items():
                stream, spans = build_stream(clips, gain, noise)
                finals, rescued = segment(stream, c, opt)
                log: list = []
                texts = recognize(asr, c, finals, opt, log)
                row[sname] = score(spans, finals, texts)
                row[sname]["rescued"] = rescued
                row[sname]["rescued_kept"] = sum(1 for x in log if x[2])
            if args.skip_idle:
                raise _SkipIdle
            finals, rescued = segment(quiet, c, opt)
            log = []
            texts = recognize(asr, c, finals, opt, log)
            row["沒人講話 4 分鐘"] = {"segments": len(finals), "rescued": rescued, "texts": [t for t in texts if t.strip()],
                                 "rejected": [x for x in log if not x[2]][:12], "asr_s": round(sum(len(f[2]) for f in finals) / SR, 1)}
            finals, rescued = segment(rings, c, opt)
            log = []
            texts = recognize(asr, c, finals, opt, log)
            row["鈴聲音樂 4 分鐘"] = {"segments": len(finals), "rescued": rescued, "texts": [t for t in texts if t.strip()],
                                 "asr_s": round(sum(len(f[2]) for f in finals) / SR, 1)}
        except _SkipIdle:
            pass
        finally:
            c.vad_threshold = old_thr
        results[cname] = row
        print(f"【{cname}】", flush=True)
        for sname in sets:
            r = row[sname]
            print(f"  {sname:<14} 錯字率 {r['wer']:5.1f}%（整段 {r['wer_stream']:5.1f}%）  整句沒出來 {r['lost']:3d}/{r['n']}  偵測涵蓋 {r['coverage']:5.1f}%"
                  f"  多出來 {r['stray']}  補判切出 {r['rescued']} 段、留下 {r['rescued_kept']}", flush=True)
        if args.skip_idle:
            continue
        q = row["沒人講話 4 分鐘"]
        print(f"  沒人講話 4 分鐘：切出 {q['segments']} 段（補判 {q['rescued']}，共 {q['asr_s']} 秒送辨識），冒出 {len(q['texts'])} 句 {q['texts'][:6]}", flush=True)
        m = row["鈴聲音樂 4 分鐘"]
        print(f"  鈴聲音樂 4 分鐘：切出 {m['segments']} 段（補判 {m['rescued']}，共 {m['asr_s']} 秒送辨識），冒出 {len(m['texts'])} 句 {m['texts'][:8]}", flush=True)
        if q["rejected"]:
            print(f"    補判後被把握度擋掉的：{q['rejected'][:6]}", flush=True)
    (OUT / f"results_{LANG}{'_' + args.tag if args.tag else ''}.json").write_text(json.dumps(results, ensure_ascii=False, indent=1), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
