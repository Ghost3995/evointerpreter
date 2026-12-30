"""端到端語音測試：Windows 內建語音合成 → 真實 Silero VAD 斷句 → Whisper 辨識 → 離線翻譯（含詞彙表）。

執行：.\\.venv\\Scripts\\python.exe tests\\test_e2e_speech.py
需求：Windows 語音（英文 Zira、繁中 Hanhan）、本機 Whisper small 模型；離線翻譯包 en_zt／zt_en
（從打包版 %LOCALAPPDATA%\\TeamsLiveTranslator\\offline_models 讀取，沒有則略過翻譯段）。
"""
import difflib
import os
import re
import subprocess
import sys
import tempfile
import time
import wave
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.config import AppConfig  # noqa: E402
from app.vad_asr import FRAME_SAMPLES, SAMPLE_RATE, UtteranceSegmenter, WhisperASR  # noqa: E402

CASES = {
    "en": {
        "voice": "Microsoft Zira Desktop",
        "sentences": [
            "Good morning everyone, thank you for joining the meeting today.",
            "The EVT build is ready, and we will review the test results next week.",
            "Please send me your feedback before Friday.",
        ],
        "src": "en",
        "dst": "zh-TW",
    },
    "zh": {
        "voice": "Microsoft Hanhan Desktop",
        "sentences": [
            "大家早安，謝謝各位今天來參加會議。",
            "這個版本已經準備好了，我們下週會檢查測試結果。",
            "請在星期五之前把意見回覆給我。",
        ],
        "src": "zh",
        "dst": "en",
    },
}

PS_SYNTH = r"""
param([string]$Voice, [string]$Out, [string]$TextFile)
Add-Type -AssemblyName System.Speech
$s = New-Object System.Speech.Synthesis.SpeechSynthesizer
$s.SelectVoice($Voice)
$s.Rate = 0
$fmt = New-Object System.Speech.AudioFormat.SpeechAudioFormatInfo(16000, [System.Speech.AudioFormat.AudioBitsPerSample]::Sixteen, [System.Speech.AudioFormat.AudioChannel]::Mono)
$s.SetOutputToWaveFile($Out, $fmt)
$pb = New-Object System.Speech.Synthesis.PromptBuilder($s.Voice.Culture)
foreach ($line in Get-Content -Path $TextFile -Encoding UTF8) {
  $pb.AppendText($line)
  $pb.AppendBreak([TimeSpan]::FromMilliseconds(1300))
}
$s.Speak($pb)
$s.Dispose()
"""


def check(name, cond, detail=""):
    print(f"  {'PASS' if cond else 'FAIL'}  {name}{('  -> ' + str(detail)[:220]) if detail and not cond else ''}")
    return bool(cond)


