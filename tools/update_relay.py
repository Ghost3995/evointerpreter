"""v3.75 公開之前在這台電腦上試一鍵更新：把一個資料夾（update.json＋安裝檔）用跟 GitHub Release 一樣的網址送出來。

  python tools/update_relay.py 資料夾 [--port 8790]
  python tools/update_relay.py 資料夾 --from-release v4.0.0   先用這台的 gh 登入把私有 release 的檔案抓到資料夾
然後用 TLT_UPDATE_TEST=http://127.0.0.1:8790 開 App。只聽 127.0.0.1；只送 update.json 和裡面寫的那個安裝檔；登入資料不會離開 gh。
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app import self_update, signed_update as su  # noqa: E402


def make_server(folder: Path, port: int = 0) -> ThreadingHTTPServer:
    raw, _sig = su.open_envelope((folder / "update.json").read_bytes())
    d = json.loads(raw)
    files = {"/latest/download/update.json": folder / "update.json",
             f"/download/v{d['version']}/{d['file']}": folder / Path(d["file"]).name}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt, *args) -> None:
            pass

        def do_GET(self) -> None:
            path = files.get(self.path)
            if path is None or not path.is_file():
                self.send_error(404)
                return
            size, start = path.stat().st_size, 0
            m = re.fullmatch(r"bytes=(\d+)-", self.headers.get("Range", ""))
            if m and int(m.group(1)) < size:
                start = int(m.group(1))
                self.send_response(206)
                self.send_header("Content-Range", f"bytes {start}-{size - 1}/{size}")
            else:
                self.send_response(200)
            self.send_header("Content-Length", str(size - start))
            self.end_headers()
            try:
                with path.open("rb") as f:
                    f.seek(start)
                    while chunk := f.read(1 << 18):
                        self.wfile.write(chunk)
            except OSError:
                pass  # App 取消下載

    return ThreadingHTTPServer(("127.0.0.1", port), Handler)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("folder", type=Path)
    ap.add_argument("--port", type=int, default=8790)
    ap.add_argument("--from-release", metavar="TAG")
    a = ap.parse_args()
    if a.from_release:
        a.folder.mkdir(parents=True, exist_ok=True)
        subprocess.run(["gh", "release", "download", a.from_release, "-R", self_update.UPDATE_REPO, "-D", str(a.folder), "--clobber"], check=True)
    srv = make_server(a.folder, a.port)
    print(f"{self_update.TEST_ENV}=http://127.0.0.1:{srv.server_port}")
    srv.serve_forever()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
