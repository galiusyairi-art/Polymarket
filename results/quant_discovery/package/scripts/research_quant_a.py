#!/usr/bin/env python3
"""Atlas Quant Discovery Suite, Track A (families A1, A2, A3): an OFFLINE, READ-ONLY daily equity backtest study.
Nothing here trades, places orders or touches the live bot. Public market data only (Yahoo daily bars, Wikipedia
index constituent lists).

Modes:
  --selftest  synthetic data, no network: commission on unadjusted shares, total-return valuation, cash never negative,
              gross <= 1.0x, and the automated causality tests (prefix/truncation, future perturbation, shift).
  --fetch     today's S&P 500 / Nasdaq-100 / S&P 400 constituent lists (Wikipedia) and Yahoo daily bars
              (split-adjusted OHLC + volume, split+dividend adjusted close, split events) into a cache directory.
  --run       the three families: the pre-registered grid, IS selection (IS Sharpe only), the locked OOS evaluation in
              every universe and stress, the binding gate, and the outputs under results/quant_discovery/A1|A2|A3.

The two bugs audited in research_owner_swing.py are fixed here:
  1. commissions are computed on UNADJUSTED share counts and prices (shares_adj / split_factor, px_adj * split_factor,
     the split factor as of the trade date); the share count bought is an integer number of real (unadjusted) shares;
  2. positions are valued on total-return prices: value = shares_adj * price_adj * K[t] / K[entry], K = adjclose/close
     (the dividend factor), so dividends earned while holding are in the equity and in the exit proceeds.
"""
import argparse
import datetime as dt
import io
import json
import math
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

import numpy as np
import pandas as pd

# ------------------------------------------------------------------------------------------------------------------
# settings (declared before any result)
DATA_START = "2014-06-01"          # warm-up for SMA200 before the 2016 start
BT_START, IS_END = "2016-01-01", "2020-12-31"
OOS_START, OOS_END = "2021-01-01", "2026-12-14"
OOS1 = ("2021-01-01", "2023-09-30")
OOS2 = ("2023-10-01", "2026-12-14")
CAPITAL = 80_000.0
# IBKR tiered (the spec's simplification): $0.0035/share/side, min $0.35/order, max 1% of trade value; sells also pay
# the SEC section-31 fee and FINRA TAF. All on UNADJUSTED shares and prices.
COMM_PER_SH, COMM_MIN, COMM_MAX_PCT = 0.0035, 0.35, 0.01
SEC_PER_USD = 27.80 / 1e6          # (the FY2024-25 rate; held constant: conservative)
TAF_PER_SH, TAF_MAX = 0.000166, 8.30
SLIP_BPS = 5.0                     # per side (A1, A3)
SLIP_BPS_A2 = 10.0                 # per side (A2, per spec)
MC_DRAWS, MC_SEED, MC_SHOCK, MC_SHARE = 500, 20261215, 0.40, 0.01
HAIRCUT_A1, HAIRCUT_A2 = 0.02, 0.015
HEADERS = {"User-Agent": "polybot-research/1.0 (read-only backtest)", "Accept": "*/*"}
YAHOO = "https://{host}/v8/finance/chart/{sym}?{qs}"
WIKI = {"sp500": ["https://en.wikipedia.org/wiki/List_of_S%26P_500_companies"],
        "ndx": ["https://en.wikipedia.org/wiki/List_of_Nasdaq-100_companies",
                "https://en.wikipedia.org/wiki/List_of_NASDAQ-100_companies",
                "https://en.wikipedia.org/wiki/Nasdaq-100",
                "nasdaq-api:https://api.nasdaq.com/api/quote/list-type/nasdaq100"],
        "sp400": ["https://en.wikipedia.org/wiki/List_of_S%26P_400_companies"]}
ETF_CONTROL = ["XLK", "XLF", "XLV", "XLE", "XLI", "XLY", "XLP", "XLU", "XLB", "XLC", "XLRE", "QQQ", "IWM", "SMH", "XBI"]
A2_STRIP = ["NVDA", "AMD", "PLTR", "TSLA"]
BASE = ["SPY", "SHY", "QQQ", "IWM", "^VIX"]

# --- A1: cross-sectional short-term mean reversion. Pre-registered grid, declared before results (16 configs). ---
# rank = lowest RSI(2), catastrophe stop -15% fixed; the other rank method and "no catastrophe stop" are diagnostics.
A1_GRID = [dict(K=k, timing=t, regime=r, time_stop=ts)
           for k in (3, 5) for t in ("MOC", "NXO") for r in (True, False) for ts in (5, 7)]
A1_FIXED = dict(rank="rsi2", cat_stop=0.15, rsi_thr=10.0, atr_mult=2.0, sma_trend=200, sma_exit=5, gap_excl=0.07,
                crash_ret=0.06, crash_vol=3.0, vix_thr=32.0, adv_min=50e6, px_min=10.0, max_hold=None)
A1_SENS = ["rsi_thr", "atr_mult", "sma_trend", "sma_exit", "gap_excl", "crash_ret", "crash_vol", "vix_thr", "cat_stop",
           "time_stop", "K", "adv_min", "px_min"]
A1_DIAG = [("rank=ret3_over_atr", dict(rank="ret3atr")), ("no_cat_stop", dict(cat_stop=None))]

# --- A2: event / volume gap drift (PEAD proxy). Pre-registered grid, declared before results (24 configs). ---
# 5 equal slots, SPY > SMA200 regime, rank = highest relative volume; 8 slots and the QQQ > SMA50 regime are diagnostics.
A2_GRID = [dict(g=g, v=v, exit=e, timing=t)
           for g in (0.05, 0.07) for v in (2.5, 3.0) for e in ("ema10", "h10", "h20") for t in ("MOC", "NXO")]
A2_FIXED = dict(slots=5, close_loc=0.60, stop_cap=0.10, ema_len=10, hold=None, regime="spy_sma", regime_sma=200,
                adv_min=20e6, px_min=10.0, max_hold_ema=60)
A2_SENS = ["g", "v", "close_loc", "stop_cap", "hold", "ema_len", "regime_sma", "slots", "adv_min", "px_min"]
A2_DIAG = [("slots=8", dict(slots=8)), ("regime=QQQ>SMA50", dict(regime="qqq_sma50"))]

# --- A3: turn of the month. Pre-registered grid, declared before results (12 configs). ---
# entry at the close of the 2nd-to-last (T-2) or last (T-1) trading day of the month, exit at the close of the 3rd
# trading day of the new month (T+3), MOC both sides, all equity in the one ETF, otherwise cash in SHY.
A3_GRID = [dict(entry_off=o, trend=tr, sym=s) for o in (2, 1) for tr in (False, True) for s in ("SPY", "QQQ", "IWM")]
A3_FIXED = dict(exit_day=3, trend_sma=200)
A3_SENS = ["exit_day", "entry_off", "trend_sma"]

MIN_IS_TRADES = {"A1": 30, "A2": 30, "A3": 20}
CAUSAL_DATES = ["2017-08-10", "2019-12-31", "2020-03-16", "2022-06-16", "2025-04-08"]


# ------------------------------------------------------------------------------------------------------------------
# data: fetch
def http_get(url, tries=7):
    last = None
    for k in range(tries):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=HEADERS), timeout=40) as r:
                return r.read()
        except urllib.error.HTTPError as e:
            last = e
            if e.code not in (429, 403) and e.code < 500:
                raise
        except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as e:
            last = e
        time.sleep(min(120, 4 * 2 ** k))
    raise last


def fetch_yahoo(sym, k=0):
    p1 = int(pd.Timestamp(DATA_START, tz="UTC").timestamp())
    p2 = int(time.time()) + 86400
    qs = urllib.parse.urlencode({"period1": p1, "period2": p2, "interval": "1d", "events": "div|split",
                                 "includeAdjustedClose": "true"}, safe="|")
    host = ("query1.finance.yahoo.com", "query2.finance.yahoo.com")[k % 2]
    data = json.loads(http_get(YAHOO.format(host=host, sym=urllib.parse.quote(sym), qs=qs)))
    res = ((data.get("chart") or {}).get("result") or [None])[0]
    if not res or not res.get("timestamp"):
        raise ValueError(f"no data: {(data.get('chart') or {}).get('error')}")
    q = res["indicators"]["quote"][0]
    adj = ((res["indicators"].get("adjclose") or [{}])[0]).get("adjclose")
    tz = (res.get("meta") or {}).get("exchangeTimezoneName") or "America/New_York"
    idx = pd.to_datetime(res["timestamp"], unit="s", utc=True).tz_convert(tz).normalize().tz_localize(None)
    df = pd.DataFrame({"open": q["open"], "high": q["high"], "low": q["low"], "close": q["close"],
                       "volume": q.get("volume"), "adjclose": adj if adj else q["close"]}, index=idx, dtype="float64")
    df.index.name = "date"
    df = df.dropna(subset=["open", "high", "low", "close"])
    df = df[~df.index.duplicated(keep="last")]
    df["adjclose"] = df["adjclose"].fillna(df["close"])
    splits = []
    for s in ((res.get("events") or {}).get("splits") or {}).values():
        d = pd.Timestamp(s["date"], unit="s", tz="UTC").tz_convert(tz).normalize().tz_localize(None)
        splits.append({"date": d.strftime("%Y-%m-%d"), "ratio": float(s["numerator"]) / float(s["denominator"])})
    return df, sorted(splits, key=lambda x: x["date"])


def yahoo_sym(s):
    return s.strip().upper().replace(".", "-")


def fetch_constituents():
    """Today's lists (survivorship caveat: these are the CURRENT members, applied to 2016-2026)."""
    rows = []
    for name, urls in WIKI.items():
        syms, src = None, None
        for url in urls:
            try:
                syms = member_table(name, url)
                src = url
                break
            except Exception as e:
                print(f"[universe] {name}: {url}: {str(e)[:200]}", flush=True)
        if syms is None:
            raise RuntimeError(f"{name}: no source worked")
        print(f"[universe] {name}: {len(syms)} symbols from {src}", flush=True)
        rows += [{"index": name, "symbol": s, "source": src} for s in syms]
    return pd.DataFrame(rows)


def member_table(name, url):
    if url.startswith("nasdaq-api:"):
        data = json.loads(http_get(url.split(":", 1)[1], tries=2))
        rows = ((data.get("data") or {}).get("data") or {}).get("rows") or []
        syms = sorted({yahoo_sym(r["symbol"]) for r in rows if r.get("symbol")})
        if not (90 <= len(syms) <= 110):
            raise RuntimeError(f"implausible count {len(syms)}")
        return syms
    html = http_get(url, tries=2).decode("utf-8", "replace")
    try:
        tabs = pd.read_html(io.StringIO(html), attrs={"id": "constituents"}, flavor="lxml")
    except Exception:  # (no table with that id on this page)
        tabs = []
    tabs += pd.read_html(io.StringIO(html), flavor="lxml")
    best = None
    for t in tabs:  # the first table with a Symbol/Ticker column and >= 90 rows that is not a changes log
        parts = {str(x).strip().lower() for c in t.columns for x in (c if isinstance(c, tuple) else (c,))}
        if parts & {"added", "removed", "date", "reason"}:  # (a changes log, not the member list)
            continue
        cols = [re.sub(r"\[.*?\]", "", str(c[-1] if isinstance(c, tuple) else c)).strip() for c in t.columns]
        t.columns = cols
        col = next((c for c in cols if c.lower().startswith(("symbol", "ticker"))), None)
        if col and len(t) >= 90:
            best = (t, col)
            break
    if best is None:
        for t in tabs:
            print(f"[universe] {name}: table {len(t)} rows, columns {list(t.columns)[:8]}", flush=True)
        raise RuntimeError(f"no constituents table found at {url}")
    t, col = best
    syms = sorted({yahoo_sym(re.sub(r"\[.*?\]", "", str(x))) for x in t[col] if isinstance(x, str) and x.strip()})
    if not (90 <= len(syms) <= 520):
        raise RuntimeError(f"{name}: implausible count {len(syms)}")
    return syms


