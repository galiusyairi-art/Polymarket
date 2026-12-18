"""1.594: a followed symbol whose IBKR minutes were dropped (a request that timed out, so cancelled: error 162 "query
cancelled", 18.12.2026 SNDK and TSLL after the restart) is asked again, so its chart never sits on Yahoo for the day."""
import asyncio
import datetime as dt
import unittest

import tests.test_polybot as TP


class _Gw:
    def __init__(self, live):
        self.live, self.calls = live, []

    def radar_follow(self, symbols, rth=True, again=()):
        self.calls.append((tuple(symbols), rth, tuple(again)))
        return list(symbols)

    def radar_bars(self):
        return self.live

    def radar_history(self, symbols, duration, size):
        return {s: [] for s in symbols}


class RadarHealTest(unittest.TestCase):
    def _radar(self, live):
        from zoneinfo import ZoneInfo
        from polybot import radar as R
        self.t = dt.datetime(2026, 12, 9, 12, 0, 30, tzinfo=ZoneInfo("America/New_York")).timestamp()
        gw = _Gw(live)
        rd = R.Radar(TP.RadarTest._Atlas(), yahoo=lambda *a, **k: [], clock=lambda: self.t)
        rd._gw = lambda now=None: gw
        return rd, gw

    def _row(self, bars, error=None, last_at=None, healing=False, trade_at=None):
        return {"bars": bars, "at": self.t, "since": self.t - 600, "error": error, "last": 100.0, "last_at": last_at,
                "bid": 99.99, "ask": 100.01, "quote_at": self.t, "healing": healing, "trade_at": trade_at}

    def test_a_symbol_whose_minutes_were_cancelled_is_asked_again_backing_off(self):
        rd, gw = self._radar({})
        bar = int(self.t) - int(self.t) % 60
        ok = self._row([(bar - 60, 1, 1, 1, 1, 1), (bar, 1, 1, 1, 1, 1)], last_at=self.t - 2)
        gw.live.update(PLTR=ok, TQQQ=ok, INTC=ok,
                       SNDK=self._row([], error="162: Historical Market Data Service error message:API historical data query cancelled: 31970"))
        rd.follow(self.t)
        self.assertEqual(gw.calls[-1][2], ("SNDK",))  # (asked again at once)
        n = len(gw.calls)
        self.t += 5
        rd.follow(self.t)
        self.assertEqual(len(gw.calls), n)  # (not before 20 seconds)
        self.t += 16
        rd.follow(self.t)
        self.assertEqual(gw.calls[-1][2], ("SNDK",))
        self.t += 21
        rd.follow(self.t)
        self.assertEqual(len(gw.calls), n + 1)  # (then 40 seconds)
        gw.live["SNDK"] = dict(gw.live["SNDK"], healing=True)
        self.t += 100
        rd.follow(self.t)
        self.assertEqual(len(gw.calls), n + 1)  # (its ask on its way: never a second one)
        self.assertEqual(rd.health(self.t)["heal"]["SNDK"]["asks"], 2)
        gw.live["SNDK"] = dict(ok, at=self.t, last_at=self.t - 1)  # (back: the count forgotten, the chart IBKR's again)
        rd.follow(self.t)
        self.assertNotIn("SNDK", rd.health(self.t)["heal"])
        self.assertEqual(rd.chart("SNDK", "1m", now=self.t)["feed"]["badge"], "live")

    def test_200_a_chart_whose_minutes_are_still_on_their_way_is_pending_with_no_mark(self):
        """(1.600, S1 of the speed team) After a restart today's minutes come in the background: meanwhile the chart is
        "pending" (never Yahoo's today, never "live"), no mark is locked, so the robot enters nothing on it."""
        rd, gw = self._radar({})
        bar = int(self.t) - int(self.t) % 60
        gw.live.update(PLTR=self._row([], healing=True, error="IBKR: הדקות של היום נטענות"))
        rd.follow(self.t)
        ch = rd.chart("PLTR", "1m", now=self.t)
        self.assertEqual((ch["feed"]["badge"], ch["signals"], ch["preview"]), ("pending", [], []))
        self.assertEqual(gw.calls[-1][2], ())  # (asked already: never asked again while on its way)
        gw.live["PLTR"] = self._row([(bar - 120, 1, 1, 1, 1, 1), (bar - 60, 1, 1, 1, 1, 1)], last_at=self.t - 1)
        rd.follow(self.t)
        self.assertEqual(rd.chart("PLTR", "1m", now=self.t)["feed"]["badge"], "live")

    def test_minutes_that_stopped_while_trades_print_are_asked_again(self):
        rd, gw = self._radar({})
        bar = int(self.t) - int(self.t) % 60
        gw.live.update(PLTR=self._row([(bar - 600, 1, 1, 1, 1, 1)], trade_at=self.t - 1),  # (10 minutes of trades, no bar)
                       TQQQ=self._row([(bar - 600, 1, 1, 1, 1, 1)], trade_at=bar - 590, last_at=self.t - 1),  # (quotes only)
                       SNDK=self._row([(bar, 1, 1, 1, 1, 1)], trade_at=self.t - 1), INTC=self._row([(bar, 1, 1, 1, 1, 1)]))
        rd.follow(self.t)
        self.assertEqual(gw.calls[-1][2], ("PLTR",))

    def test_at_the_open_yesterdays_last_minute_is_never_stopped(self):
        # (the chaos review: at 9:30:04 IBKR's "1 D" still ends at yesterday's 15:59 for a moment, trades printing)
        rd, gw = self._radar({})
        from zoneinfo import ZoneInfo
        from polybot import radar as R
        ny = ZoneInfo("America/New_York")
        self.t = dt.datetime(2026, 12, 9, 9, 30, 4, tzinfo=ny).timestamp()
        self.assertEqual(R.session_state(self.t), "open")
        yest = int(dt.datetime(2026, 12, 8, 15, 59, tzinfo=ny).timestamp())
        row = self._row([(yest, 1, 1, 1, 1, 1)], trade_at=self.t - 1, last_at=self.t - 1)
        gw.live.update(PLTR=row, TQQQ=row, SNDK=row, INTC=row)
        rd.follow(self.t)
        self.assertTrue(gw.calls)
        self.assertFalse([c for c in gw.calls if c[2]])
        # (the same, of today's 9:30 minute: 4 minutes of trades past it is stopped)
        self.t += 240
        today = int(dt.datetime(2026, 12, 9, 9, 30, tzinfo=ny).timestamp())
        gw.live["PLTR"] = dict(row, bars=[(today, 1, 1, 1, 1, 1)], trade_at=self.t - 1, at=self.t)
        rd.follow(self.t)
        self.assertEqual(gw.calls[-1][2], ("PLTR",))

    def test_a_gateway_without_again_never_stops_the_charts(self):
        rd, gw = self._radar({})
        gw.radar_follow = lambda symbols, rth=True: list(symbols)  # (an older gateway: no "again")
        gw.live.update(SNDK=self._row([], error="162: cancelled"))
        rd.follow(self.t)
        self.assertIsNone(rd.error)


