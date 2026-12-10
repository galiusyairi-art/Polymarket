"""🐸 Deribit: the ladder's edge with real money, in a small pilot of its own (the owner, 04.12.2026: "let's check it
in depth, with real money too, it's the most reliable test; a new tab, Deribit with a frog").

The research ("Bitcoin vs Deribit", papertests.ladder_scan) takes a paper contract each time Polymarket's daily
"Bitcoin/Ethereum above $X" can be bought LADDER_GAP or more under the chance Deribit's option smile gives the same
event. The panel of 04.12.2026 found it the only plausible edge (+9c a contract on 91 settled) but unproven: counted
by coin and expiry its t is about 1.4-2.0, all in one downtrend, and little depth at the signal's price (median ~$26).
Its verdict there could open an uncapped real-money path; that path is closed (winner_set refuses the ladder) and
real money goes through here only:

- each new signal, while the pilot is on: a fill-and-kill buy at the signal's price, of min(stake, what the book
  showed at that price). Never above the signal's price, so a real fill is never worse than the paper's;
- a hard budget: realised losses plus the cost of everything bought and not yet settled stay within BUDGET, so the
  most it can lose is exactly the budget; past it, no buy. Realised losses alone reaching it switch the pilot off;
- at most PER_EXPIRY in one coin and expiry (they settle together: one bet, not several);
- the cash checked before each buy; a refusal is recorded with Polymarket's own words;
- settled from the research's own outcome; a won position redeemed back to cash (gasless, Polymarket's relayer).

Its own record (drb_live), apart from the maker's: the maker's kill line is not this one's.

The research cards (set 04.12.2026, before any of their data; the panel's rules D3) are judged only on signals from
CARDS_START, out of sample: verdict at 28 days and 40 settled signals, extended once to 56; at 56 anything short of
GO is DROP. The real-money card is judged on its own orders: the fill rate, and whether what filled did worse than
what didn't (the slow taker's curse, the crypto rounds' lesson).
"""

import json
import logging
import math
import threading
import time

log = logging.getLogger("polybot.deribit")

STAKE = 5.0  # $ a signal (the panel's pilot)
BUDGET = 30.0  # $: realised losses + the open cost, at most: the most it can lose
PER_EXPIRY = 15.0  # $ open in one coin and expiry, at most
MIN_BUY = 1.0  # Polymarket's least buy
REDEEM_EVERY = 900
RECHECK_AFTER = 10  # seconds: the book read again after a signal (can the price still be had?)
RECHECK_SLIP = 0.01
RECHECK_SHARES = 5.0
CARDS_START = 1796428800.0  # (05.12.2026 00:00 UTC: the cards' data starts after they were set)
CARDS_DAYS = 28
CARDS_MAX = 56
CARDS_MIN_N = 40
GO_CENTS = 3.0
GO_T = 2.0
DEPTH_CAP = 20.0
LIVE_MIN_N = 40
MARK_TTL = 10.0  # s: the open positions' prices read again at most this often (the tab asks every 15 s)
GAMMA = "https://gamma-api.polymarket.com"
CLOB = "https://clob.polymarket.com"

SCHEMA = """
CREATE TABLE IF NOT EXISTS drb_live (id INTEGER PRIMARY KEY, ts REAL, sig_id INTEGER, cid TEXT, cur TEXT, strike REAL,
    expiry REAL, side TEXT, price REAL, model REAL, gap REAL, fee REAL, depth REAL, want REAL, shares REAL, paid REAL,
    order_id TEXT, status TEXT, why TEXT, outcome REAL, pnl REAL, settled REAL, redeemed REAL, redeem_error TEXT);
CREATE INDEX IF NOT EXISTS drb_live_cid ON drb_live (cid);
CREATE TABLE IF NOT EXISTS drb_recheck (sig_id INTEGER PRIMARY KEY, ts REAL, best REAL, shares REAL, ok INTEGER);
"""


def win_of(side, outcome):
    return outcome if side == "yes" else 1 - outcome


