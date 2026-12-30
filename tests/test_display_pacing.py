"""v3.14 字幕顯示節奏（不需要畫面、不需要模型）。

電影模式只顯示一句時，翻譯剛出來就立刻跳下一句，來不及讀；用 1.75 倍速看影片時更明顯。
`SubtitleListModel`（`app/ui_overlay.py`）＋ `app/display_pacing.py`，用假時鐘逐步推進：
A. 白字至少留到讀完（≥1.2 秒）；新句子只有「即時辨識中」時不擠掉白字；有可讀內容時最多等 0.8 秒就換上
   （v3.23 起不再暫時多一行：畫面行數永遠不超過使用者設定的句數，實際發生過電影模式選一句卻出現兩句）。
B. 絕不落後超過一句：最多多一行。
C. 倍速模擬（1.0／1.5／1.75／2.0x）：每一句都出現過、每句至少看得到 1.2 秒、畫面最多 句數+1 行。
D. 同一講者 1 秒內接著講的短句合併成一張卡；不同講者、長句、間隔太久不合併；回音移除只拿掉那一段。
E. 關閉時維持舊行為（新句子立刻取代）。
F. 原文顏色導讀：剛辨識到的字（新增部分，至少最後 3 個詞／4 個中文字）全亮，之前的字半透明；定稿後不分色。

執行：.\\.venv\\Scripts\\python.exe tests\\test_display_pacing.py
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from PySide6.QtCore import QCoreApplication  # noqa: E402

from app import two_way  # noqa: E402
from app.pipeline import SubtitleItem  # noqa: E402

OK = True


def check(name, cond, detail=""):
    global OK
    OK &= bool(cond)
    print(f"  {'PASS' if cond else 'FAIL'}  {name}{('  -> ' + str(detail)[:300]) if detail and not cond else ''}", flush=True)


class Clock:
    def __init__(self):
        self.t = 100.0

    def __call__(self):
        return self.t


def item(uid, orig, tr="", final=False, pending="", spk="spk_1"):
    return SubtitleItem(uid, "", "en", orig, tr, final, speaker_id=spk, speaker_name=spk, speaker_color="#fff", pending=pending)


def make(max_items=1, dwell=True, merge=False):
    from app.ui_overlay import SubtitleListModel

    clk = Clock()
    try:
        m = SubtitleListModel(max_items, clock=clk)
    except TypeError:
        return None, clk
    if not hasattr(m, "set_pacing"):
        return None, clk
    m.set_pacing(dwell, merge)
    return m, clk


def rows(m):
    return [m.data(m.index(r, 0), m.UtteranceIdRole) for r in range(m.rowCount())]


def overflow(m):
    return [bool(m.data(m.index(r, 0), m.OverflowRole)) for r in range(m.rowCount())]


def advance(m, clk, sec, step=0.05, on_step=None):
    """推進假時鐘；計時器在 single-shot 到期點觸發，這裡每 50 ms 呼叫一次（_pace_tick 可重複呼叫）。"""
    end = clk.t + sec
    while clk.t < end - 1e-9:
        clk.t = min(end, clk.t + step)
        m._pace_tick()
        if on_step:
            on_step()


TR1 = "大家早安，新版本已經可以開始測試了。"
TR2 = "硬體團隊也修好了電源的問題。"
TR3 = "請確認時程並告訴我樣品何時完成。"


def section_dwell():
    print("A. 白字停留／不擠掉白字／暫時多一行")
    m, clk = make()
    if m is None:
        check("SubtitleListModel 支援顯示節奏（clock、set_pacing）", False)
        return
    m.upsert(item(1, "Good morning, the new build is ready.", TR1, final=True))
    clk.t += 0.3
    m.upsert(item(2, "The hardware team"))
    check("新句子只有『即時辨識中』時不擠掉還沒讀完的白字", rows(m) == [1], rows(m))
    clk.t += 0.3
    m.upsert(item(2, "The hardware team fixed", pending="硬體團隊修好了"))
    check("新句子有可讀的預翻譯：句數 1 就只有一行（不多一行）", rows(m) == [1] and m.rowCount() == 1, rows(m))
    need = m._pacer.need_s(clk.t, TR1)
    check("停留時間至少 1.2 秒", need >= 1.2, need)
    advance(m, clk, 0.7)
    check("新句子有譯文後最多等 0.8 秒：還沒到時舊白字還在", rows(m) == [1], rows(m))
    advance(m, clk, 0.2)
    check("等滿 0.8 秒換上新句子（舊白字已顯示 1.5 秒）", rows(m) == [2], rows(m))
    check("沒有 overflow 行", overflow(m) == [False], overflow(m))

    m, clk = make()
    m.upsert(item(1, "Good morning, the new build is ready.", TR1, final=True))
    clk.t += 0.2
    m.upsert(item(2, "The hardware"))
    advance(m, clk, 4.5)
    check("一直沒有譯文：舊白字讀完後才換成新句子", rows(m) == [2], rows(m))

    m, clk = make()
    m.upsert(item(1, "Good morning.", TR1, final=True))
    advance(m, clk, 5.0)
    m.upsert(item(2, "Next", pending="下一句"))
    check("舊白字已經讀完：新句子直接取代，不多一行", rows(m) == [2], rows(m))
    check("沒有多出的行時不留計時器", not m._pace_timer.isActive())


def section_one_behind():
    print("B. 絕不落後超過一句")
    m, clk = make()
    if m is None:
        return
    m.upsert(item(1, "a", TR1, final=True))
    clk.t += 0.2
    m.upsert(item(2, "b", TR2, final=True))
    clk.t += 0.2
    m.upsert(item(3, "c", TR3, final=True))
    check("連續三句很快定稿：畫面一行、最多落後一句（第 2 句顯示、第 3 句在等）", rows(m) == [2], rows(m))
    advance(m, clk, 0.9)
    check("0.8 秒後換上最新一句", rows(m) == [3], rows(m))
    m2, clk2 = make(max_items=2)
    for i, tr in enumerate((TR1, TR2, TR3, TR1), start=1):
        m2.upsert(item(i, "x", tr, final=True))
        clk2.t += 0.1
    check("句數 2：永遠最多 2 行", rows(m2) == [3, 2], rows(m2))


def simulate(speed):
    """一般語速每 2.4 秒一句（約 14 個中文字），倍速按比例縮短；預翻譯在講到一半出現。"""
    m, clk = make()
    gap = 2.4 / speed
    seen = {}
    max_rows = 0
    tr_list = [TR1, TR2, TR3]

    def observe():
        nonlocal max_rows
        max_rows = max(max_rows, m.rowCount())
        for r in range(m.rowCount()):
            it = m._items[r]
            if it.is_final:
                s = seen.setdefault(it.utterance_id, [clk.t, clk.t])
                s[1] = clk.t

    n = 24
    for k in range(1, n + 1):
        tr = tr_list[k % 3]
        m.upsert(item(k, f"sentence {k}"))
        observe()
        for frac, pend in ((0.35, tr[:4]), (0.7, tr[:9])):
            advance(m, clk, gap * 0.35, on_step=observe)
            m.upsert(item(k, f"sentence {k} more", pending=pend))
            observe()
        advance(m, clk, gap * 0.15, on_step=observe)
        m.upsert(item(k, f"sentence {k} done", tr, final=True))
        observe()
        advance(m, clk, gap * 0.15, on_step=observe)
    advance(m, clk, 5.0, on_step=observe)
    durations = {k: v[1] - v[0] for k, v in seen.items()}
    # 最後一句一直留在畫面，不列入
    short = {k: round(d, 2) for k, d in durations.items() if d < 1.2 - 0.051 and k != n}
    missing = [k for k in range(1, n + 1) if k not in seen]
    return short, missing, max_rows


def section_speeds():
    print("C. 倍速模擬（句數 1）")
    m, _ = make()
    if m is None:
        return
    for speed in (1.0, 1.5, 1.75, 2.0):
        short, missing, max_rows = simulate(speed)
        check(f"{speed}x：每一句都出現過", not missing, missing)
        check(f"{speed}x：每句至少看得到 1.2 秒", not short, short)
        check(f"{speed}x：畫面最多 1 行（句數 1，不多一行）", max_rows <= 1, max_rows)


def section_merge():
    print("D. 短句合併")
    m, clk = make(max_items=2, merge=True)
    if m is None:
        return
    m.upsert(item(1, "OK.", "好。", final=True))
    clk.t += 0.5
    m.upsert(item(2, "Let's start", pending="我們開始"))
    check("同一講者 1 秒內接著講的短句併入同一張卡", rows(m) == [1], rows(m))
    it = m._items[0]
    check("合併卡原文接起來、白字保留前一句、橘字是新的一段",
          it.original == "OK. Let's start" and it.translation == "好。" and it.pending == "我們開始" and not it.is_final,
          (it.original, it.translation, it.pending, it.is_final))
    clk.t += 0.6
    m.upsert(item(2, "Let's start the meeting.", "我們開始開會吧。", final=True))
    it = m._items[0]
    check("後一段定稿後整張卡變白字", it.is_final and it.translation == "好。我們開始開會吧。", (it.translation, it.is_final))
    clk.t += 3.0
    m.upsert(item(3, "Next topic", pending="下一個議題"))
    check("間隔超過 1 秒不合併", rows(m) == [3, 1], rows(m))

    m, clk = make(max_items=2, merge=True)
    m.upsert(item(1, "OK.", "好。", final=True))
    clk.t += 0.3
    m.upsert(item(2, "Sure", pending="當然", spk="spk_2"))
    check("不同講者不合併", rows(m) == [2, 1], rows(m))

    m, clk = make(max_items=2, merge=True)
    m.upsert(item(1, "Good morning, the new build is ready.", TR1, final=True))
    clk.t += 0.3
    m.upsert(item(2, "And", pending="而且"))
    check("前一句不短就不合併", rows(m) == [2, 1], rows(m))

    # run_all test_same_language 抓到：「Hello」（英翻中）＋同語言的「大家好」被併成「Hello 大家好」
    m, clk = make(max_items=2, merge=True)
    m.upsert(item(1, "Hello", "哈囉", final=True))
    clk.t += 0.3
    zh = SubtitleItem(2, "", "zh", "大家好", "大家好", False, speaker_id="spk_1", speaker_name="spk_1", speaker_color="#fff")
    m.upsert(zh)
    check("不同語言／同語言卡不合併", rows(m) == [2, 1], rows(m))

    m, clk = make(max_items=2, merge=True)
    m.upsert(item(1, "OK.", "好。", final=True))
    clk.t += 0.3
    m.upsert(item(two_way.ME_UTT_OFFSET + 1, "嗯", pending="Hmm"))
    check("對方與我（雙向對話）不合併", len(rows(m)) == 2, rows(m))

    m, clk = make(max_items=2, merge=True)
    m.upsert(item(1, "OK.", "好。", final=True))
    clk.t += 0.3
    m.upsert(item(2, "echo", pending="回音"))
    m.remove_utterance(2)
    it = m._items[0]
    check("回音移除只拿掉合併卡的那一段", rows(m) == [1] and it.original == "OK." and it.is_final, (rows(m), it.original))
    clk.t += 0.2
    m.upsert(item(3, "Again", pending="再一次"))
    m.update_speaker_name("spk_1", "Alice")
    check("改講者名稱也套用到合併卡", m._items[0].speaker_name == "Alice" and rows(m) == [1], (rows(m), m._items[0].speaker_name))


def section_disabled():
    print("E. 關閉時維持舊行為")
    m, clk = make(dwell=False, merge=False)
    if m is None:
        return
    m.upsert(item(1, "OK.", "好。", final=True))
    clk.t += 0.2
    m.upsert(item(2, "Next"))
    check("關閉停留：新句子立刻取代", rows(m) == [2], rows(m))
    m.upsert(item(3, "x", "y", final=True))
    check("關閉合併：短句各自一張卡", rows(m) == [3], rows(m))


def section_guide():
    print("F. 原文顏色導讀")
    try:
        from app.display_pacing import fresh_start
    except ImportError:
        check("fresh_start 存在", False)
        return
    cur = "Good morning everyone, the new build is ready"
    k = fresh_start("Good morning everyone, the new build", cur)
    check("只多兩個詞時最後 3 個詞全亮", cur[k:] == "build is ready", cur[k:])
    k = fresh_start("Good morning everyone, the new build", "Good morning everyone, the new build is ready for testing today")
    check("新增超過 3 個詞時新增部分全亮", "Good morning everyone, the new build is ready for testing today"[k:] == "is ready for testing today", k)
    k = fresh_start("Good morning every one", "Good morning everyone, thanks")
    check("改寫的詞從詞首開始算新", "Good morning everyone, thanks"[k:] == "morning everyone, thanks", k)
    zh = "大家早安，新版本已經可以測試了"
    k = fresh_start("大家早安，新版本已經", zh)
    check("中文：新增的字全亮", zh[k:] == "可以測試了", zh[k:])
    k = fresh_start("大家早安，新版本已經可以測試", zh)
    check("中文：只多一個字時最後 4 個字全亮", zh[k:] == "以測試了", zh[k:])
    check("第一次出現整句全亮", fresh_start("", "hello there") == 0)

    m, clk = make(max_items=2, dwell=False)
    if m is None:
        return
    m.upsert(item(1, "Good morning everyone, the new"))
    m.upsert(item(1, "Good morning everyone, the new build is ready"))
    k = m.data(m.index(0, 0), m.FreshFromRole) if hasattr(m, "FreshFromRole") else -1
    check("字幕卡提供 freshFrom（QML 分色用）", k == len("Good morning everyone, the new "), k)
    m.upsert(item(1, "Good morning everyone, the new build is ready.", "大家早安，新版本好了。", final=True))
    check("定稿後不分色（freshFrom = 0）", m.data(m.index(0, 0), m.FreshFromRole) == 0)


def main():
    QCoreApplication.instance() or QCoreApplication([])
    section_dwell()
    section_one_behind()
    section_speeds()
    section_merge()
    section_disabled()
    section_guide()
    print("ALL_DISPLAY_PACING_PASSED" if OK else "DISPLAY_PACING_FAILED")
    return 0 if OK else 1


if __name__ == "__main__":
    sys.exit(main())
