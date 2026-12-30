"""v3.74（#102）：讀使用者的資料檔時，「暫時讀不到」跟「內容壞掉」分開。

開啟時檔案被別的程式（備份、同步、防毒）鎖住，以前當成檔案壞掉：這次用空的／預設值，之後一存檔就把原本的內容蓋掉。
現在：鎖住先等一下再讀；還是讀不到就丟 FileBusy，呼叫端這次用空的，但不能拿空的去覆蓋原檔。
"""
from __future__ import annotations

import time
from pathlib import Path

RETRY_GAP_S = 0.1
CONFIG_WAIT_S = 3.0  # 設定檔最重要，等久一點（主畫面還沒出來；要短於 UI 監看的 3.5 秒）
DATA_WAIT_S = 1.0  # 生詞本、糾正記憶


class FileBusy(OSError):
    """檔案在，但現在讀不到（被鎖住、沒有權限、磁碟暫時沒回應）。不是內容壞掉。"""


def read_text(path: Path, wait_s: float = 0.0) -> str:
    """讀 UTF-8 文字檔。沒有這個檔 → FileNotFoundError；讀不到 → 最多等 wait_s 秒，還是不行 → FileBusy；
    編碼不對 → UnicodeDecodeError（內容壞掉，由呼叫端處理）。"""
    deadline = time.monotonic() + max(0.0, wait_s)
    while True:
        try:
            text = Path(path).read_text(encoding="utf-8")
            return text[1:] if text.startswith("\ufeff") else text  # v3.75（#105）：別的編輯器存成帶 BOM 的 UTF-8 不是壞掉
        except FileNotFoundError:
            raise
        except OSError as exc:
            if time.monotonic() >= deadline:
                raise FileBusy(f"{type(exc).__name__}: {Path(path).name}") from exc
        time.sleep(RETRY_GAP_S)
