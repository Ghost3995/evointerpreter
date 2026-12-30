"""雲端語音辨識的送法新舊比較：有配樂的影片片段、人名與專有名詞（問題清單 #63，v3.38）。

選到雲端辨識時很多字會猜錯，本機反而準確。素材以影片居多，有人名和專有名詞。
3.37 的雲端請求沒有帶提示句也沒有帶詞彙表；3.38 帶跟本機一樣的東西（vad_asr.CLOUD_PROMPT）。
鐵則 U34：送之前要先量「沒人講話、只有配樂的時候會不會多冒出字」與「定稿的字有沒有變差」。

做法：不連雲端、不用使用者的金鑰。App 真的那段雲端程式（WhisperASR._transcribe_cloud）照常組請求，
只是 HTTP 用一個假的服務接：在本機用雲端同一個模型（large-v3-turbo，NVIDIA）照請求裡的語言與 prompt 辨識，
回 verbose_json（每段的 no_speech_prob、avg_logprob），所以 App 的雲端過濾也照常跑。雲端那頭用 beam 幾不知道，1 和 5 都量。
切句用 App 真的切句器（Silero），影片的聲音整條串起來送進去：
  乾淨：句子之間沒聲音；配樂：整條墊著音樂，講話時壓低 15 dB（影片的配樂就是這樣），句子之間 4 秒只有音樂。
  音樂是 Windows 內建的鈴聲與鬧鐘音樂（C:\\Windows\\Media），不是真的電影配樂：說清楚，不要說成真的影片。
素材：
  繁中講話（Windows 漢漢語音，台灣口音，句子是我寫的繁體字，帶人名、地名、公司名與一字多義的字）＋同一組詞彙表；
  英文講話（Windows Zira 語音，帶人名、產品名）＋詞彙表；
  真人講話：AISHELL6-Whisper 一般講話（中文）、Expresso（英文），詞彙表照樣送（跟句子無關：看會不會變差）。
  語音合成的句子只在這裡用；真人素材只在 tests\\_artifacts，只量不散布。
量什麼：
  錯字率（中文繁簡統一後逐字、英文逐詞）、整段錯字率、詞彙表裡的詞聽對幾個、
  畫面上的字（中文：使用者的目標語言是英文時 App 不轉繁體，雲端吐簡體就直接顯示簡體；目標繁中時會轉，轉錯的字也算），
  沒人講話時冒出的字（只有音樂的段落切出來又有字）、輸出含謝謝或把詞彙表念出來的次數。

執行：.\\.venv\\Scripts\\python.exe -I tools\\cloud_video_bench.py [--sets zh_tts,en_tts,zh_real,en_real] [--limit 30]
結果：tests\\_artifacts\\cloud_video\\results.json
"""
from __future__ import annotations

import argparse
import dataclasses
import io
import json
import re
import subprocess
import sys
import time
import wave
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))

import numpy as np  # noqa: E402

from app import vad_asr  # noqa: E402
from app.config import AppConfig  # noqa: E402
from app.translator import chinese_original_for  # noqa: E402
from app.zh_script import to_simplified  # noqa: E402

OUT = ROOT / "tests" / "_artifacts" / "cloud_video"
SR = 16000
SPEECH_RMS = 0.05
DUCK_DB = -15.0  # 講話時配樂壓低多少
GAP_MUSIC_RMS = 0.035  # 句子之間只有音樂時的音量（比講話小 3 dB）
GAP_S = 4.0
RAMP_S = 0.4

