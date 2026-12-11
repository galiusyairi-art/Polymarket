#!/usr/bin/env python3
"""Owner swing research (owner & advisor's letter of 11.12.2026): read-only. Nothing here trades.

Three modes:
  --fetch   (GitHub Actions) daily bars from Yahoo (split-adjusted OHLC, total-return close, splits) for every symbol below,
            cached as csv.gz. Prices only: the owner's journal is NEVER in this public repository.
  --part1 J (run privately, with the journal file J) market-context enrichment of the owner's dated trades, the forward
            MFE/MAE (disposition-effect) check, and the feature separation tables.
  --part2   (GitHub Actions or locally) the distilled long-only swing strategy, 2016-2026, $80k, next_open, IBKR costs,
            three universes, IS 2016-2020 / locked OOS 2021-2026, versus the risk-matched static SPY/SHY mix.
  --selftest  synthetic checks, no network.
"""
import argparse
import datetime as dt
import gzip
import io
import json
import math
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

import numpy as np
import pandas as pd

DATA_START = "2015-01-01"
HEADERS = {"User-Agent": "polybot-research/1.0 (read-only backtest)", "Accept": "application/json"}
YAHOO = "https://query1.finance.yahoo.com/v8/finance/chart/{sym}?{qs}"

# --- universes (declared before any result) ---
ETF_CONTROL = ["QQQ", "SPY", "IWM", "XLK", "SMH", "IGV", "XLY", "XLF", "XLI"]
LEVERAGED = {"TQQQ", "SQQQ", "TNA", "PLTU", "TSLL", "ETHU", "BITX", "AGQ", "UGL", "XXRP"}
# S&P 100 and Nasdaq-100 members as of late 2026 (today's lists: survivorship caveat, reported)
BROAD = sorted(set("""
AAPL ABBV ABT ACN ADBE ADI ADP ADSK AEP AMAT AMD AMGN AMZN ANET APP ARM ASML AVGO AXON AXP AZN BA BAC BIIB BK BKNG BKR BLK BMY
C CAT CDNS CDW CEG CHTR CL CMCSA COF COP COST CPRT CRM CRWD CSCO CSGP CSX CTAS CTSH CVS CVX DASH DDOG DE DHR DIS DUK DXCM EA EMR EXC
F FANG FAST FDX FTNT GD GE GEHC GFS GILD GM GOOG GOOGL GS HD HON IBM IDXX INTC INTU ISRG JNJ JPM KDP KHC KLAC KO LIN LLY LMT LOW LRCX
LULU MA MAR MCD MCHP MDLZ MDT MELI MET META MMM MNST MO MRK MRVL MS MSFT MU NEE NFLX NKE NVDA NXPI ODFL ON ORCL ORLY PANW PAYX
PCAR PDD PEP PFE PG PLTR PM PYPL QCOM REGN ROP ROST RTX SBUX SCHW SHOP SNPS SO SPG T TEAM TGT TMO TMUS TSLA TTD TTWO TXN UNH UNP
UPS USB V VRSK VRTX VZ WBD WDAY WFC WMT XEL XOM ZS
""".split()))
HINDSIGHT = {"NVDA", "AMD", "PLTR"}  # (the letter: the top post-2020 mega-winners, stripped in the binding run)
CRYPTO = {"MSTR", "COIN", "MARA", "RIOT", "CLSK", "BITX", "ETHU", "XXRP", "BMNR", "CRCL", "IREN", "HUT", "BITF"}
# more symbols the study enriches (prices only)
ENRICH = sorted(set("""
AEMD AGQ AMRX APLD ASBP BBAI BBJP BITX BMNR BZAI CARM CRCL CWD EEIQ ELAB ENVA ETHU GDRX GEVO GLD GPRO HOOD HOVR IONQ IREN IVVD
LAES LASE LUMN LUNG MARA MSTR NBY NIO NNE NUAI NVTS OKLO OPAD PAPL PGEN PL PLTU PRFX PRSO PTNM QBTS QUBT RBLX RGTI RIVN RZLV S
SATL SATS SER SERV SKHY SLV SMCI SMR SNDK SOFI SPCX SQQQ STSS THAR TLRY TNA TQQQ TRIB TSLL UGL UMAC VERI VVPR XXRP
""".split()))
BASE = ["SPY", "QQQ", "SHY", "TQQQ"]
ALIAS = {"XAUUSD": "GLD", "XAGUSD": "SLV"}  # (enrichment only; out of Part 2)

# --- Part 2 settings (declared before results) ---
CAPITAL = 80_000.0
IS_END = "2020-12-31"
OOS_START = "2021-01-01"
BT_START = "2016-01-01"
JOURNAL_START = "2024-07-01"  # (the journal the signatures were read from: OOS from here on is not clean)
SLIP_BPS = 5.0
SLIP_BPS_LEV = 10.0
COMM_PER_SH, COMM_MIN, COMM_MAX_PCT = 0.005, 1.0, 0.01
SEC_PER_USD, TAF_PER_SH, TAF_MAX = 27.80 / 1e6, 0.000166, 8.30
MAX_HOLD = 20  # trading days
STOPS = [("pct", 0.05), ("pct", 0.07), ("pct", 0.08), ("atr", 1.5), ("atr", 2.0)]
EXITS = ["ema10", "atr_trail3", "tp10", "tp15", "scale8"]
SLOTS = [5, 8]
DYN_TOP = 30           # the dynamic universe: the top 30 by 6-month return at t-1
DYN_ADV = 50e6         # with > $50M average daily dollar volume (20 days, at t-1)
# the signatures: filled from Part 1's separation (see SIGNATURES_WHY); each is a function of the t-1-close feature row
SIGNATURES_WHY = (
    "Part 1 (the owner's 92 price-verified long swings of 2+ days, 2024-2026) found no feature that survives a correction for "
    "testing many at once (best Benjamini-Hochberg q = 0.06). The weak hints, used as declared here before Part 2 ran: "
    "swings, unlike day trades, were entered in a stacked uptrend (EMA10 > EMA20 > SMA50 at t-1: median 1 vs 0, p = 0.004) "
    "after a small pullback (3-day return -1.3% median) and without a gap up; winners, unlike losers, came on higher relative "
    "volume (1.05 vs 0.91, p = 0.02), nearer their 20-day high (-11% vs -21%) and in lower-volatility names (ATR 6.9% vs "
    "10.0%, p = 0.02); entries were almost all with QQQ above its 50-day average. Two signatures, three or four "
    "thresholds each: PULLBACK (stacked trend, above SMA200, 3-day return <= -1%, QQQ > SMA50) and BREAKOUT (stacked "
    "trend, relative volume >= 1.2, close within 3% of the 20-day high, QQQ > SMA50). The thresholds are round numbers "
    "near the journal's medians, not optimised.")


