"""v3.22 公開前健檢：API 金鑰在 config.json 裡用 Windows DPAPI 加密保存。

執行：.\\.venv\\Scripts\\python.exe tests\\test_secrets_dpapi.py
- 存檔：stt_api_key／translator_api_key 寫成 "dpapi:<base64>"，檔案裡找不到明文。
- 載入：解回原本的金鑰；舊版的明文設定載入後自動改存成加密（不用使用者重填）。
- 解不開（換電腦、換 Windows 帳號、檔案被改壞）：金鑰當作沒設定，其他設定照常。
- 空金鑰維持空字串；protect／unprotect 來回一致，同一把金鑰每次加密結果不同（DPAPI 加鹽）。
"""
from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import app.config as cfg_mod  # noqa: E402

ok = True
STT_KEY = "sk-test-0123456789abcdefSTT"
MT_KEY = "gsk_test_ABCDEFGHIJKLMNOP_MT"


def check(name, cond, detail=""):
    global ok
    print(("  PASS  " if cond else "  FAIL  ") + name + ("" if cond else f"  -> {str(detail)[:300]}"))
    ok &= bool(cond)


def use_dir(d: Path) -> Path:
    cfg_mod.USER_DATA_DIR = d
    cfg_mod.CONFIG_PATH = d / "config.json"
    return cfg_mod.CONFIG_PATH


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="tlt_dpapi_"))

    print("[1] protect / unprotect")
    enc = cfg_mod.protect_secret(STT_KEY)
    check("加密後有 dpapi: 前綴", enc.startswith(cfg_mod.DPAPI_PREFIX), enc[:20])
    check("加密後看不到明文", STT_KEY not in enc)
    check("解回原文", cfg_mod.unprotect_secret(enc) == (STT_KEY, False), cfg_mod.unprotect_secret(enc))
    check("每次加密結果不同（有加鹽）", cfg_mod.protect_secret(STT_KEY) != enc)
    check("已加密的不重複加密", cfg_mod.protect_secret(enc) == enc)
    check("空字串維持空", cfg_mod.protect_secret("") == "" and cfg_mod.unprotect_secret("") == ("", False))
    check("明文回報是明文", cfg_mod.unprotect_secret("plain") == ("plain", True))
    check("壞掉的 dpapi 值 → 空、不丟例外", cfg_mod.unprotect_secret("dpapi:AAAAbroken==") == ("", False))
    check("非字串 → 空", cfg_mod.unprotect_secret(None) == ("", False))  # type: ignore[arg-type]

    print("[2] 存檔不寫明文、載入解回")
    path = use_dir(tmp / "a")
    path.parent.mkdir(parents=True, exist_ok=True)
    cfg = cfg_mod.AppConfig()
    cfg.stt_api_key = STT_KEY
    cfg.translator_api_key = MT_KEY
    cfg.save()
    raw = path.read_text(encoding="utf-8")
    data = json.loads(raw)
    check("config.json 沒有 STT 金鑰明文", STT_KEY not in raw)
    check("config.json 沒有翻譯金鑰明文", MT_KEY not in raw)
    check("兩個欄位都是 dpapi:", all(str(data[f]).startswith("dpapi:") for f in cfg_mod.SECRET_FIELDS), {f: str(data[f])[:12] for f in cfg_mod.SECRET_FIELDS})
    check("存檔不改記憶體裡的值", cfg.stt_api_key == STT_KEY and cfg.translator_api_key == MT_KEY)
    back = cfg_mod.AppConfig.load()
    check("載入解回 STT 金鑰", back.stt_api_key == STT_KEY, back.stt_api_key[:8])
    check("載入解回翻譯金鑰", back.translator_api_key == MT_KEY, back.translator_api_key[:8])

    print("[3] 舊版明文自動轉換")
    path = use_dir(tmp / "b")
    path.parent.mkdir(parents=True, exist_ok=True)
    legacy = {"stt_api_key": STT_KEY, "translator_api_key": MT_KEY, "vad_silence_ms": 610,
              "translator_base_url": "https://llm.example.com/v1"}  # v4.0.3：gsk_ 金鑰配本機網址會收回 Groq 那一家（test_403 C）
    path.write_text(json.dumps(legacy), encoding="utf-8")
    back = cfg_mod.AppConfig.load()
    raw = path.read_text(encoding="utf-8")
    check("舊明文載入後金鑰可用", back.stt_api_key == STT_KEY and back.translator_api_key == MT_KEY)
    check("檔案改存成加密（明文消失）", STT_KEY not in raw and MT_KEY not in raw and "dpapi:" in raw)
    check("其他設定沒變", back.vad_silence_ms == 610, back.vad_silence_ms)
    again = cfg_mod.AppConfig.load()
    check("再載入一次照樣解得開", again.stt_api_key == STT_KEY)

    print("[4] 解不開的金鑰（別台電腦加密的）")
    path = use_dir(tmp / "c")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"stt_api_key": "dpapi:bm90LWZyb20tdGhpcy1tYWNoaW5l", "translator_api_key": "", "vad_silence_ms": 620}), encoding="utf-8")
    back = cfg_mod.AppConfig.load()
    check("解不開 → 金鑰空白", back.stt_api_key == "", back.stt_api_key)
    check("其他設定照常載入", back.vad_silence_ms == 620, back.vad_silence_ms)
    check("空翻譯金鑰維持空", back.translator_api_key == "")

    print("[5] 空金鑰存檔")
    path = use_dir(tmp / "d")
    path.parent.mkdir(parents=True, exist_ok=True)
    cfg = cfg_mod.AppConfig()
    cfg.save()
    data = json.loads(path.read_text(encoding="utf-8"))
    check("空金鑰存成空字串（不是 dpapi:）", all(data.get(f, "") == "" for f in cfg_mod.SECRET_FIELDS), {f: data.get(f) for f in cfg_mod.SECRET_FIELDS})

    print("ALL_DPAPI_CHECKS_PASSED" if ok else "DPAPI_CHECKS_FAILED")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
