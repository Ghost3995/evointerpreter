"""v3.34 回歸測試：給對方看（雙向升級 ②③）。

順序：先「念給對方聽」（3.21 已做），再「一鍵複製／貼到 Teams 聊天」，最後「乾淨的英文字幕小視窗」。
這一版做後兩項，照最保守的讀法：
  ② 一鍵＝按一下（工具列／快捷鍵／系統匣）就把「最新一句給對方看的譯文」放進剪貼簿；貼上與送出由使用者自己按，程式不代送。
  ③ 乾淨＝視窗上只有譯文：沒有原文、講者名字、時間、還沒定稿的字；是一般視窗，Teams「分享 → 視窗」選得到。
哪些句子算「給對方看」：只收定稿；雙向對話只收「我」說的（對方說的話的譯文是給我看的）。

A 規則：哪些句子給對方看、同一句重送就地更新、回音移除、上限
B 排版：字級跟著視窗、放不下先縮字再少顯示舊的、最新一句永遠在
C 真視窗：真的建立視窗、畫出來數像素（白字在下、舊句較暗、沒有橘字）、Win32 視窗樣式（Teams 選得到）
D 介面接線 × 設定組合：收音方式 × 自動複製；一鍵複製只有譯文；快捷鍵；位置記得住；開關兩次不動其他設定
E 真的 QML 工具列按鈕、系統匣、設定視窗、英文介面
F 時序：視窗關著時來的句子、暫時結果不顯示、修正後重送、回音、新的一場清空、舊句更新不蓋掉剪貼簿
真的剪貼簿＋真的按鍵在 tests\\test_hotkeys.py（需要螢幕解鎖）。

執行：.\\.venv\\Scripts\\python.exe tests\\test_334.py
"""
from __future__ import annotations

import copy
import ctypes
import gc
import inspect
import sys
import tempfile
import time
from dataclasses import asdict
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from PySide6.QtCore import QMetaObject, QPointF, Qt  # noqa: E402
from PySide6.QtGui import QAction, QImage  # noqa: E402
from PySide6.QtQuick import QQuickItem  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from app import config as cfg_mod  # noqa: E402
from app import hotkeys as hk  # noqa: E402
from app import i18n, two_way  # noqa: E402
from app.pipeline import SubtitleItem  # noqa: E402

try:
    from app import peer_view as pv
except ImportError:  # 3.33 以前沒有這個模組
    pv = None

OK = True
ME = two_way.ME_UTT_OFFSET
_tmp = tempfile.TemporaryDirectory()
cfg_mod.USER_DATA_DIR, cfg_mod.CONFIG_PATH = Path(_tmp.name), Path(_tmp.name) / "config.json"  # 測試不碰真的設定檔


def check(name, cond, detail=""):
    global OK
    OK &= bool(cond)
    print(f"  {'PASS' if cond else 'FAIL'}  {name}{('  -> ' + str(detail)[:300]) if not cond else ''}", flush=True)


def has_cjk(s: str) -> bool:
    return any("一" <= c <= "鿿" for c in s)


def final(uid, original, translation, name=""):
    return SubtitleItem(uid, "10:00:00", "zh", original, translation, True, speaker_name=name)


def live(uid, original, translation, pending=""):
    return SubtitleItem(uid, "10:00:00", "zh", original, translation, False, pending=pending)


def need_module() -> bool:
    if pv is None:
        check("有 app/peer_view.py（給對方看）", False, "這一版以前沒有這個功能")
        return False
    return True


