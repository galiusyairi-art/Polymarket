"""💠 Neon, strategy 2: FairBot, oracle-anchored fair-value trading (1.535; the owner's spec "Polybot v1.508: FairBot",
10.12.2026: "build it exactly as written").

Polymarket's daily / weekly / monthly crypto price-threshold markets (BTC, ETH, SOL) priced in real time against the
spot (Binance, the markets' own resolution source; Coinbase when Binance can't be reached) and the options' implied
volatility (Deribit's free public API: the at-the-money volatility of the expiry, from its option book; its DVOL index,
then the coin's own 7-day realised volatility as the fallbacks; SOL from Deribit's USDC options, its realised
volatility the fallback):

- the parser takes only four exact wordings ("above", "less than", "reach", "dip to"), with the resolution rules the
  description must state (Binance, the coin's USDT pair, Close / High / Low) and the strike the outcome's own label
  names; anything else is ignored;
- fair_value(): the European digital for "above" / "below", the exact one-touch barrier for "reach" / "dip to";
- Mode A, an informed maker (0% maker fee): post-only quotes FV -/+ the half spread, skewed by the inventory, never
  crossing the book; replaced when FV moves 1.5c or more, left alone under 1c;
- Mode B, an opportunistic taker: a fill-and-kill buy when the ask is under FV by the edge and the taker fee, then at
  once a post-only sale at FV + 0.5c;
- the time stop: a position held over 24 hours is offered at min(FV, best ask);
- the risk: quarter-Kelly, at most 3% of the bankroll a trade and 8% a market, the net directional exposure of a coin
  at most 15%, and the day's P&L under -3% trips the kill switch (every quote cancelled, no entry, a mail): in real
  money only; in paper the day is only counted (1.537, the owner: "as long as it is not real money, never stop");
- paper (the default) is filled against the real books and the real prints, with latency and the queue ahead; live
  only by the owner's switch, with its confirmation.

1.540, the owner's "FairBot Critical Risk & Pricing Fixes" (from the 10.12.2026 paper day: $1,039 open on $600; 67% of
it No on "dip to"): the coin's 15% counts the positions and only the resting buys of the same direction; the positions'
cost + resting buys <= 85% of the bankroll, the cost alone <= 60%; the volatility at the strike (the smile's skew); the
one-touch barriers off (ALLOW_BARRIERS) and new buys only between 15c and 85c; maker buys in the top MAX_QUOTED_MARKETS
markets only (tightest book, then deepest; sales everywhere); the paper started afresh (the old one kept as "paper@1540").

1.543, the outside advisor's answers (10.12.2026, polybot/advisor/; the owner: "build them into the code"):
- A, Mode B (taker): MAX_GAP 0.25 -> 0.12, and no taker action on a Deribit read older than TAKER_IV_AGE (15 s). Its
  card, set before its data: from 1.543's start, >= 40 taker buys over >= 5 expiries, net markout (after the taker fee)
  at +1h > +1.5c AND at +24h > +1.0c, each with the cluster bootstrap's 90% lower bound > 0: pass. At >= 30 taker buys
  a mean +1h markout under 0: Mode B off for good (state "taker_on"; the bot runs as a pure informed maker).
- B, the quoted markets: eligible = no barrier, FV 15c-85c, |FV - mid| <= 12c, Gamma liquidity >= $2,000, the Yes book
  2 ticks (2c) wide or more (not a 1c queue a $600 account loses); ranked by |FV - mid| * ln(1 + liquidity); at most
  4 a coin and 2 a coin's expiry.
- C, the barriers stay off until a calibration on 1-minute high/low candles matches touch rates within 1.5c over >= 200
  windows and a 50-trade shadow markout passes (> +1.0c at +1h): not built yet.
- D, paper -> live: the paper gate (>= 7 days from 1.543, >= 100 closed round trips, net > +1.5% of the bankroll,
  <= 1 day the live bot would have stopped on) shown as a card; Stage 1 ($100 live, maker only, 6 markets, a parallel
  shadow, hard kill at -$15 or a live-vs-paper +1h markout gap under -2c after 40 fills) needs the owner's yes and is
  not built.
- Every maker / taker fill's Polymarket mid +1h and +24h later (fairbot_markouts; the settlement value when the market
  resolved first; the CLOB price history when the moment was missed).

Its own database (fairbot.sqlite): fairbot_trades, fairbot_positions, fairbot_daily_pnl, fairbot_orders, fairbot_state,
fairbot_markouts.
"""

import datetime as dt
import json
import logging
import math
import re
import sqlite3
import threading
import time
import urllib.parse

log = logging.getLogger("polybot.fairbot")

COINS = ("BTC", "ETH", "SOL")
NAMES = {"Bitcoin": "BTC", "Ethereum": "ETH", "Solana": "SOL"}
BINANCE_SYM = {"BTC": "BTCUSDT", "ETH": "ETHUSDT", "SOL": "SOLUSDT"}
TAGS = ("bitcoin", "ethereum", "solana")
GAMMA = "https://gamma-api.polymarket.com"
CLOB = "https://clob.polymarket.com"
DATA = "https://data-api.polymarket.com"
DERIBIT = "https://www.deribit.com/api/v2/public"
# (Binance answers 451 to Fly's machine as to the build machine, 10.12.2026: its public market-data host first, the
#  main one second, Coinbase last)
BINANCE_HOSTS = ("https://data-api.binance.vision", "https://api.binance.com")
COINBASE = "https://api.exchange.coinbase.com"
YEAR = 365 * 86400

# --- the feeds ---
POLL = 2.0  # s: the loop (spot, books, fills, the evaluation); 1.554, the owner's letter of 11.12: was 5 s (quotes stood stale)
SPOT_STALE = 15.0  # s: a spot older than this: no entry, every quote of the coin cancelled
IV_EVERY = 30.0  # s: Deribit's option book read again (a volatility doesn't move in 5 s; ~1 MB a read)
IV_STALE = 600.0  # s: older than this, the fallback
RV_EVERY = 600.0  # s: the 7-day realised volatility
FIND_EVERY = 600.0  # s: the markets found again
TRADES_EVERY = 10.0  # s: the prints read for the paper quotes
TRADES_PER_ROUND = 20  # markets' prints read a round, in turn (each read gives its last 100, by their time: none lost)
SETTLE_EVERY = 300.0
BINANCE_RETRY = 60.0
# --- the markets ---
MIN_DAYS, MAX_DAYS = 3.0, 21.0  # (1.554, the owner's letter: was 1-30; under 3 days the 1-day gamma feeds the snipers)
MIN_LIQUIDITY = 1000.0  # $: Gamma's liquidity of the market
MIN_FV, MAX_FV = 0.15, 0.85  # no new buy outside (1.540, the owner's fix: not the 85c-97c tails, where one move wipes ten wins)
MAX_GAP = 0.12  # (1.543, the advisor: was 0.25; a gap over 12c is stale or unmodelled news, not free money)
# |mid - FV| over this: the market isn't what the model reads (a touch already made...): left alone
# --- Mode A / B ---
HALF_SPREAD = 0.025
SKEW_CENTS = 0.02
REFRESH_MOVE = 0.015  # FV moved this much in a quote's favour: placed again (its place in the queue kept till then)
ADVERSE_REFRESH = 0.008  # (1.554) FV moved this much against a resting quote: cancelled and placed again at once
NO_CHURN = 0.01
TAKER_MIN_EDGE = 0.035
EXIT_PAD = 0.005
TIME_STOP = 6 * 3600  # (1.554: was 24 h) held this long: offered at min(FV, best ask)
TAKER_COOLDOWN = 60.0
TAKER_LATENCY = 0.3  # s: a paper taker's order meets the book read this much later
MAKER_LATENCY = 0.5  # s: a paper quote rests from this much after it was sent
CANCEL_LATENCY = 1.0  # s: (1.554) a paper cancel takes this long; a print or a cross through its price meanwhile still fills it
GHOST_SETTLE = 5.0  # s: a cancelled paper quote is let go once its market's prints were read this long after its cancel
GHOST_MAX = 180.0  # s: ... or this long after it at the latest
LE = "paper_le"  # (1.554) the live-equivalent paper book: paper's fills, none after the day's -3% (live would have stopped)
# --- the risk ---
BANKROLL = 600.0
KELLY = 0.25
PER_TRADE = 0.03
PER_MARKET = 0.08
NET_DELTA = 0.15
TOTAL_NET_DELTA = 0.25  # (1.553, the advisor's task 2) BTC + ETH + SOL together, net, either way: they move together (~0.85)
BL_EPS = 0.005  # (1.553) the call spread's half-width, a share of the strike
DAILY_DD = 0.03
# (1.540, the owner's fix "FairBot Critical Risk & Pricing Fixes", from the 10.12.2026 paper day: $1,039 open on $600)
MAX_DEPLOYED_FRAC = 0.85  # the positions' cost + every resting buy + a new buy, at most (live USDC is locked by resting buys)
MAX_OPEN_COST_FRAC = 0.60  # the positions' cost alone, never over (a paper fill is cut there; the buys cancelled at it)
ALLOW_BARRIERS = False  # "reach" / "dip to" (one-touch): off; when on, never a taker entry in them
BARRIERS = ("reach_up", "reach_down")
MAX_QUOTED_MARKETS = 12  # the markets with a maker buy at once: the tightest books (then the deepest); sales everywhere
MANUAL_KILL = "עצירת חירום ידנית"
MIN_BUY_USD = 1.0
# (1.543, the advisor's answers)
TAKER_IV_AGE = 15.0  # s: a taker action only on a Deribit read this fresh (IV_EVERY is 30 s: about half the passes)
QUOTE_MIN_LIQUIDITY = 2000.0  # $ of Gamma's liquidity, for a maker buy
QUOTE_MIN_SPREAD = 0.02  # the Yes book at least this wide (2 ticks), for a maker buy
QUOTE_PER_COIN = 4  # quoted markets of one coin, at most
QUOTE_PER_EXPIRY = 2  # quoted markets of one coin and expiry, at most
MARKOUTS = ((3600, "1h"), (86400, "24h"))
MARKOUT_EVERY = 30.0  # s
MARKOUT_LIVE_WINDOW = 1800.0  # s: a snapshot later than this after its moment: the price history instead
MARKOUT_HTTP = 12  # reads a round, at most
B_PASS_N = 40  # Mode B's card: taker buys with both markouts
B_FAIL_N = 30  # ... with the +1h markout, for the fail rule
B_EXPIRIES = 5
B_PASS_1H = 1.5  # cents, net of the taker fee
B_PASS_24H = 1.0
B_BOOT = 2000
GATE_DAYS = 7  # the paper gate (D)
GATE_ROUND_TRIPS = 100
GATE_PNL_PCT = 1.5
GATE_DD_DAYS = 1
STAGE1 = {"bankroll": 100.0, "max_quoted": 6, "maker_only": True, "kill_loss": 15.0, "kill_after_fills": 40, "kill_gap_c": -2.0,
          "promote_after_fills": 50, "promote_gap_c": 1.5, "promote_to": 600.0}

