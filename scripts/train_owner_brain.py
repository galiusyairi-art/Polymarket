#!/usr/bin/env python3
"""The owner brain ("מוח הבעלים"), Part 3 of the owner & advisor's spec of 18.12.2026: the offline imitation training.

Run on demand after >= 20 trading days or >= 50 closed owner trades:

    python3 scripts/train_owner_brain.py owner-brain-YYYYMMDD.zip [--out DIR] [--min-days 20] [--force]

The input is the export zip (it holds `owner_brain_events.csv`, polybot/owner_brain_schema.md) or that CSV itself.
The output is a human-readable report (markdown, also printed) and a JSON of the extracted rules.

Interpretable models only, on a strictly chronological split by trading day (the earliest 60% of days train, the
latest 40% are a locked test; never a random shuffle): an L2 and an L1 regularized logistic regression and a shallow
decision tree (depth <= 3, >= 10 rows a leaf) for three sub-decisions:
  1. selection  P(ARM / ENTER):  ARM + ENTRY_MANUAL_ICON  vs  UNARMED_PEER + IGNORED_SIGNAL;
  2. quality    P(WIN | ENTER):  the owner's entries with a known o_win, target o_win;
  3. management two binary models, P(CLOSE | HOLD): MANUAL_CLOSE vs HOLD_TICK, and P(ADD | HOLD): MANUAL_ADD vs HOLD_TICK.
Imputation (train median), missing indicators and standardization use the train rows only.

Only numpy (in requirements.txt); scikit-learn is not needed: the logistic regressions (Newton steps for L2, proximal
gradient for L1), the tree (weighted Gini CART) and the AUC are written here. It reads files only: no orders, no network.
"""
from __future__ import annotations

import argparse
import csv
import io
import json
import math
import os
import sys
import zipfile
from datetime import datetime, timezone

import numpy as np

EVENTS_CSV = "owner_brain_events.csv"
TRAIN_FRAC = 0.6
MIN_TRAIN_ROWS = 30
TREE_MAX_DEPTH = 3
TREE_MIN_LEAF = 10
L2_LAMBDA = 0.05          # mean log-loss + lam/2 * |w|^2 on standardized features (intercept not penalized)
L1_LAMBDA = 0.01          # mean log-loss + lam * |w|_1
FIDELITY_AUC = 0.65
RANDOM_DRAWS = 1000

SELECTION_POS = ("ARM", "ENTRY_MANUAL_ICON")
SELECTION_NEG = ("UNARMED_PEER", "IGNORED_SIGNAL")
ENTRY_TYPES = ("ENTRY_ARMED_FLOOR", "ENTRY_MANUAL_ICON")
TRADE_CONTEXT = ("time_in_trade_sec", "unrealized_pnl_pct", "adds_so_far", "dist_to_stop_pct",
                 "new_floor_formed_since_entry", "ceiling_fired_since_entry")


# ---------------------------------------------------------------- reading

def _read_csv_text(fh) -> list[dict]:
    return [dict(r) for r in csv.DictReader(fh)]


def load_events(path: str) -> list[dict]:
    """The events' rows from the export zip or the CSV, sorted by day and time; rows without a day are dropped."""
    if zipfile.is_zipfile(path):
        with zipfile.ZipFile(path) as zf:
            names = [n for n in zf.namelist() if n.replace("\\", "/").rsplit("/", 1)[-1] == EVENTS_CSV]
            if not names:
                raise ValueError(f"{os.path.basename(path)} does not hold {EVENTS_CSV}")
            with zf.open(names[0]) as raw:
                rows = _read_csv_text(io.TextIOWrapper(raw, encoding="utf-8-sig", newline=""))
    else:
        with open(path, encoding="utf-8-sig", newline="") as fh:
            rows = _read_csv_text(fh)
    out = []
    for r in rows:
        r = {k: (v or "").strip() for k, v in r.items() if k is not None}
        day = r.get("day") or r.get("time_ny", "")[:10]
        if not day and r.get("ts"):
            try:
                from zoneinfo import ZoneInfo
                day = datetime.fromtimestamp(float(r["ts"]), ZoneInfo("America/New_York")).strftime("%Y-%m-%d")
            except Exception:
                day = ""
        if not day:
            continue
        r["day"] = day
        out.append(r)
    out.sort(key=lambda r: (r["day"], _num(r.get("ts")) if not math.isnan(_num(r.get("ts"))) else 0.0,
                            _num(r.get("id")) if not math.isnan(_num(r.get("id"))) else 0.0))
    return out


