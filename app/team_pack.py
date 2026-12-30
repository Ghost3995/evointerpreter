"""v3.64 團隊詞彙包＋一鍵搬家（藍圖 3.64）。

1. 團隊詞彙包：同部門開會用同一批人名、產品代號，每個人都要自己加一樣的詞。
   在設定 → 專業詞彙表勾選要分享的詞 → 存成 `.tltterms`（JSON）或 `.csv` → 傳給同事；
   同事匯入時一個一個勾。**自己的寫法優先**：同事的檔案裡有你已經有的詞，不管寫法一不一樣都不會改你的；
   新的詞加在詞彙表**後面**（語音辨識只看前 24 個詞，你自己排在前面的詞不會被擠掉）。
2. 一鍵搬家：設定（含詞彙表）、糾正記憶（learned.json）、生詞本（vocab_book.json）打包成一個 `.tltmove`（zip），
   新電腦匯入。API 金鑰用 Windows DPAPI 加密、只有原電腦解得開 → **不放進搬家包**，到新電腦要重填。
   這台電腦才有意義的設定（音訊裝置、視窗位置、顯示卡、首次設定精靈）匯入時保留新電腦自己的。
   逐字稿、會議紀錄不放（是會議內容，要搬請自己複製資料夾）。
   匯入前把這台原本的檔案備份到 `move_backup_<時間>`；糾正記憶與生詞本是合併（這台已經有的不改）。

這裡只有邏輯（讀寫檔、檢查、合併），沒有 Qt；視窗在 `team_pack_dialog.py`。
讀到的檔案只當資料：大小、筆數、字數都有上限；zip 只接受固定的幾個檔名（不解到任何路徑）。
log 只記數量（U15）。
"""
from __future__ import annotations

import csv
import io
import json
import logging
import os
import re
import time
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

from . import config as cfg_mod
from . import safe_file

_log = logging.getLogger(__name__)

TERMS_FORMAT = "tlt-team-terms"
MOVE_FORMAT = "tlt-move"
TERMS_EXT = ".tltterms"
MOVE_EXT = ".tltmove"
MAX_TERMS_BYTES = 2 * 1024 * 1024
MAX_TERMS = 5000
MAX_TERM_CHARS = 200
MAX_MOVE_BYTES = 64 * 1024 * 1024
MAX_MEMBER_BYTES = 32 * 1024 * 1024
MOVE_FILES = ("config.json", "learned.json", "vocab_book.json")
MANIFEST = "manifest.json"
# 這台電腦才有意義的設定：匯入時保留新電腦自己的（沒有就用預設）
KEEP_HERE = tuple(cfg_mod.SECRET_FIELDS) + tuple(cfg_mod.SECRET_MAP_FIELDS) + (
    "loopback_device_index", "mic_device_index", "whisper_device", "igpu_device", "whisper_compute_type",
    "window_x", "window_y", "window_w", "window_h", "subtitle_x", "subtitle_y", "subtitle_w", "subtitle_h",
    "window_screen", "window_dpr", "subtitle_screen", "subtitle_dpr",
    "settings_x", "settings_y", "settings_w", "settings_h", "drawer_x", "drawer_y", "drawer_w", "drawer_h",
    "diag_x", "diag_y", "diag_w", "diag_h", "peer_win_x", "peer_win_y", "peer_win_w", "peer_win_h",
    "wizard_done", "whats_new_seen",
)
_CTRL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")


class TeamPackError(Exception):
    """給使用者看的錯誤（中文，顯示時再翻）。"""


def _norm(term: str) -> str:
    return re.sub(r"\s+", " ", term.casefold()).strip()


def _clean(text: object) -> str:
    return _CTRL.sub("", str(text if text is not None else "")).strip()[:MAX_TERM_CHARS]


# ---------------------------------------------------------------- 團隊詞彙包
def terms_bytes(items: Iterable[Tuple[str, str]], fmt: str = "json") -> bytes:
    rows = [(_clean(t), _clean(v) or _clean(t)) for t, v in items if _clean(t)]
    if fmt == "csv":
        buf = io.StringIO()
        w = csv.writer(buf, lineterminator="\r\n")
        w.writerow(["term", "value"])
        w.writerows(rows)
        return ("﻿" + buf.getvalue()).encode("utf-8")
    data = {"format": TERMS_FORMAT, "version": 1, "app_version": cfg_mod.APP_VERSION,
            "terms": [{"term": t, "value": v} for t, v in rows]}
    return json.dumps(data, ensure_ascii=False, indent=1).encode("utf-8")


