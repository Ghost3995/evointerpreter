"""v3.14 聰明預翻譯＋白字／橘字分開送（不需要模型、不需要畫面）。

使用者需求：講到一半已經是完整句子時就要看到橘色的預翻譯，直到白色的完整翻譯出來；
一句之內看得到前半段翻好的白字，後面等待翻譯的橘字。
A. progressive：`preview_source()` 只在尾段多了完整子句（或沒有標點但很長）時回傳；`preview_valid()`；
   句末標點連續兩次相同就定稿（`commit_sentence_end`），逗號仍要等後面有內容。
B. 引擎判斷：AI 離線／離線包／本機 LLM／免費線上＝開；付費雲端 API＝關；勾「未停頓也預覽翻譯」時走舊模式。
C. 真實管線（假 ASR、假翻譯器，真的翻譯執行緒）：
   - 子句講完先出現橘字（pending），白字（translation）只放已定稿的段落；
   - 同一個子句只預翻譯一次（不會每次辨識結果都送翻譯）；
   - 句末標點穩定兩次後變白字、橘字收掉；final 後整句白字。

執行：.\\.venv\\Scripts\\python.exe tests\\test_smart_preview.py
"""
import sys
import threading
import time
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app.config import AppConfig  # noqa: E402
from app.progressive import ProgressiveCommitter  # noqa: E402

OK = True


def check(name, cond, detail=""):
    global OK
    OK &= bool(cond)
    print(f"  {'PASS' if cond else 'FAIL'}  {name}{('  -> ' + str(detail)[:300]) if detail and not cond else ''}", flush=True)


def section_progressive():
    print("A. progressive")
    p = ProgressiveCommitter()
    if not hasattr(p, "preview_source"):
        check("ProgressiveCommitter.preview_source 存在", False)
        return
    check("沒有標點的短句不預翻譯", p.preview_source(1, "Good morning to everyone") == "")
    src = p.preview_source(1, "Good morning to everyone, thank you for")
    check("尾段出現完整子句（≥4 詞）時回傳到標點為止", src == "Good morning to everyone,", src)
    check("同一個子句不再回傳", p.preview_source(1, "Good morning to everyone, thank you for joining", src) == "")
    src2 = p.preview_source(1, "Good morning to everyone, thank you for joining today. And", src)
    check("又多一個子句時回傳新的範圍", src2 == "Good morning to everyone, thank you for joining today.", src2)
    long_text = "so what we really need to do now is to check every single sample"
    src3 = p.preview_source(2, long_text)
    check("沒有標點但很長（≥10 詞）也預翻譯", src3 == long_text, src3)
    check("沒有標點時要再長 5 個詞才重新預翻譯", p.preview_source(2, long_text + " we have", src3) == "")
    check("再長 5 個詞以上重新預翻譯", p.preview_source(2, long_text + " we have in the lab today", src3) != "")
    check("中文子句", p.preview_source(3, "大家早安，謝謝各位今天來參加會議，希望") == "大家早安，謝謝各位今天來參加會議，")

    check("preview_valid：尾段仍以那段開頭", p.preview_valid(4, "Good morning to everyone,", "Good morning to everyone, thank you"))
    check("preview_valid：被改寫就失效", not p.preview_valid(4, "Good morning to everyone,", "Good evening everyone, thank you"))

    p = ProgressiveCommitter(commit_sentence_end=True)
    p.on_interim(5, "The new build is ready for testing.")
    out = p.on_interim(5, "The new build is ready for testing.")
    check("句末句號連續兩次相同就定稿", out == ["The new build is ready for testing."], out)
    check("定稿後之前的預翻譯失效（橘字收掉）", not p.preview_valid(5, "The new build is ready for testing.", "The new build is ready for testing."))
    p = ProgressiveCommitter(commit_sentence_end=True)
    p.on_interim(6, "The new build is ready,")
    check("逗號結尾仍不定稿", p.on_interim(6, "The new build is ready,") == [])
    p = ProgressiveCommitter(commit_sentence_end=True)
    p.on_interim(7, "It is ready.")
    check("太短的句子不定稿", p.on_interim(7, "It is ready.") == [])
    p = ProgressiveCommitter()
    p.on_interim(8, "The new build is ready for testing.")
    check("關閉時維持舊規則（句尾標點不定稿）", p.on_interim(8, "The new build is ready for testing.") == [])


