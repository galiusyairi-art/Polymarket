"""1.585 (the owner, 15.12.2026: "build the window and the two shadow cards"): the late salvage and the re-signal, shadow
only, and the position's window (sell = lock, to the cent; the sale only by a confirmed click, never under its price)."""
import os
import tempfile
import unittest

NOW = 1797000000.0


class NoOrders:
    """A wallet that fails the test on any order: the shadow cards must never trade."""
    _balance = None

    def configured(self):
        return True

    def stopped(self):
        return None

    def balance(self):
        return 100.0

    def buy_token(self, *a, **k):
        raise AssertionError("a shadow card bought")

    def sell(self, *a, **k):
        raise AssertionError("a shadow card sold")

    def token_balance(self, token):
        return 12.5


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.books = {}
        self.calls = []

        def get(url, body=None, **k):
            self.calls.append(url)
            if url.endswith("/books"):
                return [dict(self.books[x["token_id"]], asset_id=x["token_id"]) for x in body if x["token_id"] in self.books]
            if "/book?token_id=" in url:
                return self.books.get(url.split("=")[-1]) or {}
            if "get_tradingview_chart_data" in url:
                return {"result": {"ticks": [], "open": [], "close": []}}
            if "gamma" in url and "condition_ids=" in url:
                cid = url.split("condition_ids=")[-1]
                return [{"conditionId": cid, "clobTokenIds": f'["Y{cid}", "N{cid}"]'}]
            return None
        from polybot import papertests as P
        self.P = P
        self.T = P.PaperTests(os.path.join(self.tmp.name, "p.sqlite"), get=get)
        self.D = self.T.deribit
        self.T.trader = NoOrders()

    def tearDown(self):
        self.tmp.cleanup()

    def book(self, tok, bids=(), asks=()):
        self.books[tok] = {"bids": [{"price": str(p), "size": str(z)} for p, z in bids],
                           "asks": [{"price": str(p), "size": str(z)} for p, z in asks]}

    def signal(self, cid, ts, expiry, side="yes", price=0.5, cur="BTC", outcome=None, size=100.0):
        self.T.db.execute("INSERT INTO ld_signals (ts,cur,cid,expiry,strike,side,price,size,model,gap,hours,fee,token,outcome) VALUES "
                          "(?,?,?,?,?,?,?,?,?,?,?,?,?,?)", (ts, cur, cid, expiry, 90000, side, price, size, price + 0.06, 0.06,
                                                            (expiry - ts) / 3600, 0.0, "t" + cid, outcome))
        self.T.db.commit()
        return self.T.db.execute("SELECT id FROM ld_signals WHERE cid=?", (cid,)).fetchone()[0]


