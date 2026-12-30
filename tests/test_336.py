"""v3.36 回歸測試：字幕分享視窗「講到一半就先顯示已經定稿的段落」。

3.34 的字幕分享視窗要等整句講完、翻好才出字，對方看到的比我講的晚一整句。
逐段定稿（3.6）本來就會在句子中間把穩定的子句先翻好（我字幕上的白字，之後不再改）。這一版把那些白字也給分享視窗：
  - 只給白字（`SubtitleItem.translation`）；還沒定稿的橘字（`pending`）永遠不給。
  - 出現過的字不會被改掉：整句定稿時就地換成完整的句子；定稿之後才到的暫時結果不理它。
  - 複製（按鈕、快捷鍵、自動複製）不變：複製的一直是整句講完的譯文。
  - 可以關（`peer_win_live`）。關掉就是 3.34 的樣子。3.36 預設開；3.36.1 起預設關（品質第一，鐵則 U34）。
先量過（tests\\_artifacts 的 AMI 會議錄音，真實管線）：36 句裡 15 句講到一半就有白字，比整句早 1.4 秒（中位數）出現。

A 規則：PeerFeed 的順序、就地更新、晚到的暫時結果、複製用的「最新一句」
B 設定組合：收音方式 × 提早出字開關 × 自動複製；設定視窗、英文介面
C 真視窗：畫出來數像素（還在講的句子是白字、沒有橘字）
D 時序：視窗關著時、改設定的那一刻、回音移除、新的一場、下一句已經開始才到的定稿、不重複重畫
真實語音、真實管線的那一段加在 tests\\test_progressive_commit.py（同一趟順便驗，不多花時間）。

執行：.\\.venv\\Scripts\\python.exe tests\\test_336.py
"""
from __future__ import annotations

import copy
import inspect
import sys
import time
from dataclasses import asdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from PySide6.QtWidgets import QApplication  # noqa: E402

import test_334 as t4  # noqa: E402  共用 3.34 的工具（設定檔指到暫存資料夾、假的剪貼簿、把視窗畫成圖數像素）
from app import config as cfg_mod  # noqa: E402
from app import i18n  # noqa: E402
from app import peer_view as pv  # noqa: E402

OK = True
ME = t4.ME
final, live = t4.final, t4.live


def check(name, cond, detail=""):
    global OK
    OK &= bool(cond)
    print(f"  {'PASS' if cond else 'FAIL'}  {name}{('  -> ' + str(detail)[:300]) if not cond else ''}", flush=True)


def has_feature() -> bool:
    if not hasattr(pv.PeerFeed, "on_live"):
        check("字幕分享視窗會收「講到一半已定稿的段落」（PeerFeed.on_live）", False, "這一版以前整句講完才出字")
        return False
    return True


