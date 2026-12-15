#!/usr/bin/env python3
"""Atlas Quant Discovery, Track C (owner & advisor's letter of 15.12.2026): read-only. Nothing here trades.

Reads the five families' committed results (results/quant_discovery/{A1,A2,A3,B1,B2}), builds:
  - correlation_matrix.csv: daily returns net of the cash rate (SHY), each family's IS-selected config, on the common
    OOS window (2023-01-03 .. 2026-12-14, where both tracks are out of sample) and on the full window (file *_full);
  - an equal-risk combined portfolio (weights 1/vol estimated on IS only, applied OOS) against a static SPY/SHY
    blend matched to its OOS vol (capped at 100% SPY);
  - the consolidated files (backtest_summary.csv, backtest_yearly.csv, backtest_sensitivity.csv,
    backtest_equity_curves.csv, summary.json), README.md (written by hand from the audits, kept in
    results/quant_discovery/README.md) and scripts/, zipped as atlas-quant-discovery-YYYYMMDD.zip.

No network: SHY's daily return comes from Track B's own files (ret - ret_excess: the idle account in SHY) and SPY's
total return from A1's benchmark curve (100% SPY, asserted).

  --run DIR      build the package from DIR (results/quant_discovery)
  --selftest     synthetic checks
"""
import argparse
import datetime as dt
import json
import math
import os
import shutil
import sys
import zipfile

import numpy as np
import pandas as pd

FAMS = ["A1", "A2", "A3", "B1", "B2"]
OOS_COMMON = ("2023-01-03", "2026-12-14")  # (both tracks out of sample: B's OOS starts 2023-01-03)
IS_COMMON = ("2016-01-04", "2020-12-31")  # (both tracks in sample: A's IS ends 2020-12-31)
DAYS = 252


def sharpe(x):
    x = pd.Series(x).dropna()
    s = x.std(ddof=1)
    return float(x.mean() / s * math.sqrt(DAYS)) if s and s > 0 else float("nan")


def cagr(r):
    r = pd.Series(r).dropna()
    if len(r) == 0:
        return float("nan")
    g = float((1 + r).prod())
    return g ** (DAYS / len(r)) - 1


def max_dd(r):
    eq = (1 + pd.Series(r).fillna(0)).cumprod()
    return float((eq / eq.cummax() - 1).min())


def nw_t(y, x, lags=5):
    """OLS y = a + b x, the intercept's Newey-West t (Bartlett, `lags`)."""
    y, x = np.asarray(y, float), np.asarray(x, float)
    X = np.column_stack([np.ones_like(x), x])
    beta, *_ = np.linalg.lstsq(X, y, rcond=None)
    u = y - X @ beta
    n = len(y)
    XtX_inv = np.linalg.inv(X.T @ X)
    S = (X * u[:, None]).T @ (X * u[:, None])
    for L in range(1, lags + 1):
        w = 1 - L / (lags + 1)
        G = (X[L:] * u[L:, None]).T @ (X[:-L] * u[:-L, None])
        S += w * (G + G.T)
    V = XtX_inv @ S @ XtX_inv
    return float(beta[0] / math.sqrt(V[0, 0])), float(beta[0] * DAYS), float(beta[1])


def vol_matched_bench(spy, shy, target_vol):
    """The static SPY/SHY daily-rebalanced blend whose vol matches target_vol (capped at 100% SPY)."""
    lo, hi = 0.0, 1.0
    if (spy.std() * math.sqrt(DAYS)) <= target_vol:
        return 1.0, spy
    for _ in range(60):
        w = (lo + hi) / 2
        v = (w * spy + (1 - w) * shy).std() * math.sqrt(DAYS)
        lo, hi = (w, hi) if v < target_vol else (lo, w)
    w = (lo + hi) / 2
    return w, w * spy + (1 - w) * shy


