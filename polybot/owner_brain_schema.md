# Owner brain ("מוח הבעלים"): the export schema (1.605)

The owner & advisor's spec of 18.12.2026, Part 2 and Part 3. `polybot/owner_brain.py` records every owner action
under the radar / semi-automatic tab, plus negative controls, each with a strictly causal feature snapshot (only bars
closed by the event's minute; the quote as it was at the event's second). Outcomes are graded later in the background.

The export `owner-brain-YYYYMMDD.zip` holds `owner_brain_events.csv`: one row per event, these columns:

## Identity
| column | meaning |
|---|---|
| `id` | the event's id (increasing) |
| `ts` | unix seconds of the event |
| `time_ny` | `YYYY-MM-DD HH:MM:SS` New York |
| `day` | `YYYY-MM-DD` New York (the chronological split's unit) |
| `event_type` | `ARM`, `DISARM`, `UNARMED_PEER`, `ENTRY_ARMED_FLOOR`, `ENTRY_MANUAL_ICON`, `IGNORED_SIGNAL`, `HOLD_TICK`, `MANUAL_ADD`, `DRAG_SL`, `DRAG_TP`, `MANUAL_CLOSE`, `AUTO_EXIT_CEILING`, `AUTO_EXIT_STOP` |
| `sym` | the stock |
| `decision_group_id` | an `ARM` and its `UNARMED_PEER` rows share it (else empty) |
| `mode` | `SIM` / `LIVE` / `PAPER` / empty |
| `entry_source` | `ARMED_FLOOR` / `MANUAL_ICON` / empty |
| `via` | for a manual entry: `flame` (the blinking mark's icon) or `trade_mode` (the trading mode's long / short buttons) |
| `direction` | `LONG` / `SHORT` / empty |
| `size_usd` | the entry's / add's dollars |
| `trade_ref` | links an entry to its management and exit rows: `live:<radar_trades id>` or `sim:<sym>:<entry ts>` |

## Context (empty when not relevant)
`trigger_tf`, `preset`, `entry_usd`, `auto_exit_ceiling` (0/1), `single_shot` (0/1);
for a manual entry: `sig_side` (`floor`/`ceiling`), `sig_tf` (`1m`/`5m`), `sig_bars_ago`, `sig_secs_ago` (the newest
mark locked within the last 5 bars of either timeframe, else empty);
in a trade: `time_in_trade_sec`, `unrealized_pnl_usd`, `unrealized_pnl_pct`, `adds_so_far`, `dist_to_stop_pct`,
`new_floor_formed_since_entry` (0/1), `ceiling_fired_since_entry` (0/1);
for a drag: `old_px`, `new_px`; for an exit: `exit_reason` (`ceiling`, `floor`, `stop`, `manual`, `trail`, ...).

## Features (`f_` prefix, causal: bars closed by the event's minute, the quote at the event)
`f_bid`, `f_ask`, `f_spread_bps`, `f_book_imbalance`,
`f_last_floor_1m_bars_ago`, `f_last_ceiling_1m_bars_ago`, `f_last_floor_5m_bars_ago`, `f_last_ceiling_5m_bars_ago`,
`f_last_pattern` (`tweezer`/`spring`/empty), `f_dist_from_last_floor_pct`, `f_vol_ratio_20`, `f_wick_ratio`,
`f_close_pos_in_bar`,
`f_above_vwap` (0/1), `f_dist_vwap_atr`, `f_above_ema20_1m`, `f_above_ema20_5m`, `f_above_ema20_15m` (0/1),
`f_ema20_slope_5m`, `f_ret_5m`, `f_ret_15m`, `f_day_change_pct`, `f_atr14_pct`, `f_minutes_since_open`,
`f_dist_day_high_pct`, `f_dist_day_low_pct`, `f_dist_orh_15m_pct`, `f_dist_orl_15m_pct`, `f_dist_prev_day_close_pct`,
`f_qqq_above_vwap` (0/1), `f_qqq_ret_1m`, `f_qqq_ret_5m`, `f_qqq_ret_15m`, `f_spy_above_vwap` (0/1), `f_spy_ret_5m`,
`f_relative_strength_vs_qqq_15m`,
(1.610) the signal quality v1 (`signal_quality.py`) of the newest mark on the event's timeframe locked by the event (at
most 5 bars before it; an `IGNORED_SIGNAL` its own mark): `f_sig_q_score` (0-100), `f_sig_q_conf` (0-6 pillars),
`f_sig_q_tier` (`T1`-`T4`), `f_sig_q_pillars` (the six pillars' points, `candle/levels/tape/volume/trend/time`),
`f_sig_q_side`, `f_sig_q_secs_ago` (seconds from its lock to the event).
Missing values are empty cells. Percent values are in percent (0.5 = 0.5%).

## Outcomes (`o_` prefix, graded in the background; empty until known)
- entries: `o_pnl_usd` (net of IBKR's commission where known), `o_pnl_pct` (of the money put in), `o_win` (0/1),
  `o_mfe_pct`, `o_mae_pct` (best / worst move in the trade's favour / against it, from 1-minute bars),
  `o_exit_reason`, `o_hold_sec`;
- exits (`MANUAL_CLOSE`, `AUTO_EXIT_*`): `o_markout_5m_pct`, `o_markout_15m_pct`, `o_markout_30m_pct` (the price move
  after the exit, signed in the trade's direction: positive = the exit left money on the table);
- `ARM`, `UNARMED_PEER`, `IGNORED_SIGNAL`, `HOLD_TICK`: `o_fwd_15m_pct`, `o_fwd_30m_pct` (the return after the event),
  `o_floor_win_30m` (0/1: a floor locked within 30 minutes after the event whose long, entered at the next minute's
  open, reached +0.3% before -0.3%).

The training script (`scripts/train_owner_brain.py`) reads this CSV only.
