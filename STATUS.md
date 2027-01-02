# Polybot: where things stand

Last updated 23.12.2026, at version 1.614. The owner is in Vienna. Polymarket pays the
liquidity rewards once a day at 00:00 UTC (01:00 Vienna), so today's rewards are not in the
portfolio value until then.

## Open: the owner's goal for the marks (28.12.2026) — research started
- The owner: "we're here to learn and to produce at least 25% success in the marks ... the system should filter out what
  isn't quality and produce at least 20-25% success per mark, even if it takes time, research, compute".
- Data: the 1.559 research's 2-year Alpaca SIP 1m cache (12.2024-12.2026; AMD, COIN, INTC, NVDA, PLTR, QQQ, SNDK, TQQQ,
  TSLA) on claude/atlas-research, copied to the session's scratchpad. IONQ / TSLL / LAES not in it (an Actions run with the
  existing Alpaca secrets can add them).
- Order: the chaos researcher pre-registers "success" (a 25% that can't be gamed: wins over losses and over a matched
  random baseline, under one fixed rule), a locked holdout (the last 6 months) and the pass rules; the expert builds the
  causal dataset (every mark, its features at the lock, outcomes under several rules, random / opposite baselines); then
  the filter research on the development months only; one final holdout run; then a shadow card, never live first.
- Pre-registration (the chaos researcher, scratchpad goal25/PREREG.md): the rule frozen = the live 0.25 x ADR5 / 60 min.
  Base rates on 72,185 marks (Jan 2025-Jun 2026, no filter): win 17.0 / loss 17.4 / timeout 65.6; marks minus random
  +0.1 [-0.8, +0.9]. The rule sets the %, not the marks (the same marks: 12-49% by target); 09:30-10:00 random minutes win
  39% and lose 42%, so a time filter "reaches" 33% with no edge. Target: win >= 25% AND wins - losses >= +7 AND >= +5
  over 5 matched random minutes (same stock, session, side, +-15 min) AND net >= +3 bps, >= 4 kept marks a session.
  Dev Jan 2025-Jun 2026 walk-forward, at most 20 configurations (Bonferroni), one holdout run Jul-Dec 2026. Prior:
  ~3-5% GOAL MET, ~10% edge only, ~85% fail. Then a live shadow card (>= 300 kept marks, >= 30 sessions).

- Phase A (the expert): the causal dataset, 2 years, 9 stocks, every mark exactly as live (checked bar by bar against
  detect / Scorer / first_touch); TQQQ (x2) and SNDK (x8) found split-adjusted in the cache and undone. Dev: 68,222 1m and
  10,307 5m marks; R1 17.1 / 17.5 / 65.5. PREREG v2 (sha256 2c9dfdf7...46c9): the +-15 min matched baseline leaked (the
  minutes before a mark "know" the move into it: a free +7.8), replaced by a late baseline (> 60 min after the mark).
- Phase B: FAIL on dev, holdout untouched. 9 of 20 trials (the v1 score, logistic, boosted trees, two rules; 85 causal
  features): none passes; best T07 W-L +2.8 [+0.1, +5.7], late edge +3.8 (p 0.038 vs 0.0025), win 13.2%, net -3.3 bps.
  The 21-22% win rates came with W-L ~0 (volatile moments). The live v1 quality score doesn't filter on 1m and points the
  wrong way on 5m (top 20%: W-L -4.4 [-7.9, -0.9]; 1 of 9 tests). The chaos audit: FAIL stands (labels 99.9% agree,
  features recomputed exactly, T07 = a shuffled-label placebo, the pipeline finds a planted AUC 0.69 signal; it would miss
  only an AUC ~0.55 edge, worth less than the costs). The remaining 11 bar-feature trials: not spent (futile).
- Next (the team's ranking): (c) higher timeframes 15m / 1h, a new pre-registration (running), the clean holdout, a
  control set of names he didn't pick (IONQ, TSLL + e.g. AAPL, MSFT, AMZN, META, MU, SOXL: an Alpaca Actions run on
  claude/atlas-research, needs his OK to use that branch); (e) the page told the truth about the v1 tiers, after a
  confirmation on the live log or one holdout run (his decision); (b) the black box's top-of-book log, months away.

- Higher timeframes (PREREG_HTF, sha256 2f27041c...dc0b5; its rules hashed before any outcome): 15m 2,583 and 1h 872
  marks on dev; zero edge unfiltered (R15 +-1.0 ADR5 over a session: W-L -1.9 [-5.5, +1.5]; R60 +-2.5 ADR5 over five
  sessions: -0.2 [-5.1, +5.4]). Under-powered on 9 names (smallest detectable edge 14.7 / 19.6 points): by the frozen power
  rule no filter trial was run (still 9 of 20). Only a 15m test with ~9 more liquid names he didn't pick (besides the
  control six and IONQ / TSLL) is powered; 1h can't be tested for this goal. Prior for that test: ~2-3%.
- 30.12 the owner approved the download. On claude/atlas-research: scripts/fetch_goal25.py + workflow "Goal25 data
  fetch" (read only, raw prices, 12.2024-12.2026, results/goal25/cache). Names fixed before any data: watch IONQ, TSLL;
  control AAPL, MSFT, AMZN, META, MU, SOXL (never fitted); extra GOOGL, AVGO, NFLX, JPM, LLY, ORCL, QCOM, UBER, XOM.
- Downloaded (425 months; sip, December 2026 iex). PREREG_HTF v2 (sha256 bd1700cd...ece2, its rules hashed first): dev
  = the 9 + the 9 extras; holdout 01.07-30.11.2026 (IEX December unused); the control six required for GOAL MET (C1 all
  months, C2 the holdout); NFLX 10:1 split 17.11.2025 handled as TQQQ. 15m dev base: 5,134 marks, W-L -1.3 [-3.8, +1.3],
  late edge -1.5: zero edge again. Power: SE 2.88 vs the frozen 2.85: fails by a hair; no trial run (K 9 of 20).
  Names add little (they move together); time adds nearly independent data. The strong route: the same names from
  01.2021 (SE ~1.2-1.5, smallest edge ~5-6 points; 1h in reach): another Alpaca run, needs his OK.

- 30.12 the owner: "I won't accept it ... my mentor has it, I saw it with my own eyes, it's possible". The team (expert +
  chaos) on the mentor's record (scratchpad mentor/):
  - The owner's 68 real trades following him (04-29.12): 35.3% wins [23.5, 47.1], avg win $120 / loss $52, +$586; in R:
    payoff 1.73, breakeven 36.6%, expectancy -0.01R (t -0.09). Carried by one day (10.12, NASDAQ shorts +$977; without it
    -$390), the trailing stop's exits (6, all wins, +$826) and the owner's own closes (+$729); the mentor's own exits and
    the stops: -$969. Gold -$692, NASDAQ +$1,587. 16 days, ~30 ideas: neither an edge nor its absence can be shown.
  - His stated brackets replayed (Yahoo 5m, gold on his basis): 3R before the stop 14% (random 25%), his TP 6% (random
    16%); gold worse than random (p 0.001). His targets are decorative: the money is in the management (partials, moving
    the stop, the trail), not a level that is right often.
  - The radar's marks under the mentor's rule (stop at level -/+ tol, target kR): 1m / 5m / 15m all equal the random walk
    and the late baseline (+1 to +1.6 points at best, E[R] difference ~0); costs at a tight stop 0.30R (1m), 0.13R (5m).
  - Next (proposed): A. a shadow card grading every mentor entry live by frozen rules (needs a deploy, his OK); B. a daily /
    weekly level study, ~150 names x 20 years + GLD / BTC-USD, frozen rule k=3 / 10 sessions, dev 2006-2019, holdout
    2020-2026 (prior ~5-10%).
  - B done (30.12, PREREG_DAILY sha256 8e0b85a6...4dfa, frozen before any download): the S&P 500 of 03.01.2006 point
    in time (148 stocks) + GLD / BTC-USD / QQQ / SPY / IWM / TLT, daily, dev 2006-2019. k=3, 10 sessions: the daily marks
    19.7% of decided (random dates 18.4%, late 18.7%), net -0.061R; weekly 17.6%. 8 filters (touches, weekly confluence,
    the 200-day trend, volume, stretch, "mentor style"): none passes (best +0.020R net). Look-ahead 0 of 645. The marks'
    only edge: +1.3 points / +0.045R gross over random dates (p ~0.01, not Bonferroni, smaller than costs). Holdout NOT
    opened. Note: at a 10-session horizon random entries already win ~18-20% of decided at k=3: "20-25%" is random there.
- 15m on 2021-2026 (the 18 dev names, PREREG_HTF v3, rules hashed b77722ab...ee0a before any outcome; 9 splits handled):
  18,920 marks, W-L -0.7 [-1.9, +0.6], late edge -1.0: zero edge over 5.5 years. Power PASSES (SE 1.43, smallest edge 5.2):
  a powered negative. Trials U01-U03 (the T03/T05/T07 families) and U05 (new, daily context): win 17.7-18.5% (base 17.6,
  bar 25.6); the best U05 late edge +3.6 [+0.4, +7.0], p 0.0135, not Bonferroni (0.0025). U04 withdrawn (too few marks).
  K 13 of 20. Holdout, control six and IONQ/TSLL NOT opened.
- Where goal25 stands (30.12): the radar's marks have no filterable edge on 1m, 5m, 15m, daily or weekly, under the
  symmetric and the mentor-style rules. Open with the owner: the mentor shadow card (needs a deploy); his screenshot of
  what he saw at the mentor.
- 30.12 the owner: he doesn't know the mentor's method ("he doesn't reveal it, but it works"); "even 15% is fine, just a
  method with a certain edge in marking floors and/or ceilings"; "test every method ever proposed, on every kind of
  data, cross them, all the combinations; if not, use the knowledge we built and try new things". Running (scratchpad
  explore/): a catalog of every S/R method x every timeframe x combinations; a three-way time split (discovery: a wide
  search with Hansen's SPA / Romano-Wolf; validation: the top 20 only, Holm; the locked holdout once, by chaos). Gate:
  win of decided >= 15%, a real lift over matched random entries, net E[R] > 0 (CI > 0), stable, not one symbol. A
  passer goes in as a shadow card first.
  - Discovery (~60 methods x 7 data families, 29,372 candidates): SPA on net E[R] p 0.42 (no better than the best of
    noise). 20 frozen survivors validated (Holm): 1 passed (a weekly value-area-low floor) and failed its holdout (win
    13.99% < 15%, though E +0.15R). ("נסדק" in his messages = NASDAQ.)
  - The trend-pullback family (4,380 candidates; 16 validated, 4 passed; holdout 2020-2026 Bonferroni over 4): 2 PASSED,
    both daily US stocks: 12-month momentum + today's low touched EMA20 - 2 ATR14 and the close held; buy next open;
    A: stop the low - 1 ATR, 5R, 120 sessions, a level's confluence: holdout n 1829, win 20.1% (random 14.5%), E +0.28R
    (CI low +0.065); B: stop - 2 ATR, 3R, volume >= 1.5x: n 819, win 28.6% (22.1%), E +0.25R (+0.055). Caveats:
    survivorship (2006 S&P names still trading), the 2020+ stock data's second look, both lose in 2022. Gold / NASDAQ /
    BTC: nothing. Now: an independent team re-implements it, bounds survivorship, and runs a fresh pre-registered
    test on ETFs never touched. Then (if it holds) a shadow card, his OK; never live money without his confirmation.
  - The independent check (scratchpad verify/) KILLED A/B as a floor edge: reproduced exactly (no look-ahead or cost
    bug), but the program's matched-random null drew entries within +-63 bars, half before the dip (A: those -0.30R,
    after the event +0.21R). Against fair nulls (after the event; any uptrending name the same day, same exits) the
    lift is ~0 (A +0.08 SE 0.07; B +0.05). The filters add nothing; the win rate is the exit rule's; E > 0 is long-beta
    / 12-month momentum (bear years ~-0.8R). With half-year clusters the holdout E lower bound < 0. Survivorship is not
    the issue (E +0.15-0.21 under bounds). The fresh ETF test: A narrow pass on E, B narrow fail; vs any uptrend ETF the
    same day -0.001 / -0.012. Now: the bias audited across the program, a fair-null discovery re-run, the next routes
    vetted (options levels, IBKR futures intraday, the order book, events, cross-asset).
  - Fair-null re-run (AMEND_A2, hashed first): the old null = (before + after)/2; ranking by it picked the biased ones
    (survivors' bias +0.22R). Fair-lift SPA (block 126): main program 0.906, the trend family 0.349: nothing beats
    the best of noise; A/B fair lift +0.002 / +0.011R. Only robust E > 0: trend-following on futures (net SPA 0.028).
    Running (research only): route 1, stress-regime liquidity-provision floors (Nagel 2012 prior; <= 3 rules, fresh
    data: the futures holdout, the U1 ETFs, Binance BTC); route 2, Binance BTC 1m from 2017 with the mentor's level set
    (holdout 2023-2026). Waiting on the owner: GC/NQ intraday from Databento (an account) or Dukascopy (a host), and an
    options open-interest shadow card (code, a deploy, OPRA).
  - Route 2 (Binance BTC 1m 2017-2026, 72,959 events, the mentor's levels, 5m/15m): the levels DO beat random entries
    after the event (lift SPA 0.000, 6 Romano-Wolf rejections; 0.004 vs trend-matched) - the first real marking signal -
    but the gross edge is a few bps; at 10 bps a side no candidate has E > 0 (best -0.28R). Holdout closed.
  - Route 1 (stress-regime floors, 3 rules, fresh data): all FAIL; the weekly-low sweep has a fair lift +0.079 (lb +0.021)
    from the ETFs, E not significant.
  - Running: the cost-aware BTC follow-up (chaos vets first; 1h / 4h, the mentor's levels, the clean 2023-2026 holdout),
    plus the day-boundary check of the 5m lift.
  - The BTC follow-up (PREREG_BTC2, chaos-vetted first): 1h / 4h, 9,518 events: no candidate E > 0 at 10 bps (best
    -0.058R); the lift is gone (SPA 0.43 / 0.60); holdout closed. The 5m lift survives a New York 17:00 day (SPA 0.000,
    r 0.96): real, a few bps gross, below a taker fee. Chaos: no further BTC variants. Open with the owner: GC / NQ
    intraday (Databento, an account) - the one asset class not yet tested intraday.
  - Team 2 re-run (the owner 30.12: "a new team, another researcher instead of chaos"): a neutral referee (harness +
    PROTOCOL frozen by sha256, hash-chained registry, fair nulls N1 cross-section / N2 after-event, SPA_c + Romano-Wolf,
    self-tests: planted edge found, random marks lift ~0), three independent researchers not shown the earlier work.
    Discovery intraday 2021-2023 (17 names), BTC 2017-2020; validation intraday 2024-01..2026-06, BTC 2021-2022.
    price_action 10 registered (178 private prototypes), ml_quant 8 (meta-labeling, purged walk-forward), microstructure
    3. Frozen 2: BTC prior-day high/low break (k 3, 3 days; disc. n 532, win 22.9%, E_net +0.161) and an ML top-1%
    level-touch filter on stocks (k 2; disc. n 1199, win 25.5%, E_net +0.104). Validation (once, Holm m=2): BOTH FAIL -
    BTC E_net -0.234R, lifts -0.111 / -0.055, both years negative; ML E_net -0.069R, gross +0.014R, lifts -0.009 /
    +0.025 (n.s.). Win floors held (15.5% / 21.9%) but no edge. Locked (intraday 2026-07..11 + 6 unseen names, BTC
    2023-2026) NOT opened - still sealed. Lessons that agree with the first program: level touches carry no bounce
    edge after costs; the little timing information is with-trend context, not the level. Files: scratchpad team2/.
  - Signal-only test on BTC 5m (the owner 30.12: "the system only marks, I trade"; no costs; PREREG_SIGNAL 218fca26):
    frozen S1 keyrev floor in an uptrend k 2 (disc. win 34.7% vs random 29.9%) and S2 prior-day-high ceiling in a down
    trend k 3 (27.6% vs 24.1%). The independent review STOPPED before the locked data: a random bar in the same uptrend
    with the same wick stop also wins 33.8% (+2.95pp, t 8.5) - the lift is the regime + the stop rule, not the pattern.
    A structural null N4 is needed; locked 2023-2026 still sealed.
  - Decided (the owner 01.01.2027): trade by periods - every study reports by regime and tests a causal regime gate
    (CLAUDE.md). Running: the regime program on the options cards, the bot's automatic strategies and the daily
    floors / ceilings (floors on up days, ceilings on down days, SPY / sector state).
  - Options (the owner 31.12, deep research; report: reports/ in the session): the one documented source is the index
    variance premium (VIX - next 21-day realized +4.0 pts, 85% of days since 1990; -70 on 19.02.2020); extra legs add
    costs, not edge. Card A (PUT timing, PREREG_A e5d66880, chaos-vetted, run once 2017-2026): V4 on all arms - the VIX
    backwardation filter misses the rebounds (2022 -20.6% vs -7.7%); the 200-day trend arm cuts the max drawdown
    -28.9% -> -10.4% but Sharpe 0.60 < the S&P TR's 0.685 (the plain equity-trend effect). Card B (pre-earnings straddle,
    PREREG_B c2df6c38): chaos verdict DROP - a near-copy study nets -3.84% a trade (+1.79% at mid); no ORATS, no card.
  - R3 (the bot's strategies by regime, PREREG_R3 fe9fd88b): 26.10-31.12 is almost one regime (crypto 100% below both
    averages, the radar 100% SPY below) - no gate can be judged. The mentor: an "SPY down -> stop" gate would have cut
    +$820. Radar trades against the day lost (n 17 LIVE / 25 SIM, too small). Five logging-only shadow cards proposed
    (regime stamp, day state on radar trades, Atlas SIM gate, Deribit side vs BTC 50-day, the mentor by regime): they
    need code, a deploy and the owner's OK. SPY 723 < SMA50 736 < SMA200 738 and BTC 49.5k << SMA200 68k on 31.12.
  - R1 (BTC signal-only by regime, PREREG_R1 d23ba274 after two review stops: N4 structural null, then R/ATR-matched):
    locked 2023-2026 opened once. Only PB10 short (a new 10-bar high in a 5m downtrend, k 2) passed Q1 (win 34.2% vs
    random 32.2%, +2.0pp, lb +0.68); no cell passed Q2 (the pattern beyond its regime); S1's discovery lift is gone
    (+0.24pp); the regime-only rules did not beat always-on out of sample. Every cell is net negative even at 4 bp.
  - R2 (stock floors / ceilings by the day's state, team2 harness discovery 2021-2023, PREREG_R2 18060a9b + AMEND1
    b3863b08): 30 candidates, nothing frozen (net SPA 1.0). The owner's direction holds gross: regime vs counter-regime
    floors +0.077R (lb -0.006), ceilings +0.129R (lb +0.001); green bars drift +9.6 bp to the close, red -4.9 bp. But
    wins are 10-15% at k 3 and costs (~0.19R) make every gate net negative; the equity-curve gate made it worse.
    Program verdict so far: the regime is real information (direction, drawdowns) but no mark earns after costs.

## 1.615 (28.12.2026): the signal quality's random baseline graded
- The owner (28.12): the floor / ceiling marks "feel much less good than before". Research (expert + chaos, Yahoo replay of
  the unchanged detector, 30.11-24.12, his 6 stocks, against the opposite side and random minutes):
  - The marks' edge was ~0 throughout (0.25 x ADR: P2-P1 -1.4 points [-6.0, +3.5]); no proven drop.
  - The raw win rate did fall (13.9% -> 6.5%, significant), but the random minutes fell the same: the holiday week was
    quiet (range -35%, volume -28%, timeouts 72% -> 86%). His feeling is right; the cause is the market, not the marks.
  - Perception: T1 (about half the marks) drawn hollow and muted since 1.610, a mark shrinking once scored, 89% of the
    tooltips red. T1 isn't worse (in the live log the best tier). Not changed: the owner's call.
  - A hint only: the fixed 0.3% rule beat random in 30.11-10.12 (+9.0 [+4.2, +14.1]), before the live radar; many tests.
  - IBKR's minutes make 20-35% different marks than Yahoo (mostly the volume condition at the ~8 s lock), not worse ones.
  - An outage: no mark locked from 23.12 13:47 NY to 24.12's close (owner-brain events stop at the same minute; the
    random rows went on). The cause can't be read from the data (Fly logs); the 1.614 restart cleared it, marks flow 28.12.
- Fix (signal_quality.py): the random baseline rows had no ADR (read from 5m bars only, which exist only with a 5m chart
  open), so all 719 since 21.12 were closed ungraded and the 28.12 calibration had no control. Now:
  - the ADR falls back on the 1m bars;
  - a row without one stays open and grade() finds it later (or the same session's mark's adr5);
  - it is let go only two days after its window;
  - a window whose bars are gone is never a "timeout" (an older bug, it applied to the marks too).
  - The old rows are not reopened (the chaos review: right after a restart nothing is loaded, they would close as "none").
    Grade them offline for the calibration if needed.
- Deployed 28.12 ~16:19 UTC, in the session (the owner: "Deploy 1.615 now"; no position open). The push's head was a
  [skip ci] docs commit, so the deploy was started by hand (workflow_dispatch). Checked: new random rows get their ADR
  and stay open to be graded. Seen again: after a restart the log reads no chart until the page opens one (no IBKR past
  bars yet), so marks are logged only from then on.
- Calibration (28.12): postponed a few days, for 1.615's control group (the live sample: 2.6 days, 85% timeouts).

## Decided: Deribit stage 1 on 02.01.2027 (the owner, 27.12: "Stage 1 on 2.1")
- Real money since ~07.12: 51 settled bets, +$9.07 on $241.68 paid, t = 0.5 (clustered 0.44-0.49): no evidence yet.
- Paper's +$125: two trades of 03.12 at 7c with $0.37 / $0.66 in the book (unbuyable) make +$127.90; without them -$2.88.
- His 14 hand sells cost $6.09 against holding; the take85 rule -$2.56. Held to settlement: +$17.72 (t 0.92).
- Depth: median ~$45-53 at the signal price; the deep-book signals ($25-100, >$500) lost; above ~$25 a stake doesn't scale.
- The pre-set "live" card reads drop (filled 7.08c vs missed 11.89c, only 7 misses); the other cards' verdict ~02.01.
- Expert and chaos agree: no big raise. At most stake $10 now. Expert's staged plan (stage 1: stake 10, budget 200,
  per_expiry 30, per_hour 50, max loss $60; stage 2 at >=150 bets, t>=1.65, >=+4%/$: stake 25, budget 500; stage 3 at
  >=300 bets, t>=2: stake 50, budget 1000) vs chaos (keep $5 until the cards' verdict; if he insists stake $10 with the
  other limits as they are). Recommended to him: wait for 02.01, then stage 1; stop selling by hand.