def _num(v) -> float:
    if v is None:
        return math.nan
    s = str(v).strip()
    if not s:
        return math.nan
    low = s.lower()
    if low in ("true", "yes"):
        return 1.0
    if low in ("false", "no"):
        return 0.0
    try:
        x = float(s)
    except ValueError:
        return math.nan
    return x if math.isfinite(x) else math.nan


def _col(rows: list[dict], c: str) -> np.ndarray:
    return np.array([_num(r.get(c)) for r in rows], dtype=float)


def split_days(days) -> tuple[list[str], list[str]]:
    """The earliest 60% of the trading days train, the latest 40% test (at least one day each when there are two)."""
    ds = sorted(set(days))
    if len(ds) < 2:
        return ds, []
    k = min(max(int(round(TRAIN_FRAC * len(ds))), 1), len(ds) - 1)
    return ds[:k], ds[k:]


def closed_owner_trades(rows: list[dict]) -> int:
    return sum(1 for r in rows if r.get("event_type") in ENTRY_TYPES
               and not (math.isnan(_num(r.get("o_pnl_usd"))) and math.isnan(_num(r.get("o_win")))))


# ---------------------------------------------------------------- design matrix (train statistics only)

def build_design(train_rows: list[dict], test_rows: list[dict], columns: list[str]):
    """Imputed (train median) features with missing indicators, constant train columns dropped; returns
    (descriptors, X_train_raw, X_test_raw, mean, std). A column with a non-numeric value in train is one-hot."""
    descs, tr_cols, te_cols = [], [], []
    for c in columns:
        vals = [r.get(c, "") for r in train_rows]
        nonempty = [v for v in vals if v != ""]
        if not nonempty:
            continue
        if any(math.isnan(_num(v)) for v in nonempty):            # categorical (f_last_pattern)
            for cat in sorted(set(nonempty)):
                descs.append({"name": f"{c}={cat}", "kind": "onehot", "source": c, "value": cat})
                tr_cols.append(np.array([1.0 if r.get(c, "") == cat else 0.0 for r in train_rows]))
                te_cols.append(np.array([1.0 if r.get(c, "") == cat else 0.0 for r in test_rows]))
            continue
        tr, te = _col(train_rows, c), _col(test_rows, c)
        miss = np.isnan(tr)
        med = float(np.nanmedian(tr))
        descs.append({"name": c, "kind": "numeric", "source": c, "median": med})
        tr_cols.append(np.where(miss, med, tr))
        te_cols.append(np.where(np.isnan(te), med, te))
        if 0.0 < miss.mean() < 1.0:
            descs.append({"name": f"{c}__missing", "kind": "missing", "source": c})
            tr_cols.append(miss.astype(float))
            te_cols.append(np.isnan(te).astype(float))
    n_tr, n_te = len(train_rows), len(test_rows)
    Xtr = np.column_stack(tr_cols) if tr_cols else np.zeros((n_tr, 0))
    Xte = np.column_stack(te_cols) if te_cols else np.zeros((n_te, 0))
    keep = Xtr.std(axis=0) > 1e-12 if Xtr.shape[1] else np.zeros(0, dtype=bool)
    descs = [d for d, k in zip(descs, keep) if k]
    Xtr, Xte = Xtr[:, keep], Xte[:, keep]
    mean, std = Xtr.mean(axis=0), Xtr.std(axis=0)
    return descs, Xtr, Xte, mean, std


# ---------------------------------------------------------------- models (numpy)

def _sigmoid(z):
    return 0.5 * (1.0 + np.tanh(0.5 * z))


def fit_logreg_l2(X, y, w, lam=L2_LAMBDA, iters=100):
    """Weighted mean log-loss + lam/2*|beta|^2 (no intercept penalty), Newton steps. Returns [intercept, coefs...]."""
    n, p = X.shape
    Xb = np.hstack([np.ones((n, 1)), X])
    sw = w / w.sum()
    pen = np.full(p + 1, lam)
    pen[0] = 1e-8
    beta = np.zeros(p + 1)
    for _ in range(iters):
        prob = _sigmoid(Xb @ beta)
        grad = Xb.T @ (sw * (prob - y)) + pen * beta
        H = (Xb * (sw * prob * (1 - prob))[:, None]).T @ Xb + np.diag(pen)
        try:
            step = np.linalg.solve(H, grad)
        except np.linalg.LinAlgError:
            step = np.linalg.lstsq(H, grad, rcond=None)[0]
        beta -= step
        if np.max(np.abs(step)) < 1e-9:
            break
    return beta