def do_fetch(cache):
    os.makedirs(cache, exist_ok=True)
    upath = os.path.join(cache, "constituents.csv")
    if os.path.exists(upath):
        U = pd.read_csv(upath)
    else:
        U = fetch_constituents()
        U["fetched"] = dt.date.today().isoformat()
        U.to_csv(upath, index=False)
    syms = sorted(set(U["symbol"]) | set(ETF_CONTROL) | set(BASE))
    spath = os.path.join(cache, "splits.json")
    splits_all = json.load(open(spath)) if os.path.exists(spath) else {}
    mpath = os.path.join(cache, "fetch_manifest.csv")
    old = pd.read_csv(mpath).set_index("symbol").to_dict("index") if os.path.exists(mpath) else {}
    manifest = []
    for i, s in enumerate(syms):
        f = os.path.join(cache, fname(s))
        if os.path.exists(f) and s in splits_all:  # (resumable: already fetched)
            if old.get(s, {}).get("ok"):
                manifest.append({"symbol": s, **old[s]})
            else:
                d = pd.read_csv(f, index_col=0)
                manifest.append({"symbol": s, "ok": True, "first": d.index[0], "last": d.index[-1], "bars": len(d),
                                 "splits": len(splits_all[s]), "error": ""})
            continue
        err = ""
        for k in range(3):
            try:
                df, sp = fetch_yahoo(s, k)
                df.to_csv(f, compression="gzip", float_format="%.10g")
                splits_all[s] = sp
                manifest.append({"symbol": s, "ok": True, "first": df.index[0].date().isoformat(),
                                 "last": df.index[-1].date().isoformat(), "bars": len(df), "splits": len(sp), "error": ""})
                err = ""
                break
            except Exception as e:  # (an unknown ticker is logged, never fatal)
                err = str(e)[:160]
                if "no data" in err or "404" in err:
                    break
                time.sleep(10)
        if err:
            manifest.append({"symbol": s, "ok": False, "first": "", "last": "", "bars": 0, "splits": 0, "error": err})
        print(f"[fetch] {i + 1}/{len(syms)} {s}: {'ok' if manifest[-1]['ok'] else manifest[-1]['error']}", flush=True)
        time.sleep(0.6)
        if i % 50 == 0:
            json.dump(splits_all, open(spath, "w"), indent=0, sort_keys=True)
    pd.DataFrame(manifest).to_csv(mpath, index=False)
    json.dump(splits_all, open(spath, "w"), indent=0, sort_keys=True)
    ok = sum(bool(m["ok"]) for m in manifest)
    print(f"[fetch] {ok}/{len(syms)} symbols fetched", flush=True)
    for b in BASE:
        if not os.path.exists(os.path.join(cache, fname(b))):
            sys.exit(f"[fetch] base symbol {b} missing")
    if ok < 0.9 * len(syms):
        sys.exit(2)


def fname(sym):
    return sym.replace("^", "_") + ".csv.gz"


# ------------------------------------------------------------------------------------------------------------------
# data: the panel (days x symbols numpy arrays; every derived quantity is computed from rows <= t only)
class Panel:
    """O,H,L,C split-adjusted; V split-adjusted volume; K = adjclose/close (dividend factor, total return = C*K);
    SF = split factor (unadjusted price = adjusted * SF, unadjusted shares = adjusted / SF). `cal` is the exchange
    trading calendar (known in advance), kept whole when the data is truncated."""
    ARR = ("O", "H", "L", "C", "V", "K", "SF")

    def __init__(self, days, syms, arrs, aux, cal=None):
        self.days, self.syms = pd.DatetimeIndex(days), list(syms)
        self.col = {s: j for j, s in enumerate(self.syms)}
        for k in self.ARR:
            setattr(self, k, arrs[k])
        self.aux = aux  # dict name -> np.array (days,) : spy_c, spy_tr, shy_tr, vix, qqq_c
        self.cal = pd.DatetimeIndex(cal if cal is not None else days)
        fin = np.isfinite(self.C)
        self.last_valid = np.where(fin.any(0), len(self.days) - 1 - np.argmax(fin[::-1], axis=0), -1)
        self.shy_r = np.r_[0.0, self.aux["shy_tr"][1:] / self.aux["shy_tr"][:-1] - 1]
        self.spy_r = np.r_[0.0, self.aux["spy_tr"][1:] / self.aux["spy_tr"][:-1] - 1]
        self.shy_r, self.spy_r = np.nan_to_num(self.shy_r), np.nan_to_num(self.spy_r)
        self._cache = {}

    def head(self, n):
        return Panel(self.days[:n], self.syms, {k: getattr(self, k)[:n] for k in self.ARR},
                     {k: v[:n] for k, v in self.aux.items()}, self.cal)

    def i(self, date, side="left"):
        return int(self.days.searchsorted(pd.Timestamp(date), side=side))


def load_csv(cache, sym):
    p = os.path.join(cache, fname(sym))
    if not os.path.exists(p):
        return None
    df = pd.read_csv(p, index_col=0, parse_dates=True)
    return df[~df.index.duplicated(keep="last")] if len(df) else None


def build_panel(cache, syms):
    splits = json.load(open(os.path.join(cache, "splits.json")))
    spy = load_csv(cache, "SPY")
    days = spy.index[(spy.index >= DATA_START) & (spy.index <= OOS_END)]
    cols, arrs = [], {k: [] for k in Panel.ARR}
    for s in syms:
        d = load_csv(cache, s)
        if d is None or len(d) < 60:
            continue
        d = d.reindex(days)
        if d["close"].notna().sum() < 60:
            continue
        cols.append(s)
        arrs["O"].append(d["open"].values)
        arrs["H"].append(d["high"].values)
        arrs["L"].append(d["low"].values)
        arrs["C"].append(d["close"].values)
        arrs["V"].append(d["volume"].values)
        arrs["K"].append((d["adjclose"] / d["close"]).values)
        sf = np.ones(len(days))
        for sp in splits.get(s) or []:
            sf[days < pd.Timestamp(sp["date"])] *= sp["ratio"]
        arrs["SF"].append(sf)
    arrs = {k: np.column_stack(v).astype(float) for k, v in arrs.items()}
    aux = {"spy_c": spy["close"].reindex(days).values, "spy_tr": spy["adjclose"].reindex(days).ffill().values}
    shy = load_csv(cache, "SHY")
    aux["shy_tr"] = shy["adjclose"].reindex(days).ffill().values
    vix = load_csv(cache, "^VIX")
    aux["vix"] = vix["close"].reindex(days).ffill().values if vix is not None else np.full(len(days), np.nan)
    qqq = load_csv(cache, "QQQ")
    aux["qqq_c"] = qqq["close"].reindex(days).ffill().values
    return Panel(days, cols, arrs, aux)


# ------------------------------------------------------------------------------------------------------------------
# indicators (causal: rolling / recursive on rows <= t; "_prev" = as of t-1)
def _df(a):
    return pd.DataFrame(a)


def rsi_df(c, n):
    d = c.diff()
    up, dn = d.clip(lower=0), (-d).clip(lower=0)
    au = up.ewm(alpha=1 / n, adjust=False, min_periods=n).mean()
    ad = dn.ewm(alpha=1 / n, adjust=False, min_periods=n).mean()
    r = 100 - 100 / (1 + au / ad.replace(0, np.nan))
    return r.where(ad > 0, 100.0).where(c.notna())


def base_ind(P):
    if "base" in P._cache:
        return P._cache["base"]
    raw = _df(P.C)
    mask = raw.notna()
    C = raw.ffill(limit=5)
    H, L, O = _df(P.H).ffill(limit=5), _df(P.L).ffill(limit=5), _df(P.O)
    V = _df(P.V).fillna(0.0).where(C.notna())  # (no volume where there is no price yet: pre-listing rows stay empty)
    pc = C.shift().values
    tr = pd.DataFrame(np.fmax(np.fmax((H - L).values, np.abs(H.values - pc)), np.abs(L.values - pc)))
    atr = tr.ewm(alpha=1 / 14, adjust=False, min_periods=14).mean()
    I = {"C": C, "mask": mask,
         "rsi2": rsi_df(C, 2), "atrp": atr / C, "ret1": C / C.shift(1) - 1, "ret3": C / C.shift(3) - 1,
         "gap": O / raw.shift(1) - 1, "vsma20_prev": V.rolling(20).mean().shift(1),
         "adv20_prev": (C * V).rolling(20).mean().shift(1), "px_prev": (C * _df(P.SF)).shift(1),
         "hprev": H.shift(1)}
    P._cache["base"] = I
    return I


def sma(P, n):
    key = f"sma{n}"
    if key not in P._cache:
        P._cache[key] = base_ind(P)["C"].rolling(int(n)).mean()
    return P._cache[key]


def ema(P, n):
    key = f"ema{n}"
    if key not in P._cache:
        P._cache[key] = base_ind(P)["C"].ewm(span=int(n), adjust=False, min_periods=int(n)).mean()
    return P._cache[key]


def aux_sma(x, n):
    return pd.Series(x).rolling(int(n)).mean().values


def member_mask(P, syms):
    m = np.zeros(len(P.syms), bool)
    for s in syms:
        if s in P.col:
            m[P.col[s]] = True
    return m


def liq_mask(P, I, adv_min, px_min, use_adv=True):
    ok = I["px_prev"].values >= px_min
    if use_adv:
        ok &= I["adv20_prev"].values >= adv_min
    return ok


# ------------------------------------------------------------------------------------------------------------------
# family signals: each returns (entry bool [days x syms], score [lower = first], exit bool, struct stop or None)
def a1_signals(P, cfg, members, etf=False):
    I = base_ind(P)
    C = I["C"]
    trend = (C > sma(P, cfg["sma_trend"])).values
    V = _df(P.V).values
    excl = (I["gap"].values <= -cfg["gap_excl"]) | (
        (I["ret1"].values <= -cfg["crash_ret"]) & (V >= cfg["crash_vol"] * I["vsma20_prev"].values))
    over = (I["rsi2"].values < cfg["rsi_thr"]) | (I["ret3"].values <= -cfg["atr_mult"] * I["atrp"].values)
    sig = trend & ~excl & over & liq_mask(P, I, cfg["adv_min"], cfg["px_min"], use_adv=not etf) & members[None, :]
    sig &= I["mask"].values
    if cfg["regime"]:
        spy = P.aux["spy_c"]
        ok = (spy >= aux_sma(spy, 200)) & ~(P.aux["vix"] > cfg["vix_thr"])
        sig &= ok[:, None]
    if cfg["rank"] == "rsi2":
        score = I["rsi2"].values
    else:
        score = I["ret3"].values / I["atrp"].values
    ex = ((C.values > I["hprev"].values) | (C.values > sma(P, cfg["sma_exit"]).values)) & I["mask"].values
    return sig, np.nan_to_num(score, nan=1e9), ex, None


def a2_signals(P, cfg, members):
    I = base_ind(P)
    C, O, H, L = I["C"].values, P.O, P.H, P.L
    V = _df(P.V).values
    rng = np.maximum(H - L, 1e-6)
    relv = V / I["vsma20_prev"].values
    sig = (I["gap"].values >= cfg["g"]) & (relv >= cfg["v"]) & (C > O) & ((C - L) / rng >= cfg["close_loc"])
    sig &= liq_mask(P, I, cfg["adv_min"], cfg["px_min"]) & members[None, :] & I["mask"].values
    if cfg["regime"] == "spy_sma":
        spy = P.aux["spy_c"]
        ok = spy > aux_sma(spy, cfg["regime_sma"])
    else:
        q = P.aux["qqq_c"]
        ok = q > aux_sma(q, 50)
    sig &= ok[:, None]
    score = np.nan_to_num(-relv, nan=1e9)
    if cfg["exit"] == "ema10":
        ex = (C < ema(P, cfg["ema_len"]).values) & I["mask"].values
    else:
        ex = None
    return sig, score, ex, L


def month_days(P):
    """For each panel day: its position from the end of its month (1 = last trading day) and from the start (1 =
    first), from the exchange calendar (P.cal), which is known in advance."""
    cal = P.cal
    s = pd.Series(np.arange(len(cal)), index=cal)
    per = cal.to_period("M")
    from_start = s.groupby(per).cumcount().values + 1
    from_end = s.groupby(per).cumcount(ascending=False).values + 1
    last_month = per[-1]
    from_end = np.where(per == last_month, 99, from_end)  # (the calendar's last month may be incomplete)
    pos = cal.get_indexer(P.days)
    return from_end[pos], from_start[pos]


def a3_signals(P, cfg):
    j = P.col[cfg["sym"]]
    fe, fs = month_days(P)
    sig = np.zeros(P.C.shape, bool)
    sig[:, j] = fe == cfg["entry_off"]
    if cfg["trend"]:
        spy = P.aux["spy_c"]
        sig[:, j] &= spy > aux_sma(spy, cfg["trend_sma"])
    ex = np.zeros(P.C.shape, bool)
    ex[:, j] = fs == cfg["exit_day"]
    sig &= np.isfinite(P.C)
    return sig, np.zeros(P.C.shape), ex, None


