"""1.591: the radar's semi-automatic mode (the owner & advisor's spec of 17.12.2026), IBKR mocked as in RadarTradeTest:
a stock armed, a long on its next locked floor, out on its next locked ceiling; SIM after every restart."""
import csv
import datetime as dt
import os
import tempfile
import threading
import time
import unittest

import tests.test_polybot as TP


class Gw(TP.RadarTradeTest.Gw):
    """The trading mode's IBKR, with the semi-automatic mode's own seconds for the fill."""

    def radar_enter(self, *a, wait=None):
        self.waits = getattr(self, "waits", []) + [("enter", wait)]
        return super().radar_enter(*a)

    def radar_add(self, *a, wait=None, **kw):
        self.waits = getattr(self, "waits", []) + [("add", wait)]
        return super().radar_add(*a, **kw)

    def radar_book(self, sym, *a, **kw):
        """(1.612) IBKR's commission report on each fill: self.fee dollars (0 by default), or None for a report that
        hasn't come yet (self.fee_late: those executions' ids)."""
        b = super().radar_book(sym, *a, **kw)
        late = getattr(self, "fee_late", set())
        b["fills"] = [dict(x, fee=None if x["exec"] in late else getattr(self, "fee", 0.0)) for x in b.get("fills") or []]
        return b


class RadarSemiTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def _make(self, h=12, m=0, mode="live"):
        from polybot import radar as R, radar_semi as RS, radar_trade as RT
        now = TP.RadarTradeTest._now(h, m)
        gw = Gw(now, 100.0, ("U1234567",))
        a = TP.RadarTradeTest.Atlas(gw, mode)
        a.store.path = os.path.join(self.tmp.name, "atlas.db")
        rd = R.Radar(a, yahoo=lambda *x, **k: [], clock=lambda: gw.now)
        rd._spawn = lambda fn: fn()  # (1.600: the background reads of past bars run at once in the tests)
        rd.trade = RT.RadarTrade(a, rd, clock=lambda: gw.now)
        a.radar = rd
        self.extra = {}  # (sym, tf) -> the marks added to the chart
        real = rd.chart

        def chart(sym, tf, preset="balanced", spring=True, since=0, now=None):
            c = real(sym, tf, preset, spring, since, now)
            c["signals"] = list(c.get("signals") or []) + list(self.extra.get((sym, tf), []))
            return c
        rd.chart = chart
        rd.semi = RS.RadarSemi(a, rd, rd.trade, clock=lambda: gw.now)
        rd.semi.sync = True
        rd.follow()
        return a, rd, rd.semi, gw

    def _mark(self, sym, side, ts, level, tol=0.1, tf="1m"):
        self.extra.setdefault((sym, tf), []).append({"i": -100, "ts": ts, "side": side, "kind": "x", "level": level,
                                                     "tol": tol, "delta": 0, "vol_ratio": 1})

    def _step(self, rd, gw, sec):
        gw.now += sec
        rd.follow(gw.now)
        rd.trade.tick()  # (as the radar's loop: the trading mode's fills first, then the semi-automatic mode)
        rd.semi.tick()

    def _bar(self, gw, back=1):
        return int(gw.now) - int(gw.now) % 60 - 60 * back

    def test_no_retroactive_trigger_then_a_new_floor_enters_in_the_shadow(self):
        a, rd, S, gw = self._make()
        self._mark("PLTR", "floor", self._bar(gw, 3), 99.5)  # (on the chart before the arming: never a trigger)
        S.arm("PLTR", True)
        self._step(rd, gw, 5)
        self.assertEqual(S._sim(), {})
        self._mark("PLTR", "floor", self._bar(gw, 0), 99.5)  # (locked after the arming)
        self._step(rd, gw, 5)
        p = S._sim()["PLTR"]
        self.assertEqual(p["qty"], 39)  # (floor($4,000 / the ask 100.02))
        self.assertAlmostEqual(p["avg"], 100.02)
        self.assertAlmostEqual(p["stop"], 99.4)  # (the floor 99.5 - its tol 0.1)
        self.assertFalse([c for c in gw.calls if c[0] == "enter"])  # (SIM: no order)
        # (a second floor while in the position: never a second entry)
        self._mark("PLTR", "floor", self._bar(gw, 0) + 60, 99.6)
        self._step(rd, gw, 65)
        self.assertEqual(S._sim()["PLTR"]["qty"], 39)
        self.assertTrue(any("כבר בפוזיציה" in x[2] for x in S.skips))

    def test_the_stop_is_held_between_a_fifth_and_three_percent(self):
        from polybot.radar_semi import entry_limit, stop_of
        self.assertEqual(entry_limit(100.02), 100.17)  # (ask + 0.15%)
        self.assertEqual(entry_limit(10.0), 10.03)  # (ask + 3c at least)
        self.assertEqual(stop_of(99.5, 0.1, 100.0), (99.4, 0.6))
        self.assertEqual(stop_of(99.95, 0.0, 100.0)[0], 99.8)  # (0.05% under: held to 0.20%)
        self.assertEqual(stop_of(90.0, 0.0, 100.0)[0], 97.0)  # (10% under: held to 3%)
        self.assertIsNone(stop_of(100.5, 0.1, 100.0))  # (the price already under it: no entry)

    def test_live_entry_add_and_close_through_the_trading_mode(self):
        a, rd, S, gw = self._make()
        with self.assertRaises(ValueError):
            S.set_mode("LIVE")  # (real money only with his confirm)
        S.set_mode("LIVE", confirm=True)
        S.arm("PLTR", True)
        self._mark("PLTR", "floor", self._bar(gw, 0), 99.5)
        self._step(rd, gw, 5)
        enter = [c for c in gw.calls if c[0] == "enter"]
        self.assertEqual(len(enter), 1)
        parent, st = enter[0][1], enter[0][2]
        self.assertEqual(parent.action, "BUY")
        self.assertEqual(parent.totalQuantity, 39)
        self.assertAlmostEqual(parent.lmtPrice, 100.17)  # (ask + max(3c, 0.15%))
        self.assertEqual(st.orderType, "STP")
        self.assertAlmostEqual(st.auxPrice, 99.4)  # (IBKR's own STP under the floor)
        self.assertIn(("enter", 5.0), gw.waits)  # (what didn't fill in 5 seconds cancelled)
        row = rd.trade.open_row("PLTR")
        self.assertEqual(S._live_ids(), [row["id"]])
        # (a second floor: never a second entry)
        self._mark("PLTR", "floor", self._bar(gw, 0) + 60, 99.6)
        self._step(rd, gw, 65)
        self.assertEqual(len([c for c in gw.calls if c[0] == "enter"]), 1)
        # (add: $4,000 more, the stop resized to every share)
        r = S.add("PLTR")
        self.assertTrue(r["ok"])
        add = [c for c in gw.calls if c[0] == "add"][-1]
        self.assertEqual(add[2], 39)
        self.assertEqual(add[3], 78)
        self.assertEqual(next(g for g in gw.legs["PLTR"] if g["id"] == st.orderId)["qty"], 78.0)
        # (close: the atomic close of every share, never past zero)
        S.close("PLTR")
        close = [c for c in gw.calls if c[0] == "close"][-1]
        self.assertEqual(close[1:3], ("SELL", 78))
        self.assertEqual(gw.pos["PLTR"][0], 0)
        self.assertIsNone(rd.trade.open_row("PLTR"))
        self.assertNotIn("PLTR", S.armed)  # (single shot: disarmed after the exit)

    def test_the_stop_filled_first_then_the_close_sends_nothing(self):
        a, rd, S, gw = self._make()
        S.set_mode("LIVE", confirm=True)
        S.arm("PLTR", True)
        self._mark("PLTR", "floor", self._bar(gw, 0), 99.5)
        self._step(rd, gw, 5)
        st = next(g for g in gw.legs["PLTR"] if g["type"] == "STP")
        st["status"], st["filled"] = "Filled", 39.0  # (IBKR's STP filled a moment before his click)
        gw._fill("PLTR", st["id"], "SLD", 39, 99.4)
        self._step(rd, gw, 3)
        n = len(gw.calls)
        with self.assertRaises(ValueError):
            S.close("PLTR")
        self.assertFalse([c for c in gw.calls[n:] if c[0] in ("close", "enter", "add")])
        self.assertEqual(gw.pos["PLTR"][0], 0)  # (never a short)

    def test_the_ceiling_closes_and_the_ledger_writes_it(self):
        a, rd, S, gw = self._make()
        S.arm("PLTR", True)
        self._mark("PLTR", "ceiling", self._bar(gw, 2), 101.0)  # (a ceiling before the entry: never an exit)
        self._mark("PLTR", "floor", self._bar(gw, 0), 99.5)
        self._step(rd, gw, 5)
        self.assertIn("PLTR", S._sim())
        self._step(rd, gw, 5)
        self.assertIn("PLTR", S._sim())
        gw.bid, gw.ask = 100.48, 100.52
        self._mark("PLTR", "ceiling", self._bar(gw, 0) + 60, 101.0)
        self._step(rd, gw, 65)
        self.assertNotIn("PLTR", S._sim())
        self.assertNotIn("PLTR", S.armed)
        with open(S.csv_path, encoding="utf-8") as f:
            rows = list(csv.DictReader(f))
        self.assertEqual([r["event"] for r in rows], ["entry", "exit"])
        self.assertEqual(rows[1]["exit_reason"], "ceiling")
        self.assertAlmostEqual(float(rows[1]["pnl"]), round((100.48 - 100.02) * 39, 2))

    def test_the_sim_trades_history_beside_the_real(self):
        # (1.611, the owner: the trades' history filtered SIM / Real / Both; SIM from the ledger, the open from the book)
        a, rd, S, gw = self._make()
        S.arm("PLTR", True)
        self._mark("PLTR", "floor", self._bar(gw, 0), 99.5)
        self._step(rd, gw, 5)
        H = S.sim_history()
        self.assertEqual([(t["sym"], t["status"], t["mode"], t["side"]) for t in H], [("PLTR", "open", "sim", "long")])
        gw.bid, gw.ask = 100.48, 100.52
        self._mark("PLTR", "ceiling", self._bar(gw, 0) + 60, 101.0)
        self._step(rd, gw, 65)
        H = S.sim_history()
        self.assertEqual(len(H), 1)
        t = H[0]
        self.assertEqual((t["status"], t["qty"], t["adds"]), ("closed", 39, 0))
        self.assertAlmostEqual(t["entry"], 100.02)
        self.assertAlmostEqual(t["pnl"], round((100.48 - 100.02) * 39, 2))
        self.assertAlmostEqual(t["pnl_pct"], round(t["pnl"] / (100.02 * 39) * 100, 2))
        self.assertGreater(t["closed"], t["opened"])
        self.assertEqual(t["mark"], {"side": "floor", "level": 99.5})

    def test_the_add_and_close_accounting_in_the_shadow(self):
        a, rd, S, gw = self._make()
        S.arm("PLTR", True)
        self._mark("PLTR", "floor", self._bar(gw, 0), 99.5)
        self._step(rd, gw, 5)
        gw.bid, gw.ask = 101.98, 102.02
        self._step(rd, gw, 1)
        r = S.add("PLTR")
        self.assertEqual((r["qty"], r["total"], r["stop_qty"]), (39, 78, 78))
        self.assertAlmostEqual(r["avg"], (100.02 + 102.02) / 2, 3)
        gw.bid, gw.ask = 102.98, 103.02
        self._step(rd, gw, 1)
        S.close("PLTR")
        st = a._get("radar_semi_sim_day")
        self.assertAlmostEqual(st["realised"], round((102.98 - 101.02) * 78, 2), 1)

    def test_the_trigger_timeframe_is_its_own_and_a_restart_forgets_everything(self):
        from polybot import radar_semi as RS
        a, rd, S, gw = self._make()
        S.arm("PLTR", True)  # (1m, the default)
        self._mark("PLTR", "floor", self._bar(gw, 0), 99.5, tf="5m")  # (a 5m floor: not his trigger)
        self._step(rd, gw, 5)
        self.assertEqual(S._sim(), {})
        S.set_mode("LIVE", confirm=True)
        S2 = RS.RadarSemi(a, rd, rd.trade, clock=lambda: gw.now)  # (a restart)
        self.assertEqual((S2.mode, S2.armed), ("SIM", {}))

    def test_the_day_guards(self):
        # (9:30-9:40: no entry; 15:55: every stock disarmed; a future never armed; the kill line)
        a, rd, S, gw = self._make(9, 33)
        S.arm("PLTR", True)
        self._mark("PLTR", "floor", self._bar(gw, 0), 99.5)
        self._step(rd, gw, 5)
        self.assertEqual(S._sim(), {})
        self.assertTrue(any("09:30-09:40" in x[2] for x in S.skips))
        a, rd, S, gw = self._make(15, 54)
        S.arm("PLTR", True)
        self._step(rd, gw, 70)
        self.assertEqual(S.armed, {})
        with self.assertRaises(ValueError):
            S.arm("MNQ", True)
        a, rd, S, gw = self._make()
        S.arm("PLTR", True)
        S.arm("TQQQ", True)
        self._mark("PLTR", "floor", self._bar(gw, 0), 99.5)
        self._step(rd, gw, 5)
        gw.bid, gw.ask = 91.98, 92.02  # (-$315 open, under the -$300 line... and the stop is at 99.4)
        S._sim_save({"PLTR": dict(S._sim()["PLTR"], stop=50.0)})
        self._step(rd, gw, 1)
        self.assertIsNotNone(S.killed)
        self.assertEqual(S.armed, {})
        with self.assertRaises(ValueError):
            S.arm("TQQQ", True)
        # (1.608, the owner 21.12.2026: the line raised to $600 and still no entry: a moved line judges the day again)
        gw.bid, gw.ask = 91.0, 91.04  # (a bit worse still: -$350)
        S.set(kill=600)
        self.assertIsNone(S.killed)
        S.arm("TQQQ", True)
        self._step(rd, gw, 1)
        self.assertIsNone(S.killed)
        self.assertIn("TQQQ", S.armed)
        S.set(kill=200)  # (moved under the day's loss: stopped again at once, everything disarmed)
        self.assertIsNotNone(S.killed)
        self.assertIn("$-200", S.killed["why"])
        self.assertEqual(S.armed, {})
        gw.bid, gw.ask = 99.98, 100.02  # (the open position bounces back: the stop holds for the day, at the same line)
        self._step(rd, gw, 1)
        self.assertIsNotNone(S.killed)
        with self.assertRaises(ValueError):
            S.arm("TQQQ", True)

    def test_max_open_and_single_shot_off_cools_down(self):
        a, rd, S, gw = self._make()
        S.set(max_open=1, single_shot=False)
        S.arm("PLTR", True)
        S.arm("TQQQ", True)
        self._mark("PLTR", "floor", self._bar(gw, 0), 99.5)
        self._mark("TQQQ", "floor", self._bar(gw, 0), 99.5)
        self._step(rd, gw, 5)
        self.assertEqual(len(S._sim()), 1)
        sym = next(iter(S._sim()))
        S.close(sym)
        self.assertIn(sym, S.armed)  # (single shot off: armed still, five minutes' wait)
        self._mark(sym, "floor", self._bar(gw, 0) + 60, 99.5)
        self._step(rd, gw, 65)
        self.assertNotIn(sym, S._sim())
        self.assertTrue(any("5 דקות" in x[2] for x in S.skips))

    def test_the_routes_and_the_page(self):
        import json
        import threading
        import urllib.error
        import urllib.request
        from http.server import ThreadingHTTPServer
        from polybot.web import make_handler
        cfg = TP.Config(assets=("btc",), db_path=os.path.join(self.tmp.name, "t.sqlite"), lab_assets=("btc",))
        engine = TP.Engine(cfg, api=TP.FakeApi(), env={"POLYMARKET_PRIVATE_KEY": "0x" + "1" * 64}, streaming=False)
        server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(engine))
        threading.Thread(target=server.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{server.server_address[1]}"
        try:
            def post(path, body):
                req = urllib.request.Request(base + path, data=json.dumps(body).encode(), headers={"Content-Type": "application/json"})
                try:
                    with urllib.request.urlopen(req, timeout=5) as r:
                        return r.status, json.loads(r.read())
                except urllib.error.HTTPError as e:
                    return e.code, json.loads(e.read())
            with urllib.request.urlopen(base + "/api/atlas/radar/semi", timeout=10) as r:
                v = json.loads(r.read())
            self.assertEqual((v["mode"], v["armed"], v["settings"]["entry_usd"]), ("SIM", {}, 4000.0))
            self.assertEqual(post("/api/atlas/radar/semi/set", {"entry_usd": 2500, "tf": "5m"})[1]["tf"], "5m")
            self.assertEqual(post("/api/atlas/radar/semi/mode", {"mode": "LIVE"})[0], 400)  # (no confirm: refused)
            self.assertEqual(post("/api/atlas/radar/semi/arm", {"sym": "MNQ", "on": True})[0], 400)  # (a future: never)
            self.assertEqual(post("/api/atlas/radar/semi/disarm_all", {})[0], 200)
            self.assertEqual(engine.atlas.radar.semi.mode, "SIM")
            # (1.605: the owner brain around the routes: an arming written with its peers; a refused close never)
            B = engine.atlas.radar.brain
            B.sync = True
            ok = post("/api/atlas/radar/semi/arm", {"sym": "PLTR", "on": True})[0] == 200  # (refused out of the session)
            self.assertEqual([r["sym"] for r in B.rows() if r["event_type"] == "ARM"], ["PLTR"] if ok else [])
            self.assertEqual(len([r for r in B.rows() if r["event_type"] == "UNARMED_PEER"]), 3 if ok else 0)
            self.assertEqual(post("/api/atlas/radar/semi/close", {"sym": "PLTR"})[0], 400)  # (no position: refused)
            self.assertFalse([r for r in B.rows() if r["event_type"] == "MANUAL_CLOSE"])
            self.assertFalse(B._closing)
            with urllib.request.urlopen(base + "/api/atlas/brain/export", timeout=10) as r:
                self.assertEqual(r.headers["Content-Type"], "application/zip")
                self.assertTrue(r.read().startswith(b"PK"))
        finally:
            server.shutdown()
            server.server_close()
            engine.store.close()
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        with open(os.path.join(root, "polybot", "static", "index.html"), encoding="utf-8") as f:
            html = f.read()
        for piece in ('id="sa-card"', 'data-sa-arm="${esc(sym)}"', 'id="sa-pos"', '"/api/atlas/radar/semi/mode"', "ARMED · $",
                      'id="sa-disarm"', '"/api/atlas/radar/semi/close"', '"/api/atlas/radar/semi/add"'):
            self.assertIn(piece, html)


    # (the chaos review's must-fix list, kept as regression tests)
    def test_the_owners_close_waits_for_the_loop_never_a_ghost(self):
        import threading
        import time
        a, rd, S, gw = self._make()
        S.set(single_shot=False)
        S.arm("PLTR", True)
        self._mark("PLTR", "floor", self._bar(gw, 0), 99.5)
        self._step(rd, gw, 5)
        S.arm("TQQQ", True)
        self._mark("TQQQ", "floor", self._bar(gw, 0) + 60, 99.5)
        gw.now += 65
        rd.follow(gw.now)
        real = S._sim_save

        def save(book):  # (the loop's entry: between its read of the book and its write, the owner's close lands)
            if "TQQQ" in book:
                time.sleep(0.3)
            real(book)
        S._sim_save = save
        loop = threading.Thread(target=S.tick)
        loop.start()
        time.sleep(0.1)
        S.close("PLTR")
        loop.join()
        S._sim_save = real
        self.assertEqual(sorted(S._sim()), ["TQQQ"])

    def _down(self, rd):
        """Wrap the chart so it can be made to fail (an IBKR outage / reconnect)."""
        inner = rd.chart
        self.down = False

        def chart(*a, **k):
            if self.down:
                raise RuntimeError("IBKR disconnected")
            return inner(*a, **k)
        rd.chart = chart

    # 1. a floor that locked 9 minutes ago (backlog after an outage) is still taken: entry far from the floor
    def test_stale_floor_after_outage_is_not_taken(self):
        a, rd, S, gw = self._make()
        self._down(rd)
        S.arm("PLTR", True)
        self._step(rd, gw, 5)
        armed_bar = self._bar(gw, 0)
        self.down = True
        for _ in range(60):
            self._step(rd, gw, 10)  # 10 minutes of outage
        # the backlog: a floor on the bar right after the arming, locked ~9 minutes ago
        self._mark("PLTR", "floor", armed_bar + 60, 99.5)
        self.down = False
        gw.bid, gw.ask = 101.98, 102.02  # the price ran away from the floor meanwhile
        self._step(rd, gw, 5)
        self.assertEqual(S._sim(), {}, f"entered on a 9-minute-old floor: {S._sim()}")

    # 2. LIVE: the ceiling exit fails because another radar order is in flight -> the exit is lost for good
    def test_live_ceiling_exit_retried_when_trade_busy(self):
        a, rd, S, gw = self._make()
        S.set_mode("LIVE", confirm=True)
        S.arm("PLTR", True)
        self._mark("PLTR", "floor", self._bar(gw, 0), 99.5)
        self._step(rd, gw, 5)
        self.assertIsNotNone(rd.trade.open_row("PLTR"))
        rd.trade._busy["TQQQ"] = "כניסה"  # another radar order (the owner's, or a semi entry on TQQQ) for a few seconds
        self._mark("PLTR", "ceiling", self._bar(gw, 0) + 60, 101.0)
        self._step(rd, gw, 65)
        rd.trade._busy.pop("TQQQ")
        for _ in range(10):
            self._step(rd, gw, 5)
        self.assertIsNone(rd.trade.open_row("PLTR"), "the locked ceiling never closed the LIVE position: " + repr(S.skips[-2:]))

    # 3. SIM: no live quote at the ceiling -> ValueError escapes tick(): the other armed stocks' floors skipped, the exit lost
    def test_tick_survives_a_ceiling_without_quote(self):
        a, rd, S, gw = self._make()
        S.arm("PLTR", True)
        self._mark("PLTR", "floor", self._bar(gw, 0), 99.5)
        self._step(rd, gw, 5)
        self.assertIn("PLTR", S._sim())
        S.arm("TQQQ", True)
        real = S._quote
        self.noq = True
        S._quote = lambda sym, now: None if (sym == "PLTR" and self.noq) else real(sym, now)
        self._mark("PLTR", "ceiling", self._bar(gw, 0) + 60, 101.0)
        self._mark("TQQQ", "floor", self._bar(gw, 0) + 60, 99.5)
        gw.now += 65
        rd.follow(gw.now)
        err = None
        try:
            S.tick()
        except Exception as e:
            err = e
        self.noq = False
        for _ in range(5):
            self._step(rd, gw, 5)
        self.assertIsNone(err, f"tick() raised: {err!r}")
        self.assertIn("TQQQ", S._sim(), "TQQQ's floor lost because PLTR's ceiling raised")
        self.assertNotIn("PLTR", S._sim(), "PLTR's ceiling exit lost")

    # 4. LIVE: the entry's answer never came (timeout) but IBKR filled: the position is orphaned (no ceiling, not in max_open)
    def test_live_entry_timeout_that_filled_is_still_managed(self):
        a, rd, S, gw = self._make()
        orig = gw.radar_enter

        def slow(*args, wait=None):
            orig(*args, wait=wait)
            raise TimeoutError("no answer from IBKR")
        gw.radar_enter = slow
        S.set_mode("LIVE", confirm=True)
        S.arm("PLTR", True)
        self._mark("PLTR", "floor", self._bar(gw, 0), 99.5)
        self._step(rd, gw, 5)
        for _ in range(5):
            self._step(rd, gw, 5)
            rd.trade.tick()
        row = rd.trade.open_row("PLTR")
        self.assertEqual(gw.pos["PLTR"][0], 39)  # real shares at IBKR
        self.assertTrue(row is not None and row["id"] in S._live_ids(),
                        f"the filled entry is not in the semi book (row={row and row['status']}, ids={S._live_ids()}): no ceiling exit, not counted in max_open / kill")

    # 5. the owner's manual radar trade: the semi table's Add / Close act on it (Add buys $4,000 of real money on it)
    def test_semi_add_never_touches_a_manual_trade(self):
        a, rd, S, gw = self._make()
        rd.trade.enter("PLTR", "long", {"mode": "usd", "value": 2000}, stop_kind="static", stop_pct=2.0)
        self.assertIsNotNone(rd.trade.open_row("PLTR"))
        n = len(gw.calls)
        try:
            S.add("PLTR")
        except ValueError:
            pass
        self.assertFalse([c for c in gw.calls[n:] if c[0] == "add"], "semi Add sent a real add on the owner's manual trade")

    # 6. LIVE: two floors in the same look on two stocks: the 2nd is refused by the trading mode's one-order lock, lost
    def test_two_live_floors_same_look(self):
        a, rd, S, gw = self._make()
        S.sync = False
        orig = gw.radar_enter

        def slow(*args, wait=None):
            time.sleep(0.4)
            return orig(*args, wait=wait)
        gw.radar_enter = slow
        S.set_mode("LIVE", confirm=True)
        S.arm("PLTR", True)
        S.arm("TQQQ", True)
        self._mark("PLTR", "floor", self._bar(gw, 0), 99.5)
        self._mark("TQQQ", "floor", self._bar(gw, 0), 99.5)
        self._step(rd, gw, 5)
        time.sleep(1.0)
        for _ in range(3):
            self._step(rd, gw, 5)
        time.sleep(1.0)
        n = len([c for c in gw.calls if c[0] == "enter"])
        self.assertEqual(n, 2, f"only {n} entry sent; skips: {S.skips}")

    # 7. changing the preset with a position open: ceilings of the new preset since the entry fire an immediate exit
    def test_preset_change_does_not_fire_old_ceiling(self):
        a, rd, S, gw = self._make()
        S.arm("PLTR", True)
        self._mark("PLTR", "floor", self._bar(gw, 0), 99.5)
        self._step(rd, gw, 5)
        self.assertIn("PLTR", S._sim())
        # a ceiling already locked on the chart 1 minute after the entry (seen under the same key, so no trigger here);
        # simulate a different preset's book returning a ceiling the position never saw
        real = rd.chart
        bar = self._bar(gw, 0) + 60

        def chart(sym, tf, preset="balanced", spring=True, since=0, now=None):
            c = real(sym, tf, preset, spring, since, now)
            if preset == "strict":
                c["signals"] = list(c["signals"]) + [{"i": -1, "ts": bar, "side": "ceiling", "kind": "x", "level": 101,
                                                      "tol": 0.1, "delta": 0, "vol_ratio": 1}]
            return c
        rd.chart = chart
        self._step(rd, gw, 240)  # 4 minutes later, the strict ceiling is 3 minutes old
        S.set(preset="strict")
        self._step(rd, gw, 5)
        self.assertIn("PLTR", S._sim(), "a 3-minute-old ceiling closed the position the moment the preset changed")

    # 8. a quote with no timestamps is taken as fresh
    def test_quote_without_time_is_stale(self):
        a, rd, S, gw = self._make()
        rd._stream.setdefault("PLTR", {})
        rd._stream["PLTR"].update(quote_at=None, at=None, bid=50.0, ask=50.1)
        self.assertIsNone(S._quote("PLTR", gw.now), "a bid/ask with no time passed the staleness check")
    def test_restart_keeps_managing_live(self):
        from polybot import radar_semi as RS
        a, rd, S, gw = self._make()
        S.set_mode("LIVE", confirm=True)
        S.arm("PLTR", True)
        self._mark("PLTR", "floor", self._bar(gw, 0), 99.5)
        self._step(rd, gw, 5)
        self.assertIsNotNone(rd.trade.open_row("PLTR"))
        S2 = RS.RadarSemi(a, rd, rd.trade, clock=lambda: gw.now)
        S2.sync = True
        rd.semi = S2
        self._step(rd, gw, 5)
        self.assertEqual(S2.mode, "SIM")
        self._mark("PLTR", "ceiling", self._bar(gw, 0) + 60, 101.0)
        self._step(rd, gw, 65)
        self.assertIsNone(rd.trade.open_row("PLTR"))

    def test_sim_gap_below_stop(self):
        a, rd, S, gw = self._make()
        S.arm("PLTR", True)
        self._mark("PLTR", "floor", self._bar(gw, 0), 99.5)
        self._step(rd, gw, 5)
        gw.bid, gw.ask = 95.0, 95.1
        self._step(rd, gw, 3)
        self.assertNotIn("PLTR", S._sim())
        rows = S.ledger()
        self.assertEqual(float(rows[-1]["price"]), 95.0)
    def test_stale_floor_live(self):
        a, rd, S, gw = self._make()
        inner = rd.chart
        down = {"v": False}

        def chart(*x, **k):
            if down["v"]:
                raise RuntimeError("down")
            return inner(*x, **k)
        rd.chart = chart
        S.set_mode("LIVE", confirm=True)
        S.arm("PLTR", True)
        self._step(rd, gw, 5)
        bar = self._bar(gw, 0)
        down["v"] = True
        for _ in range(60):
            self._step(rd, gw, 10)
        self._mark("PLTR", "floor", bar + 60, 99.5)
        down["v"] = False
        gw.px, gw.bid, gw.ask = 102.0, 101.98, 102.02
        self._step(rd, gw, 5)
        e = [c for c in gw.calls if c[0] == "enter"]
        print(S.skips); self.assertFalse(e, f"LIVE BUY sent on a 9-minute-old floor: lmt {e and e[0][1].lmtPrice} stp {e and e[0][2].auxPrice}")

    # (the expert review's remaining items)
    def test_a_live_stop_out_is_written_and_disarms(self):
        a, rd, S, gw = self._make()
        S.set_mode("LIVE", confirm=True)
        S.arm("PLTR", True)
        self._mark("PLTR", "floor", self._bar(gw, 0), 99.5)
        self._step(rd, gw, 5)
        st = next(g for g in gw.legs["PLTR"] if g["type"] == "STP")
        st["status"], st["filled"] = "Filled", 39.0
        gw._fill("PLTR", st["id"], "SLD", 39, 99.4)
        self._step(rd, gw, 6)
        self._step(rd, gw, 6)
        self.assertIsNone(rd.trade.open_row("PLTR"))
        self.assertNotIn("PLTR", S.armed)
        with open(S.csv_path, encoding="utf-8") as f:
            rows = list(csv.DictReader(f))
        self.assertEqual([(r["mode"], r["event"]) for r in rows], [("LIVE", "entry"), ("LIVE", "exit")])

    def test_arming_before_the_open_stays_and_after_1555_is_refused(self):
        a, rd, S, gw = self._make(9, 0)
        S.arm("PLTR", True)
        self._step(rd, gw, 5)
        self._step(rd, gw, 5)
        self.assertIn("PLTR", S.armed)  # (armed before the open: kept for the session)
        a, rd, S, gw = self._make(15, 56)
        with self.assertRaises(ValueError):
            S.arm("PLTR", True)

    def test_a_click_on_a_row_that_changed_sends_nothing(self):
        a, rd, S, gw = self._make()
        S.arm("PLTR", True)
        self._mark("PLTR", "floor", self._bar(gw, 0), 99.5)
        self._step(rd, gw, 5)
        with self.assertRaises(ValueError):
            S.add("PLTR", expect="LIVE")  # (the page drew a LIVE row; it is SIM now)
        with self.assertRaises(ValueError):
            S.close("PLTR", expect="LIVE")
        self.assertIn("PLTR", S._sim())
        self.assertFalse([c for c in gw.calls if c[0] in ("add", "close", "enter")])

    def test_real_losses_count_on_the_kill_line_in_sim_too(self):
        a, rd, S, gw = self._make()
        S.set_mode("LIVE", confirm=True)
        S.arm("PLTR", True)
        self._mark("PLTR", "floor", self._bar(gw, 0), 99.5)
        self._step(rd, gw, 5)
        S.set_mode("SIM")
        S.arm("TQQQ", True)
        gw.bid, gw.ask = 91.98, 92.02  # (-$315 at IBKR, the STP left aside for the test)
        st = next(g for g in gw.legs["PLTR"] if g["type"] == "STP")
        st["aux"] = 50.0
        self._step(rd, gw, 5)
        self.assertIsNotNone(S.killed)
        self.assertEqual(S.armed, {})

    def test_202_the_bar_shows_the_real_moneys_day_after_the_mode_is_back_on_sim(self):
        """(1.602, the owner: "עשיתי איזה 150 דולר רווח היום" and the bar said -$10.12: a restart puts the robot on SIM)"""
        a, rd, S, gw = self._make()
        S.set_mode("LIVE", confirm=True)
        S.arm("PLTR", True)
        self._mark("PLTR", "floor", self._bar(gw, 0), 99.5)
        self._step(rd, gw, 5)
        live = S.view(gw.now)["day_live"]
        self.assertNotEqual(live, 0.0)
        self.assertEqual(S.trade.on_alert, S._alert)  # (1.604: a move IBKR refused late, a red toast)
        S.set_mode("SIM")  # (what a restart does)
        v = S.view(gw.now)
        self.assertEqual((v["mode"], v["day_live"], v["day_sim"], v["day_pnl"]), ("SIM", live, 0.0, 0.0))

    def test_an_entry_checked_again_at_the_send(self):
        a, rd, S, gw = self._make()
        S.set_mode("LIVE", confirm=True)
        S.arm("PLTR", True)
        S.sync = False
        held = threading.Event()
        real = S._live_enter

        def slow(*x):
            held.wait(2)
            real(*x)
        S._live_enter = slow
        self._mark("PLTR", "floor", self._bar(gw, 0), 99.5)
        self._step(rd, gw, 5)
        S.disarm_all()  # (the owner's Disarm All while the order thread starts)
        held.set()
        for th in [t for t in threading.enumerate() if t.name == "radar-semi-entry"]:
            th.join(5)
        self.assertFalse([c for c in gw.calls if c[0] == "enter"])
        self.assertTrue(any("בוטלה לפני השליחה" in x[2] for x in S.skips))

    # ---------- 1.593: shorts on a ceiling (the owner 18.12.2026) ----------
    def test_a_ceiling_enters_a_short_in_the_shadow_and_the_next_floor_closes_it(self):
        a, rd, S, gw = self._make()
        S.arm("PLTR", True)
        self._mark("PLTR", "ceiling", self._bar(gw, 0), 100.5)
        self._step(rd, gw, 5)
        p = S._sim()["PLTR"]
        self.assertEqual(p["side"], "short")
        self.assertEqual(p["qty"], 40)  # (floor($4,000 / the bid 99.98): a short sale at the bid)
        self.assertAlmostEqual(p["avg"], 99.98)
        self.assertAlmostEqual(p["stop"], 100.6)  # (the ceiling 100.5 + its tol 0.1)
        self.assertFalse([c for c in gw.calls if c[0] == "enter"])
        # (a second ceiling while short: never a second entry)
        self._mark("PLTR", "ceiling", self._bar(gw, 0) + 60, 100.4)
        self._step(rd, gw, 65)
        self.assertEqual(S._sim()["PLTR"]["qty"], 40)
        # (the next floor: bought back at the ask, the P&L a short's)
        gw.bid, gw.ask = 98.98, 99.02
        self._mark("PLTR", "floor", self._bar(gw, 0), 98.9)
        self._step(rd, gw, 5)
        self.assertNotIn("PLTR", S._sim())
        ex = [r for r in S.ledger() if r["event"] == "exit"][-1]
        self.assertEqual((ex["side"], ex["exit_reason"]), ("short", "floor"))
        self.assertAlmostEqual(float(ex["pnl"]), round((99.98 - 99.02) * 40, 2))
        self.assertNotIn("PLTR", S.armed)  # (single shot: disarmed; that floor never a long on the same mark)

    def test_a_long_closed_by_a_ceiling_never_flips_into_a_short_on_the_same_mark(self):
        a, rd, S, gw = self._make()
        S.set(single_shot=False)
        S.arm("PLTR", True)
        self._mark("PLTR", "floor", self._bar(gw, 0), 99.5)
        self._step(rd, gw, 5)
        self.assertEqual(S._sim()["PLTR"]["side"], "long")
        self._mark("PLTR", "ceiling", self._bar(gw, 0) + 60, 100.5)
        self._step(rd, gw, 65)
        self.assertNotIn("PLTR", S._sim())  # (out of the long)
        self._step(rd, gw, 5)
        self.assertNotIn("PLTR", S._sim())  # (and not into a short on that ceiling: the 5 minutes' wait)
        self.assertIn("PLTR", S.armed)

    def test_shorts_off_a_ceiling_does_nothing(self):
        a, rd, S, gw = self._make()
        S.set(shorts=False)
        S.arm("PLTR", True)
        self._mark("PLTR", "ceiling", self._bar(gw, 0), 100.5)
        self._step(rd, gw, 5)
        self.assertEqual(S._sim(), {})

    def test_200_only_longs_only_shorts_or_both_and_a_click_ignores_the_choice(self):
        """(1.600, the owner: "רק שורטים, רק לונגים, 2 הצדדים ... אם אני ארמד הוא נכנס רק למה שמסומן למעלה. כניסה שלי ידנית
        בלחיצה על האייקון מתעלמת ממה שמסומן למעלה")"""
        a, rd, S, gw = self._make()
        S.set(sides="short")
        self.assertEqual(S.settings()["sides"], "short")
        self.assertTrue(S.settings()["shorts"])
        with self.assertRaises(ValueError):
            S.set(sides="sideways")
        S.arm("PLTR", True)
        self._mark("PLTR", "floor", self._bar(gw, 0), 99.5)  # (shorts only: a floor enters nothing)
        self._step(rd, gw, 5)
        self.assertEqual(S._sim(), {})
        self._mark("PLTR", "ceiling", self._bar(gw, 0) + 60, 100.5)
        self._step(rd, gw, 65)
        self.assertEqual(S._sim()["PLTR"]["side"], "short")
        a, rd, S, gw = self._make()  # (longs only: a ceiling enters nothing, a floor a long)
        S.set(sides="long")
        self.assertFalse(S.settings()["shorts"])
        S.arm("PLTR", True)
        self._mark("PLTR", "ceiling", self._bar(gw, 0), 100.5)
        self._step(rd, gw, 5)
        self.assertEqual(S._sim(), {})
        self._mark("PLTR", "floor", self._bar(gw, 0) + 60, 99.5)
        self._step(rd, gw, 65)
        self.assertEqual(S._sim()["PLTR"]["side"], "long")
        a, rd, S, gw = self._make()  # (longs only, a click on a ceiling: entered all the same)
        S.set(sides="long")
        ts = self._bar(gw, 1)
        self._mark_at("PLTR", "ceiling", ts, 100.5, at=gw.now - 8)
        r = S.take("PLTR", ts, "ceiling", expect="SIM")
        self.assertEqual(r["side"], "short")
        a, rd, S, gw = self._make()  # (no choice stored yet: as "shorts" says)
        S.set(shorts=False)
        from polybot import radar_semi as RS
        self.assertEqual(RS.sides_of(S.settings()), ("floor",))
        S.set(shorts=True)
        self.assertEqual(RS.sides_of(S.settings()), ("floor", "ceiling"))

    def test_a_shadow_short_stopped_by_the_ask(self):
        a, rd, S, gw = self._make()
        S.arm("PLTR", True)
        self._mark("PLTR", "ceiling", self._bar(gw, 0), 100.5)
        self._step(rd, gw, 5)
        gw.bid, gw.ask = 100.62, 100.66
        self._step(rd, gw, 1)
        self.assertNotIn("PLTR", S._sim())
        ex = [r for r in S.ledger() if r["event"] == "exit"][-1]
        self.assertEqual(ex["exit_reason"], "stop")
        self.assertAlmostEqual(float(ex["price"]), 100.66)  # (bought back at the ask, past the stop)
        self.assertLess(float(ex["pnl"]), 0)

    def test_the_short_stop_and_limit(self):
        from polybot.radar_semi import short_limit, stop_of, limit_of
        self.assertEqual(short_limit(100.0), 99.85)  # (bid - 0.15%)
        self.assertEqual(short_limit(10.0), 9.97)  # (bid - 3c at least)
        self.assertEqual(limit_of("SELL", 100.0, 100.04), 99.85)
        self.assertEqual(limit_of("BUY", 100.0, 100.04), 100.19)
        self.assertEqual(stop_of(100.5, 0.1, 100.0, "short"), (100.6, 0.6))
        self.assertEqual(stop_of(100.05, 0.0, 100.0, "short")[0], 100.2)  # (held to 0.20% over the ask)
        self.assertEqual(stop_of(110.0, 0.0, 100.0, "short")[0], 103.0)  # (held to 3%)
        self.assertIsNone(stop_of(99.5, 0.1, 100.0, "short"))  # (the ask already over the ceiling + tol)

    def test_a_live_short_on_a_ceiling_then_out_on_the_floor(self):
        a, rd, S, gw = self._make()
        S.set_mode("LIVE", confirm=True)
        S.arm("PLTR", True)
        self._mark("PLTR", "ceiling", self._bar(gw, 0), 100.5)
        self._step(rd, gw, 5)
        enter = [c for c in gw.calls if c[0] == "enter"]
        self.assertEqual(len(enter), 1)
        parent, st = enter[0][1], enter[0][2]
        self.assertEqual(parent.action, "SELL")
        self.assertAlmostEqual(parent.lmtPrice, 99.83)  # (the bid 99.98 - 0.15%)
        self.assertEqual(st.orderType, "STP")
        self.assertEqual(st.action, "BUY")
        self.assertAlmostEqual(st.auxPrice, 100.6)  # (IBKR's own STP over the ceiling)
        row = rd.trade.open_row("PLTR")
        self.assertEqual(row["side"], "short")
        v = [x for x in S.view()["positions"] if x["sym"] == "PLTR"][0]
        self.assertEqual(v["side"], "short")
        self._mark("PLTR", "floor", self._bar(gw, 0) + 60, 99.0)
        self._step(rd, gw, 65)
        close = [c for c in gw.calls if c[0] == "close"]
        self.assertEqual(close[-1][1], "BUY")  # (bought back: never past zero)
        self.assertIsNone(rd.trade.open_row("PLTR"))

    def test_a_live_short_refused_when_ibkr_does_not_lend_it(self):
        a, rd, S, gw = self._make()
        S.set_mode("LIVE", confirm=True)
        gw.short_tick = 1.0
        S.arm("PLTR", True)
        self._mark("PLTR", "ceiling", self._bar(gw, 0), 100.5)
        self._step(rd, gw, 5)
        self.assertFalse([c for c in gw.calls if c[0] == "enter"])
        self.assertTrue(any("לא משאילה" in x[2] for x in S.skips))

    def test_a_live_short_reads_the_price_again_after_ibkrs_lending_answer(self):
        # (the chaos review: the stock bounced 0.3% during the wait: the stop over the ask before it would be under it now)
        a, rd, S, gw = self._make()
        S.set_mode("LIVE", confirm=True)
        real = gw.shortable

        def slow(sym):
            gw.bid, gw.ask = 100.28, 100.32
            rd.follow(gw.now)
            return real(sym)
        gw.shortable = slow
        S.arm("PLTR", True)
        self._mark("PLTR", "ceiling", self._bar(gw, 0), 100.05, tol=0.05)
        self._step(rd, gw, 5)
        self.assertFalse([c for c in gw.calls if c[0] == "enter"])
        self.assertTrue(any("מעל התקרה" in x[2] or "עבר את הסטופ" in x[2] for x in S.skips), S.skips)

    def test_a_sim_short_only_when_ibkr_would_lend_it_as_live(self):
        # (the chaos review: the shadow shorts only what LIVE could)
        a, rd, S, gw = self._make()
        gw.short_tick = 1.0
        S.arm("PLTR", True)
        self._mark("PLTR", "ceiling", self._bar(gw, 0), 100.5)
        self._step(rd, gw, 5)
        self.assertEqual(S._sim(), {})
        self.assertTrue(any("גם בצל" in x[2] for x in S.skips))

    def test_a_sim_short_with_no_lending_answer_enters_nothing(self):
        a, rd, S, gw = self._make()

        def down(sym):
            raise TimeoutError("no tick 236")
        gw.shortable = down
        S.arm("PLTR", True)
        self._mark("PLTR", "ceiling", self._bar(gw, 0), 100.5)
        self._step(rd, gw, 5)
        self.assertEqual(S._sim(), {})
        self.assertTrue(any("אין עדיין תשובה" in x[2] for x in S.skips))

    def test_the_ledger_migration_writes_a_whole_file_or_none(self):
        from polybot import radar_semi as RS
        a, rd, S, gw = self._make()
        old = [c for c in RS.CSV_COLS if c != "side"]
        with open(S.csv_path, "w", newline="", encoding="utf-8") as fh:
            fh.write(",".join(old) + "\n" + ",".join("1" if c == "ts" else "" for c in old) + "\n")
        S._write({"ts": 2, "side": "short"})
        self.assertFalse(os.path.exists(S.csv_path + ".tmp"))
        self.assertEqual([r["side"] for r in S.ledger()], ["long", "short"])

    # ---------- 1.593: arming within 30 seconds after a mark still enters on it (the owner, 18.12.2026) ----------
    def _mark_at(self, sym, side, ts, level, at, tol=0.1):
        self._mark(sym, side, ts, level, tol)
        self.extra[(sym, "1m")][-1]["at"] = at

    def test_arming_20_seconds_after_a_floor_enters_on_it(self):
        a, rd, S, gw = self._make()
        self._mark_at("PLTR", "floor", self._bar(gw, 1), 99.5, at=gw.now - 20)
        r = S.arm("PLTR", True)
        self.assertEqual(r["back"]["side"], "floor")
        self.assertAlmostEqual(r["back"]["ago"], 20.0)
        self._step(rd, gw, 1)  # (looked at, at once)
        p = S._sim()["PLTR"]
        self.assertEqual((p["qty"], p["side"]), (39, "long"))
        self.assertAlmostEqual(p["stop"], 99.4)  # (the usual conditions: floor - tol)

    def test_arming_40_seconds_after_a_floor_enters_nothing(self):
        a, rd, S, gw = self._make()
        self._mark_at("PLTR", "floor", self._bar(gw, 1), 99.5, at=gw.now - 40)
        self.assertNotIn("back", S.arm("PLTR", True))
        self._step(rd, gw, 5)
        self._step(rd, gw, 5)
        self.assertEqual(S._sim(), {})

    def test_a_ceiling_just_behind_is_a_short_only_when_shorts_are_on(self):
        a, rd, S, gw = self._make()
        S.set(shorts=False)
        self._mark_at("PLTR", "ceiling", self._bar(gw, 1), 100.5, at=gw.now - 10)
        self.assertNotIn("back", S.arm("PLTR", True))
        self._step(rd, gw, 5)
        self.assertEqual(S._sim(), {})
        S.arm("PLTR", False)
        S.set(shorts=True)
        self.assertEqual(S.arm("PLTR", True)["back"]["side"], "ceiling")
        self._step(rd, gw, 1)
        self.assertEqual(S._sim()["PLTR"]["side"], "short")

    def test_a_mark_just_behind_is_no_trigger_past_fresh_of_the_arming(self):
        a, rd, S, gw = self._make()
        self._mark_at("PLTR", "floor", self._bar(gw, 1), 99.5, at=gw.now - 5)
        S.arm("PLTR", True)
        S.last_look["PLTR"] = gw.now + 100  # (a stall: the first look only 20 seconds later)
        gw.now += 20
        S.last_look["PLTR"] = 0
        self._step(rd, gw, 0)
        self.assertEqual(S._sim(), {})
        self.assertTrue(any("מלפני הסימון" in x[2] for x in S.skips))

    def test_a_mark_just_behind_under_the_price_enters_nothing(self):
        a, rd, S, gw = self._make()
        self._mark_at("PLTR", "floor", self._bar(gw, 1), 100.5, at=gw.now - 10)  # (the price fell through it)
        S.arm("PLTR", True)
        self._step(rd, gw, 1)
        self.assertEqual(S._sim(), {})
        self.assertTrue(any("מתחת לרצפה" in x[2] for x in S.skips))

    def test_live_arming_just_after_a_floor_sends_the_usual_limit(self):
        a, rd, S, gw = self._make()
        S.set_mode("LIVE", confirm=True)
        self._mark_at("PLTR", "floor", self._bar(gw, 1), 99.5, at=gw.now - 15)
        S.arm("PLTR", True)
        self._step(rd, gw, 1)
        enter = [c for c in gw.calls if c[0] == "enter"]
        self.assertEqual(len(enter), 1)
        self.assertEqual((enter[0][1].action, enter[0][1].orderType), ("BUY", "LMT"))
        self.assertAlmostEqual(enter[0][1].lmtPrice, 100.17)
        self.assertAlmostEqual(enter[0][2].auxPrice, 99.4)

    # ---------- 1.598: a click on the flame / the blinking mark enters, not armed (the owner, 18.12.2026) ----------
    def test_198_a_click_within_30_seconds_enters_once_without_arming(self):
        a, rd, S, gw = self._make()
        ts = self._bar(gw, 1)
        self._mark_at("PLTR", "floor", ts, 99.5, at=gw.now - 12)
        r = S.take("PLTR", ts, "floor", expect="SIM")
        self.assertEqual((r["mode"], r["entered"], r["side"], r["qty"]), ("SIM", True, "long", 39))
        self.assertAlmostEqual(S._sim()["PLTR"]["stop"], 99.4)  # (the usual conditions: floor - tol)
        self.assertNotIn("PLTR", S.armed)  # (never armed by it)
        with self.assertRaisesRegex(ValueError, "לא פעמיים"):  # (a second click: nothing more)
            S.take("PLTR", ts, "floor", expect="SIM")
        self._step(rd, gw, 5)
        self.assertEqual(S._sim()["PLTR"]["qty"], 39)
        # (the chaos review: stopped out at once, the same mark still inside its 30 seconds: never a second time)
        S._sim_close("PLTR", S._sim()["PLTR"], 99.4, "stop", gw.now, S.settings())
        S.cool.pop("PLTR", None)
        with self.assertRaisesRegex(ValueError, "לא פעמיים"):
            S.take("PLTR", ts, "floor", expect="SIM")
        self.assertEqual(S._sim(), {})
        self.assertIn(["PLTR", ts, "floor"], S.view()["taken"])  # (the page hides its flame)
        with self.assertRaisesRegex(ValueError, "סימון לא מוכר"):
            S.take("PLTR", None, "floor", expect="SIM")

    def test_198_a_click_is_refused_late_on_another_mode_on_a_newer_mark_or_under_the_floor(self):
        a, rd, S, gw = self._make()
        ts = self._bar(gw, 2)
        self._mark_at("PLTR", "floor", ts, 99.5, at=gw.now - 31)
        with self.assertRaisesRegex(ValueError, "מאוחר מדי"):
            S.take("PLTR", ts, "floor", expect="SIM")
        a, rd, S, gw = self._make()
        self._mark_at("PLTR", "floor", ts, 99.5, at=gw.now - 5)
        with self.assertRaisesRegex(ValueError, "SIM / LIVE"):  # (the page showed LIVE: never a surprise)
            S.take("PLTR", ts, "floor", expect="LIVE")
        self._mark_at("PLTR", "ceiling", self._bar(gw, 1), 100.5, at=gw.now - 3)
        with self.assertRaisesRegex(ValueError, "חדש יותר"):
            S.take("PLTR", ts, "floor", expect="SIM")
        with self.assertRaisesRegex(ValueError, "לא בגרף"):
            S.take("PLTR", ts + 60 * 5, "floor", expect="SIM")
        a, rd, S, gw = self._make()
        self._mark_at("PLTR", "floor", self._bar(gw, 1), 100.5, at=gw.now - 5)  # (the price fell through it)
        with self.assertRaisesRegex(ValueError, "מתחת לרצפה"):
            S.take("PLTR", self._bar(gw, 1), "floor", expect="SIM")
        self.assertEqual(S._sim(), {})
        a, rd, S, gw = self._make()
        S.set(shorts=False)
        self._mark_at("PLTR", "ceiling", self._bar(gw, 1), 100.5, at=gw.now - 5)
        r = S.take("PLTR", self._bar(gw, 1), "ceiling", expect="SIM")  # (1.600, the owner: a click ignores the choice)
        self.assertEqual(r["side"], "short")

    def test_198_a_click_on_a_ceiling_shorts_a_stock_never_armed_once_ibkr_lends_it(self):
        a, rd, S, gw = self._make()
        ts = self._bar(gw, 1)
        self._mark_at("PLTR", "ceiling", ts, 100.5, at=gw.now - 8)
        self.assertNotIn("PLTR", S.lend)
        r = S.take("PLTR", ts, "ceiling", expect="SIM")
        self.assertEqual((r["side"], S._sim()["PLTR"]["side"]), ("short", "short"))
        a, rd, S, gw = self._make()
        gw.short_tick = 1.0
        self._mark_at("PLTR", "ceiling", ts, 100.5, at=gw.now - 8)
        with self.assertRaisesRegex(ValueError, "גם בצל"):
            S.take("PLTR", ts, "ceiling", expect="SIM")

    def test_198_a_live_click_sends_the_usual_limit_and_the_robot_manages_the_exit(self):
        a, rd, S, gw = self._make()
        S.set_mode("LIVE", confirm=True)
        ts = self._bar(gw, 1)
        self._mark_at("PLTR", "floor", ts, 99.5, at=gw.now - 10)
        r = S.take("PLTR", ts, "floor", expect="LIVE")
        self.assertEqual((r["mode"], r["sent"]), ("LIVE", True))
        enter = [c for c in gw.calls if c[0] == "enter"]
        self.assertEqual(len(enter), 1)
        self.assertEqual((enter[0][1].action, enter[0][1].orderType), ("BUY", "LMT"))
        self.assertAlmostEqual(enter[0][1].lmtPrice, 100.17)
        self.assertAlmostEqual(enter[0][2].auxPrice, 99.4)
        self.assertNotIn("PLTR", S.armed)
        self.assertEqual(S.taking, set())
        self.assertIn("PLTR", S._open_positions())  # (adopted: its ceiling closes it as any of the robot's)
        with self.assertRaisesRegex(ValueError, "לא פעמיים"):
            S.take("PLTR", ts, "floor", expect="LIVE")
        self.assertEqual(len([c for c in gw.calls if c[0] == "enter"]), 1)

    def test_198_an_armed_stock_clicked_is_never_entered_twice_on_that_mark(self):
        a, rd, S, gw = self._make()
        ts = self._bar(gw, 1)
        self._mark_at("PLTR", "floor", ts, 99.5, at=gw.now - 3)
        S.arm("PLTR", True)
        S.take("PLTR", ts, "floor", expect="SIM")
        S._sim_close("PLTR", S._sim()["PLTR"], 100.0, "manual", gw.now, S.settings())  # (closed at once by hand)
        S.cool.pop("PLTR", None)
        self._step(rd, gw, 5)
        self.assertEqual(S._sim(), {})  # (the robot doesn't take the clicked mark again)

    def test_198_a_live_entry_against_a_position_held_the_other_way_is_refused_and_said(self):
        """(the owner 18.12.2026, IONQ: armed after a short mark, a long of his own open: nothing happened, silently)"""
        a, rd, S, gw = self._make()
        S.set_mode("LIVE", confirm=True)
        gw.pos["PLTR"] = [300, 99.0]  # (his own long, not the robot's)
        ts = self._bar(gw, 1)
        self._mark_at("PLTR", "ceiling", ts, 100.5, at=gw.now - 6)
        with self.assertRaisesRegex(ValueError, "בכיוון הנגדי"):  # (the click: told at once; the robot's own entry: a toast)
            S.take("PLTR", ts, "ceiling", expect="LIVE")
        self.assertFalse([c for c in gw.calls if c[0] == "enter"])
        al = S.view()["alerts"]
        self.assertEqual(len(al), 1)
        self.assertIn("בכיוון הנגדי", al[0]["why"])
        self.assertIn("לונג", al[0]["why"])
        self.assertIn("300", al[0]["why"])
        # (the same way: still not beside a position the robot didn't open, said so)
        a, rd, S, gw = self._make()
        S.set_mode("LIVE", confirm=True)
        gw.pos["PLTR"] = [300, 99.0]
        self._mark_at("PLTR", "floor", ts, 99.5, at=gw.now - 6)
        with self.assertRaisesRegex(ValueError, "לא נכנסים לידה"):
            S.take("PLTR", ts, "floor", expect="LIVE")
        self.assertFalse([c for c in gw.calls if c[0] == "enter"])
        self.assertIn("לא נכנסים לידה", S.view()["alerts"][0]["why"])

    def test_the_radar_stamps_when_a_mark_locked_never_later_than_its_bar_allows(self):
        from polybot import radar as R
        a, rd, S, gw = self._make()
        bars = [[1000 + 60 * k, 1, 1, 1, 1, 1] for k in range(5)]
        orig = R.fcd.detect
        R.fcd.detect = lambda b, *x: [{"ts": 1060, "side": "floor", "level": 1, "i": 1}, {"ts": 1240, "side": "ceiling", "level": 1, "i": 4}]
        try:
            out = rd._lock("ZZ", "1m", "balanced", True, False, bars, True, now=1310)
        finally:
            R.fcd.detect = orig
        at = {s["side"]: s["at"] for s in out}
        self.assertEqual(at["floor"], 1060 + 60 + R.LOCK_GRACE)  # (history read late: its bar's lock time, never "now")
        self.assertEqual(at["ceiling"], 1310)  # (locked at this read)


    # ---------- the owner 18.12.2026: after "+$", the stop covers every share and the automatic exit closes them all ----------
    def test_a_live_short_added_to_then_the_floor_buys_back_every_share(self):
        a, rd, S, gw = self._make()
        S.set_mode("LIVE", confirm=True)
        S.arm("PLTR", True)
        self._mark("PLTR", "ceiling", self._bar(gw, 0), 100.5)
        self._step(rd, gw, 5)
        st = [c for c in gw.calls if c[0] == "enter"][0][2]
        n0 = rd.trade.open_row("PLTR")["qty"]
        r = S.add("PLTR")
        self.assertTrue(r["ok"])
        add = [c for c in gw.calls if c[0] == "add"][-1]
        self.assertEqual(add[1], "SELL")  # (a short strengthened: sold more, never bought)
        n = rd.trade.open_row("PLTR")["qty"]
        self.assertGreater(n, n0)
        self.assertEqual(gw.pos["PLTR"][0], -n)
        self.assertEqual(next(g for g in gw.legs["PLTR"] if g["id"] == st.orderId)["qty"], float(n))  # (the STP: every share)
        self._mark("PLTR", "floor", self._bar(gw, 0) + 60, 99.0)
        self._step(rd, gw, 65)
        close = [c for c in gw.calls if c[0] == "close"][-1]
        self.assertEqual(close[1:3], ("BUY", n))  # (the whole position, at once on the floor)
        self.assertEqual(gw.pos["PLTR"][0], 0)
        self.assertIsNone(rd.trade.open_row("PLTR"))

    def test_a_live_long_added_to_then_the_ceiling_sells_every_share(self):
        a, rd, S, gw = self._make()
        S.set_mode("LIVE", confirm=True)
        S.arm("PLTR", True)
        self._mark("PLTR", "floor", self._bar(gw, 0), 99.5)
        self._step(rd, gw, 5)
        S.add("PLTR")
        S.add("PLTR")
        n = rd.trade.open_row("PLTR")["qty"]
        self.assertEqual(n, 117)
        self._mark("PLTR", "ceiling", self._bar(gw, 0) + 60, 100.6)
        self._step(rd, gw, 65)
        close = [c for c in gw.calls if c[0] == "close"][-1]
        self.assertEqual(close[1:3], ("SELL", 117))
        self.assertEqual(gw.pos["PLTR"][0], 0)

    def test_a_sim_short_added_to_then_the_floor_closes_every_share(self):
        a, rd, S, gw = self._make()
        S.arm("PLTR", True)
        self._mark("PLTR", "ceiling", self._bar(gw, 0), 100.5)
        self._step(rd, gw, 5)
        q0 = S._sim()["PLTR"]["qty"]
        S.add("PLTR")
        q = S._sim()["PLTR"]["qty"]
        self.assertEqual(q, 2 * q0)
        self._mark("PLTR", "floor", self._bar(gw, 0) + 60, 99.0)
        self._step(rd, gw, 65)
        self.assertNotIn("PLTR", S._sim())
        last = S.ledger()[-1]
        self.assertEqual((last["event"], int(last["qty"]), last["side"], last["exit_reason"]), ("exit", q, "short", "floor"))

    def test_199_the_owners_buttons_never_wait_behind_the_loops_chart_reads(self):
        """(1.599, S5 of the speed team) The loop reads its charts with no lock of its own held: while a chart holds the
        radar's lock (a long read), the owner's stop drag on a SIM position answers at once; the look then goes on with
        the charts it read, and a floor seen then is still entered."""
        import threading
        import time as _t
        a, rd, S, gw = self._make()
        S.arm("PLTR", True)
        self._mark("PLTR", "floor", self._bar(gw, 0), 99.5)
        self._step(rd, gw, 5)
        self.assertIn("PLTR", S._sim())
        held, release = threading.Event(), threading.Event()

        def chart_reader():
            with rd.lock:
                held.set()
                release.wait(10)
        th = threading.Thread(target=chart_reader, daemon=True)
        th.start()
        self.assertTrue(held.wait(5))
        gw.now += 5
        looks = threading.Thread(target=S.tick, daemon=True)  # (the loop's look: waits for the radar's lock)
        looks.start()
        try:
            _t.sleep(0.2)
            t0 = _t.time()
            r = S.move("PLTR", "stop", 99.2)
            took = _t.time() - t0
        finally:
            release.set()
            th.join(5)
            looks.join(5)
        self.assertLess(took, 0.5)
        self.assertEqual(r["price"], 99.2)
        self.assertFalse(looks.is_alive())
        self.assertIsNone(getattr(S._pre, "charts", None))  # (the look's charts never outlive it)

    # ---------- 1.595: the lines on the grid's chart, the stop dragged by hand ----------
    def test_a_sim_stop_dragged_on_the_chart_moves_the_shadows_stop(self):
        a, rd, S, gw = self._make()
        S.arm("PLTR", True)
        self._mark("PLTR", "floor", self._bar(gw, 0), 99.5)
        self._step(rd, gw, 5)
        self.assertAlmostEqual(S._sim()["PLTR"]["stop"], 99.4)
        with self.assertRaises(ValueError):
            S.move("PLTR", "stop", 100.5)  # (over the bid: the wrong side)
        with self.assertRaises(ValueError):
            S.move("PLTR", "tp", 101.0)  # (SIM has no take-profit)
        with self.assertRaises(ValueError):
            S.move("PLTR", "stop", 99.0, expect="LIVE")  # (the page drew another position)
        r = S.move("PLTR", "stop", 99.123)
        self.assertEqual((r["price"], r["mode"]), (99.12, "SIM"))
        self.assertAlmostEqual(S._sim()["PLTR"]["stop"], 99.12)
        self.assertEqual(S.ledger()[-1]["event"], "stop_move")
        v = [x for x in S.view()["positions"] if x["sym"] == "PLTR"][0]
        self.assertAlmostEqual(v["stop"], 99.12)
        gw.bid, gw.ask = 99.10, 99.14  # (the moved stop is the one that works)
        self._step(rd, gw, 5)
        self.assertNotIn("PLTR", S._sim())
        self.assertEqual(S.ledger()[-1]["exit_reason"], "stop")

    def test_205_a_sim_trailing_stop_ratchets_on_the_bid_and_its_twin_is_written(self):
        """(1.605, the owner: "סטופ נגרר ב-SIM"; the team's design and the chaos review)"""
        from polybot.radar_semi import trail_step, quote_ok
        self.assertEqual(trail_step("long", 99.4, 100.98, 0.58, 99.98), (100.39, 100.98))
        self.assertEqual(trail_step("long", 100.39, 100.5, 0.58, 100.98), (100.39, 100.98))  # (never back)
        self.assertEqual(trail_step("short", 100.6, 99.0, 0.5, 99.5), (99.5, 99.0))
        self.assertFalse(quote_ok({"bid": 101.0, "ask": 100.9}))  # (crossed: never moves a stop)
        a, rd, S, gw = self._make()
        S.set(trail=True)
        S.arm("PLTR", True)
        self._mark("PLTR", "floor", self._bar(gw, 0), 99.5)
        self._step(rd, gw, 5)
        p = S._sim()["PLTR"]
        self.assertEqual((p["trail"], p["trail_pct"], p["stop"], p["stop0"], p["trail_ref"]), (True, 0.58, 99.4, 99.4, "bid"))
        S.set(trail=False)  # (frozen per position: this one keeps trailing)
        gw.bid, gw.ask = 100.98, 101.02
        self._step(rd, gw, 3)
        self.assertAlmostEqual(S._sim()["PLTR"]["stop"], 100.39)
        gw.bid, gw.ask = 102.0, 101.9  # (a crossed book: no step)
        self._step(rd, gw, 3)
        self.assertAlmostEqual(S._sim()["PLTR"]["stop"], 100.39)
        gw.bid, gw.ask = 100.5, 100.54  # (back down: the stop stays)
        self._step(rd, gw, 3)
        self.assertAlmostEqual(S._sim()["PLTR"]["stop"], 100.39)
        v = [x for x in S.view()["positions"] if x["sym"] == "PLTR"][0]
        self.assertEqual((v["stop_kind"], v["trail_pct"]), ("trail", 0.58))
        S.add("PLTR")  # (an add keeps the stop, its % and its best price)
        q = S._sim()["PLTR"]
        self.assertEqual((q["stop"], q["trail_pct"], q["mark"]), (100.39, 0.58, 100.98))
        gw.bid, gw.ask = 100.3, 100.34
        self._step(rd, gw, 3)
        self.assertNotIn("PLTR", S._sim())
        x = S.ledger()[-1]
        self.assertEqual((x["event"], x["exit_reason"], float(x["price"]), x["trail"], x["alt_kind"], x["dragged"]),
                         ("exit", "trail", 100.3, "1", "static", "0"))
        self.assertEqual(float(x["alt_px"]), 100.3)  # (the static twin, 99.4, never hit: out at the same moment)
        # (trail off: the position's stop static, its twin trails and is written when it would have been hit)
        a, rd, S, gw = self._make()
        S.arm("PLTR", True)
        self._mark("PLTR", "floor", self._bar(gw, 0), 99.5)
        self._step(rd, gw, 5)
        gw.bid, gw.ask = 100.98, 101.02
        self._step(rd, gw, 3)
        gw.bid, gw.ask = 100.3, 100.34
        self._step(rd, gw, 3)
        p = S._sim()["PLTR"]
        self.assertEqual((p["stop"], p["alt_stop"], p["alt_px"]), (99.4, 100.39, 100.3))
        S.close("PLTR")
        x = S.ledger()[-1]
        self.assertEqual((x["exit_reason"], x["trail"], x["alt_kind"], float(x["alt_px"])), ("manual", "0", "trail", 100.3))
        # (a drag on a trailing stop: the dragged price, its % from the bid; too close: refused, the bid named)
        a, rd, S, gw = self._make()
        S.set(trail=True)
        S.arm("PLTR", True)
        self._mark("PLTR", "floor", self._bar(gw, 0), 99.5)
        self._step(rd, gw, 5)
        gw.bid, gw.ask = 100.98, 101.02
        self._step(rd, gw, 3)
        with self.assertRaisesRegex(ValueError, "Bid 100.98"):
            S.move("PLTR", "stop", 100.95)
        self.assertAlmostEqual(S._sim()["PLTR"]["stop"], 100.39)
        S.move("PLTR", "stop", 100.0)  # (a loosening drag: allowed)
        p = S._sim()["PLTR"]
        self.assertEqual((p["stop"], p["trail_pct"], p["mark"], p["dragged"]), (100.0, 0.97, 100.98, True))
        gw.bid, gw.ask = 101.5, 101.54
        self._step(rd, gw, 3)
        self.assertAlmostEqual(S._sim()["PLTR"]["stop"], 100.51)  # (101.5 less 0.97%)

    def test_a_sim_short_stop_dragged_only_over_the_ask(self):
        a, rd, S, gw = self._make()
        S.arm("PLTR", True)
        self._mark("PLTR", "ceiling", self._bar(gw, 0), 100.5)
        self._step(rd, gw, 5)
        with self.assertRaises(ValueError):
            S.move("PLTR", "stop", 99.9)  # (under the ask)
        self.assertEqual(S.move("PLTR", "stop", 101.0)["price"], 101.0)

    def test_a_live_stop_dragged_on_the_chart_moves_ibkrs_order(self):
        a, rd, S, gw = self._make()
        S.set_mode("LIVE", confirm=True)
        S.arm("PLTR", True)
        self._mark("PLTR", "floor", self._bar(gw, 0), 99.5)
        self._step(rd, gw, 5)
        st = [c for c in gw.calls if c[0] == "enter"][0][2]
        r = S.move("PLTR", "stop", 98.9, expect="LIVE")
        self.assertTrue(r["ok"])
        self.assertEqual(gw.calls[-1][0], "modify")
        self.assertEqual(gw.calls[-1][1], st.orderId)
        self.assertAlmostEqual(gw.calls[-1][2]["auxPrice"], 98.9)
        v = [x for x in S.view()["positions"] if x["sym"] == "PLTR"][0]
        self.assertAlmostEqual(v["stop"], 98.9)
        self.assertEqual(S.ledger()[-1]["event"], "stop_move")

    def test_no_position_nothing_to_move(self):
        a, rd, S, gw = self._make()
        with self.assertRaises(ValueError):
            S.move("PLTR", "stop", 99.0)

    def test_a_marks_lock_time_is_when_its_bar_was_first_read_final_by_any_view(self):
        # (1.595: the page reads the chart with its preset at the bar's close; the robot's own view first reads it 60 s
        #  later at the Arm: the mark's "at" is still the page's, so the 30 seconds are counted from when it showed)
        from polybot import radar as R
        a, rd, S, gw = self._make()
        bars = [[1000 + 60 * k, 1, 1, 1, 1, 1] for k in range(5)]
        fa = rd._final_at.setdefault(("ZZ", "1m", False), {})
        fa[1240] = 1305  # (the page saw bar 1240 final 5 s after its close)
        orig = R.fcd.detect
        R.fcd.detect = lambda b, *x: [{"ts": 1240, "side": "floor", "level": 1, "i": 4}]
        try:
            out = rd._lock("ZZ", "1m", "strict", True, False, bars, True, now=1365, final_at=fa)
        finally:
            R.fcd.detect = orig
        self.assertEqual(out[0]["at"], 1305)

    def test_the_last_exits_with_their_pnl_percent_and_duration(self):
        # (1.596: the page's card at the end of a trade)
        a, rd, S, gw = self._make()
        S.arm("PLTR", True)
        self._mark("PLTR", "ceiling", self._bar(gw, 0), 100.5)
        self._step(rd, gw, 5)  # (a SIM short of 40 at the bid 99.98)
        gw.bid, gw.ask = 98.98, 99.02
        self._step(rd, gw, 125)
        S.close("PLTR")
        x = S.view()["exits"][0]
        self.assertEqual((x["sym"], x["mode"], x["side"], x["qty"], x["reason"]), ("PLTR", "SIM", "short", 40.0, "manual"))
        self.assertAlmostEqual(x["pnl"], (99.98 - 99.02) * 40, places=2)
        self.assertAlmostEqual(x["pct"], round((99.98 - 99.02) / 99.98 * 100, 2))
        self.assertEqual(x["secs"], 125)
        self.assertIs(S.exits(), S.exits())  # (read again only when the ledger changed)

    def test_an_old_ledger_gets_the_side_column(self):
        a, rd, S, gw = self._make()
        old = ("ts", "time_ny", "mode", "sym", "event", "qty", "price", "total_qty", "avg", "trigger_tf", "preset",
               "floor_level", "stop_px", "adds_count", "exit_reason", "commission", "pnl", "note")
        with open(S.csv_path, "w", newline="", encoding="utf-8") as fh:
            w = csv.writer(fh)
            w.writerow(old)
            w.writerow(["1", "x", "SIM", "PLTR", "entry"] + [""] * 13)
        S.arm("PLTR", True)
        self._mark("PLTR", "ceiling", self._bar(gw, 0), 100.5)
        self._step(rd, gw, 5)
        L = S.ledger()
        self.assertEqual([r["side"] for r in L], ["long", "short"])

    def test_211_quality_only_enters_only_on_a_quality_mark_sim_and_live(self):
        # (1.611, the owner: "צ'ק בוקס - לא משנה אם לייב או סים - שאם הוא מסומן הוא נכנס רק לאיתותים האיכותיים")
        a, rd, S, gw = self._make()
        self.assertFalse(S.settings()["quality_only"])  # (off by default)
        with self.assertRaises(ValueError):
            S.set(quality_min=70)
        S.set(quality_only=True, quality_min=60)
        S.arm("PLTR", True)
        self._mark("PLTR", "floor", self._bar(gw, 0), 99.5)
        self.extra[("PLTR", "1m")][-1]["q"] = {"s": 45, "c": 2, "t": "T2"}  # (red: under 60)
        self._step(rd, gw, 5)
        self.assertEqual(S._sim(), {})
        self.assertTrue(any("מתחת לסף 60%" in x[2] for x in S.skips))
        # (a mark not scored yet: no entry, looked at again while fresh; scored 70 a moment later: entered)
        self._mark("PLTR", "floor", self._bar(gw, 0) + 60, 99.5)
        self._step(rd, gw, 60)
        self.assertEqual(S._sim(), {})
        self.extra[("PLTR", "1m")][-1]["q"] = {"s": 70, "c": 4, "t": "T3"}
        self._step(rd, gw, 5)
        self.assertIn("PLTR", S._sim())
        # (85%+: a 70 is not enough; LIVE alike, no order sent)
        a, rd, S, gw = self._make()
        S.set_mode("LIVE", confirm=True)
        S.set(quality_only=True, quality_min=85)
        S.arm("PLTR", True)
        self._mark("PLTR", "floor", self._bar(gw, 0), 99.5)
        self.extra[("PLTR", "1m")][-1]["q"] = {"s": 70, "c": 4, "t": "T3"}
        self._step(rd, gw, 5)
        self.assertFalse([c for c in gw.calls if c[0] == "enter"])
        self.assertTrue(any("מתחת לסף 85%" in x[2] for x in S.skips))
        self._mark("PLTR", "floor", self._bar(gw, 0) + 60, 99.5)
        self.extra[("PLTR", "1m")][-1]["q"] = {"s": 88, "c": 5, "t": "T4"}
        self._step(rd, gw, 60)
        self.assertEqual(len([c for c in gw.calls if c[0] == "enter"]), 1)

    def test_212_a_sim_take_profit_at_3_percent(self):
        # (1.612, the owner: "תשים תמיד טייק פרופיט של 3 אחוז ... גם בסים וגם בלייב")
        a, rd, S, gw = self._make()
        self.assertTrue(S.settings()["tp_on"])
        self.assertEqual(S.settings()["tp_pct"], 3.0)
        with self.assertRaises(ValueError):
            S.set(tp_pct=40)
        S.arm("PLTR", True)
        self._mark("PLTR", "floor", self._bar(gw, 0), 99.5)
        self._step(rd, gw, 5)
        p = S._sim()["PLTR"]
        self.assertEqual(p["tp"], 103.02)  # (the ask 100.02 + 3%)
        self.assertEqual([x["tp"] for x in S.view()["positions"] if x["sym"] == "PLTR"], [103.02])
        gw.bid, gw.ask = 103.0, 103.04  # (not yet)
        self._step(rd, gw, 3)
        self.assertIn("PLTR", S._sim())
        gw.bid, gw.ask = 103.1, 103.14
        self._step(rd, gw, 3)
        self.assertNotIn("PLTR", S._sim())
        x = S.ledger()[-1]
        self.assertEqual((x["event"], x["exit_reason"], float(x["price"])), ("exit", "tp", 103.02))
        # (off: no take-profit)
        a, rd, S, gw = self._make()
        S.set(tp_on=False)
        S.arm("PLTR", True)
        self._mark("PLTR", "floor", self._bar(gw, 0), 99.5)
        self._step(rd, gw, 5)
        self.assertIsNone(S._sim()["PLTR"]["tp"])
        gw.bid, gw.ask = 110.0, 110.04
        self._step(rd, gw, 3)
        self.assertIn("PLTR", S._sim())

    def test_212_a_sim_short_take_profit_under_its_entry(self):
        a, rd, S, gw = self._make()
        S.lend["PLTR"] = (gw.now, {"tick": 3.0, "shares": 100000})
        S.arm("PLTR", True)
        self._mark("PLTR", "ceiling", self._bar(gw, 0), 100.5)
        self._step(rd, gw, 5)
        p = S._sim().get("PLTR")
        if p is None:
            self.skipTest("the shadow's short needs IBKR's lending answer here")
        self.assertEqual(p["tp"], round(p["avg"] * 0.97, 2))
        gw.bid, gw.ask = p["tp"] - 0.1, p["tp"] - 0.06
        self._step(rd, gw, 3)
        self.assertNotIn("PLTR", S._sim())
        self.assertEqual(S.ledger()[-1]["exit_reason"], "tp")

    def test_212_every_position_closed_before_the_close_sim_and_live(self):
        # (1.612, the owner: "סגירה אוטומטית של כל הפוזיציות לפני סוף היום. גם בסים וגם בלייב")
        a, rd, S, gw = self._make(15, 50)
        S.arm("PLTR", True)
        self._mark("PLTR", "floor", self._bar(gw, 0), 99.5)
        self._step(rd, gw, 5)
        self.assertIn("PLTR", S._sim())
        self._step(rd, gw, 240)  # (15:54:40: still held)
        self.assertIn("PLTR", S._sim())
        self._step(rd, gw, 30)  # (15:55:10)
        self.assertNotIn("PLTR", S._sim())
        self.assertEqual(S.ledger()[-1]["exit_reason"], "eod")
        self.assertEqual(S.armed, {})
        # (LIVE: the atomic close through the trading mode)
        a, rd, S, gw = self._make(15, 50)
        S.set_mode("LIVE", confirm=True)
        S.arm("PLTR", True)
        self._mark("PLTR", "floor", self._bar(gw, 0), 99.5)
        self._step(rd, gw, 5)
        self.assertIsNotNone(rd.trade.open_row("PLTR"))
        self._step(rd, gw, 270)
        self.assertTrue([c for c in gw.calls if c[0] == "close"])
        self.assertIsNone(rd.trade.open_row("PLTR"))
        # (earlier when asked: 10 minutes; no arming from then)
        a, rd, S, gw = self._make(15, 50)
        S.set(eod_min=10)
        with self.assertRaises(ValueError):
            S.arm("PLTR", True)
        with self.assertRaises(ValueError):
            S.set(eod_min=45)
        # (off: held past 15:55, as before)
        a, rd, S, gw = self._make(15, 50)
        S.set(eod_close=False)
        S.arm("PLTR", True)
        self._mark("PLTR", "floor", self._bar(gw, 0), 99.5)
        self._step(rd, gw, 5)
        self._step(rd, gw, 300)
        self.assertIn("PLTR", S._sim())

    def test_212_a_live_entry_trails_at_ibkr_and_carries_the_take_profit(self):
        # (1.612, the owner: "סטופ נגרר גם בסים וגם בלייב")
        a, rd, S, gw = self._make()
        S.set_mode("LIVE", confirm=True)
        S.set(trail=True)
        S.arm("PLTR", True)
        self._mark("PLTR", "floor", self._bar(gw, 0), 99.5)
        self._step(rd, gw, 5)
        enter = [c for c in gw.calls if c[0] == "enter"]
        self.assertEqual(len(enter), 1)
        st, tp = enter[0][2], enter[0][3]
        self.assertEqual(st.orderType, "TRAIL")
        self.assertAlmostEqual(st.trailingPercent, 0.58)  # (the floor's own stop %, as the SIM trail)
        self.assertIsNotNone(tp)
        self.assertGreater(tp.lmtPrice, 102.9)
        row = rd.trade.open_row("PLTR")
        self.assertEqual(row["stop_kind"], "trail")
        g = next(x for x in gw.legs["PLTR"] if x["type"] == "LMT")
        g["status"], g["filled"] = "Filled", 39.0
        gw._fill("PLTR", g["id"], "SLD", 39, tp.lmtPrice)
        self._step(rd, gw, 6)
        self._step(rd, gw, 6)
        self.assertIsNone(rd.trade.open_row("PLTR"))
        x = S.ledger()[-1]
        self.assertEqual((x["mode"], x["event"], x["exit_reason"]), ("LIVE", "exit", "tp"))
        # (the review: a trailing entry still refused when the price is already under the floor, as the static one)
        a, rd, S, gw = self._make()
        S.set_mode("LIVE", confirm=True)
        S.set(trail=True)
        S.arm("PLTR", True)
        self._mark("PLTR", "floor", self._bar(gw, 0), 100.5)  # (the bid 99.98 under it)
        self._step(rd, gw, 5)
        self.assertFalse([c for c in gw.calls if c[0] == "enter"])
        self.assertIsNone(rd.trade.open_row("PLTR"))
        # (static stays the default: IBKR's STP under the floor)
        a, rd, S, gw = self._make()
        S.set_mode("LIVE", confirm=True)
        S.arm("PLTR", True)
        self._mark("PLTR", "floor", self._bar(gw, 0), 99.5)
        self._step(rd, gw, 5)
        enter = [c for c in gw.calls if c[0] == "enter"]
        self.assertEqual(enter[0][2].orderType, "STP")
        self.assertAlmostEqual(enter[0][2].auxPrice, 99.4)

    def test_212_a_live_result_is_net_of_ibkrs_commissions_as_ibkr_shows_it(self):
        # (1.612, the owner: "יש הבדל בין הP&L במערכת שלי - שהיא הנכונה - לבין אטלס ... שזה יהיה בול אותו הדבר")
        from polybot import radar_trade as RT
        a, rd, S, gw = self._make()
        gw.fee = 1.25
        S.set_mode("LIVE", confirm=True)
        S.arm("PLTR", True)
        self._mark("PLTR", "floor", self._bar(gw, 0), 99.5)
        self._step(rd, gw, 5)
        row = rd.trade.open_row("PLTR")
        self.assertEqual(RT.fees_of(row), 1.25)  # (the entry's commission)
        v = [x for x in S.view()["positions"] if x["sym"] == "PLTR"][0]
        gross = round((v["bid"] - row["avg"]) * row["qty"], 2)
        self.assertAlmostEqual(v["pnl"], round(gross - 1.25, 2))  # (open: less the commission paid)
        st = next(g for g in gw.legs["PLTR"] if g["type"] == "STP")
        st["status"], st["filled"] = "Filled", 39.0
        gw._fill("PLTR", st["id"], "SLD", 39, 99.4)
        gw.fee_late = {x["exec"] for x in gw.radar_book("PLTR")["fills"] if x["side"] == "SLD"}  # (its report not yet)
        self._step(rd, gw, 6)
        self._step(rd, gw, 6)
        r = rd.trade._rows("WHERE sym = 'PLTR'")[0]
        self.assertEqual(r["status"], "closed")
        self.assertFalse([x for x in S.ledger() if x["event"] == "exit"])  # (the exit waits for its commission)
        gw.fee_late = set()  # (IBKR's report came)
        self._step(rd, gw, 6)
        self._step(rd, gw, 6)
        r = rd.trade._rows("WHERE sym = 'PLTR'")[0]
        gross = round((99.4 - r["avg"]) * 39, 2)
        self.assertAlmostEqual(r["pnl"], round(gross - 2.5, 2))
        x = [x for x in S.ledger() if x["event"] == "exit"][-1]
        self.assertAlmostEqual(float(x["pnl"]), round(gross - 2.5, 2))
        self.assertAlmostEqual(float(x["commission"]), 2.5)
        self.assertAlmostEqual(S.day_pnl(gw.now, "LIVE"), round(gross - 2.5, 2))

    def test_213_a_manual_trading_mode_position_closed_at_the_end_of_the_day_too(self):
        # (1.613, the owner: "לא תשאיר ככה", to "positions opened by hand in the trading mode are not closed")
        a, rd, S, gw = self._make(15, 50)
        rd.trade.enter("PLTR", "long", {"mode": "usd", "value": 2000}, stop_kind="static", stop_pct=2.0)
        self.assertIsNotNone(rd.trade.open_row("PLTR"))
        self.assertNotIn(rd.trade.open_row("PLTR")["id"], S._live_ids())  # (the trading mode's, not Semi's)
        self._step(rd, gw, 240)  # (15:54: still held)
        self.assertFalse([c for c in gw.calls if c[0] == "close"])
        self._step(rd, gw, 30)  # (15:55:10: closed by the trading mode's own close)
        self.assertTrue([c for c in gw.calls if c[0] == "close"])
        self.assertIsNone(rd.trade.open_row("PLTR"))
        self.assertEqual(S.busy, {})
        # (the sub-option off: the manual position held, Semi's still closed)
        a, rd, S, gw = self._make(15, 50)
        S.set(eod_manual=False)
        rd.trade.enter("PLTR", "long", {"mode": "usd", "value": 2000}, stop_kind="static", stop_pct=2.0)
        self._step(rd, gw, 300)
        self.assertFalse([c for c in gw.calls if c[0] == "close"])
        self.assertIsNotNone(rd.trade.open_row("PLTR"))
        # (the end-of-day close off: the manual one held too)
        a, rd, S, gw = self._make(15, 50)
        S.set(eod_close=False)
        rd.trade.enter("PLTR", "long", {"mode": "usd", "value": 2000}, stop_kind="static", stop_pct=2.0)
        self._step(rd, gw, 300)
        self.assertIsNotNone(rd.trade.open_row("PLTR"))

    def test_213_a_failed_manual_close_said_and_tried_again(self):
        a, rd, S, gw = self._make(15, 50)
        rd.trade.enter("PLTR", "long", {"mode": "usd", "value": 2000}, stop_kind="static", stop_pct=2.0)
        orig, n = gw.radar_close, [0]

        def refuse(*args, **kw):
            n[0] += 1
            if n[0] == 1:
                from polybot.ibkr import OrderRefused
                raise OrderRefused("IBKR said no")  # (refused: nothing sent, so tried again)
            return orig(*args, **kw)
        gw.radar_close = refuse
        self._step(rd, gw, 272)
        self.assertEqual(n[0], 1)
        self.assertIsNotNone(rd.trade.open_row("PLTR"))
        self.assertTrue([x for x in S.alerts if x["sym"] == "PLTR" and "מצב מסחר" in x["why"] and "נכשלה" in x["why"]])
        self.assertEqual(S.busy, {})
        self._step(rd, gw, 12)  # (tried again after EOD_RETRY)
        self.assertEqual(n[0], 2)
        self.assertIsNone(rd.trade.open_row("PLTR"))

    def test_213_the_closes_one_at_a_time_never_a_false_failure(self):
        # (1.613, the chaos review: the trading mode sends one radar order at a time)
        a, rd, S, gw = self._make(15, 50)
        rd.trade.enter("PLTR", "long", {"mode": "usd", "value": 2000}, stop_kind="static", stop_pct=2.0)
        self._step(rd, gw, 268)  # (15:54:28)
        rd.trade._busy["XYZ"] = "entry"  # (another radar order on its way)
        self._step(rd, gw, 4)  # (15:55:..: in the window, but waits)
        self.assertFalse([c for c in gw.calls if c[0] == "close"])
        self.assertFalse(S.alerts)
        rd.trade._busy.clear()
        self._step(rd, gw, 2)
        self.assertTrue([c for c in gw.calls if c[0] == "close"])
        self.assertIsNone(rd.trade.open_row("PLTR"))
        self.assertTrue([x for x in S.alerts if x.get("ok") and x["sym"] == "PLTR"])  # (said when sent)
        self.assertFalse([x for x in S.alerts if not x.get("ok")])
        # (a refusal of "another order on its way" at the send: tried at the next look, unsaid)
        a, rd, S, gw = self._make(15, 50)
        rd.trade.enter("PLTR", "long", {"mode": "usd", "value": 2000}, stop_kind="static", stop_pct=2.0)
        orig, n = rd.trade.close, [0]

        def other(sym, **kw):
            n[0] += 1
            if n[0] == 1:
                from polybot import radar_trade as RT
                raise ValueError(f"{RT.BUSY_OTHER}: לחכות לתשובה")
            return orig(sym, **kw)
        rd.trade.close = other
        self._step(rd, gw, 272)
        self.assertEqual(n[0], 1)
        self.assertFalse([x for x in S.alerts if not x.get("ok")])
        self._step(rd, gw, 2)
        self.assertEqual(n[0], 2)
        self.assertIsNone(rd.trade.open_row("PLTR"))

    def test_213_a_manual_entry_inside_the_window_is_the_owners(self):
        # (1.613, the chaos review: opened by hand after the closes began: on purpose, not closed within seconds)
        a, rd, S, gw = self._make(15, 50)
        self._step(rd, gw, 280)  # (15:55:..)
        rd.trade.enter("PLTR", "long", {"mode": "usd", "value": 2000}, stop_kind="static", stop_pct=2.0)
        self._step(rd, gw, 30)
        self.assertFalse([c for c in gw.calls if c[0] == "close"])
        self.assertIsNotNone(rd.trade.open_row("PLTR"))

    def test_213_the_ones_still_held_said_before_the_close(self):
        a, rd, S, gw = self._make(15, 50)
        S.set(eod_manual=False)
        rd.trade.enter("PLTR", "long", {"mode": "usd", "value": 2000}, stop_kind="static", stop_pct=2.0)
        self._step(rd, gw, 560)  # (15:59:20: not Semi's, not closed: none said)
        self.assertFalse(S.alerts)
        a, rd, S, gw = self._make(15, 50)
        S.set_mode("LIVE", confirm=True)
        S.arm("PLTR", True)
        self._mark("PLTR", "floor", self._bar(gw, 0), 99.5)
        self._step(rd, gw, 5)
        self.assertIsNotNone(rd.trade.open_row("PLTR"))
        gw.radar_close = lambda *a, **k: (_ for _ in ()).throw(__import__("polybot.ibkr", fromlist=["x"]).OrderRefused("no"))
        for _ in range(28):
            self._step(rd, gw, 20)
        last = [x for x in S.alerts if "עדיין פתוחות" in x["why"]]
        self.assertEqual(len(last), 1)
        self.assertIn("PLTR", last[0]["why"])

    def test_213_the_exit_card_and_the_ledger_net_of_commissions_read_late(self):
        # (1.613, the owner: "לא תשאיר ככה", to "the cards shown before 1.612 keep the old amount")
        a, rd, S, gw = self._make()
        S.set_mode("LIVE", confirm=True)
        S.arm("PLTR", True)
        self._mark("PLTR", "floor", self._bar(gw, 0), 99.5)
        self._step(rd, gw, 5)
        st = next(g for g in gw.legs["PLTR"] if g["type"] == "STP")
        st["status"], st["filled"] = "Filled", 39.0
        gw._fill("PLTR", st["id"], "SLD", 39, 99.4)
        self._step(rd, gw, 6)
        self._step(rd, gw, 6)
        r = rd.trade._rows("WHERE sym = 'PLTR'")[0]
        gross = round((99.4 - r["avg"]) * 39, 2)
        x = S.exits()[0]
        self.assertAlmostEqual(x["pnl"], gross)  # (no commission in the fake: as written)
        # (an exit written before 1.612, gross; IBKR's commissions read later onto the trade)
        rd.trade._update(r["id"], pnl=round(gross - 4.0, 2),
                         events=(r.get("events") or []) + [{"kind": "fee", "exec": "x1", "usd": 2.0, "t": 0},
                                                           {"kind": "fee", "exec": "x2", "usd": 2.0, "t": 0}])
        x = S.exits()[0]
        self.assertAlmostEqual(x["pnl"], round(gross - 4.0, 2))
        self.assertAlmostEqual(x["fees"], 4.0)
        self.assertAlmostEqual(x["pct"], round((gross - 4.0) / (x["avg"] * x["qty"]) * 100, 2))
        e = [y for y in S.ledger(net=True) if y["event"] == "exit"][-1]
        self.assertAlmostEqual(float(e["pnl"]), round(gross - 4.0, 2))
        self.assertAlmostEqual(float(e["commission"]), 4.0)
        # (a SIM exit untouched)
        self.assertFalse([y for y in S.exits() if y["mode"] == "SIM" and y.get("fees")])

    def test_212_a_fill_fee_only_from_its_own_commission_report(self):
        from types import SimpleNamespace as N
        from polybot.ibkr import fill_fee
        e = N(execId="0001.01")
        self.assertEqual(fill_fee(N(execution=e, commissionReport=N(execId="0001.01", commission=1.0051))), 1.0051)
        self.assertIsNone(fill_fee(N(execution=e, commissionReport=N(execId="", commission=0.0))))  # (not come yet)
        self.assertIsNone(fill_fee(N(execution=e, commissionReport=N(execId="0001.01", commission=1.7976931348623157e308))))

    def test_fairbot_untouched(self):
        # (FairBot's freeze (its sha pinned here) ended with the 18.12 review: the semi mode never reaches it)
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        with open(os.path.join(root, "polybot", "radar_semi.py"), encoding="utf-8") as f:
            self.assertNotIn("fairbot", f.read())


if __name__ == "__main__":
    unittest.main()
