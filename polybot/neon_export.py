"""💠 Neon's full picture in one file, for an outside advisor (the owner, 10.12.2026: "a button in the control centre's
quick actions, 'מידע מלא ניאון💠': all the information the outside advisor needs to understand the big picture: what
happened, what is happening, why, how, how much, why we entered, and the results").

A ZIP, built in memory and read only (nothing trades, nothing changes, no key or wallet address in it):
- README.md: what Neon is, its two strategies, every rule and number, the timeline, how to read the files;
- summary.json: the two tabs' views as the page has them, and the computed results (by coin, by kind, by the way in);
- strategy1_arb/: every opportunity the scanner found, every real bundle, the daily polls, its state;
- strategy2_fairbot/: every fill, the positions, the daily P&L, the orders (the last ORDER_DAYS days), the markets
  now (spot, volatility, fair value, the book, the quotes), its state;
- code/: the two strategies' source files, the exact rules.
"""

import csv
import io
import json
import os
import time
import zipfile

ORDER_DAYS = 7  # FairBot's order rows (every quote placed and replaced: many a day) kept to the last days
MAX_ROWS = 300_000  # a table's rows at most (the newest)

TIMELINE = """\
- 04.12.2026: the arbitrage scanner (structural arbitrage) starts in the shadow, on the plan of an outside advisor
  and after a chaos review of the plan on real data (16,726 events).
- 10.12.2026, version 1.534: the tab 💠 Neon. Strategy 1 = that arbitrage, with a path to real money behind three
  gates: the mode (shadow unless 48 hours of readiness pass), the owner's budget (default $0, so nothing is bought),
  the kill switch. In the same version, the NegRisk safety filter: an event whose outcomes may be added later
  ("Other", placeholders) or whose legs' rules differ is skipped (of 134 negRisk events, 19 passed).
- 10.12.2026, 1.535: strategy 2 = FairBot, built exactly to the owner's spec "Polybot v1.508: FairBot", in PAPER.
  The one deviation, found on the first real minutes: SOL's volatility from Deribit's USDC options (its 7-day realised
  volatility, 123%, was far over the implied ~80% and made 20 of the first 27 taker buys SOL ones).
- 10.12.2026, 1.536: the spot from Binance's public market-data host (Binance answers 451 to the server's region).
- 10.12.2026, 1.537 (the owner: "as long as we are not in real money, strategies 1+2 never stop and always enter
  trades"): in paper the -3% day no longer stops FairBot; the day is only counted (paper_dd_days). In real money the
  kill switch is as specified. Strategy 1 in the shadow never stopped (its kill switch only blocks real orders).
- 10.12.2026, 1.540: the advisor's "FairBot Critical Risk & Pricing Fixes", as specified: the coin's cap counts only
  same-direction resting buys, the 85% / 60% capital caps, the volatility at the strike, barriers off, the 15c-85c band,
  maker buys in the top 12 markets; the paper restarted at $600 (the old record kept as mode "paper@1540").
- 10.12.2026, 1.541: a buy is sized again as it is placed (the two quotes of a market could pass the 85% by one order).
- 10.12.2026, 1.542: the team's letter to the advisor (advisor/).
- 10.12.2026, 1.543: the advisor's answers built in (the owner's word): MAX_GAP 0.12 and no taker on a Deribit read
  older than 15 s; Mode B's pass/fail card (a fail turns the taker off for good); the quoted markets ranked by
  |FV - mid| * ln(1 + liquidity) among liquidity >= $2,000 and a Yes book >= 2c wide, at most 4 a coin and 2 a coin's
  expiry; the paper gate card; every fill's markout at +1h / +24h (fairbot_markouts.csv); strategy 1 retired (its
  scanner stopped; only the sweep of anything held goes on). No paper reset: the cards count from 1.543's first pass.
- 11.12.2026, 1.553: the advisor's letter of 11.12 (advisor/): above / below priced as a Breeden-Litzenberger call
  spread under Deribit's smile (the old Phi(d2) kept as fv_naive); the caps count each position at max(cost, value)
  and a new cap of 25% of the bankroll on BTC + ETH + SOL together; the paper restarted at $600 (the old record kept
  as mode "paper@1553"), Mode B's card and the paper gate counting again from 1.553's first pass.
- 11.12.2026, 1.554: the owner's letter of 11.12 (advisor/): quotes 3-21 days out, the loop every 2 s, a quote replaced
  at once on 0.8c of FV against it (1.5c in its favour); every position offered at FV + 0.5c (down to FV as it grows),
  min(FV, ask) after 6 h; paper without optimism (a cancel takes 1 s, the queue shrinks only by prints, a cross fills
  only its depth, no 60% cut of a fill); the live-equivalent book (mode "paper_le": no fill after a day's -3%) beside
  the raw paper P&L; the paper restarted at $600 (1.553's run kept as "paper@1554"). A 7-day freeze till 18.12.
"""