def fit_logreg_l1(X, y, w, lam=L1_LAMBDA, iters=3000):
    """Weighted mean log-loss + lam*|beta|_1 (no intercept penalty), FISTA (proximal gradient)."""
    n, p = X.shape
    Xb = np.hstack([np.ones((n, 1)), X])
    sw = w / w.sum()
    L = 0.25 * float(np.linalg.eigvalsh((Xb * sw[:, None]).T @ Xb).max()) + 1e-12
    beta = np.zeros(p + 1)
    z = beta.copy()
    t = 1.0
    for _ in range(iters):
        grad = Xb.T @ (sw * (_sigmoid(Xb @ z) - y))
        nb = z - grad / L
        nb[1:] = np.sign(nb[1:]) * np.maximum(np.abs(nb[1:]) - lam / L, 0.0)
        tn = (1 + math.sqrt(1 + 4 * t * t)) / 2
        z = nb + ((t - 1) / tn) * (nb - beta)
        if np.max(np.abs(nb - beta)) < 1e-8:
            beta = nb
            break
        beta, t = nb, tn
    return beta


def predict_logreg(beta, X):
    return _sigmoid(beta[0] + X @ beta[1:])


def fit_tree(X, y, w, names, depth=0, max_depth=TREE_MAX_DEPTH, min_leaf=TREE_MIN_LEAF):
    """Weighted Gini CART on the raw (imputed) values, so the thresholds read in the features' own units."""
    W = float(w.sum())
    WY = float((w * y).sum())
    p = WY / W if W > 0 else 0.0
    node = {"n": int(len(y)), "pos": int(y.sum()), "p": p}
    n = len(y)
    if depth >= max_depth or n < 2 * min_leaf or p <= 0.0 or p >= 1.0:
        return node
    parent = 2 * p * (1 - p)
    best = None
    for j in range(X.shape[1]):
        order = np.argsort(X[:, j], kind="mergesort")
        xs, ys, ws = X[order, j], y[order], w[order]
        cw, cwy = np.cumsum(ws), np.cumsum(ws * ys)
        idx = np.arange(min_leaf - 1, n - min_leaf)
        idx = idx[xs[idx] < xs[idx + 1]]
        if not len(idx):
            continue
        wl = cw[idx]
        wr = W - wl
        ok = (wl > 0) & (wr > 0)
        idx, wl, wr = idx[ok], wl[ok], wr[ok]
        if not len(idx):
            continue
        pl = cwy[idx] / wl
        pr = (WY - cwy[idx]) / wr
        imp = (wl * 2 * pl * (1 - pl) + wr * 2 * pr * (1 - pr)) / W
        k = int(np.argmin(imp))
        if best is None or imp[k] < best[0] - 1e-15:
            best = (float(imp[k]), j, float((xs[idx[k]] + xs[idx[k] + 1]) / 2.0))
    if best is None or best[0] >= parent - 1e-12:
        return node
    _, j, thr = best
    left = X[:, j] <= thr
    node.update({"feature": names[j], "feature_index": j, "threshold": thr,
                 "left": fit_tree(X[left], y[left], w[left], names, depth + 1, max_depth, min_leaf),
                 "right": fit_tree(X[~left], y[~left], w[~left], names, depth + 1, max_depth, min_leaf)})
    return node


def predict_tree(node, X):
    out = np.empty(len(X))
    if "feature" not in node:
        out[:] = node["p"]
        return out
    left = X[:, node["feature_index"]] <= node["threshold"]
    out[left] = predict_tree(node["left"], X[left])
    out[~left] = predict_tree(node["right"], X[~left])
    return out


def tree_text(node, label, indent=0) -> list[str]:
    pad = "    " * indent
    if "feature" not in node:
        return [f"{pad}→ {label} = {node['p']:.2f}  (n={node['n']}, positives={node['pos']})"]
    thr = _fmt_thr(node["threshold"])
    return ([f"{pad}if {node['feature']} <= {thr}:"] + tree_text(node["left"], label, indent + 1)
            + [f"{pad}else:  # {node['feature']} > {thr}"] + tree_text(node["right"], label, indent + 1))


def _fmt_thr(x: float) -> str:
    return f"{x:.6g}"


