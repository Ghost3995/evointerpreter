"""v3.26 本機辭典：加專有名詞時先查裝在這台電腦上的辭典（不連網），維基只當補充。

除了維基，也用公開的開源字典當來源；不預設下載（初始安裝檔不變大），由使用者看提示自己決定要不要下載。

兩個辭典包（都不放進安裝檔；使用者在提示或 📦 離線包按下載才抓，抓完在本機建成 SQLite 索引）：
- `dict_naer` 國教院學術名詞：英中對照，129 個領域、約 160 萬筆，台灣用語（韌體、機器學習、利害關係人…）。
  來源 opendata.naer.edu.tw（政府資料開放授權條款第 1 版），檔案清單在 app/data/naer_sets.txt。
- `dict_cedict` CC-CEDICT：中英對照約 12.5 萬筆（CC BY-SA 4.0，mdbg.net）。中文查英文用詞條；英文查中文用英文解釋反查。

辭典內容會更新，沒辦法釘 SHA256。改成：只接受 https 而且最後落在指定網域、每個檔案有大小上限、
照格式解析後筆數要夠才算裝好；內容只當資料查詢（SQL 用參數），不執行。
查詢只在本機，不送出任何東西；log 只記筆數。
"""
from __future__ import annotations

import csv
import gzip
import io
import logging
import re
import shutil
import sqlite3
import threading
from contextlib import closing
from pathlib import Path
from typing import Callable, Iterable, Iterator, List, Optional, Tuple

from . import i18n, pack_switch, zh_script
from .config import APP_VERSION, OFFLINE_MODELS_DIR
from .term_lookup import Candidate, term_script

_log = logging.getLogger(__name__)

NAER_PACK_ID = "dict_naer"
CEDICT_PACK_ID = "dict_cedict"
PACK_IDS = (NAER_PACK_ID, CEDICT_PACK_ID)
DB_NAME = "terms.db"
SCHEMA = "1"

SRC_NAER = "國教院學術名詞"
SRC_CEDICT = "CC-CEDICT"
URL_NAER = "https://terms.naer.edu.tw/"
URL_CEDICT = "https://cc-cedict.org/"

NAER_BASE = "https://opendata.naer.edu.tw/學術名詞/"
NAER_PREFIX = "國家教育研究院-"
NAER_SETS_FILE = Path(__file__).resolve().parent / "data" / "naer_sets.txt"
CEDICT_URL = "https://www.mdbg.net/chinese/export/cedict/cedict_1_0_ts_utf-8_mdbg.txt.gz"
ALLOWED_HOSTS = {"opendata.naer.edu.tw", "www.mdbg.net"}
USER_AGENT = f"EvoInterpreter/{APP_VERSION} (dictionary pack download)"

# 實測（2026-12-07）：國教院 131 個資料集、112.6 MB、160 萬筆，伺服器有壓縮，實際傳輸約三分之一；CC-CEDICT 4.0 MB、12.5 萬筆
DOWNLOAD_MB = {NAER_PACK_ID: 36.0, CEDICT_PACK_ID: 4.0}
NAER_FILE_CAP = 60 * 1024 * 1024  # 最大的一個檔（電機工程）13 MB
CEDICT_GZ_CAP = 30 * 1024 * 1024
CEDICT_TEXT_CAP = 120 * 1024 * 1024
NAER_MIN_ROWS = 800_000
# 不替中文那一欄建索引：索引會讓辭典從約 65 MB 變 125 MB；中文查英文（少用）整表掃一次約 0.1 秒，可以接受
NAER_MIN_FILE_RATIO = 0.9  # 國教院偶爾改檔名：少幾個領域還是能用，少太多就算失敗
CEDICT_MIN_ROWS = 90_000
MAX_LOCAL = 10  # 一次最多列幾個本機候選
MAX_PER_SOURCE = 6
MAX_TEXT = 40

