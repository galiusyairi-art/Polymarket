#!/usr/bin/env python3
"""DNA scalp research: a standalone, read-only intraday backtest of reversal scalps on 1-minute and 5-minute bars.

  Part 1  stock_dna.csv: per-stock character (range, ATR, volume curve) and the empirical bounce rate after a
          Pattern A event versus an unconditional baseline (in-sample days only).
  Part 2  Pattern A (tweezer / iceberg floor) and Pattern B (liquidity sweep / spring), a ladder of filters
          L0..L4, two entry modes, six exits, 1m vs 5m, on an $80,000 IBKR account with $400 risk per trade.

Data: Alpaca Market Data v2 historical 1-minute bars (feed=sip, fallback iex), split-adjusted, 2 years back from
the last completed session, regular hours only, cached per symbol per month as .csv.gz. It never trades.

Every signal is evaluated at the close of bar t and acted on no earlier than the open of bar t+1.
Per symbol: in-sample = first 60% of its sessions, locked out-of-sample = last 40%. All selection (configs and
the roster of stocks) is made on in-sample results only; the frozen roster is evaluated once on OOS.

Usage:
  python scripts/research_dna_scalp.py --out results/dna_scalp --cache results/dna_scalp/cache
  python scripts/research_dna_scalp.py --offline            # cached bars only, no network
  python scripts/research_dna_scalp.py --selftest           # synthetic data, end to end, plus self-checks
"""
from __future__ import annotations

import argparse
import datetime as dt
import glob
import json
import math
import os
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import asdict, dataclass, field
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
from numpy.lib.stride_tricks import sliding_window_view

# ---------------------------------------------------------------- settings
NY = ZoneInfo("America/New_York")
ACCOUNT = 80_000.0
OWNER4 = ("PLTR", "TQQQ", "SNDK", "INTC")
BENCH4 = ("NVDA", "TSLA", "AMD", "COIN")
TRADED = OWNER4 + BENCH4
TAPE_SYM = "QQQ"                      # tape context only, never traded
ALL_SYMBOLS = TRADED + (TAPE_SYM,)
YEARS_BACK = 2
ALPACA_BARS = "https://data.alpaca.markets/v2/stocks/{sym}/bars"
UA = "polybot-research/1.0"
MIN_SESSION_BARS = 380                # sessions with fewer 1m RTH bars (half days, halts) are dropped
IS_FRAC = 0.60
TFS = {"1m": dict(w=1, T=390, flat=385, last_entry=375, tape_k=15),
       "5m": dict(w=5, T=78, flat=77, last_entry=75, tape_k=3)}
MAX_HOLD = 15                         # bars; exit at the open of bar entry+15
RISK_USD = 400.0
NOTIONAL_CAP = 25_000.0
MAX_CONCURRENT = 4
DAILY_STOP = -1_200.0
DIST_MIN, DIST_MAX = 0.0012, 0.0080   # stop distance from entry, fraction of price
B_LO, B_HI = 0.0005, 0.0020           # Pattern B sweep depth
TAPE_LIM = 0.0030                     # QQQ 15-minute return limit for the L4 tape filter
SCALE_T1, SCALE_BE, SCALE_T2 = 0.005, 0.0005, 0.012
WINDOWS = {1: ("OD", 575, 630), 2: ("MD", 630, 840), 3: ("PH", 840, 946)}   # signal-bar start minute, [a, b)
WIN_NAMES = {0: "pre", 1: "OD", 2: "MD", 3: "PH", 4: "late"}
STOP_R, TGT_R, HOLD_R, FLAT_R, PART_R, RUNSTOP_R, TRAIL_R = 0, 1, 2, 3, 4, 5, 6
REASONS = {0: "stop", 1: "target", 2: "max_hold", 3: "flat_1555", 4: "partial_target", 5: "runner_stop",
           6: "trail_stop"}
TAKEN, BUSY, CONC, DAYSTOP, REJECT, GAP, UNFILLED, NOATR, ZEROSH = range(9)
OUTCOMES = ["taken", "busy_symbol", "blocked_concurrency", "blocked_daystop", "rejected_dist", "skipped_gap",
            "limit_unfilled", "no_atr", "zero_shares"]


@dataclass(frozen=True)
class Costs:
    """IBKR fixed pricing as the owner specified, plus regulatory fees on every sale (same as research_atlas_10y)."""
    per_share: float = 0.005
    min_order: float = 1.00
    max_pct: float = 0.01
    sec_per_million: float = 27.80     # SEC fee, $ per $1M of sale proceeds
    taf_per_share: float = 0.000166    # FINRA TAF, per share sold
    taf_max: float = 8.30

    def commission(self, shares, price):
        return min(max(self.per_share * shares, self.min_order), self.max_pct * shares * price)

    def sell_fees(self, shares, price):
        return self.sec_per_million * shares * price / 1e6 + min(self.taf_per_share * shares, self.taf_max)

    # vectorised twins (checked against the scalar versions in --selftest); 0 shares -> 0
    def vcomm(self, shares, price):
        c = np.minimum(np.maximum(self.per_share * shares, self.min_order), self.max_pct * shares * price)
        return np.where(shares > 0, c, 0.0)

    def vfees(self, shares, price):
        f = self.sec_per_million * shares * price / 1e6 + np.minimum(self.taf_per_share * shares, self.taf_max)
        return np.where(shares > 0, f, 0.0)


COSTS = Costs()

# BASE, declared before any result exists.
DEFAULTS = dict(M=4, L=10, vm=1.5, sm=1.5, frac=0.35, pad=0.15, wins=None)
BASE = dict(DEFAULTS, tf="1m", pattern="A", tol=("atr", 0.15), ladder="L2", entry="mkt", exit="R1.5", slip=5)

PATTERNS = (("A", ("atr", 0.15)), ("A", ("pct", 0.0008)), ("B", None), ("Braw", None), ("AB", ("atr", 0.15)))
LADDER = ("L0", "L1", "L2", "L3", "L4", "L4nt")
ENTRIES = ("mkt", "lim")
EXITS = ("p0.5", "p1.0", "R1.5", "R2.0", "vwap", "scaled")                       # fixed families (full grid)
ATR_SL, ATR_TP = (1.0, 1.5, 2.0), (1.5, 2.0, 3.0, 4.0)
ATR_EXITS = tuple(f"atr{a:g}x{b:g}" for a in ATR_SL for b in ATR_TP) + tuple(
    f"trail:{ini}:{m:g}:{h}" for ini in ("s", "a1.5") for m in (1.0, 1.5) for h in (15, 30))   # staged, see grid
SLIPS = (2, 5)
SELECT_SLIP = 5
MIN_IS_TRADES = 60
GATE = dict(min_trades=250, min_exp_R=0.08, min_pf=1.20, max_dd_usd=-8_000.0)
ROSTER_MAX = 4
PLACEBO_REPS = 20
STAGE2_FULL_BUDGET_S = 35 * 60   # if stage 1 alone took longer, ATR exits fall back to the staged set (logged)

# ---------------------------------------------------------------- small helpers


def log(*a):
    print(*a, flush=True)


def ds(t):
    return pd.Timestamp(t).strftime("%Y-%m-%d")


def jsonable(x):
    if isinstance(x, dict):
        return {str(k): jsonable(v) for k, v in x.items()}
    if isinstance(x, (list, tuple, set, frozenset)):
        return [jsonable(v) for v in x]
    if isinstance(x, (np.bool_, bool)):
        return bool(x)
    if isinstance(x, np.integer):
        return int(x)
    if isinstance(x, (float, np.floating)):
        return float(x) if math.isfinite(float(x)) else None
    if isinstance(x, (pd.Timestamp, np.datetime64)):
        return ds(x)
    return x


def hhmm(minute_index):
    m = 570 + int(minute_index)
    return f"{m // 60:02d}:{m % 60:02d}"


def last_completed_session(now=None) -> dt.date:
    """The most recent weekday whose regular session has closed (16:20 NY gives the last prints time to settle)."""
    t = dt.datetime.fromtimestamp(now or time.time(), NY)
    d = t.date()
    if d.weekday() < 5 and (t.hour, t.minute) >= (16, 20):
        return d
    d -= dt.timedelta(days=1)
    while d.weekday() >= 5:
        d -= dt.timedelta(days=1)
    return d


def month_list(d0: dt.date, d1: dt.date):
    out, y, m = [], d0.year, d0.month
    while (y, m) <= (d1.year, d1.month):
        out.append((y, m))
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    return out


def month_end(y, m) -> dt.date:
    nxt = dt.date(y + 1, 1, 1) if m == 12 else dt.date(y, m + 1, 1)
    return nxt - dt.timedelta(days=1)


# ---------------------------------------------------------------- Alpaca download / cache
class AlpacaError(Exception):
    def __init__(self, code, msg):
        super().__init__(f"HTTP {code}: {msg}")
        self.code = code


def creds_from_env():
    k, s = os.environ.get("ALPACA_API_KEY_ID", "").strip(), os.environ.get("ALPACA_API_SECRET_KEY", "").strip()
    return (k, s) if k and s else None


def alpaca_get(url, creds, tries=8):
    """GET with retries on 429/5xx/network errors. Request headers (which carry the keys) are never logged."""
    hdrs = {"APCA-API-KEY-ID": creds[0], "APCA-API-SECRET-KEY": creds[1], "User-Agent": UA,
            "Accept": "application/json"}
    last = None
    for k in range(tries):
        try:
            req = urllib.request.Request(url, headers=hdrs)
            with urllib.request.urlopen(req, timeout=60) as r:
                return json.loads(r.read())
        except urllib.error.HTTPError as e:
            try:
                body = e.read()[:200].decode("utf-8", "replace")
            except Exception:  # noqa: BLE001
                body = ""
            if e.code == 429 or e.code >= 500:
                ra = e.headers.get("Retry-After") if e.headers is not None else None
                try:
                    wait = float(ra)
                except (TypeError, ValueError):
                    wait = min(60.0, 2.0 * 2 ** k)
                log(f"    HTTP {e.code} ({body[:80]!r}); retry in {wait:.0f}s")
                last = AlpacaError(e.code, body)
                time.sleep(wait)
                continue
            raise AlpacaError(e.code, body) from None
        except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as e:
            last = AlpacaError(-1, f"{type(e).__name__}: {str(e)[:120]}")
            time.sleep(min(60.0, 2.0 * 2 ** k))
    raise last


def utc_iso(ts: pd.Timestamp) -> str:
    return ts.tz_convert("UTC").strftime("%Y-%m-%dT%H:%M:%SZ")


def fetch_range(sym, start: pd.Timestamp, end: pd.Timestamp, feed, creds) -> pd.DataFrame:
    rows, token, pages = [], None, 0
    while True:
        p = dict(timeframe="1Min", start=utc_iso(start), end=utc_iso(end), limit=10000, adjustment="split",
                 feed=feed)
        if token:
            p["page_token"] = token
        data = alpaca_get(ALPACA_BARS.format(sym=urllib.parse.quote(sym)) + "?" + urllib.parse.urlencode(p), creds)
        rows += data.get("bars") or []
        token = data.get("next_page_token")
        pages += 1
        time.sleep(0.3)
        if not token or pages > 200:
            break
    if not rows:
        return pd.DataFrame(columns=["t", "o", "h", "l", "c", "v"])
    ts = pd.to_datetime([b["t"] for b in rows], utc=True)
    df = pd.DataFrame({"t": (ts - pd.Timestamp("1970-01-01", tz="UTC")) // pd.Timedelta("1s"),
                       "o": [b["o"] for b in rows], "h": [b["h"] for b in rows], "l": [b["l"] for b in rows],
                       "c": [b["c"] for b in rows], "v": [b["v"] for b in rows]})
    return rth_only(df)


def rth_only(df):
    ny = pd.to_datetime(df["t"], unit="s", utc=True).dt.tz_convert(NY)
    mod = ny.dt.hour * 60 + ny.dt.minute
    out = df[(mod >= 570) & (mod < 960)].copy()
    out["t"] = out["t"].astype("int64")
    out["v"] = out["v"].astype("float64").round().astype("int64")
    return out.drop_duplicates("t", keep="last").sort_values("t").reset_index(drop=True)


def write_month(path, df):
    out = df.copy()
    for k in ("o", "h", "l", "c"):
        out[k] = out[k].round(4)                     # shortest repr ("12.3" not "12.3000") keeps the gz small
    out.to_csv(path, index=False, compression={"method": "gzip", "mtime": 0})


def read_month(path):
    return pd.read_csv(path, dtype={"t": "int64"})


def fetch_month(sym, y, m, end_cap: pd.Timestamp, creds):
    start = pd.Timestamp(year=y, month=m, day=1, tz=NY)
    end = min(start + pd.offsets.MonthBegin(1), end_cap)
    try:
        return fetch_range(sym, start, end, "sip", creds), "sip"
    except AlpacaError as e:
        if e.code != 403:
            raise
        log(f"    {sym} {y}-{m:02d}: feed=sip refused ({str(e)[:100]}); retrying with feed=iex")
    return fetch_range(sym, start, end, "iex", creds), "iex"


def cache_files(cache, sym):
    """{ym: (path, feed, partial)} preferring a full month over a partial one."""
    out = {}
    for p in sorted(glob.glob(os.path.join(cache, f"{sym}_*.csv.gz"))):
        name = os.path.basename(p)[len(sym) + 1:-len(".csv.gz")]
        partial = name.endswith(".partial")
        name = name[:-len(".partial")] if partial else name
        parts = name.split("_")
        if len(parts) != 2:
            continue
        ym, feed = parts
        if ym not in out or (out[ym][2] and not partial):
            out[ym] = (p, feed, partial)
    return out


def load_raw(sym, cache, offline, creds, months, last_session, notes):
    """All cached/fetched RTH 1m bars of a symbol and the feed of each month."""
    have = cache_files(cache, sym)
    frames, feeds = [], {}
    if offline:
        todo = sorted(have)
    else:
        todo = [f"{y:04d}-{m:02d}" for y, m in months]
    end_cap = pd.Timestamp(dt.datetime.combine(last_session, dt.time(16, 0)), tz=NY) if last_session else None
    for ym in todo:
        y, m = int(ym[:4]), int(ym[5:7])
        hit = have.get(ym)
        df = None
        if hit and (offline or not hit[2]):
            df, feed = read_month(hit[0]), hit[1]
        elif not offline:
            closed = month_end(y, m) <= last_session
            df, feed = fetch_month(sym, y, m, end_cap, creds)
            stem = os.path.join(cache, f"{sym}_{ym}_{feed}")
            for old in glob.glob(os.path.join(cache, f"{sym}_{ym}_*.csv.gz")):
                os.remove(old)
            write_month(stem + (".csv.gz" if closed else ".partial.csv.gz"), df)
            log(f"  {sym} {ym}: fetched {len(df)} RTH bars (feed={feed}{'' if closed else ', partial month'})")
        if df is not None and len(df):
            frames.append(df)
            feeds[ym] = feed
    if not frames:
        return None, feeds
    df = pd.concat(frames, ignore_index=True).drop_duplicates("t", keep="last").sort_values("t")
    return df.reset_index(drop=True), feeds


# ---------------------------------------------------------------- bars, indicators
@dataclass
class Bars:
    O: np.ndarray
    H: np.ndarray
    L: np.ndarray
    C: np.ndarray
    V: np.ndarray
    filled: np.ndarray
    w: int
    T: int
    flat: int
    last_entry: int
    tape_k: int
    atr: np.ndarray = None
    vwap: np.ndarray = None
    volsma: np.ndarray = None
    wid: np.ndarray = None
    views: dict = field(default_factory=dict)


@dataclass
class Sym:
    sym: str
    order: int
    dates: np.ndarray          # datetime64[D], one per kept session
    dint: np.ndarray           # days since epoch
    split: np.ndarray          # 0 IS, 1 OOS first half, 2 OOS second half
    bars: dict                 # tf -> Bars
    feed: str = ""
    tape_up: dict = field(default_factory=dict)    # tf -> (n,T) 1.0 QQQ close > QQQ VWAP, 0.0 below, nan unknown
    tape_ret: dict = field(default_factory=dict)   # tf -> (n,T) QQQ return over the last 15 minutes
    cache: dict = field(default_factory=dict)


