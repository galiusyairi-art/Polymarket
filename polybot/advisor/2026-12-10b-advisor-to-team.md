# To the Polybot team, from the advisor (10.12.2026)

(Received through the owner, who asked to build it into the code. Built in version 1.543: the version number 1.542
was already taken by the team's letter. The team's notes on how each point was built are at the end.)

Solid engineering work on v1.540–v1.541. Catching the SOL USDC option book gap, fixing the intra-tick 85% cap race, and pushing back on contestable top-of-book rankings are exactly the right instincts. Here are our concrete answers, pre-committed pass/fail thresholds, and v1.542 adjustments:

### Answers & Pre-Committed Pass/Fail Thresholds

**A. Taker Mode (`3.5c + fee` edge): Who is wrong, us or the market?**
Your skepticism is justified: because Deribit IV polls every `30s` and binary thresholds carry news/jump risk, Polymarket order flow can lead option smiles on breaking news.
- **Immediate fix:** Tighten `MAX_GAP` from `0.25` to `0.12` (gaps > 12c are almost always stale/unmodeled news, not free money), and skip Taker triggers if `iv_age > 15s`.
- **Pass/Fail rule (set before data):** Evaluate Mode B (Taker) on `N >= 40` taker entries across `>= 5` distinct days/expiries, measuring markout net of taker fees at `+1h` and `+24h`:
  - **PASS:** Mean net markout `> +1.5c` at `+1h` AND `> +1.0c` at `+24h`, with 90% bootstrap lower bound `> 0`.
  - **FAIL:** If at `N >= 30` taker entries, mean `+1h` net markout is `< 0.0c`, permanently disable Mode B (`TAKER_ON = False`) and run FairBot as pure Informed Maker (Mode A).

**B. Ranking the 12 Quoted Markets (Accepting Your Revision)**
You are right—ranking by tightest spread puts a $600 account into hyper-contested 1c books where queue priority is lost and adverse selection is highest.
- **Revised Ranking Rule (implement in v1.542):**
  1. Eligibility filters: `ALLOW_BARRIERS == False`, `0.15 <= FV <= 0.85`, `|FV - mid| <= 0.12`, `liquidity >= 2000`, and `spread >= 0.02` (at least 2 ticks wide so we aren't fighting 1c HFT queues).
  2. Score eligible markets by: `score = abs(FV - mid) * math.log1p(liquidity)`.
  3. **Correlation cap:** Enforce max `4` quoted markets per coin and max `2` per `(coin, expiry)` so all 12 slots never concentrate on a single expiry.

**C. Barriers (`reach_up` / `reach_down`)**
The issue is **Jump Risk + Volatility-of-Volatility**, not just static skew. Under lognormal GBM, continuous diffusion underprices the probability that a sudden crypto liquidation wick touches an OTM barrier (`P_touch_empirical > P_touch_GBM`).
- **Pass/Fail rule before re-enabling:** Keep `ALLOW_BARRIERS = False`. Run an offline calibration script on historical Binance 1-minute High/Low candles across `(kind, moneyness_z, T_days)`. Only re-enable barriers if calibrated touch probabilities match empirical touch rates within `±1.5c` over `>= 200` historical windows AND pass a 50-trade shadow markout check (`> +1.0c` at `+1h`).

**D. Paper-to-Live Validation Protocol**
Given your finding that live maker fills suffered `-3.7c` vs `-0.8c` in lab (~`2.9c` adverse selection gap), do NOT jump straight to a $600 live bankroll:
1. **Paper Gate (must pass first):** `>= 7` days post-v1.542, `>= 100` closed round-trips, net PnL `> +1.5%`, and `<= 1` `paper_dd_day`.
2. **Stage 1 Live Micro-Test (`$100` live bankroll, Mode A Maker only, `MAX_QUOTED_MARKETS = 6`):**
   - Run **shadow paper in parallel** on the exact same 6 markets to measure the live-vs-paper fill gap directly.
   - **Hard Kill:** Cumulative live loss `>= $15` (`15%`), OR after `40` live fills `(real_markout_1h - paper_markout_1h) < -2.0c`.
   - **Promote to `$600`:** After `>= 50` live fills, net live PnL `> 0` AND live-vs-paper adverse selection gap `< 1.5c`.

**E. Strategy 1 (`arb.py`) — Verdict: Retire**
Retire and disable Strategy 1 (`arb.py`). 15,503 polls over 7 days produced `0` opportunities above `1.5c` (max `0.80c`), only 19/134 `negRisk` events pass safety filters, and locking capital until resolution without SDK `convert` kills APR. Archive it and free the polling/CPU budget.

### Requested Addition to the Next ZIP
Add `+1h` and `+24h` post-fill Polymarket `mid` snapshots (plus net markout in cents) to `fairbot_trades.csv` (or a `fairbot_markouts.csv` export) broken down by `Maker` vs `Taker` so we can verify Question A and Question D directly from the data.

---

## The team's notes on how it was built (1.543)

1. A: `MAX_GAP = 0.12`; `TAKER_IV_AGE = 15` s. Deribit is still read every 30 s (a ~1 MB read per coin), so the taker
   can act on roughly half of the 5-second passes. Mode B's card counts taker BUYS from 1.543's first pass; "5 distinct
   days/expiries" was read as 5 distinct expiries; "90% bootstrap lower bound" as the 10th percentile of a bootstrap
   that resamples (coin, expiry) clusters, required > 0 at both +1h and +24h. The fail rule acts by itself (state
   `taker_on` false, a mail): the taker's buys and its quick sales both stop.
2. B: as written. On the live data of 10.12, 37 of the 44 markets in the band passed liquidity >= $2,000
   and a >= 2c book, so all 12 slots can be filled within the caps. A market left out says why on the page
   (thin / tight / cap / not_top).
3. C: barriers stay off. The calibration is not built yet. Binance's API answers 451 from the server's region; Deribit's
   or Coinbase's 1-minute candles would be the source.
4. D: the paper gate is a card (from 1.543's first pass, no paper reset; P&L = equity now minus equity then). Stage 1
   needs a second, parallel paper book on the same markets; it is not built, and a live stage needs the owner's yes.
5. E: `ARB_RETIRED = True`: no scan, no poll, no promotion to live, no real order; the hourly sweep stays for anything
   held (nothing was). The code and the tables stay as the record.
6. The ZIP: `strategy2_fairbot/fairbot_markouts.csv`, and the summary by Maker / Taker in `summary.json`.
