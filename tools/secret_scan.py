"""公開前檢查：掃描 git 追蹤的檔案裡有沒有真的 API 金鑰、真實的人名信箱、本機使用者路徑（v3.22）。

執行：.\\.venv\\Scripts\\python.exe tools\\secret_scan.py      （有問題 exit 1，逐條列出 檔案:行號）
- 金鑰：OpenAI／Groq／Google／GitHub／Slack／AWS／Hugging Face 等常見格式、私鑰檔頭。
  值裡有 test／fake／dummy／example／xxxx 等字樣的當作測試假資料。
- 信箱：只允許 example.com／contoso.com 等保留給文件用的網域與 noreply 位址。
- 路徑：C:\\Users\\<帳號> 只允許 Public／Default／<user> 這類通用名稱。
tests/test_secret_scan.py 會跑這支並驗證它抓得到植入的假金鑰。

v3.49 公開前健檢：--history 掃整個 git 歷史（所有分支與標籤看得到的每個舊版本檔案、commit 與標籤訊息、作者與提交者），
也查不該進 git 的檔案（config.json、learned*.json…）有沒有被 commit 過；輸出遮掉信箱與金鑰，只留種類、檔名與版本代號。
"""
from __future__ import annotations

import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

KEY_PATTERNS = [
    ("openai", re.compile(r"\bsk-(?:proj-|live-)?[A-Za-z0-9_-]{20,}")),
    ("groq", re.compile(r"\bgsk_[A-Za-z0-9]{20,}")),
    ("google", re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b")),
    ("github", re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{30,}|\bgithub_pat_[A-Za-z0-9_]{40,}")),
    ("slack", re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}")),
    ("aws", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("huggingface", re.compile(r"\bhf_[A-Za-z0-9]{30,}")),
    ("anthropic", re.compile(r"\bsk-ant-[A-Za-z0-9_-]{20,}")),
    ("private-key", re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH |DSA )?PRIVATE KEY-----")),
]
# v3.69：3.64 的測試寫死過「sk-old-PC-key-1234567890」「…-0987654321」這種假金鑰（3.65 起改成執行時才組出來，歷史裡還在）
FAKE_HINT = re.compile(r"test|fake|dummy|example|sample|placeholder|xxxx|0123456789|1234567890|0987654321|9876543210|abcdef|your[-_]?key", re.I)

EMAIL = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
EMAIL_OK_DOMAINS = ("example.com", "example.co", "example.org", "example.net", "contoso.com", "fabrikam.com", "users.noreply.github.com")
EMAIL_OK_EXACT = ("noreply@anthropic.com", "git@github.com", "nvidia-compute-license-questions@nvidia.com",  # 最後三個：NVIDIA 授權條文（app/licenses）裡的官方聯絡處和 zlib 作者
                  "jloup@gzip.org", "madler@alumni.caltech.edu")

USER_PATH = re.compile(r"[A-Za-z]:[\\/]{1,2}Users[\\/]{1,2}([^\\/\s\"'<>|*?:]+)", re.I)
USER_PATH_OK = {"public", "bob", "alice", "default", "<user>", "user", "username", "<username>", "you", "%username%", "{user}", "$env"}

TEXT_EXT = {".py", ".md", ".txt", ".json", ".jsonl", ".qml", ".iss", ".ps1", ".bat", ".cmd", ".toml", ".cfg", ".ini",
            ".yml", ".yaml", ".spec", ".js", ".html", ".css", ".csv", ".gitignore", ".gitattributes", ""}


def tracked_files(root: Path = ROOT) -> list[Path]:
    out = subprocess.run(["git", "ls-files", "-z"], cwd=root, capture_output=True, check=True).stdout
    return [root / p for p in out.decode("utf-8").split("\0") if p]


def scan_text(text: str, name: str = "") -> list[str]:
    """回傳問題清單（"kind: 片段"）。給測試直接呼叫。"""
    hits: list[str] = []
    for kind, pat in KEY_PATTERNS:
        for m in pat.finditer(text):
            if kind != "private-key" and FAKE_HINT.search(m.group(0)):
                continue
            hits.append(f"key/{kind}: {m.group(0)[:12]}…")
    # 各元件的授權全文（原樣照抄才算數）裡有作者自己留的聯絡信箱：只有這個資料夾不查信箱，金鑰和路徑照查
    for m in () if name.startswith("app/licenses/third-party/") else EMAIL.finditer(text):
        addr = m.group(0).lower()
        dom = addr.split("@", 1)[1]
        if addr in EMAIL_OK_EXACT or any(dom == d or dom.endswith("." + d) for d in EMAIL_OK_DOMAINS):
            continue
        if re.fullmatch(r"[a-z0-9.-]+@\d+\.\d+\.\d+", addr) or dom.endswith((".png", ".jpg", ".svg", ".example", ".invalid", ".test")):
            continue  # 套件版本（pkg@1.2.3）、圖檔名、保留給文件用的頂級網域（RFC 2606）
        hits.append(f"email: {m.group(0)}")
    for m in USER_PATH.finditer(text):
        if m.group(1).lower().strip("$") in USER_PATH_OK or m.group(1).startswith(("%", "{", "$", "<")):
            continue
        hits.append(f"user-path: {m.group(0)}")
    return hits


def scan_repo(root: Path = ROOT) -> list[str]:
    problems: list[str] = []
    for f in tracked_files(root):
        if f.suffix.lower() not in TEXT_EXT or not f.is_file():
            continue
        try:
            text = f.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            continue
        rel = f.relative_to(root).as_posix()
        for i, line in enumerate(text.splitlines(), 1):
            for h in scan_text(line, rel):
                problems.append(f"{rel}:{i}: {h}")
    return problems


# v3.49：絕不能 commit 的使用者資料（CLAUDE.md、.gitignore）
FORBIDDEN_FILES = re.compile(r"(^|/)(config\.json|learned[^/]*\.json|marks[^/]*\.jsonl|window_geometry\.json|vocab_book[^/]*\.json"
                             r"|[^/]*\.env|credentials[^/]*\.json|id_(rsa|ed25519)[^/]*)$", re.I)
NUL, SEP = "\x00", "\x01"


def mask(hit: str) -> str:
    """輸出用：信箱只留第一個字和網域最後一段，金鑰只留種類，路徑不留帳號（不把找到的東西印出來）。"""
    kind, _, val = hit.partition(": ")
    if kind == "email":
        local, _, dom = val.partition("@")
        return f"email: {local[:1]}***@***.{dom.rsplit('.', 1)[-1]}"
    if kind.startswith("key/"):
        return f"{kind}: ***"
    if kind == "user-path":
        return "user-path: C:/Users/***"
    return hit


def _git(root: Path, *args: str, data: bytes | None = None) -> bytes:
    return subprocess.run(["git", *args], cwd=root, capture_output=True, check=True, input=data).stdout


def _blobs(root: Path) -> list[tuple[str, str]]:
    """所有分支、標籤看得到的檔案版本（同一內容只算一次）：(sha, 路徑)。"""
    seen: dict[str, str] = {}
    for ln in _git(root, "rev-list", "--all", "--objects").decode("utf-8", "replace").splitlines():
        sha, _, path = ln.partition(" ")
        if path and sha not in seen:
            seen[sha] = path
    kinds = _git(root, "cat-file", "--batch-check=%(objectname) %(objecttype)", data="\n".join(seen).encode() + b"\n")
    blobs = {ln.split()[0] for ln in kinds.decode().splitlines() if ln.endswith(" blob")}
    return [(s, p) for s, p in seen.items() if s in blobs]


def scan_history(root: Path = ROOT) -> list[str]:
    """整個歷史：每個檔案版本、不該 commit 的檔名、commit／標籤訊息、作者與提交者。回傳遮過的問題清單。"""
    problems: list[str] = []
    blobs = _blobs(root)
    for sha, path in blobs:
        if FORBIDDEN_FILES.search(path):
            problems.append(f"{path}@{sha[:8]}: forbidden-file")
    want = [(s, p) for s, p in blobs if Path(p).suffix.lower() in TEXT_EXT or Path(p).name.startswith(".")]
    out = _git(root, "cat-file", "--batch", data="\n".join(s for s, _ in want).encode() + b"\n")
    pos = 0
    for sha, path in want:
        nl = out.index(b"\n", pos)
        size = int(out[pos:nl].split()[2])
        body = out[nl + 1: nl + 1 + size]
        pos = nl + 1 + size + 1
        try:
            text = body.decode("utf-8")
        except UnicodeDecodeError:
            continue
        for i, line in enumerate(text.splitlines(), 1):
            for h in scan_text(line, path):
                problems.append(f"{path}@{sha[:8]}:{i}: {mask(h)}")
    log = _git(root, "log", "--all", "--format=%H%x00%an <%ae>%x00%cn <%ce>%x00%B%x01").decode("utf-8", "replace")
    for rec in log.split(SEP):
        parts = rec.strip("\n").split(NUL)
        if len(parts) < 4:
            continue
        for label, text in (("author", parts[1]), ("committer", parts[2]), ("message", NUL.join(parts[3:]))):
            for hit in scan_text(text):
                problems.append(f"commit {parts[0][:8]} {label}: {mask(hit)}")
    tags = _git(root, "for-each-ref", "refs/tags", "--format=%(refname:short)%00%(taggername) %(taggeremail)%00%(contents)%01")
    for rec in tags.decode("utf-8", "replace").split(SEP):
        parts = rec.strip("\n").split(NUL)
        if len(parts) >= 3:
            for hit in scan_text(parts[1] + "\n" + NUL.join(parts[2:])):
                problems.append(f"tag {parts[0]}: {mask(hit)}")
    return problems


def history_stats(root: Path = ROOT) -> dict:
    return {"commits": len(_git(root, "rev-list", "--all").splitlines()),
            "files": len(_blobs(root)), "tags": len(_git(root, "tag").splitlines())}


def main() -> int:
    if "--history" in sys.argv:
        problems = scan_history()
        for p in problems:
            print(p)
        st = history_stats()
        print(f"secret_scan --history: {len(problems)} problem(s) in {st['commits']} commits, {st['files']} file versions, {st['tags']} tags")
        return 1 if problems else 0
    problems = scan_repo()
    for p in problems:
        print(p)
    print(f"secret_scan: {len(problems)} problem(s) in tracked files")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
