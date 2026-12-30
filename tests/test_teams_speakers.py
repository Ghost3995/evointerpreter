"""v3.9.0 B：Teams 語者名稱（字幕比對、會議標題誤判、聲紋綁定）。

執行：.\\.venv\\Scripts\\python.exe tests\\test_teams_speakers.py
B1 中文字幕比對：Teams 即時字幕（可能是簡體、斷句與我們不同）配到我們的繁體辨識文字 → 取得講者名字；
   不相關的句子不可誤配。過去以空白切詞，中文整句只算一個「詞」，幾乎配不上。
B2 會議標題：「(急)X100 外殼鬆脫issue | Microsoft Teams」不可當人名；一對一通話「王小明 | Microsoft Teams」仍採用。
B3 聲紋綁定：只靠標題推測的名字，之後字幕給出真名時改用真名；沒有字幕的句子沿用綁定的名字；
   已由字幕綁定的名字不會被標題推測或後來的單次字幕蓋掉（避免跳動）。
整合檢查只用舊版也有的介面（parse_uia_observations／ChatAppSpeakerMonitor／SpeakerRegistry），
拿舊版程式跑時應失敗。
"""
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import numpy as np  # noqa: E402

from app import uia_speakers as U  # noqa: E402
from app.speaker_id import SpeakerRegistry  # noqa: E402

TEXT_CT, LIST_ITEM_CT = 50020, 50007
MEETING_TITLE = "(急)X100 外殼鬆脫issue | Microsoft Teams"


def check(name, cond, detail=""):
    print(f"  {'PASS' if cond else 'FAIL'}  {name}{('  -> ' + str(detail)) if detail and not cond else ''}")
    return bool(cond)


def roster_node(name):
    return U.UiaNodeInfo(depth=6, control_type=LIST_ITEM_CT, name=name, automation_id="", item_status="", in_roster_zone=True)


def caption_nodes(pairs, colon=False):
    out = []
    for spk, txt in pairs:
        if colon:
            out.append(U.UiaNodeInfo(depth=8, control_type=TEXT_CT, name=f"{spk}: {txt}", automation_id="", item_status="", in_caption_zone=True))
        else:
            out.append(U.UiaNodeInfo(depth=8, control_type=TEXT_CT, name=spk, automation_id="", item_status="", in_caption_zone=True))
            out.append(U.UiaNodeInfo(depth=8, control_type=TEXT_CT, name=txt, automation_id="", item_status="", in_caption_zone=True))
    return out


def monitor_with(snaps):
    mon = U.ChatAppSpeakerMonitor(enabled=True, ocr_enabled=False)
    for s in snaps:
        mon._record_snapshot(s)
    return mon


# v3.9.0 S：實測一對一通話的視窗標題與 UIA 節點格式；人名、公司和字幕內容都是虛構的（測試內自帶，不讀 _artifacts）
REAL_TITLE = "Mia Lin | CONTOSO LTD. | Alex.Chen@contoso.com | Microsoft Teams"
REAL_CHAT_TITLE = "聊天 | Mia Lin | CONTOSO LTD. | Alex.Chen@contoso.com | Microsoft Teams"
REAL_CAPTIONS = [
    ("Alex Chen", "好，先看第一頁。"),
    ("Mia Lin", "這個顏色很清楚。"),
    ("Alex Chen", "先把投影片放出來，你照順序介紹就好了，不用太趕，講完再休息，謝謝你。"),
    ("Mia Lin", "知道了喔，那我現在開始是不是？"),
    ("Alex Chen", "可以了嗎？請從這裡往下講，如果有問題大家都可以直接問出來。"),
    ("Mia Lin", "嗯，好喔。"),
]


def real_nodes(with_captions=True):
    out = [
        U.UiaNodeInfo(11, 50000, "人員", "roster-button", "", in_roster_zone=True),
        U.UiaNodeInfo(11, 50000, "輔助字幕", "closed-captions-button", "", in_caption_zone=True),
        U.UiaNodeInfo(12, 50006, "我自己的影片, Alex Chen, 已取消靜音, 具有內容功能表", "", ""),
        U.UiaNodeInfo(12, 50020, "即時輔助字幕", "", "", in_caption_zone=True),
    ]
    return out + (caption_nodes(REAL_CAPTIONS) if with_captions else [])