# ---------------------------------------------------------------- A 規則
def section_rules():
    print("[A] 規則")
    if not has_feature():
        return
    t = pv.text_for_peer
    check("還在講的句子：給的是已定稿的段落（白字）", t("microphone", live(5, "我們下週出貨，價格", "We will ship next week,", "the price"), live=True) == "We will ship next week,")
    check("橘字（還沒定稿的預翻譯）不給", "price" not in t("microphone", live(5, "x", "We will ship next week,", "the price"), live=True))
    check("只有橘字、還沒有白字 → 沒有東西給", t("microphone", live(5, "我們", "", "We will"), live=True) == "")
    check("不指定 live 時跟 3.34 一樣：還在講的不算", t("microphone", live(5, "x", "We will", "ship")) == "")
    check("雙向對話：對方還在講的句子不給對方看", t("two_way", live(7, "Sounds", "聽起來", "不錯"), live=True) == "")
    check("雙向對話：我還在講的句子給", t("two_way", live(ME + 1, "我們", "We will", ""), live=True) == "We will")
    check("翻譯失敗的說明不給", t("microphone", live(6, "x", "（翻譯失敗：連線逾時）"), live=True) == "")
    check("整理成一行", t("microphone", live(6, "x", "Line one,\n  line two"), live=True) == "Line one, line two")

    f = pv.PeerFeed(keep=6)
    f.on_final("microphone", final(1, "一", "One."))
    check("還在講的句子有白字 → 有變、排在最後", f.on_live("microphone", live(2, "二", "Two,", "and")) is True and f.tail(4) == ["One.", "Two,"])
    check("複製用的「最新一句」還是上一句整句（半句不會被複製）", f.latest == (1, "One."))
    check("關掉提早出字的樣子：只看整句", f.tail(4, live=False) == ["One."])
    check("白字沒變（只有橘字在變）→ 沒變", f.on_live("microphone", live(2, "二", "Two,", "and three")) is False)
    check("白字往後接 → 有變、還是同一行", f.on_live("microphone", live(2, "二三", "Two, and three,", "")) is True and f.tail(4) == ["One.", "Two, and three,"] and len(f) == 2)
    check("整句定稿 → 就地換成完整的句子、位置不變", f.on_final("microphone", final(2, "二三四", "Two, and three, and four.")) is True
          and f.tail(4) == ["One.", "Two, and three, and four."] and f.latest == (2, "Two, and three, and four."))
    check("定稿之後才到的暫時結果不理它（不把完整的句子蓋回半句）", f.on_live("microphone", live(2, "二三", "Two, and three,", "")) is False
          and f.tail(4)[-1] == "Two, and three, and four.")
    check("定稿的那一筆拿去當暫時結果也不理", f.on_live("microphone", final(9, "九", "Nine.")) is False and len(f) == 2)

    # 下一句已經開始（有白字了），上一句的定稿才到
    g = pv.PeerFeed(keep=6)
    g.on_final("microphone", final(1, "一", "One."))
    g.on_live("microphone", live(3, "三", "Three,", ""))
    check("上一句的定稿晚到 → 排在還在講的句子前面", g.on_final("microphone", final(2, "二", "Two.")) is True and g.tail(4) == ["One.", "Two.", "Three,"])
    check("這時「最新一句」是剛定稿的那句", g.latest == (2, "Two."))
    g.on_live("microphone", live(4, "四", "Four,", ""))
    check("兩句同時還在講：照開始出字的順序", g.tail(4) == ["One.", "Two.", "Three,", "Four,"])
    g.on_final("microphone", final(4, "四", "Four."))
    check("後面那句先定稿：位置不動（畫面不跳）", g.tail(4) == ["One.", "Two.", "Three,", "Four."] and g.latest == (4, "Four."))
    g.on_final("microphone", final(3, "三", "Three."))
    check("前面那句後定稿：位置不動", g.tail(4) == ["One.", "Two.", "Three.", "Four."])
    check("同一句原封不動再送 → 沒變", g.on_final("microphone", final(3, "三", "Three.")) is False)

    h = pv.PeerFeed(keep=4)
    h.on_live("two_way", live(7, "Sounds", "聽起來", ""))
    check("雙向對話：對方還在講的不進來", len(h) == 0)
    h.on_live("two_way", live(ME + 1, "我", "I", ""))
    check("只有還在講的句子：沒有可以複製的", h.latest == (-1, "") and h.tail(2) == ["I"] and h.tail(2, live=False) == [])
    check("被判定是回音拿掉（還在講的也拿得掉）", h.remove(ME + 1) is True and len(h) == 0)
    h.on_live("microphone", live(1, "a", "Alpha beta", ""))
    check("白字不是往後接（少見）→ 照最新的", h.on_live("microphone", live(1, "a", "Alpha gamma", "")) is True and h.tail(1) == ["Alpha gamma"])
    for i in range(10, 20):
        h.on_live("microphone", live(i, "x", f"L{i}", ""))
    check("只留最近幾句", len(h) == 4 and h.tail(1) == ["L19"])
    check("清空", h.clear() is True and len(h) == 0)

    # 一句從頭到尾：對方看到的字只會往後接
    k = pv.PeerFeed()
    seen = []
    steps = [live(1, "", "", "The"), live(1, "", "", "The firmware"), live(1, "", "The firmware update fixes the focus issue,", "and"),
             live(1, "", "The firmware update fixes the focus issue,", "and we will"),
             live(1, "", "The firmware update fixes the focus issue, and we will send the notes today,", "so"),
             final(1, "", "The firmware update fixes the focus issue, and we will send the notes today, so your team can check.")]
    for it in steps:
        (k.on_final if it.is_final else k.on_live)("microphone", it)
        seen.append((k.tail(1) or [""])[0])
    check("一句從頭到尾：出現過的字不會被改掉，只會往後接", all(b.startswith(a) for a, b in zip(seen, seen[1:])) and seen[0] == "" and seen[2] != "", seen)
    check("橘字的內容從來沒有出現（除非它後來定稿了）", seen[1] == "" and not any(s.endswith(" and") or s.endswith(" so") for s in seen))


