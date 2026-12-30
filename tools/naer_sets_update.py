"""v3.26 更新「國教院學術名詞」辭典包的檔案清單（app/data/naer_sets.txt）。

到政府資料開放平臺（data.gov.tw）查國家教育研究院的學術名詞資料集，把每個 CSV 的檔名與領域名稱寫成清單。
App 下載辭典包時照這份清單到 opendata.naer.edu.tw 抓檔（授權：政府資料開放授權條款第 1 版）。
只在國教院增刪資料集時才需要重跑。

用法：.venv\\Scripts\\python.exe tools\\naer_sets_update.py [--dry]
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app import term_dicts  # noqa: E402

OUT = ROOT / "app" / "data" / "naer_sets.txt"
SEARCH = "https://data.gov.tw/api/front/dataset/list"
DATASET = "https://data.gov.tw/api/v2/rest/dataset/{}"
PREFIX = "國家教育研究院-"


def subject_name(file_stem: str) -> str:
    """「電機工程學術名詞」→ 電機工程；「兩岸對照名詞-計算機學術名詞」→ 計算機；「資訊名詞-高中含以下資訊學術名詞」→ 資訊。"""
    group, _, last = file_stem.rpartition("-")
    name = re.sub(r"(學術名詞|術名詞)$", "", last)
    name = re.sub(r"^(高中\(?含\)?以下|兩岸中小學教科書|兩岸)", "", name)
    if not name or name in ("新編",):
        name = re.sub(r"名詞$", "", group.split("-")[-1])
    return name or file_stem


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    dry = "--dry" in sys.argv
    with httpx.Client(timeout=30, follow_redirects=True, headers={"User-Agent": "dictionary-list-check/1.0"}) as c:
        body = {"bool": [{"fulltext": {"value": "國家教育研究院 學術名詞"}}], "filter": [], "page_num": 1, "page_limit": 500, "tids": [], "sort": "_score_desc"}
        rows = ((c.post(SEARCH, json=body).json().get("payload") or {}).get("search_result")) or []
        ids = sorted({int(r["nid"]) for r in rows if r.get("nid")})
        print(f"搜尋到 {len(ids)} 個資料集")
        files = {}
        for i in ids:
            res = (c.get(DATASET.format(i)).json().get("result")) or {}
            if PREFIX not in (res.get("title") or "") or str(res.get("license")) != "1":
                continue
            for d in res.get("distribution") or []:
                url = d.get("resourceDownloadUrl") or ""
                fields = [f.get("name") for f in d.get("resourceField") or []]
                if (d.get("resourceFormat") or "").upper() != "CSV" or not url.startswith(term_dicts.NAER_BASE + PREFIX) or not url.endswith(".csv"):
                    continue
                if "英文名稱" not in fields or "中文名稱" not in fields:
                    continue
                stem = url[len(term_dicts.NAER_BASE + PREFIX):-4]
                files[stem] = subject_name(stem)
    lines = [f"{subj}\t{stem}" for stem, subj in sorted(files.items())]
    print(f"{len(lines)} 個檔案")
    for ln in lines:
        print("  " + ln)
    if not dry:
        head = "# 國教院學術名詞（opendata.naer.edu.tw，政府資料開放授權條款第 1 版）。格式：領域<TAB>檔名（不含「國家教育研究院-」與 .csv）。由 tools/naer_sets_update.py 產生。\n"
        OUT.write_text(head + "\n".join(lines) + "\n", encoding="utf-8", newline="\n")
        print("已寫入", OUT)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