# ------------------------------------------------------------------------------------------------------------------
# costs and the engine
def order_cost(sh_u, px_u, sell, mult=1.0):
    """One order: IBKR tiered on unadjusted shares sh_u at unadjusted price px_u; sells add SEC + FINRA TAF."""
    if sh_u <= 0:
        return 0.0
    v = sh_u * px_u
    c = min(max(COMM_MIN, COMM_PER_SH * sh_u), COMM_MAX_PCT * v)
    if sell:
        c += SEC_PER_USD * v + min(TAF_PER_SH * sh_u, TAF_MAX)
    return c * mult


def simulate(P, sig, score, ex, struct, ecfg, start=BT_START, end=OOS_END):
    """The portfolio. Signals are read at day i's close. MOC: fills at Close[i] +/- slippage. NXO: fills at Open[i+1]
    +/- slippage. Exit rules (ex) and time stops are read at the close (MOC: sell at that close; NXO: at the next open).
    Stops (catastrophe / structural) are resting orders: Low <= stop fills at min(Open, stop). Each new position is
    equity/slots (equity valued at the decision), bought as an integer number of REAL shares, never more than the cash:
    gross <= 1.0x and cash >= 0 by construction (checked). Cash earns SHY's daily total return."""
    timing, slots = ecfg["timing"], ecfg["slots"]
    cm = ecfg.get("cost_mult", 1.0)
    slip = ecfg["slip_bps"] * cm / 1e4
    ts, mh, cat, cap = ecfg.get("time_stop"), ecfg.get("max_hold"), ecfg.get("cat_stop"), ecfg.get("stop_cap")
    i0, i1 = P.i(start), P.i(end, "right")
    O, H, L, C, K, SF = P.O, P.H, P.L, P.C, P.K, P.SF
    cash = CAPITAL
    pos, trades = {}, []
    pend_in, pend_out = [], {}
    eq, cash_s, inv_s = np.empty(i1 - i0), np.empty(i1 - i0), np.empty(i1 - i0)

    def mark(p, i, j):
        """(price, K) for valuing position p at day i: that close, else the last close seen, else the entry fill."""
        last = i if np.isfinite(C[i, j]) else p["last"]
        if np.isfinite(C[last, j]) and np.isfinite(K[last, j]):
            return C[last, j], K[last, j], last
        return p["entry"], p["k_e"], p["i_e"]

    def value(i):
        v = 0.0
        for j, p in pos.items():
            px, k, _ = mark(p, i, j)
            v += p["sh"] * px * k / p["k_e"]
        return v

    def buy(j, i, raw, alloc, si, how):
        nonlocal cash
        fill = raw * (1 + slip)
        st = None
        if cap is not None:  # structural stop (the event day's low), never further than `cap` below the fill
            low = struct[si, j] if struct is not None and np.isfinite(struct[si, j]) else -np.inf
            st = max(low, fill * (1 - cap))
        elif cat is not None:  # catastrophe stop
            st = fill * (1 - cat)
        if st is not None and how == "open" and raw <= st:
            return  # (the open is already through the stop: no entry)
        if not (np.isfinite(K[i, j]) and np.isfinite(SF[i, j])):
            return
        sf = SF[i, j]
        px_u = fill * sf
        sh_u = math.floor(min(alloc, cash) / px_u)
        while sh_u > 0 and sh_u * px_u + order_cost(sh_u, px_u, False, cm) > cash:
            sh_u -= 1
        if sh_u <= 0:
            return
        c_in = order_cost(sh_u, px_u, False, cm)
        cash -= sh_u * px_u + c_in
        pos[j] = dict(sh=sh_u * sf, sh_u=sh_u, entry=fill, entry_raw=raw, k_e=K[i, j], sf_e=sf, i_e=i, i_sig=si,
                      n=0, stop=st, c_in=c_in, alloc=alloc, how=how, last=i)

    def sell(j, i, raw, how, why):
        nonlocal cash
        p = pos.pop(j)
        fill = raw * (1 - slip)
        sf = SF[i, j]
        sh_u = p["sh"] / sf
        gross = p["sh"] * fill * K[i, j] / p["k_e"]
        c_out = order_cost(sh_u, fill * sf, True, cm)
        cash += gross - c_out
        basis = p["sh"] * p["entry"] + p["c_in"]
        trades.append(dict(symbol=P.syms[j], signal_day=P.days[p["i_sig"]].date(), entry_day=P.days[p["i_e"]].date(),
                           entry_how=p["how"], entry_raw=p["entry_raw"], entry_fill=p["entry"], shares_adj=p["sh"],
                           shares_unadj_entry=p["sh_u"], sf_entry=p["sf_e"], k_entry=p["k_e"], comm_in=p["c_in"],
                           alloc=p["alloc"], exit_day=P.days[i].date(), exit_how=how, exit_raw=raw, exit_fill=fill,
                           shares_unadj_exit=sh_u, sf_exit=sf, k_exit=K[i, j], comm_out=c_out, gross_exit=gross,
                           cost_basis=basis, pnl=gross - c_out - basis, ret=(gross - c_out) / basis - 1,
                           days_held=i - p["i_e"], reason=why, stop=p["stop"]))

    for i in range(i0, i1):
        if i > i0:
            cash *= 1 + P.shy_r[i]
        # open: exits decided at the previous close, then entries
        for j in list(pend_out):
            if j in pos and np.isfinite(O[i, j]):
                sell(j, i, O[i, j], "open", pend_out.pop(j))
            elif j not in pos:
                pend_out.pop(j)
        if pend_in:
            eq_open = cash + value(i - 1)
            for j, si in pend_in:
                if len(pos) >= slots:
                    break
                if j in pos or not np.isfinite(O[i, j]):
                    continue
                buy(j, i, O[i, j], eq_open / slots, si, "open")
            pend_in = []
        # intraday: resting stops
        done = set()  # (symbols sold today are not bought back the same day)
        for j in list(pos):
            p = pos[j]
            if p["stop"] is None or not np.isfinite(L[i, j]) or (p["how"] == "close" and p["i_e"] == i):
                continue
            if L[i, j] <= p["stop"]:
                sell(j, i, min(O[i, j], p["stop"]) if np.isfinite(O[i, j]) else p["stop"], "stop", "stop")
                pend_out.pop(j, None)
                done.add(j)
        # close: exit rules, then new entries
        for j in list(pos):
            p = pos[j]
            if not np.isfinite(C[i, j]):
                if i > P.last_valid[j]:  # (the symbol's data ended: sold at its last close)
                    px, _, last = mark(p, i, j)
                    sell(j, last, px, "close", "data_end")
                    pend_out.pop(j, None)
                continue
            p["last"] = i
            if p["how"] == "close" and p["i_e"] == i:
                continue
            p["n"] += 1
            why = None
            if ex is not None and ex[i, j]:
                why = "rule"
            elif ts and p["n"] >= ts:
                why = "time"
            elif mh and p["n"] >= mh:
                why = "max_hold"
            if why and j not in pend_out:
                if timing == "MOC":
                    sell(j, i, C[i, j], "close", why)
                    done.add(j)
                else:
                    pend_out[j] = why
        free = slots - len(pos) + (len(pend_out) if timing == "NXO" else 0)
        if free > 0:
            cand = np.flatnonzero(sig[i])
            if len(cand):
                cand = [int(c) for c in cand[np.lexsort((cand, score[i, cand]))] if c not in pos and c not in done]
                chosen = cand[:free]
                if timing == "MOC":
                    eq_close = cash + value(i)
                    for j in chosen:
                        if len(pos) >= slots:
                            break
                        if np.isfinite(C[i, j]):
                            buy(j, i, C[i, j], eq_close / slots, i, "close")
                else:
                    pend_in = [(j, i) for j in chosen]
        v = value(i)
        eq[i - i0], cash_s[i - i0], inv_s[i - i0] = cash + v, cash, v
    E = pd.DataFrame({"equity": eq, "cash": cash_s, "invested": inv_s}, index=P.days[i0:i1])
    T = pd.DataFrame(trades)
    return E, T


# ------------------------------------------------------------------------------------------------------------------
# statistics
def seg(x, a, b):
    return x[(x.index >= pd.Timestamp(a)) & (x.index <= pd.Timestamp(b))]


def perf(r, rf):
    r = r.dropna()
    n = len(r)
    if n < 20:
        return {"cagr": np.nan, "sharpe": np.nan, "vol": np.nan, "max_dd": np.nan, "days": n}
    g = (1 + r).cumprod()
    ex = r - rf.reindex(r.index).fillna(0)
    sd = ex.std(ddof=1)
    return {"cagr": float(g.iloc[-1] ** (252 / n) - 1), "sharpe": float(ex.mean() / sd * math.sqrt(252)) if sd > 0 else np.nan,
            "vol": float(r.std(ddof=1) * math.sqrt(252)), "max_dd": float((g / g.cummax() - 1).min()), "days": n}


def nw_alpha(r, b, rf, lags=5):
    """OLS of daily excess returns on the benchmark's daily excess returns; Newey-West (Bartlett, `lags`) t of the
    intercept. Returns (alpha annualised, beta, t)."""
    rf = rf.reindex(r.index).fillna(0)
    y = (r - rf).values
    x = (b.reindex(r.index).fillna(0) - rf).values
    X = np.column_stack([np.ones(len(x)), x])
    beta, *_ = np.linalg.lstsq(X, y, rcond=None)
    u = y - X @ beta
    Xu = X * u[:, None]
    S = Xu.T @ Xu
    for l in range(1, lags + 1):
        w = 1 - l / (lags + 1)
        G = Xu[l:].T @ Xu[:-l]
        S += w * (G + G.T)
    XtXi = np.linalg.inv(X.T @ X)
    V = XtXi @ S @ XtXi
    t = beta[0] / math.sqrt(V[0, 0]) if V[0, 0] > 0 else np.nan
    return float(beta[0] * 252), float(beta[1]), float(t)


def bench_returns(P, w):
    idx = P.days
    return pd.Series(w * P.spy_r + (1 - w) * P.shy_r, index=idx)


def match_weight(P, r_oos):
    """The static daily-rebalanced SPY/SHY weight whose OOS annualised vol equals the strategy's (cap 100% SPY)."""
    target = r_oos.std(ddof=1)
    spy, shy = pd.Series(P.spy_r, index=P.days).reindex(r_oos.index), pd.Series(P.shy_r, index=P.days).reindex(r_oos.index)
    f = lambda w: (w * spy + (1 - w) * shy).std(ddof=1)
    if f(1.0) <= target:
        return 1.0
    lo, hi = 0.0, 1.0
    for _ in range(50):
        mid = (lo + hi) / 2
        lo, hi = (mid, hi) if f(mid) < target else (lo, mid)
    return (lo + hi) / 2


def evaluate(P, r, w=None, a=OOS_START, b=OOS_END):
    """Strategy daily returns r (full) vs the risk-matched SPY/SHY blend on [a, b]."""
    rf = pd.Series(P.shy_r, index=P.days)
    ro = seg(r, a, b)
    if w is None:
        w = match_weight(P, ro)
    br = bench_returns(P, w)
    bo = seg(br, a, b)
    m, bm = perf(ro, rf), perf(bo, rf)
    al, be, t = nw_alpha(ro, bo, rf)
    return {**m, "bench_w_spy": w, "bench_cagr": bm["cagr"], "bench_sharpe": bm["sharpe"], "bench_vol": bm["vol"],
            "bench_max_dd": bm["max_dd"], "excess_cagr": m["cagr"] - bm["cagr"], "alpha_ann": al, "beta": be, "alpha_t": t}


def trade_stats(T, a, b):
    if T is None or not len(T):
        return {"trades": 0, "win_rate": np.nan, "avg_ret": np.nan}
    x = T[(pd.to_datetime(T["entry_day"]) >= pd.Timestamp(a)) & (pd.to_datetime(T["entry_day"]) <= pd.Timestamp(b))]
    return {"trades": int(len(x)), "win_rate": float((x["pnl"] > 0).mean()) if len(x) else np.nan,
            "avg_ret": float(x["ret"].mean()) if len(x) else np.nan}


def daily_ret(E):
    return E["equity"].pct_change().fillna(E["equity"].iloc[0] / CAPITAL - 1)


