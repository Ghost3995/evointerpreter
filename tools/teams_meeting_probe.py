"""v3.9.0 B4 會議實測：開會時執行，開發版自動開始翻譯並記錄 Teams UIA 樹，時間到自動結束。

用法（由 tools\\teams_meeting_probe.bat 呼叫）：
  .venv\\Scripts\\python.exe tools\\teams_meeting_probe.py [--seconds 120] [--interval 0.5]

目的：
- 確認 Windows 版 Teams 是否在 UIA 暴露「正在說話」（有 → 修好 active_speaker 路線當備援）。
- 用真實會議驗證 B1 字幕比對：每句我們辨識的文字配到哪個 Teams 字幕講者、來源為何。
- 「Teams 專屬音訊」模式能否收到會議聲音：同時以 Teams 根行程、其 WebView2 主行程與「音訊工作階段挑選」選中的行程為目標量測（summary.txt）。
- v3.9.0：每 interval 秒記錄所有播放工作階段（pid、執行檔、父行程鏈、狀態、峰值、裝置），看 Teams 聲音實際在哪個行程。
輸出（只寫本機 tests\\_artifacts\\teams_probe_<時間>\\，已 gitignore；含與會者姓名與講話內容，分析完可刪）：
- uia.jsonl：每 interval 秒一筆，Teams 各視窗的 UIA 節點（與上一筆相同時只記 same_as）與解析結果
- matches.jsonl：每句辨識文字的語者比對結果（名字、來源 live_captions／active_speaker／chat_peer）
- subtitles.jsonl：畫面上的定稿字幕（原文、譯文、顯示的講者）
- sessions.jsonl：播放工作階段取樣（與上一筆相同時只記 same_as_previous）
- summary.txt：摘要（有沒有「正在說話」節點、字幕配對率、各來源次數、看到的視窗標題）
不修改 app 程式；以包裝函式掛勾後呼叫正常的 entry.main()。
v3.9.0：設定檔改用輸出資料夾裡的副本（先複製使用者的 config.json），探測強制開啟的選項與執行中的任何存檔
都只寫到副本，不會寫回使用者真正的 config.json；結束時刪除副本（內含 API 金鑰，不留在 _artifacts）。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import shutil
import sys
import threading
import time
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

SPEAKING_RE = re.compile(r"speak|talking|正在說話|正在發言|說話中|发言|说话", re.IGNORECASE)
TEAMS_EXES = {"ms-teams.exe", "teams.exe", "msteams.exe"}
# 探測時強制開啟的設定（只存在副本，見 isolate_probe_config）
FORCED_CONFIG = {"capture_chat_speaker_names": True, "enable_speaker_diarization": True, "wizard_done": True}


def isolate_probe_config(cfg_mod, out: Path, extra: dict | None = None) -> Path:
    """v3.9.0：把 cfg_mod.CONFIG_PATH 改指到 out\\config.json（先複製使用者真正的 config.json，沿用其設定），
    再讓 AppConfig.load() 強制開啟 FORCED_CONFIG。app 執行中的 cfg.save()（自動更新檢查、視窗位置、設定視窗…）
    只會寫到這份副本，使用者真正的 config.json 完全不動。回傳副本路徑。"""
    real = Path(cfg_mod.CONFIG_PATH)
    probe_cfg = Path(out) / "config.json"
    if real.exists():
        shutil.copy2(real, probe_cfg)
    cfg_mod.CONFIG_PATH = probe_cfg
    orig_load = cfg_mod.AppConfig.load.__func__

    def load_patched(cls):
        cfg = orig_load(cls)
        for k, v in {**FORCED_CONFIG, **(extra or {})}.items():
            setattr(cfg, k, v)
        return cfg

    cfg_mod.AppConfig.load = classmethod(load_patched)
    return probe_cfg


def remove_probe_config(out: Path) -> None:
    """v3.9.0：刪除輸出資料夾裡的設定副本（含暫存檔與損毀備份；內含 API 金鑰，不留在 _artifacts）。"""
    for p in [Path(out) / "config.json", Path(out) / "config.json.tmp", *Path(out).glob("config.broken-*.json")]:
        try:
            p.unlink(missing_ok=True)
        except OSError:
            pass


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--seconds", type=float, default=120.0, help="開始翻譯後記錄多久（秒）")
    ap.add_argument("--interval", type=float, default=0.5, help="UIA 取樣間隔（秒）")
    ap.add_argument("--audio-mode", choices=("teams_process", "two_way", "system_loopback"), default=None,
                    help="v3.9.0：本次實測改用的收音模式（只套用在設定副本；不指定＝沿用使用者設定）")
    args = ap.parse_args()
    sys.argv = [sys.argv[0]]  # 不把參數傳給 Qt／entry

    out = ROOT / "tests" / "_artifacts" / time.strftime("teams_probe_%Y%m%d_%H%M%S")
    out.mkdir(parents=True, exist_ok=True)
    files = {k: open(out / f"{k}.jsonl", "a", encoding="utf-8") for k in ("uia", "matches", "subtitles", "sessions")}
    lock = threading.Lock()

    def write(kind: str, obj: dict) -> None:
        with lock:
            files[kind].write(json.dumps(obj, ensure_ascii=False) + "\n")
            files[kind].flush()

    from app import config as cfg_mod
    from app import entry, ui_overlay
    from app import uia_speakers as U

    stats = Counter()
    titles: Counter = Counter()
    speaking_examples: list = []
    probe_tls = threading.local()

    # --- 1. 設定：強制開啟抓人名與聲紋（v3.9.0：只寫到輸出資料夾的副本，不會存回使用者的 config.json）
    isolate_probe_config(cfg_mod, out, {"audio_mode": args.audio_mode} if args.audio_mode else None)

    # --- 2. 記錄 app 每句的語者比對結果
    orig_match = U.ChatAppSpeakerMonitor.match_speaker_for_window

    def match_patched(self, t_start, t_end, asr_text=""):
        res = orig_match(self, t_start, t_end, asr_text=asr_text)
        stats[f"match_{res[1] or 'none'}"] += 1
        write("matches", {"t": time.time(), "t_start": t_start, "t_end": t_end, "asr": asr_text,
                          "name": res[0], "source": res[1], "kind": res[2]})
        return res

    U.ChatAppSpeakerMonitor.match_speaker_for_window = match_patched

    # --- 3. 深度 UIA 掃描（獨立執行緒，只攔截本執行緒呼叫的 parse_uia_observations 以取得原始節點）
    orig_parse = U.parse_uia_observations

    def parse_patched(window_title, app_name, nodes, *a, **k):
        if getattr(probe_tls, "capture", False):
            probe_tls.nodes = list(nodes)
        return orig_parse(window_title, app_name, nodes, *a, **k)

    U.parse_uia_observations = parse_patched
    stop_evt = threading.Event()
    started_evt = threading.Event()

    def uia_loop() -> None:
        scanner = U._UiaScanner()
        if not scanner.open():
            write("uia", {"t": time.time(), "error": "UIA scanner open failed"})
            return
        last_hash: dict = {}
        try:
            started_evt.wait()
            while not stop_evt.is_set():
                t0 = time.time()
                for hwnd, pid, _root, exe, title, _cls in U._enumerate_desktop_windows(0, include_minimized=True):
                    if exe not in TEAMS_EXES:
                        continue
                    titles[title] += 1
                    # 每 10 次做一次完整掃描（新版 Teams 為 WebView2，UIA 呼叫慢，0.35 秒只掃得到一部分）
                    deep = stats["uia_samples"] % 10 == 0
                    probe_tls.capture, probe_tls.nodes = True, []
                    try:
                        snap = scanner.scan_window(hwnd, title, "Teams", source_kind="meeting", pid=pid, process_name=exe,
                                                   max_nodes=20000 if deep else 5000, max_depth=40 if deep else 30,
                                                   time_budget_s=3.0 if deep else 0.35)
                    finally:
                        probe_tls.capture = False
                    nodes = [{"d": n.depth, "ct": n.control_type, "name": n.name, "aid": n.automation_id, "st": n.item_status,
                              "cap": n.in_caption_zone, "ros": n.in_roster_zone} for n in probe_tls.nodes]
                    for n in nodes:
                        if SPEAKING_RE.search(f"{n['name']} {n['aid']} {n['st']}"):
                            stats["speaking_hint_nodes"] += 1
                            if len(speaking_examples) < 30:
                                speaking_examples.append(n)
                    h = hashlib.sha1(json.dumps(nodes, ensure_ascii=False).encode("utf-8")).hexdigest()
                    rec = {"t": t0, "hwnd": hwnd, "title": title, "deep": deep, "n_nodes": len(nodes),
                           "parsed": {"active": snap.active_speakers, "roster": snap.roster, "single_peer": snap.single_peer,
                                      "captions": snap.caption_pairs}}
                    if last_hash.get(hwnd) == h:
                        rec["same_as_previous"] = True
                    else:
                        rec["nodes"] = nodes
                        last_hash[hwnd] = h
                    stats["uia_samples"] += 1
                    stats["caption_pairs_seen"] += len(snap.caption_pairs)
                    write("uia", rec)
                stop_evt.wait(max(0.05, args.interval - (time.time() - t0)))
        finally:
            scanner.close()

    threading.Thread(target=uia_loop, name="teams-probe-uia", daemon=True).start()

    # --- 3b. 「Teams 專屬音訊」模式能不能收到會議聲音（不影響 app 本身的收音）
    # Windows PROCESS_LOOPBACK「含子行程樹」實測只收得到目標的直接子行程（2026-12-04，HANDOFF §4 Q）；
    # 新版 Teams 的聲音在 ms-teams.exe → msedgewebview2.exe → msedgewebview2.exe（孫行程），
    # 所以同時量「Teams 根行程」與「WebView2 主行程」兩個目標，看哪個收得到聲音。
    # v3.9.0：另外量「音訊工作階段挑選」（app.audio_sessions.select_target_pid，與 app 相同邏輯）選中的行程；
    # 選中的行程在探測中途改變時（例如通話開始才建立工作階段）也加量新的行程（最多 4 個）。
    audio_targets: list = []  # [{label, pid, total, nonzero}]
    audio_lock = threading.Lock()
    audio_procs: list = []
    measured: set = set()

    def start_measure(label: str, pid: int) -> None:
        import struct
        import subprocess

        from app.config import resolve_audio_helper_exe

        helper = resolve_audio_helper_exe()
        with audio_lock:
            if pid <= 0 or pid in measured or stop_evt.is_set() or not helper.exists():
                return
            measured.add(pid)
            rec = {"label": label, "pid": pid, "total": 0, "nonzero": 0}
            audio_targets.append(rec)
            try:
                proc = subprocess.Popen([str(helper), "--pid", str(pid)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                        stderr=subprocess.DEVNULL, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            except OSError as exc:
                rec["note"] = str(exc)
                return
            audio_procs.append(proc)

            def read(proc=proc, rec=rec) -> None:
                while True:
                    try:
                        data = proc.stdout.read(3840)
                    except (OSError, ValueError):
                        return
                    if not data:
                        return
                    rec["total"] += 1
                    vals = struct.unpack(f"<{len(data) // 2}h", data[: len(data) // 2 * 2])
                    if vals and max(abs(v) for v in vals) > 50:
                        rec["nonzero"] += 1

        threading.Thread(target=read, daemon=True).start()

    session_stats: dict = {}  # (pid, exe, device) -> {chain, samples, loud, states}
    chosen_counts: Counter = Counter()

    def sessions_loop() -> None:
        """v3.9.0：每 interval 秒取樣所有播放工作階段（探測工具可以取樣；app 本身只用事件）。"""
        from app import audio_capture as ac
        from app import audio_sessions as AS

        started_evt.wait()
        last = None
        while not stop_evt.is_set():
            t0 = time.time()
            try:
                snap = ac._snapshot_processes()
                roots = ac.find_target_root_pids("ms-teams.exe")
                sessions = AS.list_render_sessions()
            except Exception as exc:
                write("sessions", {"t": t0, "error": str(exc)})
                stop_evt.wait(args.interval)
                continue
            names = {p: e for p, _pp, e in snap}
            rows = []
            for ss in sessions:
                chain = []
                for p, exe in AS.parent_chain(ss.pid, snap):
                    chain.append(exe)
                    if p in roots or len(chain) >= 6:
                        break
                rows.append({"pid": ss.pid, "exe": names.get(ss.pid, ""), "chain": chain, "state": AS.STATE_NAMES.get(ss.state, ss.state),
                             "peak": round(ss.peak, 4), "device": ss.device})
                st = session_stats.setdefault((ss.pid, names.get(ss.pid, ""), ss.device),
                                              {"chain": chain, "samples": 0, "loud": 0, "states": Counter()})
                st["samples"] += 1
                st["loud"] += ss.peak > 0.01
                st["states"][AS.STATE_NAMES.get(ss.state, ss.state)] += 1
            chosen = AS.select_target_pid(sessions, roots, "ms-teams", snapshot=snap) if roots else 0
            chosen_counts[chosen] += 1
            if chosen > 0 and sum(1 for a in audio_targets if a["label"].startswith("chosen")) < 4:
                start_measure(f"chosen by audio-session selection ({names.get(chosen, '?')})", chosen)
            rec = {"t": t0, "teams_roots": roots, "chosen": chosen, "sessions": rows}
            key = json.dumps([roots, chosen, [(r["pid"], r["state"], r["peak"] > 0.01, r["device"]) for r in rows]])
            if key == last:
                rec = {"t": t0, "chosen": chosen, "same_as_previous": True}
            last = key
            write("sessions", rec)
            stop_evt.wait(max(0.05, args.interval - (time.time() - t0)))

    def audio_probe() -> None:
        from app import audio_capture as ac
        from app.config import resolve_audio_helper_exe

        started_evt.wait()
        helper = resolve_audio_helper_exe()
        roots = ac.find_target_root_pids("ms-teams.exe")
        if not helper.exists() or not roots:
            audio_targets.append({"label": "unavailable", "pid": 0, "total": 0, "nonzero": 0,
                                  "note": "no helper" if not helper.exists() else "Teams not running"})
        else:
            snap = ac._snapshot_processes()
            start_measure("ms-teams.exe root", roots[0])
            for p, pp, exe in snap:
                if pp == roots[0] and exe.lower() == "msedgewebview2.exe":
                    start_measure("msedgewebview2.exe (child of Teams root)", p)
        stop_evt.wait()  # sessions_loop 之後量測的「選中」行程也在這裡一起結束（即使開始時 Teams 尚未執行）
        with audio_lock:
            procs = list(audio_procs)
        for proc in procs:
            try:
                proc.terminate()
                proc.wait(2)
            except Exception:
                pass

    threading.Thread(target=audio_probe, name="teams-probe-audio", daemon=True).start()
    threading.Thread(target=sessions_loop, name="teams-probe-sessions", daemon=True).start()

    # --- 4. 取得 bridge：準備好就自動開始翻譯，時間到自動結束
    orig_create = ui_overlay.create_overlay_engine

    def create_patched(app, cfg):
        engine, bridge = orig_create(app, cfg)
        from PySide6.QtCore import QTimer

        state = {"started": False}
        orig_sub = bridge.on_subtitle_update

        def on_sub(item):
            if item.is_final:
                stats["final_subtitles"] += 1
                write("subtitles", {"t": time.time(), "t_start": item.t_start, "t_end": item.t_end, "lang": item.language,
                                    "original": item.original, "translation": item.translation, "speaker": item.speaker_name})
            return orig_sub(item)

        bridge.on_subtitle_update = on_sub

        def finish():
            print(f"[probe] {args.seconds:.0f} 秒到，停止並寫入摘要…", flush=True)
            stop_evt.set()
            if bridge.property("isRunning"):
                bridge.toggleRunning()
            QTimer.singleShot(2500, app.quit)

        def try_start():
            if state["started"]:
                return
            if bridge.property("isReady") and not bridge.property("isBusy"):
                state["started"] = True
                print("[probe] 背景準備完成，自動開始翻譯並記錄 Teams UIA…", flush=True)
                bridge.toggleRunning()
                started_evt.set()
                QTimer.singleShot(int(args.seconds * 1000), finish)
            else:
                QTimer.singleShot(500, try_start)

        QTimer.singleShot(1500, try_start)
        return engine, bridge

    ui_overlay.create_overlay_engine = create_patched
    entry.create_overlay_engine = create_patched

    print(f"[probe] 輸出資料夾：{out}", flush=True)
    rc = 0
    try:
        rc = entry.main()
    finally:
        stop_evt.set()
        time.sleep(0.6)
        remove_probe_config(out)
        matched = stats["match_live_captions"]
        total = sum(v for k, v in stats.items() if k.startswith("match_"))
        lines = [
            f"Teams meeting probe  {time.strftime('%Y-%m-%d %H:%M:%S')}  (seconds={args.seconds}, interval={args.interval})",
            f"UIA samples: {stats['uia_samples']}   caption pairs seen: {stats['caption_pairs_seen']}",
            f"Speaking-hint UIA nodes: {stats['speaking_hint_nodes']}  "
            + ("-> Teams exposes a speaking indicator (see examples)" if stats["speaking_hint_nodes"] else "-> no speaking indicator found in UIA"),
            f"Speaker matches: {total}  live_captions={matched}  active_speaker={stats['match_active_speaker']}  "
            f"chat_peer={stats['match_chat_peer']}  none={stats['match_none']}",
            f"Final subtitles: {stats['final_subtitles']}",
            "Teams-only audio (process loopback) — 20 ms chunks with sound / total:",
            *[f"  {a['label']} PID {a['pid']}: {a['nonzero']} / {a['total']}" + (f"  ({a['note']})" if a.get("note") else "")
              for a in list(audio_targets)],
            "Audio sessions seen (samples with peak>0.01 / samples; states; parent chain up to Teams root):",
            *[f"  PID {pid} {exe or '?'} [{dev}]: {st['loud']} / {st['samples']}  {dict(st['states'])}  {' <- '.join(st['chain'])}"
              for (pid, exe, dev), st in sorted(session_stats.items(), key=lambda kv: (-kv[1]["loud"], kv[0][0]))],
            "Audio-session selection would choose (PID: samples): "
            + (", ".join(f"{pid}: {n}" for pid, n in chosen_counts.most_common()) or "-"),
            "Teams window titles seen:",
            *[f"  {n:4d}  {t}" for t, n in titles.most_common(10)],
            "Speaking-hint examples:",
            *[f"  {json.dumps(e, ensure_ascii=False)}" for e in speaking_examples[:15]],
        ]
        (out / "summary.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
        for f in files.values():
            f.close()
        print("\n".join(lines), flush=True)
        print(f"\n[probe] 完成。結果在：{out}", flush=True)
    return rc


if __name__ == "__main__":
    sys.exit(main())
