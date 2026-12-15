# A2: five trades recomputed to the cent

An independent function (`handcheck_trade`) re-reads the raw cached Yahoo file and splits.json for each trade and recomputes every number; the only engine input it takes is the allocation (equity/slots at the decision, a whole-portfolio quantity). Unadjusted price = split-adjusted price x split factor (product of the split ratios after the trade date); real shares = adjusted shares / split factor; commission $0.0035/share, min $0.35, max 1% of value, on REAL shares; sells add SEC $27.80/M and FINRA TAF $0.000166/share (max $8.30); slippage 10 bps/side; exit value on total-return prices: adjusted shares x exit fill x K_exit / K_entry, K = adjclose/close.

## NVDA 2016-05-16 -> 2016-06-14 (open in, open out, time)

| item | hand | engine | diff |
|---|---:|---:|---:|
| entry raw price (adj) | 1.016750 | 1.016750 | +0.000000 |
| entry fill (adj) | 1.017767 | 1.017767 | +0.000000 |
| split factor at entry | 40.000000 | 40.000000 | +0.000000 |
| real shares bought | 389.000000 | 389.000000 | +0.000000 |
| stop level (adj) | 0.975000 | 0.975000 | +0.000000 |
| commission in (real shares) | 1.361500 | 1.361500 | +0.000000 |
| exit raw price (adj) | 1.167000 | 1.167000 | +0.000000 |
| exit fill (adj) | 1.165833 | 1.165833 | +0.000000 |
| split factor at exit | 40.000000 | 40.000000 | +0.000000 |
| real shares sold | 389.000000 | 389.000000 | +0.000000 |
| K entry | 0.975413 | 0.975413 | +0.000000 |
| K exit | 0.977946 | 0.977946 | +0.000000 |
| commission+SEC+TAF out | 1.930376 | 1.930376 | +0.000000 |
| exit value (total return) | 18187.474277 | 18187.474277 | +0.000000 |
| cost basis | 15837.811787 | 15837.811787 | +0.000000 |
| P&L | 2347.732114 | 2347.732114 | +0.000000 |

Shares: alloc / unadjusted fill, floored. Commission the audited bug would have charged on adjusted shares: $54.46 (vs $1.36). Dividends earned in the hold: $47.11. Largest money difference $0.000000: MATCH to the cent.

## FDX 2016-03-18 -> 2016-04-18 (open in, open out, time)

| item | hand | engine | diff |
|---|---:|---:|---:|
| entry raw price (adj) | 129.452057 | 129.452057 | +0.000000 |
| entry fill (adj) | 129.581509 | 129.581509 | +0.000000 |
| split factor at entry | 1.241000 | 1.241000 | +0.000000 |
| real shares bought | 99.000000 | 99.000000 | +0.000000 |
| stop level (adj) | 124.157936 | 124.157936 | +0.000000 |
| commission in (real shares) | 0.350000 | 0.350000 | +0.000000 |
| exit raw price (adj) | 133.223206 | 133.223206 | +0.000000 |
| exit fill (adj) | 133.089982 | 133.089982 | +0.000000 |
| split factor at exit | 1.241000 | 1.241000 | +0.000000 |
| real shares sold | 99.000000 | 99.000000 | +0.000000 |
| K entry | 0.848086 | 0.848086 | +0.000000 |
| K exit | 0.848086 | 0.848086 | +0.000000 |
| commission+SEC+TAF out | 0.821000 | 0.821000 | +0.000000 |
| exit value (total return) | 16351.305927 | 16351.305927 | +0.000000 |
| cost basis | 15920.604609 | 15920.604609 | +0.000000 |
| P&L | 429.880318 | 429.880318 | +0.000000 |

Shares: alloc / unadjusted fill, floored. Commission the audited bug would have charged on adjusted shares: $0.43 (vs $0.35). Dividends earned in the hold: $0.00. Largest money difference $0.000000: MATCH to the cent.

## AYI 2016-04-07 -> 2016-05-05 (open in, open out, time)