# ---------------------------------------------------------------- A 規則
def section_rules():
    print("[A] 規則：哪些句子給對方看")
    if not need_module():
        return
    t = pv.text_for_peer
    check("雙向對話：「我」說的話的譯文給對方看", t("two_way", final(ME + 1, "我們下週出貨", "We will ship next week.")) == "We will ship next week.")
    check("雙向對話：對方說的話的譯文是給我看的，不給對方", t("two_way", final(7, "Sounds good.", "聽起來不錯。")) == "")
    check("麥克風／系統音訊：每一句定稿都算", t("microphone", final(3, "你好", "Hello.")) == "Hello." and t("system_loopback", final(4, "Hi", "嗨")) == "嗨")
    check("還沒定稿的句子不算（白字、橘字都不算）", t("microphone", live(5, "我們下", "We will", "ship")) == "")
    check("翻譯失敗的說明文字不是譯文", t("microphone", final(6, "你好", "（翻譯失敗：連線逾時）")) == "")
    check("沒有譯文就不算（不拿原文充數）", t("microphone", final(8, "你好", "  ")) == "")
    check("譯文整理成一行（貼到聊天不會斷成幾則）", t("microphone", final(9, "a", "Line one.\n  Line two.")) == "Line one. Line two.")

    f = pv.PeerFeed(keep=5)
    check("一開始沒有可以複製的", f.latest == (-1, "") and f.tail(2) == [] and len(f) == 0)
    check("我的定稿 → 有變", f.on_final("two_way", final(ME + 1, "一", "One.")) is True and f.latest == (ME + 1, "One."))
    check("對方的定稿 → 沒變", f.on_final("two_way", final(2, "Two", "二")) is False and f.latest == (ME + 1, "One."))
    check("同一句原封不動再送 → 沒變（不重畫、不重複複製）", f.on_final("two_way", final(ME + 1, "一", "One.")) is False and len(f) == 1)
    f.on_final("two_way", final(ME + 2, "二", "Two."))
    check("同一句修正後再送 → 就地更新，不會變成兩句、順序不變",
          f.on_final("two_way", final(ME + 1, "一", "Number one.")) is True and f.tail(4) == ["Number one.", "Two."] and f.latest == (ME + 2, "Two."))
    check("判定是回音被移除的句子拿掉", f.remove(ME + 2) is True and f.latest == (ME + 1, "Number one.") and f.remove(999) is False)
    for i in range(10, 30):
        f.on_final("two_way", final(ME + i, "x", f"S{i}."))
    check("只留最近幾句（長會議不會一直長）", len(f) == 5 and f.tail(2) == ["S28.", "S29."], len(f))
    check("清空（新的一場）", f.clear() is True and f.latest == (-1, "") and f.clear() is False)
    check("行數設定夾在 1–4，壞值用預設", [pv.clamp_lines(v) for v in (0, 1, 4, 9, "x", None)] == [1, 1, 4, 4, 2, 2])


# ---------------------------------------------------------------- B 排版
SHORT = "We will ship next week."
LONG = ("The firmware update fixes the auto-focus issue, and we will send the release notes right after this meeting "
        "so that your team can verify the change on the production units before the end of this month.")


def section_layout():
    print("[B] 排版：字級跟著視窗，放不下先縮字、再少顯示舊的")
    if not need_module():
        return
    QApplication.instance() or QApplication(sys.argv)
    px0, rows0 = pv.fit_lines([], 900, 240, 2)
    check("沒有句子 → 沒有東西要畫", rows0 == [] and pv.MIN_PX <= px0 <= pv.MAX_PX)
    px_s, rows_s = pv.fit_lines([SHORT], 900, 240, 2)
    px_l, rows_l = pv.fit_lines([LONG], 900, 240, 2)
    check("短句用視窗估出來的字級，長句縮小到放得下", px_l < px_s <= pv.MAX_PX and rows_l[0][1] <= 240 - 2 * pv.MARGIN, (px_s, px_l, rows_l))
    px_big, _ = pv.fit_lines([SHORT], 1800, 480, 2)
    check("視窗拉大字就變大", px_big > px_s, (px_s, px_big))
    for lines in (1, 2, 3, 4):
        px, rows = pv.fit_lines(["A.", "B.", "C.", "D.", "E."], 900, 400, lines)
        check(f"設定最多 {lines} 句 → 只顯示最後 {lines} 句、最新在最後", [t for t, _h in rows] == ["A.", "B.", "C.", "D.", "E."][-lines:], rows)
    px, rows = pv.fit_lines([LONG, LONG, LONG, SHORT], 420, 130, 4)
    total = sum(h for _t, h in rows) + int(px * pv.GAP_FACTOR) * (len(rows) - 1)
    check("小視窗放不下四句 → 從最舊的開始少顯示，最新一句還在、沒有超出視窗",
          rows and rows[-1][0] == SHORT and len(rows) < 4 and total <= 130 - 2 * pv.MARGIN and px >= pv.MIN_PX, (px, [t[:8] for t, _ in rows], total))
    px, rows = pv.fit_lines([SHORT, LONG * 3], 360, 110, 2)
    check("最新一句自己就放不下 → 還是顯示它（用最小字級），不會變成空白", [t for t, _h in rows] == [LONG * 3] and px == pv.MIN_PX, (px, len(rows)))
    check("日文句子用日文字型、韓文用韓文字型、其餘照中文（不會落到細明體）",
          pv.families_for("来週お送りします。")[1] == pv.FONTS_JA[0] and pv.families_for("다음 주에 보내겠습니다.")[1] == pv.FONTS_KO[0]
          and pv.families_for("我們下週出貨")[1] == pv.FONTS_ZH[0] and pv.families_for(SHORT)[0] == pv.FONT_LATIN)