# ------------------------------------------------------------------------------------------------------------------
# data
def http_get(url, tries=6):
    last = None
    for k in range(tries):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=HEADERS), timeout=30) as r:
                return r.read()
        except urllib.error.HTTPError as e:
            last = e
            if e.code != 429 and e.code < 500:
                raise
        except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as e:
            last = e
        time.sleep(3 * 2 ** k)
    raise last


def fetch_yahoo(sym):
    p1 = int(pd.Timestamp(DATA_START, tz="UTC").timestamp())
    p2 = int(time.time()) + 86400
    qs = urllib.parse.urlencode({"period1": p1, "period2": p2, "interval": "1d", "events": "div|split",
                                 "includeAdjustedClose": "true"}, safe="|")
    data = json.loads(http_get(YAHOO.format(sym=urllib.parse.quote(sym), qs=qs)))
    res = ((data.get("chart") or {}).get("result") or [None])[0]
    if not res or not res.get("timestamp"):
        raise ValueError(f"no data: {(data.get('chart') or {}).get('error')}")
    q = res["indicators"]["quote"][0]
    adj = ((res["indicators"].get("adjclose") or [{}])[0]).get("adjclose")
    tz = (res.get("meta") or {}).get("exchangeTimezoneName") or "America/New_York"
    idx = pd.to_datetime(res["timestamp"], unit="s", utc=True).tz_convert(tz).normalize().tz_localize(None)
    df = pd.DataFrame({"open": q["open"], "high": q["high"], "low": q["low"], "close": q["close"], "volume": q.get("volume"),
                       "adjclose": adj if adj else q["close"]}, index=idx, dtype="float64")
    df.index.name = "date"
    df = df.dropna(subset=["open", "high", "low", "close"])
    df = df[~df.index.duplicated(keep="last")]
    df["adjclose"] = df["adjclose"].fillna(df["close"])
    splits = []
    for s in ((res.get("events") or {}).get("splits") or {}).values():
        d = pd.Timestamp(s["date"], unit="s", tz="UTC").tz_convert(tz).normalize().tz_localize(None)
        splits.append({"date": d.strftime("%Y-%m-%d"), "ratio": float(s["numerator"]) / float(s["denominator"])})
    return df, sorted(splits, key=lambda x: x["date"])


def do_fetch(cache):
    os.makedirs(cache, exist_ok=True)
    syms = sorted(set(ETF_CONTROL + BROAD + ENRICH + BASE))
    manifest, splits_all = [], {}
    for i, s in enumerate(syms):
        try:
            df, sp = fetch_yahoo(s)
            df.to_csv(os.path.join(cache, f"{s}.csv.gz"), compression="gzip", float_format="%.6g")
            splits_all[s] = sp
            manifest.append({"symbol": s, "ok": True, "first": df.index[0].date().isoformat(), "last": df.index[-1].date().isoformat(),
                             "bars": len(df), "splits": len(sp), "error": ""})
        except Exception as e:  # (a delisted or unknown ticker is logged, never fatal)
            manifest.append({"symbol": s, "ok": False, "first": "", "last": "", "bars": 0, "splits": 0, "error": str(e)[:160]})
        print(f"[fetch] {i + 1}/{len(syms)} {s}: {'ok' if manifest[-1]['ok'] else manifest[-1]['error']}", flush=True)
        time.sleep(0.4)
    pd.DataFrame(manifest).to_csv(os.path.join(cache, "fetch_manifest.csv"), index=False)
    with open(os.path.join(cache, "splits.json"), "w") as f:
        json.dump(splits_all, f, indent=1, sort_keys=True)
    ok = sum(m["ok"] for m in manifest)
    print(f"[fetch] {ok}/{len(syms)} symbols fetched")
    if ok < 0.8 * len(syms):
        sys.exit(2)


def load(cache, sym):
    p = os.path.join(cache, f"{sym}.csv.gz")
    if not os.path.exists(p):
        return None
    df = pd.read_csv(p, index_col=0, parse_dates=True)
    return df if len(df) else None


def load_splits(cache):
    p = os.path.join(cache, "splits.json")
    return json.load(open(p)) if os.path.exists(p) else {}


def split_factor_after(splits, date):
    """How many of today's (split-adjusted) shares one share on `date` became: the product of the split ratios after it."""
    f = 1.0
    for s in splits or []:
        if pd.Timestamp(s["date"]) > pd.Timestamp(date):
            f *= s["ratio"]
    return f


# ------------------------------------------------------------------------------------------------------------------
# indicators (each row uses that day's bar and earlier only)
def ema(x, n):
    return x.ewm(span=n, adjust=False, min_periods=n).mean()


