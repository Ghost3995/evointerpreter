"""3.23 真語音多語言端到端：Windows 語音（日文 Haruka、韓文 Heami、中文 Hanhan、英文 Zira）念會議句，
即時餵進完整管線（使用者安裝版的 Whisper 模型與翻譯引擎），看畫面上最後的字幕卡。

執行：.\\.venv\\Scripts\\python.exe tools\\lang_speech_bench.py [--cases ja-zhTW,ko-en,...]
- 檢查：辨識正確率（字元相似度）、原文顯示（日文漢字不被改成繁體、韓文不黏字）、標的語言別、譯文是不是目標語言、
  定稿延遲（VAD 判定講完 → 譯文送到畫面）；來源設定「指定」與「自動偵測」各跑一次。
- 不錄任何人的聲音；結果寫 tests\\_artifacts\\lang_speech.json。
"""
from __future__ import annotations

import argparse
import difflib
import json
import os
import re
import statistics
import subprocess
import sys
import tempfile
import time
import wave
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))
OUT = ROOT / "tests" / "_artifacts" / "lang_speech.json"
SR = 16000
FRAME = 512

from lang_matrix_bench import SENT, script_problem  # noqa: E402

VOICES = {"ja": "Microsoft Haruka Desktop", "ko": "Microsoft Heami Desktop", "zh": "Microsoft Hanhan Desktop",
          "en": "Microsoft Zira Desktop"}
CASES = {"ja-zhTW": ("ja", "zh-TW"), "ko-zhTW": ("ko", "zh-TW"), "ja-en": ("ja", "en"), "ko-en": ("ko", "en"),
         "zh-en": ("zh", "en"), "en-ja": ("en", "ja"), "en-ko": ("en", "ko")}
PS = r"""
param([string]$Voice, [string]$Out, [string]$TextFile)
Add-Type -AssemblyName System.Speech
$s = New-Object System.Speech.Synthesis.SpeechSynthesizer
$s.SelectVoice($Voice)
$fmt = New-Object System.Speech.AudioFormat.SpeechAudioFormatInfo(16000, [System.Speech.AudioFormat.AudioBitsPerSample]::Sixteen, [System.Speech.AudioFormat.AudioChannel]::Mono)
$s.SetOutputToWaveFile($Out, $fmt)
$pb = New-Object System.Speech.Synthesis.PromptBuilder($s.Voice.Culture)
foreach ($line in Get-Content -Path $TextFile -Encoding UTF8) { $pb.AppendText($line); $pb.AppendBreak([TimeSpan]::FromMilliseconds(1400)) }
$s.Speak($pb)
$s.Dispose()
"""
USER_KEYS = ("whisper_model", "whisper_device", "whisper_compute_type", "translator_provider", "smart_preview",
             "progressive_commit", "interim_interval_s")


