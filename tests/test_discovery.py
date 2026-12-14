"""(1.584) The radar's black box and its three shadow arms (polybot/discovery.py): the owner's four mandatory checks before
its deploy (15.12.2026): 1. causality, 2. the lock delay under 3 s with IBKR's live bid/ask kept for the stocks and MNQH7,
3. MNQ's P&L, its $0.62 a side and the 10-50 point stop, 4. LIVE_FUTURES_ENABLED False and fairbot.py untouched."""
import datetime as dt
import hashlib
import json
import os
import random
import re
import sqlite3
import unittest
from datetime import datetime, timezone
from types import SimpleNamespace as N

from polybot import discovery as D

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DAYS = (dt.date(2026, 12, 7), dt.date(2026, 12, 8), dt.date(2026, 12, 9))  # Monday to Wednesday


def open_ts(day):
    return int(datetime(day.year, day.month, day.day, 9, 30, tzinfo=D.ET).timestamp())


def walk(seed, base, step, days=DAYS, minutes=390):
    """Regular-session 1-minute bars, a seeded random walk; volumes divisible by 12 (the 5-second split is exact)."""
    r = random.Random(seed)
    out, px = [], base
    for d in days:
        t0 = open_ts(d)
        for i in range(minutes):
            o = px
            c = max(step, o + r.gauss(0, step))
            h, l = max(o, c) + abs(r.gauss(0, step / 2)), min(o, c) - abs(r.gauss(0, step / 2))
            q = 0.25 if base > 1000 else 0.01
            o, h, l, c = (round(x / q) * q for x in (o, h, l, c))
            out.append((t0 + 60 * i, o, max(o, h, c), min(o, l, c), c, 1200 * r.randint(1, 30)))
            px = c
    return out