def rsi(c, n):
    d = c.diff()
    up, dn = d.clip(lower=0), (-d).clip(lower=0)
    au, ad = up.ewm(alpha=1 / n, adjust=False, min_periods=n).mean(), dn.ewm(alpha=1 / n, adjust=False, min_periods=n).mean()
    rs = au / ad.replace(0, np.nan)
    return (100 - 100 / (1 + rs)).where(ad > 0, 100.0)


def indicators(df):
    c, h, l, o, v = df["close"], df["high"], df["low"], df["open"], df["volume"]
    tr = pd.concat([h - l, (h - c.shift()).abs(), (l - c.shift()).abs()], axis=1).max(axis=1)
    atr = tr.ewm(alpha=1 / 14, adjust=False, min_periods=14).mean()
    e10, e20, s50, s200 = ema(c, 10), ema(c, 20), c.rolling(50).mean(), c.rolling(200).mean()
    out = pd.DataFrame(index=df.index)
    out["c_ema10"], out["c_ema20"] = c / e10 - 1, c / e20 - 1
    out["c_sma50"], out["c_sma200"] = c / s50 - 1, c / s200 - 1
    out["stacked"] = ((e10 > e20) & (e20 > s50)).astype(float).where(s50.notna())
    for k in (1, 3, 5, 20):
        out[f"ret{k}d"] = c / c.shift(k) - 1
    out["ret126d"] = c / c.shift(126) - 1
    out["rsi2"], out["rsi14"] = rsi(c, 2), rsi(c, 14)
    out["c_high20"] = c / h.rolling(20).max() - 1
    out["c_low20"] = c / l.rolling(20).min() - 1
    out["relvol"] = v / v.rolling(20).mean()
    out["gap"] = o / c.shift() - 1
    out["atr_pct"] = atr / c
    out["adv20"] = (df["close"] * v).rolling(20).mean()  # (split-adjusted price x adjusted volume: dollars traded)
    out["atr"], out["ema10"] = atr, e10
    return out


# ------------------------------------------------------------------------------------------------------------------
# statistics
def mann_whitney(a, b):
    a, b = np.asarray(a, float), np.asarray(b, float)
    a, b = a[~np.isnan(a)], b[~np.isnan(b)]
    n1, n2 = len(a), len(b)
    if n1 < 3 or n2 < 3:
        return np.nan, np.nan
    allv = np.concatenate([a, b])
    ranks = pd.Series(allv).rank().values
    u1 = ranks[:n1].sum() - n1 * (n1 + 1) / 2
    _, cnt = np.unique(allv, return_counts=True)
    n = n1 + n2
    sd = math.sqrt(n1 * n2 / 12 * ((n + 1) - (cnt ** 3 - cnt).sum() / (n * (n - 1))))
    if sd == 0:
        return np.nan, np.nan
    z = (u1 - n1 * n2 / 2) / sd
    return z, math.erfc(abs(z) / math.sqrt(2))


def welch_t(a, b):
    a, b = np.asarray(a, float), np.asarray(b, float)
    a, b = a[~np.isnan(a)], b[~np.isnan(b)]
    if len(a) < 3 or len(b) < 3:
        return np.nan
    se = math.sqrt(a.var(ddof=1) / len(a) + b.var(ddof=1) / len(b))
    return (a.mean() - b.mean()) / se if se > 0 else np.nan


# ------------------------------------------------------------------------------------------------------------------
# Part 1
FEATS = ["c_ema10", "c_ema20", "c_sma50", "c_sma200", "stacked", "ret1d", "ret3d", "ret5d", "ret20d", "rsi2", "rsi14",
         "c_high20", "c_low20", "relvol", "gap", "atr_pct"]
REGIME = ["qqq_gt_ema20", "qqq_gt_sma50", "spy_gt_sma200", "qqq_ret5d", "cluster_day"]


def regime_frame(cache):
    q, s = load(cache, "QQQ"), load(cache, "SPY")
    out = pd.DataFrame(index=q.index)
    out["qqq_gt_ema20"] = (q["close"] > ema(q["close"], 20)).astype(float)
    out["qqq_gt_sma50"] = (q["close"] > q["close"].rolling(50).mean()).astype(float)
    sp = s["close"].reindex(q.index).ffill()
    out["spy_gt_sma200"] = (sp > sp.rolling(200).mean()).astype(float)
    out["qqq_ret5d"] = q["close"] / q["close"].shift(5) - 1
    return out, q


