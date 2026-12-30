"""v3.9.0 UIA 字幕區／名單容器快取（真實 UIA 樹：用 Qt 視窗模擬 Teams 會議視窗）。

執行：.\\.venv\\Scripts\\python.exe tests\\test_uia_zone_cache.py
背景：新版 Teams 為 WebView2，UIA 很慢；原本每次 0.075 秒／850 節點的淺層掃描在 Teams 主視窗只拿到
個位數節點，字幕區與名單幾乎從未被讀到（2026-12-04 實測：淺層 1 個、完整 378 個）。
本測試以 1,200 個淺層填充節點把字幕區推到 850 節點之外，重現「淺層掃描讀不到字幕」，並驗證：
- 容器快取：第一次完整掃描找到「Live captions」「Participants」容器，之後只掃容器子樹
- 字幕文字更新後下一次掃描讀到新內容；名單照常解析
- 視窗標題改變 → 重新尋找；容器被刪除 → 偵測失效並重新尋找；close() 釋放快取
- v3.9.0 修正：會議視窗關閉 → 下次掃描修剪並釋放其容器；close() 真的釋放每個快取元素（以 Release 記錄驗證）
- 快取邏輯（假元素、不需 UIA）：超量容器全部釋放、只有名單的快取會在 ZONE_RETRY_S 內補找字幕區、
  定期更新期間沿用舊快取（字幕不中斷）、已關閉視窗被修剪
UIA 從同一行程呼叫自己的視窗時，UI 執行緒必須持續處理訊息，所以掃描在獨立執行緒執行。
"""
import os
import queue
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
os.environ.setdefault("QT_ACCESSIBILITY", "1")

from PySide6.QtCore import QEvent  # noqa: E402
from PySide6.QtWidgets import QApplication, QFrame, QGroupBox, QLabel, QListWidget, QVBoxLayout, QWidget  # noqa: E402

from app import uia_speakers as U  # noqa: E402


def check(name, cond, detail=""):
    print(f"  {'PASS' if cond else 'FAIL'}  {name}{('  -> ' + str(detail)) if detail and not cond else ''}")
    return bool(cond)


class Worker:
    """持有 _UiaScanner 的單一工作執行緒（COM MTA），主執行緒等待時持續處理 Qt 訊息。"""

    def __init__(self, app):
        self.app = app
        self.jobs: queue.Queue = queue.Queue()
        self.scanner = None
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self):
        self.scanner = U._UiaScanner()
        self.scanner.open()
        while True:
            fn, box, done = self.jobs.get()
            if fn is None:
                self.scanner.close()
                done.set()
                return
            try:
                box["r"] = fn(self.scanner)
            except Exception as exc:  # 測試要看到錯誤
                box["e"] = exc
            done.set()

    def call(self, fn, timeout=20.0):
        box, done = {}, threading.Event()
        self.jobs.put((fn, box, done))
        end = time.time() + timeout
        while not done.is_set() and time.time() < end:
            self.app.processEvents()  # 不睡眠：每個 UIA 呼叫都要等 UI 執行緒回應
            time.sleep(0)
        if "e" in box:
            raise box["e"]
        return box.get("r")

    def stop(self):
        done = threading.Event()
        self.jobs.put((None, None, done))
        while not done.is_set():
            self.app.processEvents()
            time.sleep(0.005)


def build_window():
    w = QWidget()
    w.setWindowTitle("Weekly Sync | Microsoft Teams")
    lay = QVBoxLayout(w)
    filler = QFrame()
    fl = QVBoxLayout(filler)
    for i in range(20):  # 20 × 60 = 1,200 個淺層節點（每層兄弟上限 75）
        fr = QFrame()
        frl = QVBoxLayout(fr)
        for j in range(60):
            frl.addWidget(QLabel(f"item {i}-{j}"))
        fl.addWidget(fr)
    lay.addWidget(filler)
    deep = QFrame()
    cur_l = QVBoxLayout(deep)
    for _ in range(3):  # 把字幕區與名單往深處放
        inner = QFrame()
        cur_l.addWidget(inner)
        cur_l = QVBoxLayout(inner)
    cap = QGroupBox("Live captions")
    cl = QVBoxLayout(cap)
    spk = QLabel("王小明")
    txt = QLabel("我们今天要讨论这个项目的进度")
    cl.addWidget(spk)
    cl.addWidget(txt)
    cur_l.addWidget(cap)
    ros = QGroupBox("Participants")
    rl = QVBoxLayout(ros)
    lst = QListWidget()
    lst.addItems(["王小明", "李大華", "Aaron Chen"])
    lst.setMinimumHeight(140)  # 清單只把看得到的列提供給 UIA（Teams 名單同樣是虛擬化的）
    rl.addWidget(lst)
    cur_l.addWidget(ros)
    lay.addWidget(deep)
    w.resize(900, 700)
    return w, cap, txt


