"""v3.49 公開前健檢：把 HANDOFF §6 的 5 個公開條件逐項整理成證據（只有數字，不讀會議內容、不印視窗標題，U15）。

用法：python -I tools/public_readiness.py [logs 資料夾] [--json] [--colleagues <資料夾>] [--own <代號,代號>]
  logs 資料夾預設是已安裝版的 %LOCALAPPDATA%\\TeamsLiveTranslator\\logs。
  --colleagues：收到的回報包（.zip，或裡面的 trial_summary.json）放在一個資料夾；
  v3.70 起回報包裡有只有數字的試用摘要（app/trial_summary.py），用來算條件 (2)(3)。
  這台電腦自己的代號（已安裝版資料夾的 install_id.txt）和 --own 列的代號不算同事。
五個條件（HANDOFF §6「公開條件」，最後要不要公開由使用者決定）：
  (1) 日常使用連續 4 週不需手動重開：translator.log 每天有沒有用、「上次沒有正常結束」幾次、
      crash_native.log 真的閃退幾次（Windows 自己處理掉的內部例外不算）、recovery.jsonl 自動恢復幾次
  (2) 至少 3 位同事朋友不用幫忙自己裝好並開始翻譯：同事傳回來的回報包算幾台裝好、開始翻譯；「不用幫忙」要另外確認
  (3) 沒有 NVIDIA 顯示卡也能用：perf.jsonl 裡沒有 NVIDIA 的場次＋repo 裡內顯的量測（CLAUDE.md v3.29）
  (4) 英中譯文使用者滿意：使用者決定；附 3.43 盲測結果
  (5) 授權、可再散布、git 歷史沒有金鑰與個資：tools/secret_scan.py（現在的檔案＋整段歷史）、第三方授權表
"""
from __future__ import annotations

import datetime as dt
import json
import os
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tools"))

from app import stability as _stab  # noqa: E402  v3.69：計算搬到 app（「關於」頁用同一份）

DAYS_NEEDED = _stab.DAYS_NEEDED
longest_streak = _stab.longest_streak


def default_logs() -> Path:
    return Path(os.environ.get("LOCALAPPDATA", "")) / "TeamsLiveTranslator" / "logs"


def stability(logs: Path) -> dict:
    """條件 (1)：只數行數與日期，不讀內容（app/stability.py）。"""
    r = _stab.collect(logs)
    span, abnormal, crashes = r["span_days"], r["abnormal_ends"], r["real_crashes"]
    if span < DAYS_NEEDED:
        r["verdict"] = f"證據不足：紀錄只有 {span} 天（要 {DAYS_NEEDED} 天）"
    elif abnormal or crashes:
        r["verdict"] = f"未達：{abnormal} 次沒有正常結束、{crashes} 次閃退"
    else:
        r["verdict"] = "達到"
    return r


