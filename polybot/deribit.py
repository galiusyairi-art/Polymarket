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

import heapq
import json
import logging
import math
import random
import threading
import time

log = logging.getLogger("polybot.deribit")

STAKE = 5.0  # $ a signal (the panel's pilot)
BUDGET = 30.0  # $: realised losses + the open cost, at most: the most it can lose
PER_EXPIRY = 15.0  # $ open in one coin and expiry, at most
PER_HOUR = 20.0  # (1.572) $ open in one expiry hour, Bitcoin and Ether together, at most: the two move together
MAX_GAP = 0.10  # (1.572) a gap wider than this, or the model at 0 / 1, is the model's error, not the market's: not bought
MODEL_RANGE = (0.02, 0.98)
DRAWDOWN = 0.30  # (1.572) the realised result down this share of the budget from its best since the pilot went on: off
MIN_BUY = 1.0  # Polymarket's least buy
# (1.590, the owner 17.12.2026: "ברגע שהפוזיציה מגיעה ל-85 אחוז מהרווח, המערכת סוגרת ברווח", and a field at the top to set
#  it; his answer: 85% of the most it can win, the shares at $1 less what was paid) a real position sold the moment selling
#  all its shares into the bids there are, less the fee, brings back what was paid and TAKE_PCT of that most on top. 0: off
TAKE_PCT = 85.0
TAKE_RANGE = (10.0, 99.0)
TAKE_EVERY = 15.0  # s: the open positions' books read for it this often (the research's own loop is two minutes)
REDEEM_EVERY = 900
AUTO_REDEEMED = "no balance to redeem"  # (Polymarket's answer when its own auto-redeem operator was first: nothing left, the cash back)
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
# (1.562) the markets' own rule: "the Binance 1 minute candle for BTC/USDT closing at 12:00 ET ... a final Close price higher
#  than the price in the title". Binance answers 451 to Fly's machine on its main host: its public market-data host first.
BINANCE_KLINES = ("https://data-api.binance.vision", "https://api.binance.com")
BINANCE_SYM = {"BTC": "BTCUSDT", "ETH": "ETHUSDT", "SOL": "SOLUSDT"}
DECIDE_AFTER = 5.0  # s past the expiry: the candle closing then is final
DECIDE_RETRY = 60.0  # s between two reads of a candle not yet had
DERIBIT = "https://www.deribit.com/api/v2/public"
# The early sale's shadow (1.548; the owner, 10.12.2026: "yes, open the shadow card": the research of 10.12.2026 found no
# exit rule better than holding a trade, but with the budget a sale at a profit frees money for more signals). Paper
# only, beside the pilot: each new signal watched against the book's real bids; a rule fires when selling every share at
# the bids there are, less Polymarket's fee, would bring the stake back with x on top. The rules and the verdict were
# set before any of its data:
EXIT_RULES = (("A", 0.10), ("B", 0.30))
EXIT_N = 40  # settled signals, at least, for a verdict
EXIT_N_MAX = 80  # extended once, to this; then go or drop
EXIT_CLUSTERS = 15  # coin-and-expiry groups, at least
EXIT_DAYS = 21
EXIT_P_GO = 0.10  # the bootstrap's chance the advantage is <= 0, at most, for GO
EXIT_P_FAIL = 0.25  # over it: DROP
EXIT_FILL = 0.80  # of the rule's triggers, at least this share could really be sold whole
EXIT_BIG_MOVE = 0.05  # a day Bitcoin moved more than this: the advantage must hold without such days
EXIT_BOOT = 300
EXIT_CARD_TTL = 300.0
EXIT_RETRY = 600.0  # s: a refused real sale tried again after this
TAKE_RETRY = 30.0  # s: (1.590, the expert review) the owner's take at a profit tried again after a refusal (hourly expiries)
EXIT_FAR = 86400.0  # (1.585, the research of 15.12: the early sale's report split by time left at the sale, over / under this)
# (1.585, the owner, 15.12.2026: "build the window and the two shadow cards": the research of 15.12's two cards, rules set
#  before their data; shadow only, nothing in them trades)
SALV_LEFT = 3600.0  # s before the expiry: the late salvage's hour
SALV_DOWN = 0.70  # the shares at the best bid worth this share of what was paid or less: it fires
SALV_EVERY = 60.0  # s: the best bid and its size read once a minute in that hour
SALV_N = 40  # fires on settled positions, at least, for a verdict
SALV_N_MAX = 80  # (1.586, the owner, 15.12.2026: "yes, add a limit of 80") neither GO nor DROP by then: DROP
SALV_CLUSTERS = 15  # coin-and-expiry groups among them, at least
SALV_DAYS = 21
SALV_P_GO = 0.10  # the bootstrap's chance the gain is <= 0, at most, for GO
SALV_WON_GO = 0.10  # sales of what would have won, at most this share of the sales, for GO
SALV_WON_DROP = 0.15  # over it: DROP
SALV_COVER = 0.80  # of the fires, at least this share had the best bid's size cover every share
SALV_GAP_GO = 0.02  # the real best bid's median distance under the book's middle, at most, for GO
SALV_GAP_DROP = 0.03  # over it: DROP (the research's break-even, 3.2c)
RESIG_LEFT = 86400.0  # s: a re-signal counts with less than this to the expiry
RESIG_WINDOW = 6 * 3600.0  # one a market in each 6 h from its first signal (the first 6 h are the signal's own)
RESIG_STAKE = 5.0  # $ the would-be buy
RESIG_N = 40
RESIG_N_MAX = 80
RESIG_CLUSTERS = 15
RESIG_DAYS = 14
RESIG_P_GO = 0.90  # the bootstrap's chance the total is > 0, at least, for GO
RESIG_P_DROP = 0.60  # under it at the gate: DROP
RESIG_FILL = 0.80  # of the rechecked, $5 still there at the price 10 s on, at least
RESIG_BOOT = 2000
WIN_SMILE_TTL = 60.0  # s: the window's Deribit smile read again at most this often

SCHEMA = """
CREATE TABLE IF NOT EXISTS drb_live (id INTEGER PRIMARY KEY, ts REAL, sig_id INTEGER, cid TEXT, cur TEXT, strike REAL,
    expiry REAL, side TEXT, price REAL, model REAL, gap REAL, fee REAL, depth REAL, want REAL, shares REAL, paid REAL,
    order_id TEXT, status TEXT, why TEXT, outcome REAL, pnl REAL, settled REAL, redeemed REAL, redeem_error TEXT);
CREATE INDEX IF NOT EXISTS drb_live_cid ON drb_live (cid);
CREATE TABLE IF NOT EXISTS drb_recheck (sig_id INTEGER PRIMARY KEY, ts REAL, best REAL, shares REAL, ok INTEGER);
CREATE TABLE IF NOT EXISTS drb_exit (sig_id INTEGER PRIMARY KEY, ts REAL, cid TEXT, cur TEXT, expiry REAL, side TEXT, price REAL,
    fee REAL, token TEXT, want REAL, shares REAL, checks INTEGER DEFAULT 0, last_check REAL, last_bid REAL,
    a_seen REAL, a_ts REAL, a_bid REAL, a_size REAL, a_got REAL, b_seen REAL, b_ts REAL, b_bid REAL, b_size REAL, b_got REAL);
CREATE TABLE IF NOT EXISTS drb_salvage (sig_id INTEGER PRIMARY KEY, checks INTEGER DEFAULT 0, last_check REAL, last_bid REAL,
    last_size REAL, ts REAL, bid REAL, size REAL, ask REAL, mid REAL, value REAL, got REAL, cover INTEGER);
CREATE TABLE IF NOT EXISTS drb_resignal (id INTEGER PRIMARY KEY, ts REAL, sig_id INTEGER, cid TEXT, cur TEXT, strike REAL,
    expiry REAL, side TEXT, price REAL, size REAL, model REAL, gap REAL, fee REAL, token TEXT, win INTEGER, want REAL,
    r_ts REAL, r_best REAL, r_shares REAL, r_ok INTEGER, UNIQUE (cid, win));
"""


def walk_bids(bids, shares, rate):
    """Selling shares into the bids there are, best first: (dollars received less Polymarket's fee, the lowest price
    reached), or None when the bids don't hold them all."""
    left, got, low = shares, 0.0, None
    for p, z in sorted(bids, reverse=True):
        if left <= 1e-9:
            break
        take = min(left, z)
        got += take * (p - rate * p * (1 - p))
        left -= take
        low = p
    return None if left > 1e-9 else (got, low)