_WS = re.compile(r"\s+")
_LEAD_NUM = re.compile(r"^\(?\d{1,2}[).]\s+")
_HAN = re.compile(r"[㐀-鿿]")
_PAREN = re.compile(r"\s*[（(][^（）()]*[）)]")
_ZH_SPLIT = re.compile(r"[；;]")
_ZH_LEAD_NUM = re.compile(r"^\(?\d{1,2}[.)、]\s*")  # 「2.滑鼠」
_EN_BRACE = re.compile(r"\s*\{[^{}]*\}")  # 「hard disk{=HD}」
_BRACKET = re.compile(r"[\[\]〔〕［］{}<>=]")  # 「實時[的]」這種可省略字記號、亂碼
_ZH_SOFT_SPLIT = re.compile(r"[，,、]")
_CEDICT_LINE = re.compile(r"^(\S+) (\S+) \[([^\]]*)\] /(.*)/\s*$")
_GLOSS_SKIP = ("CL:", "variant of", "old variant of", "see ", "see also", "abbr. for", "used in ", "erhua variant", "also written",
               "also pr.", "Taiwan pr.", "Japanese variant", "archaic variant", "same as ", "surname ")
_ARTICLES = ("to ", "a ", "an ", "the ")


class PackError(RuntimeError):
    """辭典包裝不起來；訊息是給使用者看的（會出現在離線包清單的狀態欄）。"""


class _Cancelled(Exception):
    pass


# ---------------------------------------------------------------- 文字整理
def en_key(text: str) -> str:
    """英文查詢鍵：不分大小寫、連字號當空白、去掉開頭的編號「(1) 」與頭尾標點。"""
    t = (text or "").replace("‐", "-").replace("–", "-").replace("—", "-").replace("’", "'")
    t = _WS.sub(" ", t).strip().casefold()
    t = _LEAD_NUM.sub("", t).replace("-", " ")
    return _WS.sub(" ", t).strip(" .,:;")


def zh_pieces(text: str) -> List[str]:
    """「塑體；韌體」→ [塑體, 韌體]；「等待時間，潛伏期」也拆；去掉後面的括號說明；沒有漢字或太長的不要。"""
    out: List[str] = []
    for part in _ZH_SPLIT.split(text or ""):
        subs = _ZH_SOFT_SPLIT.split(part)
        if not (len(subs) > 1 and all(_HAN.search(s) and len(s.strip()) <= 12 for s in subs)):
            subs = [part]
        for s in subs:
            s = _ZH_LEAD_NUM.sub("", _PAREN.sub("", s).strip()).strip(" 　\t.。")
            if s and len(s) <= MAX_TEXT and _HAN.search(s) and not _BRACKET.search(s) and s not in out:
                out.append(s)
    return out


def en_pieces(text: str) -> List[str]:
    """「1st Mate; chief Mate」→ [1st Mate, chief Mate]。英文的逗號不拆（barometer, aneroid 是一個詞）。"""
    out: List[str] = []
    for part in (text or "").split(";"):
        s = _WS.sub(" ", _EN_BRACE.sub("", part)).strip()
        if s and len(s) <= 80 and s not in out:
            out.append(s)
    return out


def gloss_keys(gloss: str) -> List[str]:
    """CC-CEDICT 一段英文解釋 → 可以反查的鍵（去括號說明；動詞的 to、冠詞另外多一個不帶的鍵）。指向別的詞條的說明不算。"""
    g = (gloss or "").strip()
    if not g or g.startswith(_GLOSS_SKIP):
        return []
    out: List[str] = []
    for part in g.split("; "):
        k = en_key(_PAREN.sub("", part))
        if not k or len(k) > 60:
            continue
        for cand in [k] + [k[len(a):] for a in _ARTICLES if k.startswith(a) and len(k) > len(a) + 1]:
            if cand not in out:
                out.append(cand)
    return out


def parse_naer_csv(data: bytes) -> Iterator[Tuple[str, str, str, str]]:
    """國教院 CSV → (查詢鍵, 中文, 英文原樣（跟鍵一樣就空字串）, 中國大陸譯名)。格式不對就丟 PackError。"""
    rows = csv.reader(io.StringIO(data.decode("utf-8-sig", errors="replace")))
    head = next(rows, None) or []
    if "英文名稱" not in head or "中文名稱" not in head:
        raise PackError("辭典檔案格式不對")
    ie, iz = head.index("英文名稱"), head.index("中文名稱")
    ic = head.index("中國大陸譯名") if "中國大陸譯名" in head else -1
    for r in rows:
        if len(r) <= max(ie, iz):
            continue
        zhs = zh_pieces(r[iz])
        if not zhs:
            continue
        cn = (zh_pieces(r[ic]) or [""])[0] if 0 <= ic < len(r) else ""
        for en in en_pieces(r[ie]):
            k = en_key(en)
            if not k or len(k) > 80:
                continue
            shown = "" if en == k else en
            for zh in zhs:
                yield k, zh, shown, cn


