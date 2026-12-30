"""v3.72：開 Teams 會議抓不到講者名字（#87）、英文關鍵字子字串誤判（#88）、一般程式的標題／畫面字被當講者（#89）、
Teams 標題的公司名稱被當一對一對象（#90）；開會中靈敏度「高」的提示；穿透樣式不一致的判斷（#86 防禦的純邏輯）。

現場的紀錄：會議視窗找到字幕區與名單（caption=True, roster=True），但 11:00:32 起「出聲的視窗」換成一個 Chrome 影片頁，
整場只有「語者 1／旁白／旁白 2…11」。Teams 的聲音是 ms-teams.exe → msedgewebview2.exe → msedgewebview2.exe 這個孫行程在放，
以前只往上找同一個執行檔，聲音從來沒算到 Teams 視窗頭上；Chrome 有一個沒聲音的 Active 工作階段（+40）就贏了會議視窗（+25）。
test_327 F 的假音量直接放在 Teams 視窗自己的 pid 上，所以從來沒抓到。

  A 聲音歸屬（12-16 的行程樹）：WebView2 孫行程 → ms-teams.exe；modulehost（父行程 svchost）→ ms-teams.exe；
    Chrome 分頁照舊；新版 Outlook 的 WebView2 不算給 Outlook；一輪輪詢只拍一次行程快照
  B 開會中挑視窗：Teams 有聲音 → 會議視窗（不是旁邊有 Active 工作階段的 Chrome）；Teams 在用麥克風（通話中）→ 會議視窗優先，
    停在聊天頁的主視窗比會議視窗低、找到字幕區／名單的再高一點
  C 反例：沒開會時照舊（YouTube 有聲音就是 YouTube）；Outlook 提示音不搶走會議；鎖定的視窗照舊；#53 同程式不換視窗照舊
  D 關鍵字整字：「Started」「Delivery」不是影片、「Zoomable」不是會議；TED／YouTube／直播／Zoom 照舊
  E 標題：「聊天 | 公司名 INC. | 帳號 | Microsoft Teams」不是一對一對象；人名照舊；開會中聊天頁的對象不當講者
  F 紀錄：來源換了（包括換到會議）記一行，只有種類＋代號＋通話中與否；會議中名字從哪來只記次數（U15：沒有標題、人名）
  G 一般程式：標題／OCR 得到的字不當講者名字、不在背景截圖 OCR；使用者鎖定的視窗照舊
  H Teams 麥克風監看跟著講者名稱一起開關（事件驅動，假的 MicWatcher）
  I 靈敏度「高」：絕不自動改；Teams 通話中、翻譯中提一次，按了才改成「中」，「不用了」記住
  K 視窗樣式比對（#86 防禦）：穿透／置頂跟 Windows 真的旗標不一致、少了可拉邊框或分層 → 要重套
全部可在鎖螢幕跑（假的行程樹、假的視窗清單、offscreen）。真視窗的樣式讀回在 test_372_window_style.py（只在鎖螢幕跑）。
"""

from __future__ import annotations

import logging
import os
import re
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ["TLT_QUIET_NOTIFY"] = "1"

from app import config as cfg_mod  # noqa: E402

TMP = Path(tempfile.mkdtemp(prefix="tlt372_"))
cfg_mod.USER_DATA_DIR = TMP / "user"
cfg_mod.CONFIG_PATH = TMP / "user" / "config.json"
(TMP / "user" / "logs").mkdir(parents=True)

FAILS: list = []
PASSES = 0


def check(name, ok, detail=""):
    global PASSES
    if ok:
        PASSES += 1
        print("  PASS  " + name)
    else:
        FAILS.append(name)
        print("  FAIL  " + name + f"  -> {str(detail)[:300]}")


def run(section):
    try:
        section()
    except Exception as exc:  # noqa: BLE001 — 舊版沒有新函式時整段算失敗，不中斷其他段
        import traceback

        traceback.print_exc()
        check(f"{section.__name__} 跑完沒有例外", False, repr(exc))


