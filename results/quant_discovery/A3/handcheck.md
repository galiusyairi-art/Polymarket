# A3: five trades recomputed to the cent

An independent function (`handcheck_trade`) re-reads the raw cached Yahoo file and splits.json for each trade and recomputes every number; the only engine input it takes is the allocation (equity/slots at the decision, a whole-portfolio quantity). Unadjusted price = split-adjusted price x split factor (product of the split ratios after the trade date); real shares = adjusted shares / split factor; commission $0.0035/share, min $0.35, max 1% of value, on REAL shares; sells add SEC $27.80/M and FINRA TAF $0.000166/share (max $8.30); slippage 5 bps/side; exit value on total-return prices: adjusted shares x exit fill x K_exit / K_entry, K = adjclose/close.

## QQQ 2016-01-28 -> 2016-02-03 (close in, close out, rule)

| item | hand | engine | diff |
|---|---:|---:|---:|
| entry raw price (adj) | 102.000000 | 102.000000 | +0.000000 |
| entry fill (adj) | 102.051000 | 102.051000 | +0.000000 |
| split factor at entry | 1.000000 | 1.000000 | +0.000000 |
| real shares bought | 787.000000 | 787.000000 | +0.000000 |
| commission in (real shares) | 2.754500 | 2.754500 | +0.000000 |
| exit raw price (adj) | 101.660004 | 101.660004 | +0.000000 |
| exit fill (adj) | 101.609174 | 101.609174 | +0.000000 |
| split factor at exit | 1.000000 | 1.000000 | +0.000000 |
| real shares sold | 787.000000 | 787.000000 | +0.000000 |
| K entry | 0.926939 | 0.926939 | +0.000000 |
| K exit | 0.926939 | 0.926939 | +0.000000 |
| commission+SEC+TAF out | 5.108208 | 5.108208 | +0.000000 |
| exit value (total return) | 79966.433408 | 79966.433408 | +0.000000 |
| cost basis | 80316.891500 | 80316.891500 | +0.000000 |
| P&L | -355.566301 | -355.566301 | +0.000000 |

Shares: alloc / unadjusted fill, floored. Commission the audited bug would have charged on adjusted shares: $2.75 (vs $2.75). Dividends earned in the hold: $0.01. Largest money difference $0.000000: MATCH to the cent.

## QQQ 2016-03-30 -> 2016-04-05 (close in, close out, rule)

| item | hand | engine | diff |
|---|---:|---:|---:|
| entry raw price (adj) | 109.360001 | 109.360001 | +0.000000 |
| entry fill (adj) | 109.414681 | 109.414681 | +0.000000 |
| split factor at entry | 1.000000 | 1.000000 | +0.000000 |
| real shares bought | 746.000000 | 746.000000 | +0.000000 |
| commission in (real shares) | 2.611000 | 2.611000 | +0.000000 |
| exit raw price (adj) | 108.879997 | 108.879997 | +0.000000 |
| exit fill (adj) | 108.825557 | 108.825557 | +0.000000 |
| split factor at exit | 1.000000 | 1.000000 | +0.000000 |
| real shares sold | 746.000000 | 746.000000 | +0.000000 |
| K entry | 0.929689 | 0.929689 | +0.000000 |
| K exit | 0.929689 | 0.929689 | +0.000000 |
| commission+SEC+TAF out | 4.991747 | 4.991747 | -0.000000 |
| exit value (total return) | 81183.892424 | 81183.892424 | +0.000000 |
| cost basis | 81625.962728 | 81625.962728 | +0.000000 |
| P&L | -447.062051 | -447.062051 | +0.000000 |

Shares: alloc / unadjusted fill, floored. Commission the audited bug would have charged on adjusted shares: $2.61 (vs $2.61). Dividends earned in the hold: $0.03. Largest money difference $0.000000: MATCH to the cent.

## QQQ 2016-02-26 -> 2016-03-03 (close in, close out, rule)