def synth(tmp: Path, voice: str, sentences, tag: str) -> np.ndarray:
    ps = tmp / "synth.ps1"
    ps.write_text(PS_SYNTH, encoding="utf-8-sig")
    txt = tmp / f"{tag}.txt"
    txt.write_text("\n".join(sentences), encoding="utf-8-sig")
    wav = tmp / f"{tag}.wav"
    subprocess.run(
        ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(ps), "-Voice", voice, "-Out", str(wav), "-TextFile", str(txt)],
        check=True,
        capture_output=True,
        timeout=120,
    )
    with wave.open(str(wav), "rb") as w:
        assert w.getframerate() == SAMPLE_RATE and w.getnchannels() == 1
        pcm = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16)
    audio = pcm.astype(np.float32) / 32768.0
    if float(np.abs(audio).max()) < 1e-3:
        raise RuntimeError(f"voice {voice} produced silence")
    return np.concatenate([np.zeros(SAMPLE_RATE // 2, np.float32), audio, np.zeros(SAMPLE_RATE * 2, np.float32)])


def segment(cfg, audio):
    seg = UtteranceSegmenter(cfg)
    finals = []
    for i in range(0, len(audio) - FRAME_SAMPLES + 1, FRAME_SAMPLES):
        for ev in seg.push_frame(audio[i : i + FRAME_SAMPLES]):
            if ev.is_final:
                finals.append(ev.audio)
    return finals


def norm(text: str, lang: str) -> str:
    text = text.lower()
    if lang == "zh":
        return re.sub(r"[^一-鿿]", "", text)
    return re.sub(r"[^a-z0-9 ]", "", text)


def main() -> int:
    ok = True
    cfg = AppConfig()
    cfg.whisper_model = "small"
    cfg.whisper_device = "auto"
    cfg.whisper_compute_type = "int8_float16"
    cfg.enable_speaker_diarization = False
    cfg.speaker_change_split = False
    cfg.glossary = {"EVT": "EVT（工程驗證測試）"}
    asr = WhisperASR(cfg, on_status=lambda _m: None)
    t0 = time.monotonic()
    asr.warmup()
    print(f"[ASR] {asr.backend_label} loaded in {time.monotonic() - t0:.1f}s")

    from app.offline_nmt import OfflineNmtManager
    from app.translator import LiveTranslator

    packs = Path(os.environ.get("LOCALAPPDATA", "")) / "TeamsLiveTranslator" / "offline_models"
    nmt = OfflineNmtManager(packs) if packs.is_dir() else None

    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)
        for tag, case in CASES.items():
            print(f"[{tag} → {case['dst']}]")
            try:
                audio = synth(tmp, case["voice"], case["sentences"], tag)
            except Exception as exc:
                print(f"  SKIP  speech synthesis unavailable ({exc})")
                continue
            cfg.source_language = case["src"]
            cfg.target_language = case["dst"]
            asr.update_config(cfg)
            finals = segment(cfg, audio)
            ok &= check(f"VAD split {len(case['sentences'])} sentences", len(finals) == len(case["sentences"]), len(finals))
            texts, asr_ms = [], []
            for a in finals:
                t1 = time.monotonic()
                text, _lang = asr.transcribe(a, is_final=True)
                asr_ms.append((time.monotonic() - t1) * 1000)
                texts.append(text)
            print(f"  INFO  recognized: {texts}")
            print(f"  INFO  ASR latency per sentence: {', '.join(f'{x:.0f} ms' for x in asr_ms)}")
            ref = norm(" ".join(case["sentences"]), case["src"])
            hyp = norm(" ".join(texts), case["src"])
            sim = difflib.SequenceMatcher(None, ref, hyp).ratio()
            ok &= check(f"recognition accuracy ≥ 85% (got {sim:.0%})", sim >= 0.85, (ref, hyp))
            ok &= check("ASR keeps up in real time (each sentence < 2.5 s)", asr_ms and max(asr_ms) < 2500, asr_ms)

            if nmt is None or not nmt.can_translate(case["src"], case["dst"], "x"):
                print(f"  SKIP  offline pack {case['src']}→{case['dst']} not installed")
                continue
            cfg.translator_provider = "offline_nmt"
            tr = LiveTranslator(cfg, offline_mgr=nmt)
            outs = [tr.translate(t, detected_lang=case["src"]) for t in texts]
            print(f"  INFO  translated: {outs}")
            ok &= check("every sentence translated", bool(outs) and all(o.strip() for o in outs), outs)
            if case["dst"].startswith("zh"):
                ok &= check("output is Chinese", bool(outs) and all(re.search(r"[一-鿿]", o) for o in outs), outs)
                ok &= check("glossary applied (EVT → EVT（工程驗證測試）)", any("EVT（工程驗證測試）" in o for o in outs), outs)
            else:
                ok &= check("output is English (no Chinese characters)", bool(outs) and all(not re.search(r"[一-鿿]", o) for o in outs), outs)
    asr.close()
    print("ALL_E2E_SPEECH_CHECKS_PASSED" if ok else "E2E_SPEECH_CHECKS_FAILED")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
