from __future__ import annotations

import hashlib
import json
import re
import shutil
import struct
import threading
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

import httpx

from . import bidi, cuda_pack, igpu_asr, local_mt, pack_switch, perf, term_dicts, voice_out
from .config import OFFLINE_MODELS_DIR
from .diagnostics import get_logger
from .zh_script import to_traditional_tw

_log = get_logger("tlt.offline_nmt")

_CJK_CHAR_RE = re.compile(r"[\u4e00-\u9fff\u3040-\u30ff\uac00-\ud7af]")
_CJK_SPACE_RE = re.compile(
    r"(?<=[\u4e00-\u9fff\u3040-\u30ff\uac00-\ud7af])\s+(?=[\u4e00-\u9fff\u3040-\u30ff\uac00-\ud7af])"
)
_CJK_PUNCT_SPACE_RE = re.compile(r"\s*([，。！？；：、（）「」『』])\s*")


class OfflinePackMissingError(RuntimeError):
    """所選語言尚未下載對應的離線翻譯包。"""


@dataclass(frozen=True)
class OfflinePackSpec:
    pack_id: str
    title: str
    src_code: str  # "zh-TW"->"zt", "zh-CN"->"zh", "*" = all languages
    dst_code: str
    size_mb: float
    kind: str  # "argos" | "hymt" | "voice" | "dict" | "asr" | "cuda"（"nllb" 3.38.2 拿掉，見 RETIRED_PACKS）
    url: str
    note: str = ""


OFFLINE_PACK_CATALOG: Tuple[OfflinePackSpec, ...] = (
    # v4.0：3.x 包在安裝檔裡的 CUDA 程式庫。只有 NVIDIA 顯示卡的電腦列出來；使用者按了才下載（鐵則 U27）
    OfflinePackSpec(
        cuda_pack.PACK_ID,
        "⚡ NVIDIA 顯示卡加速",
        "*",
        "*",
        cuda_pack.CudaPack.download_mb(),
        "cuda",
        "",
        "有 NVIDIA 顯示卡的電腦：語音辨識和 AI 離線翻譯改用顯示卡跑，又快又準；沒下載時用 CPU。裝好約佔 824 MB",
    ),
    # v3.10：AI 離線翻譯（大小依電腦而定：有 NVIDIA 顯卡含 CUDA 推論程式，否則 CPU 版；list_packs 會顯示實際大小）
    OfflinePackSpec(
        local_mt.HYMT_PACK_ID,
        "🧠 AI 高品質離線翻譯（Hy-MT3）",
        "*",
        "*",
        round(local_mt.HymtEngine.download_mb("cuda"), 1),
        "hymt",
        "",
        "全語言互譯，品質勝過 Google 翻譯；有 NVIDIA 顯卡每句約 0.2 秒",
    ),
    # v3.47：7B 高品質版（使用者按了才下載，U27）。要先裝上面那包的 CUDA 版；按開始時剩餘顯存 ≥ 6.79 GB 才用
    OfflinePackSpec(
        local_mt.HYMT7B_PACK_ID,
        "🧠 AI 離線翻譯・7B 高品質（NVIDIA 顯示卡）",
        "*",
        "*",
        round(local_mt.MODEL_7B.size / (1024 * 1024), 1),
        "hymt7b",
        "",
        "要先裝上面那包。翻譯更好（盲測 26:5），每句約 0.3 秒；按開始時顯示卡剩 6.8 GB 以上才用，不夠就照用上面那包",
    ),
    # v3.21：念給對方聽的英文語音（Kokoro）。不是翻譯包，但下載／刪除跟大家放在同一個清單
    OfflinePackSpec(
        voice_out.VOICE_PACK_ID,
        "🔊 念給對方聽（英文語音）",
        "*",
        "*",
        round(voice_out.VoicePack.download_mb(), 1),
        "voice",
        "",
        "雙向對話時把我說的話用英文念進 Teams（本機 Kokoro 語音，不上網）",
    ),
    # v3.29：內顯語音辨識加速包。不是翻譯包；不放進安裝檔，使用者按了才下載（鐵則 U27）
    OfflinePackSpec(
        igpu_asr.PACK_ID,
        "⚡ 內顯語音辨識加速（省 CPU）",
        "*",
        "*",
        igpu_asr.IgpuPack.download_mb(igpu_asr.PACK_ID),
        "asr",
        "",
        "沒有 NVIDIA 顯示卡的電腦：語音辨識改用內顯（或 AMD／Intel 顯示卡）跑，CPU 空出來做別的事；"
        "不能用時自動改回 CPU。裝好後到設定把「推理裝置」選「內顯」",
    ),
    OfflinePackSpec(
        igpu_asr.SMALL_PACK_ID,
        "⚡ 內顯語音辨識：small 模型（更準）",
        "*",
        "*",
        igpu_asr.IgpuPack.download_mb(igpu_asr.SMALL_PACK_ID),
        "asr",
        "",
        "要先裝上面那一包。中文錯字率約少一半，每句慢約 0.7 秒；設定的語音模型選 small 以上時使用",
    ),
    # v3.26：加專有名詞時查譯名用的本機辭典。不是翻譯包；不放進安裝檔，使用者按了才下載，下載後在本機建索引
    OfflinePackSpec(
        term_dicts.NAER_PACK_ID,
        "📖 辭典：國教院學術名詞（英中對照）",
        "*",
        "*",
        term_dicts.DictPack.download_mb(term_dicts.NAER_PACK_ID),
        "dict",
        "",
        "加專有名詞時不連網查台灣用語譯名（129 個領域、約 129 萬筆）；國家教育研究院，政府資料開放授權；裝好約佔 73 MB",
    ),
    OfflinePackSpec(
        term_dicts.CEDICT_PACK_ID,
        "📖 辭典：CC-CEDICT（中英對照）",
        "*",
        "*",
        term_dicts.DictPack.download_mb(term_dicts.CEDICT_PACK_ID),
        "dict",
        "",
        "加專有名詞時不連網查中英對照（約 12 萬筆）；CC BY-SA 4.0；裝好約佔 21 MB",
    ),
    OfflinePackSpec("en_zt", "英文 → 繁體中文", "en", "zt", 67.5, "argos", "https://argos-net.com/v1/translate-en_zt-1_9.argosmodel", "常用必備（最精巧快速）"),
    OfflinePackSpec("zt_en", "繁體中文 → 英文", "zt", "en", 71.0, "argos", "https://argos-net.com/v1/translate-zt_en-1_9.argosmodel", "中翻英開會／雙向對話"),
    OfflinePackSpec("ja_en", "日文 → 英文", "ja", "en", 111.7, "argos", "https://argos-net.com/v1/translate-ja_en-1_1.argosmodel", "搭配「英→繁中」即可日翻繁中"),
    OfflinePackSpec("ko_en", "韓文 → 英文", "ko", "en", 113.3, "argos", "https://argos-net.com/v1/translate-ko_en-1_1.argosmodel", "搭配「英→繁中」即可韓翻繁中"),
    OfflinePackSpec("en_ja", "英文 → 日文", "en", "ja", 114.9, "argos", "https://argos-net.com/v1/translate-en_ja-1_1.argosmodel", "英日／中轉英轉日"),
    OfflinePackSpec("en_ko", "英文 → 韓文", "en", "ko", 115.2, "argos", "https://argos-net.com/v1/translate-en_ko-1_1.argosmodel", "英韓／中轉英轉韓"),
    OfflinePackSpec("zh_en", "簡體中文 → 英文", "zh", "en", 71.0, "argos", "https://argos-net.com/v1/translate-zh_en-1_9.argosmodel", "簡體中文來源專用"),
    OfflinePackSpec("en_zh", "英文 → 簡體中文", "en", "zh", 67.5, "argos", "https://argos-net.com/v1/translate-en_zh-1_9.argosmodel", "目標選簡中專用"),
    OfflinePackSpec("de_en", "德文 → 英文", "de", "en", 143.5, "argos", "https://argos-net.com/v1/translate-de_en-1_3.argosmodel", "搭配「英→繁中」即德翻繁中"),
    OfflinePackSpec("en_de", "英文 → 德文", "en", "de", 143.5, "argos", "https://argos-net.com/v1/translate-en_de-1_3.argosmodel", ""),
    OfflinePackSpec("fr_en", "法文 → 英文", "fr", "en", 63.5, "argos", "https://argos-net.com/v1/translate-fr_en-1_9.argosmodel", "搭配「英→繁中」即法翻繁中"),
    OfflinePackSpec("en_fr", "英文 → 法文", "en", "fr", 62.4, "argos", "https://argos-net.com/v1/translate-en_fr-1_9.argosmodel", ""),
    OfflinePackSpec("es_en", "西班牙文 → 英文", "es", "en", 272.0, "argos", "https://argos-net.com/v1/translate-es_en-1_9.argosmodel", "搭配「英→繁中」即西翻繁中"),
    OfflinePackSpec("en_es", "英文 → 西班牙文", "en", "es", 83.4, "argos", "https://argos-net.com/v1/translate-en_es-1_0.argosmodel", ""),
    OfflinePackSpec("vi_en", "越南文 → 英文", "vi", "en", 62.8, "argos", "https://argos-net.com/v1/translate-vi_en-1_9.argosmodel", "搭配「英→繁中」即越翻繁中"),
    OfflinePackSpec("en_vi", "英文 → 越南文", "en", "vi", 64.6, "argos", "https://argos-net.com/v1/translate-en_vi-1_9.argosmodel", ""),
    OfflinePackSpec("th_en", "泰文 → 英文", "th", "en", 68.4, "argos", "https://argos-net.com/v1/translate-th_en-1_9.argosmodel", "搭配「英→繁中」即泰翻繁中"),
    OfflinePackSpec("en_th", "英文 → 泰文", "en", "th", 63.9, "argos", "https://argos-net.com/v1/translate-en_th-1_9.argosmodel", ""),
    OfflinePackSpec("id_en", "印尼文 → 英文", "id", "en", 65.5, "argos", "https://argos-net.com/v1/translate-id_en-1_9.argosmodel", "搭配「英→繁中」即印翻繁中"),
    OfflinePackSpec("en_id", "英文 → 印尼文", "en", "id", 64.9, "argos", "https://argos-net.com/v1/translate-en_id-1_9.argosmodel", ""),
    OfflinePackSpec("pt_en", "葡萄牙文 → 英文", "pt", "en", 66.2, "argos", "https://argos-net.com/v1/translate-pt_en-1_9.argosmodel", ""),
    OfflinePackSpec("en_pt", "英文 → 葡萄牙文", "en", "pt", 63.1, "argos", "https://argos-net.com/v1/translate-en_pt-1_9.argosmodel", ""),
    OfflinePackSpec("it_en", "義大利文 → 英文", "it", "en", 83.2, "argos", "https://argos-net.com/v1/translate-it_en-1_0.argosmodel", ""),
    OfflinePackSpec("en_it", "英文 → 義大利文", "en", "it", 83.6, "argos", "https://argos-net.com/v1/translate-en_it-1_0.argosmodel", ""),
    OfflinePackSpec("ru_en", "俄文 → 英文", "ru", "en", 149.0, "argos", "https://argos-net.com/v1/translate-ru_en-1_9.argosmodel", ""),
    OfflinePackSpec("en_ru", "英文 → 俄文", "en", "ru", 186.7, "argos", "https://argos-net.com/v1/translate-en_ru-1_9.argosmodel", ""),
    OfflinePackSpec("ar_en", "阿拉伯文 → 英文", "ar", "en", 78.1, "argos", "https://argos-net.com/v1/translate-ar_en-1_0.argosmodel", "搭配「英→繁中」即阿翻繁中"),
    OfflinePackSpec("en_ar", "英文 → 阿拉伯文", "en", "ar", 84.4, "argos", "https://argos-net.com/v1/translate-en_ar-1_0.argosmodel", ""),
)