def replay(items, budget, per_expiry):
    """The pilot's budget, replayed: items (ts, group, want, closed at, pnl) in time order; each taken when the realised
    loss and the open cost leave room for it, and its own coin and expiry too. (the pnl of all taken, how many taken)"""
    live, real, opn, by, total, n = [], 0.0, 0.0, {}, 0.0, 0
    for ts, g, want, close, pnl in sorted(items, key=lambda x: x[0]):
        while live and live[0][0] <= ts:  # (what closed by then: its money back, its pnl realised)
            _, p, w, k = heapq.heappop(live)
            real, opn = real + p, opn - w
            by[k] -= w
        if max(0.0, -real) + opn + want > budget + 1e-9 or by.get(g, 0.0) + want > per_expiry + 1e-9:
            continue
        heapq.heappush(live, (close, pnl, want, g))
        opn += want
        by[g] = by.get(g, 0.0) + want
        total += pnl
        n += 1
    return total, n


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
        self._decided, self._decide_tried = {}, {}  # (1.562: {id: the verdict by Binance's candle}, {id: last read})
        self._mismatch = []  # (1.564: a verdict Polymarket's resolution then contradicted: shown on the tab)
        from .roread import ReadSide
        self._read = ReadSide(getattr(tests, "path", None), self.db, self.lock)  # (1.546: the tab's reads, never behind the lock)
        with self.lock:
            for col in ("sold REAL", "sold_got REAL", "sold_rule TEXT"):  # (1.548: a position sold early, by a pushed rule)
                try:
                    self.db.execute(f"ALTER TABLE drb_live ADD COLUMN {col}")
                except Exception:
                    pass
            # (1.550: "no balance to redeem" was shown as a failed redemption; Polymarket's operator had redeemed it already)
            self.db.execute("UPDATE drb_live SET redeemed = COALESCE(settled, ts), redeem_error = 'auto' WHERE redeemed IS NULL "
                            "AND redeem_error LIKE ?", (f"%{AUTO_REDEEMED}%",))
            self.db.commit()
        self._exit_card = (0.0, None)
        self._big = (0.0, None)
        self._sell_tried = {}
        self._take_tried = {}  # (1.590: the take at a profit's own tries: a refused one, or a refused click, never 10 minutes)
        self._sell_lock = threading.Lock()  # (1.590: the take's own loop, the research's and the owner's click never sell one twice)
        self._salv_card = (0.0, None)  # (1.585: the two new shadow cards, worked out as the early sale's is)
        self._resig_card = (0.0, None)
        self._salv_busy = threading.Lock()
        self._smile = {}  # (1.585: the window's model: cur -> (read at, the smiles, the index))

    # --- the owner's settings ---
    def settings(self):
        r = self._read("SELECT value FROM meta WHERE key='deribit'")
        s = (json.loads(r[0][0]) if r else None) or {}
        return {"live": bool(s.get("live")), "stake": float(s.get("stake") or STAKE), "budget": float(s.get("budget") or BUDGET),
                "per_expiry": float(s.get("per_expiry") or PER_EXPIRY), "per_hour": float(s.get("per_hour") or max(PER_HOUR, float(s.get("per_expiry") or PER_EXPIRY))),
                "dd_since": s.get("dd_since"), "live_since": s.get("live_since"),
                "first_live": s.get("first_live"), "off_why": s.get("off_why"), "off_at": s.get("off_at"),
                "take_pct": float(s["take_pct"]) if s.get("take_pct") is not None else TAKE_PCT}

    def _save(self, s):
        with self.lock:
            self.T.set_meta("deribit", s)

    def set(self, live=None, stake=None, budget=None, per_expiry=None, per_hour=None, now=None, take_pct=None):
        now = now or time.time()
        s = self.settings()
        if take_pct is not None:  # (1.590: 0 switches the sale at a profit off; else within TAKE_RANGE)
            v = float(take_pct)
            if math.isnan(v) or v < 0:
                return {"error": "אחוז לא תקין"}
            if v and not TAKE_RANGE[0] <= v <= TAKE_RANGE[1]:  # (never silently another percent than typed)
                return {"error": f"אחוז הרווח בין {TAKE_RANGE[0]:g} ל-{TAKE_RANGE[1]:g} (או 0 לכבות)"}
            s["take_pct"] = 0.0 if v == 0 else v
        if stake is not None:
            s["stake"] = max(MIN_BUY, min(50.0, float(stake)))
        if budget is not None:
            s["budget"] = max(5.0, min(1000.0, float(budget)))
        if per_expiry is not None:
            s["per_expiry"] = max(MIN_BUY, min(500.0, float(per_expiry)))
        s["per_expiry"] = max(s["per_expiry"], s["stake"])
        if per_hour is not None:
            s["per_hour"] = max(MIN_BUY, min(1000.0, float(per_hour)))
        s["per_hour"] = max(s["per_hour"], s["per_expiry"])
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
                s["dd_since"] = now  # (the drawdown counted from here: a stop isn't set off again by what stopped it)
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

    def drawdown(self, since):
        """(1.572) How far the realised result stands under its best since `since` (the positions settled from then, in
        their order): $ >= 0."""
        with self.lock:
            rows = self.db.execute("SELECT pnl FROM drb_live WHERE status='filled' AND pnl IS NOT NULL AND settled >= ? "
                                   "ORDER BY settled, id", (float(since or 0),)).fetchall()
        run = peak = 0.0
        for (p,) in rows:
            run += p or 0.0
            peak = max(peak, run)
        return peak - run

    def open_cost(self, cur=None, expiry=None):
        q, a = "SELECT COALESCE(SUM(paid), 0) FROM drb_live WHERE status='filled' AND pnl IS NULL", []
        if cur is not None:
            q += " AND cur=? AND ABS(expiry - ?) < 1"
            a += [cur, expiry]
        elif expiry is not None:  # (every coin at that hour)
            q += " AND ABS(expiry - ?) < 1"
            a += [expiry]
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
        model = sig.get("model")
        if (sig.get("gap") or 0.0) > MAX_GAP or model is None or not MODEL_RANGE[0] <= model <= MODEL_RANGE[1]:
            # (1.572: the research, 12.12.2026: gaps of 0.50 and 0.85 with the model at exactly 0 or 1, both lost)
            self._record(now, sig, depth, want, "skipped", f"המודל ככל הנראה טועה (פער {sig.get('gap') or 0:.2f}, מודל {model if model is not None else '?'}): לא נקנה")
            return None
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
        hour = self.open_cost(None, sig["expiry"])
        if hour + want > s["per_hour"] + 1e-9:
            self._record(now, sig, depth, want, "skipped", f"כבר ${hour:.2f} על אותה שעת הכרעה, ביטקוין ואת'ריום יחד (עד ${s['per_hour']:.0f})")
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
                d = self._decided.pop(i, None)  # (1.564: the tab's verdict by Binance's candle, checked by Polymarket's own)
                if d and d["won"] != (win_of(side, out) > 0.5):
                    self._mismatch.append({"id": i, "at": now, "binance": d["price"], "won_by_binance": d["won"], "outcome": out})
                    log.warning("DERIBIT: position %s judged %s by Binance's candle (%.2f), but Polymarket resolved %s",
                                i, "won" if d["won"] else "lost", d["price"], out)
            self.db.commit()
        s = self.settings()
        if s["live"] and self.realised() <= -s["budget"] + 1e-9:
            s.update(live=False, off_at=now, off_why=f"ההפסד שמומש הגיע לתקציב (${s['budget']:.0f}): נעצר לבד")
            self._save(s)
            log.warning("DERIBIT pilot off: the realised loss reached its budget")
        elif s["live"]:
            if not s.get("dd_since"):  # (1.572: the drawdown stop counts from when it was put in)
                s["dd_since"] = now
                self._save(s)
            dd = self.drawdown(s["dd_since"])
            if dd >= DRAWDOWN * s["budget"] - 1e-9:
                s.update(live=False, off_at=now, off_why=f"ירידה של ${dd:.2f} מהשיא (בלם: {DRAWDOWN:.0%} מהתקציב ${s['budget']:.0f}): נעצר לבד")
                self._save(s)
                log.warning("DERIBIT pilot off: the realised drawdown %.2f reached %.0f%% of its budget", dd, DRAWDOWN * 100)
        if now - self._redeemed_at >= REDEEM_EVERY:
            self._redeemed_at = now
            self._redeem(now)
        for step in (self.exit_enroll, self.exit_watch, self.exit_live, self.exit_judge, self.salvage_judge, self.resig_judge):
            try:
                step(now)
            except Exception:
                log.exception("deribit: the shadow's %s", step.__name__)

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
                if AUTO_REDEEMED in str(e):  # (1.550: Polymarket's own operator redeemed it first: the cash is back)
                    err, done = "auto", now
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

    # --- the early sale: its shadow, its verdict, and (once the owner pushes a rule that passed) the real sale ---
    def exit_state(self):
        r = self._read("SELECT value FROM meta WHERE key='deribit_exit'")
        return (json.loads(r[0][0]) if r else None) or {}

    def _exit_save(self, change):
        """change(st) on the state as it is now, read and written under the lock (1.549, the review: a save from a copy
        read seconds before could undo the owner's "off" or a verdict just given)."""
        with self.lock:
            st = self.T.meta("deribit_exit", {}) or {}
            change(st)
            self.T.set_meta("deribit_exit", st)
        self._exit_card = (0.0, None)
        return st

    def exit_enroll(self, now):
        """Each new signal from the shadow's start on, sized as the pilot would buy it: min(stake, the book's depth at the
        signal's price)."""
        st = self.exit_state()
        if not st.get("since"):
            st = self._exit_save(lambda x: x.setdefault("since", now))
        stake = self.settings()["stake"]
        with self.lock:
            new = self.db.execute("SELECT s.id, s.ts, s.cid, s.cur, s.expiry, s.side, s.price, s.fee, s.token, s.size FROM ld_signals s "
                                  "LEFT JOIN drb_exit e ON e.sig_id = s.id WHERE s.ts >= ? AND e.sig_id IS NULL AND s.token IS NOT NULL",
                                  (st["since"],)).fetchall()
            for i, ts, cid, cur, exp, side, price, fee, tok, size in new:
                want = math.floor(min(stake, (size or 0.0) * price) * 100) / 100
                self.db.execute("INSERT OR IGNORE INTO drb_exit (sig_id, ts, cid, cur, expiry, side, price, fee, token, want, shares) "
                                "VALUES (?,?,?,?,?,?,?,?,?,?,?)", (i, ts, cid, cur, exp, side, price, fee or 0.0, tok, want,
                                                                   want / price if price > 0 else 0.0))
            if new:
                self.db.commit()

    @staticmethod
    def _rate(price, fee):
        return (fee or 0.0) / (price * (1 - price)) if 0 < price < 1 else 0.0

    def _books(self, tokens):
        out = {}
        for i in range(0, len(tokens), 100):
            for b in self.T.get(f"{CLOB}/books", [{"token_id": t} for t in tokens[i:i + 100]], timeout=10) or []:
                out[b.get("asset_id")] = [(float(x["price"]), float(x["size"])) for x in b.get("bids") or []]
        return out

    def exit_watch(self, now):
        """The open shadow positions against the bids now (each pass of the research's loop, two minutes). A rule is
        "seen" when the best bid alone would do it; it fires when every share could be sold into the bids there are."""
        with self.lock:
            rows = self.db.execute("SELECT sig_id, token, price, fee, want, shares, a_seen, a_ts, b_seen, b_ts FROM drb_exit "
                                   "WHERE expiry > ? AND want >= ? AND (a_ts IS NULL OR b_ts IS NULL)", (now, MIN_BUY)).fetchall()
        if not rows:
            return
        books = self._books(sorted({r[1] for r in rows}))
        with self.lock:
            for sid, tok, price, fee, want, sh, a_seen, a_ts, b_seen, b_ts in rows:
                if tok not in books:
                    continue
                bids = books[tok]
                rate = self._rate(price, fee)
                cost = want + sh * (fee or 0.0)
                best = max(bids, default=None)
                upd = {"checks": "checks + 1", "last_check": now, "last_bid": best[0] if best else None}
                walk = walk_bids(bids, sh, rate)
                for k, x in EXIT_RULES:
                    seen, fired = (a_seen, a_ts) if k == "A" else (b_seen, b_ts)
                    if fired is not None:
                        continue
                    if best and seen is None and sh * (best[0] - rate * best[0] * (1 - best[0])) - cost >= x * want:
                        upd[f"{k.lower()}_seen"] = now
                    if walk and walk[0] - cost >= x * want:
                        upd.update({f"{k.lower()}_seen": seen or now, f"{k.lower()}_ts": now, f"{k.lower()}_bid": best[0],
                                    f"{k.lower()}_size": best[1], f"{k.lower()}_got": walk[0]})
                sets = ", ".join(f"{c} = {v}" if c == "checks" else f"{c} = ?" for c, v in upd.items())
                self.db.execute(f"UPDATE drb_exit SET {sets} WHERE sig_id = ?", [v for c, v in upd.items() if c != "checks"] + [sid])
            self.db.commit()

    def _big_days(self, now):
        """The days (UTC) Bitcoin moved more than EXIT_BIG_MOVE from open to close, from Deribit's daily candles; kept an hour.
        None when they can't be read."""
        at, days = self._big
        if days is not None and now - at < 3600:
            return days
        since = self.exit_state().get("since") or now
        try:
            r = (self.T.get(f"{DERIBIT}/get_tradingview_chart_data?instrument_name=BTC-PERPETUAL&resolution=1D"
                            f"&start_timestamp={int((since - 2 * 86400) * 1000)}&end_timestamp={int((now + 86400) * 1000)}", timeout=10)
                 or {}).get("result") or {}
            days = {time.strftime("%Y-%m-%d", time.gmtime(t / 1000)) for t, o, c in zip(r["ticks"], r["open"], r["close"])
                    if o and abs(c / o - 1) > EXIT_BIG_MOVE}
        except Exception as e:
            log.warning("deribit: Bitcoin's daily candles: %s", e)
            return days
        self._big = (now, days)
        return days

    def exit_rows(self):
        return self._read("SELECT e.sig_id, e.ts, e.cur, e.expiry, e.side, e.price, e.fee, e.want, e.shares, e.a_seen, e.a_ts, e.a_got, "
                          "e.b_seen, e.b_ts, e.b_got, s.outcome, e.checks, e.last_bid, e.a_bid, e.b_bid FROM drb_exit e "
                          "JOIN ld_signals s ON s.id = e.sig_id WHERE e.want >= ? ORDER BY e.ts", (MIN_BUY,))

    def exit_card(self, now=None, fresh=False, kept=False):
        """The shadow's card: for hold and each rule, the pilot's budget replayed on the settled signals; the verdict by the
        rules set beforehand. Worked out every EXIT_CARD_TTL at most (its bootstrap); kept=True (the tabs): the one worked
        out last, however old (the research's loop works it out again)."""
        now = now or time.time()
        at, card = self._exit_card
        if card is not None and not fresh and (kept or now - at < EXIT_CARD_TTL):
            return card
        st = self.exit_state()
        s = self.settings()
        budget, per_exp = s["budget"], s["per_expiry"]
        rows = self.exit_rows()
        settled = [r for r in rows if r[15] is not None]
        since = st.get("since")
        days = max(0.0, (now - since) / 86400) if since else 0.0
        grp = lambda r: (r[2], round(r[3]))

        def item(r, k, only=None):
            win = win_of(r[4], r[15])
            hold = r[8] * win - r[7] - r[8] * (r[6] or 0.0)
            if k is not None:
                ts, got = (r[10], r[11]) if k == "A" else (r[13], r[14])
                # (1.585: only=far / near, the report's split: the sale counted only with more / less than a day left)
                if ts is not None and ts < r[3] and (only is None or (r[3] - ts > EXIT_FAR) == (only == "far")):
                    return (r[1], grp(r), r[7], ts, got - r[7] - r[8] * (r[6] or 0.0))
            return (r[1], grp(r), r[7], r[3], hold)

        def adv(rs, k, tag=None):
            def its(k2):
                out = [item(r, k2) for r in rs]
                return out if tag is None else [(x[0], (x[1], t), *x[2:]) for x, t in zip(out, tag)]
            return replay(its(k), budget, per_exp)[0] - replay(its(None), budget, per_exp)[0]
        groups = sorted({grp(r) for r in settled})
        big = self._big_days(now) if settled else set()
        span = lambda r: {time.strftime("%Y-%m-%d", time.gmtime(t)) for t in range(int(r[1]), int(r[3]) + 1, 86400)} | \
            {time.strftime("%Y-%m-%d", time.gmtime(r[3]))}
        hold_pnl, hold_n = replay([item(r, None) for r in settled], budget, per_exp)
        xs = [item(r, None)[4] for r in settled]
        hm, ht = cluster_t(xs, [grp(r) for r in settled]) if xs else (None, None)
        gate = len(settled) >= EXIT_N and len(groups) >= EXIT_CLUSTERS and days >= EXIT_DAYS
        rules = []
        for k, x in EXIT_RULES:
            pnl, n_taken = replay([item(r, k) for r in settled], budget, per_exp)
            a = pnl - hold_pnl
            fired = [r for r in settled if (r[10] if k == "A" else r[13]) is not None and (r[10] if k == "A" else r[13]) < r[3]]
            seen = [r for r in settled if (r[9] if k == "A" else r[12]) is not None]
            fill = len(fired) / len(seen) if seen else None
            p = halves = drop_best = no_big = None
            if len(groups) >= 2:
                rng = random.Random(11)
                by = {}
                for r in settled:
                    by.setdefault(grp(r), []).append(r)
                if gate:  # (the bootstrap, seconds of work: only once there is a verdict to give)
                    le0 = 0
                    for _ in range(EXIT_BOOT):
                        draws = [groups[rng.randrange(len(groups))] for _ in groups]
                        pick = [(r, j) for j, g in enumerate(draws) for r in by[g]]
                        le0 += adv([r for r, _ in pick], k, [j for _, j in pick]) <= 0
                    p = le0 / EXIT_BOOT
                half = len(settled) // 2
                halves = [round(adv(settled[:half], k), 2), round(adv(settled[half:], k), 2)]
                drop_best = round(min(adv([r for r in settled if grp(r) != g], k) for g in groups), 2)
            if big is not None:
                no_big = round(adv([r for r in settled if not (span(r) & big)], k), 2)
            ok = {"adv": a > 0, "p": p is not None and p <= EXIT_P_GO, "halves": bool(halves) and min(halves) > 0,
                  "drop_best": drop_best is not None and drop_best >= 0, "no_big": no_big is not None and no_big >= 0,
                  "fill": fill is not None and fill >= EXIT_FILL}
            passed = all(ok.values())
            if not gate or big is None:  # (1.549: Bitcoin's candles not read: no verdict this pass, never a DROP for it)
                v = "collecting"
            elif passed:
                v = "go"
            elif a <= 0 or (p is not None and p > EXIT_P_FAIL) or len(settled) >= EXIT_N_MAX:
                v = "drop"
            else:
                v = "extend"
            # (1.585, the research of 15.12: selling early can only help far from the expiry; the report, not a rule)
            split = {}
            for only in ("far", "near"):
                ts_k = (lambda r: r[10]) if k == "A" else (lambda r: r[13])
                split[only] = {"adv": round(replay([item(r, k, only) for r in settled], budget, per_exp)[0] - hold_pnl, 2),
                               "n": sum(1 for r in fired if (r[3] - ts_k(r) > EXIT_FAR) == (only == "far"))}
            rules.append({"key": k, "x": x, "pnl": round(pnl, 2), "taken": n_taken, "adv": round(a, 2), "p": p, "halves": halves,
                          "drop_best": drop_best, "no_big": no_big, "fired": len(fired), "seen": len(seen),
                          "fill": None if fill is None else round(fill, 3), "ok": ok, "verdict": v, "split": split})
        frozen = st.get("verdict") or {}
        for r in rules:  # (a verdict once given stays)
            if r["key"] in frozen:
                r.update(verdict=frozen[r["key"]]["verdict"], at=frozen[r["key"]]["at"], then=frozen[r["key"]].get("then"))
        go = [r for r in rules if r["verdict"] == "go"]
        win = max(go, key=lambda r: r["adv"])["key"] if go else None
        vs = {r["verdict"] for r in rules}
        verdict = "go" if go else "drop" if vs == {"drop"} else "extend" if "extend" in vs else "collecting"
        need = EXIT_N_MAX if verdict == "extend" else EXIT_N
        progress = 1.0 if verdict in ("go", "drop") else min(len(settled) / need, len(groups) / EXIT_CLUSTERS,
                                                             days / EXIT_DAYS if since else 0.0, 1.0)
        open_ = [r for r in rows if r[15] is None]
        card = {"since": since, "days": round(days, 2), "now": now, "n": len(settled), "groups": len(groups), "tracked": len(rows),
                "open": len(open_), "watching": sum(1 for r in open_ if r[3] > now), "checks": sum(r[16] or 0 for r in rows),
                "need": {"n": EXIT_N, "n_max": EXIT_N_MAX, "groups": EXIT_CLUSTERS, "days": EXIT_DAYS, "p_go": EXIT_P_GO,
                         "p_fail": EXIT_P_FAIL, "fill": EXIT_FILL, "big_move": EXIT_BIG_MOVE},
                "budget": budget, "per_expiry": per_exp, "big_days": None if big is None else sorted(big), "big_unread": big is None,
                "hold": {"pnl": round(hold_pnl, 2), "taken": hold_n, "mean_cents": None if hm is None else round(hm * 100, 2),
                         "t": None if ht is None else round(ht, 2)},
                "rules": rules, "verdict": verdict, "winner": win, "progress": round(progress, 4),
                "ends": (since + EXIT_DAYS * 86400) if since else None,
                "live_rule": st.get("live_rule"), "pushed_at": st.get("pushed_at"),
                "sold": [{"id": r[0], "ts": r[1], "rule": r[2], "got": r[3], "pnl": r[4]} for r in
                         self._read("SELECT id, sold, sold_rule, sold_got, pnl FROM drb_live WHERE sold IS NOT NULL ORDER BY sold DESC LIMIT 20")]}
        self._exit_card = (now, card)
        return card

    def exit_judge(self, now):
        """A verdict, once given, kept (the card would otherwise move with each new signal). Every EXIT_CARD_TTL."""
        c = self.exit_card(now)
        frozen = self.exit_state().get("verdict") or {}
        new = {r["key"]: {"verdict": r["verdict"], "at": now, "then": {k: r[k] for k in ("adv", "p", "halves", "drop_best", "no_big", "fill")}
                          | {"n": c["n"], "groups": c["groups"]}}
               for r in c["rules"] if r["verdict"] in ("go", "drop") and r["key"] not in frozen}
        if new:
            self._exit_save(lambda x: x.__setitem__("verdict", dict(new, **(x.get("verdict") or {}))))
            log.warning("DERIBIT early sale's verdict: %s", new)

    def exit_push(self, rule, now=None):
        """The owner's push (his click is the confirmation): the rule that passed sells the pilot's real positions early.
        Only a rule whose verdict is GO; rule None switches it off."""
        now = now or time.time()
        if rule is None:
            self._exit_save(lambda x: (x.pop("live_rule", None), x.__setitem__("off_at", now)))
            return {"ok": True, "card": self.exit_card(now, fresh=True)}
        if (self.exit_state().get("verdict") or {}).get(rule, {}).get("verdict") != "go":
            return {"error": "אפשר לדחוף רק כלל שהמחקר אישר"}
        self._exit_save(lambda x: x.update(live_rule=rule, pushed_at=now))
        log.warning("DERIBIT early sale pushed: rule %s", rule)
        return {"ok": True, "card": self.exit_card(now, fresh=True)}

    def exit_live(self, now):
        """The pushed rule on the pilot's real positions: when selling all of a position's shares into the bids there are,
        less the fee, brings back what it cost and x on top, sell it (fill-or-kill, at the lowest bid that walk reached:
        never below). The shares sold are the ones held, rounded down."""
        if not self._sell_lock.acquire(blocking=False):
            return
        try:
            self._exit_live(now)
        finally:
            self._sell_lock.release()

    def take_loop(self, stop):
        """(1.590) The sale at the owner's profit, every TAKE_EVERY seconds on a thread of its own."""
        while not stop.is_set():
            try:
                self.exit_live(time.time())
            except Exception as e:
                log.warning("DERIBIT take: %s", e)
            stop.wait(TAKE_EVERY)

    @staticmethod
    def _take_hit(got, paid, n, sh, take):
        """(1.590) Does getting got for n of the sh shares bought for paid take TAKE of the most they can win?"""
        part = paid * (n / sh) if sh > 0 else paid
        most = n - part  # (each share $1 at the decision)
        return bool(take) and most > 0 and got - part >= take * most - 1e-9

    def _exit_live(self, now):
        rule = self.exit_state().get("live_rule")
        x = dict(EXIT_RULES).get(rule)
        S = self.settings()
        take = (S.get("take_pct") or 0.0) / 100.0
        t = self.T.trader
        if (x is None and not take) or not (t and t.configured()) or not S["live"]:  # (the pilot off: no real order of its at all)
            return
        try:
            if t.stopped():
                return
        except Exception:
            return
        with self.lock:
            rows = self.db.execute("SELECT d.id, s.token, d.shares, d.paid, d.price, d.fee FROM drb_live d JOIN ld_signals s ON s.id = d.sig_id "
                                   "WHERE d.status='filled' AND d.pnl IS NULL AND d.sold IS NULL AND d.expiry > ? AND s.token IS NOT NULL",
                                   (now,)).fetchall()
        # (a pushed rule's sale: again after EXIT_RETRY; the owner's take: after TAKE_RETRY, a sale of any kind not in the
        #  last 15 seconds)
        rule_ok = {r[0]: x is not None and now - self._sell_tried.get(r[0], 0.0) >= EXIT_RETRY for r in rows}
        take_ok = {r[0]: bool(take) and now - self._take_tried.get(r[0], 0.0) >= TAKE_RETRY
                   and now - self._sell_tried.get(r[0], 0.0) >= 15 for r in rows}
        rows = [r for r in rows if rule_ok[r[0]] or take_ok[r[0]]]
        if not rows:
            return
        books = self._books(sorted({r[1] for r in rows}))
        for i, tok, sh, paid, price, fee in rows:
            if tok not in books:
                continue
            held = t.token_balance(tok) if hasattr(t, "token_balance") else None
            if held is None:  # (1.549: what is held not known: no sale)
                continue
            n = math.floor(min(sh, held) * 100 + 1e-9) / 100
            rate = self._rate(price, fee)

            def why(w):  # (the pushed rule's, else the owner's profit, else None)
                if not w:
                    return None
                low = n * (w[1] - rate * w[1] * (1 - w[1]))  # (every share at the lowest price the walk reaches)
                if rule_ok[i] and w[0] - paid >= x * paid and low - paid >= x * paid:
                    return rule
                if take_ok[i] and self._take_hit(w[0], paid, n, sh, take) and self._take_hit(low, paid, n, sh, take):
                    return f"take{S['take_pct']:g}"
                return None
            walk = walk_bids(books[tok], n, rate) if n > 0 else None
            if not why(walk):
                continue
            # (the book read again just before the order: the lowest price it may fill at must still bring it)
            walk = walk_bids(self._books([tok]).get(tok) or [], n, rate)
            sold_rule = why(walk)
            if not sold_rule:
                continue
            (self._sell_tried if sold_rule == rule else self._take_tried)[i] = now
            try:
                status, got, sold, err = t.sell(tok, n, walk[1])
            finally:  # (the chaos review: the next try reads what is held anew, never a minute-old balance)
                getattr(t, "__dict__", {}).get("_tok_bal", {}).pop(tok, None)
            if status != "filled":
                log.warning("DERIBIT early sale refused (%s): %s", i, err)
                continue
            with self.lock:
                self.db.execute("UPDATE drb_live SET sold=?, sold_got=?, sold_rule=?, pnl=?, settled=?, redeemed=? WHERE id=?",
                                (now, got, sold_rule, got - paid, now, now, i))
                self.db.commit()
            self._marks = (0.0, None, {})
            log.warning("DERIBIT early sale (%s): position %s, %.2f shares for $%.2f (paid $%.2f)", sold_rule, i, sold, got, paid)
            if getattr(t, "_balance", None):
                t._balance = None

    def sell_now(self, pid, now=None, limit=None):
        with self._sell_lock:
            return self._sell_now(pid, now, limit)

    def _sell_now(self, pid, now=None, limit=None):
        """(1.558, the owner, 11.12.2026: a button by each open trade, "close it and lock the profit") one real position
        sold now, by the owner's click: all its shares held (rounded down) into the bids there are, fill-or-kill at the
        lowest bid that walk reaches, never below; the book read just before. A loss is sold too: what the click says."""
        now = now or time.time()
        t = self.T.trader
        if not (t and t.configured()):
            return {"error": "הארנק לא מחובר"}
        with self.lock:
            r = self.db.execute("SELECT d.id, s.token, d.shares, d.paid, d.price, d.fee FROM drb_live d JOIN ld_signals s ON s.id = d.sig_id "
                                "WHERE d.id=? AND d.status='filled' AND d.pnl IS NULL AND d.sold IS NULL AND d.expiry > ?",
                                (pid, now)).fetchone()
        if not r:
            return {"error": "הטרייד כבר לא פתוח (נמכר, הוכרע או שעבר המועד)"}
        i, tok, sh, paid, price, fee = r
        if not tok:
            return {"error": "לא ידוע איזה טוקן מוחזק"}
        if now - self._sell_tried.get(i, 0.0) < 15:
            return {"error": "מכירה שלו נשלחה לפני רגע"}
        held = t.token_balance(tok) if hasattr(t, "token_balance") else None
        if held is None:
            return {"error": "לא ידוע כמה מניות מוחזקות כרגע: לא נשלחה מכירה"}
        n = math.floor(min(sh or 0.0, held) * 100 + 1e-9) / 100
        if n <= 0:
            return {"error": "אין מניות שלו בארנק"}
        walk = walk_bids(self._books([tok]).get(tok) or [], n, self._rate(price, fee))
        if not walk:
            return {"error": "אין בספר מספיק קונים לכל המניות עכשיו"}
        if limit is not None and walk[1] < float(limit) - 1e-9:  # (1.585: the window's click: never under the price it showed)
            return {"error": f"המחיר זז: כדי למכור הכול צריך לרדת עד {walk[1] * 100:.1f}¢, מתחת ל-{float(limit) * 100:.1f}¢ שהחלון הראה. לא נמכר"}
        self._sell_tried[i] = now
        status, got, sold, err = t.sell(tok, n, walk[1])
        if status != "filled":
            log.warning("DERIBIT sale by hand refused (%s): %s", i, err)
            return {"error": f"המכירה לא בוצעה: {err}"}
        with self.lock:
            self.db.execute("UPDATE drb_live SET sold=?, sold_got=?, sold_rule=?, pnl=?, settled=?, redeemed=? WHERE id=?",
                            (now, got, "hand", got - paid, now, now, i))
            self.db.commit()
        self._marks = (0.0, None, {})
        if getattr(t, "_balance", None):
            t._balance = None
        log.warning("DERIBIT sale by hand: position %s, %.2f shares for $%.2f (paid $%.2f)", i, sold, got, paid)
        return {"ok": True, "id": i, "shares": round(sold, 2), "got": round(got, 2), "pnl": round(got - paid, 2)}

    # --- (1.585) the late salvage: its shadow card (the research of 15.12) ---
    def _full_books(self, tokens):
        """{token: (bids, asks)}, each [(price, size)], from Polymarket's public books."""
        out = {}
        for i in range(0, len(tokens), 100):
            for b in self.T.get(f"{CLOB}/books", [{"token_id": t} for t in tokens[i:i + 100]], timeout=10) or []:
                out[b.get("asset_id")] = ([(float(x["price"]), float(x["size"])) for x in b.get("bids") or []],
                                          [(float(x["price"]), float(x["size"])) for x in b.get("asks") or []])
        return out

    def _card_state(self, key):
        r = self._read("SELECT value FROM meta WHERE key=?", (key,))
        return (json.loads(r[0][0]) if r else None) or {}

    def _card_since(self, key, now):
        st = self._card_state(key)
        if not st.get("since"):
            st = self._card_save(key, lambda x: x.setdefault("since", now))
        return st

    def _card_save(self, key, change):
        with self.lock:
            st = self.T.meta(key, {}) or {}
            change(st)
            self.T.set_meta(key, st)
        return st

    def salvage_watch(self, now=None):
        """Once a minute, in the last hour of each shadow position (the early sale's: every signal, sized as the pilot buys
        it): the real best bid and its size. It fires, once, when the shares at that bid are worth SALV_DOWN of what was
        paid or less: what a sale at that bid would bring, whether the bid's size covered every share, and the book's
        middle then (the research's chart). Shadow only: nothing is sold."""
        now = now or time.time()
        if not self._salv_busy.acquire(blocking=False):
            return
        try:
            self._card_since("deribit_salvage", now)
            with self.lock:
                rows = self.db.execute(
                    "SELECT e.sig_id, e.token, e.price, e.fee, e.want, e.shares, v.checks, v.last_bid FROM drb_exit e LEFT JOIN drb_salvage v ON v.sig_id = e.sig_id "
                    "WHERE e.expiry > ? AND e.expiry - ? <= ? AND e.want >= ? AND e.token IS NOT NULL AND v.ts IS NULL "
                    "AND (v.last_check IS NULL OR ? - v.last_check >= ?)", (now, now, SALV_LEFT, MIN_BUY, now, SALV_EVERY - 5)).fetchall()
            if not rows:
                return
            books = self._full_books(sorted({r[1] for r in rows}))
            with self.lock:
                for sid, tok, price, fee, want, sh, checks, was in rows:
                    if tok not in books:
                        continue
                    bids, asks = books[tok]
                    best = max(bids, default=None)
                    ask = min((p for p, _ in asks), default=None)
                    self.db.execute("INSERT OR IGNORE INTO drb_salvage (sig_id) VALUES (?)", (sid,))
                    self.db.execute("UPDATE drb_salvage SET checks = checks + 1, last_check = ?, last_bid = ?, last_size = ? WHERE sig_id = ?",
                                    (now, best[0] if best else None, best[1] if best else None, sid))
                    b = best[0] if best else 0.0
                    if sh * b > SALV_DOWN * want + 1e-9:
                        continue
                    if not best and not (checks and was is None):  # (an empty book: a glitch once, gone twice in a row)
                        continue
                    rate = self._rate(price, fee)
                    self.db.execute("UPDATE drb_salvage SET ts = ?, bid = ?, size = ?, ask = ?, mid = ?, value = ?, got = ?, cover = ? WHERE sig_id = ?",
                                    (now, b, best[1] if best else 0.0, ask, (b + ask) / 2 if best and ask is not None else None,
                                     sh * b, sh * (b - rate * b * (1 - b)), int(bool(best) and best[1] >= sh - 1e-9), sid))
                self.db.commit()
        finally:
            self._salv_busy.release()

    def salvage_loop(self, stop):
        """(1.585) its own minute, apart from the research's two-minute pass."""
        while not stop.is_set():
            t0 = time.time()
            try:
                self.salvage_watch(t0)
            except Exception:
                log.exception("deribit: the late salvage's watch")
            stop.wait(max(5.0, SALV_EVERY - (time.time() - t0)))

    def salvage_rows(self):
        return self._read("SELECT e.sig_id, e.ts, e.cur, e.expiry, e.side, e.price, e.fee, e.want, e.shares, s.outcome, v.ts, v.bid, "
                          "v.size, v.mid, v.got, v.cover, v.checks FROM drb_exit e JOIN ld_signals s ON s.id = e.sig_id "
                          "LEFT JOIN drb_salvage v ON v.sig_id = e.sig_id WHERE e.want >= ? ORDER BY e.ts", (MIN_BUY,))

    def salvage_card(self, now=None, fresh=False, kept=False):
        """The late salvage's card: the pilot's budget replayed on the settled shadow positions, holding against selling at
        the real best bid when it fired (a sale only when that bid's size covered every share), and the verdict by the
        rules set beforehand (the research of 15.12)."""
        now = now or time.time()
        at, card = self._salv_card
        if card is not None and not fresh and (kept or now - at < EXIT_CARD_TTL):
            return card
        st = self._card_state("deribit_salvage")
        s = self.settings()
        budget, per_exp = s["budget"], s["per_expiry"]
        rows = self.salvage_rows()
        since = st.get("since")
        days = max(0.0, (now - since) / 86400) if since else 0.0
        # (only what had its whole last hour after the watch began, and was read in it: a deploy's gap is not a "hold")
        rows = [r for r in rows if since and r[3] > since + SALV_LEFT and ((r[16] or 0) > 0 or r[9] is None)]
        settled = [r for r in rows if r[9] is not None]
        grp = lambda r: (r[2], round(r[3]))
        fired = lambda r: r[10] is not None and r[10] < r[3]
        sold = lambda r: fired(r) and bool(r[15])

        def item(r, salvage):
            hold = r[8] * win_of(r[4], r[9]) - r[7] - r[8] * (r[6] or 0.0)
            if salvage and sold(r):
                return (r[1], grp(r), r[7], r[10], (r[14] or 0.0) - r[7] - r[8] * (r[6] or 0.0))
            return (r[1], grp(r), r[7], r[3], hold)

        def gain(rs):
            return replay([item(r, True) for r in rs], budget, per_exp)[0] - replay([item(r, False) for r in rs], budget, per_exp)[0]
        fires = [r for r in settled if fired(r)]
        sales = [r for r in fires if r[15]]
        f_groups = sorted({grp(r) for r in fires})
        groups = sorted({grp(r) for r in settled})
        gate = len(fires) >= SALV_N and len(f_groups) >= SALV_CLUSTERS and days >= SALV_DAYS
        g = gain(settled) if settled else 0.0
        p = halves = drop_best = no_big = None
        if len(groups) >= 2:
            by = {}
            for r in settled:
                by.setdefault(grp(r), []).append(r)
            if gate:
                rng = random.Random(13)
                le0 = 0
                for _ in range(EXIT_BOOT):
                    draws = [groups[rng.randrange(len(groups))] for _ in groups]
                    pick = [(r, j) for j, gg in enumerate(draws) for r in by[gg]]
                    its = lambda sv: [(x[0], (x[1], j), *x[2:]) for x, j in ((item(r, sv), j) for r, j in pick)]
                    le0 += replay(its(True), budget, per_exp)[0] - replay(its(False), budget, per_exp)[0] <= 0
                p = le0 / EXIT_BOOT
            half = len(settled) // 2
            halves = [round(gain(settled[:half]), 2), round(gain(settled[half:]), 2)]
            drop_best = round(min(gain([r for r in settled if grp(r) != gg]) for gg in groups), 2)
        big = self._big_days(now) if settled else set()
        if big is not None:
            span = lambda r: {time.strftime("%Y-%m-%d", time.gmtime(t)) for t in range(int(r[1]), int(r[3]) + 1, 86400)} | \
                {time.strftime("%Y-%m-%d", time.gmtime(r[3]))}
            no_big = round(gain([r for r in settled if not (span(r) & big)]), 2)
        won = sum(1 for r in sales if win_of(r[4], r[9]) > 0.5) / len(sales) if sales else None
        cover = len(sales) / len(fires) if fires else None
        gaps = sorted(r[13] - r[11] for r in fires if r[13] is not None and r[11] is not None)
        med = (gaps[len(gaps) // 2] if len(gaps) % 2 else (gaps[len(gaps) // 2 - 1] + gaps[len(gaps) // 2]) / 2) if gaps else None
        ok = {"gain": g > 0, "p": p is not None and p <= SALV_P_GO, "halves": bool(halves) and min(halves) > 0,
              "drop_best": drop_best is not None and drop_best >= 0, "no_big": no_big is not None and no_big >= 0,
              "won": won is not None and won <= SALV_WON_GO, "cover": cover is not None and cover >= SALV_COVER,
              "gap": med is not None and med <= SALV_GAP_GO}
        if not gate or big is None:  # (Bitcoin's candles not read: no verdict this pass, never a DROP for it)
            v = "collecting"
        elif all(ok.values()):
            v = "go"
        elif g <= 0 or (won is not None and won > SALV_WON_DROP) or (med is not None and med > SALV_GAP_DROP) or len(fires) >= SALV_N_MAX:
            v = "drop"
        else:
            v = "extend"
        frozen = st.get("verdict")
        if frozen:
            v = frozen["verdict"]
        done = v in ("go", "drop")
        progress = 1.0 if done else min(len(fires) / (SALV_N_MAX if v == "extend" else SALV_N), len(f_groups) / SALV_CLUSTERS, days / SALV_DAYS if since else 0.0, 1.0)
        open_ = [r for r in rows if r[9] is None and r[3] > now]
        hold_pnl, hold_n = replay([item(r, False) for r in settled], budget, per_exp)
        card = {"since": since, "days": round(days, 2), "now": now, "n": len(settled), "fires": len(fires), "sales": len(sales),
                "groups": len(f_groups), "watching": sum(1 for r in open_ if r[3] - now <= SALV_LEFT), "open": len(open_),
                "checks": sum(r[16] or 0 for r in rows), "gain": round(g, 2), "hold": {"pnl": round(hold_pnl, 2), "taken": hold_n},
                "p": p, "halves": halves, "drop_best": drop_best, "no_big": no_big, "big_unread": big is None,
                "won": None if won is None else round(won, 3), "cover": None if cover is None else round(cover, 3),
                "gap_cents": None if med is None else round(med * 100, 2), "ok": ok, "verdict": v, "at": (frozen or {}).get("at"),
                "progress": round(progress, 4), "ends": (since + SALV_DAYS * 86400) if since else None,
                "need": {"n": SALV_N, "n_max": SALV_N_MAX, "groups": SALV_CLUSTERS, "days": SALV_DAYS, "p_go": SALV_P_GO, "won_go": SALV_WON_GO,
                         "won_drop": SALV_WON_DROP, "cover": SALV_COVER, "gap_go": SALV_GAP_GO, "gap_drop": SALV_GAP_DROP,
                         "down": SALV_DOWN, "left": SALV_LEFT, "big_move": EXIT_BIG_MOVE},
                "recent": [{"id": r[0], "cur": r[2], "expiry": r[3], "side": r[4], "at": r[10], "bid": r[11], "mid": r[13],
                            "cover": bool(r[15]), "outcome": None if r[9] is None else bool(win_of(r[4], r[9]) > 0.5)}
                           for r in rows if r[10] is not None][-8:][::-1]}
        self._salv_card = (now, card)
        return card

    def salvage_judge(self, now):
        """The card worked out every EXIT_CARD_TTL; a GO or a DROP, once given, kept."""
        c = self.salvage_card(now)
        if c["verdict"] in ("go", "drop") and not c.get("at"):
            then = {k: c[k] for k in ("gain", "p", "halves", "drop_best", "no_big", "won", "cover", "gap_cents", "fires", "groups")}
            self._card_save("deribit_salvage", lambda x: x.setdefault("verdict", {"verdict": c["verdict"], "at": now, "then": then}))
            self._salv_card = (0.0, None)
            log.warning("DERIBIT late salvage's verdict: %s %s", c["verdict"], then)

    # --- (1.585) the re-signal: its shadow card (the research of 15.12) ---
    def on_resignal(self, sig, now=None):
        """The ladder found its gap again on a market it already signalled (the research records one signal a market): with
        less than RESIG_LEFT to go, on the same side, one in each RESIG_WINDOW from the first signal (its own first window
        aside), and what the pilot itself would buy. A would-be $5 buy, never a real one; its book read again 10 s on."""
        now = now or time.time()
        if not sig.get("cid") or not now < sig["expiry"] < now + RESIG_LEFT:
            return None
        model = sig.get("model")
        if (sig.get("gap") or 0.0) > MAX_GAP or model is None or not MODEL_RANGE[0] <= model <= MODEL_RANGE[1]:
            return None
        self._card_since("deribit_resignal", now)
        want = math.floor(min(RESIG_STAKE, (sig.get("size") or 0.0) * sig["price"]) * 100) / 100
        with self.lock:
            first = self.db.execute("SELECT id, ts, side FROM ld_signals WHERE cid=?", (sig["cid"],)).fetchone()
            if not first or first[2] != sig["side"]:
                return None
            w = int((now - first[1]) // RESIG_WINDOW)
            if w < 1:
                return None
            c = self.db.execute("INSERT OR IGNORE INTO drb_resignal (ts, sig_id, cid, cur, strike, expiry, side, price, size, model, gap, fee, "
                                "token, win, want) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                                (now, first[0], sig["cid"], sig["cur"], sig.get("strike"), sig["expiry"], sig["side"], sig["price"],
                                 sig.get("size"), model, sig.get("gap"), sig.get("fee") or 0.0, sig.get("token"), w, want))
            rid = c.lastrowid if c.rowcount else None
            if rid:
                self.db.commit()
        if rid and sig.get("token"):
            timer = threading.Timer(RECHECK_AFTER, self._resig_recheck, (rid, sig["token"], sig["price"]))
            timer.daemon = True
            timer.start()
        return rid

    def _resig_recheck(self, rid, token, price, now=None):
        now = now or time.time()
        try:
            b = self.T.get(f"{CLOB}/book?token_id={token}", timeout=10) or {}
            asks = [(float(x["price"]), float(x["size"])) for x in b.get("asks") or []]
            best = min((p for p, _ in asks), default=None)
            sh = sum(z for p, z in asks if p <= price + 1e-9)
            ok = int(sh * price >= RESIG_STAKE - 1e-9)
        except Exception:
            best, sh, ok = None, 0.0, 0
        try:
            with self.lock:
                self.db.execute("UPDATE drb_resignal SET r_ts=?, r_best=?, r_shares=?, r_ok=? WHERE id=?", (now, best, sh, ok, rid))
                self.db.commit()
        except Exception:
            log.exception("deribit: the re-signal's recheck")

    def resig_card(self, now=None, fresh=False, kept=False):
        now = now or time.time()
        at, card = self._resig_card
        if card is not None and not fresh and (kept or now - at < EXIT_CARD_TTL):
            return card
        st = self._card_state("deribit_resignal")
        since = st.get("since")
        days = max(0.0, (now - since) / 86400) if since else 0.0
        rows = self._read("SELECT r.id, r.ts, r.cur, r.expiry, r.side, r.price, r.fee, r.want, r.r_ok, s.outcome, r.strike, r.gap, r.r_ts "
                          "FROM drb_resignal r JOIN ld_signals s ON s.cid = r.cid WHERE r.want >= ? ORDER BY r.ts", (MIN_BUY,))
        settled = [r for r in rows if r[9] is not None]
        pnl = lambda r: (r[7] / r[5]) * (win_of(r[4], r[9]) - (r[6] or 0.0)) - r[7]
        grp = lambda r: (r[2], round(r[3]))
        xs = [pnl(r) for r in settled]
        total = sum(xs)
        by = {}
        for r, x in zip(settled, xs):
            by[grp(r)] = by.get(grp(r), 0.0) + x
        gate = len(settled) >= RESIG_N and len(by) >= RESIG_CLUSTERS and days >= RESIG_DAYS
        p = halves = drop_best = None
        if len(by) >= 2:
            sums = list(by.values())
            rng = random.Random(17)
            p = sum(sum(sums[rng.randrange(len(sums))] for _ in sums) > 0 for _ in range(RESIG_BOOT)) / RESIG_BOOT
            half = len(xs) // 2
            halves = [round(sum(xs[:half]), 2), round(sum(xs[half:]), 2)]
            drop_best = round(total - max(sums), 2)
        chk = [r for r in rows if r[12] is not None]
        fill = sum(1 for r in chk if r[8]) / len(chk) if chk else None
        ok = {"total": total > 0, "p": p is not None and p >= RESIG_P_GO, "halves": bool(halves) and min(halves) > 0,
              "drop_best": drop_best is not None and drop_best > 0, "fill": fill is not None and fill >= RESIG_FILL}
        if not gate:
            v = "collecting"
        elif all(ok.values()):
            v = "go"
        elif (p is not None and p < RESIG_P_DROP) or len(settled) >= RESIG_N_MAX:
            v = "drop"
        else:
            v = "extend"
        frozen = st.get("verdict")
        if frozen:
            v = frozen["verdict"]
        done = v in ("go", "drop")
        need = RESIG_N_MAX if v == "extend" else RESIG_N
        progress = 1.0 if done else min(len(settled) / need, len(by) / RESIG_CLUSTERS, days / RESIG_DAYS if since else 0.0, 1.0)
        card = {"since": since, "days": round(days, 2), "now": now, "n": len(settled), "logged": len(rows), "open": len(rows) - len(settled),
                "groups": len(by), "total": round(total, 2), "mean_cents": round(total / sum(r[7] for r in settled) * 100, 2) if settled else None,
                "p": p, "halves": halves, "drop_best": drop_best, "fill": None if fill is None else round(fill, 3), "checked": len(chk),
                "ok": ok, "verdict": v, "at": (frozen or {}).get("at"), "progress": round(progress, 4),
                "ends": (since + RESIG_DAYS * 86400) if since else None,
                "need": {"n": RESIG_N, "n_max": RESIG_N_MAX, "groups": RESIG_CLUSTERS, "days": RESIG_DAYS, "p_go": RESIG_P_GO,
                         "p_drop": RESIG_P_DROP, "fill": RESIG_FILL, "stake": RESIG_STAKE, "left": RESIG_LEFT, "window": RESIG_WINDOW},
                "recent": [{"id": r[0], "ts": r[1], "cur": r[2], "strike": r[10], "expiry": r[3], "side": r[4], "price": r[5],
                            "gap": None if r[11] is None else round(r[11] * 100, 1), "fill": None if r[12] is None else bool(r[8]),
                            "pnl": None if r[9] is None else round(pnl(r), 2)} for r in rows[-8:]][::-1]}
        self._resig_card = (now, card)
        return card

    def resig_judge(self, now):
        c = self.resig_card(now)
        if c["verdict"] in ("go", "drop") and not c.get("at"):
            then = {k: c[k] for k in ("total", "p", "halves", "drop_best", "fill", "n", "groups")}
            self._card_save("deribit_resignal", lambda x: x.setdefault("verdict", {"verdict": c["verdict"], "at": now, "then": then}))
            self._resig_card = (0.0, None)
            log.warning("DERIBIT re-signal's verdict: %s %s", c["verdict"], then)

    # --- (1.585) the position's window: sell, lock, hold, add (the owner, 15.12.2026: "a window like we had before") ---
    def _pair(self, cid):
        if cid not in self._tokens:
            for closed in ("", "&closed=true"):
                for m in self.T.get(f"{GAMMA}/markets?limit=5{closed}&condition_ids={cid}", timeout=10) or []:
                    try:
                        toks = json.loads(m.get("clobTokenIds") or "[]")
                    except (ValueError, TypeError):
                        continue
                    if m.get("conditionId") == cid and len(toks) == 2:
                        self._tokens[cid] = (toks[0], toks[1])
                if cid in self._tokens:
                    break
        return self._tokens.get(cid)

    def _model_now(self, cur, strike, expiry, now):
        """Deribit's chance, now, that cur is above strike at expiry (the ladder's own model); the smile kept a minute."""
        from .papertests import smiles, digital
        at, sms, spot = self._smile.get(cur, (0.0, None, None))[:3]
        if sms is None or now - at > WIN_SMILE_TTL:
            try:
                sms = smiles(self.T.get(f"{DERIBIT}/get_book_summary_by_currency?currency={cur}&kind=option", timeout=10)["result"])
                spot = self.T.get(f"{DERIBIT}/get_index_price?index_name={cur.lower()}_usd", timeout=10)["result"]["index_price"]
                self._smile[cur] = (now, sms, spot)
            except Exception as e:
                log.warning("deribit: the window's model (%s): %s", cur, e)
                self._smile[cur] = (now, sms, spot, at)  # (tried again a minute on, not on each refresh; read when: `at`)
                if sms is None:
                    return None
        try:
            return digital(sms, now, expiry, strike, spot) if sms else None
        except Exception:
            return None

    @staticmethod
    def _walk(levels, shares, rate, buy):
        """shares bought from the asks (buy) or sold into the bids, best first: (dollars before the fee, the fee, the
        worst price reached), or None when the book doesn't hold them all."""
        left, gross, fee, worst = shares, 0.0, 0.0, None
        for p, z in sorted(levels, reverse=not buy):
            if left <= 1e-9:
                break
            take = min(left, z)
            gross += take * p
            fee += take * rate * p * (1 - p)
            left -= take
            worst = p
        return None if left > 1e-9 or worst is None else (gross, fee, worst)

    def window(self, pid, now=None):
        """One open real position against both its books now, for the window that refreshes while it is open. Reads
        only: the sale is sell_now's, by the owner's click."""
        now = now or time.time()
        r = self._read("SELECT d.id, d.cid, d.cur, d.strike, d.expiry, d.side, d.price, d.shares, d.paid, d.fee, s.token, d.ts "
                       "FROM drb_live d LEFT JOIN ld_signals s ON s.id = d.sig_id WHERE d.id=? AND d.status='filled' AND d.pnl IS NULL "
                       "AND d.sold IS NULL", (pid,))
        if not r:
            return {"error": "הטרייד כבר לא פתוח (נמכר, הוכרע או שעבר המועד)"}
        i, cid, cur, K, T, side, price, shares, paid, fee, tok, ts = r[0]
        pair = self._pair(cid)
        if not pair:
            return {"error": "לא הצלחתי לקרוא את השוק מפולימרקט, נסה שוב", "retry": True}
        own, oth = (pair[0], pair[1]) if side == "yes" else (pair[1], pair[0])
        books = self._full_books([own, oth])
        if own not in books or oth not in books:
            return {"error": "הספר לא נקרא, נסה שוב", "retry": True}
        t = self.T.trader
        held = t.token_balance(own) if t and t.configured() and hasattr(t, "token_balance") else None
        held_oth = t.token_balance(oth) if t and t.configured() and hasattr(t, "token_balance") else None
        n = math.floor(min(shares or 0.0, held if held is not None else shares or 0.0) * 100 + 1e-9) / 100
        rate = self._rate(price, fee)
        p_yes = self._model_now(cur, K, T, now) if T > now else None
        p = None if p_yes is None else (p_yes if side == "yes" else 1 - p_yes)
        sm = self._smile.get(cur) or ()
        model_at = sm[3] if len(sm) > 3 else sm[0] if sm else None  # (when the smile was last really read)

        def book(levels, asks):
            if not levels:
                return {"best": None, "shares": 0.0, "d1": 0.0, "d2": 0.0}
            best = min(p for p, _ in levels) if asks else max(p for p, _ in levels)
            near = lambda c: round(sum(p * z for p, z in levels if abs(p - best) <= c + 1e-9), 2)
            return {"best": best, "shares": round(sum(z for p, z in levels if abs(p - best) < 1e-9), 2), "d1": near(0.01), "d2": near(0.02)}
        ob, oa = books[own]
        xb, xa = books[oth]
        bid = max((p for p, _ in ob), default=None)
        ask = min((p for p, _ in oa), default=None)
        mid = round((bid + ask) / 2, 4) if bid is not None and ask is not None else None
        sw = self._walk(ob, n, rate, False) if n > 0 else None
        sell = None if not sw else {"gross": round(sw[0], 2), "fee": round(sw[1], 2), "got": round(sw[0] - sw[1], 2),
                                    "pnl": round(sw[0] - sw[1] - paid, 2), "limit": sw[2]}
        lw = self._walk(xa, n, rate, True) if n > 0 else None
        lock = None
        if lw:
            cost = lw[0] + lw[1]
            locked = n - paid - cost
            lock = {"cost": round(cost, 2), "fee": round(lw[1], 2), "limit": lw[2], "merge": round(n, 2), "locked": round(locked, 2),
                    "vs_sell": None if not sell else round(locked - sell["pnl"], 2), "under_min": cost < MIN_BUY}
        s = self.settings()
        used = max(0.0, -self.realised()) + self.open_cost()
        room = max(0.0, min(s["budget"] - used, s["per_expiry"] - self.open_cost(cur, T), s["per_hour"] - self.open_cost(None, T)))
        resig = (self._resig_card[1] or {}).get("verdict")
        add = None if ask is None else {"ask": ask, "shares": book(oa, True)["shares"],
                                        "edge": None if p is None else round(p - ask, 4),
                                        "edge_fee": None if p is None else round(p - ask - rate * ask * (1 - ask), 4),
                                        "room": round(room, 2), "card": resig or "collecting"}
        left = T - now
        return {"id": i, "now": now, "cur": cur, "strike": K, "expiry": T, "side": side, "entered": ts, "price": price,
                "shares": shares, "paid": paid, "held": held, "held_other": held_oth, "n": n, "hours_left": round(left / 3600, 2),
                "model": None if p is None else round(p, 4), "model_age": None if model_at is None else round(now - model_at), "mid": mid,
                "pnl_mid": None if mid is None else round(n * mid - paid, 2),
                "books": {"own": {"bid": book(ob, False), "ask": book(oa, True)}, "other": {"bid": book(xb, False), "ask": book(xa, True)}},
                "sell": sell, "lock": lock,
                "hold": {"model": None if p is None else round(n * p - paid, 2), "market": None if mid is None else round(n * mid - paid, 2),
                         "win": round(n - paid, 2), "lose": round(-paid, 2), "near": left < EXIT_FAR},
                "exit": (self._exit_card[1] or {}).get("verdict"), "add": add}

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

    def decided(self, rows, now):
        """(1.562, the owner, 11.12.2026: "those already decided: mark them by the date and hour, not even waiting for
        Polymarket, as a final success or loss, with the profit or loss in large") an open position whose hour has passed,
        judged by the market's own rule: the close of Binance's one-minute candle closing at the expiry, above the strike
        or not. For the page only: what is written, paid out and redeemed still waits for Polymarket's own resolution.
        {id: {"price", "won", "pnl", "at"}}; a candle not read yet: no entry (read again a minute later)."""
        out = {}
        for r in rows:
            i = r["id"]
            if r["expiry"] > now - DECIDE_AFTER:
                continue
            if i in self._decided:
                out[i] = self._decided[i]
                continue
            sym = BINANCE_SYM.get(r["cur"])
            if not sym or now - self._decide_tried.get(i, 0.0) < DECIDE_RETRY:
                continue
            self._decide_tried[i] = now
            start = int(round((r["expiry"] - 60) * 1000))
            for host in BINANCE_KLINES:
                try:
                    k = self.T.get(f"{host}/api/v3/klines?symbol={sym}&interval=1m&startTime={start}&limit=1", timeout=5)
                    if not (isinstance(k, list) and k and int(k[0][0]) == start):
                        continue
                    close = float(k[0][4])
                except Exception as e:
                    log.warning("deribit: Binance's candle at %s (%s): %s", r["expiry"], host, e)
                    continue
                won = (close > r["strike"]) == (r["side"] == "yes")
                self._decided[i] = out[i] = {"price": close, "won": won, "at": r["expiry"],
                                             "pnl": round(((r["shares"] or 0.0) if won else 0.0) - (r["paid"] or 0.0), 2)}
                break
        return out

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
        try:
            dec = self.decided(opened, now) if opened else {}
        except Exception as e:  # (nor on a candle)
            log.warning("deribit: the passed hours' verdicts: %s", e)
            dec = {}
        for o in opened:
            o["mark"] = marks.get(o["id"])
            o["decided"] = dec.get(o["id"])
        # (1.564, the owner: "not waiting for Polymarket: everything updated at once when the hour comes; then Polymarket's
        #  real payout checks it") a position judged by Binance's candle counts at once in the tab's result, its days and its
        #  months, and leaves the open ones. The record itself, the payout, the redemption and the pilot's own budget still
        #  wait for Polymarket's resolution (tick() checks the two agree).
        pend = [(o, o["decided"]) for o in opened if o["decided"]]
        real.extend((o["expiry"], d["pnl"]) for o, d in pend)
        p_pnl, p_won, p_cost = sum(d["pnl"] for _, d in pend), sum(1 for _, d in pend if d["won"]), sum(o["paid"] or 0 for o, _ in pend)
        priced = [o for o in opened if o["mark"] and o["mark"]["pnl"] is not None and not o["decided"]]
        open_value = {"pnl": round(sum(o["mark"]["pnl"] for o in priced), 2), "value": round(sum(o["mark"]["value"] for o in priced), 2),
                      "paid": round(sum(o["paid"] or 0 for o in priced), 2), "priced": len(priced), "n": len(opened) - len(pend), "at": now}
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
            "mismatch": self._mismatch[-10:],
            "summary": {"realised": round(realised + p_pnl, 2) + 0.0, "open_n": len(open_) - len(pend), "open_cost": round(open_cost - p_cost, 2),
                        "pending": {"n": len(pend), "pnl": round(p_pnl, 2), "confirmed": round(realised, 2)},
                        "budget_used": round(used, 2), "budget_left": round(max(0.0, s["budget"] - used), 2),
                        "orders": len(tried), "filled": len(filled), "fill_rate": round(len(filled) / len(tried), 3) if tried else None,
                        "settled": len(done) + len(pend), "wins": wins + p_won, "to_redeem": round(to_redeem, 2),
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
            "exit": self.exit_card(now, kept=True),
            "salvage": self.salvage_card(now, kept=True),  # (1.585: the research of 15.12's two shadow cards)
            "resignal": self.resig_card(now, kept=True),
            "scan": {"last": st.get("last"), "error": st.get("error") if (st.get("error_at") or 0) > (st.get("last") or 0) else None},
            "rules": {"stake": STAKE, "budget": BUDGET, "per_expiry": PER_EXPIRY, "recheck_s": RECHECK_AFTER},
        }
