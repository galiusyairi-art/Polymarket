# A1: five trades recomputed to the cent

An independent function (`handcheck_trade`) re-reads the raw cached Yahoo file and splits.json for each trade and recomputes every number; the only engine input it takes is the allocation (equity/slots at the decision, a whole-portfolio quantity). Unadjusted price = split-adjusted price x split factor (product of the split ratios after the trade date); real shares = adjusted shares / split factor; commission $0.0035/share, min $0.35, max 1% of value, on REAL shares; sells add SEC $27.80/M and FINRA TAF $0.000166/share (max $8.30); slippage 5 bps/side; exit value on total-return prices: adjusted shares x exit fill x K_exit / K_entry, K = adjclose/close.

## DHR 2016-05-31 -> 2016-06-06 (close in, close out, rule)

| item | hand | engine | diff |
|---|---:|---:|---:|
| entry raw price (adj) | 66.109612 | 66.109612 | +0.000000 |
| entry fill (adj) | 66.142666 | 66.142666 | +0.000000 |
| split factor at entry | 1.487832 | 1.487832 | +0.000000 |
| real shares bought | 174.000000 | 174.000000 | +0.000000 |
| stop level (adj) | 56.221266 | 56.221266 | +0.000000 |
| commission in (real shares) | 0.609000 | 0.609000 | +0.000000 |
| exit raw price (adj) | 66.559937 | 66.559937 | +0.000000 |
| exit fill (adj) | 66.526657 | 66.526657 | +0.000000 |
| split factor at exit | 1.487832 | 1.487832 | +0.000000 |
| real shares sold | 174.000000 | 174.000000 | +0.000000 |
| K entry | 0.608789 | 0.608789 | +0.000000 |
| K exit | 0.609781 | 0.609781 | +0.000000 |
| commission+SEC+TAF out | 1.116672 | 1.116672 | +0.000000 |
| exit value (total return) | 17250.673145 | 17250.673145 | +0.000000 |
| cost basis | 17123.805539 | 17123.805539 | +0.000000 |
| P&L | 125.750934 | 125.750934 | +0.000000 |

Shares: alloc / unadjusted fill, floored. Commission the audited bug would have charged on adjusted shares: $0.91 (vs $0.61). Dividends earned in the hold: $28.07. Largest money difference $0.000000: MATCH to the cent.

## HSIC 2016-03-17 -> 2016-03-18 (close in, close out, rule)

| item | hand | engine | diff |
|---|---:|---:|---:|
| entry raw price (adj) | 64.968628 | 64.968628 | +0.000000 |
| entry fill (adj) | 65.001112 | 65.001112 | +0.000000 |
| split factor at entry | 2.550000 | 2.550000 | +0.000000 |
| real shares bought | 97.000000 | 97.000000 | +0.000000 |
| stop level (adj) | 55.250945 | 55.250945 | +0.000000 |
| commission in (real shares) | 0.350000 | 0.350000 | +0.000000 |
| exit raw price (adj) | 65.733330 | 65.733330 | +0.000000 |
| exit fill (adj) | 65.700463 | 65.700463 | +0.000000 |
| split factor at exit | 2.550000 | 2.550000 | +0.000000 |
| real shares sold | 97.000000 | 97.000000 | +0.000000 |
| K entry | 1.000000 | 1.000000 | +0.000000 |
| K exit | 1.000000 | 1.000000 | +0.000000 |
| commission+SEC+TAF out | 0.817880 | 0.817880 | -0.000000 |
| exit value (total return) | 16251.009549 | 16251.009549 | +0.000000 |
| cost basis | 16078.375114 | 16078.375114 | +0.000000 |
| P&L | 171.816555 | 171.816555 | +0.000000 |

Shares: alloc / unadjusted fill, floored. Commission the audited bug would have charged on adjusted shares: $0.87 (vs $0.35). Dividends earned in the hold: $0.00. Largest money difference $0.000000: MATCH to the cent.

## WTW 2016-03-28 -> 2016-04-01 (close in, close out, rule)