# 12-16 會議當時的行程樹（pid 照當天紀錄；其他是假的）
TEAMS, TEAMS_WV, TEAMS_AUDIO = 137460, 159096, 137916
MODHOST, SVCHOST = 140000, 900
CHROME, CHROME_AUDIO = 136000, 136100
OLK, OLK_WV, OLK_WV2 = 150000, 150100, 150200
SNAP = [
    (4, 1, "explorer.exe"), (SVCHOST, 600, "svchost.exe"),
    (TEAMS, 4, "ms-teams.exe"), (TEAMS_WV, TEAMS, "msedgewebview2.exe"), (TEAMS_AUDIO, TEAMS_WV, "msedgewebview2.exe"),
    (MODHOST, SVCHOST, "ms-teams_modulehost.exe"),
    (CHROME, 4, "chrome.exe"), (CHROME_AUDIO, CHROME, "chrome.exe"),
    (OLK, 4, "olk.exe"), (OLK_WV, OLK, "msedgewebview2.exe"), (OLK_WV2, OLK_WV, "msedgewebview2.exe"),
]


def _peaks(raw, snap=SNAP):
    """[(pid, 峰值, 狀態)] → {pid: 分數}。新版走 peaks_from_sessions；舊版（3.71.1）照它的做法：只往上找同一個執行檔。"""
    from app import audio_sessions as asess

    fn = getattr(asess, "peaks_from_sessions", None)
    if fn is not None:
        from app.uia_speakers import CHAT_PROCESS_APPS

        return fn(raw, snap, CHAT_PROCESS_APPS)
    info = {p: (pp, e) for p, pp, e in snap}
    out = {}
    for pid, pk, st in raw:
        if not (pk >= 0.002 or st == 1):
            continue
        cur = pid
        while cur in info and info[cur][0] in info and info[info[cur][0]][1] == info[pid][1]:
            cur = info[cur][0]
        sc = pk if pk >= 0.002 else 0.0005
        out[pid] = max(out.get(pid, 0), sc)
        out[cur] = max(out.get(cur, 0), sc)
    return out


def section_attribution():
    print("A. 聲音算給誰（12-16 的行程樹）")
    p = _peaks([(TEAMS_AUDIO, 0.2, 1)])
    check("A1 Teams 的 WebView2 孫行程有聲音 → 算給 ms-teams.exe（Teams 視窗掛在它身上）", p.get(TEAMS, 0) >= 0.2, p)
    p = _peaks([(MODHOST, 0.2, 1)])
    check("A2 ms-teams_modulehost.exe（父行程是 svchost、不在 Teams 樹裡）→ 算給 ms-teams.exe", p.get(TEAMS, 0) >= 0.2, p)
    check("A2 svchost 不會被算成在出聲", SVCHOST not in p, p)
    p = _peaks([(CHROME_AUDIO, 0.2, 1)])
    check("A3 Chrome 分頁的聲音照舊算給 Chrome 主行程、不會算給 Teams", p.get(CHROME, 0) >= 0.2 and TEAMS not in p, p)
    p = _peaks([(OLK_WV2, 0.3, 1)])
    check("A4 新版 Outlook 的 WebView2 提示音不算給 Outlook（不是會議程式）", OLK not in p, p)
    p = _peaks([(CHROME_AUDIO, 0.0, 1)])
    check("A5 Active 但沒聲音照舊記一點點（0.0005，#53 靠它）", 0 < p.get(CHROME, 0) < 0.002, p)
    p = _peaks([(TEAMS_AUDIO, 0.0, 0)])
    check("A5 沒聲音又不是 Active：不算", not p, p)

    from app import audio_sessions as asess

    fn = getattr(asess, "owner_pids", None)
    check("A6 有 owner_pids（給代工行程找主人）", fn is not None)
    if fn is not None:
        info = {p: (pp, e) for p, pp, e in SNAP}
        loop = {1: (2, "msedgewebview2.exe"), 2: (1, "msedgewebview2.exe")}
        check("A6 父子循環不會卡死", fn(1, loop, ["ms-teams.exe"])[0] == 1)
        check("A6 不存在的 pid 只回自己", fn(999999, info, ["ms-teams.exe"]) == [999999])

    # A7 一輪輪詢只拍一次行程快照（以前每個工作階段各拍一次：55 個工作階段、每次 20 ms 左右）
    from app import uia_speakers as us

    calls = {"n": 0}
    orig_snap, orig_enum, orig_fg = us._snapshot_processes, us._enumerate_desktop_windows, us._foreground_hwnd

    def fake_snap():
        calls["n"] += 1
        return list(SNAP)

    class FakeScanner:
        _zones: dict = {}

        def _prune_closed_windows(self):
            pass

        def get_active_audio_peaks(self, snapshot=None):
            # 跟真的一樣：有工作階段才算歸屬；沒給快照就自己拍一次
            return _peaks([(TEAMS_AUDIO, 0.2, 1)], snapshot if snapshot is not None else us._snapshot_processes())

        def scan_window(self, hwnd, title, app_name, **kw):
            return us.UiaSpeakerSnapshot(timestamp=time.time(), app_name=app_name, window_title=title,
                                         source_kind=kw.get("source_kind", ""), hwnd=hwnd)

    def fake_enum(_self_pid, include_minimized=False, snapshot=None):
        if snapshot is None:
            us._snapshot_processes()
        return [(1, TEAMS, TEAMS, "ms-teams.exe", "週會 | Microsoft Teams", "w")]

    us._snapshot_processes, us._enumerate_desktop_windows, us._foreground_hwnd = fake_snap, fake_enum, lambda: 1
    try:
        mon = us.ChatAppSpeakerMonitor(enabled=True, ocr_enabled=False)
        snap = mon._poll_windows(FakeScanner())
        check("A7 一輪輪詢只拍一次行程快照（音量歸屬與視窗列舉共用）", calls["n"] == 1, calls)
        check("A7 這輪挑到 Teams 會議視窗", snap.hwnd == 1, snap)
    finally:
        us._snapshot_processes, us._enumerate_desktop_windows, us._foreground_hwnd = orig_snap, orig_enum, orig_fg
    src = (ROOT / "app" / "uia_speakers.py").read_text(encoding="utf-8")
    body = src[src.index("def get_active_audio_peaks"):src.index("def scan_window")]
    check("A7 音量查詢裡不再每個工作階段各找一次上層（find_root_pid_for_pid）", "find_root_pid_for_pid" not in body)


