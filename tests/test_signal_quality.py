"""1.610: the signal quality v1 (the owner & advisor's Ship Now Spec, 21.12.2026): zero lookahead, the weights from the
config, the tiers and the confluence, the first-touch outcome, the radar's lock scoring each mark once, and fairbot.py
untouched through its 7-day paper cycle (to 26.12.2026)."""
import copy
import hashlib
import os
import random
import unittest

from polybot import floor_ceiling_detector as fcd
from polybot import signal_quality as sq

DAY0 = 1797258600  # Monday 14.12.2026, 9:30 New York (14:30 UTC)


def walk(seed, days=5, px=50.0, vol=0.08):
    rnd = random.Random(seed)
    out = []
    for d in range(days):
        t0 = DAY0 + d * 86400
        for m in range(390):
            o = px
            px = max(1.0, px + rnd.gauss(0, vol))
            h, l = max(o, px) + abs(rnd.gauss(0, vol / 2)), min(o, px) - abs(rnd.gauss(0, vol / 2))
            out.append((t0 + m * 60, round(o, 4), round(h, 4), round(l, 4), round(px, 4), float(rnd.randint(500, 9000))))
    return out


def agg5(b1):
    out = []
    for i in range(0, len(b1), 5):
        g = b1[i:i + 5]
        out.append((g[0][0], g[0][1], max(x[2] for x in g), min(x[3] for x in g), g[-1][4], sum(x[5] for x in g)))
    return out