def _csv(rows, cols):
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(cols)
    for r in rows:
        w.writerow(["" if v is None else v for v in r])
    return "﻿" + buf.getvalue()


def _table(db, lock, name, where="", args=()):
    with lock:
        cur = db.execute(f"SELECT * FROM {name} {where} ORDER BY rowid DESC LIMIT {MAX_ROWS}", args)
        cols = [d[0] for d in cur.description]
        rows = cur.fetchall()
    rows.reverse()
    return _csv(rows, cols), len(rows)


def _group(trades, key):
    out = {}
    for t in trades:
        g = out.setdefault(str(t.get(key)), {"fills": 0, "usd": 0.0, "fees": 0.0, "closed": 0, "wins": 0, "realized": 0.0})
        g["fills"] += 1
        g["usd"] += t.get("usd") or 0.0
        g["fees"] += t.get("fee") or 0.0
        if t.get("side") == "SELL" and t.get("realized") is not None:
            g["closed"] += 1
            g["wins"] += 1 if t["realized"] > 0 else 0
            g["realized"] += t["realized"]
    for g in out.values():
        g["win_rate"] = round(g["wins"] / g["closed"], 3) if g["closed"] else None
        for k in ("usd", "fees", "realized"):
            g[k] = round(g[k], 2)
    return out


def _fairbot_results(F, now):
    cols = ("ts", "mode", "cid", "question", "coin", "outcome", "side", "kind", "entry_kind", "price", "shares", "usd", "fee",
            "fv", "entry", "realized")
    res = {}
    for mode in ("paper", "live", "paper_le"):  # (1.554: paper_le, the live-equivalent book: no fill after a day's -3%)
        trades = [dict(zip(cols, r)) for r in F._q(f"SELECT {', '.join(cols)} FROM fairbot_trades WHERE mode=? ORDER BY ts", (mode,))]
        if not trades:
            continue
        for t in trades:
            q = (t.get("question") or "").lower()
            t["market_kind"] = ("reach" if " reach " in q else "dip" if " dip " in q else "below" if "less than" in q
                                else "above" if " above " in q else "other")
        buys = [t for t in trades if t["side"] == "BUY"]
        edge = [((t["fv"] if t["outcome"] == "Yes" else 1 - t["fv"]) - t["price"]) * 100 for t in buys
                if t.get("fv") is not None and t.get("outcome") in ("Yes", "No")]
        res[mode] = {
            "fills": len(trades), "first": trades[0]["ts"], "last": trades[-1]["ts"],
            "realized": round(sum(t["realized"] or 0 for t in trades), 2),
            "fees": round(sum(t["fee"] or 0 for t in trades), 2),
            "by_coin": _group(trades, "coin"), "by_market_kind": _group(trades, "market_kind"),
            "by_fill": _group(trades, "kind"), "by_way_in": _group(trades, "entry_kind"), "by_outcome": _group(trades, "outcome"),
            "buy_edge_vs_fv_cents": {"n": len(edge), "mean": round(sum(edge) / len(edge), 2) if edge else None,
                                     "note": "fair value minus the price paid, at the fill, in cents (Yes, or No as 1 - FV)"},
            "markouts": F.markout_summary(mode),
        }
    return res