def auc_score(y, s) -> float:
    y = np.asarray(y)
    n1 = int((y == 1).sum())
    n0 = len(y) - n1
    if n1 == 0 or n0 == 0:
        return math.nan
    _, inv, counts = np.unique(np.asarray(s, dtype=float), return_inverse=True, return_counts=True)
    ranks = (np.cumsum(counts) - (counts - 1) / 2.0)[inv]
    return float((ranks[y == 1].sum() - n1 * (n1 + 1) / 2.0) / (n1 * n0))


def classification(y, s, thr=0.5) -> dict:
    pred = s > thr
    tp = int((pred & (y == 1)).sum())
    fp = int((pred & (y == 0)).sum())
    fn = int((~pred & (y == 1)).sum())
    return {"auc": auc_score(y, s),
            "precision": tp / (tp + fp) if tp + fp else math.nan,
            "recall": tp / (tp + fn) if tp + fn else math.nan,
            "n": int(len(y)), "positives": int(y.sum()), "predicted_positive": int(pred.sum())}


def _balanced_weights(y):
    n1 = y.sum()
    n0 = len(y) - n1
    return np.where(y == 1, len(y) / (2.0 * n1), len(y) / (2.0 * n0))


def _top(beta, names, k=5):
    coefs = beta[1:]
    order = np.argsort(-np.abs(coefs), kind="mergesort")
    return [{"feature": names[i], "coef": float(coefs[i]), "sign": "+" if coefs[i] > 0 else "-"}
            for i in order[:k] if abs(coefs[i]) > 0]


# ---------------------------------------------------------------- one sub-decision

def run_model(key, title, label, train_rows, test_rows, target, columns, balanced) -> dict:
    """target(row) -> 0/1. Fits L2, L1 and the tree; skipped (never raised) when the rows are too few."""
    res = {"key": key, "title": title, "label": label, "n_train": len(train_rows), "n_test": len(test_rows),
           "class_weights": "balanced" if balanced else "none"}
    ytr = np.array([target(r) for r in train_rows], dtype=float)
    yte = np.array([target(r) for r in test_rows], dtype=float)
    res["train_positives"], res["test_positives"] = int(ytr.sum()), int(yte.sum())
    problems = []
    if len(train_rows) < MIN_TRAIN_ROWS:
        problems.append(f"{len(train_rows)} train rows (< {MIN_TRAIN_ROWS})")
    if len(set(ytr.tolist())) < 2:
        problems.append("a single class in train")
    if len(set(yte.tolist())) < 2:
        problems.append("a single class (or no rows) in test")
    if problems:
        res.update(status="skipped", reason="too few rows: " + "; ".join(problems))
        return res
    descs, Xtr, Xte, mean, std = build_design(train_rows, test_rows, columns)
    if not descs:
        res.update(status="skipped", reason="too few rows: no feature has a value in train")
        return res
    names = [d["name"] for d in descs]
    Ztr, Zte = (Xtr - mean) / std, (Xte - mean) / std
    w = _balanced_weights(ytr) if balanced else np.ones(len(ytr))
    b2 = fit_logreg_l2(Ztr, ytr, w)
    b1 = fit_logreg_l1(Ztr, ytr, w)
    tree = fit_tree(Xtr, ytr, w, names)
    s2, s1, st = predict_logreg(b2, Zte), predict_logreg(b1, Zte), predict_tree(tree, Xte)
    res.update(status="ok", features=descs, mean=mean.tolist(), std=std.tolist(),
               l2={"lambda": L2_LAMBDA, "intercept": float(b2[0]),
                   "coefs": dict(zip(names, map(float, b2[1:]))), "top5": _top(b2, names),
                   "train_auc": auc_score(ytr, predict_logreg(b2, Ztr)), "oos": classification(yte, s2)},
               l1={"lambda": L1_LAMBDA, "intercept": float(b1[0]),
                   "coefs": dict(zip(names, map(float, b1[1:]))), "top5": _top(b1, names),
                   "nonzero": int((np.abs(b1[1:]) > 0).sum()),
                   "train_auc": auc_score(ytr, predict_logreg(b1, Ztr)), "oos": classification(yte, s1)},
               tree={"max_depth": TREE_MAX_DEPTH, "min_samples_leaf": TREE_MIN_LEAF, "root": tree,
                     "text": tree_text(tree, label), "train_auc": auc_score(ytr, predict_tree(tree, Xtr)),
                     "oos": classification(yte, st)})
    res["_scores"] = {"l2": s2, "l1": s1, "tree": st}
    return res


# ---------------------------------------------------------------- P&L