def five(b):
    """A 1-minute bar as IBKR's twelve 5-second bars: open, low, high, close (or open, high, low, close), its extremes met."""
    t, o, h, l, c, v = b
    path = [o, l, h, c] if c >= o else [o, h, l, c]
    out, prev = [], o
    for i in range(12):
        a, z = path[min(2, i // 4)], path[min(2, i // 4) + 1]
        x = a + (z - a) * ((i % 4) + 1) / 4
        out.append((t + 5 * i, prev, max(prev, x), min(prev, x), x, v / 12))
        prev = x
    return out


class FakeGw:
    """IBKR as the black box sees it: 5-second bars arriving `lag` seconds after their end, a two-sided quote, history."""

    def __init__(self, data, lag=1.2, drop_last=()):
        self.data, self.lag, self.now = data, lag, 0.0
        self.rt = {k: [x for b in v for x in five(b)] for k, v in data.items()}
        self.at = {k: 0 for k in data}  # (IBKR streams from the subscription on: never the bars before it)
        self.last = {k: 0 for k in data}
        self.drop_last = set(drop_last)  # (keys whose minutes' last 5 seconds never come)
        self.asked = []

    def connected(self):
        return True

    def disc_follow(self, specs, today=None, renew=()):
        self.asked.append(("follow", today, tuple(renew)))
        return {k: {"local": "MNQH7" if k == "MNQ" else k, "conId": 1} for k, *_ in specs}

    def disc_history(self, k, duration):
        bars = [b for b in self.data[k] if b[0] + 60 <= self.now]
        return [b for b in bars if b[0] > self.now - 1800] if duration == "1800 S" else bars

    def disc_poll(self):
        out = {}
        for k in self.data:
            rt, i, new = self.rt[k], self.at[k], []
            while i < len(rt) and rt[i][0] + 5 + self.lag <= self.now:
                if rt[i][0] + 600 > self.now and not (k in self.drop_last and rt[i][0] % 60 == 55):
                    new.append(rt[i])
                i += 1
            self.at[k] = i
            px = new[-1][4] if new else None
            h = 0.125 if k == "MNQ" else 0.005
            q = {"bid": round(px - h, 4), "ask": round(px + h, 4), "bid_size": 3.0, "ask_size": 5.0, "last": px,
                 "at": self.now - 0.4} if px else None
            out[k] = {"rt": new, "q": q, "local": k, "error": None}
        return out


class Store:
    def __init__(self):
        self.db = sqlite3.connect(":memory:", check_same_thread=False)

    def _x(self, sql, args=()):
        rows = self.db.execute(sql, args).fetchall()
        self.db.commit()
        return rows


def engine(gw, clock, seed=3):
    atlas = N(store=Store(), ibkr=gw, _get=lambda k: None)
    return D.Discovery(atlas, clock=lambda: clock["t"], rng=random.Random(seed))


def market():
    data = {k: walk(i, 100 + 10 * i, 0.08 + 0.01 * i) for i, k in enumerate(D.STOCKS + D.CTX)}
    data["MNQ"] = walk(99, 20000.0, 6.0)
    return data


def run(gw, clock, d, until, step=5.0):
    """The engine's loop: a look each `step` seconds (live: 0.5), from 9:25 on the third day."""
    t = open_ts(DAYS[2]) - 300
    while t < until:
        t += step
        clock["t"] = gw.now = t + gw.lag + 0.05
        d.tick(clock["t"])


class TestDiscovery(unittest.TestCase):
    # ---------- 1. causality ----------
    def test_1_every_feature_comes_from_bars_closed_by_bar_close_ts(self):
        """The snapshot of a mark at close_ts is the same whether the bars after it exist or not: nothing past
        bar_close_ts is read (the same for the market context, QQQ and SPY)."""
        data = market()
        r = random.Random(5)
        for k in ("AAPL", "MNQ"):
            b1, ctx_full = data[k], {c: data[c] for c in D.CTX}
            for _ in range(60):
                i = r.randrange(400, len(b1) - 70)
                tf = r.choice(["1m", "5m"])
                close_ts = b1[i][0] + 60
                if tf == "5m" and D.minute_et(b1[i][0]) % 5 != 4:
                    continue
                side = r.choice(["floor", "ceiling"])
                level, tol = b1[i][3] if side == "floor" else b1[i][2], 0.05
                q = {"bid": b1[i][4] - 0.01, "ask": b1[i][4] + 0.01, "bid_size": 1.0, "ask_size": 2.0}
                cut = [b for b in b1 if b[0] + 60 <= close_ts]
                past = {c: [b for b in v if b[0] + 60 <= close_ts] for c, v in ctx_full.items()}
                a = D.snapshot(k, tf, cut, close_ts, side, level, tol, q, {c: D.ctx_of(v, close_ts) for c, v in past.items()},
                               close_ts + 1.1)
                b = D.snapshot(k, tf, b1, close_ts, side, level, tol, q,
                               {c: D.ctx_of(v, close_ts) for c, v in ctx_full.items()}, close_ts + 1.1)
                self.assertEqual(a, b, (k, tf, close_ts))
                self.assertGreater(len(a), 25)

    def test_1b_the_rows_kept_live_are_the_ones_the_final_bars_give(self):
        """Live: each row the engine wrote, made again from all the bars at the end of the run (later minutes included),
        is the same row: the live one saw nothing the bars closed by its bar_close_ts didn't hold."""
        gw, clock = FakeGw(market()), {"t": 0.0}
        d = engine(gw, clock)
        run(gw, clock, d, open_ts(DAYS[2]) + 150 * 60)
        rows = d.signals()
        self.assertGreater(len(rows), 20)
        self.assertTrue(any(r["record_type"] == "radar" for r in rows))
        extra = {"signal_id", "record_type", "preset", "is_strict", "pattern", "contract", "vol_unit", "day", "quote_age"}
        fwd = {"mfe_", "mae_", "hit_", "level_held", "fwd_"}
        for r in rows:
            q = {k: r[k] for k in ("bid", "ask", "bid_size", "ask_size")}
            ctx = {c: D.ctx_of(d.b1[c], r["bar_close_ts"]) for c in D.CTX}
            again = D.snapshot(r["symbol"], r["tf"], d.b1[r["symbol"]], r["bar_close_ts"], r["side"], r["level_px"], r["tol"],
                               q, ctx, r["lock_ts"])
            live = {k: v for k, v in r.items() if k not in extra and not k.startswith(tuple(fwd))}
            again.pop("contract")
            self.assertEqual(json.loads(json.dumps(again, default=str)), live, r["signal_id"])
            self.assertLessEqual(r["bar_close_ts"], r["lock_ts"])

    # ---------- 2. the lock delay and IBKR's live quote ----------
    def test_2_locks_within_3s_with_the_live_bid_ask_for_the_stocks_and_mnqh7(self):
        gw, clock = FakeGw(market()), {"t": 0.0}
        d = engine(gw, clock)
        run(gw, clock, d, open_ts(DAYS[2]) + 120 * 60)
        st = d.lock_stats()
        self.assertGreater(st["n"], 100 * 8)
        self.assertLess(st["max"], 3.0)
        self.assertEqual(st["under_3s"], 1.0)
        rows = d.signals()
        for sym in ("AAPL", "MNQ"):
            mine = [r for r in rows if r["symbol"] == sym]
            self.assertTrue(mine, sym)
            for r in mine:
                self.assertLess(r["lock_delay_sec"], 3.0)
                self.assertAlmostEqual(r["lock_delay_sec"], r["lock_ts"] - r["bar_close_ts"], places=3)
                self.assertIsNotNone(r["bid"])
                self.assertIsNotNone(r["ask"])
                self.assertLess(r["bid"], r["ask"])
                self.assertIsNotNone(r["spread_bps"])
                self.assertIsNotNone(r["est_rt_cost_usd"])
        self.assertEqual({r["contract"] for r in rows if r["symbol"] == "MNQ"}, {"MNQH7"})
        self.assertEqual(d.health()["contracts"]["MNQ"], "MNQH7")
        # (a minute whose last 5 seconds never come is locked LOCK_MAX after its close, not left behind)
        gw2, clock2 = FakeGw(market(), drop_last=("AAPL",)), {"t": 0.0}
        d2 = engine(gw2, clock2)
        run(gw2, clock2, d2, open_ts(DAYS[2]) + 20 * 60, step=0.5)
        late = [x for k, x, _ in d2.delays if k == "AAPL"]
        self.assertTrue(late and all(D.LOCK_MAX <= x <= D.LOCK_MAX + 0.5 for x in late), late)
        self.assertTrue(all(x < 3.0 for k, x, _ in d2.delays if k != "AAPL"))

    def test_2b_the_ibkr_feed_5s_bars_and_the_quote_data_only(self):
        """IbGateway.disc_follow / disc_poll on a stand-in IB: the front month for MNQ (MNQH7 on 14.12.2026), the stock
        qualified, 5-second bars handed once each, the Level 1 quote with its sizes; nothing that orders."""
        from ib_async import Future
        from polybot.ibkr import IbGateway

        class Ev(list):
            def __iadd__(s, f):
                s.append(f)
                return s

        class Rt(list):
            reqId = 5

        class FIB:
            def __init__(s):
                s.errorEvent, s.placed = Ev(), []

            async def reqContractDetailsAsync(s, c):
                out = []
                for d_, cid, ls in (("20261218", 11, "MNQZ6"), ("20270319", 22, "MNQH7")):
                    f = Future(c.symbol, d_, c.exchange)
                    f.conId, f.localSymbol = cid, ls
                    out.append(N(contract=f))
                return out

            async def qualifyContractsAsync(s, c):
                c.conId, c.localSymbol = 265598, "AAPL"
                return [c]

            def reqMarketDataType(s, t):
                pass

            def reqRealTimeBars(s, c, size, what, rth):
                assert (size, what) == (5, "TRADES")
                b = Rt(N(time=datetime(2026, 12, 14, 15, 0, 5 * i, tzinfo=timezone.utc), open_=1.0, high=2.0, low=0.5,
                         close=1.5, volume=7) for i in range(3))
                return b

            def reqMktData(s, c, *a):
                return N(marketDataType=1, bid=25010.25, ask=25010.5, last=25010.5, bidSize=4.0, askSize=7.0,
                         time=datetime(2026, 12, 14, 15, 0, 20, tzinfo=timezone.utc))

            def placeOrder(s, *a):
                s.placed.append(a)

        ib = FIB()
        g = IbGateway("h", 1, client_id=10)
        g.call = lambda fn, timeout=40, **k: fn(ib)
        got = g.disc_follow([("MNQ", "FUT", "MNQ", "CME"), ("AAPL", "STK", "AAPL", "SMART")], today=dt.date(2026, 12, 14))
        self.assertEqual(got, {"MNQ": {"local": "MNQH7", "conId": 22}, "AAPL": {"local": "AAPL", "conId": 265598}})
        p = g.disc_poll()
        self.assertEqual(len(p["MNQ"]["rt"]), 3)
        self.assertEqual(p["MNQ"]["rt"][0][1:], (1.0, 2.0, 0.5, 1.5, 7.0))
        self.assertEqual((p["MNQ"]["q"]["bid"], p["MNQ"]["q"]["ask"], p["MNQ"]["q"]["bid_size"], p["MNQ"]["q"]["ask_size"]),
                         (25010.25, 25010.5, 4.0, 7.0))
        self.assertEqual(g.disc_poll()["MNQ"]["rt"], [])  # (each bar handed once)
        self.assertEqual(ib.placed, [])

    # ---------- 3. MNQ: P&L, $0.62 a side, the 10-50 point stop ----------
    def test_3_mnq_pnl_commissions_and_the_stop_clamp(self):
        now = open_ts(DAYS[2]) + 60 * 60  # (10:30)
        bk = D.Books(rng=random.Random(1))
        # the stop: the structure (level - tol) clamped to 10..50 points from the entry
        t = bk._mnq("arm2", "long", 20000.0, 19999.875, 19995.0, 2.0, now, "s1")
        self.assertEqual((t["stop"], t["stop_structural"], t["target"], t["qty"], t["mult"]), (19990.0, 19993.0, 20037.5, 1, 2.0))
        bk.trades.clear()
        t = bk._mnq("arm2", "long", 20000.0, 19999.875, 19900.0, 3.0, now, "s2")
        self.assertEqual(t["stop"], 19950.0)  # (103 points: 50)
        bk.trades.clear()
        t = bk._mnq("arm2", "long", 20000.0, 19999.875, 19980.0, 4.0, now, "s3")
        self.assertEqual(t["stop"], 19976.0)  # (24 points: the structure itself)
        bk.trades.clear()
        t = bk._mnq("arm2", "short", 20000.0, 20000.125, 20004.0, 2.0, now, "s4")
        self.assertEqual((t["stop"], t["target"]), (20010.0, 19962.5))
        # the target: a limit, filled once traded through by a tick: 37.5 points = $75, less $0.62 x 2
        r = bk.on_5s("MNQ", (now + 5, 19970, 19970, 19962.25, 19962.25, 1), {"bid": 19962.0, "ask": 19962.25}, now + 10)
        self.assertEqual(len(r), 1)
        x = r[0]
        self.assertEqual((x["exit_kind"], x["exit"], x["net"], x["commission"], x["slippage"]), ("target", 19962.5, 73.76, 1.24, 0.0))
        self.assertEqual(x["gross"], 75.25)  # (mid to mid: the entry's mid 20000.125)
        self.assertEqual(x["pnl_2x"], round(75.25 - 2 * (75.25 - 73.76), 2))
        # the stop: a market order: half the live spread under the stop, one tick more ($0.50), the commissions
        t = bk._mnq("arm2", "long", 20000.0, 19999.875, 19995.0, 2.0, now, "s5")
        x = bk.on_5s("MNQ", (now + 5, 19995, 19996, 19989.0, 19990.0, 1), {"bid": 19989.75, "ask": 19990.0}, now + 10)[0]
        self.assertEqual((x["exit_kind"], x["exit"], x["exit_mid"], x["net"], x["slippage"]), ("stop", 19989.875, 19990.0, -21.99, 0.5))
        # a stop and a target in the same 5 seconds: the stop
        t = bk._mnq("arm2", "long", 20000.0, 19999.875, 19995.0, 2.0, now, "s6")
        x = bk.on_5s("MNQ", (now + 5, 20000, 20040, 19985.0, 20030.0, 1), None, now + 10)[0]
        self.assertEqual(x["exit_kind"], "stop")
        # 20 minutes: out at the live bid (a market order: the tick and the commissions)
        t = bk._mnq("arm2", "long", 20000.0, 19999.875, 19995.0, 2.0, now, "s7")
        x = bk.on_5s("MNQ", (now + 1200, 20005, 20006, 20004, 20005, 1), {"bid": 20005.0, "ask": 20005.25}, now + 1201)[0]
        self.assertEqual((x["exit_kind"], x["exit"], x["net"]), ("time", 20005.0, round(5 * 2 - 1.24 - 0.5, 2)))
        # the arm's entries: Strict 1m, with the trend, not chased over 30 points, locked within 3 seconds
        rec = {"side": "floor", "level_px": 20000.0, "tol": 2.0, "above_vwap": True, "above_ema20_5m": True,
               "lock_delay_sec": 1.1, "signal_id": "x"}
        q = {"bid": 20010.0, "ask": 20010.25, "at": now}
        self.assertEqual(bk.on_mark("MNQ", "1m", rec, q, now, {"balanced": True, "strict": False}), [])  # (not Strict)
        self.assertEqual(bk.on_mark("MNQ", "1m", dict(rec, lock_delay_sec=3.4), q, now, {"strict": True}), [])
        self.assertEqual(bk.on_mark("MNQ", "1m", rec, {"bid": 20035.0, "ask": 20035.25, "at": now}, now, {"strict": True}), [])
        self.assertEqual(bk.on_mark("MNQ", "1m", dict(rec, above_vwap=False), q, now, {"strict": True}), [])
        self.assertEqual(bk.on_mark("MNQ", "1m", rec, dict(q, at=now - 60), now, {"strict": True}), [])  # (a stale quote)
        t = bk.on_mark("MNQ", "1m", dict(rec, lock_delay_sec=0.0), q, now, {"strict": True})[0]
        self.assertEqual((t["book"], t["side"], t["entry"], t["stop"]), ("arm2", "long", 20010.25, 19998.0))
        # one at a time; a higher Strict floor moves its stop up (the structural trail), never down
        self.assertEqual(bk.on_mark("MNQ", "1m", rec, q, now + 60, {"strict": True}), [])
        bk.on_mark("MNQ", "1m", dict(rec, level_px=20004.0), q, now + 120, {"strict": True})
        self.assertEqual(t["stop"], 20002.0)
        bk.on_mark("MNQ", "1m", dict(rec, level_px=19990.0), q, now + 180, {"strict": True})
        self.assertEqual(t["stop"], 20002.0)
        # the day's stop: -$300 closed, no more entries that day
        bk.trades.clear()
        bk.day_net[("arm2", D.day_of(now))] = -300.0
        self.assertEqual(bk.on_mark("MNQ", "1m", rec, q, now, {"strict": True}), [])
        # the stocks: $10,000 at the ask, tiered commission, the spread and a cent on market orders
        x = D.trade_costs({"side": "long", "qty": 100, "mult": 1.0, "fut": False, "entry": 100.01, "entry_mid": 100.0,
                           "exit": 101.0, "exit_mid": 101.0, "entry_market": True, "exit_market": False})
        self.assertEqual((x["commission"], x["slippage"], x["net"], x["gross"]), (0.70, 1.0, round(99 - 0.7 - 1.0, 2), 100.0))
        self.assertEqual(D.stk_comm(50), 0.35)

    # ---------- 4. shadow only ----------
    def test_4_futures_stay_shadow_and_fairbot_is_untouched(self):
        from polybot import ibkr
        self.assertIs(ibkr.LIVE_FUTURES_ENABLED, False)
        with open(os.path.join(ROOT, "polybot", "fairbot.py"), "rb") as f:
            self.assertEqual(hashlib.sha256(f.read()).hexdigest(),
                             "a3c51e9408636d3567afe87acd2eaefff59e20cd6960a00b0a73617d3fbbc94f")
        src = open(os.path.join(ROOT, "polybot", "discovery.py")).read()
        for word in ("placeOrder", "cancelOrder", "radar_order", "radar_close", ".place(", "MarketOrder", "LimitOrder"):
            self.assertNotIn(word, src)
        self.assertLessEqual(set(re.findall(r"\bgw\.(\w+)", src)), {"disc_follow", "disc_poll", "disc_history", "connected"})
        self.assertFalse(D.Discovery(N(store=Store(), ibkr=None, _get=lambda k: None)).summary()["live_futures_enabled"])

    # ---------- the review's points (1.584, before the deploy) ----------
    def test_the_reviews_points(self):
        now = open_ts(DAYS[2]) + 60 * 60
        # a forward window the session cut short is unknown, never passed as whole
        after = [(now + 60 * i, 100, 100.5, 99.9, 100.2, 1) for i in range(5)]
        f = D.forward("floor", 100.0, 99.5, 0.1, now, after)
        self.assertIsNotNone(f["mfe_5m"])
        self.assertIsNone(f["mfe_30m"])
        self.assertIsNone(f["level_held_15m"])
        self.assertFalse(f["fwd_complete"])
        self.assertFalse(D.forward("floor", 100.0, 99.95, 0.01, now, after)["level_held_30m"])  # (broken: known at once)
        # a stock-market holiday: no row, no entry (CME trades MNQ that day)
        mlk = int(datetime(2027, 1, 18, 10, 0, tzinfo=D.ET).timestamp())
        self.assertFalse(D.rth_minute(mlk))
        self.assertFalse(D.Books().can_enter("arm2", "MNQ", mlk))
        # arm3: a limit already at the ask is a market entry; a resting one fills only traded through by a tick
        bk = D.Books()
        t = bk._limit("arm3", "AAPL", 100.0, 0.2, 100.0, 100.02, 100.01, now, "x")
        self.assertEqual((t["status"], t["entry"], t["entry_market"]), ("open", 100.02, True))
        bk.trades.clear()
        t = bk._limit("arm3", "AAPL", 100.0, 0.2, 100.3, 100.32, 100.31, now, "x")
        self.assertEqual((t["status"], t["limit"]), ("pending", 100.05))
        bk.on_5s("AAPL", (now + 5, 100.1, 100.1, 100.05, 100.05, 1), None, now + 10)
        self.assertEqual(t["status"], "pending")  # (a touch)
        bk.on_5s("AAPL", (now + 10, 100.05, 100.05, 100.04, 100.04, 1), None, now + 15)
        self.assertEqual((t["status"], t["entry"]), ("open", 100.05))
        # a bar that began before the entry never counts
        bk2 = D.Books()
        t = bk2._mnq("arm2", "long", 20000.0, 19999.875, 19995.0, 2.0, now, "s")
        self.assertEqual(bk2.on_5s("MNQ", (now - 2, 20000, 20000, 19900, 19950, 1), None, now + 3), [])
        # IBKR down over the session's end: the trades out anyway at close-5, at the last minute's close
        gw, clock = FakeGw(market()), {"t": now}
        d = engine(gw, clock)
        d.b1["AAPL"] = [b for b in market()["AAPL"] if b[0] + 60 <= now + 19500]  # (now: 10:30; 15:55 is 19500 s on)
        t = d.books._limit("arm3", "AAPL", 100.0, 0.2, 100.0, 100.02, 100.01, now, "x")
        d.atlas.ibkr = None
        d.tick(now + 19510)  # (15:55:10)
        self.assertEqual((t["status"], t["exit_kind"], t["exit"]), ("closed", "flat", d.b1["AAPL"][-1][4]))
        # a trade of an earlier day still open: out at that day's last minute before 15:55
        t = d.books._limit("arm3", "AAPL", 100.0, 0.2, 100.0, 100.02, 100.01, now, "y")
        d.tick(now + 24 * 3600)
        self.assertEqual((t["status"], t["exit_kind"]), ("closed", "flat_late"))
        self.assertEqual(d.books.trades, {})
        # after the close: never an after-hours quote; a price from long before the end: none (void, not a made-up result)
        t = d.books._limit("arm3", "AAPL", 100.0, 0.2, 100.0, 100.02, 100.01, now + 24 * 3600, "z")
        d.quote["AAPL"] = {"bid": 95.0, "ask": 95.1, "at": now + 24 * 3600 + 6 * 3600 - 1}
        d.b1["AAPL"] = d.b1["AAPL"] + [(now + 24 * 3600 + 3600, 101.0, 101.0, 101.0, 101.0, 1200)]  # (11:30, then silent)
        d.tick(now + 24 * 3600 + 6 * 3600)  # (16:30)
        self.assertEqual(t["status"], "open")  # (waits: the history may still bring the last minutes)
        d.tick(now + 24 * 3600 + 7 * 3600)  # (17:30)
        self.assertEqual(t["status"], "void")
        # a quote older than 5 s at the lock is not written as the live one
        d.quote["AAPL"] = {"bid": 1.0, "ask": 1.1, "at": now - 20}
        d.vscale["AAPL"] = 1.0
        r = d._record("random_ctrl", "AAPL", "1m", "floor", 100.0, 0.1, now, now + 1, d.quote["AAPL"], {}, None, None, None)
        self.assertEqual((r["bid"], r["ask"], r["quote_age"]), (None, None, 21.0))
        self.assertNotIn("10.0.0.5", D.clean("ConnectionRefusedError: [Errno 111] Connect call failed ('10.0.0.5', 4002)"))

    # ---------- the rest: the arms' books, the forward measure, the export ----------
    def test_arms_run_on_a_session_and_export(self):
        gw, clock = FakeGw(market()), {"t": 0.0}
        d = engine(gw, clock, seed=11)
        run(gw, clock, d, open_ts(DAYS[2]) + 395 * 60)  # (to 16:05: everything out at 15:55)
        tr = d.trades()
        self.assertTrue(tr)
        self.assertFalse([t for t in tr if t["status"] in ("open", "pending")])
        for t in tr:
            if t["status"] == "closed":
                self.assertLessEqual(D.minute_et(t["closed"]), 15 * 60 + 56)
                self.assertGreaterEqual(D.minute_et(t["opened"]), 9 * 60 + 45)
                self.assertLess(D.minute_et(t["created"]), 15 * 60 + 30)
        self.assertTrue({t["book"] for t in tr} & {"ctrl1", "ctrl2", "ctrl3"})
        done = d._x("SELECT COUNT(*) FROM radar_discovery WHERE fwd_done = 1")[0][0]
        self.assertEqual(done, d._x("SELECT COUNT(*) FROM radar_discovery")[0][0])
        name, body = d.export()
        self.assertTrue(re.match(r"radar-discovery-\d{8}\.zip$", name))
        import io
        import zipfile
        z = zipfile.ZipFile(io.BytesIO(body))
        self.assertEqual(sorted(z.namelist()), ["README.md", "radar_signals.csv", "shadow_trades.csv", "split_features.py", "summary.json"])
        s = json.loads(z.read("summary.json"))
        self.assertEqual(set(s["verdicts"]), {"arm1", "arm2", "arm3"})
        self.assertFalse(s["verdicts"]["arm1"]["pass"])  # (one day: never a verdict)
        head = z.read("radar_signals.csv").decode().splitlines()[0].split(",")
        for col in ("signal_id", "record_type", "is_strict", "lock_delay_sec", "bid", "ask", "book_imbalance", "chase_dist_pct",
                    "dist_vwap_atr", "ema20_slope_5m", "minutes_since_open", "d_orh_15m_pct", "qqq_making_5m_low",
                    "spy_ret_5m", "mfe_30m", "hit_05_before_stop", "level_held_30m"):
            self.assertIn(col, head)


if __name__ == "__main__":
    unittest.main()
