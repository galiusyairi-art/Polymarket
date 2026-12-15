#!/usr/bin/env python3
"""Atlas Quant Discovery Suite, Track B: an offline, read-only backtest of two intraday index-futures families.

  B1  leveraged-ETF end-of-day rebalancing flow: at t_entry, if the day's move from the prior RTH close is at least
      thr, follow its sign until 15:50 / 15:58 ET, with a 1.0% catastrophe stop.
  B2  30-minute noise area + VWAP momentum (Zarattini, Aziz & Barbon 2024): break of a band built from the trailing
      14-session mean absolute move at each half hour, trailed on max(band, VWAP), flat at 15:58.

Data: Alpaca Market Data v2 1-minute bars of QQQ and SPY (feed=sip, fallback iex; adjustment=split), regular hours
only (09:30-16:00 America/New_York, early closes at 13:00), downloaded with the Alpaca downloader of
scripts/research_dna_scalp.py. QQQ is the signal proxy for MNQ and SPY for MES: P&L in futures dollars = ETF return
x the prior day's futures close (Yahoo NQ=F / ES=F daily) x the multiplier ($2 MNQ, $5 MES), minus the round-trip
cost. IBKR futures history is not used (it is reachable only through the live server, which is off-limits); the
tracking parity of QQQ vs NQ=F and SPY vs ES=F is checked on Yahoo 5m (~60 days) and 1h (~730 days) bars instead.

It never trades, never touches the live bot, and reads no owner data.

Usage:
  python scripts/research_quant_b.py --selftest                       # synthetic bars, no network
  python scripts/research_quant_b.py --fetch --cache qd_cache         # Alpaca + Yahoo into the cache
  python scripts/research_quant_b.py --run --cache qd_cache --out results/quant_discovery
"""
from __future__ import annotations

import argparse
import datetime as dt
import glob
import json
import math
import os
import shutil
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)
import research_dna_scalp as dna  # noqa: E402  (the Alpaca downloader / month cache is reused as is)

# ---------------------------------------------------------------- settings (declared before results)
NY = ZoneInfo("America/New_York")
ACCOUNT = 80_000.0
SLEEVE = ACCOUNT / 2                  # vol-targeted book: each instrument's sleeve is half the account
DATA_START = dt.date(2016, 1, 1)
DATA_END = dt.date(2026, 12, 14)
INSTRUMENTS = {
    "MNQ": dict(etf="QQQ", fut="NQ=F", mult=2.0, cost=2.74, fallback_ratio=41.0),
    "MES": dict(etf="SPY", fut="ES=F", mult=5.0, cost=3.74, fallback_ratio=10.0),
}
COST_STRESS = 2.0                     # 2x costs: $5.48 MNQ, $7.48 MES round trip
SIGMA_TARGET = 0.20                   # vol-targeted sizing: leverage = clip(20% / trailing 20-day vol, 1.0, 1.5)
LEV_MIN, LEV_MAX = 1.0, 1.5
SEED = 20261215
N_CONTROL = 2000                      # random-time/random-direction control draws
YAHOO = "https://query1.finance.yahoo.com/v8/finance/chart/{sym}?{qs}"
YAHOO_HEADERS = {"User-Agent": "polybot-research/1.0 (read-only backtest)", "Accept": "application/json"}
EARLY_END = 210                       # 13:00 = slot 210 (minutes after 09:30)
FULL_END = 390


def hm(s: str) -> int:
    """'14:30' -> minutes after 09:30."""
    h, m = s.split(":")
    return int(h) * 60 + int(m) - 570


def slot_str(s: int) -> str:
    m = 570 + int(s)
    return f"{m // 60:02d}:{m % 60:02d}"


# ===== PRE-REGISTERED GRIDS: declared before results (do not edit after a run) =====
# Selection rule (declared before results): ONE parameter set per family, applied to both instruments (MNQ on QQQ
# signals, MES on SPY signals). The family's book = 1 MNQ + 1 MES, each on its own signals, P&L summed per day on
# $80,000. The config with the highest IS Sharpe of that book (fixed 1 contract, 1x costs, daily P&L / $80,000,
# all IS sessions including days without trades) is selected; ties -> first in grid order. Both instruments are also
# reported on their own (diagnostic, same selected config).
B1_GRID = [dict(t_entry=te, thr=thr, exit=ex, stop=0.010, vwap=False)
           for te in ("14:30", "15:00", "15:15") for thr in (0.010, 0.015, 0.020) for ex in ("15:50", "15:58")]
B1_VWAP_DIAGNOSTIC = True             # every B1 config also run with VWAP confirmation ON (diagnostic, never selected)
B2_GRID = [dict(k=k, reentry=re_, regime=rg, lookback=14, rv_thr=0.10, gap_thr=0.0015)
           for k in (1.0, 1.25) for re_ in (False, True) for rg in ("all", "skip_chop")]
B2_CHECKPOINTS = list(range(30, 361, 30))     # 10:00 .. 15:30 (minutes after 09:30)
B2_FLAT = "15:58"
B1_IS_YEAR_FRAC = 0.60                # IS = first round(0.6 * n_years) calendar years; OOS = the rest
B2_SPLITS = dict(IS=("2000-01-01", "2022-12-31"), OOS_pre=("2023-01-01", "2024-05-31"),
                 OOS_post=("2024-06-01", "2026-12-31"))
STANDALONE_2024 = ("2024-01-01", "2026-12-31")
GATE = dict(min_sharpe=1.0, min_exp=5.0, min_t=2.0, min_trades={"B1": 100, "B2": 200}, control_pct=95.0,
            cliff_ratio=0.5, stress_min_t=2.0)
GATE_DEFINITIONS = {
    "oos_sharpe": "OOS Sharpe of the book (1 MNQ + 1 MES, fixed 1 contract, 1x costs): mean/sd of daily P&L / $80,000 "
                  "over every OOS session (days without trades count as 0) x sqrt(252); idle-cash SHY return excluded "
                  "(excess-of-cash Sharpe). Pass: >= 1.0",
    "expectancy": "Net expectancy per contract per round trip over all OOS trades of the book >= +$5 with "
                  "t = mean/(sd/sqrt(n)) >= 2.0 and n >= 100 (B1) / 200 (B2)",
    "random_control": "Same OOS trades (instrument, day, holding minutes) re-drawn at uniformly random entry minutes "
                      "and random directions, same costs, 2000 draws (seed 20261215). Pass: the selected config's OOS "
                      "net expectancy is above the 95th percentile of the control's expectancies",
    "positive_recent": "B1: net P&L of the book over 2024-01-01..end > 0; B2: net P&L over the post-publication "
                       "split (2024-06-01..end) > 0",
    "cost_stress": "At 2x costs ($5.48 MNQ, $7.48 MES): OOS net expectancy per contract > 0 with t >= 2.0",
    "no_cliff": "Each numeric parameter moved -20% and +20% alone (times: +-20% of the holding window, rounded to the "
                "minute, exit capped at 15:59; lookback rounded to whole sessions): every variant's OOS Sharpe >= 50% "
                "of the base OOS Sharpe, and the base OOS Sharpe > 0 (so the same sign)",
}
# ===== end of the pre-registered block =====

# ---------------------------------------------------------------- small helpers


def log(*a):
    print(*a, flush=True)


def ds(t) -> str:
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
        return round(float(x), 6) if math.isfinite(float(x)) else None
    if isinstance(x, (pd.Timestamp, np.datetime64)):
        return ds(x)
    return x


def early_close_dates(y0: int, y1: int) -> set:
    """NYSE 13:00 closes: the day after Thanksgiving; July 3 and December 24 when they fall Monday-Thursday."""
    out = set()
    for y in range(y0, y1 + 1):
        nov1 = dt.date(y, 11, 1)
        thanks = nov1 + dt.timedelta(days=(3 - nov1.weekday()) % 7 + 21)
        out.add(thanks + dt.timedelta(days=1))
        for m, d in ((7, 3), (12, 24)):
            x = dt.date(y, m, d)
            if x.weekday() < 4:
                out.add(x)
    return out


# ---------------------------------------------------------------- Yahoo (futures levels, SPY/SHY TR, dividends)
def yahoo_chart(sym, params, tries=6):
    url = YAHOO.format(sym=urllib.parse.quote(sym), qs=urllib.parse.urlencode(params, safe="|"))
    last = None
    for k in range(tries):
        try:
            req = urllib.request.Request(url, headers=YAHOO_HEADERS)
            with urllib.request.urlopen(req, timeout=40) as r:
                data = json.loads(r.read())
            res = (data.get("chart") or {}).get("result") or []
            if not res:
                raise ValueError(f"no data: {(data.get('chart') or {}).get('error')}")
            return res[0]
        except urllib.error.HTTPError as e:
            last = e
            if e.code != 429 and e.code < 500:
                raise
            wait = min(120.0, 5.0 * 2 ** k)
            log(f"    yahoo {sym}: HTTP {e.code}; retry in {wait:.0f}s")
            time.sleep(wait)
        except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as e:
            last = e
            time.sleep(min(60.0, 3.0 * 2 ** k))
    raise last


def yahoo_frame(res) -> pd.DataFrame:
    q = res["indicators"]["quote"][0]
    adj = ((res["indicators"].get("adjclose") or [{}])[0]).get("adjclose")
    df = pd.DataFrame({"ts": np.asarray(res["timestamp"], dtype="int64"), "open": q["open"], "high": q["high"],
                       "low": q["low"], "close": q["close"], "volume": q.get("volume")})
    df["adjclose"] = np.asarray(adj, dtype="float64") if adj else df["close"]
    df["tz"] = (res.get("meta") or {}).get("exchangeTimezoneName") or "America/New_York"
    return df.dropna(subset=["close"]).reset_index(drop=True)


def fetch_yahoo(cache):
    os.makedirs(cache, exist_ok=True)
    p1 = int(pd.Timestamp("2015-06-01", tz="UTC").timestamp())
    p2 = int(time.time()) + 86400
    jobs = [(s, "1d", {"period1": p1, "period2": p2, "interval": "1d", "events": "div|split",
                       "includeAdjustedClose": "true"}) for s in ("NQ=F", "ES=F", "QQQ", "SPY", "SHY")]
    jobs += [(s, "5m", {"range": "59d", "interval": "5m", "includePrePost": "false"}) for s in ("NQ=F", "ES=F")]
    jobs += [(s, "1h", {"range": "729d", "interval": "1h", "includePrePost": "false"}) for s in ("NQ=F", "ES=F")]
    status = []
    for sym, iv, params in jobs:
        path = os.path.join(cache, f"yahoo_{sym.replace('=', '_')}_{iv}.csv")
        try:
            res = yahoo_chart(sym, params)
            df = yahoo_frame(res)
            if iv != "1d" and os.path.exists(path):          # intraday history grows across runs
                old = pd.read_csv(path)
                df = pd.concat([old, df]).drop_duplicates("ts", keep="last").sort_values("ts")
            df.to_csv(path, index=False)
            if iv == "1d":
                divs = ((res.get("events") or {}).get("dividends") or {})
                rows = [dict(ts=int(v["date"]), amount=float(v["amount"])) for v in divs.values()]
                pd.DataFrame(rows, columns=["ts", "amount"]).sort_values("ts").to_csv(
                    os.path.join(cache, f"yahoo_{sym.replace('=', '_')}_divs.csv"), index=False)
            status.append(f"{sym} {iv}: ok, {len(df)} rows")
        except Exception as e:  # noqa: BLE001
            status.append(f"{sym} {iv}: FAILED {type(e).__name__}: {str(e)[:120]}")
        log("  yahoo " + status[-1])
        time.sleep(2.5)
    return status


def load_yahoo(cache) -> dict:
    out = {}
    for path in glob.glob(os.path.join(cache, "yahoo_*.csv")):
        name = os.path.basename(path)[len("yahoo_"):-4]
        out[name] = pd.read_csv(path)
    return out


def yahoo_daily(df: pd.DataFrame) -> pd.DataFrame:
    """Daily rows indexed by exchange-local session date."""
    tz = str(df["tz"].iloc[0]) if "tz" in df.columns and len(df) else "America/New_York"
    d = pd.to_datetime(df["ts"], unit="s", utc=True).dt.tz_convert(tz).dt.tz_localize(None).dt.normalize()
    out = df.assign(date=d.values).drop_duplicates("date", keep="last").set_index("date").sort_index()
    return out


def yahoo_divs(df: pd.DataFrame | None) -> dict:
    if df is None or not len(df):
        return {}
    d = pd.to_datetime(df["ts"], unit="s", utc=True).dt.tz_convert(NY).dt.tz_localize(None).dt.normalize()
    out = {}
    for day, amt in zip(d, df["amount"]):
        out[pd.Timestamp(day)] = out.get(pd.Timestamp(day), 0.0) + float(amt)
    return out


