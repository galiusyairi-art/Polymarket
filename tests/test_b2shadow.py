"""(1.590) The B2 shadow card (polybot/b2shadow.py): the engine is the research's b2_run (a port of it here, written from
research_quant_b.py's build_grid / prepare / sigma / b2_run, checked on many synthetic sessions with an early close),
causal (a decision uses only minutes closed), replayed after a restart without a decision changing, the 30-minute
history giving the same sigma as the minutes, a roll waited out, the rules set before the data, and never an order."""
import datetime as dt
import json
import math
import os
import random
import re
import sqlite3
import unittest
from types import SimpleNamespace as N

from polybot import b2shadow as B
from polybot import discovery as D
from polybot.marketdays import is_trading_day, close_hm

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def days_between(a, b):
    d, out = a, []
    while d <= b:
        if is_trading_day(d):
            out.append(d)
        d += dt.timedelta(days=1)
    return out


DAYS = days_between(dt.date(2026, 10, 19), dt.date(2026, 11, 30))  # (27.11 closes at 13:00)


def open_ts(day):
    return int(dt.datetime(day.year, day.month, day.day, 9, 30, tzinfo=D.ET).timestamp())


def end_of(day):
    h, m = close_hm(day)
    return h * 60 + m - 570


def market(seed=7, base=21000.0):
    """Each session's 1-minute bars: an open gap, a drift some days, noise; MNQ on a 0.25 tick."""
    r = random.Random(seed)
    out, px = {}, base
    for d in DAYS:
        px *= 1 + r.gauss(0, 0.005)
        drift = r.choice((0.0, 0.0, 0.00012, -0.00012))
        t0, bars = open_ts(d), []
        for i in range(end_of(d)):
            o = px
            c = o * (1 + drift + r.gauss(0, 0.0008))
            h, l = max(o, c) * (1 + abs(r.gauss(0, 0.0002))), min(o, c) * (1 - abs(r.gauss(0, 0.0002)))
            o, h, l, c = (round(x * 4) / 4 for x in (o, h, l, c))
            bars.append((t0 + 60 * i, o, max(o, h, c), min(o, l, c), c, float(r.randint(10, 500))))
            px = c
        out[d] = bars
    return out


# ---------- the research's engine, ported (results/quant_discovery: research_quant_b.py) ----------
def reference(mk, cfg=B.CFG):
    ds = sorted(mk)
    rows = []
    for d in ds:
        end = end_of(d)
        b = mk[d]
        O = [x[1] for x in b]; H = [x[2] for x in b]; L = [x[3] for x in b]; C = [x[4] for x in b]; V = [x[5] for x in b]
        tp = [(H[i] + L[i] + C[i]) / 3 for i in range(end)]
        cv = cpv = 0.0
        vw = []
        for i in range(end):
            cv += V[i]; cpv += tp[i] * V[i]
            vw.append(cpv / cv)
        r2 = math.log(C[0] / O[0]) ** 2 + sum(math.log(C[i] / C[i - 1]) ** 2 for i in range(1, end))
        rows.append(dict(day=d, O=O, C=C, vw=vw, end=end, close=C[end - 1], rv=math.sqrt(252 * r2),
                         X=[abs(C[m - 1] / O[0] - 1) if m <= end else None for m in B.CHECKPOINTS]))
    out = []
    for i, R in enumerate(rows):
        if i == 0 or (R["day"] - rows[i - 1]["day"]).days > 4:
            continue
        pc, rvp = rows[i - 1]["close"], rows[i - 1]["rv"]
        gap = R["O"][0] / pc - 1
        if i < cfg["lookback"]:
            continue
        sg = []
        for j in range(len(B.CHECKPOINTS)):
            v = [rows[q]["X"][j] for q in range(i - cfg["lookback"], i) if rows[q]["X"][j] is not None]
            sg.append(sum(v) / len(v) if len(v) >= cfg["lookback"] - 3 else None)
        if not (rvp >= cfg["rv_thr"] and abs(gap) >= cfg["gap_thr"]):
            continue
        flat = R["end"] - 1 - 1
        pos, ul, us, es = 0, False, False, 0
        for j, m in enumerate(B.CHECKPOINTS):
            if m >= flat:
                break
            if sg[j] is None:
                continue
            u = max(R["O"][0], pc) * (1 + cfg["k"] * sg[j])
            l_ = min(R["O"][0], pc) * (1 - cfg["k"] * sg[j])
            px, vw = R["C"][m - 1], R["vw"][m - 1]
            exited = 0
            if pos == 1 and px < max(u, vw):
                out.append((str(R["day"]), 1, es, m, R["O"][es], R["O"][m])); pos, exited = 0, 1
            elif pos == -1 and px > min(l_, vw):
                out.append((str(R["day"]), -1, es, m, R["O"][es], R["O"][m])); pos, exited = 0, -1
            if pos == 0:
                if px > u and (cfg["reentry"] or not ul) and exited != 1:
                    pos, ul, es = 1, True, m
                elif px < l_ and (cfg["reentry"] or not us) and exited != -1:
                    pos, us, es = -1, True, m
        if pos:
            out.append((str(R["day"]), pos, es, flat, R["O"][es], R["O"][flat]))
    return out