def check_self_identity(now) -> bool:
    ok = True
    print("[S1 own identity from Teams (window title account + own video tile)]")
    snap = U.parse_uia_observations(REAL_TITLE, "Teams", real_nodes())
    me = getattr(snap, "self_name", None)
    ok &= check("real 1:1 call: self name = 'Alex Chen'", me == "Alex Chen", me)
    ok &= check("real 1:1 call: single peer is Mia Lin", snap.single_peer == "Mia Lin", snap.single_peer)
    snap = U.parse_uia_observations(REAL_CHAT_TITLE, "Teams", [])
    ok &= check("title account only ('Alex.Chen@contoso.com') -> 'Alex Chen'", getattr(snap, "self_name", None) == "Alex Chen",
                getattr(snap, "self_name", None))
    ok &= check("chat window title: peer still Mia Lin", snap.single_peer == "Mia Lin", snap.single_peer)
    snap = U.parse_uia_observations("Smith, John | Microsoft Teams | alex_chen@contoso.com", "Teams",
                                    [U.UiaNodeInfo(6, 50007, n, "", "", in_roster_zone=True) for n in ("Chen, Alex", "Smith, John")])
    ok &= check("account matched to roster spelling 'Chen, Alex'", getattr(snap, "self_name", None) == "Chen, Alex",
                getattr(snap, "self_name", None))
    ok &= check("... and the peer is still 'Smith, John'", snap.single_peer == "Smith, John", snap.single_peer)
    snap = U.parse_uia_observations("Microsoft Teams", "Teams",
                                    [U.UiaNodeInfo(6, 50007, n, "", "", in_roster_zone=True) for n in ("Alex Chen (你)", "Mia Lin")])
    ok &= check("roster '(你)' marker -> self name", getattr(snap, "self_name", None) == "Alex Chen", getattr(snap, "self_name", None))
    ok &= check("roster '(你)' marker: single peer = the other person", snap.single_peer == "Mia Lin", snap.single_peer)
    snap = U.parse_uia_observations("Microsoft Teams", "Teams",
                                    [U.UiaNodeInfo(12, 50006, "My video, Alex Chen, Unmuted, has context menu", "", ""),
                                     U.UiaNodeInfo(6, 50007, "Mia Lin", "", "", in_roster_zone=True)])
    ok &= check("English own video tile -> self name", getattr(snap, "self_name", None) == "Alex Chen", getattr(snap, "self_name", None))
    snap = U.parse_uia_observations("Microsoft Teams", "Teams",
                                    [U.UiaNodeInfo(12, 50006, "我自己的影片, Chen, Alex, 已取消靜音, 具有內容功能表", "", ""),
                                     U.UiaNodeInfo(6, 50007, "Smith, John", "", "", in_roster_zone=True)])
    ok &= check("AD-format own video tile 'Chen, Alex' -> full self name", getattr(snap, "self_name", None) == "Chen, Alex",
                getattr(snap, "self_name", None))
    ok &= check("... no 'Lee' fragment in roster, peer = 'Smith, John'",
                "Lee" not in snap.roster and snap.single_peer == "Smith, John", (snap.roster, snap.single_peer))
    ext = "聊天 | mia.lin@example.com | CONTOSO LTD. | Alex.Chen@contoso.com | Microsoft Teams"
    ok &= check("external peer's email in chat title: account (last email) is self",
                getattr(U, "self_name_from_title", lambda _t: "")(ext) == "Alex Chen", ext)

    print("[S3 roster junk: '人員' / '我自己的影片' are not people]")
    snap = U.parse_uia_observations(REAL_TITLE, "Teams", real_nodes(with_captions=False))
    junk = [r for r in snap.roster if r in ("人員", "我自己的影片")]
    ok &= check("roster has no UI junk", not junk, snap.roster)
    ok &= check("roster before captions load: single peer still Mia Lin", snap.single_peer == "Mia Lin", (snap.single_peer, snap.roster))
    for n in ("人員", "我自己的影片", "People", "My video"):
        ok &= check(f"looks_like_person_name({n!r}) == False", not U.looks_like_person_name(n))
        ok &= check(f"clean_person_name({n!r}) == ''", U.clean_person_name(n) == "", U.clean_person_name(n))

    print("[S2 self never attributed to loopback audio]")
    snap = U.parse_uia_observations("會議 | Alex.Chen@contoso.com | Microsoft Teams", "Teams", caption_nodes([REAL_CAPTIONS[0], REAL_CAPTIONS[2]]))
    ok &= check("only self in roster/captions -> no single peer (self is not the 1:1 peer)", snap.single_peer == "", (snap.single_peer, snap.roster))
    real = U.parse_uia_observations(REAL_TITLE, "Teams", real_nodes())
    real.timestamp = now
    mon = monitor_with([real])
    own = getattr(mon, "get_self_name", lambda: "")()
    ok &= check("monitor exposes self name", own == "Alex Chen", own)
    for _spk, txt in REAL_CAPTIONS:
        if _spk != "Alex Chen":
            continue
        name, src, _, _ = mon.match_speaker_for_window(now - 2, now + 0.2, asr_text=txt)
        ok &= check(f"self caption text (identical) not matched to loopback ASR: {txt[:8]}…", name != "Alex Chen", (name, src))
    name, src, _, _ = mon.match_speaker_for_window(now - 2, now + 0.2, asr_text="知道了喔，那我現在開始是不是？")
    ok &= check("peer caption still matched -> Mia Lin", (name, src) == ("Mia Lin", "live_captions"), (name, src))
    name, src, _, _ = mon.match_speaker_for_window(now - 2, now + 0.2, asr_text="Thank you very much.")
    ok &= check("unmatched loopback ASR -> 1:1 peer Mia Lin (never self)", (name, src) == ("Mia Lin", "chat_peer"), (name, src))
    act = U.parse_uia_observations(REAL_TITLE, "Teams", real_nodes(with_captions=False)
                                   + [U.UiaNodeInfo(8, 50020, "Alex Chen 正在說話", "", "")])
    act.timestamp = now
    name, src, _, _ = monitor_with([act]).match_speaker_for_window(now - 2, now + 0.2, asr_text="")
    ok &= check("self 'is speaking' indicator not used for loopback audio", name != "Alex Chen", (name, src))

    print("[S4 two-way mode: mic channel labelled with own Teams name]")
    from types import SimpleNamespace
    from app import two_way
    from app.config import AppConfig
    from app.pipeline import TranslationPipeline

    def label(cfg, monitor, ch):
        return TranslationPipeline._channel_speaker(SimpleNamespace(_cfg=cfg, _uia_monitor=monitor), ch)

    cfg = AppConfig()
    cfg.audio_mode = "two_way"
    _sid, nm, col = label(cfg, mon, two_way.CH_ME)
    ok &= check("two-way mic label = own Teams name 'Alex Chen'", nm == "Alex Chen" and col == two_way.ME_COLOR, (nm, col))
    _sid, nm, _ = label(cfg, mon, two_way.CH_PEER)
    ok &= check("two-way peer label unchanged", nm == (cfg.two_way_peer_name or "對方"), nm)
    peer_only = U.parse_uia_observations("Mia Lin | Microsoft Teams", "Teams", [U.UiaNodeInfo(6, 50007, "Mia Lin", "", "", in_roster_zone=True)])
    peer_only.timestamp = now
    _sid, nm, _ = label(cfg, monitor_with([peer_only]), two_way.CH_ME)
    ok &= check("self unknown -> generic label, never the peer name", nm == "我", nm)
    bad = U.parse_uia_observations("Mia Lin | Microsoft Teams | mia.lin@contoso.com", "Teams", [])
    bad.timestamp = now
    bad.single_peer = "Mia Lin"
    _sid, nm, _ = label(cfg, monitor_with([bad]), two_way.CH_ME)
    ok &= check("self name equal to the 1:1 peer is not used for the mic", nm != "Mia Lin", nm)
    cfg2 = AppConfig()
    cfg2.audio_mode = "two_way"
    cfg2.two_way_me_name = "小李"
    _sid, nm, _ = label(cfg2, mon, two_way.CH_ME)
    ok &= check("user-customised mic name kept", nm == "小李", nm)
    return ok