class FakeElem:
    """假的 UIA 元素：記錄參照數（AddRef +1、Release -1），用來抓 COM 參照洩漏。"""

    def __init__(self, reg, kind):
        self.refs, self.kind, self.alive = 1, kind, True
        reg.append(self)


class FakePtr:
    def __init__(self, obj):
        self.obj, self.value = obj, id(obj)


class FakeScanner(U._UiaScanner):
    """不碰 COM 的 _UiaScanner：_walk／_root_of 改成依 plan 回傳假元素，scan_window 的快取邏輯照常執行。
    plan 每一步 = (找到的容器種類, 探索是否還沒走完)。"""

    def __init__(self, reg):
        super().__init__()
        import ctypes
        self._p_uia, self._p_walker, self._elem_from_handle = ctypes.c_void_p(1), ctypes.c_void_p(1), object()
        self.reg, self.plan, self.disc_steps = reg, [], 0

    def _root_of(self, hwnd):
        return FakePtr(FakeElem(self.reg, "root"))

    def _walk(self, queue, max_nodes, max_depth, time_budget_s, source_kind, collect_zones, keep_queue=False):
        nodes, zones, valid = [], [], True
        if not collect_zones:  # 只掃快取容器
            while queue:
                p = queue.popleft()[0]
                valid &= p.obj.alive
                if p.obj.kind == "cap":
                    nodes += [U.UiaNodeInfo(8, 50020, "王小明", "", "", in_caption_zone=True),
                              U.UiaNodeInfo(8, 50020, "我们今天要讨论这个项目的进度", "", "", in_caption_zone=True)]
                elif p.obj.kind == "ros":
                    nodes += [U.UiaNodeInfo(6, 50007, n, "", "", in_roster_zone=True) for n in ("王小明", "李大華")]
                U._release(p)
            return nodes, zones, valid
        self.disc_steps += 1
        kinds, more = self.plan.pop(0)
        while queue:
            U._release(queue.popleft()[0])
        nodes.append(U.UiaNodeInfo(0, 50033, "filler", "", ""))
        for k in kinds:
            zones.append((FakePtr(FakeElem(self.reg, k)), k == "cap", k == "ros"))
        if more:
            queue.append((FakePtr(FakeElem(self.reg, "node")), 1, False, False))
        return nodes, zones, valid