| item | hand | engine | diff |
|---|---:|---:|---:|
| entry raw price (adj) | 254.779999 | 254.779999 | +0.000000 |
| entry fill (adj) | 255.034779 | 255.034779 | +0.000000 |
| split factor at entry | 1.000000 | 1.000000 | +0.000000 |
| real shares bought | 63.000000 | 63.000000 | +0.000000 |
| stop level (adj) | 239.080002 | 239.080002 | +0.000000 |
| commission in (real shares) | 0.350000 | 0.350000 | +0.000000 |
| exit raw price (adj) | 243.089996 | 243.089996 | +0.000000 |
| exit fill (adj) | 242.846906 | 242.846906 | +0.000000 |
| split factor at exit | 1.000000 | 1.000000 | +0.000000 |
| real shares sold | 63.000000 | 63.000000 | +0.000000 |
| K entry | 0.966635 | 0.966635 | +0.000000 |
| K exit | 0.967125 | 0.967125 | +0.000000 |
| commission+SEC+TAF out | 0.785780 | 0.785780 | -0.000000 |
| exit value (total return) | 15307.111792 | 15307.111792 | +0.000000 |
| cost basis | 16067.541064 | 16067.541064 | +0.000000 |
| P&L | -761.215053 | -761.215053 | +0.000000 |

Shares: alloc / unadjusted fill, floored. Commission the audited bug would have charged on adjusted shares: $0.35 (vs $0.35). Dividends earned in the hold: $7.76. Largest money difference $0.000000: MATCH to the cent.

## MANH 2016-04-21 -> 2016-04-28 (open in, stop out, stop)

| item | hand | engine | diff |
|---|---:|---:|---:|
| entry raw price (adj) | 67.650002 | 67.650002 | +0.000000 |
| entry fill (adj) | 67.717652 | 67.717652 | +0.000000 |
| split factor at entry | 1.000000 | 1.000000 | +0.000000 |
| real shares bought | 242.000000 | 242.000000 | +0.000000 |
| stop level (adj) | 64.129997 | 64.129997 | +0.000000 |
| commission in (real shares) | 0.847000 | 0.847000 | +0.000000 |
| exit raw price (adj) | 63.060001 | 63.060001 | +0.000000 |
| exit fill (adj) | 62.996941 | 62.996941 | +0.000000 |
| split factor at exit | 1.000000 | 1.000000 | +0.000000 |
| real shares sold | 242.000000 | 242.000000 | +0.000000 |
| K entry | 1.000000 | 1.000000 | +0.000000 |
| K exit | 1.000000 | 1.000000 | +0.000000 |
| commission+SEC+TAF out | 1.310990 | 1.310990 | +0.000000 |
| exit value (total return) | 15245.259811 | 15245.259811 | +0.000000 |
| cost basis | 16388.518671 | 16388.518671 | +0.000000 |
| P&L | -1144.569850 | -1144.569850 | +0.000000 |

Shares: alloc / unadjusted fill, floored. Commission the audited bug would have charged on adjusted shares: $0.85 (vs $0.85). Dividends earned in the hold: $0.00. Largest money difference $0.000000: MATCH to the cent.

## ULTA 2016-03-14 -> 2016-04-12 (open in, open out, time)

| item | hand | engine | diff |
|---|---:|---:|---:|
| entry raw price (adj) | 189.520004 | 189.520004 | +0.000000 |
| entry fill (adj) | 189.709524 | 189.709524 | +0.000000 |
| split factor at entry | 1.000000 | 1.000000 | +0.000000 |
| real shares bought | 84.000000 | 84.000000 | +0.000000 |
| stop level (adj) | 184.100006 | 184.100006 | +0.000000 |
| commission in (real shares) | 0.350000 | 0.350000 | +0.000000 |
| exit raw price (adj) | 203.500000 | 203.500000 | +0.000000 |
| exit fill (adj) | 203.296500 | 203.296500 | +0.000000 |
| split factor at exit | 1.000000 | 1.000000 | +0.000000 |
| real shares sold | 84.000000 | 84.000000 | +0.000000 |
| K entry | 1.000000 | 1.000000 | +0.000000 |
| K exit | 1.000000 | 1.000000 | +0.000000 |
| commission+SEC+TAF out | 0.838682 | 0.838682 | +0.000000 |
| exit value (total return) | 17076.906000 | 17076.906000 | +0.000000 |
| cost basis | 15935.950042 | 15935.950042 | +0.000000 |
| P&L | 1140.117276 | 1140.117276 | +0.000000 |

Shares: alloc / unadjusted fill, floored. Commission the audited bug would have charged on adjusted shares: $0.35 (vs $0.35). Dividends earned in the hold: $0.00. Largest money difference $0.000000: MATCH to the cent.

**Verdict: all five match to the cent.**