class Store:
    def __init__(self, db=None):
        self.db = db or sqlite3.connect(":memory:", check_same_thread=False)

    def _x(self, sql, args=()):
        rows = self.db.execute(sql, args).fetchall()
        self.db.commit()
        return rows


class Gw:
    """IBKR's 30-minute history of what came before the card's first day, as the black box's data connection gives it."""

    def __init__(self, mk, upto):
        self.mk, self.upto, self.asked = mk, upto, []

    def disc_history(self, k, duration, size):
        self.asked.append((k, duration, size))
        out = []
        for d, bars in self.mk[k].items():
            if d >= self.upto:
                continue
            for s in range(0, len(bars), 30):
                ch = bars[s:s + 30]
                out.append((ch[0][0], ch[0][1], max(b[2] for b in ch), min(b[3] for b in ch), ch[-1][4], 0.0))
        return out


def drive(mk, start_i, stop_i=None, card=None, store=None, crash_at=None, quotes=True, local="MNQZ6"):
    """The black box's loop, minute by minute: the last five sessions' minutes kept (as discovery.py does), the minute
    just closed added, MNQ's quote fresh around its close; a look a second after each minute and a few in the flat."""
    store = store or Store()
    disc = N(b1={"MNQ": [], "QQQ": []}, quote={}, local={"MNQ": local, "QQQ": "QQQ"}, _x=store._x)
    card = card or B.B2Shadow(disc)
    card.d = disc
    gw = Gw(mk, DAYS[start_i])
    for di in range(start_i, stop_i or len(DAYS)):
        d = DAYS[di]
        hist = {k: [b for dd in DAYS[max(0, di - 5):di] for b in mk[k][dd]] for k in mk}
        for i, bar in enumerate(mk["MNQ"][d]):
            disc.b1 = {k: hist[k] + mk[k][d][:i + 1] for k in mk}
            now = bar[0] + 61.0
            if quotes:
                disc.quote = {"MNQ": {"bid": bar[4] - 0.25, "ask": bar[4] + 0.25, "at": now - 0.3}}
            card.tick(now, gw)
            if crash_at == (di, i):
                return card, store, gw
        card.tick(bar[0] + 60 * 3 + 5, gw)  # (after the close: the day kept and closed)
    return card, store, gw