def _pnl_stats(rows) -> dict:
    pnl = np.array([_num(r.get("o_pnl_usd")) for r in rows])
    win = np.array([_num(r.get("o_win")) for r in rows])
    pnl, win = pnl[~np.isnan(pnl)], win[~np.isnan(win)]
    return {"n": int(len(pnl)), "win_rate": float(win.mean()) if len(win) else math.nan,
            "mean_pnl_usd": float(pnl.mean()) if len(pnl) else math.nan,
            "sum_pnl_usd": float(pnl.sum()) if len(pnl) else 0.0}


def entry_source_compare(train_entries, test_entries) -> dict:
    out = {}
    for split, rows in (("train", train_entries), ("test", test_entries)):
        for et in ENTRY_TYPES:
            out[f"{split}:{et}"] = _pnl_stats([r for r in rows if r.get("event_type") == et])
    return out


def simulate_pnl(test_rows, scores, extra_cost_usd, seed, draws=RANDOM_DRAWS) -> dict:
    """Only the test entries the model scores above 0.5, against all of them and a random subset of the same size."""
    pnl = np.array([_num(r.get("o_pnl_usd")) for r in test_rows])
    known = ~np.isnan(pnl)
    pnl, s = pnl[known] - extra_cost_usd, np.asarray(scores)[known]
    sel = s > 0.5
    k = int(sel.sum())
    out = {"pool": int(len(pnl)), "selected": k, "extra_cost_usd_per_trade": extra_cost_usd,
           "selected_sum_usd": float(pnl[sel].sum()), "all_sum_usd": float(pnl.sum()),
           "selected_expectancy_usd": float(pnl[sel].mean()) if k else math.nan,
           "all_expectancy_usd": float(pnl.mean()) if len(pnl) else math.nan}
    if k and len(pnl):
        rng = np.random.default_rng(seed)
        sums = np.array([pnl[rng.choice(len(pnl), size=k, replace=False)].sum() for _ in range(draws)])
        out.update(random_mean_usd=float(sums.mean()), random_p5_usd=float(np.percentile(sums, 5)),
                   random_p95_usd=float(np.percentile(sums, 95)), random_draws=draws,
                   beats_random_share=float((pnl[sel].sum() > sums).mean()))
    return out


# ---------------------------------------------------------------- the whole run

def analyse(rows: list[dict], extra_cost_usd=0.0, seed=7) -> dict:
    train_days, test_days = split_days(r["day"] for r in rows)
    tr_set = set(train_days)
    train = [r for r in rows if r["day"] in tr_set]
    test = [r for r in rows if r["day"] not in tr_set]
    header = list(rows[0].keys()) if rows else []
    fcols = [c for c in header if c.startswith("f_")]
    counts, modes = {}, {}
    for r in rows:
        counts[r.get("event_type", "")] = counts.get(r.get("event_type", ""), 0) + 1
        if r.get("event_type") in ENTRY_TYPES:
            modes[r.get("mode") or "?"] = modes.get(r.get("mode") or "?", 0) + 1
    rep = {"generated_utc": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S"),
           "rows": len(rows), "trading_days": len(train_days) + len(test_days),
           "train_days": train_days, "test_days": test_days,
           "closed_owner_trades": closed_owner_trades(rows), "event_counts": counts, "entry_modes": modes,
           "feature_columns": fcols, "models": {}}

    def sub(rs, types):
        return [r for r in rs if r.get("event_type") in types]

    sel_types = SELECTION_POS + SELECTION_NEG
    rep["models"]["selection"] = run_model(
        "selection", "Selection model — P(ARM / ENTER)", "P(ARM/ENTER)", sub(train, sel_types), sub(test, sel_types),
        lambda r: 1.0 if r.get("event_type") in SELECTION_POS else 0.0, fcols, balanced=True)

    def has_win(r):
        return r.get("event_type") in ENTRY_TYPES and _num(r.get("o_win")) in (0.0, 1.0)
    q_tr, q_te = [r for r in train if has_win(r)], [r for r in test if has_win(r)]
    q = run_model("quality", "Quality filter — P(WIN | ENTER)", "P(WIN)", q_tr, q_te,
                  lambda r: _num(r.get("o_win")), fcols, balanced=False)
    rep["entry_source"] = entry_source_compare(sub(train, ENTRY_TYPES), sub(test, ENTRY_TYPES))
    if q["status"] == "ok":
        q["sim"] = {m: simulate_pnl(q_te, q["_scores"][m], extra_cost_usd, seed) for m in ("l2", "l1", "tree")}
    rep["models"]["quality"] = q

    mcols = fcols + [c for c in TRADE_CONTEXT if c in header]
    for key, act, title in (("close", "MANUAL_CLOSE", "Management — P(CLOSE | HOLD)"),
                            ("add", "MANUAL_ADD", "Management — P(ADD | HOLD)")):
        types = (act, "HOLD_TICK")
        rep["models"][key] = run_model(key, title, f"P({key.upper()})", sub(train, types), sub(test, types),
                                       lambda r, a=act: 1.0 if r.get("event_type") == a else 0.0, mcols,
                                       balanced=True)

    s = rep["models"]["selection"]
    auc = s["l2"]["oos"]["auc"] if s["status"] == "ok" else math.nan
    fidelity = bool(s["status"] == "ok" and not math.isnan(auc) and auc >= FIDELITY_AUC)
    sim = q.get("sim", {}).get("l2", {})
    exp = sim.get("selected_expectancy_usd", math.nan)
    profit = bool(q["status"] == "ok" and sim.get("selected", 0) > 0 and not math.isnan(exp) and exp > 0)
    rep["verdict"] = {"behavioral_fidelity": fidelity, "selection_oos_auc": auc, "fidelity_threshold": FIDELITY_AUC,
                      "profitability": profit, "quality_selected_trades": sim.get("selected", 0),
                      "quality_oos_expectancy_usd": exp, "pass": fidelity and profit,
                      "next_step": ("Shadow Twin: the extracted rules alongside the owner for 2-3 weeks, ZERO real "
                                    "orders; real money only after that and only with the owner's explicit confirmation"
                                    if fidelity and profit else "keep collecting; run again with more days")}
    return rep