_PACK_BY_ID: Dict[str, OfflinePackSpec] = {p.pack_id: p for p in OFFLINE_PACK_CATALOG}

# v3.38.2：NLLB-200 是 CC-BY-NC（不能商用），涵蓋的語言 Hy-MT3 都有。
# 不再提供下載、不再用來翻譯；已經下載的人在 📦 清單看到「已停止支援」＋刪除鈕，使用者點了才刪（不自動刪使用者的檔案）。
RETIRED_PACKS: Dict[str, str] = {
    "nllb_200_int8": "🌐 全語言萬用離線直譯包 (NLLB-200 600M INT8)",
}
RETIRED_STATUS = "⛔ 已停止支援"
RETIRED_NOTE = "已停止支援：不會再用來翻譯，可以刪除釋放磁碟空間"


class PackIntegrityError(RuntimeError):
    """下載內容與官方資料不符（截斷、損毀或被竄改）。"""


def file_digest(path: Path, algo: str) -> str:
    """algo = "sha256" 或 "git_sha1"（git blob：sha1(b"blob <size>\0" + 內容)）。"""
    if algo == "sha256":
        h = hashlib.sha256()
    elif algo == "git_sha1":
        h = hashlib.sha1()
        h.update(b"blob %d\0" % path.stat().st_size)
    else:
        raise ValueError(algo)
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def verify_file(path: Path, size: int, algo: str, digest: str) -> None:
    got_size = path.stat().st_size
    if got_size != size:
        raise PackIntegrityError(f"{path.name} 大小不符（{got_size} ≠ {size}）")
    got = file_digest(path, algo)
    if got != digest:
        raise PackIntegrityError(f"{path.name} 檢查碼不符")