# ---------------------------------------------------------------- C 真視窗
def _near_mask(mask, px):
    """mask 往四周擴 px 像素（不用 scipy）。"""
    import numpy as np

    out = mask.copy()
    for dy in range(-px, px + 1):
        for dx in range(-px, px + 1):
            out |= np.roll(np.roll(mask, dy, axis=0), dx, axis=1)
    return out


def grab_stats(win) -> dict:
    """把視窗畫成圖，數各種顏色的像素（白＝最新一句、灰藍＝舊句、暗灰＝空白時的提示、橘＝不該有）。"""
    img = win.grab().toImage().convertToFormat(QImage.Format.Format_RGB32)
    w, h = img.width(), img.height()
    arr = np.frombuffer(img.constBits(), np.uint8).reshape(h, img.bytesPerLine())[:, : w * 4].reshape(h, w, 4).astype(np.int16)
    b, g, r = arr[..., 0], arr[..., 1], arr[..., 2]

    def near(col, tol=14):
        return (abs(r - col.red()) <= tol) & (abs(g - col.green()) <= tol) & (abs(b - col.blue()) <= tol)

    white = (r >= 236) & (g >= 236) & (b >= 236)
    old = near(pv.FG_OLD, 8)
    ys = np.arange(h)[:, None] / max(1, h - 1)
    return {
        "white": int(white.sum()), "old": int(old.sum()), "hint": int(near(pv.FG_HINT).sum()),
        # 橘＝不該有的預翻譯字。ClearType（字型平滑「2」）在白字筆畫邊緣畫的彩色次像素也落在這個範圍，
        # 所以白字旁 2 像素內的不算（真的橘字整個筆畫都是橘色，離白字遠）。2026-12-09 這台開了 ClearType 後才出現。
        "orange": int((((r >= 200) & (g >= 90) & (g <= 190) & (b <= 100)) & ~_near_mask(white, 2)).sum()),
        "bg": float(near(pv.BG, 4).mean()),
        "white_y": float((ys * white).sum() / max(1, white.sum())), "old_y": float((ys * old).sum() / max(1, old.sum())),
    }