def parse_cedict(text: str) -> Iterator[Tuple[str, str, str, List[str]]]:
    """CC-CEDICT 文字檔 → (正體, 簡體, 拼音, [英文解釋…])。"""
    for line in text.splitlines():
        if not line or line[0] == "#":
            continue
        m = _CEDICT_LINE.match(line)
        if not m:
            continue
        defs = [d.strip() for d in m.group(4).split("/") if d.strip()]
        if defs and len(m.group(1)) <= MAX_TEXT:
            yield m.group(1), m.group(2), m.group(3), defs


def naer_sets(path: Optional[Path] = None) -> List[Tuple[str, str]]:
    """[(領域, 檔名)]；檔名不含「國家教育研究院-」與 .csv。"""
    out: List[Tuple[str, str]] = []
    try:
        for line in (path or NAER_SETS_FILE).read_text(encoding="utf-8").splitlines():
            if line.strip() and not line.startswith("#") and "\t" in line:
                subj, stem = line.split("\t", 1)
                out.append((subj.strip(), stem.strip()))
    except OSError:
        pass
    return out


# ---------------------------------------------------------------- 下載與建索引
def _fetch(client, url: str, cap: int, cancel: threading.Event) -> bytes:
    """抓一個檔進記憶體：只收 https、最後的網域要在名單裡、超過上限就放棄。"""
    with client.stream("GET", url) as r:
        if r.url.scheme != "https" or (r.url.host or "") not in ALLOWED_HOSTS:
            raise PackError("下載位址不是預期的來源")
        if r.status_code != 200:
            raise PackError(f"伺服器回應 {r.status_code}")
        buf = bytearray()
        for chunk in r.iter_bytes(65536):
            if cancel.is_set():
                raise _Cancelled()
            buf += chunk
            if len(buf) > cap:
                raise PackError("檔案比預期大太多")
        return bytes(buf)