class _Bars(list):
    def __init__(self, *a, req=0):
        super().__init__(*a)
        from ib_async import BarDataList
        self.updateEvent = BarDataList().updateEvent
        self.reqId = req


class _Event:
    def __init__(self):
        self.fns = []

    def __iadd__(self, fn):
        self.fns.append(fn)
        return self


class _Ib:
    """IBKR's library on the connection's thread: the first ask of SNDK times out (empty), the second answers."""

    def __init__(self):
        self.errorEvent, self.cancelled, self.asked, self.answer, self.first = _Event(), [], [], [], []

    def qualifyContracts(self, c):
        return [c]

    def reqHistoricalData(self, c, *a, **k):
        return _Bars([] if c.symbol == "SNDK" else [object()], req=len(self.asked) + 1)

    async def reqHistoricalDataAsync(self, c, *a, **k):
        if not self.answer:  # (1.600: the first ask, on the loop too: answered as the old synchronous one was)
            self.first.append(c.symbol)
            await asyncio.sleep(0)
            return self.reqHistoricalData(c)
        self.asked.append((c.symbol, k.get("keepUpToDate"), k.get("timeout")))
        await asyncio.sleep(0)
        return self.answer.pop(0)

    def cancelHistoricalData(self, bars):
        self.cancelled.append(getattr(bars, "reqId", None))

    def cancelMktData(self, c):
        pass

    def reqMarketDataType(self, n):
        pass

    def reqMktData(self, c, *a):
        return None