class SignalQualityTest(unittest.TestCase):
    def setUp(self):
        self.b1, self.qqq = walk(1), walk(2, px=600.0, vol=0.3)

    def _marks(self, bars):
        return fcd.detect(bars, "balanced", True, True)

    def test_zero_lookahead_the_score_from_its_own_bar_only(self):
        for tf, bars in (("1m", self.b1), ("5m", agg5(self.b1))):
            period = 300 if tf == "5m" else 60
            full = sq.Scorer(bars, tf, self.qqq)
            sigs = self._marks(bars)
            self.assertGreater(len(sigs), 20)
            for s in sigs[::3]:
                i = [b[0] for b in bars].index(s["ts"])
                close = s["ts"] + period
                cut = sq.Scorer(bars[:i + 1], tf, [b for b in self.qqq if b[0] + 60 <= close])
                prior = [m for m in sigs if m["ts"] < s["ts"]]
                self.assertEqual(full.score(s, prior), cut.score(s, prior), (tf, s["ts"]))
            # (later marks never change an earlier one's score)
            s = sigs[len(sigs) // 2]
            self.assertEqual(full.score(s, [m for m in sigs if m["ts"] < s["ts"]]), full.score(s, sigs))

    def test_the_weights_come_from_the_config(self):
        sigs = self._marks(self.b1)
        spring = next(s for s in sigs if s.get("kind") == "spring")
        tw = next(s for s in sigs if s.get("kind") != "spring")
        base = sq.Scorer(self.b1, "1m", self.qqq)
        cfg = copy.deepcopy(sq.QUALITY_V1)
        cfg["w"]["spring"], cfg["w"]["tweezer"] = 20, 0
        alt = sq.Scorer(self.b1, "1m", self.qqq, cfg)
        a, b = base.score(spring), alt.score(spring)
        self.assertEqual(b["p"][0] - a["p"][0], 8)
        self.assertEqual(b["score"] - a["score"], 8)
        self.assertEqual(alt.score(tw)["p"][0], base.score(tw)["p"][0] - 5)
        self.assertEqual(sq.pillar_max(), {"candle": 20, "levels": 20, "tape": 20, "volume": 15, "trend": 15, "time": 10})
        self.assertEqual(sum(sq.pillar_max().values()), 100)
        cfg["tiers"] = [[90, "T4"], [80, "T3"], [70, "T2"]]
        self.assertEqual(sq.tier_of(75, 6, cfg), "T2")
        self.assertEqual(sq.tier_of(65, 6, cfg), "T1")

    def test_tiers_and_confluence(self):
        self.assertEqual(sq.tier_of(80, 4), "T4")
        self.assertEqual(sq.tier_of(80, 3), "T3")  # (T4 asks 4 pillars too)
        self.assertEqual(sq.tier_of(60, 1), "T3")
        self.assertEqual(sq.tier_of(59, 6), "T2")
        self.assertEqual(sq.tier_of(40, 0), "T2")
        self.assertEqual(sq.tier_of(39, 6), "T1")
        sc = sq.Scorer(self.b1, "1m", self.qqq)
        mx = sq.pillar_max()
        for s in self._marks(self.b1):
            q = sc.score(s)
            self.assertEqual(q["score"], sum(q["p"]))
            self.assertTrue(0 <= q["score"] <= 100)
            self.assertEqual(q["conf"], sum(1 for p, n in zip(sq.PILLARS, q["p"]) if n >= 0.6 * mx[p]))
            self.assertEqual(q["tier"], sq.tier_of(q["score"], q["conf"]))
            c = sq.compact(q)
            self.assertEqual(len(c["w"].split("|")), len(q["why"]))
            self.assertTrue(c["w"].startswith("+spring") or c["w"].startswith("+tweezer"))

    def test_no_qqq_bars_the_tape_pillar_empty_and_said(self):
        s = self._marks(self.b1)[-1]
        q = sq.Scorer(self.b1, "1m", []).score(s)
        self.assertEqual(q["p"][2], 0)
        self.assertIn("-noqqq", sq.compact(q)["w"])
        # (QQQ's bars stopped long before the mark: stale, never used)
        stale = [b for b in self.qqq if b[0] < s["ts"] - 3600]
        self.assertIn("-noqqq", sq.compact(sq.Scorer(self.b1, "1m", stale).score(s))["w"])

    def test_the_time_of_day_windows(self):
        sc = sq.Scorer(self.b1, "1m", self.qqq)
        def tod(minute):  # (the bar starting at that New York minute of Wednesday; its close a minute later)
            t = DAY0 + 2 * 86400 + (minute - 570) * 60
            b = next(x for x in self.b1 if x[0] == t)
            q = sc.score({"ts": t, "side": "floor", "kind": "tweezer", "level": b[3], "tol": 0.05})
            return q["p"][5], [w for w in q["why"] if w[0] == "tod"][0][2]
        self.assertEqual(tod(579), (10, "am"))  # (closes 9:40)
        self.assertEqual(tod(578), (5, "rth"))  # (closes 9:39)
        self.assertEqual(tod(674), (5, "rth"))  # (closes 11:15: the window half-open)
        self.assertEqual(tod(700), (2, "lunch"))
        self.assertEqual(tod(869), (10, "pm"))
        self.assertEqual(tod(944), (5, "rth"))

    def test_first_touch_outcome(self):
        t = DAY0
        bars = [(t + 60, 10, 10.1, 9.95, 10.05, 1), (t + 120, 10, 10.3, 10.0, 10.2, 1)]
        self.assertEqual(sq.first_touch(bars, 10.0, 0.25, "floor", t + 60, t + 3660), ("win", 2))
        self.assertEqual(sq.first_touch(bars, 10.0, 0.25, "ceiling", t + 60, t + 3660), ("loss", 2))
        both = [(t + 60, 10, 10.3, 9.7, 10, 1)]
        self.assertEqual(sq.first_touch(both, 10.0, 0.25, "floor", t + 60, t + 3660), ("loss", 1))
        self.assertEqual(sq.first_touch(both, 10.0, 0.25, "ceiling", t + 60, t + 3660), ("loss", 1))
        self.assertIsNone(sq.first_touch(bars, 10.0, 0.5, "floor", t + 60, t + 3660))  # (the hour not over yet)
        quiet = [(t + 60 * k, 10, 10.1, 9.9, 10, 1) for k in range(1, 62)]
        self.assertEqual(sq.first_touch(quiet, 10.0, 0.5, "floor", t + 60, t + 3660), ("timeout", 60))
        self.assertIsNone(sq.first_touch(quiet, 10.0, None, "floor", t + 60, t + 3660))
        self.assertEqual(sq.session_end(DAY0 + 60), DAY0 + 390 * 60)

    def test_the_radar_scores_each_mark_once_at_its_lock_and_logs_only_live_ones(self):
        from polybot import radar as R

        class Log(sq.QualityLog):
            def __init__(self):
                super().__init__(None)
                self.got = []

            def mark(self, sym, tf, preset, spring, s, now):
                self.got.append((sym, tf, s["ts"], now - s["at"]))
                super().mark(sym, tf, preset, spring, s, now)

        class D:
            b1 = {"QQQ": self.qqq}

        class A:
            discovery = D()

        rd = R.Radar.__new__(R.Radar)
        rd.atlas, rd._locked, rd._qqq, rd._hist, rd._hist_fail = A(), {}, (0.0, []), {}, {}
        rd._gw = lambda now: None
        rd._refresh = lambda *a: None
        rd.clock = lambda: 0
        rd.qlog = Log()
        rd.qwork = sq.Worker(sync=True)
        bars = self.b1[:-60]
        now = bars[-1][0] + 60 + 40
        sigs = rd._lock("PLTR", "1m", "balanced", True, False, bars, True, now)
        self.assertTrue(sigs and all(s.get("q") for s in sigs))
        self.assertEqual(rd.qlog.q, [x for x in rd.qlog.q if now - x[4]["at"] <= sq.FRESH_LOG])  # (history: never logged)
        sc = sq.Scorer(bars, "1m", [b for b in self.qqq if b[0] + 60 <= now])
        for s in sigs[-5:]:
            self.assertEqual(s["q"], sq.compact(sc.score(s, [m for m in sigs if m["ts"] < s["ts"]])))
        # (the next minutes: only the new marks scored, the old ones as they were)
        before = {(s["ts"], s["side"]): s["q"] for s in sigs}
        more = self.b1[:-30]
        sigs2 = rd._lock("PLTR", "1m", "balanced", True, False, more, True, more[-1][0] + 60 + 20)
        for s in sigs2:
            if (s["ts"], s["side"]) in before:
                self.assertEqual(s["q"], before[(s["ts"], s["side"])])
        self.assertEqual(rd.quality_of("PLTR", "1m", sigs2[-1]["ts"], sigs2[-1]["side"]), sigs2[-1]["q"])
        self.assertIsNone(rd.quality_of("PLTR", "5m", sigs2[-1]["ts"], sigs2[-1]["side"]))

    def test_the_owner_brain_takes_the_newest_mark_locked_by_the_event(self):
        from polybot import owner_brain as OB

        class Rd:
            _locked = {("PLTR", "1m", "balanced", True, False): {"upto": 0, "sigs": {
                (1000, "floor"): {"ts": 1000, "side": "floor", "at": 1095, "q": {"s": 64, "c": 3, "t": "T3", "p": [17, 10, 10, 11, 8, 8]}},
                (1120, "ceiling"): {"ts": 1120, "side": "ceiling", "at": 1215, "q": {"s": 30, "c": 1, "t": "T1", "p": [5, 0, 0, 15, 0, 10]}}}}}

        class A:
            radar = Rd()

        B = OB.OwnerBrain(A())
        got = B._sig_q("PLTR", 1200, "1m", "balanced")  # (the ceiling locked at 1215: after the event, never seen)
        self.assertEqual((got["sig_q_score"], got["sig_q_tier"], got["sig_q_side"], got["sig_q_secs_ago"]), (64, "T3", "floor", 105.0))
        self.assertEqual(got["sig_q_pillars"], "17/10/10/11/8/8")
        self.assertEqual(B._sig_q("PLTR", 1300, "1m", "balanced")["sig_q_score"], 30)
        self.assertEqual(B._sig_q("PLTR", 1300, "1m", "balanced", "floor")["sig_q_score"], 64)
        self.assertIsNone(B._sig_q("PLTR", 1300, "5m", "balanced")["sig_q_score"])
        self.assertIsNone(B._sig_q("PLTR", 5000, "1m", "balanced")["sig_q_score"])  # (over 5 bars old)
        self.assertTrue(all("f_" + k in OB.COLUMNS for k in got))

    def test_the_log_writes_and_grades(self):
        import sqlite3
        import threading

        class Store:
            def __init__(self):
                self.db, self.lock = sqlite3.connect(":memory:", check_same_thread=False), threading.Lock()

            def _x(self, sql, args=()):
                with self.lock:
                    r = self.db.execute(sql, args).fetchall()
                    self.db.commit()
                    return r

        class Rd:
            _hist, _stream = {("PLTR", "1m", "ibkr"): (0, self.b1)}, {}

        L = sq.QualityLog(Rd(), Store())
        bars = self.b1[:390 * 4 + 100]
        sc = sq.Scorer(bars, "1m", self.qqq)
        s = self._marks(bars)[-1]
        q = sc.score(s)
        L.mark("PLTR", "1m", "balanced", True, dict(s, at=s["ts"] + 75, q=q), s["ts"] + 80)
        L.mark("PLTR", "1m", "balanced", True, dict(s, at=s["ts"] + 75, q=q), s["ts"] + 80)  # (twice: one row)
        L.mark("PLTR", "1m", "balanced", True, dict(s, at=s["ts"] - 999, q=q), s["ts"] + 80)  # (history: none)
        L._write()
        rows = L._x("SELECT sym, score, tier, lock_delay_sec, entry, dist, resolved, at_ts FROM radar_quality")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0][:3], ("PLTR", q["score"], q["tier"]))
        self.assertAlmostEqual(rows[0][3], 20.0)  # (the lock's own time, 80 s after the bar's start)
        self.assertAlmostEqual(rows[0][7], s["ts"] + 75)
        self.assertAlmostEqual(rows[0][5], q["adr"] * 0.25, places=4)
        close = s["ts"] + 60
        L.grade(close + 60 * 60)  # (the window's last minute not surely closed: not yet)
        self.assertEqual(L._x("SELECT resolved FROM radar_quality")[0][0], 0)
        L.grade(s["ts"] + 86400)
        got = L._x("SELECT o_kind, resolved, f15, f30, f60, mfe, mae FROM radar_quality")[0]
        self.assertIn(got[0], ("win", "loss", "timeout"))
        self.assertEqual(got[1], 1)
        self.assertTrue(all(x is not None for x in got[2:]))
        self.assertGreaterEqual(got[5], got[6])

    def test_615_the_random_rows_get_an_adr_from_the_1m_bars_or_the_days_marks_and_are_graded(self):
        import sqlite3
        import threading

        class Store:
            def __init__(self):
                self.db, self.lock = sqlite3.connect(":memory:", check_same_thread=False), threading.Lock()

            def _x(self, sql, args=()):
                with self.lock:
                    r = self.db.execute(sql, args).fetchall()
                    self.db.commit()
                    return r

        b1 = self.b1

        class Rd:
            _hist = {("PLTR", "1m", "ibkr"): (0, b1)}  # (no 5m bars: no 5m chart open)

            def __init__(s2):
                s2._stream = {"PLTR": {"bars": b1, "at": 0}}

        L = sq.QualityLog(Rd(), Store(), rng=random.Random(1))
        day = sq.dv.day_of(b1[-1][0])
        self.assertIsNotNone(L._adr("PLTR", day))  # (from the 1-minute bars)
        last = [b for b in b1 if sq.dv.day_of(b[0]) == day and sq.dv.rth_minute(b[0])]
        t = last[60][0]
        L._random("PLTR", t + 61)
        got = L._x("SELECT dist, resolved FROM radar_quality WHERE kind = 'random'")
        self.assertEqual(len(got), 1)
        self.assertTrue(got[0][0] and got[0][1] == 0)
        L.grade(t + 86400)
        self.assertIn(L._x("SELECT o_kind FROM radar_quality WHERE kind = 'random'")[0][0], ("win", "loss", "timeout"))
        # (a row written without an ADR: its ADR taken from that very session's mark, never the day before's)
        from polybot import radar as RD
        dstr = RD.ny(t).date().isoformat()
        prev = RD.ny(t - 86400 * 3).date().isoformat()
        L2 = sq.QualityLog(type("R", (), {"_hist": {}, "_stream": {}})(), Store())
        ins = ("INSERT INTO radar_quality (k, sym, tf, preset, kind, side, ts, close_ts, entry, adr5, dist, day, resolved) "
               "VALUES (?, 'PLTR', '1m', ?, ?, 'floor', ?, ?, ?, ?, ?, ?, ?)")
        L2._x(ins, ("p", "balanced", "tweezer", t - 3600, t - 3540, last[0][4], 9.99, 2.5, prev, 1))
        L2._x(ins, ("b", "balanced", "tweezer", t - 600, t - 540, last[50][4], 2.0, 0.5, dstr, 1))
        L2._x(ins, ("a", "random", "random", t, t + 60, last[60][4], None, None, dstr, 0))
        L2.grade(t + 600)  # (the window not over: the ADR found, not graded yet)
        self.assertEqual(L2._x("SELECT adr5, dist, resolved FROM radar_quality WHERE k = 'a'")[0], (2.0, 0.5, 0))
        L2.grade(t + 3 * 86400)  # (no bars of its day anywhere: never a timeout; let go as none)
        self.assertEqual(L2._x("SELECT resolved, o_kind FROM radar_quality WHERE k = 'a'")[0], (1, "none"))
        # (right after a restart, nothing read yet: a fresh row without an ADR waits, never closed at once)
        L3 = sq.QualityLog(type("R", (), {"_hist": {}, "_stream": {}})(), Store())
        L3._x(ins, ("c", "random", "random", t, t + 60, 10.0, None, None, dstr, 0))
        L3.grade(t + 3700)
        self.assertEqual(L3._x("SELECT resolved, o_kind FROM radar_quality")[0], (0, None))
        L3.grade(t + 3 * 86400)
        self.assertEqual(L3._x("SELECT resolved, o_kind FROM radar_quality")[0], (1, "none"))
        # (bars after the window but none inside it: never a timeout)
        later = [(t + 86400 + 60 * k, 10, 10, 10, 10, 1) for k in range(5)]
        self.assertIsNone(sq.first_touch(later, 10.0, 0.5, "floor", t + 60, t + 3660))

    def test_forward_returns_in_the_marks_direction(self):
        t = DAY0
        bars = [(t + 60 * k, 10, 10 + k * 0.01, 10 - k * 0.005, 10 + k * 0.01, 1) for k in range(1, 70)]
        f = sq.forward(bars, 10.0, "floor", t + 60, t + 3660)
        self.assertEqual(f["f15"], 1.5)
        self.assertEqual(f["f60"], 6.0)
        g = sq.forward(bars, 10.0, "ceiling", t + 60, t + 3660)
        self.assertEqual(g["f15"], -1.5)
        self.assertEqual(f["mfe"], 6.0)
        self.assertEqual((g["mfe"], g["mae"]), (3.0, -6.0))
        self.assertIsNone(sq.forward(bars[:10], 10.0, "floor", t + 60, t + 3660)["f60"])
        self.assertEqual(sq.adr_of(self.b1, sq.dv.day_of(self.b1[-1][0])) is not None, True)
        self.assertIsNone(sq.adr_of(self.b1[:800], sq.dv.day_of(self.b1[799][0])))  # (two sessions before: too few)

    def test_the_logs_minute_never_goes_to_yahoo_nor_waits_on_the_lock(self):
        import threading
        from polybot import radar as R

        called = []

        class Rd:
            lock = threading.RLock()
            _hist = {("PLTR", "1m", "ibkr"): (0, self.b1)}
            semi = None

            def __init__(s2):
                s2._stream = {"PLTR": {"bars": self.b1[-5:], "at": NOW - 3}, "INTC": {"bars": self.b1[-5:], "at": NOW - 300},
                              "SNDK": {"bars": self.b1[-5:], "at": NOW - 2}}

            def settings(s2):
                return {"symbols": ["PLTR", "INTC", "SNDK"]}

            def chart(s2, sym, tf, *a):
                called.append((sym, tf))

        NOW = DAY0 + 4 * 86400 + 3600 + 45  # (10:30:45 on Friday: the session open, past second 40)
        L = sq.QualityLog(Rd(), rng=random.Random(0))
        L.tick(NOW)
        # (INTC's minutes stale, SNDK with no IBKR past bars, PLTR's 5m none: only PLTR 1m read)
        self.assertEqual(called, [("PLTR", "1m")])
        # (the radar's lock held elsewhere: the chart skipped, never waited for)
        called.clear()
        L._read_at = 0
        held = threading.Event()
        done = threading.Event()

        def hold():
            with Rd.lock:
                held.set()
                done.wait(5)
        th = threading.Thread(target=hold)
        th.start()
        held.wait(5)
        L.tick(NOW + 60)
        done.set()
        th.join()
        self.assertEqual(called, [])

    def test_the_worker_runs_the_live_first_and_one_log_minute_at_a_time(self):
        import threading
        W = sq.Worker()
        gate, got = threading.Event(), []
        W.put(0, gate.wait)
        W.put(1, lambda: got.append("history"))
        W.put(0, lambda: got.append("live"))
        W.put(5, lambda: got.append("log"), tag="log")
        W.put(5, lambda: got.append("log2"), tag="log")  # (one already waiting: dropped)
        gate.set()
        end = threading.Event()
        W.put(9, end.set)
        end.wait(5)
        self.assertEqual(got, ["live", "history", "log"])

    def test_fairbot_untouched(self):
        # (the owner & advisor, 21.12.2026: fairbot.py's 7-day v1.606 paper cycle runs untouched until 26.12)
        p = os.path.join(os.path.dirname(__file__), "..", "polybot", "fairbot.py")
        with open(p, "rb") as fh:
            self.assertEqual(hashlib.sha256(fh.read()).hexdigest(),
                             "2111f488d4c585f5b8c4c3ca31fc72ac44c683540cd73a99cfa19b4bebf07d7c")


if __name__ == "__main__":
    unittest.main()