def indicators(B: Bars):
    """Causal, within-session: ATR(14) = SMA of true range over the last min(14, t+1) bars (needs >= 5 bars);
    VWAP from 09:30 with the typical price through bar t; volume baseline = mean of bars t-21..t-2 that exist in
    the session (needs >= 5), so the two signal bars are never in their own baseline."""
    O, H, L, C, V = B.O, B.H, B.L, B.C, B.V
    n, T = C.shape
    tr = H - L
    tr[:, 1:] = np.maximum.reduce([H[:, 1:] - L[:, 1:], np.abs(H[:, 1:] - C[:, :-1]), np.abs(L[:, 1:] - C[:, :-1])])
    cs = np.concatenate([np.zeros((n, 1)), np.cumsum(tr, axis=1)], axis=1)
    t = np.arange(T)
    lo = np.maximum(0, t - 13)
    atr = (cs[:, t + 1] - cs[:, lo]) / (t + 1 - lo)
    atr[:, t < 4] = np.nan
    B.atr = atr
    tp = (H + L + C) / 3.0
    cv = np.cumsum(V, axis=1)
    cpv = np.cumsum(tp * V, axis=1)
    run_mean = np.cumsum(tp, axis=1) / (t + 1)
    with np.errstate(invalid="ignore", divide="ignore"):
        B.vwap = np.where(cv > 0, cpv / np.where(cv > 0, cv, 1.0), run_mean)
    P = np.concatenate([np.zeros((n, 1)), cv], axis=1)          # P[k] = sum V[0..k-1]
    a = np.maximum(0, t - 21)
    b = t - 1                                                    # exclusive end -> bars a..t-2
    cnt = b - a
    vs = np.full((n, T), np.nan)
    ok = cnt >= 5
    vs[:, ok] = (P[:, b[ok]] - P[:, a[ok]]) / cnt[ok]
    B.volsma = vs
    mins = 570 + t * B.w
    wid = np.full(T, 4)
    wid[mins < 575] = 0
    for k, (_, s, e) in WINDOWS.items():
        wid[(mins >= s) & (mins < e)] = k
    B.wid = wid


def make_bars(O, H, L, C, V, filled, tf):
    p = TFS[tf]
    B = Bars(O, H, L, C, V, filled, p["w"], p["T"], p["flat"], p["last_entry"], p["tape_k"])
    indicators(B)
    return B


def aggregate5(B1: Bars) -> Bars:
    """5-minute bars aligned to 09:30: open of the first minute, max high, min low, close of the last, volume sum."""
    n = B1.C.shape[0]
    r = lambda a: a.reshape(n, 78, 5)  # noqa: E731
    return make_bars(r(B1.O)[:, :, 0].copy(), r(B1.H).max(axis=2), r(B1.L).min(axis=2), r(B1.C)[:, :, 4].copy(),
                     r(B1.V).sum(axis=2), r(B1.filled).all(axis=2), "5m")


def session_grid(df, start: dt.date, end: dt.date):
    """RTH 1m bars onto a 390-slot grid per session. Sessions with < 380 bars are dropped (half days); missing
    minutes in kept sessions become flat bars at the previous close with zero volume and are flagged."""
    ny = pd.to_datetime(df["t"], unit="s", utc=True).dt.tz_convert(NY)
    day = ny.dt.tz_localize(None).dt.normalize()
    slot = (ny.dt.hour * 60 + ny.dt.minute - 570).to_numpy()
    keep = ((slot >= 0) & (slot < 390) & (day >= pd.Timestamp(start)) & (day <= pd.Timestamp(end))).to_numpy()
    d = pd.DataFrame({"day": day[keep].to_numpy(), "slot": slot[keep], "o": df["o"].to_numpy()[keep],
                      "h": df["h"].to_numpy()[keep], "l": df["l"].to_numpy()[keep], "c": df["c"].to_numpy()[keep],
                      "v": df["v"].to_numpy()[keep]}).drop_duplicates(["day", "slot"], keep="last")
    cnt = d.groupby("day").size()
    short = cnt[cnt < MIN_SESSION_BARS]
    d = d[d["day"].isin(cnt[cnt >= MIN_SESSION_BARS].index)]
    codes, uniq = pd.factorize(d["day"], sort=True)
    n = len(uniq)
    arr = {}
    for k in ("o", "h", "l", "c", "v"):
        a = np.full((n, 390), np.nan)
        a[codes, d["slot"].to_numpy()] = d[k].to_numpy(dtype="float64")
        arr[k] = a
    filled = np.isnan(arr["c"])
    cf = pd.DataFrame(arr["c"]).ffill(axis=1).to_numpy()
    ob = pd.DataFrame(arr["o"]).bfill(axis=1).to_numpy()
    prevc = np.column_stack([np.full(n, np.nan), cf[:, :-1]])
    fillpx = np.where(np.isnan(prevc), ob, prevc)
    O, H, L, C = (np.where(filled, fillpx, arr[k]) for k in ("o", "h", "l", "c"))
    V = np.where(filled, 0.0, arr["v"])
    dates = np.asarray(pd.DatetimeIndex(uniq).values.astype("datetime64[D]"))
    return dates, O, H, L, C, V, filled, [ds(x) for x in short.index], int(filled.sum())


def build_sym(sym, order, dates, O, H, L, C, V, filled, feed=""):
    B1 = make_bars(O, H, L, C, V, filled, "1m")
    n = len(dates)
    n_is = int(math.floor(IS_FRAC * n))
    h = (n - n_is) // 2
    split = np.zeros(n, np.int8)
    split[n_is:n_is + h] = 1
    split[n_is + h:] = 2
    return Sym(sym, order, dates, dates.astype("int64"), split, {"1m": B1, "5m": aggregate5(B1)}, feed)


def attach_tape(data: dict, qqq: Sym | None):
    """Per traded symbol and timeframe: QQQ above/below its session VWAP at bar t, and QQQ's 15-minute return."""
    for S in data.values():
        for tf in TFS:
            B = S.bars[tf]
            n, T = B.C.shape
            up = np.full((n, T), np.nan)
            ret = np.full((n, T), np.nan)
            if qqq is not None:
                qi = {int(d): i for i, d in enumerate(qqq.dint)}
                rows = np.array([qi.get(int(d), -1) for d in S.dint])
                ok = rows >= 0
                Q = qqq.bars[tf]
                up[ok] = (Q.C[rows[ok]] > Q.vwap[rows[ok]]).astype(float)
                k = B.tape_k
                ref = np.empty_like(Q.C)
                ref[:, k:] = Q.C[:, :-k]
                ref[:, :k] = Q.O[:, :1]
                ret[ok] = Q.C[rows[ok]] / ref[rows[ok]] - 1.0
            S.tape_up[tf], S.tape_ret[tf] = up, ret


# ---------------------------------------------------------------- signals (side-symmetric: shorts use negated prices)
def view(B: Bars, side):
    """Long view (O, H, L, C, VWAP); the short view negates prices so a tweezer top becomes a tweezer bottom."""
    if side not in B.views:
        B.views[side] = (B.O, B.H, B.L, B.C, B.vwap) if side == 1 else (-B.O, -B.L, -B.H, -B.C, -B.vwap)
    return B.views[side]


def prior_move(O, C, M):
    """Close[t-1] < Open[t-M] (down move into bar t), within the session."""
    out = np.zeros(C.shape, bool)
    out[:, M:] = C[:, M - 1:-1] < O[:, :-M]
    return out


def lowest_pair(L, Lb):
    """min(Low[t-1], Low[t]) is the lowest low of the last Lb bars (t-Lb+1..t), within the session."""
    pl = np.full(L.shape, np.inf)
    pl[:, 1:] = np.minimum(L[:, :-1], L[:, 1:])
    out = np.zeros(L.shape, bool)
    out[:, Lb - 1:] = pl[:, Lb - 1:] <= sliding_window_view(L, Lb, axis=1).min(axis=2)
    return out


def tweezer_tol(B, L, C, tol):
    d = np.full(L.shape, np.inf)
    d[:, 1:] = np.abs(L[:, 1:] - L[:, :-1])
    kind, v = tol
    if kind == "atr":
        with np.errstate(invalid="ignore"):
            return np.nan_to_num(d <= v * B.atr, nan=False).astype(bool)
    return d <= v * np.abs(C)


def sweep(L, C):
    """Pattern B: Low[t] undercuts Low[t-1] by 0.05%-0.20% of Low[t-1] and Close[t] reclaims Low[t-1]."""
    out = np.zeros(L.shape, bool)
    depth = (L[:, :-1] - L[:, 1:]) / np.abs(L[:, :-1])
    out[:, 1:] = (depth >= B_LO) & (depth <= B_HI) & (C[:, 1:] > L[:, :-1])
    return out


def base_ok(B):
    ok = np.zeros(B.C.shape, bool)
    ok[:, 1:] = ~B.filled[:, 1:] & ~B.filled[:, :-1]
    ok[:, B.last_entry:] = False                  # entry bar t+1 must be <= 15:45
    return ok


def cfg_key(cfg):
    return tuple(sorted((k, v) for k, v in cfg.items()))


def detect_mask(S: Sym, cfg, side):
    tf = cfg["tf"]
    B = S.bars[tf]
    O, H, L, C, VW = view(B, side)
    pat = cfg["pattern"]
    m = base_ok(B)
    a = b = None
    if pat in ("A", "AB"):
        a = prior_move(O, C, cfg["M"]) & lowest_pair(L, cfg["L"]) & tweezer_tol(B, L, C, cfg["tol"])
    if pat in ("B", "AB"):
        b = sweep(L, C) & prior_move(O, C, cfg["M"])
    if pat == "Braw":
        b = sweep(L, C)
    m &= a if b is None else (b if a is None else (a | b))
    lad = cfg["ladder"]
    lvl = {"L0": 0, "L1": 1, "L2": 2, "L3": 3, "L4": 4, "L4nt": 4}[lad]
    if lvl >= 1:
        m &= (C > O) & ((C - L) >= 0.5 * (H - L))
    if lvl >= 2:
        vmax = np.zeros(B.V.shape)
        vmax[:, 1:] = np.maximum(B.V[:, :-1], B.V[:, 1:])
        with np.errstate(invalid="ignore"):
            m &= np.nan_to_num(vmax >= cfg["vm"] * B.volsma, nan=False).astype(bool)
    if lvl >= 3:
        with np.errstate(invalid="ignore"):
            m &= np.nan_to_num(L <= VW - cfg["sm"] * B.atr, nan=False).astype(bool)
    if lvl >= 4:
        allowed = dict(cfg["wins"] or ()).get(side, ())
        m &= np.isin(B.wid, list(allowed))[None, :]
        if lad == "L4":
            r = S.tape_ret[tf]
            with np.errstate(invalid="ignore"):
                m &= np.nan_to_num((r > -TAPE_LIM) if side == 1 else (r < TAPE_LIM), nan=False).astype(bool)
    return m


def superset(S: Sym, tf, side):
    """Union of every Pattern A/B event any config or perturbation can produce (M 3-5, L 8-12, the widest tol);
    exits are simulated once on this set and shared by all configs."""
    key = ("sup", tf, side)
    if key not in S.cache:
        B = S.bars[tf]
        O, H, L, C, VW = view(B, side)
        pm = prior_move(O, C, 3) | prior_move(O, C, 4) | prior_move(O, C, 5)
        lo = lowest_pair(L, 8) | lowest_pair(L, 10) | lowest_pair(L, 12)
        d = np.full(L.shape, np.inf)
        d[:, 1:] = np.abs(L[:, 1:] - L[:, :-1])
        tol = np.maximum(0.00096 * np.abs(C), np.nan_to_num(0.18 * B.atr, nan=0.0))
        m = ((pm & lo & (d <= tol)) | sweep(L, C)) & base_ok(B)
        s, t = np.nonzero(m)
        S.cache[key] = (s, t, s.astype(np.int64) * 400 + t)
    return S.cache[key]


def detect_idx(S: Sym, cfg, side):
    """Indices into the superset of this config's signals."""
    key = ("det", side, cfg_key({k: cfg[k] for k in ("tf", "pattern", "tol", "M", "L", "ladder", "vm", "sm",
                                                      "wins")}))
    if key not in S.cache:
        s, t = np.nonzero(detect_mask(S, cfg, side))
        sup = superset(S, cfg["tf"], side)
        k = s.astype(np.int64) * 400 + t
        idx = np.searchsorted(sup[2], k)
        if len(k) and (idx.max() >= len(sup[2]) or not np.array_equal(sup[2][idx], k)):
            raise RuntimeError("superset does not contain every signal")
        S.cache[key] = idx
    return S.cache[key]


# ---------------------------------------------------------------- entries and exits (in the side's view)
def stop_mode(cfg):
    """('struct', pad) = structural stop; ('atr', k) = k*ATR(14) of bar t from the entry (ATR exit families)."""
    ex = cfg["exit"]
    if ex.startswith("atr"):
        return ("atr", float(ex[3:].split("x")[0]))
    if ex.startswith("trail:a"):
        return ("atr", float(ex.split(":")[1][1:]))
    return ("struct", cfg["pad"])


def parse_exit(spec):
    if spec.startswith("atr"):
        a, b = spec[3:].split("x")
        return dict(kind="atrtp", sl=float(a), tp=float(b), hold=MAX_HOLD)
    if spec.startswith("trail:"):
        _, ini, m, h = spec.split(":")
        return dict(kind="trail", m=float(m), hold=int(h))
    if spec in ("vwap", "scaled"):
        return dict(kind=spec, hold=MAX_HOLD)
    return dict(kind="pct" if spec[0] == "p" else "R", v=float(spec[1:]), hold=MAX_HOLD)


def exit_family(spec):
    return ("fixed_pct" if spec[0] == "p" else "R_multiple" if spec[0] == "R" else "atr_sl_tp"
            if spec.startswith("atr") else "atr_trail" if spec.startswith("trail") else spec)


def entry_stop(B: Bars, side, s, t, mode, frac, stopm):
    """Entry fill and structural stop for signals at bar t. Returns dict of arrays:
    status (TAKEN ok / GAP / REJECT / UNFILLED / NOATR), f (fill bar; cancel bar if unfilled), entry, stop,
    dsize (distance used for sizing), ref (price used for the notional cap), tgt_from (1 if the fill was intrabar,
    so a target is not credited in the fill bar)."""
    O, H, L, C, VW = view(B, side)
    T = B.T
    N = len(s)
    atr = B.atr[s, t]
    pl = np.minimum(L[s, t - 1], L[s, t])
    stop = pl - stopm[1] * atr                     # structural (replaced below for ATR stops)
    status = np.zeros(N, np.int8)
    tgt_from = np.zeros(N, np.int8)
    if mode == "mkt":
        f = t + 1
        entry = O[s, f]
        if stopm[0] == "atr":
            stop = entry - stopm[1] * atr
        dist = entry - stop
        rel = dist / np.abs(entry)
        status[(rel < DIST_MIN) | (rel > DIST_MAX)] = REJECT
        status[entry <= stop] = GAP
        dsize, ref = dist, entry
    else:
        lim = L[s, t] + frac * (C[s, t] - L[s, t])
        if stopm[0] == "atr":
            stop = lim - stopm[1] * atr            # fixed at placement, from the limit price
        rel = (lim - stop) / np.abs(lim)
        rej = (rel < DIST_MIN) | (rel > DIST_MAX)
        f = np.full(N, -1)
        entry = np.full(N, np.nan)
        for k in (1, 2):
            fb = t + k
            okb = (f < 0) & (fb <= B.last_entry) & (fb < T)
            fbc = np.minimum(fb, T - 1)
            hit = okb & (L[s, fbc] < lim) & ~B.filled[s, fbc]          # strict cross: a touch does not fill
            o = O[s, fbc]
            entry = np.where(hit, np.minimum(lim, o), entry)
            tgt_from = np.where(hit, (o >= lim).astype(np.int8), tgt_from)
            f = np.where(hit, fb, f)
        unf = f < 0
        f = np.where(unf, np.minimum(t + 2, B.last_entry), f)
        status[unf] = UNFILLED
        status[~unf & (entry <= stop)] = GAP
        status[rej] = REJECT                                           # known at placement: never placed
        dsize, ref = lim - stop, lim
        entry = np.where(unf, lim, entry)
    status[np.isnan(atr)] = NOATR
    return dict(status=status, f=f.astype(np.int64), entry=entry, stop=stop, dsize=dsize, ref=ref,
                tgt_from=tgt_from, atr=atr)


def first_true(hit, inf):
    return np.where(hit.any(axis=1), hit.argmax(axis=1), inf)