# ---------------------------------------------------------------- B 設定組合
def section_combos():
    print("[B] 設定組合：收音方式 × 提早出字 × 自動複製")
    if not has_feature():
        return
    app = QApplication.instance() or QApplication(sys.argv)
    base = cfg_mod.AppConfig()
    if not check_has(base, "peer_win_live"):
        return
    check("預設關（3.36.1 起：還沒經過整句檢查的字不預設給對方看，U34）", base.peer_win_live is False)
    for mode in ("two_way", "microphone", "system_loopback"):
        for live_on in (True, False):
            for auto in (True, False):
                tag = f"{mode}／提早出字{'開' if live_on else '關'}／自動複製{'開' if auto else '關'}"
                b, clips = t4.make_bridge(audio_mode=mode, peer_win_live=live_on, peer_copy_auto=auto)
                try:
                    b.togglePeerWindow()
                    w = b._peer_win
                    mine, theirs = (ME + 1, 5) if mode == "two_way" else (1, 2)
                    b.on_subtitle_update(live(mine, "我們下週", "We will ship next week,", "the price"))
                    exp = ["We will ship next week,"] if live_on else []
                    check(f"{tag}：我講到一半 → 視窗{'先顯示白字' if live_on else '還是空的'}", w.shown_texts() == exp, w.shown_texts())
                    check(f"{tag}：半句不會被複製", clips == [], clips)
                    b.copyLatestForPeer()
                    check(f"{tag}：這時按複製 → 沒有東西可以複製（不複製半句）", clips == [], clips)
                    if mode == "two_way":
                        b.on_subtitle_update(live(theirs, "Sounds", "聽起來不錯，", "我們"))
                        check(f"{tag}：對方講到一半 → 視窗不變", w.shown_texts() == exp, w.shown_texts())
                    b.on_subtitle_update(final(mine, "我們下週出貨，價格不變", "We will ship next week, the price stays the same.", "我"))
                    check(f"{tag}：整句定稿 → 換成完整的句子", w.shown_texts() == ["We will ship next week, the price stays the same."], w.shown_texts())
                    check(f"{tag}：自動複製{'複製整句' if auto else '不複製'}", clips == (["We will ship next week, the price stays the same."] if auto else []), clips)
                    b.on_subtitle_update(live(mine, "我們下週", "We will ship next week,", ""))
                    check(f"{tag}：定稿後晚到的暫時結果不會把視窗蓋回半句", w.shown_texts() == ["We will ship next week, the price stays the same."], w.shown_texts())
                finally:
                    t4.drop_bridge(b)

    # 逐段定稿關著：沒有白字 → 跟 3.34 一樣
    b, clips = t4.make_bridge(audio_mode="microphone", progressive_commit=False, peer_win_live=True)
    try:
        b.togglePeerWindow()
        b.on_subtitle_update(live(1, "我們下週", "", "We will ship"))
        check("逐段定稿關著（只有橘字）：視窗不顯示還在講的句子", b._peer_win.shown_texts() == [])
    finally:
        t4.drop_bridge(b)

    # 設定視窗與英文介面
    from app.ui_overlay import SettingsDialog

    cfg = cfg_mod.AppConfig(peer_win_live=True)
    sd = SettingsDialog(cfg)
    try:
        check("設定視窗有這個勾選、載入開著的設定是勾著的", hasattr(sd, "chk_peer_live") and sd.chk_peer_live.isChecked())
        before = asdict(sd.build_updated_config())
        sd.chk_peer_live.setChecked(False)
        out = sd.build_updated_config()
        check("取消勾選按確定 → 存得進去", before["peer_win_live"] is True and out.peer_win_live is False)
        changed = {k for k, v in asdict(out).items() if before.get(k) != v}
        check("只改這一項，其他設定沒有跟著變", changed == {"peer_win_live"}, changed)
        cfg2 = cfg_mod.AppConfig(peer_win_live=False)
        sd.apply_config_to_widgets(cfg2) if hasattr(sd, "apply_config_to_widgets") else None
        check("載入關著的設定 → 沒有勾", not sd.chk_peer_live.isChecked())
        texts = [sd.chk_peer_live.text(), sd.chk_peer_live.toolTip(), "分享視窗提早出字：", sd.chk_peer_copy_auto.toolTip()]  # v3.39：共用勾選拿掉，說明還在這兩列
        for text in texts:
            for line in [ln.strip() for ln in text.split("\n") if ln.strip()]:
                en = i18n.t_en(line)
                check(f"英文介面：{line[:16]}…", not t4.has_cjk(en), en)
        check("說明提到橘字不顯示、複製不受影響", "橘字" in sd.chk_peer_live.toolTip() and "複製" in sd.chk_peer_live.toolTip())
        check("3.34 的說明不再說「只顯示已經講完的句子」", "只顯示已經講完的句子" not in sd.chk_peer_copy_auto.toolTip())
    finally:
        sd.deleteLater()
        app.processEvents()

    # 設定檔往返
    c = cfg_mod.AppConfig(peer_win_live=False)
    d = asdict(c)
    check("存檔再讀回來還是關的", cfg_mod.AppConfig(**{k: v for k, v in d.items() if k in cfg_mod.AppConfig.__dataclass_fields__}).peer_win_live is False)