- Decision: on 02.01 (after the cards' verdict) the owner types in the panel: stake 10, budget 200, per_expiry 30,
  per_hour 50 (take_pct 85 stays). The research API is read-only, so he sets them himself. A check-in on 02.01 10:00
  Vienna pulls the cards / drawdown / wallet first; if the cards drop or the stop tripped, it recommends waiting.
  Stage 2 and rollback rules as above, counted from the day of the change.
- The 02.01.2027 check (view=deribit, 09:00 UTC): the cards ran 28.4 days. cluster GO (+6.63c, t 2.01), sides GO
  (yes +7.71c n 40, no +5.84c n 55), fillable GO (95.8%), depth EXTEND (+2.99c, under +3c), live DROP (filled +4.9c vs
  missed +13.9c, fill 87.8%; already known). No drawdown stop; wallet cash $526. The stage-1 values were already in
  the panel since ~27.12 (stake 10, budget 200, per_expiry 30, per_hour 50) but take_pct reads 90, not the agreed 85.
  Real money at stake 10 (27.12-01.01): 12 fills, 9 wins, -$9.04 on $120 (three -$10 losses).
- Stage 2 (stake 25, budget 500), counted from 28.12.2026, all required: >= 150 bets, >= 40 expiry hours,
  >= +4% per $ held, clustered t >= 1.65, both sides >= 0, live gap (missed - filled) <= 3c, fill >= 75%, no
  drawdown stop. Rollback to stake 5: the drawdown stop trips or the loss since 28.12 reaches $60; or at >= 60 bets
  the held return per $ < 0 with clustered t <= -1; or fill < 60% or the live gap > 6c over >= 30 orders.

## 1.614 (23.12.2026): the daily summary's "today" is IBKR's, as TWS and the page show it (the owner)
- The owner: TWS "DAILY 1,425" (since prior close 1.70%), the 22:15 Vienna summary (16:15 New York, after the close):
  "today in the whole account -$1,092.43", "my manual account today -$1,498.87". "לא הגיוני תבדוק איפה ולמה הפער ותתקן".
- Real data: the account's value went from ~$83,870 at 22.12's close to $85,180.74 at the summary, as IBKR said.
- The cause: after the close `live_book`'s "today" is the prices against yesterday's close (the 24.11 rule), blind to
  what was sold today (TWS: realized about -$290) and counting a stock bought today from yesterday's close. The page's
  own-account tiles have shown IBKR's own day since 27.11 ("כמו באינטראקטיב"); the summary didn't.
- The fix: the summary takes the page's rule: the account's day = IBKR's (`today_ibkr`); his own = the account's less
  Atlas' and the mentor's; by the prices only when IBKR's figure isn't in.
- First tried and dropped after the review (expert + chaos): a snapshot of IBKR's day at the session's last reading plus
  the move since. Too many holes (a lagging portfolio price, trades after the reading, no staleness check); IBKR's own
  live figure is TWS's by definition (its account value moves after the close too, so it carries the after-hours).
- Deployed 26.12 (Saturday night, the owner: "Deploy 1.614 now"); no position open.
- Noted by the review (not changed): his own day is the account's less Atlas' and the mentor's, so their accounting's
  errors land in it; the account line is the one to compare with TWS.

## 1.613 (21.12.2026): the end-of-day close takes the trading mode's positions too; exit cards net of commissions (the owner)
- The owner, to the two "stays as is" points of 1.612: "לא תשאיר ככה".
- End of day, `eod_manual` (default on, a sub-option of the end-of-day close, in the panel's 🚪 exit category):
  - Every open position of the trading mode (radar_trades, status open, not Semi's, the account logged in; earlier days'
    too) is closed by the trading mode's own close at the same minutes, also when Semi is in SIM. Real money.
  - Not closed: one opened in the trading mode after the closes began (the owner's own, on purpose), and anything
    outside the trading mode's table (the IBKR app / TWS, Atlas, the mentor). None before the account is read.
  - A success said as a ✅ toast; a failure a skip, a toast once a day a stock, tried again every 10 s.
- The review (expert + chaos) found the trading mode sends one radar order at a time: several closes at once refused each
  other with false "failed" alerts (already so in 1.612 for several Semi positions). Now the LIVE closes go one after
  another; none sent while another radar order is on its way; a refusal for that only is retried at the next look, unsaid.
  The SIM shadow's close of a stock has its own retry key (it could hold the real close back). Half a minute before the
  close, the LIVE positions still held are said once ("עדיין פתוחות לקראת הסגירה ... לבדוק באינטראקטיב").
- Exit cards (`exits()`) and the ledger route (`ledger(net=True)`): a LIVE exit's pnl, % and commission from its Semi trade
  now (net, the late commissions too); Semi's own trades only. The card says "עמלות $X (כבר בניכוי)"; tp / trail / eod
  reasons in Hebrew. The CSV file itself is not rewritten.
- The daily mail took IBKR's commissions twice since 1.612 (the trade's pnl already net, less the ledger's commission
  again): now fees from the trade, pnl before them, net = pnl - fees once.
- Deployed 21.12 after the close (the owner: "Deploy 1.613 now"); no position open at the deploy.
- Told the owner: to hold a trading-mode swing overnight, turn the sub-option off that day; the minutes are Semi's
  (eod_min); a close refused near 16:00 leaves the position overnight (its stop restored, maybe not its target).

## 1.612 (21.12.2026): Semi's exits (take-profit, end-of-day close, LIVE trailing stop) and a settings panel (the owner)
- The owner: "סגירה אוטומטית של כל הפוזיציות לפני סוף היום ... סטופ נגרר גם בסים וגם בלייב ... תמיד טייק פרופיט של 3 אחוז ...
  מרכז הגדרות ... פאנל שאפשר לפתוח ולצמצם ... חלוקה של קטגוריות". These are his explicit asks for real money (SIM and LIVE).
- Take-profit: on by default, 3% from the entry price (a short: under it), 0.5-20%. SIM: filled at its price when the bid
  (a long) / the ask (a short) reaches it. LIVE: an IBKR limit in the entry's OCA bracket. Fixed at the entry; an add
  resizes it, never moves it. Positions opened before 1.612 have none.
- End-of-day close: on by default, 5 minutes before the close (1-30; half days too). Every Semi position, SIM and LIVE
  (the atomic close, retried every 10 s); no arming and no entry from that minute. Positions opened by hand in the
  trading mode are not closed.
- Trailing stop: the same checkbox, now SIM and LIVE. LIVE: IBKR's own TRAIL order at the entry's floor-derived stop %
  (0.2-3%). Off by default; frozen per position at its entry.
- The LIVE exit's reason in Semi's ledger comes from its fill: tp / stop / trail.
- The settings panel: a fixed panel on the right of the radar tab, opened / folded (remembered per browser; open by
  default on a wide screen), in four categories: entry, exit, risk, alerts. The bar above keeps a one-line summary.
- Reviewed by an expert and a chaos reviewer before the deploy. Nothing blocking; fixed:
  - A LIVE trailing entry checks the floor again at the send, as the static one (it starts at the floor's stop).
  - A failed LIVE end-of-day close is said in a skip and once a day a stock in an alert (it was silent on its thread).
  - The LIVE switch's confirm names the TP, the trailing stop and the end-of-day close when on.
  - The panel sits under the LIVE bar and the dialogs (z 44); its folded tab is smaller and higher.
- Real trades' P&L net of IBKR's commissions (the owner: "יש הבדל בין הP&L במערכת שלי - שהיא הנכונה - לבין אטלס ... בול אותו הדבר").
  - The cause: INTC short 21.12, 172 shares, 58.135 -> 58.145: Atlas -$1.72 (fills only), IBKR -$6 (with commissions).
    Atlas never read IBKR's commission reports.
  - Now: each fill's commission from IBKR's own report of that execution (`ibkr.fill_fee`, never a guess), kept on the
    trade as fee events; a closed trade's pnl is net of them (`radar_trade.net_pnl`). A report that comes late is taken
    in later (the day's trades, re-read once a minute after their first 15 minutes); after a restart the day's trades
    are backfilled from IBKR's executions.
  - Semi: an open LIVE position's P&L and the day's LIVE result less the commissions paid so far; a LIVE exit is written
    to the ledger once its commissions are in (up to 30 s), with them in the commission column.
  - Not changed: the exit cards already written before 1.612 keep their gross numbers; the trading mode's own window.
  - Deployed 21.12 after the close (the owner: "Deploy 1.612 now"). Backfilled at once: INTC -$1.72 -> -$5.72 (IBKR shows -6, rounded); PLTR -$2.80, IONQ -$32.35, TSLL +$33.22, MYND -$283.30.
- Told the owner (open):
  - A 3% TP is 1R-15R against a 0.2-3% stop: likely rare before the opposite mark; to be measured on the SIM ledger.
  - An add keeps the TP's price (closer than 3% to the new average).
  - IBKR's TRAIL on stocks likely triggers on the last price; SIM trails the bid: LIVE may stop out sooner than SIM.
  - A close refused at 15:55-16:00 (a halt, IBKR down) leaves the position overnight, its GTC stop RTH only; alerted.
  - Positions opened by hand in the trading mode are not closed at the end of the day: answered by 1.613.

## 1.611 (21.12.2026): the trades' history shows SIM again: a SIM / Real / Both filter (the owner)
- The owner: "תחזיר את היכולת שלי לראות את הסיכום של מה היה בSim היום ... היסטוריית עסקאות ... סינון - Sim, Real, Both".
- `RadarSemi.sim_history()`: the SIM trades from Semi's ledger (entry, adds, exit, $ and % P&L, duration), plus the SIM positions still open.
- `/api/atlas/radar/history?mode=sim|real|both` serves them; Real is the trading mode's history as before.
- The tab has three buttons above it, and the choice is remembered on this browser (default Both). A SIM row is tagged SIM.
- With Both, each day's header shows real and SIM apart ("אמיתי $… · SIM $…"); the two are never added together.
- Also in 1.611 (the owner's asks):
  - A legend of the triangles ("📖 מקרא המשולשים" in the radar's bar): every shape and its meaning, the animated ones animated.
  - The chart tooltip shows the mark's quality % at its top right: under 60% red, 60–85% orange, 85%+ green (the owner's scale).
  - A Semi checkbox "רק איתותים איכותיים" with a 60%+ / 85%+ threshold, SIM and LIVE alike. Off by default; it is the owner's choice to tick.
    - On: the robot's own entry only on a mark whose score is at or over the threshold; under it, skipped with the reason.
    - A mark not scored yet (scoring runs on its own thread) is looked at again while it is fresh (15 s); still unscored, skipped.
    - A manual 🔥 click is not filtered.
    - Caveat told to the owner: the score is not calibrated yet (calibration 28.12), and earlier research found little edge in the marks.
  - The open positions' table has the stop/target bar per row (SIM and LIVE): SL on the right with its $ at the stop, the entry and its price in the middle, TP on the left (SIM has no TP: its left end is 2R, greyed). The dot is the price now.
    - The stop is dragged on the bar (Semi's existing move route): SIM moves at once; LIVE asks a real-money confirm first, then moves IBKR's order. Never past the price now.
- 1.610 was deployed at 18:0x UTC (the owner: "Deploy now"). The first live rows of `radar_quality` came in.
  - Caveat: `lock_delay_sec` is when that preset's book first locked the mark: the page (every 2 s), Semi, or the log's own minute read (second 40+).
  - So a stock nobody is watching shows 40–150 s, and that is not the delay the owner sees on screen. For the 3.3 audit, read it for stocks that were on screen.

## 1.610 (21.12.2026): Signal Quality v1 (the owner & advisor's "Ship Now Spec" of 21.12); display and logging only
- What it is: every locked 1m / 5m floor or ceiling gets a score of 0–100, a confluence count of 0–6 and a tier T1–T4 (`polybot/signal_quality.py`, weights in `QUALITY_V1`).
  - The six pillars follow the letter. The ceiling is the exact mirror.
  - It is strictly causal: the mark's own bar and the marks locked before it. QQQ is read a minute before the mark's close, so a mark scores the same live and when recomputed.
  - The tests check: no lookahead, the weights come from the config, the tiers, the outcome, and `fairbot.py`'s sha256 unchanged until 26.12.
- Page:
  - triangles by tier: T1 hollow and muted, T3 ×1.2 and bold, T4 ×1.35 with a neon double border and its %;
  - hover shows "איכות איתות (v1)" with a line per pillar (✓/✗);
  - in the 30 s window a % beside the new mark that fades; T3 glows, T4 glows and trembles;
  - an "איכות (%)" column in the recent signals and in Semi's positions.
  - No lines, no S/R, no extra strips on the chart.
- Log: SQLite table `radar_quality`, served by `?view=radar_quality&since=`. Each row holds:
  - the live marks (regular hours) with their pillars, `raw` values, `lock_delay_sec` (the lock's own time minus the bar's close) and `at_ts`;
  - first touch of 0.25×ADR5 within 60 min (the window cut at the close), plus returns 15/30/60 and MFE/MAE;
  - baseline rows (`kind='random'`): about one per stock per 10 minutes, a random side, graded the same way.
- Owner Brain: `f_sig_q_*` columns (score, confluence, tier, pillars, side, seconds since the lock), as the CSV's last columns.
- The team (expert + chaos), before the deploy: "ship with fixes". Fixed:
  - Everything runs on a thread of its own (`radar-quality`): the scoring, the log and the minute's chart read. Never on the radar's lock, never before an entry, never on the trading loop.
  - The log never calls Yahoo. It reads a chart only for a stock with fresh IBKR minutes and IBKR history, and skips the chart when the lock is busy (0.25 s).
  - The opposite-direction control was replaced by random baseline rows. With a symmetric target and stop, the mirror is just the outcome reversed and would show a fake edge.
  - ADR5 comes from the 5m history (20 sessions) for 1m and 5m alike. An outcome is graded only after its window has closed.
  - Only regular-hours marks are logged.
  - A LIVE position shows a score only if its mark matches the position's side and preset.
- Open (calibration on 28.12):
  - "Near a level" is dominated by the whole dollar on high-priced stocks: 65–71% of AMD/META 5m marks. It is recorded (`raw.near`) to tell apart.
  - A double bottom also counts as "near" (20 points by spec).
  - "Above VWAP" almost never fires under Strict (stretch).
  - 0.25×ADR ends in a timeout about 79% of the time on the sample, so the returns and MFE/MAE are logged as well.
  - T4 is rare (~1% of marks); until 28.12 there will be few of them.
  - The chaos reviewer warned that "78%" reads like a win probability. The spec asks for a % and it stays, but it is a quality score, not a probability.
- Also in 1.610 (the owner, 21.12): a click on a row of Semi's positions table (SIM or LIVE) scrolls to that stock's chart, at the live edge, and pings its card's outline twice. A stock not on the radar gets a toast instead.
- Also in 1.610 (the owner, 21.12): a Total row at the foot of Semi's positions table: the summed P&L ($ and % of the money put in) and the total size, recomputed on every refresh. With LIVE and SIM both open, each gets its own Total row; the two are never added together.
- Still open from the letter:
  - 3.2: the multi-year research on Alpaca via GitHub Actions, not started; it needs a branch and secrets.
  - 3.3: the lock-delay audit, measured now in `lock_delay_sec`; the lock rule is unchanged without the owner.

## Research 21.12.2026 (evening): are the marks more accurate at some hours? (the owner: "בדוק יש שעות שהאיתותים יותר מדויקים")
Same data as the triangle research (12 symbols, 18 sessions of 1m, 4,400-5,100 marks, balanced + spring); each hour's marks
against the opposite direction at the same moment (so the hour's own volatility cancels), day-clustered bootstrap.
- No hour is clearly and consistently better. 7 hours x 3 outcome rules = 21 comparisons; a few cross zero by chance.
- 09:30-10: wins beat the opposite by ~20 points on the range targets, but only 161 marks, its forward return's CI
  spans zero, 9 of 18 days positive, and on the fixed 0.3% rule it is -4. Not proven. (Semi blocks 09:30-09:40 anyway.)
- 10-11: slightly worse on every rule (forward -10 to -15 bps, CI just under zero), though the quality score's time
  pillar calls 09:40-11:15 "prime". A hint against that window, not proof.
- 14-15: slightly better (fixed 0.3%: +8 points [1, 15]; others +3, CI touching zero). Agrees with the 14:30-15:45 window.
- Nothing built or changed. The hour is in every `radar_quality` row: it is a dimension of the 28.12 calibration, on live data.
  A firm answer needs months of data (the 3.2 Alpaca research).

## Research 21.12.2026: triangle patterns, prior levels, a daily accuracy score (the owner's three asks; nothing built)
Expert + chaos, on Yahoo bars through the repo's own detector (balanced, spring; 12 symbols, 20 days of 1m, 60 of 5m;
no repaint, no lookahead checked; scripts in the session's scratchpad, not in the repo). The owner: "do nothing if not precise".
- (A) Triangles (ascending / descending / symmetrical) as a confluence diamond: DON'T BUILD. A causal detector works but
  which triangles exist depends on the pivot width (17-29% overlap); a mark meets a triangle in 0.2-2.5% of marks (the
  floor rule wants a sharp drop to a 10-bar low, a triangle is a quiet narrowing range); no difference (1m -1.9 bps
  [-8.9, +5.3]). Breakouts alone: +6.8 bps gross at 30 min on 1m, ~0 net, fragile (gone at k=2, on 5m).
- (B) Prior support / resistance (earlier marks, the day before, opening range, whole dollars): DON'T BUILD. 56% of
  marks are "at a level" (a shifted placebo 71%); 1m floors at an earlier mark slightly worse (-6.7 bps [-11.8, -1.8]),
  5m the other sign. The detector itself uses no prior levels (purely local); the black box logs the level distances.
- (C) A daily 0-100 accuracy: DON'T BUILD the display. Direction hit = the same-moment opposite = random (~50%); a fixed
  1% ranks the stocks by volatility (rho 0.99); a day is +-18-23 points of noise; no per-stock persistence; a running
  score is inflated (unresolved marks). Optional, the owner's call: a shadow card (the black box on the watchlist, 0.2 x
  the day's range in 60 min, mark minus the opposite, >= 25 days; pass: pooled edge >= +5 points with a day-clustered CI
  over 0, split-half rho >= 0.5 per stock, else closed).
- Found on the way: the marks themselves averaged ~0 bps before costs with the robot's exits (all exits tried: 1m -0.0
  to +1.7, 5m -2.0 to 0.0, CIs over 0) in this 20-day sample. Only hint: 1m "spring" marks 56.5% (not on 5m; 1 of ~15 cuts).

## 1.609 (21.12.2026): the streak triangle trembles and glows only in its 30 seconds (the owner)
- The owner: "ברגע שעובר סמן ה-30 שניות להיכנס לפוזיציה - תוריד את האנימציה. שהמשולש בינתיים יזהר וירטט רק במשך ה-30
  שניות שניתן לקנות". The 3rd/4th-in-a-row triangle trembles, glows and lasers only while its mark is inside RD_ARM_BACK
  (30 s from its lock, the server's clock); then it stays a still, bigger triangle. Later (the owner's plan): the glow to
  mean a confluence (a symmetrical triangle pattern, a prior floor / ceiling, a round number), after the research.

## 1.608 (21.12.2026): Semi's daily loss line raised and still blocked; yesterday's streak triangles (the owner)
- The owner: the line raised to $600 and Semi still said "ההפסד היומי $-177 הגיע לקו $-100" and took no entry. Cause:
  once reached, the stop held for the whole day and never looked at the line again. Now it holds at its line (a bounce
  of the open positions still never lifts it), and when the owner moves the line the day is judged again at once on
  the new one: above it the stop lifts (logged), at or under it stopped (everything disarmed). Tested.
- The streak triangles (1.600: the 3rd trembles and glows, the 4th lasers) only on today's marks (Vienna day); a streak
  from an earlier day is a plain triangle.

## 1.607 (20.12.2026): the daily summary mail: Deribit out, Semi Atlas in (the owner 20.12)
- The owner: "במייל סיכום יומי. תוריד את דרביט. תוסיף ... את הסיכום של המסחר החצי אוטומטי - בוא נקרא לו מעכשיו סמי
  אטלס. או בקיצור סמי." The 22:15 Vienna summary (`mail_center.py`) no longer has the Deribit part (its entry mails are
  untouched); in its place the full Semi section, the same one as Atlas' own daily mails (1.605, the 18.12 spec): each
  mode, LIVE and PAPER, its own figures (count, $ and %, win rate, armed vs manual) and its positions' table; SIM never.
  Each mode's result also in the mail's preheader ("סמי LIVE ..."). The name "סמי אטלס" on the section and the radar's
  card; "סמי" on the LIVE bar. Mail and labels only; no trading change.

## 1.606 (19.12.2026): FairBot's 0 fills in 11.6 h (the owner & advisor's letter of 19.12, 13:02, neon-full-20261219-1302.zip)
- **Measured on the live run before the fix:** 24 resting quotes 0-3c under the best bid (mostly 2c), FV within 0.5c of
  the mid (the basis worked); the books 2-4c wide with 5-10k share walls; only 0-11 taker prints a market in 11.6 h
  (the /v2/trades feed itself fine: rows come back, parsed right). So every fill needs our quote AT the best bid.
- **Fixes:** the half spread adaptive, min(1.5c, max(1c, the Yes book's spread / 2)) (was 2.5c fixed): on a 2-4c book
  the bid joins the best bid on both sides; a resting quote kept while the price it would be placed at is unchanged or
  the move is small, cancelled when its edge on the live FV falls under 0.5c or the move is real AND the price changes
  (was ~44 replacements a slot an hour, each to the back of the queue); a quoted market keeps its slot unless a
  challenger's score beats it by 15%; the prints feed never silent (counts, rows, the last error on the Neon tab:
  "עסקאות השוק (v2)"); a live test reads /v2/trades and checks the parsed prints.
- **Team review (expert + chaos) before the push, its fixes in:** the guard moves only the over-filled side back (with a
  1-1.5c half, moving both left the other side with no edge: it would have stopped quoting); a new buy needs an edge of
  0.7c (never "thin" the next pass); a kept quote placed again when the caps shrank its size; the prints' health over
  10 minutes (reads, errors, rows), its log once a minute; the live test fails on an HTTP error (only no network skips).
  The Neon tab shows the queue ahead of our buys ("תור לפנינו") and how many sit at the best bid.
- **The team's honest forecast:** at the best bid behind 5-10k share walls, with 0-11 taker prints a market in 11.6 h,
  the paper's queue (it shrinks only by prints at our price, the owner's rule of 11.12) gives ~0 fills from prints in
  1-2 h; book crosses perhaps 0-3, one-sided. **Two options for the owner (not built; each would be a research card):**
  (a) the queue capped at the size resting at our level now (two reads), still pessimistic but against the 11.12
  wording; (b) the bid one tick inside a 4c+ book (alone at its level, a 1c edge).
- **Reset:** the 0-fill run archived as paper@1606 / paper_le@1606; $600 and the 7-day clock from this deploy (the
  gate's deadline moves with it). To verify 1-2 h after the deploy: two-sided maker fills (Yes and No).
- **The check at 15:00Z (1.57 h after the deploy): 0 fills, one-sided or two-sided.** 12 markets quoted, 24 resting
  buys, 8 at the best bid (some above it), the others a tick under; the queue ahead 0-9,897 shares (median ~230).
  Prints healthy (6,857 reads, 0 errors). No error. **The cause is the market, not the quotes:** read straight from
  /v2/trades, the 12 quoted markets saw **0 taker trades** since the reset (their last one 1.7-21 h ago). Over all 258
  tracked markets: 192 taker trades, $29.6k, of which **$29.4k (88% of the trades) in the "reach" (barrier) markets**,
  which FairBot does not quote (no model for them); all the "above/below" markets together: 23 trades, ~$250. So
  options (a)/(b) would barely change the count. Waiting on the owner: (a), (b), or have the team examine whether the
  barrier markets are worth a research card (not checked yet, not built).
- **The owner 20.12: "Wait for more data"** (no (a)/(b), no barrier study for now). **At 22.2 h (20.12 11:42Z):** 17
  maker fills, 10 buys (9 No, 1 Yes; Yes share 10%, the guard pushing +1c) all between 17:01 and 17:44Z on 19.12, 7
  sales 21:29Z-02:33Z; nothing since. 5 round trips (the gate needs 100), all flat now; realised -$4.03 (equity
  $595.97, -0.67%, max DD 1.06%); BUY markout 1 h +1.70c, SELL -1.64c. Most of the loss: ETH above $1,600 No bought
  0.64-0.72 and sold 0.61-0.64 as ETH rose. Next look at 48 h (21.12 ~13:30Z), the pace of round trips.
- **At 48.1 h (21.12 13:35Z):** 42 maker trades (fills both sides: Yes 8 buys / 5 sales, No 8 / 9 in the last 30
  shown), 13 round trips (the gate: 100; at this pace ~45 by 26.12 13:27Z, a fail on that check alone), win rate 25%;
  Yes share 34.6% (in the 30-70% band); 1 h markouts BUY +1.31c, SELL -0.63c (24 h: +2.36c / -6.57c); round trips'
  P&L -$5.72; equity $593.76 (-1.04%, the gate wants > +1.5%), max DD 1.4%, no -3% day; paper_le the same. Prints
  healthy (0 errors). last_error "binance api.binance.com: HTTP 451" is the REST fallback's (the spot comes from the
  WS, age ~0.03 s): no effect. Data only; the gate decides itself on 26.12.

## 1.605 also (19.12.2026): FairBot's final upgrade and its last 7-day chance (the owner & advisor's letter of 19.12)
- **Neon freeze verdict (neon-full-20261219-0044.zip, v1.604): FAIL.** One final 7-day paper chance, to 26.12.2026;
  failing the gate, FairBot is retired for good. One single release: Atlas semi-auto + daily mail + Owner Brain (above)
  with FairBot's upgrade. `LIVE_FUTURES_ENABLED` stays False; the Discovery Suite stays on `claude/atlas-research`.
  FairBot stays PAPER (live not enabled; that needs the owner). The 18.12 "fairbot.py unchanged" test is replaced by one
  that keeps the Atlas parts apart from FairBot.
- **The 5 fixes (paper):** (1) quoting by the maker's quality: clean book 2-6c, depth x liquidity, model within 4c of
  the mid after a rolling per-expiry basis (median FV-mid, half-life 30 min, max +-2c); MAX_GAP 12c still the hard
  reject; the digital priced off spot x Deribit's F/index; a guard of +-1c when the day's maker buys are outside 30-70%
  Yes (>= 10 fills). (2) a 1 s fast pass (books of the quoted / resting / held markets only, one call), a 30 s slow
  thread (Deribit, discovery, markouts, settle, dust, the other books), a prints thread; spot from the engine's Binance /
  Coinbase streams (Coinbase only when Binance is silent 1 s; REST fallback); a spot move costing a resting quote 0.8c
  wakes the fast pass at once; a new buy only on a book read within 3 s. (3) exit ladder: 0-4 h FV + EXIT_PAD (less
  near the cap); 4-18 h one tick ahead of the ask wall (at most FV, a tick over the bid); over 18 h into the bid
  (fill-and-kill at the bid read, every 30 s at most, kind "Exit"). (4) the -3% day = liquidate-only: live cancels its
  buys, no new ones till the UTC day ends, exits kept and pushed (stage 2; stage 3 from 12 h); paper_le takes no buy
  that day but its sales go on (before, it froze its inventory: -$66.83 on 14.12); paper itself never stops (the
  owner's rule) and pushes the exits of the tokens paper_le holds. (5) Mode B (taker) retired; dust (< 0.05 sh or
  < $0.05) written off; a book cross credited only when two reads in a row show it.
- **Prints back:** Polymarket retired the Data API v1 (410 since ~18.12; the paper saw no prints). Now
  `/v2/trades?condition_id=...` (takers only, fields mapped). `wallets.py` still reads v1 (open).
- **Reset:** the 19.12 run archived as paper@1605 / paper_le@1605; paper and paper_le start again at $600.
- **The gate (set by the letter, 26.12 = start + 7 days), all must hold:** >= 100 closed maker round trips; the maker
  buys' Yes share 30-70%; maker BUY and SELL 1 h markouts > 0 (or the round trips' realised P&L, settlements out, > $6);
  net > +1.5% on paper AND on paper_le; <= 1 -3% day on each; max drawdown < 6% on each. Else: retire. Shown on the
  Neon tab and mailed once; nothing is switched by itself.
- Interpretations, after the expert + chaos review (both ran before the push; their fixes are in): 12-18 h stays
  stage 2; a round trip = a maker-bought position sold out (partial sales don't count); the SELL markout covers the
  maker and the stage-3 sales; "clearly positive" round-trip P&L = its cluster bootstrap's (by market) 10th
  percentile of the mean > 0 (no $ line of ours); max DD sampled once a minute, a level counted only when two samples
  in a row hold it; the gate counts only data before its deadline and its first verdict there is final; the guard
  pushes outside 40-60% Yes (room inside the gate's 30-70%); paper's own exits are NOT pushed by paper_le's halt
  (paper stays the strategy's record; paper_le = paper with no buys after its -3%); a position's exit clock is the
  shares' mean age (an add is not dumped into the bid); stage 3 never leaves a remainder under the 5-share minimum,
  on the fast pass's own book (no sleep under the lock); the paper also fills a bid by the mint (a taker buying the
  other token at 1-p or more; the other token's asks at that price and our queue first; tagged oid "mint").
- Watch on the paper: fills with |FV-mid| > 2c; the pace of round trips by 48 h (under ~30 = a likely fail);
  the "mint" fills' share and markouts; spot_age_eval on the Neon tab (the streams).

## 1.605 (18.12.2026): the owner & advisor's spec of 18.12 (mail section, Owner Brain, training script) + SIM trailing stop
- **Release gate (the spec):** before this deploy restarts the bot, the owner downloads the final Neon freeze bundle
  `neon-full-20261218.zip` (control centre, "מידע מלא ניאון💠"). (Superseded 19.12: FairBot's upgrade joins this
  release, see above.)
- **Part 1, the daily mail:** a section "מסחר חצי-אוטומטי (רדאר)" in both daily mails (`atlas_mail.py`): one block per
  mode (LIVE, PAPER), never summed together; SIM is not in the mail (the owner 19.12: "לא מעניין אותי ה-SIM, תוציא
  אותו מהמייל. רק לאיסוף מידע": it goes on in the ledger and the Owner Brain); KPIs (count, $ and %, win rate with avg win/loss, armed vs manual)
  and a table (symbol, mode, source, entry/exit time NY, qty + adds, avg, exit/now, P&L $ and %, exit reason).
  P&L is before commissions: IBKR's fills carry no commission today (the mail says so).
- **Part 2, the Owner Brain (`owner_brain.py`), recording only:** every owner action on the radar and what they chose
  not to do, each with a causal snapshot (bars closed by the event's minute only; a test adds the future's bars and
  sees the same features): ARM (+ an UNARMED_PEER row for every other stock on the radar, one decision group) /
  DISARM, ENTRY_ARMED_FLOOR vs ENTRY_MANUAL_ICON (flame / trading mode), IGNORED_SIGNAL (a mark on an unarmed stock not
  taken within 60 s), HOLD_TICK every 3 min in a position, MANUAL_ADD, DRAG_SL/TP, MANUAL_CLOSE, AUTO_EXIT_CEILING /
  AUTO_EXIT_STOP. Outcomes graded in the background on its own thread (realized P&L linked to the entry, MFE/MAE,
  markouts 5/15/30 m after exits, forward returns and floor_win_30m for the rest). A refused action is never written.
  Export: `/api/atlas/brain/export` (owner-brain-YYYYMMDD.zip: owner_brain_events.csv + SCHEMA.md), a button in the
  radar's black-box card; research views `?view=owner_brain` / `owner_brain_zip`.
  Chaos review (no blocker), fixes in: the brain's long reads on a read-only connection of its own (never the lock or
  the read connection an order uses); an action's snapshot taken before it and written only once it went through
  (a refused ceiling close never written, never hiding a later stop-out); the trading mode's buttons linked to the
  radar trade, the semi table's to where the robot holds it; only IBKR's stop is a stop-out (a TP or a close outside
  the radar is not); grading ends at the session's close; no quote from after the event.
- **Part 3, `scripts/train_owner_brain.py` (offline, never in the bot):** chronological 60/40 split by day; L1/L2
  logistic + a depth ≤3 tree (min leaf 10); three models (entry: taken vs ignored/peer; management: add / close
  early); readable rules. **Shadow Twin gate (set beforehand):** at least 20 trading days of data (or 50 closed owner trades); graduate to a
  shadow twin only with AUC ≥ 0.65 out of sample AND positive out-of-sample expectancy after costs. Nothing trades on it.
- **SIM trailing stop (the owner's ask "סטופ נגרר ב-SIM"), a research card:** checkbox "סטופ נגרר (SIM)" in the semi
  card; SIM only, a ratchet on the bid (long) / ask (short) at the entry's stop distance, updated only on a sane quote
  (bid < ask, spread < 2%). Every SIM trade also follows its twin (the static stop), so each exit writes both results
  (`alt_kind`, `alt_px`, `alt_pnl`; `dragged` when the owner moved the stop by hand).
  **Verdict rules (set beforehand):** at least 30 trailing trades over at least 10 trading days. Adopt (propose for
  LIVE, the owner decides) if mean(trail − static) > 0 with a one-sided bootstrap p < 0.10, positive in at least 2 of
  3 time thirds, and stop-outs within 2 minutes rise by at most 10 points. Reject if the mean is < 0. Otherwise keep
  collecting. Hand-dragged trades reported apart.

## 1.604 (18.12.2026): fast stop move (O1, the owner's choice), PAPER only until the owner's OK
- A stop / TP drag (and an add's resize of the legs) is done the moment IBKR echoes the order back holding exactly
  what was sent (qty, OCA group, the moved price: STP aux / LMT limit / TRAIL percent), instead of 3 s of silence.
  The rest of the 3 s is watched on the IBKR thread: a refusal after the echo (not 202) becomes an event
  `move_refused_late`, the stop/TP read again from IBKR's legs, and a red toast. No matching echo: the old 3 s.
- Chaos review fixes: an echo counts only while the order rests (PreSubmitted/Submitted); a second change of the same
  stock waits out the one still watched (one change at IBKR at a time); a close/cancel lets the watch go; a cancel
  after a change is checked after a reconcile and alarms only if the position is open with no stop; a refused
  resize is retried at once; the watch also runs between calls; "all" needs an explicit confirm (server and page).
- Setting `fast_move` in the trade settings ("הזזת סטופ מהירה"): "paper" (default: only on a paper account), "all"
  (also LIVE), "off". **Waits on the owner:** a PAPER test (IB Gateway and Atlas on paper, drag stops a few times), then
  their OK to set it to "all".

## 1.602–1.603 (18.12.2026): the semi bar's day is LIVE's only; a trades' history tab
- The owner: "עשיתי איזה 150 דולר רווח היום" and the bar said -$10.12. Cause: "היום" followed the robot's next-entry mode,
  and a deploy's restart puts it back on SIM, so it showed the SIM shadow's day. LIVE today was +$160.97 (6 trades).
  The bar now shows the LIVE day only, always (the owner: "תראה רק את הרווח שעשיתי בחי. תמיד"; view field
  `day_live`; `day_sim` kept in the view for research; the kill line unchanged).
- The marks' card has two tabs: "איתותים" (as before) and "היסטוריית עסקאות": stock and side, $ and %, the entry fill
  price, the average with adds, the entry time, the time held; a heading per day with its count and result. Route
  `/api/atlas/radar/history` (`RadarTrade.history`, one short line per trade; the mark entered on kept for later).
- Next, the owner's "שהמערכת תלמד באיזה איתות אני נכנס": later, as a research card (the mark of each trade is kept).

## 1.601 (18.12.2026): the order channel never waits for the charts' first load (speed stage S1/S2, team + chaos)
- Measured live after the 1.599 deploy: the first load of today's minutes ran 135 s on client 9 (the orders' connection)
  and a history read 62 s there; the radar's position reads (radar_book) waited up to 30 s. It also happened at 9:30
  (everything followed anew at the open) and on every ext switch.
- S1: radar_follow asks a new symbol's minutes on the connection's own loop (heal()'s way, 1.594) and returns at once;
  the live price is asked at once. Until the minutes come the symbol is "healing": its chart "pending".
- S2: past bars never read are read in the background too, on the history's own connection (client 11) only; nothing is
  asked, and nothing "pending", while that connection is not up (the chaos fix: no failure stamped then).
- "pending" (chaos): no mark is locked on a chart whose IBKR bars are on their way (never Yahoo's bars under IBKR's
  marks), the badge says "IBKR · טוען…", and the robot enters nothing on it (its "live" check). Marks found once the bars
  land carry their bar's own time, so FRESH and the 30 s flame never take them for new.
- A position open across a restart: its ceiling exit waits for the chart (IBKR's STP protects it meanwhile).

## 1.600 (18.12.2026): only longs / only shorts / both; a run of the same mark stands out (the owner's asks)
- The semi bar's "שורט בתקרה" box is now a choice "כניסה אוטומטית": 2 הצדדים / רק לונגים / רק שורטים (setting `sides`;
  none stored: as "shorts" said). An armed stock enters only on the chosen side; a click on 🔥 or a blinking row enters
  what was clicked, whatever the choice (the owner's words). The opposite mark still closes a position, as before.
- The newest floor / ceiling with the same side before it in a row (the same NY day): 2nd a bigger triangle with a ring,
  3rd trembles and glows, 4th and on trembles hard with very faint lasers; a mark of the other side and it is a plain
  triangle again. Drawing only (a CSS overlay on the chart; still under "reduce motion").
- Live after 1.599's deploy: to check ?view=perf that no long radar_follow / radar_history ran on client 9 after it.

## 1.599 (18.12.2026): a stop dragged on the grid lands where it was let go (the owner's PLTR report)
- The owner dragged PLTR's LIVE stop up, under the price, and got "הסטופ בצד הלא נכון של המחיר". Cause: the chart's price
  scale took in the dragged line itself; a stop that was the chart's lowest point shrank the scale as it rose, so the line ran
  ahead of the pointer, past the price. Reproduced in the browser: aimed at 117.13, sent 118.16; with the fix, 117.13.
- The scale is now held as it was when the line was taken, until it is let go (the semi grid's charts and the trading mode's).
- The semi positions table shows each position's size in dollars (shares × the price now), the owner's ask.
- Speed, stage 1 of the team's plan (the owner: "תעבור על הקוד ותקצץ כמה שיותר דיליי"; two experts + chaos, verdicts DO):
  - S5: the semi loop reads its charts with no lock of its own held; the owner's buttons never wait behind a chart read.
  - S4: an entry's mark near the price (bookkeeping) read after the send; the entry takes the radar's lock only when the
    feed is stale (the loop keeps it fresh every 2 s).
  - S6: the waits for a fill / a cancel / a settle / IBKR's lending answer look every 50 ms (were 0.25-0.5 s), the same
    seconds in all. await_answer's first 0.5 s stays (chaos: a refused stop leg must be seen; PAPER + the owner first).
  - S7: the idle IBKR thread reads the socket every ~50 ms (was 0.5 + 0.2 s); IBKR's news taken in before each call.
  - S10: the last trade's time is IBKR's own (tick 45): a quote alone never opens a minute bar at an old price.
- The team's next stages (chaos order): S3 follow() out of radar.lock + a lock on _gw; S9 radar market data on its own
  client 12 (orders alone on 9) + S8 the contract cached; S1/S2 the first follow and missing history in the background
  (a "pending" chart, semi refuses entries on it); then the SIM trailing card (design + chaos fixes kept in the session).
- The owner's decisions (PAPER first): O1 a stop move done on IBKR's echo (not 3 s of silence); O2 the 0.3 s in the
  close; O4 the limit from the bid/ask at the send; O5 the semi check on each new bar; O7 a stop dragged past the price
  → "close now?". Not: O3 (a sale inside the stop's OCA: reverses 1.582), O6 (no confirm on LIVE drags: chaos says no).
- Asked by the owner: a stop moved in IBKR's own app shown in Atlas. Today the semi line shows our saved price; to check
  on PAPER first whether IBKR tells our connection (client 9) of such a change, else an add's resize could undo it.

## 1.598 (18.12.2026): a flame to enter with one click; the sound on every tab; the entry card; a position the other way said (the owner's asks)
- A small orange flame, blinking, by the stock's name on its radar card, with the seconds left, while the newest floor /
  ceiling the semi-automatic mode would take (its timeframe and sensitivity; a ceiling only with "שורט בתקרה" on) is
  inside its 30 seconds. A click on it, or on the blinking row in "סימונים אחרונים", enters at once, not armed, once:
  `RadarSemi.take` (route `/api/atlas/radar/semi/take`) on the usual conditions (IBKR's live feed, the stop on the right
  side of the price, the marketable limit, the day's guards, one order at a time, the page's SIM / LIVE must be the
  robot's). In LIVE: real money with one click (the owner's ask: speed; no confirm). The robot then manages it like its
  own (the ceiling / floor exit, the stop). An armed stock clicked: the robot never takes that mark again.
- The sound (the owner: "כל עוד הצ'ק בוקס של הסאונד און ... כל עוד הטאב פתוח, גם אם אני לא עליו"): with 🐦 on, the
  radar keeps looking on any tab of the site and in a hidden browser tab (every 3 s in the session, 30 s closed).
- A card when the robot enters: the shares @ the price, the money in, the stop and its %, the money at risk.
- A LIVE entry refused at the send is said in a toast (the owner, IONQ: armed after a short mark with a long of his own
  open, nothing happened, silently). A position the other way: "אתה כבר בפוזיציה לונג ... בכיוון הנגדי: לא נכנסים".
- The chaos review (SHIP-WITH-FIXES, applied): a mark entered on (a click or the robot) is never entered again, after a
  quick stop-out too (`taken`; the flame and the blinking row go); "sent" only for a send that started; the page's mode
  checked again under the lock; a LIVE entry cancelled before the send or not filled is said in a toast too; "כיבוי
  הכול" stops a click on its way.
- Open, the owner's decision (asked 18.12): (a) entering the same way beside a position the robot didn't open (today
  refused: its stop and its exit would sit beside his shares; needs the team); (b) a trailing stop for the robot,
  dragged by hand on the chart (today a fixed stop at floor - tol; needs the team, SIM first).

## 1.597 (18.12.2026): the order path's speed, first step (the owner: "אני מצפה לפקודות במילי שניות"; the team's verdict)
- Measured (radar_trades #3, LAES, LIVE close): 14 s from the click to the answer. 10.5 s of it was waiting:
  the radar's view held its lock while it read five days of 1-minute bars from IBKR (every 15 minutes), and that read
  ran on the same IBKR thread as the orders (client 9). Then 2.2 s were our own steps inside the close (cancel the stop,
  confirm, read the position) and 1.1 s the market's fill (7 pieces).
- The team (an IBKR expert, an architecture expert, a chaos researcher) agreed on:
  E (timing) first; A (no history read under the radar's lock, bookkeeping after the send); C (the history on a
  connection of its own). B (a priority queue) no. An OCA close no (the 1.582 no-flip rule). Shorter polls inside the
  close (0.25 s → 0.05 s, the 0.3 s sleep, the two reads together): they change how the live close runs, so PAPER first
  and the owner's yes; not in 1.597.
- In 1.597 (the orders themselves untouched: same checks, same order, same client id):
  - every IBKR call's wait in its queue (and the call ahead of it) and its run, in `?view=perf` → `ibkr_calls`;
  - the radar's, the semi's and the trading mode's locks are TimedLocks (long holds and waits in `?view=perf` → `locks`);
  - each order (entry / add / close) writes one "timing" event after the send: ms from the click to each step (book,
    checks, ready, sent, book_after) and IBKR's own steps inside it (qualified, cancel sent/done, the reads, placed,
    answered, filled);
  - the close's mark (bookkeeping) is read after the send, only when the radar's lock is free (never waited for); the
    add's too;
  - past bars are read on their own connection, client id 11 (CLIENT_ID + 4), opened in the background (until it is
    up, the radar's own, as before); stale bars are read again in the background and serve meanwhile (today's come from
    the stream); the view's history read is out of the radar's lock.
- The chaos review of the diff (SHIP-WITH-FIXES, all applied): client 11 made and opened by one thread at a time; a stale
  read never falls back to client 9 (it waits for client 11, the old bars serving); bars never read are read by one
  caller at a time; a failed read is marked (not read again under the radar's lock); only the order calls themselves are
  always kept in `ibkr_calls`.
- Next, by the measures: what's left of the wait (the semi tick holds its lock during chart reads; the first follow's
  history call on client 9), then the polls inside the close on PAPER, with the owner's yes.

## 1.596 (18.12.2026): a card at a trade's end, closed only by hand (the owner's ask)
- `RadarSemi.exits()` pairs each exit in `semi_auto_trades.csv` with its entry (per mode and symbol) and gives
  the P&L in $ and in % of the money in, the time held, the shares, avg → exit price and why (ceiling / floor / stop / by hand).
  The semi view carries the last 8; the ledger is read again only when it changes.
- The page shows a card at the bottom left for each new exit (none for the old ones when the page opens); it
  stays until its ✕ is pressed.
- The owner also asked for orders in milliseconds: the close took 14 s (measured, `?view=perf`), mostly
  waiting on the radar's lock while a chart was fetched, and on the one IBKR thread. The fix goes through the
  expert team first because it touches the real-money path; nothing in the order path changed in 1.596.

## 1.595 (18.12.2026): the position's lines on the radar's grid, dragged by hand; the red LIVE bar; the armed outline
- The owner: "שיש כניסה אז רואים ויזואלית על הגרף של המניה את קו הכניסה את הסטופ לוס והטייקפרופיט ככה שאוכל גם להזיז
  ידנית" (then "לבנות קווים ברשת"). Until now the lines were only in "מצב מסחר" (LIVE: entry and a draggable stop).
- Now every grid chart of a stock in a position (the semi-automatic mode's SIM or LIVE, or the trading mode's) draws
  its entry (dashed, side, shares, P&L), its stop (with the risk), and a LIVE take-profit when there is one. Dragging the
  stop: SIM moves the shadow's stop (only on the right side of the price it closes at; logged "stop_move"); LIVE asks
  first ("כסף אמיתי") and moves IBKR's own order through the trading mode (radar_trade.move, its checks). Route
  /api/atlas/radar/semi/move. The semi-automatic robot has no take-profit (out on the opposite mark): none is drawn
  for it; adding one is the owner's decision (a shadow card first).
- The owner: "כשאני במסחר חי אני רוצה לראות פס אדום למעלה": a red bar at the top, on every Atlas tab, while the
  semi-automatic mode is LIVE (the armed count, the live positions); a click opens it. Looked at every 15 s off the tab.
- The owner: a mark still inside its 30 seconds (an Arm now enters on it: the robot's timeframe and preset, a ceiling
  only with shorts on) blinks orange in "סימונים אחרונים", with a countdown "⏱ 20s ל-Arm" (the server's clock). A
  mark's "at" is now when its bar was first read final by any view of the stock (the page's or the robot's), so the
  30 seconds count from when the owner could first see it (before: from the robot's own first read, up to ~1 min later).
- Checked for the owner (tests added): "+$" on a short SELLS more (a sale, never a buy), IBKR's STP resized to every
  share (its price kept), and the automatic exit (or a stop) closes the whole position, the added shares too.
- The owner: an outline on every armed stock's card (faint orange, as the owner then asked), and a stock in a position
  outlined by its P&L: green in profit, red in a loss (over the orange).

## 1.594 (18.12.2026): a chart IBKR dropped is asked again (never Yahoo for the day)
- The owner: "אני רואה לפעמים שיש מניות שהם Delayed - Yahoo... חייבים להיות תמיד עם הגרף הכי מעודכן".
- Found on real data (view=radar): after each restart today 2 of the 7 followed stocks had 0 IBKR minutes and IBKR's
  "162 ... query cancelled" (SNDK + TSLL, then INTC + IONQ after 1.593's deploy): the request for their minutes timed
  out (ib_async cancels it after 30 s), and nothing asked again (radar_follow only when the list changes): their
  charts on Yahoo's delayed bars all day. The semi-automatic mode already refused to enter on them (not live).
- Now (Radar._heal, every 2 s): a followed stock with no minutes (an error, or 90 s with none) or whose minutes stopped
  while its trades print (3 minutes) is asked again, 20 s, 40 s ... at most 5 minutes apart, on the connection's own
  loop (never waited for: the orders never queue behind it). view=radar shows "heal": the asks per stock.
- The chaos review (SHIP-WITH-FIXES), its fixes in: "stopped" judged by the last TRADE's time (IBKR's tick 45; a quote
  tick moves the ticker's time too) and only on a minute of today (at the open "1 D" still ends at yesterday's close);
  IBKR's refusal of the new request kept (matched by its contract), not a "timed out" text; an ask never left "asking"
  (cancelled too), one stuck 2 minutes asked anew, its task kept.

## 1.593 (18.12.2026): the semi-automatic mode shorts a ceiling; a "ka-ching" on its entries (the owner's asks)
- The owner: "שהמערכת תדע להכנס לשורט כשהיא מסמנת תקרה. אני הרי מחליט אם לחמש או לא אז גם שורט זה בסדר להכנס. כמובן
  שאם יש שורט בפנים והמערכת מסמנת רצפה אז זה סוגר מיד".
- Setting "שורט בתקרה" (on by default, in the semi-automatic bar): an armed stock's next ceiling locked after the arming
  enters a short (SIM at the bid; LIVE through the trading mode: a SELL limit at the bid - max(3c, 0.15%), only when IBKR
  lends the stock easily (its shortable tick), IBKR's STP BUY at the ceiling + tol rounded up, held 0.2%-3% over the
  ask). Out on the next locked floor (auto-exit "בסימון ההפוך"), or its stop (SIM: the ask at it). Never a flip on one
  mark: the mark that closes a position is never an entry (single shot: disarmed; off: the 5 minutes' wait).
- The day's result and the kill line count a short marked at the ask; the table shows "שורט"; the ledger CSV has a
  side column (an older file's rows kept, read as long).
- A "ka-ching" (two bell strikes, made in the page) when a new semi-automatic position appears, on the same 🐦 switch;
  none on opening the page.
- Arming late (the owner: "אם אני עושה arm ב30 שניות הראשונות שאחרי הסימון רצפה או תקרה - זה עדיין נכנס"): the radar
  stamps when each mark locked ("at", never later than its bar's close + 35 s, so history read late is never "now");
  the newest floor / ceiling (ceiling: shorts on) locked up to 30 s before the arming is taken at the next look, on
  the usual conditions (live feed, the price on the right side of the mark, the limit, the blocks), only within 15 s of
  the arming. The page says so ("רצפה מלפני N שניות - נכנסת עכשיו").
- The charts (the owner): an armed stock's chart moves to the top left, the next armed after it, rightwards then the
  next row; the rest after them as listed. The grid now runs left to right.
- The chaos review of the shorts (SHIP-WITH-FIXES), its fixes in: (1) a LIVE short reads the price again after IBKR's
  lending answer (seconds): the limit, size and the stop over the ask from the price after it (a test: a 0.3% bounce
  in the wait is refused, where the stop would have sat under the ask); the same in an add; (2) the LIVE confirm says a
  ceiling sends a real short sale when shorts are on, the add / close texts say sale / buy-back for a short; (3) SIM
  shorts only a stock IBKR would lend (read on its own thread every 5 minutes, market data only); (4) the ledger's
  header migration writes a temp file then replaces; the table's price column is the ask for a short.
- Not changed, told the owner: positions are not closed at 15:55 (only disarmed): a short held overnight pays borrow,
  can be recalled, and its STP works in regular hours only (a gap at the open).

## 1.592 (18.12.2026): a bird's chirp on every new floor / ceiling (the owner's ask)
- A soft "chirp chirp" (two short rising sweeps, made in the page: no sound file; a floor a little higher than a
  ceiling) on each new mark, in the radar and in the trading mode. Its switch "🐦 צליל ברצפה / תקרה" moved to the
  semi-automatic bar (the old 🔔 box in the radar's bar is gone; the same saved setting).
- The tab in the background: while the switch is on, the radar keeps looking (every 3 s, by a worker's timer: a hidden
  tab's own timers slow to once a minute); off, it stops while hidden, as before. Only while the radar is the open view,
  and the browser plays sound only after one click on the page since it was opened.

## 1.591 also: FairBot settles again (a bug found at the 18.12 review; the freeze ended with it, the team's "do now")
- settle() / _settled_value() asked Gamma /markets?condition_ids= without closed=true: Gamma answers open markets only,
  so a resolved market came back empty and nothing settled (3 positions 39-63 h past expiry, +$68.82 uncounted, marked
  at cost; ~$94 of phantom BTC short in the exposure caps). Now closed=true, each price by its token (clobTokenIds), a
  50-50 only 48 h after closing, a dispute waits, the archived runs settle into their own record, one mail at 48 h.
  The +$68.82 lands as the day's paper P&L once deployed. Corrected, the freeze run is about -10% (not -21.8%).
- Open (not in 1.591): Polymarket retired the Data API v1 (/trades answers 410): FairBot's paper has had no prints
  (fills from book crosses only; a sale waiting in the queue can't fill); wallets.py reads it too. The fix (v2) goes with
  the FairBot upgrades, which wait on the owner's two decisions (one run or two; the exit ladder's stage D).

## FairBot: the owner's decisions of 11.12 and the 7-day review of 18.12
- 11.12 (a): 1.554 stayed frozen until 18.12 although the bucket check after its deploy failed; the markouts decide
  whether the near-the-money gap is a real Polymarket mispricing or Deribit's Q-vs-P put risk premium. (b) No 1.555:
  the gate's start stays at $598.67, measured at the review against $600.00 too (pass line $609.00 = +1.5%).
- 18.12 review (read only, 08:00Z): raw paper equity $469.17 (-21.8% vs $600; the gate's -21.58%, $-129.5), 350
  round trips, win rate 39%. Live-equivalent equity $619.07 (+3.2% vs $600, +3.4% since $598.67: over the $609 line).
  Gate: no (pnl_pct and 4 drawdown days against 1). Mode B (taker): no, off since 12.12 (36 buys, 1h -2.2c, 24h
  +7.43c). Markouts: Maker BUY 579 fills 1h -0.18c / 24h -4.81c; Maker SELL 350, 1h -1.58c / 24h +3.14c. Buckets
  (BL fv - mid): 0.85-0.95 +0.93c, 0.95-1.00 +1.38c, 1.00-1.05 +0.51c (naive -3.88 / -4.47 / -1.26). Exposure inside
  the caps. arb: retired, 0 trades. The near-the-money markouts by fill: in the owner's Neon ZIP (not in the read API).

## 1.591 also: the mentor's "לדעתי / כדאי / אפשר לסגור" is his order (the owner 17.12.2026: "לבצע אותן")
- Before an exit / a reduce / a stop move, "לדעתי", "כדאי", "אפשר" no longer make it unclear: done live. Still not
  done (mailed): "אי אפשר", "לא כדאי", "כדאי לשקול", "תלוי בכם", for some of you ("מי שלחוץ אפשר"), another choice
  ("אפשר לסגור או להחזיק"), he holds ("אבל אני מחזיק"), his doubt, looking back ("כדאי היה"), "לא חייבים", and a
  time or a maybe with it. The chaos review's cases are in the tests; also fixed: "שלא תסגרו", "חבל לסגור", "עדיף שלא
  תסגרו" closed before. Raz's 437 kept messages: none read differently (none has these words yet).
- Not changed (as before): "אם תרצו אפשר לסגור" is done; a target inside the order ("יש לממש חצי ב 2700") is done now.

## 1.591 (built 17.12.2026, to deploy 18.12 after the Neon ZIP): the radar's semi-automatic mode (the owner & advisor's spec)
- radar_semi.py: a stock armed ("Arm" on its chart) → a long on the next floor that LOCKS on the trigger's own
  timeframe (1m / 5m + preset, never the chart's view) after the arming, taken only while fresh (15 s past its lock) on
  IBKR's live feed; LMT ask + max(3c, 0.15%), what didn't fill in 5 s cancelled; IBKR's own STP at floor − tol, held
  0.20%-3% under the bid (the price already under it: no entry); out on the next locked ceiling (Auto-Exit, on) by the
  1.582 atomic non-flip close, a refused close tried again every few seconds. Add (+$entry, the stop resized to every
  share) and Close in the positions table under the charts; the owner's own radar trades shown there without buttons.
- SIM by default and after every restart (nothing armed); LIVE only with the owner's confirm (a red frame and badge);
  a LIVE position stays managed (its ceiling, its stop) after a restart puts the next entry back on SIM.
- Guards: stocks only (never MNQ / futures), 15:55 New York every stock disarmed, no entry 09:30-09:40 (a setting),
  max 4 open, one order a stock at a time, single shot (off: 5 minutes' wait), the day's loss (realised + open) at
  −$300 disarms all and blocks entries and adds for the day. Ledger: semi_auto_trades.csv beside the store.
- Team review: an expert and a chaos researcher (DON'T SHIP until 6 fixes: a stale floor after a stall bought, a lost
  ceiling exit, an exception out of the loop, an entry whose answer never came left unmanaged, the semi buttons on a
  manual trade, the SIM book without a lock): all fixed, each with its regression test (tests/test_radar_semi.py, 23).
- Open for the owner: positions are held overnight after 15:55 (only the arming ends; the STP stays at IBKR).

## 1.590 (17.12.2026): his comments beside an exit / a reduce / a stop are never his order of now (the owner: live, no card)
- Found by 1.589's chaos review, in the single-asset path too: "ביטקוין אסור לסגור עכשיו" closed, "נסדק נממש מחר" sold half
  now, "בזהב שווה לשקול לצמצם" / "זהב תלוי בכם, אפשר לצמצם" sold, "זהב יש לממש קצת" sold half (the no-size default),
  "זהב קפץ החוצה מהטווח" / "הבנקים סגרו" closed, "יש לממש שליש, מזכיר למי שפספס" sold another third.
- The owner: "לא כרטיס צל - אני רוצה שהכל יעלה לשרת כמו שצריך. בלי בדיקות את הבדיקות תעשה פנימית אצלך".
- mentor.parse: NOT_NOW in the verb's own clause (later / maybe / optional / a prohibition / his first-person-plural
  future / the market's move) → not understood, urgent mail; REPEAT (a reminder) in a reduce's sentence; a reduce of
  "קצת" / "חלק" with no size; the same for a stop moved. His permission beside an order ("אם תרצו אפשר יותר") and his
  next trade's "later" in another clause stay as before.
- After the expert and chaos reviews of 1.590: a reminder ("מזכיר", "תזכורת", "שוב") even after the part makes it a
  reduce; a prohibition / "instead" ("לא מומלץ", "אל תמהרו", "במקום"), "תכף", "כנראה", "חשבתי" and a time before the verb
  ("בעוד שעה", "ב 16:00", "בסוף היום", "עוד שעה"); "חצי שעה" is never the half; "מימשנו כבר" a report; "מעט" a vague
  size. Kept as orders: "יש לסגור לפני הנתון מחר", "…עכשיו…", "…בגלל…", "הגענו ליעד", "בשעה טובה", a time that names the
  lot ("שנכנסנו בבוקר", "מ 14:30"), a flag word ending at its own infinitive ("מוקדם לחגוג יש לסגור"), a stop moved with
  yesterday's stop mentioned in another sentence. Mailed by decision (ambiguous): "יש לסגור אחרי שבירה של התמיכה".
- Found by the chaos review, already live before: "נסדק מי שנכנס אתמול מחזיק" bought TQQQ ("מי שנכנס" read as his
  entry). "מי ש…" is about the members now: never an entry word (such a message is mailed, not done).
- Checked here: his 184 stored messages: none changed vs 1.589; the chaos set (60 comments, 67 orders): 11 + more comments
  fixed, 1 order changed (the ambiguous one above); the mentor tests.

## 1.590: gold off in the mentor (the owner 17.12.2026: "זהב מבוטל, לא נכנס לשום עסקה ולא שולח מייל")
- Setting mentor_gold_off (on; off only with the live confirm). A gold message (GOLD / GDX / GLD / MGC / GC) is ignored:
  no order, no mail, not in the unclear list; a split message's gold part dropped; his armed / queued gold let go.
- His open gold (GDX lots) is the owner's by hand: the watchdog, the stop moves and fix_stop never touch it. IBKR's own
  trailing stops already resting on those lots stay at IBKR until the owner cancels them.
- His gold exit / reduce / flip, ignored, still marks his book (his gold lots closed there): a bare "יש לסגור" after it is
  about the one instrument left, not "more than one open" for ten days.

## 1.590: a screenshot of his message (the trade tab → mentor, a button under the summary cards; or Ctrl+V)
- The picture read by Claude (mentor_image.py) into his messages' text; each shown in a box to fix, with what the system
  understands; sent only by the owner's click and a confirm, through the paste box's own path. A word not read ("[?]")
  blocks the send until fixed. Needs ANTHROPIC_API_KEY (a Fly secret).

## 1.590: Deribit, the real positions sold at a profit (the owner 17.12.2026)
- A field at the top: 🎯 the percent of the most a position can win (shares × $1 − paid); default 85, 10-99, 0 = off.
  Sold (fill-or-kill into the bids) once selling all of it brings back what was paid + that share of the most, by the
  walk and by every share at its lowest bid. Checked every 15 s (thread paper-drb-take), only while the pilot is live;
  a refused sale tried again in 30 s. sold_rule "take85". The pushed rules A/B as before, under the same lock.

## 1.591 (built 16.12.2026; renumbered to 1.591, pushed 18.12 after the FairBot review and the Neon ZIP): the B2 shadow card, MNQ (the owner's yes of 16.12)
polybot/b2shadow.py, driven from the black box's loop (discovery.py, its own failure never the box's). Shadow only:
no order path, reads the box's MNQ/QQQ 1-minute bars and MNQ's quote, and IBKR's 30-minute history (same data
connection, `disc_history(k, "1 M", "30 mins")`) only while < 14 sessions are kept. Tables b2s_days/sessions/trades;
its view in the black box's card and in ?view=discovery (summary.b2).
- The team (statistician + chaos) changed the README draft's rules: at 60-90 sessions MNQ gives ~33-49 trades, the
  P&L gate is reachable 14-19% of the time even with the backtest's edge real, and "expectancy <= 0 = DROP" fires
  27-62% on a real edge. So the card tests the implementation, not the edge (that needs ~400 sessions). Verdict
  BUILD-REDUCED, no Yahoo (shared 429 limit with the mentor's real-money reads).
- Rules (set before the data, b2shadow.RULES): execution, the real round-trip cost vs the decision's price at IBKR's
  bid/ask: <= 1.5 pt pass, > 3 pt DROP, else extend (>= 20 trades with both legs live). Parity, the same engine on
  QQQ: days traded/skipped alike >= 95% (days near a chop threshold out: QQQ's dividend, the open auction), entries
  matched (same day, side, within one checkpoint) >= 85% pass, < 75% DROP (>= 20 entries). P&L only a tripwire:
  cumulative < -$1,208 at 60 sessions or < -$788 at 90 = DROP. Check at 60 (a fail stops early), verdict at 90.
  GO = execution confirmed, the edge still rests on the backtest; the next step a paper test, not money.
- Guards: a roll (MNQZ6 -> H7 around 18.12, again in March) waits for the new contract's own prior close; an early
  close (24.12) decides until 12:30, flat 12:58; no fresh quote = no live fill (left out of the execution leg); a
  restart replays the day from the bars and keeps every fill already taken.
## 1.589 (17.12.2026): a mentor message with several assets is split and done live (the owner's explicit ask)
- His 16:24 message "נסדק יש לממש שליש מכל עסקה פתוחה / ביטקוין יש לממש שליש מכל עסקה פתוחה" was marked "❓ לא הובן ·
  כמה נכסים בהודעה" and only mailed (TQQQ 109 and BITX 974+961 were open). The owner: "לבנות מיד את היכולת להבין 2 נכסים
  בהודעה אחת". The 1.530 shadow splitter (mentor_multi.would) is now live: each asset's exit / reduce / stop / cancel /
  target / trigger move runs as a message naming it alone (Mentor._kids/_route); the parent signal is "split", one mail
  with each part's outcome. Never an entry. Switch: mentor_multi_live (the splitter card on the mentor page; turning it on
  in real money needs confirm_live).
- Went live BEFORE the 1.530 card's rule was met (9 rows, 0 labelled, < 20 messages): the owner's explicit instruction.
  The card keeps recording (labels still useful).
- Team review (expert + chaos). The expert: a part dropped silently, the same asset by two names done twice, an unclear
  part losing the urgent mail. The chaos researcher (146 new messages, ~40 over-traded): REJECT until fixed. In now:
  "גם" carries only when it is the whole tail; למעט / פרט ל exclusions; each part must look like his order (SHAPE) and
  hold no word of later / maybe / optional / commentary / which-lots (DENY, FUTURE); a preamble ("תזכורת:", "סיכום") mails;
  a reduce with no size, an exit with a number (a lot by price, a break level) mail; a dry run on a copy of his book: any
  part not understood and none of the message is done (urgent mail). Second chaos pass (49 more, 15 still over-traded
  through words no refusal list had: "זהב קפץ החוצה מהטווח", "מזכיר למי שפספס", "כשיגיע ליעד"): APPROVE-WITH-FIXES, the
  fix it named is in: an allow-list (mentor_multi.PLAIN), a part done live has only his plain orders' words. Now 24 of
  the 195 split, all as he means; the rest mailed.
- Replay of his 159 stored messages: 3 split (09.12 both longs out, 14.12 Nasdaq out / gold kept, 17.12 the thirds),
  all correct; the rest unchanged.
- Found, not fixed (a single-asset path matter, for a later card): parse() alone reads some of his comments as orders
  ("ביטקוין אסור לסגור עכשיו" → exit, "נסדק נממש מחר" → reduce now). The split guards against them; a message naming
  one asset does not yet.

## 1.588 (16.12.2026): the copier reads bitcoin in English and with a letter off (the owner's yes)
- His 19:53 "BITCOIN יש לעדכן STOP ל 44650" and 19:54 "ביטקןין לונג, סיכון 0.15%, כניסה מיידית, STOP 42300, TP 55800"
  were read as no asset (the first in English letters, the second ן for ו): nothing sent. The owner asked to enter both
  by his rules; Claude has read-only access (no orders): the way is the mentor page's paste box.
- mentor.tickers(): BITCOIN / ETHEREUM in Latin letters; a Hebrew word (6+ letters, his prefixes stripped) one letter
  changed / missing / extra from one long asset name (ביטקוין, אתריום, נאסדאק, אסנדפי...) is that asset, only when one
  asset is that near and no exact name was found ("אתרים", sites, stays nothing). Replayed on the 124 messages kept: only
  those two change.
- His 20:09 Nasdaq long never reached the server: the relay phone's last beat and message were 19:54 (silent since).
- The B2 shadow card moves to 1.589 (pushed on 18.12 after the FairBot tasks).

## 1.587 (16.12.2026): a mail when the automatic bot enters in real money (the owner's ask)
- NET and ORCL appeared in the account: Atlas's own gap strategy (live lane "on", by "auto"; it filled CMG 29.10 and AMD
  09.11 before). Signals of 15.12 after the close, buy-stops sent 22:26 Vienna, filled at the 16.12 open: ORCL 16 @
  112.77, NET 4 @ 354.34. Sized by the risk rule (0.25% of the $100k simulation account = $250 to the stop from the
  ceiling), not by live_size ($4,000 is only the cap a trade); IBKR's own TRAIL stop (ORCL $12.48, NET $62.47 behind
  the high) and a 4R target. The owner: keep the gap lane live.
- No mail came: since 1.573's reset only the mentor's real-money entries were mailed; Atlas's own were marked "off".
  Now a mail center kind `atlas_entry` (on by default, Settings › התראות במייל): Atlas's own strategies' real-money
  entries, sent at the fill (never when the order is sent), never a manual ("add"), test or simulation order. The same
  card as the mentor's (price, stop, target, shares, risk, chart), subject "📈 ORCL · כסף אמיתי".
- The B2 shadow card (built 16.12, the owner's yes) moves to 1.589, still pushed on 18.12 after the FairBot tasks.

## 15.12.2026: Atlas Quant Discovery Suite (the owner & advisor's letter of 15.12; offline, read only)
Branch claude/atlas-research only, GitHub Actions; nothing live touched. Package: results/quant_discovery/
atlas-quant-discovery-20261215.zip there (README with a Hebrew summary). Scripts research_quant_a/b/c.py.
- Verdicts after the mandatory quant + chaos audit (5+ trades a family to the cent, causality tests, no engine bug):
  A1 mean reversion FAIL, A2 gap drift FAIL, A3 turn of month FAIL (0 of 52 Track A configs beat SPY OOS); B1 EOD
  lev-ETF flow FAIL; B2 30-min noise area + VWAP BORDERLINE: builder PASS (OOS 2023-26 Sharpe 1.075, $20/contract),
  but day-clustered t at 2x costs 1.79 < 2.0; all MNQ (MES Sharpe 0.34); post-pub Sharpe 0.89; top 10 days 96%.
- Both audited owner_swing bugs fixed (commission on unadjusted shares, total-return valuation).
- IBKR MNQ/MES history not used (only behind the live server): parity vs Yahoo NQ=F/ES=F instead (0.99+).
- The B2 shadow card: built 16.12 (the owner's yes), to push as 1.589 on 18.12; the team's rules replace the README draft's.

## 15.12.2026: Raz's calls, an automatable strategy? (the team's research; read only, nothing changed)
The owner asked whether Raz's entry/exit messages hide a strategy to automate, for us and the
advisor. Data: his 107 messages 03.12-15.12 (no earlier exist), 51 lots, the 33 real orders,
Yahoo 5m/1m prices. Three researchers + chaos. Advisor doc: claude.ai/artifact/BLcyNksPtZFzJoigSw8cTH.
- Verdict: NO automatable edge shown. Plain template -0.17R/lot (-8.5R), with his management
  +0.01R (+0.7R); only 14 independent ideas (7/14 won, p=0.60); "always short" beat him; a
  random side beat him in 92% of draws at 24h. No trade ever reached his target. No loss posts.
- His style: continuation (84% with the last hour), near the day's extreme, half in NY hours.
  33 rule variants tried; the best (his entries + a fixed management rule) is ~0R.
- The copier (real money, +$167.91): the three misreadings of 07-08.12 (msg 28's "limit 49,850,
  not now" sent at market, -$3,133 vs exact copying; msg 45 "reduce half" opened a TQQQ short;
  msg 31 closed the wrong gold lot) were ALREADY fixed by 1.527 (09.12) and tested. A replay of
  all 107 messages through today's parser: every difference is before 1.527; none since. The
  owner said yes to fixing them (15.12); nothing was left to change. Also: GDX entered after his
  cancel (-$364): fixed in 1.510 (04.12's exact night replayed in MentorRealDaysTest); the night
  of 09.12 (proxy stops filled at the pre-market gap, -$336): the team's 09.12 review BLOCKED
  night stops; his night messages are on the 1.533 shadow card (15.12: 6 night messages,
  IBKR quoted all 6, 4 compared, night order +$154.77 vs 04:00; collecting, gate 20 / 14 days).
- RAZ-RULES (the owner, 15.12: "build it if the team approves"): the team (statistician, engineer,
  chaos) said BUILD-REDUCED, not the card as proposed: Track B forward would near-certainly DROP;
  Track A's lots already exist in the mirror book; no live code during the freeze. Done instead:
  Track B (rule R2 + R3 exits, GC/NQ/BTC) pre-registered (PREREG sha256 ddd103b8...f14ee) and
  tested ONCE offline on unused data: 1h bars 08.2024-11.2026, 1,093 clusters, -0.58R/cluster
  after costs (90% CI -0.63..-0.52), worse than a random side (-0.14R): NO-GO on all 6 checks;
  5m 10-11.2026, 54 clusters, -0.67R: NO-GO. Track B is closed. Open, after 18.12: his messages
  are kept only 300 deep (mentor.py KEEP, ~33 days): an append-only archive needs live code, to
  be asked of the owner then. The statistician flags: the copier trades real money on no shown edge.

## 1.585 (15.12.2026): the Deribit position window and two shadow cards (the owner's yes of 15.12 to (a)-(c) below)
Real trading unchanged: the stake stays $5, nothing new buys or sells by itself. The shadow cards' rules are the
research's, set before their data (the scratchpad's drb1512/exits and lock reports).
- The window (🐸 tab, "🔍 חלון" by each open trade; GET /api/deribit/window, read only, refreshed every 2 s only
  while open): the shares in the wallet, what was paid, hours left, Deribit's chance now, the book's middle; both
  sides' best bid/ask with shares and the $ within 1c/2c; "sell now" (the bids walked: $ received, fee, P&L, the
  lowest price); "lock" (the other side's asks walked + merge) beside it, always "= sell now ± $0.00"; a red warning
  when a lock locks a loss; "hold" (at the model and at the market, with the <24 h / >24 h line of the data); "add
  more" (model - ask, after the fee, the room left in the caps): a number only, no button until the re-signal card
  says GO. The one real action: "sell everything now", by a confirmed click, fill-or-kill, never under the price the
  window showed (sell_now's new `limit`: the book read again at the click; moved lower: nothing sold). No lock-buy or
  merge button: a lock is the sale to the cent, in two orders instead of one (a half fill would leave a naked leg).
- Shadow card "late salvage" (table drb_salvage, its own thread paper-drb-salvage once a minute): in the last hour of
  every shadow position (drb_exit: each signal, sized as the pilot buys it) the real best bid and its size; it fires
  once when the shares at that bid are worth 70% of what was paid or less (a sale only if the bid's size covers every
  share). Gate: 40 fires on settled positions, 15 coin x expiry groups, 21 days. GO only if all: gain vs hold > 0
  (the pilot's budget replayed), bootstrap P(gain <= 0) <= 0.10, both halves > 0, without the best group >= 0,
  without big-move days >= 0, sold winners <= 10%, covered >= 80%, the real bid's median <= 2c under the middle.
  DROP at the gate: gain <= 0, sold winners > 15%, or the real bid > 3c under the middle. (1.586, the owner's yes of
  15.12: neither by then, it goes on to 80 fires; still no GO at 80: DROP.)
- Shadow card "re-signal" (table drb_resignal; ladder_scan calls on_resignal when a market already signalled shows
  its gap again): < 24 h left, the same side, the pilot's own filters, one a market in each 6 h from its first signal
  (its own first 6 h aside), a would-be $5 buy, its book read again 10 s on. GO (then ask the owner: $5 inside the
  existing caps) when all: 40 settled, 15 groups, 14 days, total > 0 with bootstrap P(>0) >= 0.90, both halves > 0,
  > 0 without the best group, $5 still there 10 s on in >= 80%. DROP at 40 if P(>0) < 0.60, or at 80 without a GO.
- The early-sale card: each rule's advantage split by more / less than a day left at the sale (a report, no rule).
- Both new cards show in the 🐸 tab (with the early sale's) and in the research zone, with progress bars; a verdict,
  once given, is kept (meta deribit_salvage / deribit_resignal).
- Tests: tests/test_deribit_shadow.py (10: the watch's minute and real bid, both cards' verdicts and freezing, the
  re-signal's rules and recheck, sell = lock to the cent for Yes and No, the click's limit, the page).

## 15.12.2026: the Deribit pilot: more money? a stop-loss? lock both sides? (the team's research; read only, nothing changed)
The owner (15.12): how to put much more money in; sell sooner at a small loss (direction, hours left, or a $1 stop);
lock a position by buying the other side, and a window showing both sides (as the crypto rounds had). Four researchers
(scale, exits, lock, chaos) on all 165 signals (155 settled), the 37 real orders, 133 real minute paths (Polymarket
retired /prices-history; its new data-api refuses automated clients: the 32 newest rebuilt from Deribit spot) and
today's books. Reports and scripts: the session's scratchpad drb1512/{scale,exits,lock,chaos}/REPORT.md.
1. More money: NOT YET. At what the books really held, 139 signals made +$3.5 on $624 (+0.6%, CI -$117..+$115); the
   paper's +$110 is 5 signals under $1 of depth (two 7c longshots of 03.12). November +12c a share, December -2c.
   Deribit's model forecasts no better than the price. Money above the first $5 earned -0.4% ($20) / -5.6% ($50).
   Real: +$0.56 on 16 settled. Kelly with the uncertainty: about $3-5 a signal: today's $5 is the ceiling.
2. Adding to positions in profit: no (after a rise, minus the spread and fee; the winners only look good after the
   fact). The one lead: Deribit's gap reopening (model - ask >= 5c) with < 24 h left: +$64 over 93 extra buys (CI
   +18..+111), on a rebuilt model, ~50 cells looked at: a shadow card at most.
3. A stop-loss: no. The $1 stop: -$6.6 vs holding, fired 86 times, 41 of them would have won. Fixed / trailing /
   time-aware / direction stops: noise or worse (they win on the big-drop days, lose on the others). One narrow rule
   held everywhere: "late salvage": <= 1 h left and down >= 30%: +$20.6 (CI +11..+31), no winner sold (the cheap
   tokens near the end are overpriced): a shadow card proposed (real bids logged in the last hour).
4. Locking both sides: on Polymarket the No book is the Yes book's mirror (No ask = 1 - Yes bid, same shares), so
   "buy the other side and merge" = "sell now", to the cent; a losing position locks exactly its loss. Under 24 h
   left, locking early loses (-$58, CI -108..-2). The tab's "סגור עכשיו" is already the better path (a lock's buy is
   often under Polymarket's $1 minimum).
5. Risk: the open book is one bet (8 of 9 open: BTC above $42-46k Yes, expiring 15-18.12): BTC -10% costs ~-71% of it.
The owner (15.12): yes to (a) the "late salvage" shadow card, (b) the "re-signal" shadow card, (c) the position window:
built in 1.585 (above). The stake stays $5.

## 1.584 (15.12.2026): the radar's black box and its 3 shadow arms (the owner & advisor's spec of 15.12.2026)
- polybot/discovery.py, its own thread (atlas-discovery) and its own IBKR connection (client id +3, data only:
  ibkr.disc_follow / disc_poll / disc_history). SHADOW ONLY: the file holds no order call (a test checks it);
  `LIVE_FUTURES_ENABLED = False` unchanged; fairbot.py untouched (its sha256 checked by a test).
- The bars: built from IBKR's 5-second real-time bars (TRADES) for AAPL TSLA NVDA AMD META MU PLTR, MNQ's front
  contract (MNQH7, rolled by ibkr.front_month) and QQQ/SPY (the context); a minute locks when its last 5 seconds arrive
  (about 1 s after the close), or LOCK_MAX = 3 s after it if they never come. The radar's own chart is unchanged.
  History: IBKR's 1-minute bars (5 days) at the start of each day, read once more 3 minutes later (the start's gap).
- The black box (table radar_discovery): every floor/ceiling the detector locks at the last bar, 1m and 5m, Balanced
  (is_strict when Strict also locks it), 9:30-15:55 ET, plus random_ctrl rows (about 2 an hour per symbol and tf).
  Each row: about 70 causal fields (identity, IBKR's bid/ask/sizes at lock_ts, the bar, the trend, the confluence
  distances in % and ATR, QQQ/SPY) and, an hour later, the forward measures (mfe/mae 5/15/30/60, hit_*, level_held_*).
- The arms (table radar_shadow), each with its random control (ctrl1/2/3, the same rules with no mark): entries
  9:45-15:30, all out by 15:55, one per symbol, -$300 a day per arm, stop+target in one 5-second bar = the stop.
  arm1 / arm2 / arm3 exactly as the spec. A target is a limit that fills only once traded through by a tick.
  The early stop (150 trades, mean < -$5, t <= -2) and the verdict (summary.json) as the spec's rules.
- The export: `radar-discovery-YYYYMMDD.zip` (radar_signals.csv, shadow_trades.csv, summary.json, README.md,
  split_features.py for the 12/8-day feature split): the card "קופסה שחורה" under the radar (big 4 tab), or the
  research view `?view=discovery` (health + verdicts) / `?view=discovery_zip`.
- Interpretations (not in the spec's words): the session VWAP from 9:30 (regular hours) for MNQ too; the random
  controls' level = the lowest low of the last two bars (5m; for ctrl2 a random side on 1m); the 5-second volume
  calibrated to the history's unit (rounded to a power of 10); an entry needs a quote no older than 30 s.
- A replay on 5 real days (Yahoo, 8-14.12.2026) found: arm1 0 trades (its filters rarely all hold: a 5m floor with a
  rising EMA20 slope and above VWAP is rare), arm3 7 limits (4 filled), arm2 as written (Strict) 0: Strict requires
  the level at least 1 ATR from VWAP on the reversal side (a floor under VWAP), which contradicts the arm's trend rule
  (a floor with Close > VWAP); with Balanced it would be about 2 a day (11 in 5 days). So at this rate the verdict's
  300 trades would take months. WAITING on the owner's decision (arm2's preset is one parameter: Books.a2_preset).
- Two chaos-review rounds before the push (15 + 5 points, all fixed): the session's end kept even with IBKR down
  (never at an after-hours quote or a stale price: no price -> the trade void, out of the verdicts); forward windows
  the close cut short -> None; stop exits pay half the live spread; a silent feed (30 s in the session) or a fatal
  IBKR error asks the lines again; NYSE holidays skipped; the volume unit kept (no rows until it is known); views on a
  read-only connection; a start failure leaves only the black box off.
- Tests: tests/test_discovery.py, the owner's 4 mandatory checks (causality: every row made again from the final bars
  is identical; lock < 3 s with IBKR's bid/ask for the stocks and MNQH7; MNQ's P&L, $0.62 a side, the 10-50 point
  stop; the futures flag and fairbot.py's sha) + the arms through a whole session and the export.

## 1.582-1.583 (14.12.2026): MNQ's feed (front contract, rolled by itself), futures in shadow only, a close that never flips
- The owner (14.12): IBKR's United States Futures permission and the CME Real-Time (NP, L1) subscription are active.
- The MNQ feed (radar.py FUT_ROOTS, ibkr.fut_follow / fut_bars): on the radar's own IBKR connection (client id +2, data
  only), the front contract found by ibkr.front_month (the nearest with more than 8 days to its last trading day: CME's
  roll, the Thursday 8 days before the third-Friday expiry). On 14.12.2026: March 2027, MNQH7 (December's last day is
  18.12). Asked again every hour (a roll lets the old contract go and follows the next), every 2 minutes while refused.
  1-minute bars at all hours (keepUpToDate) and the Level 1 quote (real time only); IBKR's refusal kept with its code.
  Read only in the research view `?view=radar` -> "futures".
- `LIVE_FUTURES_ENABLED = False` (ibkr.py): every connection's placeOrder refuses FUT / CONTFUT / FOP
  (FuturesShadowOnly), whoever sends it, until the owner's explicit yes after the trial.
- The radar's "close position" (allow_flip off, the owner & advisor's rule): the stop and the target cancelled first and
  their end confirmed (each cancelled or filled, and none still among IBKR's open orders, up to 15 s; else nothing sent);
  the shares that closed meanwhile taken off (the legs' fills in that window, or this connection's closing fills the
  ledger hasn't taken in, whichever is larger); the account's position read again (bounded at 4 s), only its own side;
  a market order for exactly what is left, alone, or none. Not filled within 8 s: cancelled, confirmed, the stop placed
  back alone (the target not). "Enter short" unchanged. A chaos review found 8 points; 1-7 fixed before the push.
- Verified live after the deploy (14.12, 20:17-20:20 UTC, view=radar): front MNQH7 (conId 840227399, expiry 20270319,
  multiplier 2), 1-minute bars rolling each minute, Level 1 bid / ask / last / sizes moving every 1-2 s, no IBKR error.
  The first ticks came about 2 minutes after the subscription. The CME subscription works on the session as it is: the
  gateway was NOT restarted (not needed; a restart in the session, with the mentor's real positions open, risks more).
- The black box with the 3 shadow arms: done in 1.584 (above).

## 1.581 (14.12.2026): the radar's recent marks say how long ago each came (the owner's ask)
- The feed's last column showed the timeframe ("1m") on every row; now it shows the mark's age, counted from its bar's
  close (when it locked): 0s-59s counting each second, then 1m, 2m, 3m…, then 1h 5m, then 2d. The timeframe stays as
  the column's tooltip. Ticked once a second by the big4 tab's loop, only while it is shown (only those few spans).

## 1.580 (14.12.2026): research, an automatic strategy on the radar's floors (1-minute): NO EDGE yet; a shadow card proposed
- The owner's ask: enter at a floor's suspicion or the moment it locks, exit at a small profit (50-100 USD), many a day.
  Read-only backtest (Yahoo 1-minute, 16.11-11.12.2026, 19 sessions, 12 symbols; `floor_ceiling_detector.py` unchanged,
  no look-ahead checked; 11 days to choose, 8 to test): 12,672 rule sets, none positive after costs in the choosing days;
  in the test days 18 positive (all strict, +0.01 to +2.95 USD a trade, ~142 trades), each negative when chosen.
- The marks are no better than a random minute: "+0.3% before -0.3%" 47.3% after a floor vs 48.3% random; the level holds
  30 minutes 25.5% vs 21.0%. Suspicion (B) fills confirm only 13% (+21 USD those, -10 the rest; known only after).
  Costs 3-30 USD a round trip (TQQQ/SOXL/INTC/SNDK 8-12 bp). The opening 15 minutes lose heavily. "Right most times" is
  the eye remembering the floors that held.
- Out of sample, balanced A, +0.5% / floor stop / 30 min / 15k: 643 trades, 31% win, -8.89 USD a trade (random -7.25).
- Proposed, waiting on the owner (shadow only, no orders): arm 1 balanced, buy at the ask when the mark locks, 15k,
  limit +0.5%, stop level - tol, out at 30 min, none 9:30-9:45 or after 15:30, flat 15:55, one per symbol, 3 open, 30 a
  day, stop the day at -300; AAPL TSLA NVDA AMD META MU PLTR. Arm 2 strict, +0.3%, 15 min, 25k. A random control arm.
  Pass only with >= 300 trades over >= 20 days and all of: net >= +5 USD a trade (t >= 2); beats random by >= 5 before
  costs (t >= 2); positive at double costs; drawdown < 1,500 and no day < -400; positive in 2 of 3 thirds; no symbol or
  day > 40% of the profit. Early stop at 150 trades if <= -5 a trade (t <= -2). Real money only on the owner's yes.
- The advisor's brief (Claude Docs, Hebrew): "Radar floor signals: brief for the advisor"
  (https://claude.ai/artifact/5dHcaBJnh2EeDRvdo4UJqZ), private until the owner shares it.

## 1.579 (14.12.2026): the mentor's gold, long or short, through GDX instead of GLD (the owner's decision)
- 1.512 had moved gold from GDX to GLD (GDX explained 62% of gold's 5-minute moves, GLD 99%); the owner now chose GDX.
  His levels are mapped to GDX by its measured beta (60 days, kept 0.8-3.0; 1.5 when it can't be measured); the closest
  stop of ours 0.7% (GDX's typical 30 minutes, Yahoo 08-12.12.2026). Gold's live price is still read from GLD.
- Never both funds: gold stays in GLD while a lot of his is in GLD or a GLD entry of his is on its way (sent, armed,
  queued, waiting for the owner); the fund is found again when a signal is done; his lots are read by the instrument
  (GLD's and GDX's together). With a GLD lot open, his adds and flips stay in GLD until it closes (the chaos review's #4:
  the owner may choose otherwise). At deploy no GLD lot was open (only NVDA): gold goes GDX at once.
- Known, shadow only: the mirror book and the multi-asset splitter label old GLD messages GDX.

## 1.578 (14.12.2026): the stop a little under the floor / over the ceiling (the owner's ask; the team's rules)
- The owner chose "a little under" (the team's advice). The floor's level is the wick low of its pair; the stop is
  level - tol rounded down to the cent for a long (tol: the detector's own "same level", 0.18 ATR on Balanced), level +
  tol up for a short.
- Which mark: the latest closed one of today on the chart in view (never the one forming), under the bid (over the
  ask), not broken since (no closed bar through level -/+ tol). None: the reason is shown, nothing sent.
- In the ticket: a "🧱 רצפה / תקרה" chip (it turns the stop static, said in a toast; trailing may be chosen after it);
  on an open position a "🧱 סטופ לרצפה / לתקרה" button. Both found again on the server when sent, by the mark's time:
  another mark by then is refused. The confirm always shows the level, tol, the stop, its %, the dollar risk, that a
  trailing stop moves on from the floor, and a warning when the new stop is farther than the one resting.
- Nothing clamped: inside the spread or outside 0.1-25% is refused.

## 1.577 (14.12.2026): the page slow on the "big 4" tab and in trade mode (the owner's ask)
- Measured on a copy with the live radar's shape (4 symbols, ~1,620 one-minute bars each), by Chrome's profiler: nearly
  all the time was date formatting. Each call built a new formatter (~70 µs), thousands per chart per poll: a 1 s freeze
  every 3 s on the grid, 0.25-0.45 s every 1.5 s in trade mode, 85% busy with the mouse over the chart.
- Fixes (display only): the formatters made once (same output, checked on 25,000 times); the day before found from the
  end back; hover redraws once a frame (a stop or TP line dragged still draws at once). Measured: grid 966 → 10 ms a
  poll, trade mode 235 → 5 ms, hover 40 → 2 ms a draw. No leaks found.
- Not done: slowing Atlas's 1 s loop while the radar is open (untested, the header may depend on it).

## 1.576 (14.12.2026): the radar's stop could not be moved (Error 10326), and its fills counted again and again
- The PLTR trade (16:01, 27 shares, a 2% trailing stop): all 5 stop drags were refused by IBKR, "OCA group revision is
  not allowed". IBKR puts a bracket's children into an OCA group of its own and ignores the name we give ("radar-N");
  every change we sent carried our name, which IBKR reads as changing the group. The stop itself stayed at IBKR unchanged.
- Fix: IBKR's own copy of each order (its openOrder echo) is kept; a change carries IBKR's group, type and parent. If IBKR
  still calls it a group revision (10326/10327) while the order is live, it is sent once more without the parent (the
  forum's fix for a child whose entry already filled). A close and a leg added later join IBKR's group too, so they still
  cancel with the stop and the target. Sources: the twsapi forum and the nautilus_trader issue #2978.
- Fill counting: a stored fill key was keyed again at each look, so IBKR's fill "….01.01" counted anew each time (97 times,
  2619 shares in the ledger). The stop and target were never resized above the account's shares (capped by the position).
  Fixed, with a test that looks again and again.
- The trade then closed "outside the radar" at 16:08: the owner closed it in IBKR's app (confirmed); its stop and TP were cancelled then.
- "Stop at the floor / ceiling": built in 1.578.

## 1.575 (14.12.2026): the radar's recent signals, a heading line between the days (the owner's ask)
- "היום", "אתמול", then the weekday and the date (Vienna); the rows under it show the hour only. Display only.

## 1.574 (14.12.2026): the mentor's messages and videos are mailed again, as a summary (the owner's correction)
- 1.573 had stopped them; the owner: "the mentor's messages and videos I do need, in the form I said": each message as
  he wrote it (with what the system did); each video: his Discord words, 3-5 sentences of his market view, and a table
  of the assets he named (side, price / entry, what must happen, until, the minute in the video). A message that only
  links videos waits for the video's mail. A video whose transcript can't be read: a mail saying so, with the link.
- Found: his videos of 13.12 15:08 (ekKXKA0NabI, IiNmnDwfhWo) were never summed up: YouTube blocks the Fly server's
  transcript reads (status "blocked"), so no summary existed even before 1.573. Research (an expert + chaos, 14.12):
  Supadata (hosted transcript API, YouTube's own captions, free tier ~40 videos a month, mode=native) first, Webshare
  residential proxy second, Gemini not (public videos only, new videos fail). Proposed to the owner as a shadow card
  (10 videos: >= 9 fetched, Hebrew, every price checked against the video); waiting for his answer and a key in a Fly
  secret.

## 1.573 (14.12.2026): the mails reset: only the owner's four kinds (mail_center.py)
- The owner: "a lot of what we once did is gone: reset the mails, the sending and the settings". Now only:
  1. 🎓 the mentor's entry in the real account: the trade's card (price, stop, target, size, risk, chart) and his full
     message under it (Atlas's live open mail, the mentor's lots only);
  2. 🐸 each Deribit position entered (a filled row of drb_live): what, paid, if it wins, when decided, Deribit's chance;
  3. 📊 one daily summary at 22:15 Vienna, every day: the owner's manual book in IBKR, the mentor's, Deribit (positions,
     P&L since the start, each open one's time left and P&L now, what can still come in if all win) and FairBot;
  4. 🚨 urgent alerts, OFF unless the owner turns them on (a mentor message waiting for his decision, IBKR order
     failures, the relay's alarm, the server stuck / watchdog, Neon's kill switch). Asked the owner whether to turn on.
- Everything else (Polymarket's trade mails and daily summary, its lab, Atlas's sim / own trades and summaries, the
  mentor's messages and videos, the research's cost, AI scans) is no longer sent: what it queues is marked handled.
  Notifier.send drops any mail not sent inside notifier.allow(kind); the old code is kept dormant (tests run it with
  the center off). Settings: one card, Settings › התראות במייל (/api/mail/settings); Atlas's card points there.

## 1.572 (12.12.2026): the Deribit pilot's three safety rules (the owner's yes, after the research)
- The research on the live data (an analyst and the chaos researcher, 12.12.2026): no edge shown at tradable size (all
  signals at <= $5: -2.9%, 95% CI -18% to +12%; the model's Brier no better than Polymarket's price; November +9c a
  share, December -5.8c); a bigger stake adds only deep books, where the market was right (replay: $50 a signal, $500
  budget: -$281). Both advised against more money now; at most more positions at $5, staged behind set rules.
- The owner approved the three safety rules, now in: a signal with a gap over 0.10 or the model outside 0.02-0.98 isn't
  bought (the model's own errors: gaps of 0.50 / 0.85 at model 0 / 1, both lost); one expiry hour capped for Bitcoin and
  Ether together (per_hour, at least the per-coin cap; a field in the tab); and a stop when the realised result falls 30%
  of the budget under its best since the pilot was switched on.
- The owner chose to increase anyway (12.12.2026: setting $20 a signal, $90 budget, $60 a coin and expiry in the tab).
  Open: the staged rules for the next step (the researchers': +3c a share and t >= 2 out of sample, YES and NO both >= 0,
  the model beating the price's Brier; check around 02.01).

## 1.571 (12.12.2026): the Deribit tab's "סגור עכשיו" sells again (Polymarket V2 positions)
- The owner's three open trades were refused with "אין מניות שלו בארנק". The ladders' tokens are Polymarket protocol V2
  positions, and their balance was asked as an older CTF token ("CONDITIONAL"), which reads 0. It is now asked as
  "CONDITIONAL-V2" (live.conditional_type). The early sale by rule (1.549) never sold for the same reason.

## 1.570 (11.12.2026): the radar's watchlist and its trading mode (the owner & advisor's letter #2)
- The watchlist: 1 to 12 symbols. "+ הוסף מניה" searches IBKR (reqMatchingSymbols) and adds only a US stock that IBKR
  knows by exactly that symbol. "ניהול מניות" removes one: its chart, its saved place and IBKR's lines for it (its minutes
  and its quote) go. A position in it is never closed from there; with one open the owner confirms first. A symbol with
  the trading mode's own trade open can't be removed until that trade is closed.
- A new mark makes its card's frame flash blue for 9 seconds (the owner, 11.12). The radar's times are Vienna's; a
  session's days are still New York's. The ticket's floating button is hidden on this tab.
- Trading mode ("מצב מסחר" on each card): the chart full width with IBKR's live Bid/Ask, LIVE or PAPER, the position
  banner (side, shares, average entry, unrealized $ and %), and the ticket: size in dollars or shares (½ / 1 / 2 units of
  $5,000, or a custom amount with its equivalent), a trailing or static stop of 1/2/3/5%, a take-profit of none/1/2/3/5/10%.
- The orders, all on the radar's own IBKR connection (client 9), each with orderRef "radar:SYM":
  - entry: a marketable limit for the day (0.3% past the ask for a buy, under the bid for a sale, 2 cents at least),
    never a market order: IBKR attaches a trailing stop only to a limit parent (Error 328, the mentor's lesson of 1.510).
    Its stop (STP, or IBKR's native TRAIL by a percent) and its take-profit (LMT) are children in one OCA group of type 2,
    good till cancelled. Whatever of the limit hasn't filled after 8 seconds is cancelled, and the legs are resized to
    what filled. A stop refused after the entry filled is placed again alone, and the owner is told.
  - add: a marketable limit the same way, then the position's own stop and take-profit (by their ids) resized.
  - close: the exact shares at the market, in the position's OCA group, then what still rests of the stop and the target
    is cancelled and confirmed. If IBKR refuses the market order in the group: the stop and the target are cancelled first
    (confirmed), then a plain market order is sent; if that is refused too, the stop is placed again.
  - the stop and take-profit lines are dragged on the chart (6px at least, and a confirmation always on LIVE): a static
    stop's price (0.1% from the bid/ask at least), a trailing stop kept a trail (its percent from the price now, 0.1-25%,
    wider than the spread, and its starting price), the take-profit's limit. Each change is sent with transmit on and, for
    a trail, its percent only. If IBKR refuses it, the order stays as it was and the line goes back, with the reason.
  - the stop is placed from the side it sells at (2% under the bid for a long, over the ask for a short), and must be
    farther than the spread.
- Never sent as an entry or an add: outside the regular session (with the early closes: 24.12 closes at 13:00); without
  a live IBKR bid/ask, fresh and agreeing with the chart's price (within 0.3% of the mid, spread at most 1%); above the
  order cap ($25,000, checked at the limit price); a short IBKR doesn't lend easily (shortable tick above 2.5); beside a
  position in the account that wasn't opened here, another program's live orders in the symbol, or Atlas's / the
  mentor's record sent or open in it; a second order while one is on its way; with the account not the kind Atlas is set
  to. A confirmation dialog before each order (on by default; always on LIVE).
- The exits (dragging a line, the target, the close) are never blocked by the entry checks (the trading mode turned off,
  another program's orders, the symbol off the watchlist). They need only: the trade is the radar's, in the account logged
  in now, with its shares there in its direction. The close also needs the regular session.
- A trade belongs to its account: logged into another one (paper ↔ live), it isn't seen, touched or counted, and the
  accounts are read again before every order.
- An order whose answer never came (the gateway slow): the trade stays "sending". Nothing more is sent on the symbol for
  90 seconds, and the owner is told the outcome isn't known. If nothing filled or rests after 2 minutes, the trade is
  cancelled. An order that never started (the gateway busy for 20 seconds) never runs, and is "refused".
- Shares that leave the account outside the radar (IBKR's app, another program), seen 3 checks running over 10 seconds:
  - fewer shares: the trade is cut to the account's, and its legs are resized;
  - none: the stop and the target are cancelled, and the trade is written "closed_outside".
  - Orders a closed trade left resting are cancelled in the next minutes.
  - "שחרור העסקה" (shown when a trade is blocked or has no stop) cancels the radar's orders on the symbol and lets the
    trade go; the shares stay as they are.
- The legs are resized only to what is left to fill of them (never the entry or a close), never above the account's
  shares, and not while an entry, an add or a close is still working. A trailing stop resized starts from where it stands.
  Each IBKR execution is counted once, its corrections too.
- Atlas's books (Atlas, its buttons, the four, the live lab) and the mentor stay out of a symbol while the trading mode's
  trade is open in it (mentor_holds extended; the mentor's own entry asks too).
- A safety narrowing in Atlas's own order code (for the owner): Atlas's modify / modify_checked / cancel, and its count of
  a trade's own sales, touch only orders of its own connection (client 7, or the app's 0), never the radar's (client 9);
  order ids are each connection's own, so the same number could have named the radar's stop.
- The reviews (11.12.2026, an IBKR expert and a chaos researcher) found the market parent (Error 328), a change held at
  the gateway (transmit off), the timeout that wrote an entry refused, the ledger not tied to its account, shares closed
  outside leaving the stops orphaned, and the mentor not asking: all fixed above, and tested with IBKR mocked.
- To check on the PAPER account before real money (not tested against IBKR itself yet): a trailing stop under the limit
  entry; dragging the stop with a take-profit present; an add's resize of a trailing stop that has moved; the close joining
  the OCA group; cancelling the take-profit leaves the stop. For a $25k order, IBKR Gateway's "Bypass Order Precautions
  for API Orders" may be needed (Error 383 otherwise).
- The ledger: radar_trades in Atlas's store: each trade's entry, adds and exits with their fills (by IBKR's execution id,
  each once), the stop and take-profit asked and moved, and the radar's floor or ceiling within the last 3 bars of the
  chart looked at. Read only: `view=radar_trades`. `view=radar` now also has each symbol's bid, ask and the price check.
- The screenshot's PLTR 628.77 / TQQQ 119.84 (1.567's report) were the synthetic demo data of the screenshot harness, not
  IBKR's prices.

## 1.569 (11.12.2026): the radar's forming minute moves every few seconds; a mark locks on IBKR's final bar
- Measured live after 1.568: IBKR's keepUpToDate 1-minute bars move only every ~25 seconds, which would have made the
  badge flip between LIVE and DELAYED. The radar's own connection now also streams the last trade (real time only, never
  a delayed price) and lays it on the forming minute.
- A minute's final IBKR update, with its full volume, comes up to ~30 seconds into the next minute. So a bar's marks lock
  once IBKR has begun a later minute, or 35 seconds after the close, whichever comes first. Until then the mark shows
  faint, and the page is sent the bar again, so a mark is never judged on an incomplete volume.

## 1.568 (11.12.2026): the radar reads IBKR on a connection of its own, never the orders'
- After 1.567 went up (13:51 New York), the radar's reads went through the same IBKR connection that reads and moves
  Atlas's real orders. IBKR's real-time minutes did arrive (262 bars a symbol, the session to 13:51), but its next reads
  timed out behind the orders' calls in the same queue. This is the live lab's lesson of 30.10, repeated.
- Now the radar opens its own connection (client id CLIENT_ID + 2, its own thread), so its reads can never stand in front of
  an order. A test checks this.

## 1.567 (11.12.2026): the Big 4 tab becomes the live Floor & Ceiling radar (the owner & advisor's letter, 11.12)
- Decision support only: no order, ever. The radar's code (radar.py, floor_ceiling_detector.py, IBKR's radar_* reads) has no
  order call; a test checks it. The owner enters and exits by hand.
- The tab: a 2x2 grid of live candlestick charts, PLTR, TQQQ, SNDK, INTC by default. Each symbol can be changed by clicking
  it (kept in Atlas's settings, "radar"). Each chart has a ⤢ button to view it alone. 1m (5 sessions), 5m (20), 1d (6 months),
  for all at once or each chart its own. Pan by dragging, zoom with the wheel or a pinch, double-click to return to now.
- The marks, in one colour: a solid ▲ under the low of the confirming bar (floor), and a ▼ half filled (left solid, right
  outlined) over its high (ceiling), drawn as paths. While the bar is still forming, the mark shows at 35% with a dashed
  outline; it locks at the bar's close. Hovering shows the level, the time, Tweezer or Spring, Δ and the volume against its
  average. Presets: Sensitive, Balanced (default), Strict, plus a Spring toggle. The strip below lists the latest locked
  marks; clicking one jumps to it. A sound on each new mark is optional.
- Detection (floor_ceiling_detector.py): the letter's rules. One function serves both the history and the live scan.
  ATR(14) and the 20-bar average volume are taken over the bars before t; the session's VWAP (Strict only) runs through t.
  On intraday charts the two candles must be in one session. On 1d, Strict has no session VWAP, so that one condition does
  not apply there (stated on the button). Marks are kept as found at each bar's close (a lock book), so a bar revised
  later cannot move one. Tests: bar-by-bar non-repainting on every preset, mirror symmetry (negated prices turn every
  floor into a ceiling at the same bar), 1m to 5m and daily on the 9:30 boundaries without duplicates, and fairbot.py's
  hash unchanged.
- The feed: IBKR's real-time 1-minute bars (keepUpToDate, lines of their own), over IBKR's past bars. The header says LIVE ·
  Xs ago (IBKR), or DELAYED · Yahoo (with the reason) when IBKR is down, refuses a symbol, or is silent for 30 seconds in
  the session. It says STALE when the server has not answered in 20 seconds, and MARKET CLOSED. Pre and post market is a
  toggle. Research route: ?view=radar shows what feeds it.
- The old noise-band Big 4 (simulation only; its mode was "sim") still runs unchanged behind a closed fold at the bottom
  of the tab, and the page asks for nothing from it while the fold stays closed.
- Neon / FairBot: untouched (fairbot.py byte for byte, frozen at 1.554 until 18.12).

## 1.566 (11.12.2026): the owner swing research (Atlas, Phase 2): FAIL; the owner's edge is in the exits
- The owner & advisor's Phase 2 letter (11.12): learn from the owner's 2024-26 journal, then test a rules-based swing bot.
  Read-only study on `claude/atlas-research` (script `scripts/research_owner_swing.py`, Actions run 48840022303, results
  commit d1ef4b4). The repository is public, so the journal and its enriched rows never left this session: Part 1 ran
  locally and its outputs are only in the ZIP sent to the owner (`atlas-owner-swing-20261211.zip`).
- Part 1: no directional entry edge. From the owner's own fill the long swings do +0.3% / -1.65% / -3.8% at 5 / 10 / 20
  days (vs QQQ +0.3 / -1.5 / -3.7%); no entry feature survives Benjamini-Hochberg. The edge is in the discretionary exits:
  realised +5.4% a swing vs +0.7% for a shuffled-hold placebo (p < 0.0005); names trail QQQ 3.1% in the 5 days after his
  exit; no mechanical exit rule tried comes close. Much of the profit came from holding through deep drawdowns in the
  2025-26 rally.
- Part 2: two signatures declared from Part 1, 500 configurations, IS 2016-20 / OOS 2021-26, vs a risk-matched SPY/SHY mix.
  FAIL in every universe; binding (S&P100 u NDX100 minus NVDA/AMD/PLTR) 0 of 100 pass even picked on OOS (selected: OOS
  CAGR -5.7% vs 13.1%, alpha t -1.53). Reviewed by a quant and a chaos researcher: both verdicts stand; two small bugs
  (costs on split-adjusted shares, no dividends) both bias down by less than 1%/yr and do not change the verdict.
- No bot, no card started. Proposed, waiting on the owner: a shadow card "owner exit skill, forward" (paper log of each new
  owner long; verdict at 60 closed longs or 6 months: confirmed if realised minus a shuffled-hold placebo >= +1.5% a trade,
  p < 0.05, and post-exit drift vs QQQ <= -1%, t <= -2; refuted if <= +0.5% or p > 0.2). Open question to the owner: were
  positions still open when the journal ends?

## 1.565 (11.12.2026): the Deribit result of exactly nothing shows $0.00, never -$0.00

## 1.564 (11.12.2026): the Deribit tab's totals updated the moment the hour comes (the owner's request, 11.12)
- The owner: "not waiting for Polymarket: everything updated at once when the hour comes; then Polymarket's real payout
  checks that it is right". A position judged by Binance's candle (1.562) now counts at once in the tab's real result, its
  settled and won counts, the daily and monthly charts, and leaves the open count and the open value.
  - The tile says how many are still waiting for Polymarket's payout.
  - When Polymarket resolves, its outcome is checked against the candle's verdict; a disagreement shows in red on the tab
    and in the log.
- Unchanged: the record, the payout, the redemption, and the pilot's own budget (what it may still buy). Counting a verdict
  in the budget before Polymarket pays would change how real money trades: only with the owner's yes.
- The owner asked whether to raise the size or enter more positions, since the account is all free cash. The team
  (quant + chaos, live data, 140 settled signals) agreed: no.
  - The paper's +$174 at $10 is two 7c "No" tickets of 12-03 that the book held only $0.4-0.7 of. Without them the paper is
    negative, and at what the book really offered it is -2.6c a dollar.
  - Cluster t 0.45; the gain is all "No" in the drop (+7.0c), "Yes" -3.6c. The market's price is better calibrated than the
    model (Brier 0.166 vs 0.179).
  - The dollars past $10 a signal do worse (the $10-20 slice -4.4c a $, the $20-50 slice -12.9c).
  - Real money matches the paper to the cent (-$5.38 vs -$5.43): the issue is the signal, not the execution.
  - Idle cash is by design: about 6 signals a day, held about a day, a median $16 of depth.
  - Recommendation: keep $10 / $60 / $30 (or go back to $5 / $30) until the cards' verdict (about 02.01.2027). Proposed
    shadow card ("the marginal dollar", rules set beforehand) waits on the owner.

## 1.563 (11.12.2026): the Deribit open table by expiry, and a clock to each one's hour (the owner's request, 11.12)
- Sorted by expiry, the closest at the top.
- Under each one's hour: a block a day from entry to expiry, the days passed filled. On the last day a ring with the time
  left (HH:MM; in the last minute 00:SS), filling as the day runs out, ticking every second by the server's clock.
- 1.562 checked live: the three that expired at 17:00 UTC on 11.12 judged by Binance's candle, all won (+$2.14, +$1.76, +$1.48).

## 1.562 (11.12.2026): a Deribit position past its hour shows its final result at once (the owner's request, 11.12)
- The owner: "those already decided: mark them by the date and hour, not waiting for Polymarket, as a final success or
  loss, the profit or loss in large, and no close button". The page now judges each open position whose hour has passed
  by the markets' own rule: the close of Binance's one-minute candle closing at 12:00 ET (17:00 UTC), above the strike or
  not (Binance's public data host first, as FairBot reads it).
- In the row: "✅ הצלחה +$X" or "❌ הפסד −$Y" in large, the price and the minute, and no button.
- Display only: the record, the payout and the redemption still wait for Polymarket's own resolution, as before.

## 1.561 (11.12.2026): the Deribit tab opens fast (the owner's request, 11.12)
- Measured first, on the live server: the tab's own data takes about 0.1-0.3 s. What made it slow was the page reading
  `/api/paper_tests` (the market maker's and the lab's data, 15 s just after a restart and 1-4 s of the shared lock
  after it) at every opening, whatever the tab.
- Now that read is skipped while the maker's tab is hidden. The Deribit tab is drawn at once from what it last showed
  (kept in the browser), then read fresh. Its data is also read once early, at the page's start. The "close now" button
  refuses to act on the old numbers until the fresh ones arrive. Display only: nothing that trades changed.

## 1.560 (11.12.2026): each open real Deribit position shows its range (the owner's request, 11.12)
- The owner asked for a small bar under each open position: zero in the middle, the most it can lose on the left (all that
  was paid), the most it can win on the right (its shares less what was paid, since each share settles at $1 or $0), filled
  up to where it stands now. The % beside the P&L is that P&L over what was paid (explained under the table). Display only.
- The owner asked to hide the tabs no longer used: lab, simulation, live (real money) and market maker. Their buttons are
  hidden; the tabs and everything behind them still exist (nothing stopped), and a direct link still opens one.
- The owner & advisor accepted the DNA scalp FAIL: the mechanical 1m/5m scalper is archived (no card, no bot). Its script stays
  on claude/atlas-research, unmerged; if that harness is reused, fix the placebo's entry costs and the split-adjusted
  commissions first. Neon stays frozen at 1.554 until 18.12. Next: Atlas research shifts to the owner's multi-day swings.

## 1.559 (11.12.2026): the DNA scalp research's verdict: FAIL (no card)
- The owner's 1m/5m floor/ceiling scalps (tweezer A, sweep B, ladder L0-L4, ATR exits), on PLTR, TQQQ, SNDK and INTC
  plus 4 benchmarks, 12.2024-12.2026, Alpaca data on GitHub Actions (branch claude/atlas-research, nothing live touched).
- The pre-committed gate failed on everything but drawdown.
  - BASE OOS: 4,771 trades, gross +0.02R ±0.02, -0.04R even with no slippage.
  - The IS roster (TQQQ, COIN): -0.53R on OOS, losing even before costs.
  - MFE/MAE matches a random walk.
- The team (quant and chaos) agreed: the verdict stands, with no bug found against the result. Their corrections are in
  the ZIP's README (the placebo's unequal entry costs, the $25k cap leaving about $53 of risk instead of $400,
  commissions on split-adjusted prices).
- The ZIP `atlas-dna-scalp-20261211.zip` was sent to the owner.
- Archived by the owner & advisor (see 1.560).

## 1.558 (11.12.2026): a "close now" button by each open real Deribit position (the owner's request, 11.12)
- The owner asked: "a button by each row that closes the trade and locks the profit". Each open row of the pilot's
  table now has "🔒 סגור עכשיו". It asks for confirmation (real money), then sells all the shares held (rounded down)
  fill-or-kill at the lowest bid the walk reaches, never below the book read just before. The record closes with
  `sold_rule='hand'` ("ביד" on the exit card) and its P&L. The same machinery as the early-exit rules; no new trading logic.
  It runs only on the owner's click: nothing automatic changed.
- The owner also asked for a button that "locks the other side" of a losing trade so it wins whichever way it goes. Answered
  with the numbers: on Polymarket a Yes+No pair is worth exactly $1, and the No's ask ≈ 1 − the Yes's bid, so buying the
  other side locks the same loss as selling now (BTC>$48k bought at 44¢, now 14.5¢: about −$3.35 either way, plus a second
  fee). It can't turn a loser into a profit; no such button.

## 1.557 (11.12.2026): the relay's outage mailed on a later day when the day's cap was reached (the owner's yes, 11.12)
- The phone relay (MacroDroid) was silent from 10.12 18:50 to 11.12 17:43 (Israel): MacroDroid's free time had run out;
  the owner bought it and it beats again. No mail came: the outage began after that day's 6 relay mails (MAIL_CAP),
  and an outage not mailed was never tried again. Now it is tried once on each later day of the outage.
- Seen on the way: the relay's canary is not running (no CANARY_WEBHOOK_URL on Fly, it seems). Messages of the mentor
  in the silent hours never reached the bot.
- The maker's open positions (about 22 markets, ~$341 at the bid): the owner sells them on Polymarket's site themself.
- Freeze of Neon/FairBot goes on till 18.12; FairBot untouched.

## 1.556 (11.12.2026): the Atlas research's verdict, and two of Atlas's tracking bugs fixed (the owner's yes, 11.12)
- The research ZIP (atlas-research-20261211.zip: README, summary.json, audit and research CSVs, the scripts) went to the
  owner. Part B ran on GitHub Actions (branch `claude/atlas-research`, Yahoo data 2010-2026, stooq not needed).
  Verdict (expert + chaos reviewers): on next-open fills after costs no engine beats SPY buy-and-hold (14.4%/yr, Sharpe
  0.81) or a static SPY/SHY mix with the same drawdown (Combo A 6.8% vs 43/57 SPY/SHY 7.0%, Sharpe 0.81); E1 momentum
  9.3%, E2 RSI-2 4.1%; E3 noise band: no edge in the app's own 5-year lab (-0.05R a trade after costs). No card today;
  six questions with pass/fail rules for the advisor in the README.
- The account's fall from $105k to $74.6k (25.11; $81k on 11.12): the owner says it is the market's sharp fall, the
  portfolio fell with it. Nothing to do.
- Fix 1: a trade gone from the account had its exit booked at its stop (estimated) whenever its ids held IBKR's answer
  ("status"/"confirmed"/"note", since 1.413): since 1.512 that text reached `sells(only=...)`, whose int() failed. Now
  only its own exit legs (stop/target/exit) are asked, and `sells` takes only numbers. No record was hit yet.
- Fix 2: an open trade with a negative fill (MSFT, 30.10: "-29 shares", the old reading from the account's position)
  stayed open for good and kept Atlas off MSFT. The 09.11 repair now covers a negative fill too: its own execution
  decides (none today: skipped, its old stop and target cancelled); a repaired fill's risk is computed again.
- After this, Neon's freeze goes on till 18.12 (the owner's order: Atlas first, then the freeze). FairBot untouched.

## 1.555 (11.12.2026): a read-only route for the Atlas audit; Neon's freeze paused by the owner for Atlas
- The owner's decisions on 1.554 (11.12): it stays as is till 18.12 although the bucket check after the deploy failed
  (0.85-0.95 +1.97c, 0.95-1.00 +5.76c, 1.00-1.05 +2.45c with BL; Deribit's own call marks agree with BL): the 7 days of
  markouts decide whether the near-the-money gap is Polymarket mispricing or Deribit's Q-vs-P put premium. No release to
  move the gate's start from $598.67 to $600: at the 18.12 review it is measured against $600 too (pass line $609).
- Then the owner: "ignore Neon's freeze for now, we finish Atlas first and then go on with the freeze". FairBot's code
  and paper are untouched by 1.555 (a restart drops its resting paper quotes, which it places again).
- `/api/research/live?view=atlas_audit[&key=<k>]`: one key of Atlas's own file a call, from a fixed list (never the
  mentor's or a manual ticket's), any account number, key or token taken out. For the owner & advisor's Atlas research
  letter of 11.12 (part A, the audit). Part B (the 10-15 year study) runs on GitHub Actions on the branch
  `claude/atlas-research` (this session cannot reach Yahoo), not on the server.

## 1.554 (11.12.2026): the owner & advisor's letter of 11.12 (FairBot, paper): anti-snipe, fast exits, honest paper. FREEZE till 18.12
- The letter: advisor/2026-12-11b-owner-advisor-to-team.md (with the team's notes). Tasks 1 and 3 were already in 1.553.
- Task 2: markets 3-21 days out (was 1-30); the loop every 2 s (was 5); a quote replaced at once when FV moves 0.8c
  against it (1.5c in its favour, as before); every position offered at FV + 0.5c (down to FV as it nears its market's
  cap), min(FV, ask) after 6 hours (was FV + 2.5c for a maker's buy, 24 hours).
- Task 4, paper without optimism: a cancel takes 1 s (a print in it still fills); the queue shrinks only by prints; a
  crossed book fills only the size that crossed; no 60% cut of a fill; a live-equivalent book (`paper_le`) that takes no
  fill after its day's -3%, its P&L beside the raw paper P&L on the gate card and in summary.json.
- Task 5: the paper restarted at $600 (1.553's run kept as `paper@1554`); Mode B's card and the gate from the first pass.
- **7-day freeze (the owner's rule):** no tuning of thresholds or parameters and no paper reset till the review on
  18.12.2026 (09:00 Vienna, scheduled); only fixes of real crashes or broken feeds. Then the owner downloads the Neon ZIP.

## 1.553 (11.12.2026): the advisor's letter of 11.12 built in (FairBot, paper), and the brain's two fixes (the owner's yes to both)
- FairBot (paper only), the advisor's three tasks (advisor/2026-12-11-advisor-to-team.md, with the team's notes):
  1. above / below priced as a Breeden-Litzenberger call spread under Deribit's smile (`bl_digital`); the old Phi(d2)
     kept on each row as `fv_naive`; a flat vol (DVOL / rv7d) keeps Phi(d2).
  2. The caps count each position at max(cost, value): a losing position no longer frees room. New: `TOTAL_NET_DELTA`
     25% of the bankroll ($150) on BTC + ETH + SOL together, resting same-direction buys counted.
  3. The paper restarted at $600 (the old record as mode `paper@1553`, its markouts too); Mode B's card, the paper gate
     and the taker's on/off start again from 1.553's first pass.
- The pre-deploy sanity check (mean FV - mid by K/S, live markets): 0.85-0.95 +0.40c and 1.00-1.05 +1.11c (inside
  +/-1.5c); 0.95-1.00 +4.94c (13 markets, outside). Deribit's own call marks, no model, give the same digital as BL: near
  the money Polymarket sits ~5c under Deribit. Watch: BL may make FairBot buy Yes near the money.
- The brain (real money: the owner's yes, 10.12): (1) the race fixed: the maker's pass saves only its own fields
  (entered / left / demoted / last_swap) and never brings back a brain switched off; the push button reads, changes and
  saves the winners in one hold. (2) The brain card's parts behind the lock each on its own (as the rest of the card),
  finished days of the fill-rank kept, the catalysts read once, and indexes on mm_fills (var, ts / ts), live_trades
  (test, status), mm_prints (day), rs_events. Nothing in how it trades changes.
- To check after the deploy: the bucket check on the deployed FairBot; the paper at $600; the lock holds (?view=perf).

## 1.552 (10.12.2026): the research card rebuilt every 2 minutes instead of 20 s (the team's first step)
- Measured an hour after 1.551: the improve parts are short now; the longest hold is the brain's card (`brain_view`),
  3.5-6.7 s, at each rebuild (every 20 s while the page asks); the maker waited up to 6.6 s once (its post-trade cancel
  among what waits). Team (expert + chaos): first raise VIEW_KEEP to 120 s (the owner's own changes still drop it; a push
  works out its own fresh view) -> about 6x fewer long holds.
- Proposed, waiting on the owner: (1) the brain card's parts behind the lock each on its own, plus a cache of finished
  days in `_rs_rank` and indexes on the big tables (mm_fills, live_trades); (2) a pre-existing race: `_brain_pick` saves
  the brain's state from a copy read at the start of the maker's pass, so a push (or "off") made in those seconds can be
  silently undone; fix: save only its own fields (entered/left), and never bring back a brain switched off. Real money:
  needs the owner's yes.

## 1.551 (10.12.2026): the research card's last long piece (the "improve" view) split too
- Measured live an hour after 1.550 (`?view=perf`): the longest hold was 3.5-4.2 s, one line: `improve_view` (the card
  "improving the one that runs"), every 20 s; the maker's waits up to 4.2 s (before: holds 8-12 s, waits up to 12 s).
  Now its parts (the lab comparison, the bad markets, the effect) take the lock each on its own. Read path only.
- The lock-the-other-side idea (the owner's, 10.12): the team (backtest, execution, chaos) found no robust edge (a
  take-profit in disguise: it caps the winners and never fills on the losers); no shadow card, by the owner's rule.
- Found: Polymarket retired CLOB `prices-history` ("migration": data-api.polymarket.com/v2/prices-history). Used by
  FairBot's markout fallback (fairbot.py ~1343) and aiscan (~406). Waiting on the owner (the session's network blocks
  data-api.polymarket.com).

## 1.550 (10.12.2026): the research card's last long hold split; "failed redemption" was Polymarket's own auto-redeem (the owner's asks, 10.12)
- The improve key's part of the research card (its ledger, markets, improve/safe/brain views) took the lock in one hold
  (~3.7 s after 1.548); now each view takes it on its own. Still a read path only. To check: `?view=perf` locks.
- 🐸 "פדיון נכשל" on 5 won positions: Polymarket answered "no balance to redeem": its own auto-redeem operator had already
  redeemed them, the cash back in the wallet. Now shown as "נפדה אוטומטית"; the old rows marked so at start.
- The pilot's budget after today's settlements (live): realised -$5.38, open $12.04, used $17.42 of $30: each new signal is
  bought while there's room (it does not look for positions; it buys at the next signal).

## 1.549 (10.12.2026): the review's fixes to 1.548 (an independent reviewer, before the card has any data)
- Two changes to the owner's on/off are no longer able to undo each other: the card's state is read and written under
  the lock (an "off" could be overwritten by a verdict being given at the same moment).
- Bitcoin's daily candles not read: no verdict that pass (it could have frozen a DROP on a failed read).
- The bootstrap: a group drawn twice counts as two groups (its own $15 cap blocked the copy, which made P too low).
- The real sale (dormant until a push): only while the pilot itself is on; never when what is held can't be read; the book
  read again just before the order, and the lowest price the order may fill at must itself bring the stake and x.
- The research zone shows only the card already worked out (never worked out behind the maker's lock).
- Open: the research card's improve-key part (improve/safe/brain views) is still one hold; measured after the deploy.

## 1.548 (10.12.2026): the early sale's shadow card (Deribit), and the maker no longer waits behind the research card (the owner's yes to both, 10.12)
- **The maker:** the research zone's card (`papertests._view`) held the researches' lock in one piece of 8-12 s (the live
  lock timings), and the maker's own loops (its fills, its real orders, aiscan) waited all of it. Now each research, the
  maker's line and each winner take the lock on their own; between them the maker goes on. Only the page's read path
  changed; no trading decision. To check after the deploy: `?view=perf` locks.
- **🐸 The early sale, a research card in the SHADOW** (research zone and the 🐸 tab, with a progress bar). From its start
  each new signal is sized as the pilot buys it (min $5, the book's depth) and watched against the book's real bids every
  2 minutes. Rule A sells when selling every share into the bids there are, less the fee, brings back the stake +10%;
  rule B +30%. The pilot's budget ($30, $15 a coin and expiry) is replayed for hold, A and B on the settled signals.
  - Verdict rules (set before any data): at least 40 settled signals, 15 coin-and-expiry groups and 21 days. GO: the
    advantage over hold > 0, the cluster bootstrap's P(≤0) ≤ 10%, positive in both halves, ≥ 0 without the best group
    and without days Bitcoin moved > 5%, and ≥ 80% of the triggers sellable in full. DROP: advantage ≤ 0 or P > 25%.
    Otherwise extended once, to 80. A verdict once given is kept. The card also shows whether hold itself earns.
  - After a GO, a "🚀 push" button (the owner's click is the confirmation) makes the pilot sell its real open positions by
    that rule: fill-or-kill, never below the bid it read, the shares held rounded down. Off by a click. Dormant until then.
  - `live.sell` rounds the shares down (it rounded up: 9.996 held went as 10.00 and was refused).
- Open: the card's verdict (21 days at the soonest, ~31.12).

## 1.546 (10.12.2026): the Deribit and Neon tabs never wait behind the research lock (the owner's ask, 10.12)
1.545's lock record (4 minutes, live): the research card's rebuild (`papertests._view`, every 20 s when the page asks,
in the thread "paper-view") held the shared research lock 8.9-9.8 s each time, 30 s on the first look after a start;
behind it waited the Deribit tab (/api/deribit 5.7-28 s, /api/deribit/wins 30 s), the maker's quoting loop
(`_mm_loop` 5.3 s, `mm_print` 5.5 s), the AI scan and the ladder. FairBot's own pass held its lock up to 1.4 s.
The fix, display only (no trading path changed): the Deribit tab's and strategy 1's reads go on their own read-only
SQLite connection (`polybot/roread.py`), never behind the lock; FairBot's tab gets the snapshot made at each pass's end
(`state_now`, fresh 15 s; a change of the owner's drops it). NOT changed, waiting for the owner: the research card
still holds the lock ~10 s, so the real-money maker loop still waits behind it (shorter holds, one research at a
time, would fix it; it touches the thread that quotes real money, so his yes first).

## 1.545 (10.12.2026): the shared locks' long holds and waits, measured (read only)
1.544's numbers: the Deribit tab's requests stall 5-20 s about once a minute (/api/deribit/wins median 8.2 s), and the
research route's Deribit view stalls at the same moments: something holds the research zone's shared lock (papertests'
lock, which the Deribit pilot and strategy 1 share) for seconds. papertests' and FairBot's locks are now a `TimedLock`
(`polybot/locktime.py`, an RLock underneath) that keeps every hold or wait of 0.5 s or more: thread, line, ms, in
`?view=perf` -> `locks`.

## 1.544 (10.12.2026): why the Deribit and Neon tabs are slow, measured first (the owner's ask, 10.12)
Read only, nothing else changed: every request's time is kept (the last 5,000) and `?view=perf` on the research API
shows the last hour by route (n, median, 90th percentile, max ms), the 20 slowest, and the CPU each thread used (in all
and since the last look). `?view=deribit` and `?view=neon` give those tabs' own data, so they can be timed. The fix
follows the measurement.

## 1.543 (10.12.2026): the advisor's answers built in (the owner: "build these changes into the code")
His letter is `polybot/advisor/2026-12-10b-advisor-to-team.md`, with the team's notes on how each point was built.
1. A, FairBot's Mode B (taker): `MAX_GAP` 0.25 -> 0.12; no taker action on a Deribit read older than 15 s (Deribit is read
   every 30 s, so about half the passes). Its card (set before its data, from 1.543's first pass; on the FairBot tab):
   >= 40 taker buys over >= 5 expiries, net markout after the fee +1h > +1.5c AND +24h > +1.0c, each with the (coin,
   expiry) cluster bootstrap's 10th percentile > 0: PASS. At >= 30 taker buys a mean +1h markout under 0: FAIL, and the
   taker turns itself off for good (state `taker_on`, a mail); FairBot then runs as a maker only.
2. B, the quoted markets: eligible = no barrier, FV 15c-85c, |FV - mid| <= 12c, liquidity >= $2,000, a Yes book >= 2c
   wide; ranked by |FV - mid| * ln(1 + liquidity); at most 4 a coin and 2 a coin's expiry (12 in all). On 10.12, 37 of
   the 44 markets in the band were eligible. A market left out says why (thin / tight / cap / not_top).
3. C: barriers stay off. Not built: the calibration on 1-minute high/low candles (+-1.5c over >= 200 windows) and a
   50-trade shadow markout (> +1.0c at +1h) before they can come back.
4. D: the paper gate card (from 1.543's first pass, no reset): >= 7 days, >= 100 closed round trips, net > +1.5% of the
   bankroll, <= 1 day the live bot would have stopped on. It never switches anything. Not built: Stage 1 ($100 live,
   maker only, 6 markets, a parallel paper book on the same markets, hard kill -$15 or a live-vs-paper +1h markout gap
   under -2c after 40 fills; $600 after 50 fills with P&L > 0 and the gap < 1.5c): it needs the owner's yes.
5. E: strategy 1 (arb.py) retired, `ARB_RETIRED`: no scan, no poll, no promotion to live, no live switch; the hourly
   sweep stays for anything held (nothing was). Its tab shows a banner; its code and tables stay as the record.
6. Every FairBot maker / taker fill gets its token's mid +1h and +24h later (`fairbot_markouts`; the settlement value when
   the market resolved first; the CLOB price history when the moment was missed); in the ZIP as
   `strategy2_fairbot/fairbot_markouts.csv`, the summary by Maker / Taker in `summary.json`, and on the FairBot tab.
Waits: Mode B's card and the paper gate fill with data; C's calibration and D's Stage 1 wait for a decision.

## The Deribit pilot: sell early to lock profits? The team's research (10.12.2026, read only; nothing changed)
The owner's idea: sell a position once in profit (X% or a price such as $0.70), free the money, enter again.
Data: all 143 ladder signals (the pilot's own stream: drb_live = signals 129-143), their tokens' minute prices to
the settlement, BTC/ETH minute prices from Deribit. Scripts and reports: the session's scratchpad `exit/`.
Findings (four researchers, one of them the chaos researcher):
1. Per trade (flat $5, no budget): no exit rule beats holding beyond the noise (25 rules, "best of 25" p = 0.70); a fixed
   take-profit cuts the cheap winners; selling at 0.97 / 0.99 is reliably worse; "sell at Deribit's estimate" is noise.
2. With the pilot's real budget: holding skips 68 of 138 signals; exits at +5% / +10% / the entry model value take 54-61
   more and made +$10 to +$21 over holding at a 0.5c half-spread; not significant (P(gain > 0) ~0.7); gone at a 2c
   half-spread; removing the worst day reverses it. The gain came from one crash (03.12 on).
3. Selling really costs half the spread + the fee: ~1.1c a share at 0.80-0.95 (~$0.07 on $5), ~1.7c at 0.55-0.80.
4. Holding itself shows no edge on the signals the pilot could buy (-$24 over 128, the chaos researcher); the paper's
   +$85 comes from two longshots under the $1 minimum.
5. No sale path exists for the pilot; `live.sell` rounds the shares up (4 of 5 open positions would be refused); a
   resting sale is impossible under 5 shares (2 of 9 real fills).
Proposed to the owner (10.12), waiting: a shadow card, two rules registered before the data (sell when the real bid,
after the fee, gives >= +10% on cost; and +30%), with the pilot's budget replayed beside holding; nothing in real money.

## 1.542 (10.12.2026): the team's letters to the advisor travel in Neon's ZIP (the owner's ask, 10.12)
The owner: what the team knows or wants to say to the outside advisor is written to him, and he is glad to have the
advisor challenged. The letters live in `polybot/advisor/*.md` (the name starts with the date); "מידע מלא ניאון💠"
puts every one in the ZIP under `advisor/`, newest first, listed in its README. The first, 2026-12-10: what we found
ourselves (the fill models optimistic 3-5x, SOL's volatility, the 85% cap's one-order leak, the markets left after the
fixes, strategy 1's empty 48 h, paper never stopping) and questions A-E with his pass/fail numbers asked before the data.
His answers go in as a new letter, checked against the data with the team first.

## 1.541 (10.12.2026): the maker's shadow card "A + B" (the owner's yes to the team's proposals A and B with rules C)
In the lab only, never an order (control centre › 🔬 research, at the top; `?view=ab` on the research API):
- A = "oneside" (after a fill of ours only, only the filled side out 10 minutes; it was in the lab already);
- B = 45 minutes out of the market after a trade that moved the price half the band: two new lab ways, "stepjump"
  (today's "step" + B) and "onejump" (A + B);
- each against "step" on the same whole days and markets, at $100 a market (`_at_stake`), a fill worth its market's
  middle a day later (m1d).
Rules (set 10.12, before any data; `AB_*` in papertests.py), after 14 whole days from the first midnight after the
deploy, a way is GO only if all five hold:
1. the 10th percentile of a bootstrap of its mean daily net minus step's is > 0;
2. its daily net with the team's measured realism (reward x0.33, fill losses x2), at 6 markets, 10th percentile > 0;
3. its fills lose <= 1.0c a share a day on (with the x2);
4. its worst day (the same) >= -$45;
5. what it holds at the end, at 6 markets, <= $150.
A GO is only a proposal to the owner; real money changes by his explicit yes. None passing: NO, "step" stays.
Also: FairBot's two quotes of a market were sized on the same moment, so together they could pass the 85% cap by one
order (found by the 1.540 test, $517.8 > $510); a buy is now sized again as it is placed.
Proposal B's "cap a fill's size" is not tested: in the lab a fill's size grows with the quote, so a cap changes the
scale, not the loss a dollar; the jump rule is the part of B that can be measured.

## 1.540 (10.12.2026): FairBot's risk and pricing fixes (the owner's spec "FairBot Critical Risk & Pricing Fixes", 10.12)
Root causes, from the paper day of 10.12 (-$18.10, -3.02% on $600):
1. `net_exposure()` netted unfilled resting buys of the other direction against filled positions (a -$321.50 phantom
   short on BTC hid +$411.53 long), so the 15% cap never bound: $1,039 open on $600. Now the coin's cap counts the
   positions held and only the resting buys of the SAME direction (`pos_exposure`, `same_dir_resting`); and a capital cap:
   positions' cost + resting buys + a new buy <= 85% ($510), positions' cost <= 60% ($360; a paper fill is cut there, the
   buys cancelled at it).
2. `sigma()` read the smile at the spot, not the strike: no skew. Now `sigma(..., strike)`. One-touch barriers ("reach",
   "dip to": $694.59 of No on dips, -$13.67) off (`ALLOW_BARRIERS = False`; when on, never a taker in them). New buys
   only between 15c and 85c (was 3c-97c).
3. 208 resting quotes on 340 markets: maker buys now only in the top 12 markets (`MAX_QUOTED_MARKETS`, a field on the
   tab: the tightest Yes book, then the deepest); sales of what is held everywhere.
The paper started again at $600 (the old record kept under the mode "paper@1540"). Tests: 7 new. Strategy 1 untouched.

## 1.539 (10.12.2026): 🐸 Deribit, the trades still open, priced now (the owner's ask, 10.12)
"A simple card of the trades still open: how much we put in, when we entered, and above all whether it is in profit
or in loss, up to date when I open the tab." At the top of the tab: each open trade with the day and hour it was
bought, the coin/strike/side, what was paid, the price it was bought at, the price now (the book's middle on
Polymarket; the last traded price when the book is thin), what it is worth now, profit/loss in $ and %, what selling
now would bring, and when it is decided. The total in its header and in the strip's "open positions" tile. Read when
the tab is opened and every 15 s (at most every 10 s on the server: `Deribit.open_marks`, Gamma + CLOB books).
On 10.12 the 5 open trades were all in profit, +$3.96 together.

## 1.538 (10.12.2026): the control centre's "מידע מלא ניאון💠" (the owner's ask, 10.12)
A button in ⚡ quick actions downloads one ZIP for an outside advisor (`/api/neon/export`, `polybot/neon_export.py`;
read only, no key or address in it):
- README.md: what Neon is, why each strategy was entered, the rules, the timeline, how to read the files;
- summary.json: both tabs as the page has them, FairBot's results by coin, market kind, fill, way in and outcome;
- every table of both strategies (FairBot's orders: the last 7 days), the markets now, and the two source files.

## The maker trial "mm:step", the team's research (10.12.2026, read only; nothing changed)
Four researchers (economics, step-aside timing, scaling, chaos) on the real data, 25.11–10.12:
- As run, it loses. Reward paid $103.34; real fills -$154.24 (marked at the mid; only 1 of 100 settled); net -$50.90.
  Polymarket's wallet confirms it: -$55 since 01.12. Daily net -$3.1 on average, 95% interval -$13 to +$7.5.
- The losses are rare jumps that take the whole order. The 10 worst fills = -$240 to -$265 (2.5x all the reward).
  The 24 full fills = -$113; the 54 partial ones about $0. Markets with news (Anthropic, Israel, Nvidia/Jensen,
  Rubio) carry them.
- Reward fell from $11/day (04–05.12) to $2.75 (08–09.12): 64% fewer minutes in the book (positions $350 against the
  $400 cap, cash $85, the brain's pulls; uptime 0.29), not Polymarket paying less.
- The lab is optimistic: real reward is 0.33 of the lab's, and real fills lose 3–5x more a share (it gets the bad
  ones). The lab's +$65/day is not a forecast.
- Stepping aside: the trigger matters more than the length. After anyone's trade it costs ~24% of the reward and
  spares the milder fills. "oneside" (only the filled side, after our own fill, 10 minutes) is the lab's best, but
  not significant (t=0.41); 73 of the 78 real fills came after 10+ quiet minutes, so no cool would have stopped them.
  Quick flat exits lose more than holding (flat_exit: -1.7% to -1.9%).
- Scaling: reward and fill loss both grow about linearly with size; scaling doesn't change the sign. The real orders
  are min_size (~$44 a market), not $100. The guards are fixed dollars and would have to grow with any size.
- Verdict: don't scale; no real-money change without the owner's yes. Proposed for the owner (shadow cards first):
  "oneside" step-aside; a cap on a fill's size / pulling on jumps; fixed rules for a 14-day window with one frozen
  setup: wallet change > 0, the 90% lower bound of the daily net > 0, fills lose <= 1c a share at a day, worst day
  >= -$45, holdings <= $150; stop at -$90 (the card's own stop).

## 1.537 (10.12.2026): in paper, Neon's two strategies never stop (the owner's ask, 10.12)
The owner: "as long as we are not in real money, strategies 1+2 never stop and always enter trades".
- Strategy 2 (FairBot): in paper the day's -3% no longer trips the kill switch. The day is only counted
  (`paper_dd_days`, the chip "days it would have stopped in real money"). A stop it tripped by itself in paper is
  lifted (it had stopped at -3.24% on 10.12). The manual button still stops it. In Live the -3% kill is as before.
  The sizing rules (quarter-Kelly, 3%/8%, the coin's 15%) stay, so the paper keeps showing how Live would trade.
- Strategy 1 (the arb): nothing to change. In shadow its kill switch only blocks real orders; the scan and the
  recording of opportunities never stop. (Its auto-promotion to Live still needs a budget, which is $0.)

## 1.536 (10.12.2026): FairBot's spot from Binance's public market-data host
- On Fly, after 1.535: FairBot ran (paper, 365 markets, 276 quotes, feeds healthy, SOL on Deribit), but Binance's main
  host answers 451 to Fly's machine too, so the spot came from Coinbase while the markets resolve on Binance BTC/USDT.
  Now `data-api.binance.vision` (Binance's public market-data host) first, `api.binance.com` second, Coinbase last; a
  host that failed rests a minute. The feed's source shows on the tab ("Binance" / "Coinbase").

## 1.535 (10.12.2026): 💠 Neon › two strategies; strategy 2 = FairBot, fair-value trading, in PAPER (the owner's spec, 10.12)
The owner: "under Neon two tabs, strategy 1 (what we have) and strategy 2", strategy 2 = his spec "Polybot v1.508: FairBot"
("again without the team, build it exactly as written"); then "if we need this or anything else for the strategies to
work, do it; don't change anything, but understand what is needed to make it work".
- **Where:** tab 💠 Neon › "אסטרטגיה 2" (strategy 1, the arbitrage, is "אסטרטגיה 1"). Title "FairBot (שווי הוגן)".
  Files: `polybot/fairbot.py` (new, its own `fairbot.sqlite`), routes in `web.py`, its thread in `engine.py`, the UI.
  Not touched: atlas, mentor, ibkr, papertests, arb, aiscan (it imports helpers from papertests and arb read-only).
- **Routes:** GET `/api/fairbot/state`; POST `/api/fairbot/config` (bankroll_usd; mode live only with confirm);
  POST `/api/fairbot/kill` (engage at once; reset only with confirm); research read: `/api/research/live?view=fairbot`.
- **Feeds (every 5 s):** spot from Binance (the markets' resolution source), Coinbase when Binance can't be reached;
  volatility from Deribit's option books (the at-the-money volatility of the market's expiry), DVOL, then the 7-day
  realised volatility. The spot older than 15 s: that coin's quotes cancelled, no entry.
- **Markets:** BTC/ETH/SOL, 1-30 days, liquidity >= $1,000, four exact wordings only (above / less than / reach / dip to)
  with the description's Binance rule and the label's strike; measured 10.12: 355-365 markets.
- **Engine:** Mode A maker (post-only, FV -/+ 2.5c, inventory skew 2c, replaced at a 1.5c move, untouched under 1c);
  Mode B taker (ask under FV by 3.5c + fee: fill-and-kill, then a sale at FV + 0.5c); time stop 24 h; quarter-Kelly,
  3% a trade, 8% a market, 15% net a coin; the day's P&L (realised + unrealised at the mid) under -3%: kill + mail.
  Paper (the default) fills on the real books and the real prints (latency, the queue ahead). bankroll default $600.
- **One deviation, to make it work (measured on live data, 10.12):** the spec gave SOL the 7-day realised volatility
  (it took SOL to have no Deribit options). Realised 7-day was 123% (a crash week) against ~75-85% implied; on the
  first live tick 20 of 27 taker trades were SOL bought on that gap and the -3% day stop tripped within a minute.
  Deribit does list SOL options (the USDC book, 618 of them): SOL now reads them like BTC/ETH; realised stays the
  fallback. After it: mean |FV - mid| 1.0-1.4c, 11 taker trades on the first tick, the day -$1.32, no trip.
- **Open, for the owner before Live:**
  1. The taker buys "No" on "dip to" markets (the at-the-money volatility ignores the skew: the market prices a crash
     higher). Paper will show whether that pays.
  2. ~225-300 resting quotes in paper. In Live each one is a real order, placed and replaced one by one: the 5 s loop
     would take minutes. A cap on the markets quoted is needed before Live.
  3. Binance answers 451 from the build machine (US); from Fly (Stockholm) it should answer; Coinbase covers it.
- The header's red dots (Chainlink / Polymarket) and "last trade 10 days ago" are the old crypto rounds bot (real
  money locked since 1.505); neither Neon strategy uses those streams.
- Tests: FairBotTest (8): the formulas, the parser, anti-snipe and the stale feed, the net-delta cap, the -3% kill,
  paper fills without the trader, the volatility sources, the routes. Full suite: 897 passed.

## 1.534 (10.12.2026): 💠 Neon, the arbitrage with real money once ready; the NegRisk safety filter (the owner's ask, 10.12)
The owner: "Neon ... with real money, how much is mine to decide, a daily chart of profit or loss, a simple card of the trades
now open"; his spec "Arbitrage Live-Readiness" (tasks 1-3); "run arb.py 48 hours in the shadow; if readiness.ready, to live";
"no need to take it to the team, just build it". Then his NegRisk patch ("this too is a fix").
- A new tab 💠 Neon: a control card (the budget, the mode, the kill switch and its reset), a daily P&L chart, the open
  trades, the research progress (48 h, the readiness checks) and the recent trades. GET `/api/neon`, POST `/api/neon/set`
  (live, a reset, or a budget above 0: only with a confirmation in the dialog).
- arb.py: `execute` (live only: the least liquid leg first, FOK buys; a later leg refused: the bought ones are sold back
  at up to 5c under, an "unwind"), `arb_trades` and `arb_state` tables, `arb_readiness()` (48 h, at least 10 opportunities,
  survived_1s at least 35%, a positive average net edge), `/api/research/live?view=arb` carries mode, kill_switch,
  consecutive_unwinds, daily_realized_pnl, readiness and the last 20 trades.
- Constants: ARB_LIVE_MAX_USD = 15 a bundle (ARB_MAX_USD stays 25 for the shadow card), ARB_DAILY_CAP = 100,
  ARB_MAX_DAILY_LOSS = 10, ARB_MAX_UNWINDS = 2, READY_HOURS = 48, READY_MIN_OPPS = 10, READY_S1 = 0.35,
  MERGE_BACKOFF = (5, 15, 30) s. The budget starts at $0: nothing is bought until the owner sets it on the tab.
- The kill switch: 2 unwinds in a row or $10 lost in a day; kept in the DB across restarts, with a mail. Reset: the tab's
  "אפס את המתג" button (or POST `/api/neon/set` with reset and confirm).
- To live by itself: 48 h after Neon started, if readiness.ready, auto_live on and no kill: a mail (and a warning if the
  budget is still $0). The owner putting it back to the shadow by hand turns auto_live off.
- A limit of the SDK, not the spec's: a merge is only of a Yes+No pair of one market (polymarket-client 0.14 has no
  negative-risk convert), so the "no" and "mono" bundles can't be merged at once: they are held to the resolution and
  redeemed by the hourly sweep (`_final` on Gamma, then redeem). A failed merge: merge_due, retried by the sweep, a mail.
- The NegRisk filter (the owner's patch): a negRisk event makes a bundle only when `complete()`: not augmented, every
  outcome named (no placeholder like "Person C", "Option 2", "TBD", "Other", no negRiskOther), the names distinct, and one
  resolution rule for all (the descriptions the same but for the outcome's name). The Yes set is gone altogether (only an
  "Other" leg ever proved that the outcomes cover every result; the filter now refuses those events). The No set stays:
  it pays at least n-1 whatever wins. Measured on live Gamma, 10.12: of 134 negRisk events in the first 500, 19 pass;
  111 refused as augmented, 4 for differing rules.
- Since 04.12 the shadow has found 0 opportunities, so readiness will likely stay false: Neon then stays in the shadow.
- Tests: NeonTest (8), ArbShadowTest (+1: a placeholder / "Other" / augmented / mixed rules event is skipped though
  its Yes asks sum to 0.80). Full suite: 889 passed.

## 1.533 (10.12.2026): his messages at night, a research card in the SHADOW (the owner's yes, 10.12; never an order)
- **Why:** since 06.12.2026 Nasdaq and NYSE Arca trade 21:00-04:00 New York (23x5) and IBKR's "outside RTH" is said to
  reach it. The live path still queues his night messages for 04:00 (15 of his first 59 came at night, 10 of them entries;
  his 00:52 entry and 02:47 exit of 08.12 both ran at 04:00).
- **The team's review (09.12, 4 researchers with a chaos one):** a software stop / re-routing the stops at night is
  BLOCKED (on 2.4 years of GC/NQ nights the mean cost of waiting to 04:00 is ~0 on weeknights, 55-60% of nights that cross
  his stop distance come back by 04:00, a 0.62% trail would fire on 61-85% of nights; a double sale from re-routing; the
  23:45 gateway restart and IBKR's reset inside the night; our ib_async 2.1.0 / Gateway 10.50 can't send includeEarly).
  His explicit messages at night were the one candidate: this card, then a paper test, then the owner's yes.
- **What it does (`polybot/mentor_night.py`):** each message of his queued at night (enter / exit / reduce) is kept with
  its window (night 21:00-04:00 of a trading day / early 20:00-21:00 / none), IBKR's bid and ask of its ETF within 10
  minutes of it (or "only a last price" / "no night price" / "gateway away"), and, once the 04:00 order fills, the price a
  night order WOULD have paid (ask for a buy, bid for a sale) against what the 04:00 order DID pay, in % and $; for an
  entry, whether his stop (his underlying) was crossed before 04:00. Card 🌙 on the mentor's popup; `mentor_night` in
  the research export. It only reads IBKR's quote and the orders' records.
- **The verdict rule (set before its data):** on night-session messages the 04:00 order executed: ≥ 20 compared, over
  ≥ 14 days; IBKR's night bid / ask for ≥ 80% of the night messages (less: "no", IBKR gives us no night price); ≤ 25% of
  the night messages not executed at 04:00 (more: "look"); the night price better by ≥ +0.10% of the amount on average
  and ≥ 0 at the median: "go" = the owner is asked about a paper test of night orders. Never live by itself.
- **Open, from the same review:** a read-only check (10.12 08:50 UTC) whether our GTC outsideRth TRAIL LIMITs already
  act at night since 06.12 (if so the GLD 0.62% trail would fire on most nights: a card of its own); the TRAIL LIMIT's 1%
  offset is only ~0.33% of NQ on TQQQ (a gap at 04:00 triggers it without a fill in ~15% of night hits); ib_async's
  claim that IBKR requires Gateway 10.51+ in December 2026 (we run 10.50.1h; unconfirmed by IBKR).

## 1.532 (09.12.2026): two of tonight's messages read as he means (live parse)
- "זהב יש לסגור, מפרסם טריגר לכניסה לשורט": read as an exit of the gold SHORTS (none held: nothing sold, his long kept).
  Now a side word of an entry he announces (an entry's word between the exit verb and it in its clause, or in a clause
  of its own: כניסה, טריגר, מפרסם, נחפש, לימיט, נכנסים...) never binds to the exit: all of his gold out. The exit's own
  side ("את הלונג") and a header "זהב שורט:" still bind; only a kept side said ("הלונג נשאר") still not understood.
- "זהב יש לסגור חצי מהעסקה האחרונה": the parse and the order were of his last lot only (half of it sold), but the
  line said "סגירה של חצי מכל עסקה שלו". Now it says "מהעסקה האחרונה שלו" / "מהעסקה הראשונה" / "מ-N העסקאות ...", and
  "חצי מהאחרונה" is the last lot too.
- Which of his lots (the owner: "the system must count and know which of his orders he means"): a permanent battery,
  tests/mentor_lots_battery.json (MentorLotsBatteryTest), 112 phrasings of his in his style, each labelled with his exact
  lots against one book of his gold lots (last week's, yesterday's two (one on a trigger), this morning's add, one long
  never ours (off), one short never ours (skipped)). Each must match three ways: the live pick, the mirror book's, and
  our lots sold (only ours of the lots he named, never one of a lot he keeps). Before the fix 40 of the first 87 matched;
  after it 87 of 87, and 112 of 112 with a second round of 25 written after the fixes to test them blind (10 of those
  missed at first and were fixed); 116 with 4 more after the chaos review's count rule.
  - Read now: "את האחרונה" / "מהאחרונה", "את הראשונה (ששלחתי)", "הלונג הראשון", "2 האחרונות", "2 הלונגים האחרונים",
    numbers in words ("שתי העסקאות הראשונות", "בשתי"), "ההוספה" / "ההוספות" / "בהוספה" (his adds; was: his last lot),
    "העסקה האחרונה של אתמול". A stop moved names lots by the same rules as an exit ("סטופ לכניסה בעסקת הטריגר" was
    every lot's stop).
  - Before, several of these closed ALL his lots: "את האחרונה", "את הראשונה", "2 האחרונות", "הלפני אחרונה",
    "השנייה", "המקורית", "מהבוקר", "עסקה אחת", "שתי עסקאות".
  - Changed rules, never a guess: (1) "N עסקאות" with no first / last: his newest N when N or more of his are open
    (1.531's reading, kept after the chaos review: his real #39 "שורט זהב 2 עסקאות יש לסגור" with 3 shorts of his open
    closes his newest 2, as in 1.531); fewer than N open, or more open with a filter beside it (the trigger's,
    yesterday's, the adds, last week's, in profit / at a loss): not understood. (2) One lot named by a filter ("העסקה של
    אתמול", "ההוספה", "עסקת הטריגר"): only when exactly one fits, else not understood. (3) "אתמול" is his previous
    trading day only (was: any day before today, so last week's lots too). (4) His first / last N with fewer than N of
    his open: not understood.
  - Not understood (mailed only, nothing done): "הלפני אחרונה", "השנייה", "המקורית", "הקודמת", "הישנות", "של הבוקר",
    "של היום", "חוץ מ" / "מלבד" / "בלי" (a stop's too), "העסקאות הראשונות" with no number, his last and his first in
    one message, two different lots joined by "ואת", a leftover "אחרונה" / "ראשון" not of a time or a target, "זהב
    האחרונה החוצה".
  - The 46 real messages and the 60 synthetic ones still pass; the splitter's 127 chaos cases: 0 risk-adding.
- The inbox's log (detection only): every request to /api/atlas/mentor/inbox with the right key is kept in its own
  atlas_kv key `mentor_inbox_log` (`log`, the last 200): ts, the HTTP answer (200/400, 500 on a server error), what
  became of it (canary / duplicate / the signal's status), the author's first 40 characters, the text's first 60, the
  error's kind; the day's requests and failures counted (`day`). A request with a wrong key (401) or none set on the
  server (503) keeps nothing it carried (anyone can reach the URL, the chaos review): counted in memory (the day's
  count, its last time and code), written at most once a minute (`bad`). Its own lock, never the relay's (watch() in the
  mentor's loop), and never inside `mentor_relay` (written every minute). The key is never kept; if it shows up in a
  text it is cut out. On the page: the relay line on the mentor's card, "📥 בקשות לתיבה" (folded), the last 10 and
  the wrong-key count. In the research export: view=atlas_orders, `mentor_inbox_log`.

- **Open, the owner's call (09.12):** a live Zoom session of his is NOT transcribed (only his YouTube videos, 1.517-1.519). The owner: "לא צריך בינתיים".
## 1.531 (09.12.2026): the relay's heartbeat and canary (the owner's yes, 09.12; detection only, never trades)
- Why: his messages reach us only through the owner's phone (MacroDroid). On 09.12 they were missed twice (the phone
  offline 01:41-21:03; Discord open on the phone 21:17-21:46, so no notification) and the server never knew.
- Heartbeat: POST /api/atlas/mentor/heartbeat, the inbox's key (X-Mentor-Token or ?token=; 503 unset, 401 wrong), body
  {"battery", "last_discord", "note"} all optional, kept in atlas_kv `mentor_relay`. In the active hours, no beat for
  40 minutes (below): one urgent mail "📵 הממסר שותק" (his open positions, paste his messages in the page's box meanwhile); one
  "✅ הממסר חזר" when beats come back. Judged only after the phone's first beat ever, and 15 minutes after the server's
  start.
- Canary: with the Fly secret CANARY_WEBHOOK_URL (never printed or logged; unset: off, the page says "לא מוגדר"), every
  30 minutes in the active hours the server posts "🐤 בדיקת ממסר <id>" to the owner's own Discord server (username
  "Atlas canary"), in its own thread, 10 s timeout. Back through the inbox: recorded with its delay, never his message,
  never mailed or traded (whatever its author). Not back in 5 minutes: one urgent mail with the possible reasons; a
  second missed in a row with the phone beating: "🐤 הטלפון חי אבל דיסקורד לא מקפיץ התראות"; back: a "✅" mail. A
  webhook error: one note, never counted as missed, the next at its time.
- The chaos review of 1.531 (a dozing phone, beats stretched to 9-15+ minutes, mailed ~127 📵/✅ a day): any authenticated
  inbox POST (his message, any notification, the canary) is a beat too; silent means 40 minutes; a "✅" only for an
  outage that was mailed and lasted 30 minutes or more, and outside the active hours never alone (folded into the next
  relay mail); at most 6 relay mails a day (the count kept), then the page only and one note. A negative
  Content-Length is read as nothing (heartbeat and inbox).
- Settings (the mentor's settings popup): relay_watch_on (on), relay_from 07:00, relay_to 24:00 (Israel), Sunday to
  Friday (relay_sat: Saturday too, off). The relay's mails are urgent: at once, quiet hours and mails off or not.
- The page: a line on the mentor's card ("📱 ממסר: דופק לפני X דק' · 🐤 קנרית: חזרה לפני Y דק' (עיכוב Z שנ')", red when
  out); the research route's atlas_orders view exports `mentor_relay`.
- The owner's steps (open until done):
  1. A Discord server of his own, a channel, a webhook (Integrations → Webhooks → copy URL).
  2. The URL as the Fly secret CANARY_WEBHOOK_URL (never in chat).
  3. On the relay phone, that server's notifications: All messages.
  4. MacroDroid, a heartbeat macro: Regular Interval 5 min → HTTP POST to /api/atlas/mentor/heartbeat, the same header
     as the inbox macro, body {"battery": "[battery]"}.
  5. In the inbox macro, after the POST: Clear Notification (Discord).

## 1.530 (09.12.2026): the mentor, items B, C, D (the owner's yes, 09.12)
- B (live, real money; each only mailed, nothing done): an exit / a reduce with "?" or "האם"; naming both sides; with
  "חוץ מ" / "מלבד" / "בלי <instrument or lot>"; with a condition ("אם", "רק אם", "במידה", "במקרה ש", "ברגע ש", "בתנאי ש")
  and no price of it (his armed exits at a price, "XLAB מתחת 3.8 אסגור", stay as they were); "הייתי" + a close verb.
  His first-person past ("סגרתי", "מימשתי") is information only with "אתמול" / "שבוע שעבר"; his same-day quick lines
  ("IONQ יצאתי", "ביטקוין סגרתי") stay copied trades (the coordinator's confirmation). A line of instruments alone
  ("יש לסגור:\nזהב\nנסדק") counts them: two or more, not understood.
- B, after the chaos review of 1.530 (his real exits of 1.529 must still go): his words are read where they bind. A
  side kept ("הלונג נשאר", "ולחכות ללונג", "השוק הפך ללונג", "לונגים מחזיקים") is not closed: only the other side is
  ("זהב שורטים החוצה, לונגים מחזיקים": the shorts only; it closed all gold before). "גם לונג וגם שורט" / "שני הצדדים":
  all. Both sides bound to the verb, or only the kept side said: not understood. A condition / a question counts in the
  exit verb's own sentence only; "אם תרצו" (his permission) and "לא ברור אם" (his doubt) never. "שורט אחרון" is the last
  short. "אתמול" / "שבוע שעבר" of a lot ("מאתמול", "העסקה של אתמול", "משבוע שעבר") never makes his report information.
- C (SHADOW, never an order): the multi-instrument splitter (`mentor_multi.py`). For each message not understood that
  names two instruments or more, what it WOULD do is kept (atlas_kv `mentor_multi`), with the owner's label (✓ נכון /
  בטוח יותר / ⚠️ מוסיף סיכון) on the mentor tab's card. All or nothing per message: any red flag (an exclusion, his
  report or "הייתי" or "אתמול", a condition, a question, "מי שרוצה", an entry / add / flip, both sides, a side word not
  right before its instrument, one level or a lot count for a list, "גם" / "כנ"ל" after a reduce or a count, two
  actions on one instrument, an instrument with no words of its own, a negation beside one) and all of it is mailed.
  The chaos review's 56 cases and the designer's 71: 0 adding risk, 85 of 127 exactly as he means, the rest mailed.
  Its first case: tonight's "לונגים זהב נסדק החוצה. נמתין עם השאר" (would close both longs).
  - The verdict rule, set now, before its data: at least 20 such messages, over at least 14 days, all labelled by the
    owner and none labelled as adding risk: then the owner is asked whether to switch it on. Never by itself.
- D: each of his messages' mails says what was done ("מה נעשה"): per order the symbol, long / short, the shares, the
  fill (or the limit while it waits at IBKR), his stop and our trailing %, the target; armed: at what price of his
  and until when; nothing done: why. A message being done (go / running when it came) waits for its outcome, 90
  seconds at most. Not understood and the owner's decisions go at once, as before. One mail per message.
- D, the owner ("שזה יהיה מחובר", one mail per message): a message that opened or sold of a position (an entry, an add,
  an exit, a reduce) sends no mail of its own: its position mail carries it. The open mail had his full message
  (1.524); now his exit's / reduce's close mail has it too, with the side ("· חלקי" for a reduce). No position mail
  queued for it within 120 seconds (not filled yet, its mails off): his message's own mail goes, with "מה נעשה".
  Armed / skipped / queued / a stop moved: his message's one mail with "מה נעשה". Information: as it was.

## 1.529 (09.12.2026): his template with his own plan words enters (the owner's yes, 09.12, real money)
- His real message of 09.12 21:17 ("זהב שורט לימיט לכניסה ... לימיט 3748, STOP 3786, טייק פרופיט 3220 ... נממש
  בדרך") was read as not understood (1.527's B2, for "נממש"). Now, in a full template, his plan words in the future
  ("נממש", "נסגור", "נצמצם", "נקבע רווח") and his reports in the past ("מימשנו", "סגרתי", "סגרנו") are left out and the
  template enters; an order word ("יש לסגור", "סוגרים", "ממשים", "החוצה", "לצמצם") there still makes it not
  understood (mail only). That message now arms a sell limit at his 3748 (his gold basis), stop 3786, target 3220,
  never at the market (a replay test). B, C and D: 1.530, above.

## 1.528 (09.12.2026): a mentor message not understood is only mailed (the owner's yes, 09.12, real money)
- The owner: "כן, להסיר את הידוק הסטופ ורק לשלוח מייל". A message not understood (two instruments each with an
  action, a question, a template with an exit word, a stop level past the price or outside HIS_PCT) now does nothing:
  no stop is tightened, nothing opens or closes; the urgent "❓ לא הובן" mail goes at once with his full text, and it
  is kept in `mentor_unclear`. `_tighten` / `_tight_level` stay in the code, unused by the live path.
- Open: the relay (his Android phone) was offline from 09.12 01:41; the owner reconnected it at about 21:00. His
  messages of 09.12 never reached the system (no mails, no trades).
- Open idea, not built (the owner asked "can't it understand exactly?"): split a message naming two instruments into
  one action each. His 46 real messages have no such case; to be checked with a team before any build.

## 1.527 (09.12.2026): the mentor, in sync with what he says (the owner's rules of 09.12, real money; pushed 09.12)
- Stage 1, LIVE (only what takes risk away): one grammar of his words (`mentor.parse`, his 46 messages and the chaos
  review's 60 phrasings as tests). An exit / reduce / stop moved / cancel never opens (every verb form; "יש לצמצם חצי" /
  "לממש חצי" = half of each lot of his we hold, "להפחית לשליש" keeps a third; we hold none: nothing). His lots by his
  messages (each order carries his message's id): the last, the first N, N of them, the long / the short, the one that
  went in on a trigger, yesterday's, last week's, in profit / at a loss.
- His pending orders arm, never at the market: "טריגר לכניסה / N" (a long above, a short below), "לימיט למכירה / בהמתנה"
  (a long below, a short above), "מעל / פריצה", a zone, "בתיקון ל"; "עם סגירת נר" is an entry condition looked at only
  as its candle closes. They end at his trading day's end (17:00 New York, a weekday) or at his "לא נתפס".
- His gold is spot: his price = GC=F / (1 + 0.0064) (`mentor.CARRY`), fitted on his own 07-08.12 statements (3804 not
  caught at GC=F's 3826.3 high; 3784 filled; his 3804 stop untouched). GC=F was then the February 2027 contract
  (GCG27); Yahoo rolls it to April around late January and the carry about doubles: fit it again then. `carry_watch`
  says on the page when GC=F/GLD drifts 0.25% from its first measure. Records carry `basis: "his"`; older ones (GC=F's
  own price) are converted when read (`mentor.under0`). The other futures: no evidence, no carry.
- A target on the wrong side of his entry: in without a target. A cancel never closes a filled lot. An exit naming no
  instrument goes only when exactly one of his is open. Nothing waits for the owner any more (the caps skip, said; his
  stop too tight starts at 0.3% / the spread's room, too wide (>25%) trails at the setting's 5%; his points with no side
  are the loss side, only ever closer; a level past the price or outside 0.3-25% is not understood and tightens, never
  exits; his stop is never moved further than it was; oil's points are dollars). "באישור שלי" (mentor_auto off) still holds his entries for the owner; exits and stops go.
- Not understood (❓ לא הובן): never opens; with an exit / stop word on an instrument we hold, its trailing stops are
  tightened (`_tight_level`: in profit to the entry + the spread, else half the trailing stop's distance; never closer
  than the fund's 30-minute range / `FLOOR` / 2x the spread; the trailing amount set with it), never an exit; mailed at
  once (quiet hours or not) and listed (`mentor_unclear`). His trailing stop in words, a side misspelled, two instruments in one exit, a side
  corrected: not understood by design.
- Stock shorts enter as a long would ($6,000, his stop trailing, his target) when IBKR lends the stock (generic tick 236:
  above 2.5; 1.5-2.5 with 3x our shares to lend), never beside another book's order in it (one account nets them).
  Earnings: the repo has no calendar yet (`Mentor.earnings_soon` returns None, said on the record). Atlas never trades
  a symbol the mentor holds (`Atlas.mentor_holds`: its signals, the owner's buttons, the four (TQQQ / BITX: simulation
  only), the live lab).
- Stage 2, SHADOW (decides nothing live): `polybot/mentor_book.py`, his lots per instrument and side from his messages
  alone (seeded from the stored messages once), his pending fills and stops on his price; for each new message what the
  book WOULD do to our lots beside what the live path DID. Card in the mentor's popup ("📒 הספר שלו (צל)"), orphans (ours
  with no open lot of his) flagged. The rule, set now: after 30 trading messages live with 0 risk-adding disagreements
  (the book opens where the live path didn't, or keeps a lot it closed), ask the owner whether to switch it on.
- Replay (tests `Mentor1527Test`, `tests/mentor_replay.json`): all 46 read as labelled; live path and book agree on 39
  of 39 trading messages, 0 risk-adding; 28 (the BTC 49,850 limit) armed and expired, 42 (3804) armed and off at "לא
  נתפס", 45 a reduce with no new short. 60 phrasings: 0 risk-adding, 0 closes of a lot he keeps, 5 not understood.
- The chaos review of 1.527 (fixed before the push, each with a test in `Mentor1527ChaosTest`): an exit / stop naming
  a second instrument on another line (a line with the parser's own words of a trade, `_acts`; an instrument alone on
  its line with the next line's) is not understood (it sold TQQQ for "נסדק ממשיכים
  להחזיק / זהב יש לסגור"); his template with an exit's / a reduce's words is not understood (the safer of the two: an
  entry beside it would add a lot); "אם הסטופ נתפס" is information, "the stop hit" goes only for the lots he names
  (none named: information); his lots ours skipped count for "one instrument open"; "2 העסקאות" is never a level;
  his exit at his price ends at his day's end and never sells a lot that came after his message; the borrow check on
  its own request id (never the quote line's); "לא נתפס" only for the instrument he names; a 2x / 3x fund's tight stop
  starts at its floor; the book reads each message only after its order's thread is on its way, its exits
  pruned at his day's end. On the funds' real 5-minute bars (03-09.12):
  a stop 0.5% away was hit within the hour 81% (BITX) / 58% (TQQQ) of the time; at the new floor 26% / 15%.
- Not done: his hedge book (a long and a short of one fund at once) cannot be held in one account: the second side is
  skipped, said, as before. SSR, a short's borrow fee, earnings data: not checked.

## 1.526 (09.12.2026): the Deribit tab, real money only while it is on (the owner's ask, 09.12)
- With real money on: the strip's fourth tile is the real orders (not the paper's edge); the daily and monthly charts are
  real money's alone from `first_live`; "what happens" counts the signals since it went on. The research (paper tiles,
  the paper's daily chart, the signals, the cards) is one section at the very bottom, "🔬 המחקר (על הנייר, ברקע)".
  Display only. Off: the tab as before.

## The mentor sync project (09.12.2026, research done; built and pushed in 1.527, above)
- The owner, 09.12: "understand exactly what he says and do it at once, everything automatic", and NO paid model.
- Replay of his 46 messages (03.12-08.12; nothing earlier exists): 4 of 39 trading messages fully in sync, 23
  mismatches; today's parser still misreads 11 (triggers and his sell limit entered at market, "יש לצמצם/לממש חצי",
  "עסקה לונג אחרונה" and "N עסקאות" as full exits, "לוונג", "סיכון קטן" as a quarter, his stop correction as info).
  Reports: the session's scratchpad sync/reports/ (replay, design, chaos).
- The plan (free): a mirror book of his own lots, a grammar of his vocabulary, "an exit / reduce / stop never opens",
  every waiting path a fixed automatic choice, triggers and limits armed, stock shorts with a shortable check, a mail
  for a message the grammar doesn't know; go only when all 46 replay right.

## 1.525 (08.12.2026): the mentor's entry mail says long or short, and his full message (the owner's ask, 08.12)
- Subject "📉 GLD · שורט · כסף אמיתי" / "📈 TQQQ · לונג …", a side badge, "through GLD on GOLD" for a fund, and his
  message as he wrote it (from the mentor's stored messages, by the order's signal id; none found: nothing shown).
- A bug fixed with it: the mail queue dropped the trade's side, so a short's mail showed its stop and target amounts with
  the long's signs and "the stop rises with the price". Atlas's own entries keep their subject as before.

## 1.524 (08.12.2026): the maker, scale up or stop? The team's verdict and its rule (the owner's yes, 07.12)
- The owner, 07.12: "the rewards are tiny". Facts: our share of each pool is ~1-4% (others keep ~360x our min size in the
  band); 12.5 days paid $91.4, fills -$116.9 marked, net -$25.5. A team of four checked scaling and stopping (read only;
  reports in the session's scratchpad scale/reports/: rewards, fills, net, chaos). All four: **keep the pilot as is**.
  - Scaling: reward x1.9 / x4.4 / x7.9 at 2x / 5x / 10x the order, more markets add little (40 markets ~ x2), but the
    fill loss grows about with the size (x2 / x4.9 / x9.2: the deep sweeps are the toxic ones); a bad week at 10x is
    -$500 to -$2,000. The $-guards (step trips -$40/-$65, $40 a market, $400 held, PILOT_STOP) are tuned for $100 and
    must be rebuilt first. Never 5x/10x on this evidence.
  - Stopping: removes almost none of the daily risk (the ~$328 of held shares swing ~$25 a day, kept by the owner's
    word) and forgoes $7.5-10 a day of reward. Since step (04.12 18:43 UTC) the quoting itself made ~+$9.8 a day, on
    2.25 days and 29 small fills: too few.
  - Also found: cash ~$174 against the pilot's ~$600 (151 of 266 order attempts refused for balance, the chaos review's
    count, unverified); 83% of the held value resolves in 2027-28.
- Built, on the owner's "yes": the `pilot14` card (research section, measures real money, changes nothing; rule set
  beforehand, `PILOT_*` in papertests.py): from 08.12, Q = rewards paid + every real fill at its middle a day on. On
  23.12 (14 days and a day): SCALE (a 2x shadow first; real money only with his yes) if Q >= $84, no fill <= -$25 and
  paid/predicted >= 0.9; STOP (his yes) if Q <= -$14; else on to 28 days (decided 06.01): >= $168 SCALE, < $56 STOP, else
  KEEP. The step guard's second level is STOP at any time.
- A "quantum" theme (Cloudflare, elliptic curve, RSA, BQP, qubit, quantum): at most 2 markets of it, and the $120 theme
  cap counts it. On 08.12 the pick held 2 of it, so nothing left the pick.
- Nothing was sold; the owner wants the held shares kept for now.

## 1.523 (07.12.2026): the mentor's add cap at 10%; the maker's cards split (the owner's words, 07.12)
- The owner: "I trust my mentor with my eyes closed: make the cap 10%". `mentor_max_risk_pct` (his lots in one
  instrument together, the loss to the trailing stop, as % of net liq) is now 10%, set once on the stored settings
  (flag `mentor_cap_10`), allowed 0.05-10%. Its own field now: מסחר אמיתי → 🎓 האיתותים של המנטור → "תקרת סיכון לנכס".
  At $6k lots and a 5% trail a lot risks ~$300, so 10% (~$13k) practically never binds; the open-lots cap (MAX_LOTS)
  still holds.
- The maker's page: markets not in the 6 quoted now (`picked` false) are under their own heading "לא מציעים בהם עכשיו",
  labelled "💤 לא מציעים כאן" or "📦 מחזיקים מניות · לא מציעים כאן" instead of "ממתין לדקה הבאה". Display only.

## 1.522 (07.12.2026): the mentor, the owner's answers of 06.12 (real money)
- Every trade of his is `mentor_size` ($6,000, a field on the mentor's settings; "חצי" half of it). His "סיכון X%" no
  longer sizes it (shown only). The add cap (his lots in one fund together over 0.5% of the account) still waits for
  the owner: at ~$133k net liq, two $6k lots at a 5% trail go, a third waits (at TQQQ's ~7%, the second waits).
- S&P → SPXL, Dow → UDOW, Russell → TNA (3x), oil → USO (1x), long and short as the others (the team's mapping), live
  through SPY / DIA / IWM / USO. Oil's "points" wait for the owner (dollars or cents). A stock's short stays unsupported,
  and its "כניסה שורט" button is gone (it had no borrow or price check).
- His clear stop moves are automatic, at IBKR too: to his entry, or points with their side said right after them. A
  question, a "not", "מי שרוצה", an asset only assumed, points with no side, his "first N / last" that aren't all ours,
  a level already past the price: wait for the owner. IBKR's trailing stop moves only closer than where it may be now
  (the best price seen since the entry, at its percent: ib_async never refreshes a trail's stop), keeps its percent, and
  IBKR's answer is checked (`modify_checked`). Chaos review: 10 findings, fixed or listed here.
- The maker's cards "ממתין לדקה הבאה" were mostly markets we no longer quote in but hold shares of (14 of 23 on
  07.12 00:06 UTC, ~$137): relabelled and split in 1.523. Only 6 markets quote at a time (the pilot); widening it
  needs the team's review and the owner's yes.

## 1.520 (06.12.2026): the mentor by his exact signal; his stop, trailing (the owner's words, 06.12), real money
- His stop, in points, a price or now a percent ("סטופ 7%", "7 אחוז", "1,5%"; before, "7%" was read as a price of 7), is
  where IBKR's trailing stop starts (mapped to the ETF), and it trails at his distance. With no stop of his: 5% as before.
  A distance under 0.3% (or under twice the spread) or over 25% waits for the owner. The size is at the larger of his
  distance and 5%: never bigger than before; with his real ~2% stops a trade risks ~40% of the "סיכון X%" he names
  (a question for the owner).
- The watchdog no longer sells beside IBKR's stop at the same level (a double exit, the chaos review); it still acts on a
  stop of his moved closer by the owner's yes. A stop of his moved away (the owner's yes) leaves IBKR's at his first.
- The parser (bugs found in the review, none in his 27 real messages): his side only from his own word ("שורט", "לשורט",
  "ושורט"), never "מי שבשורט" / "כולם בשורט"; a side word not his own form ("השורט שלי") on an entry waits for the owner,
  never a default long; both sides: waits; "לונג ולא שורט" is long. Hebrew assets only as words ("נפטרתי" no oil, "דאון" /
  "וודאות" / "ודאו" no Dow); NAS100 / US100 → TQQQ, US30, S&P, M2K one name each; "נאסד״ק" with gershayim; "יעד 3%" no
  price of 3.
- Open, for the owner: stock shorts and the futures with no fund yet (S&P → SPXL, Dow → UDOW, Russell → TNA, oil → USO, the
  team's mapping, scratchpad fut/etf.md); his clear stop moves automatic instead of the mail's buttons; sizing at his
  distance.

## 1.514 (06.12.2026): the cash register with the browser's tab hidden (the owner: "even when I'm not on the tab")
- On every tab of the page the toast comes with the page's own look (2 s; 30 s in Atlas). With the browser's tab hidden
  the page doesn't look at all, so `drbHiddenLook` reads `/api/deribit/wins` every minute; the sound plays there, a
  silent browser notification if allowed, and the toast waits on the page until it is seen. A win missed is toasted on
  return; the sound only for one under 10 minutes old. A phone's browser in the background is asleep: nothing plays there.

## 1.513 (06.12.2026): Deribit's money in, a toast with a cash register (the owner switched the 🐸 pilot to real money, 06.12)
- Each real Deribit position settled at a profit: a toast anywhere on the page, the amount big, the total since it began
  (net, realised) small, with a cash register sound made in the browser (it follows the trades' 🔔 sound switch). State
  key `drb` (`Deribit.wins`: wins settled in the last 2 days, and the realised total).
- The Deribit tab warns when real money's own stop (the day's loss limit, a region block) is saved: `buy_token` refuses
  every buy then, whatever the pilot's switch. Unlike the maker, the pilot doesn't ignore a stop made before its switch;
  changing that is real money and waits for the owner.
- On 06.12 14:58 UTC: no real order yet (drb_live empty); the last signal was 12:51 UTC. About 4 signals a day.

## 1.512 (04.12.2026): the mentor as he says it, as fast as it can (the owner's answers, 04.12), real money
- Gold goes through GLD (was GDX, the miners); NASDAQ (his futures, long or short) through TQQQ (beta bounds 2.5-3.3).
  Gold's and NASDAQ's price now is the live fund at IBKR (GLD, QQQ) times the ratio to Yahoo's futures, measured every
  30 minutes (Yahoo's futures are ~10 minutes late). Triggers, his levels and his stop use the price of that second.
- His stop is honoured: the watchdog sells a trade when the price stays past his stop for 3 seconds (a proxy on the live
  underlying against his own level). IBKR's 5% trailing stop stays as the net and still sizes the trade.
- His stop moved ("יש לעדכן סטופ ל 10 נקודות מהכניסה", "סטופ לכניסה", "2 עסקאות ראשונות ... מעל מחיר הכניסה") is a
  kind of its own, "stop". It waits for the owner, then moves his_stop on the trades he names (all, the last, the first N).
  With points and no side said, the owner picks "toward the profit" / "toward the loss".
- Every message that waits has buttons in the mail: a signed link to /m/act, keyed from POLYBOT_PASSWORD, good for the
  signal's hour. It opens a page; only that page's button (a POST) acts. It goes at once, quiet hours or not, even when
  his messages' mails are off. An unclear message is never approved as a default long; the owner picks long or short.
- Messages not in his full template go by themselves (the owner). What still waits: a question mark, a negation before
  the side, cut off, a risk out of 0.05-0.5%, an unclear one, a stop moved, a cancel after the fill, the caps (3 open lots,
  0.5% together).
- No cap of new lots a day (the 4 a day is gone). Dedupe: the same text within 2 minutes; the relay's same id within a
  day (was the same text for 24 hours, which lost his second "יש לסגור").
- An exit reads IBKR first: an entry that filled is counted, and never more is sold than the account holds. In the session
  it stays at the market (a limit there could be left unfilled in a fast move and his exit lost: the chaos review).
- The chaos review's fixes too: his second "close the last trade" closes the one before; "להתמקד ב..." never exits the one
  he turns to; a moved stop is kept in the underlying's units; a live price 3% from Yahoo's own is not trusted; a
  mail's second button can't flip a decided signal.
- A trade "gone" from the account takes its P&L from its own exit order's fills (the day's average of every sale in the
  stock had written -93.59 for a loss of about -15).
- Each signal's result has `ms` (total, and to the IBKR lock).

## 1.511 (04.12.2026): Atlas's entry label and the pre-close shadow card (the owner's choice, 04.12; nothing is sent)
- Every Atlas strategy order's record has `entry_mode`: "opg", "next_stop", "next_limit", "intraday_stop",
  "intraday_limit" or "market".
- The pre-close shadow card (`Atlas.preclose_tick`, in its own thread): on a trading day at close - 12 minutes (15:48, or
  12:48 on an early close) today's forming bar from Yahoo (`equity.fetch_forming`) is taken as the day's, and the pullback
  / fib signals it gives are kept (atlas_kv `shadow_preclose`, with the price, its time and the volume so far); at close
  - 5 their price again (`p_late`, where a 15:55 entry would be); in the evening, beside the day's real signals (`final`
  true / false, the ones it missed added with `prov` false). The days it looked: `shadow_preclose_days`. Read through
  the research route, `view=atlas_orders`.
- Verdict rule, set beforehand (the team's): at 60 signals per strategy, build pre-close entries only if the paired mean
  (the 15:55 entry minus today's entry, the same signal) is ≥ +0.10R with the 90% bootstrap lower bound > 0, the flips are
  ≤ 10%, and PF ≥ 1.3. Else the card is closed. Any real-money entry from it would still need the owner's yes.

## 1.510 (04.12.2026): the mentor fix (the owner's yes, 04.12), real money
- Entries in the session go as a marketable limit, never a market order: IBKR refused a TRAIL LIMIT under a market
  parent (Error 328), and 3 gold entries were missed (03.12 14:25, 04.12 11:04 and 11:16 New York).
- "יש לסגור" (and "י ש לסגור") is an exit; "עסקה אחרונה יש לסגור" closes his last lot only; "ביטול שורט" cancels what
  of his entries isn't filled yet (a filled position waits for the owner's yes); "סוגר חצי" is half, never all.
- A stop moved ("יש לעדכן סטופ", "מחזיר סטופ לכניסה", ...) is never an entry: it waits for the owner as "מילים של הזזת
  סטופ" (13:21 on 04.12 had been sent as a full-size long).
- Each entry is a lot of its own; an add is a new lot within the caps (3 open, 4 new a day per instrument,
  mentor_max_risk_pct 0.5% together). Risk goes in by itself only on his full template (entry, STOP, risk 0.05-0.5%);
  the rest waits for the owner.
- Also on the record: the outside Atlas plan's shadow parts the owner chose (04.12): only the `entry_mode` label and the
  15:50 logger for pullback and fib (built in 1.511). The breakout card: no.

## 04.12.2026: the outside "Atlas v1.506" plan (pre-close + intraday entries): the team's verdict, NOT built
Four researchers on real data (code, pre-close, intraday on 59 days of Yahoo 5-minute bars, chaos); their files are in
the session's scratchpad atlas1506/.
- **The premise is wrong.** Atlas has sent almost no OPG orders since 12.11 (14 of 322, all breakout, out of live now).
  Only 3 of 322 were skipped for opening above the ceiling. Signal days gap no more than other days (+0.06-0.12%, about
  0.01-0.02R).
- **Pre-close (Task 1):** no edge. Paired (close entry minus next-day entry): pullback +0.004R, breakout +0.007, fib +0.019,
  gap +0.010, all inside the noise. The live gap: +0.18R a trade today against +0.08R at the close, because the next-day
  buy-stop is its edge. At 15:50, breakout's signal flips 64-67% and gap's 27-45% (68% of the day's volume is in). The last
  10 minutes move 0.19% (median), more than the whole overnight edge.
- **Intraday (Task 2):** no edge. Plan-spec breakout (cumulative RVOL ≥ 1.5): -0.20R, PF 0.61, no better than random timing;
  ORB above VWAP ~0 excess, PF 0.69, 16 a day; VWAP reclaim ~0 excess, 31 a day. The RVOL filter makes it worse
  (≥2: -0.50R). The gapped-past-ceiling group: 0.7 a day, ORB 1 win of 12. The same finding as burst_id: waiting for
  confirmation pays for the move already made. ORB is already in the live lab's shadow (V1-V8, all out).
- **Real-money risks found:** a 2-minute cancel after a part fill leaves Atlas's stop and target at the full size (the
  resize exists only for the mentor); `follow()` is shared with the live lab (each would cancel the other's lines);
  `quote()` has 40 lines; a restart at 15:50-15:56 loses the day; the plan's `atlas_preclose_on=True` default would
  change real money on deploy.
- **What could go in, shadow only, if the owner wants:** (1) a pre-close logger for pullback and fib (no orders). Verdict
  at 60 signals per strategy: build only if paired mean ≥ +0.10R with the 90% lower bound > 0, flips ≤ 10%, PF ≥ 1.3.
  (2) A PDH breakout confirmed by the bar's own volume (≥ 1.5× its time-of-day average), first 4 a day, Atlas's exits.
  Verdict at 100 shadow trades: keep only if mean ≥ +0.2R, PF ≥ 1.3, and ≥ +0.10R over random timing on the same days
  with the lower bound > 0. (3) An `entry_mode` label on Atlas's orders.
- **Found on the way (the mentor):** every in-session entry is refused by IBKR (Error 328: no TRAIL under a market
  parent): 3 gold entries missed (03.12 14:25, 04.12 11:04 and 11:16 New York); no position was left without a stop.
  "יש לסגור" is not read as an exit; "יש לעדכן סטופ" (13:21) was read as a full-size long and sent (refused only by the 328).
  The mentor fix waiting for the owner (scratchpad mentorfix/mentor.diff) covers all three; checked on today's messages.
  Add to it: "לעדכן/עדכון סטופ" marked as a stop move.

## 04.12.2026: the maker's second research round ("maker v3"; report in the session's scratchpad deep2/reports/FINAL.md)
- Where we quote is what loses: live "near" real quote fills since 1.12 about -$7 to -$12 a day against ~$5 paid.
- The one robust lever: near → step (half the band, stepping aside after trades): +7.2-7.8 per $1k-day paired by
  market, 4 of 4 days, holds with the best 5 markets/events out; reproduced by 3 teams. It cuts a loss, it doesn't make a
  profit: absolute about -$1 to +$1 a day at $196 free, +$1-3 at ~$450. "Positive every day" is not reachable at $550.
- **The owner said yes, 04.12 ("תעבור לחצי אזור"):** built in 1.508 (below). S0 (skip mids 0.30-0.70) and honest card
  numbers stay shadow / $0.

## 1.508 (04.12.2026): real money quotes at half the band (the owner's yes, 04.12)
- `BRAIN_LIVE_WAY = "step"` in `papertests.py`: the brain's real orders use the step way whatever its card says
  (half the band, stepping aside after trades). Set it to None to give the choice back to the card.
- Each side stays at least one tick behind the others' best (our own orders stripped); a side that would land past the
  band's edge is not placed (`step_behind`).
- A two-level stop (`_step_guard`, meta `step_guard`, counted from the switch: rewards paid + real fills marked at the mid):
  1. net ≤ -$40, or 2 fills worse than -$15 within 48 h → half the markets (event `step_trip1`);
  2. net ≤ -$65, or 2 more big fills after the first trip → no new buys, only sells (event `step_trip2`, a warning).
     It stays until the owner restarts it.
- Not built (the team's list, left for later): counting the resting order inside the $40 cap, ranking by step/min_size,
  and a verdict card on real fills against the lab's. Its rule, set now: KEEP if real/lab fill $ ≤ 1.15 with ≥ 8 fills;
  an early REVIEW if real fill $ is more than 2× the lab's at 3 days.

## 1.507 (04.12.2026): AI launches from the labs' own pages, in the shadow (`polybot/aiscan.py`, never trades)
- **The owner, 04.12:** an outside advisor's "free primary-source AI/tech scanner": alert, and measure the price's reaction.
- **The chaos review first** (real launches, minute prices): the GitHub/PyPI SDK releases came 37 min to 6.5 h AFTER the
  price's jump (Opus 09-22, Haiku 5.5, Fable 5.2, Astra 6.1, Carbon); entity + keyword matched 2,115 markets, so ~12 SDK
  patches a week would each have mailed dozens; the first leg of a launch's jump takes 1-2 min (from X), so a sighting is
  likely late. Changed before building:
  - signals only from the labs' own pages: OpenAI news RSS, DeepMind blog RSS, Google AI blog RSS, Anthropic /news, x.ai
    /news and Meta AI /blog (link diff), every 30 s with ETag/Last-Modified where offered. GitHub releases (5 repos) and
    PyPI (openai, anthropic, google-genai) every 10 min, a lagging record only: never a signal or a mail;
  - a signal = a model named for the first time, of a release market's family and version, parsed from the event's title
    ("Next Claude Opus (5.6+)", "GPT-7", "Gemini Helix"); 46 release events parsed on 04.12. "high" only with availability
    words (available, rolling out, API, now live); else "announcement", recorded, not mailed;
  - a mail ("[AI-SCAN] …", through the notifier) once per model, only if some matched market's Yes was under 0.90;
  - each signal: bid/ask/mid/spread at t0 on every market of the event, the price 30/10/5 min before (prices-history),
    the mid at +1/+5/+15/+60 min, the ask at +1 min, the minute the price first rose 5c (t_jump), the largest move, and the
    market's outcome once resolved. The first look of each source is the baseline: no signal.
  - `?view=aiscan`: the last 50 signals with their snapshots, the sources' health, the release markets, the card.
  - Not built: the Arena leaderboard (its markets resolve on arena.ai at a fixed time; a source to be checked first).
- **The card** (set 04.12, before its data; from 05.12, one launch = one sample): judged at 8 launches and 12 weeks,
  whichever is later. To the owner only if on ≥ 50% of launches the sighting came no later than the jump (or the ask a
  minute later was ≤ 0.85 on a Yes outcome) and the mean edge (outcome − ask at +1 min) ≥ 5c; dropped if the median
  sighting is > 2 min after the jump and the ask at +1 min ≥ 0.93 on ≥ 70%. Real money never follows by itself.

## 06.12.2026: the owner's idea, his YouTube videos' transcripts "learned" (team checked; nothing built)
- **The team (feasibility, value, chaos), on live data** (`?view=atlas_orders`, mentor: 28 messages, 03-06.12): 4-5
  video links, each inside a Discord post whose text already gives the gist. Messages a video would have helped parse:
  0 of 27. Atlas shares almost none of his instruments. From Fly, YouTube's captions are most likely blocked (datacenter
  IPs); the sanctioned ways are the Data API (to see a new video) and Gemini given the link (public videos only). Levels
  he points at on the chart are not in the audio; Hebrew captions garble numbers.
- **A live risk found by it:** 06.12 14:03 "סרטון ממוקד נטו על ביטקוין..." parsed as `unclear` BITX, and its mail
  carried "כניסה לונג / כניסה שורט" (expired unused). **1.516, the owner's yes (06.12):** a post naming a video or a live
  session (`mentor.VIDEO`: סרטון, לייב, זום, שידור חי, a YouTube / Zoom link) with no template, no action word, no
  trigger, size, stop, target or risk is `info` ("video": true). A trade, an exit or an entry word beside a video is
  read as before.
- **The verdict:** no transcript or summary ever reaches `parse` / `decide`, the side, the size or Atlas's rules. First a
  check without code (the owner opens 2-3 of the videos, "Show transcript": do Hebrew captions exist, are his numbers
  right, are his levels spoken). Only if it passes: an information card on the mentor tab (each item with its quote and
  time, numbers not in the transcript dropped, a level > 10% from the price marked suspect, expiry at its horizon or 5
  trading days). Its rule, set now: after 20 videos or 8 weeks, kept only if captions were had for ≥ 80% of his videos,
  ≥ 95% of the numbers shown are right in a hand check of 5, and the asset and side of his Discord entries were named in
  the video ≥ 15 points more often than by his last 3 days' entries. Not built if: captions missing for 2+ of the
  first videos, the fetch needs the owner's Google cookie or a paid proxy, or most levels are only drawn.

## 1.519 (06.12.2026): a mail with each of his videos read
- **The owner, 06.12:** "a mail with our summary of his videos, whichever way we use". Each video read (YouTube's
  captions, the owner's paste, or later another way) queues `mentor_video_mails`; `atlas_mail._tick_videos` sends it, one
  mail a video, after real money's quiet hours: the summary, each item with his level (suspect said), his words and a
  link to its minute, what was dropped as not his words, "information only".

## 1.518 (06.12.2026): the mentor's card is a title and a popup
- **The owner, 06.12:** "I don't want all the signals on the screen like this: the title and a button for the full
  details; a popup with all the signals, the status and the information". On the tab: the title, the last message's time,
  "🟡 N ממתינים להחלטה שלך" when any wait, and "📋 פתח פירוט מלא". The popup: the signals with their buttons, the paste
  box, the videos' card and the transcript paste box. Escape or ✕ closes it.
- **The first video from Fly (06.12, 16:09 UTC):** YouTube refused the server ("blocking requests from your IP"), as the
  team foresaw. The paste box works; the Gemini way waits for the owner's choice (and a team check).

## 1.517 (06.12.2026): his videos' plan on the mentor's tab, INFORMATION only (`polybot/mentor_video.py`)
- **The owner, 06.12:** checked his videos: YouTube has Hebrew automatic captions on each, his numbers in them right
  ("50,000", "1 ל-12", "2%"), some levels only pointed at ("לאזורים האלה"). "כן, תבנה את גרסה 1".
- **What it does:** a YouTube link in his message (`mentor.receive`, after the signal is saved, in a try) queues the
  video. Its own thread (`atlas-mentor-videos`, every minute) reads its Hebrew captions (youtube-transcript-api 1.2.5; at
  once, then 30 min and 2 h later, each with a 20 s timeout; refused 3 times: "blocked", and the owner pastes the
  transcript on the tab). One Claude reading a video (Opus 5.5, ~$0.05-0.30; its own cap, $1.5 a day, never Atlas
  research's budget; no tools, the transcript is data). The code keeps an item only with its quote (3-40 words) in the
  transcript word for word on word bounds, and its asset named in it or the lines around it; its time is that line's;
  its level only if that number is in the quote; a level > 10% from the price now marked "suspect"; an item ends at its
  horizon or 5 trading days. The link is taken in memory after the order's thread has started (the chaos review).
- **Never:** nothing of it reaches `parse` / `decide` / an order / Atlas (a test reads the module's code for any of it).
- **The card** (rules of 06.12 above): after 20 videos or 8 weeks: transcripts ≥ 80% of his own videos, the owner's
  ✓ / ✗ ≥ 95% right over ≥ 5 videos, his entries' asset and side named by a video ≥ 15 points more often than by his own
  entries. Made fair before any data (the chaos review): the same 3 days before the entry for both; a video only once
  read and before the entry; an asset a video names both ways is no hit; the verdict kept as it was when first due.
  Read: `?view=atlas_orders` → `mentor_videos`.
- **Open:** whether YouTube refuses Fly's address (the first video will say). If it does: the paste box, or Gemini
  reading the link (a key the owner would set as a Fly secret), the owner's choice.

## 1.506 (04.12.2026): structural arbitrage in the shadow (`polybot/arb.py`, no orders of any kind)
- **The owner, 04.12:** an outside advisor's "structural & logical arbitrage engine", shadow first; "after 48 hours, if
  opportunities survive one second with a net profit, real money".
- **The chaos review first** (live data, 16,726 events): A (sets) is the hourly scan's, polled faster; every Yes "set"
  over 1.5c was an augmented event's placeholders. B (deadlines): all 117 naive violations were phantoms ("through" runs
  the other way, endDate isn't the deadline, dates without a year, different rules); the one real one paid 0.6c. A 30 s
  poll sees mostly quotes that last because they aren't real, so "survived 1 s" alone would have said GO on 0.6c.
- **What it does:** every 30 min Gamma's events → structures: every No of a negative-risk event (payout n-1, converted at
  once), every Yes only with an "Other" leg in a non-augmented event, and deadline pairs (No earlier + Yes later) of the
  same "by <date, year>" question with the same rules, no "creation of this market" clause, the earlier ≥ 1 day away,
  no in-play delay, no resolution under way. Those within 3c of a profit by Gamma's prices are watched every 30 s on the
  real books ($25 a structure, halved while short of 1.5c net, fees rate×(p(1-p))^exponent, every leg ≥ 2× the size at
  its price); an opportunity (net ≥ 1.5c) is recorded once (`arb_opportunities`) and re-read at +1 s and +3 s.
  `?view=arb` in the research route: a day's opportunities, the mean net, the 1 s / 3 s survival, the card.
- **The card** (set 04.12, before its data; from 05.12 00:00 UTC, 28 days): GO needs ≥ 20 real ones (depth ok, ≥ $10,
  still ≥ 1.5c at 1 s AND 3 s) in ≥ 3 of 4 weeks, ≥ $50 a month at the $25 cap, ≥ 15% a year on the money locked, no
  event over 30% of the profit, then a person reads the best ten. The owner's 48-hour look is shown beside it, not judged.
  Real money (least liquid leg first, fill-and-kill, complete or unwind) is built only after a GO, with the owner's word.
- First run on live data (04.12): 2,308 structures (478 No sets, 16 Yes sets, 1,814 deadline pairs), 32 watched, best
  real-book net 0.6c: no opportunity.
- **The owner's 48-hour look (read 06.12, live `?view=arb`):** 0 opportunities, 0 survived 1 s, 0 real. The best real-book
  net by day: 0.8c (04.12, 603 polls), 0.41c (05.12, 2,710), -0.01c (06.12, 1,721); all under the 1.5c bar. The advisor's
  condition for real money is not met; real money stays off and the card keeps collecting to its 28 days.

## 1.505 (04.12.2026): an outside advisor's maker plan, as the team's check left it
- **The owner, 04.12:** sent an outside advisor's six-task plan for the maker ("I want you to implement them"). Each task
  was checked against the code and the live data by a forensic reviewer and a chaos reviewer before building.
- **Built:**
  - **Crypto real money locked in the code** (`LiveTrader.LOCKED`, advisor's T6): whatever the settings say, the crypto
    rounds trade no real money and the page can't switch them on (a stale settings tab, an old export or a missing setting
    could have). The proof tests ride the crypto rounds and stop with it. Owner's own sales of held shares still work.
  - **Reconciliation with the account's list of open orders** every 5 min (advisor's T3, narrowed): an order the maker
    placed (`live_placed`) and no longer follows is cancelled (`orphan_cancelled`); orders we didn't place (crypto,
    the owner's by hand) are never touched; an order we follow that two lists 10 min apart lack leaves our books after its
    fills are read (`ghost_dropped`, via reconcile). A list that didn't come concludes nothing.
  - **The canary's event** now carries the side, price and the book's best bid/ask (to judge the canary later).
- **Not built, by the data:**
  - T1 own-order stripping: exists (`strip_own`); the canary's self-trigger (708 of 3.12's 715 pulls, ~$2.75) was the
    selldown sale and was fixed in 1.501. 90 s cooldown: not supported (0 ± $1.5/day).
  - T2 diff-based quoting: no reward loss from churn (paid/predicted 0.86 in high-churn market-days vs 0.78); a 2c rule
    would leave orders at the best or off the band.
  - T4 25-30% of the band: the worst lab bucket (-1.40c/share a day on, 1,442 fills); hard filters contradicted (under-14-
    days markets did better) or cut most paid reward; $60 cap loosens the $40. Pool ≥ $20 + band ≥ 3.5c: shadow candidate.
  - T5 skew (+$0.15/day, CI incl. 0), time exits (cost the spread, buy nothing), adverse-fill blacklist (flags 119 of 140
    markets, loses out of sample on every half-band way).
- **Waiting for the owner:** the live way from "near" to half the band (step, later own + no 0.30-0.70 mids), with the
  guards the chaos reviewer set (never at the others' best; $40 cap; kill at real NET1D ≤ -$20 since the switch, fallback
  OFF; 7-day review). The order cut loose on 29.11 (0x1a82d6b5…) is now cancelled by the reconciliation if it still rests.

## 1.504 (04.12.2026): the 🐸 Deribit tab, the ladder's real-money pilot (built OFF; the owner switches it on)
- **The owner, 04.12:** "let's check the Deribit edge in depth, with real money too; a new tab, Deribit with a frog", with
  summary tiles, a control bar, a daily and a monthly chart, info cards and research cards. And: "I don't want to give up
  the market maker; we must make it earn daily; keep researching". So the panel's "stop the maker" (kill line crossed:
  wallet $554, -$51 since 1.12) is **declined by the owner**; a second research round on the maker's levers is running.
- **The pilot** (`polybot/deribit.py`; the panel's verified design D5):
  - each new ladder signal, while on: a FAK buy at the signal's price only, min(stake, the book's depth at that price);
  - budget = realised losses + open cost ≤ BUDGET: the most it can lose, and the free cash it needs. Realised losses
    reaching it switch it off by itself. At most PER_EXPIRY in one coin and expiry. Cash checked before each buy;
  - defaults $5 a signal, $30 budget, $15 a coin×expiry (the owner sets them on the bar; on needs his confirmation);
  - won positions redeemed to cash every 15 min (`live.redeem`, SDK `redeem_positions`); its record (`drb_live`) is apart
    from the maker's, and the maker's kill line is not its.
  - The ladder winner's old uncapped live path is closed: `winner_set("ladder", live=True)` refuses.
- **Research cards** (rules set 04.12, judged only on signals from 05.12 00:00 UTC; verdict at 28 days and 40 settled,
  extended once to 56, then DROP): clustered edge (mean ≥ +3¢, CR1 t ≥ 2.0 by coin×expiry and by expiry date, the lower);
  both sides (Yes and No each ≥ 0, each ≥ 25%); fillable (a 10 s re-read of the book: ≥ 50% still buyable, those ≥ +3¢);
  depth (≥ +3¢ a dollar at min($20, depth)); real vs paper (after 40 orders: fill rate ≥ 50%, filled not worse than
  missed by more than 3¢).
- **Data:** `ld_signals`, `ld_days`, `drb_live`, `drb_recheck` are in the research route.

## 04.12.2026: the two-week review (50 agents; report in the session's scratchpad deep/reports/FINAL.md)
- About 77-80% of the "almost $100" was the crypto short-round bot (-$79 from 25.11; real trading stopped 28.11, switch
  still on). The maker: rewards ~$61 vs fills marked a day on ~-$84..-97: about zero EV, decided by a few sweep fills.
- Tabs: the maker lab's best way ≈ break-even after haircuts; arbitrage dead (1.4% APR); the Deribit ladder the only
  plausible edge, unproven (clustered t ~1.4-2.0).
- Waiting for the owner: lock crypto real money off; stop the arbitrage scan. (Stopping the maker: declined.)

## 1.501 (03.12.2026): the owner's "yes to all, burst_id to a shadow card"
- **Maker:**
  - The canary skips a selldown sale joined at the best price (a `join` flag on the order).
  - An order "out" (cancel unconfirmed) earns nothing in `_live_score`. After GHOST_AFTER (6 h), one the account's
    own open orders no longer list (`order_open`, asked every GHOST_ASK) is dropped: event `ghost_dropped`, its key
    freed for the sale.
- **Atlas:**
  - A limit entry is sized, stopped and targeted from its limit (was the ceiling).
  - An unfilled entry's "why" comes from its session's bar: the trigger reached but the stock jumped past the limit
    ("קפצה מעל התקרה"), the trigger reached and not filled, or the limit touched and not filled. The last is carried
    like any unfilled limit.
  - The page's actions are unchanged.
- **burst_id, a shadow card:** out of real money (live lane "out", the simulation's lane "on"). Its entries still
  waiting at IBKR are cancelled once (`_burst_cancel`); trades already in keep their stops.
  - Verdict rule, set now: at 60 simulation trades of burst_id (from 04.12). Back to real money only if the mean
    ≥ +0.3R a trade and PF ≥ 1.3 there, and the owner says so. Else it stays out.
- **Pullback at close − 0.25 ATR, a shadow card:** every evening's pullback signals (whatever the simulation had room
  for) are kept in atlas_kv `shadow_pb`, with the live limit and the card's. Read through the research route,
  `view=atlas_orders`.
  - Verdict rule, set now: at 40 signals and 4 weeks (~07.01.2027), on the real bars. Fill rate (needs 0.1% through
    the price) and the return a signal (5 sessions, the signal's stop) at 0.5 and at 0.25.
  - Real money moves to 0.25 only if the fill rate at 0.25 is ≥ 50%, its return a signal is no worse than 0.5's by
    more than 0.1%, and the owner confirms.
  - Pullback's real-money lane is paused since 24.11: the fixes above matter once it is back.
- **Waiting for the owner:** IBKR's history for order ids 382, 398, 410, 449, 456 (shares Atlas may not know of?).
  On Polymarket, the open orders from 28-29.11.

## 03.12.2026: the panel on two problems (the panel's findings)
- **Maker, rewards ≈ $0 on 3.12:**
  - At SELLDOWN_START the selldown's sale (joined at the best price) set off the canary in all 6 NVIDIA markets:
    598 pulls, the sale rested ~10 s in every 11 minutes.
  - Proposed fix, reviewer "approve with changes": a `join` flag on the order; the canary skips it. Diff in the
    session's scratchpad team4/canary_join.diff.
  - Also 5 ghost orders ("out", cancel never confirmed since 28-29.11) in 0x117f9132, 0xbed0e64f, 0x4b2ebbf7,
    0x0a9dca54, 0xb3486593. They make phantom "predicted" rewards, caused the demotions, and block the unload sale's key.
  - Proposed fix: `_live_score` skips `out`; a ghost absent from the account's open orders after N hours is dropped.
  - The book is full ($406 ≥ $400).
- **Atlas, "99% of entries don't fill":**
  - It is burst_id: 203 sent, 6 filled. Its trigger is close+4%, the price never got there (196/203); not an
    execution problem.
  - All three researchers: a lower trigger or entering at the open has no edge (backtest: per-trade = random
    baseline; last 6 months negative). Fill rate is the wrong target.
  - burst_id was left out of live on 23.11 (LIVE_TWO) and turned on from the page the same day.
  - Orders are now ~$4,000 each, $79–97k notional a night.
  - **Real bugs:**
    - (D) live caps the stop from the ceiling, not the limit: 17-18 of 33 pullback orders had stop ≥ limit, fills
      sold at once, target below entry;
    - (A) 5 pullback limits the bars say filled (IBKR ids 382, 398, 410, 449, 456) are recorded "not filled":
      check IBKR's history;
    - a triggered stop-limit that gapped past its limit is labelled "didn't reach the entry price";
    - holiday cancel and BRK-B, both fixed 27.11.
  - Pullback was c−1.0 ATR to 16.11, c−0.5 from 17.11. The backtest fills ~50% at c−0.5. c−0.25 ATR (~65%) is a
    shadow-card candidate after bug D.

## The mentor's relay phone (03.12.2026, 1.498)
- A Galaxy A52s with Discord + MacroDroid: "Notification Received" (Discord) → HTTP POST to
  `/api/atlas/mentor/inbox`, header `X-Mentor-Token` (Fly secret `MENTOR_INBOX_TOKEN`), query `author` = the
  notification's title, body = the notification's text (text/plain). The test on 03.12 reached Atlas (19:16).
- 1.498: a notification whose title is the server / channel and whose text starts "Raz Gamliel: ..." is his (the name
  is cut from the text). Messages not his are kept and shown greyed, folded, under the mentor's table ("הודעות שסוננו").
- **Open:** Raz's messages without @everyone don't push to mobile in a large server. Options to check: a ping role from
  Raz, following an announcement channel, a desktop relay. The PC's open Discord tab suppresses the phone's push
  (a separate Discord account for the phone, or close the tab). Keep the mentor on "באישור שלי" for the first days.

## The mentor's new rules (1.493, with the review's fixes in 1.496; the owner's rules of 01.12.2026, real money)
- **Built and tested, committed, not pushed yet.** It changes how real money trades the mentor's signals, by the
  owner's own rules. Before it trades live, a round on the paper account (or the mentor on "באישור שלי") is advised.
- **1.496, the independent review's fixes (verdict "approve with fixes"):**
  - The stop is a TRAIL LIMIT (5%, its limit max(5c, 1% of the price) past the stop, outsideRth, GTC). The stop and
    the target are in one OCA group of type 2. IBKR's warning 2109 (outsideRth ignored) refuses an extended-hours entry
    and is alerted on a leg.
  - An exit outside the session joins that OCA group, so the stop stays on the shares until the exit fills. Unfilled
    after 5 minutes, the exit is cancelled and the record comes back (what filled is closed apart). Each exit's answer
    from IBKR is checked.
  - The watchdog (`Mentor.guard`): price past the stop by more than the limit offset for 2 minutes while IBKR still
    holds the position → a marketable exit and an alert.
  - An entry cancelled after a partial fill before the open: its stop is resized, or placed again if IBKR dropped it.
  - The queue: no fresh price at 4:00 → retried every minute for an hour. Arrival prices recorded (`ref`); a queued
    entry is let go if the price moved > 3% since his message, an armed one if it gapped > 3% past his level.
    A queued signal expires after 72 h. A signal "running" for over 10 minutes is marked error and alerted.
  - **The re-review (approves deploying with the mentor "באישור שלי"):** a partly filled entry that ended by any hand
    (IBKR's 20:00 included) gets its stop; a stop placed again is always in the record's OCA group; outside the session
    the target is cancelled before the exit, so only the stop shares the group with it; an exit IBKR forgot is decided
    by its executions after a day; a part's exit cancelled by its order's stop raises no alarm; a queued entry with no
    price from its arrival waits the retry hour, then is let go ("אין מחיר מההודעה").
  - **A message with no symbol (the owner, 01.12.2026):** an entry he posts without a symbol never takes the one
    from his last message. It waits ("אין סימבול בהודעה: מחכה לתיקון שלו") and can only be skipped. His correction
    with a symbol and the same numbers (within 30 minutes) goes as usual and marks the earlier one "superseded".
    Exits and reductions still take his last symbol, and the note names it. The risk is read without a % sign
    ("סיכון 0.25 מהתיק"), with the labels and their numbers on separate lines.
  - Positions read fresh from IBKR before an entry. Yahoo is read on the mentor's own thread (`Mentor.loop`) and
    before the IBKR lock, never under it. On an early-close day the mentor's evening ends at 17:00.
- **Through an ETF:** gold → GDX (GC=F), bitcoin → BITX (BTC-USD), ethereum → ETHU (ETH-USD), silver → AGQ (SI=F),
  long or short (a short sells the ETF itself). Other futures (the indices, oil) and stock shorts still wait for him.
  - His levels are the underlying's. A trigger watches the underlying's price (Yahoo, every 15 s while armed, also in
    the pre-market and after the close). His target, and his stop for display, are mapped to the ETF:
    `etf_now × exp(beta × ln(level / underlying_now))`. Points count from the underlying's price at the entry.
  - beta = the OLS slope of 60 days of daily log returns, measured once a day (`mentor_beta`). Bounds: the 2x funds
    1.5–2.5, GDX 0.8–3.0. Fallback when Yahoo has nothing: BITX/ETHU/AGQ 2.0, GDX 1.5.
- **The stop:** always IBKR's own trailing stop, `mentor_trail_pct` = 5%, active outside the regular hours too. His
  stop is recorded and shown, for information only. One exception: if his stop is already past the price, the trade
  is skipped. "Risk X% of the account" → qty = net_liq × X% / (price × 5%), at most $50k / price.
- **Sessions (New York, holidays and early closes included):**
  - 9:30 to the close: market orders.
  - 4:00–9:30 and the close to 20:00: a marketable limit (ask × 1.005 / bid × 0.995, else the last price) with
    outsideRth. Unfilled after 5 minutes, it is cancelled and said.
  - The night, weekends and holidays: "queued", sent automatically when the pre-market opens (see 1.496 above).
- **Exits:** "close"/"reduce" on a short buys back. Outside the session the exit is a limit in the bracket's OCA group.
- **The page:** the mentor's table shows shorts, its entries waiting (at IBKR, armed, queued, waiting for his yes), the
  progress bar mirrored for a short, and the stop drag keeps the trailing stop (a new trailingPercent).
- **To watch:** the first BITX/ETHU/AGQ short (shortability, borrow fee, margin); on paper, that an exit placed later
  in the bracket's OCA group (type 2) really takes the shares off the stop, and how the TRAIL LIMIT behaves before the
  open; Yahoo's futures prices (GC=F, SI=F) are some minutes late.

## Polybot 2 (the panel's strategy of 30.11; the owner: "yes to all, start selling on 3.12, no separate budget")
- **Thesis:** rewards ≈ fill losses is the equilibrium, so any edge is market selection.
  - Damage is limited by size and breadth, not by prediction.
  - Inventory must turn over in about a day.
- **Expectations:** net −$1 to +$3 a day, median about +$1. About a 50% chance it stays near 0. The owner
  was told plainly.
- **Live in 1.490:**
  - No new markets in politics or at prices 0.40–0.60 (`BRAIN_NEW_FILTERS`).
  - Orders at the reward's minimum size (`BRAIN_MIN_ORDERS`).
  - Per-market limit $40 (`BRAIN_MKT_CAP`).
  - The selldown from 3.12 00:00 UTC (`SELLDOWN_*`): while more than $250 is held, the NVIDIA theme's
    holdings rest a maker sale of everything held at the best opposite price (`_brain_sell_want`
    `join=True`, no pair cap). The unload pass keeps running for them under the cap.
  - Targets: under $350 by about 5.12, and about $250 by about 9.12.
- **The three shadow cards, built in 1.491 (shadow only, no push button: `RS_SHADOW_ONLY`):**
  - Window 3.12 → 13.12 (`POLY2_START`, 10 whole days), extended to 17.12 if the sample is short, then DEFAULT-HOLD.
  - Metric: reward × 1.25 − lab fills marked a day on (`m1d`; younger ones at the middle now), at a real order's
    size, per $1k-day quoted.
  - **SELECT** (`_sel_pick`, `_sel_view`): every 5 min a shadow pick of as many markets as the live maker's, by
    R − C (R: the pool × our min-size order's share at the lab's near prices; C: near fills a day over the last
    3 days × p(1−p) × a bucket multiplier from near fills' day-on markouts, category × price band × trades/day,
    shrunk toward all). Hard filters: no politics/none, 10–40c or 60–90c, min size ≤ 100, band ≥ 3.5c,
    ≤ 100 trades a day, no sport/weather/crypto price, not mentions, not the last 3 days; C ≤ 0.8 R; 2 a theme,
    a theme ≤ 40% of R. Measured on lab near (reward and fills tagged at the fill) in the shadow's markets vs the
    live pick's. PUSH: ahead on the mean and on 70% of days, 90% market-clustered bootstrap lower bound > 0, both
    halves, no theme > 40%; needs 60 fills a day old over 3 themes.
  - **SKEW** (lab way `skew`, `skew_quote`): near, with the adding side a tick further per $15 held (real $),
    the reducing side alone past $40 or when the adding side's fills a day × a fill's cost > 2/3 of R (none
    outside 10–90c). PUSH: net ≥ near's, inventory-days per reward $ down 20%, both halves; HOLD if it loses
    25% of near's reward with no gain in net.
  - **GUARD** (`_guard_sides`): theme_jump, nvda, catalyst, pol_deadline, ornn_stale, and a sweep through 2
    price levels or a 5c move of the middle flags that side and its theme for 10 min. 3× / 10% / reward lost
    < half the loss avoided → PUSH; < 1.5× or > 15% → HOLD; 15 flagged fills. Note: near already steps aside
    10 min after any trade in a market, so the sweep rule adds mostly through the theme.
  - fill_rank is superseded by SELECT. own/oneside/calm are dropped.
- **The owner's metric** (on the brain card since 1.491, `_net1d`): 7-day NET1D = rewards paid − real fills
  marked at the middle a day on (`live_marks`, kept from 1.491; older fills at the next day turn's mark; younger
  than a day at the middle now, counted apart). Beside it: inventory $, median days to flat (FIFO by market,
  from 1.12) and the portfolio change since its first reading from 1.12 (kept from the first reading after
  the deploy, so the mark's date is shown).
- **Kill criteria:**
  - Portfolio more than $40 below its 1.12 mark → exits only, and the owner is told.
  - Inventory over $300 for 48 h, or any theme over $150 → exits only.
  - 14-day NET1D < 0 after 21 days live, with SELECT not ahead → wind down.
  - The final decision by about 7.1.

## flat_exit (1.489, shadow only): the owner's "never stuck"
- **The panel's answer:** a rewards maker can't be flat all the time. The realistic target is inventory
  of about $150–250, with most of it closed within about a day.
- **The card:** each lab "near" fill from 1.12 is sold in the shadow, as a maker at the best price on the
  other side, 6 h (E6) or 24 h (E24) after the fill. The order is re-joined every 10 min and only fills
  past the queue; an optimistic count is kept beside it. It is compared with HOLD.
- **The rule:** after 7 days (up to 14), with 40 fills at least a day old over 5 days and 2 themes:
  - PUSH if the arm's P&L ≥ HOLD − 1% of the money bought, the median time to flat is ≤ 24 h, 90% are
    flat within 72 h, and both halves of the window agree;
  - HOLD if P&L < HOLD − 2.5%.
- **If it is pushed,** with the owner's yes, the live package is:
  - a stepped maker sale;
  - smaller orders (min_size);
  - a total cap of $250 and a per-market limit counted in shares;
  - the unload pass always on, selling at cost + 1c or better.
- **Research round of 30.11** (practitioners, literature, our data):
  - Rewards ≈ fill losses is the textbook equilibrium. Any surplus comes only from market selection
    (toxicity per reward dollar, competition).
  - Practitioners exclude thin, trending price-level markets like ours.
  - Proposed shadow cards: a per-market net(δ) optimiser, a sweep guard, GLFT skew with the 1/3 rule,
    queue keeping, and a toxicity score.

## IB Gateway login (30.11, 1.485–1.486)
- **The owner wants** a smooth reconnect using only what exists, with no new user. He is fine approving
  in the IBKR app.
- **The gateway's log** (workflow "IB Gateway logs", read only) shows the problem. While the gateway was
  up but logged out (the owner's app had taken the session), RECONNECTACCOUNT answered "Main window
  already found" and did nothing: no login and no approval request, for hours.
- **1.486 was a mistake.** IBC's RESTART on a logged-out gateway hangs on "Waiting for config dialog"
  and then reports "RESTART already in progress"; it never logs in.
- **1.487, the mechanism:** only a cold start of the gateway's machine logs it in again, with one
  approval in the app.
  - The watch workflow (`ibgw-watch.yml`, twice an hour, trading days 08–21 UTC) now cold-starts the
    machine when /gwz says "refused" for 20 min or more, as well as when it is "unreachable" for 10 min.
  - In live mode, Atlas sends no automatic commands while the gateway is "refused", so it never cuts
    off a pending approval.
  - The owner's button is unchanged.
- **1.488 DEPLOYED 06.12.2026 19:30 UTC** (the owner's yes, run 47691795444): the volume `ibgw_settings` created (arn,
  1 GB), the machine replaced (847795f2237578), one IB Key approval by the owner, logged in 19:33 UTC, /gwz up 19:34.
  Not yet seen: the ".> Settings volume" line and "cold restarted at" (`ibgw-logs.yml` prints only the last 60 lines,
  from 19:32; its artifact has them all, but this session's network can't download it). The real proof: the next
  daily auto restart (23:45 New York) and the PAUSE test come back with no approval. The PAUSE test waits for the
  owner's go-ahead. It went out by hand on **Sunday 6.12** (planned for 20:00 Israel), when the owner could approve once. To deploy: run "Deploy IB Gateway"
  (`ibgw-deploy.yml`) with `workflow_dispatch`, ref `claude/quirky-clarke-s5rno5`. The changes:
  - A Fly volume `ibgw_settings` mounted at `/home/ibgateway/tws_settings` (`TWS_SETTINGS_PATH`). The
    deploy workflow creates it, and flyctl replaces the machine on the first deploy with `[mounts]`.
  - `start.sh` chowns the volume with the image's passwordless sudo. On a Fly stop (SIGINT,
    `kill_timeout` 120 s) while logged in, it sends IBC `PAUSE`, so the autorestart file is kept and
    the next start needs no approval. When logged out, it stops as before.
  - `TWS_COLD_RESTART=13:00` and `TZ=America/New_York`: one full login a week, Sunday 13:00 New York.
  - The image is pinned to 10.50.1h by digest. Push-triggered gateway deploys are skipped during NYSE
    hours. The watch restarts with `--time 120`.
  - After the deploy:
    - Run `ibgw-logs.yml` and expect the "Settings volume" line and "cold restarted at".
    - Then, outside hours and with the owner ready, run `flyctl machine restart --time 120` and expect
      "IBC is paused", then "autorestart file found", with no push.
    - Rollback: revert the 4 files and deploy with `--yes`.
  - Risks (the panel's chaos review): the volume ties the machine to one host, and `PAUSE` is untested
    here; the worst case is a cold login.

## The drop of 29.11 (diagnosed with the live data and the panel)
- The day's −$37.86 was +$4.45 of rewards, −$26.96 of marks on shares held from the day before and
  −$15.34 of the day's fills at mid. Only −$4.50 was realised (the owner's sale by hand). Since the
  start (25.11): rewards $44.7, open marks −$49.4, net −$4.7.
- The rewards fell near zero 11:20–19:30 UTC: a fill took the holdings past the $400 cap (to
  ~$550), so no new market could enter and only sales of held shares were quoted, many of them
  in markets outside the pick with no sale at all. The panel found no bug and no reason for an
  emergency action. It rejected pausing the bot and selling by hand "to stop the bleeding".
- The owner holds "US x Iran Effective Ceasefire by November 30?" (No ×105) to its end on 30.11.
- The lab's "near" (live) lost against "step" over the first 1.86 days, 80% of it in two markets.
  The panel said not to switch before its 7 days (5.12).
- The owner asked for the idea cards to show each idea's own net and its base's, not only the
  difference ("only the cheap side" read as a gain while its own net was negative). This is offered
  as a display change and still waits on his yes.

## Decided 29.11 (the owner's yes)
- **1.477, the unload pass** (`_brain_unload`): while the holdings cap is on, markets held past $5
  outside the pick each rest a maker sale of the shares held, never a buy. The largest first, at
  most 10. Not in a market's last 3 days. Its markets are kept apart from the minute's quote and
  pauses. The panel reviewed the code and its fixes are in. It went live at 20:58 UTC with 8+
  markets resting sales. Its fills (cash back, P&L against cost) are on the brain card.
  - By design: the pair cap keeps a sale above cost only while that stays inside the reward band.
    Past it, a sale can realise a loss, e.g. about −$6.7 in Ornn December >$6.50.
  - Once holdings fall under $350 the cap turns off and the pass stops.
- **1.477, the research card "cap_rest"** (shadow, its own 3 days from 29.11 ~21:00 UTC, verdict
  about 2.12 21:00 UTC). The cap counts the resting buys too, only the side that adds to a
  market's unpaired holding.
  - PUSH if the entries it would have blocked earned less in reward (at the paid ratio) than
    their fills lost at mid.
  - It needs 4 episodes, 24 h, 2 days and 2 fills, otherwise DEFAULT-HOLD.
  - On more than half the time, HOLD.

## 30.11: the lab's fill model fixed, and the Ornn backtest
- **The lab's fill model was fixed in 1.482.** A taker's sweep reaches several levels; its prints
  arrive tenths of a second apart, after the match.
  - The lab used to step aside at the first print and so missed real fills: 4 of the 7 it missed.
  - Now each way's order, as it stood when a sweep began, fills against the whole sweep (1 s, same
    side), as one fill row.
  - A print through our price now fills everything left on that side.
  - `BRAIN_FILL_X` went from 2.75 to 1. The old factor fitted "step" (×2.8) but not "near" (×1.1).
- **The near-vs-step comparison restarted at BRAIN_FILL_T0 = 1.12 00:00 UTC.** The rule is unchanged;
  the verdict is due about 8.12, not 5.12. The old window's two scorings disagreed in sign.
- **Not modelled:** a fill one tick better than our price that the feed never shows (2 of 7), and our
  place in the queue (1 of 7). A queue-priority research card is still open.
- **The scheduled variants check:**
  - own, oneside and calm trail step; drop them.
  - Ranking markets by net doesn't persist (Spearman of fill cost ≈ 0). fill_rank on 6.12 is likely HOLD.
  - Markets with 100–300 trades a day hold 39% of near's fill loss on 7% of its time. Not yet checked
    by the team.
- **Ornn backtest: no proven edge.** The panel's report is in
  `scratchpad/team_ornn` (that is, `/tmp/claude-0/-home-user/fb01250a-070f-5874-a6f4-253132bffa91/scratchpad/team_ornn/`).
  - 8 resolved events. Brier: model 0.077 against market 0.081, but the market wins late in the month.
  - Trading the model gives t < 1.5, and the sign flips with the model.
  - Only about 20% of a publication jump drifts in during the 12 h after it.
  - Informed traders move before the public data, which comes to us about a day late.
  - The model's gaps on the current markets amount to one bet that GPU prices won't fall.
  - Built in 1.483 after the owner's yes, all shadow only:
    - **ornn_drift:** every 2 minutes between 04:30 and 06:30 UTC, a fair-value move of 10c or more
      on a new index day starts a shadow buy on the move's side at the ask, sold at the bid 12 h later.
      PUSH needs 40 trades over 15 days and 3 GPUs, a mean of +1c or better, t ≥ 2 over the days, and
      both halves positive.
    - **ornn_stale:** for 12 h after such a move, the lab's quotes on the side left behind are flagged.
      Decided after 7 days with 10 flagged fills, using the 3× / 1.5× rule.
    - **ornn_brier:** December model vs market Brier at 12:00 UTC on 1, 8, 15 and 22.12, by GPU, decided
      on 10.1.2027. The model must win on 3 of 4 GPUs and in total.
  - No fair-value skew on the maker.
  - **Ornn's paid data: the team says DON'T BUY.**
    - Premium is $1,000 a month and covers daily data only. Hourly data comes only with "Full", at a
      custom price.
    - Even with perfect knowledge, our size could make about $35–106 a month at most.
    - Polling the latest hourly value to rebuild the series may breach Ornn's "harvest" clause.
    - A free 72-hour trial exists, on request, and only the owner can ask for it. Set a research rule
      first: hourly values must predict the next daily value's change with a correlation of at least
      0.8 by 12:00 ET, and the market must lag them by at least 2 hours.
    - Pages are saved in `/tmp/claude-0/-home-user/fb01250a-070f-5874-a6f4-253132bffa91/scratchpad/ornn_web/`.
  - H100 and A100 are now logged too (1.482).

## The second research card (1.480–1.481; the owner said "yes to all" on 29.11)
The owner's goal is to "become the professionals, the ones who know something before everyone", using
public information only. Everything runs in the shadow from 30.11 01:00 UTC. None of these cards has a
push button: a guard that is proven goes live only after its live part is built with the owner's yes.
- **ornn_fv:** the fair value of the Ornn markets.
  - It uses the public daily index on data.ornn.com, the same index the markets resolve on. The index
    is read every 30 minutes into `ornn_index`.
  - The model: the month's days already published, plus the remaining days as block-bootstrapped paths
    of the last 60 days' daily changes, with the drift removed (1.481). Without the drift fix it carried
    the quarter's rise forward and was 20–30c too high.
  - Checked on 29.11: H200 December is within about 5c of the market. B200 is about 10c above it.
  - Guard: flag the lab's quotes 3c or more on the wrong side of the fair value. Takes: shadow $20 buys
    where the fair value is 6c or more past the opposite price.
  - Rules: 14 days and 30 fills. PUSH at 3× the share of fill losses, flagged minutes under 15%.
    Takes need 40 takes, 10 days, 2 GPUs, a mean of +2c and t ≥ 2, and the Brier score is checked when
    December resolves.
- **nvda_fv:** a lognormal fair value for the "Nvidia market cap below $X T" market, using
  `NVDA_SHARES` = 24.3B.
- **theme_jump:** a jump flags the theme's other markets for 10 minutes.
- **pol_deadline:** a politics market in its last 14 days is flagged.
- **Rules for nvda_fv, theme_jump and pol_deadline:** 7 days and 10 flagged lab fills, with the nvda
  card's 3× / 1.5× rule. The verdicts are due on 7.12. ornn_fv's is due on 14.12.
- **unload_pass:** checked on 2.12 21:00 UTC. KEEP if there were 3 sales and the holdings went under
  $350; otherwise ESCALATE to a shadow test of selling at the best ask after a day held.
- **Catalyst calendar:** the Ornn publication window, 04–06 UTC daily. When each index day is first seen
  is logged, to confirm that window.
- **Data:** `fv_log` holds the fair values every 10 minutes. `ornn_index` and `fv_log` are both in the
  research data endpoint.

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