def write_terms(path: Path, items: Iterable[Tuple[str, str]]) -> int:
    path = Path(path)
    data = terms_bytes(items, "csv" if path.suffix.lower() == ".csv" else "json")
    tmp = path.with_name(path.name + ".part")
    tmp.write_bytes(data)
    os.replace(tmp, path)
    n = len(json.loads(data)["terms"]) if path.suffix.lower() != ".csv" else data.count(b"\r\n") - 1
    _log.info("Team terms exported: %d", n)
    return n


def _decode(raw: bytes) -> str:
    for enc in ("utf-8-sig", "cp950"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    raise TeamPackError("看不懂這個檔案的文字編碼（請存成 UTF-8）。")


def parse_terms(raw: bytes) -> List[Tuple[str, str]]:
    """`.tltterms`（JSON）或 CSV（兩欄：原文、譯法；第一列可以是標題）→ [(詞, 譯法)]，同一個詞只留第一次出現的。"""
    if len(raw) > MAX_TERMS_BYTES:
        raise TeamPackError("檔案太大（詞彙包最多 2 MB）。")
    text = _decode(raw).strip()
    if not text:
        raise TeamPackError("檔案是空的。")
    pairs: List[Tuple[str, str]] = []
    if text.startswith("{"):
        try:
            data = json.loads(text)
        except ValueError:
            raise TeamPackError("這不是 EI 的詞彙包（JSON 讀不出來）。") from None
        if not isinstance(data, dict) or data.get("format") != TERMS_FORMAT or not isinstance(data.get("terms"), list):
            raise TeamPackError("這不是 EI 的詞彙包。")
        for it in data["terms"]:
            if isinstance(it, dict):
                pairs.append((_clean(it.get("term")), _clean(it.get("value"))))
    else:
        for row in csv.reader(io.StringIO(text)):
            if not row:
                continue
            pairs.append((_clean(row[0]), _clean(row[1]) if len(row) > 1 else ""))
        if pairs and pairs[0][0].casefold() in ("term", "原文", "原文詞彙", "詞彙") and pairs[0][1].casefold() in ("value", "譯法", "建議譯法", ""):
            pairs = pairs[1:]
    out: Dict[str, Tuple[str, str]] = {}
    for t, v in pairs:
        if t and _norm(t) not in out:
            out[_norm(t)] = (t, v or t)
        if len(out) > MAX_TERMS:
            raise TeamPackError(f"詞太多（一個詞彙包最多 {MAX_TERMS} 個）。")
    if not out:
        raise TeamPackError("檔案裡沒有詞。")
    return list(out.values())


def read_terms(path: Path) -> List[Tuple[str, str]]:
    path = Path(path)
    try:
        if path.stat().st_size > MAX_TERMS_BYTES:
            raise TeamPackError("檔案太大（詞彙包最多 2 MB）。")
        raw = path.read_bytes()
    except OSError:
        raise TeamPackError("打不開這個檔案。") from None
    return parse_terms(raw)


@dataclass
class ImportRow:
    term: str
    value: str
    status: str  # new（新的，預設勾）／ same（已經有一樣的）／ mine（你已經有，寫法不同：保留你的）
    own: str = ""


def plan_import(glossary: Dict[str, str], items: Sequence[Tuple[str, str]]) -> List[ImportRow]:
    have = {_norm(k): (k, v) for k, v in glossary.items()}
    rows: List[ImportRow] = []
    for t, v in items:
        mine = have.get(_norm(t))
        if mine is None:
            rows.append(ImportRow(t, v, "new"))
        elif mine[1].strip() == v.strip():
            rows.append(ImportRow(t, v, "same", mine[1]))
        else:
            rows.append(ImportRow(t, v, "mine", mine[1]))
    order = {"new": 0, "mine": 1, "same": 2}
    rows.sort(key=lambda r: order[r.status])
    return rows


def add_terms(glossary: Dict[str, str], items: Iterable[Tuple[str, str]]) -> Tuple[Dict[str, str], int]:
    """加在詞彙表後面；已經有的詞（不分大小寫）一律不改（自己的寫法優先）。回傳（新詞彙表, 加了幾個）。"""
    out = dict(glossary)
    have = {_norm(k) for k in glossary}
    added = 0
    for t, v in items:
        t, v = _clean(t), _clean(v)
        if t and _norm(t) not in have:
            out[t] = v or t
            have.add(_norm(t))
            added += 1
    return out, added


# ---------------------------------------------------------------- 搬家
@dataclass
class Places:
    config: Path
    learned: Path
    vocab: Path
    backup_root: Path

    @classmethod
    def here(cls, learned: Optional[Path] = None, vocab: Optional[Path] = None) -> "Places":
        d = Path(cfg_mod.USER_DATA_DIR)
        return cls(Path(cfg_mod.CONFIG_PATH), Path(learned or d / "learned.json"), Path(vocab or d / "vocab_book.json"), d)

    def path_of(self, name: str) -> Path:
        return {"config.json": self.config, "learned.json": self.learned, "vocab_book.json": self.vocab}[name]


@dataclass
class MovePack:
    manifest: dict
    files: Dict[str, dict] = field(default_factory=dict)

    def summary(self) -> Dict[str, int]:
        cfg = self.files.get("config.json") or {}
        learned = self.files.get("learned.json") or {}
        vocab = self.files.get("vocab_book.json") or {}
        gl = cfg.get("glossary") if isinstance(cfg.get("glossary"), dict) else {}
        return {
            "settings": 1 if cfg else 0,
            "glossary": len(gl),
            "learned": sum(len(learned.get(k) or {}) for k in ("asr_fixes", "tm", "mt_fixes") if isinstance(learned.get(k), dict)),
            "vocab": len(vocab.get("words") or {}) if isinstance(vocab.get("words"), dict) else 0,
            "keys_removed": int(self.manifest.get("keys_removed") or 0),
        }


def _read_json_file(path: Path) -> Optional[dict]:
    try:
        if not path.is_file() or path.stat().st_size > MAX_MEMBER_BYTES:
            return None
        data = json.loads(safe_file.read_text(path, 0.5))
    except safe_file.FileBusy:
        # v3.74（#102）：檔案在但讀不到。當成沒有的話，匯入會蓋掉原本的內容、匯出會少東西
        raise TeamPackError("這台的資料檔正被其他程式使用，請稍後再試。") from None
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def export_move(dest: Path, places: Places) -> MovePack:
    """這台的設定、糾正記憶、生詞本 → 搬家包（API 金鑰清空）。寫到 .part 再換名。"""
    files: Dict[str, dict] = {}
    keys_removed = 0
    cfg = _read_json_file(places.config)
    if cfg is not None:
        for k, many in zip(cfg_mod.SECRET_FIELDS, ("stt_api_keys", "translator_api_keys")):
            stored = cfg.get(many) if isinstance(cfg.get(many), dict) else {}
            keys_removed += len(stored) or (1 if cfg.get(k) else 0)
            cfg[k], cfg[many] = "", {}
        files["config.json"] = cfg
    for name in ("learned.json", "vocab_book.json"):
        data = _read_json_file(places.path_of(name))
        if data is not None:
            files[name] = data
    if not files:
        raise TeamPackError("這台還沒有任何設定可以搬。")
    manifest = {"format": MOVE_FORMAT, "version": 1, "app_version": cfg_mod.APP_VERSION,
                "config_version": int((cfg or {}).get("config_version") or cfg_mod.CONFIG_VERSION),
                "created": time.strftime("%Y-%m-%d %H:%M"), "files": sorted(files), "keys_removed": keys_removed}
    dest = Path(dest)
    tmp = dest.with_name(dest.name + ".part")
    with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr(MANIFEST, json.dumps(manifest, ensure_ascii=False, indent=1))
        for name, data in files.items():
            z.writestr(name, json.dumps(data, ensure_ascii=False, indent=1))
    os.replace(tmp, dest)
    pack = MovePack(manifest, files)
    s = pack.summary()
    _log.info("Move pack exported: %d glossary terms, %d learned, %d vocab words, %d keys left out",
              s["glossary"], s["learned"], s["vocab"], s["keys_removed"])
    return pack


def read_move(path: Path) -> MovePack:
    path = Path(path)
    try:
        if path.stat().st_size > MAX_MOVE_BYTES:
            raise TeamPackError("檔案太大，不是 EI 的搬家包。")
        z = zipfile.ZipFile(path)
    except (OSError, zipfile.BadZipFile):
        raise TeamPackError("打不開這個檔案，或它不是 EI 的搬家包。") from None
    with z:
        names = [i.filename for i in z.infolist()]
        if MANIFEST not in names or any(n not in MOVE_FILES and n != MANIFEST for n in names) or len(set(names)) != len(names):
            raise TeamPackError("這不是 EI 的搬家包（裡面有不認得的檔案）。")
        data: Dict[str, dict] = {}
        for info in z.infolist():
            if info.file_size > MAX_MEMBER_BYTES:
                raise TeamPackError("搬家包裡的檔案太大。")
            try:
                obj = json.loads(z.read(info).decode("utf-8"))
            except (ValueError, UnicodeDecodeError, zipfile.BadZipFile):
                raise TeamPackError("搬家包壞掉了（有檔案讀不出來）。") from None
            if not isinstance(obj, dict):
                raise TeamPackError("搬家包壞掉了。")
            data[info.filename] = obj
    manifest = data.pop(MANIFEST)
    if manifest.get("format") != MOVE_FORMAT:
        raise TeamPackError("這不是 EI 的搬家包。")
    try:
        ver = int(manifest.get("config_version") or 0)
    except (TypeError, ValueError):
        ver = 0
    cfgv = data.get("config.json", {}).get("config_version", ver)
    try:
        cfgv = int(float(cfgv))
    except (TypeError, ValueError):
        cfgv = 0
    if max(ver, cfgv) > cfg_mod.CONFIG_VERSION:
        raise TeamPackError(f"這個搬家包是比較新的 EI（{manifest.get('app_version', '?')}）做的，請先把這台更新到同一版或更新的版本。")
    return MovePack(manifest, data)


def _write_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".part")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, path)