class TestSalvage(Base):
    def test_the_last_hour_once_a_minute_at_the_real_bid(self):
        D = self.D
        D._card_since("deribit_salvage", NOW - 100)
        D._exit_save(lambda x: x.setdefault("since", NOW - 86400))
        self.signal("a", NOW - 3600, NOW + 1800)  # (in its last hour, $5 at 50c = 10 shares)
        self.signal("b", NOW - 3600, NOW + 7200)  # (two hours left: not watched)
        self.signal("c", NOW - 3600, NOW + 1200)  # (its last hour, but not down)
        D.exit_enroll(NOW)
        self.book("ta", bids=[(0.30, 4), (0.20, 50)], asks=[(0.34, 10)])  # (10 x 30c = $3 <= 70% of $5: fires; 4 shares: not covered)
        self.book("tb", bids=[(0.10, 100)], asks=[(0.12, 100)])
        self.book("tc", bids=[(0.45, 100)], asks=[(0.47, 100)])
        D.salvage_watch(NOW)
        rows = {r[0]: r for r in self.T.db.execute("SELECT s.cid, v.checks, v.ts, v.bid, v.size, v.mid, v.cover, v.got FROM drb_salvage v "
                                                     "JOIN ld_signals s ON s.id = v.sig_id")}
        self.assertEqual(set(rows), {"a", "c"})
        self.assertEqual(rows["a"][1:7], (1, NOW, 0.30, 4.0, 0.32, 0))
        self.assertIsNone(rows["c"][2])
        D.salvage_watch(NOW + 30)  # (not a minute yet)
        self.assertEqual(self.T.db.execute("SELECT checks FROM drb_salvage v JOIN ld_signals s ON s.id = v.sig_id WHERE s.cid='c'").fetchone()[0], 1)
        self.book("tc", bids=[(0.30, 100)], asks=[(0.31, 100)])
        D.salvage_watch(NOW + 60)
        c = self.T.db.execute("SELECT v.checks, v.ts, v.cover, v.got FROM drb_salvage v JOIN ld_signals s ON s.id = v.sig_id WHERE s.cid='c'").fetchone()
        self.assertEqual(c[:3], (2, NOW + 60, 1))
        self.assertAlmostEqual(c[3], 3.0, places=6)  # (no fee: 10 x 30c)
        a = self.T.db.execute("SELECT v.checks, v.ts FROM drb_salvage v JOIN ld_signals s ON s.id = v.sig_id WHERE s.cid='a'").fetchone()
        self.assertEqual(a, (1, NOW))  # (fired once: not read again)

    def test_an_empty_book_fires_only_twice_in_a_row(self):
        D = self.D
        D._card_since("deribit_salvage", NOW - 100)
        D._exit_save(lambda x: x.setdefault("since", NOW - 86400))
        self.signal("e", NOW - 3600, NOW + 1800)
        D.exit_enroll(NOW)
        self.book("te", bids=[], asks=[(0.9, 10)])
        D.salvage_watch(NOW)
        q = "SELECT v.checks, v.ts FROM drb_salvage v JOIN ld_signals s ON s.id = v.sig_id WHERE s.cid='e'"
        self.assertEqual(self.T.db.execute(q).fetchone(), (1, None))  # (once: maybe a glitch)
        self.book("te", bids=[(0.45, 100)], asks=[(0.47, 100)])
        D.salvage_watch(NOW + 60)
        self.book("te", bids=[], asks=[(0.9, 10)])
        D.salvage_watch(NOW + 120)
        self.assertEqual(self.T.db.execute(q).fetchone(), (3, None))  # (the read before had bids)
        D.salvage_watch(NOW + 180)
        self.assertEqual(self.T.db.execute(q).fetchone(), (4, NOW + 180))

    def test_its_verdict_by_the_rules_set_beforehand(self):
        D = self.D
        since = NOW - 30 * 86400
        D._card_since("deribit_salvage", since)
        D._exit_save(lambda x: x.setdefault("since", since))
        D.set(budget=1000, per_expiry=500, per_hour=1000)
        # 45 losers, each in its own coin and expiry, sold at 20c in their last hour (covered), against $0 at the end
        for i in range(45):
            exp = since + 86400 + i * 50000
            sid = self.signal(f"x{i}", exp - 20 * 3600, exp, outcome=0.0, cur="BTC" if i % 2 else "ETH")
            D.exit_enroll(NOW)
            self.T.db.execute("INSERT INTO drb_salvage (sig_id, checks, ts, bid, size, mid, value, got, cover) VALUES (?,?,?,?,?,?,?,?,?)",
                              (sid, 30, exp - 1800, 0.20, 50, 0.205, 2.0, 2.0, 1))
        self.T.db.commit()
        c = D.salvage_card(NOW, fresh=True)
        self.assertEqual((c["fires"], c["sales"], c["groups"]), (45, 45, 45))
        self.assertAlmostEqual(c["gain"], 45 * 2.0, places=6)
        self.assertEqual((c["won"], c["cover"], c["gap_cents"]), (0.0, 1.0, 0.5))
        self.assertEqual(c["p"], 0.0)
        self.assertEqual(c["verdict"], "go")
        D.salvage_judge(NOW)
        self.assertEqual(D._card_state("deribit_salvage")["verdict"]["verdict"], "go")
        # one in four were winners after all, sold: over 15% -> it would have been a DROP; but a verdict once given stays
        self.T.db.execute("UPDATE ld_signals SET outcome = 1.0 WHERE id % 4 = 0")
        self.T.db.commit()
        self.assertEqual(D.salvage_card(NOW + 1, fresh=True)["verdict"], "go")
        D._card_save("deribit_salvage", lambda x: x.pop("verdict"))
        c = D.salvage_card(NOW + 2, fresh=True)
        self.assertGreater(c["won"], 0.15)
        self.assertEqual(c["verdict"], "drop")

    def test_eighty_without_a_go_is_a_drop(self):
        # (1.586, the owner: "yes, add a limit of 80") a gain, but the bid never covered the shares: neither GO nor DROP at 40
        D = self.D
        since = NOW - 60 * 86400
        D._card_since("deribit_salvage", since)
        D._exit_save(lambda x: x.setdefault("since", since))
        D.set(budget=1000, per_expiry=500, per_hour=1000)

        def add(i):
            exp = since + 86400 + i * 50000
            sid = self.signal(f"y{i}", exp - 20 * 3600, exp, outcome=0.0, cur="BTC" if i % 2 else "ETH")
            D.exit_enroll(NOW)
            self.T.db.execute("INSERT INTO drb_salvage (sig_id, checks, ts, bid, size, mid, value, got, cover) VALUES (?,?,?,?,?,?,?,?,?)",
                              (sid, 30, exp - 1800, 0.20, 50, 0.205, 2.0, 2.0, 1 if i % 3 else 0))
            self.T.db.commit()
        for i in range(45):
            add(i)
        c = D.salvage_card(NOW, fresh=True)
        self.assertEqual(c["verdict"], "extend")  # (cover 2/3 < 80%)
        for i in range(45, 80):
            add(i)
        c = D.salvage_card(NOW, fresh=True)
        self.assertEqual((c["fires"], c["verdict"]), (80, "drop"))

    def test_too_few_is_still_collecting(self):
        D = self.D
        D._card_since("deribit_salvage", NOW - 86400)
        c = D.salvage_card(NOW, fresh=True)
        self.assertEqual((c["verdict"], c["fires"]), ("collecting", 0))
        self.assertLess(c["progress"], 1)