| item | hand | engine | diff |
|---|---:|---:|---:|
| entry raw price (adj) | 118.720001 | 118.720001 | +0.000000 |
| entry fill (adj) | 118.779361 | 118.779361 | +0.000000 |
| split factor at entry | 1.000000 | 1.000000 | +0.000000 |
| real shares bought | 138.000000 | 138.000000 | +0.000000 |
| stop level (adj) | 100.962457 | 100.962457 | +0.000000 |
| commission in (real shares) | 0.483000 | 0.483000 | +0.000000 |
| exit raw price (adj) | 119.930000 | 119.930000 | +0.000000 |
| exit fill (adj) | 119.870035 | 119.870035 | +0.000000 |
| split factor at exit | 1.000000 | 1.000000 | +0.000000 |
| real shares sold | 138.000000 | 138.000000 | +0.000000 |
| K entry | 0.859989 | 0.859989 | +0.000000 |
| K exit | 0.863480 | 0.863480 | +0.000000 |
| commission+SEC+TAF out | 0.965777 | 0.965777 | +0.000000 |
| exit value (total return) | 16609.217041 | 16609.217041 | +0.000000 |
| cost basis | 16392.034846 | 16392.034846 | +0.000000 |
| P&L | 216.216418 | 216.216418 | +0.000000 |

Shares: alloc / unadjusted fill, floored. Commission the audited bug would have charged on adjusted shares: $0.48 (vs $0.48). Dividends earned in the hold: $67.15. Largest money difference $0.000000: MATCH to the cent.

## TER 2018-04-19 -> 2018-04-25 (close in, stop out, stop)

| item | hand | engine | diff |
|---|---:|---:|---:|
| entry raw price (adj) | 41.450001 | 41.450001 | +0.000000 |
| entry fill (adj) | 41.470726 | 41.470726 | +0.000000 |
| split factor at entry | 1.000000 | 1.000000 | +0.000000 |
| real shares bought | 557.000000 | 557.000000 | +0.000000 |
| stop level (adj) | 35.250117 | 35.250117 | +0.000000 |
| commission in (real shares) | 1.949500 | 1.949500 | +0.000000 |
| exit raw price (adj) | 35.250117 | 35.250117 | +0.000000 |
| exit fill (adj) | 35.232492 | 35.232492 | +0.000000 |
| split factor at exit | 1.000000 | 1.000000 | +0.000000 |
| real shares sold | 557.000000 | 557.000000 | +0.000000 |
| K entry | 0.959237 | 0.959237 | +0.000000 |
| K exit | 0.959237 | 0.959237 | +0.000000 |
| commission+SEC+TAF out | 2.587523 | 2.587523 | -0.000000 |
| exit value (total return) | 19624.504521 | 19624.504521 | +0.000000 |
| cost basis | 23101.143749 | 23101.143749 | +0.000000 |
| P&L | -3479.226751 | -3479.226751 | +0.000000 |

Shares: alloc / unadjusted fill, floored. Commission the audited bug would have charged on adjusted shares: $1.95 (vs $1.95). Dividends earned in the hold: $0.01. Largest money difference $0.000000: MATCH to the cent.

## DPZ 2016-03-11 -> 2016-03-22 (close in, close out, time)

| item | hand | engine | diff |
|---|---:|---:|---:|
| entry raw price (adj) | 131.720001 | 131.720001 | +0.000000 |
| entry fill (adj) | 131.785861 | 131.785861 | +0.000000 |
| split factor at entry | 1.000000 | 1.000000 | +0.000000 |
| real shares bought | 121.000000 | 121.000000 | +0.000000 |
| stop level (adj) | 112.017982 | 112.017982 | +0.000000 |
| commission in (real shares) | 0.423500 | 0.423500 | +0.000000 |
| exit raw price (adj) | 130.729996 | 130.729996 | +0.000000 |
| exit fill (adj) | 130.664631 | 130.664631 | +0.000000 |
| split factor at exit | 1.000000 | 1.000000 | +0.000000 |
| real shares sold | 121.000000 | 121.000000 | +0.000000 |
| K entry | 0.882425 | 0.882425 | +0.000000 |
| K exit | 0.882424 | 0.882424 | +0.000000 |
| commission+SEC+TAF out | 0.883116 | 0.883116 | +0.000000 |
| exit value (total return) | 15810.414225 | 15810.414225 | +0.000000 |
| cost basis | 15946.512705 | 15946.512705 | +0.000000 |
| P&L | -136.981596 | -136.981596 | +0.000000 |

Shares: alloc / unadjusted fill, floored. Commission the audited bug would have charged on adjusted shares: $0.42 (vs $0.42). Dividends earned in the hold: $-0.01. Largest money difference $0.000000: MATCH to the cent.

**Verdict: all five match to the cent.**