class DictPack:
    """一個辭典包：下載、驗證、建索引、狀態。跟語音包同一套介面（install(進度, 取消)、is_installed）。"""

    def __init__(self, base_dir: Optional[Path], pack_id: str) -> None:
        if pack_id not in PACK_IDS:
            raise ValueError(pack_id)
        self.pack_id = pack_id
        self.base = Path(base_dir or OFFLINE_MODELS_DIR)
        self.dir = self.base / pack_id
        self.db_path = self.dir / DB_NAME

    @staticmethod
    def download_mb(pack_id: str) -> float:
        return DOWNLOAD_MB[pack_id]

    def is_installed(self) -> bool:
        if not self.db_path.is_file():
            return False
        try:
            with closing(_open_ro(self.db_path)) as con:
                row = con.execute("SELECT v FROM meta WHERE k = 'schema'").fetchone()
            return bool(row) and row[0] == SCHEMA
        except sqlite3.Error:
            return False

    def meta(self) -> dict:
        try:
            with closing(_open_ro(self.db_path)) as con:
                return dict(con.execute("SELECT k, v FROM meta").fetchall())
        except (sqlite3.Error, OSError):
            return {}

    def install(self, on_progress: Callable[[float, str], None], cancel: threading.Event, client=None) -> None:
        """下載 → 解析 → 建成 SQLite；中途取消或失敗不留半套（先建在暫存資料夾，成功才換上去）。"""
        import httpx

        stage = self.base / f".{self.pack_id}.building"
        shutil.rmtree(stage, ignore_errors=True)
        stage.mkdir(parents=True, exist_ok=True)
        own = client is None
        cli = client or httpx.Client(timeout=httpx.Timeout(60.0, connect=10.0), follow_redirects=True, headers={"User-Agent": USER_AGENT})
        try:
            if self.pack_id == NAER_PACK_ID:
                rows = self._build_naer(cli, stage, on_progress, cancel)
            else:
                rows = self._build_cedict(cli, stage, on_progress, cancel)
            if cancel.is_set():
                raise _Cancelled()
            shutil.rmtree(self.dir, ignore_errors=True)
            stage.rename(self.dir)
            _log.info("Dictionary pack %s built: %d rows", self.pack_id, rows)
        except _Cancelled:
            raise PackError("已取消") from None
        except httpx.HTTPError as exc:
            raise PackError(f"下載中斷（{type(exc).__name__}）") from None
        finally:
            if own:
                cli.close()
            shutil.rmtree(stage, ignore_errors=True)

    # -- 國教院
    def _build_naer(self, cli, stage: Path, on_progress, cancel: threading.Event) -> int:
        sets = naer_sets()
        if not sets:
            raise PackError("找不到辭典檔案清單")
        con = sqlite3.connect(str(stage / DB_NAME))
        raw_path = stage / "raw.db"
        try:
            con.executescript(
                "PRAGMA journal_mode=OFF; PRAGMA synchronous=OFF;"
                "CREATE TABLE meta (k TEXT PRIMARY KEY, v TEXT);"
                "CREATE TABLE subj (id INTEGER PRIMARY KEY, name TEXT NOT NULL);"
                "CREATE TABLE t (k TEXT NOT NULL, zh TEXT NOT NULL, en TEXT NOT NULL, cn TEXT NOT NULL, subj TEXT NOT NULL, n INTEGER NOT NULL,"
                " PRIMARY KEY (k, zh)) WITHOUT ROWID;"
            )
            con.execute("ATTACH DATABASE ? AS r", (str(raw_path),))
            con.executescript("PRAGMA r.journal_mode=OFF; PRAGMA r.synchronous=OFF;"
                              "CREATE TABLE r.raw (k TEXT, zh TEXT, en TEXT, cn TEXT, s INTEGER);")
            ok_files = rows = 0
            for i, (subj, stem) in enumerate(sets):
                if cancel.is_set():
                    raise _Cancelled()
                on_progress(0.9 * i / len(sets), f"下載辭典 {i + 1}/{len(sets)}…")
                try:
                    data = _fetch(cli, f"{NAER_BASE}{NAER_PREFIX}{stem}.csv", NAER_FILE_CAP, cancel)
                    batch = [(k, zh, en, cn, i) for k, zh, en, cn in parse_naer_csv(data)]
                except PackError as exc:
                    _log.info("Dictionary pack: one NAER file skipped (%s)", exc)
                    continue
                if not batch:
                    continue
                con.execute("INSERT INTO subj (id, name) VALUES (?, ?)", (i, subj))
                con.executemany("INSERT INTO r.raw VALUES (?, ?, ?, ?, ?)", batch)
                con.commit()
                ok_files += 1
                rows += len(batch)
            if ok_files < NAER_MIN_FILE_RATIO * len(sets) or rows < NAER_MIN_ROWS:
                raise PackError("辭典下載不完整，請稍後再試")
            on_progress(0.92, "建立辭典索引…")
            con.execute("INSERT INTO t SELECT k, zh, min(en), max(cn), group_concat(DISTINCT s), count(DISTINCT s) FROM r.raw GROUP BY k, zh")
            total = con.execute("SELECT count(*) FROM t").fetchone()[0]
            con.executemany("INSERT INTO meta VALUES (?, ?)", [("schema", SCHEMA), ("rows", str(total)), ("files", str(ok_files))])
            con.commit()
            con.execute("DETACH DATABASE r")
            return int(total)
        finally:
            con.close()
            try:
                raw_path.unlink()
            except OSError:
                pass

    # -- CC-CEDICT
    def _build_cedict(self, cli, stage: Path, on_progress, cancel: threading.Event) -> int:
        on_progress(0.05, "下載辭典 1/1…")
        gz = _fetch(cli, CEDICT_URL, CEDICT_GZ_CAP, cancel)
        try:
            with gzip.GzipFile(fileobj=io.BytesIO(gz)) as f:
                data = f.read(CEDICT_TEXT_CAP + 1)
        except (OSError, EOFError):
            raise PackError("辭典檔案解不開") from None
        if len(data) > CEDICT_TEXT_CAP:
            raise PackError("檔案比預期大太多")
        on_progress(0.6, "建立辭典索引…")
        con = sqlite3.connect(str(stage / DB_NAME))
        try:
            con.executescript(
                "PRAGMA journal_mode=OFF; PRAGMA synchronous=OFF;"
                "CREATE TABLE meta (k TEXT PRIMARY KEY, v TEXT);"
                "CREATE TABLE c (id INTEGER PRIMARY KEY, trad TEXT NOT NULL, simp TEXT NOT NULL, pin TEXT NOT NULL, defs TEXT NOT NULL);"
                "CREATE TABLE g (k TEXT NOT NULL, id INTEGER NOT NULL, pos INTEGER NOT NULL, tw INTEGER NOT NULL, PRIMARY KEY (k, id)) WITHOUT ROWID;"
            )
            entries, glosses = [], []
            for n, (trad, simp, pin, defs) in enumerate(parse_cedict(data.decode("utf-8", errors="replace"))):
                entries.append((n, trad, simp, pin, "/".join(defs)))
                seen = set()
                for pos, d in enumerate(defs):
                    tw = 1 if "(Tw)" in d else 0  # 台灣用語的記號（Taiwan pr. 是讀音，不算）
                    for k in gloss_keys(d):
                        if k not in seen:
                            seen.add(k)
                            glosses.append((k, n, pos, tw))
            if len(entries) < CEDICT_MIN_ROWS:
                raise PackError("辭典下載不完整，請稍後再試")
            if cancel.is_set():
                raise _Cancelled()
            con.executemany("INSERT INTO c VALUES (?, ?, ?, ?, ?)", entries)
            con.executemany("INSERT INTO g VALUES (?, ?, ?, ?)", glosses)
            con.executescript("CREATE INDEX c_trad ON c (trad); CREATE INDEX c_simp ON c (simp);")
            con.executemany("INSERT INTO meta VALUES (?, ?)", [("schema", SCHEMA), ("rows", str(len(entries)))])
            con.commit()
            return len(entries)
        finally:
            con.close()