def main() -> int:
    ok = True
    now = time.time()

    print("[B2 window title vs meeting subject]")
    snap = U.parse_uia_observations(MEETING_TITLE, "Teams", [roster_node(n) for n in ("王小明", "李大華", "Aaron Chen", "陳美玲 (外部)")])
    ok &= check("group meeting: subject is not a peer", snap.single_peer == "", snap.single_peer)
    ok &= check("group meeting: subject not added to roster", not any("X100" in r for r in snap.roster), snap.roster)
    snap = U.parse_uia_observations(MEETING_TITLE, "Teams", [])
    ok &= check("meeting window before roster loads: subject still rejected", snap.single_peer == "", snap.single_peer)
    snap = U.parse_uia_observations("產品週會 | Microsoft Teams", "Teams", [])
    ok &= check("Chinese meeting subject rejected", snap.single_peer == "", snap.single_peer)
    snap = U.parse_uia_observations("王小明 | Microsoft Teams", "Teams", [])
    ok &= check("1:1 call: person title accepted", snap.single_peer == "王小明", snap.single_peer)
    snap = U.parse_uia_observations("Aaron Chen (陳小明) | Microsoft Teams", "Teams", [roster_node("Aaron Chen (陳小明)")])
    ok &= check("1:1 call with bilingual display name accepted", snap.single_peer.startswith("Aaron Chen"), snap.single_peer)
    snap = U.parse_uia_observations("Aaron Chen | Microsoft Teams", "Teams", [roster_node(n) for n in ("王小明", "李大華", "Mary Lin")])
    ok &= check("person-like title but 3 other attendees -> group meeting, not used", snap.single_peer == "", snap.single_peer)
    snap = U.parse_uia_observations("與 王小明 的通話", "Teams", [roster_node(n) for n in ("李大華", "Mary Lin")])
    ok &= check("explicit 'call with' title always accepted", snap.single_peer == "王小明", snap.single_peer)
    looks = getattr(U, "looks_like_person_name", None)
    if looks:
        for n, want in (("(急)X100 外殼鬆脫issue", False), ("Weekly Sync", False), ("Q4 review", False), ("Design 討論", False),
                        ("王小明", True), ("Aaron Chen", True), ("陳小明（外部）", True), ("Stanley Planter", True), ("Mary-Jane O'Neil", True)):
            ok &= check(f"looks_like_person_name({n!r}) == {want}", looks(n) == want)
        # v3.9.0：AD 格式「姓, 名」是人名；含逗號的句子仍不是
        for n, want in (("Smith, John", True), ("O'Neil, Mary-Jane", True), ("Chen, Aaron (陳小明)", True), ("Smith, John A.", True),
                        ("Thanks, see you tomorrow", False), ("Hello, how are you", False), ("王, 小明", False),
                        ("Sales, Marketing Sync", False), ("Smith, John, Mary", False)):
            ok &= check(f"looks_like_person_name({n!r}) == {want}", looks(n) == want)
    snap = U.parse_uia_observations("Smith, John | Microsoft Teams", "Teams", [])
    ok &= check("1:1 call with AD-format display name 'Smith, John' accepted", snap.single_peer == "Smith, John", snap.single_peer)
    # 名單項目帶狀態（「Smith, John, Muted」「Smith, John (Guest)」）時不能被截成「Smith」，否則標題人名對不上名單
    for raw, want in (("Smith, John, Muted", "Smith, John"), ("Smith, John (Guest)", "Smith, John"), ("Aaron Chen, Muted", "Aaron Chen"),
                      ("王小明, 已靜音", "王小明"), ("Chen, Muted", "Chen"), ("Aaron, Organizer, Muted", "Aaron"),
                      # v3.11：實測徽章出現「NORA正在說話CS」（狀態字黏著名字與頭像縮寫，沒有空白）
                      ("NORA正在說話CS", "NORA"), ("王小明正在發言", "王小明"), ("NORA 正在說話 CS", "NORA")):
        got = U.clean_person_name(raw)
        ok &= check(f"clean_person_name({raw!r}) == {want!r}", got == want, got)
    snap = U.parse_uia_observations("Smith, John | Microsoft Teams", "Teams",
                                    [U.UiaNodeInfo(6, 50007, n, "", "", in_roster_zone=True) for n in ("Smith, John, Muted", "Me")])
    ok &= check("1:1 call 'Smith, John' confirmed against roster item 'Smith, John, Muted'", snap.single_peer == "Smith, John", (snap.single_peer, snap.roster))

    print("[B1 caption matching]")
    pairs = [("王小明", "我们今天要讨论这个项目的进度跟下周的上线时间"), ("Aaron Chen", "Let's review the timeline before Friday")]
    cap_snap = U.parse_uia_observations(MEETING_TITLE, "Teams", [roster_node(n) for n in ("王小明", "李大華", "Aaron Chen")] + caption_nodes(pairs))
    cap_snap.timestamp = now
    ok &= check("captions parsed (speaker + text pairs)", len(cap_snap.caption_pairs) == 2, cap_snap.caption_pairs)
    mon = monitor_with([cap_snap])
    cases = [
        ("我們今天要討論這個專案的進度", "王小明", "traditional ASR vs simplified caption"),
        ("跟下週的上線時間", "王小明", "short tail segment (progressive commit)"),
        ("我們今天要討論這個專案的進度跟下週的上線時間，大家有問題嗎", "王小明", "ASR longer than caption"),
        ("let us review the timeline before friday", "Aaron Chen", "English still matched"),
    ]
    for asr, want, label in cases:
        name, src, _, _ = mon.match_speaker_for_window(now - 2, now + 0.2, asr_text=asr)
        ok &= check(f"{label}: -> {want}", name == want and src == "live_captions", (name, src))
    for asr in ("明天下午三點記得帶筆電過來開會", "這個價格我們需要再跟老闆確認一下", "我要上線了"):
        name, src, _, _ = mon.match_speaker_for_window(now - 2, now + 0.2, asr_text=asr)
        ok &= check(f"unrelated sentence not matched to a caption: {asr[:8]}…", src != "live_captions", (name, src))
    colon_snap = U.parse_uia_observations(MEETING_TITLE, "Teams", caption_nodes([("李大華", "这个价格我们需要再跟老板确认一下")], colon=True))
    colon_snap.timestamp = now
    name, src, _, _ = monitor_with([colon_snap]).match_speaker_for_window(now - 2, now + 0.2, asr_text="這個價格我們需要再跟老闆確認一下")
    ok &= check("'Name: text' caption format matched", (name, src) == ("李大華", "live_captions"), (name, src))
    sim = getattr(U, "caption_similarity", None)
    if sim:
        ok &= check("similarity: same sentence trad/simp >= 0.8", sim("我們今天要討論這個專案的進度", "我们今天要讨论这个项目的进度") >= 0.8)
        ok &= check("similarity: unrelated < 0.3", sim("我們今天要討論這個專案的進度", "明天下午三點開會記得帶電腦") < 0.3)
        ok &= check("similarity: too short to judge -> 0", sim("好的", "好的好的") == 0)

    print("[B1b caption matching: scattered common characters must not match (v3.9.0 fix)]")
    # 舊版把零散單字（我、這、一、要…）加總，下列不相關的句子都拿到 >= 0.6（實測 0.60～0.89）而配錯講者
    long_caps = {
        "王小明": "好那我们今天主要是要讨论一下这个新产品的规格还有下个月的出货时间大家有什么问题可以先提出来",
        "李大華": "这个部分我觉得我们还是要先跟客户确认一下他们的需求是什么然后再决定要不要改设计",
        "Aaron Chen": "对啊所以我们这边上礼拜已经把测试报告寄过去了但是他们那边好像还没有回复我们",
        "陳美玲": "我们现在的问题是这个价格太高了客户那边一直在说要再降一点不然他们就要找别家了",
    }
    unrelated = [
        ("那我們先看一下這個報告", "王小明"), ("大家先看一下這個問題", "王小明"), ("好那我們先這樣子", "王小明"),
        ("這個我要再確認一下", "李大華"), ("我這邊還沒有收到", "Aaron Chen"), ("他們說要再等一下", "陳美玲"),
    ]
    for asr, spk in unrelated:
        sc = sim(asr, long_caps[spk]) if sim else 1.0
        ok &= check(f"unrelated vs long caption < {U.CAPTION_MATCH_MIN}: {asr}", sc < U.CAPTION_MATCH_MIN, round(sc, 3))
        one = U.parse_uia_observations(MEETING_TITLE, "Teams", caption_nodes([(spk, long_caps[spk])]))
        one.timestamp = now
        name, src, _, _ = monitor_with([one]).match_speaker_for_window(now - 2, now + 0.2, asr_text=asr)
        ok &= check(f"unrelated sentence not attributed to {spk}: {asr}", src != "live_captions", (name, src))
    true_cases = [
        ("我們今天要討論這個新產品的規格", "王小明", "segment of a long caption (trad vs simp)"),
        ("這個部分我覺得我們還是要先跟客護確認一下", "李大華", "ASR typo (護/户)"),
        ("上禮拜已經把測試報告記過去了", "Aaron Chen", "ASR homophone error (記/寄)"),
        ("現在的問題是這個價格太高了", "陳美玲", "short segment"),
        ("我們下各禮拜要把樣品記給客戶", None, "two ASR errors"),
    ]
    all_snap = U.parse_uia_observations(MEETING_TITLE, "Teams", caption_nodes(list(long_caps.items()) + [("林志明", "我们下个礼拜要把样品寄给客户")]))
    all_snap.timestamp = now
    mon_all = monitor_with([all_snap])
    for asr, want, label in true_cases:
        want = want or "林志明"
        name, src, _, _ = mon_all.match_speaker_for_window(now - 2, now + 0.2, asr_text=asr)
        ok &= check(f"true match still found ({label}): -> {want}", (name, src) == (want, "live_captions"), (name, src))
    # 兩位講者字幕幾乎一樣 → 差距不足，不猜（舊版取最後一個）
    twin = U.parse_uia_observations(MEETING_TITLE, "Teams", caption_nodes([("王小明", "这个价格我们需要再跟老板确认一下"),
                                                                          ("李大華", "这个价格我们需要再跟老板确认一下吧")]))
    twin.timestamp = now
    name, src, _, _ = monitor_with([twin]).match_speaker_for_window(now - 2, now + 0.2, asr_text="這個價格我們需要再跟老闆確認一下")
    ok &= check("two speakers with near-identical captions -> ambiguous, not matched", src != "live_captions", (name, src))
    rep = U.parse_uia_observations(MEETING_TITLE, "Teams", caption_nodes([("王小明", "这个价格我们需要再跟老板确认一下"),
                                                                         ("王小明", "这个价格我们需要再跟老板确认一下")]))
    rep.timestamp = now
    name, src, _, _ = monitor_with([rep, rep]).match_speaker_for_window(now - 2, now + 0.2, asr_text="這個價格我們需要再跟老闆確認一下")
    ok &= check("same speaker's caption seen in several snapshots still matches (margin is vs other speakers)", (name, src) == ("王小明", "live_captions"), (name, src))

    print("[B3 voiceprint binding]")
    rng = np.random.default_rng(7)
    v1 = rng.normal(size=192).astype(np.float32)
    v1 /= np.linalg.norm(v1)
    audio = np.zeros(16000 * 2, dtype=np.float32)
    reg = SpeakerRegistry(encoder=object())

    def ident(name="", src=""):
        return reg.identify_utterance(audio, "system_loopback", uia_name=name, uia_source=src, emb_hint=v1.copy())

    sid, disp, _, _ = ident("王大明", "chat_peer")
    ok &= check("title guess bound first", disp == "王大明", disp)
    for _ in range(4):
        ident()
    sid2, disp, _, bound = ident("王小明", "live_captions")
    ok &= check("caption name replaces a title-guessed name (after 5 utterances)", sid2 == sid and disp == "王小明" and bound, (sid2, disp, bound))
    _, disp, _, _ = ident()
    ok &= check("next utterance without captions keeps the caption name", disp == "王小明", disp)
    _, disp, _, _ = ident("某會議主旨", "chat_peer")
    ok &= check("later title guess does not override a caption-bound name", disp == "王小明", disp)
    _, disp, _, _ = ident("李大華", "live_captions")
    ok &= check("single later caption mismatch does not flip an established name", disp == "王小明", disp)

    ok &= check_self_identity(now)

    print("ALL_TEAMS_SPEAKER_CHECKS_PASSED" if ok else "SOME_TEAMS_SPEAKER_CHECKS_FAILED")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