# ---------------------------------------------------------------- minute bars -> session grid
@dataclass
class Inst:
    name: str
    etf: str
    fut: str
    mult: float
    cost: float
    dates: np.ndarray              # datetime64[D]
    O: np.ndarray                  # (n, 390)
    H: np.ndarray
    Lo: np.ndarray
    C: np.ndarray
    V: np.ndarray
    end: np.ndarray                # valid slots per session: 390, or 210 on a 13:00 close
    div: np.ndarray                # cash dividend with its ex-date on that session (0 otherwise)
    level: np.ndarray              # prior-day futures close (index points)
    level_src: str = ""
    pc: np.ndarray = None          # prior RTH close minus the day's dividend (nan if the prior session is missing)
    vwap: np.ndarray = None
    rvp: np.ndarray = None         # prior session's realized vol (annualized, 1m log returns)
    gap: np.ndarray = None
    s20: np.ndarray = None         # trailing 20-session close-to-close vol, strictly prior days
    close: np.ndarray = None
    sig: dict = field(default_factory=dict)
    info: dict = field(default_factory=dict)


def build_grid(df: pd.DataFrame, start: dt.date, end: dt.date):
    """RTH 1m bars onto 390 slots per session. 13:00 closes (calendar rule, or < 30 bars after 13:00 in the data)
    keep slots 0..209 only. Sessions with < 80% of their slots are dropped. Missing minutes in kept sessions become
    flat bars at the previous close with zero volume (counted)."""
    ny = pd.to_datetime(df["t"], unit="s", utc=True).dt.tz_convert(NY)
    day = ny.dt.tz_localize(None).dt.normalize()
    slot = (ny.dt.hour * 60 + ny.dt.minute - 570).to_numpy()
    keep = ((slot >= 0) & (slot < 390) & (day >= pd.Timestamp(start)) & (day <= pd.Timestamp(end))).to_numpy()
    d = pd.DataFrame({"day": day[keep].to_numpy(), "slot": slot[keep], "o": df["o"].to_numpy()[keep],
                      "h": df["h"].to_numpy()[keep], "l": df["l"].to_numpy()[keep], "c": df["c"].to_numpy()[keep],
                      "v": df["v"].to_numpy()[keep]}).drop_duplicates(["day", "slot"], keep="last")
    ecal = {pd.Timestamp(x) for x in early_close_dates(start.year, end.year)}
    late = d[d["slot"] >= EARLY_END].groupby("day").size()
    days_all = np.sort(d["day"].unique())
    early = {pd.Timestamp(x) for x in days_all if pd.Timestamp(x) in ecal or late.get(pd.Timestamp(x), 0) < 30}
    data_early = sorted(ds(x) for x in early if x not in ecal)
    d = d[~(d["day"].isin(list(early)) & (d["slot"] >= EARLY_END))]
    cnt = d.groupby("day").size()
    need = pd.Series({x: (EARLY_END if pd.Timestamp(x) in early else FULL_END) for x in cnt.index})
    ok = cnt >= 0.8 * need
    dropped = [ds(x) for x in cnt.index[~ok]]
    d = d[d["day"].isin(cnt.index[ok])]
    codes, uniq = pd.factorize(d["day"], sort=True)
    n = len(uniq)
    arr = {}
    for k in ("o", "h", "l", "c", "v"):
        a = np.full((n, 390), np.nan)
        a[codes, d["slot"].to_numpy()] = d[k].to_numpy(dtype="float64")
        arr[k] = a
    endv = np.array([EARLY_END if pd.Timestamp(x) in early else FULL_END for x in uniq], dtype=np.int64)
    inside = np.arange(390)[None, :] < endv[:, None]
    filled = np.isnan(arr["c"]) & inside
    cf = pd.DataFrame(arr["c"]).ffill(axis=1).to_numpy()
    ob = pd.DataFrame(arr["o"]).bfill(axis=1).to_numpy()
    prevc = np.column_stack([np.full(n, np.nan), cf[:, :-1]])
    fillpx = np.where(np.isnan(prevc), ob, prevc)
    miss = np.isnan(arr["c"])
    O, H, L, C = (np.where(miss, fillpx, arr[k]) for k in ("o", "h", "l", "c"))
    V = np.where(miss, 0.0, arr["v"])
    dates = np.asarray(pd.DatetimeIndex(uniq).values.astype("datetime64[D]"))
    info = dict(sessions=n, first=ds(dates[0]) if n else "", last=ds(dates[-1]) if n else "",
                early_closes=int((endv == EARLY_END).sum()), early_closes_data_only=data_early,
                dropped_sessions=dropped, filled_minutes=int(filled.sum()))
    return dates, O, H, L, C, V, endv, info


def make_inst(name, df, start, end, ydata: dict, notes: list) -> Inst:
    spec = INSTRUMENTS[name]
    dates, O, H, L, C, V, endv, info = build_grid(df, start, end)
    n = len(dates)
    divmap = yahoo_divs(ydata.get(f"{spec['etf']}_divs"))
    div = np.array([divmap.get(pd.Timestamp(x), 0.0) for x in dates])
    info["dividends_applied"] = int((div > 0).sum())
    if not divmap:
        notes.append(f"{spec['etf']}: no Yahoo dividend list: the prior close is not dividend-adjusted on ex-dates")
    fkey = spec["fut"].replace("=", "_") + "_1d"
    level = np.full(n, np.nan)
    src = ""
    if fkey in ydata and len(ydata[fkey]):
        fd = yahoo_daily(ydata[fkey])["close"].astype("float64").dropna()
        fdates = fd.index.values.astype("datetime64[D]")
        pos = np.searchsorted(fdates, dates, side="left") - 1          # last futures close strictly before the day
        okp = pos >= 0
        level[okp] = fd.values[pos[okp]]
        src = f"Yahoo {spec['fut']} daily close of the prior day"
    miss = ~np.isfinite(level)
    if miss.any():
        close_prev = np.r_[np.nan, C[np.arange(n), endv - 1][:-1]]
        level[miss] = close_prev[miss] * spec["fallback_ratio"]
        msg = (f"{name}: {int(miss.sum())} sessions without a Yahoo {spec['fut']} level: prior ETF close x "
               f"{spec['fallback_ratio']} used instead")
        notes.append(msg)
        src += f"; fallback ETF x {spec['fallback_ratio']} on {int(miss.sum())} sessions"
    I = Inst(name, spec["etf"], spec["fut"], spec["mult"], spec["cost"], dates, O, H, L, C, V, endv, div, level,
             src, info=info)
    prepare(I)
    return I


def prepare(I: Inst):
    """All derived series, causal: each value at session d uses sessions < d, or bars of d up to the slot it is
    read at (VWAP through bar s)."""
    n = len(I.dates)
    idx = np.arange(n)
    I.close = I.C[idx, I.end - 1]
    gapd = np.diff(I.dates.astype("int64")) if n > 1 else np.array([], dtype=np.int64)
    okp = np.r_[False, gapd <= 4]                              # the prior row is the prior session (<= 4 days)
    I.pc = np.full(n, np.nan)
    I.pc[1:] = I.close[:-1] - I.div[1:]
    I.pc[~okp] = np.nan
    tp = (I.H + I.Lo + I.C) / 3.0
    t = np.arange(390)
    cv = np.cumsum(I.V, axis=1)
    cpv = np.cumsum(tp * I.V, axis=1)
    run_mean = np.cumsum(tp, axis=1) / (t + 1)
    with np.errstate(invalid="ignore", divide="ignore"):
        I.vwap = np.where(cv > 0, cpv / np.where(cv > 0, cv, 1.0), run_mean)
        lr = np.log(I.C[:, 1:] / I.C[:, :-1])
        lr = np.where(t[1:][None, :] < I.end[:, None], lr, 0.0)
        r0 = np.log(I.C[:, 0] / I.O[:, 0])
    rv = np.sqrt(252.0 * (r0 ** 2 + np.sum(lr ** 2, axis=1)))
    I.rvp = np.full(n, np.nan)
    I.rvp[1:] = rv[:-1]
    I.rvp[~okp] = np.nan
    I.gap = I.O[:, 0] / I.pc - 1.0
    dret = np.full(n, np.nan)
    dret[1:] = (I.close[1:] + I.div[1:]) / I.close[:-1] - 1.0
    dret[~okp] = np.nan
    s20 = np.full(n, np.nan)
    for d in range(20, n):
        w = dret[d - 20:d]
        w = w[np.isfinite(w)]
        if len(w) >= 15:
            s20[d] = np.std(w, ddof=1) * math.sqrt(252.0)
    I.s20 = s20
    I.sig = {}


def sigma(I: Inst, lookback: int, leaky=False) -> np.ndarray:
    """(n, 12) sigma_m = mean of |Close[d', m] / Open[d'] - 1| over sessions d-lookback .. d-1 (strictly prior).
    A checkpoint past a session's close is missing for that session; at least lookback-3 values are needed.
    leaky=True (tests only) slides the window one session forward (d-lookback+2 .. d+1, so it holds the NEXT
    session): a planted look-ahead the causality test must catch. (The current session's value at checkpoint m is
    known at m, so including it would not be a leak.)"""
    key = (lookback, leaky)
    if key in I.sig:
        return I.sig[key]
    T = np.array(B2_CHECKPOINTS)
    X = np.abs(I.C[:, T - 1] / I.O[:, [0]] - 1.0)
    X[T[None, :] > I.end[:, None]] = np.nan
    n = len(I.dates)
    val = np.where(np.isfinite(X), X, 0.0)
    cntv = np.isfinite(X).astype(float)
    cs = np.vstack([np.zeros((1, len(T))), np.cumsum(val, axis=0)])
    cc = np.vstack([np.zeros((1, len(T))), np.cumsum(cntv, axis=0)])
    d = np.arange(n)
    hi = np.minimum(d + 2, n) if leaky else d                  # rows lo .. hi-1
    lo = np.maximum(0, hi - lookback)
    s = cs[hi] - cs[lo]
    c = cc[hi] - cc[lo]
    with np.errstate(invalid="ignore", divide="ignore"):
        out = np.where(c >= max(1, lookback - 3), s / np.where(c > 0, c, 1), np.nan)
    out[d < lookback] = np.nan
    I.sig[key] = out
    return out


# ---------------------------------------------------------------- engines
TR_COLS = ["day", "side", "es", "xs", "epx", "xpx", "reason", "dec_entry", "dec_exit"]


def b1_run(I: Inst, cfg: dict, leaky=False) -> pd.DataFrame:
    """B1: decide at the close of the bar before t_entry (price at t_entry vs the prior close), fill at the open of
    the t_entry bar; exit at the open of the exit-time bar, or at the stop (resting order: the stop price, or the bar's
    open if it gapped through). 13:00-close sessions are skipped."""
    te = hm(cfg["t_entry"]) if isinstance(cfg["t_entry"], str) else int(cfg["t_entry"])
    tx = hm(cfg["exit"]) if isinstance(cfg["exit"], str) else int(cfg["exit"])
    tx = min(tx, 389)
    sig_slot = te if leaky else te - 1
    with np.errstate(invalid="ignore", divide="ignore"):
        px = I.C[:, sig_slot]
        r = px / I.pc - 1.0
    ok = (I.end == FULL_END) & np.isfinite(r) & (np.abs(r) >= cfg["thr"])
    side = np.where(ok, np.sign(r), 0).astype(int)
    if cfg.get("vwap"):
        vw = I.vwap[:, sig_slot]
        side = np.where(((side > 0) & (px > vw)) | ((side < 0) & (px < vw)), side, 0)
    days = np.nonzero(side)[0]
    if not len(days):
        return pd.DataFrame(columns=TR_COLS)
    sd = side[days]
    entry = I.O[days, te]
    stop_px = entry * (1.0 - sd * cfg["stop"])
    hit = np.where(sd[:, None] > 0, I.Lo[days, te:tx] <= stop_px[:, None], I.H[days, te:tx] >= stop_px[:, None])
    anyh = hit.any(axis=1)
    first = np.argmax(hit, axis=1)
    s_stop = te + first
    o_stop = I.O[days, s_stop]
    fill_stop = np.where(sd > 0, np.minimum(o_stop, stop_px), np.maximum(o_stop, stop_px))
    xpx = np.where(anyh, fill_stop, I.O[days, tx])
    xs = np.where(anyh, s_stop, tx)
    return pd.DataFrame({"day": days, "side": sd, "es": te, "xs": xs, "epx": entry, "xpx": xpx,
                         "reason": np.where(anyh, "stop", "time"), "dec_entry": te - 1,
                         "dec_exit": np.where(anyh, s_stop, tx - 1)})


