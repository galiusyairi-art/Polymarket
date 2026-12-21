"""The floor & ceiling radar (the owner & advisor, 11.12.2026): the Big 4 tab's four charts, live, with the floors and
ceilings floor_ceiling_detector.py finds, minute by minute. Decision support only: nothing here sends an order. The owner
enters and exits by hand.

The minutes: IBKR's, in real time (ibkr.radar_follow: today's 1-minute bars kept up to date as they trade), over its past
bars (radar_history). Without IBKR (the gateway down, no permission for a symbol, nothing moving for STALE_AFTER seconds
in the session) the charts come from Yahoo, and the page says DELAYED: it never passes Yahoo off as live.

Bars: 1m the last 5 sessions, 5m the last 20 (today's 5-minute bars made from today's live minutes, on the session's
9:30, 9:35, ... boundaries), 1d the last 6 months (today's bar made from today's minutes).

What is drawn for a closed bar never changes: each chart's marks are kept (a lock book) as they are found at each bar's
close, so data that IBKR revises afterwards cannot move or remove a mark already shown. A restart finds them again from
the bars.
"""
import datetime as dt
import json
import logging
import re
import threading
import time
import urllib.request

from . import floor_ceiling_detector as fcd
from . import signal_quality as sq
from .marketdays import close_hm, is_trading_day
from .locktime import TimedLock

log = logging.getLogger("polybot")

try:
    from zoneinfo import ZoneInfo
    NY = ZoneInfo("America/New_York")
except Exception:  # pragma: no cover
    NY = None

SYMBOLS = ("PLTR", "TQQQ", "SNDK", "INTC")
TFS = {"1m": 60, "5m": 300, "1d": 86400}
KEEP = {"1m": 5, "5m": 20}  # sessions shown
KEEP_1D_DAYS = 183  # the 1d chart's six months
IB_HISTORY = {"1m": ("5 D", "1 min"), "5m": ("20 D", "5 mins"), "1d": ("6 M", "1 day")}
YAHOO = {"1m": ("5d", "1m"), "5m": ("1mo", "5m"), "1d": ("6mo", "1d")}
HISTORY_TTL = {"1m": 900, "5m": 1800, "1d": 3600}  # seconds a past-bars read is kept (today's bars come from the stream)
YAHOO_LIVE_TTL = 15
HISTORY_RETRY = 300
LOCK_GRACE = 35  # seconds after a minute's close before its marks lock, unless IBKR has begun a later minute
HEAL_EMPTY = 90  # (1.594) seconds a followed symbol may sit with no minutes (and no word from IBKR) before asked again
HEAL_STOPPED = 180  # seconds of trades printing past its last minute's end: IBKR's minutes stopped, asked again
HEAL_FIRST, HEAL_MAX = 20, 300  # seconds between two asks of the same symbol: 20, 40, 80 ... at most 5 minutes
STALE_AFTER = 30  # seconds without a move from IBKR, in the session: STALE
OPEN_M, CLOSE_M = 570, 960  # 9:30 and 16:00 New York
PRE_M, POST_M = 240, 1200  # 4:00 and 20:00
SYM_RE = re.compile(r"^[A-Z][A-Z0-9.\-]{0,9}$")
MAX_SYMBOLS = 12  # (1.570: the watchlist's most)
# (1.582, the owner 14.12.2026: the CME real-time subscription in place) the futures followed, data only: the front
# contract of each, found and rolled by itself (ibkr.front_month); orders on futures are refused (LIVE_FUTURES_ENABLED)
FUT_ROOTS = (("MNQ", "CME"),)
FUT_REFRESH = 3600  # seconds between asking IBKR again for the front contract (a roll)
FUT_RETRY = 120  # seconds between tries while one is missing or refused


def ny(ts):
    return dt.datetime.fromtimestamp(ts, NY)


def minute_of(ts):
    d = ny(ts)
    return d.hour * 60 + d.minute


def rth(bars):
    """Only the regular session's bars (9:30 to 15:59 New York)."""
    return [b for b in bars if OPEN_M <= minute_of(b[0]) < CLOSE_M]


def clean(bars):
    """Bars by their time, each time once (the later read wins: a cache read twice never doubles a bar)."""
    by = {}
    for b in bars:
        by[int(b[0])] = tuple(b)
    return [by[t] for t in sorted(by)]


def aggregate(bars, k):
    """1-minute bars into k-minute bars on the clock's k-minute boundaries (9:30, 9:35, ... for k=5; 9:30 is a multiple
    of 5 and 15 minutes from midnight), within one day: [(start ts, o, h, l, c, v)]. Duplicates are taken once."""
    out = []
    cur = None
    for b in clean(bars):
        d = ny(b[0])
        m = d.hour * 60 + d.minute
        start = int(b[0]) - (m % k) * 60 - d.second
        if cur and cur[0] == start:
            cur = [start, cur[1], max(cur[2], b[2]), min(cur[3], b[3]), b[4], cur[5] + (b[5] or 0)]
        else:
            if cur:
                out.append(tuple(cur))
            cur = [start, b[1], b[2], b[3], b[4], b[5] or 0]
    if cur:
        out.append(tuple(cur))
    return out


def daily(bars):
    """A day's regular-session 1-minute bars as one daily bar, at 9:30 New York of that day (None without bars)."""
    b = rth(clean(bars))
    if not b:
        return None
    d = ny(b[0][0])
    start = int(dt.datetime(d.year, d.month, d.day, 9, 30, tzinfo=NY).timestamp())
    return (start, b[0][1], max(x[2] for x in b), min(x[3] for x in b), b[-1][4], sum(x[5] or 0 for x in b))