def logic_checks(app) -> bool:
    """快取邏輯（假元素，不需要 UIA）：#5 超量容器釋放、#6 部分快取補找／更新期間不中斷、#7 關閉視窗修剪。"""
    import ctypes
    ok = True
    reg = []
    orig_release, orig_addref = U._release, U._addref

    def fake_release(p):
        if isinstance(p, FakePtr) and p.value:
            p.obj.refs -= 1
            p.value = None
        elif not isinstance(p, FakePtr):
            orig_release(p)

    def fake_addref(p):
        p.obj.refs += 1
        return FakePtr(p.obj)

    def native_hwnd():
        wd = QWidget()
        wd.setWindowTitle("tmp")
        return wd, int(wd.winId())

    def leaks(sc):
        held = {}
        for z in sc._zones.values():
            for p, _c, _r in z["elems"]:
                held[id(p.obj)] = held.get(id(p.obj), 0) + 1
        for d in sc._discover.values():
            for p, _c, _r in d["zones"]:
                held[id(p.obj)] = held.get(id(p.obj), 0) + 1
            for t in d["queue"]:
                held[id(t[0].obj)] = held.get(id(t[0].obj), 0) + 1
        return [(e.kind, e.refs, held.get(id(e), 0)) for e in reg if e.refs != held.get(id(e), 0)]

    U._release, U._addref = fake_release, fake_addref
    keep = []
    try:
        title = "Weekly Sync | Microsoft Teams"
        sc = FakeScanner(reg)
        wa, ha = native_hwnd()
        wb, hb = native_hwnd()
        keep += [wa, wb]

        def scan(h):
            return sc.scan_window(h, title, "Teams", use_zone_cache=True)

        print("[logic: zone overflow release (#5)]")
        sc.plan = [(["cap", "cap"], True), (["cap", "cap", "ros", "ros"], False)]
        scan(ha)
        scan(ha)
        ok &= check("overflow containers beyond MAX_CACHED_ZONES are released (no COM leak)", not leaks(sc), leaks(sc))
        ok &= check("at most MAX_CACHED_ZONES containers cached", len(sc._zones[ha]["elems"]) == U.MAX_CACHED_ZONES, sc._zones.get(ha))

        print("[logic: partial cache + refresh (#6)]")
        import logging

        seen_logs = []
        h = logging.Handler()
        h.emit = lambda rec: seen_logs.append(rec.getMessage())
        U._log.addHandler(h)
        old_level = U._log.level
        U._log.setLevel(logging.INFO)
        sc.plan = [(["ros"], False)]
        scan(hb)
        for _ in range(3):  # Teams 字幕一直沒開：每 ZONE_RETRY_S 補找一次，找到的還是只有名單
            sc._zones[hb]["t"] -= U.ZONE_RETRY_S + 1
            sc.plan = [(["ros"], False)]
            scan(hb)
        U._log.removeHandler(h)
        U._log.setLevel(old_level)
        found = [m for m in seen_logs if "zones found" in m]
        ok &= check("v3.16: repeated roster-only rediscovery logs 'zones found' once (not every 15 s)", len(found) == 1, seen_logs or "(沒有任何 log)")
        sc.plan = [(["cap", "ros"], False)]
        steps = sc.disc_steps
        scan(hb)
        ok &= check("fresh roster-only cache: no rediscovery inside ZONE_RETRY_S", sc.disc_steps == steps, sc.disc_steps - steps)
        sc._zones[hb]["t"] -= U.ZONE_RETRY_S + 1
        snap = scan(hb)
        ok &= check("roster-only cache: cached roster still read while looking for captions", {"王小明", "李大華"} <= set(snap.roster), snap.roster)
        ok &= check("roster-only cache: captions turned on later -> found within ZONE_RETRY_S (not 60 s)",
                    sc.disc_steps == steps + 1 and any(c for _p, c, _r in sc._zones[hb]["elems"]), sc._zones[hb]["elems"])
        snap = scan(hb)
        ok &= check("captions read from the re-discovered zone", bool(snap.caption_pairs), snap.caption_pairs)
        old_elems = [p.obj for p, _c, _r in sc._zones[hb]["elems"]]
        sc._zones[hb]["t"] -= U.ZONE_REFRESH_S + 1
        sc.plan = [(["cap"], True), (["ros"], False)]
        snap = scan(hb)
        ok &= check("periodic refresh: captions keep flowing from the old cache during rediscovery", bool(snap.caption_pairs), snap.caption_pairs)
        ok &= check("periodic refresh: old cache kept until the new discovery completes",
                    hb in sc._discover and [p.obj for p, _c, _r in sc._zones.get(hb, {}).get("elems", [])] == old_elems)
        snap = scan(hb)
        new_elems = [p.obj for p, _c, _r in sc._zones.get(hb, {}).get("elems", [])]
        ok &= check("periodic refresh: new zones replace the old ones when discovery completes",
                    hb not in sc._discover and len(new_elems) == 2 and not set(map(id, new_elems)) & set(map(id, old_elems)), new_elems)
        ok &= check("periodic refresh: snapshot still has captions", bool(snap.caption_pairs), snap.caption_pairs)
        ok &= check("no leaked references after replace", not leaks(sc), leaks(sc))

        print("[logic: closed windows pruned (#7)]")
        wc, hc = native_hwnd()
        wd, hd = native_hwnd()
        sc.plan = [(["cap", "ros"], False), (["cap"], True)]
        scan(hc)  # 已完成快取
        scan(hd)  # 探索進行中
        ok &= check("setup: closed-window candidates cached", hc in sc._zones and hd in sc._discover)
        for wdg in (wc, wd):
            wdg.deleteLater()
        app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        ok &= check("setup: native windows destroyed", not U.user32.IsWindow(ctypes.wintypes.HWND(hc)) and not U.user32.IsWindow(ctypes.wintypes.HWND(hd)))
        scan(hb)
        ok &= check("closed windows pruned from _zones/_discover on next scan",
                    hc not in sc._zones and hd not in sc._discover and hd not in sc._zones, (list(sc._zones), list(sc._discover)))
        ok &= check("pruned windows' elements released", not leaks(sc), leaks(sc))
        ok &= check("live window cache kept", hb in sc._zones)
        # 會議結束後可能不再掃描會議視窗：每次輪詢（即使沒選到視窗）也要修剪
        we, he = native_hwnd()
        sc.plan = [(["cap"], True)]
        scan(he)  # 探索進行中（佇列持有元素）
        we.deleteLater()
        app.sendPostedEvents(None, QEvent.Type.DeferredDelete)

        class _NoTarget:
            def _select_target_window(self, peaks, snapshot=None, zone_hwnds=None, caption_hwnds=None):
                return None

        U.ChatAppSpeakerMonitor._poll_windows(_NoTarget(), sc)
        ok &= check("poll with no meeting window still prunes the closed window", he not in sc._discover and he not in sc._zones and not leaks(sc),
                    (list(sc._discover), leaks(sc)))
        for h in list(sc._zones):
            sc._drop_zones(h)
        for h in list(sc._discover):
            sc._drop_discovery(h)
        ok &= check("all fake elements released after dropping caches", all(e.refs == 0 for e in reg), [(e.kind, e.refs) for e in reg if e.refs])
    finally:
        U._release, U._addref = orig_release, orig_addref
        for wdg in keep:
            wdg.deleteLater()
        app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    return ok