def verify_argos_archive(arc_path: Path, expected_len: int, spec: "OfflinePackSpec") -> None:
    """Argos 官方索引沒有提供檢查碼，只能驗：長度＝伺服器宣告、ZIP 每個成員 CRC、套件 metadata 語言對相符。"""
    got = arc_path.stat().st_size
    if expected_len and got != expected_len:
        raise PackIntegrityError(f"下載不完整（{got} ≠ {expected_len} bytes）")
    try:
        with zipfile.ZipFile(arc_path, "r") as zf:
            bad = zf.testzip()
            if bad is not None:
                raise PackIntegrityError(f"語言包損毀（{bad}）")
            metas = [n for n in zf.namelist() if n.endswith("metadata.json") and n.count("/") <= 1]
            if not metas:
                raise PackIntegrityError("語言包缺少 metadata.json")
            meta = json.loads(zf.read(metas[0]).decode("utf-8"))
    except zipfile.BadZipFile as exc:
        raise PackIntegrityError(f"語言包不是有效的 ZIP（{exc}）") from exc
    if meta.get("from_code") != spec.src_code or meta.get("to_code") != spec.dst_code:
        raise PackIntegrityError(f"語言包內容不符（{meta.get('from_code')}→{meta.get('to_code')}）")

HYMT_LABEL = "AI 離線翻譯 (Hy-MT3)"
HYMT_OFF_MESSAGE = "AI 離線翻譯停用中，請點工具列「📦 離線包」按「啟用」"
_HAS_NVIDIA: Optional[bool] = None


def has_nvidia() -> bool:
    """是否有 NVIDIA 顯卡（nvidia-smi 子行程，結果快取；決定 AI 離線翻譯下載 CUDA 版或 CPU 版）。"""
    global _HAS_NVIDIA
    if _HAS_NVIDIA is None:
        try:
            _HAS_NVIDIA = perf.detect_hardware().has_nvidia
        except Exception:
            _HAS_NVIDIA = False
    return _HAS_NVIDIA


def hymt_runtime_for_this_pc() -> str:
    return local_mt.pick_runtime(has_nvidia())


def hymt_download_mb() -> float:
    return round(local_mt.HymtEngine.download_mb(hymt_runtime_for_this_pc()), 1)

def pack_title(pack_id: str) -> str:
    """離線包清單上顯示的名稱（例 en_zt → 英文 → 繁體中文）；不在清單上就用代號。"""
    spec = _PACK_BY_ID.get(pack_id)
    if spec is None and pack_id in RETIRED_PACKS:
        return RETIRED_PACKS[pack_id]
    return spec.title if spec else pack_id


_VRAM_HINTS = ("out of memory", "cudamalloc", "failed to allocate", "unable to allocate", "記憶體不足", "insufficient memory")


def _short_reason(detail: str) -> str:
    low = (detail or "").lower()
    if any(h in low for h in _VRAM_HINTS):
        return "顯示卡記憶體不足，可能被其他程式佔用"
    head = (detail or "").split("：")[0].strip()
    return head[:60] or "原因不明"


def _to_argos_code(code: str, text_hint: str = "") -> str:
    c = (code or "auto").strip()
    if c == "auto":
        if re.search(r"[\u3040-\u30ff]", text_hint):
            return "ja"
        if re.search(r"[\uac00-\ud7af]", text_hint):
            return "ko"
        if re.search(r"[\u4e00-\u9fff]", text_hint):
            return "zt"
        if bidi.looks_arabic(text_hint):
            return "ar"
        return "en"
    if c.lower() in ("zh-tw", "zh_tw", "zt", "zh-hant"):
        return "zt"
    if c.lower() in ("zh-cn", "zh_cn", "zh", "zh-hans"):
        return "zh"
    return c.lower()


def packs_for_route(src_lang: str, dst_lang: str) -> List[str]:
    """翻譯 src→dst 需要的 Argos 語言包（直達包優先，否則經英文轉譯的兩個包）。
    來源為自動偵測時以英文估計。回傳空清單 = 同語言或目錄中沒有可用路線。"""
    s = _to_argos_code(src_lang)
    d = _to_argos_code(dst_lang)
    if s == d:
        return []
    direct = f"{s}_{d}"
    if direct in _PACK_BY_ID:
        return [direct]
    legs = [f"{s}_en", f"en_{d}"]
    if s != "en" and d != "en" and all(p in _PACK_BY_ID for p in legs):
        return legs
    return []


def pack_spec(pack_id: str) -> Optional[OfflinePackSpec]:
    return _PACK_BY_ID.get(pack_id)


def _parse_sp_model(data: bytes) -> tuple[List[tuple[str, float, int]], int]:
    """純 Python 解析 SentencePiece ModelProto wire format（同時支援 Unigram 與 BPE，免裝 sentencepiece）。"""
    pieces: List[tuple[str, float, int]] = []
    model_type = 1

    def read_varint(buf: bytes, i: int) -> tuple[int, int]:
        shift = 0
        val = 0
        while True:
            b = buf[i]
            i += 1
            val |= (b & 0x7F) << shift
            if not (b & 0x80):
                return val, i
            shift += 7

    def skip(buf: bytes, i: int, wt: int) -> int:
        if wt == 0:
            _, i = read_varint(buf, i)
            return i
        if wt == 1:
            return i + 8
        if wt == 2:
            length, i = read_varint(buf, i)
            return i + length
        if wt == 5:
            return i + 4
        return len(buf)

    def parse_piece(buf: bytes) -> tuple[str, float, int]:
        p = ""
        sc = 0.0
        tp = 1
        j = 0
        while j < len(buf):
            tag, j = read_varint(buf, j)
            fn, wt = tag >> 3, tag & 7
            if fn == 1 and wt == 2:
                length, j = read_varint(buf, j)
                p = buf[j : j + length].decode("utf-8", "replace")
                j += length
            elif fn == 2 and wt == 5:
                sc = struct.unpack_from("<f", buf, j)[0]
                j += 4
            elif fn == 3 and wt == 0:
                tp, j = read_varint(buf, j)
            else:
                j = skip(buf, j, wt)
        return p, sc, tp

    def parse_trainer(buf: bytes) -> int:
        mt = 1
        j = 0
        while j < len(buf):
            tag, j = read_varint(buf, j)
            fn, wt = tag >> 3, tag & 7
            if fn == 3 and wt == 0:
                mt, j = read_varint(buf, j)
            else:
                j = skip(buf, j, wt)
        return mt

    idx = 0
    while idx < len(data):
        tag, idx = read_varint(data, idx)
        fn, wt = tag >> 3, tag & 7
        if fn == 1 and wt == 2:
            length, idx = read_varint(data, idx)
            pieces.append(parse_piece(data[idx : idx + length]))
            idx += length
        elif fn == 2 and wt == 2:
            length, idx = read_varint(data, idx)
            model_type = parse_trainer(data[idx : idx + length])
            idx += length
        else:
            idx = skip(data, idx, wt)
    return pieces, model_type