class B2ShadowTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        m = market()
        cls.mk = {"MNQ": m, "QQQ": {d: [(t, o / 40, h / 40, l / 40, c / 40, v) for t, o, h, l, c, v in bars]
                                    for d, bars in m.items()}}
        cls.ref = reference(m)
        cls.card, cls.store, cls.gw = drive(cls.mk, 14)

    def test_1_the_engine_is_the_researchs_b2_run(self):
        mine = sorted((t["day"], t["side"], t["es"], t["xs"], t["bt_e"], t["bt_x"]) for t in self.card.trades.values())
        ref = sorted(r for r in self.ref if r[0] >= str(DAYS[14]))
        self.assertGreater(len(ref), 5)
        self.assertEqual(mine, ref)
        early = [t for t in self.card.trades.values() if t["day"] == "2026-11-27"]
        for t in early:
            self.assertLessEqual(t["xs"], 208)  # (12:58 on a 13:00 close)

    def test_1b_the_30_minute_history_gives_the_minutes_sigma(self):
        self.assertTrue(self.gw.asked and self.gw.asked[0][1:] == ("1 M", "30 mins"))
        for d in DAYS[9:14]:  # (the five sessions both kept: the minutes' copy replaced the half hours')
            k = str(d)
            st = B.day_stats(B.grid([(i, b) for i, b in enumerate(self.mk["MNQ"][d])], end_of(d)), end_of(d))
            hh = B.half_hour_stats([(s, *self.mk["MNQ"][d][s][1:2], max(b[2] for b in self.mk["MNQ"][d][s:s + 30]),
                                     min(b[3] for b in self.mk["MNQ"][d][s:s + 30]), self.mk["MNQ"][d][s + 29][4])
                                    for s in range(0, end_of(d), 30)], end_of(d))
            for a, b in zip(st["x"], hh["x"]):
                self.assertTrue(a == b or abs(a - b) < 1e-12)
            self.assertEqual(self.card.days["MNQ"][k]["src"], "1m")

    def test_2_live_fills_cost_and_parity(self):
        done = [t for t in self.card.trades.values() if t["status"] == "done"]
        self.assertTrue(done)
        for t in done:
            self.assertEqual(t["cost_pts"], 0.5)  # (half a point either side of the decision's close)
            self.assertEqual(t["pnl_bt"], round(t["side"] * (t["bt_x"] - t["bt_e"]) * 2 - 2.74, 2))
        v = self.card.view(self.mk["MNQ"][DAYS[-1]][-1][0] + 300.0)
        self.assertEqual(v["parity"]["entry_match"], 1.0)
        self.assertEqual(v["parity"]["day_agree"], 1.0)
        self.assertEqual(v["cost_pts"], 0.5)
        self.assertEqual(v["verdict"], "collecting")

    def test_3_causal_a_decision_never_moves_with_later_minutes(self):
        d = DAYS[20]
        seen = {}
        for upto in range(30, end_of(d) - 1):
            g = B.grid([(i, b) for i, b in enumerate(self.mk["MNQ"][d][:upto])], end_of(d))
            sess = json.loads(self.store._x("SELECT data FROM b2s_sessions WHERE inst='MNQ' AND day=?", (str(d),))[0][0])
            if not sess.get("eligible"):
                self.skipTest("an ineligible session")
            dec, _, _ = B.b2_session(g, sess["pc"], sess["sigma"], end_of(d))
            for m, act, side, *_ in dec:
                self.assertLessEqual(m, upto)  # (decided on the minute m-1, closed)
                self.assertEqual(seen.setdefault((m, act), side), side)

    def test_4_a_restart_replays_the_day_without_changing_a_decision(self):
        db = sqlite3.connect(":memory:", check_same_thread=False)
        card, store, gw = drive(self.mk, 14, 20, store=Store(db))
        i_mid = 200
        card2, _, _ = drive(self.mk, 20, 21, store=Store(db), crash_at=(20, i_mid))
        before = {k: dict(v) for k, v in card2.sess[("MNQ", str(DAYS[20]))]["decided"].items()}
        fresh = B.B2Shadow(N(b1={}, quote={}, local={"MNQ": "MNQZ6", "QQQ": "QQQ"}, _x=Store(db)._x))
        self.assertEqual(set(fresh.sess[("MNQ", str(DAYS[20]))]["decided"]), set(before))
        quiet = N(b1={k: [b for dd in DAYS[15:20] for b in self.mk[k][dd]] + self.mk[k][DAYS[20]][:i_mid + 31]
                      for k in self.mk}, quote={}, local={"MNQ": "MNQZ6", "QQQ": "QQQ"}, _x=fresh._x)
        fresh.d = quiet
        fresh.tick(self.mk["MNQ"][DAYS[20]][i_mid + 30][0] + 61.0, None)
        after = fresh.sess[("MNQ", str(DAYS[20]))]["decided"]
        for k, v in before.items():
            self.assertEqual(after[k]["live"], v["live"])  # (a fill taken stays; the replay never re-prices it)
        for k in set(after) - set(before):
            self.assertTrue(after[k]["late"])
            self.assertIsNone(after[k]["live"])

    def test_5_a_roll_waits_for_the_new_contracts_own_close(self):
        card, store, gw = drive(self.mk, 14, 16)
        disc = card.d
        d = DAYS[16]
        disc.local["MNQ"] = "MNQH7"
        disc.b1 = {"MNQ": self.mk["MNQ"][d][:40], "QQQ": disc.b1["QQQ"]}  # (the roll: the old minutes gone, none yet)
        card.tick(self.mk["MNQ"][d][39][0] + 61.0, None)
        S = card.sess[("MNQ", str(d))]
        self.assertEqual(S["why"], "roll: the prior close is another contract's")
        self.assertIsNone(S["pc"])
        disc.b1 = {k: [b for dd in DAYS[11:16] for b in self.mk[k][dd]] + self.mk[k][d][:41] for k in self.mk}
        card.tick(self.mk["MNQ"][d][40][0] + 61.0, None)  # (the new contract's five sessions read: its own close)
        S = card.sess[("MNQ", str(d))]
        self.assertEqual((S["con"], card.days["MNQ"][str(DAYS[15])]["con"]), ("MNQH7", "MNQH7"))
        self.assertEqual(S["pc"], self.mk["MNQ"][DAYS[15]][-1][4])
        self.assertNotEqual(S["why"], "roll: the prior close is another contract's")

    def test_5b_no_quote_no_live_fill_and_no_cost_counted(self):
        card, _, _ = drive(self.mk, 14, 22, quotes=False)
        done = [t for t in card.trades.values() if t["status"] == "done"]
        self.assertTrue(done)
        self.assertTrue(all(t.get("cost_pts") is None and t["live_e"] is None for t in done))
        self.assertIsNone(card.view(1.0)["cost_pts"])

    def test_6_the_rules_set_before_the_data(self):
        def sess(n, eligible=True):
            out = []
            for i in range(n):
                day = f"2027-{1 + i // 28:02d}-{1 + i % 28:02d}"
                for inst in ("MNQ", "QQQ"):
                    out.append({"inst": inst, "day": day, "closed": True, "eligible": eligible, "gap": 0.004,
                                "rvp": 0.2, "decisions": [[60, "enter", 1], [120, "exit", 1]] if i % 2 else []})
            return out

        def trades(n, cost, pnl):
            return [{"day": f"2027-{1 + i // 28:02d}-{1 + i % 28:02d}", "status": "done", "cost_pts": cost,
                     "pnl_live": pnl, "pnl_bt": pnl} for i in range(1, n, 2)]

        self.assertEqual(B.verdict(sess(59), trades(59, 4.0, -100))["verdict"], "collecting")
        v = B.verdict(sess(60), trades(60, 3.2, 10))
        self.assertEqual(v["verdict"], "DROP")
        self.assertIn("execution", v["why"][0])
        v = B.verdict(sess(60), trades(60, 1.0, -50))  # (30 trades x -50 = -1,500 < -1,208 at 60)
        self.assertEqual(v["verdict"], "DROP")
        self.assertIn("tripwire", v["why"][0])
        self.assertEqual(B.verdict(sess(90), trades(90, 1.0, 5))["verdict"], "GO")
        self.assertEqual(B.verdict(sess(90), trades(90, 2.0, 5))["verdict"], "extend")
        self.assertEqual(B.verdict(sess(75), trades(75, 2.0, 5))["verdict"], "collecting")
        bad = sess(90)
        for s in bad:
            if s["inst"] == "QQQ" and s["decisions"]:
                s["decisions"] = [[60, "enter", -1], [120, "exit", -1]]
        self.assertEqual(B.verdict(bad, trades(90, 1.0, 5))["verdict"], "DROP")
        self.assertEqual(B.RULES["exec_pass_pts"], 1.5)
        self.assertEqual(B.RULES["entry_match_go"], 0.85)

    def test_7_never_an_order_and_isolated_from_the_black_box(self):
        src = open(os.path.join(ROOT, "polybot", "b2shadow.py"), encoding="utf-8").read()
        self.assertEqual(set(re.findall(r"\bgw\.(\w+)", src)), {"disc_history"})
        self.assertNotRegex(src, r"placeOrder|cancelOrder|place_order|submit|from \.ibkr|import ibkr|orders")
        from tests.test_discovery import FakeGw, engine, market as dmarket, run, DAYS as DD, open_ts as dopen
        gw, clock = FakeGw(dmarket()), {"t": 0.0}
        eng = engine(gw, clock)
        self.assertIsNotNone(eng.b2)
        eng.b2.tick = lambda *a: 1 / 0
        run(gw, clock, eng, dopen(DD[2]) + 40 * 60)
        self.assertTrue(eng.b1["MNQ"])
        self.assertIn("ZeroDivisionError", eng.b2.error)
        self.assertIn("b2", eng.summary(fresh_for=0))


if __name__ == "__main__":
    unittest.main()