def merge_config(here: Optional[dict], moved: dict) -> dict:
    out = {k: v for k, v in moved.items() if k not in KEEP_HERE}
    for k in KEEP_HERE:
        if here is not None and k in here:
            out[k] = here[k]
    return out


def merge_learned(here: Optional[dict], moved: dict) -> Tuple[dict, int]:
    out = dict(here or {})
    added = 0
    for kind in ("asr_fixes", "tm", "mt_fixes"):
        mine = dict(out.get(kind) or {}) if isinstance(out.get(kind), dict) else {}
        theirs = moved.get(kind) if isinstance(moved.get(kind), dict) else {}
        for k, v in theirs.items():
            if str(k) not in mine:
                mine[str(k)] = str(v)
                added += 1
        out[kind] = mine
    dis = [str(x) for x in (out.get("dismissed_terms") or []) if isinstance(x, str)]
    for x in moved.get("dismissed_terms") or []:
        if isinstance(x, str) and x not in dis:
            dis.append(x)
    out["dismissed_terms"] = dis
    out.setdefault("version", 1)
    return out, added


def merge_vocab(here: Optional[dict], moved: dict) -> Tuple[dict, int]:
    out = dict(here or {})
    mine = dict(out.get("words") or {}) if isinstance(out.get("words"), dict) else {}
    added = 0
    theirs = moved.get("words") if isinstance(moved.get("words"), dict) else {}
    for k, v in theirs.items():
        if k not in mine and isinstance(v, dict):
            mine[k] = v
            added += 1
    out["words"] = mine
    out.setdefault("version", 1)
    return out, added