def b2_run(I: Inst, cfg: dict, leaky=False) -> pd.DataFrame:
    """B2: at each half-hour close m (10:00..15:30) with price = close of the bar ending at m: a long exits if
    price < max(Upper, VWAP), a short if price > min(Lower, VWAP); then, if flat, long above Upper / short below Lower
    (no same-side re-entry at the checkpoint that just closed that side; one trade per direction per day unless
    re-entry). Fills at the open of the bar starting at m. Flat at 15:58 (12:58 on 13:00 closes)."""
    k, lb = float(cfg["k"]), int(cfg["lookback"])
    sg = sigma(I, lb, leaky)
    T = np.array(B2_CHECKPOINTS)
    o0 = I.O[:, 0]
    with np.errstate(invalid="ignore"):
        U = np.fmax(o0, I.pc)[:, None] * (1.0 + k * sg)
        Lw = np.fmin(o0, I.pc)[:, None] * (1.0 - k * sg)
    U[~np.isfinite(I.pc)] = np.nan
    Lw[~np.isfinite(I.pc)] = np.nan
    PX = I.C[:, T - 1]
    VW = I.vwap[:, T - 1]
    flat_off = 389 - hm(B2_FLAT)                               # 15:58 -> 2 slots before the close
    rows = []
    reentry = bool(cfg["reentry"])
    chop = cfg["regime"] == "skip_chop"
    for d in range(len(I.dates)):
        if not np.isfinite(I.pc[d]):
            continue
        if chop and not (np.isfinite(I.rvp[d]) and I.rvp[d] >= cfg["rv_thr"] and abs(I.gap[d]) >= cfg["gap_thr"]):
            continue
        flat = int(I.end[d]) - 1 - flat_off
        pos, ul, us, es, epx, dec_e = 0, False, False, 0, 0.0, 0
        for j in range(len(T)):
            m = int(T[j])
            if m >= flat:
                break
            u, l_ = U[d, j], Lw[d, j]
            if not (np.isfinite(u) and np.isfinite(l_)):
                continue
            px, vw = PX[d, j], VW[d, j]
            exited = 0
            if pos == 1 and px < max(u, vw):
                rows.append((d, 1, es, m, epx, I.O[d, m], "trail", dec_e, m - 1))
                pos, exited = 0, 1
            elif pos == -1 and px > min(l_, vw):
                rows.append((d, -1, es, m, epx, I.O[d, m], "trail", dec_e, m - 1))
                pos, exited = 0, -1
            if pos == 0:
                if px > u and (reentry or not ul) and exited != 1:
                    pos, ul, es, epx, dec_e = 1, True, m, I.O[d, m], m - 1
                elif px < l_ and (reentry or not us) and exited != -1:
                    pos, us, es, epx, dec_e = -1, True, m, I.O[d, m], m - 1
        if pos != 0:
            rows.append((d, pos, es, flat, epx, I.O[d, flat], "flat", dec_e, flat - 1))
    return pd.DataFrame(rows, columns=TR_COLS)


ENGINES = {"B1": b1_run, "B2": b2_run}


def price_trades(I: Inst, tr: pd.DataFrame) -> pd.DataFrame:
    tr = tr.copy()
    tr["inst"] = I.name
    day = tr["day"].to_numpy(dtype=np.int64)
    tr["date"] = I.dates[day].astype("datetime64[ns]")
    tr["level"] = I.level[day]
    tr["gross"] = trade_gross(tr["side"].to_numpy(float), I.mult, tr["level"].to_numpy(float),
                              tr["epx"].to_numpy(float), tr["xpx"].to_numpy(float))
    tr["cost"] = I.cost
    with np.errstate(invalid="ignore", divide="ignore"):
        lev = np.clip(SIGMA_TARGET / I.s20[day], LEV_MIN, LEV_MAX)
    lev = np.where(np.isfinite(lev), lev, LEV_MIN)
    tr["lev"] = lev
    tr["n_vt"] = np.maximum(1, np.floor(lev * SLEEVE / (I.mult * tr["level"].to_numpy(float)))).astype(int)
    return tr


def trade_gross(side, mult, level, epx, xpx):
    """Futures dollars per contract: the ETF return between the fills x the prior-day futures level x multiplier."""
    return side * mult * level * (xpx / epx - 1.0)


def trade_net(gross, cost, cost_mult=1.0):
    return gross - cost * cost_mult


# ---------------------------------------------------------------- metrics
def metrics(tr: pd.DataFrame, cal: np.ndarray, cm=1.0, vt=False) -> dict:
    t = tr[tr["date"].isin(cal)] if len(tr) else tr
    per = (t["gross"] - t["cost"] * cm).to_numpy(float) if len(t) else np.array([])
    n = len(per)
    out = dict(trades=n, days=len(cal))
    out["exp_per_contract"] = float(per.mean()) if n else float("nan")
    sd = float(per.std(ddof=1)) if n > 1 else float("nan")
    out["t_stat"] = out["exp_per_contract"] / (sd / math.sqrt(n)) if n > 1 and sd > 0 else float("nan")
    out["win_rate"] = float((per > 0).mean()) if n else float("nan")
    w = t["n_vt"].to_numpy(float) if (vt and n) else np.ones(n)
    usd = per * w
    out["net_usd"] = float(usd.sum())
    out["contracts"] = float(w.sum())
    daily = pd.Series(usd, index=pd.DatetimeIndex(t["date"]) if n else pd.DatetimeIndex([])).groupby(level=0).sum()
    daily = daily.reindex(pd.DatetimeIndex(cal), fill_value=0.0)
    r = daily.to_numpy(float) / ACCOUNT
    sdr = r.std(ddof=1) if len(r) > 1 else 0.0
    out["sharpe"] = float(r.mean() / sdr * math.sqrt(252.0)) if sdr > 0 else float("nan")
    out["ann_ret_pct"] = float(r.mean() * 252 * 100) if len(r) else float("nan")
    out["ann_vol_pct"] = float(sdr * math.sqrt(252) * 100) if len(r) > 1 else float("nan")
    eq = np.cumsum(daily.to_numpy(float))
    out["max_dd_usd"] = float((eq - np.maximum.accumulate(eq)).min()) if len(eq) else 0.0
    if n:
        sides = t["side"].to_numpy()
        out["long_trades"], out["short_trades"] = int((sides > 0).sum()), int((sides < 0).sum())
        out["exp_long"] = float(per[sides > 0].mean()) if (sides > 0).any() else float("nan")
        out["exp_short"] = float(per[sides < 0].mean()) if (sides < 0).any() else float("nan")
        out["stops"] = int((t["reason"] == "stop").sum())
    return out


def daily_pnl(tr, cal, cm=1.0, vt=False) -> pd.Series:
    if not len(tr):
        return pd.Series(0.0, index=pd.DatetimeIndex(cal))
    per = (tr["gross"] - tr["cost"] * cm) * (tr["n_vt"] if vt else 1)
    s = pd.Series(per.to_numpy(float), index=pd.DatetimeIndex(tr["date"])).groupby(level=0).sum()
    return s.reindex(pd.DatetimeIndex(cal), fill_value=0.0)


# ---------------------------------------------------------------- splits
def family_splits(fam, cal: np.ndarray) -> dict:
    c = pd.DatetimeIndex(cal)
    if fam == "B1":
        years = sorted(set(c.year))
        n_is = int(math.floor(B1_IS_YEAR_FRAC * len(years) + 0.5))
        is_years = years[:n_is]
        sp = {"IS": cal[c.year.isin(is_years)], "OOS": cal[~c.year.isin(is_years)]}
    else:
        sp = {k: cal[(c >= pd.Timestamp(a)) & (c <= pd.Timestamp(b))] for k, (a, b) in B2_SPLITS.items()}
        sp["OOS"] = np.concatenate([sp["OOS_pre"], sp["OOS_post"]])
        sp = {"IS": sp["IS"], "OOS": sp["OOS"], "OOS_pre": sp["OOS_pre"], "OOS_post": sp["OOS_post"]}
    a, b = STANDALONE_2024
    sp["Y2024_2026"] = cal[(c >= pd.Timestamp(a)) & (c <= pd.Timestamp(b))]
    return sp


def split_range(cal):
    return f"{ds(cal[0])}..{ds(cal[-1])}" if len(cal) else "empty"


# ---------------------------------------------------------------- random control
def random_control(insts: dict, tr: pd.DataFrame, n_draws: int, seed: int, cm=1.0):
    """Each OOS trade keeps its instrument, day and holding minutes; entry minute uniform on [09:31, flat - hold],
    direction +-1 at random; same futures conversion and costs. Returns the per-draw mean net per contract."""
    rng = np.random.default_rng(seed)
    if not len(tr):
        return np.full(n_draws, np.nan)
    cols = []
    flat_off = 389 - hm(B2_FLAT)
    for name, g in tr.groupby("inst"):
        I = insts[name]
        day = g["day"].to_numpy(np.int64)
        h = np.maximum(1, (g["xs"] - g["es"]).to_numpy(np.int64))
        flat = I.end[day] - 1 - flat_off
        hi = np.maximum(1, flat - h)
        E = 1 + np.floor(rng.random((n_draws, len(day))) * hi[None, :]).astype(np.int64)
        X = np.minimum(E + h[None, :], 389)
        D = rng.choice(np.array([-1.0, 1.0]), size=(n_draws, len(day)))
        P0 = I.O[day[None, :], E]
        P1 = I.O[day[None, :], X]
        lvl = I.level[day][None, :]
        cols.append(D * I.mult * lvl * (P1 / P0 - 1.0) - I.cost * cm)
    allp = np.concatenate(cols, axis=1)
    return allp.mean(axis=1)


# ---------------------------------------------------------------- sensitivity
def perturb(fam, cfg):
    out = []
    if fam == "B1":
        te, tx = hm(cfg["t_entry"]), min(hm(cfg["exit"]), 389)
        hold = tx - te
        dlt = int(round(0.2 * hold))
        for f in (0.8, 1.2):
            out.append(("thr", f, dict(cfg, thr=cfg["thr"] * f)))
        for f in (0.8, 1.2):
            out.append(("stop", f, dict(cfg, stop=cfg["stop"] * f)))
        out.append(("t_entry", 0.8, dict(cfg, t_entry=slot_str(te - dlt))))
        out.append(("t_entry", 1.2, dict(cfg, t_entry=slot_str(te + dlt))))
        out.append(("exit_hold", 0.8, dict(cfg, exit=slot_str(te + int(round(hold * 0.8))))))
        out.append(("exit_hold", 1.2, dict(cfg, exit=slot_str(min(389, te + int(round(hold * 1.2)))))))
    else:
        for f in (0.8, 1.2):
            out.append(("k", f, dict(cfg, k=cfg["k"] * f)))
        for f in (0.8, 1.2):
            out.append(("lookback", f, dict(cfg, lookback=int(round(cfg["lookback"] * f)))))
        if cfg["regime"] == "skip_chop":
            for f in (0.8, 1.2):
                out.append(("rv_thr", f, dict(cfg, rv_thr=cfg["rv_thr"] * f)))
            for f in (0.8, 1.2):
                out.append(("gap_thr", f, dict(cfg, gap_thr=cfg["gap_thr"] * f)))
    return out


def cfg_label(fam, cfg):
    if fam == "B1":
        return (f"te{cfg['t_entry']}_thr{cfg['thr'] * 100:g}%_x{cfg['exit']}_stop{cfg['stop'] * 100:g}%"
                + ("_vwap" if cfg.get("vwap") else ""))
    return (f"k{cfg['k']:g}_{'reentry' if cfg['reentry'] else 'once'}_{cfg['regime']}_lb{cfg['lookback']}"
            + (f"_rv{cfg['rv_thr']:g}_gap{cfg['gap_thr']:g}" if cfg["regime"] == "skip_chop" else ""))


# ---------------------------------------------------------------- causality tests
def events(tr: pd.DataFrame):
    ev = set()
    for r in tr.itertuples(index=False):
        ev.add((int(r.day), int(r.dec_entry), "entry", int(r.side)))
        ev.add((int(r.day), int(r.dec_exit), "exit:" + str(r.reason), int(r.side)))
    return ev


def truncate(I: Inst, d0: int, s0: int, rng) -> Inst:
    """A copy whose bars after (d0, s0) are replaced by an unrelated random walk (and later sessions' levels,
    dividends by noise): anything after the decision point is garbage."""
    J = Inst(I.name, I.etf, I.fut, I.mult, I.cost, I.dates.copy(), I.O.copy(), I.H.copy(), I.Lo.copy(), I.C.copy(),
             I.V.copy(), I.end.copy(), I.div.copy(), I.level.copy(), I.level_src)
    n = len(I.dates)
    mask = np.zeros((n, 390), bool)
    mask[d0, s0 + 1:] = True
    mask[d0 + 1:, :] = True
    k = int(mask.sum())
    if k:
        base = float(I.C[d0, s0])
        walk = base * np.exp(np.cumsum(rng.normal(0, 0.004, k)))
        J.C[mask] = walk
        J.O[mask] = walk * np.exp(rng.normal(0, 0.002, k))
        J.H[mask] = np.maximum(J.C[mask], J.O[mask]) * (1 + np.abs(rng.normal(0, 0.002, k)))
        J.Lo[mask] = np.minimum(J.C[mask], J.O[mask]) * (1 - np.abs(rng.normal(0, 0.002, k)))
        J.V[mask] = rng.integers(0, 50_000, k)
    if d0 + 1 < n:
        J.level[d0 + 1:] = J.level[d0 + 1:] * np.exp(rng.normal(0, 0.05, n - d0 - 1))
        J.div[d0 + 1:] = np.abs(rng.normal(0, 0.5, n - d0 - 1))
    prepare(J)
    return J