class _Picker:
    """換掉視窗列舉與前景視窗，直接問 _select_target_window。"""

    def __init__(self):
        from app import uia_speakers as us

        self.us = us
        self.wins, self.fg = [], 0
        self._orig = (us._enumerate_desktop_windows, us._foreground_hwnd)
        us._enumerate_desktop_windows = lambda _pid, include_minimized=False, snapshot=None: list(self.wins)
        us._foreground_hwnd = lambda: self.fg

    def close(self):
        self.us._enumerate_desktop_windows, self.us._foreground_hwnd = self._orig

    def pick(self, mon, wins, fg, peaks, zones=()):
        self.wins, self.fg = wins, fg
        try:
            got = mon._select_target_window(peaks, snapshot=SNAP, zone_hwnds=set(zones))
        except TypeError:  # 舊版沒有這兩個參數
            got = mon._select_target_window(peaks)
        return got[0] if got else 0


def _in_call(mon, v=True):
    fn = getattr(mon, "set_in_call", None)
    if fn is not None:
        if hasattr(mon, "call_confirm_s"):
            mon.call_confirm_s = 0  # v3.73：4 秒確認另外在 test_373 測；這裡只看「通話中」的效果
        fn(v)
    return fn is not None


TEAMS_MEET = (1, TEAMS, TEAMS, "ms-teams.exe", "週會 | Microsoft Teams", "w")
TEAMS_CHAT = (2, TEAMS, TEAMS, "ms-teams.exe", "聊天 | CONTOSO LTD. | Alex.Chen@contoso.com | Microsoft Teams", "w")
YT = (3, CHROME, CHROME, "chrome.exe", "SteamOS 實測 - YouTube - Google Chrome", "w")
OUTLOOK = (4, OLK, OLK, "olk.exe", "收件匣 (160) - Alex Chen - Outlook", "w")


