"""v3.27：看「App 認為現在出聲的是哪個視窗」多常換（換了而且其中一邊是影片 → 之前的講者全部退場、編號從「語者 1」重來）。

用途：查「同一部影片被當成換片、冒出很多個語者 1」。跟 App 用同一套選視窗的程式（ChatAppSpeakerMonitor._select_target_window），
只印程式名、種類、音量、是不是最上層視窗；**視窗標題不印**（只印長度與 6 碼雜湊，看得出「同一個視窗換了標題」還是「換了視窗」）。

執行：.\\.venv\\Scripts\\python.exe tools\\media_context_probe.py --seconds 120
"""
import argparse
import ctypes
import hashlib
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from app import uia_speakers as us  # noqa: E402


def tag(title: str) -> str:
    t = (title or "").strip()
    return f"#{hashlib.sha1(t.encode('utf-8')).hexdigest()[:6]}({len(t)}字)" if t else "#（無標題）"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--seconds", type=float, default=120.0)
    ap.add_argument("--every", type=float, default=0.5, help="幾秒看一次（這是量測工具，不是 App；App 本身不輪詢）")
    args = ap.parse_args()
    mon = us.ChatAppSpeakerMonitor(enabled=True, ocr_enabled=False)
    scanner = us._UiaScanner()
    if not scanner.open():
        print("開不了 UIA／音訊工作階段")
        return 1
    last, changes, samples, keys = None, 0, 0, {}
    t0 = time.time()
    try:
        while time.time() - t0 < args.seconds:
            peaks = scanner.get_active_audio_peaks()
            picked = mon._select_target_window(peaks)
            samples += 1
            if picked:
                hwnd, pid, exe, title, kind = picked
                snap = us.UiaSpeakerSnapshot(timestamp=time.time(), window_title=title, process_name=exe)
                key = (kind, us.media_context_key(snap))
                keys[key] = keys.get(key, 0) + 1
                if key != last:
                    changes += last is not None
                    why = ""
                    if last is not None:
                        same_exe = last[1].split("|")[0] == key[1].split("|")[0]
                        why = "（同一個程式，標題或視窗換了）" if same_exe else "（換了程式）"
                        why += "  → App 會讓之前的講者退場" if "media_host" in (last[0], kind) else "  → App 不會動講者"
                    fg = int(us.user32.GetForegroundWindow() or 0)
                    sounding = []
                    for z, (h, p, rp, e, ti, _c) in enumerate(us._enumerate_desktop_windows(mon._self_pid)):
                        pk = max(peaks.get(p, 0.0), peaks.get(rp, 0.0))
                        if pk > 0.0:
                            sounding.append(f"{e}/{us._classify_window(e, ti)[1]}/{tag(ti)}/音量{pk:.3f}{'/最上層' if h == fg else ''}/z{z}")
                    print(f"{time.time() - t0:6.1f}s  選到 {exe} [{kind}] {tag(title)} {why}", flush=True)
                    print(f"         有聲音的視窗 {len(sounding)} 個：{'；'.join(sounding[:8])}", flush=True)
                    last = key
            time.sleep(args.every)
    finally:
        scanner.close()
        ctypes.windll.kernel32.SetLastError(0)
    print(f"共看 {samples} 次，選到的視窗換了 {changes} 次，出現過 {len(keys)} 種：")
    for (kind, key), n in sorted(keys.items(), key=lambda x: -x[1]):
        print(f"  {n:4d} 次  {key.split('|')[0]} [{kind}] {tag(key.split('|', 1)[1] if '|' in key else '')}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
