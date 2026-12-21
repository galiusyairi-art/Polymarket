"""1.605 (the owner & advisor, 18.12.2026, test #1): the daily summary's "מסחר חצי-אוטומטי (רדאר)" section: the KPIs
(count, $ and % P&L, the win rate, armed against the owner's own entries), the full positions table, LIVE and PAPER
never mixed, SIM never in the mail (the owner 19.12.2026: data only), an open position as "פתוח" with its price now. The radar's table is the real one (radar_trades, on
SQLite), the semi robot's ledger a real CSV of its columns."""
import csv
import datetime as dt
import os
import re
import sqlite3
import tempfile
import threading
import unittest
from types import SimpleNamespace
from zoneinfo import ZoneInfo

from polybot import atlas_mail as AM, radar_semi as RS, radar_trade as RT

NY = ZoneInfo("America/New_York")
DAY = dt.date(2026, 12, 17)  # (a Thursday)


def at(h, m, day=DAY):
    return dt.datetime.combine(day, dt.time(h, m), NY).timestamp()


class Trade:
    """The trading mode's table as RadarTrade keeps it (its own _rows / _insert on SQLite), its quotes given."""
    _rows, _insert = RT.RadarTrade._rows, RT.RadarTrade._insert

    def __init__(self):
        self.db = sqlite3.connect(":memory:", check_same_thread=False)
        self.db.execute(RT.SCHEMA)
        self.quotes = {}

    def _x(self, sql, args=()):
        return self.db.execute(sql, args).fetchall()

    def _quote(self, sym):
        return dict(self.quotes.get(sym) or {})


class Semi:
    """The semi robot's parts the mail reads: its ledger (a real CSV), its SIM book, its base unit, the sources."""
    ledger = RS.RadarSemi.ledger

    def __init__(self, path, unit=3000.0):
        self.csv_path, self.book, self.src, self.unit, self.rows = path, {}, {}, unit, []

    def log(self, **r):
        self.rows.append(r)
        with open(self.csv_path, "w", newline="", encoding="utf-8") as fh:
            w = csv.DictWriter(fh, fieldnames=RS.CSV_COLS)
            w.writeheader()
            for x in self.rows:
                w.writerow({k: ("" if x.get(k) is None else x.get(k)) for k in RS.CSV_COLS})

    def _sim(self):
        return dict(self.book)

    def settings(self):
        return {"entry_usd": self.unit}

    def source_of(self, tid):
        return self.src.get(tid, "trade_mode")


def fill(of, qty, price, order, t):
    return {"kind": "fill", "of": of, "qty": qty, "price": price, "order": order, "t": t}


class SemiMailTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.trade, self.semi = Trade(), Semi(os.path.join(self.tmp.name, RS.CSV_NAME))
        self.atlas = SimpleNamespace(radar=SimpleNamespace(trade=self.trade, semi=self.semi))
        n = SimpleNamespace(cfg=SimpleNamespace(timezone="Europe/Vienna"), url="")
        self.M = AM.AtlasMail(n, self.atlas)
        self.now = at(17, 30)
        T = self.trade
        # LIVE: AAPL armed, out on its ceiling +$20; TSLA the flame, an add, out on its stop -$40; MSFT the trading
        # mode's own, still open (bid 210: +$50)
        a = T._insert({"sym": "AAPL", "side": "long", "mode": "live", "status": "closed", "opened": at(10, 0), "closed": at(10, 30),
                       "qty": 0, "entry_qty": 10, "avg": 100.0, "exit_qty": 10, "exit_avg": 102.0, "pnl": 20.0,
                       "events": [fill("entry", 10, 100.0, 1, at(10, 0)), fill("close", 10, 102.0, 3, at(10, 30))]})
        t = T._insert({"sym": "TSLA", "side": "long", "mode": "live", "status": "closed", "opened": at(11, 0), "closed": at(11, 40),
                       "qty": 0, "entry_qty": 40, "avg": 50.5, "exit_qty": 40, "exit_avg": 49.5, "pnl": -40.0,
                       "ids": {"parent": 4, "stop": 5, "adds": [6]},
                       "events": [fill("entry", 20, 50.0, 4, at(11, 0)), fill("add", 20, 51.0, 6, at(11, 10)),
                                  fill("stop", 40, 49.5, 5, at(11, 40))]})
        T._insert({"sym": "MSFT", "side": "long", "mode": "live", "status": "open", "opened": at(12, 0), "qty": 5,
                   "entry_qty": 5, "avg": 200.0, "events": [fill("entry", 5, 200.0, 7, at(12, 0))]})
        T._insert({"sym": "OLD", "side": "long", "mode": "live", "status": "closed", "opened": at(10, 0, DAY - dt.timedelta(days=1)),
                   "closed": at(11, 0, DAY - dt.timedelta(days=1)), "qty": 0, "entry_qty": 1, "avg": 10.0, "pnl": 999.0})
        T._insert({"sym": "NOPE", "side": "long", "mode": "live", "status": "cancelled", "opened": at(13, 0), "qty": 0, "entry_qty": 0})
        # PAPER (IBKR's demo account): NVDA +$5, never with the real money's
        T._insert({"sym": "NVDA", "side": "long", "mode": "paper", "status": "closed", "opened": at(14, 0), "closed": at(14, 5),
                   "qty": 0, "entry_qty": 1, "avg": 100.0, "exit_qty": 1, "exit_avg": 105.0, "pnl": 5.0})
        T.quotes["MSFT"] = {"bid": 210.0, "ask": 210.1, "last": 210.05}
        self.semi.src = {a: "armed", t: "flame"}
        S = self.semi
        S.log(ts=at(10, 30, ) + 1, mode="LIVE", sym="AAPL", event="exit", qty=10, price=102.0, avg=100.0, exit_reason="ceiling", pnl=20.0)
        # SIM: PLTR armed, stopped -$24.18; AMD the flame, an add, out by hand +$30; INTC an old row (no source) +$1;
        # META armed, open (bid 495: -$20)
        S.log(ts=at(10, 5), mode="SIM", sym="PLTR", event="entry", qty=39, price=100.02, total_qty=39, avg=100.02, source="armed", side="long")
        S.log(ts=at(10, 50), mode="SIM", sym="PLTR", event="exit", qty=39, price=99.4, total_qty=0, avg=100.02, exit_reason="stop", pnl=-24.18, side="long")
        S.log(ts=at(11, 5), mode="SIM", sym="AMD", event="entry", qty=10, price=150.0, total_qty=10, avg=150.0, source="flame", side="long")
        S.log(ts=at(11, 15), mode="SIM", sym="AMD", event="add", qty=10, price=151.0, total_qty=20, avg=150.5, adds_count=1, side="long")
        S.log(ts=at(11, 45), mode="SIM", sym="AMD", event="exit", qty=20, price=152.0, total_qty=0, avg=150.5, adds_count=1,
              exit_reason="manual", pnl=30.0, side="long")
        S.log(ts=at(12, 5), mode="SIM", sym="INTC", event="entry", qty=10, price=20.0, total_qty=10, avg=20.0, side="long")
        S.log(ts=at(12, 25), mode="SIM", sym="INTC", event="exit", qty=10, price=20.1, total_qty=0, avg=20.0, exit_reason="ceiling", pnl=1.0, side="long")
        S.log(ts=at(13, 0), mode="SIM", sym="META", event="entry", qty=4, price=500.0, total_qty=4, avg=500.0, source="armed", side="long")
        S.book = {"META": {"qty": 4, "avg": 500.0, "stop": 490.0, "entry_ts": at(13, 0), "adds": 0, "side": "long", "source": "armed"}}
        T.quotes["META"] = {"bid": 495.0, "ask": 495.2, "last": 495.1}

    def test_213_ibkrs_commissions_taken_once(self):
        # (1.613, the review: the trade's pnl is net of its commissions since 1.612: never less them again)
        T = self.trade
        T._insert({"sym": "INTC", "side": "short", "mode": "live", "status": "closed", "opened": at(15, 0), "closed": at(15, 10),
                   "qty": 0, "entry_qty": 172, "avg": 58.135, "exit_qty": 172, "exit_avg": 58.145, "pnl": -5.72,
                   "events": [fill("entry", 172, 58.135, 21, at(15, 0)), fill("close", 172, 58.145, 22, at(15, 10)),
                              {"kind": "fee", "exec": "a", "usd": 2.0, "t": at(15, 0)},
                              {"kind": "fee", "exec": "b", "usd": 2.0, "t": at(15, 10)}]})
        self.semi.log(ts=at(15, 10) + 30, mode="LIVE", sym="INTC", event="exit", qty=172, price=58.145, avg=58.135,
                      exit_reason="manual", pnl=-5.72, commission=4.0)
        day, ps = AM.semi_positions(self.atlas, self.now)
        p = next(p for p in ps if p["sym"] == "INTC" and p["mode"] == "LIVE")
        self.assertAlmostEqual(p["fees"], 4.0)
        self.assertAlmostEqual(p["pnl"], -1.72)  # (before the commissions)
        self.assertAlmostEqual(p["net"], -5.72)  # (as IBKR shows it)

    def blocks(self, html):
        """The section cut into its modes' blocks (each starts at its label)."""
        sec = html[html.index("סמי אטלס (המסחר החצי-אוטומטי ברדאר)"):]
        marks = [(sec.index(lbl), m) for m, lbl, _, _ in AM.SEMI_MODES if lbl in sec]
        marks.sort()
        return {m: sec[i:(marks[k + 1][0] if k + 1 < len(marks) else len(sec))] for k, (i, m) in enumerate(marks)}

    @staticmethod
    def text(h):
        t = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", h))
        return t.replace("( ", "(").replace(" )", ")")

    @staticmethod
    def rows(block):
        """The positions table's rows (after its header)."""
        return re.findall(r"<tr><td.*?</tr>", block[block.index(">סימול"):])

    def test_the_kpis_of_each_mode(self):
        day, ps = AM.semi_positions(self.atlas, self.now)
        self.assertEqual(day, DAY)
        live = [p for p in ps if p["mode"] == "LIVE"]
        self.assertEqual(sorted(p["sym"] for p in live), ["AAPL", "MSFT", "TSLA"])  # (yesterday's and the never filled: out)
        K = AM.semi_kpis(live, 3000.0)
        self.assertEqual((K["closed"], K["open"]), (2, 1))
        self.assertAlmostEqual(K["total"], 30.0)  # (+20 - 40 + the open +50)
        self.assertAlmostEqual(K["pct"], 30.0 / (1000 + 2020 + 1000))  # (Σ result / Σ avg × shares)
        self.assertAlmostEqual(K["unit_pct"], 0.01)
        self.assertEqual((K["wins"], K["n"]), (1, 2))
        self.assertEqual((K["avg_win"], K["avg_loss"]), (20.0, -40.0))
        self.assertEqual(K["groups"]["armed"], {"n": 1, "closed": 1, "wins": 1, "net": 20.0})
        self.assertEqual(K["groups"]["manual"], {"n": 2, "closed": 1, "wins": 0, "net": 10.0})  # (the flame and the trading mode)
        self.assertFalse(K["fees_known"])  # (IBKR's fills carry no commission: said "before commissions")
        B = self.blocks(self.M._semi_section(self.now))
        L = self.text(B["LIVE"])
        for want in ("סגורות: 2 | פתוחות: 1", "+$30.00", "+0.7% על הכסף שהושקע", "+1.0% מיחידת הבסיס ($3,000)",
                     "50.0% (1/2)", "רווח ממוצע +$20.00", "הפסד ממוצע -$40.00", "לפני עמלות",
                     "כניסה דרוכה (Armed ▲) 1 פוזיציות · הצלחה 100% (1/1) · +$20.00",
                     "כניסה ידנית (אייקון / מצב מסחר) 2 פוזיציות · הצלחה 0% (0/1) · +$10.00"):
            self.assertIn(want, L)
        # (SIM: still read and figured, the data kept; never in the mail)
        Ks = AM.semi_kpis([p for p in ps if p["mode"] == "SIM"], 3000.0)
        self.assertEqual((Ks["closed"], Ks["open"]), (3, 1))
        self.assertAlmostEqual(Ks["total"], -13.18)  # (-24.18 + 30 + 1 - 20)
        self.assertEqual((Ks["wins"], Ks["n"]), (2, 3))
        self.assertEqual(Ks["groups"]["unknown"]["n"], 1)  # (the old row)
        self.assertNotIn("SIM", B)
        self.assertIn("+$5.00", self.text(B["PAPER"]))

    def test_the_positions_table_every_column(self):
        B = self.blocks(self.M._semi_section(self.now))
        L = B["LIVE"]
        for col in ("סימול", "מצב (LIVE/PAPER)", "מקור כניסה (דריכה ▲ / אייקון)", "שעת כניסה", "שעת יציאה / פתוח",
                    "כמות (+ חיזוקים)", "מחיר כניסה ממוצע", "מחיר יציאה / נוכחי", "P&amp;L ($)", "P&amp;L (%)",
                    "סיבת יציאה (תקרה / סטופ / ידני)"):
            self.assertIn(f">{col}", L)
        self.assertIn("ניו יורק", L)
        rows = {self.text(r).split()[0]: self.text(r) for r in self.rows(L)}
        self.assertEqual(set(rows), {"AAPL", "TSLA", "MSFT"})
        aapl = rows["AAPL"]
        for want in ("LIVE", "▲ דריכה", "10:00", "10:30", "$100.00", "$102.00", "+$20.00", "+2.0%", "🔺 תקרה"):
            self.assertIn(want, aapl)
        tsla = rows["TSLA"]
        for want in ("🔥 אייקון", "11:00", "11:40", "20 +1 חיזוק = 40", "$50.50", "$49.50", "-$40.00", "🛑 סטופ"):
            self.assertIn(want, tsla)
        self.assertIn("🖐 מצב מסחר", rows["MSFT"])
        sec = self.text(self.M._semi_section(self.now))
        for sym in ("PLTR", "AMD", "INTC", "META"):  # (the SIM positions: never in the mail)
            self.assertNotIn(sym, sec)
        self.assertNotIn("סימולציה", sec)

    def test_an_open_position_says_open_and_its_price_now(self):
        B = self.blocks(self.M._semi_section(self.now))
        msft = next(self.text(r) for r in self.rows(B["LIVE"]) if "MSFT" in r)
        for want in ("12:00", "פתוח", "עכשיו $210.00", "+$50.00", "+5.0%"):
            self.assertIn(want, msft)
        self.assertNotIn("META", self.text(self.M._semi_section(self.now)))  # (SIM's open position: not in the mail)

    def test_sim_and_live_never_mix(self):
        before = self.blocks(self.M._semi_section(self.now))
        # a big SIM loss: the LIVE block and its figures as they were
        self.semi.log(ts=at(15, 0), mode="SIM", sym="BA", event="entry", qty=10, price=200.0, total_qty=10, avg=200.0, source="armed")
        self.semi.log(ts=at(15, 10), mode="SIM", sym="BA", event="exit", qty=10, price=100.0, total_qty=0, avg=200.0,
                      exit_reason="stop", pnl=-1000.0)
        after = self.blocks(self.M._semi_section(self.now))
        self.assertEqual(before, after)  # (a SIM loss: the mail exactly as it was)
        self.assertNotIn("-$1,013.18", self.M._semi_section(self.now))
        # a LIVE loss: in LIVE's block only
        self.trade._insert({"sym": "BA", "side": "long", "mode": "live", "status": "closed", "opened": at(15, 20),
                            "closed": at(15, 30), "qty": 0, "entry_qty": 10, "avg": 200.0, "exit_qty": 10, "exit_avg": 150.0,
                            "pnl": -500.0})
        again = self.blocks(self.M._semi_section(self.now))
        self.assertEqual(after["PAPER"], again["PAPER"])
        self.assertIn("-$470.00", self.text(again["LIVE"]))

    def test_both_daily_mails_carry_it_and_an_empty_day_says_so(self):
        A = self.atlas
        A.live_book = lambda now=None: {"connected": True, "account": "U1", "value": 1.0, "cash": 1.0,
                                        "atlas": {"positions": [], "today": 0.0, "week": 0.0, "month": 0.0, "open_risk": 0.0, "value": 0.0}}
        A.paper_view = lambda: {}
        A.settings = lambda: {"account": 100_000}
        A.eq = SimpleNamespace(lock=threading.Lock(), prepared={})
        A.brain = lambda: {}
        for mode in ("live", "sim"):
            _, body = self.M.daily_mail(self.now, mode)
            self.assertIn("סמי אטלס (המסחר החצי-אוטומטי ברדאר)", body)
            self.assertIn("MSFT", body)
        A.live_book = lambda now=None: {"never": True}
        self.assertIn("MSFT", self.M.daily_mail(self.now, "live")[1])
        # the next morning in Vienna (04:00 in New York): still the day before's; a day with nothing: one line
        self.assertIn("MSFT", self.M._semi_section(at(4, 0, DAY + dt.timedelta(days=1))))
        empty = AM.AtlasMail(self.M.n, SimpleNamespace(radar=SimpleNamespace(trade=Trade(), semi=Semi(os.path.join(self.tmp.name, "x.csv")))))
        self.assertIn("לא היו היום פוזיציות בסמי", empty._semi_section(self.now))
        # no radar at all (an older Atlas): the summary goes without the section, never fails
        self.assertEqual(AM.AtlasMail(self.M.n, SimpleNamespace())._semi_section(self.now)[:3], "<h2")


    def test_the_daily_summary_carries_semi_in_full_and_no_deribit(self):
        """(1.607, the owner 20.12.2026: "במייל סיכום יומי. תוריד את דרביט ... תוסיף למייל סיכום היומי סיכום מלא של
        הסמי"): the 22:15 summary has Semi Atlas, each mode's figures and table, its result in the preheader, and no
        Deribit part (even with the pilot there); SIM never in it."""
        from polybot.mail_center import MailCenter
        n = SimpleNamespace(atlas_mail=self.M, url="", engine=SimpleNamespace(
            fairbot=None, papertests=SimpleNamespace(deribit=SimpleNamespace(view=lambda now: 1 / 0))))
        subject, body = MailCenter(n).daily_mail(self.now, None)
        self.assertIn("🎯 סמי אטלס (המסחר החצי-אוטומטי ברדאר) · 17.12", body)
        B = self.blocks(body)
        self.assertEqual(sorted(B), ["LIVE", "PAPER"])
        for sym in ("AAPL", "TSLA", "MSFT"):
            self.assertIn(sym, self.text(B["LIVE"]), sym)
        for x in ("אחוז הצלחה", "פירוט לפי סוג כניסה", "סיבת יציאה", "מחיר כניסה ממוצע"):
            self.assertIn(x, body, x)
        for x in ("דרביט", "🐸", "PLTR", "META", "לא הצלחתי לקרוא"):
            self.assertNotIn(x, body, x)
        self.assertIn("סמי LIVE", body)  # (the preheader: each mode's result apart)
        self.assertIn("סמי PAPER", body)


if __name__ == "__main__":
    unittest.main()