def readme(now, summary):
    t = time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(now))
    fb = summary.get("strategy2_fairbot", {}).get("state") or {}
    ar = summary.get("strategy1_arb", {}).get("view") or {}
    lines = [
        f"# 💠 Neon: the full picture ({t})",
        "",
        "Made for an outside advisor: what Neon is, why each strategy was entered, how it works, what it did and what",
        "it earned or lost. Read only: nothing in this file trades, and it holds no key and no wallet address.",
        "",
        "## Neon in one paragraph",
        "Neon is the tab in the bot (Polybot, on Polymarket) where new strategies are tried. It has two:",
        "1. Strategy 1, the arbitrage (`code/arb.py`): sets of Polymarket outcomes whose asks sum under $1 after fees",
        "   (negative-risk events: buy every No; deadline ladders). Shadow by default; real money only behind the",
        "   owner's budget, the 48-hour readiness gate and a kill switch.",
        "2. Strategy 2, FairBot (`code/fairbot.py`): BTC/ETH/SOL price-threshold markets priced at their fair value",
        "   from the spot (Binance) and the options' implied volatility (Deribit). A post-only maker around FV, and a",
        "   taker when the ask is under FV by 3.5c plus the fee. In PAPER: filled against the real order books and the",
        "   real trades, with latency and the queue ahead of it.",
        "",
        "## Where things stand now",
        f"- Strategy 1: mode {ar.get('mode')}, kill switch {ar.get('kill_switch')}, readiness {json.dumps(ar.get('readiness'), ensure_ascii=False)}.",
        f"- Strategy 2: mode {fb.get('mode')}, bankroll ${(fb.get('config') or {}).get('bankroll_usd')}, markets active "
        f"{fb.get('active_markets')} of {fb.get('tracked_markets')}, quotes resting {fb.get('resting')}, today "
        f"{json.dumps(fb.get('today'))}, total P&L {fb.get('total_pnl')}, days it would have stopped in real money "
        f"{fb.get('paper_dd_days')}.",
        "",
        "## Timeline",
        TIMELINE,
        "## The files",
        "- `summary.json`: both tabs as the page shows them now, and FairBot's results grouped by coin, market kind",
        "  (above / below / reach / dip), the way in (Maker = our resting quote filled, Taker = we bought the ask, the",
        "  exits) and outcome; the mean edge against FV at the fill.",
        "- `strategy1_arb/arb_opportunities.csv`: every opportunity seen (legs, gross and net edge after fees, sets, size,",
        "  depth, days locked, APR, and whether it was still there 1 and 3 seconds later).",
        "- `strategy1_arb/arb_trades.csv`: every real bundle (none while the budget is $0). `arb_polls.csv`: polls a day,",
        "  markets watched, the best net edge of the day. `arb_state.csv`: mode, budget, kill switch.",
        "- `strategy2_fairbot/fairbot_trades.csv`: every fill (paper and live by `mode`): side, price, shares, fee, the FV",
        "  at the fill, the entry price and the realised P&L of a sale.",
        "- `fairbot_positions.csv`: what is held now (cost, opened, origin, the contract). `fairbot_daily_pnl.csv`: each",
        "  UTC day's realised, unrealised at the start and end, net, trades, equity.",
        f"- `fairbot_orders.csv`: the quotes placed (the last {ORDER_DAYS} days): price, shares, matched, FV when placed, why.",
        "- `fairbot_markouts.csv` (1.543): each Maker / Taker fill with the Polymarket mid of its token +1h and +24h later",
        "  (`src`: the live book, `settle` = the settlement value when the market resolved first, `history` = the CLOB price",
        "  history when the moment was missed, `unknown` = -1, left out). `markout_1h_c` / `markout_24h_c`: the net markout in",
        "  cents a share after the fee (a buy: mid - price - fee; a sale: price - mid - fee). The summary by Maker / Taker is",
        "  in `summary.json` -> strategy2_fairbot.results.<mode>.markouts; Mode B's card and the paper gate in .state.",
        "- `markets_now.csv`: every market followed, now: spot, volatility and its source, FV, mid, edge, our bid/ask, why",
        "  it isn't quoted (`note`).",
        "- `code/`: the exact source of both strategies; every constant (edges, sizes, limits) is at the top of each.",
        "",
        "## Strategy 1, as written in its code",
        "```",
        summary.get("strategy1_arb", {}).get("doc") or "",
        "```",
        "## Strategy 2, as written in its code",
        "```",
        summary.get("strategy2_fairbot", {}).get("doc") or "",
        "```",
    ]
    letters = summary.get("advisor_letters") or []
    if letters:
        lines += ["## Letters between the team and the advisor (`advisor/`, newest first)",
                  "The owner (10.12.2026): what the team knows or wants to say to the advisor goes here; he is glad to have",
                  "the advisor challenged. Read the newest first.", ""]
        lines += [f"- `advisor/{n}`" for n in letters]
    return "\n".join(lines) + "\n"