def causality_test(fam, I: Inst, cfgs, n_tau, rng, leaky=False, day_range=None):
    """Prefix test: for each tau = (day, slot), the decisions made at or before tau on the truncated data equal those
    on the full data. Returns (checks, mismatches, first mismatch description)."""
    run = ENGINES[fam]
    n = len(I.dates)
    lo, hi = day_range or (max(25, n // 3), n - 1)
    full = {i: events(run(I, c, leaky)) for i, c in enumerate(cfgs)}
    taus = []
    for _ in range(n_tau):
        d0 = int(rng.integers(lo, hi))
        if fam == "B1":                                      # half of the taus at a decision slot
            cands = [hm(c["t_entry"]) - 1 for c in cfgs] + [int(rng.integers(0, 389))]
        else:
            cands = [m - 1 for m in B2_CHECKPOINTS] + [int(rng.integers(0, 389))]
        taus.append((d0, int(cands[int(rng.integers(0, len(cands)))])))
    taus.append((lo + 1, -1))                                 # the whole session is garbage (sigma, pc test)
    checks, bad, first = 0, 0, ""
    for d0, s0 in taus:
        J = truncate(I, d0, s0, rng)
        for i, c in enumerate(cfgs):
            ev = events(run(J, c, leaky))
            a = {e for e in full[i] if (e[0], e[1]) <= (d0, s0)}
            b = {e for e in ev if (e[0], e[1]) <= (d0, s0)}
            checks += 1
            if a != b:
                bad += 1
                if not first:
                    first = f"tau=({d0},{s0}) cfg={cfg_label(fam, c)} only_full={sorted(a - b)[:2]} " \
                            f"only_trunc={sorted(b - a)[:2]}"
    return checks, bad, first


def shift_test(fam, I: Inst, cfgs, k=7, warm=40):
    """Drop the first k sessions: every decision of session i (i >= k + warm) must reappear at session i - k."""
    J = Inst(I.name, I.etf, I.fut, I.mult, I.cost, I.dates[k:], I.O[k:], I.H[k:], I.Lo[k:], I.C[k:], I.V[k:],
             I.end[k:], I.div[k:], I.level[k:], I.level_src)
    prepare(J)
    run = ENGINES[fam]
    checks, bad = 0, 0
    for c in cfgs:
        a = {(e[0] - k,) + e[1:] for e in events(run(I, c)) if e[0] >= k + warm}
        b = {e for e in events(run(J, c)) if e[0] >= warm}
        checks += 1
        bad += int(a != b)
    return checks, bad


# ---------------------------------------------------------------- the independent hand check
def raw_index(df: pd.DataFrame) -> pd.DataFrame:
    ny = pd.to_datetime(df["t"], unit="s", utc=True).dt.tz_convert(NY).dt.tz_localize(None)
    return df.assign(ts=ny.values).set_index("ts").sort_index()


def hand_px_open(raw, day: pd.Timestamp, hhmm: str) -> float:
    """Open of the 1m bar starting at hh:mm; if that minute has no bar, the close of the last bar before it."""
    t = day + pd.Timedelta(hours=int(hhmm[:2]), minutes=int(hhmm[3:]))
    if t in raw.index:
        return float(raw.loc[t, "o"])
    prev = raw.loc[day + pd.Timedelta(hours=9, minutes=30):t - pd.Timedelta(seconds=1)]
    if len(prev):
        return float(prev["c"].iloc[-1])
    return float(raw.loc[t:day + pd.Timedelta(hours=16)]["o"].iloc[0])     # no bar yet today: next bar's open


def hand_px_at(raw, day, hhmm) -> float:
    """Price at hh:mm = close of the last 1m bar that started before hh:mm on that day (RTH)."""
    t = day + pd.Timedelta(hours=int(hhmm[:2]), minutes=int(hhmm[3:]))
    prev = raw.loc[day + pd.Timedelta(hours=9, minutes=30):t - pd.Timedelta(seconds=1)]
    return float(prev["c"].iloc[-1])


def hand_prev_close(raw, day, divmap):
    prior = raw.loc[:day - pd.Timedelta(seconds=1)]
    prior = prior[(prior.index.hour * 60 + prior.index.minute >= 570) & (prior.index.hour * 60 + prior.index.minute
                                                                          < 960)]
    pday = prior.index[-1].normalize()
    pdf = prior.loc[pday:]
    if pday.date() in early_close_dates(pday.year, pday.year):
        pdf = pdf[pdf.index.hour < 13]
    return float(pdf["c"].iloc[-1]) - divmap.get(day, 0.0), pday


def hand_level(fut_daily: pd.DataFrame, day):
    s = fut_daily["close"].astype(float).dropna()
    return float(s[s.index < day].iloc[-1])


def hand_trade_b1(raw, fut_daily, divmap, spec, day, cfg):
    pc, _ = hand_prev_close(raw, day, divmap)
    px = hand_px_at(raw, day, cfg["t_entry"])
    r = px / pc - 1
    if abs(r) < cfg["thr"]:
        return None
    side = 1 if r > 0 else -1
    entry = hand_px_open(raw, day, cfg["t_entry"])
    stop = entry * (1 - side * cfg["stop"])
    t0 = day + pd.Timedelta(hours=int(cfg["t_entry"][:2]), minutes=int(cfg["t_entry"][3:]))
    t1 = day + pd.Timedelta(hours=int(cfg["exit"][:2]), minutes=int(cfg["exit"][3:]))
    exit_px, how = None, "time"
    for ts, b in raw.loc[t0:t1 - pd.Timedelta(seconds=1)].iterrows():
        if side > 0 and b["l"] <= stop:
            exit_px, how = min(b["o"], stop), "stop " + ts.strftime("%H:%M")
            break
        if side < 0 and b["h"] >= stop:
            exit_px, how = max(b["o"], stop), "stop " + ts.strftime("%H:%M")
            break
    if exit_px is None:
        exit_px = hand_px_open(raw, day, cfg["exit"])
    level = hand_level(fut_daily, day)
    gross = side * spec["mult"] * level * (exit_px / entry - 1)
    return dict(side=side, r=r, pc=pc, entry=entry, exit=exit_px, how=how, level=level, gross=round(gross, 2),
                net=round(gross - spec["cost"], 2), net2x=round(gross - 2 * spec["cost"], 2))


def hand_trade_b2(raw, fut_daily, divmap, spec, day, cfg, side, t_in, t_out):
    pc, _ = hand_prev_close(raw, day, divmap)
    o0 = hand_px_open(raw, day, "09:30")
    alld = pd.DatetimeIndex(raw.index.normalize().unique())
    sess = sorted(alld[alld < day])
    vals = []
    for p in sess[-cfg["lookback"]:]:
        if p.date() in early_close_dates(p.year, p.year) and hm(t_in) > EARLY_END:
            continue
        vals.append(abs(hand_px_at(raw, p, t_in) / hand_px_open(raw, p, "09:30") - 1))
    sg = sum(vals) / len(vals)
    upper = max(o0, pc) * (1 + cfg["k"] * sg)
    lower = min(o0, pc) * (1 - cfg["k"] * sg)
    px = hand_px_at(raw, day, t_in)
    cond = px > upper if side > 0 else px < lower
    entry = hand_px_open(raw, day, t_in)
    exit_px = hand_px_open(raw, day, t_out)
    level = hand_level(fut_daily, day)
    gross = side * spec["mult"] * level * (exit_px / entry - 1)
    return dict(side=side, pc=pc, open=o0, sigma=sg, upper=upper, lower=lower, px=px, signal_ok=bool(cond),
                entry=entry, exit=exit_px, level=level, gross=round(gross, 2), net=round(gross - spec["cost"], 2),
                net2x=round(gross - 2 * spec["cost"], 2))


# ---------------------------------------------------------------- parity: QQQ vs NQ=F, SPY vs ES=F (Yahoo)
def etf_price_at(I: Inst, day_idx: dict, ts: pd.Timestamp):
    d = day_idx.get(ts.normalize())
    if d is None:
        return np.nan
    m = ts.hour * 60 + ts.minute - 570
    if m < 1 or m > I.end[d]:
        return np.nan
    return float(I.C[d, m - 1])


def parity(I: Inst, ydf: pd.DataFrame | None, minutes: int, step: int):
    """Futures price at bar close (start + interval) vs the ETF price at the same minute; returns between
    consecutive step-minute marks within a session (10:00..16:00), and session-to-session 16:00 returns."""
    if ydf is None or not len(ydf):
        return None
    ts = pd.to_datetime(ydf["ts"], unit="s", utc=True).dt.tz_convert(NY).dt.tz_localize(None)
    closet = ts + pd.Timedelta(minutes=minutes)
    fut = pd.Series(ydf["close"].astype(float).to_numpy(), index=closet).dropna()
    fut = fut[~fut.index.duplicated(keep="last")].sort_index()
    mins = fut.index.hour * 60 + fut.index.minute
    fut = fut[(mins >= 600) & (mins <= 960) & (mins % 30 == 0)]
    day_idx = {pd.Timestamp(x): i for i, x in enumerate(I.dates)}
    etf = np.array([etf_price_at(I, day_idx, t) for t in fut.index])
    df = pd.DataFrame({"fut": fut.to_numpy(), "etf": etf}, index=fut.index).dropna()
    if len(df) < 20:
        return None
    df["day"] = df.index.normalize()
    rf = df.groupby("day")["fut"].transform(lambda s: s / s.shift(1) - 1)
    re_ = df.groupby("day")["etf"].transform(lambda s: s / s.shift(1) - 1)
    gap_ok = (df.index.to_series().diff() == pd.Timedelta(minutes=step)).to_numpy()
    intr = pd.DataFrame({"f": rf, "e": re_})[gap_ok].dropna()
    eod = df[(df.index.hour == 16) & (df.index.minute == 0)]
    out = dict(bars=int(len(df)), first=ds(df.index[0]), last=ds(df.index[-1]))

    def stats(a, b, ann):
        diff = a - b
        return dict(n=int(len(a)), corr=float(np.corrcoef(a, b)[0, 1]) if len(a) > 2 else None,
                    beta=float(np.cov(a, b)[0, 1] / np.var(b, ddof=1)) if len(a) > 2 else None,
                    te_bps=float(diff.std(ddof=1) * 1e4) if len(a) > 2 else None,
                    te_annualized_pct=float(diff.std(ddof=1) * math.sqrt(ann) * 100) if len(a) > 2 else None,
                    mean_abs_diff_bps=float(np.abs(diff).mean() * 1e4) if len(a) else None)
    out[f"intraday_{step}m"] = stats(intr["f"].to_numpy(), intr["e"].to_numpy(), 252 * (390 // step))
    if len(eod) > 5:
        cdates = eod.index.normalize()
        e_div = np.array([I.div[day_idx[pd.Timestamp(x)]] for x in cdates])
        fr = eod["fut"].to_numpy()
        er = eod["etf"].to_numpy()
        consec = np.r_[False, np.diff(np.array([day_idx[pd.Timestamp(x)] for x in cdates])) == 1]
        a = (fr[1:] / fr[:-1] - 1)[consec[1:]]
        b = ((er[1:] + e_div[1:]) / er[:-1] - 1)[consec[1:]]
        out["eod_16h"] = stats(a, b, 252)
        keep = np.abs(a - b) < 0.01
        out["eod_16h_excl_roll_outliers"] = stats(a[keep], b[keep], 252)
        out["eod_16h_excluded_days"] = int((~keep).sum())
    return out


# ---------------------------------------------------------------- one family, end to end
def run_family(fam, insts: dict, cal: np.ndarray, ydata: dict, raws: dict, out_dir: str, n_control: int):
    t0 = time.time()
    os.makedirs(out_dir, exist_ok=True)
    grid = B1_GRID if fam == "B1" else B2_GRID
    run = ENGINES[fam]
    sp = family_splits(fam, cal)
    names = list(insts)

    def book(cfg):
        return pd.concat([price_trades(insts[n], run(insts[n], cfg)) for n in names], ignore_index=True)

    rows, books = [], {}
    for i, cfg in enumerate(grid):
        tr = book(cfg)
        books[i] = tr
        row = dict(config_id=i, label=cfg_label(fam, cfg), **{k: v for k, v in cfg.items()})
        for spn in sp:
            for inst in ["BOOK"] + names:
                t = tr if inst == "BOOK" else tr[tr["inst"] == inst]
                m = metrics(t, sp[spn])
                pre = f"{spn}_{inst}_"
                for key in ("sharpe", "trades", "exp_per_contract", "t_stat", "net_usd"):
                    row[pre + key] = m[key]
        rows.append(row)
        log(f"  {fam} cfg {i:2d} {row['label']}: IS Sharpe {row['IS_BOOK_sharpe']:.2f} "
            f"(MNQ {row['IS_MNQ_sharpe']:.2f}, MES {row['IS_MES_sharpe']:.2f}) trades {row['IS_BOOK_trades']}")
    cdf = pd.DataFrame(rows)
    is_sh = cdf["IS_BOOK_sharpe"].fillna(-1e9).to_numpy()
    sel = int(np.argmax(is_sh))
    cdf["selected"] = cdf["config_id"] == sel
    cdf["role"] = "grid"
    hind = int(np.argmax(cdf["OOS_BOOK_sharpe"].fillna(-1e9).to_numpy()))
    scfg = grid[sel]
    tr = books[sel]
    log(f"  {fam}: selected #{sel} {cfg_label(fam, scfg)} (IS Sharpe {is_sh[sel]:.2f}); hindsight best OOS #{hind}")

    # diagnostics: B1 VWAP confirmation ON
    vrows = []
    if fam == "B1" and B1_VWAP_DIAGNOSTIC:
        for i, cfg in enumerate(grid):
            c2 = dict(cfg, vwap=True)
            t2 = book(c2)
            r2 = dict(config_id=100 + i, label=cfg_label(fam, c2), **c2, role="diagnostic_vwap_on", selected=False)
            for spn in sp:
                for inst in ["BOOK"] + names:
                    t = t2 if inst == "BOOK" else t2[t2["inst"] == inst]
                    m = metrics(t, sp[spn])
                    for key in ("sharpe", "trades", "exp_per_contract", "t_stat", "net_usd"):
                        r2[f"{spn}_{inst}_{key}"] = m[key]
            vrows.append(r2)
    full_cdf = pd.concat([cdf, pd.DataFrame(vrows)], ignore_index=True) if vrows else cdf
    full_cdf.to_csv(os.path.join(out_dir, "configs.csv"), index=False)

    # selected config: metrics by split x instrument x sizing x cost
    sel_metrics = {}
    for spn, cal_s in sp.items():
        sel_metrics[spn] = {}
        for inst in ["BOOK"] + names:
            t = tr if inst == "BOOK" else tr[tr["inst"] == inst]
            sel_metrics[spn][inst] = {"fixed_1x": metrics(t, cal_s), "fixed_2x": metrics(t, cal_s, cm=COST_STRESS),
                                      "voltarget_1x": metrics(t, cal_s, vt=True),
                                      "voltarget_2x": metrics(t, cal_s, cm=COST_STRESS, vt=True)}
    oos = sp["OOS"]
    toos = tr[tr["date"].isin(oos)]

    # random control (book, then per instrument)
    ctrl = random_control(insts, toos, n_control, SEED)
    obs = sel_metrics["OOS"]["BOOK"]["fixed_1x"]["exp_per_contract"]
    p95 = float(np.nanpercentile(ctrl, GATE["control_pct"])) if np.isfinite(ctrl).any() else float("nan")
    ctrl_res = dict(draws=n_control, seed=SEED, observed_exp=obs, control_mean=float(np.nanmean(ctrl)),
                    control_p95=p95, control_p50=float(np.nanpercentile(ctrl, 50)),
                    p_value=float(np.mean(ctrl >= obs)) if np.isfinite(obs) else None)
    ctrl_inst = {}
    for inst in names:
        ti = toos[toos["inst"] == inst]
        ci = random_control(insts, ti, n_control, SEED + 1)
        oi = sel_metrics["OOS"][inst]["fixed_1x"]["exp_per_contract"]
        ctrl_inst[inst] = dict(observed_exp=oi, control_p95=float(np.nanpercentile(ci, 95)) if len(ti) else None,
                               p_value=float(np.mean(ci >= oi)) if len(ti) and np.isfinite(oi) else None)

    # sensitivity
    srows = []
    base_sh = sel_metrics["OOS"]["BOOK"]["fixed_1x"]["sharpe"]
    for pname, f, c2 in perturb(fam, scfg):
        t2 = book(c2)
        m = metrics(t2, oos)
        ratio = m["sharpe"] / base_sh if (np.isfinite(base_sh) and base_sh != 0) else float("nan")
        ok = bool(np.isfinite(base_sh) and base_sh > 0 and np.isfinite(m["sharpe"])
                  and m["sharpe"] >= GATE["cliff_ratio"] * base_sh)
        srows.append(dict(param=pname, factor=f, label=cfg_label(fam, c2), oos_sharpe=m["sharpe"],
                          oos_trades=m["trades"], oos_exp_per_contract=m["exp_per_contract"], oos_t=m["t_stat"],
                          ratio_to_base=ratio, pass_=ok,
                          oos_sharpe_MNQ=metrics(t2[t2["inst"] == "MNQ"], oos)["sharpe"],
                          oos_sharpe_MES=metrics(t2[t2["inst"] == "MES"], oos)["sharpe"]))
    sdf = pd.DataFrame(srows).rename(columns={"pass_": "pass"})
    sdf.insert(0, "base_oos_sharpe", base_sh)
    sdf.to_csv(os.path.join(out_dir, "sensitivity.csv"), index=False)

    # gate
    mo = sel_metrics["OOS"]["BOOK"]["fixed_1x"]
    m2 = sel_metrics["OOS"]["BOOK"]["fixed_2x"]
    recent_key = "Y2024_2026" if fam == "B1" else "OOS_post"
    rec = sel_metrics[recent_key]["BOOK"]["fixed_1x"]
    min_tr = GATE["min_trades"][fam]

    def chk(value, passed, thr):
        return dict(value=value, threshold=thr, pass_=bool(passed))
    gate = {
        "oos_sharpe": chk(mo["sharpe"], np.isfinite(mo["sharpe"]) and mo["sharpe"] >= GATE["min_sharpe"],
                          f">= {GATE['min_sharpe']}"),
        "expectancy": chk(dict(exp=mo["exp_per_contract"], t=mo["t_stat"], trades=mo["trades"]),
                          np.isfinite(mo["exp_per_contract"]) and mo["exp_per_contract"] >= GATE["min_exp"]
                          and np.isfinite(mo["t_stat"]) and mo["t_stat"] >= GATE["min_t"] and mo["trades"] >= min_tr,
                          f"exp >= ${GATE['min_exp']}, t >= {GATE['min_t']}, trades >= {min_tr}"),
        "random_control": chk(dict(observed=obs, control_p95=p95), np.isfinite(obs) and np.isfinite(p95) and obs > p95,
                              "observed > control 95th percentile"),
        "positive_recent": chk(dict(split=recent_key, net_usd=rec["net_usd"], trades=rec["trades"]),
                               rec["net_usd"] > 0, "> $0"),
        "cost_stress_2x": chk(dict(exp=m2["exp_per_contract"], t=m2["t_stat"]),
                              np.isfinite(m2["exp_per_contract"]) and m2["exp_per_contract"] > 0
                              and np.isfinite(m2["t_stat"]) and m2["t_stat"] >= GATE["stress_min_t"],
                              f"exp > 0 with t >= {GATE['stress_min_t']}"),
        "no_cliff": chk(dict(base=base_sh, worst_ratio=float(sdf["ratio_to_base"].min()) if len(sdf) else None,
                             failing=sdf.loc[~sdf["pass"], "label"].tolist() if len(sdf) else []),
                        len(sdf) > 0 and bool(sdf["pass"].all()), ">= 50% of base, base > 0"),
    }
    for g in gate.values():
        g["pass"] = g.pop("pass_")
    verdict = "PASS" if all(g["pass"] for g in gate.values()) else "FAIL"
    # per-instrument view of the same checks (diagnostic only)
    inst_gate = {}
    for inst in names:
        mi, mi2 = sel_metrics["OOS"][inst]["fixed_1x"], sel_metrics["OOS"][inst]["fixed_2x"]
        ri = sel_metrics[recent_key][inst]["fixed_1x"]
        inst_gate[inst] = dict(
            oos_sharpe=mi["sharpe"], exp=mi["exp_per_contract"], t=mi["t_stat"], trades=mi["trades"],
            sharpe_pass=bool(np.isfinite(mi["sharpe"]) and mi["sharpe"] >= 1.0),
            exp_pass=bool(np.isfinite(mi["exp_per_contract"]) and mi["exp_per_contract"] >= 5
                          and np.isfinite(mi["t_stat"]) and mi["t_stat"] >= 2 and mi["trades"] >= min_tr),
            control_pass=bool(ctrl_inst[inst]["control_p95"] is not None and np.isfinite(mi["exp_per_contract"])
                              and mi["exp_per_contract"] > ctrl_inst[inst]["control_p95"]),
            recent_net_usd=ri["net_usd"], recent_pass=bool(ri["net_usd"] > 0),
            stress_pass=bool(np.isfinite(mi2["exp_per_contract"]) and mi2["exp_per_contract"] > 0
                             and np.isfinite(mi2["t_stat"]) and mi2["t_stat"] >= 2),
            cliff_pass_by_instrument_sharpe=bool(len(sdf) and mi["sharpe"] > 0 and (
                sdf[f"oos_sharpe_{inst}"] >= 0.5 * mi["sharpe"]).all()))

    # yearly
    yrows = []
    years = sorted(set(pd.DatetimeIndex(cal).year))
    for y in years:
        cy = cal[pd.DatetimeIndex(cal).year == y]
        for inst in ["BOOK"] + names:
            t = tr if inst == "BOOK" else tr[tr["inst"] == inst]
            m, mv = metrics(t, cy), metrics(t, cy, vt=True)
            m2y = metrics(t, cy, cm=COST_STRESS)
            yrows.append(dict(year=y, instrument=inst, trades=m["trades"], exp_per_contract=m["exp_per_contract"],
                              t_stat=m["t_stat"], win_rate=m["win_rate"], net_usd=m["net_usd"], sharpe=m["sharpe"],
                              net_usd_2x=m2y["net_usd"], net_usd_voltarget=mv["net_usd"], sharpe_voltarget=mv["sharpe"],
                              split=next((k for k in ("IS", "OOS_pre", "OOS_post", "OOS") if k in sp
                                          and np.isin(cy, sp[k]).all()), "mixed")))
    pd.DataFrame(yrows).to_csv(os.path.join(out_dir, "yearly.csv"), index=False)

    # trades
    tout = tr.copy()
    tout["family"] = fam
    tout["config"] = cfg_label(fam, scfg)
    tout["date"] = pd.DatetimeIndex(tout["date"]).strftime("%Y-%m-%d")
    tout["entry_time"] = [slot_str(s) for s in tout["es"]]
    tout["exit_time"] = [slot_str(s) for s in tout["xs"]]
    tout["net_usd"] = tout["gross"] - tout["cost"]
    tout["net_usd_2x"] = tout["gross"] - COST_STRESS * tout["cost"]
    tout["net_usd_voltarget"] = tout["net_usd"] * tout["n_vt"]
    dset = {k: set(pd.DatetimeIndex(v).strftime("%Y-%m-%d")) for k, v in sp.items()}
    tout["split"] = ["IS" if d in dset["IS"] else ("OOS_pre" if d in dset.get("OOS_pre", set()) else
                     ("OOS_post" if d in dset.get("OOS_post", set()) else "OOS")) for d in tout["date"]]
    tcols = ["family", "config", "inst", "date", "split", "side", "entry_time", "exit_time", "epx", "xpx", "reason",
             "level", "gross", "cost", "net_usd", "net_usd_2x", "n_vt", "lev", "net_usd_voltarget"]
    tout[tcols].round(6).to_csv(os.path.join(out_dir, "trades.csv"), index=False)

    # equity curves and daily returns (incl. idle cash in SHY), risk-matched SPY/SHY benchmark
    pnl = daily_pnl(tr, cal)
    pnl_vt = daily_pnl(tr, cal, vt=True)
    shy = tr_returns(ydata.get("SHY_1d"), cal)
    spy = tr_returns(ydata.get("SPY_1d"), cal)
    eq, eqv = [ACCOUNT], [ACCOUNT]
    for p, pv, s in zip(pnl.to_numpy(), pnl_vt.to_numpy(), shy.to_numpy()):
        eq.append(eq[-1] * (1 + s) + p)
        eqv.append(eqv[-1] * (1 + s) + pv)
    eq, eqv = np.array(eq[1:]), np.array(eqv[1:])
    ret = eq / np.r_[ACCOUNT, eq[:-1]] - 1
    retv = eqv / np.r_[ACCOUNT, eqv[:-1]] - 1
    oos_mask = np.isin(cal, oos)
    vs = ret[oos_mask].std(ddof=1) if oos_mask.sum() > 2 else float("nan")
    vspy = spy.to_numpy()[oos_mask].std(ddof=1) if oos_mask.sum() > 2 else float("nan")
    wspy = float(min(1.0, vs / vspy)) if (np.isfinite(vs) and np.isfinite(vspy) and vspy > 0) else float("nan")
    bret = (wspy if np.isfinite(wspy) else 0.0) * spy.to_numpy() + (1 - (wspy if np.isfinite(wspy) else 0.0)) * \
        shy.to_numpy()
    beq = ACCOUNT * np.cumprod(1 + bret)
    split_lab = np.where(np.isin(cal, sp["IS"]), "IS", "OOS")
    if fam == "B2":
        split_lab = np.where(np.isin(cal, sp["OOS_pre"]), "OOS_pre", np.where(np.isin(cal, sp["OOS_post"]),
                                                                              "OOS_post", split_lab))
    dstr = pd.DatetimeIndex(cal).strftime("%Y-%m-%d")
    pd.DataFrame({"date": dstr, "split": split_lab, "equity": eq.round(2), "equity_voltarget": eqv.round(2),
                  "bench_equity": beq.round(2)}).to_csv(os.path.join(out_dir, "equity_curves.csv"), index=False)
    pd.DataFrame({"date": dstr, "split": split_lab, "ret": ret.round(8), "ret_excess": (pnl.to_numpy() / ACCOUNT).round(8),
                  "ret_voltarget": retv.round(8), "pnl_usd": pnl.to_numpy().round(2)}).to_csv(
        os.path.join(out_dir, "daily_returns.csv"), index=False)
    bench = dict(w_spy=wspy, oos_strategy_total_vol_pct=float(vs * math.sqrt(252) * 100) if np.isfinite(vs) else None,
                 oos_bench_sharpe=float(bret[oos_mask].mean() / bret[oos_mask].std(ddof=1) * math.sqrt(252))
                 if oos_mask.sum() > 2 and bret[oos_mask].std(ddof=1) > 0 else None,
                 oos_strategy_total_sharpe=float(ret[oos_mask].mean() / ret[oos_mask].std(ddof=1) * math.sqrt(252))
                 if oos_mask.sum() > 2 and ret[oos_mask].std(ddof=1) > 0 else None,
                 shy_days=int((shy != 0).sum()), spy_days=int((spy != 0).sum()))

    # B1 diagnostic: 15:50 -> 15:59 on big-move days
    diag = {}
    if fam == "B1":
        drows = []
        for name in names:
            I = insts[name]
            with np.errstate(invalid="ignore", divide="ignore"):
                r = I.C[:, hm("15:50") - 1] / I.pc - 1
            okd = (I.end == FULL_END) & np.isfinite(r)
            for thr in (0.010, 0.015, 0.020):
                for spn in ("IS", "OOS", "Y2024_2026"):
                    msk = okd & (np.abs(r) >= thr) & np.isin(I.dates.astype("datetime64[ns]"), sp[spn])
                    s = np.sign(r[msk])
                    a = I.O[msk, hm("15:50")]
                    for lab, b in (("to_1559_open", I.O[msk, hm("15:59")]), ("to_1600_close", I.C[msk, 389])):
                        x = s * (b / a - 1)
                        usd = s * I.mult * I.level[msk] * (b / a - 1)
                        drows.append(dict(instrument=name, thr=thr, split=spn, leg=lab, days=int(msk.sum()),
                                          mean_bps=float(x.mean() * 1e4) if len(x) else None,
                                          t_stat=float(x.mean() / (x.std(ddof=1) / math.sqrt(len(x))))
                                          if len(x) > 2 and x.std() > 0 else None,
                                          gross_usd_per_contract=float(usd.mean()) if len(x) else None,
                                          net_usd_per_contract=float(usd.mean() - I.cost) if len(x) else None,
                                          hit_rate=float((x > 0).mean()) if len(x) else None))
        ddf = pd.DataFrame(drows)
        ddf.to_csv(os.path.join(out_dir, "diag_1550_1559.csv"), index=False)
        diag["close_flow_1550_1559"] = drows

    # hand check: 5 trades recomputed independently from the raw minute bars
    hand = handcheck(fam, scfg, tr, insts, raws, ydata, out_dir)

    # causality on real data (selected config + all grid configs on a window)
    rng = np.random.default_rng(SEED + 7)
    caus = []
    for name in names:
        I = insts[name]
        n = len(I.dates)
        lo = max(30, n - 260)
        ch, bad, first = causality_test(fam, I, [scfg], 12, rng, day_range=(lo, n - 1))
        sc, sb = shift_test(fam, I, [scfg])
        caus.append(dict(instrument=name, prefix_checks=ch, prefix_mismatches=bad, first=first, shift_checks=sc,
                         shift_mismatches=sb))
    with open(os.path.join(out_dir, "causality.txt"), "w") as f:
        f.write(f"Causality (zero look-ahead) tests, family {fam}, selected config {cfg_label(fam, scfg)}\n\n")
        f.write("Prefix test on REAL data: for random cut points tau = (session, minute) in the last 260 sessions\n"
                "(half of them exactly at a decision minute, plus one cut before a whole session), every bar after\n"
                "tau is replaced by an unrelated random walk (later sessions' futures levels and dividends by noise),\n"
                "all derived series (prior close, VWAP, sigma, realized vol, 20-day vol) are recomputed from the\n"
                "truncated data, and the decisions (entries, exits, stops) made at or before tau must equal those\n"
                "made on the full data.\n"
                "Shift test on REAL data: dropping the first 7 sessions must shift every decision after a 40-session\n"
                "warm-up by exactly 7 sessions (nothing depends on the absolute row index).\n\n")
        for c in caus:
            f.write(f"{c['instrument']}: prefix {c['prefix_checks']} checks, {c['prefix_mismatches']} mismatches"
                    f"{(' FIRST: ' + c['first']) if c['first'] else ''}; shift {c['shift_checks']} checks, "
                    f"{c['shift_mismatches']} mismatches\n")
        f.write("\nThe synthetic self-test (--selftest) runs the same prefix test on every grid config and checks that a\n"
                "planted look-ahead (B1: signal read one bar late; B2: sigma window holding the next session) IS caught.\n")
        f.write(SELFTEST_CAUSALITY_NOTE.get("text", ""))

    summary = dict(
        family=fam, generated_utc=dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        description=("B1 leveraged-ETF end-of-day rebalancing flow" if fam == "B1" else
                     "B2 30-minute noise area + VWAP momentum (Zarattini/Aziz/Barbon 2024)"),
        declared_before_results=dict(grid=grid, selection=("one parameter set per family applied to both "
                                                           "instruments; max IS Sharpe of the 1 MNQ + 1 MES book"),
                                     gate=GATE, gate_definitions=GATE_DEFINITIONS, sigma_target=SIGMA_TARGET,
                                     sizing="fixed 1 contract (gate) and vol-targeted (lev = clip(20%/vol20, 1.0, "
                                            "1.5) x $40k sleeve per instrument / contract notional, min 1)",
                                     costs={k: v["cost"] for k, v in INSTRUMENTS.items()}, cost_stress=COST_STRESS),
        splits={k: dict(range=split_range(v), sessions=len(v)) for k, v in sp.items()},
        grid_is=[{k: r[k] for k in r if k.startswith("IS_") or k in ("config_id", "label")} for r in rows],
        selected=dict(config_id=sel, label=cfg_label(fam, scfg), config=scfg, is_sharpe=float(is_sh[sel])),
        selected_metrics=sel_metrics,
        gate=gate, verdict=verdict, per_instrument_gate_diagnostic=inst_gate,
        random_control=ctrl_res, random_control_per_instrument=ctrl_inst,
        sensitivity=srows, benchmark=bench,
        hindsight_best_oos=dict(config_id=hind, label=rows[hind]["label"], oos_sharpe=rows[hind]["OOS_BOOK_sharpe"],
                                oos_exp=rows[hind]["OOS_BOOK_exp_per_contract"], oos_t=rows[hind]["OOS_BOOK_t_stat"],
                                is_sharpe=rows[hind]["IS_BOOK_sharpe"],
                                note="upper-bound diagnostic only: chosen with OOS knowledge, never a result"),
        vwap_on_diagnostic=[{k: r[k] for k in ("label", "IS_BOOK_sharpe", "OOS_BOOK_sharpe", "OOS_BOOK_trades",
                                               "OOS_BOOK_exp_per_contract", "OOS_BOOK_t_stat")} for r in vrows],
        diagnostics=diag, handcheck=hand, causality=caus, runtime_s=round(time.time() - t0, 1))
    with open(os.path.join(out_dir, "summary.json"), "w") as f:
        json.dump(jsonable(summary), f, indent=1)
    log(f"  {fam}: verdict {verdict} ({time.time() - t0:.0f}s)")
    return summary


SELFTEST_CAUSALITY_NOTE: dict = {}


def tr_returns(ydf, cal) -> pd.Series:
    if ydf is None or not len(ydf):
        return pd.Series(0.0, index=pd.DatetimeIndex(cal))
    d = yahoo_daily(ydf)["adjclose"].astype(float).dropna()
    r = d.pct_change()
    return r.reindex(pd.DatetimeIndex(cal)).fillna(0.0)


def handcheck(fam, cfg, tr, insts, raws, ydata, out_dir):
    """5 trades (both instruments, stops and the latest included where possible) recomputed by small independent
    functions straight from the raw minute bars, the Yahoo futures closes and the dividend list."""
    if not len(tr):
        open(os.path.join(out_dir, "handcheck.md"), "w").write("No trades.\n")
        return []
    pick = []
    t = tr.reset_index(drop=True)
    if (t["reason"] == "stop").any():
        pick.append(int(t.index[t["reason"] == "stop"][-1]))
    for name in insts:
        idx = t.index[t["inst"] == name]
        if len(idx):
            pick += [int(idx[-1]), int(idx[len(idx) // 2])]
    for q in (0.25, 0.9, 0.1):
        pick.append(int(len(t) * q))
    seen, order = set(), []
    for p in pick:
        if p not in seen and len(order) < 5:
            seen.add(p)
            order.append(p)
    lines = [f"# Hand check, family {fam}, selected config `{cfg_label(fam, cfg)}`", "",
             "Each trade below is recomputed by small independent functions (`hand_trade_b1` / `hand_trade_b2`) that "
             "read the raw Alpaca minute bars by timestamp (not the session grid), the Yahoo futures daily closes "
             "(last close strictly before the session) and the Yahoo dividend list. P&L per contract = side x "
             "multiplier x level x (exit / entry - 1) - round-trip cost. Match = equal to the cent.", ""]
    out = []
    for p in order:
        r = t.loc[p]
        I = insts[r["inst"]]
        spec = INSTRUMENTS[r["inst"]]
        raw = raws[I.etf]
        fdf = yahoo_daily(ydata[spec["fut"].replace("=", "_") + "_1d"]) if (spec["fut"].replace("=", "_") + "_1d") \
            in ydata else None
        divmap = yahoo_divs(ydata.get(f"{I.etf}_divs"))
        day = pd.Timestamp(r["date"]).normalize()
        try:
            if fdf is None:
                raise ValueError("no Yahoo futures daily file")
            if fam == "B1":
                h = hand_trade_b1(raw, fdf, divmap, spec, day, cfg)
            else:
                h = hand_trade_b2(raw, fdf, divmap, spec, day, cfg, int(r["side"]), slot_str(r["es"]),
                                  slot_str(r["xs"]))
        except Exception as e:  # noqa: BLE001
            h = dict(error=f"{type(e).__name__}: {e}")
        eng_net = round(float(r["gross"] - r["cost"]), 2)
        eng_net2 = round(float(r["gross"] - 2 * r["cost"]), 2)
        match = (h is not None and "error" not in h and h["side"] == int(r["side"]) and
                 abs(h["net"] - eng_net) < 0.005 and abs(h["net2x"] - eng_net2) < 0.005)
        lines += [f"## {r['inst']} {ds(day)} side {int(r['side']):+d} {slot_str(r['es'])} -> {slot_str(r['xs'])} "
                  f"({r['reason']})", "",
                  f"- engine: entry {r['epx']:.4f}, exit {r['xpx']:.4f}, level {r['level']:.2f}, gross "
                  f"${r['gross']:.4f}, net ${eng_net:.2f} (1x), ${eng_net2:.2f} (2x)",
                  f"- independent: {json.dumps(jsonable(h))}",
                  f"- **{'MATCH' if match else 'MISMATCH'}**", ""]
        out.append(dict(inst=r["inst"], date=ds(day), side=int(r["side"]), engine_net=eng_net,
                        hand_net=None if (h is None or "error" in h) else h["net"], match=bool(match)))
    with open(os.path.join(out_dir, "handcheck.md"), "w") as f:
        f.write("\n".join(lines))
    return out


# ---------------------------------------------------------------- the full run
def run_all(raws: dict, ydata: dict, out_root: str, n_control: int, start=DATA_START, end=DATA_END, extra_notes=None):
    notes = list(extra_notes or [])
    insts = {}
    for name, spec in INSTRUMENTS.items():
        insts[name] = make_inst(name, raws[spec["etf"]], start, end, ydata, notes)
        log(f"  {name} ({spec['etf']}): {insts[name].info}")
    cal = np.intersect1d(insts["MNQ"].dates, insts["MES"].dates).astype("datetime64[ns]")
    only = sorted(set(map(ds, np.setxor1d(insts["MNQ"].dates, insts["MES"].dates))))
    if only:
        notes.append(f"sessions present for one ETF only (excluded from the book calendar): {only[:20]}")
    par = {}
    for name, spec in INSTRUMENTS.items():
        key = spec["fut"].replace("=", "_")
        par[name] = {"5m_30min": parity(insts[name], ydata.get(f"{key}_5m"), 5, 30),
                     "1h_hourly": parity(insts[name], ydata.get(f"{key}_1h"), 60, 60)}
    sums = {}
    rawi = {s: raw_index(raws[s]) for s in raws}
    for fam in ("B1", "B2"):
        log(f"== family {fam}")
        sums[fam] = run_family(fam, insts, cal, ydata, rawi, os.path.join(out_root, fam), n_control)
    write_notes(out_root, insts, raws, par, sums, notes, cal)
    return sums, par


def feed_summary(df) -> str:
    if df is None or "feed" not in df.columns:
        return "?"
    vc = df.groupby("feed")["ym"].nunique()
    return ", ".join(f"{k}: {v} months" for k, v in vc.items())


def write_notes(out_root, insts, raws, par, sums, notes, cal):
    L = ["# Track B notes (B1, B2): data, parity, limitations", "",
         f"Generated {dt.datetime.now(dt.timezone.utc):%Y-%m-%d %H:%M} UTC by `scripts/research_quant_b.py --run`.", "",
         "## Data", ""]
    for name, I in insts.items():
        raw = raws[I.etf]
        L.append(f"- **{name} <- {I.etf}**: Alpaca Market Data v2 1-minute bars, adjustment=split, "
                 f"feeds {feed_summary(raw)}; RTH sessions {I.info['first']}..{I.info['last']} "
                 f"({I.info['sessions']} sessions, {I.info['early_closes']} 13:00 closes, "
                 f"{len(I.info['dropped_sessions'])} dropped short sessions {I.info['dropped_sessions'][:10]}, "
                 f"{I.info['filled_minutes']} missing minutes filled flat at the prior close, "
                 f"{I.info['dividends_applied']} ex-dividend sessions with the prior close adjusted). "
                 f"Futures level: {I.level_src}.")
        if I.info["early_closes_data_only"]:
            L.append(f"  - sessions treated as 13:00 closes from the data alone (< 30 bars after 13:00): "
                     f"{I.info['early_closes_data_only'][:20]}")
    L += [f"- Book calendar: {len(cal)} sessions {ds(cal[0])}..{ds(cal[-1])}.",
          "- Idle cash / benchmark: Yahoo SHY and SPY daily adjusted closes (total return).", "",
          "## Tracking parity (substitute for IBKR futures history)", "",
          "IBKR MNQ/MES history is only reachable through the live server, which this study must not touch. The "
          "ETF-to-futures mapping is therefore checked against Yahoo's continuous front-month NQ=F / ES=F bars "
          "(5-minute bars for ~60 days, 1-hour bars for ~730 days): returns between the same clock marks, futures "
          "bar close vs the ETF price at that minute. EOD = 16:00 to 16:00 (ETF with its dividend added back). "
          "Roll days of the continuous futures series show up as EOD outliers; a second line drops days with "
          "|difference| >= 1%.", ""]
    for name, p in par.items():
        for k, v in p.items():
            if v is None:
                L.append(f"- {name} {k}: no data (Yahoo download failed or too few overlapping bars)")
                continue
            parts = []
            for kk, vv in v.items():
                if isinstance(vv, dict):
                    parts.append(f"{kk}: n={vv['n']}, corr={_f(vv['corr'], 4)}, beta={_f(vv['beta'], 3)}, "
                                 f"TE={_f(vv['te_bps'], 2)} bps/period ({_f(vv['te_annualized_pct'], 2)}%/yr), "
                                 f"mean |diff|={_f(vv['mean_abs_diff_bps'], 2)} bps")
            L.append(f"- {name} {k} ({v['first']}..{v['last']}, {v['bars']} bars): " + "; ".join(parts))
            if "eod_16h_excluded_days" in v:
                L.append(f"  - EOD days excluded as roll outliers: {v['eod_16h_excluded_days']}")
    L += ["", "## Results (selected config, OOS, book 1 MNQ + 1 MES, fixed 1 contract, 1x costs)", ""]
    for fam, s in sums.items():
        mo = s["selected_metrics"]["OOS"]["BOOK"]["fixed_1x"]
        L.append(f"- **{fam}** `{s['selected']['label']}`: OOS Sharpe {_f(mo['sharpe'])}, {mo['trades']} trades, "
                 f"exp ${_f(mo['exp_per_contract'])}/contract (t {_f(mo['t_stat'])}), net ${_f(mo['net_usd'], 0)}; "
                 f"verdict **{s['verdict']}**; failed checks: "
                 f"{[k for k, g in s['gate'].items() if not g['pass']] or 'none'}")
    L += ["", "## Limitations", "",
          "- ETF proxy, not futures prints: signals and fills are QQQ/SPY 1-minute bars; the futures P&L is the ETF "
          "return scaled by the prior day's futures close. Basis moves, the futures' own microstructure, the "
          "overnight session and roll dates are not modelled. MNQ/MES only exist since May 2019; earlier years are "
          "a hypothetical micro contract on the NQ/ES level.",
          "- Fills are at the open of the 1-minute bar after the decision (the stop at its price, or the bar's open "
          "if it gapped through). The SPEC's cost (fees + 0.5 pt spread + 0.25 pt slippage for MNQ; 1.25 + 1.25 for "
          "MES) is the only friction; no extra market impact.",
          "- Futures P&L is not rounded to ticks (the ETF return times the level is continuous).",
          "- Dividends: on ex-dates the prior close is lowered by the cash dividend (Yahoo list) so the day's move "
          "matches the futures, which do not drop; if the dividend list was missing this is said above.",
          "- 13:00 closes come from the NYSE calendar rule (day after Thanksgiving, July 3 and December 24 when "
          "Monday-Thursday) plus a data check; B1 skips them, B2 flattens at 12:58.",
          "- Yahoo futures levels are the continuous front month (roll jumps); a missing level falls back to the "
          "ETF close x a fixed ratio (counted above if it happened).",
          "- Sharpe for the gate is on daily P&L / $80,000 excluding the SHY return on idle cash (excess of cash); "
          "the equity curves and daily_returns.csv `ret` include SHY.",
          "- The B1 catastrophe stop is the fixed 1.0% (the SPEC's 1.5x intraday ATR alternative was not tested, "
          "to stay inside the 24-config budget).",
          "- One selection per family across both instruments (declared before results); per-instrument gate "
          "checks are diagnostics only.", "",
          "## Notes from this run", ""]
    L += [f"- {n}" for n in notes] or ["- none"]
    L += ["", "## Honest bugs / caveats found while building", ""] + [f"- {b}" for b in KNOWN_ISSUES]
    with open(os.path.join(out_root, "TRACK_B_NOTES.md"), "w") as f:
        f.write("\n".join(L) + "\n")


KNOWN_ISSUES = [
    "None found in the engine by the self-test or the hand check at the time of writing; see each family's "
    "handcheck.md and causality.txt for this run's evidence.",
]


def _f(x, nd=2):
    try:
        return f"{float(x):.{nd}f}" if x is not None and math.isfinite(float(x)) else "n/a"
    except (TypeError, ValueError):
        return "n/a"


# ---------------------------------------------------------------- data loading for --run
def load_bars_offline(cache, sym):
    files = sorted(glob.glob(os.path.join(cache, f"{sym}_*.csv.gz")))
    have = dna.cache_files(cache, sym)
    frames = []
    for ym, (path, feed, partial) in sorted(have.items()):
        df = dna.read_month(path)
        df["feed"] = feed
        df["ym"] = ym
        frames.append(df)
    if not frames:
        raise SystemExit(f"no cached bars for {sym} in {cache} ({len(files)} files)")
    return pd.concat(frames, ignore_index=True).drop_duplicates("t", keep="last").sort_values("t").reset_index(
        drop=True)


def do_fetch(cache):
    creds = dna.creds_from_env()
    if creds is None:
        print("ALPACA_API_KEY_ID / ALPACA_API_SECRET_KEY are not set", file=sys.stderr)
        return 2
    os.makedirs(cache, exist_ok=True)
    last = min(dna.last_completed_session(), DATA_END)
    months = dna.month_list(DATA_START, last)
    for sym in sorted({v["etf"] for v in INSTRUMENTS.values()}):
        log(f"Alpaca {sym}: {len(months)} months {months[0]}..{months[-1]}")
        df, feeds = dna.load_raw(sym, cache, False, creds, months, last, [])
        log(f"  {sym}: {0 if df is None else len(df)} RTH bars; feeds {sorted(set(feeds.values()))}")
    log("Yahoo:")
    fetch_yahoo(cache)
    return 0


def do_run(cache, out_root, n_control):
    os.makedirs(out_root, exist_ok=True)
    raws = {spec["etf"]: load_bars_offline(cache, spec["etf"]) for spec in INSTRUMENTS.values()}
    ydata = load_yahoo(cache)
    notes = [f"Yahoo files present: {sorted(ydata)}"]
    for need in ("NQ_F_1d", "ES_F_1d", "SHY_1d", "SPY_1d"):
        if need not in ydata:
            notes.append(f"MISSING Yahoo file {need}")
    sums, par = run_all(raws, ydata, out_root, n_control, extra_notes=notes)
    for fam, s in sums.items():
        log(f"{fam}: {s['verdict']} selected {s['selected']['label']}")
    return 0


# ---------------------------------------------------------------- self-test (synthetic, no network)
def synthetic_raw(seed, start="2020-06-01", end="2025-06-30", vol=0.0007, drop_frac=0.001, base=300.0):
    rng = np.random.default_rng(seed)
    days = pd.bdate_range(start, end)
    ec = early_close_dates(days[0].year, days[-1].year)
    n = len(days)
    lr = rng.normal(0, vol, (n, 390))
    gaps = rng.normal(0, 0.004, n)
    C = np.empty((n, 390))
    O = np.empty((n, 390))
    prev = base
    for d in range(n):
        o = prev * math.exp(gaps[d])
        path = o * np.exp(np.cumsum(lr[d]))
        O[d] = np.r_[o, path[:-1]]
        C[d] = path
        prev = path[209] if days[d].date() in ec else path[-1]
    H = np.maximum(O, C) * (1 + np.abs(rng.normal(0, vol / 2, (n, 390))))
    L = np.minimum(O, C) * (1 - np.abs(rng.normal(0, vol / 2, (n, 390))))
    V = rng.integers(1000, 100000, (n, 390)).astype(float)
    base_ts = (pd.DatetimeIndex(days) + pd.Timedelta(hours=9, minutes=30)).tz_localize(NY).tz_convert("UTC")
    epoch = (base_ts - pd.Timestamp("1970-01-01", tz="UTC")) // pd.Timedelta("1s")
    t = np.asarray(epoch, dtype=np.int64)[:, None] + 60 * np.arange(390)[None, :]
    keep = np.ones((n, 390), bool)
    for d in range(n):
        if days[d].date() in ec:
            keep[d, EARLY_END:] = False
    keep &= rng.random((n, 390)) > drop_frac
    df = pd.DataFrame({"t": t[keep], "o": O[keep].round(4), "h": H[keep].round(4), "l": L[keep].round(4),
                       "c": C[keep].round(4), "v": V[keep].astype(np.int64)})
    df["feed"] = "sip"
    df["ym"] = pd.to_datetime(df["t"], unit="s", utc=True).dt.tz_convert(NY).dt.strftime("%Y-%m")
    return df


def synthetic_yahoo(raws):
    yd = {}
    for name, spec in INSTRUMENTS.items():
        raw = raws[spec["etf"]]
        ny = pd.to_datetime(raw["t"], unit="s", utc=True).dt.tz_convert(NY)
        g = raw.assign(day=ny.dt.tz_localize(None).dt.normalize()).groupby("day")["c"].last()
        ts = (g.index.tz_localize(NY) - pd.Timestamp("1970-01-01", tz="UTC")) // pd.Timedelta("1s")
        fut = g.to_numpy() * spec["fallback_ratio"] * 1.002
        yd[spec["fut"].replace("=", "_") + "_1d"] = pd.DataFrame(
            {"ts": np.asarray(ts), "open": fut, "high": fut, "low": fut, "close": fut, "adjclose": fut, "volume": 0,
             "tz": "America/New_York"})
        q = g.iloc[::63]
        yd[f"{spec['etf']}_divs"] = pd.DataFrame(
            {"ts": np.asarray((q.index.tz_localize(NY) - pd.Timestamp("1970-01-01", tz="UTC")) //
                              pd.Timedelta("1s")), "amount": 0.5})
        etf_d = g.to_numpy()
        yd[f"{spec['etf']}_1d"] = pd.DataFrame({"ts": np.asarray(ts), "open": etf_d, "high": etf_d, "low": etf_d,
                                                 "close": etf_d, "adjclose": etf_d, "volume": 0,
                                                 "tz": "America/New_York"})
        # intraday futures bars from the ETF minute closes x ratio, plus noise (last 60 / 400 sessions)
        for iv, mins in (("5m", 5), ("1h", 60)):
            r = raw.copy()
            r["ts_ny"] = ny.dt.tz_localize(None)
            r = r[r["ts_ny"] >= r["ts_ny"].max() - pd.Timedelta(days=90 if iv == "5m" else 500)]
            r["bucket"] = r["ts_ny"].dt.floor(f"{mins}min")
            b = r.groupby("bucket")["c"].last()
            noise = np.random.default_rng(5).normal(0, 0.0002, len(b))
            px = b.to_numpy() * spec["fallback_ratio"] * (1 + noise)
            bts = (b.index.tz_localize(NY) - pd.Timestamp("1970-01-01", tz="UTC")) // pd.Timedelta("1s")
            yd[spec["fut"].replace("=", "_") + "_" + iv] = pd.DataFrame(
                {"ts": np.asarray(bts), "open": px, "high": px, "low": px, "close": px, "adjclose": px, "volume": 0,
                 "tz": "America/New_York"})
    days = sorted({pd.Timestamp(x) for x in pd.to_datetime(raws["SPY"]["t"], unit="s", utc=True).dt.tz_convert(NY)
                   .dt.tz_localize(None).dt.normalize()})
    ts = (pd.DatetimeIndex(days).tz_localize(NY) - pd.Timestamp("1970-01-01", tz="UTC")) // pd.Timedelta("1s")
    shy = 80 * np.cumprod(np.full(len(days), 1.0001))
    yd["SHY_1d"] = pd.DataFrame({"ts": np.asarray(ts), "open": shy, "high": shy, "low": shy, "close": shy,
                                 "adjclose": shy, "volume": 0, "tz": "America/New_York"})
    return yd


def selftest():
    ok = True
    t0 = time.time()

    def check(name, cond, detail=""):
        nonlocal ok
        log(f"  [{'ok' if cond else 'FAIL'}] {name}{(' - ' + detail) if detail else ''}")
        ok = ok and bool(cond)

    log("self-test: cost math to the cent")
    g = trade_gross(np.array([1.0]), 2.0, np.array([20000.0]), np.array([500.0]), np.array([501.25]))[0]
    check("MNQ long 500.00 -> 501.25 at NQ 20000: gross $100.00", abs(g - 100.0) < 1e-9, f"{g:.6f}")
    check("MNQ net 1x $97.26", round(trade_net(g, 2.74), 2) == 97.26)
    check("MNQ net 2x $94.52", round(trade_net(g, 2.74, 2.0), 2) == 94.52)
    g2 = trade_gross(np.array([-1.0]), 5.0, np.array([6000.0]), np.array([600.0]), np.array([597.0]))[0]
    check("MES short 600 -> 597 at ES 6000: gross $150.00, net $146.26, 2x $142.52",
          abs(g2 - 150.0) < 1e-9 and round(trade_net(g2, 3.74), 2) == 146.26 and
          round(trade_net(g2, 3.74, 2.0), 2) == 142.52)
    g3 = trade_gross(np.array([1.0]), 2.0, np.array([18000.0]), np.array([400.0]), np.array([399.9]))[0]
    check("MNQ long 400.00 -> 399.90 at 18000: gross -$9.00, net -$11.74", round(g3, 2) == -9.0 and
          round(trade_net(g3, 2.74), 2) == -11.74)
    check("SPEC costs: MNQ 1.24 + 0.50pt*$2 + 0.25pt*$2 = 2.74; MES 1.24 + 0.25pt*$5 + 0.25pt*$5 = 3.74",
          abs(1.24 + 0.5 * 2 + 0.25 * 2 - INSTRUMENTS["MNQ"]["cost"]) < 1e-9 and
          abs(1.24 + 0.25 * 5 + 0.25 * 5 - INSTRUMENTS["MES"]["cost"]) < 1e-9)

    log("self-test: grids are pre-registered and within budget")
    check("B1 grid has 18 configs, B2 has 8 (<= 24 each)", len(B1_GRID) == 18 and len(B2_GRID) == 8)

    log("self-test: synthetic data")
    raws = {"QQQ": synthetic_raw(1, base=300.0), "SPY": synthetic_raw(2, vol=0.0005, base=400.0)}
    yd = synthetic_yahoo(raws)
    notes = []
    insts = {n: make_inst(n, raws[s["etf"]], dt.date(2020, 6, 1), dt.date(2025, 6, 30), yd, notes)
             for n, s in INSTRUMENTS.items()}
    I = insts["MNQ"]
    n_ec = len([x for x in early_close_dates(2020, 2025) if dt.date(2020, 6, 1) <= x <= dt.date(2025, 6, 30)
                and x.weekday() < 5])
    check("13:00 closes = the calendar's", I.info["early_closes"] == n_ec, f"{I.info['early_closes']} vs {n_ec}")
    check("no session dropped", not I.info["dropped_sessions"], str(I.info["dropped_sessions"][:5]))
    check("dividends applied to the prior close", I.info["dividends_applied"] > 10, str(I.info["dividends_applied"]))

    log("self-test: VWAP")
    d = 50
    tp = (I.H[d] + I.Lo[d] + I.C[d]) / 3
    v = I.V[d]
    hand = [sum(tp[:s + 1] * v[:s + 1]) / sum(v[:s + 1]) for s in (0, 9, 299)]
    check("VWAP through bars 0, 9, 299 equals sum(tp*v)/sum(v)",
          all(abs(hand[i] - I.vwap[d, s]) < 1e-9 for i, s in enumerate((0, 9, 299))))
    J = truncate(I, d, 9, np.random.default_rng(3))
    check("VWAP at bar 9 unchanged when later bars change", abs(J.vwap[d, 9] - I.vwap[d, 9]) < 1e-12)

    log("self-test: B2 sigma uses strictly prior sessions")
    sg = sigma(I, 14)
    T = np.array(B2_CHECKPOINTS)
    d = 200
    man = np.array([np.nanmean([abs(I.C[x, m - 1] / I.O[x, 0] - 1) if m <= I.end[x] else np.nan
                                for x in range(d - 14, d)]) for m in T])
    check("sigma[d] = mean over sessions d-14..d-1 (manual)", np.allclose(man, sg[d], rtol=1e-12, equal_nan=True))
    J = truncate(I, d - 1, 389, np.random.default_rng(4))            # session d onward is garbage
    check("sigma[d] unchanged when session d and later are garbage", np.allclose(sigma(J, 14)[d], sg[d],
                                                                                 equal_nan=True))
    Jl = truncate(I, d - 1, 389, np.random.default_rng(4))
    check("planted leak (sigma incl. the next session) IS detected",
          not np.allclose(sigma(Jl, 14, leaky=True)[d - 1], sigma(I, 14, leaky=True)[d - 1]))
    check("vol20, prior-day RV and the prior close unchanged by garbage from session d (the dividend of day d is "
          "announced in advance; the test garbles it too, so pc[d] is checked before the dividend)",
          abs(J.s20[d] - I.s20[d]) < 1e-12 and abs(J.close[d - 1] - I.close[d - 1]) < 1e-12 and
          abs(J.rvp[d] - I.rvp[d]) < 1e-12, f"{J.s20[d]} {I.s20[d]} {J.rvp[d]} {I.rvp[d]}")

    log("self-test: causality (prefix) and shift tests on synthetic data, all grid configs")
    rng = np.random.default_rng(11)
    lines = []
    for fam, grid in (("B1", B1_GRID + [dict(c, vwap=True) for c in B1_GRID[:3]]), ("B2", B2_GRID)):
        for name in ("MNQ", "MES"):
            ch, bad, first = causality_test(fam, insts[name], grid, 10, rng)
            check(f"{fam} {name} prefix test: {ch} checks", bad == 0, first)
            lines.append(f"{fam} {name}: prefix {ch} checks, {bad} mismatches")
            sc, sb = shift_test(fam, insts[name], grid)
            check(f"{fam} {name} shift test: {sc} checks", sb == 0)
            lines.append(f"{fam} {name}: shift {sc} checks, {sb} mismatches")
        chl, badl, _ = causality_test(fam, insts["MNQ"], grid[:4], 30, rng, leaky=True)
        check(f"{fam} planted look-ahead caught by the prefix test", badl > 0, f"{badl}/{chl} mismatches")
        lines.append(f"{fam} planted look-ahead: {badl}/{chl} mismatches (must be > 0)")
    SELFTEST_CAUSALITY_NOTE["text"] = "\nSynthetic self-test results:\n" + "\n".join(lines) + "\n"

    log("self-test: engine fills on a hand-made session")
    I2 = insts["MES"]
    cfg = dict(t_entry="15:00", thr=0.0, exit="15:50", stop=0.5, vwap=False)
    tr = b1_run(I2, cfg)
    r0 = tr.iloc[5]
    dd = int(r0["day"])
    check("B1 entry = open of the 15:00 bar, exit = open of the 15:50 bar, side = sign(price at 15:00 vs prior close)",
          abs(r0["epx"] - I2.O[dd, hm("15:00")]) < 1e-12 and abs(r0["xpx"] - I2.O[dd, hm("15:50")]) < 1e-12 and
          int(r0["side"]) == int(np.sign(I2.C[dd, hm("15:00") - 1] / I2.pc[dd] - 1)))
    cfg = dict(t_entry="14:30", thr=0.0, exit="15:58", stop=0.001, vwap=False)
    tr = b1_run(I2, cfg)
    st = tr[tr["reason"] == "stop"]
    okst = True
    for r in st.head(50).itertuples():
        stop_px = r.epx * (1 - r.side * 0.001)
        o = I2.O[r.day, r.xs]
        exp_fill = min(o, stop_px) if r.side > 0 else max(o, stop_px)
        prior = I2.Lo[r.day, r.es:r.xs] if r.side > 0 else I2.H[r.day, r.es:r.xs]
        untouched = (prior > stop_px).all() if r.side > 0 else (prior < stop_px).all()
        okst &= abs(r.xpx - exp_fill) < 1e-12 and untouched
    check("B1 stop fills at the stop (or the gap-through open) on the first touching bar", okst and len(st) > 0,
          f"{len(st)} stops")

    log("self-test: the full pipeline end to end on synthetic data (small control)")
    tmp = tempfile.mkdtemp(prefix="qdb_selftest_")
    try:
        sums, par = run_all(raws, yd, tmp, 200, start=dt.date(2020, 6, 1), end=dt.date(2025, 6, 30))
        for fam in ("B1", "B2"):
            fdir = os.path.join(tmp, fam)
            need = ["summary.json", "configs.csv", "yearly.csv", "sensitivity.csv", "equity_curves.csv",
                    "daily_returns.csv", "trades.csv", "handcheck.md", "causality.txt"]
            check(f"{fam} outputs written", all(os.path.exists(os.path.join(fdir, x)) for x in need))
            hc = sums[fam]["handcheck"]
            check(f"{fam} hand check: {len(hc)} trades match to the cent", len(hc) == 5 and all(h["match"] for h in hc),
                  str([(h["inst"], h["date"], h["engine_net"], h["hand_net"]) for h in hc if not h["match"]]))
            cz = sums[fam]["causality"]
            check(f"{fam} real-data-path causality runs clean", all(c["prefix_mismatches"] == 0 and
                                                                     c["shift_mismatches"] == 0 for c in cz))
            check(f"{fam} verdict on random walks is FAIL", sums[fam]["verdict"] == "FAIL")
        p = par["MNQ"]["1h_hourly"]
        check("parity runs on synthetic futures bars (corr > 0.95)", p is not None and
              p["intraday_60m"]["corr"] > 0.95, str(p and p["intraday_60m"]))
        check("TRACK_B_NOTES.md written", os.path.exists(os.path.join(tmp, "TRACK_B_NOTES.md")))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    log(f"self-test {'PASSED' if ok else 'FAILED'} in {time.time() - t0:.0f}s")
    return ok


# ---------------------------------------------------------------- CLI
def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--selftest", action="store_true")
    ap.add_argument("--fetch", action="store_true", help="download Alpaca minute bars and Yahoo series to --cache")
    ap.add_argument("--run", action="store_true", help="run B1 and B2 from the cache (no network)")
    ap.add_argument("--cache", default="qd_cache")
    ap.add_argument("--out", default="results/quant_discovery")
    ap.add_argument("--control", type=int, default=N_CONTROL)
    a = ap.parse_args(argv)
    rc = 0
    if a.selftest:
        if not selftest():
            return 1
    if a.fetch:
        rc = do_fetch(a.cache)
        if rc:
            return rc
    if a.run:
        if not SELFTEST_CAUSALITY_NOTE:
            SELFTEST_CAUSALITY_NOTE["text"] = "\n(Run --selftest for the synthetic results; the workflow runs it first.)\n"
        rc = do_run(a.cache, a.out, a.control)
    return rc


if __name__ == "__main__":
    sys.exit(main())