def mc_stress(P, E, T, haircut, draws=MC_DRAWS, seed=MC_SEED):
    """-haircut/yr on every daily return, plus -40% crash shocks on 1% of the OOS entries (random, fixed seed): the
    shocked position loses 40% of its exit value on its exit day (applied as an equity factor from that day on)."""
    r = daily_ret(E)
    eqv = E["equity"]
    out = []
    rng = np.random.default_rng(seed)
    To = T[pd.to_datetime(T["entry_day"]) >= pd.Timestamp(OOS_START)] if len(T) else T
    n = len(To)
    m = max(1, int(round(MC_SHARE * n))) if n else 0
    xd = pd.to_datetime(To["exit_day"]).values if n else None
    for _ in range(draws):
        rr = r.copy()
        if m:
            pick = rng.choice(n, size=m, replace=False)
            for k in pick:
                d = pd.Timestamp(xd[k])
                loss = MC_SHOCK * To["gross_exit"].iloc[k]
                rr.loc[d] = (1 + rr.loc[d]) * max(0.0, 1 - loss / eqv.loc[d]) - 1
        rr = rr - haircut / 252
        ev = evaluate(P, rr)
        out.append(ev)
    D = pd.DataFrame(out)
    return D, m, n


# ------------------------------------------------------------------------------------------------------------------
# families: config -> (signals, engine config)
def merged(fam, cfg):
    return {**{"A1": A1_FIXED, "A2": A2_FIXED, "A3": A3_FIXED}[fam], **cfg}


def cfg_key(fam, cfg):
    if fam == "A1":
        return f"K{cfg['K']}|{cfg['timing']}|regime_{'on' if cfg['regime'] else 'off'}|ts{cfg['time_stop']}"
    if fam == "A2":
        return f"g{cfg['g']:.2f}|v{cfg['v']}|{cfg['exit']}|{cfg['timing']}"
    return f"T-{cfg['entry_off']}|trend_{'on' if cfg['trend'] else 'off'}|{cfg['sym']}"


def build(fam, P, c, members=None, etf=False, cost_mult=1.0):
    if fam == "A1":
        s = a1_signals(P, c, members, etf)
        e = dict(timing=c["timing"], slots=int(c["K"]), time_stop=int(c["time_stop"]), cat_stop=c["cat_stop"],
                 max_hold=c["max_hold"], slip_bps=SLIP_BPS, cost_mult=cost_mult)
    elif fam == "A2":
        s = a2_signals(P, c, members)
        hold = c["hold"] if c["hold"] is not None else {"h10": 10, "h20": 20}.get(c["exit"])
        e = dict(timing=c["timing"], slots=int(c["slots"]), time_stop=int(round(hold)) if hold else None,
                 max_hold=c["max_hold_ema"] if c["exit"] == "ema10" else None, stop_cap=c["stop_cap"],
                 slip_bps=SLIP_BPS_A2, cost_mult=cost_mult)
    else:
        s = a3_signals(P, c)
        e = dict(timing="MOC", slots=1, time_stop=None, max_hold=40, slip_bps=SLIP_BPS, cost_mult=cost_mult)
    return s, e


def run_cfg(fam, P, c, members=None, etf=False, cost_mult=1.0, start=BT_START, end=OOS_END):
    (sig, score, ex, struct), e = build(fam, P, c, members, etf, cost_mult)
    return simulate(P, sig, score, ex, struct, e, start, end)


def perturb(fam, base, p):
    """+-20% of a numeric parameter; integers round to the nearest whole value, at least one step away."""
    v = base[p]
    if p == "hold":
        v = {"h10": 10, "h20": 20}.get(base["exit"])
        if v is None:
            return []
    if v is None or isinstance(v, bool):
        return []
    out = []
    is_int = p in ("sma_trend", "sma_exit", "time_stop", "K", "slots", "ema_len", "regime_sma", "exit_day",
                   "entry_off", "hold", "trend_sma")
    for f in (0.8, 1.2):
        nv = v * f
        if is_int:
            nv = int(round(nv))
            if nv == v:
                nv = v - 1 if f < 1 else v + 1
            if nv < 1:
                continue
        out.append((f, nv))
    return out


def relevant(fam, cfg, p):
    if fam == "A1" and p == "vix_thr" and not cfg["regime"]:
        return False
    if fam == "A2" and p == "ema_len" and cfg["exit"] != "ema10":
        return False
    if fam == "A2" and p == "hold" and cfg["exit"] == "ema10":
        return False
    if fam == "A3" and p == "trend_sma" and not cfg["trend"]:
        return False
    return True


# ------------------------------------------------------------------------------------------------------------------
# hand check: an independent recomputation from the raw cache files (not the panel, not the engine)
def handcheck_trade(cache, t, slip_bps, cost_mult=1.0, stop_rule=None):
    raw = pd.read_csv(os.path.join(cache, fname(t["symbol"])), index_col=0, parse_dates=True)
    spl = json.load(open(os.path.join(cache, "splits.json"))).get(t["symbol"], [])
    sfac = lambda d: float(np.prod([s["ratio"] for s in spl if pd.Timestamp(s["date"]) > pd.Timestamp(d)] or [1.0]))
    ed, xd = pd.Timestamp(t["entry_day"]), pd.Timestamp(t["exit_day"])
    s = slip_bps * cost_mult / 1e4
    e_raw = raw.loc[ed, "open" if t["entry_how"] == "open" else "close"]
    e_fill = e_raw * (1 + s)
    sf_e, sf_x = sfac(ed), sfac(xd)
    e_unadj = e_fill * sf_e
    # shares: the engine's allocation (equity/slots at the decision, a portfolio quantity) is the one input taken from
    # the engine; the real share count follows from it here.
    sh_real = math.floor(t["alloc"] / e_unadj)
    if sh_real != t["shares_unadj_entry"]:  # (the engine trims the count when cash binds: reported, not hidden)
        sh_real_note = f"alloc gives {sh_real}, engine bought {t['shares_unadj_entry']} (cash-bound)"
        sh_real = int(t["shares_unadj_entry"])
    else:
        sh_real_note = "alloc / unadjusted fill, floored"
    comm = lambda n, px: min(max(0.35, 0.0035 * n), 0.01 * n * px)
    c_in = comm(sh_real, e_unadj) * cost_mult
    sh_adj = sh_real * sf_e
    # the stop level, recomputed: A1 catastrophe stop = fill x (1 - cat); A2 = max(signal-day low, fill x (1 - cap))
    stop = np.nan
    if stop_rule and stop_rule[0] == "cat" and stop_rule[1]:
        stop = e_fill * (1 - stop_rule[1])
    elif stop_rule and stop_rule[0] == "cap":
        stop = max(raw.loc[pd.Timestamp(t["signal_day"]), "low"], e_fill * (1 - stop_rule[1]))
    if t["exit_how"] == "stop":
        x_raw = min(raw.loc[xd, "open"], stop)
    else:
        x_raw = raw.loc[xd, "open" if t["exit_how"] == "open" else "close"]
    x_fill = x_raw * (1 - s)
    k_e = raw.loc[ed, "adjclose"] / raw.loc[ed, "close"]
    k_x = raw.loc[xd, "adjclose"] / raw.loc[xd, "close"]
    sh_x = sh_adj / sf_x
    px_x = x_fill * sf_x
    c_out = (comm(sh_x, px_x) + 27.80e-6 * sh_x * px_x + min(0.000166 * sh_x, 8.30)) * cost_mult
    gross = sh_adj * x_fill * k_x / k_e
    basis = sh_adj * e_fill + c_in
    pnl = gross - c_out - basis
    return dict(symbol=t["symbol"], entry_day=str(ed.date()), exit_day=str(xd.date()), entry_raw=e_raw, entry_fill=e_fill, stop=stop,
                sf_entry=sf_e, real_shares=sh_real, shares_note=sh_real_note, comm_in=c_in, exit_raw=x_raw, exit_fill=x_fill,
                sf_exit=sf_x, real_shares_exit=sh_x, k_entry=k_e, k_exit=k_x, comm_out=c_out, gross_exit=gross,
                cost_basis=basis, pnl=pnl, buggy_comm_in_adjusted_shares=min(max(0.35, 0.0035 * sh_adj), 0.01 * sh_adj * e_fill) * cost_mult,
                price_only_gross=sh_adj * x_fill)


def write_handcheck(cache, T, slip, path, fam, stop_rule=None):
    if not len(T):
        open(path, "w").write(f"# {fam} hand check\n\nNo trades.\n")
        return True
    T = T.copy()
    T["_split"] = (T["sf_entry"] != 1.0) | (T["sf_exit"] != T["sf_entry"])
    T["_div"] = (T["k_exit"] / T["k_entry"]) > 1.00001
    picks = []
    for cond in (T["_split"] & T["_div"], T["_split"], T["_div"], T["reason"] == "stop", T["reason"] == "time",
                 T["reason"] == "rule", T["pnl"] < 0, T["pnl"] > 0):
        for ix in T.index[cond]:
            if ix not in picks:
                picks.append(ix)
                break
        if len(picks) >= 5:
            break
    for ix in T.index:
        if len(picks) >= 5:
            break
        if ix not in picks:
            picks.append(ix)
    lines = [f"# {fam}: five trades recomputed to the cent", "",
             "An independent function (`handcheck_trade`) re-reads the raw cached Yahoo file and splits.json for each "
             "trade and recomputes every number; the only engine input it takes is the allocation (equity/slots at the "
             "decision, a whole-portfolio quantity). Unadjusted price = split-adjusted price x split factor (product of "
             "the split ratios after the trade date); real shares = adjusted shares / split factor; commission "
             "$0.0035/share, min $0.35, max 1% of value, on REAL shares; sells add SEC $27.80/M and FINRA TAF "
             "$0.000166/share (max $8.30); slippage " f"{slip:g} bps/side; exit value on total-return prices: adjusted "
             "shares x exit fill x K_exit / K_entry, K = adjclose/close.", ""]
    ok_all = True
    for ix in picks:
        t = T.loc[ix]
        h = handcheck_trade(cache, t, slip, stop_rule=stop_rule)
        lines.append(f"## {t['symbol']} {t['entry_day']} -> {t['exit_day']} ({t['entry_how']} in, {t['exit_how']} out, {t['reason']})")
        lines.append("")
        lines.append("| item | hand | engine | diff |")
        lines.append("|---|---:|---:|---:|")
        for name, hv, evv in (("entry raw price (adj)", h["entry_raw"], t["entry_raw"]), ("entry fill (adj)", h["entry_fill"], t["entry_fill"]),
                              ("split factor at entry", h["sf_entry"], t["sf_entry"]), ("real shares bought", h["real_shares"], t["shares_unadj_entry"]),
                              ("stop level (adj)", h["stop"], t["stop"] if pd.notna(t["stop"]) else np.nan),
                              ("commission in (real shares)", h["comm_in"], t["comm_in"]), ("exit raw price (adj)", h["exit_raw"], t["exit_raw"]),
                              ("exit fill (adj)", h["exit_fill"], t["exit_fill"]), ("split factor at exit", h["sf_exit"], t["sf_exit"]),
                              ("real shares sold", h["real_shares_exit"], t["shares_unadj_exit"]), ("K entry", h["k_entry"], t["k_entry"]),
                              ("K exit", h["k_exit"], t["k_exit"]), ("commission+SEC+TAF out", h["comm_out"], t["comm_out"]),
                              ("exit value (total return)", h["gross_exit"], t["gross_exit"]), ("cost basis", h["cost_basis"], t["cost_basis"]),
                              ("P&L", h["pnl"], t["pnl"])):
            if not (np.isfinite(hv) or np.isfinite(evv)):
                continue
            lines.append(f"| {name} | {hv:.6f} | {evv:.6f} | {hv - evv:+.6f} |")
        d = max(abs(h["pnl"] - t["pnl"]), abs(h["comm_in"] - t["comm_in"]), abs(h["comm_out"] - t["comm_out"]),
                abs(h["gross_exit"] - t["gross_exit"]), abs(h["entry_fill"] - t["entry_fill"]) * h["real_shares"] * h["sf_entry"],
                abs(h["real_shares"] - t["shares_unadj_entry"]))
        if np.isfinite(h["stop"]) or pd.notna(t["stop"]):
            d = max(d, abs(h["stop"] - t["stop"]) * h["real_shares"] * h["sf_entry"]) if np.isfinite(h["stop"]) and pd.notna(t["stop"]) else 1.0
        ok = d < 0.005
        ok_all &= ok
        lines += ["", f"Shares: {h['shares_note']}. Commission the audited bug would have charged on adjusted shares: "
                  f"${h['buggy_comm_in_adjusted_shares']:.2f} (vs ${h['comm_in']:.2f}). Dividends earned in the hold: "
                  f"${h['gross_exit'] - h['price_only_gross']:.2f}. Largest money difference ${d:.6f}: "
                  f"{'MATCH to the cent' if ok else 'MISMATCH'}.", ""]
    lines.append(f"**Verdict: {'all five match to the cent' if ok_all else 'MISMATCH found'}.**")
    open(path, "w").write("\n".join(lines) + "\n")
    return ok_all