def cluster_t(xs, groups):
    """The mean and its t, with the standard error clustered by group (CR1): bets that settle together count as one
    piece of evidence, not several."""
    n = len(xs)
    G = len(set(groups))
    if n < 2 or G < 2:
        return (sum(xs) / n if n else None), None
    m = sum(xs) / n
    by = {}
    for x, g in zip(xs, groups):
        by[g] = by.get(g, 0.0) + (x - m)
    v = G / (G - 1) * sum(s * s for s in by.values()) / (n * n)
    return m, (m / math.sqrt(v) if v > 0 else None)


class Deribit:
    def __init__(self, tests):
        self.T = tests
        self.db, self.lock = tests.db, tests.lock
        with self.lock:
            self.db.executescript(SCHEMA)
            self.db.commit()
        self._redeemed_at = 0.0
        self._tokens = {}  # cid -> (yes token, no token)
        self._marks = (0.0, None, {})  # (read at, the ids read, {id: mark})
        from .roread import ReadSide
        self._read = ReadSide(getattr(tests, "path", None), self.db, self.lock)  # (1.546: the tab's reads, never behind the lock)

    # --- the owner's settings ---
    def settings(self):
        r = self._read("SELECT value FROM meta WHERE key='deribit'")
        s = (json.loads(r[0][0]) if r else None) or {}
        return {"live": bool(s.get("live")), "stake": float(s.get("stake") or STAKE), "budget": float(s.get("budget") or BUDGET),
                "per_expiry": float(s.get("per_expiry") or PER_EXPIRY), "live_since": s.get("live_since"),
                "first_live": s.get("first_live"), "off_why": s.get("off_why"), "off_at": s.get("off_at")}

    def _save(self, s):
        with self.lock:
            self.T.set_meta("deribit", s)

    def set(self, live=None, stake=None, budget=None, per_expiry=None, now=None):
        now = now or time.time()
        s = self.settings()
        if stake is not None:
            s["stake"] = max(MIN_BUY, min(50.0, float(stake)))
        if budget is not None:
            s["budget"] = max(5.0, min(1000.0, float(budget)))
        if per_expiry is not None:
            s["per_expiry"] = max(MIN_BUY, min(500.0, float(per_expiry)))
        s["per_expiry"] = max(s["per_expiry"], s["stake"])
        if live is not None:
            t = self.T.trader
            if live:
                if not (t and t.configured()):
                    return {"error": "הארנק של פולימרקט לא מחובר: אין לאן לשלוח הוראות"}
                if self.realised() <= -s["budget"]:
                    return {"error": f"ההפסד שמומש כבר הגיע לתקציב (${s['budget']:.0f}): כדי להמשיך צריך להגדיל את התקציב"}
                have = t.balance()
                if have is not None and have < s["stake"]:
                    return {"error": f"צריך לפחות ${s['stake']:.0f} פנויים בארנק, ויש ${have:.2f}"}
                s["live_since"] = now
                s["first_live"] = s.get("first_live") or now
                s["off_why"] = None
            else:
                s["off_at"] = now
                s["off_why"] = s.get("off_why") or "כובה ביד"
            s["live"] = bool(live)
        self._save(s)
        return {"ok": True, "settings": self.settings()}

    # --- the money ---
    def realised(self):
        with self.lock:
            r = self.db.execute("SELECT COALESCE(SUM(pnl), 0) FROM drb_live WHERE status='filled' AND pnl IS NOT NULL").fetchone()
        return float(r[0] or 0.0)

    def open_cost(self, cur=None, expiry=None):
        q, a = "SELECT COALESCE(SUM(paid), 0) FROM drb_live WHERE status='filled' AND pnl IS NULL", []
        if cur is not None:
            q += " AND cur=? AND ABS(expiry - ?) < 1"
            a += [cur, expiry]
        with self.lock:
            return float(self.db.execute(q, a).fetchone()[0] or 0.0)

    def _record(self, now, sig, depth, want, status, why, shares=0.0, paid=0.0, oid=None):
        with self.lock:
            self.db.execute("INSERT INTO drb_live (ts, sig_id, cid, cur, strike, expiry, side, price, model, gap, fee, depth, want, shares, "
                            "paid, order_id, status, why) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                            (now, sig.get("id"), sig["cid"], sig["cur"], sig["strike"], sig["expiry"], sig["side"], sig["price"],
                             sig["model"], sig["gap"], sig["fee"], depth, want, shares, paid, oid, status, why))
            self.db.commit()

    def on_signal(self, sig, now=None):
        """A new signal of the research (its row's fields and its token): bought, within the rules, if the pilot is on."""
        now = now or time.time()
        if sig.get("token"):
            self._recheck_later(sig)
        s = self.settings()
        if not s["live"]:
            return None
        depth = (sig.get("size") or 0.0) * sig["price"]
        want = math.floor(min(s["stake"], depth) * 100) / 100
        if want < MIN_BUY:
            self._record(now, sig, depth, want, "skipped", f"בספר היו רק ${depth:.2f} במחיר הזה")
            return None
        real = self.realised()
        used = max(0.0, -real) + self.open_cost()
        if used + want > s["budget"] + 1e-9:
            self._record(now, sig, depth, want, "skipped", f"התקציב מלא: ${used:.2f} מתוך ${s['budget']:.0f} (הפסד שמומש + פתוחות)")
            return None
        same = self.open_cost(sig["cur"], sig["expiry"])
        if same + want > s["per_expiry"] + 1e-9:
            self._record(now, sig, depth, want, "skipped", f"כבר ${same:.2f} על אותו מטבע ואותו מועד (עד ${s['per_expiry']:.0f})")
            return None
        t = self.T.trader
        if not (t and t.configured()):
            self._record(now, sig, depth, want, "rejected", "הארנק לא מחובר")
            return None
        have = t.balance()
        if have is not None and have < want:
            self._record(now, sig, depth, want, "skipped", f"אין מספיק כסף פנוי בארנק (${have:.2f})")
            return None
        shares, paid, oid, err = t.buy_token(sig["token"], want, sig["price"], "FAK")
        if shares > 0:
            self._record(now, sig, depth, want, "filled", None, shares, paid, oid)
            if getattr(t, "_balance", None):
                t._balance = None  # (the cash read afresh for the next one)
        else:
            self._record(now, sig, depth, want, "rejected", err or "לא התמלא", 0.0, 0.0, oid)
        return shares, paid

    # --- can the price still be had, ten seconds on? (the research card "fillable") ---
    def _recheck_later(self, sig):
        timer = threading.Timer(RECHECK_AFTER, self._recheck, (sig,))
        timer.daemon = True
        timer.start()

    def _recheck(self, sig, now=None):
        now = now or time.time()
        try:
            from .papertests import CLOB
            b = self.T.get(f"{CLOB}/book?token_id={sig['token']}") or {}
            asks = [(float(x["price"]), float(x["size"])) for x in b.get("asks") or []]
            best = min((p for p, _ in asks), default=None)
            sh = sum(z for p, z in asks if p <= sig["price"] + RECHECK_SLIP + 1e-9)
            ok = int(best is not None and best <= sig["price"] + RECHECK_SLIP + 1e-9 and sh >= RECHECK_SHARES)
        except Exception:
            best, sh, ok = None, 0.0, 0  # (a book gone counts as not fillable)
        try:
            with self.lock:
                self.db.execute("INSERT OR REPLACE INTO drb_recheck VALUES (?,?,?,?,?)", (sig.get("id"), now, best, sh, ok))
                self.db.commit()
        except Exception:
            log.exception("deribit: the recheck's record")

    # --- settled, redeemed ---
    def tick(self, now=None):
        now = now or time.time()
        with self.lock:
            due = self.db.execute("SELECT d.id, d.side, d.shares, d.paid, s.outcome FROM drb_live d JOIN ld_signals s ON s.cid = d.cid "
                                  "WHERE d.status='filled' AND d.pnl IS NULL AND s.outcome IS NOT NULL").fetchall()
            for i, side, sh, paid, out in due:
                self.db.execute("UPDATE drb_live SET outcome=?, pnl=?, settled=? WHERE id=?", (out, sh * win_of(side, out) - paid, now, i))
            self.db.commit()
        s = self.settings()
        if s["live"] and self.realised() <= -s["budget"] + 1e-9:
            s.update(live=False, off_at=now, off_why=f"ההפסד שמומש הגיע לתקציב (${s['budget']:.0f}): נעצר לבד")
            self._save(s)
            log.warning("DERIBIT pilot off: the realised loss reached its budget")
        if now - self._redeemed_at >= REDEEM_EVERY:
            self._redeemed_at = now
            self._redeem(now)

    def _redeem(self, now):
        t = self.T.trader
        if not (t and t.configured() and hasattr(t, "redeem")):
            return
        with self.lock:
            todo = [r[0] for r in self.db.execute("SELECT DISTINCT cid FROM drb_live WHERE status='filled' AND pnl IS NOT NULL "
                                                  "AND redeemed IS NULL AND shares * (CASE WHEN side='yes' THEN outcome ELSE 1 - outcome END) > 0.01")]
        for cid in todo:
            try:
                t.redeem(cid)
                err, done = None, now
            except Exception as e:
                err, done = f"{type(e).__name__}: {e}"[:200], None
            with self.lock:
                self.db.execute("UPDATE drb_live SET redeemed=?, redeem_error=? WHERE cid=? AND status='filled'", (done, err, cid))
                self.db.commit()

    # --- the cards ---
    def _signals(self, since=0.0):
        return self._read("SELECT s.id, s.ts, s.cur, s.cid, s.expiry, s.strike, s.side, s.price, s.size, s.model, s.gap, s.hours, "
                          "s.fee, s.outcome, r.ok FROM ld_signals s LEFT JOIN drb_recheck r ON r.sig_id = s.id "
                          "WHERE s.ts >= ? ORDER BY s.ts", (since,))

    @staticmethod
    def _pnl(r):
        return win_of(r[6], r[13]) - r[7] - (r[12] or 0.0)

    def cards(self, now):
        rows = [r for r in self._signals(CARDS_START) if r[13] is not None]
        days = max(0.0, (now - CARDS_START) / 86400)
        n = len(rows)
        cents = lambda x: None if x is None else round(x * 100, 2)
        out = []

        def verdict(passed, value_ok):
            if now < CARDS_START:
                return "waiting"
            if days < CARDS_DAYS or n < CARDS_MIN_N:
                return "collecting"
            if passed:
                return "go"
            return "drop" if days >= CARDS_MAX else "extend"

        # 1. the edge, counted by what settles together
        xs = [self._pnl(r) for r in rows]
        m1, t1 = cluster_t(xs, [(r[2], round(r[4])) for r in rows])
        _, t2 = cluster_t(xs, [time.strftime("%Y-%m-%d", time.gmtime(r[4])) for r in rows])
        tc = None if t1 is None or t2 is None else min(t1, t2)
        ok1 = m1 is not None and m1 * 100 >= GO_CENTS and tc is not None and tc >= GO_T
        out.append({"key": "cluster", "name": "היתרון, כשסופרים נכון", "what": "כל החוזים של אותו מטבע ואותו מועד נסגרים יחד: הם הימור אחד, לא כמה. "
                    "הממוצע והביטחון בו נספרים לפי קבוצות כאלה (וגם לפי יום הסגירה, השמרני מבין השניים).",
                    "rule": f"ממוצע לפחות +{GO_CENTS:.0f}¢ לחוזה, ו-t של לפחות {GO_T:.1f} בספירה לפי קבוצות", "n": n,
                    "value": cents(m1), "t": None if tc is None else round(tc, 2), "pass": ok1, "verdict": verdict(ok1, ok1)})
        # 2. both sides (not one trend)
        ys = [self._pnl(r) for r in rows if r[6] == "yes"]
        ns = [self._pnl(r) for r in rows if r[6] == "no"]
        my, mn = (sum(ys) / len(ys) if ys else None), (sum(ns) / len(ns) if ns else None)
        ok2 = bool(ys and ns and my >= 0 and mn >= 0 and min(len(ys), len(ns)) >= 0.25 * n)
        out.append({"key": "sides", "name": "שני הצדדים, לא מגמה אחת", "what": "בשבועיים הראשונים ביטקוין רק ירד: אולי הרווח בא מהכיוון ולא מהפער מול Deribit. "
                    "אם היתרון אמיתי, הוא מרוויח גם בקניות של \"כן\" וגם בקניות של \"לא\".",
                    "rule": "גם \"כן\" וגם \"לא\" לא מפסידים בממוצע, וכל צד לפחות רבע מהאותות",
                    "n": n, "yes": {"n": len(ys), "cents": cents(my)}, "no": {"n": len(ns), "cents": cents(mn)}, "pass": ok2, "verdict": verdict(ok2, ok2)})
        # 3. could it be had, ten seconds later
        chk = [r for r in rows if r[14] is not None]
        good = [self._pnl(r) for r in chk if r[14]]
        share = len(good) / len(chk) if chk else None
        mg = sum(good) / len(good) if good else None
        ok3 = share is not None and share >= 0.5 and mg is not None and mg * 100 >= GO_CENTS
        out.append({"key": "fillable", "name": "אפשר באמת לקנות?", "what": f"{RECHECK_AFTER} שניות אחרי כל אות הספר נקרא שוב: האם עוד אפשר לקנות לפחות "
                    f"{RECHECK_SHARES:.0f} מניות במחיר האות (עד סנט יותר). אם הפער נעלם מיד, מישהו מהיר כבר לקח אותו.",
                    "rule": f"לפחות חצי מהאותות עוד אפשר לקנות, והם מרוויחים לפחות +{GO_CENTS:.0f}¢ בממוצע",
                    "n": len(chk), "share": None if share is None else round(share, 3), "value": cents(mg), "pass": ok3, "verdict": verdict(ok3, ok3)})
        # 4. at the depth there really was
        dol = [(min(DEPTH_CAP, (r[8] or 0) * r[7]), self._pnl(r)) for r in rows]
        spent = sum(d for d, _ in dol)
        md = sum(d * x / r[7] for (d, x), r in zip(dol, rows)) / spent if spent else None
        ok4 = md is not None and md * 100 >= GO_CENTS
        out.append({"key": "depth", "name": "בגודל שהספר באמת נתן", "what": f"הנייר סופר $100 לכל אות, אבל בספר יש בדרך כלל הרבה פחות. כאן כל אות נספר בכמה "
                    f"שבאמת היה בספר במחיר הזה (עד ${DEPTH_CAP:.0f}).",
                    "rule": f"רווח לדולר של לפחות +{GO_CENTS:.0f}¢ כשכל אות נספר לפי העומק שלו", "n": n,
                    "value": cents(md), "dollars": round(spent, 2), "pass": ok4, "verdict": verdict(ok4, ok4)})
        # 5. real money against the paper: does what fills do worse than what doesn't?
        L = self._read("SELECT d.status, d.sig_id, d.shares, d.paid FROM drb_live d WHERE d.status IN ('filled', 'rejected')")
        byid = {r[0]: r for r in self._signals(0.0)}
        tried = [x for x in L if x[1] in byid]
        filled = [self._pnl(byid[x[1]]) for x in tried if x[0] == "filled" and byid[x[1]][13] is not None]
        missed = [self._pnl(byid[x[1]]) for x in tried if x[0] == "rejected" and byid[x[1]][13] is not None]
        fr = sum(1 for x in tried if x[0] == "filled") / len(tried) if tried else None
        mf, mm = (sum(filled) / len(filled) if filled else None), (sum(missed) / len(missed) if missed else None)
        ok5 = fr is not None and fr >= 0.5 and mf is not None and (mm is None or mf >= mm - 0.03)
        v5 = "waiting" if not tried else "collecting" if len(tried) < LIVE_MIN_N else "go" if ok5 else "drop"
        out.append({"key": "live", "name": "כסף אמיתי מול הנייר", "what": "בקריפטו של 15 הדקות, מה שהתמלא היה דווקא מה שהפסיד (היינו האיטיים). "
                    "כאן בודקים את אותה סכנה: כמה מההוראות האמיתיות מתמלאות, והאם מה שהתמלא מרוויח כמו מה שלא התמלא.",
                    "rule": f"אחרי {LIVE_MIN_N} הוראות: לפחות חצי מתמלאות, ומה שהתמלא לא גרוע ביותר מ-3¢ ממה שלא התמלא",
                    "n": len(tried), "fill_rate": None if fr is None else round(fr, 3), "filled": {"n": len(filled), "cents": cents(mf)},
                    "missed": {"n": len(missed), "cents": cents(mm)}, "pass": ok5, "verdict": v5})
        return {"start": CARDS_START, "days": round(days, 2), "need_days": CARDS_DAYS, "max_days": CARDS_MAX, "need_n": CARDS_MIN_N, "cards": out}

    # --- the tab ---
    def wins(self, now=None, days=2):
        """(1.513, the owner, 06.12.2026: "a toast with a cash register's sound each time Deribit brings us money") its
        real positions settled at a profit in the last days, and its realised total since it began: for the page's toast."""
        now = now or time.time()
        rows = self._read("SELECT id, settled, pnl, cur, strike, side FROM drb_live WHERE status='filled' AND pnl > 0 "
                          "AND settled >= ? ORDER BY settled", (now - days * 86400,))
        total = self._read("SELECT COALESCE(SUM(pnl), 0) FROM drb_live WHERE status='filled' AND pnl IS NOT NULL")[0][0]
        return {"wins": [{"id": r[0], "ts": r[1], "pnl": round(r[2], 2), "cur": r[3], "strike": r[4], "side": r[5]} for r in rows],
                "total": round(total or 0.0, 2)}

    def open_marks(self, rows, now):
        """The open positions as they stand now (the owner, 10.12.2026: "a simple card of the trades still open: how
        much we put in, when we entered, and above all whether it is in profit or in loss, as of the moment I open the
        tab"): {id: mark}. The price is the book's middle (its last traded price when the book has no two sides, as
        Polymarket's own portfolio shows it); what selling now would bring is the best bid. Read every MARK_TTL at most;
        a failed read gives what is known (None: no price)."""
        ids = tuple(sorted(r["id"] for r in rows))
        at, was, marks = self._marks
        if was == ids and now - at < MARK_TTL:
            return marks
        need = sorted({r["cid"] for r in rows if r["cid"] not in self._tokens})
        last = {}
        try:
            for closed in ("", "&closed=true"):
                need = [c for c in need if c not in self._tokens]
                for i in range(0, len(need), 40):
                    for m in self.T.get(f"{GAMMA}/markets?limit=100{closed}&" + "&".join("condition_ids=" + c for c in need[i:i + 40]),
                                        timeout=10) or []:
                        cid = m.get("conditionId")
                        try:
                            toks = json.loads(m.get("clobTokenIds") or "[]")
                            px = [float(x) for x in json.loads(m.get("outcomePrices") or "[]")]
                        except (ValueError, TypeError):
                            continue
                        if cid and len(toks) == 2:
                            self._tokens[cid] = (toks[0], toks[1])
                            if len(px) == 2:
                                last[toks[0]], last[toks[1]] = px
        except Exception as e:
            log.warning("deribit: the open positions' markets: %s", e)
        tok = {r["id"]: (self._tokens.get(r["cid"]) or (None, None))[0 if r["side"] == "yes" else 1] for r in rows}
        books = {}
        want = sorted({t for t in tok.values() if t})
        try:
            for i in range(0, len(want), 100):
                for b in self.T.get(f"{CLOB}/books", [{"token_id": t} for t in want[i:i + 100]], timeout=10) or []:
                    books[b.get("asset_id")] = b
        except Exception as e:
            log.warning("deribit: the open positions' books: %s", e)
        need_last = [t for t in want if t not in last]
        if need_last:
            try:
                for i in range(0, len(need_last), 100):
                    for p in self.T.get(f"{CLOB}/last-trades-prices", [{"token_id": t} for t in need_last[i:i + 100]], timeout=10) or []:
                        if p.get("token_id") and p.get("price") is not None:
                            last[p["token_id"]] = float(p["price"])
            except Exception:
                pass
        out = {}
        for r in rows:
            t = tok[r["id"]]
            b = books.get(t) or {}
            bids = [float(x["price"]) for x in b.get("bids") or []]
            asks = [float(x["price"]) for x in b.get("asks") or []]
            bid, ask = (max(bids) if bids else None), (min(asks) if asks else None)
            if bid is not None and ask is not None and ask - bid <= 0.10:
                price, src = (bid + ask) / 2, "mid"
            elif t in last:
                price, src = last[t], "last"
            elif bid is not None and ask is not None:
                price, src = (bid + ask) / 2, "mid"
            else:
                price, src = None, None
            sh, paid = r["shares"] or 0.0, r["paid"] or 0.0
            out[r["id"]] = {"price": None if price is None else round(price, 4), "src": src, "bid": bid, "ask": ask,
                            "value": None if price is None else round(sh * price, 2),
                            "pnl": None if price is None else round(sh * price - paid, 2),
                            "sell_now": None if bid is None else round(sh * bid - paid, 2), "at": now}
        self._marks = (now, ids, out)
        return out

    def view(self, now=None):
        now = now or time.time()
        s = self.settings()
        t = self.T.trader
        L = self._read("SELECT id, ts, cur, strike, expiry, side, price, model, gap, depth, want, shares, paid, status, why, outcome, pnl, "
                       "redeemed, redeem_error, fee, cid FROM drb_live ORDER BY id")
        sig = self._signals(0.0)
        settled = [r for r in sig if r[13] is not None]
        stake = s["stake"]
        # the paper at the pilot's stake: each settled signal as if stake dollars were bought at its price
        paper = [(r[4], self._pnl(r) * stake / r[7]) for r in settled]
        real = [(r[4], r[16]) for r in L if r[13] == "filled" and r[16] is not None]
        day = lambda ts: time.strftime("%Y-%m-%d", time.gmtime(ts))
        mon = lambda ts: time.strftime("%Y-%m", time.gmtime(ts))

        def series(key):
            out = {}
            for ts, x in paper:
                out.setdefault(key(ts), {"paper": 0.0, "real": 0.0, "n_paper": 0, "n_real": 0})
                out[key(ts)]["paper"] += x
                out[key(ts)]["n_paper"] += 1
            for ts, x in real:
                out.setdefault(key(ts), {"paper": 0.0, "real": 0.0, "n_paper": 0, "n_real": 0})
                out[key(ts)]["real"] += x
                out[key(ts)]["n_real"] += 1
            return [dict(k=k, paper=round(v["paper"], 2), real=round(v["real"], 2), n_paper=v["n_paper"], n_real=v["n_real"])
                    for k, v in sorted(out.items())]

        filled = [r for r in L if r[13] == "filled"]
        open_ = [r for r in filled if r[16] is None]
        done = [r for r in filled if r[16] is not None]
        realised = sum(r[16] for r in done)
        open_cost = sum(r[12] for r in open_)
        used = max(0.0, -realised) + open_cost
        today = day(now)
        tried = [r for r in L if r[13] in ("filled", "rejected")]
        sig_today = sum(1 for r in sig if day(r[1]) == today)
        wins = sum(1 for r in done if r[16] > 0)
        pnl_sig = [self._pnl(r) for r in settled]
        m_all, t_all = cluster_t(pnl_sig, [(r[2], round(r[4])) for r in settled]) if pnl_sig else (None, None)
        to_redeem = sum(r[11] * win_of(r[5], r[15]) for r in done if r[17] is None and r[15] is not None and win_of(r[5], r[15]) > 0)
        row = lambda r: {"id": r[0], "ts": r[1], "cur": r[2], "strike": r[3], "expiry": r[4], "side": r[5], "price": r[6], "model": r[7],
                         "gap": None if r[8] is None else round(r[8] * 100, 1), "depth": None if r[9] is None else round(r[9], 2), "want": r[10],
                         "shares": r[11], "paid": r[12], "status": r[13], "why": r[14], "outcome": r[15],
                         "pnl": None if r[16] is None else round(r[16], 2), "redeemed": r[17], "redeem_error": r[18], "cid": r[20]}
        opened = [row(r) for r in open_][::-1]
        try:
            marks = self.open_marks(opened, now) if opened else {}
        except Exception as e:  # (the tab never fails on a price)
            log.warning("deribit: the open positions' prices: %s", e)
            marks = {}
        for o in opened:
            o["mark"] = marks.get(o["id"])
        priced = [o for o in opened if o["mark"] and o["mark"]["pnl"] is not None]
        open_value = {"pnl": round(sum(o["mark"]["pnl"] for o in priced), 2), "value": round(sum(o["mark"]["value"] for o in priced), 2),
                      "paid": round(sum(o["paid"] or 0 for o in priced), 2), "priced": len(priced), "n": len(opened), "at": now}
        recent_sig = [{"ts": r[1], "cur": r[2], "strike": r[5], "expiry": r[4], "side": r[6], "price": r[7], "model": round(r[9], 3),
                       "gap": round(r[10] * 100, 1), "hours": round(r[11], 1), "depth": round((r[8] or 0) * r[7], 2),
                       "fillable": None if r[14] is None else bool(r[14]),
                       "pnl": None if r[13] is None else round(self._pnl(r) * 100, 1)} for r in sig[-15:]][::-1]
        st = (getattr(self.T, "status", {}) or {}).get("ladder", {})
        cash = t.balance() if t and t.configured() else None
        try:  # (1.513: real money's own stop refuses every buy of the pilot: the tab says so)
            stop = t.stopped() if t and hasattr(t, "stopped") else None
        except Exception:
            stop = None
        why = {"daily_loss": "ההפסד היומי של הכסף האמיתי הגיע לתקרה", "region": "פולימרקט חוסמת הוראות מהמיקום של השרת"}
        stopped = None if not stop else (why.get(stop.get("reason")) or "עצירה של הכסף האמיתי") if isinstance(stop, dict) else "עצירת חירום או הגבלה"
        if stopped and isinstance(stop, dict) and stop.get("ts"):
            stopped += time.strftime(" (מאז %d.%m %H:%M UTC)", time.gmtime(float(stop["ts"])))
        return {
            "now": now, "settings": s, "wallet": cash is not None, "cash": cash, "stopped": stopped,
            "summary": {"realised": round(realised, 2), "open_n": len(open_), "open_cost": round(open_cost, 2),
                        "budget_used": round(used, 2), "budget_left": round(max(0.0, s["budget"] - used), 2),
                        "orders": len(tried), "filled": len(filled), "fill_rate": round(len(filled) / len(tried), 3) if tried else None,
                        "settled": len(done), "wins": wins, "to_redeem": round(to_redeem, 2),
                        "paper_dollars": round(sum(x for _, x in paper), 2), "paper_n": len(paper),
                        "signals": len(sig), "signals_today": sig_today, "signals_open": len(sig) - len(settled),
                        # (1.526: the signals since real money went on, each a real buy tried: the tab's real-money part)
                        "signals_live": sum(1 for r in sig if s.get("first_live") and r[1] >= s["first_live"]),
                        "per_day": round(len(sig) / max(1.0, (now - sig[0][1]) / 86400), 2) if sig else 0.0,
                        "mean_cents": None if m_all is None else round(m_all * 100, 2), "t_cluster": None if t_all is None else round(t_all, 2)},
            "daily": series(day)[-45:], "monthly": series(mon),
            "open": opened, "open_value": open_value, "orders": [row(r) for r in tried[-25:]][::-1],
            "skips": {"n": sum(1 for r in L if r[13] == "skipped"), "recent": [row(r) for r in L if r[13] == "skipped"][-5:][::-1]},
            "signals": recent_sig,
            "cards": self.cards(now),
            "scan": {"last": st.get("last"), "error": st.get("error") if (st.get("error_at") or 0) > (st.get("last") or 0) else None},
            "rules": {"stake": STAKE, "budget": BUDGET, "per_expiry": PER_EXPIRY, "recheck_s": RECHECK_AFTER},
        }
