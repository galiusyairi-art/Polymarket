# To the Polybot team, from the owner & advisor (11.12.2026)

(Received from the owner. Built in version 1.554: tasks 1 and 3 of it (the Breeden-Litzenberger price, the caps at
max(cost, value) and the cap on the coins together) were already live in 1.553 from the advisor's letter of the same
morning; 1.554 adds tasks 2, 4 and 5. The team's notes on how each point was built are at the end.)

Thank you for the v1.543/v1.552 export and `fairbot_markouts.csv`—the markout instrumentation caught a **critical pricing-math bug**, a **risk-cap leak**, **two live-profitability bottlenecks**, and **five paper-vs-live simulator gaps**.

Please implement all of the following as **v1.553** in `polybot/fairbot.py` (do NOT modify `arb.py`, `atlas.py`, `mentor.py`, or `papertests.py`), then reset paper cleanly to `$600`.

### Diagnosis Summary (from `neon-full-20261211-0011.zip`)
1. **The +$128.32 paper gain was directional luck, not FV alpha:** 81/83 fills and 18/18 open positions were SHORT crypto (`No` on `above`, $310.33 cost, $0 LONG) when BTC/ETH/SOL dropped 2–3%. Only 2 trades closed ($21.30 realized).
2. **Missing Breeden-Litzenberger term in digital pricing:** Evaluating Φ(d2(σ(K))) with strike IV σ(K) omits −Vega·∂σ/∂K. Under crypto's steep downside Put skew, this systematically underpriced ITM `above` contracts by **4–7c** (e.g., ETH $1,300 Dec 16: naive `80.3c` vs BL `86.8c` vs Polymarket `87.0c`), triggering phantom `No` buys. `fairbot_markouts.csv` confirmed it: 11/12 post-1.543 Taker BUYs had negative `+1h` markout (`-0.57c`), while Maker BUYs averaged `+1.50c`.
3. **Live-profitability killers in current execution:**
   - `POLL = 5.0s` + `MIN_DAYS = 1.0` + symmetric `REFRESH_MOVE = 0.015` leaves resting quotes exposed to 50ms WebSocket snipers on high-gamma 1-day expiries.
   - Maker exits quote at `FV + 2.5c` with a 24h `TIME_STOP`, resulting in **81 BUYs vs only 2 SELLs** (capital locks up in directional bags instead of turning over).
4. **Paper-vs-live optimism gaps:** Instant 0s paper cancels, shrinking queue on book drops, 100% fills on crossed books regardless of depth, retroactive 60% fill clipping, and no `-3%` halt simulation in paper equity.

### Task 1: Exact Breeden-Litzenberger Digital Pricing
- For European `above` / `below` contracts when Deribit `smiles` are available, compute `FV` via central finite-difference call spread off `_total_var(smiles, now, expiry, K)`: ε = 0.005·K (`K_lo = K - eps`, `K_hi = K + eps`); σ_lo and σ_hi from `_total_var` (the expiry's forward F if present in `smiles`, otherwise spot S); undiscounted Black-76 / Black-Scholes calls; P_above = clamp((C(K_lo, σ_lo) − C(K_hi, σ_hi)) / 2ε, 0.01, 0.99). For `below`, `1 - P_above`. Fall back to Φ(d2) only when flat IV / DVOL / `rv7d` is used.
- **Post-deploy sanity check (report in output):** live mean `(FV - mid)` across `above` moneyness buckets (`0.85–0.95`, `0.95–1.00`, `1.00–1.05`), centered near `0c` (within `±1.5c`) with no systematic negative bias on ITM strikes.

### Task 2: Live Profitability Upgrades (Anti-Snipe + Fast Capital Turnover)
- **Avoid HFT high-gamma expiries:** `MIN_DAYS` from `1.0` to `3.0` (keep `MAX_DAYS = 21.0`): 3–21 day strikes.
- **Faster spot + Asymmetric Anti-Snipe:** `POLL` from `5.0s` to `2.0s` (or Binance WebSocket spot if already available in `feeds.py` without adding instability). Replace symmetric `REFRESH_MOVE = 0.015` with asymmetric refresh: FV **against** a resting quote (drops for a resting `BUY`, rises for a resting `SELL`) by `>= ADVERSE_REFRESH = 0.008`: cancel/replace immediately; **in favor**: keep `REFRESH_MOVE = 0.015`.
- **Fast Capital-Recycling Exits:** in `_desired()`, for ALL held positions (`Maker` and `Taker` origins), exit at `fv_t + EXIT_PAD` (`EXIT_PAD = 0.005`), skewed tighter (down to `fv_t`) by inventory size, instead of `fv_t + HALF_SPREAD` (`+2.5c`). `TIME_STOP` from `24 * 3600` to `6 * 3600`: after 6 hours held, offer at `min(fv_t, best_ask)`.

### Task 3: Risk-Cap Leak & Portfolio Crypto Delta Cap
- Each filled position's directional exposure as **`max(p["cost"], p["shares"] * mark)`** in `pos_exposure()` / `_size_usd()`.
- **`TOTAL_NET_DELTA = 0.25`** (max `$150` combined net directional exposure across BTC + ETH + SOL on `$600`, counting filled positions + same-direction resting buys).

### Task 4: Paper-to-Live Simulator Fidelity Hardening
1. **Cancel Latency Window (`CANCEL_LATENCY = 1.0s`):** a paper cancel marks the order `cancelling` with `cancel_at = now + CANCEL_LATENCY`; any adverse print or book cross through its price in that window STILL fills it.
2. **Conservative Queue Model:** remove `o["queue"] = min(o["queue"], sum(s for ...))` from `_paper_fills()`; decrement the queue only by matched prints at that price.
3. **Depth-Limited Crossed-Book Fills:** a crossed book fills only the crossing depth (`sum(sz for p, sz in opp_levels if crosses)`), not `got = left`.
4. **Remove Retroactive 60% Fill Clipping:** remove the `room = MAX_OPEN_COST_FRAC * bankroll - open_cost()` clamp in `_paper_fills()`; the 60% is enforced before placing orders.
5. **Live-Equivalent Halt Curve:** paper keeps collecting data without halting, BUT track a parallel `live_equiv_pnl` / `live_equiv_trades` (excluding any trades entered on a UTC day *after* daily net PnL breached `-3%`), and display both raw paper PnL and `live_equiv_pnl` in `summary.json` and the gate card.

### Task 5: Clean Paper Reset & Verification
- Archive current paper data as `paper@1553`, and cleanly restart `paper`, Mode B's card (`card_b_since`), and the 7-day Paper Gate (`gate_since`, `gate_equity0 = 600.0`) at `$600`.
- **Unit Tests:** (1) BL above naive under negative skew, = Φ(d2) under flat vol; (2) asymmetric refresh cancels at once on a `0.8c` adverse FV move, holds on a `1.0c` favorable one; (3) exits near `fv_t + 0.5c` (not `+2.5c`) and `time_stop` at 6h; (4) `max(cost, mark)` prevents averaging down past `NET_DELTA`, `TOTAL_NET_DELTA` caps BTC+ETH+SOL at `25%`; (5) a paper order hit in its `1.0s` cancel window fills; the queue does not shrink when book size drops without prints; crossed-book fills respect the available depth.
- `python3 -m pytest tests/ -q` (100% pass), bump `VERSION`, log in `STATUS.md`, report the live moneyness-bucket `(FV - mid)` diagnostic right after deployment.

### 7-Day Code Freeze & Scheduled Review
- Move the scheduled FairBot review/report from **12.12** to **18.12.2026** (7 full days post-reset).
- **Strict freeze:** once live and the `(FV - mid)` sanity check passes, no tuning of thresholds or strategy parameters and no paper reset during the 7 days (bug fixes only for actual crashes or broken feeds).
- On **18.12.2026**, export the full Neon ZIP (`fairbot_markouts.csv`, `summary.json`, raw paper PnL and `live_equiv_pnl`).

---

## The team's notes on how it was built (1.554)

1. The version: 1.553 was already live (tasks 1 and 3, from the advisor's letter of the same morning; see
   2026-12-11-advisor-to-team.md). So this is 1.554, and 1.553's own run is archived as `paper@1554` (`paper@1553` is the
   run before the BL fix). papertests.py, arb.py, atlas.py and mentor.py are untouched by 1.554.
2. MAX_DAYS: the code had 30, not 21; set to 21 as the letter's "3-21 day strikes" asks.
3. POLL 2 s: each pass reads every tracked market's books (`/books`, 100 tokens a call). At 5 s FairBot used ~5% of
   the server's one CPU; at 2 s, with the 3-21 day window (fewer markets), about twice that. No WebSocket: feeds.py's
   Binance socket is the engine's, not FairBot's.
4. The refresh: FV in the token's own terms (a No buy is hurt by Yes's FV rising). Against it by 0.8c: replaced at once;
   otherwise at 1.5c either way, as before.
5. The exits: every position at FV + 0.5c x (1 - its value / the market's cap, PER_MARKET 8%), so down to FV as it
   nears the cap; post-only (never under the best bid + a tick); min(FV, ask) after 6 hours.
6. The cancel second: a cancelled paper quote leaves the book at once for the bot (a new one can go in, as live), and
   stays fillable for 1 s by the prints in that second; the prints are read in turns (20 markets every 10 s), so it is
   kept until its market's prints were read 5 s past its cancel (at most 3 minutes). A cross is seen only in the pass
   it was cancelled in (the books are read once a pass).
7. The cross: only the size that crossed since the last look fills (the same resting size showing on the next pass
   is not counted again).
8. The live-equivalent book is its own paper mode (`paper_le`): every paper Maker / Taker fill is copied into it unless
   its own day is already past -3% of the bankroll (checked once a pass); a sale there never sells more than it holds;
   its positions settle as paper's. Its P&L and fill count show on the gate card, in the tab's state and in
   summary.json (`strategy2_fairbot.pnl`), its trades in fairbot_trades.csv under mode `paper_le`.
9. The review moved to 18.12.2026 (09:00 Vienna). The ZIP's button needs the owner's sign-in; the review reminds them.