# ------------------------------------------------------------------------------------------------------------------
# causality on the real panel: prefix (truncation) equality of signals and of the engine's equity
def causality_real(fam, P, c, members=None, etf=False):
    lines = [f"{fam} causality (real data), config {cfg_key(fam, c)}",
             "For each date t: the panel is truncated at t (rows <= t only) and the signals, ranks, exit rules and the "
             "engine's equity are recomputed; all must equal the full-data values on every day <= t."]
    (sig, score, ex, struct), e = build(fam, P, c, members, etf)
    E, _ = simulate(P, sig, score, ex, struct, e)
    ok_all = True
    for d in CAUSAL_DATES:
        n = P.i(d, "right")
        Q = P.head(n)
        (s2, sc2, ex2, st2), e2 = build(fam, Q, c, members, etf)
        ok = np.array_equal(sig[:n], s2)
        ok &= np.allclose(np.where(sig[:n], score[:n], 0), np.where(s2, sc2, 0), equal_nan=True)
        if ex is not None:
            ok &= np.array_equal(ex[:n], ex2)
        if pd.Timestamp(d) >= pd.Timestamp(BT_START):
            E2, _ = simulate(Q, s2, sc2, ex2, st2, e2, BT_START, d)
            ok &= np.allclose(E2["equity"].values, E["equity"].values[:len(E2)], rtol=0, atol=1e-6)
        ok_all &= bool(ok)
        lines.append(f"  t={d}: signals/ranks/exits/equity identical on all days <= t: {'PASS' if ok else 'FAIL'}")
    # future perturbation: scramble every bar after t; nothing at or before t may change
    n = P.i("2022-06-16", "right")
    rng = np.random.default_rng(7)
    arrs = {k: getattr(P, k).copy() for k in Panel.ARR}
    for k in ("O", "H", "L", "C", "V"):
        arrs[k][n:] *= rng.uniform(0.5, 1.5, size=arrs[k][n:].shape)
    Q = Panel(P.days, P.syms, arrs, {k: v.copy() for k, v in P.aux.items()}, P.cal)
    Q.aux["spy_c"][n:] *= 0.5
    Q.aux["vix"][n:] *= 3
    (s3, sc3, ex3, st3), _ = build(fam, Q, c, members, etf)
    ok = np.array_equal(sig[:n], s3[:n]) and (ex is None or np.array_equal(ex[:n], ex3[:n]))
    ok_all &= bool(ok)
    lines.append(f"  future perturbation after 2022-06-16 (prices x U(0.5,1.5), SPY/2, VIX x3): earlier signals unchanged: "
                 f"{'PASS' if ok else 'FAIL'}")
    lines.append(f"VERDICT: {'PASS' if ok_all else 'FAIL'}")
    return ok_all, "\n".join(lines) + "\n"


# ------------------------------------------------------------------------------------------------------------------
# the family study
def jsonable(x):
    if isinstance(x, dict):
        return {str(k): jsonable(v) for k, v in x.items()}
    if isinstance(x, (list, tuple)):
        return [jsonable(v) for v in x]
    if isinstance(x, (np.floating, float)):
        return None if not np.isfinite(x) else float(x)
    if isinstance(x, (np.integer,)):
        return int(x)
    if isinstance(x, np.bool_):
        return bool(x)
    return x


def study(fam, P, cache, out, unis):
    os.makedirs(out, exist_ok=True)
    t0 = time.time()
    grid = {"A1": A1_GRID, "A2": A2_GRID, "A3": A3_GRID}[fam]
    sel_uni = {"A1": "sp500_liquid", "A2": "large_mid_liquid", "A3": None}[fam]
    members = member_mask(P, unis[sel_uni]) if sel_uni else None
    slip = SLIP_BPS_A2 if fam == "A2" else SLIP_BPS
    rows, runs = [], {}
    min_cash = np.inf
    max_gross = 0.0
    for c0 in grid:
        c = merged(fam, c0)
        E, T = run_cfg(fam, P, c, members)
        min_cash = min(min_cash, E["cash"].min())
        max_gross = max(max_gross, (E["invested"] / E["equity"]).max())
        r = daily_ret(E)
        k = cfg_key(fam, c)
        is_m = evaluate(P, r, a=BT_START, b=IS_END)
        oo = evaluate(P, r)
        rows.append({"key": k, **c0, **{f"IS_{a}": v for a, v in is_m.items()}, **{f"IS_{a}": v for a, v in trade_stats(T, BT_START, IS_END).items()},
                     **{f"OOS_{a}": v for a, v in oo.items()}, **{f"OOS_{a}": v for a, v in trade_stats(T, OOS_START, OOS_END).items()}})
        runs[k] = (c, E, T)
        print(f"[{fam}] {k}: IS Sharpe {is_m['sharpe']:.2f} ({rows[-1]['IS_trades']} tr), OOS Sharpe {oo['sharpe']:.2f} "
              f"[{time.time() - t0:.0f}s]", flush=True)
    G = pd.DataFrame(rows)
    elig = G[G["IS_trades"] >= MIN_IS_TRADES[fam]]
    if not len(elig):
        elig = G
    best = elig.sort_values("IS_sharpe", ascending=False, kind="stable").iloc[0]
    skey = best["key"]
    G["selected_on_IS"] = G["key"] == skey
    G["is_eligible"] = G["IS_trades"] >= MIN_IS_TRADES[fam]
    G.to_csv(os.path.join(out, "configs.csv"), index=False)
    c, E, T = runs[skey]
    r = daily_ret(E)
    base = evaluate(P, r)
    w = base["bench_w_spy"]
    o1, o2 = evaluate(P, r, w, *OOS1), evaluate(P, r, w, *OOS2)
    evals = {}
    main_name = sel_uni or c["sym"]
    evals[main_name] = {**base, **trade_stats(T, OOS_START, OOS_END), "OOS1": o1, "OOS2": o2,
                        "IS": evaluate(P, r, a=BT_START, b=IS_END)}
    yearly = []

    def add_yearly(name, rr, wb):
        br = bench_returns(P, wb)
        for y in range(2016, 2027):
            a, b = f"{y}-01-01", f"{y}-12-31"
            x, bx = seg(rr, a, b), seg(br, a, b)
            if len(x):
                yearly.append({"series": name, "year": y, "ret": float((1 + x).prod() - 1),
                               "bench_ret": float((1 + bx).prod() - 1), "bench_w_spy": wb})
    add_yearly(main_name, r, w)
    # 2x costs on the selection universe
    E2, T2 = run_cfg(fam, P, c, members, cost_mult=2.0)
    r2 = daily_ret(E2)
    ev2 = evaluate(P, r2)
    evals[f"{main_name}_2x_costs"] = {**ev2, **trade_stats(T2, OOS_START, OOS_END)}
    add_yearly(f"{main_name}_2x_costs", r2, ev2["bench_w_spy"])
    stress_ok = None
    stress_detail = {}
    if fam == "A1":
        # the tail stress: -2%/yr haircut + MC crash shocks on 1% of OOS entries; also haircut alone; the ETF control
        rh = r - HAIRCUT_A1 / 252
        evals["sp500_tail_stress_haircut_only"] = evaluate(P, rh)
        add_yearly("sp500_tail_stress_haircut_only", rh, evals["sp500_tail_stress_haircut_only"]["bench_w_spy"])
        D, m, n = mc_stress(P, E, T, HAIRCUT_A1)
        med = D.median(numeric_only=True).to_dict()
        D["edge"] = D["sharpe"] - D["bench_sharpe"]
        evals["sp500_tail_stress"] = {**{k2: med[k2] for k2 in ("cagr", "sharpe", "vol", "max_dd", "bench_cagr", "bench_sharpe",
                                                                  "excess_cagr", "alpha_t", "bench_w_spy")},
                                      "sharpe_minus_bench_median": float(D["edge"].median()),
                                      "draws": MC_DRAWS, "seed": MC_SEED, "shocks_per_draw": m, "oos_entries": n,
                                      "share_of_draws_passing": float(((D["excess_cagr"] > 0) & (D["edge"] >= 0)).mean()),
                                      "excess_cagr_p10": float(D["excess_cagr"].quantile(0.1)),
                                      "excess_cagr_p90": float(D["excess_cagr"].quantile(0.9))}
        stress_ok = bool(evals["sp500_tail_stress"]["excess_cagr"] > 0 and D["edge"].median() >= 0)
        stress_detail = {"universe": "sp500_tail_stress", "rule": "median MC draw (haircut -2%/yr + -40% shocks on 1% of OOS "
                         "entries): excess CAGR > 0 AND Sharpe - bench Sharpe >= 0"}
        Ee, Te = run_cfg(fam, P, c, member_mask(P, unis["etf_control"]), etf=True)
        re_ = daily_ret(Ee)
        evals["etf_control"] = {**evaluate(P, re_), **trade_stats(Te, OOS_START, OOS_END)}
        add_yearly("etf_control", re_, evals["etf_control"]["bench_w_spy"])
    elif fam == "A2":
        Es, Ts = run_cfg(fam, P, c, member_mask(P, unis["stripped_binding"]))
        rs = daily_ret(Es)
        evals["stripped_binding_no_haircut"] = {**evaluate(P, rs), **trade_stats(Ts, OOS_START, OOS_END)}
        wq = evals["stripped_binding_no_haircut"]["bench_w_spy"]
        evals["stripped_binding_no_haircut"]["OOS1"] = evaluate(P, rs, wq, *OOS1)
        evals["stripped_binding_no_haircut"]["OOS2"] = evaluate(P, rs, wq, *OOS2)
        rsh = rs - HAIRCUT_A2 / 252
        evals["stripped_binding"] = {**evaluate(P, rsh), **trade_stats(Ts, OOS_START, OOS_END)}
        add_yearly("stripped_binding_haircut", rsh, evals["stripped_binding"]["bench_w_spy"])
        stress_ok = bool(evals["stripped_binding"]["excess_cagr"] > 0 and
                         evals["stripped_binding"]["sharpe"] >= evals["stripped_binding"]["bench_sharpe"])
        stress_detail = {"universe": "stripped_binding", "rule": "minus NVDA AMD PLTR TSLA, -1.5%/yr haircut: excess CAGR > 0 "
                         "AND Sharpe >= bench Sharpe"}
    # sensitivity (+-20% of each numeric parameter) and diagnostics
    sens = []
    for p in {"A1": A1_SENS, "A2": A2_SENS, "A3": A3_SENS}[fam]:
        if not relevant(fam, c, p):
            continue
        for f, nv in perturb(fam, c, p):
            c2 = {**c, p: nv}
            if fam == "A3" and p == "exit_day" and nv < 1:
                continue
            Ek, Tk = run_cfg(fam, P, c2, members)
            ev = evaluate(P, daily_ret(Ek))
            bv = ({"h10": 10, "h20": 20}.get(c["exit"]) if c["hold"] is None else c["hold"]) if p == "hold" else c[p]
            sens.append({"param": p, "base": bv, "factor": f, "value": nv,
                         "kind": "perturbation", **{k2: ev[k2] for k2 in ("cagr", "sharpe", "excess_cagr", "alpha_t", "max_dd")},
                         **trade_stats(Tk, OOS_START, OOS_END)})
    for name, ch in {"A1": A1_DIAG, "A2": A2_DIAG, "A3": []}[fam]:
        Ek, Tk = run_cfg(fam, P, {**c, **ch}, members)
        ev = evaluate(P, daily_ret(Ek))
        sens.append({"param": name, "base": None, "factor": None, "value": None, "kind": "diagnostic",
                     **{k2: ev[k2] for k2 in ("cagr", "sharpe", "excess_cagr", "alpha_t", "max_dd")}, **trade_stats(Tk, OOS_START, OOS_END)})
    S = pd.DataFrame(sens)
    S.insert(0, "base_oos_sharpe", base["sharpe"])
    S.to_csv(os.path.join(out, "sensitivity.csv"), index=False)
    pert = S[S["kind"] == "perturbation"] if len(S) else S
    no_cliff = bool(base["sharpe"] > 0 and len(pert) and (pert["sharpe"] >= 0.5 * base["sharpe"]).all())
    worst = pert.sort_values("sharpe").iloc[0].to_dict() if len(pert) else {}
    # the gate
    g = {
        "excess_cagr_ge_1pct": {"value": base["excess_cagr"], "threshold": 0.01, "pass": bool(base["excess_cagr"] >= 0.01)},
        "sharpe_ge_bench": {"value": base["sharpe"], "bench": base["bench_sharpe"], "pass": bool(base["sharpe"] >= base["bench_sharpe"])},
        "nw_alpha_t_ge_1_5": {"value": base["alpha_t"], "threshold": 1.5, "lags": 5, "pass": bool(base["alpha_t"] >= 1.5)},
        "positive_in_OOS1": {"value_excess_cagr": o1["excess_cagr"], "value_cagr": o1["cagr"],
                             "rule": "excess CAGR over the OOS-matched benchmark > 0", "pass": bool(o1["excess_cagr"] > 0)},
        "positive_in_OOS2": {"value_excess_cagr": o2["excess_cagr"], "value_cagr": o2["cagr"],
                             "rule": "excess CAGR over the OOS-matched benchmark > 0", "pass": bool(o2["excess_cagr"] > 0)},
        "survives_2x_costs": {"value_excess_cagr": ev2["excess_cagr"], "sharpe": ev2["sharpe"], "bench_sharpe": ev2["bench_sharpe"],
                              "rule": "2x commissions+fees and 2x slippage: excess CAGR > 0 AND Sharpe >= bench Sharpe",
                              "pass": bool(ev2["excess_cagr"] > 0 and ev2["sharpe"] >= ev2["bench_sharpe"])},
        "survives_stress": ({**stress_detail, "pass": stress_ok} if stress_ok is not None else
                            {"pass": True, "note": "not applicable: ETF universe, no survivorship (A3)"}),
        "no_cliff": {"rule": "base OOS Sharpe > 0 and every +-20% perturbation keeps OOS Sharpe >= 50% of base (so the same sign)",
                     "base_sharpe": base["sharpe"], "worst": {k2: worst.get(k2) for k2 in ("param", "value", "sharpe")},
                     "pass": no_cliff},
    }
    verdict = "PASS" if all(v["pass"] for v in g.values()) else "FAIL"
    # hindsight best (upper bound only, never a selection)
    hb = G.sort_values("OOS_sharpe", ascending=False).iloc[0]
    hind = {"key": hb["key"], "OOS_sharpe": hb["OOS_sharpe"], "OOS_cagr": hb["OOS_cagr"], "OOS_excess_cagr": hb["OOS_excess_cagr"],
            "OOS_bench_sharpe": hb["OOS_bench_sharpe"], "OOS_alpha_t": hb["OOS_alpha_t"], "IS_sharpe": hb["IS_sharpe"],
            "note": "best OOS Sharpe in the grid with hindsight: an upper bound, not a selectable result"}
    # outputs
    pd.DataFrame(yearly).to_csv(os.path.join(out, "yearly.csv"), index=False)
    br = bench_returns(P, w).reindex(E.index).copy()
    br.iloc[0] = 0.0
    eqc = pd.DataFrame({"equity": E["equity"], "bench_equity": CAPITAL * (1 + br).cumprod()})
    eqc.index.name = "date"
    eqc.round(2).to_csv(os.path.join(out, "equity_curves.csv"))
    pd.DataFrame({"date": r.index.date, "ret": r.values}).to_csv(os.path.join(out, "daily_returns.csv"), index=False, float_format="%.8g")
    T.to_csv(os.path.join(out, "trades.csv"), index=False, float_format="%.8g")
    rule = ("cat", c["cat_stop"]) if fam == "A1" else (("cap", c["stop_cap"]) if fam == "A2" else None)
    hc_ok = write_handcheck(cache, T, slip, os.path.join(out, "handcheck.md"), fam, rule)
    c_ok, ctext = causality_real(fam, P, c, members)
    open(os.path.join(out, "causality.txt"), "w").write(ctext)
    extra = {}
    if fam == "A3":
        extra["overnight_diagnostic"] = overnight(P, out)
    summary = {"family": fam, "generated": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
               "data": {"first_day": str(P.days[0].date()), "last_day": str(P.days[-1].date()), "symbols_in_panel": len(P.syms)},
               "splits": {"IS": [BT_START, IS_END], "OOS": [OOS_START, OOS_END], "OOS1": list(OOS1), "OOS2": list(OOS2)},
               "costs": {"commission": "IBKR tiered $0.0035/sh, min $0.35, max 1% of value, on unadjusted shares",
                         "sec_per_usd": SEC_PER_USD, "taf_per_share": TAF_PER_SH, "taf_max": TAF_MAX, "slippage_bps_per_side": slip},
               "selection_universe": main_name, "grid_size": len(G), "min_is_trades": MIN_IS_TRADES[fam],
               "fixed_params": {k2: v for k2, v in c.items() if k2 not in grid[0]},
               "grid": G[["key", "IS_sharpe", "IS_cagr", "IS_trades", "IS_max_dd", "is_eligible"]].to_dict("records"),
               "selected_config": {"key": skey, **c}, "evaluations": evals, "gate": g, "verdict": verdict,
               "hindsight_best": hind, "checks": {"min_cash_any_run": min_cash, "max_gross_any_run": max_gross,
                                                  "handcheck_to_the_cent": hc_ok, "causality_real_data": c_ok},
               **extra}
    json.dump(jsonable(summary), open(os.path.join(out, "summary.json"), "w"), indent=1, default=str)
    print(f"[{fam}] selected {skey}: OOS Sharpe {base['sharpe']:.2f} vs bench {base['bench_sharpe']:.2f}, excess "
          f"{base['excess_cagr']:+.2%}, alpha t {base['alpha_t']:.2f} -> {verdict} [{time.time() - t0:.0f}s]", flush=True)
    return summary