def build(engine, f, now=None):
    """The ZIP into f (a binary file)."""
    now = now or time.time()
    import polybot.arb as arb_mod
    import polybot.fairbot as fb_mod
    A = engine.papertests.arbx
    F = engine.fairbot
    summary = {"made": now, "version": _version(), "advisor_letters": _letters()}
    s1 = {"doc": arb_mod.__doc__}
    for k, fn in (("view", A.view), ("neon", A.view_neon)):
        try:
            s1[k] = fn(now)
        except Exception as e:  # (one part failing still gives the rest)
            s1[k + "_error"] = f"{type(e).__name__}: {e}"
    summary["strategy1_arb"] = s1
    try:
        st = F.state(now)
        s2 = {"state": st, "results": _fairbot_results(F, now), "doc": fb_mod.__doc__,
              # (1.554, the owner's letter of 11.12: the raw paper P&L and the live-equivalent one, side by side)
              "pnl": {"paper_raw": round(st.get("total_pnl") or 0.0, 2), "live_equiv_pnl": (st.get("live_equiv") or {}).get("pnl"),
                      "live_equiv_trades": (st.get("live_equiv") or {}).get("trades"),
                      "live_equiv_halt_days": (st.get("live_equiv") or {}).get("halt_days")}}
    except Exception as e:
        st = None
        s2 = {"error": f"{type(e).__name__}: {e}", "doc": fb_mod.__doc__}
    summary["strategy2_fairbot"] = s2
    counts = {}
    with zipfile.ZipFile(f, "w", zipfile.ZIP_DEFLATED) as z:
        for name in ("arb_opportunities", "arb_trades", "arb_polls", "arb_state"):
            try:
                text, counts[name] = _table(A.db, A.lock, name)
                z.writestr(f"strategy1_arb/{name}.csv", text)
            except Exception as e:
                counts[name] = f"{type(e).__name__}: {e}"
        for name, where, args in (("fairbot_trades", "", ()), ("fairbot_positions", "", ()), ("fairbot_daily_pnl", "", ()),
                                  ("fairbot_state", "", ()),
                                  ("fairbot_orders", "WHERE ts >= ?", (now - ORDER_DAYS * 86400,))):
            try:
                text, counts[name] = _table(F.db, F.lock, name, where, args)
                z.writestr(f"strategy2_fairbot/{name}.csv", text)
            except Exception as e:
                counts[name] = f"{type(e).__name__}: {e}"
        try:  # (1.543, the advisor's request: the markouts, by Maker / Taker)
            mcols = ("trade_id", "mode", "ts", "cid", "token", "coin", "expiry", "side", "kind", "price", "shares", "fee",
                     "mid_1h", "at_1h", "src_1h", "mid_24h", "at_24h", "src_24h")
            mrows = []
            for r in F._q(f"SELECT {', '.join(mcols)} FROM fairbot_markouts ORDER BY ts"):
                x = dict(zip(mcols, r))
                m1 = F.markout_c(x["side"], x["price"], x["shares"], x["fee"], x["mid_1h"])
                m24 = F.markout_c(x["side"], x["price"], x["shares"], x["fee"], x["mid_24h"])
                mrows.append(list(r) + [None if m1 is None else round(m1, 3), None if m24 is None else round(m24, 3)])
            z.writestr("strategy2_fairbot/fairbot_markouts.csv", _csv(mrows, mcols + ("markout_1h_c", "markout_24h_c")))
            counts["fairbot_markouts"] = len(mrows)
        except Exception as e:
            counts["fairbot_markouts"] = f"{type(e).__name__}: {e}"
        if st and st.get("markets"):
            cols = sorted({k for r in st["markets"] for k in r})
            z.writestr("strategy2_fairbot/markets_now.csv",
                       _csv([[json.dumps(r.get(k)) if isinstance(r.get(k), (dict, list)) else r.get(k) for k in cols]
                             for r in st["markets"]], cols))
        summary["rows"] = counts
        z.writestr("summary.json", json.dumps(summary, ensure_ascii=False, indent=1, default=str))
        z.writestr("README.md", readme(now, summary))
        for name in summary["advisor_letters"]:
            try:
                with open(os.path.join(ADVISOR_DIR, name), encoding="utf-8") as src:
                    z.writestr("advisor/" + name, src.read())
            except OSError:
                pass
        for mod in (arb_mod, fb_mod):
            try:
                with open(mod.__file__, encoding="utf-8") as src:
                    z.writestr("code/" + os.path.basename(mod.__file__), src.read())
            except OSError:
                pass
    return counts


ADVISOR_DIR = os.path.join(os.path.dirname(__file__), "advisor")


def _letters():
    """The letters between the team and the advisor (polybot/advisor/*.md), newest first (their names start with the date)."""
    try:
        return sorted((n for n in os.listdir(ADVISOR_DIR) if n.endswith(".md")), reverse=True)
    except OSError:
        return []


def _version():
    try:
        with open(os.path.join(os.path.dirname(__file__), "VERSION")) as v:
            return v.read().strip()
    except OSError:
        return None
