"""找出畫面上會出現、但對照表裡沒有翻譯的中文（只讀原始碼，不開視窗）。

執行：.\\.venv\\Scripts\\python.exe tools\\i18n_scan.py            列出還沒翻的
      .\\.venv\\Scripts\\python.exe tools\\i18n_scan.py --write    把列出的都記成「不是介面文字」（先逐條看過再用）

做法：讀 app/*.py 的每個中文字串與 QML 的 tx("…")，把 {變數} 換成 7 之後查十種語言的對照表。
略過：註解與說明字串、寫進紀錄檔的、正規表示式與比對用的、pick(中文, 英文) 這種兩種都寫好的。
剩下不是給人看的（給模型的提示、詞庫、會議軟體的介面字）列在 tools/i18n_not_ui.json。
tests/test_i18n_scan.py 用同一份規則：新加的中文字沒翻，測試就會失敗。
"""
from __future__ import annotations

import ast
import json
import re
import sys
from pathlib import Path
from typing import Dict, List, Optional, Tuple

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from app import i18n  # noqa: E402

ALLOW = ROOT / "tools" / "i18n_not_ui.json"
CJK = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff]")
DATA_FILES = {"i18n.py", "zh_script.py", "half_sentence.py"}  # 整個檔案都是詞庫或轉換表
SKIP_CALLS = {"pick", "_z", "z", "compile", "startswith", "endswith", "fullmatch", "match", "findall", "finditer", "search", "sub",
              "split", "index", "find", "count", "replace", "strip", "lstrip", "rstrip", "frozenset"}
Row = Tuple[str, int, str]


def _text(n: ast.AST) -> Optional[str]:
    if isinstance(n, ast.Constant) and isinstance(n.value, str):
        return n.value
    if isinstance(n, ast.JoinedStr):
        return "".join(str(v.value) if isinstance(v, ast.Constant) else "7" for v in n.values)
    return None


def _skipped(n: ast.AST, parent: Dict[ast.AST, ast.AST]) -> bool:
    q = n
    while q in parent and not isinstance(parent[q], ast.stmt):
        q = parent[q]
        if isinstance(q, ast.Compare):
            return True
        if isinstance(q, ast.Call):
            name = ast.unparse(q.func)
            if "log" in name.split(".")[0].lower() or name.split(".")[-1] in SKIP_CALLS:
                return True
    return False


def scan_python(path: Path) -> List[Row]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    parent = {c: n for n in ast.walk(tree) for c in ast.iter_child_nodes(n)}
    out: List[Row] = []
    for n in ast.walk(tree):
        s = _text(n)
        if not s or not CJK.search(s) or isinstance(parent.get(n), (ast.JoinedStr, ast.Expr)) or _skipped(n, parent):
            continue
        out.append((path.name, n.lineno, s))
    return out


def scan_qml(path: Path) -> List[Row]:
    out: List[Row] = []
    for i, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        code = re.sub(r"(^|\s)//.*$", "", line)
        out += [(path.name, i, json.loads(f'"{m}"')) for m in re.findall(r'"((?:[^"\\]|\\.)*)"', code) if CJK.search(m)]
    return out


def all_rows() -> List[Row]:
    rows: List[Row] = []
    for p in sorted((ROOT / "app").glob("*.py")):
        if p.name not in DATA_FILES:
            rows += scan_python(p)
    for p in sorted((ROOT / "app" / "qml").glob("*.qml")):
        rows += scan_qml(p)
    return rows


def allowed() -> Dict[str, List[str]]:
    return json.loads(ALLOW.read_text(encoding="utf-8")) if ALLOW.exists() else {}


def missing(lang: str = "en", use_allow: bool = True) -> List[Row]:
    """lang 的對照表查不到的字。非英文語言查不到會退回英文，這裡也算缺。"""
    allow = allowed() if use_allow else {}
    tb = i18n._table(lang)
    out = []
    for name, line, s in all_rows():
        if s in allow.get(name, ()):
            continue
        if lang == "en":
            bad = CJK.search(tb.translate(s).replace("蕩然無效 → 蕩然無存", ""))
        else:
            bad = tb.lookup(s) is None and i18n._table("en").lookup(s) is not None
        if bad:
            out.append((name, line, s))
    return out


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8")
    rows = missing()
    for name, line, s in rows:
        print(f"{name}:{line}  {s!r}")
    print(f"{len(rows)} 條沒有英文翻譯")
    if "--write" in sys.argv:
        data = {k: set(v) for k, v in allowed().items()}
        for name, _line, s in rows:
            data.setdefault(name, set()).add(s)
        ALLOW.write_text(json.dumps({k: sorted(v) for k, v in sorted(data.items())}, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