def exit_legs(B: Bars, side, s, f, entry, stop, tgt_from, spec, atr_t):
    """Exit of each trade from its fill bar f, in the side's view. Two legs (partial, rest); for non-scaled exits
    both legs are the same. j = bars after the fill bar; the exit bar is f + j. Rules: stop checked from the fill
    bar; a bar touching stop and target -> stop; stop fills at the stop or at the open if the bar opened beyond it;
    targets fill at the level or at the open if it opened beyond it in our favour; max hold = open of bar f+15;
    flat = open of the 15:55 bar."""
    O, H, L, C, VW = view(B, side)
    N = len(s)
    ps = parse_exit(spec)
    hold = ps["hold"]
    W = hold + 1
    INF = 10 ** 6
    j = np.arange(W)
    cols = np.minimum(f[:, None] + j[None, :], B.T - 1)
    sr = s[:, None]
    Ow, Hw, Lw = O[sr, cols], H[sr, cols], L[sr, cols]
    VWp = VW[sr, np.maximum(cols - 1, 0)]                       # VWAP as of the previous bar's close
    room = B.flat - f
    jcut = np.minimum(hold, room)
    rcut = np.where(hold < room, HOLD_R, FLAT_R).astype(np.int8)
    valid = j[None, :] < jcut[:, None]
    tok = valid & (j[None, :] >= tgt_from[:, None])
    rows = np.arange(N)
    at = lambda a, jj: a[rows, np.minimum(jj, W - 1)]  # noqa: E731
    ae = np.abs(entry)
    if ps["kind"] == "trail":
        # initial stop until the trade has reached +1R (highest high since entry, at a bar close); from then on the
        # stop for the NEXT bar is max(initial, highest high - m*ATR as of that close), ratcheting up only.
        Hx = Hw.copy()
        Hx[tgt_from.astype(bool), 0] = entry[tgt_from.astype(bool)]   # intrabar limit fill: pre-fill high unknown
        HH = np.maximum.accumulate(Hx, axis=1)
        act = HH >= (entry + (entry - stop))[:, None]
        trl = np.where(act, HH - ps["m"] * B.atr[sr, cols], -np.inf)
        eff = np.maximum.accumulate(trl, axis=1)
        sb = np.empty((N, W))
        sb[:, 0] = stop
        sb[:, 1:] = np.maximum(stop[:, None], eff[:, :-1])
        js = first_true((Lw <= sb) & valid, INF)
        st = js < jcut
        jx = np.where(st, js, jcut)
        o = at(Ow, jx)
        lvl = at(sb, jx)
        px = np.where(st, np.minimum(lvl, o), o)
        r = np.where(st, np.where(lvl > stop, TRAIL_R, STOP_R), rcut).astype(np.int8)
        return jx, px, r, jx, px, r
    js = first_true((Lw <= stop[:, None]) & valid, INF)
    if ps["kind"] != "scaled":
        if ps["kind"] == "vwap":
            lvl_w = np.where(VWp > entry[:, None], VWp, np.inf)    # a VWAP below the entry is not a target
        else:
            lvl = entry + (ps["v"] / 100.0 * ae if ps["kind"] == "pct" else ps["v"] * (entry - stop)
                           if ps["kind"] == "R" else ps["tp"] * atr_t)
            lvl_w = np.broadcast_to(lvl[:, None], (N, W))
        jt = first_true((Hw >= lvl_w) & tok, INF)
        st = (js <= jt) & (js < jcut)
        tg = ~st & (jt < jcut)
        jx = np.where(st, js, np.where(tg, jt, jcut))
        o = at(Ow, jx)
        px = np.where(st, np.minimum(stop, o), np.where(tg, np.maximum(at(lvl_w, jx), o), o))
        r = np.where(st, STOP_R, np.where(tg, TGT_R, rcut)).astype(np.int8)
        return jx, px, r, jx, px, r
    lvl1 = entry + SCALE_T1 * ae
    jp = first_true((Hw >= lvl1[:, None]) & tok, INF)
    st = (js <= jp) & (js < jcut)
    pt = ~st & (jp < jcut)
    j1 = np.where(st, js, np.where(pt, jp, jcut))
    o1 = at(Ow, j1)
    px1 = np.where(st, np.minimum(stop, o1), np.where(pt, np.maximum(lvl1, o1), o1))
    r1 = np.where(st, STOP_R, np.where(pt, PART_R, rcut)).astype(np.int8)
    after = valid & (j[None, :] > np.where(pt, jp, INF)[:, None])   # runner rules from the bar after the partial
    s2 = entry + SCALE_BE * ae
    tg2 = np.minimum((entry + SCALE_T2 * ae)[:, None], np.where(VWp > entry[:, None], VWp, np.inf))
    rs = first_true((Lw <= s2[:, None]) & after, INF)
    rt = first_true((Hw >= tg2) & after, INF)
    st2 = (rs <= rt) & (rs < jcut)
    tt2 = ~st2 & (rt < jcut)
    j2r = np.where(st2, rs, np.where(tt2, rt, jcut))
    o2 = at(Ow, j2r)
    px2r = np.where(st2, np.minimum(s2, o2), np.where(tt2, np.maximum(at(tg2, j2r), o2), o2))
    r2r = np.where(st2, RUNSTOP_R, np.where(tt2, TGT_R, rcut)).astype(np.int8)
    return j1, px1, r1, np.where(pt, j2r, j1), np.where(pt, px2r, px1), np.where(pt, r2r, r1)


def entry_cache(S, tf, side, mode, frac, stopm):
    key = ("ent", tf, side, mode, frac if mode == "lim" else None, stopm)
    if key not in S.cache:
        s, t, _ = superset(S, tf, side)
        S.cache[key] = entry_stop(S.bars[tf], side, s, t, mode, frac, stopm)
    return S.cache[key]


def exit_cache(S, tf, side, mode, frac, stopm, spec):
    key = ("exit", tf, side, mode, frac if mode == "lim" else None, stopm, spec)
    if key not in S.cache:
        s, t, _ = superset(S, tf, side)
        E = entry_cache(S, tf, side, mode, frac, stopm)
        N = len(s)
        j1 = np.zeros(N, np.int16)
        j2 = np.zeros(N, np.int16)
        p1 = np.full(N, np.nan)
        p2 = np.full(N, np.nan)
        r1 = np.zeros(N, np.int8)
        r2 = np.zeros(N, np.int8)
        ok = np.nonzero(E["status"] == TAKEN)[0]
        for a in range(0, len(ok), 20000):
            ix = ok[a:a + 20000]
            res = exit_legs(S.bars[tf], side, s[ix], E["f"][ix], E["entry"][ix], E["stop"][ix],
                            E["tgt_from"][ix], spec, E["atr"][ix])
            j1[ix], p1[ix], r1[ix], j2[ix], p2[ix], r2[ix] = res
        S.cache[key] = (j1, p1, r1, j2, p2, r2)
    return S.cache[key]