def synth(tmp: Path, lang: str) -> np.ndarray:
    ps = tmp / "s.ps1"
    ps.write_text(PS, encoding="utf-8-sig")
    txt = tmp / f"{lang}.txt"
    txt.write_text("\n".join(SENT[lang]), encoding="utf-8-sig")
    wav = tmp / f"{lang}.wav"
    subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(ps), "-Voice", VOICES[lang],
                    "-Out", str(wav), "-TextFile", str(txt)], check=True, capture_output=True, timeout=120)
    with wave.open(str(wav), "rb") as w:
        pcm = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16)
    return np.concatenate([np.zeros(SR // 2, np.float32), pcm.astype(np.float32) / 32768.0])


def norm(text: str, lang: str) -> str:
    from app.zh_script import to_simplified

    t = text.lower()
    if lang == "zh":
        return re.sub(r"[^一-鿿]", "", to_simplified(t))
    if lang == "ja":
        return re.sub(r"[^一-鿿぀-ヿa-z0-9]", "", t)
    if lang == "ko":
        return re.sub(r"[^가-힯a-z0-9]", "", t)
    return re.sub(r"[^a-z0-9]", "", t)


def run_case(pipe, pl, audio, src, dst, auto) -> dict:
    from PySide6.QtCore import Qt

    finals: dict[int, object] = {}
    vad_end: dict[int, float] = {}
    lat: list[float] = []
    orig_handle = pl.TranslationPipeline._handle_event

    def handle(ch, ev, dual, guard):
        if ev.is_final:
            vad_end[ev.utterance_id] = pipe._cur_frame_ts or time.monotonic()
        orig_handle(pipe, ch, ev, dual, guard)

    def on_item(item):
        if item.is_final and (item.translation or "").strip():
            if item.utterance_id in vad_end:
                lat.append(time.monotonic() - vad_end.pop(item.utterance_id))
            finals[item.utterance_id] = item

    pipe._handle_event = handle
    pipe.subtitle_ready.connect(on_item, Qt.ConnectionType.DirectConnection)
    t0 = time.monotonic()
    tail = np.zeros(SR * 3, np.float32)
    full = np.concatenate([audio, tail])
    for k in range(0, len(full) - FRAME + 1, FRAME):
        d = t0 + k / SR - time.monotonic()
        if d > 0:
            time.sleep(d)
        pipe._put_frame((pl.two_way.CH_PEER, full[k : k + FRAME], time.monotonic()))
    end = time.monotonic() + 15
    while vad_end and time.monotonic() < end:
        time.sleep(0.2)
    pipe.subtitle_ready.disconnect(on_item)
    del pipe._handle_event
    items = [finals[k] for k in sorted(finals)]
    originals = [it.original for it in items]
    outs = [it.translation for it in items]
    ref = norm("".join(SENT[src]), src)
    hyp = norm("".join(originals), src)
    acc = difflib.SequenceMatcher(None, ref, hyp).ratio()
    problems = []
    if src == "ja" and any(re.search(r"[們這為說開會來週]", o) for o in originals):
        problems.append("Japanese original converted to Traditional")
    if src == "ko" and any(re.search(r"[가-힯]{12,}", o) for o in originals):
        problems.append("Korean words glued")
    langs = sorted({it.language for it in items})
    if any(lg not in (src, "zh-TW", "zh") for lg in langs) and src != "zh":
        problems.append(f"labelled {langs}")
    for o in outs:
        sp = script_problem(o, dst)
        if sp:
            problems.append(f"{sp}: {o[:40]}")
    res = {"src": src, "dst": dst, "auto": auto, "cards": len(items), "expected": len(SENT[src]),
           "accuracy": round(acc, 3), "langs": langs, "originals": originals, "translations": outs,
           "final_latency_median_s": round(statistics.median(lat), 2) if lat else None,
           "final_latency_max_s": round(max(lat), 2) if lat else None, "problems": problems}
    print(f"{src}{'(auto)' if auto else ''}→{dst}: cards {len(items)}/{len(SENT[src])} acc {acc:.0%} "
          f"lat {res['final_latency_median_s']}s langs {langs} {'OK' if not problems else problems}", flush=True)
    for o, t in zip(originals, outs):
        print(f"    {o}  →  {t}", flush=True)
    return res


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--cases", default=",".join(CASES))
    args = ap.parse_args()
    from PySide6.QtCore import QCoreApplication

    QCoreApplication.instance() or QCoreApplication([])
    import app.config as cfg_mod
    import app.offline_nmt as onmt

    installed = Path(os.environ.get("LOCALAPPDATA", "")) / "TeamsLiveTranslator"
    onmt.OFFLINE_MODELS_DIR = installed / "offline_models"
    from app import pipeline as pl

    base = cfg_mod.AppConfig()
    try:
        user = json.loads((installed / "config.json").read_text(encoding="utf-8"))
        for k in USER_KEYS:
            if k in user:
                setattr(base, k, user[k])
    except (OSError, ValueError):
        pass
    base.auto_save_transcript = False
    base.capture_chat_speaker_names = False
    results = {"whisper_model": base.whisper_model, "translator": base.translator_provider, "cases": []}
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        audio = {}
        pipe = None
        for name in args.cases.split(","):
            src, dst = CASES[name]
            if src not in audio:
                audio[src] = synth(tmp, src)
            for auto in (False, True):
                cfg = cfg_mod.AppConfig(**{**base.__dict__})
                cfg.source_language = "auto" if auto else src
                cfg.target_language = dst
                if pipe is None:
                    pipe = pl.TranslationPipeline(cfg)
                    pipe._start_audio_capture = lambda: None
                    pipe._do_start()
                    if pipe._offline_nmt.hymt.usable():
                        pipe._offline_nmt.hymt.wait_ready(90)
                    results["hymt_ready"] = pipe._offline_nmt.hymt.ready()
                else:
                    pipe._do_update_config(cfg)
                    time.sleep(1.0)
                results["cases"].append(run_case(pipe, pl, audio[src], src, dst, auto))
        if pipe is not None:
            pipe.shutdown()
    OUT.write_text(json.dumps(results, ensure_ascii=False, indent=1), encoding="utf-8")
    print("written", OUT)
    return 0


if __name__ == "__main__":
    sys.exit(main())
