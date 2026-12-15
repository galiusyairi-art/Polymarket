# Track B notes (B1, B2): data, parity, limitations

Generated 2026-12-15 19:39 UTC by `scripts/research_quant_b.py --run`.

## Data

- **MNQ <- QQQ**: Alpaca Market Data v2 1-minute bars, adjustment=split, feeds sip: 132 months; RTH sessions 2016-01-04..2026-12-14 (2753 sessions, 22 13:00 closes, 0 dropped short sessions [], 115 missing minutes filled flat at the prior close, 43 ex-dividend sessions with the prior close adjusted). Futures level: Yahoo NQ=F daily close of the prior day.
- **MES <- SPY**: Alpaca Market Data v2 1-minute bars, adjustment=split, feeds sip: 132 months; RTH sessions 2016-01-04..2026-12-14 (2753 sessions, 22 13:00 closes, 0 dropped short sessions [], 74 missing minutes filled flat at the prior close, 43 ex-dividend sessions with the prior close adjusted). Futures level: Yahoo ES=F daily close of the prior day.
- Book calendar: 2753 sessions 2016-01-04..2026-12-14.
- Idle cash / benchmark: Yahoo SHY and SPY daily adjusted closes (total return).

## Tracking parity (substitute for IBKR futures history)

IBKR MNQ/MES history is only reachable through the live server, which this study must not touch. The ETF-to-futures mapping is therefore checked against Yahoo's continuous front-month NQ=F / ES=F bars (5-minute bars for ~60 days, 1-hour bars for ~730 days): returns between the same clock marks, futures bar close vs the ETF price at that minute. EOD = 16:00 to 16:00 (ETF with its dividend added back). Roll days of the continuous futures series show up as EOD outliers; a second line drops days with |difference| >= 1%.

- MNQ 5m_30min (2026-10-07..2026-12-14, 617 bars): intraday_30m: n=568, corr=0.9916, beta=0.988, TE=4.37 bps/period (2.50%/yr), mean |diff|=0.62 bps; eod_16h: n=45, corr=0.9974, beta=0.994, TE=15.94 bps/period (2.53%/yr), mean |diff|=4.40 bps; eod_16h_excl_roll_outliers: n=44, corr=1.0000, beta=0.999, TE=2.02 bps/period (0.32%/yr), mean |diff|=2.13 bps
  - EOD days excluded as roll outliers: 1
- MNQ 1h_hourly (2024-07-26..2026-12-14, 4136 bars): intraday_60m: n=3537, corr=0.9939, beta=1.001, TE=4.36 bps/period (1.70%/yr), mean |diff|=0.84 bps; eod_16h: n=576, corr=0.9976, beta=1.000, TE=10.26 bps/period (1.63%/yr), mean |diff|=3.15 bps; eod_16h_excl_roll_outliers: n=574, corr=0.9984, beta=1.002, TE=8.26 bps/period (1.31%/yr), mean |diff|=2.80 bps
  - EOD days excluded as roll outliers: 2
- MES 5m_30min (2026-10-07..2026-12-14, 617 bars): intraday_30m: n=568, corr=0.9997, beta=1.001, TE=0.59 bps/period (0.34%/yr), mean |diff|=0.40 bps; eod_16h: n=45, corr=0.9957, beta=0.989, TE=13.39 bps/period (2.12%/yr), mean |diff|=3.86 bps; eod_16h_excl_roll_outliers: n=45, corr=0.9957, beta=0.989, TE=13.39 bps/period (2.12%/yr), mean |diff|=3.86 bps
  - EOD days excluded as roll outliers: 0
- MES 1h_hourly (2024-07-26..2026-12-14, 4136 bars): intraday_60m: n=3537, corr=0.9903, beta=1.003, TE=4.30 bps/period (1.67%/yr), mean |diff|=0.80 bps; eod_16h: n=576, corr=0.9964, beta=1.002, TE=8.98 bps/period (1.43%/yr), mean |diff|=3.06 bps; eod_16h_excl_roll_outliers: n=576, corr=0.9964, beta=1.002, TE=8.98 bps/period (1.43%/yr), mean |diff|=3.06 bps
  - EOD days excluded as roll outliers: 0

## Results (selected config, OOS, book 1 MNQ + 1 MES, fixed 1 contract, 1x costs)

- **B1** `te14:30_thr1.5%_x15:50_stop1%`: OOS Sharpe 0.40, 241 trades, exp $8.16/contract (t 0.96), net $1966; verdict **FAIL**; failed checks: ['oos_sharpe', 'expectancy', 'random_control', 'cost_stress_2x', 'no_cliff']
- **B2** `k1_reentry_skip_chop_lb14_rv0.1_gap0.0015`: OOS Sharpe 1.08, 873 trades, exp $20.01/contract (t 2.44), net $17465; verdict **PASS**; failed checks: none

## Limitations

- ETF proxy, not futures prints: signals and fills are QQQ/SPY 1-minute bars; the futures P&L is the ETF return scaled by the prior day's futures close. Basis moves, the futures' own microstructure, the overnight session and roll dates are not modelled. MNQ/MES only exist since May 2019; earlier years are a hypothetical micro contract on the NQ/ES level.
- Fills are at the open of the 1-minute bar after the decision (the stop at its price, or the bar's open if it gapped through). The SPEC's cost (fees + 0.5 pt spread + 0.25 pt slippage for MNQ; 1.25 + 1.25 for MES) is the only friction; no extra market impact.
- Futures P&L is not rounded to ticks (the ETF return times the level is continuous).
- Dividends: on ex-dates the prior close is lowered by the cash dividend (Yahoo list) so the day's move matches the futures, which do not drop; if the dividend list was missing this is said above.
- 13:00 closes come from the NYSE calendar rule (day after Thanksgiving, July 3 and December 24 when Monday-Thursday) plus a data check; B1 skips them, B2 flattens at 12:58.
- Yahoo futures levels are the continuous front month (roll jumps); a missing level falls back to the ETF close x a fixed ratio (counted above if it happened).
- Sharpe for the gate is on daily P&L / $80,000 excluding the SHY return on idle cash (excess of cash); the equity curves and daily_returns.csv `ret` include SHY.
- The B1 catastrophe stop is the fixed 1.0% (the SPEC's 1.5x intraday ATR alternative was not tested, to stay inside the 24-config budget).
- One selection per family across both instruments (declared before results); per-instrument gate checks are diagnostics only.

## Notes from this run

- Yahoo files present: ['ES_F_1d', 'ES_F_1h', 'ES_F_5m', 'ES_F_divs', 'NQ_F_1d', 'NQ_F_1h', 'NQ_F_5m', 'NQ_F_divs', 'QQQ_1d', 'QQQ_divs', 'SHY_1d', 'SHY_divs', 'SPY_1d', 'SPY_divs']

## Honest bugs / caveats found while building

- None found in the engine by the self-test or the hand check at the time of writing; see each family's handcheck.md and causality.txt for this run's evidence.