def session_state(now, ext=False):
    """"open" (9:30-16:00 on a trading day), "ext" (4:00-9:30 or 16:00-20:00, when the owner shows them), or "closed"."""
    d = ny(now)
    if d.weekday() >= 5 or not is_trading_day(d.date()):
        return "closed"
    m = d.hour * 60 + d.minute
    h, mm = close_hm(d.date())  # (1.570: the early closes, 13:00 on 24.12 and the like)
    end = min(CLOSE_M, h * 60 + mm)
    if OPEN_M <= m < end:
        return "open"
    if ext and (PRE_M <= m < OPEN_M or end <= m < POST_M):
        return "ext"
    return "closed"


def fetch_yahoo(symbol, rng, interval, ext=False, opener=None):
    """Yahoo's chart bars: [(ts, o, h, l, c, v)] (a daily bar at 9:30 New York of its day)."""
    url = (f"https://query1.finance.yahoo.com/v8/finance/chart/{symbol}?range={rng}&interval={interval}"
           f"&includePrePost={'true' if ext and interval != '1d' else 'false'}")
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (polybot radar)"})
    with (opener or urllib.request.urlopen)(req, timeout=15) as r:
        data = json.loads(r.read())
    res = data["chart"]["result"][0]
    q = res["indicators"]["quote"][0]
    out = []
    for i, ts in enumerate(res.get("timestamp") or []):
        o, h, lo, c, v = q["open"][i], q["high"][i], q["low"][i], q["close"][i], q["volume"][i]
        if None in (o, h, lo, c):
            continue
        if interval == "1d":
            d = ny(ts)
            ts = dt.datetime(d.year, d.month, d.day, 9, 30, tzinfo=NY).timestamp()
        out.append((int(ts), float(o), float(h), float(lo), float(c), float(v or 0)))
    return out


def with_last(bars, last, at, ext=False):
    """Today's minutes with the last trade laid on the minute it printed in: IBKR's bars move only every 20-30 seconds,
    the trades every few. A trade in a minute after the last bar opens that minute's bar (its volume not known yet: 0)."""
    if not last or not at or not bars:
        return bars
    m0 = int(at) - int(at) % 60
    if not ext and not (OPEN_M <= minute_of(m0) < CLOSE_M):
        return bars
    b = bars[-1]
    if m0 == b[0]:
        return bars[:-1] + [(b[0], b[1], max(b[2], last), min(b[3], last), last, b[5])]
    if m0 > b[0]:
        return bars + [(m0, last, last, last, last, 0.0)]
    return bars


PARITY_TOL = 0.003  # (1.570) how far outside the bid/ask the chart's last price may be (a share of the mid)
MAX_SPREAD = 0.01  # the widest bid/ask (a share of the mid) an order is sent at


def parity(price, bid, ask, tol=PARITY_TOL, max_spread=MAX_SPREAD):
    """Whether the chart's price is the market IBKR quotes now (the owner & advisor, 11.12.2026: before any order, the
    radar's price checked against IBKR's NBBO): {"ok", "why", "mid", "spread"}. The last trade may print a little
    outside the quote (tol of the mid); a quote missing, crossed or wider than max_spread is not ok."""
    if not bid or not ask:
        return {"ok": False, "why": "אין Bid/Ask חי מ-IBKR", "mid": None, "spread": None}
    if ask < bid:
        return {"ok": False, "why": f"ציטוט הפוך (Bid {bid} > Ask {ask})", "mid": None, "spread": None}
    mid = (bid + ask) / 2
    spread = (ask - bid) / mid
    if spread > max_spread:
        return {"ok": False, "why": f"מרווח רחב מדי: {spread * 100:.2f}% (עד {max_spread * 100:.1f}%)", "mid": mid, "spread": spread}
    if not price:
        return {"ok": False, "why": "אין מחיר בגרף", "mid": mid, "spread": spread}
    if price < bid - tol * mid or price > ask + tol * mid:
        return {"ok": False, "why": f"מחיר הגרף {price} רחוק מה-Bid/Ask ({bid} / {ask})", "mid": mid, "spread": spread}
    return {"ok": True, "why": None, "mid": mid, "spread": spread}


def keep_sessions(bars, n):
    """The bars of the last n sessions (New York dates)."""
    days = sorted({ny(b[0]).date() for b in bars})[-n:]
    if not days:
        return []
    first = days[0]
    return [b for b in bars if ny(b[0]).date() >= first]


