"""The radar's black box and its three shadow arms (the owner & advisor's spec, 15.12.2026). SHADOW ONLY: nothing in this
file can place, change or cancel an order; it reads prices on an IBKR connection of its own (client id +3, data only)
and writes rows in the stocks area's database.

The black box (table radar_discovery): in the regular session (9:30-15:55 New York) every floor and ceiling the radar's
detector locks on 1-minute and 5-minute bars (Balanced, and Strict too: is_strict) on AAPL, TSLA, NVDA, AMD, META, MU,
PLTR and MNQ's front contract, and random control rows on the same symbols and hours. Each row: a causal snapshot (only
bars closed by bar_close_ts; the quote is IBKR's live one at lock_ts), then measured forward in the background.

The bars: built here from IBKR's 5-second bars, so a minute locks as its last 5 seconds arrive (about 1 s after its
close; the radar's chart waits up to 35 s). lock_delay_sec = lock_ts - bar_close_ts is kept in each row.

The shadow arms (table radar_shadow): arm1 (5m with-trend confluence, the 7 stocks), arm2 (1m Strict on MNQ, 1
contract), arm3 (5m passive limit retest), each against a random control with the same symbols, hours, size, target,
stop and time exit. Costs as the spec: stocks IBKR tiered $0.0035/share/side (min $0.35) + the live spread (entries at
the ask, exits at the bid) + $0.01/share on market orders; MNQ $0.62/side + the live spread + 1 tick on market/stop
exits. pnl_2x_cost: the costs counted twice. A target is a limit: filled only when the price trades through it by a
tick (a touch may not fill); a stop and a target in one 5-second bar: the stop.
"""
import bisect
import csv
import datetime as dt
import functools
import io
import json
import logging
import math
import os
import random
import statistics
import threading
import time
import zipfile

from . import floor_ceiling_detector as fcd

log = logging.getLogger("polybot")

try:
    from zoneinfo import ZoneInfo
    ET = ZoneInfo("America/New_York")
except Exception:  # pragma: no cover
    ET = None

STOCKS = ("AAPL", "TSLA", "NVDA", "AMD", "META", "MU", "PLTR")
FUT = "MNQ"
FUT_EXCH = "CME"
CTX = ("QQQ", "SPY")
RECORD = STOCKS + (FUT,)
OPEN_M = 570  # 9:30
REC_END_M = 955  # 15:55: the last minute a row is recorded
ENTRY_FROM_M, ENTRY_TO_M = 585, 930  # 9:45-15:30 (an early close: 30 minutes before it)
FLAT_BEFORE = 5  # minutes before the close: every shadow trade out (15:55)
LOCK_MAX = 3.0  # seconds after a minute's close before it is locked without its last 5-second bar
DAY_STOP = -300.0
FWD_N = (5, 15, 30, 60)
HIT_WINDOW = 60  # minutes the hit_* and level_held_* look ahead
RANDOM_P = {"1m": 1 / 30, "5m": 1 / 6}  # the black box's random rows, per symbol per bar (about 2 an hour each)
CTRL_P = {"ctrl1": 1 / 24, "ctrl2": 1 / 30, "ctrl3": 1 / 24}  # the controls' entries, per symbol per bar
KEEP_1M = 5 * 390  # 1-minute bars kept per symbol (five sessions)
DETECT_1M, DETECT_5M = 780, 390  # bars the detector reads (two sessions of minutes, five of 5-minute bars)
STK_COMM, STK_MIN, STK_SLIP, STK_TICK = 0.0035, 0.35, 0.01, 0.01
MNQ_MULT, MNQ_TICK, MNQ_COMM = 2.0, 0.25, 0.62
STK_USD = 10000.0

ARMS = {
    "arm1": {"name": "5m With-Trend Confluence", "ctrl": "ctrl1", "syms": STOCKS, "max_open": 3},
    "arm2": {"name": "1m Strict MNQ", "ctrl": "ctrl2", "syms": (FUT,), "max_open": 1},
    "arm3": {"name": "5m Passive Limit Retest", "ctrl": "ctrl3", "syms": STOCKS, "max_open": 3},
    "ctrl1": {"name": "random (arm1)", "arm": "arm1", "syms": STOCKS, "max_open": 3},
    "ctrl2": {"name": "random (arm2)", "arm": "arm2", "syms": (FUT,), "max_open": 1},
    "ctrl3": {"name": "random (arm3)", "arm": "arm3", "syms": STOCKS, "max_open": 3},
}
A1 = {"conf_pct": 0.20, "chase_pct": 0.45, "tp_pct": 1.0, "hold": 90}
A2 = {"chase_pts": 30.0, "tp_pts": 37.5, "stop_min": 10.0, "stop_max": 50.0, "hold": 20, "preset": "strict"}
A3 = {"limit_tol": 0.25, "valid": 600, "tp_pct": 1.0, "hold": 90}

SCHEMA = (
    """CREATE TABLE IF NOT EXISTS radar_discovery (signal_id TEXT PRIMARY KEY, record_type TEXT, symbol TEXT, tf TEXT,
    side TEXT, preset TEXT, is_strict INTEGER, pattern TEXT, bar_close_ts REAL, lock_ts REAL, lock_delay_sec REAL,
    day INTEGER, feats TEXT, fwd TEXT, fwd_done INTEGER DEFAULT 0)""",
    """CREATE TABLE IF NOT EXISTS radar_shadow (id TEXT PRIMARY KEY, book TEXT, symbol TEXT, side TEXT, day INTEGER,
    status TEXT, opened REAL, closed REAL, net REAL, gross REAL, cost REAL, pnl_2x REAL, data TEXT)""",
    "CREATE INDEX IF NOT EXISTS radar_discovery_close ON radar_discovery (bar_close_ts)",
    "CREATE INDEX IF NOT EXISTS radar_discovery_fwd ON radar_discovery (fwd_done)",
    "CREATE INDEX IF NOT EXISTS radar_shadow_book ON radar_shadow (book, status)",
    "CREATE TABLE IF NOT EXISTS radar_discovery_meta (k TEXT PRIMARY KEY, v TEXT)",
)


# ---------- time ----------
def et(ts):
    return dt.datetime.fromtimestamp(ts, ET)


def minute_et(ts):
    d = et(ts)
    return d.hour * 60 + d.minute


