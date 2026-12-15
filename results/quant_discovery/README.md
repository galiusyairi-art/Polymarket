# Atlas Quant Discovery Suite: results (15.12.2026)

Read-only offline research, branch `claude/atlas-research`, GitHub Actions only. Nothing traded, the live bot was not
touched, `fairbot.py` / Neon untouched.

## תקציר מנהלים (עברית)

1. **אף משפחה לא עוברת את השער המחייב.** חמש משפחות נבדקו: A1, A2, A3 (מניות יומי, 2016-2026) ו-B1, B2 (חוזים
   עתידיים MNQ/MES תוך-יומי, 2016-2026).
2. **A1 (חזרה לממוצע), A2 (פער + נפח), A3 (תחילת חודש): נכשלות בבירור.** אף אחת מ-52 התצורות שלהן, לא רק הנבחרות,
   לא ניצחה את המדד מחוץ למדגם. ה-Sharpe הטוב ביותר בדיעבד: 0.47, 0.50, 0.28, מול 0.69 של SPY.
3. **B1 (זרימת סוף יום של תעודות ממונפות): נכשלת.** Sharpe 0.40 מחוץ למדגם, לא מנצחת כניסה אקראית.
4. **B2 (אזור הרעש של 30 דקות + VWAP): על הגבול.** הבונה דיווח "עובר", אבל שני המבקרים העצמאיים מצאו שמבחן ה-t
   חושב לפי עסקה. כשמקבצים לפי יום, היא נכשלת בבדיקת העלות הכפולה (t 1.79 מול 2.0 נדרש). בנוסף:
   - כמעט כל הרווח מ-MNQ.
   - 10 ימים הם 96% מהרווח.
   - אחרי הפרסום (06.2024) היא חלשה יותר (Sharpe 0.89).
5. **לא נמצאו באגים במנועים.** הבקרה הידנית: 5 עסקאות לכל משפחה חושבו מחדש עד הסנט. אין הצצה לעתיד. שני הבאגים
   מהמחקר הקודם (עמלה על מניות לא מותאמות, תשואה כוללת עם דיבידנדים) תוקנו ונבדקו.
6. **המלצה:** שום דבר לא עולה לכסף אמיתי. רק B2 על MNQ בלבד מתאימה לכרטיס צל, עם כללי הכרעה שנקבעים מראש. זה
   יקרה אחרי 18.12, ורק באישור הבעלים (מפרט למטה).

## Pass/fail table (the IS-selected configuration, locked OOS)

| Family | IS-selected config | OOS Sharpe | Key OOS numbers | Builder | After audit |
|---|---|---|---|---|---|
| A1 mean reversion | K5, MOC, regime on, time stop 7 | 0.27 (bench 0.69) | excess CAGR −7.57%, NW α t −0.04, OOS1 −0.82%, OOS2 −13.62%, 2x costs CAGR −1.08% | FAIL | **FAIL** |
| A2 gap/volume drift | g 7%, v 3.0, hold 20, next open | 0.46 (bench 0.69) | excess −4.12%, α t 0.64, stripped universe Sharpe 0.22 | FAIL | **FAIL** |
| A3 turn of month | T-2, no trend filter, QQQ | 0.14 (bench 0.69) | excess −5.65%, α t −0.35, no-cliff fails | FAIL | **FAIL** |
| B1 EOD lev-ETF flow | 14:30, 1.5%, exit 15:50, stop 1% | 0.40 | $8.16/contract t 0.96 (241 trades), random-control p 0.19 | FAIL | **FAIL** |
| B2 noise area + VWAP | k 1.0, re-entry, skip chop | 1.075 | $20.01/contract, t 2.44 per trade / **2.13 day-clustered**; 2x costs t 2.06 per trade / **1.79 clustered** | PASS | **BORDERLINE: fails the 2x-cost check once trades are clustered by day** |

OOS windows: Track A 2021-01-01..2026-12-14 (OOS1 to 2023-09, OOS2 from 2023-10); Track B 2023-01-03..2026-12-14
(B2 pre-publication to 2024-05, post-publication from 2024-06).

## Data (sources and limits)

- Track A: Yahoo daily bars 2014-06..2026-12-14, 934 symbols; index members from Wikipedia lists as of 15.12.2026,
  applied back to 2016 (survivorship: biases toward passing; the stress tests exist for this).
- Track B: Alpaca SIP 1-minute bars, QQQ and SPY, 2016-01-04..2026-12-14 (2,753 sessions, none dropped). Futures P&L =
  ETF return × prior-day Yahoo NQ=F / ES=F level × multiplier. MNQ/MES exist only since 2019; earlier years are a
  hypothetical micro contract.
- IBKR MNQ/MES history is reachable only through the live server, which this study may not touch. Parity was checked
  against Yahoo futures instead: QQQ vs NQ=F correlation 0.992 (30 min), 0.998 (daily); SPY vs ES=F 0.9997 / 0.996.

