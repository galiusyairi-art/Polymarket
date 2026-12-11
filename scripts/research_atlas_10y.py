#!/usr/bin/env python3
"""Atlas research: a standalone, read-only backtest of three engines on an $80,000 IBKR margin account.

  Engine 1  cross-sectional momentum rotation of 12 ETFs with a SMA200 regime filter (daily bars, 2012-today)
  Engine 2  RSI(2) pullback in an uptrend on 7 ETFs (daily bars, 2012-today)
  Engine 3  Zarattini/Aziz/Barbon (2024) intraday noise-band momentum on 5-minute bars (~60 days only)

It never trades and never touches the bot: it downloads public bars (Yahoo, stooq as the daily fallback),
caches them as CSV, simulates, and writes CSV/JSON reports into --out.
Engine 3's ~60 days are NEVER spliced into the 14-year curves of Engines 1+2: anything that combines
Engine 3 is reported on the overlap period only, labelled "overlap".

Usage:
  python scripts/research_atlas_10y.py --out results/atlas --cache results/atlas/cache
  python scripts/research_atlas_10y.py --offline            # cached CSVs only
  python scripts/research_atlas_10y.py --selftest           # synthetic data, end to end, plus self-checks
"""
from __future__ import annotations

import argparse
import datetime as dt
import io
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

# ---------------------------------------------------------------- settings
NY = ZoneInfo("America/New_York")
CAPITAL = 80_000.0
DATA_START = "2010-01-01"          # warm-up for the 200-day SMA
EVAL_START = "2012-01-01"
IS_END = "2020-12-31"               # in-sample 2012-2020
OOS_START = "2021-01-01"            # locked out-of-sample 2021-end
E1_UNIVERSE = ("SPY", "QQQ", "IWM", "XLK", "XLF", "XLE", "XLV", "XLI", "XLY", "SMH", "GLD", "TLT")
E2_UNIVERSE = ("SPY", "QQQ", "IWM", "SMH", "XLK", "XLF", "XLE")
CASH = "SHY"
DAILY_SYMBOLS = E1_UNIVERSE + (CASH,)
INTRADAY_SYMBOLS = ("SPY", "QQQ", "TQQQ", "PLTR")
HEADERS = {"User-Agent": "polybot-research/1.0 (read-only backtest)", "Accept": "application/json"}
YAHOO = "https://query1.finance.yahoo.com/v8/finance/chart/{sym}?{qs}"
STOOQ = "https://stooq.com/q/d/l/?s={sym}.us&i=d"
MODES = ("preclose", "next_open")
E1_REBAL_BAND = 0.10                # a held name is resized only if off target by >10% of its target $
E3_NOTIONAL_CAP = 40_000.0
E3_DAILY_STOP = 1_200.0
SLOTS = 78                          # 5-minute bars 09:30..15:55 (labelled by start time, as Yahoo does)
CHECK_SLOTS = [5 + 6 * j for j in range(12)]   # bars ending 10:00, 10:30, ..., 15:30 -> the price at each check time
CHECK_TIMES = [f"{10 + (30 * j) // 60}:{(30 * j) % 60:02d}" for j in range(12)]
EXIT_SLOT = 76                      # bar 15:50-15:55: its close = the price at 15:55 (stand-in for 15:58)
CTRL_IN_SLOT, CTRL_OUT_SLOT = 6, 77  # control: open of the 10:00 bar, close of the last bar (16:00)


@dataclass(frozen=True)
class Costs:
    """IBKR tiered-ish fixed pricing as the owner specified, plus regulatory fees on every sale."""
    per_share: float = 0.005
    min_order: float = 1.00
    max_pct: float = 0.01
    sec_per_million: float = 27.80     # SEC fee, $ per $1M of sale proceeds
    taf_per_share: float = 0.000166    # FINRA TAF, per share sold
    taf_max: float = 8.30
    slip_daily: float = 0.0005         # 5 bps per side, daily ETFs
    slip_intraday: float = 0.0010      # 10 bps per side, intraday trades and TQQQ/PLTR

    def commission(self, shares, price):
        return min(max(self.per_share * shares, self.min_order), self.max_pct * shares * price)

    def sell_fees(self, shares, price):
        return self.sec_per_million * shares * price / 1e6 + min(self.taf_per_share * shares, self.taf_max)


# BASE configs, declared before any result exists. Everything else is a reported variant, never a pick.
E1_BASE = dict(rebalance="monthly", K=3, weighting="equal", lb_short=63, lb_long=126, vol=20, sma=200)
E2_BASE = dict(rsi_thr=10.0, sma=200, exit_sma=5, max_hold=7, stop="none", slots=5, slot_frac=0.20,
               atr_n=14, atr_mult=3.0, pct_stop=0.08)
E3_BASE = dict(symbol="SPY", lookback=14, mult=1.0, risk=0.005, long_only=False)

# ---------------------------------------------------------------- small helpers


def log(*a):
    print(*a, flush=True)


def ds(t):
    return pd.Timestamp(t).strftime("%Y-%m-%d")


def finite(x):
    return x is not None and isinstance(x, (int, float, np.floating, np.integer)) and math.isfinite(float(x))


def completed(day: pd.Timestamp, now=None) -> bool:
    """A daily bar is final once its session closed (16:00 NY plus a few minutes for the last prints)."""
    t = dt.datetime.fromtimestamp(now or time.time(), NY)
    today = pd.Timestamp(t.date())
    return day < today or (day == today and (t.hour, t.minute) >= (16, 20))


# ---------------------------------------------------------------- data download / cache
def http_get(url, tries=3):
    last = None
    for k in range(tries):
        try:
            req = urllib.request.Request(url, headers=HEADERS)
            with urllib.request.urlopen(req, timeout=30) as r:
                return r.read()
        except urllib.error.HTTPError as e:
            last = e
            if e.code != 429 and e.code < 500:
                raise
        except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as e:
            last = e
        time.sleep(3 * 2 ** k)
    raise last


def yahoo_json(sym, params):
    data = json.loads(http_get(YAHOO.format(sym=urllib.parse.quote(sym), qs=urllib.parse.urlencode(params, safe="|"))))
    res = (data.get("chart") or {}).get("result") or []
    if not res:
        raise ValueError(f"yahoo: no data for {sym}: {(data.get('chart') or {}).get('error')}")
    return res[0]


def fetch_yahoo_daily(sym):
    p1 = int(pd.Timestamp(DATA_START, tz="UTC").timestamp())
    p2 = int(time.time()) + 86400
    res = yahoo_json(sym, {"period1": p1, "period2": p2, "interval": "1d", "events": "div|split",
                           "includeAdjustedClose": "true"})
    q = res["indicators"]["quote"][0]
    adj = ((res["indicators"].get("adjclose") or [{}])[0]).get("adjclose")
    ts = pd.to_datetime(res["timestamp"], unit="s", utc=True).tz_convert(NY).normalize().tz_localize(None)
    df = pd.DataFrame({"open": q["open"], "high": q["high"], "low": q["low"], "close": q["close"],
                       "volume": q.get("volume")}, index=ts, dtype="float64")
    df["adjclose"] = np.asarray(adj, dtype="float64") if adj else df["close"]
    df = df.dropna(subset=["open", "high", "low", "close", "adjclose"])
    df = df[~df.index.duplicated(keep="last")]
    f = df["adjclose"] / df["close"]          # total-return factor; scale o/h/l by the same day's factor
    out = pd.DataFrame({"open": df["open"] * f, "high": df["high"] * f, "low": df["low"] * f,
                        "close": df["adjclose"], "raw_close": df["close"], "volume": df["volume"]})
    return out[[completed(d) for d in out.index]]


def fetch_stooq_daily(sym):
    raw = http_get(STOOQ.format(sym=sym.lower())).decode("utf-8", "replace")
    if "Date" not in raw[:50]:
        raise ValueError(f"stooq: no data for {sym}: {raw[:80]!r}")
    df = pd.read_csv(io.StringIO(raw))
    df.columns = [c.lower() for c in df.columns]
    df.index = pd.to_datetime(df["date"])
    out = pd.DataFrame({"open": df["open"], "high": df["high"], "low": df["low"], "close": df["close"],
                        "raw_close": df["close"], "volume": df.get("volume", np.nan)}).astype("float64")
    out = out[out.index >= pd.Timestamp(DATA_START)].dropna(subset=["open", "high", "low", "close"])
    return out[[completed(d) for d in out.index]]


def fetch_yahoo_5m(sym):
    res = yahoo_json(sym, {"interval": "5m", "range": "60d", "includePrePost": "false"})
    q = res["indicators"]["quote"][0]
    ts = pd.to_datetime(res["timestamp"], unit="s", utc=True).tz_convert(NY).tz_localize(None)
    df = pd.DataFrame({"open": q["open"], "high": q["high"], "low": q["low"], "close": q["close"],
                       "volume": q.get("volume")}, index=ts, dtype="float64").dropna(subset=["close"])
    mins = df.index.hour * 60 + df.index.minute
    df = df[(mins >= 570) & (mins < 960)]                      # regular hours only
    today = pd.Timestamp(dt.datetime.now(NY).date())
    if not completed(today):                                    # today's session is still forming
        df = df[df.index.normalize() < today]
    return df


def read_cache_daily(path):
    df = pd.read_csv(path, index_col="date", parse_dates=["date"])
    return df


def load_daily(sym, cache, offline, manifest):
    """Fresh download (Yahoo, then stooq) unless offline; the cache is written on success and read on failure."""
    path = os.path.join(cache, f"{sym}_1d.csv")
    df, src, note = None, None, ""
    if not offline:
        for name, fn in (("yahoo", fetch_yahoo_daily), ("stooq", fetch_stooq_daily)):
            try:
                df, src = fn(sym), name
                if len(df) < 50:
                    raise ValueError("too few rows")
                break
            except Exception as e:  # noqa: BLE001 - every failure falls through to the next source
                note += f"{name} failed: {type(e).__name__}: {str(e)[:120]}; "
                df = None
            finally:
                time.sleep(1.0)
        if df is not None:
            out = df.copy()
            out["source"] = src
            out.index.name = "date"
            out.to_csv(path)
    if df is None and os.path.exists(path):
        df = read_cache_daily(path)
        src = "cache:" + str(df["source"].iloc[0]) if "source" in df.columns and len(df) else "cache"
        df = df.drop(columns=["source"], errors="ignore")
    if df is None:
        manifest.append(dict(symbol=sym, interval="1d", source="MISSING", first="", last="", rows=0, note=note))
        log(f"  {sym} 1d: MISSING ({note})")
        return None
    if "stooq" in src:
        note += "stooq is split-adjusted but NOT dividend-adjusted: total return excludes dividends; "
    df = df[df.index >= pd.Timestamp(DATA_START)].sort_index()
    manifest.append(dict(symbol=sym, interval="1d", source=src, first=ds(df.index[0]), last=ds(df.index[-1]),
                         rows=len(df), note=note.strip()))
    log(f"  {sym} 1d: {src} {ds(df.index[0])}..{ds(df.index[-1])} ({len(df)} rows)")
    return df