def apply_move(pack: MovePack, places: Places) -> Dict[str, object]:
    """匯入：先備份這台原本的檔案，設定用搬家包的（這台才有意義的欄位保留這台的），糾正記憶與生詞本合併。"""
    stamp = time.strftime("%Y%m%d_%H%M%S")
    backup = places.backup_root / f"move_backup_{stamp}"
    n = 1
    while backup.exists():
        n += 1
        backup = places.backup_root / f"move_backup_{stamp}_{n}"
    here = {name: _read_json_file(places.path_of(name)) for name in MOVE_FILES}  # 動手之前全部先讀到，不會只匯入一半
    saved = []
    for name in MOVE_FILES:
        p = places.path_of(name)
        if p.is_file():
            backup.mkdir(parents=True, exist_ok=True)
            (backup / name).write_bytes(p.read_bytes())
            saved.append(name)
    result: Dict[str, object] = {"backup": str(backup) if saved else "", "settings": False, "learned_added": 0, "vocab_added": 0}
    if "config.json" in pack.files:
        _write_json(places.config, merge_config(here["config.json"], pack.files["config.json"]))
        result["settings"] = True
    if "learned.json" in pack.files:
        data, added = merge_learned(here["learned.json"], pack.files["learned.json"])
        _write_json(places.learned, data)
        result["learned_added"] = added
    if "vocab_book.json" in pack.files:
        data, added = merge_vocab(here["vocab_book.json"], pack.files["vocab_book.json"])
        _write_json(places.vocab, data)
        result["vocab_added"] = added
    _log.info("Move pack imported: settings=%s, %d learned added, %d vocab words added, backup=%s",
              result["settings"], result["learned_added"], result["vocab_added"], bool(saved))
    return result


def default_move_name() -> str:
    from . import i18n

    return f"{i18n.pick('TLT_搬家', 'TLT_move')}_{time.strftime('%Y%m%d')}{MOVE_EXT}"


def default_terms_name() -> str:
    from . import i18n

    return f"{i18n.pick('團隊詞彙', 'team_terms')}_{time.strftime('%Y%m%d')}{TERMS_EXT}"