def bug_reflection() -> dict:
    """v3.69 bug 清單反思：tests/test_bug_registry.py 的每一筆照「缺哪一層」與日期分組。"""
    import importlib.util
    from collections import Counter

    spec = importlib.util.spec_from_file_location("bug_registry", ROOT / "tests" / "test_bug_registry.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    bugs = mod.BUGS
    layers = Counter(layer for b in bugs for layer in b[4])
    by_day = Counter(b[1] for b in bugs)
    return {"total": len(bugs), "open": sum(1 for b in bugs if b[6] != "fixed"),
            "by_layer": layers.most_common(), "by_day": sorted(by_day.items()),
            "with_test": sum(1 for b in bugs if b[5])}


def no_nvidia(logs: Path) -> dict:
    """條件 (3)：perf.jsonl 裡顯示卡清單沒有 NVIDIA 的場次。"""
    sessions = other = 0
    slow = 0
    try:
        for ln in (logs / "perf.jsonl").read_text(encoding="utf-8").splitlines():
            try:
                r = json.loads(ln)
            except ValueError:
                continue
            sessions += 1
            gpus = " ".join(r.get("gpus") or [])
            if gpus and "nvidia" not in gpus.lower():
                other += 1
                # v3.70（#81）：perf.jsonl 的欄位是 delay_p90（app/perf_check.SessionPerf.summary）；
                # 3.49–3.69 讀的是不存在的 p90_s，所以「偏慢」永遠是 0 場
                if (r.get("delay_p90") or 0) > 3:
                    slow += 1
    except OSError:
        pass
    verdict = (f"有 {other} 場沒有 NVIDIA 的紀錄（{slow} 場九成句子超過 3 秒）" if other
               else "這台有 NVIDIA，看不到；要同事的筆電（3.45 的試用說明＋3.47 的真會議效能紀錄）")
    return {"sessions": sessions, "no_nvidia_sessions": other, "slow": slow, "verdict": verdict,
            "lab": "內顯（Radeon 610M）量測：說話時 CPU 2.3 核 → 0.08 核、準確度一樣（CLAUDE.md v3.29）；Intel 內顯沒量過"}


def licenses() -> dict:
    """條件 (5)：現在的檔案＋整段歷史的掃描、第三方授權表。"""
    import secret_scan

    tracked = secret_scan.scan_repo()
    try:
        hist = secret_scan.scan_history()
        st = secret_scan.history_stats()
    except Exception as exc:  # noqa: BLE001 沒有 git 也要能出報告
        hist, st = [f"history scan failed: {type(exc).__name__}"], {}
    kinds: dict = {}
    for h in hist:
        k = h.rsplit(": ", 2)[-2].split()[-1] if ": " in h else h
        k = "email" if "email" in h else "key" if "key/" in h else "user-path" if "user-path" in h else "forbidden-file" if "forbidden" in h else k
        kinds[k] = kinds.get(k, 0) + 1
    files = sorted({h.split("@", 1)[0] for h in hist if "@" in h.split(":", 1)[0]})
    return {"tracked_problems": len(tracked), "history_problems": len(hist), "history_kinds": kinds,
            "history_files": files, "history": st,
            "license": "App 自己：4.0 用 GPL-3.0，4.0 公開時才加 LICENSE",
            "notices": "app/THIRD_PARTY_NOTICES.md（tests/test_third_party_notices.py 對照 venv）；README 有固定授權表"}


def own_ids(extra: str = "") -> list:
    """開發者自己的電腦（不算同事）：已安裝版資料夾的 install_id.txt＋--own 列的。"""
    out = [x.strip() for x in extra.split(",") if x.strip()]
    try:
        mine = (default_logs().parent / "install_id.txt").read_text(encoding="ascii").strip()
        if mine:
            out.append(mine)
    except (OSError, UnicodeError):
        pass
    return out


def colleagues(folder, own=()) -> dict:
    """條件 (2)(3)：同事傳回來的回報包（v3.70 試用摘要）。folder=None → 還沒有。"""
    from app import trial_summary as ts

    if folder is None:
        return {"pcs": 0, "verdict": "要你回報：幾位同事朋友自己裝好、開始翻譯（3.70 起可以存「回報包」傳回來，"
                                     "放進一個資料夾後加 --colleagues 算）"}
    pcs = ts.collect_folder(Path(folder))
    n = ts.colleague_numbers(pcs, own)
    if n["translated"] >= 3:
        v = f"{n['translated']} 台電腦裝好並開始翻譯（要 3 位；「不用幫忙」要你確認）"
    else:
        v = f"還不夠：{n['translated']} 台電腦裝好並開始翻譯（要 3 位）"
    n["verdict"] = v
    n["rows"] = [{"id": k[:6], "v": d.get("app_version"), "nvidia": d.get("has_nvidia"),
                  "days": (d.get("stability") or {}).get("days_used"), "starts": (d.get("stability") or {}).get("starts"),
                  "crashes": (d.get("stability") or {}).get("real_crashes"), "finals": d.get("finals"),
                  "ok": d.get("sessions_ok"), "slow": d.get("sessions_slow"),
                  "asr": (d.get("last_session") or {}).get("asr_engine", "")}
                 for k, d in sorted(pcs.items()) if k not in set(own)]
    return n


def report(logs: Path, colleagues_dir=None, own=()) -> dict:
    c2 = colleagues(colleagues_dir, own)
    c3 = no_nvidia(logs)
    if c2.get("no_nvidia"):
        c3["colleague_pcs"] = c2["no_nvidia"]
        c3["colleague_ok"] = c2["no_nvidia_ok"]
        c3["verdict"] = (f"同事沒有 NVIDIA 的電腦 {c2['no_nvidia']} 台，其中 {c2['no_nvidia_ok']} 台翻譯速度正常"
                         f"（{c2['no_nvidia_slow']} 台只有偏慢的場次）；" + c3["verdict"])
    return {"logs": "已安裝版 logs" if logs == default_logs() else "指定的 logs",
            "c1_stability": stability(logs), "c2_colleagues": c2,
            "c3_no_nvidia": c3,
            "c4_quality": {"verdict": "你決定", "evidence": "3.43 盲測：FLORES-200＋AMI，256 組盲測；7B 對 1.8B 26:5（chrF +1.5）"},
            "c5_license_history": licenses(), "bugs": bug_reflection()}


def markdown(r: dict) -> str:
    s1, s3, s5 = r["c1_stability"], r["c3_no_nvidia"], r["c5_license_history"]
    lines = [
        "| 條件 | 證據 | 結果 |", "|---|---|---|",
        f"| (1) 連續 4 週不用手動重開 | 有用的天數 {s1['days_used']}（紀錄 {s1['span_days']} 天，最長連續 {s1['longest_streak']} 天）、"
        f"啟動 {s1['starts']} 次、沒有正常結束 {s1['abnormal_ends']} 次、真的閃退 {s1['real_crashes']} 次（最後一次 {s1['last_crash'] or '無'}）、自動恢復 {s1['auto_recoveries']} 次 | {s1['verdict']} |",
        f"| (2) 3 位同事朋友自己裝好 | {_c2_evidence(r['c2_colleagues'])} | {r['c2_colleagues']['verdict']} |",
        f"| (3) 沒有 NVIDIA 也能用 | 效能紀錄 {s3['sessions']} 場；{s3['lab']} | {s3['verdict']} |",
        f"| (4) 英中譯文滿意 | {r['c4_quality']['evidence']} | {r['c4_quality']['verdict']} |",
        f"| (5) 授權、可再散布、歷史沒有金鑰與個資 | 現在的檔案 {s5['tracked_problems']} 個問題；整段歷史（{s5['history'].get('commits', '?')} 個 commit）"
        f"{s5['history_problems']} 個：{', '.join(f'{k} {v}' for k, v in sorted(s5['history_kinds'].items())) or '無'}；{s5['license']} | "
        f"{'達到' if not s5['tracked_problems'] and not s5['history_problems'] else '未達：歷史要改寫（需要你同意）' if not s5['tracked_problems'] else '未達'} |",
    ]
    rows = r["c2_colleagues"].get("rows") or []
    if rows:
        lines += ["", "| 同事電腦 | 版本 | NVIDIA | 用了幾天 | 啟動 | 閃退 | 翻了幾句 | 速度正常／偏慢的場次 | 辨識在 |", "|---|---|---|---|---|---|---|---|---|"]
        lines += [f"| {x['id']} | {x['v']} | {'有' if x['nvidia'] else '沒有' if x['nvidia'] is False else '?'} | {x['days']} | {x['starts']} | "
                  f"{x['crashes']} | {x['finals']} | {x['ok']}／{x['slow']} | {x['asr'] or '-'} |" for x in rows]
    b = r.get("bugs")
    if b:
        lines += ["", f"bug 清單：{b['total']} 筆，還沒修 {b['open']} 筆，有擋它的測試 {b['with_test']} 筆；缺哪一層："
                  + "、".join(f"{k} {v}" for k, v in b["by_layer"]),
                  "每天回報：" + "、".join(f"{d} {n}" for d, n in b["by_day"])]
    return "\n".join(lines)


def _c2_evidence(c2: dict) -> str:
    if not c2.get("pcs") and "installed" not in c2:
        return "這台電腦看不到"
    return (f"同事的回報包 {c2['pcs']} 台（自己的電腦 {c2['own_pcs_skipped']} 台不算）：裝好 {c2['installed']} 台、"
            f"開始翻譯 {c2['translated']} 台、真的閃退共 {c2['crashes']} 次")


def _opt(name: str) -> str:
    a = sys.argv
    return a[a.index(name) + 1] if name in a and a.index(name) + 1 < len(a) else ""


def main() -> int:
    vals = {_opt("--colleagues"), _opt("--own")} - {""}
    args = [a for a in sys.argv[1:] if not a.startswith("--") and a not in vals]
    logs = Path(args[0]) if args else default_logs()
    col = _opt("--colleagues") or None
    r = report(logs, col, own_ids(_opt("--own")))
    print(json.dumps(r, ensure_ascii=False, indent=1) if "--json" in sys.argv else markdown(r))
    return 0


if __name__ == "__main__":
    sys.exit(main())