def load_intraday(sym, cache, offline, manifest):
    """5-minute bars; each fresh download is merged into the cache, so history grows past 60 days over runs."""
    path = os.path.join(cache, f"{sym}_5m.csv")
    old = pd.read_csv(path, index_col="datetime", parse_dates=["datetime"]) if os.path.exists(path) else None
    df, src, note = None, None, ""
    if not offline:
        try:
            df, src = fetch_yahoo_5m(sym), "yahoo"
        except Exception as e:  # noqa: BLE001
            note += f"yahoo failed: {type(e).__name__}: {str(e)[:120]}; "
        time.sleep(1.0)
    if df is not None:
        if old is not None:
            df = pd.concat([old[["open", "high", "low", "close", "volume"]], df])
            df = df[~df.index.duplicated(keep="last")].sort_index()
            src = "yahoo+cache"
        out = df.copy()
        out.index.name = "datetime"
        out.to_csv(path)
    elif old is not None:
        df, src = old[["open", "high", "low", "close", "volume"]], "cache"
    if df is None or not len(df):
        manifest.append(dict(symbol=sym, interval="5m", source="MISSING", first="", last="", rows=0, note=note))
        log(f"  {sym} 5m: MISSING ({note})")
        return None
    manifest.append(dict(symbol=sym, interval="5m", source=src, first=str(df.index[0]), last=str(df.index[-1]),
                         rows=len(df), note=note.strip()))
    log(f"  {sym} 5m: {src} {df.index[0]}..{df.index[-1]} ({len(df)} rows)")
    return df


# ---------------------------------------------------------------- daily panel
@dataclass
class Panel:
    dates: pd.DatetimeIndex
    syms: list
    O: np.ndarray       # raw (NaN where the symbol has no bar that day) - used for fills
    H: np.ndarray
    L: np.ndarray
    C: np.ndarray
    Cv: np.ndarray      # forward-filled close - used only for valuation
    shy_ret: np.ndarray
    col: dict = field(default_factory=dict)

    def frame(self, arr, syms):
        return pd.DataFrame(arr[:, [self.col[s] for s in syms]], index=self.dates, columns=list(syms))


def build_panel(daily: dict) -> Panel:
    if "SPY" not in daily or CASH not in daily:
        raise RuntimeError("SPY and SHY are required for the daily engines")
    dates = daily["SPY"].index
    syms = [s for s in DAILY_SYMBOLS if s in daily]
    mats = {k: np.column_stack([daily[s][k].reindex(dates).to_numpy(dtype="float64") for s in syms])
            for k in ("open", "high", "low", "close")}
    cv = pd.DataFrame(mats["close"], index=dates).ffill().to_numpy()
    shy = cv[:, syms.index(CASH)]
    shy_ret = np.r_[0.0, shy[1:] / shy[:-1] - 1]
    shy_ret = np.nan_to_num(shy_ret, nan=0.0)
    return Panel(dates, syms, mats["open"], mats["high"], mats["low"], mats["close"], cv, shy_ret,
                 {s: j for j, s in enumerate(syms)})


def perturbed_panel(P: Panel, t: int, kind: str) -> Panel:
    """A copy whose prices strictly after day t are changed (used by the look-ahead self-check)."""
    n = len(P.dates)
    k = np.arange(n) - t
    if kind == "crash":
        f = np.where(k > 0, np.exp(-0.004 * k) * (1 + 0.03 * np.sin(k)), 1.0)
    else:
        f = np.where(k > 0, np.exp(0.003 * k) * (1 + 0.02 * np.cos(0.7 * k)), 1.0)
    f = f[:, None]
    O, H, L, C = P.O * f, P.H * f, P.L * f, P.C * f
    cv = pd.DataFrame(C, index=P.dates).ffill().to_numpy()
    shy = cv[:, P.col[CASH]]
    shy_ret = np.nan_to_num(np.r_[0.0, shy[1:] / shy[:-1] - 1], nan=0.0)
    return Panel(P.dates, P.syms, O, H, L, C, cv, shy_ret, dict(P.col))


# ---------------------------------------------------------------- indicators (all causal)
def rsi_wilder(close: pd.DataFrame, n: int) -> pd.DataFrame:
    d = close.diff()
    up = d.clip(lower=0).ewm(alpha=1 / n, adjust=False, min_periods=n).mean()
    dn = (-d).clip(lower=0).ewm(alpha=1 / n, adjust=False, min_periods=n).mean()
    rsi = 100 - 100 / (1 + up / dn)
    return rsi.mask((dn == 0) & up.notna(), 100.0)


def atr_wilder(h: pd.DataFrame, lo: pd.DataFrame, c: pd.DataFrame, n: int) -> pd.DataFrame:
    pc = c.shift(1)
    tr = pd.concat([(h - lo), (h - pc).abs(), (lo - pc).abs()]).groupby(level=0).max()
    tr = tr.reindex(c.index)
    return tr.ewm(alpha=1 / n, adjust=False, min_periods=n).mean()


def rebalance_flags(dates: pd.DatetimeIndex, freq: str) -> np.ndarray:
    """True on the last trading day of each month/week (the trading calendar is known in advance)."""
    if freq == "monthly":
        key = np.asarray(dates.year * 12 + dates.month)
    else:
        iso = dates.isocalendar()
        key = np.asarray(iso["year"], dtype=int) * 100 + np.asarray(iso["week"], dtype=int)
    f = np.zeros(len(dates), bool)
    f[:-1] = key[1:] != key[:-1]
    return f


# ---------------------------------------------------------------- account (daily engines)
class Account:
    """Cash + whole-share long positions. Cash earns SHY's daily total return (a frictionless sweep)."""

    def __init__(self, col, costs: Costs, slip: float):
        self.col, self.costs, self.slip = col, costs, slip
        self.cash = CAPITAL
        self.pos = {}
        self.trades = []
        self.cost_today = 0.0
        self.orders_today = 0
        self.min_cash = CAPITAL

    def accrue(self, r):
        if self.cash > 0:
            self.cash *= 1 + r

    def value(self, row):
        return self.cash + sum(l["shares"] * row[self.col[s]] for s, l in self.pos.items())

    def gross(self, row):
        return sum(l["shares"] * row[self.col[s]] for s, l in self.pos.items())

    def affordable(self, shares, ref):
        fill = ref * (1 + self.slip)
        while shares > 0:
            need = shares * fill + self.costs.commission(shares, fill)
            if need <= self.cash + 1e-9:
                break
            shares -= max(1, int(math.ceil((need - self.cash) / fill)))
        return max(int(shares), 0)

    def buy(self, sym, shares, ref, i, date, **meta):
        shares = self.affordable(int(shares), ref)
        if shares <= 0:
            return 0
        fill = ref * (1 + self.slip)
        comm = self.costs.commission(shares, fill)
        self.cash -= shares * fill + comm
        cost = comm + shares * ref * self.slip
        lot = self.pos.get(sym)
        if lot is None:
            lot = dict(shares=0, entry_i=i, entry_date=date, entry_ref=ref, buy_sh=0, buy_val=0.0, out=0.0,
                       sell_sh=0, sell_val=0.0, inn=0.0, costs=0.0, max_sh=0, risk_ps=float("nan"))
            lot.update(meta)
            self.pos[sym] = lot
        lot["shares"] += shares
        lot["buy_sh"] += shares
        lot["buy_val"] += shares * fill
        lot["out"] += shares * fill + comm
        lot["costs"] += cost
        lot["max_sh"] = max(lot["max_sh"], lot["shares"])
        self.cost_today += cost
        self.orders_today += 1
        self.min_cash = min(self.min_cash, self.cash)
        return shares

    def sell(self, sym, shares, ref, i, date, reason):
        lot = self.pos[sym]
        shares = min(int(shares), lot["shares"])
        if shares <= 0:
            return 0
        fill = ref * (1 - self.slip)
        comm = self.costs.commission(shares, fill)
        fees = self.costs.sell_fees(shares, fill)
        self.cash += shares * fill - comm - fees
        cost = comm + fees + shares * ref * self.slip
        lot["shares"] -= shares
        lot["sell_sh"] += shares
        lot["sell_val"] += shares * fill
        lot["inn"] += shares * fill - comm - fees
        lot["costs"] += cost
        self.cost_today += cost
        self.orders_today += 1
        if lot["shares"] == 0:   # a round trip is complete
            pnl = lot["inn"] - lot["out"]
            rps = lot.get("risk_ps", float("nan"))
            self.trades.append(dict(
                symbol=sym, entry_date=ds(lot["entry_date"]), exit_date=ds(date), hold_days=i - lot["entry_i"],
                shares=lot["max_sh"], entry_px=lot["buy_val"] / lot["buy_sh"], exit_px=lot["sell_val"] / lot["sell_sh"],
                pnl=pnl, ret_pct=100 * pnl / lot["out"],
                R=pnl / (lot["buy_sh"] * rps) if finite(rps) and rps > 0 else float("nan"),
                costs=lot["costs"], exit_reason=reason))
            del self.pos[sym]
        return shares


@dataclass
class SimResult:
    eq: pd.Series                     # daily equity, first point = the base ($80k) on the day before the start
    gross: pd.Series                  # overnight gross exposure / equity
    cost: pd.Series                   # $ costs paid per day (commission + fees + slippage)
    orders: pd.Series
    trades: pd.DataFrame
    decisions: list
    min_cash: float = CAPITAL
    max_gross: float = 0.0


def finish(P, start_i, acct, eqs, gross, cost, orders, decisions):
    idx = P.dates[start_i - 1:]
    eq = pd.Series([CAPITAL] + eqs, index=idx)
    g = pd.Series([0.0] + gross, index=idx)
    return SimResult(eq, g, pd.Series([0.0] + cost, index=idx), pd.Series([0] + orders, index=idx),
                     pd.DataFrame(acct.trades), decisions, acct.min_cash, float(np.max(gross)) if gross else 0.0)