def overnight(P, out):
    """SPY / QQQ, 2021-2026: close->open (total return: dividends fall on the ex-date open) vs open->close, gross and
    net of 2 and 5 bps per side (two trades a day per leg)."""
    rows = []
    rf = pd.Series(P.shy_r, index=P.days)
    for s in ("SPY", "QQQ"):
        j = P.col[s]
        C, O, K = P.C[:, j], P.O[:, j], P.K[:, j]
        on = pd.Series(np.r_[np.nan, O[1:] * K[1:] / (C[:-1] * K[:-1]) - 1], index=P.days)
        intra = pd.Series(C / O - 1, index=P.days)
        for leg, x in (("overnight_close_to_open", on), ("intraday_open_to_close", intra)):
            x = seg(x, OOS_START, OOS_END).dropna()
            for f in (0.0, 2.0, 5.0):
                y = x - 2 * f / 1e4
                m = perf(y, rf * 0)
                rows.append({"symbol": s, "leg": leg, "friction_bps_per_side": f, "days": len(y), "mean_daily_bps": y.mean() * 1e4,
                             "cagr": m["cagr"], "vol": m["vol"], "sharpe_vs_zero": m["sharpe"], "max_dd": m["max_dd"],
                             "hit_rate": float((y > 0).mean())})
    D = pd.DataFrame(rows)
    D.to_csv(os.path.join(out, "overnight_diagnostic.csv"), index=False)
    return D.to_dict("records")


def run_all(cache, out_root, families, dev=False):
    upath = os.path.join(cache, "constituents.csv")
    if os.path.exists(upath):
        U = pd.read_csv(upath)
    elif dev:
        spl = json.load(open(os.path.join(cache, "splits.json")))
        stocks = [s for s in spl if s not in ETF_CONTROL + BASE + ["SPY", "TQQQ", "SQQQ"]]
        U = pd.DataFrame([{"index": ix, "symbol": s} for s in stocks for ix in ("sp500", "sp400")])
        print("[dev] no constituents file: every cached stock stands in for both lists")
    else:
        sys.exit("no constituents.csv in the cache (run --fetch)")
    sp500, ndx, sp400 = (set(U.loc[U["index"] == k, "symbol"]) for k in ("sp500", "ndx", "sp400"))
    unis = {"sp500_liquid": sorted(sp500 | ndx), "large_mid_liquid": sorted(sp500 | sp400), "etf_control": ETF_CONTROL}
    unis["stripped_binding"] = [s for s in unis["large_mid_liquid"] if s not in A2_STRIP]
    os.makedirs(out_root, exist_ok=True)
    fetched = str(U["fetched"].iloc[0]) if "fetched" in U else dt.date.today().isoformat()
    U.to_csv(os.path.join(out_root, f"track_a_constituents_{fetched.replace('-', '')}.csv"), index=False)
    mp = os.path.join(cache, "fetch_manifest.csv")
    if os.path.exists(mp):
        pd.read_csv(mp).to_csv(os.path.join(out_root, "track_a_fetch_manifest.csv"), index=False)
    allsyms = sorted(set().union(*unis.values()) | {"SPY", "QQQ", "IWM", "SHY"})
    t0 = time.time()
    P = build_panel(cache, allsyms)
    print(f"[run] panel {len(P.days)} days x {len(P.syms)} symbols ({P.days[0].date()}..{P.days[-1].date()}), "
          f"{time.time() - t0:.0f}s", flush=True)
    res = {}
    for fam in families:
        res[fam] = study(fam, P, cache, os.path.join(out_root, fam), unis)
    missing = sorted(set().union(*unis.values()) - set(P.syms))
    info = {"universe_sizes_listed": {k: len(v) for k, v in unis.items()},
            "universe_sizes_with_data": {k: sum(s in P.col for s in v) for k, v in unis.items()},
            "symbols_without_data": missing, "constituents_fetched": fetched,
            "verdicts": {f: res[f]["verdict"] for f in res}}
    json.dump(jsonable(info), open(os.path.join(out_root, "track_a_run_info.json"), "w"), indent=1)
    if set(families) == {"A1", "A2", "A3"}:
        write_notes(out_root, res, info, P)
    print(json.dumps(jsonable(info["verdicts"])))


def _f(x, pct=False, nd=2):
    if x is None or (isinstance(x, float) and not np.isfinite(x)):
        return "n/a"
    return f"{x:+.{nd}%}" if pct else f"{x:.{nd}f}"