def load(root):
    """Each family's daily return (total, an $80k account) and net of SHY; SHY; SPY."""
    b1 = pd.read_csv(os.path.join(root, "B1", "daily_returns.csv"), parse_dates=["date"]).set_index("date")
    shy = (b1["ret"] - b1["ret_excess"]).rename("SHY")
    a1s = json.load(open(os.path.join(root, "A1", "summary.json")))
    assert abs(a1s["evaluations"]["sp500_liquid"]["bench_w_spy"] - 1.0) < 1e-9, "A1's benchmark is not 100% SPY"
    a1e = pd.read_csv(os.path.join(root, "A1", "equity_curves.csv"), parse_dates=["date"]).set_index("date")
    spy = a1e["bench_equity"].pct_change().rename("SPY")
    tot, exc = {}, {}
    for f in FAMS:
        d = pd.read_csv(os.path.join(root, f, "daily_returns.csv"), parse_dates=["date"]).set_index("date")
        tot[f] = d["ret"]
        exc[f] = d["ret_excess"] if "ret_excess" in d else None
    df_tot = pd.DataFrame(tot)
    idx = df_tot.index.intersection(shy.index).intersection(spy.index)
    df_tot, shy, spy = df_tot.loc[idx], shy.loc[idx], spy.loc[idx]
    df_exc = pd.DataFrame({f: (exc[f].loc[idx] if exc[f] is not None else df_tot[f] - shy) for f in FAMS})
    return df_tot, df_exc, shy, spy


def combo(df_exc, shy, spy, is_win, oos_win, fams=FAMS):
    is_ = df_exc.loc[is_win[0]:is_win[1], fams]
    w = 1 / is_.std()
    w = w / w.sum()
    ex = (df_exc[fams] * w).sum(axis=1)
    tot = ex + shy
    o = slice(*oos_win)
    t_o, s_o, y_o, e_o = tot.loc[o], shy.loc[o], spy.loc[o], ex.loc[o]
    vol = float(t_o.std() * math.sqrt(DAYS))
    wb, bench = vol_matched_bench(y_o, s_o, vol)
    at, aa, beta = nw_t((t_o - s_o).to_numpy(), (bench - s_o).to_numpy())
    return {
        "families": fams, "weights_is_inverse_vol": {k: round(float(v), 4) for k, v in w.items()},
        "oos_window": list(oos_win), "cagr": round(cagr(t_o), 5), "vol": round(vol, 5),
        "sharpe_excess_of_shy": round(sharpe(e_o), 3), "max_dd": round(max_dd(t_o), 5),
        "bench_w_spy": round(wb, 4), "bench_cagr": round(cagr(bench), 5),
        "bench_sharpe_excess_of_shy": round(sharpe(bench - s_o), 3),
        "excess_cagr": round(cagr(t_o) - cagr(bench), 5), "nw_alpha_t": round(at, 3), "alpha_ann": round(aa, 5),
        "beta": round(beta, 3),
    }, tot


def fam_row(root, f, audit):
    s = json.load(open(os.path.join(root, f, "summary.json")))
    row = {"family": f, "track": f[0], "builder_verdict": s.get("verdict"),
           "audit_verdict": (audit.get(f) or {}).get("verdict"), "audit_note": (audit.get(f) or {}).get("note")}
    if f[0] == "A":
        sel = s["selected_config"]
        ev = s["evaluations"][s.get("selection_universe") or next(iter(s["evaluations"]))]
        row.update(config=sel.get("key"), oos_cagr=ev["cagr"], oos_sharpe=ev["sharpe"], bench_sharpe=ev["bench_sharpe"],
                   bench_w_spy=ev["bench_w_spy"], excess_cagr=ev["excess_cagr"], nw_alpha_t=ev["alpha_t"],
                   oos_max_dd=ev["max_dd"], oos_trades=ev["trades"])
    else:
        m = s["selected_metrics"]["OOS"]["BOOK"]["fixed_1x"]
        m2 = s["selected_metrics"]["OOS"]["BOOK"]["fixed_2x"]
        row.update(config=s["selected"]["label"], oos_sharpe=m["sharpe"], oos_trades=m["trades"],
                   exp_per_contract=m["exp_per_contract"], t_per_trade=m["t_stat"], net_usd=m["net_usd"],
                   oos_max_dd_usd=m["max_dd_usd"], exp_per_contract_2x=m2["exp_per_contract"], t_2x_per_trade=m2["t_stat"])
    row["gate"] = json.dumps({k: (v.get("pass") if isinstance(v, dict) else v) for k, v in (s.get("gate") or {}).items()})
    return row, s