# ---------------------------------------------------------------- Engine 1: momentum rotation
def run_e1(P: Panel, prm: dict, mode: str, costs: Costs, start_i: int) -> SimResult:
    syms = [s for s in E1_UNIVERSE if s in P.col]
    cv = P.frame(P.Cv, syms)
    r = cv / cv.shift(1) - 1
    vol = (r.rolling(prm["vol"]).std() * np.sqrt(252)).to_numpy()
    mom = ((cv / cv.shift(prm["lb_short"]) - 1) + (cv / cv.shift(prm["lb_long"]) - 1)) / 2
    score = (mom.to_numpy() / vol)
    sma = cv.rolling(prm["sma"]).mean().to_numpy()
    above = np.nan_to_num(cv.to_numpy() > sma, nan=False) & np.isfinite(sma)
    spy_ok = above[:, syms.index("SPY")]
    raw_c = P.frame(P.C, syms).to_numpy()
    rebal = rebalance_flags(P.dates, prm["rebalance"])
    rebal[start_i] = True                      # deploy on the first evaluation day
    K = int(prm["K"])
    acct = Account(P.col, costs, costs.slip_daily)
    eqs, gross, cost, orders, decisions = [], [], [], [], []
    pending = None

    def target_at(i):
        if not spy_ok[i]:
            return {}
        elig = [j for j in range(len(syms)) if np.isfinite(score[i, j]) and above[i, j] and np.isfinite(raw_c[i, j])]
        top = sorted(elig, key=lambda j: (-score[i, j], syms[j]))[:K]
        if prm["weighting"] == "equal":
            return {syms[j]: 1.0 / K for j in top}
        inv = np.array([1 / vol[i, j] for j in top])
        return {syms[j]: (len(top) / K) * w for j, w in zip(top, inv / inv.sum())} if top else {}

    def execute(target, px, fallback, i, reason):
        val = np.where(np.isfinite(px), px, fallback)
        eq = acct.value(val)
        desired = {s: int(w * eq // (px[P.col[s]] * (1 + acct.slip))) for s, w in target.items()
                   if np.isfinite(px[P.col[s]]) and px[P.col[s]] > 0}
        for s in sorted(acct.pos):                         # sells first
            p = px[P.col[s]]
            if not np.isfinite(p):
                continue
            have = acct.pos[s]["shares"]
            if s not in target:
                acct.sell(s, have, p, i, P.dates[i], reason)
            elif s in desired and desired[s] < have and (have - desired[s]) * p > E1_REBAL_BAND * target[s] * eq:
                acct.sell(s, have - desired[s], p, i, P.dates[i], "resize")
        for s in sorted(desired, key=lambda s: (-target[s], s)):   # then buys, largest weight first
            have = acct.pos[s]["shares"] if s in acct.pos else 0
            need = desired[s] - have
            if need > 0 and (have == 0 or need * px[P.col[s]] > E1_REBAL_BAND * target[s] * eq):
                acct.buy(s, need, px[P.col[s]], i, P.dates[i])

    for i in range(start_i, len(P.dates)):
        if i > start_i:
            acct.accrue(P.shy_ret[i])
        acct.cost_today, acct.orders_today = 0.0, 0
        if pending is not None:                            # next_open: yesterday's decision at today's open
            execute(pending[0], P.O[i], P.Cv[i - 1], i, pending[1])
            pending = None
        target, reason = None, ""
        if rebal[i]:
            target, reason = target_at(i), "rotate"
        elif acct.pos and not spy_ok[i]:                   # regime filter checked daily: SPY < SMA200 -> all cash
            target, reason = {}, "regime_off"
        if target is not None:
            decisions.append((ds(P.dates[i]), tuple(sorted((s, round(w, 12)) for s, w in target.items()))))
            if mode == "preclose":
                execute(target, P.C[i], P.Cv[i], i, reason)
            else:
                pending = (target, reason)
        eq = acct.value(P.Cv[i])
        eqs.append(eq)
        gross.append(acct.gross(P.Cv[i]) / eq)
        cost.append(acct.cost_today)
        orders.append(acct.orders_today)
    return finish(P, start_i, acct, eqs, gross, cost, orders, decisions)


# ---------------------------------------------------------------- Engine 2: RSI(2) pullback
def run_e2(P: Panel, prm: dict, mode: str, costs: Costs, start_i: int) -> SimResult:
    syms = [s for s in E2_UNIVERSE if s in P.col]
    cv = P.frame(P.Cv, syms)
    sma = cv.rolling(int(prm["sma"])).mean().to_numpy()
    smx = cv.rolling(int(prm["exit_sma"])).mean().to_numpy()
    rsi = rsi_wilder(cv, 2).to_numpy()
    atr = atr_wilder(P.frame(P.H, syms), P.frame(P.L, syms), cv, prm["atr_n"]).to_numpy()
    jx = {s: j for j, s in enumerate(syms)}
    acct = Account(P.col, costs, costs.slip_daily)
    eqs, gross, cost, orders, decisions = [], [], [], [], []
    pending = None
    max_hold, thr, nslots = int(prm["max_hold"]), float(prm["rsi_thr"]), int(prm["slots"])

    def stop_for(s, ref, sig_i):
        if prm["stop"] == "atr":
            return ref - prm["atr_mult"] * atr[sig_i, jx[s]]
        if prm["stop"] == "pct":
            return ref * (1 - prm["pct_stop"])
        return float("nan")

    def enter(s, ref, i, sig_i, eq_dec):
        shares = int(prm["slot_frac"] * eq_dec // (ref * (1 + acct.slip)))
        st = stop_for(s, ref, sig_i)
        acct.buy(s, shares, ref, i, P.dates[i], sig_i=sig_i, stop=st, risk_ps=ref - st if finite(st) else float("nan"))

    for i in range(start_i, len(P.dates)):
        d = P.dates[i]
        if i > start_i:
            acct.accrue(P.shy_ret[i])
        acct.cost_today, acct.orders_today = 0.0, 0
        stopped = set()
        if pending is not None:                            # next_open execution of yesterday's close decision
            exits, entries, eq_dec = pending
            pending = None
            for s in exits:
                if s in acct.pos and np.isfinite(P.O[i, P.col[s]]):
                    acct.sell(s, acct.pos[s]["shares"], P.O[i, P.col[s]], i, d, exits[s])
            for s, sig_i in entries:
                if np.isfinite(P.O[i, P.col[s]]) and len(acct.pos) < nslots:
                    enter(s, P.O[i, P.col[s]], i, sig_i, eq_dec)
        if prm["stop"] != "none":                          # catastrophe stop against the day's low
            for s in sorted(acct.pos):
                lot, c = acct.pos[s], P.col[s]
                st, lo, op = lot["stop"], P.L[i, c], P.O[i, c]
                if finite(st) and np.isfinite(lo) and lo <= st:
                    gapped = lot["entry_i"] < i and np.isfinite(op) and op <= st
                    acct.sell(s, lot["shares"], op if gapped else st, i, d, "stop_gap" if gapped else "stop")
                    stopped.add(s)
        # decisions at today's close, using data up to today's close only
        exits = {}
        for s in sorted(acct.pos):
            j, lot = jx[s], acct.pos[s]
            if not np.isfinite(P.C[i, P.col[s]]) or i <= lot["sig_i"]:
                continue
            if np.isfinite(smx[i, j]) and P.C[i, P.col[s]] > smx[i, j]:
                exits[s] = "close>sma_exit"
            elif i - lot["sig_i"] >= max_hold:
                exits[s] = "max_hold"
        free = nslots - (len(acct.pos) - len(exits))
        cands = sorted((rsi[i, jx[s]], s) for s in syms
                       if s not in acct.pos and s not in stopped and np.isfinite(P.C[i, P.col[s]])
                       and np.isfinite(sma[i, jx[s]]) and P.C[i, P.col[s]] > sma[i, jx[s]]
                       and np.isfinite(rsi[i, jx[s]]) and rsi[i, jx[s]] < thr)
        entries = [(s, i) for _, s in cands[:max(free, 0)]]
        if exits or entries:
            decisions.append((ds(d), tuple(sorted(exits.items())), tuple(s for s, _ in entries)))
        if mode == "preclose":
            for s, why in exits.items():
                acct.sell(s, acct.pos[s]["shares"], P.C[i, P.col[s]], i, d, why)
            eq_dec = acct.value(P.Cv[i])
            for s, sig_i in entries:
                enter(s, P.C[i, P.col[s]], i, sig_i, eq_dec)
        elif exits or entries:
            pending = (exits, entries, acct.value(P.Cv[i]))
        eq = acct.value(P.Cv[i])
        eqs.append(eq)
        gross.append(acct.gross(P.Cv[i]) / eq)
        cost.append(acct.cost_today)
        orders.append(acct.orders_today)
    return finish(P, start_i, acct, eqs, gross, cost, orders, decisions)


# ---------------------------------------------------------------- Engine 3: intraday noise-band momentum
@dataclass
class IntraDays:
    dates: list            # session dates (Timestamp, normalized)
    O: np.ndarray          # (days, 78) on the 09:30..15:55 grid
    H: np.ndarray
    L: np.ndarray
    C: np.ndarray
    V: np.ndarray


def build_intraday(df: pd.DataFrame) -> IntraDays | None:
    """Put bars on a fixed 78-slot grid per session; keep full sessions only (half days dropped)."""
    if df is None or not len(df):
        return None
    t = df.index
    d = pd.DataFrame({"day": t.normalize(), "slot": (t.hour * 60 + t.minute - 570) // 5,
                      "open": df["open"].to_numpy(), "high": df["high"].to_numpy(), "low": df["low"].to_numpy(),
                      "close": df["close"].to_numpy(), "volume": df["volume"].fillna(0).to_numpy()})
    d = d[(d["slot"] >= 0) & (d["slot"] < SLOTS)].drop_duplicates(["day", "slot"], keep="last")
    grids = {k: d.pivot(index="day", columns="slot", values=k).reindex(columns=range(SLOTS)) for k in
             ("open", "high", "low", "close", "volume")}
    c = grids["close"]
    full = c[0].notna() & grids["open"][0].notna() & c[EXIT_SLOT].notna() & c[SLOTS - 1].notna() \
        & (c.notna().sum(axis=1) >= 70)
    C = c[full].ffill(axis=1).to_numpy()
    prevc = np.column_stack([C[:, :1], C[:, :-1]])
    O = grids["open"][full].to_numpy()
    O = np.where(np.isfinite(O), O, prevc)
    H = grids["high"][full].to_numpy()
    L = grids["low"][full].to_numpy()
    H = np.where(np.isfinite(H), H, np.maximum(O, C))
    L = np.where(np.isfinite(L), L, np.minimum(O, C))
    V = np.nan_to_num(grids["volume"][full].to_numpy(), nan=0.0)
    days = list(c.index[full])
    if not days:
        return None
    return IntraDays(days, O, H, L, C, V)


def e3_prepare(D: IntraDays, lookback: int, mult: float):
    op = D.O[:, 0]
    pc = D.C[:, CHECK_SLOTS]
    move = np.abs(pc / op[:, None] - 1)
    cs = np.vstack([np.zeros((1, move.shape[1])), np.cumsum(move, axis=0)])
    n = len(D.dates)
    sigma = np.full_like(move, np.nan)
    for d in range(lookback, n):        # mean over the previous `lookback` sessions, never today's
        sigma[d] = (cs[d] - cs[d - lookback]) / lookback
    prev = np.r_[np.nan, D.C[:-1, SLOTS - 1]]
    up = np.maximum(op, prev)[:, None] * (1 + mult * sigma)
    lo = np.minimum(op, prev)[:, None] * (1 - mult * sigma)
    tp = (D.H + D.L + D.C) / 3
    cv = np.cumsum(D.V, axis=1)
    cpv = np.cumsum(tp * D.V, axis=1)
    cmean = np.cumsum(tp, axis=1) / np.arange(1, SLOTS + 1)
    vwap = np.where(cv > 0, cpv / np.where(cv > 0, cv, 1), cmean)[:, CHECK_SLOTS]
    return dict(index={day: k for k, day in enumerate(D.dates)}, P=pc, up=up, lo=lo, vwap=vwap,
                exit_px=D.C[:, EXIT_SLOT], D=D)


@dataclass
class E3Result:
    pnl: pd.Series         # net $ P&L per session (on a fixed $80k base, no interest)
    cost: pd.Series
    expo: pd.Series        # time-weighted intraday notional / $80k
    orders: pd.Series
    trades: pd.DataFrame
    decisions: list
    max_notional: float = 0.0


def run_e3(ID: dict, syms: list, prm: dict, costs: Costs, eval_days: list) -> E3Result:
    preps = {s: e3_prepare(ID[s], int(prm["lookback"]), float(prm["mult"])) for s in syms if s in ID}
    risk_usd = prm["risk"] * CAPITAL
    slip = costs.slip_intraday
    pnl, cst, expo, nord, trades, decisions = {}, {}, {}, {}, [], []
    max_notional = 0.0
    for day in eval_days:
        pos, realized, halted, day_cost, day_expo, n_orders = {}, 0.0, False, 0.0, 0.0, 0

        def close(s, ref, slot, reason):
            nonlocal realized, day_cost, day_expo, n_orders
            p = pos.pop(s)
            sh, side = p["shares"], p["side"]
            if side > 0:   # sell to close
                fill = ref * (1 - slip)
                comm, fees = costs.commission(sh, fill), costs.sell_fees(sh, fill)
                net = sh * fill - comm - fees - p["cash_out"]
            else:          # buy to cover
                fill = ref * (1 + slip)
                comm, fees = costs.commission(sh, fill), 0.0
                net = p["cash_in"] - (sh * fill + comm)
            c = comm + fees + sh * ref * slip
            realized += net
            day_cost += c
            n_orders += 1
            day_expo += sh * p["ref"] * (slot - p["slot"]) / SLOTS / CAPITAL
            trades.append(dict(symbol=s, entry_date=ds(day), exit_date=ds(day), side="long" if side > 0 else "short",
                               entry_time=p["time"], exit_time=reason[1], shares=sh, entry_px=p["fill"], exit_px=fill,
                               pnl=net, ret_pct=100 * net / (sh * p["ref"]), R=net / risk_usd,
                               risk_per_share=p["rps"], initial_risk_usd=sh * p["rps"],
                               costs=p["cost"] + c, exit_reason=reason[0], hold_days=0))

        for j, k in enumerate(CHECK_SLOTS):
            quotes = {}
            for s, pr in preps.items():
                d = pr["index"].get(day)
                if d is None or not np.isfinite(pr["up"][d, j]) or not np.isfinite(pr["lo"][d, j]):
                    continue
                quotes[s] = (pr["P"][d, j], pr["up"][d, j], pr["lo"][d, j], pr["vwap"][d, j])
            exited = {}
            for s in sorted(pos):                          # exits: back through the trailing boundary
                if s not in quotes:
                    continue
                P_, up, lo, vw = quotes[s]
                if (pos[s]["side"] > 0 and P_ < max(up, vw)) or (pos[s]["side"] < 0 and P_ > min(lo, vw)):
                    exited[s] = pos[s]["side"]
                    close(s, P_, k + 1, ("band_vwap", CHECK_TIMES[j]))
                    decisions.append((ds(day), j, s, "exit"))
            unreal = sum(p["side"] * p["shares"] * (quotes[s][0] - p["ref"]) for s, p in pos.items() if s in quotes)
            if realized + unreal <= -E3_DAILY_STOP:
                halted = True                              # no new entries for the rest of the day
            if halted:
                continue
            open_notional = sum(p["shares"] * p["ref"] for p in pos.values())
            for s in syms:                                 # fixed order -> deterministic
                if s not in quotes or s in pos:
                    continue
                P_, up, lo, vw = quotes[s]
                if P_ > up:
                    side, stop = 1, max(up, vw)
                elif P_ < lo and not prm["long_only"]:
                    side, stop = -1, min(lo, vw)
                else:
                    continue
                if exited.get(s) == side:                  # no same-side re-entry at the check that just exited
                    continue
                rps = abs(P_ - stop)
                if not rps > 0:
                    continue
                sh = min(int(risk_usd // rps), int(max(E3_NOTIONAL_CAP - open_notional, 0) // P_))
                if sh < 1:
                    continue
                if side > 0:
                    fill = P_ * (1 + slip)
                    comm = costs.commission(sh, fill)
                    p = dict(cash_out=sh * fill + comm, cost=comm + sh * P_ * slip)
                else:
                    fill = P_ * (1 - slip)
                    comm, fees = costs.commission(sh, fill), costs.sell_fees(sh, fill)
                    p = dict(cash_in=sh * fill - comm - fees, cost=comm + fees + sh * P_ * slip)
                p.update(side=side, shares=sh, ref=P_, fill=fill, rps=rps, slot=k + 1, time=CHECK_TIMES[j])
                pos[s] = p
                day_cost += p["cost"]
                n_orders += 1
                open_notional += sh * P_
                max_notional = max(max_notional, open_notional)
                decisions.append((ds(day), j, s, "long" if side > 0 else "short"))
        for s in sorted(pos):                              # always flat at 15:55
            pr = preps[s]
            close(s, pr["exit_px"][pr["index"][day]], EXIT_SLOT + 1, ("eod_15:55", "15:55"))
        pnl[day], cst[day], expo[day], nord[day] = realized, day_cost, day_expo, n_orders
    idx = pd.DatetimeIndex(eval_days)
    return E3Result(pd.Series(pnl, index=idx, dtype=float), pd.Series(cst, index=idx, dtype=float),
                    pd.Series(expo, index=idx, dtype=float), pd.Series(nord, index=idx, dtype=float),
                    pd.DataFrame(trades), decisions, max_notional)


def run_e3_control(D: IntraDays, sym: str, costs: Costs, eval_days: list) -> E3Result:
    """Buy at the 10:00 bar's open, sell at the 16:00 close, $40k notional, same costs."""
    slip = costs.slip_intraday
    index = {day: k for k, day in enumerate(D.dates)}
    pnl, cst, expo, nord, trades = {}, {}, {}, {}, []
    for day in eval_days:
        d = index.get(day)
        pnl[day] = cst[day] = expo[day] = nord[day] = 0.0
        if d is None:
            continue
        a, b = D.O[d, CTRL_IN_SLOT], D.C[d, CTRL_OUT_SLOT]
        fa, fb = a * (1 + slip), b * (1 - slip)
        sh = int(E3_NOTIONAL_CAP // fa)
        ca, cb = costs.commission(sh, fa), costs.commission(sh, fb) + costs.sell_fees(sh, fb)
        net = sh * fb - cb - (sh * fa + ca)
        c = ca + cb + sh * (a + b) * slip
        pnl[day], cst[day], expo[day], nord[day] = net, c, sh * a * (SLOTS - CTRL_IN_SLOT) / SLOTS / CAPITAL, 2
        trades.append(dict(symbol=sym, entry_date=ds(day), exit_date=ds(day), side="long", entry_time="10:00",
                           exit_time="16:00", shares=sh, entry_px=fa, exit_px=fb, pnl=net, ret_pct=100 * net / (sh * a),
                           R=float("nan"), costs=c, exit_reason="control_eod", hold_days=0))
    idx = pd.DatetimeIndex(eval_days)
    return E3Result(pd.Series(pnl, index=idx, dtype=float), pd.Series(cst, index=idx, dtype=float),
                    pd.Series(expo, index=idx, dtype=float), pd.Series(nord, index=idx, dtype=float),
                    pd.DataFrame(trades), [])


def e3_as_sim(r: E3Result, daily_idx: pd.DatetimeIndex, shy_ret: pd.Series) -> SimResult:
    """An E3 run as a stand-alone $80k account on the daily overlap calendar: cash (flat overnight) earns SHY."""
    eq, e = [CAPITAL], CAPITAL
    for d in daily_idx[1:]:
        e = e * (1 + shy_ret.get(d, 0.0)) + float(r.pnl.get(d, 0.0))
        eq.append(e)
    z = pd.Series(0.0, index=daily_idx)
    return SimResult(pd.Series(eq, index=daily_idx), r.expo.reindex(daily_idx).fillna(0.0),
                     r.cost.reindex(daily_idx).fillna(0.0), r.orders.reindex(daily_idx).fillna(0.0) + z,
                     r.trades, r.decisions)


# ---------------------------------------------------------------- metrics
METRIC_KEYS = ["start", "end", "days", "final_equity", "total_return_pct", "shy_total_return_pct",
               "excess_total_return_pct", "cagr_pct", "shy_cagr_pct", "excess_cagr_pct", "ann_vol_pct", "sharpe",
               "sortino", "max_dd_pct", "worst_month_pct", "pct_profitable_months", "avg_monthly_usd",
               "trades", "trades_per_year", "orders_per_year", "win_rate_pct", "avg_win_pct", "avg_loss_pct",
               "avg_win_R", "avg_loss_R", "profit_factor", "total_costs_usd", "exposure_pct"]


def window(s: pd.Series, a, b, base: bool):
    s = s[s.index <= pd.Timestamp(b)]
    inside = s[s.index >= pd.Timestamp(a)]
    if base:
        before = s[s.index < pd.Timestamp(a)]
        if len(before):
            inside = pd.concat([before.iloc[-1:], inside])
    return inside


def compute_metrics(res: SimResult, a, b, rf: pd.Series, has_trades=True) -> dict:
    eq = window(res.eq, a, b, base=True)
    nan = float("nan")
    out = {k: nan for k in METRIC_KEYS}
    if len(eq) < 2:
        return out
    r = (eq / eq.shift(1) - 1).iloc[1:]
    n = len(r)
    yrs = n / 252
    rfr = rf.reindex(r.index).fillna(0.0)
    tot = eq.iloc[-1] / eq.iloc[0] - 1
    shy_tot = float(np.prod(1 + rfr.to_numpy()) - 1)
    ex = r - rfr
    out.update(start=ds(r.index[0]), end=ds(r.index[-1]), days=n, final_equity=eq.iloc[-1],
               total_return_pct=100 * tot, shy_total_return_pct=100 * shy_tot,
               excess_total_return_pct=100 * ((1 + tot) / (1 + shy_tot) - 1))
    if eq.iloc[-1] > 0:
        out["cagr_pct"] = 100 * ((1 + tot) ** (1 / yrs) - 1)
    out["shy_cagr_pct"] = 100 * ((1 + shy_tot) ** (1 / yrs) - 1)
    out["excess_cagr_pct"] = out["cagr_pct"] - out["shy_cagr_pct"]
    sd = r.std(ddof=1) if n > 1 else nan
    out["ann_vol_pct"] = 100 * sd * math.sqrt(252) if finite(sd) else nan
    exsd = ex.std(ddof=1) if n > 1 else nan
    out["sharpe"] = ex.mean() / exsd * math.sqrt(252) if finite(exsd) and exsd > 1e-12 else nan
    dn = math.sqrt(float(np.mean(np.minimum(ex.to_numpy(), 0) ** 2)))
    out["sortino"] = ex.mean() * 252 / (dn * math.sqrt(252)) if dn > 1e-12 else nan
    out["max_dd_pct"] = 100 * float((eq / eq.cummax() - 1).min())
    m = (1 + r).groupby(r.index.to_period("M")).prod() - 1
    out["worst_month_pct"] = 100 * float(m.min())
    out["pct_profitable_months"] = 100 * float((m > 0).mean())
    out["avg_monthly_usd"] = float(m.mean()) * CAPITAL
    out["total_costs_usd"] = float(window(res.cost, a, b, base=False).sum())
    out["exposure_pct"] = 100 * float(window(res.gross, a, b, base=False).mean())
    out["orders_per_year"] = float(window(res.orders, a, b, base=False).sum()) / yrs
    t = res.trades
    if has_trades and t is not None and len(t):
        t = t[(t["exit_date"] >= ds(a)) & (t["exit_date"] <= ds(b)) & (t["exit_date"] >= out["start"])]
        out["trades"] = len(t)
        out["trades_per_year"] = len(t) / yrs
        if len(t):
            w, l_ = t[t["pnl"] > 0], t[t["pnl"] <= 0]
            out["win_rate_pct"] = 100 * len(w) / len(t)
            out["avg_win_pct"] = float(w["ret_pct"].mean()) if len(w) else nan
            out["avg_loss_pct"] = float(l_["ret_pct"].mean()) if len(l_) else nan
            out["avg_win_R"] = float(w["R"].mean()) if len(w) and w["R"].notna().any() else nan
            out["avg_loss_R"] = float(l_["R"].mean()) if len(l_) and l_["R"].notna().any() else nan
            gl = -float(l_["pnl"].sum())
            out["profit_factor"] = float(w["pnl"].sum()) / gl if gl > 0 else (float("inf") if len(w) else nan)
    elif has_trades:
        out["trades"], out["trades_per_year"] = 0, 0.0
    return out


# ---------------------------------------------------------------- combos / benchmarks
def bench_sim(P: Panel, sym: str, start_i: int) -> SimResult:
    """Frictionless total-return buy-and-hold of one symbol (SPY, SHY) on $80k."""
    cv = P.Cv[start_i - 1:, P.col[sym]]
    idx = P.dates[start_i - 1:]
    eq = pd.Series(CAPITAL * cv / cv[0], index=idx)
    z = pd.Series(0.0, index=idx)
    return SimResult(eq, z + (1.0 if sym != CASH else 0.0), z, z, pd.DataFrame(), [])


def combine(parts: list, weights: list, idx: pd.DatetimeIndex) -> SimResult:
    """Sleeves on their own sub-accounts (weight x $80k), re-balanced to the weights at each month end.
    Built from each sleeve's daily returns; the monthly transfer between sleeves is assumed free."""
    rets = [(p.eq.reindex(idx) / p.eq.reindex(idx).shift(1) - 1).fillna(0.0).to_numpy() for p in parts]
    v = np.array(weights, float) * CAPITAL
    eq = [CAPITAL]
    month = np.asarray(idx.year * 12 + idx.month)
    for t in range(1, len(idx)):
        v = v * (1 + np.array([r[t] for r in rets]))
        eq.append(float(v.sum()))
        if t + 1 < len(idx) and month[t + 1] != month[t]:
            v = np.array(weights, float) * v.sum()
    s = pd.Series(eq, index=idx)
    g = sum(w * p.gross.reindex(idx).fillna(0.0) for w, p in zip(weights, parts))
    c = sum(w * p.cost.reindex(idx).fillna(0.0) for w, p in zip(weights, parts))
    o = sum(p.orders.reindex(idx).fillna(0.0) for p in parts)
    return SimResult(s, g, c, o, pd.DataFrame(), [])


def overlay(base: SimResult, e3: E3Result, idx: pd.DatetimeIndex) -> SimResult:
    """Combo C: Combo A on the full $80k (<=1.0x overnight) plus Engine 3's intraday $ P&L on top."""
    b = base.eq.reindex(idx)
    rb = (b / b.shift(1) - 1).fillna(0.0).to_numpy()
    eq, e = [CAPITAL], CAPITAL
    for t in range(1, len(idx)):
        e = e * (1 + rb[t]) + float(e3.pnl.get(idx[t], 0.0))
        eq.append(e)
    s = pd.Series(eq, index=idx)
    return SimResult(s, base.gross.reindex(idx).fillna(0.0) + e3.expo.reindex(idx).fillna(0.0),
                     base.cost.reindex(idx).fillna(0.0) + e3.cost.reindex(idx).fillna(0.0),
                     base.orders.reindex(idx).fillna(0.0) + e3.orders.reindex(idx).fillna(0.0), pd.DataFrame(), [])


def daily_returns(res: SimResult, idx) -> pd.Series:
    e = res.eq.reindex(idx)
    return (e / e.shift(1) - 1).iloc[1:]


# ---------------------------------------------------------------- variant grids
def e1_variants():
    out = []
    for rb in ("monthly", "weekly"):
        for K in (3, 4):
            for w in ("equal", "invvol"):
                p = dict(E1_BASE, rebalance=rb, K=K, weighting=w)
                out.append((f"rb={rb}|K={K}|w={w}", p))
    return out


def e2_variants():
    out = []
    for thr in (10.0, 15.0):
        for st in ("none", "atr", "pct"):
            p = dict(E2_BASE, rsi_thr=thr, stop=st)
            sname = {"none": "none", "atr": "entry-3ATR14", "pct": "entry-8%"}[st]
            out.append((f"rsi<{thr:g}|stop={sname}", p))
    return out


def name_e1(p):
    return f"rb={p['rebalance']}|K={p['K']}|w={p['weighting']}"


def name_e2(p):
    sname = {"none": "none", "atr": "entry-3ATR14", "pct": "entry-8%"}[p["stop"]]
    return f"rsi<{p['rsi_thr']:g}|stop={sname}"


def name_e3(p):
    return f"{p['symbol']}|{'long_only' if p['long_only'] else 'long_short'}|risk={100 * p['risk']:g}%"


def perturb(v, f, as_int):
    x = v * f
    return int(round(x)) if as_int else round(x, 6)


E1_SENS = [("lookbacks_63_126", ("lb_short", "lb_long"), True), ("vol_window_20", ("vol",), True),
           ("sma_200", ("sma",), True), ("K_3", ("K",), True)]
E2_SENS = [("rsi_threshold_10", ("rsi_thr",), False), ("sma_200", ("sma",), True),
           ("exit_sma_5", ("exit_sma",), True), ("max_hold_7", ("max_hold",), True)]
E3_SENS = [("lookback_14", ("lookback",), True), ("band_mult_1.0", ("mult",), False)]


def sensitivity_rows(engine, mode, base_prm, spec, run_fn, metr_fn):
    """+/-20% one parameter at a time; flags a 'cliff' when a metric flips sign or Sharpe falls >50%."""
    rows = []
    base_m = metr_fn(run_fn(base_prm))
    keys = ["cagr_pct", "excess_cagr_pct", "sharpe", "max_dd_pct", "profit_factor", "trades_per_year"]
    rows.append(dict(engine=engine, mode=mode, param="BASE", direction="0%", value_base="", value_used="",
                     **{k: base_m[k] for k in keys}, sign_change="", sharpe_drop_gt_50pct="", cliff=""))
    for label, names, as_int in spec:
        for f, tag in ((0.8, "-20%"), (1.2, "+20%")):
            p = dict(base_prm)
            for nm in names:
                p[nm] = perturb(base_prm[nm], f, as_int)
            m = metr_fn(run_fn(p))
            flips = []
            for k in ("cagr_pct", "excess_cagr_pct", "sharpe"):
                if finite(base_m[k]) and finite(m[k]) and np.sign(base_m[k]) != np.sign(m[k]):
                    flips.append(k)
            if finite(base_m["profit_factor"]) and finite(m["profit_factor"]) and \
                    (base_m["profit_factor"] > 1) != (m["profit_factor"] > 1):
                flips.append("profit_factor_vs_1")
            drop = finite(base_m["sharpe"]) and finite(m["sharpe"]) and base_m["sharpe"] > 0 and \
                m["sharpe"] < 0.5 * base_m["sharpe"]
            rows.append(dict(engine=engine, mode=mode, param=label, direction=tag,
                             value_base="/".join(str(base_prm[n]) for n in names),
                             value_used="/".join(str(p[n]) for n in names),
                             **{k: m[k] for k in keys}, sign_change=";".join(flips),
                             sharpe_drop_gt_50pct=bool(drop), cliff=bool(flips or drop)))
    return rows


# ---------------------------------------------------------------- the research run
def periods_for(end, overlap):
    ps = [("full", EVAL_START, end), ("in_sample_2012_2020", EVAL_START, IS_END), ("oos_2021_end", OOS_START, end)]
    if overlap:
        ps.append(("overlap_e3", overlap[0], overlap[1]))
    return ps


def run_research(out_dir, cache, offline, synthetic=False):
    os.makedirs(out_dir, exist_ok=True)
    os.makedirs(cache, exist_ok=True)
    costs = Costs()
    manifest, notes, errors = [], [], []
    log(f"[atlas] data ({'offline/cache' if offline else 'download'}) -> {cache}")
    daily = {}
    for s in DAILY_SYMBOLS:
        df = load_daily(s, cache, offline, manifest)
        if df is not None:
            daily[s] = df
    intr = {}
    for s in INTRADAY_SYMBOLS:
        df = load_intraday(s, cache, offline, manifest)
        if df is not None:
            intr[s] = df
    pd.DataFrame(manifest).to_csv(os.path.join(out_dir, "data_manifest.csv"), index=False)
    if any("stooq" in m["source"] for m in manifest):
        notes.append("Some daily symbols came from stooq (split- but not dividend-adjusted): their total return "
                     "excludes dividends; see data_manifest.csv.")
    missing = [s for s in DAILY_SYMBOLS if s not in daily]
    if missing:
        notes.append(f"Daily symbols missing and left out of the universes: {missing}")

    P = build_panel(daily)
    start_i = int(np.searchsorted(P.dates, pd.Timestamp(EVAL_START)))
    end = P.dates[-1]
    rf = pd.Series(P.shy_ret, index=P.dates)
    log(f"[atlas] daily calendar {ds(P.dates[0])}..{ds(end)}; evaluation from {ds(P.dates[start_i])}")

    # ---- Engines 1 and 2: every variant, both modes
    runs = {}   # (engine, variant, mode) -> SimResult
    t0 = time.time()
    for name, p in e1_variants():
        for mode in MODES:
            runs[("E1", name, mode)] = run_e1(P, p, mode, costs, start_i)
    for name, p in e2_variants():
        for mode in MODES:
            runs[("E2", name, mode)] = run_e2(P, p, mode, costs, start_i)
    log(f"[atlas] engines 1+2: {len(runs)} runs in {time.time() - t0:.1f}s")
    for k, r in runs.items():
        if r.min_cash < -1e-6 or r.max_gross > 1.0 + 1e-9:
            errors.append(f"{k}: overnight limit broken (min cash {r.min_cash:.2f}, max gross {r.max_gross:.4f})")
    spy, shy = bench_sim(P, "SPY", start_i), bench_sim(P, CASH, start_i)
    base1, base2 = name_e1(E1_BASE), name_e2(E2_BASE)
    full_idx = P.dates[start_i - 1:]
    combo_a = {m: combine([runs[("E1", base1, m)], runs[("E2", base2, m)]], [0.5, 0.5], full_idx) for m in MODES}

    # ---- Engine 3 (intraday, ~60 days; overlap period only)
    e3_runs, e3_sims, overlap, overlap_idx, ID, e3_eval = {}, {}, None, None, {}, []
    try:
        for s, df in intr.items():
            d = build_intraday(df)
            if d is not None:
                ID[s] = d
        master = sorted(set().union(*[set(d.dates) for d in ID.values()])) if ID else []
        warm = E3_BASE["lookback"]
        e3_eval = master[warm:]
        if len(e3_eval) >= 2:
            pos_a = int(np.searchsorted(P.dates, e3_eval[0]))
            overlap_idx = P.dates[max(pos_a - 1, 0): int(np.searchsorted(P.dates, e3_eval[-1], side="right"))]
            overlap = (e3_eval[0], e3_eval[-1])
            for sym in list(ID) + (["ALL4"] if len(ID) > 1 else []):
                syms = list(ID) if sym == "ALL4" else [sym]
                for lo_ in (False, True):
                    for risk in (0.005, 0.010):
                        p = dict(E3_BASE, symbol=sym, long_only=lo_, risk=risk)
                        e3_runs[name_e3(p)] = run_e3(ID, syms, p, costs, e3_eval)
                if sym != "ALL4":
                    e3_runs[f"{sym}|control_10:00-16:00"] = run_e3_control(ID[sym], sym, costs, e3_eval)
            for k, r in e3_runs.items():
                if r.max_notional > E3_NOTIONAL_CAP + 1e-6:
                    errors.append(f"E3 {k}: notional cap broken ({r.max_notional:.0f})")
                e3_sims[k] = e3_as_sim(r, overlap_idx, rf)
            log(f"[atlas] engine 3: {len(e3_runs)} runs on {len(e3_eval)} sessions "
                f"{ds(overlap[0])}..{ds(overlap[1])} (after a {warm}-session warm-up)")
        else:
            notes.append("Engine 3 skipped: fewer than lookback+2 full intraday sessions available.")
    except Exception as e:  # noqa: BLE001 - Engine 3 failing must not lose Engines 1+2
        errors.append(f"Engine 3 failed: {type(e).__name__}: {e}")
        log(f"[atlas] ENGINE 3 FAILED: {e}")
    e3_base_name = name_e3(E3_BASE)
    have_e3 = e3_base_name in e3_runs

    # ---- summary
    summary = []

    def add(engine, variant, mode, res, is_base, periods, has_trades=True):
        for pname, a, b in periods:
            m = compute_metrics(res, a, b, rf, has_trades)
            summary.append(dict(engine=engine, variant=variant, mode=mode, period=pname, is_base=is_base, **m))

    per = periods_for(end, overlap)
    for (eng, var, mode), r in runs.items():
        add(eng, var, mode, r, var == (base1 if eng == "E1" else base2), per)
    add("BENCH", "SPY_buy_hold", "-", spy, False, per, has_trades=False)
    add("BENCH", "SHY_cash_proxy", "-", shy, False, per, has_trades=False)
    for m in MODES:
        add("COMBO_A", "50%E1+50%E2 (1.0x)", m, combo_a[m], True, per, has_trades=False)
    combo_b, combo_c = {}, {}
    if have_e3:
        op = [("overlap_e3", overlap[0], overlap[1])]
        for k, s in e3_sims.items():
            add("E3", k, "intraday", s, k == e3_base_name, op)
        for m in MODES:
            combo_b[m] = combine([runs[("E1", base1, m)], runs[("E2", base2, m)], e3_sims[e3_base_name]],
                                 [0.4, 0.4, 0.2], overlap_idx)
            combo_c[m] = overlay(combo_a[m], e3_runs[e3_base_name], overlap_idx)
            add("COMBO_B", "40%E1+40%E2+20%E3 (overlap only)", m, combo_b[m], True, op, has_trades=False)
            add("COMBO_C", "ComboA on $80k + E3 overlay $ (overlap only)", m, combo_c[m], True, op, has_trades=False)

    # ---- yearly (Engines 1+2, benchmarks, Combo A; E3 is never put on a yearly 14-year table)
    yearly = []
    years = range(P.dates[start_i].year, end.year + 1)
    items = [(e, v, m, r) for (e, v, m), r in runs.items()] + [("BENCH", "SPY_buy_hold", "-", spy),
                                                              ("BENCH", "SHY_cash_proxy", "-", shy)] + \
            [("COMBO_A", "50%E1+50%E2 (1.0x)", m, combo_a[m]) for m in MODES]
    for eng, var, mode, r in items:
        for y in years:
            a, b = pd.Timestamp(f"{y}-01-01"), pd.Timestamp(f"{y}-12-31")
            m = compute_metrics(r, a, b, rf, has_trades=eng in ("E1", "E2"))
            yearly.append(dict(engine=eng, variant=var, mode=mode, year=y, partial=bool(b > end),
                               is_base=var in (base1, base2) or eng == "COMBO_A",
                               return_pct=m["total_return_pct"], shy_return_pct=m["shy_total_return_pct"],
                               excess_return_pct=m["excess_total_return_pct"], max_dd_pct=m["max_dd_pct"],
                               sharpe=m["sharpe"], trades=m["trades"], total_costs_usd=m["total_costs_usd"]))

    # ---- sensitivity (BASE configs, +/-20% one at a time)
    sens = []
    t0 = time.time()
    for mode in MODES:
        sens += sensitivity_rows("E1", mode, E1_BASE, E1_SENS, lambda p, mode=mode: run_e1(P, p, mode, costs, start_i),
                                 lambda r: compute_metrics(r, EVAL_START, end, rf))
        sens += sensitivity_rows("E2", mode, E2_BASE, E2_SENS, lambda p, mode=mode: run_e2(P, p, mode, costs, start_i),
                                 lambda r: compute_metrics(r, EVAL_START, end, rf))
    if have_e3:
        # common window for every E3 sensitivity run = after the longest lookback tried (17), base re-run on it too
        warm_s = max(perturb(E3_BASE["lookback"], 1.2, True), E3_BASE["lookback"])
        master = sorted(set().union(*[set(d.dates) for d in ID.values()]))
        ev = master[warm_s:]
        if len(ev) >= 2:
            pa = int(np.searchsorted(P.dates, ev[0]))
            idx_s = P.dates[max(pa - 1, 0): int(np.searchsorted(P.dates, ev[-1], side="right"))]
            for sym in list(ID) + (["ALL4"] if len(ID) > 1 else []):
                syms = list(ID) if sym == "ALL4" else [sym]
                bp = dict(E3_BASE, symbol=sym)
                sens += sensitivity_rows(f"E3:{sym}|long_short|risk=0.5%", "intraday", bp, E3_SENS,
                                         lambda p, syms=syms: e3_as_sim(run_e3(ID, syms, p, costs, ev), idx_s, rf),
                                         lambda r: compute_metrics(r, ev[0], ev[-1], rf))
    log(f"[atlas] sensitivity: {len(sens)} rows in {time.time() - t0:.1f}s")

    # ---- correlations
    corr_rows, corr_json = [], {}

    def corr_block(scope, mode, series: dict):
        df = pd.DataFrame(series).dropna()
        c = df.corr()
        corr_json[f"{scope}|{mode}"] = {"n_days": len(df), "matrix": c.round(4).to_dict()}
        names = list(series)
        for i_, a in enumerate(names):
            for b in names[i_ + 1:]:
                corr_rows.append(dict(scope=scope, mode=mode, series_a=a, series_b=b, corr=float(c.loc[a, b]),
                                      n_days=len(df), start=ds(df.index[0]), end=ds(df.index[-1])))

    for m in MODES:
        corr_block("full", m, {"E1": daily_returns(runs[("E1", base1, m)], full_idx),
                               "E2": daily_returns(runs[("E2", base2, m)], full_idx),
                               "SPY": daily_returns(spy, full_idx), "ComboA": daily_returns(combo_a[m], full_idx)})
        if have_e3:
            corr_block("overlap_e3", m, {"E1": daily_returns(runs[("E1", base1, m)], overlap_idx),
                                         "E2": daily_returns(runs[("E2", base2, m)], overlap_idx),
                                         "E3": daily_returns(e3_sims[e3_base_name], overlap_idx),
                                         "SPY": daily_returns(spy, overlap_idx)})

    # ---- equity curves
    curves = pd.DataFrame(index=full_idx)
    curves.index.name = "date"
    curves["SHY"] = shy.eq
    curves["SPY_buy_hold"] = spy.eq
    for m in MODES:
        curves[f"E1_BASE_{m}"] = runs[("E1", base1, m)].eq
        curves[f"E2_BASE_{m}"] = runs[("E2", base2, m)].eq
        curves[f"ComboA_{m}"] = combo_a[m].eq
    if have_e3:   # overlap-only columns (empty elsewhere), each rebased to $80k at the overlap start
        curves["E3_BASE_overlap"] = e3_sims[e3_base_name].eq
        curves["E3_BASE_overlay_cum_pnl_overlap"] = e3_runs[e3_base_name].pnl.reindex(overlap_idx).fillna(0.0).cumsum()
        for m in MODES:
            curves[f"ComboB_{m}_overlap"] = combo_b[m].eq
            curves[f"ComboC_{m}_overlap"] = combo_c[m].eq

    # ---- trades
    tr = []
    for (eng, var, mode), r in runs.items():
        if len(r.trades):
            tr.append(r.trades.assign(engine=eng, variant=var, mode=mode))
    for k, r in e3_runs.items():
        if len(r.trades):
            tr.append(r.trades.assign(engine="E3", variant=k, mode="intraday"))
    trades = pd.concat(tr, ignore_index=True) if tr else pd.DataFrame()
    if len(trades):
        first = ["engine", "variant", "mode"]
        trades = trades[first + [c for c in trades.columns if c not in first]]

    # ---- write
    summ = pd.DataFrame(summary)
    summ.to_csv(os.path.join(out_dir, "research_summary.csv"), index=False)
    pd.DataFrame(yearly).to_csv(os.path.join(out_dir, "research_yearly.csv"), index=False)
    pd.DataFrame(sens).to_csv(os.path.join(out_dir, "research_sensitivity.csv"), index=False)
    curves.to_csv(os.path.join(out_dir, "research_equity_curves.csv"))
    trades.to_csv(os.path.join(out_dir, "research_trades.csv"), index=False)
    pd.DataFrame(corr_rows).to_csv(os.path.join(out_dir, "research_correlations.csv"), index=False)

    notes += NOTES
    settings = dict(capital=CAPITAL, data_start=DATA_START, eval_start=EVAL_START, eval_end=ds(end),
                    in_sample=[EVAL_START, IS_END], out_of_sample=[OOS_START, ds(end)],
                    overlap_e3=[ds(overlap[0]), ds(overlap[1])] if overlap else None,
                    e3_sessions=len(e3_eval), costs=asdict(costs), modes=list(MODES),
                    e1_universe=list(E1_UNIVERSE), e2_universe=list(E2_UNIVERSE), cash_proxy=CASH,
                    intraday_symbols=list(INTRADAY_SYMBOLS), e1_rebalance_band=E1_REBAL_BAND,
                    e3_notional_cap=E3_NOTIONAL_CAP, e3_daily_stop=E3_DAILY_STOP, synthetic=synthetic,
                    generated_utc=dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
                    pandas=pd.__version__, numpy=np.__version__)
    base_defs = dict(E1=dict(E1_BASE, name=base1), E2=dict(E2_BASE, name=base2), E3=dict(E3_BASE, name=e3_base_name),
                     COMBO_A="50% E1 BASE + 50% E2 BASE, $40k sub-accounts, sleeves re-balanced monthly, 1.0x",
                     COMBO_B="40% E1 + 40% E2 + 20% E3 BASE sleeves (overlap period only)",
                     COMBO_C="Combo A on $80k (<=1.0x overnight) + E3 BASE intraday $ overlay (overlap only)")
    base_trades = trades[trades["variant"].isin([base1, base2, e3_base_name])] if len(trades) else trades
    curves_m = curves.groupby(curves.index.to_period("M")).last()
    curves_m.index = curves_m.index.astype(str)
    blob = dict(settings=settings, base_configs=base_defs,
                variants=dict(E1=[n for n, _ in e1_variants()], E2=[n for n, _ in e2_variants()],
                              E3=sorted(e3_runs)),
                notes=notes, errors=errors, data_manifest=manifest, summary=summary, yearly=yearly,
                sensitivity=sens, correlations=dict(rows=corr_rows, matrices=corr_json),
                equity_curves_month_end=curves_m.reset_index(names="month").to_dict("records"),
                trades_base_only=base_trades.to_dict("records"),
                files=["research_summary.csv", "research_yearly.csv", "research_sensitivity.csv",
                       "research_equity_curves.csv", "research_trades.csv", "research_correlations.csv",
                       "data_manifest.csv", "research_summary.json"])
    with open(os.path.join(out_dir, "research_summary.json"), "w") as f:
        json.dump(jsonable(blob), f, indent=1, allow_nan=False)

    print_headline(summ, errors)
    return dict(P=P, runs=runs, e3_runs=e3_runs, ID=ID, e3_eval=e3_eval, summary=summ, errors=errors,
                start_i=start_i, costs=costs)


NOTES = [
    "Survivorship: all daily instruments are ETFs that existed through the whole period; no delisted names.",
    "Cash: idle cash earns SHY's daily total return with no trading cost (a sweep stand-in); SGOV is the modern "
    "near-zero-duration alternative but has no history before 2020, so SHY is used throughout for consistency.",
    "No overnight margin: whole shares, buys never exceed cash, overnight gross <= 1.0x, so $0 interest is charged.",
    "Execution 'preclose' fills at day t's close (a 15:55 ET order); 'next_open' fills at day t+1's open. "
    "Signals use data up to t's close only (checked by --selftest).",
    "E1: the regime filter is checked daily: a close of SPY below its SMA200 moves everything to cash at the next "
    "fill; re-entry only at the next scheduled rebalance. Ranks/eligibility are evaluated on rebalance days only. "
    "A held name is resized only when off target by >10% of its target $ (fixed, not a tuned parameter). "
    "Inverse-vol weights scale the filled slots by (filled/K) so unfilled slots stay in cash.",
    "E1 trade statistics count one 'trade' per holding episode of a symbol (first buy to full exit); resizes are "
    "orders inside that episode. ret_pct = net P&L / total $ bought.",
    "E2: entries sized 20% of equity at the decision close; a symbol stopped out today cannot re-enter the same day. "
    "Stops are checked on each day after the entry fill against the day's low; fill at the stop, or at the open "
    "when the open gapped below it.",
    "E3: the price at a check time T is the close of the 5-minute bar ending at T; VWAP is cumulative from 09:30 "
    "with the bar's typical price; sigma for a bucket uses the previous `lookback` sessions only (the first "
    "`lookback` sessions are warm-up). The forced exit is the close of the bar ending 15:55. Shares = risk$ / "
    "|entry - (band or VWAP boundary at entry)|, notional capped at $40k (shared across symbols in ALL4); the "
    "-$1,200 daily stop (realized + open P&L at a check time) blocks new entries only. A symbol that exits at a check "
    "cannot re-enter on the same side at that same check (it may flip). Half-day sessions dropped. "
    "Control = $40k notional bought at the 10:00 bar's open and sold at the 16:00 close. "
    "E3 R = net P&L / the risk budget ($400 or $800): the boundary is a trailing level checked only every 30 "
    "minutes, not a resting stop, and when price sits just past the band the risk per share is tiny, the $40k "
    "notional cap binds and the actual initial risk (also in research_trades.csv) is far below the budget; then the "
    "0.5% and 1.0% risk variants can be identical.",
    "E3 has only ~60 days (Yahoo 5m limit): its statistics are anecdotal, CAGR/Sharpe annualise a few weeks and "
    "must not be read as long-run estimates. It is never spliced into the 14-year curves.",
    "Combos are built from each sleeve's daily returns with month-end re-balancing assumed free; Combo C adds "
    "E3's raw $ P&L to Combo A (intraday gross can reach 1.0x + $40k, which needs the margin account's intraday "
    "buying power; nothing is held overnight on margin).",
    "Sensitivity: each core parameter is perturbed -20% and +20% one at a time; integer parameters are rounded to "
    "the nearest integer (K 3 -> 2 and 4; max hold 7 -> 6 and 8; E1 lookbacks 63/126 move together). E3 "
    "sensitivity uses a common window after the longest lookback tried (17) with BASE re-run on that window.",
    "SPY/SHY benchmarks are frictionless total-return series (Yahoo adjclose).",
    "research_summary.json holds every table except: trades for BASE configs only (all trades are in "
    "research_trades.csv) and equity curves at month-end (daily in research_equity_curves.csv).",
]


def jsonable(x):
    if isinstance(x, dict):
        return {str(k): jsonable(v) for k, v in x.items()}
    if isinstance(x, (list, tuple)):
        return [jsonable(v) for v in x]
    if isinstance(x, (np.bool_, bool)):
        return bool(x)
    if isinstance(x, (np.integer,)):
        return int(x)
    if isinstance(x, (float, np.floating)):
        return float(x) if math.isfinite(float(x)) else None
    if isinstance(x, pd.Timestamp):
        return ds(x)
    if x is pd.NaT:
        return None
    return x


def print_headline(summ: pd.DataFrame, errors):
    cols = ["engine", "variant", "mode", "period", "cagr_pct", "excess_cagr_pct", "sharpe", "max_dd_pct",
            "trades_per_year", "profit_factor", "total_costs_usd"]
    s = summ[(summ["is_base"]) | (summ["engine"] == "BENCH")]
    with pd.option_context("display.width", 220, "display.max_columns", 20, "display.max_rows", 200,
                           "display.float_format", "{:.2f}".format):
        log("\n[atlas] BASE configs and benchmarks:")
        log(s[cols].to_string(index=False))
    if errors:
        log("\n[atlas] ERRORS:\n  " + "\n  ".join(errors))


# ---------------------------------------------------------------- synthetic data (self-test only)
def synth_daily(start="2010-01-01", end="2026-12-10"):
    """Deterministic (seeded) synthetic daily bars with bull, crash and bear regimes."""
    dates = pd.bdate_range(start, end)
    n = len(dates)
    rng = np.random.default_rng(20240611)
    yr = np.asarray(dates.year + (dates.dayofyear - 1) / 365.0)
    drift = np.full(n, 0.0007)
    drift[(yr > 2015.6) & (yr < 2016.1)] = -0.0012
    drift[(yr > 2018.75) & (yr < 2019.0)] = -0.003
    drift[(yr > 2020.13) & (yr < 2020.25)] = -0.006
    drift[(yr > 2022.0) & (yr < 2022.8)] = -0.0012
    mkt = drift + rng.normal(0, 0.009, n)
    prof = {"SPY": (1.0, .003, 0), "QQQ": (1.2, .006, .0002), "IWM": (1.1, .008, -.0001), "XLK": (1.2, .007, .0002),
            "XLF": (1.1, .008, 0), "XLE": (0.9, .013, -.0002), "XLV": (0.7, .006, .0001), "XLI": (1.0, .006, 0),
            "XLY": (1.1, .007, .0001), "SMH": (1.5, .012, .0003), "GLD": (0.05, .009, .0001),
            "TLT": (-0.2, .008, 0), "SHY": (0.0, .0006, .00007)}
    out = {}
    for s in DAILY_SYMBOLS:
        beta, idio, alpha = prof[s]
        r = alpha + beta * mkt + rng.normal(0, idio, n)
        if s == CASH:
            r = 0.00008 + rng.normal(0, 0.0005, n)
        c = 100 * np.exp(np.cumsum(np.log1p(r)))
        vol = max(idio, 0.003) + abs(beta) * 0.009
        o = np.r_[c[0], c[:-1]] * (1 + rng.normal(0, 0.3 * vol, n))
        h = np.maximum(o, c) * (1 + np.abs(rng.normal(0, 0.4 * vol, n)))
        lo = np.minimum(o, c) * (1 - np.abs(rng.normal(0, 0.4 * vol, n)))
        df = pd.DataFrame({"open": o, "high": h, "low": lo, "close": c, "raw_close": c,
                           "volume": 1e6, "source": "synthetic"}, index=dates)
        df.index.name = "date"
        out[s] = df
    return out


def synth_intraday(daily_dates, n_days=45):
    """Deterministic synthetic 5-minute sessions (with one half day) for the intraday symbols."""
    rng = np.random.default_rng(777)
    days = list(daily_dates[-n_days:])
    base = {"SPY": 600.0, "QQQ": 520.0, "PLTR": 150.0}
    out = {s: [] for s in INTRADAY_SYMBOLS}
    last = dict(base, TQQQ=80.0)
    for k, day in enumerate(days):
        half = k == 20
        nb = 42 if half else SLOTS
        trend = rng.normal(0, 0.00015)                    # some sessions trend strongly
        gap = rng.normal(0, 0.004)
        mk = trend + rng.normal(0, 0.0009, nb)
        for s in INTRADAY_SYMBOLS:
            if s == "PLTR" and k == 30:
                continue                                   # a missing session
            lev = {"SPY": 1.0, "QQQ": 1.2, "TQQQ": 3.6, "PLTR": 2.5}[s]
            r = lev * mk + rng.normal(0, 0.0006 * lev, nb)
            o0 = last[s] * (1 + lev * gap)
            c = o0 * np.exp(np.cumsum(r))
            o = np.r_[o0, c[:-1]]
            h = np.maximum(o, c) * (1 + np.abs(rng.normal(0, 0.0004 * lev, nb)))
            lo = np.minimum(o, c) * (1 - np.abs(rng.normal(0, 0.0004 * lev, nb)))
            v = 1e5 * (1 + np.abs(rng.normal(0, 0.5, nb)))
            t = [day + pd.Timedelta(minutes=570 + 5 * j) for j in range(nb)]
            out[s].append(pd.DataFrame({"open": o, "high": h, "low": lo, "close": c, "volume": v},
                                       index=pd.DatetimeIndex(t, name="datetime")))
            last[s] = c[-1]
    return {s: pd.concat(v) for s, v in out.items()}


# ---------------------------------------------------------------- self-checks
def check_costs(costs: Costs):
    """Known trades' commission and fees, by hand."""
    ok = True
    # Sell 1,000 shares, reference $400.00, 5 bps slippage -> fill $399.80, proceeds $399,800
    fill = 400.0 * (1 - 0.0005)
    comm = costs.commission(1000, fill)          # 1000 * 0.005 = $5.00 (> $1 min, < 1% cap)
    fees = costs.sell_fees(1000, fill)           # SEC 399,800 * 27.80 / 1e6 = 11.11444 ; TAF 1000 * 0.000166 = 0.166
    hand = 5.00 + 399_800 * 27.80 / 1e6 + 0.166
    ok &= abs(fill - 399.80) < 1e-9 and abs(comm - 5.00) < 1e-9 and abs(comm + fees - hand) < 1e-9
    log(f"  cost check A: sell 1000 @ ref 400 -> fill {fill:.2f}, commission {comm:.2f}, SEC+TAF {fees:.5f}, "
        f"total {comm + fees:.5f} (hand {hand:.5f}), slippage $ {1000 * 400 * 0.0005:.2f}")
    # Buy 100 shares @ $50.025 (ref 50, 5 bps): 100*0.005 = 0.50 -> $1.00 minimum
    c2 = costs.commission(100, 50.025)
    ok &= abs(c2 - 1.00) < 1e-12
    # Buy 1 share @ $20: $1 minimum capped at 1% of $20 = $0.20
    c3 = costs.commission(1, 20.0)
    ok &= abs(c3 - 0.20) < 1e-12
    # Sell 100,000 shares @ $10: TAF 16.60 capped at 8.30; SEC 1,000,000 * 27.8/1e6 = 27.80; commission $500
    f4 = costs.sell_fees(100_000, 10.0)
    ok &= abs(f4 - (27.80 + 8.30)) < 1e-9 and abs(costs.commission(100_000, 10.0) - 500.0) < 1e-9
    log(f"  cost check B: min $1 -> {c2:.2f}; 1% cap -> {c3:.2f}; TAF cap -> fees {f4:.2f} (27.80 + 8.30)")
    # The Account applies the same numbers: buy then sell 100 @ 50 with no price move
    acct = Account({"X": 0}, costs, 0.0005)
    acct.buy("X", 100, 50.0, 0, pd.Timestamp("2020-01-02"))
    acct.sell("X", 100, 50.0, 1, pd.Timestamp("2020-01-03"), "test")
    sf = 50 * 0.9995
    hand_pnl = (100 * sf - costs.commission(100, sf) - (100 * sf * 27.8e-6 + 0.0166)) - (100 * 50.025 + 1.00)
    t = acct.trades[0]
    ok &= abs(t["pnl"] - hand_pnl) < 1e-9 and abs(acct.cash - (CAPITAL + hand_pnl)) < 1e-9
    log(f"  cost check C: round trip 100 @ 50 -> P&L {t['pnl']:.4f} (hand {hand_pnl:.4f}), costs {t['costs']:.4f}")
    return bool(ok)


def check_lookahead(P: Panel, start_i: int, costs: Costs):
    """Changing every price after day t must not change any decision made at or before t, nor equity up to t."""
    n = len(P.dates)
    cuts = [start_i + (n - start_i) * f // 10 for f in (2, 5, 8)]
    cfgs = [("E1", run_e1, E1_BASE), ("E1", run_e1, dict(E1_BASE, rebalance="weekly", K=4, weighting="invvol")),
            ("E2", run_e2, E2_BASE), ("E2", run_e2, dict(E2_BASE, rsi_thr=15.0, stop="atr")),
            ("E2", run_e2, dict(E2_BASE, stop="pct"))]
    ok, checked = True, 0
    for eng, fn, prm in cfgs:
        for mode in MODES:
            base = fn(P, prm, mode, costs, start_i)
            for t in cuts:
                tday = ds(P.dates[t])
                for kind in ("crash", "boom"):
                    alt = fn(perturbed_panel(P, t, kind), prm, mode, costs, start_i)
                    d0 = [d for d in base.decisions if d[0] <= tday]
                    d1 = [d for d in alt.decisions if d[0] <= tday]
                    e0, e1 = base.eq[base.eq.index <= P.dates[t]], alt.eq[alt.eq.index <= P.dates[t]]
                    same = d0 == d1 and np.allclose(e0.to_numpy(), e1.to_numpy(), rtol=0, atol=1e-6)
                    changed_after = base.decisions != alt.decisions or not np.allclose(base.eq, alt.eq)
                    checked += 1
                    if not same:
                        ok = False
                        log(f"  LOOK-AHEAD FAIL {eng} {prm} {mode} t={tday} {kind}")
                    if not changed_after:
                        log(f"  (note: perturbation after {tday} changed nothing for {eng} {mode})")
    log(f"  look-ahead E1/E2: {checked} perturbation checks, {'all passed' if ok else 'FAILED'}")
    return ok


def check_lookahead_e3(ID: dict, eval_days: list, costs: Costs):
    """E3: perturbing bars after a check time must not change decisions up to that time."""
    if "SPY" not in ID or len(eval_days) < 4:
        return True
    D = ID["SPY"]
    ok = True
    for frac, j0 in ((0.4, 3), (0.7, 7)):
        day = eval_days[int(len(eval_days) * frac)]
        d = D.dates.index(day)
        k0 = CHECK_SLOTS[j0]
        f = np.ones_like(D.C)
        f[d, k0 + 1:] = 0.97
        f[d + 1:, :] = 1.05
        D2 = IntraDays(D.dates, D.O * f, D.H * f, D.L * f, D.C * f, D.V)
        for prm in (E3_BASE, dict(E3_BASE, long_only=True, risk=0.01)):
            a = run_e3({"SPY": D}, ["SPY"], prm, costs, eval_days).decisions
            b = run_e3({"SPY": D2}, ["SPY"], prm, costs, eval_days).decisions
            keep = lambda x: x[0] < ds(day) or (x[0] == ds(day) and x[1] <= j0)  # noqa: E731
            if [x for x in a if keep(x)] != [x for x in b if keep(x)]:
                ok = False
                log(f"  E3 LOOK-AHEAD FAIL at {ds(day)} {CHECK_TIMES[j0]}")
    log(f"  look-ahead E3: {'passed' if ok else 'FAILED'}")
    return ok


def check_outputs(out_dir):
    ok = True
    files = ["research_summary.csv", "research_yearly.csv", "research_sensitivity.csv", "research_equity_curves.csv",
             "research_trades.csv", "research_correlations.csv", "data_manifest.csv", "research_summary.json"]
    for f in files:
        p = os.path.join(out_dir, f)
        if not os.path.exists(p) or os.path.getsize(p) < 50:
            ok = False
            log(f"  MISSING/EMPTY {f}")
    s = pd.read_csv(os.path.join(out_dir, "research_summary.csv"))
    need = {"E1", "E2", "E3", "BENCH", "COMBO_A", "COMBO_B", "COMBO_C"}
    if not need <= set(s["engine"]):
        ok = False
        log(f"  summary lacks engines {need - set(s['engine'])}")
    core = s[s["engine"].isin(["E1", "E2", "COMBO_A"]) & (s["period"] == "full")]
    for c in ("cagr_pct", "sharpe", "max_dd_pct", "total_return_pct"):
        if not np.isfinite(core[c]).all():
            ok = False
            log(f"  non-finite {c} in summary")
    if (s["max_dd_pct"] > 0).any() or (s["max_dd_pct"] < -100).any():
        ok = False
    y = pd.read_csv(os.path.join(out_dir, "research_yearly.csv"))
    for yr in (2018, 2020, 2022, 2023, 2024, 2025, 2026):
        if yr not in set(y["year"]):
            ok = False
            log(f"  yearly table lacks {yr}")
    sens = pd.read_csv(os.path.join(out_dir, "research_sensitivity.csv"))
    if not {"E1", "E2"} <= set(sens["engine"]) or not sens["engine"].str.startswith("E3").any():
        ok = False
    with open(os.path.join(out_dir, "research_summary.json")) as f:
        json.load(f)
    log(f"  outputs: {len(files)} files, summary {len(s)} rows, yearly {len(y)}, sensitivity {len(sens)} "
        f"-> {'ok' if ok else 'PROBLEM'}")
    return ok


def selftest():
    root = tempfile.mkdtemp(prefix="atlas_selftest_")
    cache, out = os.path.join(root, "cache"), os.path.join(root, "out")
    os.makedirs(cache)
    log(f"[selftest] synthetic data -> {cache}")
    daily = synth_daily()
    for s, df in daily.items():
        df.to_csv(os.path.join(cache, f"{s}_1d.csv"))
    for s, df in synth_intraday(daily["SPY"].index).items():
        df.to_csv(os.path.join(cache, f"{s}_5m.csv"))
    t0 = time.time()
    res = run_research(out, cache, offline=True, synthetic=True)
    log(f"[selftest] pipeline done in {time.time() - t0:.1f}s; outputs in {out}")
    log("[selftest] checks:")
    results = {"costs": check_costs(res["costs"]),
               "lookahead_e1_e2": check_lookahead(res["P"], res["start_i"], res["costs"]),
               "lookahead_e3": check_lookahead_e3(res["ID"], res["e3_eval"], res["costs"]),
               "outputs": check_outputs(out),
               "no_errors": not res["errors"]}
    # determinism: a second run gives identical numbers
    res2 = run_research(os.path.join(root, "out2"), cache, offline=True, synthetic=True)
    a = res["summary"].to_csv(index=False)
    b = res2["summary"].to_csv(index=False)
    results["deterministic"] = a == b
    log("[selftest] " + ", ".join(f"{k}={'PASS' if v else 'FAIL'}" for k, v in results.items()))
    return all(results.values())


# ---------------------------------------------------------------- CLI
def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--out", default="results/atlas")
    ap.add_argument("--cache", default=None, help="raw download cache (default: <out>/cache)")
    ap.add_argument("--offline", action="store_true", help="use cached CSVs only, no network")
    ap.add_argument("--selftest", action="store_true", help="synthetic data end to end + self-checks")
    a = ap.parse_args(argv)
    if a.selftest:
        return 0 if selftest() else 1
    res = run_research(a.out, a.cache or os.path.join(a.out, "cache"), a.offline)
    return 1 if res["errors"] else 0


if __name__ == "__main__":
    sys.exit(main())