# ---------------------------------------------------------------- 查詢
def _open_ro(path: Path) -> sqlite3.Connection:
    return sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True, timeout=2.0)


def installed(base_dir: Optional[Path] = None) -> List[str]:
    """這台電腦上裝好的辭典包。"""
    return [pid for pid in PACK_IDS if DictPack(base_dir, pid).is_installed()]


def usable(base_dir: Optional[Path] = None) -> List[str]:
    """v4.0.10：裝好而且沒有停用的辭典包（查詢只用這些）。"""
    return [pid for pid in installed(base_dir) if not pack_switch.is_off(pid, Path(base_dir or OFFLINE_MODELS_DIR))]


def _is_zh(lang: str) -> bool:
    return (lang or "").lower().startswith("zh")


def _is_tw(lang: str) -> bool:
    return (lang or "").lower() in ("zh-tw", "zh-hant", "zh-hk")


def _subjects(con: sqlite3.Connection, ids: str, n: int) -> str:
    want = [int(x) for x in ids.split(",") if x.isdigit()][:3]
    names = [r[0] for r in con.execute(f"SELECT name FROM subj WHERE id IN ({','.join('?' * len(want))})", want)] if want else []
    names = list(dict.fromkeys(names))
    return "、".join(names) + (i18n.pick(f" 等 {n} 個領域", f" and others ({n} fields)") if n > len(want) else "")


def _en_query_keys(term: str) -> List[str]:
    k = en_key(term)
    out = [k] if k else []
    for a in _ARTICLES[1:]:
        if k.startswith(a):
            out.append(k[len(a):])
    return out


def _singulars(k: str) -> List[str]:
    out = []
    if len(k) > 4 and k.endswith("ies"):
        out.append(k[:-3] + "y")
    if len(k) > 4 and k.endswith("es"):
        out.append(k[:-2])
    if len(k) > 3 and k.endswith("s") and not k.endswith("ss"):
        out.append(k[:-1])
    return out


def _naer_en_to_zh(con: sqlite3.Connection, term: str, target: str) -> List[Candidate]:
    keys = _en_query_keys(term)
    rows: list = []
    for group in (keys, [s for k in keys for s in _singulars(k)]):  # 原樣查不到才試單數
        for k in group:
            rows += con.execute("SELECT zh, cn, subj, n FROM t WHERE k = ? ORDER BY n DESC, length(zh), zh LIMIT ?", (k, MAX_PER_SOURCE)).fetchall()
        if rows:
            break
    out = []
    for zh, cn, subj, n in rows:
        text = zh if _is_tw(target) else (cn or zh_script.to_simplified(zh))
        out.append(Candidate(text, _subjects(con, subj, n), SRC_NAER, URL_NAER))
    return out