class TestResignal(Base):
    def sig(self, cid, side="yes", expiry=NOW + 20 * 3600, gap=0.06, model=0.6):
        return {"cid": cid, "cur": "BTC", "strike": 90000, "expiry": expiry, "side": side, "price": 0.5, "size": 100.0,
                "model": model, "gap": gap, "fee": 0.0, "token": "t" + cid}

    def test_which_count(self):
        D = self.D
        started = []
        import threading
        real = threading.Timer

        class T0:
            def __init__(self, s, fn, args):
                started.append((fn, args))
                self.daemon = True

            def start(self):
                pass
        threading.Timer = T0
        try:
            self.signal("m", NOW - 7 * 3600, NOW + 20 * 3600)
            self.assertIsNone(D.on_resignal(self.sig("m", side="no"), NOW))  # (the other side)
            self.assertIsNone(D.on_resignal(self.sig("m", expiry=NOW + 30 * 3600), NOW))  # (a day or more left)
            self.assertIsNone(D.on_resignal(self.sig("m", gap=0.2), NOW))  # (the model's error: the pilot wouldn't buy)
            self.assertIsNone(D.on_resignal(self.sig("zz"), NOW))  # (never signalled)
            self.assertIsNone(D.on_resignal(self.sig("m"), NOW - 2 * 3600))  # (still the signal's own first 6 h)
            r1 = D.on_resignal(self.sig("m"), NOW)
            self.assertIsNotNone(r1)
            self.assertIsNone(D.on_resignal(self.sig("m"), NOW + 600))  # (one in each 6 h)
            self.assertIsNotNone(D.on_resignal(self.sig("m"), NOW + 6 * 3600))
            self.assertEqual(len(started), 2)
        finally:
            threading.Timer = real
        # the recheck: $5 still there at the price, 10 s on
        self.book("tm", asks=[(0.50, 12), (0.51, 100)])
        D._resig_recheck(r1, "tm", 0.5, NOW + 10)
        self.assertEqual(self.T.db.execute("SELECT r_ok, r_shares FROM drb_resignal WHERE id=?", (r1,)).fetchone(), (1, 12.0))
        self.book("tm", asks=[(0.50, 6), (0.51, 100)])
        D._resig_recheck(r1, "tm", 0.5, NOW + 10)
        self.assertEqual(self.T.db.execute("SELECT r_ok FROM drb_resignal WHERE id=?", (r1,)).fetchone()[0], 0)

    def test_its_verdict(self):
        D = self.D
        since = NOW - 20 * 86400
        D._card_since("deribit_resignal", since)
        for i in range(45):
            exp = since + 86400 + i * 30000
            cid = f"r{i}"
            self.signal(cid, exp - 30 * 3600, exp, outcome=1.0 if i % 5 else 0.0, cur="ETH" if i % 2 else "BTC")
            self.T.db.execute("INSERT INTO drb_resignal (ts, sig_id, cid, cur, strike, expiry, side, price, size, model, gap, fee, token, win, "
                              "want, r_ts, r_ok) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                              (exp - 10 * 3600, 1, cid, "ETH" if i % 2 else "BTC", 90000, exp, "yes", 0.5, 100, 0.6, 0.06, 0.0, "t", 3, 5.0,
                               exp - 10 * 3600 + 10, 1))
        self.T.db.commit()
        c = D.resig_card(NOW, fresh=True)
        self.assertEqual((c["n"], c["groups"]), (45, 45))
        self.assertAlmostEqual(c["total"], 36 * 5.0 - 9 * 5.0, places=6)  # (+$5 on each of 36 wins, -$5 on each of 9 losses)
        self.assertEqual(c["fill"], 1.0)
        self.assertGreaterEqual(c["p"], 0.9)
        self.assertEqual(c["verdict"], "go")
        D.resig_judge(NOW)
        self.assertEqual(D._card_state("deribit_resignal")["verdict"]["verdict"], "go")
        # the opposite: losing -> DROP (a fresh state)
        D._card_save("deribit_resignal", lambda x: x.pop("verdict"))
        self.T.db.execute("UPDATE ld_signals SET outcome = 1 - outcome")
        self.T.db.commit()
        self.assertEqual(D.resig_card(NOW + 1, fresh=True)["verdict"], "drop")