# ---------------------------------------------------------------- pricing
def price_trades(side, n, entry, stop, px1, px2, r1, slip_in, slip_out, costs=COSTS):
    """Real prices. Long buys at entry*(1+slip) and sells at exit*(1-slip); shorts the mirror. Commission on every
    order (entry, partial exit, final exit), SEC fee + FINRA TAF on every sale (short entries included).
    Returns net pnl, total costs (commission + fees + slippage $), gross pnl (no costs) and R."""
    p = np.where(r1 == PART_R, n // 2, 0)
    q = n - p
    ef = entry * (1 + side * slip_in)
    x1 = px1 * (1 - side * slip_out)
    x2 = px2 * (1 - side * slip_out)
    gross_fill = side * (p * (x1 - ef) + q * (x2 - ef))
    comm_in = costs.vcomm(n, ef)
    comm = comm_in + costs.vcomm(p, x1) + costs.vcomm(q, x2)
    fees = np.where(side > 0, costs.vfees(p, x1) + costs.vfees(q, x2), costs.vfees(n, ef))
    pnl = gross_fill - comm - fees
    slip_usd = n * entry * slip_in + p * px1 * slip_out + q * px2 * slip_out
    gross = side * (p * (px1 - entry) + q * (px2 - entry))
    risk = n * np.abs(entry - stop)
    with np.errstate(invalid="ignore", divide="ignore"):
        R = pnl / risk
        Rg = gross / risk
    return dict(p=p, ef=ef, x1=x1, comm_in=comm_in, pnl=pnl, costs=comm + fees + slip_usd, gross=gross, R=R, Rg=Rg)


def shares_for(dsize, ref):
    with np.errstate(invalid="ignore", divide="ignore"):
        n = np.minimum(np.floor(RISK_USD / dsize), np.floor(NOTIONAL_CAP / np.abs(ref)))
    return np.where(np.isfinite(n) & (n > 0), n, 0).astype(np.int64)


# ---------------------------------------------------------------- candidates and the portfolio simulator
def assemble(S, cfg, side, sidx, s, t, E, X, slip):
    """Candidate records (real prices) for one symbol/side. E/X are entry/exit arrays already restricted."""
    B = S.bars[cfg["tf"]]
    w = B.w
    status = E["status"].copy()
    n = shares_for(E["dsize"], E["ref"])
    status[(status == TAKEN) & (n <= 0)] = ZEROSH
    j1, p1, r1, j2, p2, r2 = X
    j1 = j1.astype(np.int64)
    j2 = j2.astype(np.int64)
    f = E["f"]
    x = np.where(status == TAKEN, f + j2, np.where(status == UNFILLED, f, np.where(status == GAP, f, -1)))
    slip_in = 0.0 if cfg["entry"] == "lim" else slip / 1e4
    entry = side * E["entry"]
    stop = side * E["stop"]
    pr = price_trades(side, n, entry, stop, side * p1, side * p2, r1, slip_in, slip / 1e4)
    N = len(s)
    return dict(sym=np.full(N, S.order), side=np.full(N, side, np.int8), sess=s, t=t, f=f, j1=j1, j2=j2,
                r1=r1, r2=r2, status=status, n=n, entry=entry, stop=stop, px1=side * p1, px2=side * p2,
                date=S.dint[s], split=S.split[s], wid=B.wid[t], w=np.full(N, w),
                lim=np.full(N, cfg["entry"] == "lim"),
                dc=(t + 1) * w - 1, endc=np.where(x >= 0, (x + 1) * w - 1, -1),
                sup=sidx, **{k: pr[k] for k in ("p", "ef", "x1", "comm_in", "pnl", "costs", "gross", "R", "Rg")})


def sym_candidates(S: Sym, cfg, days=None):
    parts = []
    for side in (1, -1):
        idx = detect_idx(S, cfg, side)
        s_all, t_all, _ = superset(S, cfg["tf"], side)
        if days is not None:
            idx = idx[days[s_all[idx]]]
        E = entry_cache(S, cfg["tf"], side, cfg["entry"], cfg["frac"], stop_mode(cfg))
        X = exit_cache(S, cfg["tf"], side, cfg["entry"], cfg["frac"], stop_mode(cfg), cfg["exit"])
        parts.append(assemble(S, cfg, side, idx, s_all[idx], t_all[idx], {k: v[idx] for k, v in E.items()},
                              tuple(a[idx] for a in X), cfg["slip"]))
    return parts


def concat(parts):
    parts = [p for p in parts if len(p["sess"])]
    if not parts:
        return None
    return {k: np.concatenate([p[k] for p in parts]) for k in parts[0]}


def portfolio(cand, data_by_order, tf_of_order):
    """Sequential portfolio rules, in decision-time order across symbols: one position (or live order) per
    symbol, at most 4 at once, and a -$1,200 daily stop on realized + open P&L marked at bar closes (open trades
    keep running their own rules). Returns an outcome code per candidate."""
    N = len(cand["sess"])
    out = np.full(N, BUSY, np.int8)
    if N == 0:
        return out
    order = np.lexsort((cand["sym"], cand["dc"], cand["date"]))
    L = {k: cand[k].tolist() for k in ("date", "dc", "sym", "status", "endc")}
    cur, D, last_end, opens, chk, stopped = None, None, {}, [], -1, False
    for k in order.tolist():
        d = L["date"][k]
        if d != cur:
            cur, D, last_end, opens, chk, stopped = d, np.zeros(390), {}, [], -1, False
        c = L["dc"][k]
        sy = L["sym"][k]
        if last_end.get(sy, -1) > c:
            continue
        opens = [e for e in opens if e > c]
        if len(opens) >= MAX_CONCURRENT:
            out[k] = CONC
            continue
        if not stopped and c > chk:
            stopped = bool(D[chk + 1:c + 1].min() <= DAILY_STOP)
            chk = c
        if stopped:
            out[k] = DAYSTOP
            continue
        st = L["status"][k]
        if st in (REJECT, NOATR, ZEROSH):
            out[k] = {REJECT: REJECT, NOATR: NOATR, ZEROSH: ZEROSH}[st]
            continue
        e = L["endc"][k]
        last_end[sy] = e
        opens.append(e)
        if st != TAKEN:
            out[k] = st
            continue
        out[k] = TAKEN
        # marks: open P&L at each bar close of the trade's own timeframe (exit costs not yet paid), then realized
        w = int(cand["w"][k])
        f, j1, j2 = int(cand["f"][k]), int(cand["j1"][k]), int(cand["j2"][k])
        sd, n, p = int(cand["side"][k]), int(cand["n"][k]), int(cand["p"][k])
        Cs = data_by_order[sy].bars[tf_of_order[sy]].C[int(cand["sess"][k]), f:f + j2]
        ef = cand["ef"][k]
        mk = sd * (Cs - ef) * n - cand["comm_in"][k]
        if p > 0 and j1 < j2:
            mk[j1:] = sd * (cand["x1"][k] - ef) * p + sd * (Cs[j1:] - ef) * (n - p) - cand["comm_in"][k]
        a, b = (f + 1) * w - 1, (f + j2 + 1) * w - 1
        if b > a:
            D[a:b] += np.repeat(mk, w)
        D[b:] += cand["pnl"][k]
    return out


@dataclass
class Run:
    cand: dict
    outcome: np.ndarray
    trades: dict                     # taken candidates, sorted by date then exit clock
    unfilled_mkt: dict | None = None


def run_portfolio(data: dict, cfgs: dict, days=None, alt_unfilled=False) -> Run:
    """cfgs: {symbol: cfg}. days: None (all sessions) or 'IS'/'OOS' (each symbol's own split)."""
    parts, by_order, tf_of = [], {}, {}
    for sym, cfg in cfgs.items():
        S = data[sym]
        dm = None if days is None else (S.split == 0 if days == "IS" else S.split > 0)
        parts += sym_candidates(S, cfg, dm)
        by_order[S.order], tf_of[S.order] = S, cfg["tf"]
    cand = concat(parts)
    if cand is None:
        return Run(None, np.zeros(0, np.int8), None)
    out = portfolio(cand, by_order, tf_of)
    tk = np.nonzero(out == TAKEN)[0]
    o = np.lexsort((cand["sym"][tk], cand["endc"][tk], cand["date"][tk]))
    trades = {k: v[tk[o]] for k, v in cand.items()}
    run = Run(cand, out, trades)
    if alt_unfilled:
        run.unfilled_mkt = unfilled_alternative(data, cfgs, cand, out)
    return run


def unfilled_alternative(data, cfgs, cand, out):
    """Adverse-selection check for limit entries: what market_next_open (same stop rule, exit and slippage) would
    have made on the placed-but-unfilled limit signals, each evaluated on its own."""
    rows = []
    sym_of = {data[s].order: s for s in cfgs}
    for o_, sym in sym_of.items():
        cfg = cfgs[sym]
        if cfg["entry"] != "lim":
            continue
        S = data[sym]
        for side in (1, -1):
            m = (out == UNFILLED) & (cand["sym"] == o_) & (cand["side"] == side)
            if not m.any():
                continue
            sidx = cand["sup"][m]
            s_all, t_all, _ = superset(S, cfg["tf"], side)
            E = entry_cache(S, cfg["tf"], side, "mkt", None, stop_mode(cfg))
            X = exit_cache(S, cfg["tf"], side, "mkt", None, stop_mode(cfg), cfg["exit"])
            a = assemble(S, dict(cfg, entry="mkt"), side, sidx, s_all[sidx], t_all[sidx],
                         {k: v[sidx] for k, v in E.items()}, tuple(x[sidx] for x in X), cfg["slip"])
            ok = a["status"] == TAKEN
            rows.append(dict(split=a["split"][ok], R=a["R"][ok], pnl=a["pnl"][ok]))
    if not rows:
        return None
    return {k: np.concatenate([r[k] for r in rows]) for k in ("split", "R", "pnl")}


# ---------------------------------------------------------------- metrics
SPLITS = {"IS": lambda a: a == 0, "OOS": lambda a: a > 0, "OOS1": lambda a: a == 1, "OOS2": lambda a: a == 2}
SIDES = {"all": 0, "long": 1, "short": -1}
METRIC_COLS = ["trades", "win_rate", "exp_R", "exp_R_gross", "avg_win_R", "avg_loss_R", "pf", "net_usd",
               "max_dd_usd", "trades_per_day"]
COUNT_COLS = ["skipped_gap", "rejected_dist", "blocked_daystop", "blocked_concurrency", "limit_fill_rate",
              "unfilled_n", "unfilled_mkt_exp_R", "unfilled_mkt_net_usd"]


def metrics(pnl, R, Rg, ndays):
    n = len(pnl)
    if n == 0:
        return dict(trades=0, win_rate=np.nan, exp_R=np.nan, exp_R_gross=np.nan, avg_win_R=np.nan,
                    avg_loss_R=np.nan, pf=np.nan, net_usd=0.0, max_dd_usd=0.0, trades_per_day=0.0)
    w = pnl > 0
    gp, gl = pnl[w].sum(), -pnl[~w].sum()
    cum = np.cumsum(pnl)
    peak = np.maximum.accumulate(np.maximum(cum, 0.0))
    return dict(trades=n, win_rate=float(w.mean()), exp_R=float(R.mean()), exp_R_gross=float(Rg.mean()),
                avg_win_R=float(R[w].mean()) if w.any() else np.nan,
                avg_loss_R=float(R[~w].mean()) if (~w).any() else np.nan,
                pf=float(gp / gl) if gl > 0 else (np.inf if gp > 0 else np.nan), net_usd=float(pnl.sum()),
                max_dd_usd=float(-(peak - cum).max()), trades_per_day=n / max(ndays, 1))


def n_days(data, syms, split):
    ds_ = [data[s].dint[SPLITS[split](data[s].split)] for s in syms]
    return len(np.unique(np.concatenate(ds_))) if ds_ else 0


def stats(run: Run, data, syms, split, side="all", orders=None, ndays=None):
    """Metrics of a run's taken trades restricted to a split/side/(symbol subset), plus outcome counts."""
    ndays = n_days(data, syms, split) if ndays is None else ndays
    if run.trades is None:
        m = metrics(np.zeros(0), np.zeros(0), np.zeros(0), ndays)
        return dict(m, **{k: (0 if k in ("skipped_gap", "rejected_dist", "blocked_daystop", "blocked_concurrency",
                                         "unfilled_n") else np.nan) for k in COUNT_COLS})
    sd = SIDES[side]
    tr, c, o = run.trades, run.cand, run.outcome

    def mask(a):
        mm = SPLITS[split](a["split"])
        if sd:
            mm &= a["side"] == sd
        if orders is not None:
            mm &= np.isin(a["sym"], orders)
        return mm
    mt, mc = mask(tr), mask(c)
    out = metrics(tr["pnl"][mt], tr["R"][mt], tr["Rg"][mt], ndays)
    oc = o[mc]
    out.update(skipped_gap=int((oc == GAP).sum()), rejected_dist=int((oc == REJECT).sum()),
               blocked_daystop=int((oc == DAYSTOP).sum()), blocked_concurrency=int((oc == CONC).sum()))
    lm = c["lim"][mc]
    placed = lm & np.isin(oc, (TAKEN, GAP, UNFILLED))
    out["limit_fill_rate"] = float((lm & np.isin(oc, (TAKEN, GAP))).sum() / placed.sum()) if placed.any() else np.nan
    out["unfilled_n"] = int((lm & (oc == UNFILLED)).sum())
    out["unfilled_mkt_exp_R"], out["unfilled_mkt_net_usd"] = np.nan, np.nan
    u = run.unfilled_mkt
    if u is not None and side == "all" and orders is None:
        um = SPLITS[split](u["split"])
        if um.any():
            out["unfilled_mkt_exp_R"], out["unfilled_mkt_net_usd"] = float(u["R"][um].mean()), float(u["pnl"][um].sum())
    return out


def cliff(e0, pf0, e1, pf1, n1):
    """Cliff = expectancy sign flip, PF crossing 1.0, expectancy falling by more than 50%, or no trades."""
    if not n1 or not np.isfinite(e1):
        return True
    if np.isfinite(e0) and (e0 > 0) != (e1 > 0):
        return True
    if np.isfinite(pf0) and np.isfinite(pf1) and (pf0 - 1.0) * (pf1 - 1.0) < 0:
        return True
    if np.isfinite(pf0) != np.isfinite(pf1) and min(pf0, pf1) < 1.0:
        return True
    return bool(np.isfinite(e0) and e1 < e0 - 0.5 * abs(e0))


# ---------------------------------------------------------------- config helpers
def tol_code(tol):
    if tol is None:
        return ""
    return f"@{tol[1]:g}ATR" if tol[0] == "atr" else f"@{tol[1] * 100:g}%"


def label(cfg):
    s = f"{cfg['tf']}|{cfg['pattern']}{tol_code(cfg['tol'])}|{cfg['ladder']}|{cfg['entry']}|{cfg['exit']}|{cfg['slip']}bp"
    extra = [f"{k}={cfg[k]}" for k in ("M", "L", "vm", "sm", "frac", "pad") if cfg[k] != DEFAULTS[k]]
    return s + ("|" + ",".join(extra) if extra else "")


def wins_text(cfg):
    if not cfg.get("wins"):
        return ""
    w = dict(cfg["wins"])
    return ";".join(f"{'long' if sd == 1 else 'short'}:{'+'.join(WIN_NAMES[k] for k in sorted(w.get(sd, ()))) or '-'}"
                    for sd in (1, -1))


def grid_configs(small=False):
    tfs, pats, lads, ents, exs, slips = (list(TFS), PATTERNS, LADDER, ENTRIES, EXITS, SLIPS)
    if small:   # --selftest: a reduced grid (always contains BASE and the L3 configs L4 needs)
        pats, lads, exs, slips = (PATTERNS[0], PATTERNS[2]), ("L0", "L2", "L3", "L4", "L4nt"), \
            ("R1.5", "vwap", "scaled"), (5,)
    out = []
    for tf in tfs:
        for pat, tol in pats:
            for lad in lads:
                for ent in ents:
                    for ex in exs:
                        for sl in slips:
                            out.append(dict(DEFAULTS, tf=tf, pattern=pat, tol=tol, ladder=lad, entry=ent, exit=ex,
                                            slip=sl))
    return out


def is_l4(cfg):
    return cfg["ladder"] in ("L4", "L4nt")


def wins_key(sym, cfg):
    return (sym, cfg["tf"], cfg["pattern"], cfg["tol"])


def windows_from_l3(run: Run):
    """L4 windows: of OD/MD/PH, those where the L3 (market, +1.5R, 5 bps) config had positive IS expectancy,
    per side. Decided on in-sample trades only."""
    w = {}
    tr = run.trades
    for sd in (1, -1):
        keep = []
        if tr is not None:
            for k in WINDOWS:
                m = (tr["split"] == 0) & (tr["side"] == sd) & (tr["wid"] == k)
                if m.any() and tr["R"][m].mean() > 0:
                    keep.append(k)
        w[sd] = tuple(keep)
    return ((1, w[1]), (-1, w[-1]))


# ---------------------------------------------------------------- Part 1: stock DNA (in-sample days only)
def stock_dna(S: Sym, role):
    rows = []
    is_ = S.split == 0
    B1 = S.bars["1m"]
    base = dict(symbol=S.sym, role=role)
    rng_pct = (B1.H[is_].max(axis=1) - B1.L[is_].min(axis=1)) / B1.O[is_, 0] * 100
    rows.append(dict(base, tf="1d", metric="avg_daily_range_pct", value=float(rng_pct.mean()), n=int(is_.sum())))
    for tf in TFS:
        B = S.bars[tf]
        with np.errstate(invalid="ignore"):
            a = (B.atr[is_] / B.C[is_]) * 100
        rows.append(dict(base, tf=tf, metric="atr14_pct", value=float(np.nanmean(a)), n=int(np.isfinite(a).sum())))
    v = B1.V[is_].reshape(-1, 13, 30).sum(axis=2)
    tot = v.sum(axis=1, keepdims=True)
    share = np.where(tot > 0, v / np.where(tot > 0, tot, 1), np.nan)
    for b in range(13):
        rows.append(dict(base, tf="1m", metric="volume_share", window=hhmm(30 * b),
                         value=float(np.nanmean(share[:, b])), n=int(is_.sum())))
    for tf in TFS:
        B = S.bars[tf]
        T = B.T
        tt = np.arange(T)
        live = is_[:, None] & ~B.filled & (tt[None, :] <= B.last_entry - 1) & (tt[None, :] >= 1)
        up = S.tape_up.get(tf)
        tapes = {"all": np.ones(B.C.shape, bool)}
        if up is not None:
            tapes["qqq_above_vwap"] = up == 1.0
            tapes["qqq_below_vwap"] = up == 0.0
        wins = {"all": np.ones(T, bool), **{nm: B.wid == k for k, (nm, _, _) in WINDOWS.items()}}
        for side in (1, -1):
            ev = detect_mask(S, dict(BASE, tf=tf, ladder="L0"), side) & live
            for h in (5, 10, 20):
                r = np.full(B.C.shape, np.nan)
                r[:, :T - h] = side * (B.C[:, h:] / B.O[:, 1:T - h + 1] - 1.0)
                ok = np.isfinite(r)
                for wn, wm in wins.items():
                    for tn, tm in tapes.items():
                        bm = live & ok & wm[None, :] & tm
                        em = ev & bm
                        re, rb = r[em], r[bm]
                        rows.append(dict(base, tf=tf, metric="bounce_after_patternA_L0", window=wn, tape=tn,
                                         side="long" if side == 1 else "short", horizon_bars=h, n=int(em.sum()),
                                         pct_positive=float((re > 0).mean() * 100) if len(re) else np.nan,
                                         mean_bps=float(re.mean() * 1e4) if len(re) else np.nan,
                                         base_n=int(bm.sum()),
                                         base_pct_positive=float((rb > 0).mean() * 100) if len(rb) else np.nan,
                                         base_mean_bps=float(rb.mean() * 1e4) if len(rb) else np.nan))
                        rows[-1]["edge_bps"] = rows[-1]["mean_bps"] - rows[-1]["base_mean_bps"]
    return rows


# ---------------------------------------------------------------- MFE / MAE (in-sample days only)
MFE_H = (5, 10, 20, 30)
FT_K, FT_J = (1.0, 1.5, 2.0, 3.0), (1.0, 1.5, 2.0)


def qstats(x, pre):
    if not len(x):
        return {f"{pre}_{k}": np.nan for k in ("mean", "median", "p10", "p25", "p75", "p90")}
    q = np.percentile(x, [50, 10, 25, 75, 90])
    return {f"{pre}_mean": float(x.mean()), f"{pre}_median": q[0], f"{pre}_p10": q[1], f"{pre}_p25": q[2],
            f"{pre}_p75": q[3], f"{pre}_p90": q[4]}


def mfe_mae(S: Sym):
    """Every L1/L2/L3 signal on IS sessions only: MFE/MAE over the next h bars from Open[t+1] (bars t+1..t+h,
    truncated at the 15:55 flat bar), in % of entry and in ATR(14)-as-of-bar-t multiples; and the share of signals
    whose favourable excursion reaches k*ATR before the adverse one reaches j*ATR (same bar both -> adverse first).
    Returns rows and the latest signal date used (must be before the symbol's first OOS session)."""
    rows, max_date = [], None
    is_ = S.split == 0
    for tf in TFS:
        B = S.bars[tf]
        W = max(MFE_H)
        j = np.arange(W)
        for pat, tol in PATTERNS:
            for lad in ("L1", "L2", "L3"):
                for side in (1, -1):
                    m = detect_mask(S, dict(DEFAULTS, tf=tf, pattern=pat, tol=tol, ladder=lad), side)
                    m &= is_[:, None] & np.isfinite(B.atr)
                    s, t = np.nonzero(m)
                    if len(s):
                        d = S.dates[s].max()
                        max_date = d if max_date is None else max(max_date, d)
                    O, H, L, C, VW = view(B, side)
                    f = t + 1
                    en = O[s, f]
                    atr = B.atr[s, t]
                    cols = np.minimum(f[:, None] + j[None, :], B.T - 1)
                    room = B.flat - f
                    live = j[None, :] < room[:, None]
                    up = np.where(live, H[s[:, None], cols] - en[:, None], -np.inf)
                    dn = np.where(live, en[:, None] - L[s[:, None], cols], -np.inf)
                    cu, cd = np.maximum.accumulate(up, axis=1), np.maximum.accumulate(dn, axis=1)
                    fu = {k: first_true(up >= k * atr[:, None], 10 ** 6) for k in FT_K}
                    fd = {k: first_true(dn >= k * atr[:, None], 10 ** 6) for k in FT_J}
                    for h in MFE_H:
                        hh = np.maximum(np.minimum(h, room), 1) - 1
                        r_ = np.arange(len(s))
                        mfe, mae = cu[r_, hh], cd[r_, hh]
                        row = dict(symbol=S.sym, tf=tf, layer=lad, pattern=pat + tol_code(tol),
                                   side="long" if side == 1 else "short", horizon_bars=h, n=len(s),
                                   **qstats(mfe / en * 100, "mfe_pct"), **qstats(mae / en * 100, "mae_pct"),
                                   **qstats(mfe / atr, "mfe_atr"), **qstats(mae / atr, "mae_atr"))
                        for k in FT_K:
                            for jj in FT_J:
                                ok = (fu[k] < fd[jj]) & (fu[k] <= hh)
                                row[f"first_{k:g}atr_up_before_{jj:g}atr_down"] = float(ok.mean()) if len(s) else np.nan
                        rows.append(row)
    return rows, max_date


# ---------------------------------------------------------------- placebo
def placebo_run(data, cfgs, days, rng) -> Run:
    """Same symbols, sessions, windows, sides, stop distance (as % of price) and exit as the real signals, but a
    random other minute of the same session inside the same window; market entry at the next open."""
    parts, by_order, tf_of = [], {}, {}
    for sym, cfg in cfgs.items():
        S = data[sym]
        B = S.bars[cfg["tf"]]
        by_order[S.order], tf_of[S.order] = S, cfg["tf"]
        dm = None if days is None else (S.split == 0 if days == "IS" else S.split > 0)
        tt = np.arange(1, B.last_entry)
        pools = {k: tt[B.wid[tt] == k] for k in range(5)}
        for side in (1, -1):
            idx = detect_idx(S, cfg, side)
            s_all, t_all, _ = superset(S, cfg["tf"], side)
            if dm is not None:
                idx = idx[dm[s_all[idx]]]
            E = entry_cache(S, cfg["tf"], side, cfg["entry"], cfg["frac"], stop_mode(cfg))
            ok = E["status"][idx] == TAKEN
            idx = idx[ok]
            s, t = s_all[idx], t_all[idx]
            fd = (E["entry"][idx] - E["stop"][idx]) / np.abs(E["entry"][idx])
            tp = np.full(len(t), -1)
            for k, pool in pools.items():
                m = np.nonzero(B.wid[t] == k)[0]
                if len(pool) < 2 or not len(m):
                    continue
                u = rng.integers(0, len(pool) - 1, len(m))
                pos = np.searchsorted(pool, t[m])
                tp[m] = pool[u + (u >= pos)]
            keep = tp >= 0
            s, tp, fd = s[keep], tp[keep], fd[keep]
            O = view(B, side)[0]
            f = tp + 1
            en = O[s, f]
            st = en - fd * np.abs(en)
            at_ = B.atr[s, tp]
            X = exit_legs(B, side, s, f, en, st, np.zeros(len(s), np.int8), cfg["exit"], at_)
            Ep = dict(status=np.zeros(len(s), np.int8), f=f, entry=en, stop=st, dsize=en - st, ref=en, atr=at_)
            parts.append(assemble(S, dict(cfg, entry="mkt"), side, np.full(len(s), -1), s, tp, Ep, X, cfg["slip"]))
    cand = concat(parts)
    if cand is None:
        return Run(None, np.zeros(0, np.int8), None)
    out = portfolio(cand, by_order, tf_of)
    tk = np.nonzero(out == TAKEN)[0]
    o = np.lexsort((cand["sym"][tk], cand["endc"][tk], cand["date"][tk]))
    return Run(cand, out, {k: v[tk[o]] for k, v in cand.items()})


# ---------------------------------------------------------------- sensitivity
PERTURB = [("M", 3), ("M", 5), ("tol", 0.8), ("tol", 1.2), ("L", 8), ("L", 12), ("vm", 1.2), ("vm", 1.8),
           ("sm", 1.2), ("sm", 1.8), ("frac", 0.28), ("frac", 0.42), ("pad", 0.12), ("pad", 0.18)]


def applicable(cfg, prm):
    lvl = {"L0": 0, "L1": 1, "L2": 2, "L3": 3, "L4": 4, "L4nt": 4}[cfg["ladder"]]
    return {"M": cfg["pattern"] in ("A", "B", "AB"), "tol": cfg["pattern"] in ("A", "AB"),
            "L": cfg["pattern"] in ("A", "AB"), "vm": lvl >= 2, "sm": lvl >= 3, "frac": cfg["entry"] == "lim",
            "pad": stop_mode(cfg)[0] == "struct"}[prm]


def perturbed(cfg, prm, v):
    c = dict(cfg)
    if prm == "tol":
        c["tol"] = (cfg["tol"][0], round(cfg["tol"][1] * v, 8))
    else:
        c[prm] = v
    return c


def sensitivity(data, cfgs, center_name, days="OOS"):
    syms = list(cfgs)
    base = run_portfolio(data, cfgs, days)
    b = stats(base, data, syms, days)
    rows = []
    for prm, v in PERTURB:
        app = [s for s in syms if applicable(cfgs[s], prm)]
        row = dict(center=center_name, param=prm, value=v, applied_to="+".join(app),
                   center_trades=b["trades"], center_exp_R=b["exp_R"], center_pf=b["pf"])
        if not app:
            rows.append(dict(row, note="not applicable to any roster config", cliff=False))
            continue
        r = run_portfolio(data, {s: (perturbed(c, prm, v) if s in app else c) for s, c in cfgs.items()}, days)
        m = stats(r, data, syms, days)
        h1, h2 = stats(r, data, syms, "OOS1" if days == "OOS" else days), stats(r, data, syms, "OOS2" if days == "OOS" else days)
        rows.append(dict(row, trades=m["trades"], exp_R=m["exp_R"], pf=m["pf"], net_usd=m["net_usd"],
                         max_dd_usd=m["max_dd_usd"], net_oos1=h1["net_usd"], net_oos2=h2["net_usd"],
                         cliff=cliff(b["exp_R"], b["pf"], m["exp_R"], m["pf"], m["trades"])))
    return rows


# ---------------------------------------------------------------- data loading (all symbols)
def role_of(sym):
    return "owner" if sym in OWNER4 else ("benchmark" if sym in BENCH4 else "tape")


def load_all(cache, offline, creds, manifest, notes, errors):
    last = None if offline else last_completed_session()
    start = months = None
    if not offline:
        start = (pd.Timestamp(last) - pd.DateOffset(years=YEARS_BACK) + pd.Timedelta(days=1)).date()
        months = month_list(start, last)
        log(f"[dna] window {start}..{last} ({len(months)} months), Alpaca 1Min bars, adjustment=split")
    raws = {}
    for sym in ALL_SYMBOLS:
        try:
            raws[sym] = load_raw(sym, cache, offline, creds, months, last, notes)
        except AlpacaError as e:
            errors.append(f"{sym}: download failed: {e}")
            log(f"  {sym}: download FAILED: {e}")
            raws[sym] = (None, {})
    if offline:
        mx = [pd.to_datetime(int(df["t"].max()), unit="s", utc=True).tz_convert(NY).date()
              for df, _ in raws.values() if df is not None and len(df)]
        if not mx:
            return {}, None, None, None
        last = max(mx)
        start = (pd.Timestamp(last) - pd.DateOffset(years=YEARS_BACK) + pd.Timedelta(days=1)).date()
        log(f"[dna] offline: cache covers up to {last}; window {start}..{last}")
    data, qqq = {}, None
    for i, sym in enumerate(ALL_SYMBOLS):
        df, feeds = raws[sym]
        row = dict(symbol=sym, role=role_of(sym))
        if df is None or not len(df):
            manifest.append(dict(row, feed="MISSING", sessions=0, bars=0, note="no data"))
            continue
        dates, O, H, L, C, V, filled, short, nfill = session_grid(df, start, last)
        feed = "+".join(sorted(set(feeds.values()))) or "?"
        if len(dates) < 40:
            manifest.append(dict(row, feed=feed, sessions=len(dates), bars=int((~filled).sum()),
                                 note="fewer than 40 full sessions; left out"))
            errors.append(f"{sym}: only {len(dates)} full sessions")
            continue
        S = build_sym(sym, i, dates, O, H, L, C, V, filled, feed)
        isd, ood = S.dates[S.split == 0], S.dates[S.split > 0]
        note = []
        if pd.Timestamp(dates[0]) > pd.Timestamp(start) + pd.Timedelta(days=10):
            note.append(f"history starts {ds(dates[0])}, after the window start {start} (new listing/ticker)")
        if "iex" in feed:
            note.append("IEX feed for some months: IEX-only prints, thinner volume, more empty minutes than SIP")
        manifest.append(dict(row, feed=feed, first=ds(dates[0]), last=ds(dates[-1]), sessions=len(dates),
                             bars=int((~filled).sum()), filled_minutes=nfill, dropped_short_sessions=len(short),
                             dropped_dates=";".join(short[:15]) + (" ..." if len(short) > 15 else ""),
                             is_sessions=len(isd), is_first=ds(isd[0]), is_last=ds(isd[-1]),
                             oos_sessions=len(ood), oos_first=ds(ood[0]), oos_last=ds(ood[-1]),
                             oos1_last=ds(S.dates[S.split == 1][-1]), note="; ".join(note)))
        log(f"  {sym}: {feed} {ds(dates[0])}..{ds(dates[-1])} {len(dates)} sessions, {len(short)} short dropped,"
            f" {nfill} filled minutes")
        if sym == TAPE_SYM:
            qqq = S
        else:
            data[sym] = S
    attach_tape(data, qqq)
    if qqq is not None:
        attach_tape({TAPE_SYM: qqq}, qqq)
    else:
        notes.append("QQQ missing: tape breakdowns and the L4 tape filter are unavailable (L4 takes no trades).")
    return data, qqq, start, last


# ---------------------------------------------------------------- outputs
def trades_df(run: Run, data, cfgs, scope):
    tr = run.trades
    if tr is None or not len(tr["sess"]):
        return pd.DataFrame()
    by_order = {data[s].order: s for s in cfgs}
    rows = []
    for k in range(len(tr["sess"])):
        sym = by_order[int(tr["sym"][k])]
        cfg = cfgs[sym]
        S = data[sym]
        B = S.bars[cfg["tf"]]
        w, s, t, f = int(tr["w"][k]), int(tr["sess"][k]), int(tr["t"][k]), int(tr["f"][k])
        sd, en, stp = int(tr["side"][k]), float(tr["entry"][k]), float(tr["stop"][k])
        ex = cfg["exit"]
        ps = parse_exit(ex)
        tgt = (B.vwap[s, t] if ex == "vwap" else en * (1 + sd * SCALE_T1) if ex == "scaled" else
               en + sd * ps["v"] / 100 * en if ps["kind"] == "pct" else en + ps["v"] * (en - stp)
               if ps["kind"] == "R" else en + sd * ps["tp"] * B.atr[s, t] if ps["kind"] == "atrtp" else np.nan)
        rows.append(dict(scope=scope, symbol=sym, tf=cfg["tf"], config=label(cfg), side="long" if sd == 1 else "short",
                         split={0: "IS", 1: "OOS1", 2: "OOS2"}[int(tr["split"][k])],
                         window=WIN_NAMES[int(tr["wid"][k])], date=ds(S.dates[s]),
                         signal_bar=hhmm(t * w), entry_time=hhmm(f * w), entry_price=en, entry_fill=float(tr["ef"][k]),
                         stop=stp, target=float(tgt), exit1_time=hhmm((f + int(tr["j1"][k])) * w),
                         exit1_price=float(tr["px1"][k]), exit1_reason=REASONS[int(tr["r1"][k])],
                         exit2_time=hhmm((f + int(tr["j2"][k])) * w), exit2_price=float(tr["px2"][k]),
                         exit2_reason=REASONS[int(tr["r2"][k])], shares=int(tr["n"][k]),
                         partial_shares=int(tr["p"][k]), pnl=float(tr["pnl"][k]), R=float(tr["R"][k]),
                         costs=float(tr["costs"][k])))
    return pd.DataFrame(rows)


def by_hour(run: Run, data, cfgs, scope):
    tr = run.trades
    rows = []
    if tr is None:
        return rows
    hour = (570 + tr["t"] * tr["w"]) // 60
    by_order = {data[s].order: s for s in cfgs}
    for sp in ("OOS", "IS"):
        for h in sorted(set(hour.tolist())):
            for o_ in [None] + sorted(by_order):
                m = SPLITS[sp](tr["split"]) & (hour == h)
                if o_ is not None:
                    m &= tr["sym"] == o_
                if not m.any():
                    continue
                mm = metrics(tr["pnl"][m], tr["R"][m], tr["Rg"][m], 1)
                mm.pop("trades_per_day")
                rows.append(dict(scope=scope, split=sp, hour=f"{h:02d}:00", stock="ALL" if o_ is None else by_order[o_],
                                 **mm))
    return rows


def md_table(df, cols, fmt="{:.3f}"):
    if df is None or not len(df):
        return "_(none)_\n"
    out = "| " + " | ".join(cols) + " |\n|" + "---|" * len(cols) + "\n"
    for _, r in df.iterrows():
        cells = []
        for c in cols:
            v = r.get(c, "")
            if isinstance(v, (float, np.floating)):
                cells.append("" if not np.isfinite(v) and np.isnan(v) else (fmt.format(v) if np.isfinite(v) else "inf"))
            else:
                cells.append(str(v))
        out += "| " + " | ".join(cells) + " |\n"
    return out


DEFINITIONS = [
    "Bars: Alpaca v2 1Min bars, adjustment=split, feed=sip (iex if sip is refused with 403; see data_manifest.csv), "
    "regular hours only (bar starts 09:30-15:59 ET). Sessions with fewer than 380 one-minute bars are dropped (half "
    "days); missing minutes in kept sessions become flat bars at the previous close with zero volume, flagged, and "
    "never used as signal bars or limit fills. 5m bars are aggregated from the 1m grid, aligned to 09:30.",
    "Split per symbol: in-sample = first 60% of that symbol's sessions; locked OOS = last 40%, halves OOS1/OOS2 by "
    "session count. A portfolio evaluated 'on OOS' uses each symbol's own OOS sessions only.",
    "Indicators are causal and within the session: ATR(14) = simple mean of true range over the last min(14, t+1) bars "
    "(needs >= 5 bars); VWAP from 09:30 with the typical price through bar t; volume baseline = mean volume of bars "
    "t-21..t-2 that exist in the session (needs >= 5), so the two signal bars are never in their own baseline.",
    "Pattern A (long): Close[t-1] < Open[t-M]; min(Low[t-1],Low[t]) is the lowest low of bars t-L+1..t; "
    "|Low[t]-Low[t-1]| <= tol (0.15*ATR or 0.08% of Close[t]). Pattern B: Low[t-1]-Low[t] in [0.05%,0.20%] of "
    "Low[t-1], Close[t] > Low[t-1] and Close[t-1] < Open[t-M]; 'Braw' = B without the prior-move condition. "
    "AB = A or B. Shorts are the exact mirror (computed on negated prices).",
    "Ladder: L0 pattern; L1 + Close>Open and close in the upper half of bar t; L2 + max(Vol[t-1],Vol[t]) >= "
    "1.5*baseline; L3 + Low[t] <= VWAP_t - 1.5*ATR; L4 = L3 within the stock's IS-profitable windows (OD 09:35-10:30, "
    "MD 10:30-14:00, PH 14:00-15:45 by signal-bar start; positive IS expectancy of L3/market/+1.5R/5bps for that "
    "stock, timeframe, pattern and side) plus the QQQ tape filter (longs only if QQQ's 15-minute return > -0.30%, "
    "shorts only if < +0.30%); L4nt = L4 without the tape filter. Windows are frozen from IS.",
    "Entries: market_next_open = Open[t+1] with 2 or 5 bps adverse slippage. limit_retest = Low[t] + 0.35*(Close[t]-"
    "Low[t]) (short mirror), live in bars t+1 and t+2, fills only if a bar's low is strictly below the limit, at the "
    "limit or at the open when the bar opened below it; 0 bps on the entry, exits pay the regime's slippage. "
    "When the limit fills intrabar, a target is not credited in the fill bar (the stop is).",
    "Stop = min(Low[t-1],Low[t]) - 0.15*ATR_t (mirror for shorts). Rejected if its distance from the entry (the limit "
    "price for limit orders) is < 0.12% or > 0.80% of price. Entry already beyond the stop -> skipped_gap.",
    "Exits: +0.5%, +1.0%, +1.5R, +2.0R, VWAP touch (VWAP as of the previous bar's close, counted only while above the "
    "entry for longs), SCALED (50% at +0.5%; the rest's stop moves to entry+0.05% from the next bar; the runner exits "
    "at VWAP touch or +1.2%, whichever first, checked from the next bar). All: max hold = open of bar entry+15 (15 "
    "minutes on 1m, 75 minutes on 5m), flat at the open of the 15:55 bar. Same bar touching stop and target -> stop; "
    "stops fill at the stop or the open if gapped through; targets at the level or the open if gapped beyond.",
    "Sizing: shares = floor($400 / stop distance), capped at $25,000 notional. Portfolio: one position or live order per "
    "symbol, at most 4 concurrent positions across symbols (4 x $25k <= the margin account's intraday buying power), "
    "daily stop -$1,200 on realized + open P&L marked at bar closes (exit costs excluded from marks): when hit, no new "
    "entries that day; open trades keep their rules. Single-stock grid rows apply the same rules to that stock alone.",
    "Costs: IBKR fixed $0.005/share, $1 minimum, 1% of value cap, on every order (a scaled exit is two orders); SEC "
    "$27.80 per $1M of sale proceeds and FINRA TAF $0.000166/share (max $8.30) on every sale, short entries included. "
    "Slippage applies to every market-type fill and to target fills (conservative).",
    "R = net P&L / (shares * |entry fill price before slippage - stop|). exp_R_gross is the same without any costs.",
]


def write_outputs(out_dir, files):
    for name, df in files.items():
        df.to_csv(os.path.join(out_dir, name), index=False, float_format="%.6g")


# ---------------------------------------------------------------- the research
def gate_rules(m, h1, h2, sens_rows):
    sr = [r for r in sens_rows if "note" not in r]
    rules = {
        f"trades >= {GATE['min_trades']}": (m["trades"], m["trades"] >= GATE["min_trades"]),
        f"expectancy >= +{GATE['min_exp_R']}R": (m["exp_R"], bool(np.isfinite(m["exp_R"]) and m["exp_R"] >= GATE["min_exp_R"])),
        f"profit factor >= {GATE['min_pf']}": (m["pf"], bool(np.isfinite(m["pf"]) and m["pf"] >= GATE["min_pf"]
                                                          or m["pf"] == np.inf)),
        "net > 0 in OOS first half": (h1["net_usd"], h1["net_usd"] > 0),
        "net > 0 in OOS second half": (h2["net_usd"], h2["net_usd"] > 0),
        f"max drawdown >= {GATE['max_dd_usd']:.0f} USD": (m["max_dd_usd"], m["max_dd_usd"] >= GATE["max_dd_usd"]),
        "no cliff under +-20% perturbations": (sum(bool(r["cliff"]) for r in sr), not any(r["cliff"] for r in sr)),
    }
    return {k: dict(value=v, passed=bool(p)) for k, (v, p) in rules.items()}, all(p for _, p in rules.values())


def run_research(out_dir, cache, offline, creds=None, small=False, synthetic=False, placebo_reps=PLACEBO_REPS):
    t_start = time.time()
    os.makedirs(out_dir, exist_ok=True)
    os.makedirs(cache, exist_ok=True)
    manifest, notes, errors = [], [], []
    log(f"[dna] data ({'offline/cache' if offline else 'Alpaca download'}) -> {cache}")
    data, qqq, start, last = load_all(cache, offline, creds, manifest, notes, errors)
    pd.DataFrame(manifest).to_csv(os.path.join(out_dir, "data_manifest.csv"), index=False)
    syms = [s for s in TRADED if s in data]
    if not syms:
        errors.append("no traded symbol has data")
        with open(os.path.join(out_dir, "summary.json"), "w") as f:
            json.dump(jsonable(dict(errors=errors, data_manifest=manifest)), f, indent=1)
        log("[dna] ERRORS: " + "; ".join(errors))
        return dict(errors=errors)
    t_data = time.time()

    # ---- Part 1: stock DNA (IS only)
    dna = []
    for s in syms:
        dna += stock_dna(data[s], role_of(s))
    if qqq is not None:
        dna += stock_dna(qqq, "tape")
    dna_df = pd.DataFrame(dna)
    log(f"[dna] part 1: stock_dna {len(dna_df)} rows")
    mm_rows, mm_check = [], {}
    for s in syms:
        r_, mx = mfe_mae(data[s])
        mm_rows += r_
        oos_first = data[s].dates[data[s].split > 0][0]
        mm_check[s] = dict(max_signal_date=None if mx is None else ds(mx), first_oos_session=ds(oos_first),
                           ok=bool(mx is None or mx < oos_first))
    mfe_df = pd.DataFrame(mm_rows)
    if not all(v["ok"] for v in mm_check.values()):
        errors.append("mfe_mae_is.csv used a signal on or after a symbol's first OOS session")
    log(f"[dna] MFE/MAE (IS only): {len(mfe_df)} rows, OOS-leak check {'ok' if all(v['ok'] for v in mm_check.values()) else 'FAILED'}")

    # ---- Part 2: the grid, one stock at a time (L3 first, so the L4 windows exist; L4 configs last)
    cfgs = grid_configs(small)
    cfgs = [c for c in cfgs if not is_l4(c)] + [c for c in cfgs if is_l4(c)]
    if not any(label(c) == label(BASE) for c in cfgs):
        raise RuntimeError("BASE is not in the grid")
    wins, cfg_store, is_rows, oos_rows, cids = {}, {}, [], [], {}
    nd = {(s, sp): n_days(data, [s], sp) for s in syms for sp in SPLITS}

    def evaluate(cfg, s):
        cid = cids.setdefault(label(cfg), len(cids))
        c = dict(cfg, wins=wins.get(wins_key(s, cfg), ((1, ()), (-1, ())))) if is_l4(cfg) else cfg
        run = run_portfolio(data, {s: c}, None, alt_unfilled=c["entry"] == "lim")
        if cfg["ladder"] == "L3" and cfg["entry"] == "mkt" and cfg["exit"] == "R1.5" and cfg["slip"] == 5:
            wins[wins_key(s, cfg)] = windows_from_l3(run)
        cfg_store[(s, cid)] = c
        meta = dict(config_id=cid, stock=s, role=role_of(s), tf=c["tf"], pattern=c["pattern"],
                    tol=tol_code(c["tol"]).lstrip("@"), ladder=c["ladder"], entry=c["entry"], exit=c["exit"],
                    exit_family=exit_family(c["exit"]), slip_bps=c["slip"], l4_windows=wins_text(c), config=label(c))
        for side in SIDES:
            is_rows.append(dict(meta, split="IS", side=side, **stats(run, data, [s], "IS", side, ndays=nd[(s, "IS")])))
            oos_rows.append(dict(meta, split="OOS", side=side, **stats(run, data, [s], "OOS", side, ndays=nd[(s, "OOS")])))
        for sp in ("OOS1", "OOS2"):
            oos_rows.append(dict(meta, split=sp, side="all", **stats(run, data, [s], sp, "all", ndays=nd[(s, sp)])))

    def is_best(rows_df, stock=None):
        e = rows_df[(rows_df["side"] == "all") & (rows_df["slip_bps"] == SELECT_SLIP) &
                    (rows_df["trades"] >= MIN_IS_TRADES)]
        if stock is not None:
            e = e[e["stock"] == stock]
        return e.sort_values(["exp_R", "pf", "config_id"], ascending=[False, False, True])

    t0 = time.time()
    for k, cfg in enumerate(cfgs):
        for s in syms:
            evaluate(cfg, s)
        if (k + 1) % 60 == 0 or k + 1 == len(cfgs):
            el = time.time() - t0
            log(f"[dna] grid stage 1 (fixed exits): {k + 1}/{len(cfgs)} configs x {len(syms)} stocks, {el:.0f}s "
                f"(eta {el / (k + 1) * (len(cfgs) - k - 1):.0f}s)")
    # stage 2: the ATR exit families (12 SL/TP combos + 8 trails). Full mode: every stage-1 signal/entry
    # combination at 5 bps (the selection regime), plus 2 bps on each stock's IS-best combination and BASE's.
    # Staged mode (fallback when stage 1 was slow, and the selftest): only those combinations, both regimes.
    stage1_s = time.time() - t0
    atr_mode = "full_cross_5bps" if (not small and stage1_s < STAGE2_FULL_BUDGET_S) else "staged"
    if atr_mode == "full_cross_5bps":
        tmpl = [c for c in cfgs if c["exit"] == "R1.5" and c["slip"] == SELECT_SLIP]
        for k, cfg in enumerate(tmpl):
            for ex in ATR_EXITS:
                for s in syms:
                    evaluate(dict(cfg, exit=ex), s)
            if (k + 1) % 30 == 0 or k + 1 == len(tmpl):
                log(f"[dna] grid stage 2 (ATR exits, 5 bps): {k + 1}/{len(tmpl)} combos x {len(ATR_EXITS)} exits, "
                    f"{time.time() - t0:.0f}s")
    stage1_is = pd.DataFrame(is_rows)
    combo_keys = ("tf", "pattern", "tol", "ladder", "entry")
    stage2 = {}
    for s in syms:
        combos = [{k: BASE[k] for k in combo_keys}]
        b = is_best(stage1_is, s)
        if len(b):
            bc = cfg_store[(s, int(b.iloc[0]["config_id"]))]
            if {k: bc[k] for k in combo_keys} != combos[0]:
                combos.append({k: bc[k] for k in combo_keys})
        stage2[s] = [label(dict(DEFAULTS, **cb, exit="*", slip=5)) for cb in combos]
        for cb in combos:
            for ex in ((ATR_EXITS[0], ATR_EXITS[-1]) if small else ATR_EXITS):
                for sl in ((5,) if small else (2,) if atr_mode == "full_cross_5bps" else SLIPS):
                    evaluate(dict(DEFAULTS, **cb, exit=ex, slip=sl), s)
    log(f"[dna] grid stage 2 (ATR exits, mode {atr_mode}) done, {time.time() - t0:.0f}s total grid time")
    is_df, oos_df = pd.DataFrame(is_rows), pd.DataFrame(oos_rows)
    n_evals = int((is_df["side"] == "all").sum())

    # ---- selection on IS only: each stock's best config (exit family included), then the roster
    best = is_best(is_df).groupby("stock", sort=False).head(1).sort_values("exp_R", ascending=False)
    qual = best[(best["exp_R"] >= GATE["min_exp_R"]) & ((best["pf"] >= GATE["min_pf"]) | np.isinf(best["pf"]))]
    roster_df = qual.head(ROSTER_MAX)
    roster = {r.stock: cfg_store[(r.stock, int(r.config_id))] for r in roster_df.itertuples()}
    log(f"[dna] IS selection: {len(best)} stocks with >= {MIN_IS_TRADES} IS trades in some config; "
        f"roster = {list(roster) or 'EMPTY'}")

    # ---- BASE on OOS (all 8 stocks as one portfolio) and its sensitivity
    base_cfgs = {s: dict(BASE) for s in syms}
    base_oos = run_portfolio(data, base_cfgs, "OOS")
    base_sens = sensitivity(data, base_cfgs, "BASE_all_stocks")
    bm = {sp: stats(base_oos, data, syms, sp) for sp in ("OOS", "OOS1", "OOS2")}
    base_gate, base_pass = gate_rules(bm["OOS"], bm["OOS1"], bm["OOS2"], base_sens)

    # ---- the frozen roster, once on OOS
    sens_rows = list(base_sens)
    gate = dict(passed=False, roster=list(roster), reason="")
    roster_oos = None
    if roster:
        rs = list(roster)
        roster_oos = run_portfolio(data, roster, "OOS", alt_unfilled=True)
        roster_is = run_portfolio(data, roster, "IS")
        rm = {sp: stats(roster_oos, data, rs, sp) for sp in ("OOS", "OOS1", "OOS2")}
        rsens = sensitivity(data, roster, "roster")
        sens_rows = rsens + sens_rows
        rules, ok = gate_rules(rm["OOS"], rm["OOS1"], rm["OOS2"], rsens)
        gate.update(passed=ok, rules=rules, oos=rm, is_portfolio=stats(roster_is, data, rs, "IS"),
                    configs={s: label(c) for s, c in roster.items()},
                    l4_windows={s: wins_text(c) for s, c in roster.items() if is_l4(c)},
                    reason="all rules passed" if ok else "failed: " + ", ".join(k for k, v in rules.items()
                                                                                if not v["passed"]))
    else:
        gate["reason"] = (f"no stock's IS-best config reached >= {GATE['min_exp_R']}R and PF >= {GATE['min_pf']} with "
                          f">= {MIN_IS_TRADES} IS trades: nothing to evaluate on OOS (FAIL)")
    log(f"[dna] GATE: {'PASS' if gate['passed'] else 'FAIL'} - {gate['reason']}")

    # ---- placebo (random minutes, same sessions/windows/sides/stop distance/exit)
    pl_cfgs = roster if roster else base_cfgs
    pl_name = "roster" if roster else "BASE_all_stocks"
    placebo = dict(target=pl_name, reps=placebo_reps)
    for days in ("OOS", "IS"):
        real = run_portfolio(data, pl_cfgs, days)
        rm_ = stats(real, data, list(pl_cfgs), days)
        exps = []
        for rep in range(placebo_reps):
            pr = placebo_run(data, pl_cfgs, days, np.random.default_rng(20261211 + rep))
            exps.append(stats(pr, data, list(pl_cfgs), days)["exp_R"])
        e = np.array([x for x in exps if np.isfinite(x)])
        placebo[days] = dict(signal_trades=rm_["trades"], signal_exp_R=rm_["exp_R"],
                             placebo_mean_exp_R=float(e.mean()) if len(e) else None,
                             placebo_p05=float(np.percentile(e, 5)) if len(e) else None,
                             placebo_p95=float(np.percentile(e, 95)) if len(e) else None,
                             share_of_placebos_at_or_above_signal=float((e >= rm_["exp_R"]).mean()) if len(e) and
                             np.isfinite(rm_["exp_R"]) else None)
    log(f"[dna] placebo ({pl_name}, OOS): signal {placebo['OOS']['signal_exp_R']}, placebo mean "
        f"{placebo['OOS']['placebo_mean_exp_R']}")

    # ---- best OOS config (information only: selected on OOS)
    oe = oos_df[(oos_df["side"] == "all") & (oos_df["split"] == "OOS") & (oos_df["slip_bps"] == SELECT_SLIP)
                & (oos_df["trades"] >= MIN_IS_TRADES)]
    best_oos = None
    if len(oe):
        b = oe.sort_values(["exp_R", "config_id"], ascending=[False, True]).iloc[0]
        best_oos = dict(flag="selected on OOS - not a valid pass", stock=b["stock"], config=b["config"],
                        trades=int(b["trades"]), exp_R=b["exp_R"], pf=b["pf"], net_usd=b["net_usd"])
    per_stock_best_oos = [dict(flag="selected on OOS - not a valid pass", stock=r.stock, config=r.config,
                               trades=int(r.trades), exp_R=r.exp_R, pf=r.pf)
                          for r in oe.sort_values(["exp_R", "config_id"], ascending=[False, True])
                          .groupby("stock", sort=False).head(1).itertuples()]

    # ---- by stock / by hour / trades sample
    bs = []
    base_lab = label(BASE)
    sub = oos_df[oos_df["config"] == base_lab]
    for r in sub.to_dict("records"):
        bs.append(dict(scope="BASE single-stock", **{k: r[k] for k in ["stock", "config", "split", "side"]},
                       **{k: r[k] for k in METRIC_COLS + COUNT_COLS}))
    for scope, run, cf in [("BASE portfolio (8 stocks)", base_oos, base_cfgs)] + \
            ([("ROSTER portfolio (frozen on IS)", roster_oos, roster)] if roster else []):
        for st in [None] + list(cf):
            for sp in ("OOS", "OOS1", "OOS2"):
                for side in (SIDES if sp == "OOS" else ["all"]):
                    m = stats(run, data, list(cf) if st is None else [st], sp, side,
                              orders=None if st is None else [data[st].order])
                    bs.append(dict(scope=scope, stock="PORTFOLIO" if st is None else st,
                                   config=("mixed" if st is None else label(cf[st])), split=sp, side=side, **m))
    by_stock = pd.DataFrame(bs)
    bh = by_hour(base_oos, data, base_cfgs, "BASE portfolio") + (by_hour(roster_oos, data, roster, "ROSTER portfolio")
                                                                 if roster else [])
    tds = [trades_df(roster_oos, data, roster, "ROSTER")] if roster else []
    tds.append(trades_df(base_oos, data, base_cfgs, "BASE portfolio"))
    tdf = pd.concat([t for t in tds if len(t)], ignore_index=True) if any(len(t) for t in tds) else pd.DataFrame()
    tdf = tdf[tdf["split"].isin(["OOS1", "OOS2"])] if len(tdf) else tdf
    if len(tdf) > 5000:
        tdf = tdf.iloc[np.linspace(0, len(tdf) - 1, 5000).round().astype(int)]
    sens_df = pd.DataFrame(sens_rows)

    write_outputs(out_dir, {"stock_dna.csv": dna_df, "mfe_mae_is.csv": mfe_df, "strategy_is_results.csv": is_df,
                            "strategy_oos_results.csv": oos_df, "by_stock_oos.csv": by_stock,
                            "by_hour_oos.csv": pd.DataFrame(bh), "sensitivity_oos.csv": sens_df,
                            "trades_oos_sample.csv": tdf})

    # ---- summary.json + README draft
    l4w = {f"{k[0]}|{k[1]}|{k[2]}{tol_code(k[3])}": wins_text(dict(wins=v)) for k, v in wins.items()}
    settings = dict(window=[str(start), str(last)], symbols_traded=syms, owner4=list(OWNER4), bench4=list(BENCH4),
                    tape=TAPE_SYM, is_frac=IS_FRAC, max_hold_bars=MAX_HOLD, risk_usd=RISK_USD,
                    notional_cap=NOTIONAL_CAP, max_concurrent=MAX_CONCURRENT, daily_stop=DAILY_STOP,
                    stop_distance_bounds=[DIST_MIN, DIST_MAX], costs=asdict(COSTS), gate=GATE,
                    min_is_trades=MIN_IS_TRADES, roster_max=ROSTER_MAX, synthetic=synthetic, small_grid=small,
                    generated_utc=dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
                    pandas=pd.__version__, numpy=np.__version__)
    base_rows = by_stock[by_stock["scope"] == "BASE single-stock"]
    counts = dict(grid_configs_stage1=len(cfgs), distinct_config_labels=len(cids), stocks=len(syms),
                  stock_config_evaluations=n_evals,
                  stage2_atr_exit_evaluations=n_evals - len(cfgs) * len(syms),
                  selection_eligible_evaluations=int(((is_df["side"] == "all") & (is_df["slip_bps"] == SELECT_SLIP)).sum()),
                  sensitivity_runs=sum(1 for r in sens_rows if "note" not in r),
                  grid_dims=dict(tf=list(TFS), patterns=[p + tol_code(t) for p, t in PATTERNS], ladder=list(LADDER),
                                 entries=list(ENTRIES), exits=list(EXITS), slip_bps=list(SLIPS),
                                 stage2_atr_exits=list(ATR_EXITS)) if not small else
                  "reduced selftest grid")
    blob = dict(settings=settings, base=dict(BASE, label=base_lab), definitions=DEFINITIONS, notes=notes,
                errors=errors, counts=counts, l4_windows_from_IS=l4w, mfe_mae_is_check=mm_check,
                atr_exit_mode=atr_mode, atr_exit_staged_combos=stage2,
                is_selection=dict(per_stock_best=best[["stock", "config", "exit", "exit_family", "trades", "exp_R",
                                                       "pf", "net_usd"]]
                                  .to_dict("records"), roster=roster_df[["stock", "config", "trades", "exp_R", "pf"]]
                                  .to_dict("records")),
                gate=gate, base_oos=dict(portfolio=bm, gate_rules_info_only=base_gate, passes_info_only=base_pass,
                                         per_stock=base_rows[(base_rows["split"] == "OOS") & (base_rows["side"] == "all")]
                                         [["stock", "trades", "exp_R", "pf", "net_usd", "max_dd_usd"]].to_dict("records")),
                placebo=placebo, best_oos_info_only=dict(overall=best_oos, per_stock=per_stock_best_oos),
                sensitivity=sens_rows, data_manifest=manifest,
                runtime_s=dict(data=round(t_data - t_start, 1), total=round(time.time() - t_start, 1)),
                files=["stock_dna.csv", "strategy_is_results.csv", "strategy_oos_results.csv", "by_stock_oos.csv",
                       "by_hour_oos.csv", "sensitivity_oos.csv", "trades_oos_sample.csv", "data_manifest.csv",
                       "summary.json", "README_draft.md", "run.log", "mfe_mae_is.csv"])
    with open(os.path.join(out_dir, "summary.json"), "w") as f:
        json.dump(jsonable(blob), f, indent=1, allow_nan=False)
    write_readme(out_dir, blob, manifest, best, roster_df, by_stock, sens_df, dna_df, is_df)
    log(f"[dna] done in {time.time() - t_start:.0f}s; outputs in {out_dir}")
    if errors:
        log("[dna] ERRORS:\n  " + "\n  ".join(errors))
    return dict(errors=errors, data=data, qqq=qqq, gate=gate, roster=roster, base_oos=base_oos, is_df=is_df, oos_df=oos_df,
                placebo=placebo, wins=wins, cfgs=cfgs, summary=blob)


def write_readme(out_dir, blob, manifest, best, roster_df, by_stock, sens_df, dna_df, is_df):
    g = blob["gate"]
    L = ["# DNA scalp research (draft)", "",
         "Read-only backtest: 1-minute and 5-minute reversal scalps (Pattern A tweezer floor, Pattern B liquidity sweep) "
         "on the owner's 4 stocks plus 4 benchmarks, QQQ as tape context. Nothing here trades.", "",
         f"Window {blob['settings']['window'][0]} .. {blob['settings']['window'][1]}; per symbol IS = first 60% of "
         "sessions, locked OOS = last 40%. Synthetic data!" if blob["settings"]["synthetic"] else
         f"Window {blob['settings']['window'][0]} .. {blob['settings']['window'][1]}; per symbol IS = first 60% of "
         "sessions, locked OOS = last 40%.", "", "## Data", "",
         md_table(pd.DataFrame(manifest), ["symbol", "role", "feed", "first", "last", "sessions", "bars",
                                           "dropped_short_sessions", "is_last", "note"]),
         "## Method", ""] + [f"- {d}" for d in DEFINITIONS] + [
         "", f"BASE (declared before results): `{blob['base']['label']}` (1m, Pattern A M=4 L=10 tol 0.15*ATR, ladder L2,"
         " market next open, 5 bps/side, exit +1.5R).", "",
         f"Grid: stage 1 = {blob['counts']['grid_configs_stage1']} configs x {blob['counts']['stocks']} stocks "
         "(fixed exit families, full cross-product); stage 2 = the 20 ATR exits (SL/TP and trail), mode "
         f"`{blob['atr_exit_mode']}`: 'full_cross_5bps' = on every stage-1 signal/entry combination at 5 bps, plus "
         "2 bps on each stock's IS-best combination and BASE's; 'staged' = only those combinations, both regimes. "
         f"{blob['counts']['stock_config_evaluations']} stock-config evaluations in all "
         f"({blob['counts']['selection_eligible_evaluations']} at 5 bps eligible for selection), plus "
         f"{blob['counts']['sensitivity_runs']} sensitivity portfolio runs. Full cross-product of timeframe x pattern x "
         "ladder x entry x exit x slippage at default parameters; the numeric parameters (M, tol, L, volume and stretch "
         "multipliers, limit fraction, stop pad) are varied one at a time in the sensitivity runs only.", "",
         "## IS selection (the only selection step)", "",
         md_table(best, ["stock", "config", "exit_family", "trades", "exp_R", "pf", "net_usd"]),
         f"Roster (IS exp >= +0.08R, PF >= 1.2, top 4): {', '.join(g.get('roster') or []) or 'EMPTY'}", "",
         "## Pre-committed gate on locked OOS", "", f"**{'PASS' if g['passed'] else 'FAIL'}** - {g['reason']}", ""]
    if g.get("rules"):
        L.append(md_table(pd.DataFrame([dict(rule=k, value=v["value"], passed=v["passed"]) for k, v in g["rules"].items()]),
                          ["rule", "value", "passed"]))
    bo = blob["base_oos"]
    L += ["## BASE on OOS (all 8 stocks)", "",
          md_table(pd.DataFrame([dict(split=k, **v) for k, v in bo["portfolio"].items()]),
                   ["split", "trades", "exp_R", "exp_R_gross", "pf", "net_usd", "max_dd_usd", "win_rate"]),
          md_table(pd.DataFrame(bo["per_stock"]), ["stock", "trades", "exp_R", "pf", "net_usd", "max_dd_usd"]),
          "## Ladder: marginal value of each layer (IS, 1m, market, +1.5R, 5 bps, all stocks pooled by mean)", ""]
    lad = is_df[(is_df["side"] == "all") & (is_df["entry"] == "mkt") & (is_df["exit"] == "R1.5") &
                (is_df["slip_bps"] == 5) & (is_df["tf"] == "1m")]
    if len(lad):
        agg = lad.groupby(["pattern", "tol", "ladder"], sort=False).agg(trades=("trades", "sum"),
                                                                       exp_R=("exp_R", "mean")).reset_index()
        L.append(md_table(agg, ["pattern", "tol", "ladder", "trades", "exp_R"]))
    pl = blob["placebo"]
    L += ["## Placebo", "", f"Target: {pl['target']}, {pl['reps']} seeded repetitions.", "",
          md_table(pd.DataFrame([dict(days=k, **v) for k, v in pl.items() if k in ("OOS", "IS")]),
                   ["days", "signal_trades", "signal_exp_R", "placebo_mean_exp_R", "placebo_p05", "placebo_p95"]),
          "## Sensitivity (OOS)", "",
          md_table(sens_df, ["center", "param", "value", "applied_to", "trades", "exp_R", "pf", "cliff"]),
          "## Best OOS config - selected on OOS, NOT a valid pass", ""]
    bo2 = blob["best_oos_info_only"]["overall"]
    L.append(f"{bo2}" if bo2 else "_(none with enough trades)_")
    L += ["", "## Stock DNA (IS)", "",
          md_table(dna_df[dna_df["metric"].isin(["avg_daily_range_pct", "atr14_pct"])], ["symbol", "tf", "metric", "value"]),
          "Bounce table: stock_dna.csv (metric bounce_after_patternA_L0)."]
    with open(os.path.join(out_dir, "README_draft.md"), "w") as f:
        f.write("\n".join(L) + "\n")


# ---------------------------------------------------------------- synthetic data (self-test only)
PLANTED = ("PLTR", "TQQQ", "SNDK", "INTC", "NVDA", "TSLA")    # AMD, COIN, QQQ are pure random walks


def synth_session(rng, p0, edge):
    """One deterministic 390-minute session; with edge, Pattern A floors/tops (L1+L2+L3 shape) followed by drift."""
    T = 390
    r = rng.normal(0, 0.0006, T)
    vol = 1e5 * (1 + np.abs(rng.normal(0, 0.5, T)))
    evs = []
    if edge:
        for t in range(30, 360, 45):
            evs.append((t + int(rng.integers(-5, 6)), 1 if rng.random() < 0.5 else -1))
    for t, sd in evs:
        r[t - 7:t - 1] = -sd * 0.0022
        r[t - 1] = -sd * 0.0004
        r[t] = sd * 0.0012
        r[t + 1:t + 21] += sd * 0.0010
    C = p0 * np.exp(np.cumsum(r))
    O = np.r_[p0, C[:-1]]
    H = np.maximum(O, C) * (1 + np.abs(rng.normal(0, 0.0003, T)))
    L = np.minimum(O, C) * (1 - np.abs(rng.normal(0, 0.0003, T)))
    for t, sd in evs:
        if sd > 0:
            lo = L[t - 9:t + 1].min() * (1 - 0.0003)
            L[t - 1] = lo
            L[t] = min(lo * (1 + 0.0001), min(O[t], C[t]))
            H[t] = max(O[t], C[t]) + 0.1 * (C[t] - L[t])
        else:
            hi = H[t - 9:t + 1].max() * (1 + 0.0003)
            H[t - 1] = hi
            H[t] = max(hi * (1 - 0.0001), max(O[t], C[t]))
            L[t] = min(O[t], C[t]) - 0.1 * (H[t] - C[t])
        vol[t - 1] = vol[t] = 6e5
    H = np.maximum(H, np.maximum(O, C))
    L = np.minimum(L, np.minimum(O, C))
    return O, H, L, C, np.round(vol)


def write_synthetic(cache, n_days, end="2026-11-30"):
    """Synthetic 1m RTH bars for all symbols written in the cache format (closed months, feed 'sip').
    One half day (dropped), SNDK starts late, a few missing minutes in one PLTR session."""
    os.makedirs(cache, exist_ok=True)
    days = pd.bdate_range(end=end, periods=n_days)
    half = days[n_days // 3]
    rng = np.random.default_rng(424242)
    p0s = dict(PLTR=150.0, TQQQ=80.0, SNDK=60.0, INTC=30.0, NVDA=180.0, TSLA=400.0, AMD=160.0, COIN=300.0, QQQ=520.0)
    mins = np.arange(390)
    for sym in ALL_SYMBOLS:
        p = p0s[sym]
        recs = []
        first = int(n_days * 0.35) if sym == "SNDK" else 0
        for k, d in enumerate(days):
            O, H, L, C, V = synth_session(rng, p * (1 + rng.normal(0, 0.003)), sym in PLANTED)
            p = C[-1]
            if k < first:
                continue
            keep = mins < (210 if d == half else 390)
            if sym == "PLTR" and k == n_days // 2:
                keep &= ~np.isin(mins, (100, 101, 250, 251, 300))
            ts = pd.DatetimeIndex(d + pd.to_timedelta(570 + mins[keep], unit="m")).tz_localize(NY)
            recs.append(pd.DataFrame({"t": (ts - pd.Timestamp("1970-01-01", tz="UTC")) // pd.Timedelta("1s"),
                                      "o": O[keep], "h": H[keep], "l": L[keep], "c": C[keep],
                                      "v": V[keep].astype("int64")}))
        df = pd.concat(recs, ignore_index=True)
        ym = pd.to_datetime(df["t"], unit="s", utc=True).dt.tz_convert(NY).dt.strftime("%Y-%m")
        for m, g in df.groupby(ym):
            write_month(os.path.join(cache, f"{sym}_{m}_sip.csv.gz"), g.round(4))


# ---------------------------------------------------------------- self-checks
def tiny(mods=None, n=1):
    """A flat 1m session at 100 (high/low +-0.05), with per-bar overrides {bar: (o, h, l, c)}."""
    O = np.full((n, 390), 100.0)
    C = O.copy()
    H, L = O + 0.05, O - 0.05
    for b, (o, h, lo, c) in (mods or {}).items():
        O[0, b], H[0, b], L[0, b], C[0, b] = o, h, lo, c
    return make_bars(O, H, L, C, np.full((n, 390), 1000.0), np.zeros((n, 390), bool), "1m")


def check_costs():
    ok = True
    c = COSTS
    fill = 400.0 * (1 - 0.0005)
    comm, fees = c.commission(1000, fill), c.sell_fees(1000, fill)
    hand = 5.00 + 399_800 * 27.80 / 1e6 + 0.166
    ok &= abs(comm - 5.0) < 1e-9 and abs(comm + fees - hand) < 1e-9
    ok &= abs(c.commission(100, 50.025) - 1.0) < 1e-12 and abs(c.commission(1, 20.0) - 0.20) < 1e-12
    ok &= abs(c.sell_fees(100_000, 10.0) - (27.80 + 8.30)) < 1e-9
    rng = np.random.default_rng(1)
    sh, px = rng.integers(1, 200_000, 500), rng.uniform(1, 500, 500)
    ok &= np.allclose(c.vcomm(sh, px), [c.commission(a, b) for a, b in zip(sh, px)], rtol=0, atol=1e-9)
    ok &= np.allclose(c.vfees(sh, px), [c.sell_fees(a, b) for a, b in zip(sh, px)], rtol=0, atol=1e-9)
    # long round trip: 200 sh, entry 50 (+5 bps), exit 51 (-5 bps)
    pr = price_trades(np.array([1]), np.array([200]), np.array([50.0]), np.array([49.5]), np.array([51.0]),
                      np.array([51.0]), np.array([TGT_R], np.int8), 0.0005, 0.0005)
    ef, xf = 50 * 1.0005, 51 * 0.9995
    hand_l = 200 * (xf - ef) - c.commission(200, ef) - c.commission(200, xf) - c.sell_fees(200, xf)
    ok &= abs(pr["pnl"][0] - hand_l) < 1e-9 and abs(pr["R"][0] - hand_l / (200 * 0.5)) < 1e-12
    # short round trip: sell 300 @ 20 (-5 bps), buy back @ 19.8 (+5 bps); fees on the short sale
    pr = price_trades(np.array([-1]), np.array([300]), np.array([20.0]), np.array([20.1]), np.array([19.8]),
                      np.array([19.8]), np.array([TGT_R], np.int8), 0.0005, 0.0005)
    ef, xf = 20 * 0.9995, 19.8 * 1.0005
    hand_s = 300 * (ef - xf) - c.commission(300, ef) - c.commission(300, xf) - c.sell_fees(300, ef)
    ok &= abs(pr["pnl"][0] - hand_s) < 1e-9
    # scaled: 101 shares -> 50 at the partial, 51 runner: three orders, two sales
    pr = price_trades(np.array([1]), np.array([101]), np.array([100.0]), np.array([99.5]), np.array([100.5]),
                      np.array([100.05]), np.array([PART_R], np.int8), 0.0, 0.0002)
    x1, x2 = 100.5 * 0.9998, 100.05 * 0.9998
    hand_sc = (50 * (x1 - 100) + 51 * (x2 - 100) - c.commission(101, 100.0) - c.commission(50, x1)
               - c.commission(51, x2) - c.sell_fees(50, x1) - c.sell_fees(51, x2))
    ok &= abs(pr["pnl"][0] - hand_sc) < 1e-9 and pr["p"][0] == 50
    log(f"  costs: scalar hand checks, vector == scalar, long {hand_l:.4f}, short {hand_s:.4f}, scaled {hand_sc:.4f}"
        f" -> {'ok' if ok else 'FAIL'}")
    return bool(ok)


def check_exit_rules():
    ok = True
    one = lambda a: np.array([a])  # noqa: E731
    f, en, st = one(10), one(100.0), one(99.5)
    z = np.zeros(1, np.int8)
    a1 = one(0.1)
    # (1) same bar touches stop and the +1.5R target -> stop at the stop price
    B = tiny({12: (100.0, 101.0, 99.4, 100.0)})
    r = exit_legs(B, 1, one(0), f, en, st, z, "R1.5", a1)
    ok &= r[2][0] == STOP_R and abs(r[1][0] - 99.5) < 1e-12 and r[0][0] == 2
    # (2) gap through the stop -> fill at the open
    B = tiny({12: (99.0, 99.1, 98.9, 99.0)})
    r = exit_legs(B, 1, one(0), f, en, st, z, "R1.5", a1)
    ok &= r[2][0] == STOP_R and abs(r[1][0] - 99.0) < 1e-12
    # (3) gap beyond the target -> fill at the (better) open
    B = tiny({12: (101.0, 101.2, 100.9, 101.0)})
    r = exit_legs(B, 1, one(0), f, en, st, z, "R1.5", a1)
    ok &= r[2][0] == TGT_R and abs(r[1][0] - 101.0) < 1e-12
    # (4) nothing hit -> open of bar entry+15
    r = exit_legs(tiny(), 1, one(0), f, en, st, z, "R1.5", a1)
    ok &= r[2][0] == HOLD_R and r[0][0] == 15
    # (5) short mirror of (1): view negates prices, stop above, target below
    B = tiny({12: (100.0, 100.6, 99.0, 100.0)})
    r = exit_legs(B, -1, one(0), f, one(-100.0), one(-100.5), z, "R1.5", a1)
    ok &= r[2][0] == STOP_R and abs(-r[1][0] - 100.5) < 1e-12
    log(f"  exit rules: same-bar stop+target -> stop, gaps, max hold, short mirror -> {'ok' if ok else 'FAIL'}")
    return bool(ok)


def check_scaled():
    ok = True
    one = lambda a: np.array([a])  # noqa: E731
    f, en, st, z = one(10), one(100.0), one(99.5), np.zeros(1, np.int8)
    B = tiny({11: (100.1, 100.6, 99.9, 100.3), 12: (100.2, 100.3, 100.04, 100.1)})
    j1, p1, r1, j2, p2, r2 = exit_legs(B, 1, one(0), f, en, st, z, "scaled", one(0.1))
    ok &= (j1[0], r1[0], j2[0], r2[0]) == (1, PART_R, 2, RUNSTOP_R)
    ok &= abs(p1[0] - 100.5) < 1e-12 and abs(p2[0] - 100.05) < 1e-12
    # partial bar also touching the original stop -> everything stopped
    B = tiny({11: (100.1, 100.6, 99.4, 100.3)})
    j1, p1, r1, j2, p2, r2 = exit_legs(B, 1, one(0), f, en, st, z, "scaled", one(0.1))
    ok &= r1[0] == STOP_R and r2[0] == STOP_R and abs(p2[0] - 99.5) < 1e-12
    # the breakeven stop is not active in the partial bar itself (bar 11 dips below it); the runner's VWAP target
    # (VWAP above the entry) is touched in bar 12, which opened above it -> filled at that open
    B = tiny({11: (100.1, 100.6, 100.02, 100.3), 12: (100.3, 100.4, 100.2, 100.3)})
    j1, p1, r1, j2, p2, r2 = exit_legs(B, 1, one(0), f, en, st, z, "scaled", one(0.1))
    ok &= r1[0] == PART_R and r2[0] == TGT_R and abs(p2[0] - 100.3) < 1e-12 and j2[0] == 2 and B.vwap[0, 11] > 100
    # entry 100.1 above VWAP: VWAP is not a target, the runner exits at +1.2%
    en2 = one(100.1)
    B = tiny({11: (100.2, 100.7, 100.12, 100.3), 12: (100.3, 100.4, 100.2, 100.3), 13: (100.3, 101.5, 100.2, 101.0)})
    j1, p1, r1, j2, p2, r2 = exit_legs(B, 1, one(0), f, en2, st, z, "scaled", one(0.1))
    ok &= (r1[0], r2[0], j2[0]) == (PART_R, TGT_R, 3) and abs(p2[0] - 100.1 * 1.012) < 1e-9 and B.vwap[0, 12] < 100.1
    log(f"  scaled exit: partial, runner breakeven stop from the next bar, runner +1.2% -> {'ok' if ok else 'FAIL'}")
    return bool(ok)


def check_trail_and_atr():
    ok = True
    one = lambda a: np.array([a])  # noqa: E731
    f, en, st, z = one(10), one(100.0), one(99.5), np.zeros(1, np.int8)
    # reaches +1R (100.5) in bar 11; bar 11's own low below the new trail does NOT exit; bar 12 exits at the trail
    B = tiny({11: (100.2, 100.6, 100.42, 100.5), 12: (100.55, 100.56, 100.40, 100.45)})
    lvl = 100.6 - 1.0 * B.atr[0, 11]
    j, px, r, *_ = exit_legs(B, 1, one(0), f, en, st, z, "trail:s:1:15", one(B.atr[0, 9]))
    ok &= r[0] == TRAIL_R and j[0] == 2 and abs(px[0] - lvl) < 1e-12
    # never reaches +1R: the same dip does not stop it out
    B = tiny({11: (100.2, 100.45, 100.42, 100.4), 12: (100.35, 100.4, 100.30, 100.35)})
    j, px, r, *_ = exit_legs(B, 1, one(0), f, en, st, z, "trail:s:1:15", one(B.atr[0, 9]))
    ok &= r[0] == HOLD_R and j[0] == 15
    j, px, r, *_ = exit_legs(B, 1, one(0), f, en, st, z, "trail:s:1:30", one(B.atr[0, 9]))
    ok &= r[0] == HOLD_R and j[0] == 30
    # ATR SL/TP: market entry at Open[t+1], stop = entry - 1.5*ATR_t, target = entry + 3*ATR_t
    B = tiny({20: (100.0, 100.05, 99.95, 100.0), 23: (100.1, 101.0, 100.05, 100.9)})
    E = entry_stop(B, 1, one(0), one(20), "mkt", None, ("atr", 1.5))
    a = B.atr[0, 20]
    ok &= abs(E["stop"][0] - (100.0 - 1.5 * a)) < 1e-12 and E["f"][0] == 21
    rel = 1.5 * a / 100
    exp_status = TAKEN if DIST_MIN <= rel <= DIST_MAX else REJECT
    ok &= E["status"][0] == exp_status
    j, px, r, *_ = exit_legs(B, 1, one(0), E["f"], E["entry"], E["stop"], z, "atr1.5x3", one(a))
    ok &= r[0] == TGT_R and abs(px[0] - (100.0 + 3 * a)) < 1e-12
    log(f"  ATR trail (only after +1R, from the next bar; 15/30-bar hold) and ATR SL/TP math -> {'ok' if ok else 'FAIL'}")
    return bool(ok)


def check_limit_and_reject():
    ok = True
    one = lambda a: np.array([a])  # noqa: E731
    base = {19: (100.0, 100.05, 99.8, 100.0), 20: (99.9, 100.25, 99.8, 100.2)}
    lim = 99.8 + 0.35 * (100.2 - 99.8)
    # bar 21's low equals the limit (no fill), bar 22 crosses -> fill at the limit, target not credited in that bar
    B = tiny({**base, 21: (100.1, 100.15, lim, 100.1), 22: (100.0, 100.05, lim - 0.01, 100.0)})
    E = entry_stop(B, 1, one(0), one(20), "lim", 0.35, ("struct", 0.15))
    ok &= E["status"][0] == TAKEN and E["f"][0] == 22 and abs(E["entry"][0] - lim) < 1e-12 and E["tgt_from"][0] == 1
    # only touches in both bars -> unfilled
    B = tiny({**base, 21: (100.1, 100.15, lim, 100.1), 22: (100.0, 100.05, lim, 100.0)})
    E = entry_stop(B, 1, one(0), one(20), "lim", 0.35, ("struct", 0.15))
    ok &= E["status"][0] == UNFILLED
    # opens below the limit -> fill at the open
    B = tiny({**base, 21: (99.9, 100.0, 99.88, 99.95)})
    E = entry_stop(B, 1, one(0), one(20), "lim", 0.35, ("struct", 0.15))
    ok &= E["status"][0] == TAKEN and abs(E["entry"][0] - 99.9) < 1e-12 and E["tgt_from"][0] == 0
    # stop-distance rule for market entries: 0.10% and 0.90% rejected, 0.50% accepted
    stop = 99.8 - 0.15 * tiny(base).atr[0, 20]
    for rel, want in ((0.0010, REJECT), (0.0050, TAKEN), (0.0090, REJECT)):
        en = stop / (1 - rel)
        B = tiny({**base, 21: (en, en + 0.05, en - 0.01, en)})
        E = entry_stop(B, 1, one(0), one(20), "mkt", None, ("struct", 0.15))
        ok &= E["status"][0] == want
    # gap below the stop -> skipped_gap
    B = tiny({**base, 21: (99.0, 99.1, 98.9, 99.0)})
    ok &= entry_stop(B, 1, one(0), one(20), "mkt", None, ("struct", 0.15))["status"][0] == GAP
    log(f"  limit retest strict cross, fill at open, unfilled; stop-distance reject; gap skip -> {'ok' if ok else 'FAIL'}")
    return bool(ok)


def check_aggregation(data):
    ok = True
    rng = np.random.default_rng(5)
    for S in list(data.values())[:3]:
        B1, B5 = S.bars["1m"], S.bars["5m"]
        for _ in range(200):
            s, b = int(rng.integers(0, len(S.dates))), int(rng.integers(0, 78))
            sl = slice(5 * b, 5 * b + 5)
            ok &= (B5.O[s, b] == B1.O[s, sl.start] and B5.C[s, b] == B1.C[s, sl.stop - 1] and
                   B5.H[s, b] == B1.H[s, sl].max() and B5.L[s, b] == B1.L[s, sl].min() and
                   abs(B5.V[s, b] - B1.V[s, sl].sum()) < 1e-6)
    log(f"  5m aggregation (09:30-aligned O/H/L/C/V from 1m) -> {'ok' if ok else 'FAIL'}")
    return bool(ok)


class _NS:
    def __init__(self, **k):
        self.__dict__.update(k)


def check_daily_stop():
    """Portfolio rules on hand-made candidates: realized loss stop, open-mark stop, concurrency cap."""
    C = np.full((3, 390), 100.0)
    C[1, 41:71] = 87.0                                   # day 1: an open trade marked at -$1,301
    fake = {o: _NS(bars={"1m": _NS(C=C)}) for o in range(6)}
    tf = {o: "1m" for o in range(6)}
    rows = [  # date, sym, t, j2, pnl, sess
        (0, 0, 10, 10, -1300.0, 0), (0, 1, 30, 5, 50.0, 0),        # realized -1300 at bar 21 -> sym1 blocked
        (1, 2, 30, 5, 10.0, 1), (1, 3, 40, 30, -100.0, 1), (1, 4, 50, 5, 10.0, 1),   # open mark -> sym4 blocked
        (2, 0, 100, 50, 0.0, 2), (2, 1, 100, 50, 0.0, 2), (2, 2, 100, 50, 0.0, 2), (2, 3, 100, 50, 0.0, 2),
        (2, 4, 100, 50, 0.0, 2)]                                   # 5 at once -> the 5th is over the cap
    a = np.array(rows, dtype=float)
    N = len(rows)
    t = a[:, 2].astype(int)
    f = t + 1
    j2 = a[:, 3].astype(int)
    cand = dict(date=a[:, 0].astype(int), sym=a[:, 1].astype(int), t=t, dc=t, f=f, j1=j2, j2=j2, endc=f + j2,
                status=np.zeros(N, np.int8), w=np.ones(N, int), side=np.ones(N, int), n=np.full(N, 100),
                p=np.zeros(N, int), sess=a[:, 5].astype(int), ef=np.full(N, 100.0), x1=np.full(N, 100.0),
                comm_in=np.ones(N), pnl=a[:, 4])
    out = portfolio(cand, fake, tf)
    want = [TAKEN, DAYSTOP, TAKEN, TAKEN, DAYSTOP, TAKEN, TAKEN, TAKEN, TAKEN, CONC]
    ok = out.tolist() == want
    log(f"  portfolio: daily stop on realized and on open marks, 4-position cap -> {'ok' if ok else 'FAIL ' + str(out)}")
    return ok


def perturb_after(S: Sym, dc, kc, rng):
    """Copy of S's 1m bars with every bar from (session dc, minute kc) onwards changed."""
    B = S.bars["1m"]
    O, H, L, C, V = (a.copy() for a in (B.O, B.H, B.L, B.C, B.V))
    m = np.zeros(O.shape, bool)
    m[dc, kc:] = True
    m[dc + 1:] = True
    fct = rng.uniform(0.97, 1.03, O.shape)
    for a in (O, H, L, C):
        a[m] *= fct[m]
    V[m] *= rng.uniform(0.2, 5, O.shape)[m]
    return build_sym(S.sym, S.order, S.dates, O, H, L, C, V, B.filled.copy())


def check_lookahead(data, qqq):
    rng = np.random.default_rng(99)
    syms = [s for s in ("PLTR", "TQQQ") if s in data]
    S0 = data[syms[0]]
    dc, kc = len(S0.dates) // 2 + 3, 200
    alt = {s: perturb_after(data[s], dc, kc, rng) for s in syms}
    # QQQ (the tape) is perturbed after the same cut on the same calendar day
    qd = int(np.searchsorted(qqq.dint, S0.dint[dc]))
    attach_tape(alt, perturb_after(qqq, qd, kc, rng))
    wins = ((1, (1, 2, 3)), (-1, (1, 2, 3)))
    cfgs = [dict(BASE), dict(BASE, tf="5m"), dict(BASE, entry="lim", exit="scaled"),
            dict(BASE, pattern="AB", ladder="L3", exit="vwap"), dict(BASE, ladder="L4", wins=wins),
            dict(BASE, pattern="Braw", tol=None, ladder="L0", exit="trail:s:1.5:30"),
            dict(BASE, exit="atr1.5x3", entry="lim"), dict(BASE, tf="5m", pattern="B", tol=None, ladder="L1")]
    ok, changed = True, False
    for cfg in cfgs:
        w = TFS[cfg["tf"]]["w"]
        tcut = kc // w - 1                           # last bar index (of this timeframe) untouched in session dc
        for side in (1, -1):
            for s in syms:
                a, b = detect_mask(data[s], cfg, side), detect_mask(alt[s], cfg, side)
                same = np.array_equal(a[:dc], b[:dc]) and np.array_equal(a[dc, :tcut + 1], b[dc, :tcut + 1])
                ok &= same
                changed |= not np.array_equal(a, b)
        r0 = run_portfolio(data, {s: cfg for s in syms})
        r1 = run_portfolio(alt, {s: cfg for s in syms})

        def done(r):
            tr = r.trades
            if tr is None:
                return []
            xb = tr["f"] + tr["j2"]
            day = data[syms[0]].dint[dc]
            m = (tr["date"] < day) | ((tr["date"] == day) & ((xb + 1) * tr["w"] - 1 < kc - 1) &
                                      (tr["dc"] < kc - 1))
            return [tuple(np.round([tr[k][i] for k in ("date", "sym", "t", "f", "j2", "entry", "px2", "pnl")], 8))
                    for i in np.nonzero(m)[0]]
        d0, d1 = done(r0), done(r1)
        if d0 != d1:
            ok = False
            log(f"  LOOK-AHEAD FAIL {label(cfg)}: {len(d0)} vs {len(d1)} completed trades before the cut")
        changed |= (r0.trades is not None and r1.trades is not None and
                    not np.array_equal(r0.trades["pnl"], r1.trades["pnl"]))
    log(f"  look-ahead: {len(cfgs)} configs x 2 sides, signals and completed trades before the cut unchanged -> "
        f"{'ok' if ok else 'FAIL'}; perturbation changed later results: {changed}")
    return bool(ok and changed)


def check_entries(res):
    data = res["data"]
    ok, n = True, 0
    for cfg in (dict(BASE), dict(BASE, tf="5m"), dict(BASE, entry="lim"), dict(BASE, entry="lim", tf="5m")):
        r = run_portfolio(data, {s: cfg for s in data})
        tr = r.trades
        if tr is None:
            continue
        for i in range(len(tr["sess"])):
            S = [x for x in data.values() if x.order == tr["sym"][i]][0]
            B = S.bars[cfg["tf"]]
            s, t, f, sd = int(tr["sess"][i]), int(tr["t"][i]), int(tr["f"][i]), int(tr["side"][i])
            ok &= f <= B.last_entry
            if cfg["entry"] == "mkt":
                ok &= f == t + 1 and tr["entry"][i] == B.O[s, f]
            else:
                lim = (B.L[s, t] + 0.35 * (B.C[s, t] - B.L[s, t])) if sd == 1 else (B.H[s, t] - 0.35 * (B.H[s, t] - B.C[s, t]))
                crossed = B.L[s, f] < lim if sd == 1 else B.H[s, f] > lim
                px = min(lim, B.O[s, f]) if sd == 1 else max(lim, B.O[s, f])
                ok &= f in (t + 1, t + 2) and crossed and abs(tr["entry"][i] - px) < 1e-9
            n += 1
    log(f"  entries: {n} trades; market fills at Open[t+1], limit fills at the limit/open after a strict cross -> "
        f"{'ok' if ok else 'FAIL'}")
    return bool(ok and n > 0)


def check_edge(res):
    data = res["data"]
    planted = [s for s in PLANTED if s in data]
    rw = [s for s in ("AMD", "COIN") if s in data]
    a = stats(run_portfolio(data, {s: dict(BASE) for s in planted}), data, planted, "IS")
    b = stats(run_portfolio(data, {s: dict(BASE) for s in planted}), data, planted, "OOS")
    cfg0 = dict(BASE, ladder="L0")
    rr = run_portfolio(data, {s: cfg0 for s in rw})
    r = rr.trades["Rg"] if rr.trades is not None else np.zeros(0)
    se = r.std() / math.sqrt(max(len(r), 1))
    rw_ok = len(r) > 100 and abs(r.mean()) < max(0.1, 3 * se)
    pl = res["placebo"]["OOS"]
    pl_ok = pl["placebo_mean_exp_R"] is not None and pl["signal_exp_R"] > pl["placebo_mean_exp_R"] + 0.1
    ok = a["exp_R"] > 0.2 and b["exp_R"] > 0.2 and rw_ok and pl_ok
    log(f"  edge: planted BASE IS {a['exp_R']:.3f}R ({a['trades']}), OOS {b['exp_R']:.3f}R ({b['trades']}); random walk"
        f" L0 gross {r.mean():.3f}R +- {se:.3f} (n={len(r)}); placebo OOS {pl['placebo_mean_exp_R']:.3f} vs signal "
        f"{pl['signal_exp_R']:.3f} -> {'ok' if ok else 'FAIL'}")
    return bool(ok)


def check_outputs(out):
    files = ["stock_dna.csv", "mfe_mae_is.csv", "strategy_is_results.csv", "strategy_oos_results.csv",
             "by_stock_oos.csv", "by_hour_oos.csv", "sensitivity_oos.csv", "trades_oos_sample.csv",
             "data_manifest.csv", "summary.json", "README_draft.md"]
    miss = [f for f in files if not os.path.exists(os.path.join(out, f)) or os.path.getsize(os.path.join(out, f)) < 50]
    with open(os.path.join(out, "summary.json")) as f:
        j = json.load(f)
    ok = not miss and all(v["ok"] for v in j["mfe_mae_is_check"].values()) and "rules" in j["gate"]
    log(f"  outputs: {len(files) - len(miss)}/{len(files)} files{' MISSING ' + str(miss) if miss else ''}; "
        f"MFE/MAE IS-only check and gate rules present -> {'ok' if ok else 'FAIL'}")
    return bool(ok)


def selftest():
    root = tempfile.mkdtemp(prefix="dna_selftest_")
    cache = os.path.join(root, "cache")
    t0 = time.time()
    write_synthetic(cache, 90)
    log(f"[selftest] synthetic 1m data for {len(ALL_SYMBOLS)} symbols -> {cache} ({time.time() - t0:.1f}s)")
    results = {"costs": check_costs(), "exit_rules": check_exit_rules(), "scaled_exit": check_scaled(),
               "atr_trail_and_sl_tp": check_trail_and_atr(), "limit_and_reject": check_limit_and_reject(),
               "daily_stop_and_cap": check_daily_stop()}
    t1 = time.time()
    res = run_research(os.path.join(root, "out"), cache, offline=True, small=True, synthetic=True, placebo_reps=5)
    log(f"[selftest] pipeline (reduced grid) {time.time() - t1:.1f}s")
    log("[selftest] checks on the pipeline:")
    results.update(no_errors=not res["errors"], outputs=check_outputs(os.path.join(root, "out")),
                   aggregation_5m=check_aggregation(res["data"]), entries=check_entries(res),
                   lookahead=check_lookahead(res["data"], res["qqq"]), edge=check_edge(res))
    res2 = run_research(os.path.join(root, "out2"), cache, offline=True, small=True, synthetic=True, placebo_reps=5)
    same = all(open(os.path.join(root, "out", f)).read() == open(os.path.join(root, "out2", f)).read()
               for f in ("strategy_is_results.csv", "strategy_oos_results.csv", "sensitivity_oos.csv",
                         "mfe_mae_is.csv", "stock_dna.csv", "trades_oos_sample.csv"))
    results["deterministic"] = same and res2["placebo"] == res["placebo"]
    log("[selftest] " + ", ".join(f"{k}={'PASS' if v else 'FAIL'}" for k, v in results.items()))
    log(f"[selftest] total {time.time() - t0:.0f}s; outputs in {root}")
    return all(results.values())


# ---------------------------------------------------------------- CLI
def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--out", default="results/dna_scalp")
    ap.add_argument("--cache", default=None, help="bar cache (default: <out>/cache)")
    ap.add_argument("--offline", action="store_true", help="cached bars only, no network")
    ap.add_argument("--selftest", action="store_true", help="synthetic data end to end + self-checks")
    ap.add_argument("--make-synthetic", metavar="DIR", help="write a synthetic cache (for timing runs) and exit")
    ap.add_argument("--synthetic-days", type=int, default=500)
    a = ap.parse_args(argv)
    if a.selftest:
        return 0 if selftest() else 1
    if a.make_synthetic:
        write_synthetic(a.make_synthetic, a.synthetic_days)
        return 0
    creds = None
    if not a.offline:
        creds = creds_from_env()
        if creds is None:
            print("ALPACA_API_KEY_ID / ALPACA_API_SECRET_KEY repository secrets are not set", file=sys.stderr)
            return 2
    res = run_research(a.out, a.cache or os.path.join(a.out, "cache"), a.offline, creds,
                       synthetic=False)
    return 1 if res["errors"] else 0


if __name__ == "__main__":
    sys.exit(main())
