"""v3.26 本機辭典實機檢查：真的下載、建索引、查詢，量時間與大小。

  .venv\\Scripts\\python.exe tools\\term_dict_probe.py --install            真的下載兩個辭典包到 tests\\_artifacts\\dicts\\packs（約 40 MB 流量）
  .venv\\Scripts\\python.exe tools\\term_dict_probe.py firmware 韌體 ...     用那裡裝好的辭典查（不連網）
  加 --installed 改查這台電腦上 App 已安裝的辭典包。
"""
from __future__ import annotations

import argparse
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app import term_dicts as td  # noqa: E402

BASE = ROOT / "tests" / "_artifacts" / "dicts" / "packs"
SAMPLES = ["firmware", "machine learning", "bill of materials", "latency", "beamforming", "stakeholder", "amortization", "software",
           "Chancellor of the Exchequer", "Kubernetes", "printed circuit boards", "real-time", "the cloud",
           "韌體", "機器學習", "利害關係人", "財政大臣", "軟體", "软件"]


def local_client():
    """假的下載端：照網址從 tests\_artifacts\dicts 拿先前下載的原始檔。"""
    import json

    import httpx

    raw = ROOT / "tests" / "_artifacts" / "dicts"
    by_url = {m["url"]: raw / "naer" / f"{m['id']}.csv" for m in json.loads((raw / "naer" / "_datasets.json").read_text(encoding="utf-8"))}
    by_url[td.CEDICT_URL] = raw / "cedict" / "cedict.txt.gz"

    def handler(request: httpx.Request) -> httpx.Response:
        from urllib.parse import unquote

        path = by_url.get(unquote(str(request.url)))
        return httpx.Response(200, content=path.read_bytes()) if path and path.is_file() else httpx.Response(404)

    return httpx.Client(transport=httpx.MockTransport(handler))


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser()
    ap.add_argument("terms", nargs="*")
    ap.add_argument("--install", action="store_true")
    ap.add_argument("--installed", action="store_true")
    ap.add_argument("--local", action="store_true", help="--install 時不連網：用 tests\_artifacts\dicts 裡先前下載的原始檔（開發時重建索引用）")
    ap.add_argument("--target", default="")
    a = ap.parse_args()
    base = None if a.installed else BASE
    if a.install:
        BASE.mkdir(parents=True, exist_ok=True)
        for pid in td.PACK_IDS:
            pack = td.DictPack(BASE, pid)
            last = [""]

            def prog(p, s, last=last):
                if s != last[0] and (p in (0.0,) or int(p * 20) != int(getattr(prog, "p", -1) * 20)):
                    print(f"   {p * 100:5.1f}%  {s}")
                prog.p, last[0] = p, s

            t0 = time.perf_counter()
            try:
                pack.install(prog, threading.Event(), client=local_client() if a.local else None)
            except td.PackError as exc:
                print(f"{pid}: 失敗 {exc}")
                return 1
            mb = sum(f.stat().st_size for f in pack.dir.rglob("*") if f.is_file()) / 1048576
            print(f"{pid}: {time.perf_counter() - t0:.1f} 秒，磁碟 {mb:.1f} MB，{pack.meta()}")
    print("已安裝：", td.installed(base))
    for term in a.terms or SAMPLES:
        target = a.target or ("en" if td.term_script(term) == "zh" else "zh-TW")
        t0 = time.perf_counter()
        got = td.lookup(term, target, base)
        ms = (time.perf_counter() - t0) * 1000
        print(f"{term} → {target}  ({ms:.1f} ms, {len(got)} 個)")
        for c in got:
            print(f"    {c.text}　{c.note}　〔{c.source}〕")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
