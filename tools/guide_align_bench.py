"""原文顏色導讀「跟字精準」量測（v3.22.1）：Whisper 詞時間準不準、開了要多花多少辨識時間。

執行：.\\.venv\\Scripts\\python.exe tools\\guide_align_bench.py
- 用 Windows 內建語音（SAPI，英文 Zira、中文 Hanhan／Yating）念測試句，SAPI 的 SpeakProgress 給每個詞開始的確切位置＝標準答案。
- 走 App 自己的 WhisperASR（使用者設定的模型與裝置，want_words=True、暫時結果的參數），每 0.6 秒取一段前綴模擬暫時辨識，
  比對每個詞的開始時間與標準答案（前綴最後 0.3 秒內的詞還沒講完，不算）。
- 也量同一段前綴開／關詞時間的辨識耗時。
- 結果寫 tests\\_artifacts\\guide_align.json；不會錄任何人的聲音。
- --device igpu|cpu（v3.30）：不用使用者的設定，改用內顯加速包／CPU 跑（--model base|small）；結果檔名加上裝置。
"""
from __future__ import annotations

import json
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
OUT = ROOT / "tests" / "_artifacts" / "guide_align.json"

SENTENCES = [
    ("en", "Microsoft Zira Desktop", "Good morning everyone, the new firmware build is ready for testing, and we plan to ship it next Thursday."),
    ("en", "Microsoft Zira Desktop", "Please check the camera tracking settings before the meeting starts, then send me the report by email."),
    ("zh", "Microsoft Hanhan Desktop", "大家早安，新版本的韌體已經可以測試了，我們預計下週四正式出貨。"),
    ("zh", "Microsoft Yating", "請在會議開始之前先確認攝影機的追蹤設定，然後把報告寄給我。"),
]
INTERIM_S = 0.6
TAIL_GUARD_S = 0.3

PS = r"""
param([string]$Voice, [string]$Text, [string]$Wav, [string]$Json)
Add-Type -AssemblyName System.Speech
$s = New-Object System.Speech.Synthesis.SpeechSynthesizer
$s.SelectVoice($Voice)
$fmt = New-Object System.Speech.AudioFormat.SpeechAudioFormatInfo(16000, [System.Speech.AudioFormat.AudioBitsPerSample]::Sixteen, [System.Speech.AudioFormat.AudioChannel]::Mono)
$s.SetOutputToWaveFile($Wav, $fmt)
$marks = New-Object System.Collections.ArrayList
Register-ObjectEvent -InputObject $s -EventName SpeakProgress -SourceIdentifier sp | Out-Null
$s.Speak($Text)
$s.SetOutputToNull()
foreach ($e in (Get-Event -SourceIdentifier sp)) {
  $a = $e.SourceEventArgs
  [void]$marks.Add(@{ text = $a.Text; char = $a.CharacterPosition; ms = $a.AudioPosition.TotalMilliseconds })
}
Unregister-Event -SourceIdentifier sp
$s.Dispose()
$marks | ConvertTo-Json -Compress | Set-Content -Path $Json -Encoding UTF8
"""


def synth(tmp: Path, idx: int, voice: str, text: str):
    ps1 = tmp / "synth.ps1"
    ps1.write_text(PS, encoding="utf-8-sig")
    wav, js = tmp / f"s{idx}.wav", tmp / f"s{idx}.json"
    subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(ps1), voice, text, str(wav), str(js)],
                   check=True, capture_output=True)
    with wave.open(str(wav), "rb") as w:
        audio = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16).astype(np.float32) / 32768.0
    marks = json.loads(js.read_text(encoding="utf-8-sig"))
    if isinstance(marks, dict):
        marks = [marks]
    return audio, [(int(m["char"]), float(m["ms"]) / 1000.0, str(m["text"])) for m in marks]


def norm(s: str) -> str:
    return re.sub(r"[^\w]", "", s.lower())


def truth_starts(text: str, marks):
    """每個字元位置 → 該字所在詞的開始秒數（只在詞的第一個字精準，其餘字只用來對位）。"""
    starts = {}
    for ch, t, _w in marks:
        starts[ch] = t
    return starts