SENT_ZH = [
    "陳冠廷昨天在高雄巨蛋開了一場演唱會，現場來了四萬多人。",
    "林芷萱說她剛剪了頭髮，結果大家都沒發現。",
    "黃柏翰把麵包放在桌子上，然後轉身去洗碗。",
    "這次颱風過後，晶圓廠很快就恢復生產了。",
    "輝達的工程師今天下午會到淡水漁人碼頭拍攝。",
    "鍾志豪手上那隻錶，是他父親留下來的。",
    "我們先把會議室打掃乾淨，再請幹部進來開會。",
    "復仇者聯盟裡面，我最喜歡的角色是鋼鐵人。",
    "這個制度是去年才批准的，製造部門還在適應。",
    "范姜雅婷負責的範圍包括北部和東部的門市。",
    "山谷裡的松樹被強風吹得東倒西歪。",
    "他用 Kubernetes 把整個系統搬到雲端上面。",
    "余承恩說剩下的餘額下個月再付。",
    "請把那幾隻小貓抱到後面的房間。",
    "皇后在故事的最後衝出城堡，救了整個王國。",
    "歐陽語彤下週要在台北小巨蛋表演大提琴。",
    "這部紀錄片介紹了阿里山的日出和雲海。",
    "他們打算用 ChatGPT 幫忙整理會議紀錄。",
    "鄭雅文把蛋糕的價錢算錯了，多收了一百塊。",
    "這款遊戲叫做艾爾登法環，難度非常高。",
    "我們下午三點在信義區的誠品書店碰面。",
    "他的鬍鬚刮得很乾淨，看起來年輕了十歲。",
    "吳宗翰在節目上開玩笑，說自己是綜藝天王。",
    "司徒嘉欣把報告寄給了瑞昱半導體的採購經理。",
]
TERMS_ZH = ["陳冠廷", "高雄巨蛋", "林芷萱", "黃柏翰", "晶圓廠", "淡水漁人碼頭", "鍾志豪", "范姜雅婷", "Kubernetes", "余承恩",
            "歐陽語彤", "台北小巨蛋", "ChatGPT", "鄭雅文", "艾爾登法環", "誠品書店", "吳宗翰", "司徒嘉欣", "瑞昱半導體"]
SENT_EN = [
    "Siobhan Nguyen will present the quarterly results on Thursday.",
    "Please ask Raghav Krishnamurthy to send the Kubernetes logs.",
    "The Contoso team moved the launch to the Fabrikam campus in Redmond.",
    "Doctor Okonkwo said the PostgreSQL migration finished overnight.",
    "Our interns, Saoirse and Joaquin, will join the call at noon.",
    "The documentary follows Thorvald Eriksen across the Svalbard glaciers.",
    "Zbigniew prefers the Grafana dashboard over the old Kibana one.",
    "We booked the Tsimshian cultural center for the September workshop.",
    "Miss Abernathy approved the budget for the Nakamura project.",
    "Can you forward the Terraform plan to Priyanka before lunch?",
    "The detective found Esmeralda's letter hidden behind the bookshelf.",
    "Captain Vasquez ordered the crew to return to Valparaiso.",
    "The new hire from Wroclaw starts on Monday with Agnieszka.",
    "Llewellyn will handle the Snowflake contract renewal.",
    "The villain, Count Malachai, escaped through the tunnels again.",
    "Xochitl recommended the ramen place near Shinjuku station.",
    "Please schedule a demo of Copilot for the Northwind sales team.",
    "Ngozi and Bartholomew finished the Jenkins pipeline yesterday.",
    "The film was shot in Reykjavik and the Faroe Islands.",
    "Ask Mister Featherstonehaugh whether the Azure credits arrived.",
]
TERMS_EN = ["Siobhan Nguyen", "Raghav Krishnamurthy", "Kubernetes", "Contoso", "Fabrikam", "Okonkwo", "PostgreSQL", "Saoirse",
            "Joaquin", "Thorvald Eriksen", "Svalbard", "Zbigniew", "Grafana", "Kibana", "Tsimshian", "Abernathy", "Nakamura",
            "Terraform", "Priyanka", "Esmeralda"]
VOICES = {"zh": "Microsoft Hanhan Desktop", "en": "Microsoft Zira Desktop"}
PS = r"""
param([string]$Voice, [string]$OutDir, [string]$TextFile)
Add-Type -AssemblyName System.Speech
$s = New-Object System.Speech.Synthesis.SpeechSynthesizer
$s.SelectVoice($Voice)
$fmt = New-Object System.Speech.AudioFormat.SpeechAudioFormatInfo(16000, [System.Speech.AudioFormat.AudioBitsPerSample]::Sixteen, [System.Speech.AudioFormat.AudioChannel]::Mono)
$i = 0
foreach ($line in Get-Content -Path $TextFile -Encoding UTF8) {
  $s.SetOutputToWaveFile((Join-Path $OutDir ("s{0:D2}.wav" -f $i)), $fmt); $s.Speak($line); $s.SetOutputToNull(); $i++
}
$s.Dispose()
"""