def section_pick_meeting():
    print("B. 開會中挑出聲的視窗")
    from app import uia_speakers as us

    pk = _Picker()
    try:
        # B1：12-16 的情況——Teams 在講話（聲音在 WebView2 孫行程）、Chrome 有一個沒聲音的 Active 工作階段、Chrome 在最上層
        mon = us.ChatAppSpeakerMonitor(enabled=True, ocr_enabled=False)
        peaks = _peaks([(TEAMS_AUDIO, 0.15, 1), (CHROME_AUDIO, 0.0, 1)])
        got = pk.pick(mon, [YT, TEAMS_MEET, TEAMS_CHAT], 3, peaks)
        check("B1 Teams 在講話、Chrome 只是 Active 沒聲音、Chrome 在最上層 → 選 Teams 會議視窗（3.71.1 選 Chrome）", got == 1, got)
        has = _in_call(mon, True)
        check("B2 監看器有 set_in_call（Teams 在用麥克風 = 通話中）", has)
        peaks = _peaks([(TEAMS_AUDIO, 0.0, 1), (CHROME_AUDIO, 0.0, 1)])  # 會議裡剛好沒人講話、Chrome 分頁開著（Active、沒聲音）
        got = pk.pick(mon, [YT, TEAMS_MEET, TEAMS_CHAT], 3, peaks)
        check("B2 通話中、會議剛好安靜、Chrome 在最上層也只是 Active → 還是 Teams 會議視窗（不然一安靜就被搶走）", got == 1, got)
        peaks = _peaks([(TEAMS_AUDIO, 0.0, 1), (CHROME_AUDIO, 0.3, 1)])
        got = pk.pick(mon, [YT, TEAMS_MEET, TEAMS_CHAT], 3, peaks)
        check("B2 反過來：會議安靜時 Chrome 真的在放聲音 → 那段聲音是 Chrome 的，選 Chrome（不硬塞給會議）", got == 3, got)
        peaks = _peaks([(TEAMS_AUDIO, 0.1, 1), (CHROME_AUDIO, 0.3, 1)])
        got = pk.pick(mon, [YT, TEAMS_MEET, TEAMS_CHAT], 3, peaks)
        check("B2 會議有人講話、同時 Chrome 也有聲音 → 通話中會議優先", got == 1, got)
        got = pk.pick(mon, [TEAMS_CHAT, TEAMS_MEET, YT], 2, _peaks([(TEAMS_AUDIO, 0.2, 1)]))
        check("B3 通話中、主視窗（聊天頁）在最上層 → 選會議視窗，不是聊天頁", got == 1, got)
        meet2 = (5, TEAMS, TEAMS, "ms-teams.exe", "Microsoft Teams", "w")
        got = pk.pick(mon, [meet2, TEAMS_MEET, TEAMS_CHAT], 5, _peaks([(TEAMS_AUDIO, 0.2, 1)]), zones=[1])
        check("B3 兩個 Teams 視窗：找到字幕區／名單的那個優先", got == 1, got)
    finally:
        pk.close()


def section_pick_reverse():
    print("C. 反例：不該變的照舊")
    from app import uia_speakers as us

    pk = _Picker()
    try:
        mon = us.ChatAppSpeakerMonitor(enabled=True, ocr_enabled=False)
        got = pk.pick(mon, [TEAMS_CHAT, YT], 2, _peaks([(CHROME_AUDIO, 0.3, 1)]))
        check("C1 沒在通話：YouTube 有聲音就選 YouTube（Teams 只是開著）", got == 3, got)
        _in_call(mon, True)
        got = pk.pick(mon, [OUTLOOK, TEAMS_MEET], 4, _peaks([(OLK_WV2, 0.4, 1), (TEAMS_AUDIO, 0.0, 1)]))
        check("C2 通話中 Outlook 新郵件提示音（WebView2）→ 不搶走會議視窗", got == 1, got)
        _in_call(mon, False)
        mon2 = us.ChatAppSpeakerMonitor(enabled=True, ocr_enabled=False)
        mon2.set_locked_window({"hwnd": 0, "exe": "chrome.exe"})  # hwnd 0 = 沒鎖（IsWindow 失敗）→ 照常挑
        got = pk.pick(mon2, [YT, TEAMS_MEET], 3, _peaks([(CHROME_AUDIO, 0.3, 1)]))
        check("C3 鎖定無效時照常挑", got == 3, got)
        film, panel = (11, 500, 500, "potplayermini64.exe", "某部電影.mkv - PotPlayer", "w"), (12, 500, 500, "potplayermini64.exe", "PotPlayer", "w")
        snap = SNAP + [(500, 4, "potplayermini64.exe")]
        p = _peaks([(500, 0.2, 1)], snap)
        mon3 = us.ChatAppSpeakerMonitor(enabled=True, ocr_enabled=False)
        a = pk.pick(mon3, [film, panel], 11, p)
        b = pk.pick(mon3, [panel, film], 12, p)
        check("C4 #53：同一個播放器的另一個視窗跑到最上層，還是原來那個", a == 11 and b == 11, (a, b))
    finally:
        pk.close()


