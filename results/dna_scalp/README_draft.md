# DNA scalp research (draft)

Read-only backtest: 1-minute and 5-minute reversal scalps (Pattern A tweezer floor, Pattern B liquidity sweep) on the owner's 4 stocks plus 4 benchmarks, QQQ as tape context. Nothing here trades.

Window 2024-12-11 .. 2026-12-10; per symbol IS = first 60% of sessions, locked OOS = last 40%.

## Data

| symbol | role | feed | first | last | sessions | bars | dropped_short_sessions | is_last | note |
|---|---|---|---|---|---|---|---|---|---|
| PLTR | owner | sip | 2024-12-11 | 2026-12-10 | 498 | 194198 | 3 | 2026-02-24 |  |
| TQQQ | owner | sip | 2024-12-11 | 2026-12-10 | 499 | 194599 | 2 | 2026-02-25 |  |
| SNDK | owner | sip | 2025-02-24 | 2026-12-10 | 386 | 150238 | 73 | 2026-04-30 | history starts 2025-02-24, after the window start 2024-12-11 (new listing/ticker) |
| INTC | owner | sip | 2024-12-11 | 2026-12-10 | 498 | 194213 | 3 | 2026-02-25 |  |
| NVDA | benchmark | sip | 2024-12-11 | 2026-12-10 | 500 | 195000 | 1 | 2026-02-25 |  |
| TSLA | benchmark | sip | 2024-12-11 | 2026-12-10 | 501 | 195379 | 0 | 2026-02-24 |  |
| AMD | benchmark | sip | 2024-12-11 | 2026-12-10 | 497 | 193821 | 4 | 2026-02-26 |  |
| COIN | benchmark | sip | 2024-12-11 | 2026-12-10 | 496 | 193431 | 5 | 2026-02-25 |  |
| QQQ | tape | sip | 2024-12-11 | 2026-12-10 | 498 | 194208 | 3 | 2026-02-25 |  |

## Method