def part1(journal, cache, out):
    os.makedirs(out, exist_ok=True)
    J = pd.read_csv(journal)
    J["row"] = range(1, len(J) + 1)
    J["dated"] = (~J["is_placeholder_date"].astype(bool)) & J["dt_in"].notna()
    reg, qqq = regime_frame(cache)
    splits = load_splits(cache)
    J["cluster_day"] = J.groupby("dt_in")["symbol"].transform("count").ge(2).astype(float)
    cache_df, cache_ind, rows = {}, {}, []
    for _, t in J.iterrows():
        r = t.to_dict()
        sym = ALIAS.get(t["symbol"], t["symbol"])
        r["data_symbol"], r["status"] = sym, "ok"
        if not t["dated"]:
            r["status"] = "placeholder_date"
            rows.append(r)
            continue
        if sym not in cache_df:
            cache_df[sym] = load(cache, sym)
            cache_ind[sym] = indicators(cache_df[sym]) if cache_df[sym] is not None and len(cache_df[sym]) > 30 else None
        df, ind = cache_df[sym], cache_ind[sym]
        if df is None or ind is None:
            r["status"] = "no_data"
            rows.append(r)
            continue
        d = pd.Timestamp(t["dt_in"])
        i = int(df.index.searchsorted(d))
        if i >= len(df) or i < 1:
            r["status"] = "outside_data"
            rows.append(r)
            continue
        r["bar_date"] = df.index[i].date().isoformat()
        f = split_factor_after(splits.get(sym), df.index[i]) if sym not in ALIAS.values() or t["symbol"] == sym else 1.0
        if t["symbol"] in ALIAS:  # (gold/silver spot in the journal, GLD/SLV here: returns only, never the price)
            entry = float(df["open"].iloc[i])
            r["price_check"] = "proxy"
        else:
            entry = float(t["entry_px"]) / f
            lo, hi = df["low"].iloc[i], df["high"].iloc[i]
            r["price_check"] = "ok" if lo * 0.97 <= entry <= hi * 1.03 else "mismatch"
        r["entry_adj"] = entry
        for k in FEATS:
            r[f"{k}_t1"] = ind[k].iloc[i - 1]
            r[f"{k}_t"] = ind[k].iloc[i]
        rd = df.index[i - 1]
        for k in ("qqq_gt_ema20", "qqq_gt_sma50", "spy_gt_sma200", "qqq_ret5d"):
            r[f"{k}_t1"] = reg[k].asof(rd)
        sgn = 1.0 if t["side"] == "LONG" else -1.0
        for h in (5, 10, 20):
            w = df.iloc[i + 1:i + 1 + h]
            if len(w) < h:
                continue
            o1 = float(df["open"].iloc[i + 1])
            hi_, lo_ = w["high"].max(), w["low"].min()
            for base, tag in ((entry, "e"), (o1, "o1")):
                mfe, mae = (hi_ / base - 1, lo_ / base - 1) if sgn > 0 else (1 - lo_ / base, 1 - hi_ / base)
                r[f"mfe{h}_{tag}"], r[f"mae{h}_{tag}"] = mfe, mae
                r[f"ret{h}_{tag}"] = sgn * (w["close"].iloc[-1] / base - 1)
            qa, qb = qqq["close"].asof(df.index[i]), qqq["close"].asof(w.index[-1])
            r[f"ret{h}_vs_qqq"] = r[f"ret{h}_e"] - sgn * (qb / qa - 1)
        rows.append(r)
    E = pd.DataFrame(rows)
    E.to_csv(os.path.join(out, "owner_enriched.csv"), index=False)

    # the same symbols' unconditional forward returns over the journal's span: the baseline a skilled entry must beat
    base = []
    for sym in sorted(set(E.loc[E["status"] == "ok", "data_symbol"])):
        df = cache_df.get(sym)
        w = df[(df.index >= "2024-07-01") & (df.index <= "2026-08-31")]
        for h in (5, 10, 20):
            fr = (w["close"].shift(-h) / w["open"].shift(-1) - 1).dropna()
            base.append({"symbol": sym, "h": h, "mean_fwd": fr.mean(), "n": len(fr)})
    B = pd.DataFrame(base)

    # (only the trades whose journal price fits that day's bar within 3%: a mismatch means the date or price is off, and
    #  its forward path would be measured over the wrong days. Gold and silver (proxies) stay out of the stock tables.)
    ok = E[(E["status"] == "ok") & (E["price_check"] == "ok")].copy()
    ok["hold"] = pd.to_numeric(ok["hold_days"], errors="coerce")
    longs = ok[ok["side"] == "LONG"]
    swing = longs[longs["hold"] >= 2]
    groups = [
        ("win_vs_loss_long_swing", swing[swing["pnl"] > 0], swing[swing["pnl"] <= 0]),
        ("long_swing_vs_daytrade", swing, ok[ok["hold"] == 0]),
        ("big_win_vs_loss_swing", swing[swing["ret_pct"] >= 8], swing[swing["ret_pct"] <= -3]),
        ("swing4_20_vs_daytrade", longs[(longs["hold"] >= 4) & (longs["hold"] <= 20)], ok[ok["hold"] == 0]),
    ]
    feats = [f"{k}_t1" for k in FEATS] + [f"{k}_t" for k in FEATS] + [f"{k}_t1" for k in REGIME[:4]] + ["cluster_day"] + \
        [f"{m}{h}_{b}" for h in (5, 10, 20) for m in ("mfe", "mae", "ret") for b in ("e", "o1")] + [f"ret{h}_vs_qqq" for h in (5, 10, 20)]
    sep = []
    for name, a, b in groups:
        for f in feats:
            if f not in ok:
                continue
            x, y = pd.to_numeric(a[f], errors="coerce"), pd.to_numeric(b[f], errors="coerce")
            z, p = mann_whitney(x, y)
            both = pd.concat([x, y]).dropna()
            med = both.median()
            lab = pd.concat([pd.Series(1, index=x.index), pd.Series(0, index=y.index)])
            val = pd.concat([x, y])
            hi_rate = lab[val > med].mean() if (val > med).any() else np.nan
            lo_rate = lab[val <= med].mean() if (val <= med).any() else np.nan
            sep.append({"comparison": name, "feature": f, "n_a": int(x.notna().sum()), "n_b": int(y.notna().sum()),
                        "mean_a": x.mean(), "mean_b": y.mean(), "median_a": x.median(), "median_b": y.median(),
                        "mw_z": z, "mw_p": p, "welch_t": welch_t(x, y),
                        "share_a_above_median": hi_rate, "share_a_at_or_below_median": lo_rate,
                        "lift": (hi_rate - lo_rate) if pd.notna(hi_rate) and pd.notna(lo_rate) else np.nan})
    S = pd.DataFrame(sep)
    # Benjamini-Hochberg within each comparison (many features tested at once)
    S["bh_q"] = np.nan
    for name in S["comparison"].unique():
        m = S["comparison"] == name
        p = S.loc[m, "mw_p"]
        order = p.sort_values().index
        k = p.notna().sum()
        q = (p.loc[order] * k / np.arange(1, len(order) + 1)).iloc[::-1].cummin().iloc[::-1]
        S.loc[order, "bh_q"] = q.clip(upper=1).values
    S.to_csv(os.path.join(out, "feature_separation.csv"), index=False)

    # the disposition-effect check: do the swings' entries move their way at fixed horizons, beyond the symbol's own drift?
    disp = []
    for name, g in (("long_swing_2d_plus", swing), ("long_swing_4_20d", longs[(longs["hold"] >= 4) & (longs["hold"] <= 20)]),
                    ("long_daytrade_0d", longs[longs["hold"] == 0]), ("long_swing_losers", swing[swing["pnl"] <= 0])):
        for h in (5, 10, 20):
            col = f"ret{h}_o1"
            if col not in g:
                continue
            x = g[[col, "data_symbol", f"mfe{h}_o1", f"mae{h}_o1", f"ret{h}_vs_qqq"]].dropna()
            if not len(x):
                continue
            bm = x["data_symbol"].map(B[B["h"] == h].set_index("symbol")["mean_fwd"])
            ex = x[col] - bm
            disp.append({"group": name, "h": h, "n": len(x), "mean_ret": x[col].mean(), "median_ret": x[col].median(),
                         "hit": (x[col] > 0).mean(), "mean_mfe": x[f"mfe{h}_o1"].mean(), "mean_mae": x[f"mae{h}_o1"].mean(),
                         "mfe_gt_mae_share": (x[f"mfe{h}_o1"] > -x[f"mae{h}_o1"]).mean(),
                         "mean_vs_symbol_drift": ex.mean(), "t_vs_drift": ex.mean() / (ex.std(ddof=1) / math.sqrt(len(ex))) if len(ex) > 2 else np.nan,
                         "mean_vs_qqq": x[f"ret{h}_vs_qqq"].mean()})
    D = pd.DataFrame(disp)
    D.to_csv(os.path.join(out, "disposition_check.csv"), index=False)
    summ = {"rows": len(J), "dated": int(J["dated"].sum()), "enriched": int((E["status"] == "ok").sum()),
            "status": E["status"].value_counts().to_dict(), "price_check": E.get("price_check", pd.Series(dtype=str)).value_counts().to_dict()}
    json.dump(summ, open(os.path.join(out, "part1_summary.json"), "w"), indent=1, default=str)
    print(json.dumps(summ, default=str))
    return E, S, D


