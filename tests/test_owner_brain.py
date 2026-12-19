"""1.605: the owner brain (the owner & advisor's spec of 18.12.2026, Part 2), the radar and its semi-automatic mode mocked
as in RadarSemiTest: ARM with its UNARMED_PEER rows, the two entry sources, the trade's life (HOLD_TICK, MANUAL_ADD,
DRAG_SL, MANUAL_CLOSE) linked to its realized P&L, causal features, the export; and fairbot.py untouched."""
import csv
import io
import json
import os
import random
import zipfile

import tests.test_radar_semi as TS

# (1.605, the spec: fairbot.py not changed in this release; a later release that changes it on purpose sets the new hash)


def walk(t_from, t_to, px, seed):
    r = random.Random(seed)
    out = []
    for t in range(int(t_from) // 60 * 60, int(t_to), 60):
        o = px
        c = max(1.0, o * (1 + r.gauss(0, 0.002)))
        out.append((t, o, max(o, c) * 1.001, min(o, c) * 0.999, c, float(r.randint(500, 5000))))
        px = c
    return out


class OwnerBrainTest(TS.unittest.TestCase):
    # (RadarSemiTest's mocks, its tests not run twice)
    setUp, _make, _mark, _step, _bar = (TS.RadarSemiTest.setUp, TS.RadarSemiTest._make, TS.RadarSemiTest._mark,
                                        TS.RadarSemiTest._step, TS.RadarSemiTest._bar)

    def _brain(self, h=12, m=0):
        from polybot import owner_brain as OB
        a, rd, S, gw = self._make(h, m)
        day0 = TS.TP.RadarTradeTest._now(9, 30, 0)
        prev = day0 - 86400
        self.bars = {}
        for k, s in enumerate(("PLTR", "TQQQ", "SNDK", "INTC", "QQQ", "SPY")):
            b = walk(prev, prev + 390 * 60, 100.0, k) + walk(day0, gw.now - 60, 100.0, 10 + k)
            self.bars[s] = b
            rd._hist[(s, "1m", "ibkr")] = (gw.now, list(b))
        B = OB.OwnerBrain(a, clock=lambda: gw.now)
        B.sync = True
        rd.brain = B
        return a, rd, S, gw, B

    def _rows(self, B, et=None):
        return [r for r in B.rows() if et is None or r["event_type"] == et]

    def test_arm_on_one_of_four_writes_three_unarmed_peers_in_its_decision_group(self):
        a, rd, S, gw, B = self._brain()
        S.arm("PLTR", True)
        B.arm("PLTR", True)
        arm, peers = self._rows(B, "ARM"), self._rows(B, "UNARMED_PEER")
        self.assertEqual([r["sym"] for r in arm], ["PLTR"])
        self.assertEqual(sorted(r["sym"] for r in peers), ["INTC", "SNDK", "TQQQ"])
        grp = arm[0]["decision_group_id"]
        self.assertTrue(grp)
        self.assertEqual({r["decision_group_id"] for r in peers}, {grp})
        self.assertEqual({r["ts"] for r in arm + peers}, {arm[0]["ts"]})
        for r in arm + peers:  # (the snapshot made: the stock's own bars and QQQ's)
            self.assertIsNotNone(r["f_ret_5m"])
            self.assertIsNotNone(r["f_qqq_ret_5m"])
            self.assertIsNotNone(r["f_minutes_since_open"])
        # (a second arming while PLTR is armed: PLTR is no peer of it)
        S.arm("TQQQ", True)
        B.arm("TQQQ", True)
        grp2 = self._rows(B, "ARM")[-1]["decision_group_id"]
        self.assertNotEqual(grp2, grp)
        self.assertEqual(sorted(r["sym"] for r in self._rows(B, "UNARMED_PEER") if r["decision_group_id"] == grp2),
                         ["INTC", "SNDK"])
        B.arm("TQQQ", False)
        self.assertEqual([r["sym"] for r in self._rows(B, "DISARM")], ["TQQQ"])

    def test_the_features_use_only_bars_closed_by_the_event(self):
        from polybot import owner_brain as OB
        a, rd, S, gw, B = self._brain()
        t = gw.now
        b1 = self.bars["PLTR"]
        close_ts = int(t) // 60 * 60
        self.assertEqual(b1[-1][0], close_ts - 60)  # (the last bar closed by the event's minute)
        later = walk(close_ts, t + 3600, b1[-1][4] * 1.05, 99)  # (from the minute still forming: the next hour, a rally)
        q = {"bid": 100.0, "ask": 100.02, "bid_size": None, "ask_size": None}
        f0 = OB.features(b1, close_ts, q, {}, ts=t)[0]
        f1 = OB.features(b1 + later, close_ts, q, {}, ts=t)[0]
        self.assertEqual(f0, f1)
        # (the same through the brain: an event, then the future's bars, then the same event again)
        B.record("ARM", "PLTR", t)
        rd._hist[("PLTR", "1m", "ibkr")] = (t, b1 + later)
        B.record("ARM", "PLTR", t)
        x, y = [{k: v for k, v in r.items() if k.startswith("f_")} for r in self._rows(B, "ARM")]
        self.assertEqual(x, y)
        # (a bar still forming at the event's minute is never in it)
        forming = (close_ts, 1.0, 999.0, 0.5, 999.0, 1e9)
        self.assertEqual(OB.features(b1 + [forming], close_ts, q, {}, ts=t)[0], f0)

    def test_armed_floor_entry_its_life_and_its_realized_pnl(self):
        a, rd, S, gw, B = self._brain()
        S.arm("PLTR", True)
        B.arm("PLTR", True)
        self._mark("PLTR", "floor", self._bar(gw, 0), 99.5)
        self._step(rd, gw, 5)
        self.assertIn("PLTR", S._sim())
        e = self._rows(B, "ENTRY_ARMED_FLOOR")
        self.assertEqual(len(e), 1)
        ref = e[0]["trade_ref"]
        self.assertTrue(ref.startswith("sim:PLTR:"))
        self.assertEqual((e[0]["entry_source"], e[0]["mode"], e[0]["direction"]), ("ARMED_FLOOR", "SIM", "LONG"))
        self.assertFalse(self._rows(B, "ENTRY_MANUAL_ICON"))
        # (HOLD_TICK: a full 3 minutes after the position is first seen, then every 3)
        B.tick(gw.now)
        self.assertFalse(self._rows(B, "HOLD_TICK"))
        gw.now += 181
        rd.follow(gw.now)
        B.tick(gw.now)
        h = self._rows(B, "HOLD_TICK")
        self.assertEqual(len(h), 1)
        self.assertEqual(h[0]["trade_ref"], ref)
        self.assertGreater(h[0]["time_in_trade_sec"], 180)
        self.assertIsNotNone(h[0]["unrealized_pnl_usd"])
        # (MANUAL_ADD, DRAG_SL, MANUAL_CLOSE: each on the same trade)
        B.act("MANUAL_ADD", "PLTR")
        S.add("PLTR")
        B.act("DRAG_SL", "PLTR", old_px=99.4, new_px=99.7)
        S.move("PLTR", "stop", 99.7)
        gw.bid, gw.ask = 100.98, 101.02
        rd.follow(gw.now)
        B.act("MANUAL_CLOSE", "PLTR", exit_reason="manual")
        S.close("PLTR")
        for et in ("MANUAL_ADD", "DRAG_SL", "MANUAL_CLOSE"):
            got = self._rows(B, et)
            self.assertEqual(len(got), 1, et)
            self.assertEqual(got[0]["trade_ref"], ref, et)
        self.assertEqual(self._rows(B, "MANUAL_ADD")[0]["adds_so_far"], 0)
        self.assertNotIn("PLTR", S._sim())
        # (graded: the entry carries the trade's realized P&L, as the ledger wrote it)
        with open(S.csv_path, encoding="utf-8") as f:
            ex = [r for r in csv.DictReader(f) if r["event"] == "exit"]
        B.grade(gw.now + 120)
        g = self._rows(B, "ENTRY_ARMED_FLOOR")[0]
        self.assertAlmostEqual(float(g["o_pnl_usd"]), float(ex[-1]["pnl"]))
        self.assertGreater(float(g["o_pnl_usd"]), 0)
        self.assertEqual(g["o_win"], 1)
        self.assertEqual(g["o_exit_reason"], ex[-1]["exit_reason"])
        self.assertIsNotNone(g["o_hold_sec"])

    def test_manual_icon_entries_the_flame_and_the_trading_mode(self):
        a, rd, S, gw, B = self._brain()
        ts = self._bar(gw, 1)
        TS.RadarSemiTest._mark_at(self, "TQQQ", "floor", ts, 99.5, at=gw.now - 12)
        S.take("TQQQ", ts, "floor")  # (the flame: TQQQ is not armed)
        self.assertIn("TQQQ", S._sim())
        e = self._rows(B, "ENTRY_MANUAL_ICON")
        self.assertEqual([(r["sym"], r["entry_source"], r["via"]) for r in e], [("TQQQ", "MANUAL_ICON", "flame")])
        self.assertFalse(self._rows(B, "ENTRY_ARMED_FLOOR"))
        # (the trading mode's own entry: the same source, its own via)
        B.entry("INTC", "trade_mode", {"trade_ref": "live:77", "mode": "LIVE", "side": "long", "avg": 50.0, "qty": 10,
                                       "stop": 49.0, "adds": 0, "entry_ts": gw.now}, via="trade_mode")
        e = self._rows(B, "ENTRY_MANUAL_ICON")
        self.assertEqual(e[-1]["via"], "trade_mode")
        self.assertEqual(e[-1]["trade_ref"], "live:77")

    def test_live_trade_closed_by_the_owner_links_its_pnl(self):
        a, rd, S, gw, B = self._brain()
        S.set_mode("LIVE", confirm=True)
        S.arm("PLTR", True)
        self._mark("PLTR", "floor", self._bar(gw, 0), 99.5)
        self._step(rd, gw, 5)
        row = rd.trade.open_row("PLTR")
        self.assertIsNotNone(row)
        e = self._rows(B, "ENTRY_ARMED_FLOOR")
        self.assertEqual([r["trade_ref"] for r in e], [f"live:{row['id']}"])
        self.assertEqual(e[0]["mode"], "LIVE")
        B.tick(gw.now)  # (the open trade seen: its close later is the owner's, never a stop-out)
        gw.bid, gw.ask = 100.98, 101.02
        B.act("MANUAL_CLOSE", "PLTR", exit_reason="manual")
        S.close("PLTR")
        for _ in range(10):
            self._step(rd, gw, 3)
            B.tick(gw.now)
        self.assertIsNone(rd.trade.open_row("PLTR"))
        self.assertFalse(self._rows(B, "AUTO_EXIT_STOP"))
        B.grade(gw.now + 120)
        g = self._rows(B, "ENTRY_ARMED_FLOOR")[0]
        done = rd.trade._rows("WHERE id = ?", (row["id"],))[0]
        self.assertAlmostEqual(float(g["o_pnl_usd"]), done["pnl"])
        self.assertEqual(g["o_exit_reason"], "MANUAL_CLOSE")

    def test_live_stop_out_is_written_once(self):
        a, rd, S, gw, B = self._brain()
        S.set_mode("LIVE", confirm=True)
        S.arm("PLTR", True)
        self._mark("PLTR", "floor", self._bar(gw, 0), 99.5)
        self._step(rd, gw, 5)
        B.tick(gw.now)
        st = next(g for g in gw.legs["PLTR"] if g["type"] == "STP")
        st["status"], st["filled"] = "Filled", 39.0
        gw._fill("PLTR", st["id"], "SLD", 39, 99.4)
        for _ in range(10):  # (the trading mode's reconcile reads it)
            self._step(rd, gw, 3)
            B.tick(gw.now)
        self.assertIsNone(rd.trade.open_row("PLTR"))
        s = self._rows(B, "AUTO_EXIT_STOP")
        self.assertEqual(len(s), 1)
        self.assertEqual(s[0]["trade_ref"], self._rows(B, "ENTRY_ARMED_FLOOR")[0]["trade_ref"])

    def test_the_export_zip(self):
        a, rd, S, gw, B = self._brain()
        S.arm("PLTR", True)
        B.arm("PLTR", True)
        name, data = B.export(gw.now)
        self.assertRegex(name, r"^owner-brain-\d{8}\.zip$")
        z = zipfile.ZipFile(io.BytesIO(data))
        self.assertIn("SCHEMA.md", z.namelist())
        rows = list(csv.DictReader(io.StringIO(z.read("owner_brain_events.csv").decode())))
        from polybot import owner_brain as OB
        self.assertEqual(list(rows[0].keys()), list(OB.COLUMNS))
        self.assertEqual(len(rows), 4)
        json.dumps(B.summary())

    def test_a_broken_brain_never_stops_a_trade(self):
        a, rd, S, gw, B = self._brain()

        class Broken:
            def __getattr__(self, k):
                raise RuntimeError("boom")
        rd.brain = Broken()
        S.arm("PLTR", True)
        self._mark("PLTR", "floor", self._bar(gw, 0), 99.5)
        self._step(rd, gw, 5)
        self.assertIn("PLTR", S._sim())


    # ---------- the chaos review's fixes ----------
    def test_the_ceiling_exit_is_written_once_and_only_when_it_went_through(self):
        a, rd, S, gw, B = self._brain()
        S.set_mode("LIVE", confirm=True)
        S.arm("PLTR", True)
        self._mark("PLTR", "floor", self._bar(gw, 0), 99.5)
        self._step(rd, gw, 5)
        B.tick(gw.now)
        real = rd.trade.close
        rd.trade.close = lambda *x, **k: (_ for _ in ()).throw(ValueError("IBKR refused"))
        self._mark("PLTR", "ceiling", self._bar(gw, 0) + 60, 101.0)
        self._step(rd, gw, 65)  # (the ceiling's close refused: tried again later, nothing written)
        self.assertFalse(self._rows(B, "AUTO_EXIT_CEILING"))
        self.assertFalse(B._closing)
        rd.trade.close = real
        for _ in range(12):
            self._step(rd, gw, 3)
            B.tick(gw.now)
        self.assertIsNone(rd.trade.open_row("PLTR"))
        c = self._rows(B, "AUTO_EXIT_CEILING")
        self.assertEqual(len(c), 1)
        self.assertEqual(c[0]["trade_ref"], self._rows(B, "ENTRY_ARMED_FLOOR")[0]["trade_ref"])
        self.assertFalse(self._rows(B, "AUTO_EXIT_STOP"))

    def test_a_sim_ceiling_exit_carries_the_sim_trade(self):
        a, rd, S, gw, B = self._brain()
        S.arm("PLTR", True)
        self._mark("PLTR", "floor", self._bar(gw, 0), 99.5)
        self._step(rd, gw, 5)
        gw.bid, gw.ask = 100.48, 100.52
        self._mark("PLTR", "ceiling", self._bar(gw, 0) + 60, 101.0)
        self._step(rd, gw, 65)
        self.assertNotIn("PLTR", S._sim())
        c = self._rows(B, "AUTO_EXIT_CEILING")
        self.assertEqual([x["trade_ref"] for x in c], [self._rows(B, "ENTRY_ARMED_FLOOR")[0]["trade_ref"]])
        self.assertEqual((c[0]["mode"], c[0]["exit_reason"]), ("SIM", "ceiling"))

    def test_exit_kinds_a_take_profit_or_a_close_outside_is_no_stop_out(self):
        from polybot.owner_brain import OwnerBrain as OB
        fill = lambda of: {"kind": "fill", "of": of, "qty": 1, "price": 1}
        self.assertEqual(OB.exit_kind({"status": "closed", "events": [fill("entry"), fill("stop")]}), "stop")
        self.assertEqual(OB.exit_kind({"status": "closed", "events": [fill("entry"), fill("tp")]}), "tp")
        self.assertEqual(OB.exit_kind({"status": "closed", "events": [fill("entry"), fill("close")]}), "close")
        self.assertEqual(OB.exit_kind({"status": "closed_outside", "events": [fill("entry")]}), "outside")

    def test_grading_ends_at_the_close_and_a_later_quote_is_never_used(self):
        a, rd, S, gw, B = self._brain()
        t = TS.TP.RadarTradeTest._now(15, 50, 0)  # (its 30 minutes run past 16:00: those bars never come)
        B.record("UNARMED_PEER", "INTC", t)
        B.grade(t + 300)
        self.assertEqual(B._x("SELECT graded FROM owner_brain")[0][0], 0)
        B.grade(TS.TP.RadarTradeTest._now(16, 10, 0))
        self.assertEqual(B._x("SELECT graded FROM owner_brain")[0][0], 1)
        rd._stream["PLTR"] = {"bid": 1.0, "ask": 1.1, "quote_at": gw.now + 5}
        self.assertIsNone(B._quote("PLTR", gw.now)["bid"])  # (a quote from after the event)
        self.assertEqual(B._quote("PLTR", gw.now + 5)["bid"], 1.0)


class FairbotApartTest(TS.unittest.TestCase):
    def test_the_brain_and_the_semi_mode_never_touch_fairbot(self):
        # (18.12 pinned fairbot.py unchanged; the owner & advisor's letter of 19.12 put FairBot's upgrade in this same
        #  release, so what stays pinned is the separation: none of the Atlas parts reads or drives FairBot)
        root = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "polybot")
        for name in ("owner_brain.py", "radar_semi.py", "atlas_mail.py"):
            with open(os.path.join(root, name), encoding="utf-8") as f:
                self.assertNotIn("fairbot", f.read().lower(), name)