def check_has(obj, name) -> bool:
    if not hasattr(obj, name):
        check(f"設定裡有 {name}", False)
        return False
    return True


# ---------------------------------------------------------------- C 真視窗
def section_window():
    print("[C] 真視窗：畫出來數像素")
    if not has_feature():
        return
    app = QApplication.instance() or QApplication(sys.argv)
    b, _clips = t4.make_bridge(audio_mode="microphone", peer_win_lines=2, peer_win_live=True)
    try:
        b.togglePeerWindow()
        w = b._peer_win
        w.resize(900, 240)
        app.processEvents()
        s0 = t4.grab_stats(w)
        check("還沒有字：只有提示、沒有白字", s0["white"] == 0 and s0["hint"] > 0, s0)
        b.on_subtitle_update(live(1, "韌體更新修好了對焦", "The firmware update fixes the focus issue,", "and we will send"))
        app.processEvents()
        s1 = t4.grab_stats(w)
        check("講到一半：白字畫出來了、提示不見（剩下的是白字邊緣的過渡色）", s1["white"] > 200 and s1["hint"] < s1["white"] * 0.02, s1)
        check("沒有橘字（預翻譯不給對方看）", s1["orange"] == 0, s1)
        b.on_subtitle_update(live(1, "韌體更新修好了對焦，今天寄說明", "The firmware update fixes the focus issue, and we will send the notes today,", "so"))
        app.processEvents()
        s2 = t4.grab_stats(w)
        check("白字變多（往後接）", s2["white"] > s1["white"], (s1["white"], s2["white"]))
        b.on_subtitle_update(final(1, "x", "The firmware update fixes the focus issue, and we will send the notes today.", ""))
        b.on_subtitle_update(live(2, "下一句", "Next,", "we"))
        app.processEvents()
        s3 = t4.grab_stats(w)
        check("上一句定稿、下一句講到一半：上一句較暗在上、還在講的白字在下", s3["old"] > 0 and s3["white"] > 0 and s3["old_y"] < s3["white_y"] and s3["orange"] == 0, s3)
        check("背景還是深色、沒有別的東西", s3["bg"] > 0.7, s3["bg"])
        check("視窗上的字就是這兩句", w.shown_texts() == ["The firmware update fixes the focus issue, and we will send the notes today.", "Next,"])
    finally:
        t4.drop_bridge(b)