class Radar:
    """The four charts' minutes, their marks and the feed's health. Settings under the Atlas key "radar"."""

    def __init__(self, atlas, yahoo=fetch_yahoo, clock=time.time, make_gw=None):
        self.atlas, self.yahoo, self.clock, self.make_gw = atlas, yahoo, clock, make_gw
        self.lock = TimedLock("radar")  # (1.597: its long holds and waits in ?view=perf; an RLock underneath)
        self._hist = {}  # (sym, tf, source) -> (read at, bars)
        self._hist_fail = {}  # (sym, tf) -> when IBKR last gave nothing (not asked again for HISTORY_RETRY seconds)
        self._ylive = {}  # (sym, ext) -> (read at, bars): Yahoo's today, when IBKR is not there
        self._locked = {}  # (sym, tf, preset, spring, ext) -> {"upto": ts, "sigs": {(ts, side): sig}}
        self._followed = None  # (symbols, rth) asked of IBKR last
        self._stream = {}  # symbol -> radar_bars()'s row, last read
        self._stream_at = 0.0
        self.error = None
        self._own = None  # the radar's own IbGateway (its own thread and client id)
        self.trade = None  # (1.570) the trading mode (radar_trade.RadarTrade), set by Atlas
        self.semi = None  # (1.591) the semi-automatic mode (radar_semi.RadarSemi), set by Atlas
        self.qlog = None  # (1.610) the signal quality's log (signal_quality.QualityLog), set by Atlas
        self._qqq = (0.0, [])  # (1.610) (read at, QQQ's 1-minute bars): the signal quality's tape
        self.qwork = sq.Worker()  # (1.610) the signal quality's own thread: the scores and the log, off this lock
        self._connect_tried = 0.0
        # (1.582) the futures followed beside the stocks (MNQ's front contract), at all hours: data only
        self._fut = {}  # root -> fut_bars()'s row, last read
        self._fut_front = {}  # root -> fut_follow()'s answer
        self._fut_asked = 0.0
        self._fut_error = None
        self._final_at = {}  # (1.595) (sym, tf, ext) -> {bar ts: when it was first read final}
        self._heal_n, self._heal_next = {}, {}  # (1.594) symbol -> asks again in a row, when the next may be
        # (1.597, the speed team) the past bars read on a connection of their own (client id CLIENT_ID + 4), never in the
        # orders' queue; a stale read is read again in the background, the bars kept serving meanwhile (today's come from
        # the stream), so no lock is held across it
        self._hown = None
        self._hconnecting = False
        self._hconnect_tried = 0.0
        self._refreshing = set()  # (sym, tf) being read again in the background
        self._rlock = threading.Lock()
        self._hglock = threading.Lock()  # (the history connection made and opened by one thread at a time)
        self._miss_lock = threading.Lock()  # (bars never read: read by one caller at a time, the others then find them)
        self._spawn = lambda fn: threading.Thread(target=fn, daemon=True, name="radar-history").start()

    # ---------- settings: the watchlist (1.570: 1 to MAX_SYMBOLS symbols, each one checked with IBKR when added) ----------
    def settings(self):
        S = dict(self.atlas._get("radar") or {})
        syms = []
        for s in S.get("symbols") or []:
            if isinstance(s, str) and SYM_RE.match(s) and s not in syms:
                syms.append(s)
        S["symbols"] = syms[:MAX_SYMBOLS] or list(SYMBOLS)
        S["ext"] = bool(S.get("ext"))
        return S

    def _save(self, symbols, ext):
        self.atlas._set("radar", {"symbols": list(symbols), "ext": bool(ext)})

    def set(self, symbols=None, ext=None):
        S = self.settings()
        if symbols is not None:
            if not isinstance(symbols, list) or not 1 <= len(symbols) <= MAX_SYMBOLS:
                raise ValueError(f"בין 1 ל-{MAX_SYMBOLS} מניות")
            syms = [str(s).strip().upper() for s in symbols]
            bad = [s for s in syms if not SYM_RE.match(s)]
            if bad:
                raise ValueError(f"סימול לא תקין: {bad[0]}")
            if len(set(syms)) != len(syms):
                raise ValueError("אותו סימול פעמיים")
            held = [s for s in S["symbols"] if s not in syms and self.trade is not None and self.trade.open_row(s)]
            if held:
                raise ValueError(f"יש עסקה פתוחה של מצב המסחר ב-{held[0]}: סוגרים אותה לפני שמורידים את המניה")
            S["symbols"] = syms
        if ext is not None:
            S["ext"] = bool(ext)
        self._save(S["symbols"], S["ext"])
        return self.settings()

    def search(self, q, now=None):
        """IBKR's US stocks matching what the owner typed (reqMatchingSymbols on the radar's own connection)."""
        q = str(q or "").strip().upper()
        if not q or len(q) > 20:
            return []
        gw = self._gw(now or self.clock())
        if gw is None or not hasattr(gw, "match_symbols"):
            raise ValueError("אין חיבור ל-IBKR: אי אפשר לאמת סימול כרגע")
        return gw.match_symbols(q)[:15]

    def add(self, sym, now=None):
        """A stock into the watchlist, once IBKR knows it by exactly this symbol as a US stock; it is followed from the
        next look like the others (its minutes, its marks, the alerts)."""
        sym = str(sym or "").strip().upper()
        if not SYM_RE.match(sym):
            raise ValueError(f"סימול לא תקין: {sym or '(ריק)'}")
        with self.lock:
            S = self.settings()
            if sym in S["symbols"]:
                raise ValueError(f"{sym} כבר ברשימה")
            if len(S["symbols"]) >= MAX_SYMBOLS:
                raise ValueError(f"עד {MAX_SYMBOLS} מניות ברדאר: להסיר אחת קודם")
        found = self.search(sym, now)
        if not any(x["symbol"] == sym for x in found):
            raise ValueError(f"אינטראקטיב לא מכירה מניה אמריקאית בסימול {sym}")
        with self.lock:
            S = self.settings()
            if sym not in S["symbols"]:
                self._save(S["symbols"] + [sym], S["ext"])
            self.follow(now)  # (its lines asked of IBKR now, not at the next round)
        return self.settings()

    def held(self, sym, now=None):
        """The account's position in a symbol ({"shares", "avg"}), or None (none, or no IBKR to ask)."""
        gw = self._gw(now or self.clock())
        if gw is None:
            return None
        try:
            p = (gw.positions() or {}).get(sym)
        except Exception:
            return None
        return {"shares": p[0], "avg": p[1]} if p and p[0] else None

    def remove(self, sym, confirm=False, now=None):
        """A stock out of the watchlist: its chart, its saved place, and IBKR's lines for it let go (the next follow()
        cancels its minutes and its quote). A position in it stays as it is in the account (never closed from here);
        with one open, the owner confirms first: {"confirm": the position} until then."""
        sym = str(sym or "").strip().upper()
        with self.lock:
            S = self.settings()
            if sym not in S["symbols"]:
                raise ValueError(f"{sym} לא ברשימה")
            if len(S["symbols"]) <= 1:
                raise ValueError("צריך להשאיר לפחות מניה אחת")
        rt = getattr(self, "trade", None)
        if rt is not None and rt.open_row(sym):
            # (the trading mode's own trade in it: its chart is where it is closed and its lines moved, and its quote is
            #  the price check's; it stays till that trade is closed)
            raise ValueError(f"יש עסקה פתוחה של מצב המסחר ב-{sym}: לסגור אותה קודם")
        pos = self.held(sym, now)
        if pos and not confirm:
            return {"confirm": pos, "sym": sym}
        with self.lock:
            S = self.settings()
            if sym in S["symbols"]:
                self._save([s for s in S["symbols"] if s != sym], S["ext"])
            for d in (self._hist, self._locked):
                for k in [k for k in list(d) if k[0] == sym]:  # (1.597: bars may come in meanwhile, out of the lock)
                    d.pop(k, None)
            for k in [k for k in self._ylive if k[0] == sym]:
                del self._ylive[k]
            self._stream.pop(sym, None)
            self.follow(now)
        return dict(self.settings(), removed=sym, position=pos)

    # ---------- the feed ----------
    CONNECT_RETRY = 60  # seconds between two tries to open the radar's own connection

    def _gw(self, now):
        """The radar's own connection to IB Gateway (client id CLIENT_ID + 2): never the orders' one, so its reads never
        stand in front of reading or moving a real order (the live lab's lesson, 30.10.2026; the first deploy of this tab
        used the orders' connection and its reads timed out behind them, 1.568). None while the owner's IBKR connection
        is off, or this one can't be opened (tried again every CONNECT_RETRY seconds). A stand-in given from outside (a
        test's) serves as it is."""
        from . import ibkr
        main = getattr(self.atlas, "ibkr", None)
        if main is None:
            return None
        if not isinstance(main, ibkr.IbGateway):
            return main
        g = self._own
        if g is None or (g.host, g.port) != (main.host, main.port):
            if g is not None:
                threading.Thread(target=g.close, daemon=True, name="ibkr-radar-close").start()
            g = self._own = (self.make_gw or ibkr.IbGateway)(main.host, main.port, client_id=ibkr.CLIENT_ID + 2)
            self._followed = None
            self._fut_front, self._fut_asked = {}, 0.0
        if g.connected():
            return g
        if now - self._connect_tried < self.CONNECT_RETRY:
            return None
        self._connect_tried = now
        try:
            g.connect()
            self._followed = None  # (a new connection streams nothing that was asked of the old one)
            self._fut_front, self._fut_asked = {}, 0.0  # (1.582: the futures too)
            return g
        except Exception as e:
            self.error = f"IBKR (radar): {type(e).__name__}: {e}"[:200]
            return None

    def follow(self, now=None):
        """Keeps IBKR's live minutes of the four subscribed while the market is open (or its extended hours, when shown),
        and lets them go after."""
        now = now or self.clock()
        S = self.settings()
        state = session_state(now, S["ext"])
        want = (tuple(S["symbols"]), not S["ext"]) if state != "closed" else ((), True)
        gw = self._gw(now)
        if gw is None:
            self._stream, self._followed, self._fut = {}, None, {}
            return
        self.follow_futures(gw, now)
        try:
            if want != self._followed:
                gw.radar_follow(list(want[0]), rth=want[1])
                self._followed = want
            self._stream = gw.radar_bars() if want[0] else {}
            self._stream_at = now
            self.error = None
        except Exception as e:
            self.error = f"IBKR: {type(e).__name__}: {e}"[:200]
            self._followed = None
            return
        if want[0]:
            try:
                self._heal(gw, want, now)
            except Exception as e:
                log.warning("Radar: heal: %s", e)

    def _heal(self, gw, want, now):
        """(1.594, the owner: "חייבים להיות תמיד עם הגרף הכי מעודכן") A followed symbol whose IBKR minutes are gone (a
        request that timed out after a restart, 162 "query cancelled") or stopped while its trades print was never asked
        again: its chart sat on Yahoo's delayed bars for the rest of the day. Asked again, 20 s, 40 s ... 5 minutes apart."""
        due = []
        for gone_sym in [k for k in self._heal_n if k not in want[0]]:  # (taken off the radar)
            self._heal_n.pop(gone_sym, None)
            self._heal_next.pop(gone_sym, None)
        for sym in want[0]:
            x = self._stream.get(sym)
            if not x or x.get("healing"):
                continue
            bars = x.get("bars") or []
            gone = not bars and (x.get("error") or now - (x.get("since") or now) > HEAL_EMPTY)
            # (stopped: trades printing (tick 45, the last TRADE's time, never a quote's) 3 minutes past the last minute's
            #  end, that minute of today: at the open IBKR's "1 D" still ends at yesterday's close for a moment)
            trade_at = x.get("trade_at")
            stopped = (bool(bars) and bool(trade_at) and ny(bars[-1][0]).date() == ny(now).date()
                       and trade_at - (bars[-1][0] + 60) > HEAL_STOPPED)
            if not (gone or stopped):
                self._heal_n.pop(sym, None)
                self._heal_next.pop(sym, None)
                continue
            if now < self._heal_next.get(sym, 0):
                continue
            n = self._heal_n.get(sym, 0)
            self._heal_n[sym] = n + 1
            self._heal_next[sym] = now + min(HEAL_MAX, HEAL_FIRST * 2 ** n)
            due.append(sym)
        if due:
            log.warning("Radar: IBKR's minutes asked again: %s", ", ".join(due))
            gw.radar_follow(list(want[0]), rth=want[1], again=due)

    def follow_futures(self, gw, now):
        """(1.582) The futures' front contracts followed (asked again every FUT_REFRESH seconds: a roll, or a line IBKR
        dropped), their bars and quotes read. Their own try: a problem here never stops the stocks'."""
        if gw is None or not hasattr(gw, "fut_follow"):
            self._fut = {}
            return
        try:
            if now - self._fut_asked > FUT_REFRESH or not self._fut_front or any("error" in v for v in self._fut_front.values()):
                if now - self._fut_asked > FUT_RETRY:
                    self._fut_asked = now
                    import datetime as _dt
                    self._fut_front = gw.fut_follow(list(FUT_ROOTS), today=_dt.datetime.fromtimestamp(now, _dt.timezone.utc).date())
            self._fut = gw.fut_bars()
            self._fut_error = None
        except Exception as e:
            self._fut_error = f"IBKR futures: {type(e).__name__}: {e}"[:200]

    def futures(self, now=None):
        """(1.582) The futures followed, as the research view and the shadow read them."""
        now = now or self.clock()
        out = {}
        for root, x in (self._fut or {}).items():
            b = x.get("bars") or []
            out[root] = {k: x.get(k) for k in ("local", "expiry", "conId", "exchange", "mult", "live", "mdt", "bid", "ask",
                                               "last", "bid_size", "ask_size", "error")}
            out[root].update(bars=len(b), last_bar=b[-1] if b else None, age=round(now - (x.get("at") or 0), 1),
                             quote_age=round(now - x["quote_at"], 1) if x.get("quote_at") else None,
                             error_age=round(now - x["error_at"], 1) if x.get("error_at") else None)
        return {"roots": [r for r, _ in FUT_ROOTS], "front": self._fut_front, "error": self._fut_error, "feeds": out}

    def _live_ok(self, sym, now, state):
        """IBKR's today for this symbol, when it is live: (bars, row) or (None, why)."""
        x = self._stream.get(sym)
        if not x:
            return None, self.error or "אין חיבור ל-IBKR"
        if x.get("healing") and not x.get("bars"):  # (1.600, S1: today's minutes asked (the first time, or again): pending,
            return [], x                              #  never Yahoo's today under IBKR's marks)
        if x.get("error") and not x.get("bars"):
            return None, f"IBKR: {x['error']}"
        if state != "closed" and now - (x.get("at") or 0) > STALE_AFTER:
            return None, f"IBKR לא זז {int(now - (x.get('at') or 0))} שניות"
        return x.get("bars") or [], x

    def _hgw(self, now, fallback=True):
        """(1.597, the speed team) The connection past bars are read on: one of their own (client id CLIENT_ID + 4), so a
        read of five days of minutes (seconds long, every 15 minutes) never stands in the queue of the orders' connection
        (a close waited 10.5 s behind one, 18.12.2026). Opened in the background; until it is up (or when it can't be
        opened), the radar's own connection, as before 1.597 (fallback=False: None, for a read that can wait: a stale
        one). A stand-in given from outside (a test's) serves as it is."""
        from . import ibkr
        main = getattr(self.atlas, "ibkr", None)
        if main is None or not isinstance(main, ibkr.IbGateway):
            return self._gw(now) if fallback else main
        with self._hglock:  # (the chaos review: two first callers at once would open client 11 twice)
            g = self._hown
            if g is None or (g.host, g.port) != (main.host, main.port):
                if g is not None:
                    threading.Thread(target=g.close, daemon=True, name="ibkr-radar-history-close").start()
                g = self._hown = (self.make_gw or ibkr.IbGateway)(main.host, main.port, client_id=ibkr.CLIENT_ID + 4)
            if g.connected():
                return g
            start = not self._hconnecting and now - self._hconnect_tried >= self.CONNECT_RETRY
            if start:
                self._hconnecting, self._hconnect_tried = True, now
        if start:
            def up():
                try:
                    g.connect()
                except Exception as e:
                    log.warning("Radar: IBKR history connection: %s", e)
                finally:
                    self._hconnecting = False
            try:
                self._spawn(up)
            except Exception as e:
                self._hconnecting = False
                log.warning("Radar: IBKR history connection: %s", e)
        return self._gw(now) if fallback else None

    def _refresh(self, syms, tf, now):
        """(1.597) Stale past bars read again in the background, one read a timeframe; the old ones serve meanwhile.
        (1.600) Bars never read too; nothing asked (nor "pending") while the history's own connection is not up."""
        hgw = self._hgw(now, fallback=False)  # (the chaos review: never back in the orders' queue; the old bars serve)
        if hgw is None:
            return
        with self._rlock:
            syms = [s for s in syms if (s, tf) not in self._refreshing]
            self._refreshing.update((s, tf) for s in syms)
        if not syms:
            return

        def go():
            try:
                gw = hgw
                dur, size = IB_HISTORY[tf]
                got = gw.radar_history(syms, dur, size) or {}
                at = self.clock()  # (when they were read, not when they were asked for)
                for sym in syms:
                    if got.get(sym):
                        self._hist[(sym, tf, "ibkr")] = (at, clean(got[sym]))
                    else:
                        self._hist_fail[(sym, tf)] = now
            except Exception as e:
                log.warning("Radar: IBKR history again %s: %s", tf, e)
                for sym in syms:
                    self._hist_fail[(sym, tf)] = now
            finally:
                with self._rlock:
                    self._refreshing.difference_update((s, tf) for s in syms)
        try:
            self._spawn(go)
        except Exception as e:
            log.warning("Radar: history refresh %s: %s", tf, e)
            with self._rlock:
                self._refreshing.difference_update((s, tf) for s in syms)

    def _history(self, sym, tf, now, gw_ok):
        """Past bars of a symbol on a timeframe, from IBKR when it is there, else Yahoo: (bars, source). (1.597: stale
        ones are read again in the background and serve meanwhile; only bars never read are waited for.)"""
        if gw_ok:
            key = (sym, tf, "ibkr")
            got = self._hist.get(key)
            if got and now - got[0] > HISTORY_TTL[tf] and now - self._hist_fail.get((sym, tf), 0) > HISTORY_RETRY:
                self._refresh([sym], tf, now)
            elif not got and now - self._hist_fail.get((sym, tf), 0) > HISTORY_RETRY:
                # (1.600, S2 of the speed team: bars never read are read in the background too, on the history's own
                #  connection only; measured 62 s on the orders' connection after a deploy, the orders waiting behind)
                self._refresh([sym], tf, now)
                got = self._hist.get(key)  # (read already: a test's, or another caller's)
            if got:
                return got[1], "ibkr"
        key = (sym, tf, "yahoo")
        got = self._hist.get(key)
        if not got or now - got[0] > HISTORY_TTL[tf]:
            rng, interval = YAHOO[tf]
            try:
                got = self._hist[key] = (now, clean(self.yahoo(sym, rng, interval)))
            except Exception as e:
                log.warning("Radar: Yahoo history %s %s: %s", sym, tf, e)
                if not got:
                    return [], "none"
        return got[1], "yahoo"

    def _prefetch(self, pairs, now):
        """The past bars the charts need and lack, read from IBKR in one call a timeframe (the four at once, not one by
        one: the first look at a timeframe within seconds)."""
        need, stale = {}, {}
        for sym, tf in pairs:
            got = self._hist.get((sym, tf, "ibkr"))
            if tf in TFS and (not got or now - got[0] > HISTORY_TTL[tf]) and now - self._hist_fail.get((sym, tf), 0) > HISTORY_RETRY:
                (stale if got else need).setdefault(tf, []).append(sym)
        for tf, syms in stale.items():  # (1.597: read again in the background, the old bars serve meanwhile)
            self._refresh(syms, tf, now)
        for tf, syms in need.items():  # (1.600, S2: never read: in the background too, the chart "pending" meanwhile)
            self._refresh(syms, tf, now)

    def _yahoo_today(self, sym, now, ext):
        key = (sym, ext)
        got = self._ylive.get(key)
        if not got or now - got[0] > YAHOO_LIVE_TTL:
            try:
                bars = self.yahoo(sym, "1d", "1m", ext=ext)
                got = self._ylive[key] = (now, clean(bars))
            except Exception as e:
                log.warning("Radar: Yahoo today %s: %s", sym, e)
                if not got:
                    return []
        return got[1]

    # ---------- one chart ----------
    def chart(self, sym, tf, preset="balanced", spring=True, since=0, now=None):
        """One chart: its closed bars (from since), the bar forming, the marks locked and the one forming, and the feed."""
        now = now or self.clock()
        if tf not in TFS:
            raise ValueError("טווח זמן לא מוכר")
        if preset not in fcd.PRESETS:
            raise ValueError("רגישות לא מוכרת")
        S = self.settings()
        ext = S["ext"]
        state = session_state(now, ext)
        today = ny(now).date()
        live, why = self._live_ok(sym, now, state)
        gw_ok = live is not None or self._gw(now) is not None
        hist, hsrc = self._history(sym, tf, now, gw_ok)
        # (1.600, S1/S2 of the speed team, the chaos review: IBKR's past bars or today's minutes still on their way (in
        #  the background since 1.600): no mark is locked on Yahoo's bars or on a day with no minutes yet; the chart
        #  "pending", the robot enters nothing on it)
        with self._rlock:
            hist_pending = gw_ok and hsrc != "ibkr" and (sym, tf) in self._refreshing
        today_pending = live is not None and not live and isinstance(why, dict) and bool(why.get("healing"))
        pending = state != "closed" and (hist_pending or today_pending)
        own_last = 0
        if live is not None:
            source = "ibkr"
            own_last = max((b[0] for b in live), default=0)
            today_1m = with_last([b for b in clean(live) if ny(b[0]).date() == today], why.get("last"), why.get("last_at"), ext)
            feed_at = why.get("at")
        elif state == "closed" and hsrc == "ibkr":
            # (the market closed: IBKR's past bars hold today's session too; nothing is forming)
            source, today_1m, feed_at = "ibkr", None, None
        else:
            source = "yahoo"
            today_1m = [b for b in self._yahoo_today(sym, now, ext) if ny(b[0]).date() == today]
            feed_at = (today_1m[-1][0] + 60) if today_1m else None
        if today_1m is None:
            past = hist
            today_1m = []
        else:
            past = [b for b in hist if ny(b[0]).date() < today]
        if not ext:
            today_1m = rth(today_1m)
        if tf == "1m":
            if not ext:
                past = rth(past)
            bars = keep_sessions(clean(past + today_1m), KEEP["1m"])
        elif tf == "5m":
            if not ext:
                past = rth(past)
            bars = keep_sessions(clean(past + aggregate(today_1m, 5)), KEEP["5m"])
        else:
            d = daily(today_1m)
            first = (today - dt.timedelta(days=KEEP_1D_DAYS))
            bars = clean([b for b in past if ny(b[0]).date() >= first] + ([d] if d else []))
            if not d and state != "closed":
                bars = [b for b in bars if ny(b[0]).date() < today]  # (a daily bar of today with no minutes under it)
        # (the bar still forming: the last one, while its time has not run out)
        period = TFS[tf]
        forming = None
        if bars and state != "closed":
            last = bars[-1]
            ends = (last[0] + period) if tf != "1d" else (last[0] + (CLOSE_M - OPEN_M) * 60)
            if now < ends:
                forming, bars = last, bars[:-1]
        intraday = tf != "1d"
        # (a bar is final, and its marks locked, once IBKR has begun a later minute or LOCK_GRACE seconds after its close:
        #  IBKR's last update of a minute, its volume complete, comes up to ~30 seconds into the next one. Until then its
        #  mark shows faint, as the forming bar's does)
        fin = max(own_last, now - 60 - LOCK_GRACE) if own_last else now
        n_final = sum(1 for b in bars if tf == "1d" or b[0] + TFS[tf] - 60 < fin)
        # (1.595: when each bar became final, whoever read it first (the page's preset or the robot's): a mark's "at",
        #  the same for every view of the stock, so an Arm's 30 seconds count from when the owner could first see it)
        fa = self._final_at.setdefault((sym, tf, ext), {})
        for bb in bars[max(0, n_final - 5):n_final]:
            fa.setdefault(bb[0], min(now, bb[0] + period + LOCK_GRACE))
        if len(fa) > 400:
            for t0 in sorted(fa)[:-200]:
                del fa[t0]
        if pending:
            sigs, pre = [], []
        else:
            sigs = self._lock(sym, tf, preset, spring, ext, bars[:n_final], intraday, now, fa)
            pend = bars + ([forming] if forming else [])
            pre = [x for x in fcd.detect(pend, preset, spring, intraday) if x["i"] >= n_final] if len(pend) > n_final else []
        first_ts = bars[0][0] if bars else 0
        cursor = bars[n_final - 1][0] if n_final else None
        full = not since or since < first_ts or not any(b[0] == since for b in bars[-3000:])
        send = bars if full else [b for b in bars if b[0] > since]
        age = (now - feed_at) if feed_at else None
        if state == "closed":
            badge = "closed"
        elif pending:
            badge = "pending"
        elif source == "ibkr":
            badge = "live"
        else:
            badge = "delayed"
        return {"sym": sym, "tf": tf, "full": full, "bars": [list(b) for b in send], "forming": list(forming) if forming else None,
                "signals": [s for s in sigs if s["ts"] >= first_ts], "preview": pre, "last": cursor,
                "feed": {"badge": badge, "source": source, "history": hsrc, "age": None if age is None else round(age, 1),
                         "why": None if source == "ibkr" else (why if isinstance(why, str) else None), "session": state}}

    def _lock(self, sym, tf, preset, spring, ext, bars, intraday, now=None, final_at=None):
        """The marks of these closed bars, as first found at each bar's close: a mark once shown stays (IBKR revising a
        bar later cannot move or remove it), and no mark appears afterwards on a bar already judged. Each mark carries
        "at": when it locked (no later than its bar's close + LOCK_GRACE: history read late is never "just now")."""
        key = (sym, tf, preset, bool(spring), ext)
        book = self._locked.get(key)
        if not bars:
            return []
        if book is None:
            book = self._locked[key] = {"upto": 0, "sigs": {}}
        if bars[-1][0] > book["upto"]:
            new = []
            for s in fcd.detect(bars, preset, spring, intraday):
                if s["ts"] > book["upto"]:
                    nominal = s["ts"] + TFS.get(tf, 60) + LOCK_GRACE
                    at = nominal if now is None else min(now, nominal)
                    if final_at and s["ts"] in final_at:
                        at = min(at, final_at[s["ts"]])
                    book["sigs"][(s["ts"], s["side"])] = dict(s, at=at)
                    new.append((s["ts"], s["side"]))
            book["upto"] = bars[-1][0]
            if new and tf in ("1m", "5m"):
                self._score(sym, tf, preset, spring, bars, book, new, now)
        first = bars[0][0]
        for k in [k for k in book["sigs"] if k[0] < first]:
            del book["sigs"][k]
        idx = {b[0]: i for i, b in enumerate(bars)}
        out = []
        for (ts, side), s in sorted(book["sigs"].items()):
            if ts in idx:
                out.append(dict(s, i=idx[ts]))
        return out

    def _score(self, sym, tf, preset, spring, bars, book, new, now):
        """(1.610, the owner & advisor's Ship Now Spec of 21.12.2026) The signal quality v1 of the marks just locked,
        once each, from the bars up to theirs and the marks locked before them (signal_quality.py). Display and the log
        only: worked out on the signal quality's own thread (the team's review: never on this lock, never before an
        entry), the live marks first; the mark's dict replaced with one carrying "q" (never changed in place)."""
        now = now or self.clock()
        keys = sorted(new)
        fresh = any(now - (book["sigs"][k].get("at") or 0) <= sq.FRESH_LOG for k in keys if k in book["sigs"])
        prior = sorted(book["sigs"].values(), key=lambda m: m["ts"])

        def job():
            try:
                sc = sq.Scorer(bars, tf, self._qqq_bars(now))
                for key in keys:
                    s = book["sigs"].get(key)
                    if s is None or s.get("q"):
                        continue
                    q = sc.score(s, [m for m in prior if m["ts"] < s["ts"]])
                    if q is None:
                        continue
                    book["sigs"][key] = dict(s, q=sq.compact(q))
                    if self.qlog is not None:
                        self.qlog.mark(sym, tf, preset, spring, dict(s, q=q), now)
            except Exception as e:
                log.warning("Radar: signal quality %s %s: %s", sym, tf, e)
        self.qwork.put(0 if fresh else 1, job)

    def _qqq_bars(self, now):
        """QQQ's regular-session 1-minute bars for the tape pillar: the black box's (its own IBKR stream, five sessions),
        over the radar's own past bars of QQQ (read in the background on the history connection); [] without either."""
        at, got = self._qqq
        if now - at < 5:
            return got
        D = getattr(self.atlas, "discovery", None)
        by = {}
        old = self._hist.get(("QQQ", "1m", "ibkr"))
        if (not old or now - old[0] > HISTORY_TTL["1m"]) and now - self._hist_fail.get(("QQQ", "1m"), 0) > HISTORY_RETRY:
            self._refresh(["QQQ"], "1m", now)
        for b in (old[1] if old else []):
            by[int(b[0])] = tuple(b[:6])
        for b in list((getattr(D, "b1", None) or {}).get("QQQ") or []):
            by[int(b[0])] = tuple(b[:6])
        got = [by[t] for t in sorted(by) if OPEN_M <= minute_of(t) < CLOSE_M]
        self._qqq = (now, got)
        return got

    def quality_of(self, sym, tf, ts, side, preset=None):
        """The signal quality (compact) of a locked mark, from the radar's book of that preset (any, without one); None
        when not scored."""
        try:
            for key, book in list(self._locked.items()):
                if key[0] == sym and key[1] == tf and (preset is None or key[2] == preset):
                    s = book["sigs"].get((ts, side)) or book["sigs"].get((int(ts), side))
                    if s and s.get("q"):
                        return s["q"]
        except Exception as e:
            log.warning("Radar: quality of %s: %s", sym, e)
        return None

    def view(self, tfs, preset="balanced", spring=True, since=None, now=None):
        """The four charts (tfs: one timeframe each) and the settings."""
        now = now or self.clock()
        S = self.settings()
        since = since or {}
        with self.lock:
            if not self._followed or now - self._stream_at > 2:
                self.follow(now)
        # (1.597, the speed team: never IBKR's history under the radar's lock; an order's bookkeeping waited 10 s behind it)
        self._prefetch([(sym, tfs[i] if i < len(tfs) else tfs[-1]) for i, sym in enumerate(S["symbols"])], now)
        with self.lock:
            charts = []
            for i, sym in enumerate(S["symbols"]):
                tf = tfs[i] if i < len(tfs) else tfs[-1]
                try:
                    charts.append(self.chart(sym, tf, preset, spring, since.get(f"{sym}:{tf}", 0), now))
                except Exception as e:
                    log.warning("Radar: chart %s %s: %s", sym, tf, e)
                    charts.append({"sym": sym, "tf": tf, "error": f"{type(e).__name__}: {e}"[:200]})
        return {"now": now, "settings": S, "presets": fcd.PRESETS, "session": session_state(now, S["ext"]), "charts": charts}

    def health(self, now=None):
        """What feeds the charts now (the research route's view=radar: read only)."""
        now = now or self.clock()
        S = self.settings()
        return {"now": now, "symbols": S["symbols"], "ext": S["ext"], "session": session_state(now, S["ext"]),
                "followed": list(self._followed[0]) if self._followed else [], "error": self.error,
                "stream": {k: {"bars": len(x.get("bars") or []), "age": round(now - (x.get("at") or 0), 1),
                               "last": (x.get("bars") or [[None]])[-1][0], "error": x.get("error"),
                               # (1.570, the price check: the chart's last trade against IBKR's NBBO now)
                               "trade": x.get("last"), "bid": x.get("bid"), "ask": x.get("ask"),
                               "close": (x.get("bars") or [[None] * 5])[-1][4],
                               "parity": parity(x.get("last") or (x.get("bars") or [[None] * 5])[-1][4], x.get("bid"), x.get("ask"))}
                           for k, x in self._stream.items()},
                "history": {f"{k[0]}:{k[1]}:{k[2]}": {"bars": len(v[1]), "age": round(now - v[0])} for k, v in list(self._hist.items())},
                "locked": {f"{k[0]}:{k[1]}:{k[2]}": len(v["sigs"]) for k, v in self._locked.items()},
                "heal": {k: {"asks": n, "next_in": round(self._heal_next.get(k, now) - now)} for k, n in self._heal_n.items()},
                "futures": self.futures(now)}

    def loop(self, stop):
        """Every two seconds: IBKR's live minutes kept subscribed while the market is open, let go after."""
        while not stop.is_set():
            try:
                with self.lock:
                    self.follow()
                if getattr(self, "trade", None) is not None:
                    self.trade.tick()  # (the trading mode's open trades: their fills taken in, the page open or not)
                if getattr(self, "semi", None) is not None:
                    self.semi.tick()  # (1.591: the armed stocks' floors, the open positions' ceilings and stops)
                if getattr(self, "brain", None) is not None:
                    self.brain.tick()  # (1.605: the owner brain's holds, skipped marks, stop-outs and outcomes; never raises)
                if self.qlog is not None:
                    self.qlog.kick(self.qwork)  # (1.610: the signal quality's log, on its own thread: queued, never run here)
            except Exception as e:
                log.warning("Radar: %s", e)
            stop.wait(2)
