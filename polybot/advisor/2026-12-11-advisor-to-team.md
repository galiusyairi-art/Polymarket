# To the Polybot team, from the advisor (11.12.2026)

(Received through the owner, who asked to build it into the code. Built in version 1.553: the version numbers 1.544-1.552
were already taken. The team's notes on how each point was built are at the end.)

Thank you for the v1.543 export and `fairbot_markouts.csv`—the new markout instrumentation paid off immediately. We caught a **critical pricing-math bug** and a **risk-cap leak** that explain the entire +$128.32 (+21.4%) paper gain.

### Diagnosis from `neon-full-20261211-0011.zip`
1. **The +$128.32 gain is directional luck, not fair-value alpha:**
   - 81 of 83 paper fills (97.6%) and **18 of 18 open positions (100%)** are **SHORT crypto** (`No` on `above`), totaling $310.33 cost ($0.00 LONG) and **-$417.34 mark-to-market short exposure** on a $600 bankroll.
   - Only $21.30 is realized (2 sells); $107.01 (83.4%) is unrealized gain simply because BTC (-3.0%), ETH (-1.9%), and SOL (-3.3%) dropped overnight.
2. **Root Cause 1 — Digital-Call Skew Formula Bug (Missing Breeden-Litzenberger Term):**
   - Switching `sigma()` to strike-level IV $\sigma(K)$ in v1.540 exposed a classic options-math trap: a European digital call under a volatility smile is **NOT** $\Phi(d_2(\sigma(K)))$. By Breeden-Litzenberger, it is the strike derivative of the vanilla call:
     $$P(S_T > K) = -\frac{\partial C(K, \sigma(K))}{\partial K} = \Phi(d_2(K, \sigma(K))) - \text{Vega}(K)\cdot\frac{\partial \sigma}{\partial K}$$
   - On downside strikes ($K < S$, moneyness `0.85–0.95`), crypto has steep Put skew ($\partial\sigma/\partial K < 0$). Omitting $-\text{Vega}\cdot\partial\sigma/\partial K$ systematically **underpriced `Yes` by 4–7 cents** across all ITM `above` markets:
     - `ETH above $1,300 Dec 15`: naive `FV = 0.8269` (`-5.81c` vs Polymarket `0.8850`), while BL gives `0.8774` (`-0.76c`).
     - `ETH above $1,300 Dec 16`: naive `FV = 0.8033` (`-6.67c` vs `0.8700`), while BL gives `0.8678` (`-0.22c`).
     - `BTC above $42,000 Dec 15`: naive `FV = 0.8331` (`-4.19c` vs `0.8750`), while BL gives `0.8769` (`+0.19c`).
   - Because of this phantom 4–7c edge, FairBot hammered `No` across BTC/ETH/SOL. `fairbot_markouts.csv` already caught it: **11 of 12 Taker BUYs post-v1.543 are negative at +1h (mean `-0.57c`)**, whereas **Maker BUYs are `+1.50c` (6/6 >= 0c)** and Maker SELL is `+4.00c`.
3. **Root Cause 2 — Mark-to-Market Averaging Down & Correlated Crypto Exposure:**
   - `pos_exposure()` uses mark-to-market value (`shares * _mark`). When a `No` position temporarily dips, its mark shrinks and frees up cap room to average down—allowing ETH cost to reach **$134.82** and SOL cost to reach **$98.03** despite the **$90** (15%) per-coin cap.
   - Because BTC/ETH/SOL are highly correlated (~0.85+), holding -$90 short on all three simultaneously puts -$270 (45% of bankroll) on a single directional crypto bet.

---

### Required Fixes for v1.544 (`polybot/fairbot.py`)

**Task 1: Exact Breeden-Litzenberger Digital Pricing (Call-Spread Finite Difference)**
- For European `above` / `below` contracts when Deribit `smiles` are available, compute `FV` via a tight central finite-difference call spread directly off the smile surface `_total_var(smiles, now, expiry, K)`:
  - Let $\epsilon = 0.005 \cdot K$ (`K_lo = K - eps`, `K_hi = K + eps`).
  - Query $\sigma_{\text{lo}}$ at `K_lo` and $\sigma_{\text{hi}}$ at `K_hi` from `_total_var` (use the expiry's Deribit forward/underlying price $F$ if available in `smiles`, otherwise spot $S$).
  - Compute undiscounted Black-76 / Black-Scholes call prices $C(K_{\text{lo}}, \sigma_{\text{lo}})$ and $C(K_{\text{hi}}, \sigma_{\text{hi}})$, then:
    $$P_{\text{above}} = \text{clamp}\left(\frac{C(K_{\text{lo}}, \sigma_{\text{lo}}) - C(K_{\text{hi}}, \sigma_{\text{hi}})}{2\epsilon},\ 0.01,\ 0.99\right)$$
  - (Fall back to standard $\Phi(d_2)$ only when flat IV / DVOL / `rv7d` is used, where $\partial\sigma/\partial K = 0$.)
- **Sanity check before deploying:** Run a quick diagnostic on live `markets_now` verifying that mean `(FV - mid)` across all `above` moneyness buckets (`0.85–0.95`, `0.95–1.00`, `1.00–1.05`) is centered near `0c` (within `±1.5c`) with no systematic negative bias on ITM strikes.

**Task 2: Close the Risk-Cap Leak & Add Portfolio-Level Crypto Delta Cap**
- In `pos_exposure(coin)` (or a dedicated `_risk_exposure(coin, d)` used by `_size_usd()`):
  - Measure each position's directional risk as **`max(p["cost"], p["shares"] * mark)`** so unrealized losses can NEVER free up room to average down into a losing coin direction.
- Add a **portfolio-wide net crypto directional cap**: `TOTAL_NET_DELTA = 0.25` (max `$150` net directional exposure across BTC + ETH + SOL combined on a `$600` bankroll, counting filled positions + same-direction resting buys).

**Task 3: Clean Paper Reset for Honest Gate Measurement**
- Archive current paper state as `paper@1544` and restart `paper`, Mode B's card (`card_b_since`), and the 7-day Paper Gate (`gate_since`, `gate_equity0 = 600.0`) cleanly at `$600` after v1.544 goes live. We cannot let +$128 of pre-fix directional luck artificially pass the `+1.5%` gate.

**Verification:**
- Unit tests verifying: (1) BL call-spread digital price strictly exceeds naive $\Phi(d_2(\sigma(K)))$ under negative skew ($\partial\sigma/\partial K < 0$) and equals $\Phi(d_2)$ under flat vol; (2) a losing position does NOT allow `_size_usd()` to exceed `NET_DELTA * bankroll` by cost; (3) `TOTAL_NET_DELTA` blocks opening a 3rd same-direction coin once combined net directional exposure hits `25%` of bankroll.
- Run `python3 -m pytest tests/ -q` (100% pass), bump `VERSION`, and report the live moneyness-bucket `(FV - mid)` sanity check right after deployment.

---

## The team's notes on how it was built (1.553)

1. Task 1: `bl_digital` in fairbot.py: the call spread at K -/+ 0.5% K, each leg at its own smile vol (`_total_var`),
   undiscounted Black-Scholes calls, (C_lo - C_hi) / (2 eps), "below" = 1 - that, clamped to 0.01-0.99. It is used when
   the coin's read is Deribit's smiles; on DVOL / rv7d (a flat vol) the old Phi(d2) stays. Priced off spot: on the live
   books of 11.12 the expiry's forward moved the FV under 1c. Each row keeps the old number as `fv_naive`.
2. The sanity check before the deploy (live markets of 11.12, mean FV - mid by K/S): 0.85-0.95 went from -4.11c to
   +0.40c and 1.00-1.05 from -0.75c to +1.11c (both inside +/-1.5c); 0.95-1.00 (13 markets) went from -3.15c to +4.94c,
   outside the band. Checked against Deribit's own call marks without any model (BTC 13DEC26, a 46,000-46,500 spread:
   0.668 from the marks, 0.668 by BL, 0.583 naive): the math is right, and near the money Polymarket sits ~5c under
   Deribit. So BL may make FairBot buy Yes near the money; FairBot is on paper only.
3. Task 2: `risk_exposure(coin)` = the signed sum of max(cost, shares * mark), used by `_size_usd` for the per-coin cap
   (NET_DELTA) and for `TOTAL_NET_DELTA = 0.25` across BTC + ETH + SOL, each counting the same-direction resting buys.
   The page's exposure numbers are unchanged (mark to market).
4. Task 3: the paper archived as mode `paper@1553` (its markouts too) and started again at $600; Mode B's card, the
   paper gate (gate_equity0 = that first pass's equity, $600) and the taker's on/off state start again on the first
   pass of 1.553.
5. Tests: BL above naive under a negative skew and equal to Phi(d2) under a flat smile; a losing position never frees
   room; the third coin the same way blocked at 25%; the paper reset.
