"""v3.49.1（#73）：來源「自動偵測」時英文句被寫成中文。

語音模型評估時發現：來源自動偵測、目標繁中時，送給 Whisper 的繁體提示句
「以下是繁體中文的會議內容。」讓 large-v3-turbo 把 AMI 英文會議 1500 句裡 29.7% 寫成中文；拿掉後前 300 句 76 → 0。
需求：自動偵測時英文要是英文；中文照樣顯示成使用者慣用的字體（目標繁中、英文…都是繁體，鐵則 U4）。

全部鎖螢幕可跑、不開視窗、不碰網路。3.49.0 跑會失敗（A、B）。
[A] 提示句只在來源＝中文時帶；自動偵測（本機、內顯、雲端）都不帶
[B] 真的 WhisperASR.transcribe 路徑：假模型「有中文提示句就寫中文」→ 自動偵測時英文留英文
[C] 中文原文的字體：自動偵測沒提示句寫出簡體 → 照目標／慣用字體轉（目標英文也是繁體）
[D] 實測（tools/auto_prompt_bench.py 的結果檔，有就檢查；沒有就標出來）"""
from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import numpy as np  # noqa: E402

from app import config as cfg_mod  # noqa: E402
from app import vad_asr  # noqa: E402
from app.pipeline import TranslationPipeline  # noqa: E402

OK = True


def check(name, cond, detail=""):
    global OK
    OK &= bool(cond)
    print(f"  {'PASS' if cond else 'FAIL'}  {name}{('  -> ' + str(detail)[:300]) if not cond else ''}", flush=True)


def _cfg(source="auto", target="zh-TW", last_zh="zh-TW", glossary=None):
    c = cfg_mod.AppConfig()
    c.source_language, c.target_language, c.last_zh_target = source, target, last_zh
    c.asr_provider = "local_whisper"
    c.glossary = dict(glossary or {})
    return c


def section_a():
    print("[A] 繁體提示句只在來源＝中文時帶")
    p = vad_asr.TRADITIONAL_ZH_PROMPT
    asr = vad_asr.WhisperASR(_cfg(), lambda *_: None)
    check("自動偵測＋目標繁中：不帶提示句（#73：會把英文寫成中文）", asr._build_initial_prompt(_cfg("auto", "zh-TW")) is None)
    check("自動偵測＋目標英文（慣用繁體）：不帶", asr._build_initial_prompt(_cfg("auto", "en")) is None)
    check("來源中文＋目標英文（慣用繁體）：照樣帶（中文語音寫繁體）", asr._build_initial_prompt(_cfg("zh", "en")) == p)
    check("來源中文＋目標繁中：照樣帶", asr._build_initial_prompt(_cfg("zh", "zh-TW")) == p)
    check("來源中文＋目標簡中：不帶（跟以前一樣）", asr._build_initial_prompt(_cfg("zh", "zh-CN")) is None)
    check("來源英文：不帶（跟以前一樣）", asr._build_initial_prompt(_cfg("en", "zh-TW")) is None)
    c = _cfg("auto", "zh-TW", glossary={"陳冠廷": "", "Kubernetes": ""})
    check("雲端（自動偵測）：只送詞彙表，不送中文提示句", vad_asr.WhisperASR(c, lambda *_: None).cloud_prompt(c) == "陳冠廷, Kubernetes",
          vad_asr.WhisperASR(c, lambda *_: None).cloud_prompt(c))
    c = _cfg("zh", "zh-TW", glossary={"陳冠廷": ""})
    check("雲端（來源中文）：詞彙表＋提示句照舊", vad_asr.WhisperASR(c, lambda *_: None).cloud_prompt(c) == f"陳冠廷 {p}")


class _Seg:
    def __init__(self, text):
        self.text, self.no_speech_prob, self.avg_logprob, self.compression_ratio = text, 0.0, -0.3, 1.2
        self.start, self.end, self.words = 0.0, 2.0, None


class _Info:
    def __init__(self, lang):
        self.language, self.language_probability = lang, 0.9
        self.all_language_probs = [(lang, 0.9)]


class PromptSensitiveModel:
    """像 large-v3-turbo：帶了中文提示句，英文語音也寫成中文；沒帶就寫英文。記下每次的 initial_prompt。"""

    def __init__(self):
        self.prompts = []

    def transcribe(self, audio, **kw):
        self.prompts.append(kw.get("initial_prompt"))
        if kw.get("initial_prompt") == vad_asr.TRADITIONAL_ZH_PROMPT:
            return [_Seg("我們下週要把遙控器的設計定下來。")], _Info("zh")
        return [_Seg("We need to settle the remote control design next week.")], _Info("en")

    def detect_language(self, *a, **kw):
        return "en", 0.95, [("en", 0.95), ("zh", 0.01)]