def _sp_encode(text: str, pieces: List[tuple[str, float, int]], model_type: int) -> List[str]:
    clean = re.sub(r"\s+", " ", (text or "").strip())
    if not clean:
        return []
    vocab: Dict[str, tuple[float, int]] = {}
    for p, sc, tp in pieces:
        if tp in (1, 4):
            vocab[p] = (sc, tp)

    norm = "▁" + clean.replace(" ", "▁")
    if model_type == 2:
        # SentencePiece BPE greedy merge by piece score
        syms = [ch if ch in vocab else "<unk>" for ch in norm]
        while len(syms) > 1:
            best_score = -1e18
            best_idx = -1
            for k in range(len(syms) - 1):
                merged = syms[k] + syms[k + 1]
                ent = vocab.get(merged)
                if ent is not None and ent[0] > best_score:
                    best_score = ent[0]
                    best_idx = k
            if best_idx < 0:
                break
            syms[best_idx : best_idx + 2] = [syms[best_idx] + syms[best_idx + 1]]
        return syms

    # Unigram Viterbi DP
    n = len(norm)
    best: List[tuple[float, int, str]] = [(-1e18, 0, "")] * (n + 1)
    best[0] = (0.0, 0, "")
    for i in range(n):
        cur_score = best[i][0]
        if cur_score <= -1e17:
            continue
        limit = min(n, i + 24)
        for j in range(i + 1, limit + 1):
            sub = norm[i:j]
            ent = vocab.get(sub)
            if ent is not None:
                cand = cur_score + ent[0]
                if cand > best[j][0]:
                    best[j] = (cand, i, sub)
        if best[i + 1][0] <= -1e17:
            ch = norm[i : i + 1]
            cand = cur_score - 20.0
            if cand > best[i + 1][0]:
                best[i + 1] = (cand, i, ch if ch in vocab else "<unk>")
    out: List[str] = []
    pos = n
    while pos > 0:
        _, prev, tok = best[pos]
        out.append(tok)
        pos = prev
    out.reverse()
    return out


def _detok_sp(tokens: List[str]) -> str:
    filtered = [t for t in tokens if t not in ("<s>", "</s>", "<pad>", "<unk>")]
    txt = "".join(filtered).replace("▁", " ").strip()
    txt = _CJK_SPACE_RE.sub("", txt)
    txt = _CJK_PUNCT_SPACE_RE.sub(r"\1", txt)
    return re.sub(r"\s{2,}", " ", txt).strip()


class _LoadedArgosModel:
    def __init__(self, pack_dir: Path) -> None:
        inner = pack_dir
        if not (inner / "model").is_dir():
            subs = [d for d in pack_dir.iterdir() if d.is_dir() and (d / "model").is_dir()]
            if subs:
                inner = subs[0]
        import ctranslate2  # v3.18：用到才載入（啟動時少 0.15 秒；Whisper 載入時本來也會載）

        self.translator = ctranslate2.Translator(
            str(inner / "model"),
            device="cpu",
            compute_type="int8",
            intra_threads=perf.active_plan().nmt,
        )
        sp_bytes = (inner / "sentencepiece.model").read_bytes()
        self.pieces, self.model_type = _parse_sp_model(sp_bytes)

    def translate(self, text: str) -> str:
        toks = _sp_encode(text, self.pieces, self.model_type)
        if not toks:
            return ""
        res = self.translator.translate_batch([toks], beam_size=2, max_decoding_length=256)
        if not res or not res[0].hypotheses:
            return ""
        return _detok_sp(res[0].hypotheses[0])