def section_window():
    print("[C] 真視窗：畫出來的樣子與視窗樣式")
    if not need_module():
        return
    app = QApplication.instance() or QApplication(sys.argv)
    win = pv.PeerWindow(2)
    closed = []
    win.closed.connect(lambda: closed.append(1))
    try:
        win.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        win.resize(900, 240)
        win.show()  # 真的顯示出來（改大小的事件要視窗在才會送）
        app.processEvents()
        s = grab_stats(win)
        check("還沒有句子：深色底、一行暗色提示，沒有白字", s["white"] == 0 and s["old"] == 0 and s["hint"] > 50 and s["bg"] > 0.9, s)
        win.set_texts([SHORT])
        s = grab_stats(win)
        check("一句：只有白字（沒有較暗的舊句）", s["white"] > 300 and s["old"] < s["white"] * 0.02, s)
        check("字靠下排（字幕的位置）", s["white_y"] > 0.5, s["white_y"])
        win.set_texts(["Okay, got it.", SHORT])
        s = grab_stats(win)
        check("兩句：最新一句白字在下、上一句較暗在上", s["white"] > 300 and s["old"] > 100 and s["old_y"] < s["white_y"], s)
        check("視窗上沒有橘字（沒有還沒定稿的字）", s["orange"] == 0, s["orange"])
        win.set_texts(["One.", "Two.", "Three."])
        check("設定兩句時第三句進來 → 最舊的那句不見", win.shown_texts() == ["Two.", "Three."], win.shown_texts())
        win.set_lines(1)
        check("改成一句 → 只剩最新一句", win.shown_texts() == ["Three."] and win.lines() == 1)
        win.set_lines(3)
        px_before = win.font_px()
        win.resize(1500, 420)
        app.processEvents()
        check("視窗拉大 → 字變大、三句都在", win.font_px() > px_before and win.shown_texts() == ["One.", "Two.", "Three."], (px_before, win.font_px()))
        win.resize(360, 110)
        app.processEvents()
        win.set_texts([LONG, LONG, SHORT])
        s = grab_stats(win)
        check("縮到最小：最新一句還在、有畫出白字", win.shown_texts()[-1] == SHORT and s["white"] > 50, (win.shown_texts(), s["white"]))

        # 真的視窗樣式：Teams「分享 → 視窗」列的是看得到、有標題、不是工具視窗的一般視窗
        win.resize(700, 200)
        app.processEvents()
        u = ctypes.windll.user32
        hwnd = int(win.winId())
        buf = ctypes.create_unicode_buffer(128)
        u.GetWindowTextW(ctypes.c_void_p(hwnd), buf, 128)
        style = u.GetWindowLongW(ctypes.c_void_p(hwnd), -16)
        ex = u.GetWindowLongW(ctypes.c_void_p(hwnd), -20)
        check("視窗標題是固定的英文「Live Subtitles」（對方在分享畫面上看得到標題列）", buf.value == pv.WINDOW_TITLE == "Live Subtitles", buf.value)
        check("是看得到的一般視窗：有標題列、不是工具視窗", bool(u.IsWindowVisible(ctypes.c_void_p(hwnd))) and (style & 0x00C00000) == 0x00C00000 and not (ex & 0x80),
              (hex(style & 0xFFFFFFFF), hex(ex & 0xFFFFFFFF)))
        check("不置頂（不擋使用者的畫面）", not (ex & 0x8) and not bool(win.windowFlags() & Qt.WindowType.WindowStaysOnTopHint))
        check("介面翻譯不會動到這個視窗（標題是給對方看的）", bool(win.property("i18n_skip")))
        x, y, w, h = win.geometry_tuple()
        check("讀得到位置與大小", (w, h) == (700, 200), (x, y, w, h))
        check("記住的位置不在任何螢幕上 → 不用它（拔掉外接螢幕後不會開在看不到的地方）",
              pv.on_any_screen(x, y, w, h) and not pv.on_any_screen(-50000, -50000, 700, 200))
        off = pv.PeerWindow(2, (-50000, -50000, 700, 200))
        check("那種情況用預設大小開", (off.width(), off.height()) == pv.DEFAULT_SIZE and off.x() > -40000, (off.x(), off.width()))
        off.deleteLater()
        win.close()
        app.processEvents()
        check("按 ✕ 關掉 → 通知一次、視窗隱藏", closed == [1] and not win.isVisible(), closed)
    finally:
        win.hide()
        win.deleteLater()
        app.processEvents()


# ---------------------------------------------------------------- D 介面接線 × 設定組合
def make_bridge(**cfg_kw):
    from app import ui_overlay as ui

    cfg = cfg_mod.AppConfig(**cfg_kw)
    cfg.hotkeys = {a: "" for a in hk.DEFAULT_HOTKEYS}
    b = ui.OverlayBridge(cfg)
    clips = []
    b._clipboard_set = lambda text: clips.append(text)  # 邏輯測試不碰真的剪貼簿（螢幕鎖著時讀寫都不可靠；真的那一段在 test_hotkeys）
    return b, clips


def drop_bridge(b):
    app = QApplication.instance()
    b.cleanup()
    b.deleteLater()
    app.processEvents()