def section_b():
    print("[B] 真的 transcribe 路徑：自動偵測時英文留英文")
    audio = np.zeros(vad_asr.SAMPLE_RATE * 2, np.float32)
    for target in ("zh-TW", "en"):
        m = PromptSensitiveModel()
        asr = vad_asr.WhisperASR(_cfg("auto", target), lambda *_: None)
        asr._ensure_model = lambda m=m: m
        text, lang = asr.transcribe(audio, True, voiced_s=1.8)
        check(f"自動偵測＋目標 {target}：英文句是英文（3.49.0 會寫成中文）",
              text.startswith("We need to settle") and str(lang).startswith("en"), (text, lang))
        check(f"自動偵測＋目標 {target}：每次呼叫都沒帶中文提示句", m.prompts and all(p is None for p in m.prompts), m.prompts)
    m = PromptSensitiveModel()
    asr = vad_asr.WhisperASR(_cfg("zh", "zh-TW"), lambda *_: None)
    asr._ensure_model = lambda: m
    asr.transcribe(audio, True, voiced_s=1.8)
    check("來源中文：照樣帶繁體提示句", m.prompts and m.prompts[0] == vad_asr.TRADITIONAL_ZH_PROMPT, m.prompts)


def section_c():
    print("[C] 中文原文的字體（沒有提示句時 Whisper 寫簡體）")
    simp = "我们今天先讨论预算，然后再看进度。"

    def norm(**kw):
        return TranslationPipeline._normalize_chinese(SimpleNamespace(_cfg=_cfg(**kw)), simp, "zh")

    t, lang = norm(source="auto", target="zh-TW")
    check("自動偵測＋目標繁中 → 繁體", t == "我們今天先討論預算，然後再看進度。" and lang == "zh", (t, lang))
    t, _ = norm(source="auto", target="en")
    check("自動偵測＋目標英文（慣用繁體）→ 繁體（以前靠提示句；3.49.0 拿掉提示句後會變簡體）", t == "我們今天先討論預算，然後再看進度。", t)
    t, _ = norm(source="auto", target="en", last_zh="zh-CN")
    check("自動偵測＋目標英文（慣用簡體）→ 簡體", t == simp, t)
    t, _ = norm(source="auto", target="zh-CN")
    check("自動偵測＋目標簡中 → 簡體（跟以前一樣）", t == simp, t)
    t, lang = TranslationPipeline._normalize_chinese(SimpleNamespace(_cfg=_cfg("auto", "en")), "Let's start.", "en")
    check("英文句不動", t == "Let's start." and lang == "en", (t, lang))
    t, lang = TranslationPipeline._normalize_chinese(SimpleNamespace(_cfg=_cfg("auto", "en")), "今日は会議です。", "ja")
    check("日文句不轉（有假名）", t == "今日は会議です。" and lang == "ja", (t, lang))


def section_d():
    print("[D] 實測（tools/auto_prompt_bench.py：AMI 英文 + AISHELL 中文，同一模型只差提示句）")
    p = ROOT / "tests" / "_artifacts" / "auto_prompt_bench.json"
    if not p.exists():
        print("  NOTE  沒有實測結果檔（只在開發機 tests/_artifacts）；跑 tools/auto_prompt_bench.py 產生")
        return
    r = json.loads(p.read_text(encoding="utf-8"))
    old, new = r["old_prompt"], r["new_no_prompt"]
    print(f"  NOTE  英文被寫成中文 {old['en_written_as_chinese']} → {new['en_written_as_chinese']} / {r['n_en']}；"
          f"中文字錯率 {old['zh_cer']:.1%} → {new['zh_cer']:.1%}（{r['n_zh']} 句，{r['model']} {r['device']}）")
    check("不帶提示句：英文被寫成中文是 0", new["en_written_as_chinese"] == 0, new)
    check("不帶提示句：中文字錯率沒有變差超過 1 個百分點", new["zh_cer"] <= old["zh_cer"] + 0.01, (old["zh_cer"], new["zh_cer"]))
    check("不帶提示句：中文句沒有被寫成別的語言、沒有變空白", new["zh_not_chinese"] <= old["zh_not_chinese"] and new["zh_empty"] <= old["zh_empty"], new)


def main() -> int:
    section_a()
    section_b()
    section_c()
    section_d()
    if OK:
        print("ALL_V3491_PASSED")
        return 0
    print("SOME_V3491_FAILED")
    return 1


if __name__ == "__main__":
    sys.exit(main())