SCHEMA = """
CREATE TABLE IF NOT EXISTS fairbot_state (k TEXT PRIMARY KEY, v TEXT);
CREATE TABLE IF NOT EXISTS fairbot_trades (id INTEGER PRIMARY KEY, ts REAL, mode TEXT, cid TEXT, token TEXT, question TEXT,
    coin TEXT, outcome TEXT, side TEXT, kind TEXT, entry_kind TEXT, price REAL, shares REAL, usd REAL, fee REAL, fv REAL,
    entry REAL, realized REAL, oid TEXT);
CREATE INDEX IF NOT EXISTS fairbot_trades_ts ON fairbot_trades (mode, ts);
CREATE TABLE IF NOT EXISTS fairbot_positions (mode TEXT, token TEXT, cid TEXT, coin TEXT, outcome TEXT, shares REAL, cost REAL,
    opened REAL, origin TEXT, contract TEXT, PRIMARY KEY (mode, token));
CREATE TABLE IF NOT EXISTS fairbot_daily_pnl (day TEXT, mode TEXT, realized REAL, unrealized_start REAL, unrealized_end REAL,
    net REAL, trades INTEGER, equity REAL, PRIMARY KEY (day, mode));
CREATE TABLE IF NOT EXISTS fairbot_orders (id INTEGER PRIMARY KEY, mode TEXT, cid TEXT, slot TEXT, token TEXT, side TEXT,
    price REAL, shares REAL, matched REAL, fv0 REAL, why TEXT, ts REAL, queue REAL, oid TEXT, status TEXT);
CREATE TABLE IF NOT EXISTS fairbot_markouts (trade_id INTEGER PRIMARY KEY, mode TEXT, ts REAL, cid TEXT, token TEXT, coin TEXT,
    expiry REAL, side TEXT, kind TEXT, price REAL, shares REAL, fee REAL, mid_1h REAL, at_1h REAL, src_1h TEXT, mid_24h REAL,
    at_24h REAL, src_24h TEXT);
CREATE INDEX IF NOT EXISTS fairbot_markouts_ts ON fairbot_markouts (mode, ts);
"""


def _http(url, body=None, timeout=30):
    from .papertests import http
    return http(url, body, timeout=timeout)


# ---------------------------------------------------------------- the math
def _phi(x):
    return 0.5 * (1 + math.erf(x / math.sqrt(2)))


def bl_digital(sms, now, expiry, K, S, kind):
    """(1.553, the advisor's letter of 11.12.2026, task 1) a European "above" / "below" under Deribit's smile: by
    Breeden-Litzenberger, the strike derivative of the call, P(S_T > K) = -dC/dK = Phi(d2(sigma(K))) - Vega * dsigma/dK, as a
    tight central call spread on the smile (K +- 0.5%), each leg at its own strike's volatility. Phi(d2) at sigma(K) alone
    (what 1.540 did) drops the skew's term: under the put skew of crypto (dsigma/dK < 0) it priced Yes on the strikes
    below the price 4-7c too low. Priced off the spot (the feed's fresh price; the smile's forward is as old as its read,
    and the basis to a week is a fraction of a cent). None when the smile can't price it; clamped to [0.01, 0.99]."""
    from .papertests import _total_var, black_call
    tau = (expiry - now) / YEAR
    if kind not in ("above", "below") or tau <= 0 or not (S and K and S > 0 and K > 0):
        return None
    h = BL_EPS * K
    c = []
    for KK in (K - h, K + h):
        try:
            w = _total_var(sms, now, expiry, KK)
        except (ValueError, ZeroDivisionError):
            return None
        if not w or w <= 0:
            return None
        c.append(black_call(S, KK, tau, math.sqrt(w / tau)))
    p = (c[0] - c[1]) / (2 * h)
    if kind == "below":
        p = 1 - p
    return min(0.99, max(0.01, p))


def fair_value(S, K, T_years, sigma, kind):
    """The chance a contract pays, by the spec's exact formulas: mu = -sigma^2/2; "above" Phi(d2), "below" 1 - that;
    "reach_up" / "reach_down" the one-touch barrier (1.0 when the barrier is already breached). Clamped to [0.01, 0.99]."""
    if kind not in ("above", "below", "reach_up", "reach_down"):
        raise ValueError(kind)
    if not (S and K and S > 0 and K > 0):
        return None
    if kind == "reach_up" and S >= K:
        return 1.0
    if kind == "reach_down" and S <= K:
        return 1.0
    if T_years <= 0 or not sigma or sigma <= 0:
        p = {"above": float(S > K), "below": float(S < K)}.get(kind, 0.0)
        return min(0.99, max(0.01, p))
    mu = -0.5 * sigma * sigma
    volT = sigma * math.sqrt(T_years)
    if kind in ("above", "below"):
        d2 = (math.log(S / K) + mu * T_years) / volT
        p = _phi(d2)
        if kind == "below":
            p = 1 - p
    elif kind == "reach_up":
        x = math.log(K / S)
        p = _phi((-x + mu * T_years) / volT) + (K / S) ** (2 * mu / sigma ** 2) * _phi((-x - mu * T_years) / volT)
    else:  # reach_down, K < S: the same barrier for the falling price
        x = math.log(S / K)
        p = _phi((-x - mu * T_years) / volT) + (K / S) ** (2 * mu / sigma ** 2) * _phi((-x + mu * T_years) / volT)
    return min(0.99, max(0.01, p))


def taker_fee(fs, p):
    """A taker's fee a share at price p, by the market's feeSchedule (the same rule as the arbitrage's)."""
    from .arb import fee
    return fee(fs, p)


# ---------------------------------------------------------------- the parser
_M = "January|February|March|April|May|June|July|August|September|October|November|December"
_NUM = r"\$(\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?)"
_COIN = r"(Bitcoin|Ethereum|Solana)"
_DAY = rf"(?:{_M}) \d{{1,2}}"
_PERIOD = (rf"(?:in (?:{_M})|(?:{_M}) \d{{1,2}}-\d{{1,2}}|(?:{_M}) \d{{1,2}}-(?:{_M}) \d{{1,2}}"
           rf"|by (?:{_M}) \d{{1,2}}(?:, \d{{4}})?)")
PATTERNS = (
    ("above", re.compile(rf"^Will the price of {_COIN} be above {_NUM} on {_DAY}\?$")),
    ("below", re.compile(rf"^Will the price of {_COIN} be less than {_NUM} on {_DAY}\?$")),
    ("reach_up", re.compile(rf"^Will {_COIN} reach {_NUM} {_PERIOD}\?$")),
    ("reach_down", re.compile(rf"^Will {_COIN} dip to {_NUM} {_PERIOD}\?$")),
)
# what the description must say, by kind (lower case): the resolution source and its exact rule
RULES = {
    "above": ("close", "higher than the price specified"),
    "below": ("close",),
    "reach_up": ("high", "equal to or greater than"),
    "reach_down": ("low", "equal to or lower than"),
}


def _js(v):
    if isinstance(v, str):
        try:
            return json.loads(v)
        except ValueError:
            return None
    return v


def _ts(iso):
    try:
        return dt.datetime.fromisoformat(str(iso).replace("Z", "+00:00")).timestamp()
    except (TypeError, ValueError):
        return None


def parse_market(m, now):
    """A Gamma market into {cid, question, coin, kind, strike, expiry, yes, no, tick, min_size, fee, liquidity}, or
    (None, why not). Strict: one of four exact wordings, the description's own rules, the label's strike, 1-30 days."""
    q = (m.get("question") or "").strip()
    kind = got = None
    for k, rx in PATTERNS:
        got = rx.match(q)
        if got:
            kind = k
            break
    if not got:
        return None, "wording"
    coin = NAMES[got.group(1)]
    K = float(got.group(2).replace(",", ""))
    desc = (m.get("description") or "").lower()
    if "binance" not in desc or f"{coin.lower()}/usdt" not in desc or not all(w in desc for w in RULES[kind]):
        return None, "rules"
    label = re.sub(r"[^\d.]", "", (m.get("groupItemTitle") or "").replace(",", ""))
    try:
        if abs(float(label) - K) > 1e-9:
            return None, "label"
    except ValueError:
        return None, "label"
    if m.get("closed") or m.get("acceptingOrders") is False or m.get("active") is False:
        return None, "closed"
    toks, outs = _js(m.get("clobTokenIds")), _js(m.get("outcomes"))
    if not (isinstance(toks, list) and len(toks) == 2) or (outs is not None and [str(o).lower() for o in outs] != ["yes", "no"]):
        return None, "tokens"
    end = _ts(m.get("endDate"))
    if end is None or not MIN_DAYS * 86400 <= end - now <= MAX_DAYS * 86400:
        return None, "expiry"
    try:
        liq = float(m.get("liquidityNum") if m.get("liquidityNum") is not None else m.get("liquidity") or 0)
    except (TypeError, ValueError):
        liq = 0.0
    if liq < MIN_LIQUIDITY:
        return None, "liquidity"
    try:
        tick = float(m.get("orderPriceMinTickSize") or 0.01)
        least = float(m.get("orderMinSize") or 5)
    except (TypeError, ValueError):
        tick, least = 0.01, 5.0
    return {"cid": str(m.get("conditionId") or ""), "question": q, "coin": coin, "kind": kind, "strike": K, "expiry": end,
            "yes": str(toks[0]), "no": str(toks[1]), "tick": tick, "min_size": least, "fee": m.get("feeSchedule"),
            "liquidity": liq, "slug": m.get("slug")}, None


def direction(c, token):
    """+1 when the token gains as the coin rises, -1 when it gains as it falls."""
    up = c["kind"] in ("above", "reach_up")
    yes = token == c["yes"]
    return 1 if up == yes else -1


def _floor(p, tick):
    return round(math.floor(p / tick + 1e-9) * tick, 6)


def _ceil(p, tick):
    return round(math.ceil(p / tick - 1e-9) * tick, 6)


def _levels(b):
    bids = sorted(((float(x["price"]), float(x["size"])) for x in b.get("bids") or []), reverse=True)
    asks = sorted((float(x["price"]), float(x["size"])) for x in b.get("asks") or [])
    return {"bids": bids, "asks": asks}