# ---------------------------------------------------------------- report

def _f(x, nd=3, money=False):
    if x is None or (isinstance(x, float) and math.isnan(x)):
        return "—"
    return (f"-${-x:,.2f}" if x < 0 else f"${x:,.2f}") if money else f"{x:.{nd}f}"


def _model_md(m) -> list[str]:
    L = [f"## {m['title']}", "",
         f"שורות: אימון {m['n_train']} (חיוביות {m['train_positives']}), מבחן נעול {m['n_test']} "
         f"(חיוביות {m['test_positives']}). משקלי מחלקות: {m['class_weights']}.", ""]
    if m["status"] != "ok":
        return L + [f"**דולג (skipped) — {m['reason']}.** המודל לא אומן; צריך עוד נתונים.", ""]
    for key, name in (("l2", "Logistic L2"), ("l1", "Logistic L1")):
        lm = m[key]
        extra = f", {lm['nonzero']} מקדמים שונים מאפס" if key == "l1" else ""
        L += [f"### {name} (λ={lm['lambda']}{extra}) — 5 התכונות המובילות (מקדם על תכונה מתוקננת)", "",
              "| # | תכונה | מקדם | כיוון |", "|---|---|---|---|"]
        for i, t in enumerate(lm["top5"], 1):
            L.append(f"| {i} | `{t['feature']}` | {t['coef']:+.3f} | {'מעלה' if t['sign'] == '+' else 'מוריד'} |")
        if not lm["top5"]:
            L.append("| — | (כל המקדמים אפס) | | |")
        L.append("")
    L += [f"### Decision tree (max_depth={m['tree']['max_depth']}, min_samples_leaf={m['tree']['min_samples_leaf']})",
          "", "הספים בערכי התכונה עצמה (אחרי השלמה בחציון של האימון):", "", "```"] + m["tree"]["text"] + ["```", ""]
    L += ["### ביצועים מחוץ למדגם (מבחן נעול, סף 0.5)", "",
          "| מודל | AUC אימון | AUC מבחן | precision | recall | ניבוי חיובי / n |", "|---|---|---|---|---|---|"]
    for key, name in (("l2", "Logistic L2"), ("l1", "Logistic L1"), ("tree", "Tree")):
        o = m[key]["oos"]
        L.append(f"| {name} | {_f(m[key]['train_auc'])} | {_f(o['auc'])} | {_f(o['precision'])} | "
                 f"{_f(o['recall'])} | {o['predicted_positive']} / {o['n']} |")
    L.append("")
    return L


