# Polybot: where things stand

Last updated 29.11.2026, at version 1.476. The owner is in Vienna. Polymarket pays the
liquidity rewards once a day at 00:00 UTC (01:00 Vienna), so today's rewards are not in the
portfolio value until then.

## Urgent, open
- **The portfolio fell from about $620 to $583 on 29.11 within a few hours**, and the owner sees
  no rewards. It has not been diagnosed yet. Check it with the live data and the team:
  - Is it the marks of held shares? About $430 of the portfolio is held shares, mostly NVIDIA
    markets (Ornn, Jensen, H200, "Nvidia market cap < $4T").
  - Or is it realised losses from fills?
  - Explain it to the owner before changing anything.

## Waiting on the owner's decision
- **The unload pass for stranded holdings.** The team approved the principle on 29.11.
  - The problem: holdings in markets outside the pick get no resting sell. The theme limit
    (`BRAIN_PER_THEME`=2, both NVIDIA slots taken by the Jensen markets) and the family limit
    (`BRAIN_PER_FAMILY`=1) keep them out. Holdings worth about $430 sit for 32–122 days, and
    the bot has no cash to quote pairs.
  - The design the team chose: a separate pass in `_live_maker`, after the picked markets.
    - It runs only while `brain`, `use["sell"]` and `_brain_full_on` (the holdings cap) are all on.
    - Candidates: markets with |net| ≥ min_size that are not in `live_pick`. Largest $ held first,
      at most 10. Each must be in `self.mm` with a quote, not paused, and not in its last
      `BRAIN_DAYS_LEFT` days.
    - It ignores theme, family, N, score, rate, demotion, the stay rule and the re-entry ban.
    - It places a SELL only, never a buy: `_brain_sell_want` + `_live_pair_cap`.
  - Conditions:
    - The candidates never overlap the pick.
    - A `brain_event` is written when the unload set changes.
    - Unload fills and their P&L show on the card.
    - `_rs_pull` must cover these markets if the nvda or catalyst guard goes live.
    - `_live_score` and `_live_reads` must count these orders.
  - Rejected by the team:
    - raising `BRAIN_PER_THEME`, because it lets correlated NVIDIA buying back in;
    - exempting sell-only markets inside the pick, because of churn, bans and re-buying.
  - Residual: the "AI solves 0 more Millennium Prize Problems" holding (~$47) has a pool rate
    of 0 and may need a manual sale.
  - Do not build it before the drop above is understood and the owner says yes.

## Research card (1.474): guards in the shadow, live only through the brain's push button
| Guard | Verdict on | Rule set beforehand |
|---|---|---|
| theme ($ per theme capped at $120 or $150) | 2.12 | Needs 4 episodes, 24 h and 2 days. PUSH the tightest cap that cost under 15% of the window's reward. Without enough sample, DEFAULT-PUSH at $150. |
| unload (stop the adding side while the cap is on) | 2.12 | DEFAULT-HOLD unless the data decides otherwise. |
| nvda (NVDA stock moves 1.5% in 5 min, or its first 15 min) | 2.12 | Keep if the fill losses in flagged minutes are ≥3× the share of minutes flagged and the flagged minutes are under 10%. Kill if under 1.5× or over 15%. |
| catalyst (dated events, from 6 h before to 2 h after) | 2.12 | The same rule as nvda. The owner adds events in the card. |
| fill_rank (rank markets by reward minus fill cost) | 6.12 | PUSH if it is ahead on 5 of 7 days and on the mean. Note: `use["fill_rank"]` is not yet wired into `_brain_scores`. Wire it if it is pushed. |

Reminders are scheduled for 30.11 and 10.12.

## Things to watch
- **Unconfirmed cancels** are recorded as events now (the owner saw the warning for days). Analyse them.
- **The crypto bot shares the wallet's cash.** It bought BTC twice for $10 each. The owner knows; no change was made.
- **Merges** use the relayer key (Fly secrets `POLYMARKET_RELAYER_KEY`, `POLYMARKET_RELAYER_ADDRESS`).
- **Sells are checked against the token balance, buys against the whole wallet's cash.**
  - Maker sells of held shares (1.473) need no cash. They are what keeps the bot quoting when cash is out.
- **Lessons from earlier mistakes:**
  - "pair or nothing" would have hurt;
  - the min-size flicker was not the cause of the churn;
  - estimates of gains ran too optimistic.

  Check claims against the data.