def section_bridge():
    print("[D] 介面接線 × 設定組合")
    app = QApplication.instance() or QApplication(sys.argv)
    base = cfg_mod.AppConfig()
    fields = ("peer_buttons", "peer_copy_auto", "peer_win_lines")
    if not all(hasattr(base, k) for k in fields):
        check("設定裡有「給對方看」的三個項目", False, [k for k in fields if not hasattr(base, k)])
        return
    check("預設：工具列不多按鈕、不自動複製、視窗顯示兩句（沒動過的人畫面跟以前一樣）",
          base.peer_buttons is False and base.peer_copy_auto is False and base.peer_win_lines == 2)
    check("兩個快捷鍵動作都有、預設不綁鍵（不搶其他程式的組合鍵）",
          hk.DEFAULT_HOTKEYS.get("copy_last") == "" and hk.DEFAULT_HOTKEYS.get("peer_window") == "" and len(set(hk.ACTION_IDS.values())) == len(hk.ACTION_IDS))

    me_item = final(ME + 3, "我們下週出貨", "We will ship next week.", "我")
    peer_item = final(7, "Sounds good.", "聽起來不錯。", "對方")
    expect = {  # 收音方式 → 兩句都定稿後「最新一句給對方看的」
        "two_way": "We will ship next week.",   # 對方那句不算
        "microphone": "聽起來不錯。",             # 每一句都算，最新的是後面那句
        "system_loopback": "聽起來不錯。",
    }
    for mode, want in expect.items():
        for auto in (False, True):
            b, clips = make_bridge(audio_mode=mode, peer_copy_auto=auto)
            try:
                tag = f"{mode}／自動複製{'開' if auto else '關'}"
                b.copyLatestForPeer()
                check(f"{tag}：還沒有句子時按複製 → 說明還沒有、剪貼簿不動", clips == [] and "還沒有" in b._status_text, (clips, b._status_text))
                b.on_subtitle_update(live(ME + 3, "我們下", "We will", "ship"))
                check(f"{tag}：暫時結果不會進剪貼簿、也不算最新一句", clips == [] and b._peer.latest == (-1, ""), clips)
                b.on_subtitle_update(me_item)
                b.on_subtitle_update(peer_item)
                auto_want = ([] if not auto else (["We will ship next week."] if mode == "two_way" else ["We will ship next week.", "聽起來不錯。"]))
                check(f"{tag}：定稿後剪貼簿 {'每句給對方看的都自動複製' if auto else '沒有被動過'}", clips == auto_want, clips)
                clips.clear()
                b.copyLatestForPeer()
                check(f"{tag}：按一下複製 → 剪貼簿只有最新一句的譯文（沒有原文、名字、時間）", clips == [want], clips)
                check(f"{tag}：狀態列告訴使用者到聊天視窗貼上", "已複製" in b._status_text and "貼上" in b._status_text, b._status_text)
            finally:
                drop_bridge(b)

    b, clips = make_bridge(audio_mode="two_way")
    try:
        cbs = b._hotkey_callbacks()
        check("快捷鍵接到同一個動作", cbs.get("copy_last") == b.copyLatestForPeer and cbs.get("peer_window") == b.togglePeerWindow)
        b.on_subtitle_update(final(ME + 1, "一", "One."))
        b.on_subtitle_update(final(ME + 2, "二", "Two."))
        b.on_subtitle_update(final(ME + 3, "三", "Three."))
        before = asdict(b._cfg)
        check("還沒按之前沒有視窗（按了才建立）", b._peer_win is None and b.peerWindowOpen is False)
        b.togglePeerWindow()
        app.processEvents()
        win = b._peer_win
        check("按一下 → 字幕分享視窗開啟，顯示最近兩句（設定的句數）",
              win is not None and win.isVisible() and b.peerWindowOpen is True and win.shown_texts() == ["Two.", "Three."], win and win.shown_texts())
        check("開視窗不搶焦點（用快捷鍵開的時候不打斷正在打字的視窗）", win.testAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating))
        check("狀態列告訴使用者在 Teams 分享哪個視窗", "Live Subtitles" in b._status_text and "分享" in b._status_text, b._status_text)
        check("開視窗不會動到剪貼簿", clips == [], clips)
        win.setGeometry(140, 160, 640, 200)
        app.processEvents()
        b.togglePeerWindow()
        app.processEvents()
        check("再按一下 → 關閉", not win.isVisible() and b.peerWindowOpen is False and "已關閉" in b._status_text, b._status_text)
        after = asdict(b._cfg)
        geo = ("peer_win_x", "peer_win_y", "peer_win_w", "peer_win_h")
        check("開關一次：除了記住視窗位置，其他設定完全沒動", {k: v for k, v in after.items() if k not in geo} == {k: v for k, v in before.items() if k not in geo},
              [k for k in before if before[k] != after[k]])
        check("位置與大小記下來並存檔", (after["peer_win_w"], after["peer_win_h"]) == (640, 200) and cfg_mod.AppConfig.load().peer_win_w == 640,
              [after[k] for k in geo])
        b.togglePeerWindow()
        app.processEvents()
        check("再開：同一個視窗、同一個位置", b._peer_win is win and win.isVisible() and (win.width(), win.height()) == (640, 200))
        new = copy.deepcopy(b._cfg)
        new.peer_win_lines = 3
        b._apply_new_config(new)
        app.processEvents()
        check("設定改成三句 → 開著的視窗馬上變三句", win.shown_texts() == ["One.", "Two.", "Three."], win.shown_texts())
        win.close()  # 使用者按 ✕
        app.processEvents()
        check("使用者按 ✕ 關掉 → 按鈕狀態跟著變回關", b.peerWindowOpen is False)
        saved_geo = tuple(getattr(b._cfg, k) for k in geo)
    finally:
        drop_bridge(b)
    check("結束程式後視窗不留著", b._peer_win is None)

    b2, _ = make_bridge(audio_mode="two_way", peer_win_x=saved_geo[0], peer_win_y=saved_geo[1], peer_win_w=saved_geo[2], peer_win_h=saved_geo[3])
    try:
        b2.togglePeerWindow()
        app.processEvents()
        check("重開程式後視窗開在上次的大小", (b2._peer_win.width(), b2._peer_win.height()) == (640, 200), b2._peer_win.geometry_tuple())
    finally:
        drop_bridge(b2)

    # 需求：程式不代替使用者貼上或送出（只放進剪貼簿）
    from app import ui_overlay as ui


    src = inspect.getsource(pv) + "".join(inspect.getsource(getattr(ui.OverlayBridge, n)) for n in
                                         ("copyLatestForPeer", "_peer_on_final", "togglePeerWindow", "_clipboard_set"))
    banned = ("SendInput", "keybd_event", "PostMessage", "SendMessage", "sendEvent", "postEvent", "urlopen", "requests", "socket")
    check("這個功能不送按鍵、不發訊息、不連網路（貼上與送出永遠是使用者自己按）", not [w for w in banned if w in src], [w for w in banned if w in src])