def write_notes(out_root, res, info, P):
    L = ["# Track A notes (A1, A2, A3): Atlas Quant Discovery Suite", "",
         f"Generated by `scripts/research_quant_a.py --run` on {dt.date.today().isoformat()}. Offline and read-only: "
         "daily bars from Yahoo's public chart API, index member lists from Wikipedia. Nothing here trades.", "",
         "## Verdicts (binding gate, IS-selected config, locked OOS 2021-01-01..2026-12-14)", "",
         "| family | IS-selected config | OOS CAGR | OOS Sharpe | bench Sharpe | excess CAGR | NW alpha t | OOS1 excess | OOS2 excess | 2x costs | stress | no cliff | verdict |",
         "|---|---|---:|---:|---:|---:|---:|---:|---:|---|---|---|---|"]
    for fam, S in res.items():
        g, ev = S["gate"], S["evaluations"][S["selection_universe"]]
        ok = lambda k: "pass" if g[k]["pass"] else "FAIL"
        L.append(f"| {fam} | `{S['selected_config']['key'].replace('|', ', ')}` | {_f(ev['cagr'], True)} | {_f(ev['sharpe'])} | {_f(ev['bench_sharpe'])} | "
                 f"{_f(ev['excess_cagr'], True)} | {_f(ev['alpha_t'])} | {_f(g['positive_in_OOS1']['value_excess_cagr'], True)} | "
                 f"{_f(g['positive_in_OOS2']['value_excess_cagr'], True)} | {ok('survives_2x_costs')} | "
                 f"{ok('survives_stress') if 'note' not in g['survives_stress'] else 'n/a'} | {ok('no_cliff')} | **{S['verdict']}** |")
    L += ["", "Hindsight upper bound (best OOS Sharpe in each grid, NOT a selectable result):", ""]
    for fam, S in res.items():
        h = S["hindsight_best"]
        L.append(f"- {fam}: `{h['key']}` OOS Sharpe {_f(h['OOS_sharpe'])} (bench {_f(h['OOS_bench_sharpe'])}), excess CAGR "
                 f"{_f(h['OOS_excess_cagr'], True)}, NW alpha t {_f(h['OOS_alpha_t'])}; its IS Sharpe was {_f(h['IS_sharpe'])}.")
    L += ["", "Other universes and stresses of the selected configs (OOS):", ""]
    for fam, S in res.items():
        for k, ev in S["evaluations"].items():
            if k == S["selection_universe"]:
                continue
            L.append(f"- {fam} {k}: CAGR {_f(ev.get('cagr'), True)}, Sharpe {_f(ev.get('sharpe'))} vs bench {_f(ev.get('bench_sharpe'))}, "
                     f"excess {_f(ev.get('excess_cagr'), True)}, alpha t {_f(ev.get('alpha_t'))}"
                     + (f", share of MC draws passing {100 * ev['share_of_draws_passing']:.1f}%" if "share_of_draws_passing" in ev else ""))
    a3 = res.get("A3", {}).get("overnight_diagnostic") or []
    if a3:
        L += ["", "A3 overnight decomposition (2021-2026, CAGR; friction per side, two trades a day per leg):", "",
              "| symbol | leg | gross | net 2 bps | net 5 bps |", "|---|---|---:|---:|---:|"]
        for s in ("SPY", "QQQ"):
            for leg in ("overnight_close_to_open", "intraday_open_to_close"):
                v = {r["friction_bps_per_side"]: r["cagr"] for r in a3 if r["symbol"] == s and r["leg"] == leg}
                L.append(f"| {s} | {leg} | {_f(v.get(0.0), True)} | {_f(v.get(2.0), True)} | {_f(v.get(5.0), True)} |")
    L += ["", "## Data", "",
          f"- Panel: {P.days[0].date()} .. {P.days[-1].date()} (SPY's trading days; 2014-06 onward is indicator warm-up), "
          f"{len(P.syms)} symbols with data. Backtest 2016-01-01 .. 2026-12-14; IS 2016-2020; OOS 2021-01-01 .. 2026-12-14 "
          f"(OOS1 to 2023-09-30, OOS2 from 2023-10-01).",
          "- Source: Yahoo chart API v8, daily: split-adjusted OHLC and volume, the split+dividend adjusted close (adjclose) "
          "and split events. Total return = close x K, K = adjclose/close. VIX = ^VIX close.",
          f"- Index lists: Wikipedia S&P 500, Nasdaq-100 and S&P 400 member tables fetched {info['constituents_fetched']} "
          f"(saved as `track_a_constituents_*.csv`). Listed: {info['universe_sizes_listed']}; with Yahoo data: "
          f"{info['universe_sizes_with_data']}. Symbols without data: {', '.join(info['symbols_without_data']) or 'none'}.",
          "- The raw bars are cached by the workflow (actions/cache, keyed by date), not committed.", "",
          "## Engine and costs (both audited bugs fixed)", "",
          "- $80,000; equal slots of equity at the decision; whole REAL (unadjusted) shares; never more than the cash, so "
          "gross <= 1.0x and cash >= 0 (checked in every run: see each summary.json `checks`). Idle cash earns SHY's daily "
          "total return.",
          "- Commission IBKR tiered $0.0035/share/side, min $0.35/order, max 1% of value, computed on UNADJUSTED shares and "
          "prices (adjusted shares / split factor, adjusted price x split factor, the factor as of the trade date); sells add "
          "SEC section 31 ($27.80 per $1M, held constant) and FINRA TAF ($0.000166/share, max $8.30). Slippage 5 bps/side "
          "(A1, A3), 10 bps/side (A2, per spec). The 2x stress doubles commissions, fees and slippage.",
          "- Positions are valued on total-return prices (adjusted shares x price x K_t / K_entry), so dividends earned while "
          "holding are in the equity and the exit proceeds; the benchmark is SPY/SHY total return. Verified by the self-test "
          "(dividend jump, SPY parity to 1e-12) and by `handcheck.md` (5 trades per family recomputed to the cent by an "
          "independent function reading the raw files).",
          "- Timing: signals on day t's close. MOC fills at Close[t] +/- slippage (this assumes the close-based signal is known "
          "at the close; live it would be computed a few minutes earlier). NextOpen (NXO) fills at Open[t+1]. Close-based "
          "exits follow the config's timing; stops are resting orders (Low <= stop fills at min(Open, stop)).",
          "- Causality: the self-test truncates synthetic data at several t (signals, ranks, exits and the engine's equity "
          "must equal the full-data values on every day <= t), scrambles all data after t (nothing at or before t may "
          "change) and shifts the data by 7 days (every signal must move by exactly 7 days). `causality.txt` repeats the "
          "truncation and scrambling tests on the real panel for each selected config.", "",
          "## Definitions used by the gate", "",
          "- Benchmark: a static daily-rebalanced SPY/SHY total-return blend whose OOS annualised vol equals the strategy's "
          "(cap 100% SPY); the same weight is used for OOS1/OOS2 and the yearly table. Sharpe = mean daily return over SHY / "
          "its sd x sqrt(252), for both.",
          "- NW alpha t: OLS of the strategy's daily excess returns (over SHY) on the benchmark's daily excess returns; "
          "Newey-West (Bartlett) standard error with 5 lags; t of the intercept.",
          "- Positive in OOS1 / OOS2: excess CAGR over the (OOS-matched) benchmark > 0 in each half (stricter than a raw "
          "positive return; the raw CAGRs are also in summary.json).",
          "- Survives 2x costs: with doubled commissions, fees and slippage the OOS excess CAGR stays > 0 AND Sharpe >= the "
          "re-matched benchmark's.",
          f"- Survives stress: A1 `sp500_tail_stress` = the sp500_liquid run with -2.0%/yr on every daily return plus Monte "
          f"Carlo -40% crash shocks on 1% of the OOS entries ({MC_DRAWS} draws, seed {MC_SEED}; the shocked position loses "
          "40% of its exit value on its exit day); pass if the median draw has excess CAGR > 0 AND Sharpe - bench Sharpe "
          ">= 0. A2 `stripped_binding` = large_mid_liquid minus NVDA AMD PLTR TSLA, rerun, then -1.5%/yr on every daily "
          "return; pass if excess CAGR > 0 AND Sharpe >= bench Sharpe. A3 (ETFs, no survivorship): not applicable.",
          "- No cliff: every numeric parameter of the selected config is moved -20% and +20% (integers to the nearest whole "
          "value, at least one step); pass iff the base OOS Sharpe > 0 and every perturbed OOS Sharpe >= 50% of the base "
          "(which also keeps the sign). Structural alternatives (A1 rank method / no catastrophe stop; A2 8 slots / "
          "QQQ>SMA50 regime) are diagnostics in sensitivity.csv, not gated.",
          "- Selection: exactly one config per family, the highest IS Sharpe among configs with >= the minimum IS trades "
          f"({MIN_IS_TRADES}); grids are constants in the script declared before results (A1 16, A2 24, A3 12).", "",
          "## Limitations (read before trusting any number)", "",
          "- Survivorship: the stock universes are TODAY's index members applied back to 2016. Stocks that were removed, "
          "went bankrupt or were acquired are missing, and stocks added after rising are present. This biases A1 (buying "
          "dips of names known to survive) and A2 upward; the haircut and crash stresses are crude stand-ins, not a fix.",
          "- Liquidity filters (ADV20 >= $20M/$50M, unadjusted price >= $10) are applied causally at t-1, but only within "
          "today's members.",
          "- Yahoo data: occasional bad prints are not cleaned; Yahoo records some spin-offs as fractional 'splits' (e.g. "
          "DHR/Fortive 2016), which only affects the unadjusted share count used for commissions; adjclose's dividend factor "
          "is taken as given.",
          "- MOC timing assumes trading at the exact closing price with the close-based signal; the regime filter reads "
          "VIX's close (published 16:15 ET) on the same day. NextOpen is the strictly causal variant.",
          "- Fees: the SEC rate and FINRA TAF are held at single values for 2016-2026; exchange/clearing pass-through fees "
          "are not modelled beyond the spec's tiered rate. No market impact beyond flat slippage; no partial fills.",
          "- A3 uses the exchange trading calendar (known in advance) to find T-2/T-1 and T+3.",
          "- A1's crash stress is very harsh by construction: with K slots each shock costs about 40%/K of equity.",
          "- Approximations: NextOpen sizing marks open positions at the previous close; the MC shock is applied as an "
          "equity factor on the exit day (not re-simulated); the survivorship haircuts are taken from every daily return, "
          "cash days included (conservative).",
          "- Path dependence: with a few slots competing for many signals, small rule changes reshuffle which trades are "
          "taken. In a development run on a partial universe, removing 9 same-day re-entries after stops moved A1's OOS "
          "P&L by about a third. Single-config numbers are noisy; the grids' spread in configs.csv shows how much.", "",
          "## Development history and bugs found (honest log)", "",
          "- The two audited bugs of research_owner_swing.py are fixed by design (unadjusted-share commissions; total-return "
          "valuation) and covered by the self-test and the hand checks.",
          "- Wikipedia's Nasdaq-100 article no longer carries the member table; the first Actions runs failed on it. The "
          "list is now read from 'List of NASDAQ-100 companies' (other sources coded as fallbacks). Only the lists, never "
          "the strategy, changed.",
          "- The first complete Actions run (49628834512) allowed a symbol stopped out intraday to be bought back at the "
          "same day's close (A1, MOC). That was changed (no same-day re-entry after any exit) before its real-data results "
          "were read; it had been seen to matter on a development run over the partial owner-swing cache. On the real "
          "data that run selected the same three configs, with A1 OOS Sharpe 0.30 (now 0.27), A2 and A3 identical and "
          "all three verdicts FAIL.",
          "- The hand check takes one input from the engine: the allocation (equity/slots at the decision), a whole-"
          "portfolio quantity; fills, real shares, stop levels, commissions, fees, dividends and P&L are recomputed from "
          "the raw files.", ""]
    open(os.path.join(out_root, "TRACK_A_NOTES.md"), "w").write("\n".join(L) + "\n")