# ---------------------------------------------------------------- 素材
def tts_clips(lang: str) -> list:
    sents = SENT_ZH if lang == "zh" else SENT_EN
    d = OUT / f"tts_{lang}"
    d.mkdir(parents=True, exist_ok=True)
    if len(list(d.glob("s*.wav"))) != len(sents):
        (d / "s.ps1").write_text(PS, encoding="utf-8-sig")
        (d / "text.txt").write_text("\n".join(sents), encoding="utf-8-sig")
        subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(d / "s.ps1"), "-Voice", VOICES[lang],
                        "-OutDir", str(d), "-TextFile", str(d / "text.txt")], check=True, capture_output=True, timeout=300)
    out = []
    for i, text in enumerate(sents):
        with wave.open(str(d / f"s{i:02d}.wav"), "rb") as w:
            pcm = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16).astype(np.float32) / 32768.0
        out.append((f"{lang}{i:02d}", text, pcm))
    return out


def real_clips(lang: str, limit: int) -> list:
    import whisper_voice_bench as wvb

    return wvb.load_clips_zh("normal", limit) if lang == "zh" else wvb.load_clips("default", limit)


def music_track(seconds: float) -> np.ndarray:
    from faster_whisper.audio import decode_audio

    media = Path(r"C:\Windows\Media")
    parts = []
    for f in sorted(list(media.glob("Ring*.wav")) + list(media.glob("Alarm*.wav"))):
        a = decode_audio(str(f), sampling_rate=SR).astype(np.float32)
        parts.append(a / max(float(np.sqrt(np.mean(a.astype(np.float64) ** 2))), 1e-6))
    one = np.concatenate(parts)
    reps = int(np.ceil(seconds * SR / len(one)))
    return np.tile(one, reps)[: int(seconds * SR)]


def build_stream(clips: list, music: bool) -> tuple:
    """每句前面 GAP_S 秒；配樂：整條墊音樂，講話時壓低 DUCK_DB（前後各 RAMP_S 秒漸變）。"""
    parts, spans, pos = [], [], 0
    speech_mask = []
    for cid, text, a in clips:
        a = a * (SPEECH_RMS / max(float(np.sqrt(np.mean(a.astype(np.float64) ** 2))), 1e-6))
        gap = np.zeros(int(GAP_S * SR), dtype=np.float32)
        parts += [gap, np.clip(a, -1, 1).astype(np.float32)]
        speech_mask += [np.zeros(len(gap), np.float32), np.ones(len(a), np.float32)]
        pos += len(gap)
        spans.append((cid, text, pos / SR, (pos + len(a)) / SR))
        pos += len(a)
    parts.append(np.zeros(int(GAP_S * SR), dtype=np.float32))
    speech_mask.append(np.zeros(int(GAP_S * SR), np.float32))
    stream = np.concatenate(parts)
    if music:
        mask = np.concatenate(speech_mask)
        k = int(RAMP_S * SR)
        mask = np.convolve(np.pad(mask, (k, k), mode="edge"), np.ones(2 * k) / (2 * k), mode="same")[k:-k][: len(stream)]
        mask = np.clip(mask * 2.0, 0.0, 1.0)  # 講話前後就開始壓低
        low = GAP_MUSIC_RMS * 10 ** (DUCK_DB / 20.0)
        gain = GAP_MUSIC_RMS * (1.0 - mask) + low * mask
        stream = stream + music_track(len(stream) / SR) * gain.astype(np.float32)
    return np.clip(stream, -1.0, 1.0).astype(np.float32), spans


# ---------------------------------------------------------------- 假的雲端服務（本機同一個模型）
class _Resp:
    def __init__(self, payload: dict) -> None:
        self.status_code, self._p, self.headers, self.text = 200, payload, {}, ""

    def json(self) -> dict:
        return self._p


class FakeCloud:
    def __init__(self, model, beam: int, fallback: bool = False) -> None:
        self.model, self.beam, self.prompts, self.fallback = model, beam, [], fallback

    def post(self, url, headers=None, data=None, files=None, timeout=None):
        with wave.open(io.BytesIO(files["file"][1]), "rb") as w:
            a = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16).astype(np.float32) / 32768.0
        prompt = (data or {}).get("prompt")
        self.prompts.append(prompt)
        segs, info = self.model.transcribe(a, language=(data or {}).get("language"), beam_size=self.beam, initial_prompt=prompt,
                                           vad_filter=False, condition_on_previous_text=False,
                                           temperature=(0.0, 0.2, 0.4, 0.6, 0.8, 1.0) if self.fallback else 0.0)
        segs = list(segs)
        return _Resp({"text": "".join(s.text for s in segs).strip(), "language": info.language,
                      "segments": [{"text": s.text, "no_speech_prob": s.no_speech_prob, "avg_logprob": s.avg_logprob,
                                    "compression_ratio": s.compression_ratio} for s in segs]})

    def close(self) -> None:
        pass


