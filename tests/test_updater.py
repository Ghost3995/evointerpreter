"""版本更新檢查回歸測試（模擬 GitHub 回應 + 真實查詢）。

執行：.\.venv\Scripts\python.exe tests\test_updater.py
"""
import sys
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app import updater  # noqa: E402
from app.config import APP_VERSION, PROJECT_REPO  # noqa: E402


def check(name, cond, detail=""):
    print(f"  {'PASS' if cond else 'FAIL'}  {name}{('  -> ' + str(detail)[:200]) if detail and not cond else ''}")
    return bool(cond)


def mock_client(status, payload=None, exc=None):
    def handler(request):
        if exc:
            raise exc
        return httpx.Response(status, json=payload or {})

    return httpx.Client(transport=httpx.MockTransport(handler))


def main() -> int:
    ok = True
    print("[version parsing]")
    ok &= check("v3.4.0 / 3.4 / v3.4.0-beta", updater.parse_version("v3.4.0") == (3, 4, 0) and updater.parse_version("3.4") == (3, 4, 0) and updater.parse_version("v3.4.0-beta") == (3, 4, 0))
    ok &= check("3.10.0 is newer than 3.9.9 (numeric, not text)", updater.is_newer("v3.10.0", "3.9.9") and not updater.is_newer("v3.4.0", "3.4.0"))
    ok &= check("garbage tag is never 'newer'", not updater.is_newer("latest", "3.4.0"))

    print("[mocked GitHub responses]")
    info = updater.fetch_latest("o/r", client=mock_client(200, {"tag_name": "v99.0.0", "html_url": "https://github.com/o/r/releases/tag/v99.0.0", "name": "v99"}))
    ok &= check("newer release parsed", info.version == "99.0.0" and updater.is_newer(info.version) and info.url.endswith("v99.0.0"), info)
    cur = updater.fetch_latest("o/r", client=mock_client(200, {"tag_name": f"v{APP_VERSION}"}))
    ok &= check("same version is not an update", not updater.is_newer(cur.version))
    for status, word in ((404, "請晚點再試"), (403, "限制"), (500, "500")):
        try:
            updater.fetch_latest("o/r", client=mock_client(status))
            ok &= check(f"HTTP {status} raises", False)
        except updater.UpdateCheckError as e:
            ok &= check(f"HTTP {status} -> friendly message", word in str(e), str(e))
    try:
        updater.fetch_latest("o/r", client=mock_client(0, exc=httpx.ConnectError("offline")))
        ok &= check("network failure raises", False)
    except updater.UpdateCheckError as e:
        ok &= check("network failure -> friendly message", "無法連線" in str(e), str(e))

    print("[real GitHub]")
    try:
        updater.fetch_latest(PROJECT_REPO)
        print(f"  INFO  {PROJECT_REPO} is public: update check works for everyone")
    except updater.UpdateCheckError as e:
        ok &= check(f"private repo {PROJECT_REPO} -> 說清楚現在查不到、可以去哪裡看", "請晚點再試" in str(e) and f"github.com/{PROJECT_REPO}/releases" in str(e), str(e))
        # v3.24.1：沒加入專案的人按「立即檢查更新」，以前跳「repo 尚未公開或尚無 release」看不懂
        ok &= check("查不到公開版本的訊息不用 repo／release 這種術語", not {"repo", "release"} & set(str(e).split("github.com/")[0].lower().split()), str(e))
        from app import i18n

        en = i18n.t_en(f"無法檢查更新：{e}")
        ok &= check("英文介面整句有翻譯", not i18n.has_cjk(en) and "Try again later" in en, en)
    try:
        pub = updater.fetch_latest("astral-sh/uv")
        ok &= check(f"public repo parsed (astral-sh/uv latest = {pub.version})", bool(updater.parse_version(pub.version)) and pub.url.startswith("https://github.com/"), pub)
    except updater.UpdateCheckError as e:
        print(f"  SKIP  public repo check unavailable ({e})")

    print("ALL_UPDATER_CHECKS_PASSED" if ok else "UPDATER_CHECKS_FAILED")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