def render_report(rep: dict, source: str) -> str:
    L = ["# מוח הבעלים — דוח אימון לא-מקוון (owner brain offline report)", "",
         f"נוצר {rep['generated_utc']} UTC · קלט: `{source}` · {rep['rows']} אירועים", "",
         "## הנתונים והחלוקה", ""]
    tr, te = rep["train_days"], rep["test_days"]
    L.append(f"- ימי מסחר: {rep['trading_days']}; עסקאות סגורות של הבעלים: {rep['closed_owner_trades']}.")
    L.append(f"- אימון: {len(tr)} ימים ({tr[0] if tr else '—'} עד {tr[-1] if tr else '—'}); "
             f"מבחן נעול: {len(te)} ימים ({te[0] if te else '—'} עד {te[-1] if te else '—'}).")
    L.append("- החלוקה כרונולוגית לפי `day` בלבד: 60% הימים המוקדמים לאימון, 40% המאוחרים למבחן; בלי ערבוב אקראי. "
             "השלמת חסרים (חציון), מחווני חסר ותקנון — מנתוני האימון בלבד.")
    L.append("- אירועים: " + ", ".join(f"{k or '?'} {v}" for k, v in sorted(rep["event_counts"].items())) + ".")
    if rep["entry_modes"]:
        L.append("- כניסות לפי מצב: " + ", ".join(f"{k} {v}" for k, v in sorted(rep["entry_modes"].items())) +
                 " (המודלים לומדים את החלטות הבעלים מכל המצבים יחד).")
    L.append("")
    m = rep["models"]
    L += _model_md(m["selection"])
    L += _model_md(m["quality"])
    L += ["### ARMED_FLOOR מול MANUAL_ICON — תוחלת", "",
          "| חלק | מקור כניסה | n | אחוז הצלחה | ממוצע P&L | סך P&L |", "|---|---|---|---|---|---|"]
    for k, v in rep["entry_source"].items():
        split, et = k.split(":")
        L.append(f"| {'אימון' if split == 'train' else 'מבחן'} | {et} | {v['n']} | "
                 f"{_f(v['win_rate'] * 100 if not math.isnan(v['win_rate']) else math.nan, 1)}% | "
                 f"{_f(v['mean_pnl_usd'], money=True)} | {_f(v['sum_pnl_usd'], money=True)} |")
    L.append("")
    q = m["quality"]
    if q["status"] == "ok":
        L += ["### P&L מדומה מחוץ למדגם (רק כניסות שהמודל נותן להן מעל 0.5)", "",
              "| מודל | נבחרו / מאגר | סך נבחרות | תוחלת לעסקה | לקחת הכול | אקראי באותו גודל (ממוצע, 5%–95%) |",
              "|---|---|---|---|---|---|"]
        for key, name in (("l2", "Logistic L2"), ("l1", "Logistic L1"), ("tree", "Tree")):
            s = q["sim"][key]
            rnd = (f"{_f(s.get('random_mean_usd'), money=True)} ({_f(s.get('random_p5_usd'), money=True)} – "
                   f"{_f(s.get('random_p95_usd'), money=True)})" if "random_mean_usd" in s else "—")
            L.append(f"| {name} | {s['selected']} / {s['pool']} | {_f(s['selected_sum_usd'], money=True)} | "
                     f"{_f(s['selected_expectancy_usd'], money=True)} | {_f(s['all_sum_usd'], money=True)} | {rnd} |")
        L += ["", f"`o_pnl_usd` נטו אחרי עמלת IBKR כשידועה; עלות נוספת לעסקה שהופחתה: "
                  f"${q['sim']['l2']['extra_cost_usd_per_trade']:.2f}.", ""]
    L += ["מודל הניהול: שני מודלים בינאריים נפרדים — MANUAL_CLOSE מול HOLD_TICK, ו-MANUAL_ADD מול HOLD_TICK "
          "(תכונות `f_*` ועוד הקשר העסקה: " + ", ".join(f"`{c}`" for c in TRADE_CONTEXT) + ").", ""]
    L += _model_md(m["close"])
    L += _model_md(m["add"])
    v = rep["verdict"]
    L += ["## הכרעת סיום (Graduation verdict)", "",
          f"1. **Behavioral Fidelity:** {'PASS' if v['behavioral_fidelity'] else 'FAIL'} — AUC מחוץ למדגם של מודל "
          f"הבחירה (Logistic L2) = {_f(v['selection_oos_auc'])}, נדרש ≥ {v['fidelity_threshold']}.",
          f"2. **Profitability:** {'PASS' if v['profitability'] else 'FAIL'} — תוחלת נטו מחוץ למדגם של הכניסות "
          f"שמסנן האיכות (Logistic L2) בחר = {_f(v['quality_oos_expectancy_usd'], money=True)} "
          f"על {v['quality_selected_trades']} עסקאות, נדרש > 0.",
          ""]
    if v["pass"]:
        L.append("**Verdict: PASS.** הצעד הבא: Shadow Twin — הכללים רצים לצד הבעלים 2–3 שבועות, אפס פקודות אמיתיות, "
                 "ומשווים הסכמה ו-P&L על ציטוטים חיים. כסף אמיתי רק אחרי זה, ורק באישור מפורש של הבעלים.")
    else:
        L.append("**Verdict: NOT YET.** ממשיכים לאסוף נתונים ומריצים שוב; אין מעבר ל-Shadow Twin.")
    L += ["", "## הערות", "",
          "1. מודלים פרשניים בלבד, על מדגם קטן: יש לקרוא את המקדמים והספים ככיוון, לא כחוק.",
          "2. במודלים של בחירה וניהול המחלקות מאוזנות במשקלים (האירוע נדיר מול עמיתים / HOLD_TICK), לכן הציון "
          "אינו הסתברות כיול; AUC אינו מושפע מזה.",
          "3. מבחן נעול אחד; AUC ו-P&L על מעט ימים רועשים מאוד.", ""]
    return "\n".join(L)