# ---------------------------------------------------------------- the bot
class FairBot:
    def __init__(self, path, trader=None, mail=None, http=None):
        self.path = path
        self.db = sqlite3.connect(path, check_same_thread=False, timeout=10)
        self.db.executescript(SCHEMA)
        self.db.commit()
        from .locktime import TimedLock
        self.lock = TimedLock("fairbot")  # (1.545: an RLock that keeps its long holds and waits)
        self.trader = trader
        self.mail = mail
        self.http = http or _http
        self.sleep = time.sleep
        self.spot = {}  # coin -> {price, ts, src}
        self.iv = {}  # coin -> {smiles | flat, ts, src}
        self.rv = {}  # coin -> {v, ts}
        self.markets = {}  # cid -> contract
        self.books = {}  # token -> {bids, asks, ts}
        self.fv = {}  # cid -> the last fair value
        self.rows = {}  # cid -> the view's row
        self.cool = {}  # cid -> no taker before
        self.seen = {}  # cid -> (the last print's time, {keys at it})
        self.last_error = None
        self._found_at = self._iv_at = self._rv_at = self._trades_at = self._settled_at = self._markout_at = 0.0
        self._snap = None  # (1.546) (made at, the state) at the last pass's end
        self._binance_after = {}
        self._started = False
        self._rr = 0
        self._pcache = {}
        self.orders = {}
        self.cancelling = {}  # (1.554) paper quotes cancelled less than CANCEL_LATENCY ago (by id): still fillable till then
        self._prints_at = {}  # cid -> when its prints were last read
        for r in self._q("SELECT id, mode, cid, slot, token, side, price, shares, matched, fv0, why, ts, queue, oid, status "
                         "FROM fairbot_orders"):
            o = dict(zip(("id", "mode", "cid", "slot", "token", "side", "price", "shares", "matched", "fv0", "why", "ts",
                          "queue", "oid", "status"), r))
            self.orders[(o["mode"], o["cid"], o["slot"])] = o
        if not self._get("reset_1540"):
            self.reset_paper(time.time(), "1540")
        if not self._get("reset_1553"):  # (1.553, the advisor's task 3: the gain before the fix was luck; Mode B's card and
            self.reset_paper(time.time(), "1553")  # the gate start again with the paper at $600)
            for k in ("card_b_since", "gate_since", "gate_equity0", "taker_on", "taker_off_at", "taker_off_why"):
                self._x("DELETE FROM fairbot_state WHERE k=?", (k,))
        if not self._get("reset_1554"):  # (1.554, the owner's letter of 11.12: the new rules start on a clean $600; 1.553's
            self.reset_paper(time.time(), "1554")  # run kept as "paper@1554"; the cards and the gate from the first pass)
            for k in ("card_b_since", "gate_since", "gate_equity0", "taker_on", "taker_off_at", "taker_off_why"):
                self._x("DELETE FROM fairbot_state WHERE k=?", (k,))

    def reset_paper(self, now, tag):
        """(1.540, the owner: "the post-fix equity curve starts fresh at $600") The paper's trades, positions and days kept
        under the mode "paper@<tag>" (the record stays, apart); its resting orders dropped; paper starts again."""
        arch = "paper@" + tag
        for t in ("fairbot_trades", "fairbot_positions", "fairbot_daily_pnl", "fairbot_markouts"):
            self._x(f"UPDATE {t} SET mode=? WHERE mode='paper'", (arch,))
            self._x(f"UPDATE {t} SET mode=? WHERE mode=?", (LE + "@" + tag, LE))  # (1.554: the live-equivalent book too)
        for key in [k for k in self.orders if k[0] == "paper"]:
            self._drop(key)
        self.cancelling.clear()
        self._pcache.clear()
        self._put("paper_dd_days", [])
        self._put("le_dd_days", [])
        self._put("le_halt", None)
        self._put("paper_since", now)
        self._put("reset_" + tag, now)

    # --- storage ---
    def _q(self, sql, args=()):
        with self.lock:
            return self.db.execute(sql, args).fetchall()

    def _x(self, sql, args=()):
        with self.lock:
            cur = self.db.execute(sql, args)
            self.db.commit()
            return cur

    def _get(self, k, default=None):
        r = self._q("SELECT v FROM fairbot_state WHERE k=?", (k,))
        if not r:
            return default
        try:
            return json.loads(r[0][0])
        except ValueError:
            return default

    def _put(self, k, v):
        self._x("INSERT OR REPLACE INTO fairbot_state (k, v) VALUES (?, ?)", (k, json.dumps(v)))

    def config(self):
        return {"bankroll_usd": float(self._get("bankroll_usd", BANKROLL)), "mode": self._get("mode", "paper"),
                "max_quoted": self.max_quoted,
                "kill": bool(self._get("kill", False)), "kill_why": self._get("kill_why"), "kill_at": self._get("kill_at")}

    @property
    def mode(self):
        return self._get("mode", "paper")

    @property
    def bankroll(self):
        return float(self._get("bankroll_usd", BANKROLL))

    def _alert(self, subject, body):
        if self.mail:
            try:
                self.mail(subject, body)
            except Exception as e:
                log.warning("fairbot mail: %s", e)

    # --- positions ---
    def positions(self, mode=None):
        mode = mode or self.mode
        hit = self._pcache.get(mode)
        if hit is not None:
            return dict(hit)
        cols = ("token", "cid", "coin", "outcome", "shares", "cost", "opened", "origin", "contract")
        out = {}
        for r in self._q(f"SELECT {', '.join(cols)} FROM fairbot_positions WHERE mode=? AND shares>0", (mode,)):
            p = dict(zip(cols, r))
            p["contract"] = _js(p["contract"]) or {}
            out[p["token"]] = p
        self._pcache[mode] = out
        return dict(out)

    def _pos(self, token, mode=None):
        return self.positions(mode).get(token)

    def _contract(self, cid):
        c = self.markets.get(cid)
        if c:
            return c
        for p in self.positions().values():
            if p["cid"] == cid:
                return p["contract"]
        return None

    def _fill(self, c, token, side, price, shares, kind, now, fee_usd=0.0, oid=None, fv=None, mode=None):
        """A fill into the position and the trade log. kind: Maker / Taker / Settle."""
        mode = mode or self.mode
        self._pcache.clear()
        if shares <= 1e-9:
            return None
        outcome = "Yes" if token == c["yes"] else "No"
        p = self._pos(token, mode)
        sh0, cost0 = (p["shares"], p["cost"]) if p else (0.0, 0.0)
        entry = realized = None
        entry_kind = kind
        if side == "BUY":
            sh, cost = sh0 + shares, cost0 + shares * price + fee_usd
            opened = p["opened"] if p else now
            origin = kind
        else:
            shares = min(shares, sh0)
            if shares <= 1e-9:
                return None
            entry = cost0 / sh0 if sh0 else 0.0
            realized = shares * price - fee_usd - entry * shares
            sh, cost = sh0 - shares, cost0 - entry * shares
            opened, origin = (p["opened"], p["origin"]) if p else (now, kind)
            entry_kind = p["origin"] if p else kind
        if sh <= 1e-6:
            self._x("DELETE FROM fairbot_positions WHERE mode=? AND token=?", (mode, token))
        else:
            self._x("INSERT OR REPLACE INTO fairbot_positions (mode, token, cid, coin, outcome, shares, cost, opened, origin, contract) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", (mode, token, c["cid"], c["coin"], outcome, sh, cost, opened, origin, json.dumps(c)))
        cur = self._x("INSERT INTO fairbot_trades (ts, mode, cid, token, question, coin, outcome, side, kind, entry_kind, price, shares, usd, fee, "
                      "fv, entry, realized, oid) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                      (now, mode, c["cid"], token, c["question"], c["coin"], outcome, side, kind, entry_kind, price, shares,
                       shares * price, fee_usd, fv, entry, realized, oid))
        if kind in ("Maker", "Taker") and mode != LE:  # (1.543) the mid +1h and +24h later, for the markout
            self._x("INSERT OR IGNORE INTO fairbot_markouts (trade_id, mode, ts, cid, token, coin, expiry, side, kind, price, shares, fee) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (cur.lastrowid, mode, now, c["cid"], token, c["coin"], c.get("expiry"), side, kind, price, shares, fee_usd))
        if kind in ("Maker", "Taker") and mode == "paper" and not self._le_halted(now):
            self._fill(c, token, side, price, shares, kind, now, fee_usd, oid, fv, mode=LE)  # (1.554: the live-equivalent book)
        self._pcache.clear()
        return realized

    # --- the feeds ---
    def feed_spot(self, now):
        got = {}
        for host in BINANCE_HOSTS:
            if got or now < self._binance_after.get(host, 0):
                continue
            try:
                syms = json.dumps([BINANCE_SYM[c] for c in COINS], separators=(",", ":"))
                rs = self.http(f"{host}/api/v3/ticker/price?symbols={urllib.parse.quote(syms)}", timeout=4)
                if not isinstance(rs, list):
                    raise ValueError(str(rs)[:120])
                back = {v: k for k, v in BINANCE_SYM.items()}
                for r in rs:
                    if r.get("symbol") in back and float(r["price"]) > 0:
                        got[back[r["symbol"]]] = (float(r["price"]), "binance")
            except Exception as e:
                self._binance_after[host] = now + BINANCE_RETRY
                self.last_error = f"binance {host.split('//')[1]}: {e}"[:200]
        for c in COINS:
            if c not in got:
                try:  # (feeds.spot_price's own endpoint, Coinbase)
                    got[c] = (float(self.http(f"{COINBASE}/products/{c}-USD/ticker", timeout=4)["price"]), "coinbase")
                except Exception:
                    pass
        for c, (p, src) in got.items():
            self.spot[c] = {"price": p, "ts": now, "src": src}

    # (1.535) Deribit's options by coin: BTC and ETH in their own books; SOL in the USDC book (SOL_USDC-<expiry>-<strike>-<C/P>).
    #  The spec took SOL to have none and gave it the 7-day realised volatility; it has them, and the realised one of the
    #  week measured (10.12, after a crash week) 123% against the options' ~85%: 20 of the first tick's 27 taker trades were
    #  SOL bought on that gap, and the day's -3% stop tripped in a minute. So SOL from its options too; realised, the fallback.
    IV_BOOKS = {"BTC": ("BTC", None), "ETH": ("ETH", None), "SOL": ("USDC", "SOL_USDC-")}

    def feed_iv(self, now):
        from .papertests import smiles
        for c in COINS:
            book, prefix = self.IV_BOOKS[c]
            try:
                rows = self.http(f"{DERIBIT}/get_book_summary_by_currency?currency={book}&kind=option", timeout=20)["result"]
                if prefix:
                    rows = [x for x in rows if str(x.get("instrument_name", "")).startswith(prefix)]
                sm = smiles(rows)
                if sm:
                    self.iv[c] = {"smiles": sm, "ts": now, "src": "deribit"}
                    continue
            except Exception as e:
                self.last_error = f"deribit {c}: {e}"[:200]
            if c not in ("BTC", "ETH"):
                continue  # (DVOL is BTC's and ETH's only)
            try:  # (Deribit's own volatility index, DVOL)
                end = int(now * 1000)
                d = self.http(f"{DERIBIT}/get_volatility_index_data?currency={c}&resolution=3600&start_timestamp={end - 6 * 3600 * 1000}"
                              f"&end_timestamp={end}", timeout=10)["result"]["data"]
                if d:
                    self.iv[c] = {"flat": float(d[-1][4]) / 100, "ts": now, "src": "dvol"}
            except Exception:
                pass

    def feed_rv(self, now):
        """The 7-day realised volatility, from Coinbase's hourly candles (SOL's volatility, everyone's fallback)."""
        for c in COINS:
            try:
                rows = self.http(f"{COINBASE}/products/{c}-USD/candles?granularity=3600", timeout=10)
                closes = [float(r[4]) for r in sorted(rows, key=lambda r: r[0])][-169:]
                rets = [math.log(b / a) for a, b in zip(closes, closes[1:]) if a > 0 and b > 0]
                if len(rets) >= 48:
                    m = sum(rets) / len(rets)
                    sd = math.sqrt(sum((r - m) ** 2 for r in rets) / (len(rets) - 1))
                    self.rv[c] = {"v": sd * math.sqrt(24 * 365), "ts": now}
            except Exception:
                pass

    def sigma(self, coin, expiry, S, now, strike=None):
        """(sigma, source): Deribit's volatility at the expiry and the strike (the smile and its skew; at the money with no
        strike), DVOL, or the 7-day realised volatility."""
        iv = self.iv.get(coin)
        if iv and now - iv["ts"] <= IV_STALE:
            if "smiles" in iv:
                from .papertests import _total_var
                tau = (expiry - now) / YEAR
                try:
                    w = _total_var(iv["smiles"], now, expiry, strike or S) if tau > 0 else None
                except (ValueError, ZeroDivisionError):
                    w = None
                if w and w > 0:
                    return math.sqrt(w / tau), "deribit"
            if "flat" in iv:
                return iv["flat"], iv["src"]
        rv = self.rv.get(coin)
        if rv and now - rv["ts"] <= 3 * RV_EVERY:
            return rv["v"], "rv7d"
        return None, None

    def spot_ok(self, coin, now):
        s = self.spot.get(coin)
        return bool(s) and now - s["ts"] <= SPOT_STALE

    def discover(self, now):
        found = {}
        lo = dt.datetime.fromtimestamp(now + MIN_DAYS * 86400, dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        hi = dt.datetime.fromtimestamp(now + MAX_DAYS * 86400 + 86400, dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        for tag in TAGS:
            for off in range(0, 1000, 100):
                page = self.http(f"{GAMMA}/events?tag_slug={tag}&closed=false&active=true&limit=100&offset={off}"
                                 f"&end_date_min={lo}&end_date_max={hi}", timeout=30) or []
                for e in page:
                    for m in e.get("markets") or []:
                        c, _ = parse_market(m, now)
                        if c and c["cid"]:
                            found[c["cid"]] = c
                if len(page) < 100:
                    break
        return found

    def fetch_books(self, tokens, now):
        out = {}
        toks = list(dict.fromkeys(tokens))
        for i in range(0, len(toks), 100):
            for b in self.http(f"{CLOB}/books", [{"token_id": t} for t in toks[i:i + 100]], timeout=20) or []:
                lv = _levels(b)
                lv["ts"] = now
                out[str(b.get("asset_id"))] = lv
        return out

    def book_once(self, token):
        lv = _levels(self.http(f"{CLOB}/book?token_id={token}", timeout=8) or {})
        lv["ts"] = time.time()
        return lv

    # --- the loop ---
    def loop(self, stop):
        while not stop.is_set():
            t0 = time.time()
            try:
                self.tick(t0)
            except Exception as e:
                self.last_error = f"tick: {type(e).__name__}: {e}"[:300]
                log.warning("fairbot: %s", e)
            stop.wait(max(0.5, POLL - (time.time() - t0)))

    def tick(self, now=None):
        """One pass. The slow reads first (Deribit, the markets), then the spot and the books, so the evaluation sees a
        spot as fresh as it can be; its age is judged by the clock at the evaluation, not at the pass's start."""
        clock = (lambda: now) if now is not None else time.time
        t = clock()
        if not self._started:
            self._started = True
            self._restart(t)
        if t - self._iv_at >= IV_EVERY:
            self._iv_at = t
            self.feed_iv(t)
        if t - self._rv_at >= RV_EVERY:
            self._rv_at = t
            self.feed_rv(t)
        if t - self._found_at >= FIND_EVERY:
            try:
                found = self.discover(t)
                self._found_at = t
                if found:
                    self.markets = found
            except Exception as e:
                self._found_at = t - FIND_EVERY + 60
                self.last_error = f"gamma: {e}"[:200]
        self.feed_spot(clock())
        cids = set(self.markets) | {p["cid"] for p in self.positions().values()}
        toks = []
        for cid in cids:
            c = self._contract(cid)
            if c:
                toks += [c["yes"], c["no"]]
        try:
            if toks:
                self.books.update(self.fetch_books(toks, clock()))
        except Exception as e:
            self.last_error = f"books: {e}"[:200]
        with self.lock:
            t = clock()
            self.sync_fills(t)
            if t - self._settled_at >= SETTLE_EVERY:
                self._settled_at = t
                self.settle(t)
            self.risk(t)
            self.evaluate(clock(), clock=None if now is not None else time.time)
            t = clock()
            if self._get("card_b_since") is None:  # (1.543: the card and the gate count from the first pass)
                self._put("card_b_since", t)
            if self._get("gate_since") is None and self.mode == "paper":
                self._put("gate_since", t)
                self._put("gate_equity0", self.day_pnl(t)["equity"])
        try:  # (1.546: the tab's snapshot, made at the pass's end: a look never waits for a pass)
            with self.lock:
                self._snap = (time.time(), self.state())
        except Exception as e:
            self.last_error = f"state: {e}"[:200]
        if t - self._markout_at >= MARKOUT_EVERY:
            self._markout_at = t
            try:
                self.markouts(t)
                with self.lock:
                    self.taker_card(t, act=True)
            except Exception as e:
                self.last_error = f"markouts: {e}"[:200]

    def _restart(self, now):
        """After a restart: paper quotes forgotten; live ones read (what was taken recorded) and cancelled."""
        for key, o in list(self.orders.items()):
            if o["mode"] == "paper":
                self._drop(key)
            else:
                self._cancel(key, now)

    # --- the evaluation ---
    def _mid(self, token):
        b = self.books.get(token)
        if b and b["bids"] and b["asks"]:
            return (b["bids"][0][0] + b["asks"][0][0]) / 2
        return None

    def _best(self, token):
        b = self.books.get(token) or {"bids": [], "asks": []}
        return (b["bids"][0][0] if b["bids"] else None), (b["asks"][0][0] if b["asks"] else None)

    def _fv_of(self, c, token):
        fv = self.fv.get(c["cid"])
        if fv is None:
            return None
        return fv if token == c["yes"] else 1 - fv

    def _mark(self, c, token, p):
        m = self._mid(token)
        if m is None:
            m = self._fv_of(c, token)
        return m if m is not None else (p["cost"] / p["shares"] if p["shares"] else 0.0)

    def entries_ok(self, coin, now):
        return not self.config()["kill"] and self.spot_ok(coin, now)

    def evaluate(self, now, clock=None):
        """Every market on the latest spot and books. clock (the live loop): each market judged by the clock at its turn
        (the taker's orders take time: a spot that went stale meanwhile is seen)."""
        mode = self.mode
        self._pcache.clear()
        cids = set(self.markets) | {p["cid"] for p in self.positions().values()} | {k[1] for k in self.orders if k[0] == mode}
        self.rows = {}
        ready = []
        for cid in cids:
            if clock is not None:
                now = clock()
            c = self._contract(cid)
            if not c:
                for slot in ("bid", "ask"):
                    if (mode, cid, slot) in self.orders:
                        self._cancel((mode, cid, slot), now)
                continue
            row = {"cid": cid, "question": c["question"], "coin": c["coin"], "kind": c["kind"], "strike": c["strike"],
                   "expiry": c["expiry"], "spot": (self.spot.get(c["coin"]) or {}).get("price"), "iv": None, "iv_src": None,
                   "fv": None, "mid": self._mid(c["yes"]), "edge_c": None, "bid": None, "ask": None, "note": None}
            self.rows[cid] = row
            S = row["spot"]
            sig, src = self.sigma(c["coin"], c["expiry"], S, now, c["strike"]) if S else (None, None)
            row["iv"], row["iv_src"] = sig, src
            if self.config()["kill"]:
                row["note"] = "kill"
                self._cancel_market(cid, now)
                continue
            if not self.spot_ok(c["coin"], now) or sig is None:
                row["note"] = "stale" if not self.spot_ok(c["coin"], now) else "no_iv"
                self._cancel_market(cid, now)
                continue
            if now >= c["expiry"]:
                row["note"] = "expired"
                self._cancel_market(cid, now)
                continue
            fv = None
            if src == "deribit" and c["kind"] in ("above", "below"):  # (1.553: the smile's skew counted, Breeden-Litzenberger)
                fv = bl_digital((self.iv.get(c["coin"]) or {}).get("smiles") or [], now, c["expiry"], c["strike"], S, c["kind"])
                row["fv_naive"] = fair_value(S, c["strike"], (c["expiry"] - now) / YEAR, sig, c["kind"])
            if fv is None:
                fv = fair_value(S, c["strike"], (c["expiry"] - now) / YEAR, sig, c["kind"])
            self.fv[cid] = row["fv"] = fv
            mid = row["mid"]
            if mid is not None and fv is not None:
                row["edge_c"] = round((fv - mid) * 100, 2)
            if fv is None or (mid is not None and abs(mid - fv) > MAX_GAP):
                row["note"] = "gap"
                self._cancel_market(cid, now)
                continue
            ready.append((cid, c, fv))
        # (1.543, the advisor's B) the maker's buys only in max_quoted markets: of those eligible (quotable), the most
        #  mispriced and deepest first, |FV - mid| * ln(1 + liquidity), at most QUOTE_PER_COIN a coin and QUOTE_PER_EXPIRY a
        #  coin's expiry; every market keeps its sales of what is held
        quoted, capped, per_coin, per_exp = self.pick_quoted(ready)
        for cid, c, fv in ready:
            row = self.rows[cid]
            if clock is not None:
                now = clock()
                if not self.spot_ok(c["coin"], now):
                    row["note"] = "stale"
                    self._cancel_market(cid, now)
                    continue
            if self.buyable(c, fv) and c["kind"] not in BARRIERS and now >= self.cool.get(cid, 0):
                if self._taker(c, fv, now):
                    self.cool[cid] = now + TAKER_COOLDOWN
            want = self._desired(c, fv, now, buys=cid in quoted)
            for slot in ("bid", "ask"):
                self._apply(c, slot, want[slot], fv, now)
            if c["kind"] in BARRIERS and not ALLOW_BARRIERS:
                row["note"] = "barrier"
            elif self.buyable(c, fv) and cid not in quoted:
                row["note"] = self.why_not_quoted(c, fv) or ("cap" if cid in capped else "not_top")
            elif not self.buyable(c, fv):
                row["note"] = "band"
            for slot in ("bid", "ask"):
                o = self.orders.get((mode, cid, slot))
                if o:
                    yes_px = o["price"] if o["token"] == c["yes"] else 1 - o["price"]
                    row[slot] = round(yes_px, 4)

    def buyable(self, c, fv):
        """A new buy may be made here: inside the band, and not a one-touch barrier while they are off."""
        return fv is not None and MIN_FV <= fv <= MAX_FV and (ALLOW_BARRIERS or c["kind"] not in BARRIERS)

    def why_not_quoted(self, c, fv):
        """None when the market may carry a maker buy (after buyable), else why not: "thin" / "tight" / "no_mid"."""
        mid = self._mid(c["yes"])
        if mid is None:
            return "no_mid"
        if (c.get("liquidity") or 0.0) < QUOTE_MIN_LIQUIDITY:
            return "thin"
        if self._spread(c) < QUOTE_MIN_SPREAD - 1e-9:
            return "tight"
        if abs(fv - mid) > MAX_GAP:
            return "gap"
        return None

    def quote_score(self, c, fv):
        return abs(fv - self._mid(c["yes"])) * math.log1p(c.get("liquidity") or 0.0)

    def pick_quoted(self, ready):
        """(quoted cids, the eligible ones left out by a cap, per coin, per (coin, expiry))."""
        elig = [x for x in ready if self.buyable(x[1], x[2]) and self.why_not_quoted(x[1], x[2]) is None]
        elig.sort(key=lambda x: (-self.quote_score(x[1], x[2]), x[0]))
        quoted, capped, per_coin, per_exp = set(), set(), {}, {}
        for cid, c, fv in elig:
            if len(quoted) >= self.max_quoted:
                break
            k = (c["coin"], c["expiry"])
            if per_coin.get(c["coin"], 0) >= QUOTE_PER_COIN or per_exp.get(k, 0) >= QUOTE_PER_EXPIRY:
                capped.add(cid)
                continue
            quoted.add(cid)
            per_coin[c["coin"]] = per_coin.get(c["coin"], 0) + 1
            per_exp[k] = per_exp.get(k, 0) + 1
        return quoted, capped, per_coin, per_exp

    def _spread(self, c):
        bid, ask = self._best(c["yes"])
        return ask - bid if bid is not None and ask is not None else 9.0

    @property
    def max_quoted(self):
        return int(self._get("max_quoted", MAX_QUOTED_MARKETS) or MAX_QUOTED_MARKETS)

    def _desired(self, c, fv, now, buys=True):
        """The two quotes, in the Yes price: "bid" buys the Yes exposure (a Yes buy, or a sale of the No held), "ask" sells
        it (a sale of the Yes held, or a No buy). A held position's sale (1.554, the owner's letter of 11.12: was FV + 2.5c
        after a maker's buy, 81 buys to 2 sales): FV + EXIT_PAD, down to FV as the position nears its market's cap
        (PER_MARKET), whoever bought it; min(FV, ask) after TIME_STOP (6 hours)."""
        pos = self.positions()
        bk = self.bankroll
        yes_p, no_p = pos.get(c["yes"]), pos.get(c["no"])
        inv = (yes_p["shares"] * fv if yes_p else 0.0) - (no_p["shares"] * (1 - fv) if no_p else 0.0)
        r = fv - (inv / (PER_MARKET * bk)) * SKEW_CENTS if bk > 0 else fv
        b, a = r - HALF_SPREAD, r + HALF_SPREAD
        buys = buys and self.buyable(c, fv)
        out = {}
        for slot, held, other, yes_px in (("bid", no_p, c["yes"], b), ("ask", yes_p, c["no"], a)):
            if held and held["shares"] >= c["min_size"]:
                token = held["token"]
                fv_t = fv if token == c["yes"] else 1 - fv
                size = held["shares"] * fv_t / (PER_MARKET * bk) if bk > 0 else 1.0
                px, why = fv_t + EXIT_PAD * max(0.0, 1.0 - size), "exit"
                if now - (held["opened"] or now) > TIME_STOP:
                    ask = self._best(token)[1]
                    px, why = (min(fv_t, ask) if ask is not None else fv_t), "time_stop"
                px = self._clamp(c, token, "SELL", px)
                out[slot] = {"token": token, "side": "SELL", "price": px, "shares": round(held["shares"], 2), "why": why} if px else None
            elif buys:
                token = other
                px = yes_px if token == c["yes"] else 1 - yes_px
                px = self._clamp(c, token, "BUY", px)
                fv_t = fv if token == c["yes"] else 1 - fv
                if not px:
                    out[slot] = None
                    continue
                usd = self._size_usd(c, token, fv_t - px, px, exclude=(self.mode, c["cid"], slot))
                sh = math.floor(usd / px * 100) / 100 if px > 0 else 0
                out[slot] = {"token": token, "side": "BUY", "price": px, "shares": sh, "why": "maker", "edge": fv_t - px} if sh >= c["min_size"] else None
            else:
                out[slot] = None
        return out

    def _clamp(self, c, token, side, px):
        """Post-only: a buy under the best ask, a sale over the best bid; on the market's tick, inside (0, 1)."""
        tick = c["tick"] or 0.01
        bid, ask = self._best(token)
        if side == "BUY":
            if ask is not None:
                px = min(px, ask - tick)
            px = _floor(px, tick)
        else:
            if bid is not None:
                px = max(px, bid + tick)
            px = _ceil(px, tick)
        if px < tick - 1e-9 or px > 1 - tick + 1e-9:
            return None
        return px

    def _apply(self, c, slot, want, fv, now):
        key = (self.mode, c["cid"], slot)
        o = self.orders.get(key)
        if want is not None and want["side"] == "BUY":
            # (1.541: sized again as it is placed: the market's two quotes were sized on the same moment, and together
            #  they could pass the caps by one order)
            usd = self._size_usd(c, want["token"], want.get("edge") or 0.0, want["price"], exclude=key)
            sh = min(want["shares"], math.floor(usd / want["price"] * 100) / 100 if want["price"] > 0 else 0.0)
            want = dict(want, shares=sh) if sh >= c["min_size"] else None
        if o and o["status"] == "cancel_pending":
            self._cancel(key, now)
            return
        if want is None:
            if o:
                self._cancel(key, now)
            return
        if o:
            same = o["token"] == want["token"] and o["side"] == want["side"] and o["why"] == want["why"]
            grew = want["side"] == "SELL" and want["shares"] > (o["shares"] - o["matched"]) + c["min_size"] - 1e-9
            # (1.554, the owner's letter: against the quote, 0.8c and it goes at once (a sniper's spot is a second ahead);
            #  in its favour, 1.5c, so it keeps its place in the queue. FV in the token's own terms)
            move = (fv - o["fv0"]) * (1 if o["token"] == c["yes"] else -1)
            against = -move if o["side"] == "BUY" else move
            if same and against < ADVERSE_REFRESH and abs(move) < REFRESH_MOVE and not grew:
                return
            if not self._cancel(key, now):
                return
        self._place(c, slot, want, fv, now)

    def _place(self, c, slot, want, fv, now):
        mode = self.mode
        oid = None
        if mode == "live":
            T = self.trader
            if T is None or not T.configured() or T.stopped():
                return None
            oid, err = T.place_maker(want["token"], want["price"], want["shares"], want["side"])
            if not oid:
                self.last_error = f"place: {err}"[:300]
                return None
        lv = (self.books.get(want["token"]) or {}).get("bids" if want["side"] == "BUY" else "asks") or []
        queue = sum(s for p, s in lv if abs(p - want["price"]) < 1e-9)
        o = {"mode": mode, "cid": c["cid"], "slot": slot, "token": want["token"], "side": want["side"], "price": want["price"],
             "shares": want["shares"], "matched": 0.0, "fv0": fv, "why": want["why"], "ts": now, "queue": queue, "oid": oid,
             "status": "resting"}
        cur = self._x("INSERT INTO fairbot_orders (mode, cid, slot, token, side, price, shares, matched, fv0, why, ts, queue, oid, status) "
                      "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                      tuple(o[k] for k in ("mode", "cid", "slot", "token", "side", "price", "shares", "matched", "fv0", "why", "ts",
                                           "queue", "oid", "status")))
        o["id"] = cur.lastrowid
        self.orders[(mode, c["cid"], slot)] = o
        return o

    def _save(self, o):
        self._x("UPDATE fairbot_orders SET matched=?, queue=?, status=? WHERE id=?", (o["matched"], o["queue"], o["status"], o["id"]))

    def _drop(self, key):
        o = self.orders.pop(key, None)
        if o:
            self._x("DELETE FROM fairbot_orders WHERE id=?", (o["id"],))
            self.seen.pop((o["cid"], o["id"]), None)

    def _cancel(self, key, now):
        """True once the order is out of the book (live: what was taken recorded first); False: it may still rest."""
        o = self.orders.get(key)
        if not o:
            return True
        if o["mode"] == "live":
            T = self.trader
            self._live_read(key, o, now)
            if key not in self.orders:
                return True
            if T is None or not T.cancel_maker(o["oid"]):
                o["status"] = "cancel_pending"
                self._save(o)
                return False
            self._live_read(key, o, now)
        elif o["mode"] == "paper":  # (1.554, the owner's letter: a cancel takes a second live; a snipe in it still fills)
            self.orders.pop(key, None)
            self._x("DELETE FROM fairbot_orders WHERE id=?", (o["id"],))
            o["status"], o["cancel_at"] = "cancelling", now + CANCEL_LATENCY
            self.cancelling[o["id"]] = o
            return True
        self._drop(key)
        return True

    def _cancel_market(self, cid, now):
        for slot in ("bid", "ask"):
            if (self.mode, cid, slot) in self.orders:
                self._cancel((self.mode, cid, slot), now)

    def cancel_all(self, now, mode=None):
        ok = True
        for key in [k for k in self.orders if mode is None or k[0] == mode]:
            ok = self._cancel(key, now) and ok
        return ok

    # --- Mode B ---
    def _taker(self, c, fv, now):
        """A buy at the ask when it is under FV by the edge and the fee (Yes, or No when the Yes bid is that far over FV);
        a sale of the Yes held into the bid when the bid is that far over. Then the maker's sale is placed at once.
        (1.543) Never once Mode B's card failed, nor on a Deribit read older than TAKER_IV_AGE."""
        if not self.entries_ok(c["coin"], now) or not self.taker_on:
            return False
        iv = self.iv.get(c["coin"])
        if not iv or now - iv["ts"] > TAKER_IV_AGE:
            return False
        yb = self._best(c["yes"])[0]
        held = self._pos(c["yes"])
        if yb is not None and held and held["shares"] >= c["min_size"] and yb > fv + TAKER_MIN_EDGE + taker_fee(c["fee"], yb):
            return self._sell_now(c, c["yes"], held["shares"], _ceil(fv + TAKER_MIN_EDGE + taker_fee(c["fee"], yb), c["tick"]), fv, now)
        for token, fv_t in ((c["yes"], fv), (c["no"], 1 - fv)):
            ask = self._best(token)[1]
            if ask is None:
                continue
            f = taker_fee(c["fee"], ask)
            if ask < fv_t - TAKER_MIN_EDGE - f:
                usd = self._size_usd(c, token, fv_t - ask - f, ask)
                if usd < MIN_BUY_USD:
                    continue
                max_px = _floor(fv_t - TAKER_MIN_EDGE - f, c["tick"])
                return self._buy_now(c, token, usd, max_px, fv, now)
        return False

    def _buy_now(self, c, token, usd, max_px, fv, now):
        if self.mode == "live":
            T = self.trader
            if T is None or not T.configured() or T.stopped():
                return False
            shares, paid, oid, err = T.buy_token(token, usd, max_px, "FAK")
            if not shares:
                self.last_error = f"taker buy: {err}"[:300]
                return False
            px = paid / shares
            self._fill(c, token, "BUY", px, shares, "Taker", now, shares * taker_fee(c["fee"], px), oid, fv)
            return True
        self.sleep(TAKER_LATENCY)
        try:
            bk = self.book_once(token)
        except Exception as e:
            self.last_error = f"paper taker book: {e}"[:200]
            return False
        left, shares, paid, fees = usd, 0.0, 0.0, 0.0
        for p, s in bk["asks"]:
            if p > max_px + 1e-9 or left <= 1e-9:
                break
            take = min(s, left / p)
            shares += take
            paid += take * p
            fees += take * taker_fee(c["fee"], p)
            left -= take * p
        if shares * (paid / shares if shares else 0) < MIN_BUY_USD:
            return False
        self._fill(c, token, "BUY", paid / shares, shares, "Taker", now, fees, None, fv)
        return True

    def _sell_now(self, c, token, shares, min_px, fv, now):
        if self.mode == "live":
            T = self.trader
            if T is None or not T.configured():
                return False
            status, got, sold, err = T.sell(token, shares, min_px)
            if status != "filled" or not sold:
                self.last_error = f"taker sell: {err}"[:300]
                return False
            px = got / sold
            self._fill(c, token, "SELL", px, sold, "Taker", now, sold * taker_fee(c["fee"], px), None, fv)
            return True
        self.sleep(TAKER_LATENCY)
        try:
            bk = self.book_once(token)
        except Exception:
            return False
        total = sum(s for p, s in bk["bids"] if p >= min_px - 1e-9)
        if total < shares - 1e-9:  # (fill-or-kill, as live)
            return False
        left, got, fees = shares, 0.0, 0.0
        for p, s in bk["bids"]:
            if left <= 1e-9:
                break
            take = min(s, left)
            got += take * p
            fees += take * taker_fee(c["fee"], p)
            left -= take
        self._fill(c, token, "SELL", got / shares, shares, "Taker", now, fees, None, fv)
        return True

    # --- the risk ---
    def _size_usd(self, c, token, edge, price, exclude=None):
        """Quarter-Kelly, at most 3% of the bankroll a trade, 8% in a market (held + resting buys), and the coin's net
        directional exposure within 15% either way."""
        B = self.bankroll
        if edge <= 0 or not 0 < price < 1 or B <= 0:
            return 0.0
        usd = min(KELLY * edge / (1 - price) * B, PER_TRADE * B)
        mode = self.mode
        pos = self.positions()
        used = sum(p["cost"] for p in pos.values() if p["cid"] == c["cid"])
        used += sum((o["shares"] - o["matched"]) * o["price"] for k, o in self.orders.items()
                    if k[0] == mode and o["cid"] == c["cid"] and o["side"] == "BUY" and k != exclude)
        usd = min(usd, PER_MARKET * B - used)
        # (1.540) the coin's direction: the positions held, and only the resting buys of the same direction (if they all
        #  fill); a resting buy the other way never offsets what is held
        d = direction(c, token)
        # (1.553, the advisor's task 2) at max(cost, value) a position: a loss never frees room to average down; and all the
        #  coins together within TOTAL_NET_DELTA (they move as one)
        usd = min(usd, NET_DELTA * B - (d * self.risk_exposure(c["coin"]) + self.same_dir_resting(c["coin"], d, exclude)))
        usd = min(usd, TOTAL_NET_DELTA * B - (d * sum(self.risk_exposure(k) for k in COINS)
                                              + sum(self.same_dir_resting(k, d, exclude) for k in COINS)))
        # (1.540) the money: positions' cost + resting buys + this <= 85%; positions' cost + this <= 60%
        cost = self.open_cost()
        usd = min(usd, MAX_DEPLOYED_FRAC * B - cost - self.resting_buy_usd(exclude), MAX_OPEN_COST_FRAC * B - cost)
        return max(0.0, usd)

    def pos_exposure(self, coin):
        """A coin's signed directional dollars in the positions held (filled only), at their mark."""
        net = 0.0
        for p in self.positions().values():
            c = self._contract(p["cid"])
            if c and c["coin"] == coin:
                net += direction(c, p["token"]) * p["shares"] * self._mark(c, p["token"], p)
        return net

    net_exposure = pos_exposure  # (the page's "exposure": what is held)

    def risk_exposure(self, coin):
        """(1.553) A coin's signed directional dollars for the caps: each position at max(its cost, its value now), so a
        position that lost (its mark down) still counts what was put in: the advisor's "risk-cap leak" (ETH reached $134.82
        and SOL $98.03 of cost under a $90 cap, averaging down as the marks fell)."""
        net = 0.0
        for p in self.positions().values():
            c = self._contract(p["cid"])
            if c and c["coin"] == coin:
                net += direction(c, p["token"]) * max(p["cost"], p["shares"] * self._mark(c, p["token"], p))
        return net

    def _resting_buys(self, exclude=None):
        mode = self.mode
        for k, o in self.orders.items():
            if k[0] == mode and o["side"] == "BUY" and k != exclude:
                yield o

    def same_dir_resting(self, coin, d, exclude=None):
        """The resting buys' dollars in direction d only (the worst case: they all fill)."""
        usd = 0.0
        for o in self._resting_buys(exclude):
            c = self._contract(o["cid"])
            if c and c["coin"] == coin and direction(c, o["token"]) == d:
                usd += (o["shares"] - o["matched"]) * o["price"]
        return usd

    def resting_buy_usd(self, exclude=None):
        return sum((o["shares"] - o["matched"]) * o["price"] for o in self._resting_buys(exclude))

    def open_cost(self):
        return sum(p["cost"] for p in self.positions().values())

    @staticmethod
    def day_of(ts):
        return dt.datetime.fromtimestamp(ts, dt.timezone.utc).strftime("%Y-%m-%d")

    def unrealized(self, mode=None):
        u = 0.0
        for p in self.positions(mode).values():
            c = self._contract(p["cid"]) or p["contract"]
            if c:
                u += p["shares"] * self._mark(c, p["token"], p) - p["cost"]
        return u

    def day_pnl(self, now, mode=None):
        mode, day = mode or self.mode, self.day_of(now)
        start = dt.datetime.strptime(day, "%Y-%m-%d").replace(tzinfo=dt.timezone.utc).timestamp()
        realized = self._q("SELECT COALESCE(SUM(realized), 0), COUNT(*) FROM fairbot_trades WHERE mode=? AND ts>=?", (mode, start))[0]
        u = self.unrealized(mode)
        r = self._q("SELECT unrealized_start FROM fairbot_daily_pnl WHERE day=? AND mode=?", (day, mode))
        u0 = r[0][0] if r else u
        total = self._q("SELECT COALESCE(SUM(realized), 0) FROM fairbot_trades WHERE mode=?", (mode,))[0][0]
        return {"day": day, "realized": realized[0], "trades": realized[1], "unrealized": u, "unrealized_start": u0,
                "net": realized[0] + u - u0, "equity": self.bankroll + total + u, "total": total + u}

    def _le_halted(self, now):
        """(1.554) The live-equivalent book stopped for the rest of this UTC day: its own day went past -3%, as the live
        bot would have tripped (and the owner set it going again the next morning)."""
        h = self._get("le_halt")
        return bool(h) and h.get("day") == self.day_of(now)

    def _le_day(self, now):
        """The live-equivalent book's day, kept as paper's, and its -3% marked (from then on that day it takes no fill)."""
        d = self.day_pnl(now, LE)
        self._x("INSERT INTO fairbot_daily_pnl (day, mode, realized, unrealized_start, unrealized_end, net, trades, equity) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT(day, mode) DO UPDATE SET realized=excluded.realized, "
                "unrealized_end=excluded.unrealized_end, net=excluded.net, trades=excluded.trades, equity=excluded.equity",
                (d["day"], LE, d["realized"], d["unrealized_start"], d["unrealized"], d["net"], d["trades"], d["equity"]))
        if d["net"] < -DAILY_DD * self.bankroll and not self._le_halted(now):
            self._put("le_halt", {"day": d["day"], "at": now, "net": round(d["net"], 2)})
            days = self._get("le_dd_days", []) or []
            if d["day"] not in days:
                self._put("le_dd_days", (days + [d["day"]])[-60:])
        return d

    def live_equiv(self, now):
        """(1.554, the owner's letter of 11.12) paper as the live bot would have had it: none of the fills after a day's -3%."""
        d = self.day_pnl(now, LE)
        n = self._q("SELECT COUNT(*) FROM fairbot_trades WHERE mode=? AND kind IN ('Maker', 'Taker')", (LE,))[0][0]
        return {"pnl": round(d["total"], 2), "equity": round(d["equity"], 2), "today": round(d["net"], 2), "trades": n,
                "halted_today": self._le_halted(now), "halt_days": self._get("le_dd_days", []) or []}

    def risk(self, now):
        d = self.day_pnl(now)
        if self.mode == "paper":
            self._le_day(now)
        self._x("INSERT INTO fairbot_daily_pnl (day, mode, realized, unrealized_start, unrealized_end, net, trades, equity) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT(day, mode) DO UPDATE SET realized=excluded.realized, "
                "unrealized_end=excluded.unrealized_end, net=excluded.net, trades=excluded.trades, equity=excluded.equity",
                (d["day"], self.mode, d["realized"], d["unrealized_start"], d["unrealized"], d["net"], d["trades"], d["equity"]))
        cfg = self.config()
        hit = d["net"] < -DAILY_DD * self.bankroll
        if self.mode == "paper":
            # (the owner, 10.12.2026: "as long as we are not in real money, strategies 1+2 never stop and always enter
            # trades"): in paper the day's -3% only marks the day as one the live bot would have stopped on, and a stop
            # it tripped by itself is lifted (the manual button still stops it).
            if hit:
                days = self._get("paper_dd_days", []) or []
                if d["day"] not in days:
                    self._put("paper_dd_days", (days + [d["day"]])[-60:])
            if cfg["kill"] and cfg["kill_why"] != MANUAL_KILL:
                self._put("kill", False)
                self._put("kill_why", None)
                self._put("kill_at", None)
            return d
        if not cfg["kill"] and hit:
            self.trip(now, f"הפסד יומי {d['net']:+.2f}$ (מתחת ל-{-DAILY_DD * 100:.0f}% מהתיק)")
        return d

    def trip(self, now, why):
        self.cancel_all(now)
        self._put("kill", True)
        self._put("kill_why", why)
        self._put("kill_at", now)
        self._alert("💠 FairBot נעצר", f"{why}. כל הציטוטים בוטלו ואין כניסות חדשות עד שתאפס בטאב Neon › אסטרטגיה 2.")

    # --- the fills ---
    def sync_fills(self, now):
        mode = self.mode
        if mode == "live":
            self.cancelling.clear()
            for key, o in list(self.orders.items()):
                if o["mode"] == "live":
                    self._live_read(key, o, now)
            return
        self._paper_fills(now)

    def _live_read(self, key, o, now):
        T = self.trader
        if T is None or not o.get("oid"):
            return
        try:
            matched, status = T.maker_matched(o["oid"])
        except Exception:
            return
        new = matched - o["matched"]
        c = self._contract(o["cid"])
        if new > 1e-6 and c:
            self._fill(c, o["token"], o["side"], o["price"], new, "Maker", now, 0.0, o["oid"], self.fv.get(o["cid"]), mode="live")
            o["matched"] = matched
            self._save(o)
        if T.order_gone(status):
            self._drop(key)

    def _paper_fills(self, now):
        """A paper quote fills by the real market: a book that crossed its price (a seller came to it), as deep as the
        book crossed it, or the real prints at or through its price after it was sent, the queue ahead of it at its price
        first. (1.554, the owner's letter of 11.12, no paper optimism: the queue shrinks only by the prints at its price,
        never by the book's size leaving (it may have been behind us); a cross fills only the size that crossed, once;
        a buy fills whole, as live would (the 60% is kept when an order is placed); a cancelled quote stays fillable for
        CANCEL_LATENCY, by the prints in it, read when its market's turn comes.)"""
        mine = {k: o for k, o in self.orders.items() if o["mode"] == "paper"}
        if not mine and not self.cancelling:
            return
        prints = {}
        if now - self._trades_at >= TRADES_EVERY:
            self._trades_at = now
            todo = sorted({o["cid"] for o in mine.values()} | {o["cid"] for o in self.cancelling.values()})
            k = self._rr % len(todo)
            self._rr += TRADES_PER_ROUND
            for cid in (todo[k:] + todo[:k])[:TRADES_PER_ROUND]:
                try:
                    prints[cid] = self.http(f"{DATA}/trades?market={cid}&limit=100&takerOnly=true", timeout=10) or []
                    self._prints_at[cid] = now
                except Exception:
                    pass
        items = [(key, o, False) for key, o in mine.items()] + [(o["id"], o, True) for o in list(self.cancelling.values())]
        for key, o, ghost in items:
            c = self._contract(o["cid"])
            if not c:
                if ghost:
                    self._let_go(o)
                continue
            left = o["shares"] - o["matched"]
            got = 0.0
            for t in self._new_prints(o["cid"], prints.get(o["cid"]), o):
                if left - got <= 1e-9:
                    break
                if ghost and float(t.get("timestamp") or 0) > o["cancel_at"]:
                    continue  # (after its cancel went through)
                p, s = float(t.get("price") or 0), float(t.get("size") or 0)
                if str(t.get("asset")) != o["token"]:
                    continue
                if o["side"] == "BUY" and str(t.get("side")).upper() == "SELL" and p <= o["price"] + 1e-9:
                    at = abs(p - o["price"]) < 1e-9
                elif o["side"] == "SELL" and str(t.get("side")).upper() == "BUY" and p >= o["price"] - 1e-9:
                    at = abs(p - o["price"]) < 1e-9
                else:
                    continue
                if at:
                    eat = min(s, o["queue"])
                    o["queue"] -= eat
                    s -= eat
                got += min(s, left - got)
            if now - o["ts"] >= MAKER_LATENCY and (not ghost or now <= o["cancel_at"]):
                opp = (self.books.get(o["token"]) or {}).get("asks" if o["side"] == "BUY" else "bids") or []
                depth = sum(sz for px, sz in opp if (px <= o["price"] + 1e-9 if o["side"] == "BUY" else px >= o["price"] - 1e-9))
                got += max(0.0, depth - (o.get("xdepth") or 0.0))  # (the size that crossed it since the last look)
                o["xdepth"] = depth
            got = min(got, left)
            if got > 1e-9 and o["side"] == "SELL":
                held = self._pos(o["token"], "paper")
                got = min(got, held["shares"] if held else 0.0)
            if got > 1e-9:
                self._fill(c, o["token"], o["side"], o["price"], got, "Maker", now, 0.0, None, self.fv.get(o["cid"]), mode="paper")
                o["matched"] += got
            done = o["shares"] - o["matched"] <= 1e-6
            if ghost:
                if done or (now > o["cancel_at"] and (self._prints_at.get(o["cid"], 0) >= o["cancel_at"] + GHOST_SETTLE
                                                      or now >= o["cancel_at"] + GHOST_MAX)):
                    self._let_go(o)
            elif done:
                self._drop(key)
            else:
                self._save(o)

    def _let_go(self, o):
        self.cancelling.pop(o["id"], None)
        self.seen.pop((o["cid"], o["id"]), None)

    def _new_prints(self, cid, rows, o):
        if not rows:
            return []
        since = o["ts"] + MAKER_LATENCY
        out = []
        last, keys = self.seen.get((cid, o["id"]), (since, set()))
        top, top_keys = last, set(keys)
        for t in sorted(rows, key=lambda t: float(t.get("timestamp") or 0)):
            ts = float(t.get("timestamp") or 0)
            k = (t.get("transactionHash"), t.get("asset"), t.get("size"), t.get("price"), t.get("side"))
            if ts < since or ts < last or (ts == last and k in keys):
                continue
            out.append(t)
            if ts > top:
                top, top_keys = ts, {k}
            else:
                top_keys.add(k)
        self.seen[(cid, o["id"])] = (top, top_keys)
        return out

    # --- the resolution ---
    def _resolution(self, cid, now=None):
        """(1.592) {token: its settlement value} once Gamma shows the market closed and resolved, else None. Gamma's
        /markets answers OPEN markets only unless asked for closed ones: without closed=true a resolved market came back
        [] and nothing ever settled (the 18.12 review: 3 positions on markets 39-63 h past expiry, +$68.82 uncounted).
        Each price is mapped to its token by clobTokenIds; a 50-50 resolution pays 0.5; a dispute waits."""
        try:
            ms = self.http(f"{GAMMA}/markets?condition_ids={cid}&closed=true", timeout=15) or []
        except Exception:
            return None
        m = ms[0] if ms else None
        prices = _js((m or {}).get("outcomePrices")) or []
        if not m or not m.get("closed") or len(prices) != 2:
            return None
        if "disput" in str(m.get("umaResolutionStatus") or "").lower():
            return None
        try:
            px = [float(x) for x in prices]
        except (TypeError, ValueError):
            return None
        if px not in ([1.0, 0.0], [0.0, 1.0], [0.5, 0.5]):
            return None
        if px == [0.5, 0.5] and not (_ts(m.get("closedTime")) and (now or time.time()) - _ts(m.get("closedTime")) > 48 * 3600):
            return None  # (a 50-50 only once it stood 48 h: a market just closed can show it before its final price)
        toks = [str(t) for t in (_js(m.get("clobTokenIds")) or [])]
        c = self._contract(cid) or {}
        if len(toks) != 2:
            if not c.get("yes"):
                return None
            toks = [str(c["yes"]), str(c.get("no"))]
        return dict(zip(toks, px))

    def _settle_modes(self):
        """paper, live, the live-equivalent book, and (1.592) the archived runs (a reset kept their positions apart: a
        position of the freeze run on a market resolved after the reset is settled into its own record)."""
        arch = [r[0] for r in self._q("SELECT DISTINCT mode FROM fairbot_positions WHERE shares>0 AND mode LIKE '%@%'")]
        return ("paper", "live", LE, *arch)

    def settle(self, now):
        for mode in self._settle_modes():
            for p in list(self.positions(mode).values()):
                c = p["contract"]
                if not c or now < c.get("expiry", now + 1) + 300:
                    continue
                for slot in ("bid", "ask"):
                    if (mode, c["cid"], slot) in self.orders:
                        self._cancel((mode, c["cid"], slot), now)
                res = self._resolution(c["cid"], now)
                won = (res or {}).get(str(p["token"]))
                if won is None:
                    k = "unsettled_alert_" + c["cid"]
                    if now > c.get("expiry", now) + 48 * 3600 and not self._get(k):
                        self._put(k, now)
                        self._alert("FairBot: שוק שפג לא הוכרע 48 שעות", f"{c.get('question')} ({mode}): Gamma לא מראה הכרעה")
                    continue
                self._fill(c, p["token"], "SELL", won, p["shares"], "Settle", now, 0.0, None, won, mode=mode)
                if mode == "live" and won and self.trader is not None:
                    try:
                        self.trader.redeem(c["cid"])
                    except Exception as e:
                        self.last_error = f"redeem: {e}"[:200]

    def _settled_value(self, cid, token):
        """The token's settlement value (1 / 0 / 0.5) once Gamma shows the market resolved, else None."""
        return (self._resolution(cid) or {}).get(str(token))

    # --- (1.543) the markouts, Mode B's card, the paper gate ---
    @property
    def taker_on(self):
        return self._get("taker_on", True) is not False

    def _history_mid(self, token, at):
        """The CLOB price history's point nearest to at (within 10 minutes), else None."""
        try:
            h = (self.http(f"{CLOB}/prices-history?market={token}&startTs={int(at - 600)}&endTs={int(at + 600)}&fidelity=1",
                           timeout=15) or {}).get("history") or []
        except Exception:
            return None
        if not h:
            return None
        best = min(h, key=lambda x: abs(float(x["t"]) - at))
        return float(best["p"]) if abs(float(best["t"]) - at) <= 600 else None

    def markouts(self, now):
        """Each Maker / Taker fill's mid of its token +1h and +24h later: the book's mid when the moment is fresh, the
        settlement value when the market expired first, the price history when the moment was missed (a restart)."""
        reads = 0
        settled = {}
        for h, col in MARKOUTS:
            rows = self._q(f"SELECT trade_id, cid, token, expiry, ts FROM fairbot_markouts WHERE mid_{col} IS NULL AND ts + ? <= ? "
                           "ORDER BY ts LIMIT 200", (h, now))
            for tid, cid, token, expiry, ts in rows:
                at = ts + h
                mid = src = None
                if expiry and at >= expiry:
                    if now < expiry + 300:
                        continue
                    if (cid, token) not in settled:
                        if reads >= MARKOUT_HTTP:
                            continue
                        reads += 1
                        settled[(cid, token)] = self._settled_value(cid, token)
                    mid, src = settled[(cid, token)], "settle"
                    if mid is None and now - expiry > 7 * 86400:
                        mid, src = -1.0, "unknown"  # (never resolved in a week: given up, left out of every mean)
                elif now - at <= MARKOUT_LIVE_WINDOW:
                    b = self.books.get(token)
                    if b and b.get("bids") and b.get("asks") and now - b.get("ts", 0) <= 60:
                        mid, src = self._mid(token), "book"
                    elif reads < MARKOUT_HTTP:
                        reads += 1
                        try:
                            b = self.book_once(token)
                        except Exception:
                            b = None
                        if b and b.get("bids") and b.get("asks"):
                            mid, src = (b["bids"][0][0] + b["asks"][0][0]) / 2, "book"
                if mid is None and src is None and now - at > MARKOUT_LIVE_WINDOW / 2 and reads < MARKOUT_HTTP:
                    reads += 1
                    mid, src = self._history_mid(token, at), "history"
                    if mid is None and now - at > 3 * 86400:
                        mid, src = -1.0, "unknown"
                if mid is None:
                    continue
                self._x(f"UPDATE fairbot_markouts SET mid_{col}=?, at_{col}=?, src_{col}=? WHERE trade_id=?", (mid, now, src, tid))

    @staticmethod
    def markout_c(side, price, shares, fee, mid):
        """Net markout in cents a share: a buy (mid - price - fee), a sale (price - mid - fee)."""
        if mid is None or mid < 0:
            return None
        f = (fee or 0.0) / shares if shares else 0.0
        return ((mid - price) if side == "BUY" else (price - mid)) * 100 - f * 100

    def _markout_rows(self, mode, since=0.0, kind=None, side=None):
        cols = ("trade_id", "ts", "coin", "expiry", "side", "kind", "price", "shares", "fee", "mid_1h", "mid_24h")
        sql = f"SELECT {', '.join(cols)} FROM fairbot_markouts WHERE mode=? AND ts>=?"
        args = [mode, since]
        if kind:
            sql += " AND kind=?"
            args.append(kind)
        if side:
            sql += " AND side=?"
            args.append(side)
        out = []
        for r in self._q(sql + " ORDER BY ts", tuple(args)):
            x = dict(zip(cols, r))
            x["m_1h"] = self.markout_c(x["side"], x["price"], x["shares"], x["fee"], x["mid_1h"])
            x["m_24h"] = self.markout_c(x["side"], x["price"], x["shares"], x["fee"], x["mid_24h"])
            out.append(x)
        return out

    @staticmethod
    def _boot_low(rows, key, n=B_BOOT, q=0.10, seed=1543):
        """The cluster bootstrap's lower bound (the q quantile) of the mean of key, the (coin, expiry) clusters resampled."""
        import random
        cl = {}
        for x in rows:
            if x[key] is not None:
                cl.setdefault((x["coin"], x["expiry"]), []).append(x[key])
        groups = list(cl.values())
        if len(groups) < 2:
            return None
        rnd = random.Random(seed)
        means = []
        for _ in range(n):
            pick = [groups[rnd.randrange(len(groups))] for _ in groups]
            vals = [v for g in pick for v in g]
            means.append(sum(vals) / len(vals))
        means.sort()
        return means[int(q * n)]

    def markout_summary(self, mode=None, since=0.0):
        """By Maker / Taker and side: n and the mean net markout (cents) at +1h and +24h."""
        mode = mode or self.mode
        out = {}
        for x in self._markout_rows(mode, since):
            g = out.setdefault(f"{x['kind']} {x['side']}", {"fills": 0, "n_1h": 0, "sum_1h": 0.0, "n_24h": 0, "sum_24h": 0.0})
            g["fills"] += 1
            for col in ("1h", "24h"):
                if x["m_" + col] is not None:
                    g["n_" + col] += 1
                    g["sum_" + col] += x["m_" + col]
        for g in out.values():
            for col in ("1h", "24h"):
                s = g.pop("sum_" + col)
                g["mean_" + col] = round(s / g["n_" + col], 2) if g["n_" + col] else None
        return out

    def taker_card(self, now, act=False):
        """Mode B's card (the advisor's A, set 10.12.2026 before its data). act: a fail turns Mode B off for good."""
        since = self._get("card_b_since") or now
        rows = self._markout_rows(self.mode, since, kind="Taker", side="BUY")
        m1 = [x["m_1h"] for x in rows if x["m_1h"] is not None]
        m24 = [x["m_24h"] for x in rows if x["m_24h"] is not None]
        mean1 = sum(m1) / len(m1) if m1 else None
        mean24 = sum(m24) / len(m24) if m24 else None
        expiries = len({x["expiry"] for x in rows if x["m_1h"] is not None})
        full = len(m1) >= B_PASS_N and len(m24) >= B_PASS_N
        lo1 = self._boot_low(rows, "m_1h") if full else None
        lo24 = self._boot_low(rows, "m_24h") if full else None
        checks = [{"k": "n", "ok": full, "v": min(len(m1), len(m24))}, {"k": "expiries", "ok": expiries >= B_EXPIRIES, "v": expiries},
                  {"k": "mean_1h", "ok": mean1 is not None and mean1 > B_PASS_1H, "v": None if mean1 is None else round(mean1, 2)},
                  {"k": "mean_24h", "ok": mean24 is not None and mean24 > B_PASS_24H, "v": None if mean24 is None else round(mean24, 2)},
                  {"k": "low_1h", "ok": lo1 is not None and lo1 > 0, "v": None if lo1 is None else round(lo1, 2)},
                  {"k": "low_24h", "ok": lo24 is not None and lo24 > 0, "v": None if lo24 is None else round(lo24, 2)}]
        if len(m1) >= B_FAIL_N and mean1 < 0:
            verdict = "no"
        elif all(c["ok"] for c in checks):
            verdict = "go"
        else:
            verdict = "collecting" if rows else "waiting"
        if act and verdict == "no" and self.taker_on:
            self._put("taker_on", False)
            self._put("taker_off_at", now)
            self._put("taker_off_why", f"{len(m1)} קניות טייקר, markout ממוצע אחרי שעה {mean1:+.2f}¢")
            self._alert("💠 FairBot: מצב B (טייקר) כובה לצמיתות",
                        f"<p>כלל הכישלון של היועץ (נקבע מראש): {len(m1)} קניות טייקר, markout נטו ממוצע אחרי שעה {mean1:+.2f}¢ (מתחת ל-0). "
                        "מעכשיו FairBot הוא מייקר בלבד.</p>")
        return {"since": since, "taker_buys": len(rows), "n_1h": len(m1), "n_24h": len(m24), "verdict": verdict, "checks": checks,
                "on": self.taker_on, "off_why": self._get("taker_off_why"), "off_at": self._get("taker_off_at"),
                "rules": {"pass_n": B_PASS_N, "fail_n": B_FAIL_N, "expiries": B_EXPIRIES, "pass_1h_c": B_PASS_1H, "pass_24h_c": B_PASS_24H,
                          "low": "cluster bootstrap 10th percentile (90% one-sided) > 0", "iv_age_s": TAKER_IV_AGE, "max_gap": MAX_GAP}}

    def paper_gate(self, now):
        """The advisor's D, the paper gate before any live stage (set 10.12.2026): never switches anything by itself."""
        since = self._get("gate_since")
        if since is None:
            return {"verdict": "waiting", "since": None, "checks": [], "stage1": STAGE1}
        days = (now - since) / 86400
        rt = self._q("SELECT COUNT(*) FROM fairbot_trades WHERE mode='paper' AND side='SELL' AND ts>=?", (since,))[0][0]
        pnl = pct = None
        if self.mode == "paper":
            pnl = self.day_pnl(now)["equity"] - float(self._get("gate_equity0") or 0.0)
            pct = pnl / self.bankroll * 100 if self.bankroll else None
        dd = [d for d in (self._get("paper_dd_days", []) or []) if d >= self.day_of(since)]
        checks = [{"k": "days", "ok": days >= GATE_DAYS, "v": round(days, 2)},
                  {"k": "round_trips", "ok": rt >= GATE_ROUND_TRIPS, "v": rt},
                  {"k": "pnl_pct", "ok": pct is not None and pct > GATE_PNL_PCT, "v": None if pct is None else round(pct, 2),
                   "usd": None if pnl is None else round(pnl, 2)},
                  {"k": "dd_days", "ok": len(dd) <= GATE_DD_DAYS, "v": len(dd)}]
        if len(dd) > GATE_DD_DAYS:
            verdict = "no"
        elif all(c["ok"] for c in checks):
            verdict = "go"
        else:
            verdict = "collecting"
        le = None
        if self.mode == "paper":  # (1.554, the owner's letter: the raw paper P&L beside the live-equivalent one, shown only)
            L = self.live_equiv(now)
            le = dict(L, pnl_since=round(L["equity"] - float(self._get("gate_equity0") or 0.0), 2),
                      pct=round((L["equity"] - float(self._get("gate_equity0") or 0.0)) / self.bankroll * 100, 2) if self.bankroll else None)
        return {"verdict": verdict, "since": since, "checks": checks, "stage1": STAGE1, "raw_pnl": None if pnl is None else round(pnl, 2),
                "live_equiv": le,
                "rules": {"days": GATE_DAYS, "round_trips": GATE_ROUND_TRIPS, "pnl_pct": GATE_PNL_PCT, "dd_days": GATE_DD_DAYS}}

    # --- the controls ---
    def set_config(self, bankroll_usd=None, mode=None, now=None, max_quoted=None):
        now = now or time.time()
        self._snap = None
        with self.lock:
            if max_quoted is not None:
                if not 1 <= int(max_quoted) <= 400:
                    return {"error": "שווקים בציטוט: בין 1 ל-400"}
                self._put("max_quoted", int(max_quoted))
            if bankroll_usd is not None:
                if not 10 <= float(bankroll_usd) <= 1_000_000:
                    return {"error": "גודל התיק: בין $10 ל-$1,000,000"}
                self._put("bankroll_usd", float(bankroll_usd))
            if mode is not None and mode != self.mode:
                if mode not in ("paper", "live"):
                    return {"error": "מצב לא מוכר"}
                if mode == "live" and (self.trader is None or not self.trader.configured()):
                    return {"error": "הארנק לא מחובר"}
                if not self.cancel_all(now, self.mode):
                    return {"error": "ביטול הציטוטים לא אושר עדיין: נסה שוב בעוד רגע"}
                self._put("mode", mode)
                self._alert("💠 FairBot: " + ("כסף אמיתי" if mode == "live" else "נייר"),
                            f"FairBot עבר ל-{'כסף אמיתי' if mode == 'live' else 'נייר'}. גודל תיק: ${self.bankroll:,.0f}.")
            return self.config()

    def kill(self, reset=False, now=None):
        now = now or time.time()
        self._snap = None
        with self.lock:
            if reset:
                self._put("kill", False)
                self._put("kill_why", None)
                self._put("kill_at", None)
            else:
                self.trip(now, MANUAL_KILL)
            return self.config()

    # --- the view ---
    def _wallet(self):
        try:
            return bool(self.trader is not None and self.trader.configured())
        except Exception:
            return False

    SNAP_FRESH = 15.0  # s

    def state_now(self):
        """(1.546, the owner: "the Neon tab takes ages to load") The last pass's snapshot when it is fresh, at once; else
        worked out now. A change of his (the settings, the kill switch) drops it, so his click shows at once."""
        snap = self._snap
        if snap and time.time() - snap[0] <= self.SNAP_FRESH:
            return snap[1]
        return self.state()

    def state(self, now=None):
        now = now or time.time()
        with self.lock:
            cfg = self.config()
            mode = cfg["mode"]
            d = self.day_pnl(now)
            pos = self.positions()
            feeds = {}
            for c in COINS:
                s = self.spot.get(c) or {}
                iv = self.iv.get(c) or {}
                rv = self.rv.get(c) or {}
                feeds[c] = {"spot": s.get("price"), "spot_src": s.get("src"), "spot_age": now - s["ts"] if s else None,
                            "ok": self.spot_ok(c, now), "iv_src": iv.get("src") if iv and now - iv["ts"] <= IV_STALE else ("rv7d" if rv else None),
                            "iv_age": now - iv["ts"] if iv else None, "rv": rv.get("v"), "dvol": iv.get("flat")}
            rows = []
            for cid, r in self.rows.items():
                c = self._contract(cid)
                if not c:
                    continue
                pr = dict(r)
                held = []
                upnl = 0.0
                for tok in (c["yes"], c["no"]):
                    p = pos.get(tok)
                    if p:
                        u = p["shares"] * self._mark(c, tok, p) - p["cost"]
                        upnl += u
                        held.append({"outcome": p["outcome"], "shares": round(p["shares"], 2), "avg": p["cost"] / p["shares"],
                                     "origin": p["origin"], "opened": p["opened"], "upnl": u})
                pr["position"] = held
                pr["upnl"] = upnl if held else None
                rows.append(pr)
            rows.sort(key=lambda r: (-(1 if r["position"] else 0), r["expiry"], r["coin"], r["strike"]))
            cols = ("ts", "question", "coin", "outcome", "side", "kind", "entry_kind", "price", "shares", "fee", "fv", "entry", "realized")
            closed = [dict(zip(cols, x)) for x in self._q(
                f"SELECT {', '.join(cols)} FROM fairbot_trades WHERE mode=? AND side='SELL' ORDER BY id DESC LIMIT 50", (mode,))]
            fills = [dict(zip(cols, x)) for x in self._q(
                f"SELECT {', '.join(cols)} FROM fairbot_trades WHERE mode=? ORDER BY id DESC LIMIT 30", (mode,))]
            wins, n = self._q("SELECT COALESCE(SUM(realized > 0), 0), COUNT(*) FROM fairbot_trades WHERE mode=? AND side='SELL'", (mode,))[0]
            daily = [dict(zip(("day", "realized", "unrealized_start", "unrealized_end", "net", "trades", "equity"), x)) for x in self._q(
                "SELECT day, realized, unrealized_start, unrealized_end, net, trades, equity FROM fairbot_daily_pnl WHERE mode=? "
                "ORDER BY day DESC LIMIT 60", (mode,))]
            B = cfg["bankroll_usd"]
            return {"now": now, "config": cfg, "mode": mode, "kill_switch": cfg["kill"], "paper_dd_days": self._get("paper_dd_days", []) or [], "feeds": feeds,
                    "feeds_ok": all(f["ok"] for f in feeds.values()),
                    "active_markets": sum(1 for r in self.rows.values() if r.get("fv") is not None and not r.get("note")),
                    "tracked_markets": len(self.markets),
                    "today": {"pnl": d["net"], "pct": d["net"] / B * 100 if B else None, "realized": d["realized"]},
                    "total_pnl": d["total"], "equity": d["equity"], "win_rate": wins / n if n else None, "closed": n,
                    "exposure": {c: self.pos_exposure(c) for c in COINS},
                    "deployed": {"open_cost": round(self.open_cost(), 2), "resting_buys": round(self.resting_buy_usd(), 2),
                                 "cap": MAX_DEPLOYED_FRAC * B, "open_cap": MAX_OPEN_COST_FRAC * B},
                    "quoted_buys": len({k[1] for k in self.orders if k[0] == mode and self.orders[k]["side"] == "BUY"}),
                    "paper_since": self._get("paper_since"),
                    "live_equiv": self.live_equiv(now) if mode == "paper" else None,
                    "taker": self.taker_card(now), "gate": self.paper_gate(now), "markouts": self.markout_summary(mode),
                    "resting": sum(1 for k in self.orders if k[0] == mode),
                    "markets": rows, "trades": closed, "fills": fills, "daily": daily,
                    "wallet": self._wallet(),
                    "last_error": self.last_error,
                    "rules": {"half_spread": HALF_SPREAD, "skew_cents": SKEW_CENTS, "refresh_move": REFRESH_MOVE,
                              "adverse_refresh": ADVERSE_REFRESH, "cancel_latency_s": CANCEL_LATENCY,
                              "total_net_delta": TOTAL_NET_DELTA,
                              "no_churn": NO_CHURN, "taker_min_edge": TAKER_MIN_EDGE, "exit_pad": EXIT_PAD,
                              "time_stop_h": TIME_STOP / 3600, "kelly": KELLY, "per_trade": PER_TRADE, "per_market": PER_MARKET,
                              "net_delta": NET_DELTA, "daily_dd": DAILY_DD, "spot_stale_s": SPOT_STALE, "poll_s": POLL,
                              "min_days": MIN_DAYS, "max_days": MAX_DAYS, "min_liquidity": MIN_LIQUIDITY, "max_gap": MAX_GAP,
                              "min_fv": MIN_FV, "max_fv": MAX_FV, "max_deployed": MAX_DEPLOYED_FRAC, "max_open_cost": MAX_OPEN_COST_FRAC,
                              "allow_barriers": ALLOW_BARRIERS, "max_quoted": self.max_quoted,
                              "quote_min_liquidity": QUOTE_MIN_LIQUIDITY, "quote_min_spread": QUOTE_MIN_SPREAD,
                              "quote_per_coin": QUOTE_PER_COIN, "quote_per_expiry": QUOTE_PER_EXPIRY, "taker_iv_age_s": TAKER_IV_AGE,
                              "taker_on": self.taker_on}}