class OfflineNmtManager:
    """管理離線翻譯語言包下載、容量計算、刪除與 CTranslate2 離線推論。"""

    def __init__(self, base_dir: Optional[Path] = None) -> None:
        self._base_dir = base_dir or OFFLINE_MODELS_DIR
        self._lock = threading.Lock()
        self._loaded_argos: Dict[str, _LoadedArgosModel] = {}
        self._dl_states: Dict[str, dict] = {}
        self._cancel_flags: Dict[str, threading.Event] = {}
        self.hymt = local_mt.engine_for(self._base_dir)
        self.hymt_big = local_mt.big_engine_for(self._base_dir)  # v3.47
        self.big_chosen = False  # 這場（按開始時）選了 7B
        self.big_fallen = False  # 這場 7B 不能用了，改用 1.8B 到這場結束（會議中不換回去）
        self.on_big_notice: Optional[Callable[[str], None]] = None  # 狀態列說明（7B 這場不能用時）
        self.voice = voice_out.VoicePack(self._base_dir)
        self.cuda = cuda_pack.CudaPack(self._base_dir)  # v4.0 NVIDIA 顯示卡加速
        self.dicts = {pid: term_dicts.DictPack(self._base_dir, pid) for pid in term_dicts.PACK_IDS}  # v3.26 本機辭典
        self.igpu = {pid: igpu_asr.IgpuPack(self._base_dir, pid) for pid in igpu_asr.PACK_IDS}  # v3.29 內顯辨識

    @property
    def base_dir(self) -> Path:
        return self._base_dir

    def _pack_dir(self, pack_id: str) -> Path:
        return self._base_dir / pack_id

    # ---- v4.0.10 停用／啟用（檔案留著，只是不用；app/pack_switch.py）----
    def is_off(self, pack_id: str) -> bool:
        """這一包現在不能拿來用（使用者停用了，或它要靠的那一包停用了）。is_installed 只看檔案在不在。"""
        return pack_switch.is_off(pack_id, getattr(self, "_base_dir", None))

    def pack_usable(self, pack_id: str) -> bool:
        return self.is_installed(pack_id) and not self.is_off(pack_id)

    def set_pack_enabled(self, pack_id: str, enabled: bool) -> bool:
        """使用者按「停用」／「啟用」。正在翻的那一句翻完才放掉記憶體；回傳有沒有改變。"""
        if pack_id not in _PACK_BY_ID or not pack_switch.set_off(pack_id, not enabled, self._base_dir):
            return False
        if enabled:
            if pack_id == cuda_pack.PACK_ID:
                self.hymt.gpu_libs_ready()  # 停用期間用 CPU 試翻「太慢」的結論不算數
        else:
            if pack_id == local_mt.HYMT_PACK_ID:
                self.hymt.release_when_idle()
            if pack_id in (local_mt.HYMT_PACK_ID, local_mt.HYMT7B_PACK_ID):  # 停用加速包：這場照用，下次按開始才換
                self.hymt_big.release_when_idle(self._big_off)
        return True

    def is_installed(self, pack_id: str) -> bool:
        if pack_id == local_mt.HYMT_PACK_ID:
            return self.hymt.is_installed()
        if pack_id == local_mt.HYMT7B_PACK_ID:
            return self.hymt_big.model_on_disk()
        if pack_id == voice_out.VOICE_PACK_ID:
            return self.voice.is_installed()
        if pack_id == cuda_pack.PACK_ID:
            return self.cuda.is_installed()
        if pack_id in self.dicts:
            return self.dicts[pack_id].is_installed()
        if pack_id in self.igpu:
            return self.igpu[pack_id].is_installed()
        d = self._pack_dir(pack_id)
        if not d.is_dir():
            return False
        if pack_id in RETIRED_PACKS:  # v3.38.2：停止支援的包，資料夾裡還有東西就算「還在磁碟上」（只能刪）
            return any(d.iterdir())
        if (d / "model" / "model.bin").is_file() and (d / "sentencepiece.model").is_file():
            return True
        for sub in d.iterdir():
            if sub.is_dir() and (sub / "model" / "model.bin").is_file() and (sub / "sentencepiece.model").is_file():
                return True
        return False

    def installed_disk_mb(self, pack_id: str) -> float:
        """真的掃資料夾算容量（慢：上千個檔案）。畫面不要直接呼叫，用 installed_disk_mb_cached（v3.47）。"""
        d = self._pack_dir(pack_id)
        if not d.is_dir():
            return 0.0
        total = 0
        for f in d.rglob("*"):
            try:
                if f.is_file():
                    total += f.stat().st_size
            except OSError:
                pass
        mb = round(total / (1024.0 * 1024.0), 1)
        self._disk_cache()[pack_id] = mb
        return mb

    def _disk_cache(self) -> Dict[str, float]:
        c = getattr(self, "_disk_mb_cache", None)
        if c is None:
            c = self._disk_mb_cache = {}
        return c

    def installed_disk_mb_cached(self, pack_id: str) -> Optional[float]:
        """v3.47：每個包的容量只從快取讀（還沒算過回 None），不掃磁碟；快取只在安裝／刪除後清掉重算。"""
        return self._disk_cache().get(pack_id)

    def total_installed_mb_cached(self) -> Optional[float]:
        return getattr(self, "_usage_mb_cache", None)

    def disk_cache_complete(self) -> bool:
        if getattr(self, "_usage_mb_cache", None) is None and self._base_dir.is_dir():
            return False
        c = self._disk_cache()
        ids = [spec.pack_id for spec in OFFLINE_PACK_CATALOG] + list(RETIRED_PACKS)
        return all(pid in c for pid in ids if self.is_installed(pid))

    def warm_disk_cache(self) -> None:
        """在背景執行緒呼叫：把已安裝的包各自的容量和總容量算好放進快取。"""
        ids = [spec.pack_id for spec in OFFLINE_PACK_CATALOG] + list(RETIRED_PACKS)
        c = self._disk_cache()
        for pid in ids:
            if pid not in c and self.is_installed(pid):
                self.installed_disk_mb(pid)
        self.installed_pack_count()
        self.total_installed_mb()

    def total_installed_mb(self) -> float:
        """已安裝語言包總容量（快取：只在安裝／刪除後重算，避免 UI 每次刷新都掃描上千個檔案造成卡頓）。"""
        cached = getattr(self, "_usage_mb_cache", None)
        if cached is not None:
            return cached
        if not self._base_dir.is_dir():
            return 0.0
        total = 0
        for f in self._base_dir.rglob("*"):
            try:
                if f.is_file():
                    total += f.stat().st_size
            except OSError:
                pass
        self._usage_mb_cache = round(total / (1024.0 * 1024.0), 1)
        return self._usage_mb_cache

    def usage_cached(self) -> "Optional[Tuple[int, float]]":
        """（已安裝包數, 總 MB）；還沒算過（或下載／刪除後）回 None，不會在這裡掃資料夾（v3.18：畫面只讀快取）。"""
        cnt = getattr(self, "_count_cache", None)
        mb = getattr(self, "_usage_mb_cache", None)
        if cnt is None or (mb is None and self._base_dir.is_dir()):
            return None
        return int(cnt), float(mb or 0.0)

    def invalidate_usage_cache(self, pack_id: str = "") -> None:
        self._usage_mb_cache = None
        self._count_cache = None
        if pack_id:
            self._disk_cache().pop(pack_id, None)
        else:
            self._disk_cache().clear()

    def installed_pack_count(self) -> int:
        cached = getattr(self, "_count_cache", None)
        if cached is None:
            cached = self._count_cache = sum(1 for spec in OFFLINE_PACK_CATALOG if self.is_installed(spec.pack_id))
        return cached

    def list_packs(self) -> List[dict]:
        with self._lock:
            dl_snap = {k: dict(v) for k, v in self._dl_states.items()}
        out: List[dict] = []
        for spec in OFFLINE_PACK_CATALOG:
            installed = self.is_installed(spec.pack_id)
            if spec.kind in ("hymt7b", "cuda") and not installed and not has_nvidia():
                continue  # v3.47：7B 只在 NVIDIA 顯示卡上用，沒有的電腦不列
            disk_mb = self.installed_disk_mb_cached(spec.pack_id) if installed else 0.0  # v3.47：只讀快取
            dl = dl_snap.get(spec.pack_id, {})
            size_mb = hymt_download_mb() if spec.kind == "hymt" else spec.size_mb
            off = installed and pack_switch.switched_off(spec.pack_id, self._base_dir)
            blocker = pack_switch.blocked_by(spec.pack_id, self._base_dir) if installed and not off else ""
            out.append(
                {
                    "pack_id": spec.pack_id,
                    "title": spec.title,
                    "src_code": spec.src_code,
                    "dst_code": spec.dst_code,
                    "size_mb": size_mb,
                    "installed": installed,
                    "installed_mb": disk_mb,
                    "downloading": bool(dl.get("active", False)),
                    "progress": float(dl.get("progress", 0.0)),
                    "status_text": str(dl.get("status", "已安裝" if installed else f"未下載（約 {size_mb:.1f} MB）")),
                    "note": spec.note,
                    "retired": False,
                    "disabled": off,  # v4.0.10：使用者停用了這一包
                    "blocked_by": pack_title(blocker) if blocker else "",  # 沒停用，但它要靠的那一包停用了
                }
            )
        for pid, title in RETIRED_PACKS.items():
            # v3.38.2：已經下載過的停止支援包只列出來給使用者刪（不會再用來翻譯、不能再下載）；沒下載過就不列
            if not self.is_installed(pid):
                continue
            mb = self.installed_disk_mb_cached(pid)
            out.append({"pack_id": pid, "title": title, "src_code": "*", "dst_code": "*", "size_mb": mb or 0.0,
                        "installed": True, "installed_mb": mb, "downloading": False, "progress": 0.0,
                        "status_text": RETIRED_STATUS, "note": RETIRED_NOTE, "retired": True,
                        "disabled": False, "blocked_by": ""})
        return out

    def is_downloading(self, pack_id: str) -> bool:
        with self._lock:
            return bool(self._dl_states.get(pack_id, {}).get("active"))

    def cancel_download(self, pack_id: str) -> None:
        with self._lock:
            ev = self._cancel_flags.get(pack_id)
            if ev is not None:
                ev.set()

    def delete_pack(self, pack_id: str) -> None:
        self.cancel_download(pack_id)
        pack_switch.set_off(pack_id, False, self._base_dir)  # 刪掉再重新下載的包是啟用的
        with self._lock:
            self._loaded_argos.pop(pack_id, None)
            self._dl_states.pop(pack_id, None)
        if pack_id == local_mt.HYMT_PACK_ID:
            self.hymt.delete()
        if pack_id == local_mt.HYMT7B_PACK_ID:
            self.big_chosen = False
            self.hymt_big.delete()
        if pack_id == cuda_pack.PACK_ID:
            self.hymt.stop()  # llama-server 載著 cublas，先放開
            self.hymt_big.stop()
            self.cuda.uninstall()
        if pack_id in self.igpu:
            self.igpu[pack_id].uninstall()  # 先刪安裝紀錄：DLL 正在用、刪不掉也算已移除
        d = self._pack_dir(pack_id)
        if d.exists():
            shutil.rmtree(d, ignore_errors=True)
        self.invalidate_usage_cache(pack_id)

    def download_pack(
        self,
        pack_id: str,
        on_update: Optional[Callable[[], None]] = None,
    ) -> bool:
        spec = _PACK_BY_ID.get(pack_id)
        if spec is None:
            raise ValueError(f"Unknown offline pack: {pack_id}")

        with self._lock:
            if self._dl_states.get(pack_id, {}).get("active"):
                return False
            cancel_ev = threading.Event()
            self._cancel_flags[pack_id] = cancel_ev
            self._dl_states[pack_id] = {
                "active": True,
                "progress": 0.0,
                "status": f"準備下載 ({spec.size_mb:.1f} MB)…",
            }
        if on_update:
            on_update()

        self._base_dir.mkdir(parents=True, exist_ok=True)
        pack_switch.set_off(pack_id, False, self._base_dir)  # 使用者按了下載＝要用（例如自己把停用的包從資料夾刪掉）
        if spec.kind == "hymt":
            return self._download_hymt(cancel_ev, on_update)
        if spec.kind == "hymt7b":
            return self._download_engine(pack_id, lambda prog: self.hymt_big.install("cuda", prog, cancel_ev), on_update)
        if spec.kind == "voice":
            return self._download_engine(pack_id, lambda prog: self.voice.install(prog, cancel_ev), on_update)
        if spec.kind == "cuda":
            return self._download_engine(pack_id, lambda prog: self._install_cuda(prog, cancel_ev), on_update)
        if spec.kind == "dict":
            return self._download_engine(pack_id, lambda prog: self.dicts[pack_id].install(prog, cancel_ev), on_update)
        if spec.kind == "asr":
            if pack_id == igpu_asr.SMALL_PACK_ID and not self.igpu[igpu_asr.PACK_ID].is_installed():
                return self._download_engine(pack_id, lambda prog: self._need_base_first(), on_update)
            return self._download_engine(pack_id, lambda prog: self.igpu[pack_id].install(prog, cancel_ev), on_update)
        stage_dir = self._base_dir / f".{pack_id}.downloading"
        target_dir = self._pack_dir(pack_id)
        if stage_dir.exists():
            shutil.rmtree(stage_dir, ignore_errors=True)
        stage_dir.mkdir(parents=True, exist_ok=True)

        def _set_dl(progress: float, status: str, active: bool = True) -> None:
            with self._lock:
                self._dl_states[pack_id] = {"active": active, "progress": progress, "status": status}
            if on_update:
                on_update()

        try:
            with httpx.Client(timeout=httpx.Timeout(60.0, connect=10.0), follow_redirects=True) as client:
                if spec.kind == "argos":
                    arc_path = stage_dir / f"{pack_id}.argosmodel"
                    expected_bytes = int(spec.size_mb * 1024 * 1024)
                    with client.stream("GET", spec.url) as r:
                        r.raise_for_status()
                        declared = int(r.headers.get("content-length", 0) or 0)
                        if r.headers.get("content-encoding"):
                            declared = 0  # 壓縮傳輸時 content-length 不是檔案大小
                        total = declared or expected_bytes
                        done = 0
                        with arc_path.open("wb") as f:
                            for chunk in r.iter_bytes(131072):
                                if cancel_ev.is_set():
                                    raise InterruptedError("已取消下載")
                                f.write(chunk)
                                done += len(chunk)
                                pct = min(0.95, done / max(1, total))
                                _set_dl(pct, f"下載中 {int(pct * 100)}%（{done/(1024*1024):.1f} / {total/(1024*1024):.1f} MB）")
                    _set_dl(0.96, "正在驗證語言包…")
                    verify_argos_archive(arc_path, declared, spec)
                    _set_dl(0.97, "正在解壓縮語言包…")
                    with zipfile.ZipFile(arc_path, "r") as zf:
                        zf.extractall(stage_dir / "unpacked")
                    arc_path.unlink(missing_ok=True)
                    final_src = stage_dir / "unpacked"
                else:
                    raise ValueError(f"Unsupported pack kind: {spec.kind}")

            if target_dir.exists():
                shutil.rmtree(target_dir, ignore_errors=True)
            final_src.replace(target_dir)
            if stage_dir.exists():
                shutil.rmtree(stage_dir, ignore_errors=True)
            self.invalidate_usage_cache(pack_id)
            _set_dl(1.0, f"已就緒（佔用 {self.installed_disk_mb(pack_id):.1f} MB）", active=False)
            return True
        except Exception as exc:
            if stage_dir.exists():
                shutil.rmtree(stage_dir, ignore_errors=True)
            if isinstance(exc, PackIntegrityError):
                _log.warning("Offline pack %s failed integrity check: %s", pack_id, exc)
            _set_dl(0.0, f"失敗：{str(exc)[:60]}", active=False)
            return False

    def _install_cuda(self, prog: Callable[[float, str], None], cancel_ev: threading.Event) -> None:
        self.cuda.install(prog, cancel_ev)
        self.hymt.gpu_libs_ready()

    @staticmethod
    def _need_base_first() -> None:
        raise RuntimeError(f"請先下載「{pack_title(igpu_asr.PACK_ID)}」")

    def _download_hymt(self, cancel_ev: threading.Event, on_update: Optional[Callable[[], None]]) -> bool:
        return self._download_engine(local_mt.HYMT_PACK_ID,
                                     lambda prog: self.hymt.install(hymt_runtime_for_this_pc(), prog, cancel_ev), on_update)

    def _download_engine(self, pid: str, install: Callable, on_update: Optional[Callable[[], None]]) -> bool:
        """AI 離線翻譯／語音包：引擎自己的 install(進度回呼) 負責下載＋SHA256＋解壓（可續傳）。"""

        def prog(p: float, status: str) -> None:
            with self._lock:
                self._dl_states[pid] = {"active": True, "progress": p, "status": status}
            if on_update:
                on_update()

        try:
            install(prog)
        except Exception as exc:
            # 下載中斷保留 .part 供續傳；SHA256 不符的檔案已刪除
            _log.warning("Pack %s install failed: %s", pid, exc)
            with self._lock:
                self._dl_states[pid] = {"active": False, "progress": 0.0, "status": f"失敗：{str(exc)[:60]}"}
            if on_update:
                on_update()
            return False
        self.invalidate_usage_cache(pid)
        with self._lock:
            self._dl_states[pid] = {"active": False, "progress": 1.0, "status": f"已就緒（佔用 {self.installed_disk_mb(pid):.1f} MB）"}
        if on_update:
            on_update()
        return True

    # ---- AI 離線翻譯（Hy-MT3） ----
    def hymt_usable(self, dst_lang: str = "zh-TW") -> bool:
        return dst_lang in local_mt.SUPPORTED_TARGETS and self.hymt.usable()

    def hymt_prewarm(self, force: bool = False) -> bool:
        """開始翻譯時在背景啟動 llama-server（不阻塞）；未安裝或太慢則不動作。force（v3.32）：太慢的也啟動（最後手段）。"""
        force = bool(force) and self.hymt.too_slow()
        if not self.hymt.usable() and not force:
            return False
        return self.hymt.start_async(threads=max(2, perf.active_plan().nmt), force=force)

    def hymt_last_resort(self, dst_lang: str = "zh-TW") -> bool:
        """v3.32：AI 離線翻譯在這台太慢、平常不用，但還是翻得出來（沒有別的翻譯可用時的最後手段）。"""
        return dst_lang in local_mt.SUPPORTED_TARGETS and self.hymt.too_slow()

    def hymt_prewarm_for(self, provider: str, src_lang: str, dst_lang: str) -> bool:
        """開始翻譯／換設定時的背景啟動。使用者指定「離線翻譯」、AI 離線翻譯在這台太慢、又沒有離線語言包可翻這個方向
        → 還是先啟動（最後手段）。智慧自動不先啟動：有網路時用不到它。"""
        force = (provider == "offline_nmt" and self.hymt_last_resort(dst_lang)
                 and not self._argos_route_exists(_to_argos_code(src_lang, ""), _to_argos_code(dst_lang, "")))
        return self.hymt_prewarm(force=force)

    def hymt_release(self) -> None:
        """停止翻譯時關掉 llama-server，釋放顯存與記憶體。"""
        self.hymt.stop()
        self.hymt_big.stop()

    def choose_hymt_for_session(self, free_vram_gb: Optional[float]) -> str:
        """v3.47：按開始時決定這場用 7B 還是 1.8B（只在這時看剩餘顯存，會議中不換）。
        選 7B 時在背景啟動它；啟動好之前照用 1.8B（無縫，U32）。回傳 "7b"／"1.8b"。"""
        if free_vram_gb is not None and self.hymt.installed_runtime() == "cuda" and not self.hymt.ready():
            # 1.8B 這時還沒載進顯示卡（等一下會）：先把它要的扣掉，不然兩個一起跑會不夠
            free_vram_gb = free_vram_gb - local_mt.HYMT18_VRAM_GB
        size = local_mt.choose_hymt_size(self.hymt_big.usable(), free_vram_gb)
        self.big_fallen = False
        self.big_chosen = size == "7b"
        if self.big_chosen:
            _log.info("Hy-MT3 7B chosen for this session (free VRAM %.1f GB)", free_vram_gb or 0.0)
            self.hymt_big.start_async(threads=max(2, perf.active_plan().nmt))
        else:
            if self.hymt_big.usable():
                _log.info("Hy-MT3 7B not used this session (free VRAM %s GB < %.2f)",
                          "unknown" if free_vram_gb is None else f"{free_vram_gb:.1f}", local_mt.HYMT7B_NEED_FREE_GB)
            self.hymt_big.stop()
        return size

    def _big_off(self) -> bool:
        """會議中要不要馬上不用 7B：停用了 7B 或 1.8B。停用 NVIDIA 加速包不算（跟語音辨識、1.8B 一樣下次按開始才換）。"""
        return any(pack_switch.switched_off(p, getattr(self, "_base_dir", None)) for p in (local_mt.HYMT7B_PACK_ID, local_mt.HYMT_PACK_ID))

    def _big_for_sentence(self) -> Optional[local_mt.HymtEngine]:
        """這句要不要用 7B：這場選了、還沒退回 1.8B、已經就緒。啟動失敗或當掉 → 這場改用 1.8B 並說一次。"""
        if not self.big_chosen or self.big_fallen:
            return None
        if self._big_off():  # v4.0.10：會議中停用 7B → 下一句起用 1.8B（無縫，U32）
            return None
        big = self.hymt_big
        if big.ready():
            return big
        st, _ = big.state()
        if st == local_mt.STATE_READY and big.ready():  # 剛好在這兩行之間啟動好
            return big
        if st in (local_mt.STATE_FAILED, local_mt.STATE_READY):  # READY 但伺服器不在：兩句之間當掉（v4.0.10，以前不會說）
            self._big_fall_back("failed")
        return None

    def _big_fall_back(self, why: str) -> None:
        if self.big_fallen or self._big_off():  # 是使用者停用、伺服器正在關：不是壞掉，不要說「這場不能用」
            return
        self.big_fallen = True
        _log.warning("Hy-MT3 7B unavailable (%s): using 1.8B for the rest of this session", why)
        self.hymt_big.stop()  # 放掉顯存
        cb = self.on_big_notice
        if cb is not None:
            try:
                cb("AI 離線翻譯 7B 這場不能用，已改用 1.8B 繼續翻（下次開始會再試 7B）")
            except Exception:  # noqa: BLE001
                pass

    def hymt_translate(self, text: str, src_lang: str, dst_lang: str, interim: bool = False, force: bool = False) -> str:
        """已就緒才翻；尚未啟動則觸發背景啟動並丟 HymtUnavailable（呼叫端改用其他引擎）。"""
        big = self._big_for_sentence()
        if big is not None:
            try:
                return big.translate(text, src_lang, dst_lang, interim=interim)
            except local_mt.HymtUnavailable as exc:
                if not big.ready():  # 伺服器掛了 → 這場改用 1.8B；只是這句輸出不能用 → 這句用 1.8B
                    self._big_fall_back(type(exc).__name__)
        if not self.hymt.ready():
            started = self.hymt_prewarm(force=force)
            st, _ = self.hymt.state()
            if not started and st == local_mt.STATE_FAILED:
                raise local_mt.HymtUnavailable(local_mt.STATE_FAILED)
            raise local_mt.HymtUnavailable("starting")
        return self.hymt.translate(text, src_lang, dst_lang, interim=interim)

    def _get_argos(self, pack_id: str) -> _LoadedArgosModel:
        with self._lock:
            cached = self._loaded_argos.get(pack_id)
            if cached is not None:
                return cached
        loaded = _LoadedArgosModel(self._pack_dir(pack_id))
        with self._lock:
            self._loaded_argos[pack_id] = loaded
        return loaded

    def hymt_problem(self, dst_lang: str) -> str:
        """AI 離線翻譯已安裝、這個目標語言也支援，卻不能用的原因（給使用者看）；未安裝或不支援回空字串。"""
        if not self.hymt.installed_runtime() or dst_lang not in local_mt.SUPPORTED_TARGETS:
            return ""
        if self.is_off(local_mt.HYMT_PACK_ID):
            return HYMT_OFF_MESSAGE
        st, detail = self.hymt.state()
        if not self.hymt.usable():
            if st == local_mt.STATE_READY:  # 最後手段：正在用
                return ""
            if st == local_mt.STATE_STARTING:
                return "AI 離線翻譯正在啟動，請稍候"
            # 一整句寫在同一個 f-string（英文介面靠 i18n_en.json 的樣板整句翻；拆成兩段的話後半段會被當成漏翻的固定字串）
            return f"AI 離線翻譯在這台電腦太慢（試翻每句超過 {local_mt.CPU_MAX_MEDIAN_S:g} 秒）：有線上翻譯或離線語言包時用它們，都沒有時才用它"
        if st == local_mt.STATE_FAILED:
            return f"AI 離線翻譯啟動失敗（{_short_reason(detail)}），請停止後重新開始翻譯再試"
        if st == local_mt.STATE_READY:
            return ""
        return "AI 離線翻譯正在啟動，請稍候"

    def hymt_ready(self, dst_lang: str) -> bool:
        return (bool(self.hymt.installed_runtime()) and dst_lang in local_mt.SUPPORTED_TARGETS
                and not self.is_off(local_mt.HYMT_PACK_ID) and self.hymt.state()[0] == local_mt.STATE_READY)

    def missing_message(self, src_lang: str, dst_lang: str, text_hint: str = "") -> str:
        """這句翻不出來時的提示：已裝 AI 離線翻譯 → 說明它為什麼不能用；都沒裝 → 提醒下載（用清單上的名稱）。"""
        problem = self.hymt_problem(dst_lang)
        if problem:
            return problem
        if self.hymt_ready(dst_lang):  # AI 離線翻譯好好的、只是這句沒翻出來：不要叫使用者去下載離線包
            return "AI 離線翻譯這句沒有翻出來，下一句會繼續翻譯"
        s = _to_argos_code(src_lang, text_hint)
        d = _to_argos_code(dst_lang, "")
        off = self._route_off(s, d)
        if off:
            return f"「{pack_title(off)}」停用中，請點工具列「📦 離線包」按「啟用」"
        if s == "en" or d == "en":
            need = f"「{pack_title(f'{s}_{d}')}」"
        else:
            need = f"「{pack_title(f'{s}_en')}」＋「{pack_title(f'en_{d}')}」"
        return f"尚未下載{need}離線語言包，請點工具列「📦 離線包」下載"

    def can_translate(self, src_lang: str, dst_lang: str, text_hint: str = "") -> bool:
        return self.hymt_usable(dst_lang) or self.can_translate_with_packs(src_lang, dst_lang, text_hint)

    def can_translate_with_packs(self, src_lang: str, dst_lang: str, text_hint: str = "") -> bool:
        """只看離線語言包（不算 AI 離線翻譯）。v3.74（#103）：AI 離線翻譯這句翻不出來時要問的是這個。"""
        s = _to_argos_code(src_lang, text_hint)
        d = _to_argos_code(dst_lang, "")
        return s == d or self._argos_route_exists(s, d)

    def describe_route(self, src_lang: str, dst_lang: str, text_hint: str = "") -> str:
        if self.hymt_usable(dst_lang):
            return HYMT_LABEL
        s = _to_argos_code(src_lang, text_hint)
        d = _to_argos_code(dst_lang, "")
        if self.pack_usable(f"{s}_{d}"):
            return f"離線 NMT ({s}→{d})"
        if s != "en" and d != "en" and self.pack_usable(f"{s}_en") and self.pack_usable(f"en_{d}"):
            return f"離線 NMT ({s}→en→{d})"
        if self._route_off(s, d) or (self.hymt.installed_runtime() and self.is_off(local_mt.HYMT_PACK_ID)):
            return "離線包停用中"
        return "離線包未下載"

    def translate(self, text: str, src_lang: str, dst_lang: str, *, use_hymt: bool = True, interim: bool = False) -> tuple[str, str]:
        clean = (text or "").strip()
        if not clean:
            return "", "離線 NMT"
        s = _to_argos_code(src_lang, clean)
        d = _to_argos_code(dst_lang, "")
        if s == d:
            return clean, "原文同語種"
        use = use_hymt and self.hymt_usable(dst_lang)
        # v3.32 最後手段：AI 離線翻譯在這台太慢、平常不用；但沒有離線語言包可翻這個方向時，慢也比沒有好。
        # 只翻定稿（預翻譯會跟定稿搶同一顆 CPU，慢電腦上更慢）。
        last = use_hymt and not use and not interim and self.hymt_last_resort(dst_lang) and not self._argos_route_exists(s, d)
        if use or last:
            try:
                return self.hymt_translate(clean, src_lang, dst_lang, interim=interim, force=last), HYMT_LABEL
            except local_mt.HymtUnavailable as exc:
                if not self._argos_route_exists(s, d):
                    # 沒有 Argos 可退：等 AI 翻譯啟動（第一次暖機可能較久），仍不行才報錯
                    reason = str(exc)
                    if reason in ("starting", local_mt.STATE_STARTING) and not interim and self.hymt.wait_ready(local_mt.FINAL_TIMEOUT_S * 2):
                        try:
                            return self.hymt.translate(clean, src_lang, dst_lang), HYMT_LABEL
                        except local_mt.HymtUnavailable as exc2:
                            reason = str(exc2)
                    raise OfflinePackMissingError(self.missing_message(src_lang, dst_lang, clean)) from exc
        out, lbl = self._translate_argos(clean, s, d, src_lang, dst_lang)
        if dst_lang == "zh-TW" or d == "zt":
            # v3.10：Argos 繁中包實測會夾簡體字（例「统」「聋」），統一轉成台灣繁體
            out = to_traditional_tw(out)
        return out, lbl

    def _argos_route_exists(self, s: str, d: str) -> bool:
        if self.pack_usable(f"{s}_{d}"):
            return True
        return s != "en" and d != "en" and self.pack_usable(f"{s}_en") and self.pack_usable(f"en_{d}")

    def _route_off(self, s: str, d: str) -> str:
        """這個方向的語言包都在電腦上、只是有停用的 → 那一包的代號（叫人啟用，不要叫人重新下載）；否則空字串。"""
        for route in ([f"{s}_{d}"], [f"{s}_en", f"en_{d}"] if s != "en" and d != "en" else []):
            off = next((p for p in route if self.is_off(p)), "")
            if off and all(self.is_installed(p) for p in route) and not self._argos_route_exists(s, d):
                return off
        return ""

    def _translate_argos(self, clean: str, s: str, d: str, src_lang: str, dst_lang: str) -> tuple[str, str]:

        direct_id = f"{s}_{d}"
        if self.pack_usable(direct_id):
            out = self._get_argos(direct_id).translate(clean)
            if out:
                return out, f"離線 NMT ({s}→{d})"

        if s != "en" and d != "en" and self.pack_usable(f"{s}_en") and self.pack_usable(f"en_{d}"):
            mid = self._get_argos(f"{s}_en").translate(clean)
            if mid:
                out = self._get_argos(f"en_{d}").translate(mid)
                if out:
                    return out, f"離線 NMT ({s}→en→{d})"


        raise OfflinePackMissingError(self.missing_message(src_lang, dst_lang, clean))