# ---------------------------------------------------------------- D 時序
def section_timing():
    print("[D] 時序")
    if not has_feature():
        return
    app = QApplication.instance() or QApplication(sys.argv)

    def apply(b, **changes):
        new = copy.deepcopy(b._cfg)
        for key, v in changes.items():
            setattr(new, key, v)
        b._apply_new_config(new)
        app.processEvents()

    b, clips = t4.make_bridge(audio_mode="two_way", peer_copy_auto=True, peer_win_live=True)
    try:
        b.on_subtitle_update(final(ME + 1, "一", "One.", "我"))
        b.on_subtitle_update(live(ME + 2, "二", "Two,", "and"))
        check("視窗還沒開：半句不會被複製（剪貼簿裡是上一句整句）", clips == ["One."], clips)
        b.togglePeerWindow()
        w = b._peer_win
        check("視窗關著時講到一半的句子：打開就看得到", w.shown_texts() == ["One.", "Two,"], w.shown_texts())

        calls = []
        orig = w.set_texts
        w.set_texts = lambda texts: (calls.append(list(texts)), orig(texts))[1]
        for i in range(20):  # 白字沒變、只有橘字一直在變（每秒好幾次）
            b.on_subtitle_update(live(ME + 2, "二", "Two,", "and " + "x" * i))
        check("白字沒變的 20 次暫時結果：視窗一次都不重畫", calls == [], len(calls))
        b.on_subtitle_update(live(ME + 2, "二三", "Two, and three,", ""))
        check("白字變了：同一輪事件就更新（沒有計時器）", calls == [["One.", "Two, and three,"]] and w.shown_texts() == ["One.", "Two, and three,"], calls)

        apply(b, peer_win_live=False)
        check("講到一半把提早出字關掉：半句馬上從視窗拿掉", w.shown_texts() == ["One."], w.shown_texts())
        apply(b, peer_win_live=True)
        check("再打開：已經有的半句馬上回來", w.shown_texts() == ["One.", "Two, and three,"], w.shown_texts())

        b.on_subtitle_update(live(ME + 3, "三", "Third,", ""))
        b.on_subtitle_update(final(ME + 2, "二三四", "Two, and three, and four.", "我"))
        check("下一句已經開始才到的定稿：就地更新、順序不變", w.shown_texts()[-2:] == ["Two, and three, and four.", "Third,"], w.shown_texts())
        check("自動複製：複製剛定稿的整句（不是還在講的那句）", clips[-1] == "Two, and three, and four.", clips)

        b.on_subtitle_removed(ME + 3)
        check("還在講的句子被判定是回音拿掉 → 從視窗消失", w.shown_texts()[-1] == "Two, and three, and four.", w.shown_texts())

        b.on_subtitle_update(live(ME + 4, "四", "Four,", ""))
        b.set_running_state(True)
        check("新的一場開始：連還在講的半句一起清空", w.shown_texts() == [] and b._peer.latest == (-1, ""), w.shown_texts())

        b.on_subtitle_update(live(7, "Their", "對方的話，", ""))
        check("雙向對話：對方講到一半不會出現在視窗", w.shown_texts() == [])
        n_before = len(clips)
        b.on_subtitle_update(live(ME + 5, "五", "Five,", ""))
        b.copyLatestForPeer()
        check("只有半句時按複製：沒有東西進剪貼簿", len(clips) == n_before, clips[n_before:])
    finally:
        t4.drop_bridge(b)

    from app import ui_overlay as ui

    src = inspect.getsource(ui.OverlayBridge._peer_on_live) + inspect.getsource(pv.PeerFeed.on_live)
    check("沒有計時器、沒有背景執行緒（跟著字幕更新的事件走）", not any(x in src for x in ("QTimer", "Thread(", "sleep(", "singleShot")))
    check("複製的程式碼沒有碰還在講的句子", "on_live" not in inspect.getsource(ui.OverlayBridge.copyLatestForPeer)
          and "final" in inspect.getsource(pv.PeerFeed.latest.fget))

    f = pv.PeerFeed()
    t0 = time.perf_counter()
    for i in range(20000):
        f.on_live("microphone", live(i // 50, "x", f"piece {i // 10}", "p"))
    dt = time.perf_counter() - t0
    print(f"     20000 次暫時結果 {dt * 1000:.0f} ms（每次 {dt / 20000 * 1e6:.1f} µs）")
    check("每次暫時結果花不到 50 微秒（每秒好幾次也沒有負擔）", dt / 20000 < 50e-6, dt)


def main() -> int:
    for section in (section_rules, section_combos, section_window, section_timing):
        try:
            section()
        except Exception as exc:  # 一段壞掉不要讓後面的都沒跑
            import traceback

            traceback.print_exc()
            check(f"{section.__name__} 跑得完", False, repr(exc))
    print("ALL_V336_PASSED" if OK else "V336_FAILED")
    return 0 if OK else 1


if __name__ == "__main__":
    sys.exit(main())