def build(root, out, today=None):
    today = today or dt.date.today().strftime("%Y%m%d")
    pkg = os.path.join(out, "package")
    shutil.rmtree(pkg, ignore_errors=True)
    os.makedirs(os.path.join(pkg, "scripts"))
    audit = json.load(open(os.path.join(root, "audit.json"))) if os.path.exists(os.path.join(root, "audit.json")) else {}
    df_tot, df_exc, shy, spy = load(root)

    corr_oos = df_exc.loc[OOS_COMMON[0]:OOS_COMMON[1]].corr()
    corr_oos.round(4).to_csv(os.path.join(pkg, "correlation_matrix.csv"), index_label="family")
    df_exc.corr().round(4).to_csv(os.path.join(pkg, "correlation_matrix_full.csv"), index_label="family")

    c_all, tot_all = combo(df_exc, shy, spy, IS_COMMON, OOS_COMMON)
    near = [f for f in FAMS if (audit.get(f) or {}).get("near")]
    c_near = combo(df_exc, shy, spy, IS_COMMON, OOS_COMMON, near)[0] if near else None

    rows, sums = [], {}
    for f in FAMS:
        r, s = fam_row(root, f, audit)
        rows.append(r)
        sums[f] = s
    pd.DataFrame(rows).to_csv(os.path.join(pkg, "backtest_summary.csv"), index=False)

    ys, ss = [], []
    for f in FAMS:
        y = pd.read_csv(os.path.join(root, f, "yearly.csv"))
        y.insert(0, "family", f)
        ys.append(y)
        z = pd.read_csv(os.path.join(root, f, "sensitivity.csv"))
        z.insert(0, "family", f)
        ss.append(z)
    pd.concat(ys, ignore_index=True).to_csv(os.path.join(pkg, "backtest_yearly.csv"), index=False)
    pd.concat(ss, ignore_index=True).to_csv(os.path.join(pkg, "backtest_sensitivity.csv"), index=False)

    eq = (1 + df_tot).cumprod() * 80_000
    eq["COMBO_equal_risk"] = (1 + tot_all.fillna(0)).cumprod() * 80_000
    eq["SPY_TR"] = (1 + spy.fillna(0)).cumprod() * 80_000
    eq["SHY_TR"] = (1 + shy.fillna(0)).cumprod() * 80_000
    eq.round(2).to_csv(os.path.join(pkg, "backtest_equity_curves.csv"), index_label="date")

    summary = {
        "study": "Atlas Quant Discovery Suite (owner & advisor, 15.12.2026)", "generated": dt.datetime.now(dt.timezone.utc).isoformat(),
        "families": {f: {"selected": (sums[f].get("selected_config") or sums[f].get("selected")),
                         "builder_verdict": sums[f].get("verdict"), "gate": sums[f].get("gate"),
                         "audit": audit.get(f), "hindsight_best": sums[f].get("hindsight_best") or sums[f].get("hindsight_best_oos"),
                         "splits": sums[f].get("splits")} for f in FAMS},
        "b2_post_publication": sums["B2"]["selected_metrics"].get("OOS_post"),
        "correlation_oos_common": {"window": list(OOS_COMMON), "matrix": corr_oos.round(4).to_dict()},
        "combo_all_five_equal_risk": c_all, "combo_near_pass": c_near,
        "cash_and_benchmark_sources": "SHY daily from Track B (idle account), SPY total return from A1's 100% SPY benchmark",
    }
    json.dump(summary, open(os.path.join(pkg, "summary.json"), "w"), indent=1, default=str)

    readme = os.path.join(root, "README.md")
    if os.path.exists(readme):
        shutil.copy(readme, os.path.join(pkg, "README.md"))
    for fn in ("research_quant_a.py", "research_quant_b.py", "research_quant_c.py", "research_dna_scalp.py"):
        p = os.path.join("scripts", fn)
        if os.path.exists(p):
            shutil.copy(p, os.path.join(pkg, "scripts", fn))
    for f in FAMS:  # (each family's own files too, as committed)
        shutil.copytree(os.path.join(root, f), os.path.join(pkg, "families", f))
    for fn in ("TRACK_A_NOTES.md", "TRACK_B_NOTES.md", "audit.json"):
        if os.path.exists(os.path.join(root, fn)):
            shutil.copy(os.path.join(root, fn), os.path.join(pkg, fn))

    zp = os.path.join(out, f"atlas-quant-discovery-{today}.zip")
    with zipfile.ZipFile(zp, "w", zipfile.ZIP_DEFLATED) as z:
        for d, _, files in os.walk(pkg):
            for fn in sorted(files):
                full = os.path.join(d, fn)
                z.write(full, os.path.relpath(full, pkg))
    print(json.dumps({"zip": zp, "combo_all": c_all, "combo_near": c_near}, indent=1, default=str))
    return zp, c_all