class TestWindow(Base):
    def open_position(self, side="yes", price=0.6, shares=12.5, paid=7.5, expiry=NOW + 30 * 3600):
        sid = self.signal("w", NOW - 3600, expiry, side=side, price=price)
        self.T.db.execute("INSERT INTO drb_live (ts, sig_id, cid, cur, strike, expiry, side, price, fee, shares, paid, status) VALUES "
                          "(?,?,?,?,?,?,?,?,?,?,?,'filled')", (NOW - 3600, sid, "w", "BTC", 90000, expiry, side, price, 0.0, shares, paid))
        self.T.db.commit()
        return self.T.db.execute("SELECT id FROM drb_live").fetchone()[0]

    def test_sell_and_lock_are_the_same_to_the_cent(self):
        pid = self.open_position()
        D = self.D
        D._model_now = lambda *a: 0.55
        # one book: Yes bids 40c x 5, 38c x 100; so No asks 60c x 5, 62c x 100
        self.book("Yw", bids=[(0.40, 5), (0.38, 100)], asks=[(0.42, 50)])
        self.book("Nw", bids=[(0.58, 50)], asks=[(0.60, 5), (0.62, 100)])
        w = D.window(pid, NOW)
        self.assertEqual((w["n"], w["held"]), (12.5, 12.5))
        self.assertEqual(w["sell"]["got"], round(5 * 0.40 + 7.5 * 0.38, 2))
        self.assertEqual(w["sell"]["limit"], 0.38)
        self.assertEqual(w["lock"]["merge"], 12.5)
        self.assertEqual(w["lock"]["vs_sell"], 0.0)
        self.assertEqual(w["lock"]["locked"], w["sell"]["pnl"])
        self.assertLess(w["lock"]["locked"], 0)  # (a losing position: the warning's case)
        self.assertEqual(w["books"]["own"]["bid"], {"best": 0.40, "shares": 5.0, "d1": 2.0, "d2": 40.0})
        self.assertEqual((w["model"], w["mid"]), (0.55, 0.41))
        self.assertEqual(w["hold"]["near"], False)
        self.assertAlmostEqual(w["add"]["edge"], 0.13, places=6)
        self.assertNotIn("error", w)

    def test_the_no_side_is_its_own_token(self):
        pid = self.open_position(side="no", price=0.3, shares=10, paid=3)
        self.D._model_now = lambda *a: 0.6  # (Yes 60%: our No 40%)
        self.book("Yw", bids=[(0.64, 100)], asks=[(0.66, 100)])
        self.book("Nw", bids=[(0.34, 100)], asks=[(0.36, 100)])
        w = self.D.window(pid, NOW)
        self.assertEqual((w["model"], w["sell"]["got"], w["lock"]["cost"]), (0.4, 3.4, 6.6))
        self.assertEqual((w["sell"]["pnl"], w["lock"]["locked"]), (0.4, 0.4))

    def test_the_click_never_sells_under_the_price_the_window_showed(self):
        pid = self.open_position()
        sold = []

        class Wallet(NoOrders):
            def sell(self, tok, n, low):
                sold.append((tok, n, low))
                return "filled", n * low, n, None
        self.T.trader = Wallet()
        self.book("tw", bids=[(0.37, 100)], asks=[(0.40, 100)])
        r = self.D.sell_now(pid, NOW, limit=0.38)
        self.assertIn("המחיר זז", r["error"])
        self.assertEqual(sold, [])
        r = self.D.sell_now(pid, NOW + 20, limit=0.37)
        self.assertTrue(r["ok"])
        self.assertEqual(sold, [("tw", 12.5, 0.37)])
        self.assertIn("error", self.D.window(pid, NOW + 30))  # (sold: no window)

    def test_the_tab_carries_the_two_cards(self):
        v = self.D.view(NOW)
        self.assertIn("verdict", v["salvage"])
        self.assertIn("verdict", v["resignal"])
        self.assertIn("split", v["exit"]["rules"][0])


class TestThePage(unittest.TestCase):
    def test_the_window_and_the_cards_are_on_the_page(self):
        here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        html = open(os.path.join(here, "polybot", "static", "index.html"), encoding="utf-8").read()
        for s in ('id="drb-win"', "data-drb-win=", "function drbWinOpen", "/api/deribit/window", "function drbSalvItem",
                  "function drbResigItem", "limit: S.limit"):
            self.assertIn(s, html)
        web = open(os.path.join(here, "polybot", "web.py"), encoding="utf-8").read()
        self.assertIn('"/api/deribit/window"', web)


if __name__ == "__main__":
    unittest.main()