def section_keywords():
    print("D. 瀏覽器標題關鍵字要整個字對到")
    from app.uia_speakers import _classify_window

    table = [
        ("Posted items - Started - Google Chrome", "general_app"),
        ("Delivery report - Google Chrome", "general_app"),
        ("Live now: Q3 plan - Google Chrome", "general_app"),
        ("Zoomable maps - Google Chrome", "general_app"),
        ("Accepted changes - Microsoft Edge", "general_app"),
        ("TED Talk 2024 - Google Chrome", "media_host"),
        ("Keynote - YouTube - Google Chrome", "media_host"),
        ("【直播】新品發表 - Google Chrome", "media_host"),
        ("Zoom Meeting - Google Chrome", "meeting"),
        ("Meet - abc-defg-hij - Google Chrome", "meeting"),
        ("週會 | Microsoft Teams - Microsoft Edge", "meeting"),
    ]
    for title, want in table:
        got = _classify_window("chrome.exe", title)[1]
        check(f"D 「{title}」→ {want}", got == want, got)


def section_titles():
    print("E. Teams 標題：公司名稱不是一對一對象")
    from app import uia_speakers as us

    org = "聊天 | CONTOSO INFORMATION INC. | Alex.Chen@contoso.com | Microsoft Teams"
    check("E1 「聊天 | 公司名 INC. | 帳號」不是人名", us.title_peer_candidate(org, "Teams") == "", us.title_peer_candidate(org, "Teams"))
    for t in ("聊天 | 康途股份有限公司 | Microsoft Teams", "聊天 | Fabrikam Ltd | Microsoft Teams", "聊天 | Contoso Corp. | Microsoft Teams"):
        check(f"E1 「{t.split('|')[1].strip()}」不是人名", us.title_peer_candidate(t, "Teams") == "", us.title_peer_candidate(t, "Teams"))
    person = "聊天 | Nora Kao | CONTOSO | Alex.Chen@contoso.com | Microsoft Teams"  # v3.73：真實格式，帳號前一段是租用戶
    check("E2 人名照舊（聊天 | Nora Kao | 租用戶 | 帳號）", us.title_peer_candidate(person, "Teams") == "Nora Kao")
    check("E2 「陳小明 | Microsoft Teams」照舊", us.title_peer_candidate("陳小明 | Microsoft Teams", "Teams") == "陳小明")
    snap = us.parse_uia_observations(org, "Teams", [], source_kind="meeting")
    check("E3 公司名稱標題解析後沒有一對一對象", snap.single_peer == "", snap.single_peer)

    # E4 開會中停在聊天頁的 Teams 視窗：聊天對象不是正在講話的人
    mon = us.ChatAppSpeakerMonitor(enabled=True, ocr_enabled=False)
    now = time.time()
    chat = us.UiaSpeakerSnapshot(timestamp=now, app_name="Teams", window_title=person, source_kind="meeting",
                                 hwnd=2, single_peer="Nora Kao")
    mon._record_snapshot(chat)
    name, src, _k, _r = mon.match_speaker_for_window(now - 1, now, "")
    check("E4 沒在通話：一對一聊天視窗的對象照舊（chat_peer）", name == "Nora Kao" and src == "chat_peer", (name, src))
    has = _in_call(mon, True)
    name, src, _k, _r = mon.match_speaker_for_window(now - 1, now, "")
    check("E4 通話中：聊天頁的對象不當講者", has and name == "" and src == "", (name, src))
    call = us.UiaSpeakerSnapshot(timestamp=now, app_name="Teams", window_title="Nora Kao | Microsoft Teams",
                                 source_kind="meeting", hwnd=1, single_peer="Nora Kao")
    mon._record_snapshot(call)
    name, src, _k, _r = mon.match_speaker_for_window(now - 1, now + 1, "")
    check("E4 通話中：一對一通話視窗（不是聊天頁）的對象照舊", name == "Nora Kao" and src == "chat_peer", (name, src))