# ------------------------------------------------------------------------------------------------------------------
# self-test (synthetic, no network)
def synth_panel(n_days=700, n_sym=30, seed=1, start="2015-06-01"):
    rng = np.random.default_rng(seed)
    days = pd.bdate_range(start, periods=n_days)
    syms = [f"S{j:02d}" for j in range(n_sym)] + ["SPY", "SHY", "QQQ", "IWM"]
    m = len(syms)
    r = rng.normal(0.0004, 0.02, size=(n_days, m))
    r[:, -3] = rng.normal(0.00005, 0.001, n_days)
    C = 50 * np.exp(np.cumsum(r, axis=0))
    O = C * np.exp(rng.normal(0, 0.008, size=C.shape))
    O[1:] = C[:-1] * np.exp(rng.normal(0, 0.01, size=(n_days - 1, m)))
    O[rng.random(C.shape) < 0.01] *= 1.06  # occasional gaps up
    H = np.maximum(O, C) * (1 + np.abs(rng.normal(0, 0.006, C.shape)))
    L = np.minimum(O, C) * (1 - np.abs(rng.normal(0, 0.006, C.shape)))
    V = rng.lognormal(16, 0.5, size=C.shape)
    ev = rng.random(C.shape) < 0.015  # gap-and-go events with heavy volume (for A2)
    ev[0] = False
    ev[:, -4:] = False
    O[1:][ev[1:]] = C[:-1][ev[1:]] * 1.08
    C[ev] = O[ev] * 1.02
    H[ev], L[ev] = C[ev] * 1.002, O[ev] * 0.995
    V[ev] *= 5
    nxt = np.zeros_like(ev)
    nxt[1:] = ev[:-1]
    O[nxt] = C[:-1][ev[:-1]] * 1.001
    H[nxt] = np.maximum(H[nxt], O[nxt])
    L[nxt] = np.minimum(L[nxt], O[nxt])
    K = np.ones_like(C)
    SF = np.ones_like(C)
    # a quarterly dividend on S00 and a 4:1 split on S01 halfway
    for q in range(60, n_days, 63):
        K[:q, 0] *= 1 - 0.01
    SF[: n_days // 2, 1] = 4.0
    for a in (O, H, L, C, V):
        a[-30:, 3] = np.nan  # a symbol whose data ends
    aux = {"spy_c": C[:, -4], "spy_tr": C[:, -4], "shy_tr": C[:, -3], "vix": 20 + 15 * np.abs(np.sin(np.arange(n_days) / 40)),
           "qqq_c": C[:, -2]}
    return Panel(days, syms, {"O": O, "H": H, "L": L, "C": C, "V": V, "K": K, "SF": SF}, aux)


def selftest():
    ok = True

    def check(name, cond):
        nonlocal ok
        print(("PASS " if cond else "FAIL ") + name, flush=True)
        ok &= bool(cond)

    # 1. commissions on unadjusted shares
    check("commission: 1000 real shares at $40 = $3.50", abs(order_cost(1000, 40.0, False) - 3.50) < 1e-12)
    check("commission: min $0.35", abs(order_cost(10, 40.0, False) - 0.35) < 1e-12)
    check("commission: max 1% of value", abs(order_cost(1000, 0.02, False) - 0.20) < 1e-12)
    sell = order_cost(1000, 40.0, True)
    check("commission: sells add SEC + TAF", abs(sell - (3.50 + 40000 * SEC_PER_USD + 1000 * TAF_PER_SH)) < 1e-12)
    check("commission: TAF capped", abs(order_cost(100000, 10, True) - (350.0 + 1e6 * SEC_PER_USD + 8.30)) < 1e-9)
    # an engine trade before a 4:1 split: 4000 adjusted shares at $10 adjusted = 1000 real shares at $40
    days = pd.bdate_range("2016-01-04", periods=40)
    n = len(days)
    C = np.full((n, 2), 10.0)
    C[:, 1] = 100.0
    arr = {"O": C.copy(), "H": C * 1.001, "L": C * 0.999, "C": C.copy(), "V": np.full((n, 2), 1e6), "K": np.ones((n, 2)),
           "SF": np.ones((n, 2))}
    arr["SF"][:30, 0] = 4.0
    aux = {"spy_c": C[:, 1], "spy_tr": C[:, 1], "shy_tr": np.full(n, 100.0), "vix": np.full(n, 15.0), "qqq_c": C[:, 1]}
    Pq = Panel(days, ["X", "SPY"], arr, aux)
    sig = np.zeros((n, 2), bool)
    sig[2, 0] = True
    ex = np.zeros((n, 2), bool)
    ex[35, 0] = True
    E, T = simulate(Pq, sig, np.zeros((n, 2)), ex, None, dict(timing="MOC", slots=2, slip_bps=0.0), str(days[0].date()), str(days[-1].date()))
    t = T.iloc[0]
    check("engine: buys whole REAL shares (40000/(10*4) = 1000)", t["shares_unadj_entry"] == 1000 and abs(t["shares_adj"] - 4000) < 1e-9)
    check("engine: entry commission on real shares = $3.50 (the bug would charge $14.00)", abs(t["comm_in"] - 3.50) < 1e-12)
    check("engine: after the split it sells 4000 real shares; commission $14.00 + fees",
          abs(t["shares_unadj_exit"] - 4000) < 1e-9 and abs(t["comm_out"] - (14.0 + 40000 * SEC_PER_USD + 4000 * TAF_PER_SH)) < 1e-9)
    # 2. total-return valuation: flat price, 1% dividend during the hold -> +1% on the position
    arr2 = {k: v.copy() for k, v in arr.items()}
    arr2["SF"][:] = 1.0
    arr2["K"][:20, 0] = 0.99  # ex-date at day 20
    Pd = Panel(days, ["X", "SPY"], arr2, aux)
    E, T = simulate(Pd, sig, np.zeros((n, 2)), ex, None, dict(timing="MOC", slots=1, slip_bps=0.0), str(days[0].date()), str(days[-1].date()))
    t = T.iloc[0]
    check("total return: exit value = shares x price x K_exit/K_entry (+1.0101%)",
          abs(t["gross_exit"] - t["shares_adj"] * 10.0 / 0.99) < 1e-9)
    check("total return: equity jumps on the ex-date by the dividend",
          abs(E["equity"].iloc[20] - E["equity"].iloc[19] - t["shares_adj"] * 10.0 * (1 / 0.99 - 1)) < 1e-6)
    # the benchmark uses SPY's total return: a 100% SPY position in the engine tracks it (minus costs)
    sig_s = np.zeros((n, 2), bool)
    sig_s[0, 1] = True
    arr3 = {k: v.copy() for k, v in arr.items()}
    arr3["SF"][:] = 1.0
    arr3["C"][:, 1] = 100 * np.cumprod(1 + np.r_[0, np.full(n - 1, 0.001)])
    arr3["K"][:15, 1] = 0.995
    aux3 = {**aux, "spy_c": arr3["C"][:, 1], "spy_tr": arr3["C"][:, 1] * arr3["K"][:, 1]}
    Ps = Panel(days, ["X", "SPY"], arr3, aux3)
    E, T = simulate(Ps, sig_s, np.zeros((n, 2)), None, None, dict(timing="MOC", slots=1, slip_bps=0.0), str(days[0].date()), str(days[-1].date()))
    r_eng = E["equity"].pct_change().iloc[1:].values
    inv = E["invested"].values[:-1] / E["equity"].values[:-1]
    check("total return parity: invested part earns SPY total return exactly",
          np.allclose(r_eng, inv * Ps.spy_r[1:] + (1 - inv) * Ps.shy_r[1:], atol=1e-12))
    # 3. engine on a random synthetic panel: cash never negative, gross <= 1, both timings, stops, data end
    P = synth_panel()
    mem = member_mask(P, [s for s in P.syms if s.startswith("S")])
    for timing in ("MOC", "NXO"):
        c = merged("A1", dict(K=5, timing=timing, regime=False, time_stop=5))
        c.update(rsi_thr=30.0, adv_min=0.0, px_min=0.0, sma_trend=20)
        (s, sc, exm, st), e = build("A1", P, c, mem)
        E, T = simulate(P, s, sc, exm, st, e, "2016-01-01", "2018-12-31")
        check(f"A1 {timing}: trades happen ({len(T)})", len(T) > 20)
        check(f"A1 {timing}: cash never negative (min {E['cash'].min():.2f})", E["cash"].min() >= -1e-9)
        check(f"A1 {timing}: gross <= 1.0x", (E["invested"] / E["equity"]).max() <= 1.0 + 1e-12)
        check(f"A1 {timing}: equity = cash + positions", np.allclose(E["equity"], E["cash"] + E["invested"]))
        c2 = merged("A2", dict(g=0.03, v=1.5, exit="h10", timing=timing))
        c2.update(adv_min=0.0, px_min=0.0, regime_sma=20)
        (s, sc, exm, st), e = build("A2", P, c2, mem)
        E, T = simulate(P, s, sc, exm, st, e, "2016-01-01", "2018-12-31")
        check(f"A2 {timing}: trades happen ({len(T)})", len(T) > 5)
        check(f"A2 {timing}: cash never negative", E["cash"].min() >= -1e-9)
        if len(T):
            stp = T[T["reason"] == "stop"]
            check(f"A2 {timing}: stops fill at or below the stop level", (stp["exit_raw"] <= stp["stop"] + 1e-9).all())
    # realised P&L reconciles with the equity when the book is flat and cash earns nothing
    Pz = synth_panel(seed=3)
    Pz.shy_r[:] = 0.0
    c = merged("A1", dict(K=3, timing="NXO", regime=False, time_stop=5))
    c.update(rsi_thr=30.0, adv_min=0.0, px_min=0.0, sma_trend=20)
    (s, sc, exm, st), e = build("A1", Pz, c, member_mask(Pz, [x for x in Pz.syms if x.startswith("S")]))
    E, T = simulate(Pz, s, sc, exm, st, e, "2016-01-01", "2018-06-29")
    flat = E.index[E["invested"] == 0]
    good = len(flat) > 5
    for d in flat[-5:]:
        good &= abs(E.loc[d, "cash"] - CAPITAL - T.loc[pd.to_datetime(T["exit_day"]) <= d, "pnl"].sum()) < 1e-6
    check(f"P&L reconciliation: on flat days cash = capital + sum of closed-trade P&L (zero cash yield, {len(flat)} flat days)", good)
    # 4. causality: prefix / truncation, future perturbation, shift
    P = synth_panel(seed=5)
    mem = member_mask(P, [s for s in P.syms if s.startswith("S")])
    fams = [("A1", merged("A1", dict(K=5, timing="NXO", regime=True, time_stop=5, rsi_thr=30.0, adv_min=0.0, px_min=0.0,
                                     sma_trend=50, vix_thr=30.0))),
            ("A2", merged("A2", dict(g=0.03, v=1.5, exit="ema10", timing="MOC", adv_min=0.0, px_min=0.0, regime_sma=50))),
            ("A3", merged("A3", dict(entry_off=2, trend=True, sym="SPY", trend_sma=50)))]
    for fam, c in fams:
        (s, sc, exm, st), e = build(fam, P, c, mem)
        E, _ = simulate(P, s, sc, exm, st, e, "2016-01-01", str(P.days[-1].date()))
        good = True
        for t in (150, 333, 420, 560, 699):
            Q = P.head(t + 1)
            (s2, sc2, ex2, st2), e2 = build(fam, Q, c, mem)
            good &= np.array_equal(s[:t + 1], s2) and np.array_equal(exm[:t + 1], ex2) if exm is not None else np.array_equal(s[:t + 1], s2)
            good &= np.allclose(np.where(s[:t + 1], sc[:t + 1], 0), np.where(s2, sc2, 0))
            if P.days[t] >= pd.Timestamp("2016-01-01"):
                E2, _ = simulate(Q, s2, sc2, ex2, st2, e2, "2016-01-01", str(P.days[t].date()))
                good &= np.allclose(E2["equity"].values, E["equity"].values[:len(E2)], atol=1e-6)
        check(f"causality {fam}: signals/exits/equity on data truncated at t equal the full-data values for all days <= t", good)
        t = 400
        arrs = {k: getattr(P, k).copy() for k in Panel.ARR}
        rng = np.random.default_rng(11)
        for k in ("O", "H", "L", "C", "V"):
            arrs[k][t + 1:] *= rng.uniform(0.6, 1.4, size=arrs[k][t + 1:].shape)
        aux = {k: v.copy() for k, v in P.aux.items()}
        aux["spy_c"][t + 1:] *= 0.3
        aux["vix"][t + 1:] += 40
        Q = Panel(P.days, P.syms, arrs, aux, P.cal)
        (s3, sc3, ex3, _), _ = build(fam, Q, c, mem)
        check(f"causality {fam}: scrambling every bar after t leaves the signals at <= t unchanged",
              np.array_equal(s[:t + 1], s3[:t + 1]) and (exm is None or np.array_equal(exm[:t + 1], ex3[:t + 1])))
        # shift: prepend 7 empty (NaN) days; every signal moves by exactly 7 rows
        k = 7
        pre = pd.bdate_range(end=P.days[0] - pd.Timedelta(days=1), periods=k)
        arrs = {a: np.vstack([np.full((k, P.C.shape[1]), np.nan if a not in ("K", "SF") else 1.0), getattr(P, a)]) for a in Panel.ARR}
        aux = {a: np.r_[np.full(k, np.nan), v] for a, v in P.aux.items()}
        aux["shy_tr"][:k] = P.aux["shy_tr"][0]
        aux["spy_tr"][:k] = P.aux["spy_tr"][0]
        Q = Panel(pre.append(P.days), P.syms, arrs, aux)
        (s4, sc4, ex4, _), _ = build(fam, Q, c, mem)
        check(f"causality {fam}: shifting the data by {k} days shifts every signal by {k} days",
              np.array_equal(s4[k:], s) and not s4[:k].any())
    # A3 calendar: T-2 / T+3 found correctly
    fe, fs = month_days(P)
    jan = (P.days.year == 2016) & (P.days.month == 1)
    check("A3 calendar: last trading day of Jan 2016 has position 1 from the end", P.days[jan][-1] == P.days[(fe == 1) & jan][0])
    check("A3 calendar: 3rd trading day of Feb 2016", P.days[(fs == 3) & (P.days.year == 2016) & (P.days.month == 2)][0] ==
          P.days[(P.days.year == 2016) & (P.days.month == 2)][2])
    # statistics
    rng = np.random.default_rng(2)
    idx = pd.bdate_range("2020-01-01", periods=1500)
    b = pd.Series(rng.normal(0.0004, 0.01, 1500), index=idx)
    rf = pd.Series(0.0, index=idx)
    y = 0.0004 + 0.5 * b + pd.Series(rng.normal(0, 0.005, 1500), index=idx)
    al, be, tt = nw_alpha(y, b, rf)
    check(f"Newey-West: beta recovered ({be:.3f}) and alpha t large ({tt:.1f})", abs(be - 0.5) < 0.05 and tt > 3)
    print("SELFTEST", "PASS" if ok else "FAIL")
    sys.exit(0 if ok else 1)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--selftest", action="store_true")
    ap.add_argument("--fetch", action="store_true")
    ap.add_argument("--run", action="store_true")
    ap.add_argument("--cache", default="data_cache/quant_a")
    ap.add_argument("--out", default="results/quant_discovery")
    ap.add_argument("--families", default="A1,A2,A3")
    ap.add_argument("--dev", action="store_true", help="local dry run on a partial cache (no constituents file)")
    a = ap.parse_args()
    if a.selftest:
        selftest()
    if a.fetch:
        do_fetch(a.cache)
    if a.run:
        run_all(a.cache, a.out, [f.strip() for f in a.families.split(",") if f.strip()], dev=a.dev)


if __name__ == "__main__":
    main()