def day_of(ts):
    """The session (New York date) of ts: the same for a whole hour (New York's offsets are whole hours), kept."""
    return _day_hour(int(ts) // 3600)


@functools.lru_cache(maxsize=50000)
def _day_hour(h):
    return fcd.session_of(h * 3600)


def close_m(ts):
    """The session's close (minutes from midnight New York): 16:00, or the early close."""
    try:
        from .marketdays import close_hm
        h, m = close_hm(et(ts).date())
        return h * 60 + m
    except Exception:
        return 960


def trading_day(ts):
    """A New York stock-market trading day (CME trades MNQ on some holidays: the black box doesn't)."""
    try:
        from .marketdays import is_trading_day
        return is_trading_day(et(ts).date())
    except Exception:
        return et(ts).weekday() < 5


def rth_minute(ts):
    return OPEN_M <= minute_et(ts) < close_m(ts) and trading_day(ts)


# ---------- the arithmetic of bars (pure) ----------
def upto(b1, close_ts):
    """The 1-minute bars closed by close_ts (b1 sorted by start)."""
    return b1[:bisect.bisect_right([b[0] for b in b1], close_ts - 60)] if b1 and b1[-1][0] + 60 > close_ts else b1


def agg(b1, k, close_ts=None):
    """1-minute bars into complete k-minute bars on the clock's k-minute marks (9:30 is one), closed by close_ts."""
    out, cur = [], None
    for b in b1:
        m = minute_et(b[0])
        start = int(b[0]) - (m % k) * 60
        if cur and cur[0] == start:
            cur = [start, cur[1], max(cur[2], b[2]), min(cur[3], b[3]), b[4], cur[5] + (b[5] or 0)]
        else:
            if cur:
                out.append(tuple(cur))
            cur = [start, b[1], b[2], b[3], b[4], b[5] or 0]
    if cur:
        out.append(tuple(cur))
    lim = close_ts if close_ts is not None else (b1[-1][0] + 60 if b1 else 0)
    return [b for b in out if b[0] + k * 60 <= lim]


def ema_pair(vals, n=20):
    """(the EMA before the last value, the EMA through it): SMA-seeded; (None, None) without n values."""
    if len(vals) < n:
        return None, None
    k = 2.0 / (n + 1)
    e, prev = sum(vals[:n]) / n, None
    for v in vals[n:]:
        prev, e = e, v * k + e * (1 - k)
    return prev, e


def atr(bars, n=14):
    """Wilder's ATR through the last bar (None without n+1 bars)."""
    bars = bars[-(n * 12):]
    if len(bars) < n + 1:
        return None
    trs = [max(b[2] - b[3], abs(b[2] - p[4]), abs(b[3] - p[4])) for p, b in zip(bars, bars[1:])]
    a = sum(trs[:n]) / n
    for r in trs[n:]:
        a = (a * (n - 1) + r) / n
    return a


def vwap(bars):
    pv = sum((b[2] + b[3] + b[4]) / 3.0 * (b[5] or 0) for b in bars)
    vv = sum((b[5] or 0) for b in bars)
    return pv / vv if vv > 0 else (bars[-1][4] if bars else None)


def ret(b1, minutes):
    """The return over the last `minutes` of 1-minute closes (None without them)."""
    if len(b1) <= minutes:
        return None
    a, b = b1[-1 - minutes][4], b1[-1][4]
    return (b / a - 1) * 100 if a else None


def sessions(b1):
    """{day: [bars]} in order."""
    out = {}
    for b in b1:
        out.setdefault(day_of(b[0]), []).append(b)
    return out


def pct(a, b):
    return None if a is None or b in (None, 0) else (a - b) / b * 100


def ctx_of(b1, close_ts):
    """A context symbol's (QQQ, SPY) state from its bars closed by close_ts."""
    b = upto(b1 or [], close_ts)
    if not b:
        return {}
    day, i = day_of(close_ts - 60), len(b)
    while i > 0 and day_of(b[i - 1][0]) == day:
        i -= 1
    today = b[i:]
    vw = vwap(today) if today else None
    lows, highs = [x[3] for x in b[-5:]], [x[2] for x in b[-5:]]
    return {"above_vwap": (b[-1][4] > vw) if vw else None, "ret_1m": ret(b, 1), "ret_5m": ret(b, 5),
            "ret_15m": ret(b, 15), "making_5m_low": len(lows) == 5 and b[-1][3] <= min(lows),
            "making_5m_high": len(highs) == 5 and b[-1][2] >= max(highs)}


def stk_comm(qty):
    return max(STK_MIN, STK_COMM * qty) if qty > 0 else 0.0


def est_rt_cost(fut, bid, ask):
    if bid is None or ask is None or ask <= 0:
        return None
    if fut:
        return round(2 * MNQ_COMM + (ask - bid) * MNQ_MULT, 2)
    q = int(STK_USD / ask)
    return round(2 * stk_comm(q) + (ask - bid) * q, 2)


def snapshot(sym, tf, b1, close_ts, side, level, tol, quote, ctx, lock_ts):
    """The black box's row for a mark (or a random row) on `sym`'s `tf` bar closing at close_ts: everything from bars
    closed by close_ts (causal), and IBKR's quote at lock_ts. b1: the symbol's regular-session 1-minute bars."""
    fut = sym == FUT
    k = 5 if tf == "5m" else 1
    b = upto(b1, close_ts)
    b5, b15 = agg(b, 5, close_ts), agg(b, 15, close_ts)
    btf = b5 if k == 5 else b
    bar = btf[-1] if btf else None
    S = sessions(b)
    day = day_of(close_ts - 60)
    today = S.get(day, [])
    prev_days = [d for d in S if d < day]
    prev = S[prev_days[-1]] if prev_days else []
    a = atr(btf)
    close = bar[4] if bar else None
    vw = vwap(today) if today else None
    _, e1 = ema_pair([x[4] for x in b[-400:]])
    p5, e5 = ema_pair([x[4] for x in b5[-200:]])
    _, e15 = ema_pair([x[4] for x in b15[-200:]])
    vols = [x[5] for x in btf[-21:-1]]
    q = quote or {}
    bid, ask, bs, az = q.get("bid"), q.get("ask"), q.get("bid_size"), q.get("ask_size")
    mid = (bid + ask) / 2 if bid and ask else None
    rng = (bar[2] - bar[3]) if bar else 0
    if bar and rng > 0:
        wick = ((min(bar[1], bar[4]) - bar[3]) if side == "floor" else (bar[2] - max(bar[1], bar[4]))) / rng
        cpos = (bar[4] - bar[3]) / rng
    else:
        wick = cpos = None
    orb = [x for x in today if minute_et(x[0]) < OPEN_M + 15]
    have_or = bool(orb) and minute_et(close_ts - 60) + 1 >= OPEN_M + 15  # (the first 15 minutes over by close_ts)
    keys = {"vwap": vw, "ema20_5m": e5, "day_low": min(x[3] for x in today) if today else None,
            "day_high": max(x[2] for x in today) if today else None,
            "orh_15m": max(x[2] for x in orb) if have_or else None, "orl_15m": min(x[3] for x in orb) if have_or else None,
            "prev_day_high": max(x[2] for x in prev) if prev else None,
            "prev_day_low": min(x[3] for x in prev) if prev else None, "prev_day_close": prev[-1][4] if prev else None}
    unit = 100.0 if fut else 1.0
    rnd = round(level / unit) * unit if level else None
    f = {"symbol": sym, "tf": tf, "side": side, "bar_close_ts": close_ts, "lock_ts": lock_ts,
         "lock_delay_sec": round(lock_ts - close_ts, 3) if lock_ts else None,
         # 2. the quote at the lock
         "bid": bid, "ask": ask, "bid_size": bs, "ask_size": az,
         "book_imbalance": round((bs - az) / (bs + az), 4) if bs is not None and az is not None and (bs + az) > 0 else None,
         "spread_bps": round((ask - bid) / mid * 1e4, 2) if mid else None, "est_rt_cost_usd": est_rt_cost(fut, bid, ask),
         # 3. the bar and the level
         "level_px": level, "tol": tol, "bar_open": bar[1] if bar else None, "bar_high": bar[2] if bar else None,
         "bar_low": bar[3] if bar else None, "bar_close": close,
         "wick_ratio": round(wick, 4) if wick is not None else None,
         "close_pos_in_bar": round(cpos, 4) if cpos is not None else None,
         "vol_ratio_20": round(bar[5] / (sum(vols) / len(vols)), 3) if bar and len(vols) == 20 and sum(vols) > 0 else None,
         "chase_dist_pct": (round((ask - level) / level * 100, 4) if side == "floor" and ask and level else
                            round((level - bid) / level * 100, 4) if side == "ceiling" and bid and level else None),
         # 4. the trend around it
         "vwap": vw, "above_vwap": (close > vw) if close is not None and vw else None,
         "dist_vwap_atr": round((close - vw) / a, 3) if close is not None and vw and a else None,
         "above_ema20_1m": (close > e1) if close is not None and e1 else None,
         "above_ema20_5m": (close > e5) if close is not None and e5 else None,
         "above_ema20_15m": (close > e15) if close is not None and e15 else None,
         "ema20_5m": e5, "ema20_slope_5m": round((e5 / p5 - 1) * 100, 5) if e5 and p5 else None,
         "ret_5m": ret(b, 5), "ret_15m": ret(b, 15),
         "atr14": a, "atr14_pct": round(a / close * 100, 4) if a and close else None,
         "minutes_since_open": (minute_et(close_ts - 60) + 1 - OPEN_M) if today else None,
         "round_level": rnd, "contract": None}
    for name, x in list(keys.items()) + [("round", rnd)]:
        f[f"d_{name}_pct"] = round(pct(level, x), 4) if x and level else None
        f[f"d_{name}_atr"] = round((level - x) / a, 3) if x and level and a else None
        if name != "round":
            f[name] = x
    for name, c in (("qqq", (ctx or {}).get("QQQ") or {}), ("spy", (ctx or {}).get("SPY") or {})):
        for key in (("above_vwap", "ret_1m", "ret_5m", "ret_15m", "making_5m_low", "making_5m_high") if name == "qqq"
                    else ("above_vwap", "ret_5m")):
            f[f"{name}_{key}"] = c.get(key)
    return f


def forward(side, entry, level, tol, close_ts, after):
    """What happened after a row: the 1-minute bars after its bar (start >= close_ts). From the entry (the ask at the
    lock for a floor, the bid for a ceiling): mfe/mae over 5/15/30/60 minutes (percent, both positive numbers), whether
    +0.3% came before -0.3%, +0.5% / +1.0% before the stop (the level past its tolerance), and whether the level held 15
    and 30 minutes. In one bar both: the adverse one counted. None where the bars don't reach."""
    if not entry or not after:
        return {}
    s = 1 if side == "floor" else -1
    out = {}
    for n in FWD_N:
        win = [b for b in after if b[0] < close_ts + n * 60]
        if len(win) < n:  # (a window the session's end or a gap cut short: unknown, never a short one passed as whole)
            out[f"mfe_{n}m"] = out[f"mae_{n}m"] = None
            continue
        hi, lo = max(b[2] for b in win), min(b[3] for b in win)
        fav, adv = ((hi - entry), (entry - lo)) if s > 0 else ((entry - lo), (hi - entry))
        out[f"mfe_{n}m"], out[f"mae_{n}m"] = round(fav / entry * 100, 4), round(adv / entry * 100, 4)
    win = [b for b in after if b[0] < close_ts + HIT_WINDOW * 60]
    stop = (level - s * tol) if level is not None and tol is not None else None

    def first(up, down):
        for b in win:
            u = (b[2] >= up) if s > 0 else (b[3] <= up)
            d = (b[3] <= down) if s > 0 else (b[2] >= down)
            if d:
                return False
            if u:
                return True
        return None
    out["hit_03_before_neg03"] = first(entry * (1 + s * 0.003), entry * (1 - s * 0.003))
    out["hit_05_before_stop"] = first(entry * (1 + s * 0.005), stop) if stop is not None else None
    out["hit_10_before_stop"] = first(entry * (1 + s * 0.010), stop) if stop is not None else None
    for n in (15, 30):
        w = [b for b in after if b[0] < close_ts + n * 60]
        broke = any((b[3] < stop) if s > 0 else (b[2] > stop) for b in w) if stop is not None else None
        # (broken is known at once; held only over the whole window)
        out[f"level_held_{n}m"] = None if stop is None else False if broke else (True if len(w) >= n else None)
    out["fwd_minutes"] = len(win)
    out["fwd_complete"] = len(win) >= HIT_WINDOW
    return out


# ---------- the shadow books (pure: fed bars, quotes and marks; they never send anything) ----------
QUOTE_FRESH = 10.0  # seconds: an entry needs IBKR's quote from no longer ago
QUOTE_LIVE = 5.0  # seconds: a row's bid/ask are IBKR's quote at the lock only if no older than this (else blank)


def fresh(quote, now):
    """A live two-sided quote, not crossed, its last tick at most QUOTE_FRESH seconds before now."""
    q = quote or {}
    bid, ask, at = q.get("bid"), q.get("ask"), q.get("at")
    return bool(bid and ask and ask >= bid and at is not None and now - at <= QUOTE_FRESH)


def trade_costs(t):
    """A closed shadow trade's money: net (at the fills, less commission and slippage), gross (mid to mid: before any
    cost), cost = gross - net, pnl_2x = gross - 2 cost."""
    s = 1 if t["side"] == "long" else -1
    q, m = t["qty"], t["mult"]
    fills = (t["exit"] - t["entry"]) * s * q * m
    if t["fut"]:
        comm = 2 * MNQ_COMM * q
        slip = MNQ_TICK * MNQ_MULT * q * (1 if t.get("exit_market") else 0)
    else:
        comm = stk_comm(q) * 2
        slip = STK_SLIP * q * ((1 if t.get("entry_market") else 0) + (1 if t.get("exit_market") else 0))
    net = fills - comm - slip
    gross = (t["exit_mid"] - t["entry_mid"]) * s * q * m
    cost = gross - net
    return {"net": round(net, 2), "gross": round(gross, 2), "cost": round(cost, 2), "pnl_2x": round(gross - 2 * cost, 2),
            "commission": round(comm, 2), "slippage": round(slip, 2)}


class Books:
    """The six shadow books (three arms, three controls): entries, exits, the day's stop, the early stop."""

    def __init__(self, rng=None, save=None, A2_preset=None):
        self.rng = rng or random.Random()
        self.save = save or (lambda t: None)
        self.trades = {}  # id -> trade (open or pending)
        self.day_net = {}  # (book, day) -> net closed
        self.stopped = {}  # book -> why (the early stop)
        self.n = 0
        self.a2_preset = A2_preset or A2["preset"]

    # ---- the state ----
    def open_in(self, book):
        return [t for t in self.trades.values() if t["book"] == book]

    def can_enter(self, book, sym, now):
        m = minute_et(now)
        if book in self.stopped or not trading_day(now):
            return False
        if not (ENTRY_FROM_M <= m < min(ENTRY_TO_M, close_m(now) - 30)):
            return False
        if self.day_net.get((book, day_of(now)), 0.0) <= DAY_STOP:
            return False
        mine = self.open_in(book)
        return len(mine) < ARMS[book]["max_open"] and not any(t["symbol"] == sym for t in mine)

    def _new(self, book, sym, side, now, **kw):
        self.n += 1
        fut = sym == FUT
        t = {"id": f"{book}-{sym}-{int(now)}-{self.n}", "book": book, "symbol": sym, "side": side, "fut": fut,
             "mult": MNQ_MULT if fut else 1.0, "day": day_of(now), "created": now, "status": "open"}
        t.update(kw)
        return t

    def _enter(self, t, entry, entry_mid, now, market):
        t["entry"], t["entry_mid"], t["opened"], t["entry_market"] = entry, entry_mid, now, market
        if t["fut"]:
            t["qty"] = 1
        else:
            t["qty"] = int(STK_USD / entry) if entry > 0 else 0
        return t["qty"] > 0

    # ---- entries ----
    def on_mark(self, sym, tf, rec, quote, now, sig):
        """A mark the black box just locked (rec: its snapshot; sig: the detector's mark, with its preset flags)."""
        level, tol = rec["level_px"], rec["tol"]
        # (arm2's trailing: a Strict 1m mark that improves an open MNQ trade's stop moves it there, for arm and control)
        if sym == FUT and tf == "1m" and sig.get(self.a2_preset):
            for t in list(self.trades.values()):
                if t["symbol"] == FUT and t["status"] == "open" and t["book"] in ("arm2", "ctrl2"):
                    if t["side"] == "long" and rec["side"] == "floor" and level - tol > t["stop"]:
                        t.setdefault("trail", []).append([now, t["stop"], level - tol])
                        t["stop"] = level - tol
                        self.save(t)
                    elif t["side"] == "short" and rec["side"] == "ceiling" and level + tol < t["stop"]:
                        t.setdefault("trail", []).append([now, t["stop"], level + tol])
                        t["stop"] = level + tol
                        self.save(t)
        if not fresh(quote, now):
            return []
        bid, ask = quote["bid"], quote["ask"]
        mid, made = (bid + ask) / 2, []
        if tf == "5m" and sym in STOCKS and rec["side"] == "floor" and sig.get("balanced"):
            # arm1: with the trend, at a level that matters, not chased
            conf = [abs(rec.get(f"d_{k}_pct")) for k in ("vwap", "ema20_5m", "orh_15m", "orl_15m", "prev_day_high",
                                                          "prev_day_low", "prev_day_close")
                    if rec.get(f"d_{k}_pct") is not None]
            ok1 = (rec.get("above_vwap") is True and (rec.get("ema20_slope_5m") or 0) > 0
                   and rec.get("above_ema20_15m") is True and rec.get("qqq_making_5m_low") is False
                   and conf and min(conf) <= A1["conf_pct"] and rec.get("chase_dist_pct") is not None
                   and rec["chase_dist_pct"] <= A1["chase_pct"])
            if ok1 and self.can_enter("arm1", sym, now) and level - tol < bid:
                t = self._new("arm1", sym, "long", now, signal_id=rec.get("signal_id"), level=level, tol=tol,
                              stop=level - tol, hold=A1["hold"] * 60)
                if self._enter(t, ask, mid, now, True):
                    t["target"] = ask * (1 + A1["tp_pct"] / 100)
                    made.append(self._keep(t))
            # arm3: a limit resting a little over the level for two 5-minute bars
            if rec.get("above_vwap") is True and self.can_enter("arm3", sym, now):
                made.append(self._limit("arm3", sym, level, tol, bid, ask, mid, now, rec.get("signal_id")))
        ld = rec.get("lock_delay_sec")
        if tf == "1m" and sym == FUT and sig.get(self.a2_preset) and ld is not None and ld < LOCK_MAX:
            long_ = rec["side"] == "floor" and rec.get("above_vwap") is True and rec.get("above_ema20_5m") is True
            short = rec["side"] == "ceiling" and rec.get("above_vwap") is False and rec.get("above_ema20_5m") is False
            if (long_ or short) and self.can_enter("arm2", sym, now):
                side = "long" if long_ else "short"
                entry = ask if long_ else bid
                if abs(entry - level) <= A2["chase_pts"]:
                    made.append(self._mnq(("arm2"), side, entry, mid, level, tol, now, rec.get("signal_id")))
        return [t for t in made if t]

    def _limit(self, book, sym, level, tol, bid, ask, mid, now, signal_id):
        """arm3's (and ctrl3's) passive buy limit at level + 0.25 tol for two 5-minute bars. Already at or over the ask:
        no passive order at all, it would fill at once: entered at the ask (a market order, its spread and cent)."""
        lim = round(level + A3["limit_tol"] * tol, 2)
        if not level - tol < lim:
            return None
        if ask <= lim:
            if level - tol >= bid:
                return None
            t = self._new(book, sym, "long", now, signal_id=signal_id, level=level, tol=tol, stop=level - tol,
                          hold=A3["hold"] * 60, limit=lim, marketable=True)
            if not self._enter(t, ask, mid, now, True):
                return None
            t["target"] = ask * (1 + A3["tp_pct"] / 100)
            return self._keep(t)
        t = self._new(book, sym, "long", now, signal_id=signal_id, level=level, tol=tol, stop=level - tol,
                      hold=A3["hold"] * 60, limit=lim, limit_until=now + A3["valid"], status="pending")
        return self._keep(t)

    def _mnq(self, book, side, entry, mid, level, tol, now, signal_id):
        s = 1 if side == "long" else -1
        structural = level - s * tol
        d = min(A2["stop_max"], max(A2["stop_min"], (entry - structural) * s))
        t = self._new(book, FUT, side, now, signal_id=signal_id, level=level, tol=tol, hold=A2["hold"] * 60,
                      stop=entry - s * d, stop_structural=structural)
        self._enter(t, entry, mid, now, True)
        t["target"] = entry + s * A2["tp_pts"]
        return self._keep(t)

    def on_bar_close(self, sym, tf, b1, close_ts, quote, now):
        """The random controls: at a closed bar, now and then, an entry with the same rules and no mark. Their level:
        the lowest low (highest high) of the last two bars, its tolerance the preset's share of the ATR."""
        if not fresh(quote, now):
            return []
        bid, ask = quote["bid"], quote["ask"]
        mid, made = (bid + ask) / 2, []
        if tf == "5m" and sym in STOCKS:
            b5 = agg(upto(b1, close_ts), 5, close_ts)
            if len(b5) >= 16:
                a = atr(b5)
                level, tol = min(b5[-1][3], b5[-2][3]), max(fcd.MIN_TOL, fcd.PRESETS["balanced"]["tol_mult"] * (a or 0))
                if self.rng.random() < CTRL_P["ctrl1"] and self.can_enter("ctrl1", sym, now) and level - tol < bid:
                    t = self._new("ctrl1", sym, "long", now, level=level, tol=tol, stop=level - tol, hold=A1["hold"] * 60)
                    if self._enter(t, ask, mid, now, True):
                        t["target"] = ask * (1 + A1["tp_pct"] / 100)
                        made.append(self._keep(t))
                if self.rng.random() < CTRL_P["ctrl3"] and self.can_enter("ctrl3", sym, now):
                    made.append(self._limit("ctrl3", sym, level, tol, bid, ask, mid, now, None))
        if tf == "1m" and sym == FUT:
            b = upto(b1, close_ts)
            if len(b) >= 16 and self.rng.random() < CTRL_P["ctrl2"] and self.can_enter("ctrl2", sym, now):
                a = atr(b)
                tol = max(fcd.MIN_TOL, fcd.PRESETS["strict"]["tol_mult"] * (a or 0))
                side = "long" if self.rng.random() < 0.5 else "short"
                level = min(b[-1][3], b[-2][3]) if side == "long" else max(b[-1][2], b[-2][2])
                made.append(self._mnq("ctrl2", side, ask if side == "long" else bid, mid, level, tol, now, None))
        return [t for t in made if t]

    def _keep(self, t):
        self.trades[t["id"]] = t
        self.save(t)
        return t

    # ---- exits ----
    def on_5s(self, sym, bar, quote, now):
        """A 5-second bar (ts, o, h, l, c, v) of `sym`: the pending limits filled or expired, the stops and targets hit,
        the time exits taken (at the live bid for a long, the ask for a short)."""
        out = []
        for t in list(self.trades.values()):
            if t["symbol"] != sym or bar[0] < (t.get("opened") or t["created"]):
                continue  # (only bars wholly after the entry (the order) count: none of their prices came before it)
            if t["status"] == "pending":
                if bar[0] >= t["limit_until"]:
                    t["status"] = "unfilled"
                    t["closed"] = t["limit_until"]
                    self._done(t, keep_open=True)
                    out.append(t)
                    continue
                if bar[3] < t["limit"] - STK_TICK / 2:  # (traded through by a tick: a touch alone may leave it unfilled)
                    t["status"] = "open"
                    self._enter(t, t["limit"], t["limit"], bar[0] + 5, False)
                    t["target"] = t["limit"] * (1 + A3["tp_pct"] / 100)
                    self.save(t)
                else:
                    continue
            if t["status"] != "open":
                continue
            s = 1 if t["side"] == "long" else -1
            tick = MNQ_TICK if t["fut"] else STK_TICK
            hit_stop = (bar[3] <= t["stop"]) if s > 0 else (bar[2] >= t["stop"])
            hit_tp = (bar[2] > t["target"] + tick / 2) if s > 0 else (bar[3] < t["target"] - tick / 2)
            if hit_stop:
                # (a stop is a market order: filled at the stop (or the bar's open past it) less half the live spread)
                mid = min(t["stop"], bar[1]) if s > 0 else max(t["stop"], bar[1])
                q = quote or {}
                half = (q["ask"] - q["bid"]) / 2 if q.get("bid") and q.get("ask") and q["ask"] >= q["bid"] else 0.0
                out.append(self._close(t, mid - s * half, mid, now, "stop", True))
            elif hit_tp:
                out.append(self._close(t, t["target"], t["target"], now, "target", False))
            elif now - t["opened"] >= t["hold"]:
                out.append(self._at_market(t, quote, bar, now, "time"))
        return out

    def flat_all(self, quotes, now, why="flat", lasts=None, only=None):
        """The session's end (15:55): every open trade out at the live price (no live quote: the last minute's close,
        `lasts`); every pending limit expired. only: just these trades (an earlier day's, found open)."""
        out = []
        for t in list(only if only is not None else self.trades.values()):
            if t["status"] == "pending":
                t["status"], t["closed"] = "unfilled", now
                self._done(t, keep_open=True)
                out.append(t)
            elif t["status"] == "open":
                q = (quotes or {}).get(t["symbol"])
                last = (lasts or {}).get(t["symbol"])
                if not fresh(q, now):
                    q = None
                if q is None and last is None:
                    t.update(status="void", closed=now, note="no price at the session's end")
                    self._done(t)
                    out.append(t)
                    continue
                out.append(self._at_market(t, q, (0, 0, 0, 0, last) if last is not None else None, now, why))
        return out

    def _at_market(self, t, quote, bar, now, why):
        bid, ask = (quote or {}).get("bid"), (quote or {}).get("ask")
        if bid and ask and ask >= bid:
            px, mid = (bid if t["side"] == "long" else ask), (bid + ask) / 2
        else:  # (no live quote: the last trade, no spread known)
            px = mid = (bar[4] if bar else t["entry_mid"])
        return self._close(t, px, mid, now, why, True)

    def _close(self, t, px, mid, now, why, market):
        # (the slippage is counted as a cost, not in the price: trade_costs)
        t.update(status="closed", closed=now, exit_kind=why, exit_market=market, exit_mid=mid, exit=px)
        t.update(trade_costs(t))
        self.day_net[(t["book"], t["day"])] = self.day_net.get((t["book"], t["day"]), 0.0) + t["net"]
        self._done(t)
        return t

    def _done(self, t, keep_open=False):
        self.trades.pop(t["id"], None)
        self.save(t)

    def early_stop(self, book, nets):
        """(the spec's early stop) after 150 trades, an expectancy under -$5 with t <= -2: the book takes no more."""
        st = stats(nets)
        if st["n"] >= 150 and st["mean"] < -5 and st["t"] is not None and st["t"] <= -2:
            self.stopped[book] = f"early stop at {st['n']} trades: {st['mean']:.2f} a trade, t {st['t']:.2f}"
        return self.stopped.get(book)


# ---------- the verdict (pure) ----------
def stats(xs):
    xs = [x for x in xs if x is not None]
    n = len(xs)
    if n == 0:
        return {"n": 0, "mean": None, "sd": None, "t": None}
    m = sum(xs) / n
    sd = statistics.stdev(xs) if n > 1 else None
    return {"n": n, "mean": round(m, 3), "sd": round(sd, 3) if sd else sd,
            "t": round(m / (sd / math.sqrt(n)), 3) if sd else None}


def welch(a, b):
    a, b = [x for x in a if x is not None], [x for x in b if x is not None]
    if len(a) < 2 or len(b) < 2:
        return None, None
    ma, mb = sum(a) / len(a), sum(b) / len(b)
    va, vb = statistics.variance(a), statistics.variance(b)
    se = math.sqrt(va / len(a) + vb / len(b))
    return round(ma - mb, 3), (round((ma - mb) / se, 3) if se else None)


def verdict(trades, book):
    """The pre-set rules (the owner & advisor's, 14-15.12.2026) for one arm against its control: n >= 300 over >= 20
    days, net >= +$5 (t >= 2), beats the control by >= $5 before costs (t >= 2), positive at double costs, max drawdown
    under $1,500, no day under -$400, positive in 2 of 3 thirds, no day or symbol over 40% of the profit."""
    mine = sorted([t for t in trades if t["book"] == book and t["status"] == "closed"], key=lambda t: t["closed"])
    ctrl = [t for t in trades if t["book"] == ARMS[book]["ctrl"] and t["status"] == "closed"]
    nets = [t["net"] for t in mine]
    st, st2 = stats(nets), stats([t["pnl_2x"] for t in mine])
    diff, tdiff = welch([t["gross"] for t in mine], [t["gross"] for t in ctrl])
    eq = peak = dd = 0.0
    for x in nets:
        eq += x
        peak = max(peak, eq)
        dd = max(dd, peak - eq)
    by_day, by_sym = {}, {}
    for t in mine:
        by_day[t["day"]] = by_day.get(t["day"], 0.0) + t["net"]
        by_sym[t["symbol"]] = by_sym.get(t["symbol"], 0.0) + t["net"]
    days = sorted(by_day)
    thirds = []
    if len(days) >= 3:
        k = len(days)
        for i in range(3):
            part = days[i * k // 3:(i + 1) * k // 3]
            thirds.append(round(sum(by_day[d] for d in part), 2))
    total = sum(nets)
    share = (max(max(by_day.values()), max(by_sym.values())) / total) if total > 0 and by_day else None
    checks = {"n>=300": st["n"] >= 300, "days>=20": len(days) >= 20,
              "net>=5,t>=2": bool(st["mean"] is not None and st["mean"] >= 5 and (st["t"] or 0) >= 2),
              "beats_ctrl_5,t>=2": bool(diff is not None and diff >= 5 and (tdiff or 0) >= 2),
              "positive_2x_cost": bool(st2["mean"] is not None and st2["mean"] > 0),
              "maxdd<1500": dd < 1500, "no_day<-400": (min(by_day.values()) >= -400) if by_day else True,
              "2_of_3_thirds": sum(1 for x in thirds if x > 0) >= 2 if thirds else False,
              "no_day_or_symbol>40%": share is not None and share <= 0.40}
    return {"book": book, "name": ARMS[book]["name"], "trades": st["n"], "days": len(days), "net": st,
            "net_2x": st2, "gross_mean": stats([t["gross"] for t in mine])["mean"],
            "ctrl": {"book": ARMS[book]["ctrl"], "trades": len(ctrl), "gross_mean": stats([t["gross"] for t in ctrl])["mean"]},
            "vs_ctrl_gross": diff, "vs_ctrl_t": tdiff, "max_dd": round(dd, 2),
            "worst_day": round(min(by_day.values()), 2) if by_day else None, "thirds": thirds,
            "top_share": round(share, 3) if share is not None else None, "total_net": round(total, 2),
            "checks": checks, "pass": all(checks.values())}


# ---------- the export ----------
README = """# Radar discovery export ({day})

Shadow only: no order was ever sent. Built by Polybot's black box (polybot/discovery.py), the owner & advisor's spec
of 15.12.2026.

* radar_signals.csv: one row per mark the radar's detector locked (record_type radar) or random control row
  (record_type random_ctrl), 9:30-15:55 New York, on AAPL TSLA NVDA AMD META MU PLTR and MNQ's front contract, 1m and
  5m. Every feature column is computed from bars closed by bar_close_ts (causal); bid/ask/sizes are IBKR's live quote at
  lock_ts. The columns after fwd_ are measured afterwards (mfe/mae in percent from the ask at the lock for a floor, the
  bid for a ceiling; hit_* within 60 minutes; in one bar both: the adverse one).
* shadow_trades.csv: every shadow trade of arm1/arm2/arm3 and their random controls ctrl1/ctrl2/ctrl3, with net
  (fills less commission and slippage), gross (mid to mid, before costs), cost and pnl_2x (costs twice). arm3's limits
  that never filled are rows with status unfilled and their unfilled_mfe_30m.
* summary.json: the verdict of each arm against the pre-set rules, and the lock delays seen.
* split_features.py: after 20 trading days, the features split 12 discovery / 8 locked validation days.
"""

SPLIT = '''"""The black box's features, 12 discovery days / 8 locked validation days (the owner & advisor's spec, 15.12.2026).
Usage: python3 split_features.py radar_signals.csv
For each numeric feature: in the 12 discovery days, the radar rows split at the feature's median; the outcome
(hit_05_before_stop, then mfe_30m) compared above vs below; the 10 strongest then checked, unchanged, on the 8 later
days. Nothing is tuned on the validation days."""
import csv, statistics, sys
rows = [r for r in csv.DictReader(open(sys.argv[1])) if r["record_type"] == "radar"]
days = sorted({r["day"] for r in rows})
if len(days) < 20:
    print(f"only {len(days)} days: wait for 20"); sys.exit()
disc, val = set(days[:12]), set(days[12:20])
def num(x):
    try: return float(x)
    except Exception: return None
def outcome(r):
    h = r.get("hit_05_before_stop")
    return 1.0 if h == "True" else 0.0 if h == "False" else None
skip = {"bar_close_ts", "lock_ts", "day"}
feats = [k for k in rows[0] if k not in skip and not k.startswith(("mfe_", "mae_", "hit_", "level_held", "fwd_"))]
res = []
for k in feats:
    d = [(num(r[k]), outcome(r)) for r in rows if r["day"] in disc]
    d = [(x, y) for x, y in d if x is not None and y is not None]
    if len(d) < 60: continue
    med = statistics.median(x for x, _ in d)
    hi = [y for x, y in d if x > med]; lo = [y for x, y in d if x <= med]
    if len(hi) < 20 or len(lo) < 20: continue
    res.append((abs(sum(hi)/len(hi) - sum(lo)/len(lo)), k, med, sum(hi)/len(hi), sum(lo)/len(lo)))
res.sort(reverse=True)
print("feature, median, discovery above/below, validation above/below")
for gap, k, med, a, b in res[:10]:
    v = [(num(r[k]), outcome(r)) for r in rows if r["day"] in val]
    v = [(x, y) for x, y in v if x is not None and y is not None]
    va = [y for x, y in v if x > med]; vb = [y for x, y in v if x <= med]
    f = lambda xs: f"{sum(xs)/len(xs):.3f} (n={len(xs)})" if xs else "-"
    print(k, round(med, 5), f"{a:.3f}/{b:.3f}", f(va) + "/" + f(vb))
'''


def export_zip(signals, trades, summary, day):
    """radar-discovery-YYYYMMDD.zip: the rows, the trades, the verdicts, a README and the split script."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("radar_signals.csv", to_csv(signals))
        z.writestr("shadow_trades.csv", to_csv(trades))
        z.writestr("summary.json", json.dumps(summary, ensure_ascii=False, indent=1, default=str))
        z.writestr("README.md", README.format(day=day))
        z.writestr("split_features.py", SPLIT)
    return buf.getvalue()


def to_csv(rows):
    cols = []
    for r in rows:
        for k in r:
            if k not in cols:
                cols.append(k)
    out = io.StringIO()
    w = csv.DictWriter(out, fieldnames=cols, extrasaction="ignore")
    w.writeheader()
    for r in rows:
        w.writerow({k: (json.dumps(v) if isinstance(v, (list, dict)) else v) for k, v in r.items()})
    return out.getvalue()


# ---------- the live engine ----------
class Discovery:
    """The black box and the shadow books, live: IBKR's 5-second bars and quotes on a connection of its own (client id
    +3, data only: never the orders' connection, nor the radar's), the minutes built and locked here, the rows written."""

    CONNECT_RETRY = 30
    FOLLOW_EVERY = 3600
    KEYS = RECORD + CTX

    def __init__(self, atlas, make_gw=None, clock=time.time, rng=None):
        self.atlas, self.make_gw, self.clock = atlas, make_gw, clock
        self.rng = rng or random.Random()
        self.lock = threading.RLock()
        store = getattr(atlas, "store", None)
        self._x = store._x if store is not None else None
        self.path = getattr(store, "path", None)
        self.error = None
        self.b1 = {k: [] for k in self.KEYS}  # regular-session 1-minute bars, oldest first
        self.cur = {}  # key -> the minute being built [start, o, h, l, c, v, partial]
        self.quote = {}  # key -> IBKR's live quote
        self.local = {}  # key -> the contract (MNQH7)
        self.vscale = {}  # key -> the 5-second bars' volume unit against the 1-minute history's
        self.built = {}  # key -> the minutes built here (their volume rescaled once the unit is known)
        self.seeded = {}  # key -> the day its history was read
        self.reseed = {}  # key -> when its history is read once more (the start's gap)
        self.delays = []  # (key, lock delay) of the minutes locked
        self.pending = {}  # signal_id -> what the forward measure needs
        self.unfilled = {}  # trade id -> an arm3 limit that never filled, waiting for its 30 minutes
        self._own, self._connect_tried, self._followed_at = None, 0.0, 0.0
        self.books = Books(rng=self.rng, save=self._save_trade)
        self.last_rt = {}  # key -> when its last 5-second bar came (a silent subscription is asked again)
        self.renewed = {}  # key -> when it was asked again
        self.poll_err = {}
        self._cache = (0.0, None)
        self.broken = None
        try:  # (never in the way of the rest of the program: a failure here leaves the black box off, said)
            if self._x:
                for q in SCHEMA:
                    self._x(q)
            self._load()
        except Exception as e:
            self.broken = f"{type(e).__name__}: {e}"[:200]
            log.exception("Discovery: start")
        self.b2 = None
        try:  # (1.590: the B2 shadow card, b2shadow.py: its own failure never the black box's)
            from .b2shadow import B2Shadow
            self.b2 = B2Shadow(self)
        except Exception:
            log.exception("B2 shadow: start")

    # ---- settings ----
    def on(self):
        if self.broken:
            return False
        S = (getattr(self.atlas, "_get", lambda k: None)("discovery") or {})
        return S.get("on", True) is not False

    # ---- IBKR ----
    def _gw(self, now):
        from . import ibkr
        main = getattr(self.atlas, "ibkr", None)
        if main is None:
            return None
        if not isinstance(main, ibkr.IbGateway):
            return main if hasattr(main, "disc_poll") else None
        g = self._own
        if g is None or (g.host, g.port) != (main.host, main.port):
            if g is not None:
                threading.Thread(target=g.close, daemon=True, name="ibkr-discovery-close").start()
            g = self._own = (self.make_gw or ibkr.IbGateway)(main.host, main.port, client_id=ibkr.CLIENT_ID + 3)
            self._followed_at = 0.0
        if g.connected():
            return g
        if now - self._connect_tried < self.CONNECT_RETRY:
            return None
        self._connect_tried = now
        try:
            g.connect()
            self._followed_at, self.seeded, self.cur, self.reseed = 0.0, {}, {}, {}
            return g
        except Exception as e:
            self.error = clean(f"IBKR (discovery): {type(e).__name__}: {e}")
            return None

    def specs(self):
        return [(k, "FUT" if k == FUT else "STK", k, FUT_EXCH if k == FUT else "SMART") for k in self.KEYS]

    # ---- the loop ----
    def loop(self, stop):
        while not stop.is_set():
            busy = True
            try:
                if self.on():
                    with self.lock:
                        busy = self.tick()
            except Exception as e:
                self.error = clean(f"{type(e).__name__}: {e}")
                log.warning("Discovery: %s", e)
            stop.wait(0.5 if busy else 5)

    def tick(self, now=None):
        """One look: the 5-second bars and quotes since the last, the minutes they close locked and judged, the shadow
        trades managed. True while there is something to watch (the session), else the loop looks less often."""
        now = now or self.clock()
        d = et(now)
        session = trading_day(now) and OPEN_M - 10 <= d.hour * 60 + d.minute < close_m(now) + 5
        self._overdue(now)  # (before anything that needs IBKR: the session's end is kept even with it down)
        gw = self._gw(now)
        if gw is None:
            return session
        if rth_minute(now) and getattr(self, "_rth_day", None) != day_of(now):
            self._rth_day = day_of(now)  # (the silence counted from the open: nothing comes for a stock overnight)
            self.last_rt = {k: max(v, now) for k, v in self.last_rt.items()}
        silent = [k for k in self.local if session and rth_minute(now) and now - self.last_rt.get(k, now) > 30
                  and now - self.renewed.get(k, 0) > 120] + [k for k, e in self.poll_err.items()
                                                             if e and now - self.renewed.get(k, 0) > 120]
        if now - self._followed_at > self.FOLLOW_EVERY or silent:
            if silent:
                log.warning("Discovery: asking IBKR again for %s (silent or refused)", ",".join(sorted(set(silent))))
                for k in silent:
                    self.renewed[k] = now
                    self.last_rt[k] = now
            else:
                self._followed_at = now
            got = gw.disc_follow(self.specs(), today=d.date(), renew=tuple(sorted(set(silent))))
            for k, v in (got or {}).items():
                if v.get("local"):
                    if self.local.get(k) and self.local[k] != v["local"]:
                        self.b1[k], self.seeded[k] = [], None  # (a roll: the new contract's own minutes)
                    self.local[k] = v["local"]
            self.error = next((f"{k}: {v['error']}" for k, v in (got or {}).items() if v.get("error")), None)
        for k in self.KEYS:  # (one history a look: never long in front of the bars)
            if k in self.local and (self.seeded.get(k) != day_of(now) or now >= self.reseed.get(k, float("inf"))):
                self.reseed.pop(k, None)
                self._seed(gw, k, now)
                break
        got = gw.disc_poll() or {}
        closed = []
        for k, x in got.items():
            if x.get("q"):
                self.quote[k] = x["q"]
            self.poll_err[k] = x.get("error")
            if x.get("rt"):
                self.last_rt[k] = now
            elif k not in self.last_rt:
                self.last_rt[k] = now
            for bar in x.get("rt") or []:
                closed += [(k,) + c for c in self._add5(k, bar, now)]
                if k in RECORD:
                    self.books.on_5s(k, bar, self.quote.get(k), now)
        for k in list(self.cur):  # (a minute whose last 5 seconds never came: locked LOCK_MAX after its close)
            if now >= self.cur[k][0] + 60 + LOCK_MAX:
                c = self._close_minute(k, now)
                if c:
                    closed.append((k,) + c)
        closed.sort(key=lambda c: (c[0] in RECORD, c[1][0]))  # (QQQ and SPY first: the context of the others' locks)
        for k, bar, lock_ts in closed:
            self._on_minute(k, bar, lock_ts, now)
        self._forward(now)
        self._calibrate(gw, now)
        if self.b2 is not None:
            try:
                self.b2.tick(now, gw)
            except Exception as e:
                self.b2.error = clean(f"{type(e).__name__}: {e}")
                log.warning("B2 shadow: %s", e)
        return session

    @staticmethod
    def _flat_ts(t):
        """When the trade's session flattens (close - 5: 15:55, or 12:55 on an early close)."""
        d = et(t.get("opened") or t["created"])
        m = close_m(t.get("opened") or t["created"]) - FLAT_BEFORE
        return d.replace(hour=m // 60, minute=m % 60, second=0, microsecond=0).timestamp()

    def _end_price(self, t, flat_ts):
        """The trade's last 1-minute close before its flat, if that minute is no older than 3 minutes before it."""
        bars = [b for b in self.b1.get(t["symbol"]) or [] if b[0] < flat_ts and day_of(b[0]) == t["day"]]
        return bars[-1][4] if bars and bars[-1][0] >= flat_ts - 240 else None

    def _overdue(self, now):
        """The session's end, kept whatever IBKR does. From close-5 every trade out: before the close at IBKR's live quote
        (fresh), else at the last 1-minute close before close-5 (that minute itself, or at most 3 before it); never an
        after-hours quote, never a price from long before. No such price: waited for while the history may still
        bring it (after a start), then void (left out of the verdicts, never a made-up result)."""
        today = day_of(now)
        for t in list(self.books.trades.values()):
            flat_ts = self._flat_ts(t)
            if now < flat_ts and t["day"] == today:
                continue
            if t["status"] == "pending":
                self.books.flat_all(None, now, "flat", only=[t])
                continue
            q = self.quote.get(t["symbol"])
            live = q if (t["day"] == today and minute_et(now) < close_m(now) and fresh(q, now)) else None
            last = None if live else self._end_price(t, flat_ts)
            why = "flat" if t["day"] == today and now - flat_ts < 120 else "flat_late"
            if live or last is not None:
                self.books.flat_all({t["symbol"]: live} if live else None, now, why,
                                    {t["symbol"]: last} if last is not None else None, only=[t])
            elif (self.seeded.get(t["symbol"]) == today and now - flat_ts > 300) or now - flat_ts > 3600:
                self.books.flat_all(None, now, why, None, only=[t])  # (no price: void)

    def _seed(self, gw, k, now):
        try:
            bars = gw.disc_history(k, "5 D" if self.seeded.get(k) != day_of(now) else "1800 S")
        except Exception as e:
            log.warning("Discovery history %s: %s", k, e)
            self.seeded[k] = day_of(now)
            return
        by = {b[0]: b for b in self.b1[k]}
        mine = self.built.setdefault(k, set())
        for b in bars or []:
            if rth_minute(b[0]) and b[0] + 60 <= now - 1:  # (never the minute still being made)
                by[b[0]] = tuple(b)  # (IBKR's own minute over the one built here)
                mine.discard(b[0])
        self.b1[k] = [by[t] for t in sorted(by)][-KEEP_1M:]
        first = k not in self.reseed and self.seeded.get(k) != day_of(now)
        # (the minutes around a start are seen here only in part: IBKR's history read once more 3 minutes on fills them)
        self.seeded[k] = day_of(now)
        if first:
            self.reseed[k] = now + 180

    def _add5(self, k, bar, now):
        """A 5-second bar into its minute; the minutes it closes: [(bar, lock_ts)]."""
        out = []
        ts = int(bar[0])
        m0 = ts - ts % 60
        cur = self.cur.get(k)
        if cur and m0 > cur[0]:
            c = self._close_minute(k, now)
            if c:
                out.append(c)
            cur = None
        if cur and m0 < cur[0]:
            return out  # (late: its minute is gone)
        v = float(bar[5] or 0) * (self.vscale.get(k) or 1.0)
        if cur is None:
            self.cur[k] = [m0, bar[1], bar[2], bar[3], bar[4], v, ts % 60 != 0]
        else:
            cur[2], cur[3], cur[4], cur[5] = max(cur[2], bar[2]), min(cur[3], bar[3]), bar[4], cur[5] + v
        if ts % 60 == 55:  # (its last 5 seconds: the minute is whole)
            c = self._close_minute(k, now)
            if c:
                out.append(c)
        return out

    def _close_minute(self, k, now):
        cur = self.cur.pop(k, None)
        if cur is None:
            return None
        bar, partial = tuple(cur[:6]), cur[6]
        if partial or not rth_minute(bar[0]):
            return None  # (a minute seen only in part, the first after a start: the history's is taken instead)
        b = self.b1[k]
        if b and b[-1][0] >= bar[0]:
            if b[-1][0] == bar[0]:
                b[-1] = bar
            return None
        b.append(bar)
        if len(b) > KEEP_1M + 100:
            del b[:-KEEP_1M]
        self.built.setdefault(k, set()).add(bar[0])
        self.delays.append((k, round(now - (bar[0] + 60), 3), bar[0]))
        del self.delays[:-2000]
        return bar, now

    def _calibrate(self, gw, now):
        """The 5-second bars' volume against IBKR's 1-minute history (they may count in different units): once three
        minutes are built here, the history of those minutes read and the ratio taken to the nearest power of 10."""
        for k in self.KEYS:
            if self.vscale.get(k) or len(self.built.get(k) or ()) < 3 or now - getattr(self, "_cal_at", {}).get(k, 0) < 300:
                continue
            self.__dict__.setdefault("_cal_at", {})[k] = now
            try:
                hist = {b[0]: b for b in gw.disc_history(k, "1800 S")}
            except Exception as e:
                log.warning("Discovery calibrate %s: %s", k, e)
                return
            mine = {b[0]: b for b in self.b1[k] if b[0] in self.built[k]}
            pairs = [(hist[t][5], mine[t][5]) for t in mine if t in hist and hist[t][5] > 0 and mine[t][5] > 0]
            if len(pairs) < 2:
                return
            r = statistics.median(h / m for h, m in pairs)
            scale = 10 ** round(math.log10(r)) if r > 0 else 1.0
            self.vscale[k] = scale
            if self._x:
                self._x("INSERT OR REPLACE INTO radar_discovery_meta (k, v) VALUES (?, ?)", (f"vscale:{k}", json.dumps(scale)))
            self.b1[k] = [(b[0], b[1], b[2], b[3], b[4], b[5] * scale) if b[0] in self.built[k] else b for b in self.b1[k]]
            log.info("Discovery: %s volume unit x%g (median ratio %.3f over %d minutes)", k, scale, r, len(pairs))
            return

    # ---- a locked minute ----
    def _on_minute(self, k, bar, lock_ts, now):
        if k not in RECORD:
            return
        close_ts = bar[0] + 60
        m = minute_et(bar[0])
        if not (OPEN_M <= m and m + 1 <= min(REC_END_M, close_m(bar[0]) - FLAT_BEFORE)):
            return
        if now - close_ts > 30:
            return  # (an old minute caught up with: never judged with the quote of now)
        if not self.vscale.get(k):
            return  # (the volume's unit not known yet: the minutes built here and IBKR's history not comparable)
        b1 = self.b1[k]
        quote = self.quote.get(k)
        if getattr(self, "_ctx_at", None) != close_ts:  # (QQQ and SPY: once a minute, for every symbol)
            self._ctx_at, self._ctx = close_ts, {c: ctx_of(self.b1[c], close_ts) for c in CTX}
        ctx = self._ctx
        for tf in ["1m"] + (["5m"] if (m + 1) % 5 == 0 else []):
            n = 60 if tf == "1m" else 300
            bars = b1[-DETECT_1M:] if tf == "1m" else agg(b1[-DETECT_5M * 5:], 5, close_ts)
            if not bars or bars[-1][0] + n != close_ts:
                continue
            marks = {}
            sess = [day_of(x[0]) for x in bars]
            for preset in ("balanced", "strict"):
                for s in fcd.detect(bars, preset, session=sess):
                    if s["i"] == len(bars) - 1:
                        marks.setdefault(s["side"], {})[preset] = s
            for side, by in marks.items():
                s0 = by.get("balanced") or by["strict"]
                rec = self._record("radar", k, tf, side, s0["level"], s0["tol"], close_ts, lock_ts, quote, ctx,
                                   "balanced" if "balanced" in by else "strict", "strict" in by, s0["kind"].capitalize())
                self.books.on_mark(k, tf, rec, quote, now, {"balanced": "balanced" in by, "strict": "strict" in by})
            if self.rng.random() < RANDOM_P[tf] and len(bars) > 15:
                side = "floor" if self.rng.random() < 0.5 else "ceiling"
                a = atr(bars[:-1])
                tol = round(max(fcd.MIN_TOL, fcd.PRESETS["balanced"]["tol_mult"] * (a or 0)), 4)
                lvl = min(bars[-1][3], bars[-2][3]) if side == "floor" else max(bars[-1][2], bars[-2][2])
                self._record("random_ctrl", k, tf, side, lvl, tol, close_ts, lock_ts, quote, ctx, None, None, None)
            self.books.on_bar_close(k, tf, b1, close_ts, quote, now)

    def _record(self, kind, k, tf, side, level, tol, close_ts, lock_ts, quote, ctx, preset, strict, pattern):
        live = quote if quote and quote.get("at") is not None and lock_ts - quote["at"] <= QUOTE_LIVE else None
        rec = snapshot(k, tf, self.b1[k], close_ts, side, level, tol, live, ctx, lock_ts)
        sid = f"{k}-{tf}-{side}-{int(close_ts)}-{'r' if kind == 'radar' else 'c'}"
        rec.update(signal_id=sid, record_type=kind, preset=preset, is_strict=strict, pattern=pattern,
                   contract=self.local.get(k, k), vol_unit=self.vscale.get(k), day=day_of(close_ts - 60),
                   quote_age=round(lock_ts - quote["at"], 2) if quote and quote.get("at") else None)
        entry = rec["ask"] if side == "floor" else rec["bid"]
        self.pending[sid] = {"k": k, "side": side, "entry": entry, "level": level, "tol": tol, "close_ts": close_ts}
        if self._x:
            self._x("INSERT OR REPLACE INTO radar_discovery (signal_id, record_type, symbol, tf, side, preset, is_strict,"
                    " pattern, bar_close_ts, lock_ts, lock_delay_sec, day, feats, fwd, fwd_done) VALUES"
                    " (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, 0)",
                    (sid, kind, k, tf, side, preset, None if strict is None else int(strict), pattern, close_ts, lock_ts,
                     rec["lock_delay_sec"], rec["day"], json.dumps(rec, default=str)))
        return rec

    # ---- forward ----
    def _forward(self, now):
        if int(now) // 60 == getattr(self, "_fwd_min", None):
            return
        self._fwd_min = int(now) // 60
        for sid, p in list(self.pending.items()):
            if self.seeded.get(p["k"]) != day_of(now):
                continue  # (its history not read yet after a start: never measured from nothing)
            b = self.b1.get(p["k"]) or []
            last = b[-1][0] + 60 if b else 0
            over = day_of(now) != day_of(p["close_ts"] - 60) or minute_et(now) >= close_m(now)
            if last < p["close_ts"] + HIT_WINDOW * 60 and not over:
                continue
            after = [x for x in b if p["close_ts"] <= x[0] < p["close_ts"] + HIT_WINDOW * 60
                     and day_of(x[0]) == day_of(p["close_ts"] - 60)]
            fwd = forward(p["side"], p["entry"], p["level"], p["tol"], p["close_ts"], after)
            self.pending.pop(sid)
            if self._x:
                self._x("UPDATE radar_discovery SET fwd = ?, fwd_done = 1 WHERE signal_id = ?", (json.dumps(fwd), sid))
        for tid, t in list(self.unfilled.items()):
            if (now < t["created"] + 1800 and day_of(now) == t["day"]) or self.seeded.get(t["symbol"]) != day_of(now):
                continue
            b = [x for x in self.b1.get(t["symbol"]) or [] if t["created"] <= x[0] + 60 and x[0] < t["created"] + 1800]
            t["unfilled_mfe_30m"] = round((max(x[2] for x in b) - t["limit"]) / t["limit"] * 100, 4) if b else None
            self.unfilled.pop(tid)
            self._save_trade(t, final=True)

    # ---- the books' rows ----
    def _save_trade(self, t, final=False):
        if t.get("status") == "unfilled" and "unfilled_mfe_30m" not in t and not final:
            self.unfilled[t["id"]] = t
        if self._x:
            self._x("INSERT OR REPLACE INTO radar_shadow (id, book, symbol, side, day, status, opened, closed, net, gross,"
                    " cost, pnl_2x, data) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (t["id"], t["book"], t["symbol"], t["side"], t["day"], t["status"], t.get("opened"), t.get("closed"),
                     t.get("net"), t.get("gross"), t.get("cost"), t.get("pnl_2x"), json.dumps(t, default=str)))
        if t.get("status") == "closed":
            self._early(t["book"])  # (after the row: the trade just closed counted)

    def _early(self, book):
        if not self._x or not book.startswith("arm"):
            return
        nets = [r[0] for r in self._x("SELECT net FROM radar_shadow WHERE book = ? AND status = 'closed'", (book,))]
        self.books.early_stop(book, nets)

    def _load(self):
        """After a start: today's open and pending shadow trades taken up again (an earlier day's, never flattened,
        void); the rows still waiting for their forward measure; the day's results (the daily stop); the early stops."""
        if not self._x:
            return
        for k, v in self._x("SELECT k, v FROM radar_discovery_meta WHERE k LIKE 'vscale:%'"):
            self.vscale[k[7:]] = json.loads(v)
        today = day_of(self.clock())
        for (data,) in self._x("SELECT data FROM radar_shadow WHERE status IN ('open', 'pending')"):
            t = json.loads(data)
            if t["day"] == today:
                self.books.trades[t["id"]] = t
            else:
                t.update(status="void", note="the process was down at the session's end")
                self._save_trade(t)
        for (data,) in self._x("SELECT data FROM radar_shadow WHERE status = 'unfilled'"):
            t = json.loads(data)
            if "unfilled_mfe_30m" not in t:
                self.unfilled[t["id"]] = t
        for book, net in self._x("SELECT book, SUM(net) FROM radar_shadow WHERE status = 'closed' AND day = ? GROUP BY book",
                                 (today,)):
            self.books.day_net[(book, today)] = net or 0.0
        for book in ("arm1", "arm2", "arm3"):
            self._early(book)
        for (data,) in self._x("SELECT feats FROM radar_discovery WHERE fwd_done = 0"):
            f = json.loads(data)
            side = f["side"]
            self.pending[f["signal_id"]] = {"k": f["symbol"], "side": side, "entry": f["ask"] if side == "floor" else f["bid"],
                                            "level": f["level_px"], "tol": f["tol"], "close_ts": f["bar_close_ts"]}

    # ---- the views (from the web's thread: a read-only connection of their own, never the stocks area's lock) ----
    def _ro(self, sql, args=()):
        if self.path and self.path != ":memory:" and os.path.exists(self.path):
            import sqlite3
            db = sqlite3.connect(f"file:{self.path}?mode=ro", uri=True, timeout=10)
            try:
                return db.execute(sql, args).fetchall()
            except sqlite3.OperationalError as e:
                if "no such table" in str(e):
                    return []
                raise
            finally:
                db.close()
        return self._x(sql, args) if self._x else []

    def trades(self):
        return [json.loads(r[0]) for r in self._ro("SELECT data FROM radar_shadow ORDER BY opened")]

    def signals(self):
        out, after = [], -1.0
        while True:  # (in pages: each read short, never a long hold on the stocks area's database)
            rows = self._ro("SELECT feats, fwd, bar_close_ts FROM radar_discovery WHERE bar_close_ts > ?"
                            " ORDER BY bar_close_ts LIMIT 3000", (after,))
            if not rows:
                return out
            for f, w, ts in rows:
                r = json.loads(f)
                r.update({k: v for k, v in (json.loads(w) if w else {}).items()})
                out.append(r)
            after = rows[-1][2]
            if len(rows) < 3000:
                return out

    def lock_stats(self):
        ds = sorted(d for _, d, _ in (_copy(lambda: list(self.delays)) or []))
        if not ds:
            return {"n": 0}
        q = lambda p: ds[min(len(ds) - 1, int(p * len(ds)))]
        return {"n": len(ds), "p50": q(0.5), "p95": q(0.95), "max": ds[-1], "under_3s": round(sum(1 for d in ds if d < 3) / len(ds), 4)}

    def summary(self, fresh_for=60.0):
        """The verdicts (kept fresh_for seconds: the page asks every 15 s)."""
        at, kept = self._cache
        if kept is not None and self.clock() - at < fresh_for:
            return kept
        tr = self.trades()
        out = {"generated": self.clock(), "verdicts": {b: verdict(tr, b) for b in ("arm1", "arm2", "arm3")},
               "stopped": dict(_copy(lambda: dict(self.books.stopped)) or {}), "lock_delay": self.lock_stats(),
               "rows": self._ro("SELECT record_type, tf, COUNT(*) FROM radar_discovery GROUP BY record_type, tf"),
               "unfilled": sum(1 for t in tr if t["status"] == "unfilled"),
               "live_futures_enabled": _live_futures(), "b2": self._b2_view()}
        self._cache = (self.clock(), out)
        return out

    def _b2_view(self):
        if self.b2 is None:
            return None
        try:
            return _copy(lambda: self.b2.view(self.clock()))
        except Exception as e:
            return {"error": clean(f"{type(e).__name__}: {e}")}

    def health(self, now=None):
        now = now or self.clock()
        b1 = _copy(lambda: {k: list(v[-1:]) + [len(v)] for k, v in list(self.b1.items())}) or {}
        quotes = _copy(lambda: dict(self.quote)) or {}
        trades = _copy(lambda: list(self.books.trades.values())) or []
        return {"now": now, "on": self.on(), "error": self.error, "broken": self.broken,
                "contracts": _copy(lambda: dict(self.local)), "vol_unit": _copy(lambda: dict(self.vscale)),
                "feed_errors": {k: clean(e) for k, e in (_copy(lambda: dict(self.poll_err)) or {}).items() if e},
                "bars": {k: v[-1] for k, v in b1.items()},
                "last_minute": {k: (v[0][0] if len(v) > 1 else None) for k, v in b1.items()},
                "quotes": {k: {"bid": q.get("bid"), "ask": q.get("ask"), "bid_size": q.get("bid_size"),
                               "ask_size": q.get("ask_size"), "age": round(now - q["at"], 1) if q.get("at") else None}
                           for k, q in quotes.items()},
                "lock_delay": self.lock_stats(), "recent_locks": (_copy(lambda: list(self.delays[-12:])) or []),
                "open": [{k: t.get(k) for k in ("book", "symbol", "side", "status", "entry", "stop", "target", "limit", "opened")}
                         for t in trades],
                "pending_forward": len(self.pending), "stopped": _copy(lambda: dict(self.books.stopped)),
                "live_futures_enabled": _live_futures()}

    def export(self):
        day = et(self.clock()).strftime("%Y%m%d")
        return f"radar-discovery-{day}.zip", export_zip(self.signals(), self.trades(), self.summary(), day)


def clean(msg):
    """An error's words without a host or port (they go out on the research view)."""
    import re
    return re.sub(r"\d{1,3}(\.\d{1,3}){3}(:\d+)?|\[?[0-9a-f:]{6,}\]?:\d+|(?<=port )\d+|[\w.-]+\.internal(:\d+)?", "…",
                  str(msg))[:200]


def _copy(f):
    """A copy of a structure the loop's thread changes, taken from the web's (tried again if it changed meanwhile)."""
    for _ in range(5):
        try:
            return f()
        except RuntimeError:
            continue
    return None


def _live_futures():
    from . import ibkr
    return ibkr.LIVE_FUTURES_ENABLED