def section_log():
    print("F. 紀錄：來源換了記一行（包括換到會議），會議中名字來源只記次數")
    from types import SimpleNamespace

    from app import pipeline as pl

    lines = []

    class H(logging.Handler):
        def emit(self, r):
            lines.append(r.getMessage())

    h = H()
    logging.getLogger("tlt").addHandler(h)
    logging.getLogger("tlt").setLevel(logging.DEBUG)
    title = "週會 | Microsoft Teams"
    state = {"kind": "meeting", "key": "ms-teams.exe|" + title, "call": True}
    mon = SimpleNamespace(media_context=lambda a, b: (state["kind"], state["key"]), in_call=lambda: state["call"])
    fake = SimpleNamespace(_uia_monitor=mon, _spk_src=None, _meeting_matches={})
    note = getattr(pl.TranslationPipeline, "_note_speaker_source", None)
    log_m = getattr(pl.TranslationPipeline, "_log_meeting_matches", None)
    check("F 有 _note_speaker_source／_log_meeting_matches", note is not None and log_m is not None)
    if note is None or log_m is None:
        logging.getLogger("tlt").removeHandler(h)
        return
    fake._log_meeting_matches = lambda: log_m(fake)
    fake._late_names, fake._late_lock = [], __import__("threading").Lock()  # v4.0（#106）：換來源時清掉字幕晚到的待補清單
    fake._clear_late_names = lambda: getattr(pl.TranslationPipeline, "_clear_late_names")(fake)
    ev = SimpleNamespace(t_start=0.0, t_end=1.0)
    try:
        note(fake, ev, "meeting", "live_captions")
        note(fake, ev, "meeting", "")
        note(fake, ev, "meeting", "live_captions")
        src_lines = [m for m in lines if m.startswith("Speaker source:")]
        check("F 換到會議記一行（3.71.1 遇到會議直接跳過、什麼都沒記）", len(src_lines) == 1 and "meeting#" in src_lines[0], src_lines)
        check("F 那一行有「通話中」與否", src_lines and "in_call=True" in src_lines[0], src_lines)
        state["kind"], state["key"] = "media_host", "chrome.exe|SteamOS 實測 - YouTube - Google Chrome"
        note(fake, ev, "media_host", "")
        src_lines = [m for m in lines if m.startswith("Speaker source:")]
        cnt = [m for m in lines if m.startswith("Meeting speaker names:")]
        check("F 離開會議：再記一行來源、一行名字來源次數", len(src_lines) == 2 and len(cnt) == 1, lines)
        check("F 次數對：live_captions=2、none=1", cnt and "live_captions=2" in cnt[0] and "none=1" in cnt[0], cnt)
        logged = "\n".join(lines)
        check("F 紀錄裡沒有視窗標題、程式名（U15）", "週會" not in logged and "SteamOS" not in logged
              and "chrome.exe" not in logged and "ms-teams.exe" not in logged, logged)
        check("F 來源代號是 6 個十六進位字", all(re.search(r"#[0-9a-f]{6}", m) for m in src_lines), src_lines)
    finally:
        logging.getLogger("tlt").removeHandler(h)
    src = (ROOT / "app" / "pipeline.py").read_text(encoding="utf-8")
    stop = src[src.index("def _do_stop"):src.index("def _do_stop") + 4000]
    check("F 停止時也記一次名字來源次數", "_log_meeting_matches()" in stop)
    res = src[src.index("def _resolve_speaker"):src.index("def _resolve_speaker") + 2500]
    check("F 定稿句的講者判斷會呼叫 _note_speaker_source", "_note_speaker_source(" in res)


