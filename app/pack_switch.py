"""v4.0.10 離線包「停用／啟用」：檔案留在電腦上，只是不拿來用（不想用某一包時不必刪掉、想用時不必重新下載）。

- 停用的包記在離線包資料夾的 disabled_packs.json（只有代號）。不放 config.json：設定視窗和其他程式碼拿的是設定的副本，
  存設定時會蓋掉；離線包又有好幾個管理物件（管線、翻譯、畫面），記在這裡大家看到的是同一份。
- 「裝了沒」（is_installed）只看檔案，不受停用影響：停用的包不會再被問要不要下載、也不會重新下載。
  要不要拿來用，一律問 is_off()。
- 只有使用者按按鈕才會改（下載完成、刪除時清掉記號）；程式自己不會停用或啟用任何一包（鐵則 U1）。
"""
from __future__ import annotations

import json
import os
import threading
from pathlib import Path
from typing import Dict, Optional, Set

from . import config as cfg_mod
from .diagnostics import get_logger

_log = get_logger("tlt.pack_switch")

FILE_NAME = "disabled_packs.json"
# 要靠另一包才能用的：那一包停用，這一包也跟著不用（代號寫在這裡，避免互相 import；tests/test_pack_switch.py 會核對）
NEEDS: Dict[str, tuple] = {"hymt3_7b": ("hymt3", "cuda12"), "asr_igpu_small": ("asr_igpu",)}

_LOCK = threading.Lock()
_CACHE: Dict[str, Set[str]] = {}


def _base(base_dir: Optional[Path]) -> Path:
    return Path(base_dir) if base_dir is not None else Path(cfg_mod.OFFLINE_MODELS_DIR)


def _load_locked(base: Path) -> Set[str]:
    key = os.path.normcase(os.path.abspath(base))
    got = _CACHE.get(key)
    if got is None:
        got = set()
        try:
            data = json.loads((base / FILE_NAME).read_text(encoding="utf-8"))
            got = {str(x) for x in data["disabled"]}
        except FileNotFoundError:
            pass
        except Exception as exc:  # noqa: BLE001 — 檔案壞了就當作都啟用
            _log.warning("Disabled-pack list unreadable, all packs stay on: %s", type(exc).__name__)
        _CACHE[key] = got
    return got


def switched_off(pack_id: str, base_dir: Optional[Path] = None) -> bool:
    """使用者把這一包停用了（只看它自己）。"""
    base = _base(base_dir)
    with _LOCK:
        return pack_id in _load_locked(base)


def blocked_by(pack_id: str, base_dir: Optional[Path] = None) -> str:
    """這一包自己沒停用，但它要靠的那一包停用了 → 那一包的代號；沒有就回空字串。"""
    return next((n for n in NEEDS.get(pack_id, ()) if switched_off(n, base_dir)), "")


def is_off(pack_id: str, base_dir: Optional[Path] = None) -> bool:
    """現在不能拿來用：自己停用了，或它要靠的那一包停用了。"""
    return switched_off(pack_id, base_dir) or bool(blocked_by(pack_id, base_dir))


def set_off(pack_id: str, off: bool, base_dir: Optional[Path] = None) -> bool:
    """停用／啟用。回傳有沒有改變。寫不進磁碟時這次執行照樣有效，只是下次開啟會忘記（記在紀錄檔）。"""
    base = _base(base_dir)
    with _LOCK:
        cur = _load_locked(base)
        if (pack_id in cur) == bool(off):
            return False
        (cur.add if off else cur.discard)(pack_id)
        path = base / FILE_NAME
        try:
            base.mkdir(parents=True, exist_ok=True)
            tmp = path.with_name(FILE_NAME + ".tmp")
            tmp.write_text(json.dumps({"disabled": sorted(cur)}), encoding="utf-8")
            os.replace(tmp, path)
        except OSError as exc:
            _log.warning("Disabled-pack list could not be saved: %s", type(exc).__name__)
    _log.info("Offline pack %s: %s", "disabled" if off else "enabled", pack_id)
    return True