# ------------------------------------------------------------------------------------------------------------------
# Part 2: the portfolio engine
def costs(shares, px_unadj, sell):
    v = shares * px_unadj
    c = min(max(COMM_MIN, COMM_PER_SH * shares), COMM_MAX_PCT * v) if shares > 0 else 0.0
    if sell:
        c += SEC_PER_USD * v + min(TAF_PER_SH * shares, TAF_MAX)
    return c


class Data:
    """Every symbol aligned to SPY's trading days as numpy panels (days x symbols): the engine reads by index."""
    def __init__(self, cache, syms):
        self.splits = load_splits(cache)
        spy = load(cache, "SPY")
        self.all_days = spy.index[spy.index >= "2015-01-01"]
        cols, frames, inds = [], {}, {}
        for s in syms:
            d = load(cache, s)
            if d is None or len(d) < 260:
                continue
            d = d[~d.index.duplicated()].reindex(self.all_days)
            cols.append(s)
            frames[s], inds[s] = d, indicators(d.ffill()).where(d["close"].notna())
        self.syms = cols
        self.col = {s: j for j, s in enumerate(cols)}
        pan = lambda f: np.column_stack([f(s).values.astype(float) for s in cols])
        self.O, self.H, self.L, self.C = (pan(lambda s, k=k: frames[s][k]) for k in ("open", "high", "low", "close"))
        self.ATR, self.E10 = pan(lambda s: inds[s]["atr"]), pan(lambda s: inds[s]["ema10"])
        self.F = {k: pd.DataFrame(pan(lambda s, k=k: inds[s][k]), index=self.all_days, columns=cols)
                  for k in ("stacked", "c_sma200", "ret3d", "relvol", "c_high20", "atr_pct", "ret126d", "adv20", "rsi2")}
        self.spy = spy["adjclose"].reindex(self.all_days)
        self.shy = load(cache, "SHY")["adjclose"].reindex(self.all_days).ffill()
        reg, _ = regime_frame(cache)
        self.regime = reg.reindex(self.all_days).ffill()
        # the split factor of each symbol by day (unadjusted price = adjusted x factor): for per-share commissions
        self.SF = np.ones_like(self.C)
        for s in cols:
            for sp in self.splits.get(s) or []:
                self.SF[self.all_days < pd.Timestamp(sp["date"]), self.col[s]] *= sp["ratio"]

    def dynamic_mask(self, pool):
        m = self.F["ret126d"][pool].where(self.F["adv20"][pool] > DYN_ADV)
        r = m.rank(axis=1, ascending=False)
        return (r <= DYN_TOP).reindex(columns=self.syms, fill_value=False)