class IbkrHealTest(unittest.TestCase):
    def test_ibkrs_refusal_of_the_new_ask_is_kept_not_a_timeout_text(self):
        # (the chaos review: IBKR's words for the new request, matched by its contract while asked again)
        from polybot import ibkr
        gw = ibkr.IbGateway(host="127.0.0.1", port=1)
        ib = _Ib()
        gw.call = lambda fn, timeout=None, queued=None: fn(ib)
        gw.radar_follow(["SNDK"])
        self.loop.run_until_complete(asyncio.sleep(0.01))  # (1.600: the first ask, on the loop)
        x = gw._radar[("SNDK", True)]

        async def refused(c, *a, **k):
            for f in ib.errorEvent.fns:  # (ib_async emits (reqId, code, text, the request's contract))
                f(77, 162, "Historical Market Data Service error message:No market data permissions for NASDAQ STK", c)
            return _Bars([], req=77)
        ib.reqHistoricalDataAsync = refused
        gw.radar_follow(["SNDK"], again=["SNDK"])
        self.loop.run_until_complete(asyncio.sleep(0.01))
        self.assertIn("permissions", x["error"])
        self.assertFalse(x["healing"])

    def test_a_cancelled_ask_never_leaves_it_asking_and_a_stuck_one_is_asked_anew(self):
        from polybot import ibkr
        gw = ibkr.IbGateway(host="127.0.0.1", port=1)
        ib = _Ib()
        gw.call = lambda fn, timeout=None, queued=None: fn(ib)
        gw.radar_follow(["SNDK"])
        self.loop.run_until_complete(asyncio.sleep(0.01))  # (1.600: the first ask, on the loop)
        x = gw._radar[("SNDK", True)]

        async def forever(c, *a, **k):
            ib.asked.append(c.symbol)
            await asyncio.sleep(3600)
        ib.reqHistoricalDataAsync = forever
        gw.radar_follow(["SNDK"], again=["SNDK"])
        self.loop.run_until_complete(asyncio.sleep(0.01))
        self.assertTrue(x["healing"])
        first = x["heal_task"]
        self.addCleanup(lambda: (first.cancel(), self.loop.run_until_complete(asyncio.sleep(0))))
        gw.radar_follow(["SNDK"], again=["SNDK"])
        self.assertEqual(len(ib.asked), 1)  # (asking: not twice)
        x["since"] -= ibkr.HEAL_STUCK + 1  # (stuck two minutes: asked anew)
        self.assertFalse(gw.radar_bars()["SNDK"]["healing"])
        gw.radar_follow(["SNDK"], again=["SNDK"])
        self.loop.run_until_complete(asyncio.sleep(0.01))
        self.assertEqual(len(ib.asked), 2)
        x["heal_task"].cancel()
        self.loop.run_until_complete(asyncio.sleep(0.01))
        self.assertFalse(x["healing"])

    def setUp(self):
        self.loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self.loop)
        self.addCleanup(self.loop.close)

    def test_again_asks_on_the_loop_never_waiting_and_keeps_the_new_bars(self):
        from polybot import ibkr
        gw = ibkr.IbGateway(host="127.0.0.1", port=1)
        ib = _Ib()
        gw.call = lambda fn, timeout=None, queued=None: fn(ib)
        gw.radar_follow(["PLTR", "SNDK"])
        self.loop.run_until_complete(asyncio.sleep(0.01))  # (1.600: the first ask, on the loop)
        x = gw._radar[("SNDK", True)]
        self.assertEqual(len(x["bars"]), 0)
        ib.answer = [_Bars([], req=9)]  # (timed out again)
        gw.radar_follow(["PLTR", "SNDK"], again=["SNDK"])
        self.assertTrue(x["healing"])  # (returned at once: the ask on the loop)
        self.loop.run_until_complete(asyncio.sleep(0.01))
        self.assertFalse(x["healing"])
        self.assertIn("60", x["error"])
        good = _Bars([object(), object()], req=10)
        ib.answer = [good]
        gw.radar_follow(["PLTR", "SNDK"], again=["SNDK"])
        gw.radar_follow(["PLTR", "SNDK"], again=["SNDK"])  # (while asking: never twice)
        self.loop.run_until_complete(asyncio.sleep(0.01))
        self.assertIs(x["bars"], good)
        self.assertIsNone(x["error"])
        self.assertEqual(ib.asked, [("SNDK", True, 60), ("SNDK", True, 60)])
        self.assertIs(gw._radar[("PLTR", True)]["bars"].__class__, _Bars)  # (the healthy one untouched)

    def test_200_the_first_ask_of_todays_minutes_never_waits_on_the_orders_thread(self):
        """(1.600, S1 of the speed team) radar_follow asks a new symbol's minutes on the connection's own loop and returns
        at once (the first ask held the orders' thread 91-135 s after a deploy); its live price is asked at once."""
        from polybot import ibkr
        gw = ibkr.IbGateway(host="127.0.0.1", port=1)
        ib = _Ib()
        gw.call = lambda fn, timeout=None, queued=None: fn(ib)
        ib.reqHistoricalData = lambda *a, **k: self.fail("a synchronous ask on the orders' thread")
        good = _Bars([object()], req=5)
        ib.answer = [good]
        self.assertEqual(gw.radar_follow(["PLTR"]), ["PLTR"])
        x = gw._radar[("PLTR", True)]
        self.assertTrue(x["healing"])
        self.assertEqual(len(x["bars"]), 0)
        self.assertTrue(gw.radar_bars()["PLTR"]["healing"])
        self.loop.run_until_complete(asyncio.sleep(0.01))
        self.assertIs(x["bars"], good)
        self.assertFalse(x["healing"])
        self.assertIsNone(x["error"])
        self.assertEqual(ib.asked, [("PLTR", True, 60)])

    def test_a_symbol_let_go_while_asked_again_is_not_kept(self):
        from polybot import ibkr
        gw = ibkr.IbGateway(host="127.0.0.1", port=1)
        ib = _Ib()
        gw.call = lambda fn, timeout=None, queued=None: fn(ib)
        gw.radar_follow(["SNDK"])
        self.loop.run_until_complete(asyncio.sleep(0.01))  # (1.600: the first ask, on the loop)
        late = _Bars([object()], req=11)
        ib.answer = [late]
        gw.radar_follow(["SNDK"], again=["SNDK"])
        gw.radar_follow([])  # (taken off the radar meanwhile)
        self.loop.run_until_complete(asyncio.sleep(0.01))
        self.assertNotIn(("SNDK", True), gw._radar)
        self.assertIn(11, ib.cancelled)


if __name__ == "__main__":
    unittest.main()