def section_general_app():
    print("G. 一般程式：標題／畫面字不當講者名字")
    from app import uia_speakers as us

    mon = us.ChatAppSpeakerMonitor(enabled=True, ocr_enabled=True)
    now = time.time()
    s = us.UiaSpeakerSnapshot(timestamp=now, app_name="olk", window_title="Alex Chen - Outlook", source_kind="general_app",
                              hwnd=77, media_host="收件匣 (160")
    mon._record_snapshot(s)
    name, src, kind, _r = mon.match_speaker_for_window(now - 1, now, "")
    check("G1 一般程式（Outlook）的「收件匣 (160」不當講者名字（12-15 的紀錄）", name == "" and src == "", (name, src, kind))
    v = us.UiaSpeakerSnapshot(timestamp=now + 0.1, app_name="YouTube", window_title="訪談 - 主持人甲 - YouTube - Google Chrome",
                              source_kind="media_host", hwnd=78, media_host="主持人甲")
    mon._record_snapshot(v)
    name, src, _k, _r = mon.match_speaker_for_window(now - 1, now + 1, "")
    check("G2 影片的頻道主照舊", name == "主持人甲" and src == "media_host", (name, src))

    started = []
    orig = us.threading.Thread

    class T:
        def __init__(self, *a, **kw):
            started.append(kw.get("name", ""))

        def start(self):
            pass

    us.threading.Thread = T
    try:
        g = us.UiaSpeakerSnapshot(timestamp=now, app_name="olk", window_title="收件匣 (160) - Outlook", source_kind="general_app", hwnd=79)
        mon._schedule_host_enrichment(g)
        check("G3 一般程式不在背景截圖 OCR 找頻道主", not started, started)
        m = us.UiaSpeakerSnapshot(timestamp=now, app_name="YouTube", window_title="另一部 - YouTube - Google Chrome", source_kind="media_host", hwnd=80)
        mon._schedule_host_enrichment(m)
        check("G3 影片照舊會找", started == ["MediaHostEnricher"], started)
        started.clear()
        mon._locked_target = {"hwnd": 81}
        lk = us.UiaSpeakerSnapshot(timestamp=now, app_name="app", window_title="某個播放程式", source_kind="general_app", hwnd=81)
        mon._schedule_host_enrichment(lk)
        check("G4 使用者鎖定的一般視窗照舊會找", started == ["MediaHostEnricher"], started)
    finally:
        us.threading.Thread = orig
    mon2 = us.ChatAppSpeakerMonitor(enabled=True, ocr_enabled=False)
    mon2._locked_target = {"hwnd": 82}
    lk = us.UiaSpeakerSnapshot(timestamp=now, app_name="app", window_title="講座錄影", source_kind="general_app", hwnd=82, media_host="王老師")
    mon2._record_snapshot(lk)
    name, src, _k, _r = mon2.match_speaker_for_window(now - 1, now, "")
    check("G4 使用者鎖定的一般視窗：認出的主講人照舊給", name == "王老師" and src == "media_host", (name, src))


def section_mic_watch():
    print("H. Teams 麥克風監看跟著講者名稱一起開關（假的 MicWatcher，事件驅動）")
    from app import uia_speakers as us

    made = []

    class FakeWatcher:
        def __init__(self, cb):
            self.cb, self.started, self.stopped = cb, False, False
            made.append(self)

        def start(self):
            self.started = True
            return True

        def stop(self):
            self.stopped = True

        def current(self):
            return True

    try:
        mon = us.ChatAppSpeakerMonitor(enabled=True, ocr_enabled=False, mic_watcher_factory=FakeWatcher)
    except TypeError as exc:
        check("H 監看器可以換假的麥克風監看", False, exc)
        return
    if hasattr(mon, "call_confirm_s"):
        mon.call_confirm_s = 0  # v3.73：4 秒確認另外在 test_373 測
    calls = []
    mon.on_call_change = calls.append
    mon.start()
    try:
        check("H1 開始抓講者名稱 → 開始監看 Teams 麥克風", len(made) == 1 and made[0].started)
        check("H1 一開始就在通話中 → 馬上知道", mon.in_call() and calls == [True], calls)
        made[0].cb(False)
        check("H2 Teams 放開麥克風 → 不在通話中、通知一次", not mon.in_call() and calls == [True, False], calls)
        made[0].cb(False)
        check("H2 狀態沒變不重複通知", calls == [True, False], calls)
        mon.set_enabled(False)
        check("H3 關掉講者名稱 → 停止監看", made[0].stopped)
        mon.set_enabled(True)
        check("H3 再打開 → 重新監看", len(made) == 2 and made[1].started)
    finally:
        mon.stop()
    check("H4 停止 → 監看也停", made[-1].stopped)
    src = (ROOT / "app" / "meeting_watch.py").read_text(encoding="utf-8")
    check("H5 真的 MicWatcher 是等登錄變更通知（RegNotifyChangeKeyValue），不是計時輪詢（U11）", "RegNotifyChangeKeyValue" in src)