def simulate(D, universe, sigmat, stop, exit_, slots, start=BT_START, end=None, params=None):
    """One portfolio run. Signals on day t's close (sigmat: days x symbols, features as of t's close); entry at Open[t+1]
    with slippage; a stop or a target touched intraday fills at its level (at the open when gapped through); close-based
    exits (EMA10, the 20-day time stop) fill at the next open. Equal slots of equity at entry, at most `slots` positions,
    never above 1.0x gross; idle cash earns SHY. Ties among signals: the strongest 6-month return first."""
    params = params or {}
    days = D.all_days
    i0 = int(days.searchsorted(pd.Timestamp(start)))
    i1 = int(days.searchsorted(pd.Timestamp(end), side="right")) if end else len(days)
    uni = np.array([D.col[s] for s in universe if s in D.col])
    sig = sigmat.values[:, uni] if len(uni) else np.zeros((len(days), 0), bool)
    r126 = np.nan_to_num(D.F["ret126d"].values[:, uni], nan=-9.0)
    lev = np.array([D.syms[j] in LEVERAGED for j in range(len(D.syms))])
    shy_r = D.shy.pct_change().fillna(0.0).values
    sm, tm = params.get("stop_mult", 1.0), params.get("tp_mult", 1.0)
    tgt = {"tp10": 0.10, "tp15": 0.15}.get(exit_)
    cash, pos, eq, npos, trades = CAPITAL, {}, [], [], []
    pending, exits_next = [], set()

    def sell(j, sh, px, i, why, p):
        nonlocal cash
        fill = px * (1 - (SLIP_BPS_LEV if lev[j] else SLIP_BPS) / 1e4)
        c = costs(sh, fill * D.SF[i, j], True)
        cash += sh * fill - c
        trades.append((D.syms[j], days[p["i0"]], days[i], p["entry"], fill, sh, sh * (fill - p["entry"]) - c - p["cin"] * sh / p["sh0"], why))

    for i in range(i0, i1):
        O, H, L, C = D.O[i], D.H[i], D.L[i], D.C[i]
        for j in list(exits_next):
            if j in pos and not np.isnan(O[j]):
                p = pos.pop(j)
                sell(j, p["sh"], O[j], i, "close_rule", p)
        exits_next = set()
        if pending:
            equity = cash + sum(p["sh"] * D.C[p["last"], j] for j, p in pos.items())
            for j in pending:
                if len(pos) >= slots or j in pos or np.isnan(O[j]) or np.isnan(D.ATR[i - 1, j]):
                    continue
                px = O[j] * (1 + (SLIP_BPS_LEV if lev[j] else SLIP_BPS) / 1e4)
                sh = math.floor(min(equity / slots, cash) / px)
                if sh <= 0:
                    continue
                c = costs(sh, px * D.SF[i, j], False)
                if sh * px + c > cash:
                    continue
                st = px * (1 - stop[1] * sm) if stop[0] == "pct" else px - stop[1] * sm * D.ATR[i - 1, j]
                cash -= sh * px + c
                pos[j] = {"sh": sh, "sh0": sh, "entry": px, "stop": st, "i0": i, "n": 0, "high": px, "half": False, "cin": c, "last": i}
        pending = []
        for j in list(pos):
            p = pos[j]
            if np.isnan(C[j]):
                continue
            p["last"] = i
            if i != p["i0"]:
                p["n"] += 1
            if L[j] <= p["stop"]:
                pos.pop(j)
                sell(j, p["sh"], min(O[j], p["stop"]), i, "stop", p)
                continue
            if tgt and H[j] >= p["entry"] * (1 + tgt * tm):
                pos.pop(j)
                sell(j, p["sh"], max(O[j], p["entry"] * (1 + tgt * tm)), i, "target", p)
                continue
            if exit_ == "scale8" and not p["half"] and H[j] >= p["entry"] * (1 + 0.08 * tm):
                half = p["sh"] // 2
                if half > 0:
                    sell(j, half, max(O[j], p["entry"] * (1 + 0.08 * tm)), i, "scale", p)
                    p["sh"] -= half
                p["half"] = True
                p["stop"] = max(p["stop"], p["entry"])
            p["high"] = max(p["high"], H[j])
            trail = exit_ == "atr_trail3" or (exit_ == "scale8" and p["half"])
            if trail:
                p["stop"] = max(p["stop"], p["high"] - 3.0 * D.ATR[i, j])
            if (exit_ == "ema10" or (exit_ == "scale8" and p["half"])) and i != p["i0"] and C[j] < D.E10[i, j]:
                exits_next.add(j)
            if p["n"] >= MAX_HOLD:
                exits_next.add(j)
        free = slots - len(pos) + len(exits_next)
        if free > 0 and len(uni):
            cand = np.flatnonzero(sig[i])
            if len(cand):
                order = cand[np.argsort(-r126[i, cand])]
                pending = [int(uni[k]) for k in order if int(uni[k]) not in pos][:free]
        cash *= 1 + shy_r[i]
        eq.append(cash + sum(p["sh"] * D.C[p["last"], j] for j, p in pos.items()))
        npos.append(len(pos))
    E = pd.DataFrame({"equity": eq, "positions": npos}, index=days[i0:i1])
    T = pd.DataFrame(trades, columns=["symbol", "entry_day", "exit_day", "entry", "exit", "shares", "pnl", "why"])
    return E, T


def metrics(eq, rf=None, bench=None):
    r = eq.pct_change().dropna()
    if len(r) < 20:
        return {}
    yrs = len(r) / 252
    cagr = (eq.iloc[-1] / eq.iloc[0]) ** (1 / yrs) - 1
    ex = r - (rf.reindex(r.index).fillna(0) if rf is not None else 0)
    sharpe = ex.mean() / ex.std(ddof=1) * math.sqrt(252) if ex.std(ddof=1) > 0 else np.nan
    dd = (eq / eq.cummax() - 1).min()
    out = {"cagr": cagr, "sharpe": sharpe, "max_dd": dd, "vol": r.std(ddof=1) * math.sqrt(252), "days": len(r)}
    if bench is not None:
        b = bench.reindex(r.index).fillna(0) - (rf.reindex(r.index).fillna(0) if rf is not None else 0)
        X = np.column_stack([np.ones(len(b)), b.values])
        beta, *_ = np.linalg.lstsq(X, ex.values, rcond=None)
        res = ex.values - X @ beta
        # Newey-West (5 lags) standard error of the intercept
        L, n = 5, len(res)
        Xr = X * res[:, None]
        S = Xr.T @ Xr
        for l in range(1, L + 1):
            w = 1 - l / (L + 1)
            G = Xr[l:].T @ Xr[:-l]
            S += w * (G + G.T)
        XtX_inv = np.linalg.inv(X.T @ X)
        V = XtX_inv @ S @ XtX_inv
        out.update(alpha_ann=beta[0] * 252, beta=beta[1], alpha_t=beta[0] / math.sqrt(V[0, 0]) if V[0, 0] > 0 else np.nan)
    return out