def selftest():
    rng = np.random.default_rng(7)
    n = 2000
    idx = pd.bdate_range("2016-01-04", periods=n)
    spy = pd.Series(rng.normal(0.0004, 0.011, n), idx)
    shy = pd.Series(np.full(n, 0.00008), idx)
    # vol-matched benchmark hits its target
    w, b = vol_matched_bench(spy, shy, 0.08)
    assert abs(b.std() * math.sqrt(DAYS) - 0.08) < 1e-4 and 0 < w < 1, w
    w1, _ = vol_matched_bench(spy, shy, 0.5)
    assert w1 == 1.0
    # NW intercept t: zero alpha ~ |t| small; a planted alpha is found
    x = rng.normal(0, 0.01, n)
    y0 = 0.5 * x + rng.normal(0, 0.005, n)
    t0, _, b0 = nw_t(y0, x)
    assert abs(t0) < 3 and abs(b0 - 0.5) < 0.05, (t0, b0)
    t1, a1, _ = nw_t(y0 + 0.001, x)
    assert t1 > 5 and abs(a1 - 0.252) < 0.05, (t1, a1)
    # combo: inverse-vol weights from IS only (changing OOS data does not move them)
    df = pd.DataFrame({"A1": rng.normal(0, 0.01, n), "A2": rng.normal(0, 0.02, n), "A3": rng.normal(0, 0.005, n),
                       "B1": rng.normal(0, 0.002, n), "B2": rng.normal(0, 0.003, n)}, idx)
    c1, _ = combo(df, shy, spy, ("2016-01-04", "2020-12-31"), ("2021-01-01", "2030-01-01"))
    df2 = df.copy()
    df2.loc["2021-01-01":] *= 3
    c2, _ = combo(df2, shy, spy, ("2016-01-04", "2020-12-31"), ("2021-01-01", "2030-01-01"))
    assert c1["weights_is_inverse_vol"] == c2["weights_is_inverse_vol"]
    ws = c1["weights_is_inverse_vol"]
    assert ws["A3"] > ws["A1"] > ws["A2"] and abs(sum(ws.values()) - 1) < 1e-3
    assert abs(cagr(pd.Series([0.01] * 252)) - (1.01 ** 252 - 1)) < 1e-9
    assert abs(max_dd(pd.Series([0.1, -0.5, 0.2])) + 0.5) < 1e-12
    print("selftest ok")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--selftest", action="store_true")
    ap.add_argument("--run", default=None)
    a = ap.parse_args()
    if a.selftest:
        selftest()
    if a.run:
        build(a.run, a.run)
    if not (a.selftest or a.run):
        ap.print_help()
        sys.exit(2)