- Bars: Alpaca v2 1Min bars, adjustment=split, feed=sip (iex if sip is refused with 403; see data_manifest.csv), regular hours only (bar starts 09:30-15:59 ET). Sessions with fewer than 380 one-minute bars are dropped (half days); missing minutes in kept sessions become flat bars at the previous close with zero volume, flagged, and never used as signal bars or limit fills. 5m bars are aggregated from the 1m grid, aligned to 09:30.
- Split per symbol: in-sample = first 60% of that symbol's sessions; locked OOS = last 40%, halves OOS1/OOS2 by session count. A portfolio evaluated 'on OOS' uses each symbol's own OOS sessions only.
- Indicators are causal and within the session: ATR(14) = simple mean of true range over the last min(14, t+1) bars (needs >= 5 bars); VWAP from 09:30 with the typical price through bar t; volume baseline = mean volume of bars t-21..t-2 that exist in the session (needs >= 5), so the two signal bars are never in their own baseline.
- Pattern A (long): Close[t-1] < Open[t-M]; min(Low[t-1],Low[t]) is the lowest low of bars t-L+1..t; |Low[t]-Low[t-1]| <= tol (0.15*ATR or 0.08% of Close[t]). Pattern B: Low[t-1]-Low[t] in [0.05%,0.20%] of Low[t-1], Close[t] > Low[t-1] and Close[t-1] < Open[t-M]; 'Braw' = B without the prior-move condition. AB = A or B. Shorts are the exact mirror (computed on negated prices).
- Ladder: L0 pattern; L1 + Close>Open and close in the upper half of bar t; L2 + max(Vol[t-1],Vol[t]) >= 1.5*baseline; L3 + Low[t] <= VWAP_t - 1.5*ATR; L4 = L3 within the stock's IS-profitable windows (OD 09:35-10:30, MD 10:30-14:00, PH 14:00-15:45 by signal-bar start; positive IS expectancy of L3/market/+1.5R/5bps for that stock, timeframe, pattern and side) plus the QQQ tape filter (longs only if QQQ's 15-minute return > -0.30%, shorts only if < +0.30%); L4nt = L4 without the tape filter. Windows are frozen from IS.
- Entries: market_next_open = Open[t+1] with 2 or 5 bps adverse slippage. limit_retest = Low[t] + 0.35*(Close[t]-Low[t]) (short mirror), live in bars t+1 and t+2, fills only if a bar's low is strictly below the limit, at the limit or at the open when the bar opened below it; 0 bps on the entry, exits pay the regime's slippage. When the limit fills intrabar, a target is not credited in the fill bar (the stop is).
- Stop = min(Low[t-1],Low[t]) - 0.15*ATR_t (mirror for shorts). Rejected if its distance from the entry (the limit price for limit orders) is < 0.12% or > 0.80% of price. Entry already beyond the stop -> skipped_gap.
- Exits: +0.5%, +1.0%, +1.5R, +2.0R, VWAP touch (VWAP as of the previous bar's close, counted only while above the entry for longs), SCALED (50% at +0.5%; the rest's stop moves to entry+0.05% from the next bar; the runner exits at VWAP touch or +1.2%, whichever first, checked from the next bar). All: max hold = open of bar entry+15 (15 minutes on 1m, 75 minutes on 5m), flat at the open of the 15:55 bar. Same bar touching stop and target -> stop; stops fill at the stop or the open if gapped through; targets at the level or the open if gapped beyond.
- Sizing: shares = floor($400 / stop distance), capped at $25,000 notional. Portfolio: one position or live order per symbol, at most 4 concurrent positions across symbols (4 x $25k <= the margin account's intraday buying power), daily stop -$1,200 on realized + open P&L marked at bar closes (exit costs excluded from marks): when hit, no new entries that day; open trades keep their rules. Single-stock grid rows apply the same rules to that stock alone.
- Costs: IBKR fixed $0.005/share, $1 minimum, 1% of value cap, on every order (a scaled exit is two orders); SEC $27.80 per $1M of sale proceeds and FINRA TAF $0.000166/share (max $8.30) on every sale, short entries included. Slippage applies to every market-type fill and to target fills (conservative).
- R = net P&L / (shares * |entry fill price before slippage - stop|). exp_R_gross is the same without any costs.

BASE (declared before results): `1m|A@0.15ATR|L2|mkt|R1.5|5bp` (1m, Pattern A M=4 L=10 tol 0.15*ATR, ladder L2, market next open, 5 bps/side, exit +1.5R).

Grid: stage 1 = 1440 configs x 8 stocks (fixed exit families, full cross-product); stage 2 = the 20 ATR exits (SL/TP and trail), mode `full_cross_5bps`: 'full_cross_5bps' = on every stage-1 signal/entry combination at 5 bps, plus 2 bps on each stock's IS-best combination and BASE's; 'staged' = only those combinations, both regimes. 31040 stock-config evaluations in all (24960 at 5 bps eligible for selection), plus 24 sensitivity portfolio runs. Full cross-product of timeframe x pattern x ladder x entry x exit x slippage at default parameters; the numeric parameters (M, tol, L, volume and stretch multipliers, limit fraction, stop pad) are varied one at a time in the sensitivity runs only.

## IS selection (the only selection step)

| stock | config | exit_family | trades | exp_R | pf | net_usd |
|---|---|---|---|---|---|---|
| TQQQ | 5m|AB@0.15ATR|L3|lim|vwap|5bp | vwap | 63 | 0.230 | 1.251 | 809.783 |
| COIN | 5m|A@0.08%|L2|lim|atr2x2|5bp | atr_sl_tp | 73 | 0.106 | 1.294 | 1167.471 |
| NVDA | 5m|Braw|L2|lim|atr1x4|5bp | atr_sl_tp | 70 | 0.063 | 1.120 | 454.258 |
| TSLA | 5m|A@0.15ATR|L2|lim|atr1x2|5bp | atr_sl_tp | 69 | 0.062 | 1.265 | 966.126 |
| AMD | 5m|A@0.08%|L3|lim|atr2x4|5bp | atr_sl_tp | 86 | 0.043 | 1.108 | 462.281 |
| INTC | 1m|A@0.15ATR|L3|lim|vwap|5bp | vwap | 82 | -0.003 | 0.934 | -259.836 |
| PLTR | 5m|Braw|L1|lim|trail:a1.5:1.5:15|5bp | atr_trail | 532 | -0.054 | 0.943 | -2031.903 |
| SNDK | 5m|Braw|L3|mkt|trail:a1.5:1:15|5bp | atr_trail | 65 | -0.065 | 0.939 | -318.106 |

Roster (IS exp >= +0.08R, PF >= 1.2, top 4): TQQQ, COIN

## Pre-committed gate on locked OOS

**FAIL** - failed: trades >= 250, expectancy >= +0.08R, profit factor >= 1.2, net > 0 in OOS first half, net > 0 in OOS second half

| rule | value | passed |
|---|---|---|
| trades >= 250 | 90.000 | False |
| expectancy >= +0.08R | -0.530 | False |
| profit factor >= 1.2 | 0.496 | False |
| net > 0 in OOS first half | -2632.494 | False |
| net > 0 in OOS second half | -403.034 | False |
| max drawdown >= -8000 USD | -3167.422 | True |
| no cliff under +-20% perturbations | 0.000 | True |

## BASE on OOS (all 8 stocks)

| split | trades | exp_R | exp_R_gross | pf | net_usd | max_dd_usd | win_rate |
|---|---|---|---|---|---|---|---|
| OOS | 4771 | -0.516 | 0.022 | 0.475 | -126140.393 | -126625.448 | 0.398 |
| OOS1 | 2549 | -0.477 | 0.050 | 0.521 | -60846.512 | -61578.825 | 0.411 |
| OOS2 | 2222 | -0.561 | -0.011 | 0.422 | -65293.880 | -65331.038 | 0.382 |

| stock | trades | exp_R | pf | net_usd | max_dd_usd |
|---|---|---|---|---|---|
| PLTR | 573 | -0.640 | 0.355 | -17613.643 | -17793.176 |
| TQQQ | 678 | -0.571 | 0.471 | -18412.134 | -18795.025 |
| SNDK | 734 | -0.360 | 0.624 | -15607.346 | -16058.842 |
| INTC | 680 | -0.499 | 0.513 | -16888.048 | -17193.089 |
| NVDA | 333 | -0.470 | 0.481 | -6459.310 | -6459.310 |
| TSLA | 514 | -0.537 | 0.386 | -14022.701 | -14105.112 |
| AMD | 714 | -0.554 | 0.447 | -19763.644 | -20072.371 |
| COIN | 906 | -0.454 | 0.522 | -22390.669 | -23065.933 |

## Ladder: marginal value of each layer (IS, 1m, market, +1.5R, 5 bps, all stocks pooled by mean)

| pattern | tol | ladder | trades | exp_R |
|---|---|---|---|---|
| A | 0.15ATR | L0 | 35523 | -0.613 |
| A | 0.15ATR | L1 | 29271 | -0.578 |
| A | 0.15ATR | L2 | 8017 | -0.576 |
| A | 0.15ATR | L3 | 5586 | -0.562 |
| A | 0.08% | L0 | 63362 | -0.648 |
| A | 0.08% | L1 | 55246 | -0.616 |
| A | 0.08% | L2 | 18883 | -0.624 |
| A | 0.08% | L3 | 12945 | -0.605 |
| B |  | L0 | 38259 | -0.586 |
| B |  | L1 | 26634 | -0.547 |
| B |  | L2 | 7110 | -0.577 |
| B |  | L3 | 4678 | -0.576 |
| Braw |  | L0 | 49774 | -0.589 |
| Braw |  | L1 | 35271 | -0.538 |
| Braw |  | L2 | 9057 | -0.579 |
| Braw |  | L3 | 5411 | -0.583 |
| AB | 0.15ATR | L0 | 56209 | -0.601 |
| AB | 0.15ATR | L1 | 46606 | -0.571 |
| AB | 0.15ATR | L2 | 14604 | -0.577 |
| AB | 0.15ATR | L3 | 10050 | -0.573 |
| A | 0.15ATR | L4 | 0 |  |
| A | 0.15ATR | L4nt | 0 |  |
| A | 0.08% | L4 | 0 |  |
| A | 0.08% | L4nt | 0 |  |
| B |  | L4 | 18 | 0.052 |
| B |  | L4nt | 26 | 0.037 |
| Braw |  | L4 | 0 |  |
| Braw |  | L4nt | 0 |  |
| AB | 0.15ATR | L4 | 0 |  |
| AB | 0.15ATR | L4nt | 0 |  |

## Placebo

Target: roster, 20 seeded repetitions.

| days | signal_trades | signal_exp_R | placebo_mean_exp_R | placebo_p05 | placebo_p95 |
|---|---|---|---|---|---|
| OOS | 90 | -0.530 | -0.784 | -0.930 | -0.561 |
| IS | 136 | 0.163 | -0.713 | -0.856 | -0.567 |

## Sensitivity (OOS)

| center | param | value | applied_to | trades | exp_R | pf | cliff |
|---|---|---|---|---|---|---|---|
| roster | M | 3.000 | TQQQ+COIN | 90.000 | -0.530 | 0.496 | False |
| roster | M | 5.000 | TQQQ+COIN | 88.000 | -0.514 | 0.511 | False |
| roster | tol | 0.800 | TQQQ+COIN | 85.000 | -0.567 | 0.474 | False |
| roster | tol | 1.200 | TQQQ+COIN | 96.000 | -0.579 | 0.448 | False |
| roster | L | 8.000 | TQQQ+COIN | 95.000 | -0.505 | 0.512 | False |
| roster | L | 12.000 | TQQQ+COIN | 86.000 | -0.535 | 0.494 | False |
| roster | vm | 1.200 | TQQQ+COIN | 168.000 | -0.339 | 0.683 | False |
| roster | vm | 1.800 | TQQQ+COIN | 47.000 | -0.638 | 0.417 | False |
| roster | sm | 1.200 | TQQQ | 96.000 | -0.527 | 0.494 | False |
| roster | sm | 1.800 | TQQQ | 88.000 | -0.511 | 0.509 | False |
| roster | frac | 0.280 | TQQQ+COIN | 77.000 | -0.489 | 0.493 | False |
| roster | frac | 0.420 | TQQQ+COIN | 103.000 | -0.409 | 0.581 | False |
| roster | pad | 0.120 | TQQQ | 84.000 | -0.465 | 0.530 | False |
| roster | pad | 0.180 | TQQQ | 92.000 | -0.452 | 0.528 | False |
| BASE_all_stocks | M | 3.000 | PLTR+TQQQ+SNDK+INTC+NVDA+TSLA+AMD+COIN | 4743.000 | -0.517 | 0.474 | False |
| BASE_all_stocks | M | 5.000 | PLTR+TQQQ+SNDK+INTC+NVDA+TSLA+AMD+COIN | 4765.000 | -0.515 | 0.475 | False |
| BASE_all_stocks | tol | 0.800 | PLTR+TQQQ+SNDK+INTC+NVDA+TSLA+AMD+COIN | 4064.000 | -0.500 | 0.488 | False |
| BASE_all_stocks | tol | 1.200 | PLTR+TQQQ+SNDK+INTC+NVDA+TSLA+AMD+COIN | 5467.000 | -0.514 | 0.475 | False |
| BASE_all_stocks | L | 8.000 | PLTR+TQQQ+SNDK+INTC+NVDA+TSLA+AMD+COIN | 4968.000 | -0.523 | 0.471 | False |
| BASE_all_stocks | L | 12.000 | PLTR+TQQQ+SNDK+INTC+NVDA+TSLA+AMD+COIN | 4603.000 | -0.521 | 0.473 | False |
| BASE_all_stocks | vm | 1.200 | PLTR+TQQQ+SNDK+INTC+NVDA+TSLA+AMD+COIN | 7246.000 | -0.512 | 0.476 | False |
| BASE_all_stocks | vm | 1.800 | PLTR+TQQQ+SNDK+INTC+NVDA+TSLA+AMD+COIN | 2906.000 | -0.509 | 0.482 | False |
| BASE_all_stocks | sm | 1.200 |  |  |  |  | False |
| BASE_all_stocks | sm | 1.800 |  |  |  |  | False |
| BASE_all_stocks | frac | 0.280 |  |  |  |  | False |
| BASE_all_stocks | frac | 0.420 |  |  |  |  | False |
| BASE_all_stocks | pad | 0.120 | PLTR+TQQQ+SNDK+INTC+NVDA+TSLA+AMD+COIN | 4660.000 | -0.519 | 0.477 | False |
| BASE_all_stocks | pad | 0.180 | PLTR+TQQQ+SNDK+INTC+NVDA+TSLA+AMD+COIN | 4874.000 | -0.513 | 0.477 | False |

## Best OOS config - selected on OOS, NOT a valid pass

{'flag': 'selected on OOS - not a valid pass', 'stock': 'SNDK', 'config': '5m|Braw|L3|mkt|atr1x3|5bp', 'trades': 63, 'exp_R': np.float64(0.3722831807866809), 'pf': np.float64(1.5784222989226318), 'net_usd': np.float64(2485.424425839111)}

## Stock DNA (IS)

| symbol | tf | metric | value |
|---|---|---|---|
| PLTR | 1d | avg_daily_range_pct | 5.063 |
| PLTR | 1m | atr14_pct | 0.221 |
| PLTR | 5m | atr14_pct | 0.522 |
| TQQQ | 1d | avg_daily_range_pct | 4.465 |
| TQQQ | 1m | atr14_pct | 0.197 |
| TQQQ | 5m | atr14_pct | 0.469 |
| SNDK | 1d | avg_daily_range_pct | 8.178 |
| SNDK | 1m | atr14_pct | 0.340 |
| SNDK | 5m | atr14_pct | 0.816 |
| INTC | 1d | avg_daily_range_pct | 4.519 |
| INTC | 1m | atr14_pct | 0.190 |
| INTC | 5m | atr14_pct | 0.449 |
| NVDA | 1d | avg_daily_range_pct | 3.341 |
| NVDA | 1m | atr14_pct | 0.150 |
| NVDA | 5m | atr14_pct | 0.353 |
| TSLA | 1d | avg_daily_range_pct | 4.555 |
| TSLA | 1m | atr14_pct | 0.203 |
| TSLA | 5m | atr14_pct | 0.470 |
| AMD | 1d | avg_daily_range_pct | 4.006 |
| AMD | 1m | atr14_pct | 0.173 |
| AMD | 5m | atr14_pct | 0.412 |
| COIN | 1d | avg_daily_range_pct | 5.419 |
| COIN | 1m | atr14_pct | 0.245 |
| COIN | 5m | atr14_pct | 0.580 |
| QQQ | 1d | avg_daily_range_pct | 1.492 |
| QQQ | 1m | atr14_pct | 0.066 |
| QQQ | 5m | atr14_pct | 0.156 |

Bounce table: stock_dna.csv (metric bounce_after_patternA_L0).