def spy_shy_matched(D, days, target_dd):
    """The static daily-rebalanced SPY/SHY mix whose max drawdown equals the strategy's over the same days."""
    sr, hr = D.spy.pct_change().reindex(days).fillna(0), D.shy.pct_change().reindex(days).fillna(0)

    def curve(w):
        return CAPITAL * (1 + w * sr + (1 - w) * hr).cumprod()
    lo, hi = 0.0, 1.0
    if (curve(1.0) / curve(1.0).cummax() - 1).min() >= target_dd:
        return 1.0, curve(1.0)
    for _ in range(40):
        mid = (lo + hi) / 2
        if (curve(mid) / curve(mid).cummax() - 1).min() < target_dd:
            hi = mid
        else:
            lo = mid
    return lo, curve(lo)


# ------------------------------------------------------------------------------------------------------------------
def part2(cache, out):
    if not SIGNATURES:
        sys.exit("part2: no signatures declared yet (Part 1 first)")
    os.makedirs(out, exist_ok=True)
    pool = [s for s in BROAD if s not in CRYPTO]
    unis = {"etf_control": ETF_CONTROL, "tqqq_only": ["TQQQ"], "broad": pool,
            "broad_stripped": [s for s in pool if s not in HINDSIGHT], "dynamic_stripped": [s for s in pool if s not in HINDSIGHT]}
    D = Data(cache, sorted(set(sum(unis.values(), [])) | {"SPY", "SHY", "QQQ"}))
    dyn = D.dynamic_mask([s for s in unis["dynamic_stripped"] if s in D.col])

    def sigmat(fn, uname):
        m = pd.DataFrame(np.asarray(fn(D.F, D.regime), bool), index=D.all_days, columns=D.syms)
        return (m & dyn) if uname.startswith("dynamic") else m
    rf = D.shy.pct_change()
    bench = D.spy.pct_change()
    rows, yearly, curves = [], [], {}
    t0 = time.time()
    for uname, uni in unis.items():
        uni = [s for s in uni if s in D.col]
        for sname, fn in SIGNATURES.items():
            sig = sigmat(fn, uname)
            for stop in STOPS:
                for ex in EXITS:
                    for k in SLOTS:
                        E, T = simulate(D, uni, sig, stop, ex, k)
                        key = f"{uname}|{sname}|{stop[0]}{stop[1]}|{ex}|{k}"
                        eq = E["equity"]
                        for split, a, b in (("IS", BT_START, IS_END), ("OOS", OOS_START, None),
                                            ("OOS1", OOS_START, "2023-09-30"), ("OOS2", "2023-10-01", None),
                                            ("OOS_clean", OOS_START, "2024-06-30")):
                            seg = eq[(eq.index >= a) & ((eq.index <= b) if b else True)]
                            if len(seg) < 30:
                                continue
                            m = metrics(seg, rf, bench)
                            w, bc = spy_shy_matched(D, seg.index, m["max_dd"])
                            bm = metrics(bc, rf)
                            tr = T[(T["exit_day"] >= seg.index[0]) & (T["exit_day"] <= seg.index[-1])] if len(T) else T
                            rows.append({"key": key, "universe": uname, "signature": sname, "stop": f"{stop[0]}{stop[1]}", "exit": ex,
                                         "slots": k, "split": split, **m, "bench_w_spy": w, "bench_cagr": bm["cagr"],
                                         "bench_sharpe": bm["sharpe"], "excess_cagr": m["cagr"] - bm["cagr"],
                                         "trades": len(tr), "win_rate": (tr["pnl"] > 0).mean() if len(tr) else np.nan,
                                         "pf": tr.loc[tr["pnl"] > 0, "pnl"].sum() / -tr.loc[tr["pnl"] < 0, "pnl"].sum()
                                         if len(tr) and (tr["pnl"] < 0).any() else np.nan,
                                         "exposure": (E.loc[seg.index, "positions"] > 0).mean()})
                        for y, seg in eq.groupby(eq.index.year):
                            yearly.append({"key": key, "year": y, "ret": seg.iloc[-1] / seg.iloc[0] - 1})
                        curves[key] = eq
            print(f"[part2] {uname} {sname} done, {time.time() - t0:.0f}s", flush=True)
    R = pd.DataFrame(rows)
    R.to_csv(os.path.join(out, "backtest_summary.csv"), index=False)
    pd.DataFrame(yearly).to_csv(os.path.join(out, "backtest_yearly.csv"), index=False)
    # IS selection only: per universe, the best IS Sharpe among configs with >= 30 IS trades
    sel = {}
    for uname in unis:
        c = R[(R["universe"] == uname) & (R["split"] == "IS") & (R["trades"] >= 30)]
        if len(c):
            sel[uname] = c.sort_values("sharpe", ascending=False).iloc[0]["key"]
    gate = {}
    for uname, key in sel.items():
        g = R[R["key"] == key].set_index("split")
        oos = g.loc["OOS"]
        gate[uname] = {"key": key,
                       "excess_cagr_ge_1pct": bool(oos["excess_cagr"] >= 0.01),
                       "sharpe_ge_bench": bool(oos["sharpe"] >= oos["bench_sharpe"]),
                       "oos1_positive": bool(g.loc["OOS1", "cagr"] > 0) if "OOS1" in g.index else False,
                       "oos2_positive": bool(g.loc["OOS2", "cagr"] > 0) if "OOS2" in g.index else False,
                       "alpha_t_ge_1_5": bool(oos["alpha_t"] >= 1.5),
                       "oos": {k: (float(oos[k]) if isinstance(oos[k], (int, float, np.floating)) else oos[k])
                               for k in ("cagr", "sharpe", "max_dd", "bench_cagr", "bench_sharpe", "excess_cagr", "alpha_t", "trades")}}
    # sensitivity (+-20%) around each selected config: the stop distance, the target, the signature's thresholds
    sens = []
    for uname, key in sel.items():
        u, sname, st, ex, k = key.split("|")
        stop = (st[:3], float(st[3:])) if st.startswith("pct") else ("atr", float(st[3:]))
        uni = [s for s in unis[u] if s in D.col]
        for pname, vals in (("stop_mult", (0.8, 1.2)), ("tp_mult", (0.8, 1.2)), ("sig_mult", (0.8, 1.2))):
            for v in vals:
                sig = sigmat(SIG_FACTORIES[sname](v if pname == "sig_mult" else 1.0), u)
                E, T = simulate(D, uni, sig, stop, ex, int(k), params={pname: v} if pname != "sig_mult" else {})
                seg = E["equity"][E.index >= OOS_START]
                m = metrics(seg, rf, bench)
                sens.append({"key": key, "param": pname, "value": v, **{x: m.get(x) for x in ("cagr", "sharpe", "max_dd", "alpha_t")}})
    S = pd.DataFrame(sens)
    S.to_csv(os.path.join(out, "backtest_sensitivity.csv"), index=False)
    C = pd.DataFrame({k: curves[k] for k in sel.values()})
    C.to_csv(os.path.join(out, "backtest_equity_curves.csv"))
    binding = gate.get("broad_stripped", {})
    cliff = False
    if len(S) and binding:
        base = R[(R["key"] == binding["key"]) & (R["split"] == "OOS")].iloc[0]
        for _, s in S[S["key"] == binding["key"]].iterrows():
            if (s["sharpe"] is not None and base["sharpe"] > 0 and s["sharpe"] < 0.5 * base["sharpe"]) or (np.sign(s["cagr"] or 0) != np.sign(base["cagr"])):
                cliff = True
    passed = bool(binding) and all(binding[k] for k in ("excess_cagr_ge_1pct", "sharpe_ge_bench", "oos1_positive", "oos2_positive", "alpha_t_ge_1_5")) and not cliff
    summary = {"signatures_why": SIGNATURES_WHY, "selected_on_IS": sel, "gate": gate, "binding_universe": "broad_stripped",
               "no_cliff": not cliff, "PASS": passed, "configs": len(R) // 5}
    json.dump(summary, open(os.path.join(out, "summary.json"), "w"), indent=1, default=str)
    print(json.dumps(summary, indent=1, default=str))


def _regime(R):
    return R["qqq_gt_sma50"].eq(1).values[:, None]


SIG_FACTORIES = {
    "pullback": lambda m=1.0: (lambda F, R: (F["stacked"].eq(1) & F["c_sma200"].gt(0) & F["ret3d"].le(-0.01 * m)) & _regime(R)),
    "breakout": lambda m=1.0: (lambda F, R: (F["stacked"].eq(1) & F["relvol"].ge(1.2 * m) & F["c_high20"].ge(-0.03 * m)) & _regime(R)),
}
SIGNATURES = {k: f(1.0) for k, f in SIG_FACTORIES.items()}


# ------------------------------------------------------------------------------------------------------------------
def selftest():
    ok = True

    def check(name, cond):
        nonlocal ok
        print(("PASS " if cond else "FAIL ") + name)
        ok &= bool(cond)
    idx = pd.bdate_range("2020-01-01", periods=300)
    c = pd.Series(np.linspace(100, 200, 300), index=idx)
    df = pd.DataFrame({"open": c, "high": c * 1.01, "low": c * 0.99, "close": c, "volume": 1e6, "adjclose": c})
    ind = indicators(df)
    check("rising: stacked trend", ind["stacked"].iloc[-1] == 1.0)
    check("rsi14 high on a steady rise", ind["rsi14"].iloc[-1] > 90)
    check("ret5d causal", abs(ind["ret5d"].iloc[-1] - (c.iloc[-1] / c.iloc[-6] - 1)) < 1e-12)
    check("c_high20 <= 0", (ind["c_high20"].dropna() <= 1e-12).all())
    z, p = mann_whitney(np.arange(10), np.arange(10) + 100)
    check("mann-whitney separates", p < 0.001)
    z, p = mann_whitney(np.arange(20), np.arange(20))
    check("mann-whitney same: p=1", abs(p - 1) < 1e-9)
    check("split factor", split_factor_after([{"date": "2021-01-05", "ratio": 4.0}], "2021-01-04") == 4.0
          and split_factor_after([{"date": "2021-01-05", "ratio": 4.0}], "2021-01-05") == 1.0)
    check("costs: min $1", abs(costs(10, 50, False) - 1.0) < 1e-12)
    check("costs: 1% cap", abs(costs(1000, 0.05, False) - 0.5) < 1e-12)
    check("costs: sells pay SEC + TAF", costs(1000, 50, True) > costs(1000, 50, False))
    sys.exit(0 if ok else 1)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--fetch", action="store_true")
    ap.add_argument("--part1")
    ap.add_argument("--part2", action="store_true")
    ap.add_argument("--selftest", action="store_true")
    ap.add_argument("--cache", default="results/owner_swing/cache")
    ap.add_argument("--out", default="results/owner_swing")
    a = ap.parse_args()
    if a.selftest:
        selftest()
    if a.fetch:
        do_fetch(a.cache)
    if a.part1:
        part1(a.part1, a.cache, a.out)
    if a.part2:
        part2(a.cache, a.out)


if __name__ == "__main__":
    main()