| item | hand | engine | diff |
|---|---:|---:|---:|
| entry raw price (adj) | 103.430000 | 103.430000 | +0.000000 |
| entry fill (adj) | 103.481715 | 103.481715 | +0.000000 |
| split factor at entry | 1.000000 | 1.000000 | +0.000000 |
| real shares bought | 772.000000 | 772.000000 | +0.000000 |
| commission in (real shares) | 2.702000 | 2.702000 | +0.000000 |
| exit raw price (adj) | 105.629997 | 105.629997 | +0.000000 |
| exit fill (adj) | 105.577182 | 105.577182 | +0.000000 |
| split factor at exit | 1.000000 | 1.000000 | +0.000000 |
| real shares sold | 772.000000 | 772.000000 | +0.000000 |
| K entry | 0.926939 | 0.926939 | +0.000000 |
| K exit | 0.926939 | 0.926939 | +0.000000 |
| commission+SEC+TAF out | 5.096007 | 5.096007 | +0.000000 |
| exit value (total return) | 81505.582180 | 81505.582180 | +0.000000 |
| cost basis | 79890.586212 | 79890.586212 | +0.000000 |
| P&L | 1609.899961 | 1609.899961 | +0.000000 |

Shares: alloc / unadjusted fill, floored. Commission the audited bug would have charged on adjusted shares: $2.70 (vs $2.70). Dividends earned in the hold: $-0.00. Largest money difference $0.000000: MATCH to the cent.

## QQQ 2016-04-28 -> 2016-05-04 (close in, close out, rule)

| item | hand | engine | diff |
|---|---:|---:|---:|
| entry raw price (adj) | 106.279999 | 106.279999 | +0.000000 |
| entry fill (adj) | 106.333139 | 106.333139 | +0.000000 |
| split factor at entry | 1.000000 | 1.000000 | +0.000000 |
| real shares bought | 763.000000 | 763.000000 | +0.000000 |
| commission in (real shares) | 2.670500 | 2.670500 | +0.000000 |
| exit raw price (adj) | 105.050003 | 105.050003 | +0.000000 |
| exit fill (adj) | 104.997478 | 104.997478 | +0.000000 |
| split factor at exit | 1.000000 | 1.000000 | +0.000000 |
| real shares sold | 763.000000 | 763.000000 | +0.000000 |
| K entry | 0.929689 | 0.929689 | +0.000000 |
| K exit | 0.929689 | 0.929689 | +0.000000 |
| commission+SEC+TAF out | 5.024302 | 5.024302 | +0.000000 |
| exit value (total return) | 80113.098205 | 80113.098205 | +0.000000 |
| cost basis | 81134.855404 | 81134.855404 | +0.000000 |
| P&L | -1026.781501 | -1026.781501 | +0.000000 |

Shares: alloc / unadjusted fill, floored. Commission the audited bug would have charged on adjusted shares: $2.67 (vs $2.67). Dividends earned in the hold: $0.02. Largest money difference $0.000000: MATCH to the cent.

## QQQ 2016-05-27 -> 2016-06-03 (close in, close out, rule)

| item | hand | engine | diff |
|---|---:|---:|---:|
| entry raw price (adj) | 110.129997 | 110.129997 | +0.000000 |
| entry fill (adj) | 110.185062 | 110.185062 | +0.000000 |
| split factor at entry | 1.000000 | 1.000000 | +0.000000 |
| real shares bought | 726.000000 | 726.000000 | +0.000000 |
| commission in (real shares) | 2.541000 | 2.541000 | +0.000000 |
| exit raw price (adj) | 110.059998 | 110.059998 | +0.000000 |
| exit fill (adj) | 110.004968 | 110.004968 | +0.000000 |
| split factor at exit | 1.000000 | 1.000000 | +0.000000 |
| real shares sold | 726.000000 | 726.000000 | +0.000000 |
| K entry | 0.929689 | 0.929689 | +0.000000 |
| K exit | 0.929689 | 0.929689 | +0.000000 |
| commission+SEC+TAF out | 4.881724 | 4.881724 | +0.000000 |
| exit value (total return) | 79863.611824 | 79863.611824 | +0.000000 |
| cost basis | 79996.896229 | 79996.896229 | +0.000000 |
| P&L | -138.166129 | -138.166129 | +0.000000 |

Shares: alloc / unadjusted fill, floored. Commission the audited bug would have charged on adjusted shares: $2.54 (vs $2.54). Dividends earned in the hold: $0.01. Largest money difference $0.000000: MATCH to the cent.

**Verdict: all five match to the cent.**