## Audit (mandatory quant + chaos review, independent of the builders)

1. **Pre-registration:** each grid and selection rule was committed before its first results (Track A ce2dbe5,
   Track B 0ca02f7). One later change, Track A's "no same-day re-buy after a stop", was pushed before the first full
   run's results were committed. It is a realism fix, moved A1 against the strategy (Sharpe 0.30 → 0.27) and changed
   no selection or verdict.
2. **Hand recompute to the cent:** 15 Track A trades on freshly fetched bars, including splits (ODFL, MLI), stops and
   dividends, all within $0.011. All 3,092 Track B trades at 1x and 2x costs, largest difference 5e-7.
3. **Causality:** truncation, shift and planted-leak tests pass on real data (0 mismatches); each self-test catches
   a planted look-ahead.
4. **Engines:** cash never below $0 (minimum $0.014), gross ≤ 1.0x, idle cash earns SHY total return, A3 in-cash days
   equal SHY. B2 fills at the open of the minute after the 30-minute close (realistic), and positions are flat by
   15:58.
5. **Findings that change a verdict:** B2's expectancy t-stat counted trades as independent. 180 of 419 trade days
   have both MNQ and MES, plus re-entries. Clustered by day: 1x t 2.13 (passes), 2x t 1.79 (fails).
6. **Other findings, not verdict-changing:**
   - A1's −40% tail-stress gate is so harsh that no 5-slot mean-reversion book could pass it. It should not be
     reused as written. A1 fails without it anyway.
   - B2's "no-cliff" rule (≥ 50% of base Sharpe) is lenient: k×0.8 keeps Sharpe 0.69, t 1.65.
   - B2's random control mostly repeats its t-test.
   - Yahoo records some spin-offs as splits (ILMN/GRAIL), which affects commission share counts only.
   - Track A MOC fills use the close-based signal at that same close: a mild optimism, documented.
   - A test bug in Track B's planted-leak self-test was fixed during the build. The engine was unaffected.
7. **Multiple testing:** five families. B2's daily-Sharpe one-sided p 0.016 becomes about 0.08 family-wise.

## Track C: correlations and the combination

- `correlation_matrix.csv`: daily returns net of the cash rate, the IS-selected configs, on the common OOS window
  2023-01-03..2026-12-14. The full-window version is `correlation_matrix_full.csv`.
  - All pairs are below |0.23|.
  - B2 is slightly negative with every equity family.
- `summary.json` → `combo_all_five_equal_risk`: inverse-vol weights estimated on IS only (2016–2020), applied OOS,
  against the vol-matched SPY/SHY blend. It is a diagnostic only: four of its five legs failed. The Track B legs
  dominate the weights, because 1 contract on $80k has low vol.
- `combo_near_pass` holds B2 alone, the only near-pass.

## Track C: online shadow card spec for B2 (design only; after 18.12 and only with the owner's explicit yes)

- **Scope:** MNQ only. MES fails on its own.
- **What it does:**
  - Live IBKR MNQ 1-minute bars in RTH (the radar's own data connection, read-only).
  - It computes sigma_m from 14 prior sessions, the Upper and Lower bands, and VWAP on each 30-minute close.
  - It records a would-be entry or exit at the next minute's real bid/ask (a buy at the ask, a sale at the bid), plus
    $1.24 RT fees.
  - It never places an order.
- **What it logs:** the would-be trades, the real spread at each decision, slippage against the backtest's assumption
  (0.50 pt spread + 0.25 pt), and the same trades re-simulated on QQQ bars (backtest parity).
- **Verdict rules, set before data:**
  - The gate is checked at 60 sessions; at most 90 sessions (about 4 months).
  - GO (→ the owner is asked about a paper test, never live directly), when all of these hold:
    - day-clustered expectancy ≥ +$10/contract after real costs, with t ≥ 1.5;
    - real slippage ≤ 1.5× the backtest's assumption;
    - live/backtest parity ≥ 90% of decisions;
    - positive both with and without the best 3 days.
  - DROP when any of these holds:
    - expectancy ≤ 0 at 60 sessions;
    - real slippage > 2× the assumption;
    - parity < 80%.
  - Otherwise, extend to 90 sessions, then DROP.
  - Always report the big-move-day split (the edge lives on the largest-range fifth of days).

## Files

`backtest_summary.csv`, `backtest_yearly.csv`, `backtest_sensitivity.csv`, `backtest_equity_curves.csv`,
`correlation_matrix.csv` (+ `_full`), `summary.json`, `audit.json`, `TRACK_A_NOTES.md`, `TRACK_B_NOTES.md`,
`families/<family>/` (each family's own outputs: trades, hand checks, causality), `scripts/` (`research_quant_a.py`,
`research_quant_b.py`, `research_quant_c.py`, and `research_dna_scalp.py`, which B imports for the Alpaca downloader).
Each script runs `--selftest`.