def _clean(o):
    if isinstance(o, dict):
        return {k: _clean(v) for k, v in o.items() if not k.startswith("_")}
    if isinstance(o, (list, tuple)):
        return [_clean(v) for v in o]
    if isinstance(o, (np.floating, float)):
        x = float(o)
        return None if math.isnan(x) or math.isinf(x) else x
    if isinstance(o, np.integer):
        return int(o)
    if isinstance(o, np.bool_):
        return bool(o)
    return o


# ---------------------------------------------------------------- CLI

def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="The owner brain's offline imitation training (read only).")
    ap.add_argument("input", help="owner-brain-YYYYMMDD.zip or owner_brain_events.csv")
    ap.add_argument("--out", help="the report's directory (default: the input's directory)")
    ap.add_argument("--min-days", type=int, default=20, help="trading days needed without --force (default 20)")
    ap.add_argument("--min-trades", type=int, default=50, help="closed owner trades needed without --force (default 50)")
    ap.add_argument("--force", action="store_true", help="run even with too little data")
    ap.add_argument("--extra-cost-usd", type=float, default=0.0,
                    help="cost per trade taken off o_pnl_usd in the simulated P&L (o_pnl_usd is already net of "
                         "IBKR's commission where known)")
    ap.add_argument("--seed", type=int, default=7, help="the random baseline's seed")
    ap.add_argument("--quiet", action="store_true", help="do not print the report")
    a = ap.parse_args(argv)
    try:
        rows = load_events(a.input)
    except (OSError, ValueError, zipfile.BadZipFile, csv.Error, UnicodeDecodeError) as e:
        print(f"error: cannot read {a.input}: {e}", file=sys.stderr)
        return 1
    days = len({r["day"] for r in rows})
    trades = closed_owner_trades(rows)
    if not a.force and days < a.min_days and trades < a.min_trades:
        print(f"refused: only {days} trading days (need >= {a.min_days}) and {trades} closed owner trades "
              f"(need >= {a.min_trades}). Keep collecting, or run with --force to see a preliminary report.",
              file=sys.stderr)
        return 2
    if not rows:
        print("error: no events in the input", file=sys.stderr)
        return 1
    rep = analyse(rows, extra_cost_usd=a.extra_cost_usd, seed=a.seed)
    rep["input"] = os.path.basename(a.input)
    text = render_report(rep, rep["input"])
    out = a.out or os.path.dirname(os.path.abspath(a.input))
    os.makedirs(out, exist_ok=True)
    stamp = max(r["day"] for r in rows).replace("-", "")
    md_path = os.path.join(out, f"owner_brain_report_{stamp}.md")
    js_path = os.path.join(out, f"owner_brain_rules_{stamp}.json")
    with open(md_path, "w", encoding="utf-8") as fh:
        fh.write(text)
    with open(js_path, "w", encoding="utf-8") as fh:
        json.dump(_clean(rep), fh, ensure_ascii=False, indent=1)
    if not a.quiet:
        try:
            sys.stdout.write(text + "\n")
        except UnicodeEncodeError:
            sys.stdout.write(text.encode("ascii", "replace").decode("ascii") + "\n")
        print(f"\nreport: {md_path}\nrules:  {js_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