def build_small_window():
    """第二個會議視窗（小，探索很快），用來觸發修剪。"""
    w = QWidget()
    w.setWindowTitle("Daily | Microsoft Teams")
    lay = QVBoxLayout(w)
    cap = QGroupBox("Live captions")
    cl = QVBoxLayout(cap)
    cl.addWidget(QLabel("李大華"))
    cl.addWidget(QLabel("这个价格我们需要再跟老板确认一下"))
    lay.addWidget(cap)
    ros = QGroupBox("Participants")
    rl = QVBoxLayout(ros)
    lst = QListWidget()
    lst.addItems(["李大華", "Mary Lin"])
    lst.setMinimumHeight(80)
    rl.addWidget(lst)
    lay.addWidget(ros)
    w.resize(400, 300)
    return w


def main() -> int:
    ok = True
    app = QApplication(sys.argv)
    try:
        ok &= logic_checks(app)
    except Exception as exc:  # 舊版程式可能直接拋例外，也算失敗
        ok &= check("logic checks ran without exceptions", False, repr(exc))
    w, cap, txt = build_window()
    w.show()
    for _ in range(30):
        app.processEvents()
        time.sleep(0.01)
    hwnd = int(w.winId())
    worker = Worker(app)
    title = w.windowTitle()

    def scan(use_cache, ttl=None, **kw):
        return worker.call(lambda sc: sc.scan_window(hwnd, ttl or title, "Teams", max_nodes=850, use_zone_cache=use_cache, **kw))

    def zones_now():
        return worker.call(lambda sc: [(c, r) for _p, c, r in sc._zones.get(hwnd, {}).get("elems", [])])

    def poll_until_discovered(ttl=None, max_polls=40):
        """模擬監視器輪詢：探索每次最多 0.4 秒、跨輪詢接續，直到完成。回傳 (輪詢次數, 最後快照)。"""
        snap = None
        for n in range(1, max_polls + 1):
            snap = scan(True, ttl)
            done = worker.call(lambda sc: hwnd in sc._zones and hwnd not in sc._discover)
            if done:
                return n, snap
        return max_polls, snap

    try:
        print("[old shallow scan, 850 nodes]")
        snap = scan(False)
        ok &= check("shallow scan cannot reach the caption zone (reproduces the Teams problem)", not snap.caption_pairs, snap.caption_pairs)

        print("[zone cache]")
        t0 = time.time()
        polls, snap = poll_until_discovered()
        z = zones_now()
        ok &= check("discovery (resumable across polls) caches caption + roster containers", (True, False) in z and (False, True) in z, z)
        ok &= check("each discovery step stays short (<= ~0.5 s per poll)", (time.time() - t0) / polls < 0.6, f"{polls} polls, {time.time() - t0:.2f}s")
        print(f"  info  discovery took {polls} polls, {time.time() - t0:.2f}s")
        t0 = time.time()
        snap = scan(True)
        dt = time.time() - t0
        ok &= check("second call: captions read from cached zone", snap.caption_pairs == [("王小明", "我们今天要讨论这个项目的进度")], snap.caption_pairs)
        ok &= check("roster parsed from cached zone", {"王小明", "李大華", "Aaron Chen"} <= set(snap.roster), snap.roster)
        ok &= check("group meeting title not used as a name", snap.single_peer == "", snap.single_peer)
        print(f"  info  cached scan took {dt:.3f}s")

        txt.setText("这个价格我们需要再跟老板确认一下")
        for _ in range(10):
            app.processEvents()
            time.sleep(0.01)
        snap = scan(True)
        ok &= check("updated caption text read on next poll", ("王小明", "这个价格我们需要再跟老板确认一下") in snap.caption_pairs, snap.caption_pairs)

        new_title = "Another meeting | Microsoft Teams"
        scan(True, ttl=new_title)
        # v3.9.0：快取未滿 60 秒時舊容器仍有效，只檢查「還讀得到字幕」無法證明真的重建過；要確認標題觸發了重新探索
        rebuilt = worker.call(lambda sc: hwnd in sc._discover or sc._zones.get(hwnd, {}).get("title") == new_title)
        ok &= check("title change -> first poll drops the old cache and starts rediscovery", rebuilt)
        polls, _ = poll_until_discovered(ttl=new_title)
        snap = scan(True, ttl=new_title)
        z_title = worker.call(lambda sc: sc._zones.get(hwnd, {}).get("title"))
        ok &= check("title change -> rediscovered (captions still found)", bool(snap.caption_pairs) and (True, False) in zones_now(), snap.caption_pairs)
        ok &= check("title change -> rebuilt cache stores the new title", z_title == new_title, z_title)

        cap.deleteLater()  # 真正刪除（Teams 關閉即時字幕時容器從畫面上移除）
        app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        for _ in range(20):
            app.processEvents()
            time.sleep(0.01)
        scan(True, ttl="Another meeting | Microsoft Teams")  # 偵測到快取失效
        polls, _ = poll_until_discovered(ttl="Another meeting | Microsoft Teams")
        snap = scan(True, ttl="Another meeting | Microsoft Teams")
        z = zones_now()
        ok &= check("deleted caption zone -> cache invalidated, rediscovered without it", (True, False) not in z and not snap.caption_pairs, (z, snap.caption_pairs))
        ok &= check("roster still found after rediscovery", "李大華" in snap.roster, snap.roster)

        print("[closed window + close() release]")
        w2 = build_small_window()
        w2.show()
        for _ in range(20):
            app.processEvents()
            time.sleep(0.01)
        hwnd2, title2 = int(w2.winId()), w2.windowTitle()
        for _ in range(20):
            worker.call(lambda sc: sc.scan_window(hwnd2, title2, "Teams", max_nodes=850, use_zone_cache=True))
            if worker.call(lambda sc: hwnd2 in sc._zones and hwnd2 not in sc._discover):
                break
        released = set()
        orig_release = U._release

        def counting_release(p):
            if p and p.value:
                released.add(p.value)
            orig_release(p)

        def held_values(sc, h):
            vals = [p.value for p, _c, _r in sc._zones.get(h, {}).get("elems", [])]
            d = sc._discover.get(h)
            if d:
                vals += [p.value for p, _c, _r in d["zones"]] + [t[0].value for t in d["queue"]]
            return set(vals)

        held1 = worker.call(lambda sc: held_values(sc, hwnd))
        held2, sc_left = set(), (-1, -1)
        U._release = counting_release
        try:
            w.deleteLater()  # 真正關閉會議視窗（原生視窗被銷毀）
            app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
            w = None
            for _ in range(10):
                app.processEvents()
            gone = not U.user32.IsWindow(U.ctypes.wintypes.HWND(hwnd))
            worker.call(lambda sc: sc.scan_window(hwnd2, title2, "Teams", max_nodes=850, use_zone_cache=True))
            in_cache = worker.call(lambda sc: (hwnd in sc._zones, hwnd in sc._discover))
            ok &= check("closed meeting window removed from _zones/_discover on next scan", gone and in_cache == (False, False), (gone, in_cache))
            ok &= check("closed window's cached UIA elements released", bool(held1) and held1 <= released, (len(held1), len(held1 & released)))
            held2 = worker.call(lambda sc: held_values(sc, hwnd2))
            ok &= check("other (open) meeting window keeps its cache", bool(held2), held2)
            released.clear()
            scanner_ref = worker.scanner
            worker.stop()
            worker = None
            sc_left = (len(scanner_ref._zones), len(scanner_ref._discover))
        finally:
            U._release = orig_release
        ok &= check("close() empties the caches", sc_left == (0, 0), sc_left)
        ok &= check("close() released every cached UIA element", bool(held2) and held2 <= released, (len(held2), len(held2 & released)))
        w2.close()
    finally:
        if worker is not None:
            worker.stop()
        if w is not None:
            w.close()

    print("ALL_UIA_ZONE_CACHE_CHECKS_PASSED" if ok else "SOME_UIA_ZONE_CACHE_CHECKS_FAILED")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