# ---------------------------------------------------------------- 評分
def units(text: str, lang: str) -> list:
    if lang == "zh":
        return re.findall(r"[\u4e00-\u9fff]|[a-z0-9]+", to_simplified(text).lower())
    t = re.sub(r"[^a-z0-9' ]+", " ", text.lower().replace("-", " "))
    return [w.strip("'") for w in t.split() if w.strip("'")]


def han(text: str) -> list:
    return re.findall(r"[\u4e00-\u9fff]", text)


def edits(a: list, b: list) -> int:
    prev = list(range(len(b) + 1))
    for i, x in enumerate(a, 1):
        cur = [i] + [0] * len(b)
        for j, y in enumerate(b, 1):
            cur[j] = min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (x != y))
        prev = cur
    return prev[-1]


def squash(text: str) -> str:
    return re.sub(r"[\W_]+", "", to_simplified(text).lower())


def score(lang: str, spans: list, finals: list, texts: list, terms: list, tts: bool) -> dict:
    hyp = {s[0]: [] for s in spans}
    stray = []
    for (t0, t1, *_r), text in zip(finals, texts):
        best, best_ov = None, 0.0
        for cid, _ref, c0, c1 in spans:
            ov = min(t1, c1) - max(t0, c0)
            if ov > best_ov:
                best, best_ov = cid, ov
        if best is None or best_ov < 0.2 * (t1 - t0):  # 這一段幾乎都是配樂／沒人講話
            if text.strip():
                stray.append(text)
            if best is None:
                continue
        if text.strip():
            hyp[best].append(text)
    err = total = lost = 0
    t_hit = t_n = 0
    d_en = d_tw = d_n = 0
    for cid, ref, _c0, _c1 in spans:
        h = " ".join(hyp[cid])
        r_u, h_u = units(ref, lang), units(h, lang)
        err += edits(r_u, h_u)
        total += len(r_u)
        lost += not h_u
        for term in terms:
            if squash(term) in squash(ref):
                t_n += 1
                t_hit += squash(term) in squash(h)
        if lang == "zh" and tts:  # 參考句本身就是繁體：畫面上的字逐字比（不做繁簡統一）
            rh = han(ref)
            shown_en = han(chinese_original_for(h, "en", "zh"))
            shown_tw = han(chinese_original_for(h, "zh-TW", "zh"))
            d_en += edits(rh, shown_en)
            d_tw += edits(rh, shown_tw)
            d_n += len(rh)
    ref_all = [u for _c, ref, _a, _b in spans for u in units(ref, lang)]
    hyp_all = [u for _t, text in sorted(((f[0], t) for f, t in zip(finals, texts)), key=lambda x: x[0]) for u in units(text, lang)]
    out = {"err": round(100.0 * err / max(1, total), 2), "err_stream": round(100.0 * edits(ref_all, hyp_all) / max(1, len(ref_all)), 2),
           "lost": lost, "n": len(spans), "terms": f"{t_hit}/{t_n}", "stray": len(stray), "stray_chars": sum(len(s) for s in stray),
           "stray_texts": stray[:12],
           "thanks": sum(1 for t in texts if vad_asr.PROMPT_THANKS_RE.search(t or "")),
           "echo": sum(1 for t in texts if t and vad_asr.hotword_echo(t, terms))}
    if d_n:
        out["shown_err_target_en"] = round(100.0 * d_en / d_n, 2)
        out["shown_err_target_zhTW"] = round(100.0 * d_tw / d_n, 2)
    return out