def compare(lang: str, text: str, marks, words):
    """Whisper 詞 → 在原句裡的字元位置 → 標準答案的詞開始時間。只比「開頭剛好是 SAPI 詞開頭」的詞。"""
    starts = truth_starts(text, marks)
    errs = []
    pos = 0
    plain = text.lower()
    for w, ws, _we in words:
        key = w.strip().lower()
        key = re.sub(r"^[^\w]+|[^\w]+$", "", key)
        if not key:
            continue
        found = plain.find(key, pos)
        if found < 0 and lang == "zh":
            from app.zh_script import to_traditional_tw

            found = plain.find(to_traditional_tw(key).lower(), pos)
        if found < 0:
            continue
        pos = found + len(key)
        if found in starts:
            errs.append(ws - starts[found])
    return errs


def main() -> int:
    import argparse

    import app.config as cfg_mod
    from app.vad_asr import WhisperASR

    ap = argparse.ArgumentParser()
    ap.add_argument("--device", default="", choices=("", "igpu", "cpu"), help="不用使用者的設定，改用這個裝置（int8）")
    ap.add_argument("--model", default="base")
    args = ap.parse_args()

    def load_cfg():
        c = cfg_mod.AppConfig.load()
        if args.device:
            c.whisper_device, c.whisper_model, c.whisper_compute_type, c.asr_provider = args.device, args.model, "int8", "local_whisper"
            c.glossary = {}
        return c

    user_cfg = load_cfg()
    out = OUT if not args.device else OUT.with_name(f"guide_align_{args.device}_{args.model}.json")
    tmp = Path(tempfile.mkdtemp(prefix="tlt_guide_"))
    results = {"model": user_cfg.whisper_model, "device": user_cfg.whisper_device, "sentences": []}
    all_err, cost_on, cost_off = [], [], []
    for i, (lang, voice, text) in enumerate(SENTENCES):
        audio, marks = synth(tmp, i, voice, text)
        cfg = load_cfg()
        cfg.source_language = lang
        cfg.target_language = "zh-TW"
        asr = WhisperASR(cfg, on_status=lambda *_a: None)
        asr.transcribe(audio[:16000], is_final=False)  # 暖機
        if args.device == "igpu" and not asr.backend_label.startswith("內顯"):
            print(f"內顯現在不能用（{asr.backend_label}），不量。")
            return 2
        results["backend"] = asr.backend_label
        sent_err = []
        n = int(len(audio) / 16000 / INTERIM_S)
        for k in range(1, n + 1):
            cut = int(k * INTERIM_S * 16000)
            seg = audio[:cut]
            asr.want_words = False
            t0 = time.perf_counter()
            asr.transcribe(seg, is_final=False)
            cost_off.append((time.perf_counter() - t0) * 1000)
            asr.want_words = True
            t0 = time.perf_counter()
            asr.transcribe(seg, is_final=False)
            cost_on.append((time.perf_counter() - t0) * 1000)
            words = [w for w in (asr.last_words or []) if w[1] < cut / 16000 - TAIL_GUARD_S]
            sent_err += compare(lang, text, marks, words)
        all_err += sent_err
        abs_ms = [abs(e) * 1000 for e in sent_err]
        results["sentences"].append({
            "lang": lang, "voice": voice, "text": text, "seconds": round(len(audio) / 16000, 2), "compared": len(sent_err),
            "mean_abs_ms": round(statistics.mean(abs_ms)) if abs_ms else None,
            "p90_abs_ms": round(sorted(abs_ms)[int(0.9 * (len(abs_ms) - 1))]) if abs_ms else None,
            "mean_signed_ms": round(statistics.mean(sent_err) * 1000) if sent_err else None,
        })
        print(results["sentences"][-1])
    abs_ms = sorted(abs(e) * 1000 for e in all_err)
    results["overall"] = {
        "compared_words": len(abs_ms),
        "mean_abs_ms": round(statistics.mean(abs_ms)) if abs_ms else None,
        "median_abs_ms": round(statistics.median(abs_ms)) if abs_ms else None,
        "p90_abs_ms": round(abs_ms[int(0.9 * (len(abs_ms) - 1))]) if abs_ms else None,
        "interim_ms_without_words": round(statistics.median(cost_off)) if cost_off else None,
        "interim_ms_with_words": round(statistics.median(cost_on)) if cost_on else None,
    }
    print("overall", results["overall"])
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(results, ensure_ascii=False, indent=1), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