def section_sensitivity():
    print("I. 語者靈敏度「高」：不自動改；通話中提一次，按了才改")
    from PySide6.QtWidgets import QApplication

    from app import hotkeys as hk
    from app import ui_overlay as ui

    app = QApplication.instance() or QApplication([])
    cfg = cfg_mod.AppConfig()
    cfg.hotkeys = {a: "" for a in hk.DEFAULT_HOTKEYS}
    cfg.speaker_sensitivity = "high"
    engine, bridge = ui.create_overlay_engine(app, cfg)
    try:
        on_call = getattr(bridge, "on_teams_call", None)
        check("I 介面接得到 Teams 通話狀態", on_call is not None)
        if on_call is None:
            return
        on_call(True)
        check("I1 沒在翻譯時不提", bridge._notice is None or bridge._notice[0] != "sensitivity", bridge._notice)
        bridge.set_running_state(True)
        check("I2 通話中開始翻譯 → 提一次", bridge._notice is not None and bridge._notice[0] == "sensitivity", bridge._notice)
        check("I2 靈敏度沒有被自動改（U1）", bridge._cfg.speaker_sensitivity == "high")
        check("I2 按鈕是「改成『中』」", "中" in bridge.noticeAction, bridge.noticeAction)
        bridge.acceptNotice()
        check("I3 按了 → 改成「中」", bridge._cfg.speaker_sensitivity == "medium", bridge._cfg.speaker_sensitivity)
        bridge.set_running_state(False)
        # 「不用了」：記住、不再提
        bridge._cfg.speaker_sensitivity = "high"
        bridge._notice_shown.discard("sensitivity")
        bridge.set_running_state(True)
        on_call(True)
        check("I4 再一次：又提", bridge._notice is not None and bridge._notice[0] == "sensitivity", bridge._notice)
        bridge.dismissNotice()
        check("I4 「不用了」→ 靈敏度維持「高」、記住不再提", bridge._cfg.speaker_sensitivity == "high"
              and getattr(bridge._cfg, "sensitivity_hint_off", False))
        bridge._notice_shown.discard("sensitivity")
        on_call(True)
        check("I4 按過「不用了」就不再提", bridge._notice is None or bridge._notice[0] != "sensitivity", bridge._notice)
        bridge._cfg.sensitivity_hint_off = False
        bridge._cfg.speaker_sensitivity = "medium"
        bridge._notice_shown.discard("sensitivity")
        on_call(True)
        check("I5 靈敏度不是「高」不提", bridge._notice is None or bridge._notice[0] != "sensitivity", bridge._notice)
        bridge.set_running_state(False)
        d = cfg_mod.AppConfig()
        check("I6 新安裝的預設靈敏度還是「中」（沒動）", d.speaker_sensitivity == "medium")
    finally:
        bridge.cleanup()
        del engine
        bridge.deleteLater()
        app.processEvents()
    src = (ROOT / "app" / "entry.py").read_text(encoding="utf-8")
    check("I7 程式真的把 Teams 通話狀態接到介面", "teams_call_changed.connect(bridge.on_teams_call)" in src)


def section_style_logic():
    print("K. 視窗樣式比對（#86 防禦的純邏輯）")
    from app import ui_overlay as ui

    fn = getattr(ui, "native_style_problems", None)
    check("K 有 native_style_problems", fn is not None)
    if fn is None:
        return
    st_ok = ui.WS_THICKFRAME
    ex = ui.WS_EX_LAYERED
    check("K1 一致：沒有問題", fn(st_ok, ex, False, False) == [])
    check("K1 穿透開、Windows 也有 WS_EX_TRANSPARENT：沒有問題", fn(st_ok, ex | ui.WS_EX_TRANSPARENT, True, False) == [])
    check("K2 穿透關了、Windows 還留著 WS_EX_TRANSPARENT（點不到）", "transparent" in fn(st_ok, ex | ui.WS_EX_TRANSPARENT, False, False))
    check("K2 少了 WS_THICKFRAME（拉不動邊框）", "thickframe" in fn(0, ex, False, False))
    check("K2 少了 WS_EX_LAYERED", "layered" in fn(st_ok, 0, False, False))
    check("K2 要置頂、Windows 沒有 WS_EX_TOPMOST", "topmost" in fn(st_ok, ex, False, True))
    src = (ROOT / "app" / "ui_overlay.py").read_text(encoding="utf-8")
    for spot, marker in (("切穿透", 'self._verify_native_style("click-through")'), ("切置頂", 'self._verify_native_style("always-on-top")'),
                         ("拉邊框失敗", 'self._verify_native_style("resize failed", force=True)'),
                         ("螢幕重排", 'self._verify_native_style("screen change")')):
        check(f"K3 {spot}之後讀回樣式", marker in src)


def main() -> int:
    for sec in (section_attribution, section_pick_meeting, section_pick_reverse, section_keywords, section_titles,
                section_log, section_general_app, section_mic_watch, section_sensitivity, section_style_logic):
        run(sec)
    print(f"passed {PASSES}, failed {len(FAILS)}")
    if FAILS:
        return 1
    print("ALL_372_TEAMS_PICK_PASSED")
    return 0


if __name__ == "__main__":
    sys.exit(main())