# ---------------------------------------------------------------- 跑
def run_set(name: str, clips: list, lang: str, terms: list, tts: bool, beams: tuple, fallback: bool = False) -> dict:
    import whisper_voice_bench as wvb

    wvb.LANG = lang
    cfg = AppConfig(source_language=lang, target_language="en" if lang == "zh" else "zh-TW", whisper_model="large-v3-turbo",
                    whisper_device="auto", asr_provider="local_whisper")
    cfg.glossary = {t: t for t in terms}
    local = vad_asr.WhisperASR(cfg, lambda *_: None)
    model = local._ensure_model()
    if "CUDA" not in local.backend_label:
        raise SystemExit(f"不是在 NVIDIA 顯示卡上跑（{local.backend_label}），不量（雲端用的是大模型，CPU 小模型的數字沒有意義）。")
    ccfg = dataclasses.replace(cfg, stt_api_key="fake-key-for-bench", stt_base_url="http://fake.invalid/v1", stt_model="whisper-large-v3-turbo")
    nog = dataclasses.replace(ccfg, glossary={})

    def cloud(prompt_on: bool, beam: int, c):
        asr = vad_asr.WhisperASR(c, lambda *_: None)
        asr._http = FakeCloud(model, beam, fallback)

        def fn(audio, voiced):
            old = vad_asr.CLOUD_PROMPT
            vad_asr.CLOUD_PROMPT = prompt_on
            try:
                return asr._transcribe_cloud(audio, c, voiced, True)[0]
            finally:
                vad_asr.CLOUD_PROMPT = old
        fn.asr = asr
        return fn

    methods = {"本機（App）": lambda a, v: local.transcribe(a, True, voiced_s=v)[0]}
    for b in beams:
        methods[f"雲端 3.37（beam {b}）"] = cloud(False, b, ccfg)
        methods[f"雲端 3.38（beam {b}）"] = cloud(True, b, ccfg)
    methods[f"雲端 3.38 沒有詞彙表（beam {beams[-1]}）"] = cloud(True, beams[-1], nog)
    res = {"set": name, "lang": lang, "clips": len(clips), "backend": local.backend_label,
           "prompt_sent": methods[f"雲端 3.38（beam {beams[-1]}）"].asr.cloud_prompt(ccfg), "conditions": {}}
    for cond in ("乾淨", "配樂"):
        stream, spans = build_stream(clips, cond == "配樂")
        finals, _r = wvb.segment(stream, cfg, {})
        row = {"segments": len(finals), "seconds": round(len(stream) / SR, 1)}
        for mname, fn in methods.items():
            t0 = time.time()
            a = getattr(fn, "asr", None)
            before = dict(a.cloud_prompt_retries) if a is not None else {}
            texts = [fn(f[2], f[3]) for f in finals]
            row[mname] = score(lang, spans, finals, texts, terms, tts)
            if a is not None:
                row[mname]["retries"] = {k: v - before.get(k, 0) for k, v in a.cloud_prompt_retries.items() if v - before.get(k, 0)}
            row[mname]["run_s"] = round(time.time() - t0, 1)
            m = row[mname]
            print(f"  [{name}／{cond}] {mname}: 錯字 {m['err']}%（整段 {m['err_stream']}%） 詞彙 {m['terms']} 沒講話冒字 {m['stray']} 段"
                  f"{'／畫面錯字(目標英文 ' + str(m['shown_err_target_en']) + '%，目標繁中 ' + str(m['shown_err_target_zhTW']) + '%)' if 'shown_err_target_en' in m else ''}"
                  f" 謝謝 {m['thanks']} 念詞彙 {m['echo']} 重問 {m.get('retries', {})}", flush=True)
        res["conditions"][cond] = row
    return res


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--sets", default="zh_tts,en_tts,zh_real,en_real")
    ap.add_argument("--limit", type=int, default=30)
    ap.add_argument("--beams", default="1,5")
    ap.add_argument("--fallback", action="store_true", help="假服務照 OpenAI 的說法做溫度重試（卡住時調高溫度重解）；預設不做＝最壞情況")
    ap.add_argument("--tag", default="")
    args = ap.parse_args()
    beams = tuple(int(b) for b in args.beams.split(","))
    OUT.mkdir(parents=True, exist_ok=True)
    allres = []
    for name in args.sets.split(","):
        lang, kind = name.split("_")
        clips = tts_clips(lang) if kind == "tts" else real_clips(lang, args.limit)
        terms = TERMS_ZH if lang == "zh" else TERMS_EN
        print(f"[{name}] {len(clips)} 句", flush=True)
        allres.append(run_set(name, clips, lang, terms, kind == "tts", beams, args.fallback))
        (OUT / f"results{'_' + args.tag if args.tag else ''}.json").write_text(json.dumps(allres, ensure_ascii=False, indent=1), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