# ---------------------------------------------------------------- E、F 真的 QML 視窗
def _really_visible(item) -> bool:
    while item is not None:
        if not item.property("visible"):
            return False
        item = item.parentItem()
    return True


def section_qml_and_timing():
    print("[E] 真的工具列按鈕、系統匣、設定視窗、英文介面")
    from app.ui_overlay import SettingsDialog, create_overlay_engine

    app = QApplication.instance() or QApplication(sys.argv)

    def pump(sec):
        end = time.time() + sec
        while time.time() < end:
            app.processEvents()
            time.sleep(0.01)

    engine = bridge = win = None
    statuses = []
    try:
        cfg = cfg_mod.AppConfig()
        cfg.wizard_done = True
        cfg.subtitle_mode = False
        cfg.audio_mode = "two_way"
        cfg.hotkeys = {a: "" for a in hk.DEFAULT_HOTKEYS}  # 測試不註冊全域快捷鍵
        engine, bridge = create_overlay_engine(app, cfg)
        if not hasattr(bridge, "copyLatestForPeer"):
            check("主視窗有「複製最新一句的譯文」「字幕分享視窗」兩個動作", False)
            return
        clips = []
        bridge._clipboard_set = lambda text: clips.append(text)
        bridge.state_changed.connect(lambda: statuses.append(bridge._status_text))
        win = engine.rootObjects()[0]
        bridge.set_ready_state(True)
        win.show()
        pump(0.6)
        cbtn = win.findChild(QQuickItem, "peerCopyBtn")
        wbtn = win.findChild(QQuickItem, "peerWinBtn")
        check("工具列有 📋 與 📺 兩個按鈕", cbtn is not None and wbtn is not None, (cbtn, wbtn))
        if cbtn is None or wbtn is None:
            return

        def apply(**changes):
            new = copy.deepcopy(bridge._cfg)
            for k, v in changes.items():
                setattr(new, k, v)
            bridge._apply_new_config(new)
            pump(0.25)

        check("預設兩個按鈕都不在工具列上（沒動過的人工具列跟以前一樣）", not cbtn.property("visible") and not wbtn.property("visible"))
        apply(tb_show_peer_copy=True, tb_show_peer_window=True)  # v3.39：各模式各自勾選（原本 peer_buttons 一個勾選）
        check("設定勾了之後兩個按鈕出現", _really_visible(cbtn) and _really_visible(wbtn))
        for width in (win.width(), win.minimumWidth()):
            win.setWidth(width)
            pump(0.4)
            for name, btn in (("📋", cbtn), ("📺", wbtn)):
                x = btn.mapToScene(QPointF(0, 0)).x()
                check(f"視窗寬 {width}px：{name} 按鈕完整在視窗裡", x >= -0.5 and x + btn.width() <= win.width() + 0.5 and btn.width() > 0 and btn.height() > 0,
                      (round(x), round(btn.width())))
        bridge.on_subtitle_update(final(ME + 1, "我們下週出貨", "We will ship next week.", "我"))
        bridge.on_subtitle_update(final(5, "Sounds good.", "聽起來不錯。", "對方"))
        QMetaObject.invokeMethod(cbtn, "clicked")
        pump(0.2)
        check("按 📋 → 複製「我」那一句的譯文（不是對方那句）", clips == ["We will ship next week."], clips)
        QMetaObject.invokeMethod(wbtn, "clicked")
        pump(0.3)
        pw = bridge._peer_win
        check("按 📺 → 字幕分享視窗開啟、按鈕亮起、視窗上只有我那句的譯文",
              pw is not None and pw.isVisible() and bool(wbtn.property("activeState")) and pw.shown_texts() == ["We will ship next week."], pw and pw.shown_texts())
        QMetaObject.invokeMethod(wbtn, "clicked")
        pump(0.3)
        check("再按 📺 → 關閉、按鈕不亮", not pw.isVisible() and not wbtn.property("activeState"))
        a_copy, a_win = bridge.findChild(QAction, "trayPeerCopy"), bridge.findChild(QAction, "trayPeerWindow")
        check("系統匣選單有這兩項（不用開工具列按鈕也用得到）", a_copy is not None and a_win is not None)
        if a_copy is not None and a_win is not None:
            clips.clear()
            a_copy.trigger()
            a_win.trigger()
            pump(0.3)
            check("系統匣的兩項做同樣的事", clips == ["We will ship next week."] and pw.isVisible(), (clips, pw.isVisible()))
            check("兩項都跟快捷鍵連動（設了組合鍵會顯示在選單上）", {"copy_last", "peer_window"} <= set(bridge._tray_hk_actions))

        # 設定視窗
        sd = SettingsDialog(bridge._cfg)
        chk_pc, chk_pw = sd._tb_checks["tb_show_peer_copy"], sd._tb_checks["tb_show_peer_window"]  # v3.39：在「外觀與工具列」
        check("設定視窗帶出目前的值", chk_pc.isChecked() and chk_pw.isChecked() and not sd.chk_peer_copy_auto.isChecked() and sd.spn_peer_lines.value() == 2)
        chk_pc.setChecked(False)
        sd.chk_peer_copy_auto.setChecked(True)
        sd.spn_peer_lines.setValue(4)
        out = sd.build_updated_config()
        check("按確定 → 三個設定都存得進去", (out.tb_show_peer_copy, out.tb_show_peer_window, out.peer_copy_auto, out.peer_win_lines) == (False, True, True, 4))
        check("句數只能選 1–4", (sd.spn_peer_lines.minimum(), sd.spn_peer_lines.maximum()) == (1, 4))
        ui_texts = [chk_pc.text(), chk_pw.text(), sd.chk_peer_copy_auto.text(), sd.chk_peer_copy_auto.toolTip(), chk_pc.toolTip(), sd.spn_peer_lines.prefix(), sd.spn_peer_lines.suffix(),
                    str(cbtn.property("ToolTip.text") or ""), hk.ACTION_LABELS["copy_last"], hk.ACTION_LABELS["peer_window"],
                    bridge._tray_hk_actions["copy_last"][1], bridge._tray_hk_actions["peer_window"][1],
                    "複製最新一句的譯文（到聊天視窗貼上給對方）", "字幕分享視窗：只有譯文，在 Teams 分享這個視窗給對方看", "關閉字幕分享視窗",
                    "給對方看：", "自動複製譯文：", "字幕分享視窗："]
        for text in ui_texts:
            for line in [ln.strip() for ln in text.split("\n") if ln.strip()] if "\n" in text else [text]:
                if not line.strip():
                    continue
                en = i18n.t_en(line)
                check(f"英文介面：{line.strip()[:18]}…", not has_cjk(en), en)
        sd.deleteLater()

        print("[F] 時序")
        apply(peer_copy_auto=True, peer_win_lines=2, peer_win_live=False)  # v3.36 多了「講到一半先顯示」；這一段測關著的樣子（＝3.34），開著的在 test_336
        clips.clear()
        bridge.on_subtitle_update(live(ME + 2, "價格可以", "The price", "is fine"))
        pump(0.05)
        check("「講到一半先顯示」關著：我正在講的句子（白字、橘字）不會出現在分享視窗、也不會被複製", pw.shown_texts() == ["We will ship next week."] and clips == [], (pw.shown_texts(), clips))
        bridge.on_subtitle_update(final(ME + 2, "價格可以接受", "The price is acceptable.", "我"))
        check("定稿的那一刻視窗就更新（同一輪事件）", pw.shown_texts() == ["We will ship next week.", "The price is acceptable."], pw.shown_texts())
        check("自動複製：複製的是這句", clips == ["The price is acceptable."], clips)
        bridge.on_subtitle_update(final(6, "When?", "什麼時候？", "對方"))
        check("對方講話不會動到分享視窗與剪貼簿", pw.shown_texts()[-1] == "The price is acceptable." and len(clips) == 1, (pw.shown_texts(), clips))
        bridge.on_subtitle_update(final(ME + 1, "我們下週出貨", "We will ship it next week.", "我"))
        check("舊的一句修正後重送 → 視窗上那一句就地更新、順序不變", pw.shown_texts() == ["We will ship it next week.", "The price is acceptable."], pw.shown_texts())
        check("舊句更新不會蓋掉剪貼簿裡最新的那句", clips == ["The price is acceptable."], clips)
        bridge.on_subtitle_update(final(ME + 2, "價格可以接受", "The price is acceptable.", "我"))
        check("同一句原封不動再送一次 → 不重複複製", clips == ["The price is acceptable."], clips)
        pw.close()
        pump(0.1)
        bridge.on_subtitle_update(final(ME + 3, "下週一", "Next Monday.", "我"))
        bridge.on_subtitle_update(final(ME + 4, "謝謝", "Thank you.", "我"))
        bridge.togglePeerWindow()
        pump(0.2)
        check("視窗關著時講的句子，打開就看得到最新的", pw.shown_texts() == ["Next Monday.", "Thank you."], pw.shown_texts())
        bridge.on_subtitle_removed(ME + 4)
        check("被判定是回音而移除的句子，分享視窗也拿掉", pw.shown_texts() == ["The price is acceptable.", "Next Monday."], pw.shown_texts())
        s = grab_stats(pw)
        check("畫出來：白字與較暗的上一句、沒有橘字", s["white"] > 100 and s["old"] > 50 and s["orange"] == 0, s)
        bridge.set_running_state(True)
        pump(0.1)
        bridge.set_running_state(False)
        bridge.set_running_state(True)  # 新的一場
        pump(0.1)
        clips.clear()
        bridge.copyLatestForPeer()
        check("新的一場開始 → 上一場的句子不留在分享視窗上", pw.shown_texts() == [], pw.shown_texts())
        check("也不會被複製出去", clips == [] and "還沒有" in bridge._status_text, (clips, bridge._status_text))
        bridge.set_running_state(False)
        for i in range(100):
            bridge.on_subtitle_update(final(ME + 100 + i, "x", f"Sentence {i}."))
        check("一百句之後只留最近幾十句（長會議不會一直長）、視窗是最新兩句",
              len(bridge._peer) <= pv.KEEP_LINES and pw.shown_texts() == ["Sentence 98.", "Sentence 99."], (len(bridge._peer), pw.shown_texts()))
        seen = sorted(set(s for s in statuses if s.startswith(("📋", "📺"))))
        check("五種狀態列文字都出現過", len(seen) >= 5, seen)
        for s in seen:
            check(f"英文介面：{s[:14]}…", not has_cjk(i18n.t_en(s)), i18n.t_en(s))
    finally:
        if bridge is not None:
            bridge.cleanup()
        if win is not None:
            win.hide()
        cbtn = wbtn = win = pw = None  # noqa: F841
        pump(0.2)
        engine = None  # noqa: F841
        if bridge is not None:
            bridge.deleteLater()
            app.processEvents()
        bridge = None
        gc.collect()


def main():
    for section in (section_rules, section_layout, section_window, section_bridge, section_qml_and_timing):
        try:
            section()
        except Exception as exc:  # 一段壞掉不要讓後面的都沒跑
            import traceback

            traceback.print_exc()
            check(f"{section.__name__} 跑得完", False, repr(exc))
    print("ALL_V334_PASSED" if OK else "V334_FAILED")
    return 0 if OK else 1


if __name__ == "__main__":
    sys.exit(main())
