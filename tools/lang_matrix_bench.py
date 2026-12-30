"""3.23 多語言翻譯矩陣（文字）：日文／韓文來源、英文／日文／韓文目標，逐一走每種翻譯引擎，檢查譯文是不是目標語言、
數字有沒有留下、詞彙表有沒有照用（中文目標）或沒有夾雜中文譯法（其他目標），並記延遲。

執行：.\\.venv\\Scripts\\python.exe tools\\lang_matrix_bench.py [--engines packs,google,hymt,llm]
- packs：已下載的離線語言包（Argos，Hy-MT3 不啟動；NLLB 3.38.2 已移除）；google：免費線上 Google GTX；
  hymt：AI 離線翻譯（Hy-MT3）；llm：LM Studio 的 llama-3.2-taiwan-3b-instruct（使用者常駐的模型）。
- 句子是自己寫的會議句（不含任何人的資料）；結果寫 tests\\_artifacts\\lang_matrix.json。
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
OUT = ROOT / "tests" / "_artifacts" / "lang_matrix.json"

SENT = {
    "ja": [
        "皆さん、おはようございます。今日の会議を始めます。",
        "新しいファームウェアは来週の木曜日にリリースする予定です。",
        "ETAを確認して、RMAの報告書を金曜日までに送ってください。",
        "カメラの追跡機能に問題が3件あります。",
    ],
    "ko": [
        "여러분 안녕하세요, 오늘 회의를 시작하겠습니다.",
        "새 펌웨어는 다음 주 목요일에 출시할 예정입니다.",
        "ETA를 확인하고 RMA 보고서를 금요일까지 보내 주세요.",
        "카메라 추적 기능에 문제가 3건 있습니다.",
    ],
    "zh": [
        "大家早安，今天的會議現在開始。",
        "新的韌體預計下週四發布。",
        "請確認 ETA，並在星期五之前寄出 RMA 報告。",
        "攝影機追蹤功能目前有 3 個問題。",
    ],
    "en": [
        "Good morning everyone, let's start today's meeting.",
        "The new firmware is scheduled for release next Thursday.",
        "Please confirm the ETA and send the RMA report by Friday.",
        "There are 3 issues with the camera tracking feature.",
    ],
}
PAIRS = [("ja", "zh-TW"), ("ko", "zh-TW"), ("ja", "en"), ("ko", "en"), ("zh", "en"), ("en", "zh-TW"),
         ("en", "ja"), ("en", "ko"), ("zh", "ja"), ("zh", "ko"), ("ja", "ko"), ("ko", "ja")]
KANA = re.compile(r"[぀-ヿ]")
HANGUL = re.compile(r"[가-힯]")
HAN = re.compile(r"[一-鿿]")


def script_problem(out: str, dst: str) -> str:
    from app.zh_script import to_traditional_tw

    if not out.strip():
        return "empty"
    if dst == "zh-TW":
        if KANA.search(out) or HANGUL.search(out):
            return "kana/hangul in Chinese"
        if not HAN.search(out):
            return "no Chinese"
        if to_traditional_tw(out) != out:
            return "not Traditional"
    elif dst == "en":
        if HAN.search(out) or KANA.search(out) or HANGUL.search(out):
            return "CJK in English"
    elif dst == "ja":
        if not KANA.search(out):
            return "no kana"
        if HANGUL.search(out):
            return "hangul in Japanese"
    elif dst == "ko":
        if not HANGUL.search(out):
            return "no hangul"
        if KANA.search(out):
            return "kana in Korean"
    return ""


def term_problem(src: str, out: str, dst: str, glossary: dict) -> str:
    probs = []
    for k, v in glossary.items():
        if not re.search(rf"(?<![A-Za-z0-9]){re.escape(k)}(?![A-Za-z0-9])", src, re.IGNORECASE):
            continue
        if dst.startswith("zh"):
            if v not in out:
                probs.append(f"missing {v}")
        elif HAN.search(v) and v in out:
            probs.append(f"Chinese term {v} in {dst}")
        elif k.lower() not in out.lower() and not (dst == "ko" and k in out):
            probs.append(f"lost {k}")
    return "; ".join(probs)


def run_engine(name: str, glossary: dict, mgr) -> list[dict]:
    import app.config as cfg_mod
    from app.translator import LiveTranslator

    rows = []
    for src, dst in PAIRS:
        for auto in (False, True):
            if auto and src not in ("ja", "ko"):
                continue
            cfg = cfg_mod.AppConfig()
            cfg.glossary = dict(glossary)
            cfg.source_language = "auto" if auto else src
            cfg.target_language = dst
            cfg.smart_preview = False
            if name == "packs":
                cfg.translator_provider = "offline_nmt"
            elif name == "google":
                cfg.translator_provider = "google_gtx"
            elif name == "hymt":
                cfg.translator_provider = "auto_best"
            elif name == "llm":
                cfg.translator_provider = "lm_studio"
                cfg.translator_model = "llama-3.2-taiwan-3b-instruct"
            tr = LiveTranslator(cfg, offline_mgr=mgr)
            if name == "packs" and not mgr.can_translate(src if src != "zh" else "zh-TW", dst, SENT[src][0]):
                rows.append({"engine": name, "src": src, "dst": dst, "auto": auto, "skip": "no pack"})
                continue
            for s in SENT[src]:
                t0 = time.perf_counter()
                try:
                    out = tr.translate(s, detected_lang=src)
                    err = ""
                except Exception as exc:  # noqa: BLE001
                    out, err = "", f"{type(exc).__name__}: {exc}"[:160]
                ms = (time.perf_counter() - t0) * 1000
                label = tr.current_backend_label()
                row = {"engine": name, "src": src, "dst": dst, "auto": auto, "text": s, "out": out, "ms": round(ms),
                       "used": label, "error": err, "script": script_problem(out, dst) if not err else "error",
                       "number": "" if ("3" not in s or "3" in out or "三" in out or "세" in out) else "lost 3",
                       "terms": term_problem(s, out, dst, glossary) if out else ""}
                rows.append(row)
                bad = " | ".join(x for x in (row["script"], row["number"], row["terms"], err) if x)
                print(f"[{name}] {src}{'(auto)' if auto else ''}→{dst} {ms:5.0f}ms {'OK ' if not bad else 'BAD'} {out[:70]!r} {bad}",
                      flush=True)
            tr.close()
    return rows


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--engines", default="packs,google,hymt,llm")
    args = ap.parse_args()
    import os

    import app.config as cfg_mod
    import app.offline_nmt as onmt
    from app.offline_nmt import OfflineNmtManager

    onmt.OFFLINE_MODELS_DIR = Path(os.environ.get("LOCALAPPDATA", "")) / "TeamsLiveTranslator" / "offline_models"

    glossary = {"ETA": "預計時間（ETA）", "RMA": "RMA（退換貨授權）"}
    del cfg_mod
    mgr = OfflineNmtManager(onmt.OFFLINE_MODELS_DIR)
    all_rows = []
    for eng in args.engines.split(","):
        if eng == "hymt":
            mgr.hymt.start_async(threads=4)
            if not mgr.hymt.wait_ready(120):
                print("Hy-MT3 not ready; skipped")
                continue
        all_rows += run_engine(eng, glossary, mgr)
        if eng == "hymt":
            mgr.hymt_release()
    OUT.write_text(json.dumps(all_rows, ensure_ascii=False, indent=1), encoding="utf-8")
    bad = [r for r in all_rows if not r.get("skip") and any(r[k] for k in ("script", "number", "terms", "error"))]
    print(f"rows={len(all_rows)} bad={len(bad)} written {OUT}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