def _naer_zh_to_en(con: sqlite3.Connection, variants: Iterable[str]) -> List[Candidate]:
    out = []
    for zh in variants:
        for k, en, subj, n in con.execute("SELECT k, en, subj, n FROM t WHERE zh = ? ORDER BY n DESC, length(k), k LIMIT ?", (zh, MAX_PER_SOURCE)):
            out.append(Candidate(en or k, _subjects(con, subj, n), SRC_NAER, URL_NAER))
    return out


def _cedict_en_to_zh(con: sqlite3.Connection, term: str, target: str) -> List[Candidate]:
    tw_first = "g.tw DESC, " if _is_tw(target) else "g.tw, "
    out = []
    for k in _en_query_keys(term):
        sql = f"SELECT c.trad, c.simp, c.defs, g.tw FROM g JOIN c ON c.id = g.id WHERE g.k = ? ORDER BY {tw_first}g.pos, length(c.trad), c.trad LIMIT ?"
        rows = con.execute(sql, (k, MAX_PER_SOURCE * 2)).fetchall()
        want_tw = 1 if _is_tw(target) else 0
        if any(r[3] == want_tw for r in rows) and any(r[3] != want_tw for r in rows):
            rows = [r for r in rows if r[3] == want_tw]
        for trad, simp, defs, _tw in rows[:MAX_PER_SOURCE]:
            out.append(Candidate(trad if _is_tw(target) else simp, _short("; ".join(defs.split("/")[:2])), SRC_CEDICT, URL_CEDICT))
    return out


def _cedict_zh_to_en(con: sqlite3.Connection, variants: Iterable[str]) -> List[Candidate]:
    out = []
    for zh in variants:
        for trad, defs in con.execute("SELECT trad, defs FROM c WHERE trad = ? OR simp = ? LIMIT 4", (zh, zh)):
            for d in defs.split("/"):
                if d.startswith(_GLOSS_SKIP):
                    continue
                text = _PAREN.sub("", d).strip()
                note = "；".join(n for n in (x.strip("（）() ") for x in _PAREN.findall(d)) if n and n != "Tw")
                if text and len(text) <= 60:
                    out.append(Candidate(text, note, SRC_CEDICT, URL_CEDICT))
    return out


def _short(text: str, limit: int = 44) -> str:
    return text if len(text) <= limit else text[: limit - 1] + "…"


def lookup(term: str, target_lang: str, base_dir: Optional[Path] = None) -> List[Candidate]:
    """只查本機辭典（不連網）。英文詞 → 中文目標、中文詞 → 英文目標有結果；其他組合回空清單（交給線上查）。出錯也回空清單。"""
    t = _WS.sub(" ", (term or "").strip())
    if not t or len(t) > 60:
        return []
    script = term_script(t)
    to_zh = script == "en" and _is_zh(target_lang)
    to_en = script == "zh" and (target_lang or "").lower().startswith("en")
    if not (to_zh or to_en):
        return []
    variants = list(dict.fromkeys([t, zh_script.to_traditional_tw(t), zh_script.to_simplified(t)])) if to_en else []
    found: List[Candidate] = []
    order = (NAER_PACK_ID, CEDICT_PACK_ID) if to_zh else (CEDICT_PACK_ID, NAER_PACK_ID)  # 英→中：台灣學術名詞優先；中→英：一般辭典優先
    for pid in order:
        pack = DictPack(base_dir, pid)
        if not pack.db_path.is_file() or pack_switch.is_off(pid, pack.base):
            continue
        try:
            with closing(_open_ro(pack.db_path)) as con:
                if pid == NAER_PACK_ID:
                    got = _naer_en_to_zh(con, t, target_lang) if to_zh else _naer_zh_to_en(con, variants)
                else:
                    got = _cedict_en_to_zh(con, t, target_lang) if to_zh else _cedict_zh_to_en(con, variants)
        except (sqlite3.Error, OSError) as exc:
            _log.warning("Dictionary lookup failed in %s: %s", pid, type(exc).__name__)
            continue
        found += got[:MAX_PER_SOURCE]
    out: List[Candidate] = []
    seen = set()
    for c in found:
        text = c.text.strip()
        key = text.casefold()
        if not text or key == t.casefold() or key in seen:
            continue
        seen.add(key)
        out.append(Candidate(text, c.note, c.source, c.url))
    _log.info("Dictionary lookup: %d candidates", len(out))
    return out[:MAX_LOCAL]