def section_engines():
    print("B. 引擎判斷")
    try:
        from app.translator import is_free_translation
        from app.pipeline import TranslationPipeline
    except ImportError as exc:
        check("is_free_translation 存在", False, exc)
        return
    on = TranslationPipeline._smart_preview_on
    for prov in ("auto_best", "offline_nmt", "lm_studio", "ollama", "free_builtin", "google_gtx"):
        check(f"{prov}：預設開", on(AppConfig(translator_provider=prov)))
    for prov in ("openai", "gemini", "deepseek", "groq", "mistral"):
        check(f"{prov}（付費雲端）：預設關", not on(AppConfig(translator_provider=prov)))
    check("custom 本機網址：開", is_free_translation(AppConfig(translator_provider="custom", translator_base_url="http://localhost:8080/v1")))
    check("custom 雲端網址：關", not is_free_translation(AppConfig(translator_provider="custom", translator_base_url="https://api.example.com/v1")))
    check("關閉開關", not on(AppConfig(translator_provider="auto_best", smart_preview=False)))
    check("勾了「未停頓也預覽翻譯」走舊模式", not on(AppConfig(translator_provider="auto_best", translate_interim=True)))


class FakeTranslator:
    def __init__(self):
        self.calls = []
        self.lock = threading.Lock()

    def translate(self, text, detected_lang="auto", is_interim=False):
        with self.lock:
            self.calls.append((text, is_interim))
        time.sleep(0.05)
        return "〈" + text + "〉"

    def cfg_target_language(self):
        return "zh-TW"

    def current_backend_label(self):
        return "fake"


def section_pipeline():
    print("C. 真實管線（假 ASR、假翻譯器）")
    from PySide6.QtCore import QCoreApplication

    QCoreApplication.instance() or QCoreApplication([])
    from app import pipeline as pl
    from app.vad_asr import SegmentedEvent

    cfg = AppConfig(translator_provider="auto_best", progressive_commit=True, translate_interim=False, target_language="zh-TW")
    pipe = pl.TranslationPipeline(cfg)
    fake = FakeTranslator()
    pipe._translator = fake
    script = {"text": ""}
    pipe._asr.transcribe = lambda audio, is_final=False, language=None, voiced_s=-1.0: (script["text"], "en")
    pipe._resolve_speaker = lambda ev, text, commit=True: ("spk_1", "A", "#fff")
    got = []
    pipe.subtitle_ready.connect(lambda it: got.append(it))
    pipe._stop_event.clear()
    threads = [threading.Thread(target=pipe._final_translator_worker, daemon=True),
               threading.Thread(target=pipe._interim_translator_worker, daemon=True)]
    for t in threads:
        t.start()

    def say(text, final=False, wait=0.4):
        script["text"] = text
        pipe._handle_event("peer", SegmentedEvent(1, np.zeros(1600, np.float32), final, 0.0, 1.0), False, False)
        end = time.time() + wait  # 翻譯執行緒的 signal 排進主執行緒事件迴圈
        while time.time() < end:
            QCoreApplication.processEvents()
            time.sleep(0.01)

    def last():
        live = [g for g in got if g.utterance_id == 1]
        return live[-1] if live else None

    try:
        say("Good morning to everyone")
        check("短句只有原文，沒有譯文", last() is not None and last().translation == "" and last().pending == "",
              last() and (last().translation, last().pending))
        say("Good morning to everyone, thank you for")
        it = last()
        check("子句講完先出現橘字預翻譯", it and it.pending == "〈Good morning to everyone,〉" and it.translation == "", it and (it.translation, it.pending))
        n_preview = sum(1 for c in fake.calls if c[1])
        say("Good morning to everyone, thank you for joining")
        say("Good morning to everyone, thank you for joining us")
        it = last()
        check("同一個子句只預翻譯一次", sum(1 for c in fake.calls if c[1]) == n_preview, fake.calls)
        check("那個子句定稿後變白字、橘字收掉（不重複顯示）", it and it.translation == "〈Good morning to everyone,〉" and it.pending == "",
              it and (it.translation, it.pending))
        say("Good morning to everyone, thank you for joining us today.")
        it = last()
        check("同一句裡前半段白字、後半段橘字", it and it.translation == "〈Good morning to everyone,〉" and it.pending == "〈thank you for joining us today.〉",
              it and (it.translation, it.pending))
        say("Good morning to everyone, thank you for joining us today.", wait=0.6)
        it = last()
        check("句末標點穩定兩次後變白字", it and "joining us today." in it.translation and not it.is_final, it and (it.translation, it.pending))
        check("一句之內白字＝已定稿段落，橘字不重複白字", it and (it.pending == "" or "today" not in it.pending), it and (it.translation, it.pending))
        say("Good morning to everyone, thank you for joining us today. Next", wait=0.4)
        say("Good morning to everyone, thank you for joining us today. Next, the build", final=True, wait=0.8)
        it = last()
        check("final 後整句白字、沒有橘字", it and it.is_final and it.pending == "" and "Next, the build" in it.translation, it and (it.translation, it.pending, it.is_final))
    finally:
        pipe._stop_event.set()
        pipe._interim_event.set()
        for t in threads:
            t.join(timeout=2)


def main():
    section_progressive()
    section_engines()
    section_pipeline()
    print("ALL_SMART_PREVIEW_PASSED" if OK else "SMART_PREVIEW_FAILED")
    return 0 if OK else 1


if __name__ == "__main__":
    sys.exit(main())
