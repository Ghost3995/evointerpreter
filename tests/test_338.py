"""v3.38 測試：雲端語音辨識也送提示句與詞彙表（問題清單 #63）。

選到雲端辨識時很多字會猜錯，本機反而準確。素材以影片居多，有人名和專有名詞。3.37 以前雲端請求什麼提示都沒帶，本機卻有「以下是繁體中文的會議內容。」＋詞彙表。
這裡用假的雲端服務（tests/seamless_rig.FakeStt，本機 HTTP，不連外、不用使用者的金鑰）看 App 真的送出去的請求。
量測（有配樂的影片片段、人名）在 tools/cloud_video_bench.py。

執行：.\\.venv\\Scripts\\python.exe tests\\test_338.py
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))
import quick_exit  # noqa: E402  直接結束行程，不跑 DLL 收尾
os.environ.setdefault("TLT_QUIET_NOTIFY", "1")

import numpy as np  # noqa: E402

OK = True
SR = 16000


def check(name, cond, detail=""):
    global OK
    if cond:
        print(f"  PASS  {name}")
    else:
        OK = False
        print(f"  FAIL  {name}  -> {str(detail)[:700]}")
    return bool(cond)


def _cloud_cfg(stt, **kw):
    from app.config import AppConfig

    cfg = AppConfig()
    cfg.asr_provider = "openai_compatible_stt"
    cfg.stt_base_url, cfg.stt_api_key, cfg.stt_model = stt.base_url, "k-" + "t" * 8, "whisper-large-v3-turbo"
    cfg.whisper_model, cfg.whisper_device, cfg.whisper_compute_type = "base", "cpu", "int8"
    cfg.source_language, cfg.target_language = "zh", "en"
    cfg.translator_base_url = "http://127.0.0.1:9/v1"  # 不碰這台真的 LM Studio
    cfg.glossary = {}
    for k, v in kw.items():
        setattr(cfg, k, v)
    return cfg


def _rec(audio, words=False):
    return {"text": "陳冠廷今天到了。", "language": "chinese",
            "segments": [{"text": "陳冠廷今天到了。", "no_speech_prob": 0.01, "avg_logprob": -0.2}]}


AUDIO = (np.random.default_rng(3).standard_normal(SR * 2) * 0.05).astype(np.float32)


def _ask(cfg, stt, is_final=True, want_words=False):
    from app import vad_asr as va

    asr = va.WhisperASR(cfg, on_status=lambda _m: None)
    asr.want_words = want_words
    n = len(stt.prompts)
    try:
        text = asr._transcribe_cloud(AUDIO, cfg, 2.0, is_final=is_final)[0]
    except va.CloudSttError as exc:
        text = f"ERR {exc}"
    return asr, text, stt.prompts[n:]


def section_a_prompt():
    print("[A] 雲端請求帶跟本機一樣的提示句與詞彙表（#63）")
    import seamless_rig as rig
    from app import vad_asr as va

    stt = rig.FakeStt(_rec)
    gl = {"陳冠廷": "Chen Guan-ting", "Kubernetes": "Kubernetes", "  ": "x", "誠品書店": "Eslite"}
    cfg = _cloud_cfg(stt, glossary=gl)
    asr, text, sent = _ask(cfg, stt)
    check("中文來源（目標英文）：定稿請求帶 prompt＝詞彙表在前、繁體提示句在後（跟本機 faster-whisper 的順序一樣）",
          sent == ["陳冠廷, Kubernetes, 誠品書店 以下是繁體中文的會議內容。"], sent)
    local = va.WhisperASR(cfg, on_status=lambda _m: None)
    same = f"{local._glossary_hotwords(cfg)} {local._build_initial_prompt(cfg)}"
    check("雲端送的就是本機的那一組（同一份詞彙表 hotwords、同一句提示句，空白的詞不送）", sent and sent[0] == same, (sent, same))
    check("拿到的文字照常", text == "陳冠廷今天到了。", text)
    _a, _t, sent_i = _ask(cfg, stt, is_final=False)
    check("暫時結果的請求也帶（人名在預覽裡也要對）", sent_i == sent, sent_i)

    _a, _t, sent_en = _ask(_cloud_cfg(stt, source_language="en", glossary={"Siobhan Nguyen": "", "Kubernetes": ""}), stt)
    check("英文來源：只送詞彙表，不送中文提示句（本機也不送）", sent_en == ["Siobhan Nguyen, Kubernetes"], sent_en)
    _a, _t, sent_none = _ask(_cloud_cfg(stt, source_language="en"), stt)
    check("英文來源、沒有詞彙表：不帶 prompt 欄位（跟 3.37 一樣）", sent_none == [None], sent_none)
    _a, _t, sent_cn = _ask(_cloud_cfg(stt, target_language="zh-CN", glossary={"陈冠廷": ""}), stt)
    check("目標簡中：不送繁體提示句（本機也不送），詞彙表照送", sent_cn == ["陈冠廷"], sent_cn)
    _a, _t, sent_auto = _ask(_cloud_cfg(stt, source_language="auto"), stt)
    # v3.49.1（#73）：自動偵測不再送繁體提示句（會把英文寫成中文），本機也不送；沒有詞彙表就不帶 prompt。
    check("來源自動偵測：不送繁體提示句（跟本機一樣，#73）", sent_auto == [None], sent_auto)

    many = {f"歐陽司徒范姜{i:02d}號專案名稱": "" for i in range(40)}
    asr_m, _t, sent_m = _ask(_cloud_cfg(stt, glossary=many), stt)
    p = sent_m[0] if sent_m else ""
    check("詞彙表很長：估計不超過服務的 prompt 上限（Groq／OpenAI 224 token），提示句一定留著",
          p.endswith("以下是繁體中文的會議內容。") and va.prompt_tokens(p) <= va.CLOUD_PROMPT_MAX_TOKENS
          and 0 < p.count("號專案名稱") <= 24, (len(p), va.prompt_tokens(p), p.count("號專案名稱")))
    check("詞彙表很長：放不下的從後面少放（前面的詞照順序）", p.startswith("歐陽司徒范姜00號專案名稱, 歐陽司徒范姜01號"), p[:60])

    old = va.CLOUD_PROMPT
    va.CLOUD_PROMPT = False
    try:
        _a, _t, sent_off = _ask(cfg, stt)
    finally:
        va.CLOUD_PROMPT = old
    check("CLOUD_PROMPT=False＝3.37 的送法（量測工具比較新舊用）", sent_off == [None], sent_off)


def section_b_rejected():
    print("[B] 服務不認得 prompt 欄位：拿掉再送，不算錯誤")
    import seamless_rig as rig
    from app import vad_asr as va

    strict = rig.FakeStt(_rec)
    strict.strict_prompt = True
    cfg = _cloud_cfg(strict, glossary={"陳冠廷": ""})
    asr = va.WhisperASR(cfg, on_status=lambda _m: None)
    try:
        text = asr._transcribe_cloud(AUDIO, cfg, 2.0, is_final=True)[0]
    except va.CloudSttError as exc:
        text = f"ERR {exc}"
    check("服務回 400：自動不帶 prompt 再送一次，照樣拿到文字", text == "陳冠廷今天到了。" and strict.prompts[-2:] == ["陳冠廷 以下是繁體中文的會議內容。", None],
          (text, strict.prompts))
    n = len(strict.prompts)
    asr._transcribe_cloud(AUDIO, cfg, 2.0, is_final=True)
    check("之後不再送（不會每一句都多打一次）", strict.prompts[n:] == [None], strict.prompts[n:])
    a3 = va.WhisperASR(cfg, on_status=lambda _m: None)
    t3, _l = a3.transcribe(AUDIO, is_final=True)  # 走完整的路（次數控制、冷卻都在這條路上）
    check("不會被當成金鑰或額度問題（沒有冷卻、狀態列沒有警告）",
          t3 == "陳冠廷今天到了。" and not a3._gate.cooling() and a3._gate.state()[0] == "", (t3, a3._gate.state()))

    both = rig.FakeStt(_rec)
    both.strict_prompt = True
    both.strict_words = True
    cfg_b = _cloud_cfg(both, glossary={"陳冠廷": ""})
    a4 = va.WhisperASR(cfg_b, on_status=lambda _m: None)
    a4.want_words = True
    try:
        t4 = a4._transcribe_cloud(AUDIO, cfg_b, 2.0, is_final=False)[0]
    except va.CloudSttError as exc:
        t4 = f"ERR {exc}"
    check("詞時間和 prompt 兩個都不認得：一個一個拿掉，最後照樣拿到文字", t4 == "陳冠廷今天到了。", (t4, both.prompts, both.word_asks))
    n = len(both.prompts)
    a4._transcribe_cloud(AUDIO, cfg_b, 2.0, is_final=False)
    check("兩個都記住：下一次一次就成功", len(both.prompts) - n == 1 and both.prompts[-1] is None, both.prompts[n:])


def section_d_prompt_trouble():
    print("[D] 帶 prompt 的結果被帶壞（卡在重複、念出詞彙表）：定稿不帶 prompt 再問一次、暫時結果不要")
    import seamless_rig as rig
    from app import vad_asr as va

    holder = {}

    def rec(audio, words=False):
        bad = holder["stt"].prompts[-1] is not None
        text = "陳冠, 請問我, 請問我, 請問我, 請問我, 請問我, 請問我, 請問我" if bad else "林芷萱今天到了。"
        return {"text": text, "language": "chinese",
                "segments": [{"text": text, "no_speech_prob": 0.01, "avg_logprob": -0.3, "compression_ratio": 2.9 if bad else 1.0}]}

    stt = rig.FakeStt(rec)
    holder["stt"] = stt
    cfg = _cloud_cfg(stt, glossary={"陳冠廷": "", "林芷萱": ""})
    asr = va.WhisperASR(cfg, on_status=lambda _m: None)
    sent0 = asr._gate.state()
    text = asr._transcribe_cloud(AUDIO, cfg, 2.0, is_final=True)[0]
    check("帶 prompt 的結果卡在重複：定稿不帶 prompt 再問一次，用那一次的結果",
          text == "林芷萱今天到了。" and stt.prompts[-2:] == ["陳冠廷, 林芷萱 以下是繁體中文的會議內容。", None], (text, stt.prompts))
    check("多問的那一次記進原因統計", asr.cloud_prompt_retries.get("loop") == 1, asr.cloud_prompt_retries)
    n = len(stt.prompts)
    t_i = asr._transcribe_cloud(AUDIO, cfg, 2.0, is_final=False)[0]
    check("暫時結果被帶壞：這次不顯示、不多花一次請求", t_i == "" and len(stt.prompts) - n == 1, (t_i, stt.prompts[n:]))
    n = len(stt.prompts)
    asr._transcribe_cloud(AUDIO, cfg, 2.0, is_final=True)
    check("下一句照樣先帶 prompt（只有那一句不帶）", stt.prompts[n] is not None, stt.prompts[n:])
    del sent0

    tr = va.cloud_prompt_trouble
    tail = "以下是繁體中文的會議內容。"
    keys = ["陳冠廷", "林芷萱"]
    check("一般句子不算被帶壞（中文、英文、有人名、真的講三次「對」）",
          not any(tr(t, None, keys, tail) for t in ("陳冠廷昨天在高雄巨蛋開了一場演唱會，現場來了四萬多人。",
                                                    "Please ask Raghav Krishnamurthy to send the Kubernetes logs.",
                                                    "對對對，對啊，你說得對。", "No, no, no, I said no.")))
    check("卡在重複、念出詞彙表、念出提示句、字幕組字樣、帶詞彙表時冒出謝謝：都算",
          [tr(t, None, keys, tail) for t in ("請請請請請請請請請請請請請請請請請請請請", "海浪輕輕拍打著沙灘, 西芷萱, 西芷萱, 西芷萱",
                                              "陳冠廷, 林芷萱", "以下是繁體中文的會議內容", "字幕由某某提供", "謝謝大家")]
          == ["loop", "loop", "echo", "echo", "credit", "thanks"],
          [tr(t, None, keys, tail) for t in ("請請請請請請請請請請請請請請請請請請請請", "海浪輕輕拍打著沙灘, 西芷萱, 西芷萱, 西芷萱",
                                              "陳冠廷, 林芷萱", "以下是繁體中文的會議內容", "字幕由某某提供", "謝謝大家")])
    check("服務給的每段壓縮比太高也算（OpenAI Whisper 自己的判斷）", tr("正常的一句話。", [{"compression_ratio": 3.1}], keys, tail) == "loop")


def section_c_registry():
    print("[C] 問題清單 #63")
    import test_bug_registry as reg

    row = [r for r in reg.BUGS if r[0] == 63]
    check("#63 已修好、有擋住它的測試", row and row[0][-1] == "fixed" and row[0][5], row)
    src = (ROOT / "tools" / "cloud_video_bench.py").read_text(encoding="utf-8")
    check("量測工具在（有配樂的影片片段、人名、新舊送法、本機）", all(k in src for k in ("配樂", "CLOUD_PROMPT", "FakeCloud", "本機（App）")))


def main():
    for section in (section_a_prompt, section_b_rejected, section_d_prompt_trouble, section_c_registry):
        try:
            section()
        except Exception as exc:  # 一段壞掉不要讓後面的都沒跑
            import traceback

            traceback.print_exc()
            check(f"{section.__name__} 跑得完", False, repr(exc))
    print("ALL_V338_PASSED" if OK else "V338_FAILED")
    sys.stdout.flush()
    quick_exit.end_process(0 if OK else 1)


if __name__ == "__main__":
    sys.exit(main())
