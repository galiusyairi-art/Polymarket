"""The research zone's paper tests (the owner, 17.11.2026: "build both, A and B"; then "both: tabs, a progress bar, a
status, and a button that makes the strategy").

The research round "many small profitable trades" left two ideas worth a forward test, and both are recorded here
for four weeks on live public data, with no order ever sent:

A, the maker ("עושה שוק"): a $1,000 two-sided quote, half the reward band from the middle, on every slow
  Polymarket market that pays a liquidity reward, chosen by fixed rules (MM_* below, the research's §4). Every
  minute the books are read; a real trade print through our price fills us (queue ahead of us counted), and each
  fill is marked 1, 10 and 60 minutes later and at the market's resolution. The rewards are Polymarket's scoring
  rule on the books we saw, and the maker rebate on fills. The research's own two-hour run: about zero, with
  fills that took days of rewards each (research_notes/הרבה עסקאות קטנות ומרוויחות/polymarket_anchored_market_making.md).

B, the ladder ("ביטקוין מעל X"): Polymarket's daily "Bitcoin/Ethereum above $X" strikes against the probability
  Deribit's option smile gives the same event. When the price one could really buy at (the offer, or the bid's
  other side for No) is LADDER_GAP or more away from Deribit's, a paper position is taken on Deribit's side, once per
  strike, held to settlement, the taker fee paid. The research's backtest on hourly prices: +6.8c a contract; a
  live check the same day found such gaps rare. This decides which.

A runs four ways of quoting side by side on the same books and prints (MM_VARIANTS): halfway out in the band (the
research's), at its far edge, stepping aside for ten minutes after any trade in the market, and both. C (1.356)
scans every set on Polymarket for a sure profit (arb_candidate, walk_set).

Each has its own go rules, judged after DAYS days from its own start: "investigating" until then, then "found" or
"not found". A research found becomes, by the owner's click, a winner ("המנצחת"): the same rule, frozen, in the
simulation with its own record from then; and with real money when he switches it (the trader's real orders). Its own database file, so
nothing here writes to the trading data; its own threads, started by the engine in production only.

The real trial ("ניסוי אמת"; the owner, 23.11.2026, of the maker that steps aside, six days in and +30% a month on
paper: "how can we build and test it, if it really is as written there"). The paper's profit is its reward estimate
(our score over the book's, times the pool) and nothing had ever set that beside what Polymarket pays. A maker
research still investigating can be made a trial by his click: the same rule with a small quote (PILOT_STAKE) in the
few markets where the paper earned the most reward (PILOT_MARKETS), real orders only when he switches it on, as for
a winner. Each minute its orders rested is scored the paper's way on the real book (our own orders taken out of the
others': live_share), and beside it stand Polymarket's own numbers: the share it says we hold (every SHARE_EVERY)
and what it paid for each day (every PAID_EVERY). A loss past PILOT_STOP of the money quoted ends it by itself.
"""

import asyncio
import contextlib
import gc
import datetime as dt
import collections
import json
import logging
import math
import os
import random
import re
import sqlite3
import threading
import time
import urllib.request

log = logging.getLogger("polybot.papertests")

GAMMA = "https://gamma-api.polymarket.com"
CLOB = "https://clob.polymarket.com"
DERIBIT = "https://www.deribit.com/api/v2/public"
WS_URL = "wss://ws-subscriptions-clob.polymarket.com/ws/market"

DAYS = 28  # the test's length: four weeks
WEEK = 7 * 86400

# --- A: the maker ---
MM_EVERY = 60  # seconds between book reads (the scoring samples about once a minute)
MM_MIN_RATE = 20.0  # a market's reward pool, $ a day, at least
MM_MIN_DAYS = 7.0  # its end date at least this far out when it joins
MM_PULL = 86400  # no quote in a market's last day before its end date
MM_MOVE = 0.01  # no quote in a minute after the middle moved this much since the last read
MM_MAX = 200  # markets followed at most (the largest pools first; 150 till 1.462, the pools gone to zero kept in them)
MM_CAPITAL = 1000.0  # the quote's money in each market: balanced Yes and No bids
MM_EXPOSURE = 250.0  # one side's net holding in a market, $, beyond which only the side that reduces it is quoted
MM_UNIVERSE_EVERY = 3600  # (a day till 1.462: Polymarket reprices hundreds of pools a day, and Canada's fell from 37 to 2 in ten minutes)
MM_ZERO_DROP = 86400  # a followed market whose pool stayed at zero this long is let go, its place for a new pool
MM_GAP = 180  # a read later than this after the one before: the minutes between aren't counted
MARKS = (("m1", 60), ("m10", 600), ("m60", 3600))
# the ways of quoting, side by side: (key, how far out in the band, seconds stepped aside after a trade, name)
MM_VARIANTS = (("mid", 0.5, 0, "באמצע הטווח"), ("far", 0.9, 0, "בקצה הרחוק"),
               ("step", 0.5, 600, "זז הצידה 10 דק' אחרי עסקה"), ("farstep", 0.9, 600, "קצה רחוק וזז הצידה"),
               ("own", 0.5, 600, "זז הצידה רק אחרי מילוי שלנו"), ("oneside", 0.5, 600, "רק הצד שמולא זז הצידה"),
               ("calm", 0.5, 600, "זז אחרי מילוי שלנו וחוזר כשהמחיר נרגע"),
               ("safe", 0.9, 0, "בטוחה: רחוק מהמחיר, נועלת כל מילוי"),
               ("near", 0.0, 600, "צמוד: שורה אחת מאחורי הראשונים"), ("fam", 0.0, 600, "צמוד, ובורח גם כשזז שוק אח"),
               ("cheap", 0.0, 600, "צמוד, רק על הצד הזול"), ("wait45", 0.0, 600, "צמוד, ו-45 דק' בצד אחרי קפיצה"),
               ("skew", 0.0, 600, "צמוד, ומרחיק את הצד שמוסיף למלאי"),
               ("stepjump", 0.5, 600, "זז אחרי עסקה, ו-45 דק' בחוץ אחרי קפיצה"),
               ("onejump", 0.5, 600, "רק הצד שמולא זז, ו-45 דק' בחוץ אחרי קפיצה"))  # (1.491: SKEW, see POLY2_START; not of NEAR_WAYS, whose
#  start sets the brain's comparison's)
# The three after them (the owner, 26.11.2026, of the real "step" after its first days: "there is something here, and I
# think it can be made more precise and improved ... you have my approval to do what you see fit to start"). Three
# independent reviews found that "step" steps aside after any trade in the market, anyone's, not only after a fill of
# ours: in the busy markets it is out of the book much of the day, which is reward lost (its counted reward ran at about
# half of what the book alone would pay). Whether that also spares it fills is the question, so each of these is the
# same quote, halfway out in the band, stepping aside only after a fill of its own:
#   own: both sides out for the cool's seconds;
#   oneside: only the side that was filled out for them, the other side quoting on (one side alone still earns a third
#     of the score between 10c and 90c);
#   calm: both sides out until the middle has stood still for MM_CALM reads in a row, the cool at most.
# The lab only: a real trial of one of them needs its live side built first (winner_set refuses it).
MM_AFTER = {"own": "both", "oneside": "side", "calm": "calm", "onejump": "side"}
MM_CALM = 2
# The brain's four ways in the lab (1.462, see BRAIN_TESTS): each quotes one tick behind the best price (quote_near), the
# first as it is, the others with one more of what the research found.
NEAR_WAYS = ("near", "fam", "cheap", "wait45")

# The safe way (the owner, 27.11.2026: "we are filling up with fills, nothing protects us from it ... I don't mind losing
# more [of the reward]: I am not after losing less but after making this strategy as safe as possible"). A fill held to
# its market's end can lose all that was paid for it: what makes it safe is not holding fills to the end. So:
#   far from the middle (SAFE_FRAC of the band): fewer fills, a smaller reward;
#   every fill locked: once Yes is bought, only No is bid, at a price that makes the pair cost under $1 by SAFE_MARGIN
#     (Yes + No pay $1 at the end whatever happens), and nothing new in that market till the pair is whole; the mirror
#     for No;
#   calm markets only: SAFE_DAYS_LEFT days or more to the end, no sports, at most SAFE_MAX_PRINTS trades in a day;
#   at most SAFE_MAX_OPEN markets unlocked at a time, and SAFE_DAY_FILLS fills a day; past them, only the locks.
# In the lab beside the others; real money by the owner's button once the lab shows it safer (safe_proof).
SAFE_FRAC = 0.9
SAFE_MARGIN = 0.01
SAFE_DAYS_LEFT = 7
SAFE_MAX_PRINTS = 40  # (a floor: the calmer SAFE_CALM_SHARE of the markets followed are calm too, however busy)
SAFE_CALM_SHARE = 0.6
SAFE_MAX_OPEN = 3
SAFE_DAY_FILLS = 6
SAFE_PROOF_DAYS = 5

# "Improve the one that runs" (the owner, 27.11.2026: "a card in the control centre with a button: push and improve the
# existing strategy; a click improves it by what we found ... call it 'improving the existing one'"). The click is his,
# on real money: the live maker keeps its money, markets and switch, and quotes on, improved:
#   the way of stepping aside: the best of "step" and the three that step aside after their own fill only, by their net
#     in the lab over the same days (reward + what the fills are worth + rebates), once IMPROVE_MIN_DAYS of them; till
#     then "step" as it is;
#   the markets: by their net over the last PILOT_RANK_DAYS in the lab ("step"'s fills and reward there), not by the
#     reward alone, and one whose net there is below zero is let go;
#   a market whose real fills lost IMPROVE_BAD_FILLS times in the last IMPROVE_BAD_HOURS hours rests that long;
#   no quote in a market's last IMPROVE_PULL_DAYS days (MM_PULL is one): the end brings the news.
# A second click brings it back as it was.
IMPROVE_WAYS = ("step", "own", "oneside", "calm")
IMPROVE_MIN_DAYS = 2.0
IMPROVE_PULL_DAYS = 3
IMPROVE_BAD_FILLS = 2
IMPROVE_BAD_HOURS = 24
IMPROVE_WIN_SHARE = 0.55
IMPROVE_JUDGE_HOURS = 48

# The shadow card "A + B" (the owner's "yes", 10.12.2026, to the team's research of the real maker trial "step": its
# reward $103 against fills -$154 in 15 days; the losses a few full fills in jumps, and the step aside after anyone's
# trade costing ~24% of the reward while sparing the milder fills). In the lab only, never an order:
#   A = "oneside": after a fill of ours only, only the side filled out for 10 minutes (it was in the lab already);
#   B = out of the market for 45 minutes after a trade that moved the price half the band (BRAIN_JUMP, BRAIN_WAIT):
#       "stepjump" = the real "step" + B; "onejump" = A + B;
# each against "step", on the same whole days and markets, at a real quote's money (_at_stake), every fill worth its
# market's middle a day later (m1d; younger: the middle now). The rules (set 10.12.2026, before any of their data; the
# team's month-end rules made for the lab): after AB_DAYS whole days a way is GO only if all five hold:
#   1. better than "step": the 10th percentile of a bootstrap of the mean daily (way - step) is over 0;
#   2. earns in reality: its daily net with the team's measured realism (the real reward was AB_REWARD_REAL of the lab's,
#      the real fills lost AB_FILL_REAL times the lab's a share), at AB_MARKETS markets: its bootstrap 10th percentile > 0;
#   3. its fills lose at most AB_MAX_LOSS_CENTS a share a day on (with the realism);
#   4. its worst day (the same) no worse than AB_WORST_DAY;
#   5. what it holds at the end, at AB_MARKETS markets, at most AB_MAX_HELD.
# A GO is a proposal to the owner, nothing more: real money changes only by his explicit yes. None passing: NO.
AB_JUMP_WAYS = ("stepjump", "onejump")
AB_WAYS = ("step", "oneside", "stepjump", "onejump")
AB_DAYS = 14
AB_REWARD_REAL = 0.33
AB_FILL_REAL = 2.0
AB_MARKETS = 6
AB_MAX_LOSS_CENTS = 1.0
AB_WORST_DAY = -45.0
AB_MAX_HELD = 150.0
AB_BOOT = 2000
LIVE_MM_MARKETS = 10  # a live maker winner quotes the largest pools only
LIVE_REJ_REST = 600  # seconds an order Polymarket refused isn't sent again (no money for it, say: not a refusal a minute)
# A refusal that is the moment's, not the order's (the owner, 27.11.2026: Polymarket's outage of 15:07-15:21 UTC refused
# every order with "trading is disabled", "order manager not ready", "internal server error", and each market then waited
# its ten minutes, out of the book and earning nothing, "that mustn't happen"; so does a post-only order the price moved
# across): tried again after a minute.
LIVE_REJ_BRIEF = 60
LIVE_REJ_PASSING = ("trading is disabled", "not ready", "internal server error", "please retry", "crosses", "cloudflare", "timed out",
                    "timeout", "service unavailable", "too many requests", "rate limit")
# (1.468: the codes 502/503/504 as whole numbers only. Till then "502" was found inside the amounts of a refusal for want of
#  money, "balance: 81601311, order amount: 83502900": 136 of the 147 such refusals of 28.11.2026 were taken for passing ones
#  and the order was sent again every minute or two, not after its ten minutes)
LIVE_REJ_CODES = re.compile(r"(?<!\d)50[234](?!\d)")


def _passing(err):
    """A refusal that is the moment's (Polymarket busy or down), sent again after a minute; never one for want of money."""
    e = str(err or "").lower()
    if "balance" in e or "allowance" in e:
        return False
    return any(w in e for w in LIVE_REJ_PASSING) or bool(LIVE_REJ_CODES.search(e))
# A market is ranked by what Polymarket really pays us there a day, once MM_PAID_MINUTES of our orders' minutes are in to
# judge by (the lab's reward for the others). 1.457 let a market go when Polymarket paid under 40% of our own count, and
# so let go Canada's unemployment, the market that paid the most ($1.95 a day, our count's error being ours): the reward
# fell from about $1 an hour to $0.17 (the export of 27.11.2026, 20:35; the owner: "fix both").
MM_PAID_MINUTES = 600
# Never in the book for nothing (the owner, 27.11.2026: "I never want rewards to stop while the fills go on"): an order
# that rests and earns no reward (under the market's least size after a partial fill, out of the reward's band, one side
# alone where the price is under 10c or over 90c) can still be filled. A market whose orders earned nothing for
# MM_ZERO_MINUTES minutes in a row is taken out of the book for MM_ZERO_PAUSE seconds.
MM_ZERO_MINUTES = 2
MM_ZERO_PAUSE = 1800
PILOT_STAKE = 100.0  # a real trial's quote in each market, $
PILOT_MARKETS = 5  # the markets it quotes in: those where the paper's way earned the most reward in PILOT_RANK_DAYS
PILOT_RANK_DAYS = 3
PILOT_STOP = 0.15  # of the money quoted (the quote times the markets): the real loss (fills, less rewards paid) that ends it
PILOT_DAYS = 7  # the days it is judged on
PILOT_RATIO = 0.7  # paid of predicted, at least, for the paper's rewards to be called real
SHARE_EVERY = 300  # seconds between reads of the share Polymarket says our orders hold

# --- The living brain (1.462) ---
# The owner, 28.11.2026, after ten specialists researched the same data apart, sat at one table, and an independent audit
# and a professor of chaos went over what they decided: "we are not closing the live trading, because the lab always gives
# data that isn't real. Do what you see fit to improve the existing strategy: everything we learned and everything they
# proposed, push it now into the existing strategy, to improve it, sharpen it and make it alive and breathing ... and the
# research you want, do it the way you learned it should be done, with another research card with a button that pushes the
# changes we learned". What they found, and what the brain does with it:
#   where it quotes: one tick behind the best price on each side (quote_near), never at it (first in line for every seller)
#     and never past it, and at least BRAIN_EDGE ticks inside the reward's band (an order at its edge scores nothing: 37%
#     of the far way's fills came there). One tick behind pays about twice two ticks behind, on the real books.
#   the cheap side only (cheap_only), with the price between 12c and 35c or 65c and 88c: the fills bought above 75c lost
#     3.6-4.5c a share in both halves of the lab's data, and one side alone, a third of the score, buys 1/price shares
#     with the money of a pair.
#   stepping aside: after any trade in the market for ten minutes, as before; when a trade moves the price in a market of
#     the same event (Polymarket's event: its markets move together, and a fill just after a sibling's move lost four
#     times more) the whole family; the moment our order becomes the best price because the others pulled theirs (they
#     know something: "the canary"); and with the market's socket silent BRAIN_WS_STALE seconds, everything (no step aside
#     works without it).
#   where it is: the markets ranked every hour by the reward expected now (the pool's rate read every hour: Polymarket
#     reprices hundreds of pools a day, and Canada's fell from 37 to 2 in ten minutes) and the reward really paid; not in
#     a market where the others left more than BRAIN_UNCONTESTED of the band empty yesterday (they pull on news), nor in
#     a "will X say Y" market, nor in its last BRAIN_DAYS_LEFT days; one market of a family; a market moves out only
#     for one BRAIN_SWITCH_X times better, at most once in BRAIN_SWITCH_EVERY (the best yesterday keeps only half its
#     lead today: hopping chases noise); a market paying under BRAIN_DEMOTE_RATIO of our count rests a day.
#   what it holds: every Yes + No pair merged back into $1 (gasless, no fee: the owner's merge of 27.11.2026 returned
#     $104.17 for 104.17 pairs); never sold at the market (it cost 1.3-2.1c a share more than holding).
#   Polymarket's own word: each order asked whether it scores; one that doesn't, twice, is out for half an hour.
# What the lab hasn't shown yet is tested there (BRAIN_TESTS), its keep rule set beforehand, and the card's button pushes
# what was proven and takes out what failed.
BRAIN_BACK = 1  # ticks behind the best price
# (1.508; the owner, 04.12.2026, after the second research round: "switch to half the band". Live "near" real quote fills
#  lost about $7-12 a day against ~$5 paid since 1.12; half the band ("step": the middle of the reward's band, stepping
#  aside after any trade) was +7.2-7.8 per $1k-day better paired by market, 4 of 4 days, with the best 5 markets or events
#  out, reproduced by 3 teams; it cuts the loss, it doesn't make a profit by itself.) The live way is the code's word now,
#  not the near card's push; with it, the round's guards:
#   - step never rests at or through the others' best price: at most a tick behind it, a side dropped if that leaves
#     the band (BRAIN_EDGE ticks inside its edge);
#   - a two-level stop on real money since the switch (paid rewards + quote fills marked at the middle now; held-share
#     sales aside): the first trip (STEP_TRIP1 or STEP_BIG_N fills each worse than STEP_BIG within 48 h) halves the
#     markets; the second (STEP_TRIP2, or STEP_BIG_N more such fills after the first) stops new buys, sales and merges go
#     on. Only the owner restarts it.
BRAIN_LIVE_WAY = "step"
STEP_TRIP1 = -40.0
STEP_TRIP2 = -65.0
STEP_BIG = -15.0
STEP_BIG_N = 2
BRAIN_EDGE = 1.5  # ticks inside the band's edge, at least (bands under 3 ticks: half a tick)
BRAIN_CHEAP = ((0.12, 0.35), (0.65, 0.88))  # where only the cheap side is bid
BRAIN_JUMP = 0.5  # of the band: a trade this far from the middle moves the price
BRAIN_FAM_COOL = 600
BRAIN_CANARY_COOL = 600
# (1.500) An order whose cancel Polymarket hasn't confirmed for GHOST_AFTER seconds, and that the account's own list of
# open orders no longer has, is out of the book: forgotten, and its market's side free again (a "ghost" until then).
GHOST_AFTER = 6 * 3600
GHOST_ASK = 600
# (1.505; an outside advisor's "authoritative reconciliation", checked against the data by two reviewers: the five ghosts of
#  28-29.11 rested 4.5-5.2 days in our books, and one order cut loose on 29.11 was followed no more.) Every RECONCILE_EVERY
#  the account's whole list of open orders is read (a list that didn't come says nothing):
#   - an order we placed (live_placed) that we no longer follow, older than RECONCILE_YOUNG: cancelled, recorded. Orders
#     we didn't place (the crypto rounds, the owner's own by hand) are never touched;
#   - an order we follow that the list hasn't had twice, RECONCILE_TWICE apart, its fills read first: out of our books.
RECONCILE_EVERY = 300
RECONCILE_YOUNG = 120
RECONCILE_TWICE = 600
BRAIN_CANARY_HOLD = 3  # seconds the others must stay gone (makers requote in milliseconds: a flicker is not a canary)
BRAIN_WAIT = 2700  # the wait45 way's time out after a trade that moved the price
BRAIN_WS_STALE = 30
BRAIN_UNCONTESTED = 0.20
BRAIN_DAYS_LEFT = 3
BRAIN_PER_FAMILY = 1
# (1.470; the owner, 29.11.2026, the morning at -$39: "something bad is happening here"; the export: one news jump in a market
#  entered overnight cost -$15, and four markets of one theme, Ornn's H200 rental price by month, each its own event at
#  Polymarket, moved against us together, -$13; about 50 changes of market in the night, each new market a new holding, 16 of
#  them by then, $550 of shares. Two independent reviews of 28.11 had already recommended the first three below.)
#   a theme: at most BRAIN_PER_THEME markets of one (by the words in the question; a family of one event is one market);
#   markets stay: ranked by a score smoothed over BRAIN_SMOOTH minutes (not one minute's book), a market stays at least
#     BRAIN_MIN_STAY once in, leaves earlier only for a hard reason (it may no longer be quoted: its end near, demoted,
#     the pool gone, ...), or when no order of ours rested in it for BRAIN_DEAD; one left isn't taken again for
#     BRAIN_REENTER;
#   the holdings' cap: past BRAIN_HOLD_CAP dollars of unpaired shares held, no new market: a free place goes only to a market
#     where shares are held already (its orders pair them, and a pair merges back into cash), and no swap.
BRAIN_PER_THEME = 2
BRAIN_THEMES = (("nvidia", r"nvidia|jensen|huang|\bh[12]00\b|blackwell|ornn"),
                ("millennium", r"millennium prize|riemann|navier|yang.?mills|hodge conjecture|birch|poincar|p ?vs\.? ?np"),
                ("iran", r"\biran"), ("israel", r"israel|netanyahu|knesset"), ("ai_labs", r"openai|anthropic|\bxai\b|deepmind|\bgpt"),
                ("russia", r"ukrain|russia|putin|zelensk"), ("fed", r"\bfed\b|fomc|interest rate|rate cut"),
                # (1.524; the team's chaos review of 07.12.2026 and the owner's yes: four quantum / security markets were in
                #  one pick, two Cloudflare, P vs BQP and Bitcoin's quantum-resistant upgrade, with no theme of their own)
                ("quantum", r"quantum|qubit|cloudflare|elliptic.?curve|\brsa\b|\bbqp\b"),
                ("crypto", r"bitcoin|\bbtc\b|ethereum|\beth\b|solana|crypto"))
BRAIN_THEME_RE = tuple((k, re.compile(p, re.I)) for k, p in BRAIN_THEMES)
BRAIN_SMOOTH = 30  # minutes: the score's half-life
BRAIN_MIN_STAY = 2 * 3600
BRAIN_DEAD = 30 * 60
BRAIN_REENTER = 6 * 3600
BRAIN_HOLD_CAP = 400.0
BRAIN_SWITCH_X = 2.0
BRAIN_SWITCH_EVERY = 6 * 3600
BRAIN_DEMOTE_RATIO = 0.5
BRAIN_DEMOTE_MINUTES = 360
BRAIN_DEMOTE_HOURS = 24
BRAIN_SCORE_EVERY = 300
BRAIN_UNSCORED_PAUSE = 1800
# The pair sized to the cash (the owner, 28.11.2026, approving it after two reviews of that day: the cash ran down to $81.60
# and every No bid was refused, each market quoting its Yes alone, a third of the score; "pair or nothing" would have cut the
# reward, and Polymarket counts against the wallet only a market's own orders). A market whose pair doesn't fit the cash is
# quoted with a smaller pair, both sides, in steps of BRAIN_SIZE_STEP shares; if even that is under the market's least size,
# its cheap side alone; else not at all. BRAIN_CASH_RESERVE stays aside.
BRAIN_CASH_RESERVE = 2.0
BRAIN_SIZE_STEP = 5.0
BRAIN_MERGE_EVERY = 3600
BRAIN_MERGE_MIN = 5.0  # pairs, at least
BRAIN_MERGE_RETRY = 86400
# The research (the owner: "do it the way you learned it should be done"): each idea against the same way without it, in the
# lab, on the same whole days and markets; the lab's fills times BRAIN_FILL_X (it saw about one real fill in 2.75) and its
# reward times BRAIN_REWARD_X (Polymarket paid about 1.25 of it); after BRAIN_TEST_DAYS days an idea is proven if it is ahead
# in all of them and in each half of them, failed if behind in all and in each half; till BRAIN_TEST_MAX, then unclear.
BRAIN_TEST_DAYS = 7
BRAIN_TEST_MAX = 14
BRAIN_FILL_X = 1.0  # (1.482: 2.75 till then; see MM_SWEEP_S)
# The lab's fill model, 1.482 (the check of 30.11.2026, the panel's design, the owner's "yes, fix it"): one taker's sweep
# reaches several price levels, its prints a few tenths of a second apart (out of order, each maker's fill its own print),
# and the match is done before the first print comes: a real order at a level the sweep reached was hit, whatever came
# first. The lab took its quote out at the sweep's first print and missed the rest (4 of the 7 real fills it missed). Now
# each way's order as it stood when a sweep began fills against all of that sweep's prints (MM_SWEEP_S, the same market,
# the same taker side), one fill row a sweep; and a print through our price fills all that is left of our side (a deeper
# print is another maker's size: ours was taken first). Its fills then stood near the real ones (about 1.1 real to 1 for
# "near"), and BRAIN_FILL_X is 1. The brain's comparison starts again from BRAIN_FILL_T0 (the old window's two scorings
# disagreed in sign: the old fills can't be simulated again), its rule unchanged.
MM_SWEEP_S = 1.0
BRAIN_FILL_T0 = 1796083200.0  # (1.12.2026 00:00 UTC, the first midnight after the fix went out)
BRAIN_REWARD_X = 1.25
# (key, the lab's way, the way it is set against, its name, what it checks, on in real money from the start. "cheap" waits
#  for its proof: it puts the market's whole stake on one side, six times a pair's dollars on that side in one fill)
BRAIN_TESTS = (("near", "near", "step", "צמוד לראשונים", "הוראה שורה אחת מאחורי המחיר הכי טוב, במקום באמצע אזור התגמול: בערך פי 2 תגמול. השאלה: כמה מילויים זה מוסיף.", True),
               ("fam", "fam", "near", "בורח עם שווקים אחים", "כשהמחיר קופץ בשוק אחד, יוצאים מכל השווקים של אותו אירוע ל-10 דקות. השאלה: האם החיסכון במילויים גדול מהתגמול שמפסידים.", True),
               ("cheap", "cheap", "near", "רק הצד הזול", "כשהמחיר בין 12¢ ל-35¢ (או 65¢ ל-88¢) מציעים רק על הצד הזול. השאלה: האם זה מרוויח יותר מזוג.", False),
               ("wait", "wait45", "near", "45 דקות בצד אחרי קפיצה", "אחרי עסקה שהזיזה את המחיר, 45 דקות בחוץ במקום 10 (קפיצות באות בגלים). השאלה: האם זה שווה את התגמול שמפסידים.", False))
BRAIN_SENSES = ("canary", "stale", "merge", "scoring", "sell")  # (on in real money, no lab twin: what they do is counted)
# (1.473; the owner, 29.11.2026, the bot idle with $30 of cash and $585 of shares: a market holding past its limit quotes the
#  side that pairs it, and that side was a buy of the other token, which needs cash. The panel approved quoting it as a maker
#  SELL of the shares held (no cash: Polymarket checks a sale against the shares; the same score, the same P&L as buying the
#  other side and merging, and the cash back the moment it fills), after the owner's hand check of that day: a No sale of 50
#  at 38c rested with the cash untouched, no "Decreased rewards", the market's earnings rising while it rested.)
BRAIN_HOLD_OFF = 350.0
# The unload pass (1.477; the owner, 29.11.2026, after the panel's review of that day): while the holdings cap is on, the
# markets held past a few dollars but outside the pick (the theme and family limits keep them out: the NVIDIA holdings,
# about $430, sat 32-122 days with no resting sale, and the rewards fell near zero for 8 hours) each rest a maker SALE of
# the shares held, never a buy. Outside the pick: no place taken, no stay rule, no re-entry ban, no score; not in a
# market's last BRAIN_DAYS_LEFT days (held to its end there), nor while it is paused. The largest holdings first.
UNLOAD_MAX = 10
# Polybot 2's first live steps (1.490; the panel's strategy of 30.11.2026, the owner's "yes to all, start selling on 3.12"):
#   - no NEW market in politics, or with its price between BRAIN_MID_OUT (both halves of 14 days' lab data negative there,
#     the fill cost per $ about twice the rest); a market already in keeps its place;
#   - orders of the reward's least size (BRAIN_MIN_ORDERS), and a market's limit BRAIN_MKT_CAP dollars held (till then $25:
#     a fill of about $37 went past it at once); spread wider, each sweep takes less;
#   - from SELLDOWN_START, while more than SELLDOWN_TO is held, the NVIDIA theme's holdings (78% of the book: a coin flip
#     with no proven edge) rest a maker sale of all held at the best price on the other side, not kept above what they
#     cost, the largest first (the unload pass carries on for them under the cap too).
BRAIN_NEW_FILTERS = True
BRAIN_MID_OUT = (0.40, 0.60)
BRAIN_MIN_ORDERS = True
BRAIN_MKT_CAP = 40.0
SELLDOWN_START = 1796256000.0  # (3.12.2026 00:00 UTC)
SELLDOWN_TO = 250.0
SELLDOWN_THEME = "nvidia"
UNLOAD_MIN_VALUE = 5.0
# The research card of 29.11.2026 (the owner: "and the rest, as usual, as a research card of 3 days that tests them, and then
# we'll see what we do"). Five guards in SHADOW, real money trading as it does; each guard's keep rule was set beforehand by
# the panel's statistician (and the news and fills panels), and a guard goes live only by the card's button:
#   theme: a theme's dollars held capped (RS_THEME_CAPS); a market whose theme is at the cap isn't entered. Decided on the
#     reward given up in the markets it would have kept us out of, against the window's reward: PUSH at the tighter cap
#     whose cost is under RS_THEME_COST of it; no sample, DEFAULT-PUSH at the looser one.
#   unload: while the holdings cap is on, a market holding a little (under its limit) doesn't quote the side that adds. The
#     reward given up (a third of the market's while stripped, modelled) against the dollars of added fills avoided;
#     no sample, DEFAULT-HOLD.
#   nvda: NVIDIA's share moving RS_NVDA_MOVE in RS_NVDA_WINDOW seconds, or the first quarter hour of its session, takes its
#     theme's markets out. Kept if the share of the lab's fill losses in the flagged minutes is RS_KEEP_RATIO times the
#     share of the minutes flagged, and those are under RS_KEEP_SHARE; killed under RS_KILL_RATIO or over RS_KILL_SHARE.
#   catalyst: a known dated event (rs_catalysts: an expression of the question, a time) takes its markets out from
#     `pre` hours before to `post` hours after. The same rule as nvda.
#   fill_rank: markets ranked by the reward expected less the lab's fills there in the last day times their pooled cost;
#     a daily walk-forward on the lab's "near" way, PUSH if ahead on RS_RANK_WIN of RS_RANK_DAYS days and on the mean.
#   cap_rest (1.477, its own window of RS_DAYS from when it was built; the owner, 29.11.2026: the cap counted the shares
#     held only, and fills of buys resting when it was crossed took it from $400 to $550): the cap counting the resting
#     buys' dollars too. Each market entered while it would have been on and the real one was not, holding under its
#     limit, opens an episode (closed when it leaves), with the reward our orders earned there and its buys' fills, marked
#     at the middle at the verdict. The resting buys counted: in each market only the side that adds to its unpaired
#     holding (the larger of the two where nothing is held); the reward at what Polymarket really paid of our count.
#     PUSH if those entries' reward plus their marked fills is below 0 (they cost more than they earned), HOLD if not;
#     without 4 episodes, 24 hours of it on, 2 days and 2 fills, DEFAULT-HOLD; on more than half the time, HOLD
#     (the panel's review of 1.477).
RS_DAYS = 3
# The second research card (1.480; the owner, 29.11.2026: "I want our strategy to become the professionals, the ones who
# know something before everyone", and "yes to all" of the panels' proposals that day). Shadow only: nothing here trades,
# and a guard proven goes live only once its live part is built with the owner's yes (RS_SHADOW_ONLY: no push button).
#   theme_jump: a trade moving a market half its band takes its whole theme out for RS_TJ_COOL (the Ornn H200 months are
#     separate events: on 29.11 our March fill came 45 seconds after a February sweep).
#   pol_deadline: a politics market in its last RS_POL_DAYS days is out (the Iran ceasefire's fills four days before its
#     deadline were 35% of all real fill losses).
#   Both, and nvda_fv, are decided as nvda is (RS_KEEP_RATIO / RS_KILL_RATIO on the lab's "near" fills, marked at 60 minutes),
#   after RS_LONG_DAYS days and RS_MIN_FLAGGED flagged fills.
#   ornn_fv: a fair value for each "average Ornn <GPU> rental price in <month> above $X" market, from the index Polymarket
#     resolves it on (data.ornn.com, polled every ORNN_EVERY): the month's published days, and the days left as block-
#     bootstrapped paths of the last ORNN_WINDOW days' daily changes. Guard: the lab's quote ORNN_GAP or more on the wrong
#     side of it; after ORNN_DAYS days and ORNN_MIN_FILLS lab fills, PUSH if its flagged fills carry RS_KEEP_RATIO times
#     their share of the side-minutes and those are under 15% (the reward given up), HOLD under RS_KILL_RATIO. Takes, in
#     the shadow: $ORNN_TAKE_USD where it beats the opposite best price by ORNN_TAKE_GAP, marked a day later (40 takes, 10
#     days, 2 GPUs, a mean of +2c, t >= 2 to go further, and its Brier score against the market's at December's end).
#   nvda_fv: the "Nvidia's market cap below $X T at the end of <year>" market's fair value, P(price at the end < X /
#     NVDA_SHARES), lognormal with no drift, the volatility of its last 120 daily closes; guard: the lab's quote NVDA_GAP or
#     more on the wrong side.
#   unload_pass: the unload pass (1.477), checked RS_DAYS after it began: KEEP with 3 fills of its own and the holdings under
#     BRAIN_HOLD_OFF; else ESCALATE (a sale at the best ask after a day held, to be tried in the shadow).
RS_LONG_DAYS = 7
FLAT_START = 1796083200.0  # (1.12.2026 00:00 UTC, with the brain's new comparison)
FLAT_ARMS = (("E6", 6), ("E24", 24))
FLAT_REPEG = 600
FLAT_DAYS = 7
FLAT_MAX = 14
FLAT_MIN_FILLS = 40
RS_MIN_FLAGGED = 10
RS_TJ_COOL = 600
RS_POL_DAYS = 14
RS_SHADOW_ONLY = ("theme_jump", "pol_deadline", "ornn_fv", "nvda_fv", "unload_pass", "ornn_drift", "ornn_stale", "ornn_brier",
                  "flat_exit", "select", "skew", "guard", "pilot14")
# pilot14 (1.524; the owner, 07.12.2026: "small rewards: check scaling up and stopping", a team of four, its verdict: keep the
# pilot as it is, 6 markets at half the band, and decide by a rule set now). It only measures real money as it runs and
# changes nothing: any move is the owner's. Q = the rewards Polymarket paid for the window's days plus every real fill in it
# (sells of held shares too) at its market's middle a day on (live_marks). At PILOT_DAYS (its fills a day old): SCALE (a
# 2x shadow first, real money only with the owner's yes) if Q >= PILOT_SCALE a day, no fill at or under PILOT_WORST and
# paid/predicted >= PILOT_PAID; STOP if Q <= PILOT_STOP_14; else on to PILOT_DAYS_2, where Q under PILOT_STOP_28 is STOP,
# the scale rule again is SCALE, and the rest is KEEP. The step guard's second level (step_trip2) is STOP at any time.
PILOT_START = 1796688000.0  # (08.12.2026 00:00 UTC)
PILOT_DAYS, PILOT_DAYS_2 = 14, 28
PILOT_SCALE, PILOT_WORST, PILOT_PAID = 6.0, -25.0, 0.9
PILOT_STOP_14, PILOT_STOP_28 = -14.0, 56.0
# flat_exit (1.489; the owner, 30.11.2026: "a mechanism where we are never invested, the money never stuck", the panel's
# design, his "yes, build the shadow card"): each of the lab's "near" fills from FLAT_START, its shares at a real order's
# size, sold back as a maker in the shadow: E6 / E24 join the best price on the other side FLAT_ARMS hours after the fill
# (re-joined every FLAT_REPEG while unfilled), against HOLD (kept, marked at the middle). A shadow sale fills only past the
# queue that stood at its price (a print through it fills all that is left); the optimistic count (any print at it) beside.
# After FLAT_DAYS days (to FLAT_MAX), with FLAT_MIN_FILLS fills a day old or more on 5 days and 2 themes: PUSH an arm if its
# P&L is at least HOLD's less 1% of the money bought, its median time to flat 24 hours or less, 90% flat within 72 hours,
# and both halves of the window say so; HOLD if it is under HOLD's by more than 2.5%. Live only with the owner's yes.
# Polybot 2's three shadow cards (1.491; the panel's strategy of 30.11.2026, the owner's "yes to all": "any edge is market
# selection"). Shadow only, no push button (RS_SHADOW_ONLY): one proven goes live only once its live part is built with the
# owner's yes. Their window from POLY2_START, the verdict after POLY2_DAYS whole days (to POLY2_MAX if the sample is short,
# then DEFAULT-HOLD); measured at a real order's money (_at_stake), the reward times BRAIN_REWARD_X less the fills marked a day
# on (m1d; a fill younger than that at the middle now), per $1k-day quoted (a market's $PILOT_STAKE quoted a whole day: 0.1).
#   select: every SEL_EVERY a shadow pick of as many markets as the live maker's, by score = R - C: R the pool times our
#     order's share (the lab's "near" quote's price, our order's size: _p2_rexp, as _brain_scores scores it), C the lab's
#     "near" fills a day there (the last SEL_FILL_DAYS) times a fill's expected cost, p(1-p) times its bucket's multiplier
#     (_p2_buckets: the "near" fills' day-on markouts by category x price band x trades a day, shrunk toward all of them by
#     SEL_SHRINK fills' weight). Hard filters (_sel_why): a pool, not its last BRAIN_DAYS_LEFT days, not "say / mention",
#     not politics nor no category, the price in SEL_BANDS, its least size SEL_MAX_SIZE or under, the band SEL_MIN_BAND or
#     wider, SEL_MAX_TRADES trades a day or fewer, no sport, weather or crypto price; out when C > SEL_COST_X R; SEL_PER_THEME
#     of a theme, a theme SEL_THEME_SHARE of the pick's R at most. Measured: the lab's "near" reward and fills (each tagged
#     at its fill) in the shadow pick's markets against the live pick's, while in each (p2_min, p2_tags). PUSH if ahead on
#     the mean and on 7 of 10 days (70% of them), the 90% market-clustered bootstrap's lower bound of the difference over 0,
#     both halves ahead and no theme over SEL_THEME_SHARE of its reward; needs POLY2_MIN_FILLS fills a day old over
#     SEL_MIN_THEMES themes, else DEFAULT-HOLD.
#   skew: the lab's way "skew", "near" with inventory skew on its own holding: each SKEW_STEP real dollars held moves the
#     side that adds one tick further from the best price (never out of the band); past SKEW_CAP, or when that side's fills
#     a day (the last day's "near" fills there) times a fill's cost pass SKEW_AS_X of the reward a day, only the side that
#     reduces (outside 0.10-0.90, where one side scores nothing: none). Against "near" on the same days: PUSH if its net is
#     no worse, its inventory-days per reward dollar SKEW_INV_CUT lower, both halves so; HOLD (killed) if it loses
#     SKEW_KILL_REW of near's reward with no gain in net; POLY2_MIN_FILLS fills a day old.
#   guard: one toxic flag per market side (_guard_sides): theme_jump, nvda, catalyst, pol_deadline, ornn_stale, and new:
#     after a sweep through GUARD_LEVELS price levels (one side, MM_SWEEP_S) or a move of the middle of GUARD_MOVE, that
#     market's side and its theme for GUARD_COOL. On the lab's "near": the side-minutes flagged, the fills' loss inside
#     them (each fill tagged as it came, before its own sweep), and the reward lost there. PUSH if they carry RS_KEEP_RATIO
#     times their share of the loss, are RS_KEEP_SHARE of the time or less and the reward lost is under half the loss
#     avoided; HOLD under RS_KILL_RATIO or over RS_KILL_SHARE; GUARD_MIN_FLAGGED flagged fills.
# And the owner's metric on the brain card (display only, _net1d): NET1D, the last 7 days' rewards paid less real money's
# fills marked at the middle a day on (live_marks; younger: at the middle now, counted apart), the holdings, the median days
# to flat (FIFO by market, from FLAT_START) and the portfolio's change since its first reading from 1.12.
POLY2_START = 1796256000.0  # (3.12.2026 00:00 UTC)
POLY2_DAYS = 10
POLY2_MAX = 14
POLY2_MIN_FILLS = 60
SEL_EVERY = 300
SEL_BANDS = ((0.10, 0.40), (0.60, 0.90))
SEL_MIN_BAND = 0.035
SEL_MAX_SIZE = 100.0
SEL_MAX_TRADES = 100
SEL_TRADE_BUCKETS = (20, 100)
SEL_FILL_DAYS = 3
SEL_SHRINK = 20.0
SEL_BUCKET_DAYS = 14
SEL_COST_X = 0.8
SEL_PER_THEME = 2
SEL_THEME_SHARE = 0.40
SEL_MIN_THEMES = 3
SEL_WIN_SHARE = 0.7
SEL_BOOT = 1000
SEL_OUT_RE = re.compile(r"\bvs\.?\s|\bO/U\b|weather|temperature|\brain(fall)?\b|\bsnow|hurricane|°[CF]|"
                        r"(bitcoin|\bbtc\b|ethereum|\beth\b|solana|\bxrp\b|dogecoin).{0,60}(price|above|below|\$[\d,.]+[kK]?|reach|hit|dip)", re.I)
SKEW_STEP = 15.0
SKEW_CAP = 40.0
SKEW_AS_X = 2.0 / 3.0
SKEW_INV_CUT = 0.20
SKEW_KILL_REW = 0.25
GUARD_LEVELS = 2
GUARD_MOVE = 0.05
GUARD_COOL = 600
GUARD_MIN_FLAGGED = 15
# The Ornn backtest of 30.11.2026 (8 resolved months: no proven edge; about 20% of a publication's move came in the 12 hours
# after it) and the owner's "yes to all":
#   ornn_drift: each new index day, a market whose fair value moved ORNN_JUMP or more is bought in the shadow on the move's
#     side at the ask, sold at the bid ORNN_HOLD later. PUSH (to a small live test, with the owner's yes) with 40 trades on
#     15 publication days and 3 GPUs, a mean of +1c a share or more, t >= 2 over the days and both halves positive; HOLD
#     at 40 trades without it.
#   ornn_stale: for ORNN_HOLD after such a move, the lab's quote on the side left behind (its ask after a rise, its bid after
#     a fall) is flagged; decided as nvda is (7 days, 10 flagged fills).
#   ornn_brier: when December 2026's average markets are settled (or 10.1.2027), the fair value against the market's
#     middle at 12:00 UTC on 1, 8, 15 and 22.12, by GPU: PUSH (go further) if the model's Brier is lower on 3 of 4 GPUs
#     and in all; HOLD if not.
RS2_START = 1796000400.0  # (30.11.2026 01:00 UTC: the first whole hour after 1.480 went out)
UNLOAD_START = 1795986000.0  # (29.11.2026 21:00 UTC: the unload pass's first hour)
ORNN_URL = "https://data.ornn.com/api/public-index/gpu/{}/index-history"
ORNN_GPUS = {"H200": "H200", "B200": "B200", "B300": "B300", "H100": "H100%20SXM", "A100": "A100%20SXM4"}  # (1.482: H100 and A100 too:
#  H100's average markets trade the most)
ORNN_EVERY = 1800
ORNN_FAST = 120  # (between ORNN_FAST_H UTC, when the index's new day comes out: read every 2 minutes)
ORNN_FAST_H = (4.5, 6.5)
ORNN_JUMP = 0.10
ORNN_HOLD = 12 * 3600
ORNN_BRIER_DAYS = ("2026-12-01", "2026-12-08", "2026-12-15", "2026-12-22")
ORNN_BRIER_END = 1799539200.0  # (10.1.2027 00:00 UTC)
ORNN_WINDOW = 60
ORNN_BLOCK = 5
ORNN_SIMS = 2000
ORNN_HORIZON = 120  # days from the last published one to the month's end, at most
ORNN_PUB = (4, 6)  # UTC hours: the window the Ornn markets moved in (the panel, 29.11.2026), in the catalyst calendar daily
ORNN_GAP = 0.03
ORNN_TAKE_GAP = 0.06
ORNN_TAKE_USD = 20.0
ORNN_TAKE_EVERY = 6 * 3600
ORNN_DAYS = 14
ORNN_MIN_FILLS = 30
FV_LOG_EVERY = 600
MONTHS = ("january", "february", "march", "april", "may", "june", "july", "august", "september", "october", "november", "december")
ORNN_RE = re.compile(r"average Ornn ([HAB]\d00) rental price in (" + "|".join(MONTHS) + r") (\d{4}) be above \$([\d.]+)", re.I)
ORNN_Q = re.compile(r"\bOrnn\b", re.I)
NVDA_SHARES = 24.3e9  # (NVIDIA's shares outstanding, its 10-Q of November 2026: the $4T line at about $164.6)
NVDA_GAP = 0.02
NVDA_CAP_RE = re.compile(r"^Will Nvidia.{0,3}s market cap(?:italization)? be (less than|below|above|greater than|more than) \$([\d.]+)T at the end of (\d{4})", re.I)
RS_RANK_DAYS = 7
RS_RANK_WIN = 5
RS_THEME_CAPS = (120.0, 150.0)
RS_THEME_COST = 0.15
RS_NVDA_MOVE = 0.015
RS_NVDA_WINDOW = 300
RS_NVDA_EVERY = 120
RS_KEEP_RATIO, RS_KEEP_SHARE, RS_KILL_RATIO, RS_KILL_SHARE = 3.0, 0.10, 1.5, 0.15
RS_CATALYSTS = ({"q": r"canada.{0,60}unemployment", "when": "2026-12-04T13:30:00Z", "pre": 6, "post": 2,
                 "what": "פרסום נתוני התעסוקה של קנדה"},)
RS_GUARDS = (("theme", "תקרה בדולרים לכל נושא", "לכל היותר $120 או $150 במניות מאותו נושא (למשל אנבידיה). לשוק מנושא שהגיע לתקרה לא נכנסים."),
             ("unload", "רק הצד שסוגר כשהתקרה פעילה", "כשהתקרה הכללית פעילה, שוק שמחזיקים בו מעט לא מציע בצד שמוסיף לפוזיציה."),
             ("nvda", "מעקב אחרי מניית אנבידיה", "כשמניית אנבידיה זזה 1.5% תוך 5 דקות, או ברבע השעה הראשונה של המסחר בה, יוצאים משווקי אנבידיה."),
             ("catalyst", "לוח אירועים מתוכננים", "מ-6 שעות לפני אירוע ידוע (פרסום נתונים, מועד פוליטי) ועד שעתיים אחריו, יוצאים מהשווקים שלו."),
             ("fill_rank", "דירוג לפי סיכון מילויים", "השווקים מדורגים לפי התגמול הצפוי פחות המילויים שהיו בהם אתמול כפול העלות הממוצעת של מילוי."),
             ("cap_rest", "תקרה שסופרת גם הוראות קנייה", "תקרת המלאי סופרת גם את הכסף שעומד בהוראות קנייה בספר, לא רק מניות שכבר נקנו. כך היא נדלקת לפני שמילויים מעבירים אותה."),
             ("theme_jump", "קפיצה בנושא מוציאה את כל הנושא", "עסקה שהזיזה את המחיר בשוק אחד מוציאה ל-10 דקות את כל השווקים מאותו נושא (למשל כל חודשי Ornn), לא רק את אותו אירוע."),
             ("pol_deadline", "פוליטיקה לפני תאריך היעד", "בשבועיים האחרונים לפני תאריך היעד של שוק פוליטי (כמו הפסקת האש באיראן) לא מציעים בו."),
             ("ornn_fv", "השווי ההוגן של Ornn", "מחשבים מהמדד הציבורי של Ornn, שלפיו השווקים נפתרים, מה הסיכוי האמיתי שהממוצע החודשי יעבור את הרף. לא מציעים בצד שהחישוב אומר שהוא שגוי ב-3¢ ומעלה, ובצל קונים ב-$20 כשהמחיר רחוק ממנו ב-6¢."),
             ("nvda_fv", "השווי ההוגן של אנבידיה", "מחשבים ממחיר מניית אנבידיה ומהתנודתיות שלה את הסיכוי שהשווי שלה יהיה מתחת לרף בסוף השנה. לא מציעים בצד שהחישוב אומר שהוא שגוי ב-2¢ ומעלה."),
             ("unload_pass", "בדיקת פריקת המלאי", "האם שלב המכירה החדש באמת מוכר: לפחות 3 מכירות והמלאי מתחת ל-$350 תוך 3 ימים. אם לא, נבדוק בצל מכירה במחיר הטוב בספר אחרי יום."),
             ("ornn_drift", "קנייה אחרי פרסום המדד", "כשיום חדש של מדד Ornn מזיז את השווי ההוגן של שוק ב-10¢ ומעלה, קונים בצל לכיוון התנועה ומוכרים אחרי 12 שעות. בבדיקה לאחור כ-20% מהתנועה הגיעו רק אחרי הפרסום."),
             ("ornn_stale", "לא להישאר מאחור אחרי פרסום", "12 שעות אחרי קפיצה כזו לא מציעים בצד שנשאר מאחור: אחרי עלייה לא מוכרים כן, אחרי ירידה לא קונים כן."),
             ("ornn_brier", "המודל מול השוק בסוף דצמבר", "כשהשווקים של ממוצע דצמבר נסגרים, משווים את דיוק המודל לדיוק השוק ב-1, 8, 15 ו-22 בדצמבר, לכל סוג כרטיס."),
             ("flat_exit", "יציאה מהחזקות", "כל מילוי של המעבדה נמכר בצל בהוראה שמחכה בספר, במחיר הטוב ביותר, 6 או 24 שעות אחרי המילוי, מול החזקה כמו היום. השאלה: כמה עולה לא להיות תקועים, וכמה מהר הכסף חוזר."),
             ("select", "בחירת שווקים לפי ציון", "כל 5 דקות בוחרים בצל אותו מספר שווקים לפי התגמול הצפוי פחות העלות הצפויה של המילויים, בלי פוליטיקה, ספורט, מזג אוויר ומחירי קריפטו ורק במחיר 10¢–40¢ או 60¢–90¢, ומשווים לשווקים שנבחרו באמת."),
             ("skew", "הטיה לפי המלאי", "גרסת מעבדה שעל כל $15 שמחזיקים בשוק מרחיקה בשורה את הצד שמוסיף למלאי, ומעל $40 (או כשהמילויים צפויים לעלות יותר משני שלישים מהתגמול) מציעה רק בצד שסוגר."),
             ("pilot14", "הפיילוט האמיתי: להמשיך, להגדיל או לעצור", "מודד את הכסף האמיתי מ-8.12, בלי לשנות כלום: התגמול ששולם ועוד כל מילוי לפי המחיר יום אחריו. אחרי 14 יום (8.12–21.12, הכרעה ב-23.12): לפחות $84, שום מילוי שהפסיד $25 ומעלה, ותשלום של 90% מהצפוי לפחות: לבדוק הגדלה פי 2 בצל קודם. $14- ומטה: לעצור. אחרת ממשיכים ל-28 יום (עד 4.1, הכרעה ב-6.1): לפחות $168 ושאר התנאים: להגדיל בצל; מתחת ל-$56: לעצור; ביניהם: להמשיך. אם ההגנה השנייה של חצי האזור נדלקת: לעצור. כל צעד בכסף אמיתי רק באישורך."),
             ("guard", "דגל דקות מסוכנות", "דגל אחד לכל שוק שמאחד את כל השומרים, ועוד כלל חדש: אחרי עסקה ששטפה שתי שורות מחיר או תזוזה של 5¢, הצד הזה והנושא שלו מסומנים ל-10 דקות."))  # (the holdings cap, once on, goes off only under this: it binds on what is held, not on the prices' noise)
MENTIONS = re.compile(r"\b(say|says|said|mention|mentions|mentioned)\b", re.I)
PAID_EVERY = 600  # and of what it paid (an hour it was; the owner, 25.11.2026, wants each rise of it told as it comes)
# the research's go rules (§5)
GO_FILLS = 300
GO_RESOLVED = 50
GO_MONTH = 1.5  # % a month of the money quoted, at least
GO_WEEKS = 3  # positive weeks of the four
GO_WORST_WEEK = -2.0  # %
GO_FILL_DAYS = 3.0  # no single fill losing more than this many days of all the rewards
GO_CONTESTED = 0.70  # of the rewards, from minutes others quoted in too

# --- B: the ladder ---
LADDER_EVERY = 120
LADDER_GAP = 0.05
LADDER_PRICED = (0.03, 0.97)  # strikes priced between (the backtest's)
LADDER_COINS = (("BTC", "bitcoin"), ("ETH", "ethereum"))
LADDER_AHEAD = 4  # days of ladders read
LADDER_FEE = 0.07  # crypto's taker fee rate, when the market doesn't say
LADDER_GO_CENTS = 3.0
LADDER_GO_T = 2.0
LADDER_NOGO_CENTS = 1.0
LADDER_NOGO_PER_DAY = 1.0
LADDER_STAKE = 100.0  # $ a signal, for the dollars shown

# --- C: arbitrage ---
# (seconds between scans of every event. Ten minutes until 23.11.2026: the heart of the system showed the scan, a minute of
# work on the one processor, beside every long wait of the trading loop, and at 12:32 UTC the books ran up to 9 seconds late
# for the 51 seconds of one scan while a real order was refused. Once an hour until the scan has a process of its own)
ARB_EVERY = 3600
ARB_PAGES = 300  # Gamma's pages of events (it gives 100 a page), at most
ARB_MIN_EDGE = 0.005  # a set's profit after the fees, $ a set, at least
ARB_SAME = 1800  # the same set seen again within this: the same opportunity
ARB_GO_COUNT = 20  # opportunities one could really buy, in four weeks
ARB_GO_MONTH = 50.0  # $ a month of sure profit, at least
ARB_GO_APR = 15.0  # % a year on the money each needed, at least (weighted)

LENGTH = {}  # a research with its own number of days (the others: DAYS)

UA = {"User-Agent": "Mozilla/5.0", "Content-Type": "application/json", "Accept": "application/json", "Accept-Encoding": "gzip"}


try:  # (a page of events is 3 MB of JSON: read by the fast reader, a third of the time with every thread waiting)
    from orjson import loads as _loads
except ImportError:  # pragma: no cover
    _loads = json.loads


@contextlib.contextmanager
def _collector_resting():
    """The garbage collector off for a moment (and back as it was): for work that makes very many objects and drops
    them at once, where a collection in the middle only walks what is about to go."""
    was = gc.isenabled()
    gc.disable()
    try:
        yield
    finally:
        if was:
            gc.enable()


def http(url, body=None, timeout=30, gz=True):
    import gzip
    req = urllib.request.Request(url, data=json.dumps(body).encode() if body is not None else None, headers=UA)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        b = r.read()
        return _loads(gzip.decompress(b) if b[:2] == b"\x1f\x8b" else b)


SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS mm_markets (cid TEXT PRIMARY KEY, q TEXT, cat TEXT, yes TEXT, no TEXT, rate REAL, v REAL,
    min_size REAL, fee REAL, rebate REAL, end_ts REAL, added REAL, mid REAL, outcome REAL);
CREATE TABLE IF NOT EXISTS mm_rewards (cid TEXT, day TEXT, minutes REAL, reward REAL, contested REAL, PRIMARY KEY (cid, day));
CREATE TABLE IF NOT EXISTS mm_fills (id INTEGER PRIMARY KEY, ts REAL, cid TEXT, side TEXT, px REAL, sh REAL, mid0 REAL,
    m1 REAL, m10 REAL, m60 REAL, rebate REAL);
CREATE TABLE IF NOT EXISTS ld_signals (id INTEGER PRIMARY KEY, ts REAL, cur TEXT, cid TEXT UNIQUE, expiry REAL, strike REAL,
    side TEXT, price REAL, size REAL, model REAL, gap REAL, hours REAL, fee REAL, outcome REAL);
CREATE TABLE IF NOT EXISTS ld_days (day TEXT PRIMARY KEY, scans INTEGER, strikes INTEGER, max_gap REAL);
CREATE TABLE IF NOT EXISTS mm_rew (cid TEXT, var TEXT, day TEXT, minutes REAL, reward REAL, contested REAL, PRIMARY KEY (cid, var, day));
CREATE TABLE IF NOT EXISTS ar_opps (id INTEGER PRIMARY KEY, first REAL, last REAL, key TEXT, slug TEXT, title TEXT, kind TEXT,
    legs INTEGER, edge REAL, sets REAL, cost REAL, profit REAL, end_ts REAL, days REAL, apr REAL, ok INTEGER, least REAL, seen INTEGER);
CREATE INDEX IF NOT EXISTS ar_key ON ar_opps (key, last);
CREATE TABLE IF NOT EXISTS live_events (test TEXT, ts REAL, kind TEXT, amount REAL);
CREATE TABLE IF NOT EXISTS live_hour (test TEXT, hour REAL, minutes REAL, predicted REAL, PRIMARY KEY (test, hour));
CREATE TABLE IF NOT EXISTS mm_prints (cid TEXT, day TEXT, n INTEGER, vol REAL, PRIMARY KEY (cid, day));
CREATE TABLE IF NOT EXISTS live_trades (id INTEGER PRIMARY KEY, ts REAL, test TEXT, key TEXT, detail TEXT, cost REAL, status TEXT,
    error TEXT);
CREATE TABLE IF NOT EXISTS live_rew (test TEXT, cid TEXT, day TEXT, minutes REAL, predicted REAL, mine REAL, theirs REAL, n INTEGER,
    paid REAL, PRIMARY KEY (test, cid, day));
CREATE TABLE IF NOT EXISTS brain_events (ts REAL, cid TEXT, kind TEXT, detail TEXT);
CREATE TABLE IF NOT EXISTS live_placed (id TEXT PRIMARY KEY, cid TEXT, side TEXT, ts REAL);
CREATE TABLE IF NOT EXISTS day_marks (day TEXT, cid TEXT, mid REAL, PRIMARY KEY (day, cid));
CREATE TABLE IF NOT EXISTS rs_events (ts REAL, guard TEXT, cid TEXT, kind TEXT, value REAL, detail TEXT);
CREATE TABLE IF NOT EXISTS ornn_index (gpu TEXT, day TEXT, value REAL, seen REAL, PRIMARY KEY (gpu, day));
CREATE TABLE IF NOT EXISTS fv_log (ts REAL, cid TEXT, model TEXT, fair REAL, bb REAL, ba REAL, mid REAL);
CREATE TABLE IF NOT EXISTS flat_exit (fill_id INTEGER, arm TEXT, cid TEXT, side TEXT, sh REAL, px REAL, t0 REAL, t_place REAL,
    price REAL, queue REAL, left REAL, left_opt REAL, got REAL, got_opt REAL, t_flat REAL, t_flat_opt REAL, PRIMARY KEY (fill_id, arm));
CREATE INDEX IF NOT EXISTS flat_exit_cid ON flat_exit (cid);
CREATE INDEX IF NOT EXISTS fv_log_cid_ts ON fv_log (cid, ts);
CREATE INDEX IF NOT EXISTS brain_events_ts ON brain_events (ts);
CREATE TABLE IF NOT EXISTS mm_rates (cid TEXT, ts REAL, rate REAL);
CREATE TABLE IF NOT EXISTS live_prints (ts REAL, cid TEXT, price REAL, size REAL, side TEXT, mid REAL);
CREATE TABLE IF NOT EXISTS p2_min (day TEXT, cid TEXT, arm TEXT, minutes REAL, reward REAL, inv REAL, PRIMARY KEY (day, cid, arm));
CREATE TABLE IF NOT EXISTS p2_tags (fill_id INTEGER, arm TEXT, PRIMARY KEY (fill_id, arm));
CREATE TABLE IF NOT EXISTS live_marks (id INTEGER PRIMARY KEY, ts REAL, mid REAL);
"""


def qmin(q1, q2, mid):
    """Polymarket's two-sided score: one side alone counts a third, between 10c and 90c; outside, both are needed."""
    if 0.10 <= mid <= 0.90:
        return max(min(q1, q2), max(q1, q2) / 3.0)
    return min(q1, q2)


def book_state(bids, asks, min_size, v):
    """A Yes book's middle (by orders of the reward's least size, as the scoring takes it), its best prices, and the
    others' score inside the band: None when a side is empty."""
    if not bids or not asks:
        return None
    bb = max(p for p, _ in bids)
    ba = min(p for p, _ in asks)
    qb = [p for p, s in bids if s >= min_size]
    qa = [p for p, s in asks if s >= min_size]
    mid = ((max(qb) if qb else bb) + (min(qa) if qa else ba)) / 2
    q1 = sum(((v - (mid - p)) / v) ** 2 * s for p, s in bids if 0 <= mid - p < v)
    q2 = sum(((v - (p - mid)) / v) ** 2 * s for p, s in asks if 0 <= p - mid < v)
    return {"mid": mid, "bb": bb, "ba": ba, "others": qmin(q1, q2, mid), "q1": q1, "q2": q2,
            "bbs": sum(s for p, s in bids if p == bb), "bas": sum(s for p, s in asks if p == ba)}  # (the size at each best: the queue)


def live_share(st, v, min_size, orders):
    """Our real resting orders' share of a market's reward, by the same scoring, on a book that holds them: st is that
    book's state (book_state), orders [(Yes price, shares left, "bid" or "ask")] (a No buy is Yes's ask at one minus
    its price). Ours are scored, taken out of each side's total, and what is left is the others'. An order under the
    reward's least size scores nothing."""
    mid, m1, m2 = st["mid"], 0.0, 0.0
    for px, sh, side in orders:
        d = mid - px if side == "bid" else px - mid
        if sh + 1e-9 < min_size or not (0 <= d < v):
            continue
        sc = ((v - d) / v) ** 2 * sh
        m1, m2 = (m1 + sc, m2) if side == "bid" else (m1, m2 + sc)
    mine = qmin(m1, m2, mid)
    others = qmin(max(0.0, st["q1"] - m1), max(0.0, st["q2"] - m2), mid)
    return mine / (mine + others) if mine + others > 0 else 0.0


def _day(ts):
    return time.strftime("%Y-%m-%d", time.gmtime(ts))


def _family(g):
    """A Gamma market's family: its event's id (the markets of one event move together), or None."""
    ev = (g or {}).get("events") or []
    i = ev[0].get("id") if ev and isinstance(ev[0], dict) else None
    return str(i) if i not in (None, "") else None


def quote(mid, v, tick, others, net, bids, asks, frac=0.5):
    """Our quote for the next minute: half the band from the middle, rounded away from it to the tick; balanced
    shares for MM_CAPITAL; past MM_EXPOSURE one way, the side that adds to it is left out. Returns None (no quote)
    or {bid, ask, nb, na, share, qa_bid, qa_ask} (nb/na 0 for a side not quoted)."""
    half = max(tick, round(v * frac / tick) * tick)
    bid = round(math.floor((mid - half) / tick + 1e-9) * tick, 6)
    ask = round(math.ceil((mid + half) / tick - 1e-9) * tick, 6)
    if bid <= 0.001 or ask >= 0.999:
        return None
    n = MM_CAPITAL / (bid + 1 - ask)
    nb = na = n
    if net > 0 and net * mid >= MM_EXPOSURE:
        nb = 0.0  # (long Yes already: only the ask, which sells it back)
    elif net < 0 and -net * (1 - mid) >= MM_EXPOSURE:
        na = 0.0
    sb, sa = mid - bid, ask - mid
    m1 = ((v - sb) / v) ** 2 * nb if 0 <= sb < v else 0.0
    m2 = ((v - sa) / v) ** 2 * na if 0 <= sa < v else 0.0
    mine = qmin(m1, m2, mid)
    share = mine / (mine + others) if mine + others > 0 else 0.0
    return {"bid": bid, "ask": ask, "nb": nb, "na": na, "share": share, "mid": mid, "m1": m1, "m2": m2, "others": others, "v": v,
            "qa_bid": sum(s for p, s in bids if abs(p - bid) < 1e-9), "qa_ask": sum(s for p, s in asks if abs(p - ask) < 1e-9)}


def quote_near(st, v, tick, net, bids, asks, back=BRAIN_BACK):
    """The brain's quote: on each side the price `back` ticks behind the best one (never at it, where every seller reaches
    us first, never past it), on our side of the middle, and BRAIN_EDGE ticks or more inside the reward's band. None when a
    side has no such price: in a wide, empty book being first in line is being the target. Sized and scored as quote()."""
    mid = st["mid"]
    edge = (BRAIN_EDGE if v >= 3 * tick - 1e-9 else 0.5) * tick
    bid = min(math.floor((st["bb"] - back * tick) / tick + 1e-9), math.floor((mid - tick / 2) / tick + 1e-9)) * tick
    ask = max(math.ceil((st["ba"] + back * tick) / tick - 1e-9), math.ceil((mid + tick / 2) / tick - 1e-9)) * tick
    bid, ask = round(bid, 6), round(ask, 6)
    if bid <= 0.001 or ask >= 0.999 or mid - bid > v - edge + 1e-9 or ask - mid > v - edge + 1e-9:
        return None
    n = MM_CAPITAL / (bid + 1 - ask)
    nb = na = n
    if net > 0 and net * mid >= MM_EXPOSURE:
        nb = 0.0
    elif net < 0 and -net * (1 - mid) >= MM_EXPOSURE:
        na = 0.0
    m1 = ((v - (mid - bid)) / v) ** 2 * nb
    m2 = ((v - (ask - mid)) / v) ** 2 * na
    mine = qmin(m1, m2, mid)
    others = st["others"]
    return {"bid": bid, "ask": ask, "nb": nb, "na": na, "share": mine / (mine + others) if mine + others > 0 else 0.0, "mid": mid,
            "m1": m1, "m2": m2, "others": others, "v": v, "near": True,
            "qa_bid": sum(s for p, s in bids if abs(p - bid) < 1e-9), "qa_ask": sum(s for p, s in asks if abs(p - ask) < 1e-9)}


def cheap_only(q, capital=MM_CAPITAL):
    """The quote q with only its cheap side, all the money on it, when the price is in one of BRAIN_CHEAP (Yes cheap: our
    bid alone; No cheap: our ask alone, a No bid); else q as it is. None if that side was out (a holding past its limit)."""
    if q is None:
        return None
    mid, v = q["mid"], q["v"]
    if BRAIN_CHEAP[0][0] <= mid <= BRAIN_CHEAP[0][1]:
        if q["nb"] <= 0:
            return None
        n = capital / q["bid"]
        m1 = ((v - (mid - q["bid"])) / v) ** 2 * n
        q = dict(q, nb=n, na=0.0, m1=m1, m2=0.0, one="bid")
    elif BRAIN_CHEAP[1][0] <= mid <= BRAIN_CHEAP[1][1]:
        if q["na"] <= 0:
            return None
        n = capital / (1 - q["ask"])
        m2 = ((v - (q["ask"] - mid)) / v) ** 2 * n
        q = dict(q, nb=0.0, na=n, m1=0.0, m2=m2, one="ask")
    else:
        return q
    mine = qmin(q["m1"], q["m2"], mid)
    q["share"] = mine / (mine + q["others"]) if mine + q["others"] > 0 else 0.0
    return q


def step_behind(q, ob, tick, mid, v):
    """(1.508) A half-band quote kept off the others' best prices: the bid at most a tick under their best bid, the ask at
    least a tick over their best ask; a side that this puts past BRAIN_EDGE ticks inside the band's edge is dropped
    (nb/na 0). None when neither side is left."""
    if not q or not ob or mid is None or v <= 0:
        return q
    bb, ba = ob
    edge = (BRAIN_EDGE if v >= 3 * tick - 1e-9 else 0.5) * tick
    q = dict(q)
    if q.get("nb", 0) > 0 and bb:
        q["bid"] = round(min(q["bid"], math.floor((bb - tick) / tick + 1e-9) * tick), 6)
        if mid - q["bid"] > v - edge + 1e-9 or q["bid"] <= 0.001:
            q["nb"] = 0.0
    if q.get("na", 0) > 0 and ba:
        q["ask"] = round(max(q["ask"], math.ceil((ba + tick) / tick - 1e-9) * tick), 6)
        if q["ask"] - mid > v - edge + 1e-9 or q["ask"] >= 0.999:
            q["na"] = 0.0
    if q.get("nb", 0) <= 0 and q.get("na", 0) <= 0:
        return None
    return q


def strip_own(levels, mine):
    """A book side without our own real orders on it ({price: shares}): what the others offer."""
    if not mine:
        return levels
    out = []
    for p, s in levels:
        s -= mine.get(round(p, 6), 0.0)
        if s > 1e-9:
            out.append((p, s))
    return out


def lock_quote(mid, v, tick, others, net, avg, asks_or_bids, margin=SAFE_MARGIN):
    """The quote that locks a holding: net > 0 (Yes bought at avg): an ask (No bought) at avg + margin or above, for the
    shares held; net < 0 (No bought, Yes sold at avg): a bid at avg - margin or below. Scored as one side alone. None
    when the price it needs is out of the book's range."""
    if net > 0:
        ask = round(math.ceil((avg + margin) / tick - 1e-9) * tick, 6)
        ask = max(ask, round(math.ceil((mid + tick) / tick - 1e-9) * tick, 6))
        if ask >= 0.999:
            return None
        d, n = ask - mid, net
        m2 = ((v - d) / v) ** 2 * n if 0 <= d < v else 0.0
        mine = qmin(0.0, m2, mid)
        return {"bid": 0.0, "ask": ask, "nb": 0.0, "na": n, "share": mine / (mine + others) if mine + others > 0 else 0.0, "mid": mid,
                "m1": 0.0, "m2": m2, "others": others, "qa_bid": 0.0, "qa_ask": sum(sz for p, sz in asks_or_bids if abs(p - ask) < 1e-9),
                "lock": True}
    bid = round(math.floor((avg - margin) / tick + 1e-9) * tick, 6)
    bid = min(bid, round(math.floor((mid - tick) / tick + 1e-9) * tick, 6))
    if bid <= 0.001:
        return None
    d, n = mid - bid, -net
    m1 = ((v - d) / v) ** 2 * n if 0 <= d < v else 0.0
    mine = qmin(m1, 0.0, mid)
    return {"bid": bid, "ask": 1.0, "nb": n, "na": 0.0, "share": mine / (mine + others) if mine + others > 0 else 0.0, "mid": mid,
            "m1": m1, "m2": 0.0, "others": others, "qa_bid": sum(sz for p, sz in asks_or_bids if abs(p - bid) < 1e-9), "qa_ask": 0.0,
            "lock": True}


def one_side_out(q, side):
    """The quote q with one side taken out ("buy": our bid, "sell": our ask), its share scored again; None if nothing
    of it is left to score."""
    if q is None:
        return None
    q = dict(q, **({"nb": 0.0, "m1": 0.0} if side == "buy" else {"na": 0.0, "m2": 0.0}))
    if q["nb"] <= 0 and q["na"] <= 0:
        return None
    mine = qmin(q["m1"], q["m2"], q["mid"])
    q["share"] = mine / (mine + q["others"]) if mine + q["others"] > 0 else 0.0
    return q


def skew_quote(q, add, held, tick, bids, asks, reduce=False):
    """skew's quote (1.491, see POLY2_START): the "near" quote q with its side that adds to the holding (add: "buy", our
    bid; "sell", our ask) one tick further from the best price for each SKEW_STEP real dollars held, never out of the band
    (BRAIN_EDGE ticks inside its edge, as quote_near); reduce: that side out, the other quoted alone where one side scores
    (0.10-0.90), else no quote at all (both or none). Scored again as quote_near."""
    q = dict(q)
    v, mid = q["v"], q["mid"]
    edge = (BRAIN_EDGE if v >= 3 * tick - 1e-9 else 0.5) * tick
    steps = int(held / SKEW_STEP + 1e-9)
    if add == "buy":
        lo = round(math.ceil((mid - v + edge) / tick - 1e-9) * tick, 6)
        bid = round(max(tick, q["bid"] - steps * tick, min(q["bid"], lo)), 6)
        q.update(bid=bid, m1=((v - (mid - bid)) / v) ** 2 * q["nb"], qa_bid=sum(x for p, x in bids if abs(p - bid) < 1e-9))
    else:
        hi = round(math.floor((mid + v - edge) / tick + 1e-9) * tick, 6)
        ask = round(min(1 - tick, q["ask"] + steps * tick, max(q["ask"], hi)), 6)
        q.update(ask=ask, m2=((v - (ask - mid)) / v) ** 2 * q["na"], qa_ask=sum(x for p, x in asks if abs(p - ask) < 1e-9))
    if reduce:
        if not 0.10 <= mid <= 0.90:
            return None
        q.update(**({"nb": 0.0, "m1": 0.0} if add == "buy" else {"na": 0.0, "m2": 0.0}))
    mine = qmin(q["m1"], q["m2"], mid)
    q.update(share=mine / (mine + q["others"]) if mine + q["others"] > 0 else 0.0, skew=steps, reduce=bool(reduce))
    return q


def fill(q, px, size, side):
    """A trade print (Yes price, size, the taker's side) against our quote q (changed in place): the shares it fills
    us, and on which side ("buy": our bid, Yes bought; "sell": our ask, No bought). A print through our price fills
    all that is left of it (1.482: the taker reached that deeper price through ours first; till then up to the print's
    size, which is another maker's); one at our price only past the queue ahead of us."""
    if side == "SELL" and q["nb"] > 0 and px <= q["bid"] + 1e-9:
        at = px >= q["bid"] - 1e-9
        n = max(0.0, min(q["nb"], size - q["qa_bid"])) if at else q["nb"]
        if at:
            q["qa_bid"] = max(0.0, q["qa_bid"] - size)
        q["nb"] -= n
        return n, "buy"
    if side == "BUY" and q["na"] > 0 and px >= q["ask"] - 1e-9:
        at = px <= q["ask"] + 1e-9
        n = max(0.0, min(q["na"], size - q["qa_ask"])) if at else q["na"]
        if at:
            q["qa_ask"] = max(0.0, q["qa_ask"] - size)
        q["na"] -= n
        return n, "sell"
    return 0.0, None


def fill_pnl(side, px, sh, mark):
    """A fill's value against a later price of Yes (the middle, or the result 0/1)."""
    return (1 if side == "buy" else -1) * (mark - px) * sh


def exit_pnl(side, px, sh, bb, ba, fee=0.0):
    """What getting out of a fill at once would make: the shares sold at the price one can really sell at, the taker's
    fee paid. A Yes fill (side "buy", bought at px) is sold at the best bid; a No fill (side "sell": No bought at
    1 - px) is sold at No's best bid, one minus Yes's best ask. (fill_pnl marks a fill at the middle, which nobody
    can sell at: the difference is half the spread, each time.)"""
    out = bb if side == "buy" else ba
    return ((out - px) if side == "buy" else (px - out)) * sh - (fee or 0.0) * out * (1 - out) * sh


# --- B's prices ---

def _N(x):
    return 0.5 * (1 + math.erf(x / math.sqrt(2)))


def black_call(F, K, T, s):
    if T <= 0 or s <= 0:
        return max(F - K, 0.0)
    d1 = (math.log(F / K) + 0.5 * s * s * T) / (s * math.sqrt(T))
    return F * _N(d1) - K * _N(d1 - s * math.sqrt(T))


def _interp(x, xs, ys):
    if x <= xs[0]:
        return ys[0]
    if x >= xs[-1]:
        return ys[-1]
    for i in range(1, len(xs)):
        if x <= xs[i]:
            w = (x - xs[i - 1]) / (xs[i] - xs[i - 1]) if xs[i] > xs[i - 1] else 0
            return ys[i - 1] + w * (ys[i] - ys[i - 1])
    return ys[-1]


MON = dict(JAN=1, FEB=2, MAR=3, APR=4, MAY=5, JUN=6, JUL=7, AUG=8, SEP=9, OCT=10, NOV=11, DEC=12)


def deribit_expiry(code):
    m = re.match(r"(\d+)([A-Z]{3})(\d\d)$", code)
    return dt.datetime(2000 + int(m.group(3)), MON[m.group(2)], int(m.group(1)), 8, 0, tzinfo=dt.timezone.utc).timestamp()


def smiles(summary):
    """Deribit's option book summary into a smile per expiry: the out-of-the-money options' mark volatility by
    log-moneyness (the research's 06_btc_eth_anchor_gap.py)."""
    by = {}
    for x in summary:
        try:
            _, e, K, cp = x["instrument_name"].split("-")
            K, F, iv = float(K), float(x["underlying_price"]), x.get("mark_iv")
        except (KeyError, ValueError, TypeError):
            continue
        if not iv or F <= 0:
            continue
        if (cp == "C" and K >= F) or (cp == "P" and K < F):
            by.setdefault(e, {"F": F, "pts": []})["pts"].append((math.log(K / F), iv / 100))
    out = []
    for e, v in by.items():
        p = sorted(v["pts"])
        if len(p) < 5:
            continue
        try:
            T = deribit_expiry(e)
        except (AttributeError, KeyError):
            continue
        out.append({"T": T, "F": v["F"], "k": [a for a, _ in p], "iv": [b for _, b in p]})
    return sorted(out, key=lambda s: s["T"])


def _total_var(sms, now, T, K):
    year = 365 * 86400
    tau = (T - now) / year
    after = [s for s in sms if s["T"] >= T]
    before = [s for s in sms if now < s["T"] < T]
    if not after:
        return None
    s2 = after[0]
    t2 = (s2["T"] - now) / year
    w2 = _interp(math.log(K / s2["F"]), s2["k"], s2["iv"]) ** 2 * t2
    if not before:
        return w2 / t2 * tau  # (flat volatility before Deribit's first expiry)
    s1 = before[-1]
    t1 = (s1["T"] - now) / year
    w1 = _interp(math.log(K / s1["F"]), s1["k"], s1["iv"]) ** 2 * t1
    return w1 + (w2 - w1) * (tau - t1) / (t2 - t1)


def digital(sms, now, T, K, spot):
    """Deribit's chance that the price is above K at T: a tight call spread on the smile (skew counted)."""
    tau = (T - now) / (365 * 86400)
    if tau <= 0:
        return None
    h = 0.005 * K
    c = []
    for KK in (K - h, K + h):
        w = _total_var(sms, now, T, KK)
        if not w or w <= 0:
            return None
        c.append(black_call(spot, KK, tau, math.sqrt(w / tau)))
    return min(1.0, max(0.0, (c[0] - c[1]) / (2 * h)))


def ladder_signal(model, bid, ask, gap=LADDER_GAP):
    """("yes", price) when the offer is gap or more below Deribit's chance; ("no", price of No) when the bid is gap
    or more above it; else None."""
    if model is None or bid is None or ask is None:
        return None
    if model - ask >= gap - 1e-9:
        return "yes", ask
    if bid - model >= gap - 1e-9:
        return "no", round(1 - bid, 6)
    return None


def ladder_pnl(side, price, fee, outcome):
    """A contract's result to settlement, the taker fee paid (cents of a dollar as a fraction)."""
    win = outcome if side == "yes" else 1 - outcome
    return win - price - fee


def t_stat(xs):
    n = len(xs)
    if n < 2:
        return None
    m = sum(xs) / n
    sd = math.sqrt(sum((x - m) ** 2 for x in xs) / (n - 1))
    return m / (sd / math.sqrt(n)) if sd > 0 else None


def strike_of(market):
    try:
        return float(re.sub(r"[^\d.]", "", (market.get("groupItemTitle") or "").replace(",", "")))
    except ValueError:
        return None


def ladder_slug(name, day):
    return f"{name}-above-on-{day.strftime('%B').lower()}-{day.day}-{day.year}"


# --- C: arbitrage inside Polymarket (1.356) ---

def walk_set(legs, payout, min_edge):
    """Buy one share of every leg at a time, level by level, while a set still pays min_edge or more over its cost and
    fees. legs: [[(price, size), ...] asks low to high, fee rate] per leg. Returns (sets, cost with fees, the dearest
    price taken per leg, the first set's edge)."""
    books = [[list(lv) for lv in sorted(levels)] for levels, _ in legs]
    rates = [r for _, r in legs]
    if any(not b for b in books):
        return 0.0, 0.0, [], None
    idx = [0] * len(books)
    sets = cost = 0.0
    first = None
    top = [0.0] * len(books)
    while all(i < len(b) for i, b in zip(idx, books)):
        per = sum(b[i][0] + r * b[i][0] * (1 - b[i][0]) for b, i, r in zip(books, idx, rates))
        edge = payout - per
        if first is None:
            first = edge
        if edge < min_edge - 1e-12:
            break
        chunk = min(b[i][1] for b, i in zip(books, idx))
        if chunk <= 0:
            break
        sets += chunk
        cost += chunk * per
        for k, (b, i) in enumerate(zip(books, idx)):
            top[k] = b[i][0]
            b[i][1] -= chunk
            if b[i][1] <= 1e-9:
                idx[k] += 1
    return sets, cost, top, first


def least_sets(prices, min_sizes):
    """The fewest sets Polymarket takes: each leg's order at least its minimum shares and a dollar."""
    return max(max(ms or 0, 1.0 / p if p > 0 else 0) for p, ms in zip(prices, min_sizes)) if prices else 0.0


MM_NAMES = {v[0]: v[3] for v in MM_VARIANTS}
KEYS = tuple(f"mm:{v[0]}" for v in MM_VARIANTS) + ("ladder", "arb")
TITLES = {"mm:safe": "עושה שוק · הגרסה הבטוחה", "mm:own": "עושה שוק · זז רק אחרי מילוי שלנו", "mm:oneside": "עושה שוק · רק הצד שמולא זז", "mm:calm": "עושה שוק · חוזר כשהמחיר נרגע",
          "mm:mid": "עושה שוק · באמצע הטווח", "mm:far": "עושה שוק · בקצה הרחוק", "mm:step": "עושה שוק · זז הצידה אחרי עסקה",
          "mm:farstep": "עושה שוק · קצה רחוק וזז הצידה",
          "mm:near": "עושה שוק · צמוד לראשונים", "mm:fam": "עושה שוק · צמוד ובורח עם שווקים אחים", "mm:cheap": "עושה שוק · צמוד, רק הצד הזול",
          "mm:wait45": "עושה שוק · צמוד ו-45 דק' בצד אחרי קפיצה", "mm:skew": "עושה שוק · צמוד ומוטה לפי המלאי",
          "mm:stepjump": "עושה שוק · זז אחרי עסקה ו-45 דק' בחוץ אחרי קפיצה", "mm:onejump": "עושה שוק · רק הצד שמולא זז ו-45 דק' בחוץ אחרי קפיצה",
          "ladder": "ביטקוין מעל X מול Deribit", "arb": "ארביטראז' בפולימרקט"}
WINNER_NAMES = {"arb": "המנצחת · ארביטראז'", "ladder": "המנצחת · ביטקוין מול Deribit"}
STAKES = {"arb": 100.0, "ladder": 20.0, "mm": 100.0}  # the winner's money: a set, a signal, a market's quote


class PaperTests:
    def __init__(self, path, get=http):
        self.path = path
        self.get = get
        self.on_job = None  # the heart of the system: each scan with when it ran and how long (health.job)
        self.db = sqlite3.connect(path, check_same_thread=False, timeout=30)
        self.db.executescript(SCHEMA)
        for sql in ("ALTER TABLE ld_days ADD COLUMN max_exec REAL",  # (1.355)
                    "ALTER TABLE mm_fills ADD COLUMN var TEXT DEFAULT 'mid'",  # (1.356: four ways of quoting, side by side)
                    "ALTER TABLE ld_signals ADD COLUMN token TEXT",
                    # (1.427: what selling a fill would really have fetched, at each mark: see exit_pnl)
                    "ALTER TABLE mm_fills ADD COLUMN x1 REAL", "ALTER TABLE mm_fills ADD COLUMN x10 REAL",
                    "ALTER TABLE mm_fills ADD COLUMN x60 REAL",
                    # (1.462: the brain: each market's family, a pool gone to zero, when it was let go; the fills' marks a day
                    #  and a week on; Polymarket's word on whether each real order scores)
                    "ALTER TABLE mm_markets ADD COLUMN fam TEXT", "ALTER TABLE mm_markets ADD COLUMN zero_since REAL",
                    "ALTER TABLE mm_markets ADD COLUMN dropped REAL", "ALTER TABLE mm_fills ADD COLUMN m1d REAL",
                    "ALTER TABLE mm_fills ADD COLUMN m7d REAL", "ALTER TABLE live_rew ADD COLUMN sc INTEGER",
                    "ALTER TABLE live_rew ADD COLUMN unsc INTEGER"):
            try:
                self.db.execute(sql)
            except sqlite3.OperationalError:
                pass
        # (1.553, the brain's card: the tables it reads by way, by time and by real test had no index, so each of its reads
        #  scanned the whole table under the lock the maker waits on; after the ALTERs above, mm_fills' var being one of them)
        for sql in ("CREATE INDEX IF NOT EXISTS mm_fills_var_ts ON mm_fills (var, ts)",
                    "CREATE INDEX IF NOT EXISTS mm_fills_ts ON mm_fills (ts)",
                    "CREATE INDEX IF NOT EXISTS live_trades_test ON live_trades (test, status)",
                    "CREATE INDEX IF NOT EXISTS mm_prints_day ON mm_prints (day)",
                    "CREATE INDEX IF NOT EXISTS rs_events_guard ON rs_events (guard, kind, ts)",
                    "CREATE INDEX IF NOT EXISTS rs_events_kind ON rs_events (kind, ts)"):
            self.db.execute(sql)
        if self.meta("weather_gone") is None:  # (1.379: the owner took the weather research out; what it left goes with it)
            self.db.execute("DROP TABLE IF EXISTS wx_buckets")
            self.db.execute("DELETE FROM meta WHERE key = 'started_weather'")
            W = self.winners()
            if W.pop("weather", None) is not None:
                self._save_winners(W)
            self.set_meta("weather_gone", 1)
        if self.meta("basis_gone") is None:  # (1.381: and the crypto basis research, the same way)
            self.db.execute("DROP TABLE IF EXISTS bs_days")
            self.db.execute("DROP TABLE IF EXISTS bs_pos")
            self.db.execute("DELETE FROM meta WHERE key = 'started_basis'")
            W = self.winners()
            if W.pop("basis", None) is not None:
                self._save_winners(W)
            self.set_meta("basis_gone", 1)
        if self.meta("rew_moved") is None:  # (the first test's minutes, as the "mid" way's)
            self.db.execute("INSERT OR IGNORE INTO mm_rew SELECT cid, 'mid', day, minutes, reward, contested FROM mm_rewards")
            self.set_meta("rew_moved", 1)
        self.db.commit()
        from .locktime import TimedLock
        self.lock = TimedLock("papertests")  # (1.545: an RLock that keeps its long holds and waits)
        self.mm = {}  # cid -> {"m": the market, "mid", "t": last read, "others", "last_print", "v": {var: {"quote", "net"}}}
        self.pending = []  # fills still waiting for a mark
        self.status = {"mm": {}, "ladder": {}, "arb": {}}
        self.ws_assets = []
        self.ws_changed = threading.Event()
        self.trader = None  # real money (the engine's LiveTrader), for a winner switched to it
        from .deribit import Deribit
        self.deribit = Deribit(self)  # (1.504: the 🐸 Deribit tab's pilot, the ladder's only real money)
        from .arb import Arb
        self.arbx = Arb(self)  # (1.506: structural arbitrage, in the shadow only: arb.py)
        self.live_orders = {}  # (cid, "yes"/"no") -> {"id", "price", "shares", "matched"}: a live maker winner's resting orders
        self.live_pick = []  # the markets real money quotes in (kept from minute to minute: no hopping between markets)
        self.live_rej = {}  # (cid, side) -> when Polymarket last refused that order
        self.live_lock = threading.Lock()  # (an order's fills are counted once: the minute's check and a step aside can meet)
        self._live_shares = {}  # cid -> our share by our own count, this minute (set beside Polymarket's word on it)
        self._pause_why = {}  # cid -> why a market is out of the book for a while (no reward, or one of the brain's senses)
        self._brain_use = {}  # the brain's parts on in real money now (read by the socket's thread too)
        self._rs = {"open": {}, "n": collections.Counter(), "hour": None, "nvda": False, "nvda_at": 0.0}  # (the research card)
        self._load()
        self._rs["cr_open"] = dict(self.meta("rs_cr_open") or {})
        self._rs["sel"] = list(self.meta("p2_sel") or [])  # (select's shadow pick, kept across a restart)
        # (the orders resting when the machine went down are still in Polymarket's books: they are ours again)
        kept = self.meta("live_state") or {}
        self.live_orders = {(c, side): o for c, side, o in kept.get("orders") or []}
        self.live_pick = list(kept.get("pick") or [])
        self._live_saved = json.dumps(kept, sort_keys=True)
        self._brain_migrate()
        self._owner_merges()
        self._owner_sales()

    # --- storage ---
    def meta(self, key, default=None):
        r = self.db.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        return json.loads(r[0]) if r else default

    def set_meta(self, key, value):
        self.db.execute("INSERT OR REPLACE INTO meta VALUES (?,?)", (key, json.dumps(value)))
        self.db.commit()

    START_KEYS = {"mm:mid": "started", "ladder": "started"}

    def started(self, key="mm:mid", now=None):
        """When a research began (each its own four weeks): the first two on the day they were built, the others when
        they joined (17.11.2026)."""
        k = self.START_KEYS.get(key, "started_" + key)
        s = self.meta(k)
        if s is None:
            s = now or time.time()
            self.set_meta(k, s)
        return s

    def _load(self):
        with self.lock:
            now = time.time()
            for r in self.db.execute("SELECT cid, q, cat, yes, no, rate, v, min_size, fee, rebate, end_ts, fam, zero_since, mid FROM mm_markets "
                                     "WHERE outcome IS NULL AND dropped IS NULL").fetchall():
                self._track(dict(zip(("cid", "q", "cat", "yes", "no", "rate", "v", "min_size", "fee", "rebate", "end_ts", "fam", "zero_since"),
                                     r[:13])), r[13])
            for cid, side, sh, var in self.db.execute("SELECT cid, side, sh, COALESCE(var, 'mid') FROM mm_fills"):
                if cid in self.mm and var in self.mm[cid]["v"]:
                    self.mm[cid]["v"][var]["net"] += sh if side == "buy" else -sh
            # (1.491: "near"'s and "skew"'s holdings from POLY2_START only, the skew card's inventory-days on the same footing)
            for cid, side, sh, var in self.db.execute("SELECT cid, side, sh, var FROM mm_fills WHERE ts>=? AND var IN ('near', 'skew')",
                                                      (POLY2_START,)):
                if cid in self.mm and var in self.mm[cid]["v"]:
                    V = self.mm[cid]["v"][var]
                    V["net2"] = V.get("net2", 0.0) + (sh if side == "buy" else -sh)
            for r in self.db.execute("SELECT id, cid, ts, side, px, sh, m1, m10, m60 FROM mm_fills WHERE m60 IS NULL AND ts > ?",
                                     (now - 3600 - 300,)).fetchall():
                self.pending.append({"id": r[0], "cid": r[1], "t": r[2], "side": r[3], "px": r[4], "sh": r[5],
                                     "m1": r[6], "m10": r[7], "m60": r[8]})
            self._mem_load(now)
            self.ws_assets = self._assets()
            for w in AB_JUMP_WAYS:  # (the card "A + B" counts from when its ways began)
                self.started("mm:" + w, now)

    # The short memory (the owner, 27.11.2026, of each new version's restart: "keep the memory in the database"): when each
    # market last traded (the step aside's ten minutes), each way's last fill of its own there (its own stepping aside), the
    # markets out of the book for earning nothing and when they come back, the orders Polymarket refused and when they are
    # tried again, and each market's trades in the last day (the safe way's calm markets). Until then a restart forgot them
    # all: a market traded a minute before was quoted again at once.
    MEM_KEY = "mm_memory"

    def _mem_save(self, now):
        pause = {c: t for c, t in (self.__dict__.get("_live_pause") or {}).items() if t > now}
        mem = {"ts": now, "m": {}, "pause": pause, "why": {c: w for c, w in self._pause_why.items() if c in pause},
               "rej": [[k[0], k[1], t] for k, t in self.live_rej.items() if now - t < LIVE_REJ_REST]}
        for cid, st in self.mm.items():
            x = {}
            if st.get("last_print") and now - st["last_print"] < 3600:
                x["lp"] = st["last_print"]
            for k, a in (("fam_until", "fu"), ("jump_until", "ju")):
                if (st.get(k) or 0) > now:
                    x[a] = st[k]
            v = {var: {k: V[k] for k in ("fill_t", "fill_side", "steady") if V.get(k) is not None}
                 for var, V in st["v"].items() if V.get("fill_t") and now - V["fill_t"] < 3600}
            if v:
                x["v"] = v
            if x:
                mem["m"][cid] = x
        self.db.execute("INSERT OR REPLACE INTO meta VALUES (?,?)", (self.MEM_KEY, json.dumps(mem)))

    def _mem_load(self, now):
        mem = self.meta(self.MEM_KEY) or {}
        for cid, x in (mem.get("m") or {}).items():
            st = self.mm.get(cid)
            if not st:
                continue
            st["last_print"] = x.get("lp")
            st["fam_until"], st["jump_until"] = x.get("fu"), x.get("ju")
            for var, d in (x.get("v") or {}).items():
                if var in st["v"]:
                    st["v"][var].update(d)
        self._live_pause = {c: t for c, t in (mem.get("pause") or {}).items() if t > now}
        self._pause_why = {c: w for c, w in (mem.get("why") or {}).items() if c in self._live_pause}
        self.live_rej.update({(a, b): t for a, b, t in (mem.get("rej") or [])})
        # (the last day's trades of each market, from its count by the day: yesterday's spread over yesterday, today's over
        #  today so far; the oldest leave as the day goes on)
        day0 = _day_ts(_day(now))
        for cid, day, n in self.db.execute("SELECT cid, day, n FROM mm_prints WHERE day >= ?", (_day(now - 86400),)).fetchall():
            st = self.mm.get(cid)
            if not st or not n:
                continue
            a, b = (day0 - 86400, day0) if day < _day(now) else (day0, now)
            k = min(int(n), 2000)
            pt = st.setdefault("prints", collections.deque(maxlen=2000))
            pt.extend(a + (b - a) * (i + 0.5) / k for i in range(k))
            st["prints"] = collections.deque(sorted(pt), maxlen=2000)

    def _track(self, m, mid=None):
        self.mm[m["cid"]] = {"m": m, "mid": mid, "t": None, "others": 0.0, "last_print": None,
                             "v": {v[0]: {"quote": None, "net": 0.0} for v in MM_VARIANTS}}

    def _assets(self):
        return sorted({a for s in self.mm.values() for a in (s["m"]["yes"], s["m"]["no"])})

    # --- the winners: a research found, made a strategy (the owner, 17.11.2026) ---
    def winners(self):
        return self.meta("winners", {}) or {}

    def _save_winners(self, W):
        self.set_meta("winners", W)

    def winner_live(self, key):
        w = self.winners().get(key)
        return bool(w and w.get("live"))

    def create_winner(self, key, now=None, pilot=False):
        """The button "create the strategy": the research's rule exactly, frozen, into the simulation from now (its own
        record from zero). Only once the research found it. pilot: a real trial of a maker research still
        investigating (see the module's last paragraph): the same rule, small, off until the owner switches it on."""
        now = now or time.time()
        if key not in KEYS:
            return {"error": "אין מחקר כזה"}
        status = self.research_status(key, now)["status"]
        W = self.winners()
        if pilot:
            if not key.startswith("mm:"):
                return {"error": "ניסוי אמת יש רק לעושה השוק"}
            if status == "not_found":
                return {"error": "המחקר הסתיים בלי למצוא: אין מה לנסות בכסף אמיתי"}
            if key not in W:
                W[key] = {"created": now, "live": False, "pilot": True, "stake": PILOT_STAKE, "markets": PILOT_MARKETS,
                          "name": "ניסוי אמת · " + TITLES[key]}
                self._save_winners(W)
            return {"ok": True, "winner": W[key]}
        if status != "found":
            return {"error": "המחקר עוד לא מצא: האסטרטגיה נוצרת רק ממה שנמצא מרוויח"}
        if key not in W:
            W[key] = {"created": now, "live": False, "stake": STAKES["mm" if key.startswith("mm:") else key], "name": self.winner_name(key)}
            self._save_winners(W)
        return {"ok": True, "winner": W[key]}

    @staticmethod
    def winner_name(key):
        return WINNER_NAMES.get(key) or ("המנצחת · " + TITLES.get(key, key))

    def winner_set(self, key, live=None, stake=None, remove=False, now=None, markets=None):
        now = now or time.time()
        W = self.winners()
        if key not in W:
            return {"error": "האסטרטגיה לא קיימת"}
        if remove:
            if W[key].get("live"):
                return {"error": "קודם להעביר אותה מכסף אמיתי לסימולציה"}
            W.pop(key)
            self._save_winners(W)
            return {"ok": True, "winners": W}
        if stake is not None:
            W[key]["stake"] = max(1.0, min(5000.0, float(stake)))
        if markets is not None and key.startswith("mm:"):
            W[key]["markets"] = max(1, min(20, int(markets)))
        if live is not None:
            if live and key == "ladder":
                # (1.504; the panel of 04.12.2026: this path bought $100 a signal with no cap on what is open, no loss stop and
                #  no cash check. The ladder's real money is the 🐸 Deribit tab's pilot)
                return {"error": "הכסף האמיתי של Deribit עובר רק דרך הטאב 🐸 דרביט, עם תקציב ותקרות"}
            if live and not (self.trader and self.trader.configured()):
                return {"error": "הארנק של פולימרקט לא מחובר: אין לאן לשלוח הוראות"}
            if live and (key[3:] in MM_AFTER or key[3:] == "safe"):
                return {"error": "הגרסה הזו רצה רק במעבדה: לכסף אמיתי צריך קודם לבנות לה את הצד החי"}
            if live and key.startswith("mm:"):
                other = next((k for k in W if k != key and k.startswith("mm:") and W[k].get("live")), None)
                if other:
                    return {"error": f"\"{W[other].get('name') or other}\" כבר בכסף אמיתי: עושה שוק אחד בכל פעם"}
                # (the quotes rest in the books and hold their money: without it Polymarket refuses them, and the
                #  other real strategies' orders with them)
                need = float(W[key]["stake"]) * int(W[key].get("markets") or LIVE_MM_MARKETS)
                read = getattr(self.trader, "balance", None)
                have = read() if read else None
                if have is not None and have < need:
                    return {"error": f"צריך ${need:,.0f} פנויים בארנק (${W[key]['stake']:,.0f} לכל שוק, {int(W[key].get('markets') or LIVE_MM_MARKETS)} שווקים), "
                                     f"ויש ${have:,.2f}. אפשר להקטין את הסכום לשוק או את מספר השווקים"}
                W[key].pop("ended", None)
            W[key]["live"] = bool(live)
            W[key]["live_since" if live else "live_until"] = now
            if live and not W[key].get("first_live"):
                W[key]["first_live"] = now
        self._save_winners(W)
        if live is False and key.startswith("mm:"):
            self._live_cancel_all(now)
        return {"ok": True, "winners": W}

    # --- A: the universe ---
    def mm_universe(self, now=None):
        """The fixed rules' markets: a reward pool of MM_MIN_RATE a day or more, ending MM_MIN_DAYS or more ahead,
        taking orders; the largest pools first, up to MM_MAX followed (those already followed stay to their end)."""
        now = now or time.time()
        rewards, cur = [], ""
        for _ in range(100):
            d = self.get(f"{CLOB}/rewards/markets/current" + (f"?next_cursor={cur}" if cur else ""))
            rewards += d.get("data") or []
            cur = d.get("next_cursor")
            if not cur or cur == "LTE=" or not d.get("data"):
                break
        rate = {x["condition_id"]: x for x in rewards}
        with self.lock:
            for cid, s in self.mm.items():  # (pools change: the followed markets' terms now, 0 when gone; each change kept)
                r = rate.get(cid)
                new = float(r["total_daily_rate"]) if r else 0.0
                if abs(new - float(s["m"].get("rate") or 0.0)) > 1e-9:
                    self.db.execute("INSERT INTO mm_rates VALUES (?,?,?)", (cid, now, new))
                s["m"].update(rate=new, **({"v": r["rewards_max_spread"] / 100, "min_size": float(r["rewards_min_size"])} if r else {}))
                s["m"]["zero_since"] = (s["m"].get("zero_since") or now) if new <= 0 else None
            # (a pool gone to zero for a day: let go, its place for a new pool; one where real money holds shares or rests an
            #  order stays, its price still needed)
            held = {k[0] for k in list(self.live_orders)} | set(self.live_pick)
            for cid in [c for c, s in self.mm.items() if s["m"].get("zero_since") and now - s["m"]["zero_since"] >= MM_ZERO_DROP
                        and c not in held]:
                if abs(self._live_net(cid)) >= 1:
                    continue
                self.db.execute("UPDATE mm_markets SET dropped=?, zero_since=? WHERE cid=?", (now, self.mm[cid]["m"]["zero_since"], cid))
                self.mm.pop(cid, None)
        want = sorted((x for x in rewards if float(x.get("total_daily_rate") or 0) >= MM_MIN_RATE and x["condition_id"] not in self.mm),
                      key=lambda x: -float(x["total_daily_rate"]))
        room = MM_MAX - len(self.mm)
        added = []
        for i in range(0, len(want), 40):
            if len(added) >= room:
                break
            chunk = want[i:i + 40]
            got = self.get(f"{GAMMA}/markets?limit=100&" + "&".join("condition_ids=" + x["condition_id"] for x in chunk)) or []
            by = {m.get("conditionId"): m for m in got}
            for x in chunk:
                g = by.get(x["condition_id"])
                if not g or g.get("closed") or not g.get("acceptingOrders") or not g.get("endDate"):
                    continue
                try:
                    end = dt.datetime.fromisoformat(g["endDate"].replace("Z", "+00:00")).timestamp()
                    yes, no = json.loads(g["clobTokenIds"])
                except (ValueError, TypeError, KeyError):
                    continue
                if end < now + MM_MIN_DAYS * 86400 or x["rewards_max_spread"] <= 0:
                    continue
                fs = g.get("feeSchedule") or {}
                m = {"cid": x["condition_id"], "q": g.get("question") or "", "cat": (g.get("feeType") or "none").replace("_fees", "").replace("_v2", "").replace("_v3", ""),
                     "yes": yes, "no": no, "rate": float(x["total_daily_rate"]), "v": x["rewards_max_spread"] / 100,
                     "min_size": float(x["rewards_min_size"]), "fee": float(fs.get("rate") or 0), "rebate": float(fs.get("rebateRate") or 0),
                     "end_ts": end, "fam": _family(g)}
                added.append(m)
                if len(added) >= room:
                    break
        with self.lock:
            for m in added:
                self.db.execute("INSERT OR IGNORE INTO mm_markets (cid,q,cat,yes,no,rate,v,min_size,fee,rebate,end_ts,added) "
                                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)", tuple(m[k] for k in ("cid", "q", "cat", "yes", "no", "rate", "v",
                                                                                       "min_size", "fee", "rebate", "end_ts")) + (now,))
                self.db.execute("UPDATE mm_markets SET fam=?, dropped=NULL, zero_since=NULL WHERE cid=?", (m["fam"], m["cid"]))
                self._track(m)
            for cid, s in self.mm.items():
                self.db.execute("UPDATE mm_markets SET rate=?, v=?, min_size=?, zero_since=? WHERE cid=?",
                                (s["m"]["rate"], s["m"]["v"], s["m"]["min_size"], s["m"].get("zero_since"), cid))
            self.db.commit()
            self.ws_assets = self._assets()
        self._families(now)
        self.ws_changed.set()
        self.set_meta("mm_universe", now)
        return len(added)

    def _families(self, now):
        """Each followed market's family (its event at Polymarket: the markets that move together), read once."""
        with self.lock:
            need = [c for c, s in self.mm.items() if s["m"].get("fam") is None][:200]
        for i in range(0, len(need), 40):
            try:
                got = self.get(f"{GAMMA}/markets?limit=100&" + "&".join("condition_ids=" + c for c in need[i:i + 40])) or []
            except Exception as e:
                self._note("mm", False, f"families: {e}")
                return
            with self.lock:
                for g in got:
                    s = self.mm.get(g.get("conditionId"))
                    if s:
                        s["m"]["fam"] = _family(g) or ""
                        self.db.execute("UPDATE mm_markets SET fam=? WHERE cid=?", (s["m"]["fam"], s["m"]["cid"]))
                self.db.commit()

    # --- A: a minute ---
    def mm_read(self, books, now=None):
        """One minute's books (Yes token -> {bids, asks, tick_size} as Polymarket gives them): the minute before is
        paid its reward share (each way of quoting its own), the fills' marks that came due are taken, and the next
        minute's quotes are set."""
        now = now or time.time()
        day = time.strftime("%Y-%m-%d", time.gmtime(now))
        with self.lock:
            by_yes = {s["m"]["yes"]: s for s in self.mm.values()}
            safe_open = sum(1 for x in self.mm.values() if abs((x["v"].get("safe") or {}).get("net") or 0.0) > 1e-6)
            self._safe_calm_cut(now)
            safe_day = self.db.execute("SELECT COUNT(*) FROM mm_fills WHERE var='safe' AND ts>=?", (_day_ts(day),)).fetchone()[0]
            # (our own real orders rest in these books: they are not the others'. Till 1.462 the lab counted them as the
            #  others' score and queue, in the very markets real money quotes in)
            own = {}
            for (cid, side), o in list(self.live_orders.items()):
                left = o["shares"] - (o.get("matched") or 0.0)
                if left > 1e-9:
                    lv = own.setdefault(cid, ({}, {}))[0 if side == "yes" else 1]
                    p = round(o["price"] if side == "yes" else 1 - o["price"], 6)
                    lv[p] = lv.get(p, 0.0) + left
            for tok, b in books.items():
                s = by_yes.get(tok)
                if not s:
                    continue
                m = s["m"]
                try:
                    bids = [(float(x["price"]), float(x["size"])) for x in b.get("bids") or []]
                    asks = [(float(x["price"]), float(x["size"])) for x in b.get("asks") or []]
                    tick = float(b.get("tick_size") or 0.01)
                except (TypeError, ValueError):
                    continue
                if s["t"] is not None and now - s["t"] <= MM_GAP:
                    mins = (now - s["t"]) / 60
                    for var, V in s["v"].items():
                        if V["quote"] is None:
                            continue
                        rew = V["quote"]["share"] * m["rate"] * mins / 1440
                        self.db.execute("INSERT INTO mm_rew VALUES (?,?,?,?,?,?) ON CONFLICT(cid, var, day) DO UPDATE SET "
                                        "minutes=minutes+excluded.minutes, reward=reward+excluded.reward, contested=contested+excluded.contested",
                                        (m["cid"], var, day, mins, rew, rew if s["others"] > 0 else 0.0))
                    if s["t"] >= POLY2_START:
                        self._shadow(self._p2_minute, s, mins, day, s["t"])
                full = book_state(bids, asks, m["min_size"], m["v"]) if m["v"] > 0 else None
                mine = own.get(m["cid"])
                if mine:
                    bids, asks = strip_own(bids, mine[0]), strip_own(asks, mine[1])
                st = (book_state(bids, asks, m["min_size"], m["v"]) if m["v"] > 0 else None) if mine else full
                prev = s["mid"]
                if st and prev is not None and abs(st["mid"] - prev) >= GUARD_MOVE - 1e-9:  # (guard's new rule: a move of 5c)
                    self._shadow(self._guard_flag, s, "ask" if st["mid"] > prev else "bid", now, "gmove")
                s["t"] = now
                s["st"] = full  # (with ours in it: our real share is scored on it, ours taken out of each side there)
                s["tick"] = tick
                if st is None:
                    for V in s["v"].values():
                        V["quote"] = None
                    continue
                mid = st["mid"]
                s["mid"] = mid
                s["others"] = st["others"]
                s["ob"] = (st["bb"], st["ba"])  # (the others' best prices, ours taken out: step stays behind them)
                self.db.execute("UPDATE mm_markets SET mid=? WHERE cid=?", (mid, m["cid"]))
                for f in self.pending:
                    if f["cid"] == m["cid"]:
                        for k, h in MARKS:
                            if f[k] is None and now >= f["t"] + h:
                                f[k] = fill_pnl(f["side"], f["px"], f["sh"], mid)
                                self.db.execute(f"UPDATE mm_fills SET {k}=?, x{k[1:]}=? WHERE id=?",
                                                (f[k], exit_pnl(f["side"], f["px"], f["sh"], st["bb"], st["ba"], m["fee"]), f["id"]))
                pulled = (m["rate"] <= 0 or now >= m["end_ts"] - MM_PULL or (prev is not None and abs(mid - prev) >= MM_MOVE - 1e-9))
                for var, frac, cool, _ in MM_VARIANTS:
                    V = s["v"][var]
                    if var == "safe":
                        V["quote"] = self._safe_quote(s, V, mid, tick, st["others"], bids, asks, now, safe_open, safe_day, pulled)
                        continue
                    how = MM_AFTER.get(var)
                    if how:  # (after a fill of its own only)
                        ft = V.get("fill_t")
                        recent = bool(ft is not None and now - ft < cool)
                        if how == "calm" and ft is not None and prev is not None:
                            V["steady"] = (V.get("steady") or 0) + 1 if abs(mid - prev) < 1e-9 else 0
                        away = recent and (how == "both" or (how == "calm" and (V.get("steady") or 0) < MM_CALM))
                    else:
                        away = cool and s["last_print"] is not None and now - s["last_print"] < cool
                    if var in NEAR_WAYS or var == "skew":
                        q = self._shadow(self._skew_quote, s, V, st, tick, bids, asks, now) if var == "skew" else quote_near(st, m["v"], tick, V["net"], bids, asks)
                        if var == "cheap":
                            q = cheap_only(q)
                        if q is not None:
                            V["last"] = q  # (the last quote it could make: the brain ranks the markets by it)
                        extra = ((var == "fam" and now < (s.get("fam_until") or 0)) or (var == "wait45" and now < (s.get("jump_until") or 0)))
                        V["quote"] = None if pulled or away or extra else q
                        continue
                    jumped = var in AB_JUMP_WAYS and now < (s.get("jump_until") or 0)  # (the card "A + B")
                    V["quote"] = None if pulled or away or jumped else quote(mid, m["v"], tick, st["others"], V["net"], bids, asks, frac)
                    if how == "side" and recent and V["quote"]:
                        V["quote"] = one_side_out(V["quote"], V.get("fill_side"))
            self.pending = [f for f in self.pending if f["m60"] is None and now < f["t"] + 3600 + 300]
            self._mem_save(now)
            self._day_marks(now)
            self._rs_minute(now)
            self._shadow(self._sel_pick, now)
            self.db.commit()
        live = [k for k in self.winners() if k.startswith("mm:") and self.winner_live(k)]
        try:
            if live:
                self._live_maker(live[0][3:], now)
            elif self.live_orders and self.trader:  # (orders of a maker no longer live: nothing of ours stays in the books)
                self._live_cancel_all(now)
        except Exception as e:
            self._note("live", False, e)

    def mm_print(self, asset, price, size, side, ts=None):
        """One trade print from the market's socket: a fill of each way's standing quote it crossed. Returns the fills
        [(var, side, price, shares)]."""
        ts = ts or time.time()
        out = []
        with self.lock:
            s = next((s for s in self.mm.values() if asset in (s["m"]["yes"], s["m"]["no"])), None)
            if not s:
                return out
            m = s["m"]
            if asset == m["no"]:  # (a No print is the same trade on Yes's book, mirrored)
                price, side = round(1 - price, 6), ("SELL" if side == "BUY" else "BUY")
            fresh = s["t"] and ts - s["t"] <= MM_GAP
            # (1.482: a sweep, see MM_SWEEP_S: each way's order as it stood at the sweep's first print)
            sw = s.get("sweep")
            if not (sw and sw["side"] == side and 0 <= ts - sw["t"] <= MM_SWEEP_S):
                sw = s["sweep"] = {"side": side, "t": ts, "row": {}, "q": {v: V["quote"] for v, V in s["v"].items() if V["quote"]}, "lv": set()}
            for var, V in s["v"].items():
                q = sw["q"].get(var)
                if not fresh or not q:
                    continue
                n, ours = fill(q, price, size, side)
                if n <= 0:
                    continue
                px = q["bid"] if ours == "buy" else q["ask"]
                reb = m["rebate"] * m["fee"] * px * (1 - px) * n
                row = sw["row"].get(var)
                if row and row["side"] == ours and abs(row["px"] - px) < 1e-9:  # (the same sweep: one fill, its shares added)
                    self.db.execute("UPDATE mm_fills SET sh=sh+?, rebate=rebate+? WHERE id=?", (n, reb, row["id"]))
                    row["sh"] += n
                else:
                    cur = self.db.execute("INSERT INTO mm_fills (ts,cid,side,px,sh,mid0,rebate,var) VALUES (?,?,?,?,?,?,?,?)",
                                          (ts, m["cid"], ours, px, n, s["mid"], reb, var))
                    row = sw["row"][var] = {"id": cur.lastrowid, "cid": m["cid"], "t": ts, "side": ours, "px": px, "sh": n,
                                            "m1": None, "m10": None, "m60": None}
                    self.pending.append(row)
                    if var == "near" and ts >= POLY2_START:
                        self._shadow(self._p2_tag, s, row, ts)
                V["net"] += n if ours == "buy" else -n
                if ts >= POLY2_START and var in ("near", "skew"):
                    V["net2"] = V.get("net2", 0.0) + (n if ours == "buy" else -n)
                out.append((var, ours, px, n))
                if var == "safe":  # (the price the holding was bought at, for its lock)
                    d = n if ours == "buy" else -n
                    before = V["net"] - d
                    if abs(before) < 1e-6 or before * d > 0:
                        V["avg"] = (abs(before) * (V.get("avg") or px) + n * px) / (abs(before) + n)
                    elif abs(d) > abs(before) + 1e-6:
                        V["avg"] = px
                    if abs(V["net"]) < 1e-6:
                        V["avg"] = None
                    V["quote"] = None  # (the next read quotes its lock, or nothing)
                how = MM_AFTER.get(var)
                if how:  # (a fill of its own: out now, not at the next minute)
                    V.update(fill_t=ts, fill_side=ours, steady=0)
                    V["quote"] = one_side_out(V["quote"], ours) if how == "side" else None
            self._shadow(self._flat_print, m["cid"], price, size, side, ts)
            lv = sw.setdefault("lv", set())  # (guard's new rule: a sweep through GUARD_LEVELS price levels, after its fills)
            lv.add(round(price, 6))
            if len(lv) >= GUARD_LEVELS and not sw.get("flagged"):
                sw["flagged"] = True
                self._shadow(self._guard_flag, s, "bid" if side == "SELL" else "ask", ts, "gsweep")
            self.db.execute("INSERT INTO mm_prints VALUES (?,?,1,?) ON CONFLICT(cid, day) DO UPDATE SET n=n+1, vol=vol+excluded.vol",
                            (m["cid"], _day(ts), size * price))
            mid0 = s["mid"]
            if m["cid"] in self.live_pick or any(k[0] == m["cid"] for k in list(self.live_orders)):
                self.db.execute("INSERT INTO live_prints VALUES (?,?,?,?,?,?)", (ts, m["cid"], price, size, side, mid0))
            # (a trade that moved the price, half the band or more from the middle: jumps come in waves, and the market's
            #  family moves with it)
            if mid0 is not None and m["v"] > 0 and abs(price - mid0) >= BRAIN_JUMP * m["v"] - 1e-9:
                s["jump_until"] = ts + BRAIN_WAIT
                for v in AB_JUMP_WAYS:  # (the card "A + B": out at once)
                    s["v"][v]["quote"] = None
                fam = m.get("fam")
                sib = [x for x in self.mm.values() if fam and x is not s and x["m"].get("fam") == fam]
                for x in sib:
                    x["fam_until"] = ts + BRAIN_FAM_COOL
                    x["v"]["fam"]["quote"] = None
                self._brain_jump(s, sib, ts)
                self._shadow(self._rs_theme_jump, s, ts)
            self.db.commit()
            s["last_print"] = ts
            pt = s.setdefault("prints", collections.deque(maxlen=2000))  # (a day's trades, for the safe way's calm markets)
            pt.append(ts)
            # (the ways that step aside after anyone's trade do it now, not at the next minute)
            for var, frac, cool, _ in MM_VARIANTS:
                if cool and var not in MM_AFTER:
                    s["v"][var]["quote"] = None
        return out

    def mm_resolve(self, now=None):
        """The followed markets Polymarket has settled: their result, and they're no longer followed."""
        now = now or time.time()
        with self.lock:
            due = list(self.mm)  # (all of them, hourly: a market can be settled before its end date)
            due += [r[0] for r in self.db.execute("SELECT cid FROM mm_markets WHERE outcome IS NULL AND dropped IS NOT NULL").fetchall()]
        for i in range(0, len(due), 40):
            got = self.get(f"{GAMMA}/markets?limit=100&closed=true&" + "&".join("condition_ids=" + c for c in due[i:i + 40])) or []
            for g in got:
                out = resolved_outcome(g)
                if out is None:
                    continue
                with self.lock:
                    self.db.execute("UPDATE mm_markets SET outcome=? WHERE cid=?", (out, g.get("conditionId")))
                    self.mm.pop(g.get("conditionId"), None)
        with self.lock:
            self.db.commit()
            self.ws_assets = self._assets()
        self.ws_changed.set()

    # --- A with real money: the winning way's quotes as real resting orders ---
    def _live_maker(self, var, now):
        """The way of quoting, for real: in the markets picked (_live_pick), its quote of the minute as two post-only
        buys (Yes at our bid, No at one minus our ask), sized for the winner's money; moved when the quote moves,
        cancelled when it's pulled. What sellers took is recorded. The minute that passed is scored first (_live_score),
        and Polymarket's own numbers are read beside it (_live_reads)."""
        t = self.trader
        key = "mm:" + var
        W = self.winners().get(key)
        if not t or not W or not t.configured():
            return
        if self._live_held(W):  # (real money's own stop, made since this maker was switched on: nothing of ours stays in the books)
            self._live_cancel_all(now)
            self._unload = []
            return
        stake = float(W.get("stake") or STAKES["mm"])
        self._live_score(key, now)
        if W.get("pilot") and self._pilot_over(key, W, stake, now):
            self._unload = []
            return
        brain = W.get("brain")
        self._brain_use = use = self._brain_parts(W) if brain else {}
        self._brain_cash = None
        if brain:
            # (the market's socket silent: no trade would make us step aside, so nothing of ours stays in the books)
            ws = self.status.get("mm", {}).get("ws")
            if not ws or now - ws > BRAIN_WS_STALE:
                if not self.__dict__.get("_stale_at"):
                    self._stale_at = now
                    self._brain_event(now, None, "stale", {"orders": len(self.live_orders)})
                self._live_cancel_all(now)
                self._unload = []
                self._live_reads(key, now)
                return
            self._stale_at = None
        qv = self._live_way(var, W)
        cash = None
        if brain and hasattr(t, "balance"):
            try:
                cash = t.balance()
            except Exception:
                cash = None
        self._brain_cash = cash
        with self.lock:
            want = {}
            picked = self._live_pick(var, W, stake, now)
            guard = self._step_guard(key, now) if brain and qv == "step" else 0
            if guard >= 1:
                picked = picked[:max(1, len(picked) // 2)]  # (the first trip: half the markets)
            if W.get("safe"):
                want = self._live_safe_want(picked, stake, now, key)
                picked = []
            pause = self.__dict__.get("_live_pause") or {}
            sells = set()
            self._joins = set()  # (this minute's selldown sales joined at the best price: see _live_canary)
            for s in picked:
                q = s["v"][qv]["quote"]
                if brain and q:
                    # (the lab's own holding past its limit took a side out of its quote: real money has its own limit, below)
                    q = dict(q, nb=max(q["nb"], 1.0), na=max(q["na"], 1.0))
                    q = cheap_only(q) if use.get("cheap") else q
                    if qv == "step":
                        q = step_behind(q, s.get("ob"), s.get("tick") or 0.01, s.get("mid"), s["m"]["v"])
                if not q or pause.get(s["m"]["cid"], 0) > now:
                    continue
                net = self._live_net(s["m"]["cid"])
                mid = s["mid"] or 0.5
                capx = BRAIN_MKT_CAP if brain else MM_EXPOSURE * stake / MM_CAPITAL
                down = brain and self._selldown(s["m"]["cid"], now) and abs(net) >= 1
                if brain and use.get("sell") and (down or net * mid >= capx or -net * (1 - mid) >= capx):
                    k = self._brain_sell_want(want, s, q, net, stake, join=down)  # (past the limit: the pairing side, sold)
                    if k:
                        sells.add(k)
                        if not down:
                            self._live_pair_cap(want, s, net)
                    continue
                one = q.get("one")
                n = stake / (q["bid"] if one == "bid" else (1 - q["ask"]) if one == "ask" else (q["bid"] + 1 - q["ask"]))
                if brain and BRAIN_MIN_ORDERS:
                    n = min(n, float(s["m"]["min_size"] or n))  # (1.490: the reward's least size)
                if brain and cash is not None:
                    n, q = self._brain_fit(q, n, cash, s["m"]["min_size"], net)
                    if q is None:
                        continue
                if n + 1e-9 < s["m"]["min_size"]:
                    continue  # (under the reward's least size: an order that would earn nothing)
                if q["nb"] > 0 and not (net * mid >= capx):
                    want[(s["m"]["cid"], "yes")] = (s["m"]["yes"], q["bid"], n)
                if q["na"] > 0 and not (-net * (1 - mid) >= capx):
                    want[(s["m"]["cid"], "no")] = (s["m"]["no"], round(1 - q["ask"], 6), n)
                self._live_pair_cap(want, s, net)
            members, unload = [], []
            if brain and use.get("sell") and not W.get("safe") and (self.__dict__.get("_brain_full_on") or self._selldown_any(now)):
                members, unload = self._brain_unload(key, picked, want, sells, stake, qv, pause, now)
            if brain:
                self._brain_unload_set(members, now)
                for k, o in list(self.live_orders.items()):  # (review 5: a sale is the pass's while its market is)
                    if o.get("sell"):
                        o["unload"] = k[0] in members
                self._rs_unload(picked, want, stake, use)
                self._rs_pull(picked + unload, use, now, want)
        if brain and qv == "step" and guard >= 2:
            want = {k: w for k, w in want.items() if k in sells}  # (the second trip: no new buys; sales go on)
        for k, o in list(self.live_orders.items()):
            self._live_check(k, o, now)
            if o.get("gone"):
                # (Polymarket took it out itself, a market that closed or a cancel from elsewhere: it rests no more, and
                #  until 25.11.2026 it stayed here as resting for good, earning nothing; the market gets a fresh one)
                self.live_orders.pop(k, None)
                continue
            w = want.get(k)
            # (and, the pair sized to the cash, an order far from its size now: placed again at it)
            resize = bool(w and brain and cash is not None and abs(o["shares"] - w[2]) > 0.15 * w[2] + 1)
            if (o.get("out") or o.get("refresh") or not w or resize or abs(w[1] - o["price"]) > 1e-9 or o["matched"] >= o["shares"] - 0.01
                    or bool(o.get("sell")) != (k in sells) or bool(o.get("join")) != (k in self._joins)):
                self._live_drop(k, o, now)  # (moved, pulled, or taken whole: the next is a fresh one)
        for k, (token, price, n) in want.items():
            if k in self.live_orders or now - self.live_rej.get(k, 0) < LIVE_REJ_REST:
                continue
            sell = k in sells
            # (a sale: the shares held, at the price the pairing bid would have; kept here in that bid's terms, so the book's
            #  own-order stripping, the share scoring, the pair cap and the moves all read it as before)
            oid, err = t.place_maker(token, round(1 - price, 6), n, side="SELL") if sell else t.place_maker(token, price, n)
            if oid:
                self._live_placed(oid, k, now)
                self.live_orders[k] = {"id": oid, "price": price, "shares": n, "matched": 0.0, "token": token, "since": now, "test": key,
                                       **({"sell": True} if sell else {}),
                                       **({"join": True} if sell and k in self._joins else {}),
                                       **({"unload": True} if sell and k[0] in (self.__dict__.get("_unload") or ()) else {})}
                if sell and not self.__dict__.get("_sold_once"):
                    self._sold_once = True
                    self._brain_event(now, k[0], "sell", {"price": round(1 - price, 6), "shares": round(n, 2)})
            else:
                passing = _passing(err)
                self.live_rej[k] = now - (LIVE_REJ_REST - LIVE_REJ_BRIEF if passing else 0)
                self._live_trade(now, key, k[0], {"side": k[1], "price": price, "shares": n}, 0.0, "rejected", err)
        self._live_save()
        self._live_reconcile(now)
        self._live_reads(key, now)
        if brain:
            self._brain_scoring(key, now)
            self._brain_merge(key, now)

    def _at_stake(self, stake=PILOT_STAKE):
        """The lab's fills and rewards at a real quote's money (the lab quotes $MM_CAPITAL a market): a fill took what a
        print brought past the queue ahead, so a smaller quote takes the same shares up to its own size (not a tenth of
        them: a tenth would understate the fills against the reward); the reward is a tenth of the lab's (at least what
        the smaller quote gets: alone in a band it gets all of it, so this side errs low). Returns (reward factor,
        fill shares(cid, shares))."""
        v = dict(self.db.execute("SELECT cid, v FROM mm_markets").fetchall())

        def shares(cid, sh):
            half = max(0.01, round((v.get(cid) or 0.04) * 0.5 / 0.01) * 0.01)
            return min(sh, stake / max(0.5, 1 - 2 * half))
        return stake / MM_CAPITAL, shares

    def _safe_ok(self, s, now):
        """A market calm enough for the safe way: far from its end, not sport, not busy."""
        m = s["m"]
        if now >= m["end_ts"] - SAFE_DAYS_LEFT * 86400 or "sport" in str(m.get("cat") or "").lower():
            return False
        return self._prints_day(s, now) <= max(SAFE_MAX_PRINTS, self.__dict__.get("_safe_cut") or 0)

    @staticmethod
    def _prints_day(s, now):
        return sum(1 for t in s.get("prints") or () if t >= now - 86400)

    def _safe_calm_cut(self, now):
        """The trades a day under which a market is among the calmer SAFE_CALM_SHARE of those followed (the owner, 27.11.2026:
        at 40 a day nearly every market was too busy, and the safe way was in the book 5% of the time)."""
        n = sorted(self._prints_day(s, now) for s in self.mm.values())
        self._safe_cut = n[min(len(n) - 1, int(len(n) * SAFE_CALM_SHARE))] if n else 0

    def _safe_avg(self, cid):
        """The safe way's holding in a market and the price it was bought at, from its fills (after a restart)."""
        net, avg = 0.0, None
        for side, px, sh in self.db.execute("SELECT side, px, sh FROM mm_fills WHERE var='safe' AND cid=? ORDER BY ts", (cid,)).fetchall():
            d = sh if side == "buy" else -sh
            if abs(net) < 1e-6 or net * d > 0:
                avg = (abs(net) * (avg or px) + sh * px) / (abs(net) + sh)
            elif abs(d) > abs(net) + 1e-6:
                avg = px
            net += d
            if abs(net) < 1e-6:
                avg = None
        return avg

    def _safe_quote(self, s, V, mid, tick, others, bids, asks, now, n_open, n_day, pulled):
        """The safe way's quote for the next minute: its holding locked first; else, in a calm market and under its caps,
        the far quote."""
        net = V["net"]
        if abs(net) > 1e-6:
            if V.get("avg") is None:
                V["avg"] = self._safe_avg(s["m"]["cid"])
            if V.get("avg") is None:
                return None
            return lock_quote(mid, s["m"]["v"], tick, others, net, V["avg"], asks if net > 0 else bids)
        if pulled or n_open >= SAFE_MAX_OPEN or n_day >= SAFE_DAY_FILLS or not self._safe_ok(s, now):
            return None
        return quote(mid, s["m"]["v"], tick, others, 0.0, bids, asks, SAFE_FRAC)

    SAFE_RULE = 2  # (2: the calmer share of the markets, 27.11.2026; its research starts again from it)

    def safe_compare(self, now=None):
        """The safe way against "step" (the way real money runs) in the lab, over the same whole days from the first
        midnight after the safe way began, at a real quote's money (_at_stake): the net, the worst day, and what is held
        unlocked now (bought and not locked: what could still be lost whole at its market's end). The proof, after
        SAFE_PROOF_DAYS days: the safe way makes money, its worst day is no worse than step's, and it holds less unlocked."""
        now = now or time.time()
        if (self.meta("safe_rule") or 1) < self.SAFE_RULE:
            self.set_meta("safe_rule", self.SAFE_RULE)
            self.set_meta("started_mm:safe", now)
        frm = self.started("mm:safe")
        t0 = _day_ts(_day(frm)) + (0 if frm == _day_ts(_day(frm)) else 86400)
        days = max(0.0, (now - t0) / 86400)
        f, shares = self._at_stake()
        mids = {r[0]: (r[1], r[2]) for r in self.db.execute("SELECT cid, mid, outcome FROM mm_markets").fetchall()}
        out = {}
        for w in ("step", "safe"):
            by_day = {}
            for day, r_ in self.db.execute("SELECT day, SUM(reward) FROM mm_rew WHERE var=? AND day>=? GROUP BY day", (w, _day(t0))).fetchall():
                by_day[day] = by_day.get(day, 0.0) + (r_ or 0.0) * f
            n = locked = 0
            held = {}
            for ts, cid, side, px, sh, rb in self.db.execute("SELECT ts, cid, side, px, sh, rebate FROM mm_fills WHERE var=? AND ts>=? ORDER BY ts",
                                                            (w, t0)).fetchall():
                mid, outcome = mids.get(cid, (None, None))
                mark = outcome if outcome is not None else mid
                k = shares(cid, sh)
                x = (fill_pnl(side, px, k, mark) if mark is not None else 0.0) + (rb or 0.0) * (k / sh if sh else 0.0)
                by_day[_day(ts)] = by_day.get(_day(ts), 0.0) + x
                d = k if side == "buy" else -k
                h = held.get(cid, 0.0)
                locked += abs(h) > 1e-6 and h * d < 0
                held[cid] = h + d
                n += 1
            exposed = 0.0
            for cid, h in held.items():
                mid, outcome = mids.get(cid, (None, None))
                if outcome is None and abs(h) > 1e-6 and mid is not None:
                    exposed += h * mid if h > 0 else -h * (1 - mid)
            today = _day(now)
            whole = [v for d, v in by_day.items() if d < today]
            net = sum(by_day.values())
            out[w] = {"net": round(net, 2), "per_day": round(net / days, 2) if days >= 0.25 else None, "fills": n, "locks": int(locked),
                      "worst": round(min(whole), 2) if whole else None, "exposed": round(exposed, 2),
                      "days": {d: round(v, 2) for d, v in sorted(by_day.items())}}
        S, T = out["safe"], out["step"]
        checks = [{"k": "money", "ok": S["net"] > 0, "say": "מרוויחה (נטו מעל 0)"},
                  {"k": "worst", "ok": S["worst"] is not None and (T["worst"] is None or S["worst"] >= T["worst"]), "say": "היום הכי גרוע שלה לא גרוע מזה של הקיימת"},
                  {"k": "exposed", "ok": S["exposed"] <= T["exposed"], "say": "מחזיקה פחות מניות לא נעולות מהקיימת"}]
        ready = days >= SAFE_PROOF_DAYS
        return {"from": t0, "days": round(days, 2), "need": SAFE_PROOF_DAYS, "ready": ready, "ways": out, "checks": checks,
                "proven": ready and all(c["ok"] for c in checks)}

    def safe_view(self, now=None):
        """The safe way's research card in the maker's tab, and whether real money runs it."""
        now = now or time.time()
        key = self._improve_key()
        W = self.winners().get(key) or {}
        return {"key": key, "on": bool(W.get("safe")), "safe": W.get("safe"), "live": bool(W.get("live")), "compare": self.safe_compare(now),
                "rules": {"frac": SAFE_FRAC, "margin": SAFE_MARGIN, "days_left": SAFE_DAYS_LEFT, "prints": SAFE_MAX_PRINTS,
                          "open": SAFE_MAX_OPEN, "day_fills": SAFE_DAY_FILLS}}

    def safe_set(self, on, now=None):
        """The owner's click: real money's maker to the safe way (only once the lab proved it), or back."""
        now = now or time.time()
        key = self._improve_key()
        if not key:
            return {"error": "אין עושה שוק קיים: קודם פותחים ניסוי אמת"}
        Ws = self.winners()
        if on:
            C = self.safe_compare(now)
            if not C["proven"]:
                return {"error": f"עוד אין הוכחה: {C['days']} ימים מתוך {C['need']}" if not C["ready"] else "המעבדה לא הראתה שהיא בטוחה יותר"}
            Ws[key]["safe"] = {"since": now}
        else:
            Ws[key].pop("safe", None)
        self._save_winners(Ws)
        self.__dict__.pop("_view_hit", None)
        log.warning("MAKER SAFE %s", "ON" if on else "OFF")
        return dict(self.safe_view(now), ok=True)

    def _live_avg(self, cid):
        """Real money's price for what it holds in a market (Yes's price; a No holding's as one minus it)."""
        net, avg = 0.0, None
        for d, in self.db.execute("SELECT detail FROM live_trades WHERE key=? AND status='filled' ORDER BY ts", (cid,)).fetchall():
            x = json.loads(d)
            sh, px = float(x.get("shares") or 0), float(x.get("price") or 0)
            dd = sh if x.get("side") == "buy" else -sh
            if abs(net) < 1e-6 or net * dd > 0:
                avg = (abs(net) * (avg or px) + sh * px) / (abs(net) + sh)
            elif abs(dd) > abs(net) + 1e-6:
                avg = px
            net += dd
            if abs(net) < 1e-6:
                avg = None
        return avg

    def _live_pair_cap(self, want, s, net):
        """A market we hold one side of: the other side's bid no higher than makes the pair cost under $1 by SAFE_MARGIN
        (the owner, 27.11.2026, of the Iran ceasefire: Yes bought at 78c and No at 25c, $1.03 for a pair that pays $1)."""
        if abs(net) < 1:
            return
        cid, tick = s["m"]["cid"], s.get("tick") or 0.01
        avg = self._live_avg(cid)
        if avg is None:
            return
        k = (cid, "no") if net > 0 else (cid, "yes")
        if k not in want:
            return
        token, price, n = want[k]
        cap = round(math.floor(((1 - avg if net > 0 else avg) - SAFE_MARGIN) / tick + 1e-9) * tick, 6)
        # (only while the capped order stays in the reward's band: out of it, it earned nothing, and the market's score fell
        #  to its one side's third. The export of 27.11.2026: in the markets whose price had gone against what we held, the
        #  cap took the other side out of the band, and the reward fell from about $1 an hour to $0.17)
        mid = s.get("mid")
        side_mid = (1 - mid) if (mid is not None and net > 0) else mid
        if price > cap and cap > 0.001 and side_mid is not None and side_mid - cap < s["m"]["v"]:
            want[k] = (token, cap, n)

    def _live_paid_rate(self, key):
        """What Polymarket really pays us in each market, a day of our orders in its book (where enough minutes are in)."""
        out = {}
        for cid, mins, paid in self.db.execute("SELECT cid, SUM(minutes), SUM(COALESCE(paid, 0)) FROM live_rew WHERE test=? "
                                               "AND paid IS NOT NULL GROUP BY cid", (key,)).fetchall():
            if (mins or 0) >= MM_PAID_MINUTES:
                out[cid] = (paid or 0) / mins * 1440
        return out

    def _live_safe_want(self, picked, stake, now, key):
        """Real money in the safe way: each market's holding locked (a No bid under one minus what Yes cost, or the
        mirror, for the shares held); new quotes, far out, only in calm markets and under the caps."""
        want = {}
        n_open = sum(1 for c in set(self.live_pick) | {k[0] for k in self.live_orders} if abs(self._live_net(c)) >= 1)
        n_day = self.db.execute("SELECT COUNT(*) FROM live_trades WHERE test=? AND status='filled' AND ts>=?",
                                (key, _day_ts(_day(now)))).fetchone()[0]
        pause = self.__dict__.get("_live_pause") or {}
        for s in picked:
            m, cid, mid, st = s["m"], s["m"]["cid"], s.get("mid"), s.get("st")
            if mid is None or not st or (pause.get(cid, 0) > now and abs(self._live_net(cid)) < 1):
                continue
            tick = s.get("tick") or 0.01
            net = self._live_net(cid)
            if abs(net) >= 1:
                avg = self._live_avg(cid)
                q = avg is not None and lock_quote(mid, m["v"], tick, st["others"], net, avg, [])
                if not q:
                    continue
                if net > 0 and net >= 5:
                    want[(cid, "no")] = (m["no"], round(1 - q["ask"], 6), net)
                elif net < 0 and -net >= 5:
                    want[(cid, "yes")] = (m["yes"], q["bid"], -net)
                continue
            if n_open >= SAFE_MAX_OPEN or n_day >= SAFE_DAY_FILLS or now >= m["end_ts"] - MM_PULL or not self._safe_ok(s, now):
                continue
            q = quote(mid, m["v"], tick, st["others"], 0.0, [], [], SAFE_FRAC)
            if not q:
                continue
            n = stake / (q["bid"] + 1 - q["ask"])
            if n + 1e-9 < m["min_size"]:
                continue
            want[(cid, "yes")] = (m["yes"], q["bid"], n)
            want[(cid, "no")] = (m["no"], round(1 - q["ask"], 6), n)
        return want

    def improve_compare(self, now=None):
        """The four ways of stepping aside, in the lab over the same whole days (from the first midnight after the
        newest of them began: the reward is counted by the day, and a day begun before it would count for the old way
        only): the minutes in the book a market, the reward, what the fills are worth now (the result if the market
        ended, else the middle), the rebates, the net; at a real quote's money ($PILOT_STAKE a market, _at_stake). And
        market by market against "step": a way is better only if its net is higher and it is ahead in at least
        IMPROVE_WIN_SHARE of the markets (two days are few: one lucky market should not decide it)."""
        now = now or time.time()
        frm = max(self.started("mm:" + w) for w in IMPROVE_WAYS)
        t0 = _day_ts(_day(frm)) + (0 if frm == _day_ts(_day(frm)) else 86400)
        days = max(0.0, (now - t0) / 86400)
        f, shares = self._at_stake()
        mids = {r[0]: (r[1], r[2]) for r in self.db.execute("SELECT cid, mid, outcome FROM mm_markets").fetchall()}
        mkts = max(1, len(self.mm))
        out, per = [], {}
        for w in IMPROVE_WAYS:
            by = per.setdefault(w, {})
            mins = rew = 0.0
            for cid, m_, r_ in self.db.execute("SELECT cid, minutes, reward FROM mm_rew WHERE var=? AND day>=?", (w, _day(t0))).fetchall():
                mins += m_ or 0.0
                rew += (r_ or 0.0) * f
                by[cid] = by.get(cid, 0.0) + (r_ or 0.0) * f
            marks = reb = 0.0
            n = 0
            for cid, side, px, sh, rb in self.db.execute("SELECT cid, side, px, sh, rebate FROM mm_fills WHERE var=? AND ts>=?", (w, t0)).fetchall():
                mid, outcome = mids.get(cid, (None, None))
                mark = outcome if outcome is not None else mid
                k = shares(cid, sh)
                x = (fill_pnl(side, px, k, mark) if mark is not None else 0.0) + (rb or 0.0) * (k / sh if sh else 0.0)
                marks += x - (rb or 0.0) * (k / sh if sh else 0.0)
                reb += (rb or 0.0) * (k / sh if sh else 0.0)
                by[cid] = by.get(cid, 0.0) + x
                n += 1
            net = rew + marks + reb
            out.append({"way": w, "name": MM_NAMES[w], "fills": n, "reward": round(rew, 2), "marks": round(marks, 2),
                        "rebates": round(reb, 2), "net": round(net, 2),
                        "per_day": round(net / days, 2) if days >= 0.25 else None,
                        "in_book": round(min(1.0, mins / (mkts * (now - t0) / 60)), 3) if now - t0 >= 3600 else None})
        base = per.get("step", {})
        for x in out:
            if x["way"] == "step":
                continue
            mine = per[x["way"]]
            cids = [c for c in set(base) | set(mine) if abs(mine.get(c, 0.0) - base.get(c, 0.0)) > 1e-9]
            ahead = sum(1 for c in cids if mine.get(c, 0.0) > base.get(c, 0.0))
            x.update(ahead=ahead, markets=len(cids))
        ready = days >= IMPROVE_MIN_DAYS
        step = next(x for x in out if x["way"] == "step")
        good = [x for x in out if x["way"] != "step" and x["net"] > step["net"] and x.get("markets")
                and x["ahead"] / x["markets"] >= IMPROVE_WIN_SHARE]
        best = (max(good, key=lambda x: x["net"])["way"] if good else "step") if ready else None
        return {"from": t0, "days": round(days, 2), "ways": out, "best": best, "ready": ready, "min_days": IMPROVE_MIN_DAYS,
                "win_share": IMPROVE_WIN_SHARE}

    def ab_card(self, now=None):
        """The shadow card "A + B" (see AB_WAYS): each way by the day against "step", and the verdict by its rules."""
        now = now or time.time()
        frm = max(self.started("mm:" + w) for w in AB_JUMP_WAYS)
        t0 = _day_ts(_day(frm)) + (0 if frm == _day_ts(_day(frm)) else 86400)
        end = t0 + AB_DAYS * 86400
        today = _day_ts(_day(now))
        days = [_day(t0 + i * 86400) for i in range(AB_DAYS) if t0 + (i + 1) * 86400 <= min(now, end) + 1e-6]
        f, shares = self._at_stake()
        mids = {r[0]: (r[2] if r[2] is not None else r[1]) for r in self.db.execute("SELECT cid, mid, outcome FROM mm_markets").fetchall()}
        lo, hi = t0, t0 + len(days) * 86400
        mkts = {d: n for d, n in self.db.execute("SELECT day, COUNT(DISTINCT cid) FROM mm_rew WHERE var='step' AND day>=? AND day<? "
                                                 "GROUP BY day", (_day(lo), _day(hi) if hi > lo else _day(lo))).fetchall()}
        W = {}
        for w in AB_WAYS:
            by = {d: {"rew": 0.0, "fills": 0.0, "reb": 0.0, "n": 0, "sh": 0.0} for d in days}
            for d, r_ in self.db.execute("SELECT day, SUM(reward) FROM mm_rew WHERE var=? AND day>=? AND day<? GROUP BY day",
                                         (w, _day(lo), _day(hi) if hi > lo else _day(lo))).fetchall():
                if d in by:
                    by[d]["rew"] += (r_ or 0.0) * f
            held = {}
            for ts, cid, side, px, sh, rb, m1d in self.db.execute("SELECT ts, cid, side, px, sh, rebate, m1d FROM mm_fills WHERE var=? "
                                                                   "AND ts>=? AND ts<?", (w, lo, hi)).fetchall():
                d = _day(ts)
                if d not in by or not sh:
                    continue
                k = shares(cid, sh)
                mark = mids.get(cid)
                v = m1d * k / sh if m1d is not None else (fill_pnl(side, px, k, mark) if mark is not None else 0.0)
                by[d]["fills"] += v
                by[d]["reb"] += (rb or 0.0) * k / sh
                by[d]["n"] += 1
                by[d]["sh"] += k
                held[cid] = held.get(cid, 0.0) + (k if side == "buy" else -k)
            hd = sum(abs(n) * (mids[c] if n > 0 else 1 - mids[c]) for c, n in held.items() if mids.get(c) is not None)
            rows = []
            for d in days:
                x = by[d]
                lab = x["rew"] + x["fills"] + x["reb"]
                scale = AB_MARKETS / max(1, mkts.get(d) or 1)
                real = (x["rew"] * AB_REWARD_REAL + x["fills"] * AB_FILL_REAL + x["reb"]) * scale
                rows.append({"day": d, "reward": round(x["rew"], 2), "fills": round(x["fills"], 2), "rebates": round(x["reb"], 2),
                             "n": x["n"], "net": round(lab, 2), "real": round(real, 2)})
            sh_all = sum(by[d]["sh"] for d in days)
            fl_all = sum(by[d]["fills"] for d in days)
            nm = sum(mkts.get(d) or 0 for d in days) / max(1, len(days))
            W[w] = {"way": w, "name": MM_NAMES[w], "days": rows, "net": round(sum(r["net"] for r in rows), 2),
                    "real": round(sum(r["real"] for r in rows), 2), "fills_n": sum(r["n"] for r in rows),
                    "loss_cents": round(-fl_all / sh_all * 100 * AB_FILL_REAL, 2) if sh_all else (0.0 if days else None),
                    "worst": min((r["real"] for r in rows), default=None),
                    "held": round(hd / max(1.0, nm) * AB_MARKETS, 2) if nm else None}

        def lower(xs):
            if len(xs) < 2:
                return None
            rnd = random.Random(7)
            ms = sorted(sum(rnd.choice(xs) for _ in xs) / len(xs) for _ in range(AB_BOOT))
            return round(ms[int(0.10 * AB_BOOT)], 2)
        base = {r["day"]: r["net"] for r in W["step"]["days"]}
        for w in AB_WAYS[1:]:
            x = W[w]
            diff = [r["net"] - base.get(r["day"], 0.0) for r in x["days"]]
            x["diff"] = round(sum(diff), 2)
            x["diff_lower"] = lower(diff)
            x["real_lower"] = lower([r["real"] for r in x["days"]])
            x["checks"] = [{"k": "better", "v": x["diff_lower"], "ok": x["diff_lower"] is not None and x["diff_lower"] > 0},
                           {"k": "earns", "v": x["real_lower"], "ok": x["real_lower"] is not None and x["real_lower"] > 0},
                           {"k": "loss", "v": x["loss_cents"], "ok": x["loss_cents"] is not None and x["loss_cents"] <= AB_MAX_LOSS_CENTS},
                           {"k": "worst", "v": x["worst"], "ok": x["worst"] is not None and x["worst"] >= AB_WORST_DAY},
                           {"k": "held", "v": x["held"], "ok": x["held"] is not None and x["held"] <= AB_MAX_HELD}]
            x["pass"] = all(c["ok"] for c in x["checks"])
        done = len(days) >= AB_DAYS
        good = [W[w] for w in AB_WAYS[1:] if W[w].get("pass")]
        verdict = ("go" if good else "no") if done else ("waiting" if not days else "collecting")
        return {"start": t0, "end": end, "days": len(days), "need": AB_DAYS, "verdict": verdict,
                "best": max(good, key=lambda x: x["diff"])["way"] if done and good else None,
                "ways": [W[w] for w in AB_WAYS], "now": now, "today": today,
                "rules": {"days": AB_DAYS, "reward_real": AB_REWARD_REAL, "fill_real": AB_FILL_REAL, "markets": AB_MARKETS,
                          "max_loss_cents": AB_MAX_LOSS_CENTS, "worst_day": AB_WORST_DAY, "max_held": AB_MAX_HELD}}

    def _improve_key(self):
        """The live maker the button improves: the one switched to real money, else the one made for it."""
        W = self.winners()
        mm = [k for k in W if k.startswith("mm:")]
        return next((k for k in mm if W[k].get("live")), None) or next((k for k in mm if W[k].get("pilot")), None) or (mm[0] if mm else None)

    def improve_effect(self, key, W, now):
        """Did the click improve it, in real money (the owner, 27.11.2026, having clicked: "check whether it really
        improved")? A day of it before the click (the whole days since it began) against the time since, each a day:
        the reward counted, what its fills are worth now, the net, and the share of the time in the book. Judged once
        IMPROVE_JUDGE_HOURS of it are in."""
        imp = (W or {}).get("improve")
        if not imp:
            return None
        since, n = imp["since"], int(W.get("markets") or LIVE_MM_MARKETS)
        first = W.get("first_live") or since
        d0 = _day_ts(_day(first)) + (0 if first == _day_ts(_day(first)) else 86400)
        d1 = _day_ts(_day(since))
        mids = {c: (s.get("mid")) for c, s in self.mm.items()}

        def fills(a, b):
            out = 0.0
            for cid, detail in self.db.execute("SELECT key, detail FROM live_trades WHERE test=? AND status='filled' AND ts>=? AND ts<?",
                                               (key, a, b)).fetchall():
                x, mid = json.loads(detail), mids.get(cid)
                if mid is not None:
                    yes = x.get("side") in ("buy", "yes")
                    out += fill_pnl("buy" if yes else "sell", float(x.get("price") or 0), float(x.get("shares") or 0), mid)
            return out
        before = None
        if d1 > d0:
            days = (d1 - d0) / 86400
            rew, mins = self.db.execute("SELECT COALESCE(SUM(predicted), 0), COALESCE(SUM(minutes), 0) FROM live_rew WHERE test=? AND day>=? AND day<?",
                                        (key, _day(d0), _day(d1))).fetchone()
            f = fills(d0, d1)
            before = {"days": round(days, 2), "reward": round(rew / days, 2), "fills": round(f / days, 2), "net": round((rew + f) / days, 2),
                      "in_book": round(min(1.0, mins / (n * 1440 * days)), 3)}
        a = max(since, (self.db.execute("SELECT MIN(hour) FROM live_hour WHERE test=? AND hour>=?", (key, since // 3600 * 3600)).fetchone()[0] or now))
        rew, mins = self.db.execute("SELECT COALESCE(SUM(predicted), 0), COALESCE(SUM(minutes), 0) FROM live_hour WHERE test=? AND hour>=?",
                                    (key, a // 3600 * 3600)).fetchone()
        hours = (now - since) / 3600
        span = max(1.0, now - a) / 86400
        f = fills(since, now + 1)
        after = {"hours": round(hours, 1), "reward": round(rew / span, 2), "fills": round(f / max(hours / 24, 1 / 24), 2),
                 "net": round(rew / span + f / max(hours / 24, 1 / 24), 2), "in_book": round(min(1.0, mins / (n * span * 1440)), 3)
                 if now - a >= 1800 else None}
        verdict = None
        if before and hours >= IMPROVE_JUDGE_HOURS:
            verdict = "better" if after["net"] > before["net"] else "worse"
        return {"before": before, "after": after, "judge_hours": IMPROVE_JUDGE_HOURS, "progress": round(min(1.0, hours / IMPROVE_JUDGE_HOURS), 3),
                "verdict": verdict}

    def improve_view(self, now=None):
        """The card "improving the one that runs": what was found, the lab's comparison, what the button changes, and
        whether it is on."""
        now = now or time.time()
        # (1.551: each part behind the researches' lock on its own: the card's whole was the longest hold left, ~3.5-4 s)
        with self.lock:
            C = self.improve_compare(now)
        with self.lock:
            key = self._improve_key()
            W = self.winners().get(key) or {}
        imp = W.get("improve")
        with self.lock:
            bad = sorted(self._live_bad(key, now)) if key else []
        with self.lock:
            effect = self.improve_effect(key, W, now) if key else None
        with self.lock:
            names = {c: (self.mm.get(c) or {}).get("m", {}).get("q") or c for c in bad}
        lead = max((x for x in C["ways"] if x["way"] != "step"), key=lambda x: x["net"], default=None)
        step = next((x for x in C["ways"] if x["way"] == "step"), None)
        return {"key": key, "name": W.get("name"), "live": bool(W.get("live")), "on": bool(imp), "improve": imp, "compare": C,
                "effect": effect,
                "lead": lead and step and {"way": lead["way"], "name": lead["name"], "by": round(lead["net"] - step["net"], 2)},
                "newer": bool(imp and C["best"] and C["best"] != imp.get("way")), "now": now,
                "bad": [{"cid": c, "q": names[c]} for c in bad],
                "rules": {"pull_days": IMPROVE_PULL_DAYS, "bad_fills": IMPROVE_BAD_FILLS, "bad_hours": IMPROVE_BAD_HOURS,
                          "rank_days": PILOT_RANK_DAYS, "pull_now": MM_PULL / 86400}}

    def improve_set(self, on, now=None):
        """The owner's click: the live maker improved (the best way the lab knows now, and the rules above), or back as
        it was."""
        now = now or time.time()
        key = self._improve_key()
        if not key:
            return {"error": "אין עושה שוק קיים לשפר: קודם פותחים ניסוי אמת"}
        Ws = self.winners()
        if on:
            C = self.improve_compare(now)
            if Ws[key].get("improve") and not (C["best"] and C["best"] != Ws[key]["improve"].get("way")):
                return {"error": "כבר משופרת: אין כרגע מה לשפר"}
            Ws[key]["improve"] = {"since": now, "way": C["best"] or (key[3:] if key[3:] in IMPROVE_WAYS else "step"),
                                  "chosen_on_days": C["days"], "ready": C["ready"]}
        else:
            Ws[key].pop("improve", None)
            Ws[key]["improve_until"] = now
        self._save_winners(Ws)
        self.__dict__.pop("_view_hit", None)
        log.warning("MAKER IMPROVE %s: %s", "ON" if on else "OFF", Ws[key].get("improve"))
        return dict(self.improve_view(now), ok=True)

    def _live_way(self, var, W):
        """The way whose quote real money follows: the brain's (one tick behind the best price, while that is on), or the
        improved one's, if the owner improved it."""
        B = (W or {}).get("brain")
        if B:
            if BRAIN_LIVE_WAY:
                return BRAIN_LIVE_WAY
            return "near" if (B.get("use") or {}).get("near") else "step"
        way = ((W or {}).get("improve") or {}).get("way")
        return way if way in {v[0] for v in MM_VARIANTS} else var

    def _live_bad(self, key, now):
        """The markets whose real fills lost IMPROVE_BAD_FILLS times in the last IMPROVE_BAD_HOURS hours (their worth by
        the middle now): they rest."""
        bad = {}
        for cid, detail in self.db.execute("SELECT key, detail FROM live_trades WHERE test=? AND status='filled' AND ts>=?",
                                           (key, now - IMPROVE_BAD_HOURS * 3600)).fetchall():
            x = json.loads(detail)
            s = self.mm.get(cid) or {}
            mid = s.get("mid")
            if mid is None:
                continue
            yes = x.get("side") in ("buy", "yes")
            if fill_pnl("buy" if yes else "sell", float(x.get("price") or 0), float(x.get("shares") or 0), mid) < 0:
                bad[cid] = bad.get(cid, 0) + 1
        return {c for c, n in bad.items() if n >= IMPROVE_BAD_FILLS}

    def _live_net_score(self, now, paid=None):
        """Each market's net over the last PILOT_RANK_DAYS: the reward Polymarket really pays us there (paid: a day's, from
        _live_paid_rate) or else the lab's ("step"'s), with its fills' worth and its rebates in the lab."""
        since = now - PILOT_RANK_DAYS * 86400
        f, shares = self._at_stake()
        score = {c: (r or 0.0) * f for c, r in self.db.execute(
            "SELECT cid, SUM(reward) FROM mm_rew WHERE var='step' AND day>=? GROUP BY cid", (_day(since),)).fetchall()}
        for c, rate in (paid or {}).items():
            score[c] = rate * PILOT_RANK_DAYS
        for cid, side, px, sh, rb in self.db.execute("SELECT cid, side, px, sh, rebate FROM mm_fills WHERE var='step' AND ts>=?", (since,)).fetchall():
            mid = (self.mm.get(cid) or {}).get("mid")
            k = shares(cid, sh)
            score[cid] = (score.get(cid) or 0.0) + (fill_pnl(side, px, k, mid) if mid is not None else 0.0) + (rb or 0.0) * (k / sh if sh else 0.0)
        return score

    def _live_held(self, W):
        """Real money's own stop that holds a live maker too (the day's loss limit, or Polymarket refusing orders from
        where the machine is): the stop's record, or None. The owner, 25.11.2026: real money had stopped that morning
        on the day's loss limit, a record that stays till real money is switched on again; that afternoon he switched
        the trial on, by its own switch and its own confirmation, and it sent nothing and said nothing. A stop made
        BEFORE the maker's switch no longer holds it: the switch is the later word. One made after it does, and so
        does a refusal by where the machine is, whenever it was read."""
        t = self.trader
        stop = t.stopped() if t else None
        if not stop:
            return None
        if not isinstance(stop, dict):
            return {"reason": "stop"}
        ts = stop.get("ts")
        if stop.get("reason") == "region" or ts is None or float(ts) >= float((W or {}).get("live_since") or 0):
            return stop
        return None

    def live_off(self, why, now=None):
        """Every live maker off and its orders out of the books (the owner's stop button for real money stops this
        too: until 25.11.2026 it took the orders out and the maker put them back a minute later)."""
        now = now or time.time()
        Ws, off = self.winners(), []
        for key, W in Ws.items():
            if key.startswith("mm:") and W.get("live"):
                W.update(live=False, live_until=now, ended={"ts": now, "why": why})
                off.append(key)
        if off:
            self._save_winners(Ws)
            self._live_cancel_all(now)
            self.__dict__.pop("_view_hit", None)
            log.warning("LIVE MAKERS OFF (%s): %s", why, off)
        return off

    def _live_pick(self, var, W, stake, now):
        """The markets real money quotes in (the lock held): those of the last minute stay while they pay and the quote
        meets their least size (no hopping from market to market, which would leave shares behind in each); room is
        filled, for a trial, by the reward the paper's same way earned there in PILOT_RANK_DAYS, and for a winner by the
        largest pools."""
        if W.get("brain"):
            return self._brain_pick(var, W, stake, now)
        n = int(W.get("markets") or LIVE_MM_MARKETS)
        held = {k[0] for k in list(self.live_orders)}
        paid = self._live_paid_rate("mm:" + var)
        qv = self._live_way(var, W)
        frac = {v[0]: v[1] for v in MM_VARIANTS}[qv]
        imp = W.get("improve")
        pull = IMPROVE_PULL_DAYS * 86400 if imp else MM_PULL

        def fits(s):
            m, q = s["m"], s["v"][qv]["quote"]
            shares = stake / ((q["bid"] + 1 - q["ask"]) if q else max(0.5, 1 - 2 * frac * m["v"]))
            return m["rate"] > 0 and shares + 1e-9 >= m["min_size"] and now < m["end_ts"] - pull

        if W.get("safe"):  # (the safe way: every market holding something stays till it's locked; then calm ones)
            hold = [c for c in self.mm if abs(self._live_net(c)) >= 1]
            net = self._live_net_score(now, paid)
            keep = hold + [c for c in self.live_pick if c in self.mm and c not in hold and fits(self.mm[c]) and self._safe_ok(self.mm[c], now)]
            more = sorted((s for c, s in self.mm.items() if c not in keep and fits(s) and self._safe_ok(s, now)),
                          key=lambda s: -(net.get(s["m"]["cid"]) or 0.0))
            keep += [s["m"]["cid"] for s in more[:max(0, n - len(keep))]]
            self.live_pick = keep
            return [self.mm[c] for c in keep]
        if imp:  # (improved: by the net in the lab, the losing ones let go, the ones whose real fills lost resting)
            net = self._live_net_score(now, paid)
            out = self._live_bad("mm:" + var, now)
            keep = [c for c in self.live_pick if c in self.mm and c not in out and (net.get(c) or 0.0) >= 0 and fits(self.mm[c])][:n]
            more = sorted((s for c, s in self.mm.items() if c not in keep and c not in out and fits(s) and (net.get(c) or 0.0) > 0),
                          key=lambda s: -net.get(s["m"]["cid"], 0.0))
            keep += [s["m"]["cid"] for s in more[:n - len(keep)]]
            self.live_pick = keep
            return [self.mm[c] for c in keep]
        keep = [c for c in self.live_pick if c in self.mm and (c in held or fits(self.mm[c]))][:n]
        if len(keep) < n:
            if W.get("pilot"):
                rank = dict(self.db.execute("SELECT cid, SUM(reward) FROM mm_rew WHERE var=? AND day>=? GROUP BY cid",
                                            (var, _day(now - PILOT_RANK_DAYS * 86400))).fetchall())
                rank.update({c: r * PILOT_RANK_DAYS for c, r in paid.items()})  # (what it really pays, where known)
                score = lambda s: rank.get(s["m"]["cid"]) or 0.0
            else:
                score = lambda s: s["m"]["rate"]
            more = sorted((s for c, s in self.mm.items() if c not in keep and fits(s) and score(s) > 0), key=lambda s: -score(s))
            keep += [s["m"]["cid"] for s in more[:n - len(keep)]]
        self.live_pick = keep
        return [self.mm[c] for c in keep]

    def _live_score(self, key, now):
        """The reward the minute that passed should pay our real orders, the paper's way on the real book: only orders
        that rested through all of it (there at the read before, still there now), their shares left, our own taken
        out of the others' score."""
        last, self._live_at = self.__dict__.get("_live_at"), now
        self._live_shares = {}
        if not last or now - last > MM_GAP:
            return
        mins, by = (now - last) / 60, {}
        for (cid, side), o in list(self.live_orders.items()):
            if o.get("since", now) > last or o.get("out"):  # (1.500: an order whose cancel is unconfirmed earns nothing known)
                continue
            by.setdefault(cid, []).append((o["price"] if side == "yes" else round(1 - o["price"], 6),
                                           o["shares"] - o["matched"], "bid" if side == "yes" else "ask"))
        with self.lock:
            for cid, orders in by.items():
                s = self.mm.get(cid)
                if not s or s["t"] != now or not s.get("st"):
                    continue
                share = live_share(s["st"], s["m"]["v"], s["m"]["min_size"], orders)
                self._live_shares[cid] = share
                ep = self._rs["open"].get(cid)
                if ep is not None:
                    ep["rew"] += share * s["m"]["rate"] * mins / 1440
                ep = self._rs.setdefault("cr_open", {}).get(cid)
                if ep is not None:
                    ep["rew"] += share * s["m"]["rate"] * mins / 1440
                zero = self.__dict__.setdefault("_live_zero", {})
                zero[cid] = zero.get(cid, 0) + 1 if share <= 0 else 0
                if zero[cid] >= MM_ZERO_MINUTES:  # (in the book and earning nothing)
                    part = [o for k, o in list(self.live_orders.items()) if k[0] == cid and o.get("matched", 0) > 0]
                    if part:  # (a part of it filled, what is left under the least size: a fresh, whole one in its place)
                        for o in part:
                            o["refresh"] = True
                    else:  # (out of the book for a while)
                        self.__dict__.setdefault("_live_pause", {})[cid] = now + MM_ZERO_PAUSE
                        self._pause_why[cid] = "no_reward"
                    zero[cid] = 0
                self.db.execute("INSERT INTO live_rew (test, cid, day, minutes, predicted) VALUES (?,?,?,?,?) ON CONFLICT(test, cid, day) "
                                "DO UPDATE SET minutes=minutes+excluded.minutes, predicted=predicted+excluded.predicted",
                                (key, cid, _day(now), mins, share * s["m"]["rate"] * mins / 1440))
                self.db.execute("INSERT INTO live_hour VALUES (?,?,?,?) ON CONFLICT(test, hour) "
                                "DO UPDATE SET minutes=minutes+excluded.minutes, predicted=predicted+excluded.predicted",
                                (key, now // 3600 * 3600, mins, share * s["m"]["rate"] * mins / 1440))
            self.db.commit()

    def _live_reads(self, key, now):
        """Polymarket's own word, set beside ours: the share of each pool it says our orders hold now, and what it paid
        for each of the last days (a day's payment comes after the day ends). Never in the trading's way: a read that
        fails is noted and tried again at its next time."""
        t = self.trader
        if self._live_shares and hasattr(t, "reward_shares") and now - self.__dict__.get("_share_at", 0) >= SHARE_EVERY:
            self._share_at = now
            try:
                theirs = {str(k).lower(): float(v) for k, v in (t.reward_shares() or {}).items()}  # (percent of the pool)
                with self.lock:
                    for cid, mine in self._live_shares.items():
                        self.db.execute("UPDATE live_rew SET mine=COALESCE(mine, 0)+?, theirs=COALESCE(theirs, 0)+?, n=COALESCE(n, 0)+1 "
                                        "WHERE test=? AND cid=? AND day=?", (mine, theirs.get(cid.lower(), 0.0) / 100, key, cid, _day(now)))
                    self.db.commit()
            except Exception as e:
                self._note("live", False, f"reward shares: {e}")
        if hasattr(t, "reward_paid") and now - self.__dict__.get("_paid_at", 0) >= PAID_EVERY:
            try:
                for back in range(3):
                    day = _day(now - back * 86400)
                    cids = [r[0] for r in self.db.execute("SELECT cid FROM live_rew WHERE test=? AND day=?", (key, day)).fetchall()]
                    if not cids:
                        continue
                    self._paid_at = now  # (from the first day there is something to ask about)
                    paid = {str(k).lower(): float(v) for k, v in (t.reward_paid(day) or {}).items()}
                    with self.lock:
                        was = self.db.execute("SELECT COALESCE(SUM(paid), 0) FROM live_rew WHERE test=? AND day=?", (key, day)).fetchone()[0]
                        for cid in cids:
                            self.db.execute("UPDATE live_rew SET paid=? WHERE test=? AND cid=? AND day=?", (paid.get(cid.lower(), 0.0), key, cid, day))
                        got = self.db.execute("SELECT COALESCE(SUM(paid), 0) FROM live_rew WHERE test=? AND day=?", (key, day)).fetchone()[0]
                        if day == _day(now) and got - was >= 0.005:  # (the day's chart steps up the moment it is read)
                            self.db.execute("INSERT INTO live_events VALUES (?,?,?,?)", (key, now, "reward", round(got - was, 4)))
                        self.db.commit()
            except Exception as e:
                self._note("live", False, f"rewards paid: {e}")

    def live_real(self, key, now):
        """Real money's own record for a maker: by day, the minutes its orders rested, the reward they should have
        earned (our count) and what Polymarket paid; the shares each says we held; the real fills, valued at their
        market's result or its middle now. "predicted"/"paid"/"ratio" are over days that ended and whose payment was
        read, so the two are the same days."""
        today, days = _day(now), {}
        mine = theirs = n = 0
        for cid, day, mins, pred, a, b, c, paid in self.db.execute(
                "SELECT cid, day, minutes, predicted, mine, theirs, n, paid FROM live_rew WHERE test=?", (key,)).fetchall():
            d = days.setdefault(day, {"day": day, "minutes": 0.0, "predicted": 0.0, "paid": None, "done": day < today})
            d["minutes"] += mins or 0
            d["predicted"] += pred or 0
            if paid is not None:
                d["paid"] = (d["paid"] or 0.0) + paid
            mine, theirs, n = mine + (a or 0), theirs + (b or 0), n + (c or 0)
        done = [d for d in days.values() if d["done"] and d["paid"] is not None]
        marks = {r[0]: (r[2] if r[2] is not None else r[1]) for r in self.db.execute("SELECT cid, mid, outcome FROM mm_markets").fetchall()}
        pnl, fills = 0.0, 0
        for cid, detail in self.db.execute("SELECT key, detail FROM live_trades WHERE test=? AND status='filled'", (key,)).fetchall():
            x = json.loads(detail)
            fills += 1
            if marks.get(cid) is not None:
                pnl += fill_pnl(x.get("side"), float(x.get("price") or 0), float(x.get("shares") or 0), marks[cid])
        pred, paid = sum(d["predicted"] for d in done), sum(d["paid"] for d in done)
        paid_all = sum(d["paid"] or 0.0 for d in days.values())
        return {"days": [dict(d, minutes=round(d["minutes"]), predicted=round(d["predicted"], 2),
                              paid=None if d["paid"] is None else round(d["paid"], 2))
                         for d in sorted(days.values(), key=lambda d: d["day"], reverse=True)[:10]],
                "days_done": len(done), "predicted": round(pred, 2), "paid": round(paid, 2), "ratio": round(paid / pred, 3) if pred > 0 else None,
                "predicted_all": round(sum(d["predicted"] for d in days.values()), 2), "paid_all": round(paid_all, 2),
                "minutes": round(sum(d["minutes"] for d in days.values())),
                "share_mine": round(mine / n, 4) if n else None, "share_theirs": round(theirs / n, 4) if n else None, "share_n": n,
                "fills": fills, "fills_pnl": round(pnl, 2), "net": round(paid_all + pnl, 2)}

    LEDGER_ROWS = 300

    def live_ledger(self, key, now):
        """The real maker's own book, for its tab (the owner, 25.11.2026: "a new tab, Market maker (live): the summary
        cards, the strategy with its switch, a graph of the profits, under it what is on the way now, and the table of
        trades"). Every real order of it with its market's name and what it made: a fill in a market that ended, its
        result ("settled"); in one still running, its value at the market's middle now ("open": on the way, not money
        yet). The graph's points: the rewards Polymarket paid, at the end of their day, and the settled fills, summed.
        net = rewards paid + settled + open, the same sum the trial's stop counts (live_real)."""
        marks = {r[0]: r[1:] for r in self.db.execute("SELECT cid, q, mid, outcome, end_ts FROM mm_markets").fetchall()}
        rows = self.db.execute("SELECT ts, key, detail, cost, status, error FROM live_trades WHERE test=? AND status != 'merged' ORDER BY ts",
                               (key,)).fetchall()
        trades, events, pos = [], [], {}
        done = on_way = spent = 0.0
        fills = settled = wins = 0
        # What really came into the wallet (the owner, 25.11.2026: "one more, final card: the total money that came into
        # the wallet: the profits that came in at 01:00, if they did, and the losses if there were any; the real and final
        # figure, so that at the end of each week we know how much really came in, everything included"): the rewards
        # of days that have ended (Polymarket pays a day's reward at midnight UTC) and the fills whose market ended.
        # Not in it: today's reward, still being counted, and shares in markets still running.
        week_from, week = now - 7 * 86400, 0.0
        # (and today's, from midnight UTC, 01:00 in Israel, when Polymarket pays the day before: the owner, 26.11.2026,
        #  "the leftmost card should start over each day at one, the moment Poly transfers the money, so I see the total and
        #  the day's")
        day0, done_day, fills_day = _day_ts(_day(now)), 0.0, 0
        # (the owner, 26.11.2026, the four cards: "the day's net, rewards and fills included; the month's return on the
        #  money, out of how much and how much on each dollar bought; the day's loss: the number of fills and their money,
        #  in the minus and red, since they are what I lose; and the total that came into the wallet". A fill of today
        #  counts with its result if its market ended, else with its value at the market's middle now.)
        pnl_day, month_from = 0.0, now - 30 * 86400
        m_fills = m_spent = 0.0
        for ts, cid, detail, cost, status, error in rows:
            x = json.loads(detail)
            q, mid, outcome, end_ts = marks.get(cid) or (None, None, None, None)
            yes = x.get("side") in ("buy", "yes")
            t = {"ts": ts, "cid": cid, "q": q or cid, "yes": yes, "price": x.get("price"), "shares": x.get("shares"), "cost": round(cost or 0.0, 2),
                 "sold": x.get("sold"), "by": x.get("by"),
                 "status": status, "error": error, "pnl": None, "state": None, "mid": x.get("mid"), "end_ts": end_ts,
                 "won": None if outcome is None else bool(outcome >= 0.5) == yes}
            if status == "filled":
                fills += 1
                fills_day += ts >= day0
                spent += cost or 0.0
                m_spent += (cost or 0.0) if ts >= month_from else 0.0
                sh = float(x.get("shares") or 0)
                mark = outcome if outcome is not None else mid
                pnl = fill_pnl("buy" if yes else "sell", float(x.get("price") or 0), sh, mark) if mark is not None else None
                t.update(pnl=None if pnl is None else round(pnl, 2), state="settled" if outcome is not None else "open")
                pnl_day += (pnl or 0.0) if ts >= day0 else 0.0
                m_fills += (pnl or 0.0) if ts >= month_from else 0.0
                if outcome is not None:
                    done += pnl
                    settled += 1
                    wins += pnl > 0
                    events.append((ts, pnl))
                    week += pnl if ts >= week_from else 0.0
                    done_day += pnl if ts >= day0 else 0.0
                else:
                    P = pos.setdefault(cid, {"cid": cid, "q": q or cid, "net": 0.0, "cost": 0.0, "pnl": 0.0, "mid": mid, "fills": 0,
                                             "end_ts": end_ts})
                    P["net"] += sh if yes else -sh
                    P["cost"] += cost or 0.0
                    P["pnl"] += pnl or 0.0
                    P["fills"] += 1
                    on_way += pnl or 0.0
            trades.append(t)
        rewards = paid_in = m_rew = 0.0
        paid_days, today = 0, _day(now)
        rew_day = {}
        day_minutes = self.db.execute("SELECT COALESCE(SUM(minutes), 0) FROM live_rew WHERE test=? AND day=?", (key, today)).fetchone()[0]
        for day, paid in self.db.execute("SELECT day, SUM(paid) FROM live_rew WHERE test=? AND paid IS NOT NULL GROUP BY day", (key,)).fetchall():
            if paid:
                rewards += paid
                rew_day[day] = paid
                m_rew += paid if _day_ts(day) + 86400 > month_from else 0.0
                events.append((min(now, _day_ts(day) + 86400), paid))
                if day < today:  # (a day that ended: its reward was paid at its midnight)
                    paid_in += paid
                    paid_days += 1
                    week += paid if _day_ts(day) + 86400 >= week_from else 0.0
        events.sort()
        W = self.winners().get(key) or {}
        start = min([e[0] for e in events] + [W.get("first_live") or now])
        began = min([r[0] for r in rows] + [start])
        m_days = max(1, min(30, -(-(now - max(began, month_from)) // 86400)))
        series, cum = [[start, 0.0]], 0.0
        for ts, v in events:
            cum += v
            series.append([ts, round(cum, 2)])
        if events:
            series.append([now, round(cum, 2)])
        mine = [o for o in list(self.live_orders.values()) if (o.get("test") or key) == key]
        # The two charts (the owner, 27.11.2026: "one chart within the day that is updated on every reward or fill, and
        # one by the day that is updated every day at one in the morning"). Today's: each reward the moment it was read
        # and each fill the moment it was made, at what it is worth now ("temp" while its market runs: what it costs
        # can still change); the reward counted before the moments were kept stands at the day's start. By the day:
        # the reward, the fills of that day at what they are worth now, the part of them still running, the net.
        fills_today = [{"ts": t["ts"], "kind": "fill", "amount": round(t["pnl"] or 0.0, 2), "temp": t["state"] == "open", "q": t["q"],
                        "yes": t["yes"], "price": t["price"], "shares": t["shares"], "sold": t.get("sold")}
                       for t in trades if t["status"] == "filled" and t["ts"] >= day0]
        rew_ev = [{"ts": r[0], "kind": "reward", "amount": round(r[1], 4)} for r in self.db.execute(
            "SELECT ts, amount FROM live_events WHERE test=? AND kind='reward' AND ts>=? ORDER BY ts", (key, day0)).fetchall()]
        before = max(0.0, (rewards - paid_in) - sum(e["amount"] for e in rew_ev))
        intraday = {"from": day0, "now": now, "base": round(before, 2),
                    "events": sorted(rew_ev + fills_today, key=lambda e: e["ts"])}
        # A day closes at its turn and stays closed (the owner, 28.11.2026: "until yesterday the chart showed two days in
        # profit, and now only the first, and minus 10 on a day we never reached"): till 1.467 each day's fills were worth
        # what they are worth NOW, so a day that ended went on moving with the prices. Now as a broker's daily result: a
        # day is its rewards, its fills at their market's price at the day's close, and the move that day of what was
        # held from before (day_marks: each market's price kept at each turn; a day from before they were kept takes the
        # first kept after it; today, and a day not kept yet, the price now: "temp" while that is so and the market runs).
        closes = {}
        for day, cid, mid in self.db.execute("SELECT day, cid, mid FROM day_marks").fetchall():
            closes.setdefault(day, {})[cid] = mid
        kept = sorted(closes)

        def close(cid, day):
            q, mid, outcome, end_ts = marks.get(cid) or (None, None, None, None)
            if day < today:
                for d in kept:
                    if d >= day and closes[d].get(cid) is not None:
                        return closes[d][cid], False
            mark = outcome if outcome is not None else mid
            return mark, outcome is None
        by_day = {}
        for t in trades:
            if t["status"] != "filled":
                continue
            sh, px = float(t["shares"] or 0), float(t["price"] or 0)
            sign = sh if t["yes"] else -sh
            d0 = _day(t["ts"])
            by_day.setdefault(d0, {"fills": 0.0, "temp": 0.0, "n": 0})["n"] += 1
            prev, d = None, _day_ts(d0)
            while d <= _day_ts(today):
                k = _day(d)
                m, open_ = close(t["cid"], k)
                if m is None:
                    break
                x = (m - (px if prev is None else prev)) * sign
                D = by_day.setdefault(k, {"fills": 0.0, "temp": 0.0, "n": 0})
                D["fills"] += x
                D["temp"] += x if open_ else 0.0
                prev, d = m, d + 86400
        first = min([_day(r[0]) for r in rows] + list(rew_day) + [today])
        daily, d = [], _day_ts(first)
        while d <= _day_ts(today):
            k = _day(d)
            D = by_day.get(k) or {"fills": 0.0, "temp": 0.0, "n": 0}
            daily.append({"day": k, "from": d, "reward": round(rew_day.get(k, 0.0), 2), "fills": round(D["fills"], 2),
                          "temp": round(D["temp"], 2), "n": D["n"], "net": round(rew_day.get(k, 0.0) + D["fills"], 2), "today": k == today})
            d += 86400
        # (today's move of the shares held from before today: in today's result, as a broker's, and at the end of today's line)
        held = round(((by_day.get(today) or {}).get("fills") or 0.0) - pnl_day, 2)
        intraday["held"] = held
        return {"trades": trades[::-1][:self.LEDGER_ROWS], "orders": len(rows), "series": series, "intraday": intraday, "daily": daily,
                "wallet": {"total": round(paid_in + done, 2), "rewards": round(paid_in, 2), "fills": round(done, 2), "days": paid_days,
                           "week": round(week, 2), "today": round(rewards - paid_in, 2),
                           "day": round(rewards - paid_in + done_day, 2), "day_fills": fills_day, "day_from": day0,
                           "day_fills_pnl": round(pnl_day, 2), "day_held": held, "day_net": round(rewards - paid_in + pnl_day + held, 2),
                           "day_minutes": round(day_minutes, 1)},
                "month": {"net": round(m_rew + m_fills, 2), "spent": round(m_spent, 2), "days": int(m_days)},
                "rewards": round(rewards, 2), "settled_pnl": round(done, 2), "open_pnl": round(on_way, 2),
                "net": round(rewards + done + on_way, 2), "spent": round(spent, 2), "fills": fills, "settled": settled, "wins": wins,
                "positions": sorted(({"cid": P["cid"], "q": P["q"], "net": round(P["net"], 1), "cost": round(P["cost"], 2),
                                      "pnl": round(P["pnl"], 2), "mid": P["mid"], "fills": P["fills"], "end_ts": P["end_ts"]}
                                     for P in pos.values()),
                                    key=lambda P: P["pnl"]),
                "resting": len(mine), "stuck": sum(1 for o in mine if o.get("out")),
                "resting_money": round(sum(o["price"] * max(0.0, o["shares"] - o["matched"]) for o in mine), 2)}

    def live_markets(self, key, now, book=None):
        """The real maker's markets one by one, for its tab (the owner, 25.11.2026, the trial running: "I don't really
        understand what goes on there, what the strategy does and how it works: I want to see exactly why we got in,
        how long till it closes, what we got, what we lost, the status and everything"). Each market it quotes in, or
        holds shares or an order in: where its book stands (the middle, the best prices, the reward's band), what the
        maker does there now and why ("state"), each side's order or why there is none, the reward (the pool, our
        share, what we counted and what was paid), what was bought, and when the market ends."""
        var = key[3:]
        W = self.winners().get(key) or {}
        live = bool(W.get("live"))
        stake = float(W.get("stake") or STAKES["mm"])
        cool = {v[0]: v[2] for v in MM_VARIANTS}.get(var) or 0
        cap = MM_EXPOSURE * stake / MM_CAPITAL
        book = book or self.live_ledger(key, now)
        pos = {P["cid"]: P for P in book["positions"]}
        made = {}
        for t in book["trades"]:
            if t["status"] == "filled":
                x = made.setdefault(t["cid"], {"fills": 0, "settled_pnl": 0.0})
                x["fills"] += 1
                if t["state"] == "settled":
                    x["settled_pnl"] += t["pnl"] or 0.0
        rew, today = {}, _day(now)
        for cid, day, mins, pred, mine, theirs, n, paid in self.db.execute(
                "SELECT cid, day, minutes, predicted, mine, theirs, n, paid FROM live_rew WHERE test=?", (key,)).fetchall():
            r = rew.setdefault(cid, {"minutes": 0.0, "predicted": 0.0, "paid": 0.0, "today": 0.0, "mine": 0.0, "theirs": 0.0, "n": 0})
            r["minutes"] += mins or 0
            r["predicted"] += pred or 0
            r["paid"] += paid or 0
            r["today"] += (pred or 0) if day == today else 0.0
            r["mine"], r["theirs"], r["n"] = r["mine"] + (mine or 0), r["theirs"] + (theirs or 0), r["n"] + (n or 0)
        why = {}
        for cid, detail, error in self.db.execute("SELECT key, detail, error FROM live_trades WHERE test=? AND status='rejected' "
                                                  "ORDER BY ts DESC LIMIT 80", (key,)).fetchall():
            why.setdefault((cid, json.loads(detail).get("side")), error)
        orders = dict(self.live_orders)
        cids = [c for c in (list(self.live_pick) if live else [])]
        cids += [c for c in list(dict.fromkeys([k[0] for k in orders] + list(pos) + list(made))) if c not in cids]
        out = []
        for cid in cids:
            row = self.db.execute("SELECT q, cat, rate, v, min_size, end_ts, mid, outcome FROM mm_markets WHERE cid=?", (cid,)).fetchone()
            if not row:
                continue
            q, cat, rate, v, min_size, end_ts, mid, outcome = row
            s = self.mm.get(cid) or {}
            st = s.get("st") or {}
            mid = s.get("mid") if s.get("mid") is not None else mid
            qv = self._live_way(var, W)
            quote_ = ((s.get("v") or {}).get(qv) or {}).get("quote")
            last = ((s.get("v") or {}).get(qv) or {}).get("fill_t") if qv in MM_AFTER else s.get("last_print")
            away = bool(cool and last is not None and now - last < cool)
            mine = [k for k in orders if k[0] == cid]
            paused = (self.__dict__.get("_live_pause") or {}).get(cid, 0)
            pull_s = BRAIN_DAYS_LEFT * 86400 if W.get("brain") else IMPROVE_PULL_DAYS * 86400 if W.get("improve") else MM_PULL
            state = ("ended" if outcome is not None else "off" if not live else "held" if self._live_held(W)
                     else (self._pause_why.get(cid) or "no_reward") if paused > now
                     else "last_day" if end_ts and now >= end_ts - pull_s
                     else "aside" if away and not mine
                     else "quoting" if mine else ("moved" if st else "no_book") if quote_ is None else "waiting")
            net = (pos.get(cid) or {}).get("net") or 0.0
            sides = {}
            for side in ("yes", "no"):
                o = orders.get((cid, side))
                if o:
                    x = {"state": "out" if o.get("out") else "resting", "price": o["price"], "shares": round(o["shares"], 1),
                         "matched": round(o["matched"], 1), "since": o.get("since")}
                else:
                    r = self.live_rej.get((cid, side))
                    full = mid is not None and ((net * mid >= cap) if side == "yes" else (-net * (1 - mid) >= cap))
                    small = bool(quote_) and stake / (quote_["bid"] + 1 - quote_["ask"]) + 1e-9 < (min_size or 0)
                    x = ({"state": "refused", "retry_in": round(LIVE_REJ_REST - (now - r)), "retry_at": r + LIVE_REJ_REST,
                          "error": why.get((cid, side))}
                         if r and now - r < LIVE_REJ_REST else {"state": "full" if full else "small" if small else "none"})
                    if quote_:  # (where the rule would put it)
                        x["would"] = quote_["bid"] if side == "yes" else round(1 - quote_["ask"], 6)
                sides[side] = x
            r = rew.get(cid) or {}
            share = self._live_shares.get(cid) if state == "quoting" else None
            P = pos.get(cid)
            # (1.523, the owner, 07.12.2026: "picked": one of the markets it quotes in now; the rest are here only for the
            #  shares (or the trades) left in them)
            out.append({"cid": cid, "q": q, "cat": cat, "state": state, "picked": live and cid in self.live_pick,
                        "end_ts": end_ts, "pull_ts": (end_ts or 0) - pull_s,
                        "paused_until": paused if paused > now else None, "why_out": (self.__dict__.get("_brain_why") or {}).get(cid),
                        "outcome": outcome, "mid": mid, "bb": st.get("bb"), "ba": st.get("ba"), "band": v, "min_size": min_size,
                        "back_in": round(cool - (now - last)) if away else None, "back_at": last + cool if away else None, "cool": cool,
                        "yes": sides["yes"], "no": sides["no"], "cap": round(cap, 2),
                        "pool": rate, "share": share, "per_day": None if share is None else round(share * rate, 3),
                        "share_avg": round(r["mine"] / r["n"], 4) if r.get("n") else None,
                        "share_theirs": round(r["theirs"] / r["n"], 4) if r.get("n") else None,
                        "minutes": round(r.get("minutes") or 0), "predicted": round(r.get("predicted") or 0, 3),
                        "today": round(r.get("today") or 0, 3), "paid": round(r.get("paid") or 0, 2),
                        "fills": (made.get(cid) or {}).get("fills", 0), "settled_pnl": round((made.get(cid) or {}).get("settled_pnl", 0.0), 2),
                        "pos": P and {"net": P["net"], "cost": P["cost"], "pnl": P["pnl"],
                                      "value": round(abs(P["net"]) * (mid if P["net"] >= 0 else 1 - mid), 2) if mid is not None else None}})
        return out

    def _pilot_over(self, key, W, stake, now):
        """A trial that lost its limit ends by itself: the orders out of the books, back to the simulation, and why."""
        R = self.live_real(key, now)
        limit = PILOT_STOP * stake * int(W.get("markets") or PILOT_MARKETS)
        if R["net"] > -limit:
            return False
        Ws = self.winners()
        Ws[key].update(live=False, live_until=now, ended={"ts": now, "why": f"ההפסד בכסף אמיתי הגיע ל-${-R['net']:,.2f}, מעבר לקו העצירה של הניסוי "
                                                                           f"(${limit:,.2f}): ההוראות בוטלו והניסוי חזר לסימולציה"})
        self._save_winners(Ws)
        self._live_cancel_all(now)
        self.__dict__.pop("_view_hit", None)
        log.warning("THE REAL TRIAL %s ended itself: net $%.2f, limit $%.2f", key, R["net"], limit)
        return True

    def _live_check(self, key, o, now):
        """What sellers took of a resting order since the last look, recorded. True when Polymarket answered."""
        try:
            matched, status = self.trader.maker_matched(o["id"])
        except Exception:
            return False
        if str(status or "").startswith("cancel") and not o.get("out"):
            o["gone"] = True
        with self.live_lock:
            n = matched - o["matched"]
            if n > 1e-9:
                o["matched"] = matched
        if n > 1e-9:
            yes_px = o["price"] if key[1] == "yes" else round(1 - o["price"], 6)
            sold = ({"sold": "no" if key[1] == "yes" else "yes"} if o.get("sell") else {})  # (a sale of the shares held)
            if o.get("unload"):  # (the unload pass's: what the shares cost, Yes's price; P&L = the sale against it)
                with self.lock:
                    avg = self._live_avg(key[0])
                sold.update(unload=True, avg=avg)
            # (under the name of the maker that placed it: by now it may be back in the simulation, its orders on their way out)
            self._live_trade(now, o.get("test") or "mm:" + self._live_var(), key[0],
                             {"side": "buy" if key[1] == "yes" else "sell", "price": yes_px, "shares": n, "token": o.get("token"),
                              "mid": (self.mm.get(key[0]) or {}).get("mid"), **sold},
                             -n * (1 - o["price"]) if o.get("sell") else n * o["price"], "filled")
            if key in (self.__dict__.get("_rs_strip") or ()):  # (the unload guard would have kept this side out)
                self._rs_event(now, "unload", key[0], "fill", n * o["price"], {"side": key[1]})
            if not o.get("sell") and key[0] in self._rs.setdefault("cr_open", {}):  # (cap_rest: a buy it would have kept out)
                self._rs_event(now, "cap_rest", key[0], "fill", n * o["price"], {"side": key[1], "px": yes_px, "sh": n})
        return True

    def _live_drop(self, key, o, now, tries=1, save=False):
        """An order of ours out of the book, and what sellers took of it before it went, recorded (a fill is what makes
        the trade print that sends it out: unrecorded, the shares held would be wrong from then on)."""
        self.live_orders.pop(key, None)
        gone = True
        if o["matched"] < o["shares"] - 0.01:
            gone = self.trader.cancel_maker(o["id"]) is not False
        for i in range(tries):
            if self._live_check(key, o, now) or i == tries - 1:
                break
            time.sleep(1)
        if not gone and o["matched"] < o["shares"] - 0.01:
            # (25.11.2026: Polymarket didn't confirm the cancel, so it may still rest in the book. Until then it was
            #  forgotten here; now it stays the market's order: nothing new is placed on that side of that market, the
            #  cancel is tried again at the next minute, and what sellers take of it meanwhile is recorded)
            # (1.472: each such order recorded once, with what Polymarket answered, and again when it is cleared: the owner,
            #  29.11.2026, of "6 orders whose cancel Polymarket didn't confirm" shown for days)
            if not o.get("out"):
                self._brain_event(now, key[0], "cancel_stuck", {"side": key[1], "price": o["price"], "order": str(o["id"])[:18],
                                                                "error": str(getattr(self.trader, "last_error", "") or "")[-240:]})
            o["out"] = o.get("out") or now
            o["tries"] = (o.get("tries") or 0) + 1
            ask = getattr(self.trader, "order_open", None)
            if ask and now - o["out"] >= GHOST_AFTER and now - (o.get("ghost_ask") or 0) >= GHOST_ASK:
                o["ghost_ask"] = now
                if ask(o["id"]) is False:  # (not in the account's open orders: it rests no more)
                    self._brain_event(now, key[0], "ghost_dropped", {"side": key[1], "price": o["price"], "order": str(o["id"])[:18],
                                                                     "after": round(now - o["out"]), "matched": o["matched"]})
                    if save:
                        self._live_save()
                    return
            other = self.live_orders.setdefault(key, o)
            if other is not o and not o.get("orphan"):
                o["orphan"] = True  # (a new order took its place meanwhile: this one is no longer followed)
                self._brain_event(now, key[0], "cancel_orphan", {"side": key[1], "order": str(o["id"])[:18]})
        elif o.get("out"):
            self._brain_event(now, key[0], "cancel_cleared", {"side": key[1], "after": round(now - o["out"]), "tries": o.get("tries") or 0})
        if save:
            self._live_save()

    def _live_placed(self, oid, key, now):
        """(1.505) An order the maker placed, kept by its id: the reconciliation cancels only orders of ours."""
        try:
            with self.lock:
                self.db.execute("INSERT OR IGNORE INTO live_placed VALUES (?,?,?,?)", (str(oid).lower(), key[0], key[1], now))
                self.db.commit()
        except Exception:
            log.exception("live_placed")

    def _live_reconcile(self, now, force=False):
        """(1.505, RECONCILE_EVERY) Our books against the account's own list of open orders. Returns what it did, or None
        when it didn't look (too soon, no list)."""
        t = self.trader
        if not t or not hasattr(t, "open_orders"):
            return None
        if not force and now - (self.__dict__.get("_reconciled") or 0) < RECONCILE_EVERY:
            return None
        self._reconciled = now
        listed = t.open_orders()
        if listed is None:
            return None
        done = {"orphans": 0, "dropped": 0}
        with self.lock:
            for k, o in list(self.live_orders.items()):  # (orders followed before 1.505 were placed by us too)
                self.db.execute("INSERT OR IGNORE INTO live_placed VALUES (?,?,?,?)", (str(o["id"]).lower(), k[0], k[1], o.get("since") or now))
            self.db.commit()
            ours = {r[0] for r in self.db.execute("SELECT id FROM live_placed")}
            # (the orders whose cancel was stuck or that were cut loose before 1.505 are known by their id's beginning)
            heads = set()
            for (d,) in self.db.execute("SELECT detail FROM brain_events WHERE kind IN ('cancel_stuck','cancel_orphan')"):
                try:
                    h = str(json.loads(d).get("order") or "").lower()
                except ValueError:
                    continue
                if len(h) >= 12:
                    heads.add(h)
        followed = {str(o["id"]).lower() for o in list(self.live_orders.values())}
        on_list = {str(x["id"]).lower() for x in listed}
        for x in listed:
            oid = str(x["id"]).lower()
            if oid in followed or not (oid in ours or any(oid.startswith(h) for h in heads)):
                continue
            if x.get("created") and now - x["created"] < RECONCILE_YOUNG:
                continue
            gone = t.cancel_maker(x["id"]) is not False
            done["orphans"] += 1
            self._brain_event(now, x.get("cid") or None, "orphan_cancelled",
                              {"order": oid[:18], "side": x.get("side"), "price": x.get("price"), "size": x.get("size"),
                               "matched": x.get("matched"), "cancelled": gone})
        for k, o in list(self.live_orders.items()):
            oid = str(o["id"]).lower()
            if oid in on_list or now - (o.get("since") or now) < RECONCILE_YOUNG:
                o.pop("absent", None)
                continue
            first = o.setdefault("absent", now)
            if now - first < RECONCILE_TWICE:
                continue
            self._live_check(k, o, now)  # (what sellers took of it, recorded before it leaves our books)
            if self.live_orders.get(k) is o:
                self.live_orders.pop(k, None)
            done["dropped"] += 1
            self._brain_event(now, k[0], "ghost_dropped", {"side": k[1], "price": o["price"], "order": oid[:18], "via": "reconcile",
                                                           "after": round(now - (o.get("out") or first)), "matched": o["matched"]})
        if done["dropped"]:
            self._live_save()
        return done

    def _live_save(self):
        """The resting orders and the markets picked, kept for the machine's next start (only when they changed)."""
        state = {"orders": [[k[0], k[1], o] for k, o in list(self.live_orders.items())], "pick": list(self.live_pick)}
        text = json.dumps(state, sort_keys=True)
        if text != self.__dict__.get("_live_saved"):
            with self.lock:
                self.set_meta("live_state", state)
            self._live_saved = text

    def _live_var(self):
        return next((k[3:] for k in self.winners() if k.startswith("mm:") and self.winner_live(k)), "mid")

    def _live_net(self, cid):
        net = 0.0
        for d, st in self.db.execute("SELECT detail, status FROM live_trades WHERE key=? AND status='filled'", (cid,)):
            x = json.loads(d)
            net += x.get("shares", 0) if x.get("side") == "buy" else -x.get("shares", 0)
        return net

    def _live_cancel_all(self, now=None):
        now = now or time.time()
        for key, o in list(self.live_orders.items()):
            if self.trader:
                self._live_drop(key, o, now)  # (one whose cancel isn't confirmed stays, and is tried again next minute)
            else:
                self.live_orders.pop(key, None)
        self._live_save()

    def _live_trade(self, now, test, key, detail, cost, status, error=None):
        with self.lock:
            self.db.execute("INSERT INTO live_trades (ts, test, key, detail, cost, status, error) VALUES (?,?,?,?,?,?,?)",
                            (now, test, key, json.dumps(detail), cost, status, (error or "")[:300] or None))
            self.db.commit()

    # --- B: a scan ---
    def ladder_scan(self, now=None):
        now = now or time.time()
        found = 0
        strikes = 0
        top = 0.0
        best = None  # (the largest gap at the offer, or at the bid for No: what a signal needs LADDER_GAP of)
        for cur, name in LADDER_COINS:
            sms = smiles(self.get(f"{DERIBIT}/get_book_summary_by_currency?currency={cur}&kind=option")["result"])
            spot = self.get(f"{DERIBIT}/get_index_price?index_name={cur.lower()}_usd")["result"]["index_price"]
            if not sms:
                continue
            et = dt.datetime.fromtimestamp(now, dt.timezone.utc) - dt.timedelta(hours=5)
            toks = {}
            for k in range(LADDER_AHEAD):
                try:
                    ev = (self.get(f"{GAMMA}/events?slug=" + ladder_slug(name, (et + dt.timedelta(days=k)).date())) or [None])[0]
                except Exception:
                    ev = None
                if not ev or not ev.get("endDate"):
                    continue
                T = dt.datetime.fromisoformat(ev["endDate"].replace("Z", "+00:00")).timestamp()
                if T <= now + 600:
                    continue
                for m in ev.get("markets") or []:
                    if m.get("closed"):
                        continue
                    try:
                        yes, no = json.loads(m["clobTokenIds"])
                        toks[yes] = (m, T, no)
                    except (ValueError, TypeError, KeyError):
                        continue
            if not toks:
                continue
            books = {}
            ids = list(toks)
            for i in range(0, len(ids), 100):
                for b in self.get(f"{CLOB}/books", [{"token_id": t} for t in ids[i:i + 100]]) or []:
                    books[b.get("asset_id")] = b
            for tok, (m, T, no) in toks.items():
                b = books.get(tok)
                K = strike_of(m)
                if not b or not K or not b.get("bids") or not b.get("asks"):
                    continue
                bid = max(float(x["price"]) for x in b["bids"])
                ask = min(float(x["price"]) for x in b["asks"])
                if not (LADDER_PRICED[0] <= (bid + ask) / 2 <= LADDER_PRICED[1]):
                    continue
                p = digital(sms, now, T, K, spot)
                if p is None:
                    continue
                strikes += 1
                top = max(top, abs((bid + ask) / 2 - p))
                best = max(best if best is not None else -1.0, p - ask, bid - p)
                sig = ladder_signal(p, bid, ask)
                if not sig:
                    continue
                side, price = sig
                size = (sum(float(x["size"]) for x in b["asks"] if abs(float(x["price"]) - ask) < 1e-9) if side == "yes"
                        else sum(float(x["size"]) for x in b["bids"] if abs(float(x["price"]) - bid) < 1e-9))
                rate = float((m.get("feeSchedule") or {}).get("rate") or LADDER_FEE)
                token = tok if side == "yes" else no
                with self.lock:
                    c = self.db.execute("INSERT OR IGNORE INTO ld_signals (ts,cur,cid,expiry,strike,side,price,size,model,gap,hours,fee,token) "
                                        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                                        (now, cur, m.get("conditionId"), T, K, side, price, size, p,
                                         (p - ask) if side == "yes" else (bid - p), (T - now) / 3600, rate * price * (1 - price), token))
                    self.db.commit()
                    found += c.rowcount
                    sid = c.lastrowid
                if not c.rowcount and self.deribit is not None:
                    # (1.585: the gap again on a market already signalled: the re-signal's shadow card, never a buy)
                    try:
                        self.deribit.on_resignal({"cid": m.get("conditionId"), "cur": cur, "strike": K, "expiry": T, "side": side,
                                                  "price": price, "size": size, "model": p, "gap": (p - ask) if side == "yes" else (bid - p),
                                                  "fee": rate * price * (1 - price), "token": token}, now)
                    except Exception:
                        log.exception("deribit: a re-signal")
                if c.rowcount and self.deribit is not None:
                    # (1.504: real money for the ladder goes only through the 🐸 Deribit tab's capped pilot; the winner's
                    #  uncapped path is closed, see winner_set)
                    try:
                        self.deribit.on_signal({"id": sid, "cid": m.get("conditionId"), "cur": cur, "strike": K, "expiry": T, "side": side,
                                                "price": price, "size": size, "model": p, "gap": (p - ask) if side == "yes" else (bid - p),
                                                "fee": rate * price * (1 - price), "token": token}, now)
                    except Exception:
                        log.exception("deribit: a signal")
        day = time.strftime("%Y-%m-%d", time.gmtime(now))
        with self.lock:
            self.db.execute("INSERT INTO ld_days (day, scans, strikes, max_gap, max_exec) VALUES (?,1,?,?,?) ON CONFLICT(day) DO UPDATE SET "
                            "scans=scans+1, strikes=strikes+excluded.strikes, max_gap=MAX(max_gap, excluded.max_gap), "
                            "max_exec=MAX(COALESCE(max_exec, -1), COALESCE(excluded.max_exec, -1))", (day, strikes, top, best))
            self.db.commit()
        return found

    def _live_buy(self, test, key, token, price, dollars, now, detail, kind="FAK"):
        """One real buy for a live winner: what it got is recorded either way."""
        t = self.trader
        if not t or not t.configured():
            self._live_trade(now, test, key, detail, 0.0, "rejected", "הארנק לא מחובר")
            return 0.0, 0.0
        shares, paid, oid, err = t.buy_token(token, dollars, price, kind)
        self._live_trade(now, test, key, dict(detail, token=token, price=price, shares=shares, order=oid), paid,
                         "filled" if shares > 0 else "rejected", err)
        return shares, paid

    def ladder_settle(self, now=None):
        now = now or time.time()
        with self.lock:
            due = [r[0] for r in self.db.execute("SELECT cid FROM ld_signals WHERE outcome IS NULL AND expiry < ?", (now,))]
        for i in range(0, len(due), 40):
            got = self.get(f"{GAMMA}/markets?limit=100&closed=true&" + "&".join("condition_ids=" + c for c in due[i:i + 40])) or []
            with self.lock:
                for g in got:
                    out = resolved_outcome(g)
                    if out is not None:
                        self.db.execute("UPDATE ld_signals SET outcome=? WHERE cid=?", (out, g.get("conditionId")))
                self.db.commit()

    # --- C: a scan of every set on Polymarket ---
    def arb_scan(self, now=None):
        """Every open negative-risk event (one outcome of several wins), all its outcomes still trading: buying every
        Yes for under a dollar, or every No for under n-1 dollars, after the taker fees, is a sure profit at its
        resolution. Gamma's best prices find the candidates; the books then say what could really be bought (each
        leg's minimum and a dollar counted). An opportunity is recorded once, and kept up while it lasts."""
        now = now or time.time()
        cands, cur, pages = [], None, 0
        for _ in range(ARB_PAGES):
            # (a page is megabytes of JSON, tens of thousands of objects for a moment: the garbage collector, which stops
            # every thread to walk what is new, rests until the page is read down to its few candidates and dropped.
            # 22.11.2026, the heart of the system: the trading loop waited 0.26-0.39 s every ten minutes, each time with
            # this scan and collector stops of 55-89 ms)
            with _collector_resting():
                d = self.get(f"{GAMMA}/events/keyset?active=true&closed=false&limit=500" + (f"&after_cursor={cur}" if cur else ""), gz=True)
                pages += 1
                events = (d.get("events") or []) if d else []
                for e in events:
                    c = arb_candidate(e, now)
                    if c:
                        cands.append(c)
                cur = d.get("next_cursor") if d else None
                more = bool(cur and events)
                d = events = e = None
            if not more:
                break
        found = 0
        for c in cands:
            toks = [leg["token"] for leg in c["legs"]]
            books = {}
            for i in range(0, len(toks), 100):
                for b in self.get(f"{CLOB}/books", [{"token_id": t} for t in toks[i:i + 100]]) or []:
                    books[b.get("asset_id")] = b
            legs, mins = [], []
            for leg in c["legs"]:
                b = books.get(leg["token"]) or {}
                asks = [(float(x["price"]), float(x["size"])) for x in b.get("asks") or []]
                legs.append((asks, leg["fee"]))
                mins.append(float(b.get("min_order_size") or 5))
            payout = 1.0 if c["kind"] == "yes" else len(legs) - 1.0
            sets, cost, top, first = walk_set(legs, payout, ARB_MIN_EDGE)
            if sets <= 0:
                continue
            least = least_sets(top, mins)
            profit = sets * payout - cost
            days = max(1.0, (c["end"] - now) / 86400)
            apr = profit / cost * 365 / days * 100 if cost > 0 else 0.0
            ok = sets >= least
            found += self._arb_record(now, c, sets, cost, profit, first, days, apr, ok, least)
            if ok and self.winner_live("arb"):
                self._arb_live(now, c, legs, payout, top, least)
        self.status["arb"].update(pages=pages, candidates=len(cands))
        return found

    def _arb_record(self, now, c, sets, cost, profit, edge, days, apr, ok, least):
        key = f"{c['slug']}:{c['kind']}"
        with self.lock:
            r = self.db.execute("SELECT id, profit FROM ar_opps WHERE key=? AND last > ?", (key, now - ARB_SAME)).fetchone()
            if r:
                self.db.execute("UPDATE ar_opps SET last=?, seen=seen+1, profit=MAX(profit, ?), sets=MAX(sets, ?), cost=MAX(cost, ?), "
                                "ok=MAX(ok, ?) WHERE id=?", (now, profit, sets, cost, int(ok), r[0]))
                self.db.commit()
                return 0
            self.db.execute("INSERT INTO ar_opps (first, last, key, slug, title, kind, legs, edge, sets, cost, profit, end_ts, days, apr, ok, least, seen) "
                            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,1)",
                            (now, now, key, c["slug"], c["title"], c["kind"], len(c["legs"]), edge, sets, cost, profit, c["end"], days, apr,
                             int(ok), least))
            self.db.commit()
            return 1

    def _arb_live(self, now, c, legs, payout, top, least):
        """A live arbitrage winner: every leg bought, all or nothing each (fill-or-kill at the dearest level the set
        needed), the winner's money a set at most; legs in order of the thinnest first. A leg refused after others filled
        leaves a partial set: recorded as such, for the owner to see."""
        key = f"{c['slug']}:{c['kind']}"
        if self.db.execute("SELECT 1 FROM live_trades WHERE test='arb' AND key=? AND ts > ?", (key, now - ARB_SAME)).fetchone():
            return
        stake = float(self.winners()["arb"].get("stake") or STAKES["arb"])
        per = sum(p for p in top) or 1
        sets = max(least, min(stake / per, min(sum(s for _, s in lv) for lv, _ in legs)))
        order = sorted(range(len(legs)), key=lambda i: sum(s for _, s in legs[i][0]))
        got = []
        for i in order:
            sh, paid = self._live_buy("arb", key, c["legs"][i]["token"], top[i], round(sets * top[i] + 0.005, 2), now,
                                      {"leg": c["legs"][i]["name"], "kind": c["kind"], "sets": sets}, kind="FOK")
            got.append(sh)
            if sh < sets * 0.99:
                break
        if len(got) < len(legs) or min(got) < sets * 0.99:
            self._live_trade(now, "arb", key, {"partial": True, "legs": len(legs), "filled": len(got)}, 0.0, "partial",
                             "חלק מהרגליים לא התמלאו: נשאר סט חלקי")

    # --- the threads ---
    def start(self, stop):
        for key in KEYS:
            self.started(key)
        for name, fn in (("paper-mm", self._mm_loop), ("paper-ladder", self._ladder_loop), ("paper-arb", self._arb_loop)):
            threading.Thread(target=fn, args=(stop,), daemon=True, name=name).start()
        threading.Thread(target=lambda: asyncio.run(self._ws(stop)), daemon=True, name="paper-mm-ws").start()
        threading.Thread(target=self.arbx.loop, args=(stop,), daemon=True, name="paper-arbx").start()
        if self.deribit is not None:  # (1.590: the owner's sale at a profit, every 15 seconds)
            threading.Thread(target=self.deribit.take_loop, args=(stop,), daemon=True, name="paper-drb-take").start()
        if self.deribit is not None:  # (1.585: the late salvage's minute)
            threading.Thread(target=self.deribit.salvage_loop, args=(stop,), daemon=True, name="paper-drb-salvage").start()

    def _note(self, which, ok, err=None):
        st = self.status.setdefault(which, {})
        if ok:
            st.update(last=time.time(), error=None)
        else:
            st.update(error=str(err)[:200], error_at=time.time())
            log.warning("paper test %s: %s", which, err)

    def _ran(self, name, began):
        """A scan that ended, for the heart of the system: the trading loop's waits are set beside what ran then."""
        if self.on_job:
            try:
                self.on_job(name, began, time.time() - began)
            except Exception:
                pass

    def _mm_loop(self, stop):
        last_res = 0
        while not stop.is_set():
            t0 = time.time()
            try:
                if t0 - (self.meta("mm_universe") or 0) >= MM_UNIVERSE_EVERY:
                    self.mm_universe(t0)
                with self.lock:
                    toks = [s["m"]["yes"] for s in self.mm.values()]
                books = {}
                for i in range(0, len(toks), 100):
                    for b in self.get(f"{CLOB}/books", [{"token_id": t} for t in toks[i:i + 100]], timeout=45) or []:
                        books[b.get("asset_id")] = b
                self.mm_read(books, time.time())
                if t0 - last_res >= 3600:
                    last_res = t0
                    self.mm_resolve(t0)
                    self._late_marks(t0)
                self._rs_nvda(time.time())
                self._shadow(self._ornn_poll, time.time())
                self._nvda_vol(time.time())
                self._note("mm", True)
            except Exception as e:
                self._note("mm", False, e)
            self._ran("research-mm", t0)
            stop.wait(max(5, MM_EVERY - (time.time() - t0)))

    def _ladder_loop(self, stop):
        last_settle = 0
        while not stop.is_set():
            t0 = time.time()
            try:
                self.ladder_scan(t0)
                if t0 - last_settle >= 900:
                    last_settle = t0
                    self.ladder_settle(t0)
                if self.deribit is not None:
                    self.deribit.tick(time.time())
                self._note("ladder", True)
            except Exception as e:
                self._note("ladder", False, e)
            self._ran("research-ladder", t0)
            stop.wait(max(5, LADDER_EVERY - (time.time() - t0)))

    def _arb_loop(self, stop):
        stop.wait(30)
        while not stop.is_set():
            t0 = time.time()
            try:
                self.arb_scan(t0)
                self._note("arb", True)
            except Exception as e:
                self._note("arb", False, e)
            self._ran("research-arb", t0)
            stop.wait(max(30, ARB_EVERY - (time.time() - t0)))

    async def _ws(self, stop):
        import websockets  # (requirements.txt: the trading feeds use it too)
        while not stop.is_set():
            assets = list(self.ws_assets)
            if not assets:
                await asyncio.sleep(10)
                continue
            self.ws_changed.clear()
            try:
                async with websockets.connect(WS_URL, ping_interval=None, open_timeout=30, max_size=2 ** 24) as ws:
                    await ws.send(json.dumps({"assets_ids": assets, "type": "market"}))
                    ping = time.time()
                    while not stop.is_set() and not self.ws_changed.is_set():
                        if time.time() - ping > 10:
                            await ws.send("PING")
                            ping = time.time()
                        try:
                            msg = await asyncio.wait_for(ws.recv(), 5)
                        except asyncio.TimeoutError:
                            continue
                        if msg == "PONG":
                            continue
                        try:
                            data = json.loads(msg)
                        except ValueError:
                            continue
                        for ev in data if isinstance(data, list) else [data]:
                            kind = ev.get("event_type") if isinstance(ev, dict) else None
                            if kind in ("price_change", "best_bid_ask") and self.live_orders:
                                for ch in (ev.get("price_changes") or [] if kind == "price_change" else [ev]):
                                    if isinstance(ch, dict):
                                        self._live_canary(ch.get("asset_id"), ch.get("best_bid"), best_ask=ch.get("best_ask"))
                                continue
                            if isinstance(ev, dict) and ev.get("event_type") == "last_trade_price":
                                try:
                                    ts = int(ev["timestamp"]) / 1000 if ev.get("timestamp") else time.time()
                                    self.mm_print(ev["asset_id"], float(ev["price"]), float(ev["size"]), ev.get("side"), ts)
                                except (KeyError, TypeError, ValueError):
                                    continue
                                self._live_step_aside(ev.get("asset_id"), ev.get("price"))
                        self.status["mm"]["ws"] = time.time()
            except Exception as e:
                self.status["mm"]["ws_error"] = str(e)[:200]
                await asyncio.sleep(5)

    def _live_step_aside(self, asset, price=None):
        """A live maker winner whose way steps aside after a trade: its orders in that market cancelled at once.
        Improved to a way that steps aside after its own fill only: only a print at or through our order's price (a
        sale to us, as the lab's fill takes it), and for "oneside" that order alone."""
        if not self.live_orders:
            return
        var = self._live_var()
        if (self.winners().get("mm:" + var) or {}).get("safe"):
            return
        way = self._live_way(var, self.winners().get("mm:" + var))
        if not dict((v[0], v[2]) for v in MM_VARIANTS).get(way):
            return
        cid = next((s["m"]["cid"] for s in self.mm.values() if asset in (s["m"]["yes"], s["m"]["no"])), None)
        keys = [k for k in list(self.live_orders) if k[0] == cid]
        how = MM_AFTER.get(way)
        if how:
            try:
                px = float(price)
            except (TypeError, ValueError):
                return
            hit = [k for k in keys if self.live_orders[k].get("token") == asset and px <= self.live_orders[k]["price"] + 1e-9]
            keys = hit if how == "side" else (keys if hit else [])
        for key in keys:
            o = self.live_orders.pop(key, None)
            if o and self.trader:  # (cancelled, and what was taken of it recorded: the print may be our own fill)
                threading.Thread(target=self._live_drop, args=(key, o, time.time(), 3, True), daemon=True).start()

    # --- the living brain (1.462: see BRAIN_TESTS) ---
    @staticmethod
    def _brain_fresh(now):
        return {"since": now, "use": {t[0]: t[5] for t in BRAIN_TESTS}, "demoted": {}, "last_swap": 0.0, "pushes": []}

    def _brain_migrate(self):
        """1.462, once: the brain on for the maker that runs (the owner, 28.11.2026: "push it now into the existing strategy"),
        in place of the improvement it grew out of; and the owner's own merge of 27.11.2026 recorded ("No listed leader":
        104.17 pairs back into $104.17), so the brain doesn't count those pairs as still to merge."""
        if self.meta("brain_1462") is not None:
            return
        now = time.time()
        W = self.winners()
        key = self._improve_key()
        if key and key in W:
            W[key]["brain"] = self._brain_fresh(now)
            if W[key].pop("improve", None) is not None:
                W[key]["improve_until"] = now
            self._save_winners(W)
            for cid, in self.db.execute("SELECT DISTINCT key FROM live_trades WHERE test=? AND key LIKE '0x3b5a%' AND status='filled'",
                                        (key,)).fetchall():
                n = min(self._brain_sides(key, cid))
                if n >= 1:
                    self.db.execute("INSERT INTO live_trades (ts, test, key, detail, cost, status) VALUES (?,?,?,?,?,?)",
                                    (1795816560.0, key, cid, json.dumps({"shares": round(n, 4), "by": "owner"}), 0.0, "merged"))
            log.warning("THE BRAIN switched on for %s", key)
        self.set_meta("brain_1462", now)

    # The owner's merges by hand, 28.11.2026 (21:41-21:42 UTC): the US x Iran ceasefire's 104.17 pairs and OpenAI's
    # Millennium Prize's 57.23. Recorded once, so the brain doesn't try to merge pairs that are already cash.
    OWNER_MERGES = (("0xf56a10", 1795902111.0), ("0x117f91", 1795902153.0))
    # (and his hand check of 29.11.2026, 13:46:05 UTC: 50 No of the Israeli government by 15.12 sold at 38c, $19 back)
    OWNER_SALES = (("0x3ed1fb66b2", 1795959965.0, "no", 0.38, 50.0),)

    def _owner_merges(self):
        if self.meta("owner_merges_2811") is not None:
            return
        for key, in self.db.execute("SELECT DISTINCT test FROM live_trades WHERE test LIKE 'mm:%'").fetchall():
            for pre, ts in self.OWNER_MERGES:
                for cid, in self.db.execute("SELECT DISTINCT key FROM live_trades WHERE test=? AND key LIKE ? AND status='filled'",
                                            (key, pre + "%")).fetchall():
                    n = min(self._brain_sides(key, cid))
                    if n >= 1:
                        self.db.execute("INSERT INTO live_trades (ts, test, key, detail, cost, status) VALUES (?,?,?,?,?,?)",
                                        (ts, key, cid, json.dumps({"shares": round(n, 4), "by": "owner"}), 0.0, "merged"))
        self.set_meta("owner_merges_2811", time.time())

    def _owner_sales(self):
        if self.meta("owner_sales_2911") is not None:
            return
        for key, in self.db.execute("SELECT DISTINCT test FROM live_trades WHERE test LIKE 'mm:%'").fetchall():
            for pre, ts, sold, px, n in self.OWNER_SALES:
                for cid, in self.db.execute("SELECT DISTINCT key FROM live_trades WHERE test=? AND key LIKE ? AND status='filled'",
                                            (key, pre + "%")).fetchall():
                    yes_px = px if sold == "yes" else round(1 - px, 6)
                    self.db.execute("INSERT INTO live_trades (ts, test, key, detail, cost, status) VALUES (?,?,?,?,?,?)",
                                    (ts, key, cid, json.dumps({"side": "sell" if sold == "yes" else "buy", "price": yes_px, "shares": n,
                                                               "sold": sold, "by": "owner"}), -n * px, "filled"))
        self.set_meta("owner_sales_2911", time.time())

    def _step_guard(self, key, now):
        """(1.508) The half-band switch's two-level stop: 0 none, 1 half the markets, 2 no new buys. Real money since the
        switch: rewards paid plus the quote fills marked at the middle now (held-share sales aside)."""
        g = self.meta("step_guard") or {}
        if not g.get("since"):
            g = {"since": now, "trip": 0}
            self.set_meta("step_guard", g)
            self._brain_event(now, None, "step_on", {"trip1": STEP_TRIP1, "trip2": STEP_TRIP2, "big": STEP_BIG})
        if g.get("trip", 0) >= 2:
            return 2
        since = g["since"]
        fills, big = 0.0, []
        for ts, cid, detail in self.db.execute("SELECT ts, key, detail FROM live_trades WHERE test=? AND status='filled' AND ts>=?",
                                               (key, since)).fetchall():
            x = json.loads(detail or "{}")
            if x.get("sold"):
                continue
            mid = (self.mm.get(cid) or {}).get("mid")
            if mid is None:
                continue
            v = fill_pnl("buy" if x.get("side") in ("buy", "yes") else "sell", float(x.get("price") or 0), float(x.get("shares") or 0), mid)
            fills += v
            if v <= STEP_BIG:
                big.append(ts)
        paid = self.db.execute("SELECT COALESCE(SUM(paid), 0) FROM live_rew WHERE test=? AND day>=?", (key, _day(since))).fetchone()[0] or 0.0
        net = paid + fills
        g.update(net=round(net, 2), paid=round(paid, 2), fills=round(fills, 2), checked=now)
        trip = g.get("trip", 0)
        if trip < 1 and (net <= STEP_TRIP1 or sum(1 for t in big if t >= now - 48 * 3600) >= STEP_BIG_N):
            trip, g["trip1_at"] = 1, now
            self._brain_event(now, None, "step_trip1", {"net": round(net, 2), "big": len(big)})
        if trip == 1 and (net <= STEP_TRIP2 or sum(1 for t in big if t >= g.get("trip1_at", now)) >= STEP_BIG_N):
            trip, g["trip2_at"] = 2, now
            self._brain_event(now, None, "step_trip2", {"net": round(net, 2), "big": len(big)})
            log.warning("THE HALF-BAND SWITCH stopped new buys: net $%.2f since the switch", net)
        g["trip"] = trip
        self.set_meta("step_guard", g)
        return trip

    def _brain_parts(self, W):
        """What of the brain is on in real money now: the ideas by the card's pushes, and its senses always."""
        use = dict(((W or {}).get("brain") or {}).get("use") or {})
        use.update({k: True for k in BRAIN_SENSES})
        return use

    def _brain_event(self, now, cid, kind, detail=None):
        with self.lock:
            self.db.execute("INSERT INTO brain_events VALUES (?,?,?,?)", (now, cid, kind, json.dumps(detail or {})))
            self.db.commit()

    @staticmethod
    def _brain_fit(q, n, cash, min_size, net=0.0):
        """The shares and the quote for a market, the cash allowing: (n, q) as they are if the pair fits; a smaller pair
        (shares down to BRAIN_SIZE_STEP); the cheap side alone (q with the other side out); or (0, None)."""
        avail = cash - BRAIN_CASH_RESERVE
        one = q.get("one")
        unit = q["bid"] if one == "bid" else (1 - q["ask"]) if one == "ask" else (q["bid"] + 1 - q["ask"])
        if n * unit <= avail + 1e-9:
            return n, q
        m = math.floor(max(0.0, avail) / unit / BRAIN_SIZE_STEP) * BRAIN_SIZE_STEP
        if m + 1e-9 >= min_size and m > 0:
            return m, q
        if one or not (0.10 <= q["mid"] <= 0.90):  # (one side alone scores nothing outside 10c-90c)
            return 0.0, None
        # (the side that pairs what is held, and no more than is held; with nothing held, the cheap side. Till 1.473 the
        #  cheap side always, though it could add to a holding or flip it; the panel's review of 29.11.2026)
        yes = net < 0 if abs(net) >= 1 else q["mid"] <= 0.5
        price = q["bid"] if yes else 1 - q["ask"]
        m = min(math.floor(max(0.0, avail) / price / BRAIN_SIZE_STEP) * BRAIN_SIZE_STEP, n * unit / price, abs(net) if abs(net) >= 1 else 1e9)
        if m + 1e-9 < min_size or m <= 0:
            return 0.0, None
        return m, dict(q, nb=q["nb"] if yes else 0.0, na=0.0 if yes else q["na"], one="bid" if yes else "ask")

    def _brain_unload(self, key, picked, want, sells, stake, qv, pause, now):
        """The unload pass (see UNLOAD_MAX): the markets held past UNLOAD_MIN_VALUE outside the pick, each a maker sale of
        the shares held (_brain_sell_want, kept above what they cost by _live_pair_cap while in the band). Never a buy.
        Returns (its markets, those it quotes in this minute). Its markets are kept apart from the minute's quote and pauses
        (the panel's review of 1.477: the lab's quote is out for 10 minutes after any trade, and its markets flapped in
        and out many times a day, each flap an event and a fresh sale)."""
        inpick = {s["m"]["cid"] for s in picked} | set(self.live_pick)
        held = self.__dict__.get("_brain_held_now")
        cands = []
        for cid, val in (held if held is not None else self._brain_held(key)).items():
            s = self.mm.get(cid)
            if cid in inpick or not s or val < UNLOAD_MIN_VALUE:
                continue
            if now >= s["m"]["end_ts"] - BRAIN_DAYS_LEFT * 86400:
                continue  # (its last days: held to its end)
            if not self.__dict__.get("_brain_full_on") and not self._selldown(cid, now):
                continue  # (1.490: under the cap, only the selldown's)
            net = self._live_net(cid)
            if abs(net) + 1e-9 < s["m"]["min_size"]:
                continue
            cands.append((val, s, net))
        members = sorted(cands, key=lambda x: -x[0])[:UNLOAD_MAX]
        out = []
        for val, s, net in members:
            q = (s["v"].get(qv) or {}).get("quote")
            if not q or pause.get(s["m"]["cid"], 0) > now:
                continue
            down = self._selldown(s["m"]["cid"], now)
            k = self._brain_sell_want(want, s, q, net, stake, join=down)
            if k:
                sells.add(k)
                if not down:
                    self._live_pair_cap(want, s, net)
                out.append(s)
        return [s["m"]["cid"] for v, s, n in members], out

    def _selldown_any(self, now):
        """The selldown (SELLDOWN_START) on: from its day, while more than SELLDOWN_TO dollars are held."""
        if now < SELLDOWN_START:
            return False
        held = self.__dict__.get("_brain_held_now")
        return held is not None and sum(held.values()) > SELLDOWN_TO

    def _selldown(self, cid, now):
        """A market the selldown sells: the NVIDIA theme's, while it is on."""
        return self._selldown_any(now) and self._brain_theme(cid) == SELLDOWN_THEME

    def _brain_unload_set(self, cids, now):
        """The unload pass's markets now; each change kept as a brain event."""
        was = self.__dict__.get("_unload") or []
        self._unload = list(cids)
        if set(was) != set(cids):
            self._brain_event(now, None, "unload", {"in": [c for c in cids if c not in was], "out": [c for c in was if c not in cids]})

    def _brain_sell_want(self, want, s, q, net, stake, join=False):
        """A market holding past its limit: the side that pairs the holding, as a maker sale of the shares held (want's key
        and price as the pairing bid's, the held token, shares no more than held, nor than Polymarket says the account has).
        The key, or None when under the market's least size."""
        m = s["m"]
        if net > 0:  # (Yes held: the No bid's place, Yes sold at our ask)
            k, token, price, held = (m["cid"], "no"), m["yes"], round(1 - q["ask"], 6), net
        else:  # (No held: the Yes bid's place, No sold at one minus our bid)
            k, token, price, held = (m["cid"], "yes"), m["no"], q["bid"], -net
        n = min(stake / max(0.05, q["bid"] + 1 - q["ask"]), held)
        st = s.get("st") or {}
        joined = bool(join and st.get("bb") and st.get("ba"))
        if joined:  # (1.490, the selldown: all held, at the best price on the other side)
            price = round(1 - st["ba"], 6) if net > 0 else st["bb"]
            n = held
        read = getattr(self.trader, "token_balance", None)
        bal = None
        if read:
            try:
                bal = read(token)
            except Exception:
                bal = None
        if bal is not None and bal > 0:
            n = min(n, bal)
        n = math.floor((n - 0.01) * 100) / 100
        if n + 1e-9 < m["min_size"]:
            return None
        want[k] = (token, price, n)
        if joined:
            self.__dict__.setdefault("_joins", set()).add(k)
        return k

    def _live_pull(self, cid, why, cool, now, detail=None):
        """One of the brain's senses: a market's real orders out of the book at once (cancelled behind; what sellers took
        of them recorded) and the market out for `cool` seconds, with why."""
        pause = self.__dict__.setdefault("_live_pause", {})
        was = pause.get(cid, 0)
        pause[cid] = max(was, now + cool)
        self._pause_why[cid] = why
        keys = [k for k in list(self.live_orders) if k[0] == cid]
        for key in keys:
            o = self.live_orders.pop(key, None)
            if o and self.trader:
                threading.Thread(target=self._live_drop, args=(key, o, time.time(), 3, True), daemon=True).start()
        if keys or was <= now:
            self._brain_event(now, cid, why, {"orders": len(keys), "until": round(pause[cid]), **(detail or {})})

    def _live_canary(self, asset, best_bid, now=None, best_ask=None):
        """The canary (the professor of chaos's: the other makers are better informed, and a market they leave is about to
        move): an order of ours that became the best price on its book because the others pulled theirs, and the market is
        out for BRAIN_CANARY_COOL. A price_change of the market's socket carries each book's best bid."""
        if not (self._brain_use or {}).get("canary") or not self.live_orders:
            return
        def num(x):
            try:
                return float(x)
            except (TypeError, ValueError):
                return 0.0
        bb, ba = num(best_bid), num(best_ask)
        now = now or time.time()
        for k, o in list(self.live_orders.items()):
            if o.get("token") != asset or o.get("out") or o.get("join"):
                continue  # (a selldown sale rests at the best price by design: being the best there is not the others leaving)
            if o.get("sell"):  # (a sale rests on the ask side of its own token: there the others' asks leave us first)
                if ba <= 0:
                    continue
                ahead = ba < round(1 - o["price"], 6) - 1e-9
            else:
                if bb <= 0:
                    continue
                ahead = bb > o["price"] + 1e-9
            if ahead:
                o.pop("canary_t", None)  # (the others are back ahead of us)
            elif now - (o.get("since") or 0) > 2:
                first = o.setdefault("canary_t", now)
                if now - first >= BRAIN_CANARY_HOLD:
                    # (1.505: which order, and the book's best prices then: the canary's own card can be judged later)
                    self._live_pull(k[0], "canary", BRAIN_CANARY_COOL, now,
                                    {"side": k[1], "price": o["price"], "sell": bool(o.get("sell")), "bb": bb, "ba": ba})
                    return

    def _brain_jump(self, s, sib, ts):
        """A trade moved a market's price (mm_print): in real money its family steps aside, and with "wait" on the market
        itself stays out BRAIN_WAIT."""
        use = self._brain_use or {}
        if not use:
            return
        mine = {k[0] for k in list(self.live_orders)} | set(self.live_pick)
        if use.get("fam"):
            for x in sib:
                if x["m"]["cid"] in mine:
                    self._live_pull(x["m"]["cid"], "family", BRAIN_FAM_COOL, ts)
        if use.get("wait") and s["m"]["cid"] in mine:
            self._live_pull(s["m"]["cid"], "jump", BRAIN_WAIT, ts)

    def _brain_sides(self, key, cid):
        """Real money's Yes and No bought in a market (shares), less the pairs merged back into cash."""
        yes = no = merged = 0.0
        for d, st in self.db.execute("SELECT detail, status FROM live_trades WHERE test=? AND key=? AND status IN ('filled', 'merged')",
                                     (key, cid)).fetchall():
            x = json.loads(d)
            n = float(x.get("shares") or 0)
            if st == "merged":
                merged += n
            elif x.get("sold") == "yes":
                yes -= n
            elif x.get("sold") == "no":
                no -= n
            elif x.get("side") == "buy":
                yes += n
            else:
                no += n
        return yes - merged, no - merged

    def _brain_uncontested(self, now):
        """Each market's share of yesterday's lab reward ("mid", always quoting) from minutes nobody else was in the band."""
        out = {}
        for cid, r, c in self.db.execute("SELECT cid, reward, contested FROM mm_rew WHERE var='mid' AND day=?", (_day(now - 86400),)).fetchall():
            if (r or 0) > 0:
                out[cid] = max(0.0, 1 - (c or 0) / r)
        return out

    def _brain_scores(self, key, W, stake, now):
        """The markets the brain may be in, each with the reward a day expected there ({cid: $}), and why each other one
        may not ({cid: reason}). Expected: half what our order would get on the book now (the pool's rate of this hour
        times our share at the stake times the time the lab's same way was in the book), half what was really paid there
        (or else the lab's, at the stake, times BRAIN_REWARD_X)."""
        f = stake / MM_CAPITAL
        B = W.get("brain") or {}
        paid = self._live_paid_rate(key)
        unc = self._brain_uncontested(now)
        y, t = _day(now - 86400), _day(now)
        span = 1440 + (now - _day_ts(t)) / 60
        lab = {}
        for cid, var, mins, rew in self.db.execute("SELECT cid, var, SUM(minutes), SUM(reward) FROM mm_rew WHERE day IN (?,?) "
                                                    "AND var IN ('near', 'step') GROUP BY cid, var", (y, t)).fetchall():
            lab.setdefault(cid, {})[var] = (mins or 0.0, rew or 0.0)
        dem = B.get("demoted") or {}
        out, why = {}, {}
        for cid, s in self.mm.items():
            m = s["m"]
            q = s["v"]["near"].get("last") if "near" in s["v"] else None
            shares = stake / max(0.5, q["bid"] + 1 - q["ask"]) if q else stake
            reason = ("אין קופת תגמול" if (m.get("rate") or 0) <= 0
                      else f"פחות מ-{BRAIN_DAYS_LEFT} ימים לסוף" if now >= m["end_ts"] - BRAIN_DAYS_LEFT * 86400
                      else "שוק \"יגיד / יזכיר\"" if m.get("cat") == "mentions" or MENTIONS.search(m.get("q") or "")
                      else "בהפסקה: פולימרקט שילמה פחות מחצי מהחישוב" if dem.get(cid, 0) > now
                      else f"אתמול {round(unc[cid] * 100)}% מהתגמול היה בלי מתחרים: הם עזבו" if unc.get(cid, 0) > BRAIN_UNCONTESTED
                      else "מתחת לגודל המינימלי של התגמול" if shares + 1e-9 < (m.get("min_size") or 0)
                      else "פוליטיקה: לא נכנסים לשווקים חדשים" if (BRAIN_NEW_FILTERS and cid not in self.live_pick
                                                                     and "politic" in str(m.get("cat") or "").lower())
                      else "מחיר 40¢–60¢: לא נכנסים לשווקים חדשים" if (BRAIN_NEW_FILTERS and cid not in self.live_pick and s.get("mid") is not None
                                                                     and BRAIN_MID_OUT[0] <= s["mid"] <= BRAIN_MID_OUT[1])
                      else None)
            if reason:
                why[cid] = reason
                continue
            inst = None
            if q:
                k, v = stake / (q["bid"] + 1 - q["ask"]), q["v"]
                mine = qmin(((v - (q["mid"] - q["bid"])) / v) ** 2 * k, ((v - (q["ask"] - q["mid"])) / v) ** 2 * k, q["mid"])
                share = mine / (mine + q["others"]) if mine + q["others"] > 0 else 0.0
                mins = (lab.get(cid, {}).get("near") or (0.0, 0.0))[0]
                inst = share * m["rate"] * (min(1.0, mins / span) if mins else 0.5)
            L = lab.get(cid, {})
            mins, rew = L.get("near") if (L.get("near") or (0, 0))[0] >= 600 else (L.get("step") or (0.0, 0.0))
            hist = paid[cid] if cid in paid else (rew / span * 1440 * f * BRAIN_REWARD_X if mins else None)
            got = [x for x in (inst, hist) if x is not None]
            if not got:
                why[cid] = "עוד אין נתונים"
                continue
            out[cid] = round(sum(got) / len(got), 4)
        return out, why

    def _brain_demote(self, key, B, now):
        """A market Polymarket paid under BRAIN_DEMOTE_RATIO of our count today, after BRAIN_DEMOTE_MINUTES of our
        orders in it, rests BRAIN_DEMOTE_HOURS (Canada, 27.11.2026: our count $10.28, paid $1.95). True if one did."""
        dem = B.setdefault("demoted", {})
        hit = False
        for cid, mins, pred, paid in self.db.execute("SELECT cid, minutes, predicted, paid FROM live_rew WHERE test=? AND day=?",
                                                     (key, _day(now))).fetchall():
            if ((mins or 0) >= BRAIN_DEMOTE_MINUTES and paid is not None and (pred or 0) > 0.05 and paid < BRAIN_DEMOTE_RATIO * pred
                    and dem.get(cid, 0) <= now):
                dem[cid] = now + BRAIN_DEMOTE_HOURS * 3600
                hit = True
                self._brain_event(now, cid, "demote", {"paid": round(paid, 3), "counted": round(pred, 3)})
        for c in [c for c, t in dem.items() if t <= now - 86400]:
            dem.pop(c)
        return hit

    def _brain_theme(self, cid):
        """A market's theme: the first of BRAIN_THEMES its question names, else its family (its event), else itself."""
        m = (self.mm.get(cid) or {}).get("m")
        if not m:  # (a market let go: its question and family from the table; till 1.473 it lost its theme)
            r = self.db.execute("SELECT q, fam FROM mm_markets WHERE cid=?", (cid,)).fetchone()
            m = {"q": r[0], "fam": r[1]} if r else {}
        text = m.get("q") or ""
        return next((k for k, r in BRAIN_THEME_RE if r.search(text)), None) or ("fam:" + m["fam"] if m.get("fam") else cid)

    def _brain_held(self, key):
        """The unpaired shares real money holds, by market: their worth at the middle now ($), markets still running."""
        out = {}
        for cid, in self.db.execute("SELECT DISTINCT key FROM live_trades WHERE test=? AND status='filled'", (key,)).fetchall():
            yes, no = self._brain_sides(key, cid)
            n = yes - no
            if abs(n) < 1:
                continue
            s = self.mm.get(cid)
            mid = s.get("mid") if s else None
            if mid is None:  # (1.472: a market let go, its pool gone, is still held: its last price. Till then it fell out of
                #  the count and the cap could lift with nothing really less held; the audit of 29.11.2026)
                r = self.db.execute("SELECT mid, outcome FROM mm_markets WHERE cid=?", (cid,)).fetchone()
                if not r or r[1] is not None or r[0] is None:
                    continue  # (settled: no longer held in a running market)
                mid = r[0]
            out[cid] = abs(n) * (mid if n > 0 else 1 - mid)
        return out

    def _brain_placeable(self, key, cid):
        """Can an order be placed in this market now: shares held to sell (at least its least size), or the cash for its
        least size on its cheaper side. True when the cash isn't known."""
        cash = self.__dict__.get("_brain_cash")
        s = self.mm.get(cid)
        if cash is None or not s:
            return True
        ms = s["m"].get("min_size") or 0
        yes, no = self._brain_sides(key, cid)
        if abs(yes - no) >= max(ms, 1):
            return True
        q = s["v"]["near"].get("last") if "near" in s["v"] else None
        price = min(q["bid"], 1 - q["ask"]) if q else 0.5
        return cash - BRAIN_CASH_RESERVE >= ms * price

    def _brain_pick(self, var, W, stake, now):
        """The brain's markets (1.470: see BRAIN_PER_THEME): those it may be in (_brain_scores), ranked by their smoothed
        score; one of a family and BRAIN_PER_THEME of a theme; a market in stays at least BRAIN_MIN_STAY (unless it may no
        longer be quoted, or nothing of ours rested in it for BRAIN_DEAD), then while among the best 2N; a newcomer
        BRAIN_SWITCH_X times better takes the weakest's place, one swap in BRAIN_SWITCH_EVERY; one left is not taken
        again for BRAIN_REENTER; past BRAIN_HOLD_CAP of shares held, only markets holding shares fill a place."""
        key = "mm:" + var
        B = W["brain"]
        n = int(W.get("markets") or LIVE_MM_MARKETS)
        changed = self._brain_demote(key, B, now)
        raw, why = self._brain_scores(key, W, stake, now)
        ema = self.__dict__.setdefault("_brain_ema", {})
        last, self._brain_ema_at = self.__dict__.get("_brain_ema_at") or now, now
        a = 1 - 0.5 ** (max(0.0, now - last) / 60 / BRAIN_SMOOTH)  # (by the time that passed: a minute's read, or a gap)
        for c, x in raw.items():
            ema[c] = x if c not in ema else ema[c] + a * (x - ema[c])
        for c in [c for c in ema if c not in raw]:
            ema.pop(c)
        S = {c: round(ema[c], 4) for c in raw}
        self._brain_scored, self._brain_why = S, why
        rank = sorted(S, key=lambda c: -S[c])
        top = set(rank[:2 * n])
        entered, left = B.setdefault("entered", {}), B.setdefault("left", {})
        # (1.472: a market picked before the stay rule began had no time of entry, and counted as entered "now" at every
        #  look: young for ever, never ranked out, never swapped; the audit of 29.11.2026. Its stay starts at the first look)
        for c in self.live_pick:
            if c not in entered:
                entered[c] = now
                changed = True
        t0 = self.__dict__.setdefault("_brain_t0", now)
        rested = self.__dict__.setdefault("_brain_rested", {})
        for k in list(self.live_orders):
            rested[k[0]] = now
        held = self._brain_held(key)
        tot = sum(held.values())
        full = tot >= BRAIN_HOLD_CAP or (self.__dict__.get("_brain_full_on", False) and tot >= BRAIN_HOLD_OFF)
        # (cap_rest, the research card's: the cap counting the resting buys' dollars too)
        # (the panel's review of 1.477: only the side that adds to a market's unpaired holding, the larger of the two where
        #  nothing is held; a buy that pairs what is held lowers it. Summed, a market quoting both sides rested $100)
        by = {}
        for (c, side), o in list(self.live_orders.items()):
            if not o.get("sell"):
                y, n_ = by.get(c, (0.0, 0.0))
                d = o["price"] * max(0.0, o["shares"] - (o.get("matched") or 0.0))
                by[c] = (y + d, n_) if side == "yes" else (y, n_ + d)
        rest = 0.0
        for c, (y, n_) in by.items():
            h = self._live_net(c)
            rest += y if h >= 1 else n_ if h <= -1 else max(y, n_)
        self._brain_held_now = held
        shadow = tot + rest >= BRAIN_HOLD_CAP or (self.__dict__.get("_caprest_on", False) and tot + rest >= BRAIN_HOLD_OFF)
        self._caprest_on = shadow
        if (B.get("use") or {}).get("cap_rest"):
            full = shadow
        self._caprest_gap = shadow and not full
        self._brain_full_on = full
        # (1.472: past the cap a free place goes only to a market holding enough that its orders there pair what is held:
        #  past the per-market limit (MM_EXPOSURE at the stake), where only that side is quoted. Till then a market with a
        #  few shares counted as held, quoted both sides in full and could add a whole order; the audit of 29.11.2026)
        pairing = BRAIN_MKT_CAP
        self._brain_full = (round(sum(held.values()), 2), full)
        fam = lambda c: self.mm[c]["m"].get("fam") or c
        theme = {c: self._brain_theme(c) for c in set(S) | set(self.live_pick) if c in self.mm}

        th_held = collections.Counter()  # (the research card's theme guard: a theme's dollars held, the markets left too)
        for c, v in held.items():
            th_held[self._brain_theme(c)] += v
        tcap = (B.get("use") or {}).get("theme_cap")

        def fits(c, keep):
            return (sum(1 for k in keep if fam(k) == fam(c)) < BRAIN_PER_FAMILY
                    and sum(1 for k in keep if theme.get(k) == theme.get(c)) < BRAIN_PER_THEME
                    and not (tcap and c not in self.live_pick and th_held.get(theme.get(c) or self._brain_theme(c), 0.0) >= tcap))
        keep = []
        for c in sorted(self.live_pick, key=lambda c: -S.get(c, -1.0)):
            if c not in S:
                continue  # (it may no longer be quoted: a hard reason)
            since = entered.get(c) or now
            young = now - since < BRAIN_MIN_STAY
            dead = now - since >= BRAIN_DEAD and now - rested.get(c, max(since, t0)) >= BRAIN_DEAD
            if dead or (not young and c not in top):
                continue
            if len(keep) < n and fits(c, keep):
                keep.append(c)
        if len(keep) >= n and not full and now - (B.get("last_swap") or 0) >= BRAIN_SWITCH_EVERY:
            old = [c for c in keep if now - (entered.get(c) or now) >= BRAIN_MIN_STAY]
            weak = min(old, key=lambda c: S[c]) if old else None
            new = weak and next((c for c in rank if c not in keep and now - left.get(c, 0) >= BRAIN_REENTER
                                 and fits(c, [k for k in keep if k != weak])), None)
            if new and S[new] >= BRAIN_SWITCH_X * S[weak]:
                keep[keep.index(weak)] = new
                B["last_swap"] = now
                self._brain_event(now, new, "swap", {"out": weak, "score": S[new], "was": S[weak]})
        for c in rank:
            if len(keep) >= n:
                break
            if c in keep or S[c] <= 0 or now - left.get(c, 0) < BRAIN_REENTER or (full and held.get(c, 0.0) < pairing):
                continue
            if not self._brain_placeable(key, c):
                continue  # (1.473: no order could be placed there now: it would sit dead, then be barred for hours)
            if fits(c, keep):
                keep.append(c)
        self._rs_theme(now, keep, th_held)
        self._rs_caprest(now, keep, held, pairing)
        if set(keep) != set(self.live_pick):
            gone = [c for c in self.live_pick if c not in keep]
            self._brain_event(now, None, "pick", {"in": [c for c in keep if c not in self.live_pick], "out": gone,
                                                  "why": {c: why.get(c) or ("no order" if c in S else "") for c in gone}, "full": full})
            for c in gone:
                left[c] = now
                entered.pop(c, None)
            for c in keep:
                entered.setdefault(c, now)
            changed = True
        for c in [c for c, t in left.items() if now - t >= BRAIN_REENTER]:
            left.pop(c)
        self.live_pick = keep
        if changed:
            # (1.553, the team's review: B is the copy read at the pass's start, before the cash was read over the network; saved
            #  whole, it undid a push or an "off" of the owner's made in those seconds. Only its own fields now, and never a brain
            #  switched off since)
            with self.lock:
                Ws = self.winners()
                if key in Ws and Ws[key].get("brain") is not None:
                    for f in ("entered", "left", "demoted", "last_swap"):  # (what this pass changes: _brain_demote's and the pick's)
                        if f in B:
                            Ws[key]["brain"][f] = B[f]
                    self._save_winners(Ws)
        return [self.mm[c] for c in keep]

    def _brain_scoring(self, key, now):
        """Polymarket's own word on each resting order, every BRAIN_SCORE_EVERY: does it score? One that doesn't, twice in a
        row, takes its market out for BRAIN_UNSCORED_PAUSE. The answers are counted by market and day (live_rew sc/unsc)."""
        t = self.trader
        if not hasattr(t, "order_scoring") or now - self.__dict__.get("_score_at", 0) < BRAIN_SCORE_EVERY:
            return
        self._score_at = now
        for k, o in list(self.live_orders.items()):
            if o.get("out") or now - (o.get("since") or now) < 60:
                continue
            try:
                ok = bool(t.order_scoring(o["id"]))
            except Exception as e:
                self._note("live", False, f"order scoring: {e}")
                return
            o["unsc"] = 0 if ok else (o.get("unsc") or 0) + 1
            with self.lock:
                self.db.execute("UPDATE live_rew SET sc=COALESCE(sc, 0)+?, unsc=COALESCE(unsc, 0)+? WHERE test=? AND cid=? AND day=?",
                                (1 if ok else 0, 0 if ok else 1, key, k[0], _day(now)))
                self.db.commit()
            if o["unsc"] >= 2:
                self._live_pull(k[0], "unscored", BRAIN_UNSCORED_PAUSE, now)

    def _brain_merge(self, key, now):
        """Every complete Yes + No pair real money holds, merged back into $1 (every BRAIN_MERGE_EVERY; a market that failed
        is tried again after BRAIN_MERGE_RETRY). In its own thread: the merge waits for the chain."""
        t = self.trader
        if not hasattr(t, "merge") or self.__dict__.get("_merging") or now - self.__dict__.get("_merge_at", 0) < BRAIN_MERGE_EVERY:
            return
        self._merge_at = now
        tries = self.meta("brain_merge_try") or {}
        ended = {r[0] for r in self.db.execute("SELECT cid FROM mm_markets WHERE outcome IS NOT NULL").fetchall()}
        todo = []
        for cid, in self.db.execute("SELECT DISTINCT key FROM live_trades WHERE test=? AND status='filled'", (key,)).fetchall():
            n = min(self._brain_sides(key, cid))
            if n >= BRAIN_MERGE_MIN and cid not in ended and now - tries.get(cid, 0) >= BRAIN_MERGE_RETRY:
                todo.append((cid, n))
        if todo:
            self._merging = True
            threading.Thread(target=self._brain_merge_run, args=(key, todo, now, tries), daemon=True).start()

    def _brain_merge_run(self, key, todo, now, tries):
        try:
            for cid, n in todo:
                tries[cid] = now
                try:
                    res = self.trader.merge(cid)
                except Exception as e:
                    self._brain_event(now, cid, "merge_failed", {"pairs": round(n, 2), "error": f"{type(e).__name__}: {e}"[:200]})
                    continue
                self._live_trade(time.time(), key, cid, {"shares": round(n, 4), "by": "brain", "result": str(res)[:120]}, 0.0, "merged")
                with self.lock:
                    self.db.execute("INSERT INTO live_events VALUES (?,?,?,?)", (key, time.time(), "merge", round(n, 4)))
                    self.db.commit()
                self._brain_event(now, cid, "merge", {"pairs": round(n, 2)})
        finally:
            with self.lock:
                self.set_meta("brain_merge_try", tries)
            self._merging = False

    def _day_marks(self, now):
        """Each market real money has bought in, its price at the day's turn, kept once a day (the first minute after
        midnight UTC): the daily chart's closed days stay as they closed (live_ledger)."""
        y = _day(now - 86400)
        if self.__dict__.get("_marked") == y:
            return
        with self.lock:
            if not self.db.execute("SELECT 1 FROM day_marks WHERE day=? LIMIT 1", (y,)).fetchone():
                for cid, in self.db.execute("SELECT DISTINCT key FROM live_trades WHERE status='filled'").fetchall():
                    s = self.mm.get(cid)
                    mid = s.get("mid") if s else None
                    if mid is None:
                        r = self.db.execute("SELECT mid, outcome FROM mm_markets WHERE cid=?", (cid,)).fetchone()
                        mid = r and (r[1] if r[1] is not None else r[0])
                    if mid is not None:
                        self.db.execute("INSERT OR IGNORE INTO day_marks VALUES (?,?,?)", (y, cid, mid))
                self.db.commit()
        self._marked = y

    # --- the research card of 29.11.2026 (see RS_GUARDS) ---
    def rs_start(self):
        """When the research's window began: the first whole UTC hour after it was built."""
        st = self.meta("rs_start")
        if st is None:
            st = (int(time.time() // 3600) + 1) * 3600.0
            self.set_meta("rs_start", st)
        return st

    def _rs_event(self, now, guard, cid, kind, value=0.0, detail=None):
        with self.lock:
            self.db.execute("INSERT INTO rs_events VALUES (?,?,?,?,?,?)", (now, guard, cid, kind, value, json.dumps(detail or {})))
            self.db.commit()

    def _rs_theme(self, now, keep, th_held):
        """The theme guard's shadow: each market entered while its theme held RS_THEME_CAPS[0] or more opens an episode
        (closed when it leaves, with the reward our orders earned in it, by our count)."""
        if now < self.rs_start():
            return
        op = self._rs["open"]
        for c in keep:
            if c not in self.live_pick and c not in op:
                th = th_held.get(self._brain_theme(c), 0.0)
                if th >= RS_THEME_CAPS[0]:
                    op[c] = {"t": now, "theme": self._brain_theme(c), "held": round(th, 2), "rew": 0.0,
                             "caps": [x for x in RS_THEME_CAPS if th >= x]}
        for c in [c for c in op if c not in keep]:
            ep = op.pop(c)
            self._rs_event(now, "theme", c, "episode", round(ep["rew"], 4), dict(ep, end=now))

    def rs_caprest_start(self):
        """cap_rest's own window (1.477): from the first whole UTC hour after it was built."""
        st = self.meta("rs_caprest_start")
        if st is None:
            st = (int(time.time() // 3600) + 1) * 3600.0
            self.set_meta("rs_caprest_start", st)
        return st

    def _rs_caprest(self, now, keep, held, pairing):
        """cap_rest's shadow: each market entered while the cap counting resting buys would have been on and the real one
        was not, holding under its limit, opens an episode (closed when it leaves, with the reward our orders earned there)."""
        if now < self.rs_caprest_start():
            return
        op = self._rs.setdefault("cr_open", {})
        self._rs["n"]["caprest_all"] += 1
        if self.__dict__.get("_caprest_gap"):
            self._rs["n"]["caprest_min"] += 1
            for c in keep:
                if c not in self.live_pick and c not in op and held.get(c, 0.0) < pairing:
                    op[c] = {"t": now, "rew": 0.0}
        for c in [c for c in op if c not in keep]:
            ep = op.pop(c)
            self._rs_event(now, "cap_rest", c, "episode", round(ep["rew"], 4), dict(ep, end=now))
        if op or self.meta("rs_cr_open"):  # (kept across a restart: an episode open when the machine went down goes on)
            self.set_meta("rs_cr_open", op)

    def _rs_unload(self, picked, want, stake, use):
        """The unload guard: while the holdings cap is on, the side that adds to a small holding (under its limit). Shadow:
        counted by the minute, its fills marked (_live_check); live: taken out of what is wanted."""
        strip = set()
        if self.__dict__.get("_brain_full_on"):
            capx = MM_EXPOSURE * stake / MM_CAPITAL
            for s in picked:
                cid = s["m"]["cid"]
                net = self._live_net(cid)
                mid = s["mid"] or 0.5
                if abs(net) >= 1 and abs(net) * (mid if net > 0 else 1 - mid) < capx:
                    k = (cid, "yes") if net > 0 else (cid, "no")
                    if k in want:
                        strip.add(k)
        self._rs_strip = strip
        if strip and time.time() >= self.rs_start():
            self._rs["n"]["unload_min"] += len(strip)
        if use.get("unload"):
            for k in strip:
                want.pop(k, None)

    def _rs_windows(self, now, cats=None):
        """The catalysts whose window holds now: [(compiled expression, start, end, what)]. 1.480: each day, the Ornn
        index's publication window (ORNN_PUB) for its markets. cats: the list read once by a caller going over many
        times (1.553: _rs_flagged_fills read it from the database again for each fill)."""
        out = []
        d0 = _day_ts(_day(now))
        if d0 + ORNN_PUB[0] * 3600 <= now <= d0 + ORNN_PUB[1] * 3600:
            out.append((ORNN_Q, d0 + ORNN_PUB[0] * 3600, d0 + ORNN_PUB[1] * 3600, "פרסום מדד Ornn"))
        for c in (cats if cats is not None else self.meta("rs_catalysts") or [dict(x) for x in RS_CATALYSTS]):
            try:
                t = dt.datetime.fromisoformat(str(c["when"]).replace("Z", "+00:00")).timestamp()
                a, b = t - float(c.get("pre", 6)) * 3600, t + float(c.get("post", 2)) * 3600
                if a <= now <= b:
                    out.append((re.compile(c["q"], re.I), a, b, c.get("what") or ""))
            except (KeyError, ValueError, re.error):
                continue
        return out

    def _rs_hit(self, s, now, wins=None):
        """Which of the nvda / catalyst guards flags this market now."""
        q = s["m"].get("q") or ""
        out = set()
        if self._rs.get("nvda") and self._brain_theme(s["m"]["cid"]) == "nvidia":
            out.add("nvda")
        if any(r.search(q) for r, a, b, w in (wins if wins is not None else self._rs_windows(now))):
            out.add("catalyst")
        return out

    def _rs_minute(self, now):
        """Each minute: the lab's "near" quotes of the minute, and those the nvda and catalyst guards flag; flushed by the hour."""
        if now < self.rs_start():
            return
        n = self._rs["n"]
        wins = self._rs_windows(now)
        for s in self.mm.values():
            V = s["v"].get("near") or {}
            if not V.get("quote"):
                continue
            n["mins"] += 1
            hit = self._rs_hit(s, now, wins)
            if self._brain_theme(s["m"]["cid"]) == "nvidia":
                n["nvda_tot"] += 1
                n["nvda_flag"] += "nvda" in hit
            n["catalyst_flag"] += "catalyst" in hit
        if now >= RS2_START:
            self._shadow(self._rs2_minute, now)
        if now >= FLAT_START:
            self._shadow(self._flat_minute, now)
        hour = int(now // 3600)
        if self._rs["hour"] is None:
            self._rs["hour"] = hour
        if hour != self._rs["hour"] and n:
            self._rs_event(now, "all", None, "minutes", 0.0, dict(n))
            self._rs["n"] = collections.Counter()
            self._rs["hour"] = hour

    # --- the second research card (1.480, see RS_SHADOW_ONLY) ---
    def _rs_theme_jump(self, s, ts):
        """theme_jump's shadow: a trade that moved a market half its band flags its theme for RS_TJ_COOL (a theme of
        BRAIN_THEMES only: a family is the family step-aside's)."""
        th = self._brain_theme(s["m"]["cid"])
        if not th or ":" in th or th.startswith("0x") or th not in dict(BRAIN_THEMES):
            return
        tj = self._rs.setdefault("tj", {})
        tj[th] = (ts + RS_TJ_COOL, s["m"]["cid"])
        if ts >= RS2_START:
            self._rs_event(ts, "theme_jump", s["m"]["cid"], "on", 0.0, {"theme": th, "until": ts + RS_TJ_COOL})

    def _tj_hit(self, cid, ts, wins=None):
        """Is a market's theme flagged at ts by a jump in another of its markets."""
        th = self._brain_theme(cid)
        if wins is None:
            w = (self._rs.get("tj") or {}).get(th)
            return bool(w and ts <= w[0] and w[1] != cid)
        return any(t <= ts <= t + RS_TJ_COOL and src != cid for t, src, t_ in wins.get(th, ()))

    @staticmethod
    def _pol_hit(m, ts):
        """A politics market in its last RS_POL_DAYS days."""
        return "politic" in str(m.get("cat") or "").lower() and 0 < (m.get("end_ts") or 0) - ts <= RS_POL_DAYS * 86400

    def _rs2_minute(self, now):
        """Each minute, for the second card: the lab's "near" quote-minutes each guard flags, the fair values' side-minutes
        on the wrong side, the shadow takes, and the fair values logged every FV_LOG_EVERY."""
        n = self._rs["n"]
        log = now - self._rs.get("fv_log_at", 0.0) >= FV_LOG_EVERY
        if log:
            self._rs["fv_log_at"] = now
        takes = self._rs.setdefault("take_at", {})
        for s in self.mm.values():
            m = s["m"]
            q = (s["v"].get("near") or {}).get("quote")
            if q:
                n["rs2_mins"] += 1
                n["tj_flag"] += self._tj_hit(m["cid"], now)
                n["pol_flag"] += self._pol_hit(m, now)
            fv = self._fair(s, now)
            if fv is None:
                continue
            model, fair = fv
            st = s.get("st") or {}
            bb, ba = st.get("bb"), st.get("ba")
            if log:
                self.db.execute("INSERT INTO fv_log VALUES (?,?,?,?,?,?,?)", (now, m["cid"], model, round(fair, 4), bb, ba, s.get("mid")))
            gap = ORNN_GAP if model == "ornn" else NVDA_GAP
            w = (self._rs.get("ostale") or {}).get(m["cid"])
            if q and model == "ornn":
                n["ostale_tot"] += 2
                if w and now <= w[0]:
                    n["ostale_flag"] += (q.get("na", 1) > 0) if w[1] else (q.get("nb", 1) > 0)
            if q:
                n[model + "fv_tot"] += 2
                n[model + "fv_flag"] += (q.get("nb", 1) > 0 and q["bid"] >= fair + gap) + (q.get("na", 1) > 0 and q["ask"] <= fair - gap)
            if model == "ornn" and now - takes.get(m["cid"], 0.0) >= ORNN_TAKE_EVERY:
                side = "yes" if ba and fair - ba >= ORNN_TAKE_GAP else "no" if bb and bb - fair >= ORNN_TAKE_GAP else None
                if side:
                    takes[m["cid"]] = now
                    self._rs_event(now, "ornn_fv", m["cid"], "take", ORNN_TAKE_USD,
                                   {"side": side, "px": ba if side == "yes" else bb, "fair": round(fair, 4), "gpu": ORNN_RE.search(m["q"]).group(1).upper()})

    def _fair(self, s, now):
        """("ornn" | "nvda", the market's fair value of Yes), or None where no model reads it."""
        q = s["m"].get("q") or ""
        r = ORNN_RE.search(q)
        if r:
            sims = self._ornn_sims(r.group(1).upper(), int(r.group(3)), MONTHS.index(r.group(2).lower()) + 1)
            if not sims:
                return None
            x = float(r.group(4))
            return "ornn", sum(1 for a in sims if round(a, 2) > x + 1e-9) / len(sims)
        r = NVDA_CAP_RE.search(q)
        if r:
            p = self._nvda_fair(float(r.group(2)) * 1e12, int(r.group(3)), now)
            if p is None:
                return None
            below = r.group(1).lower() in ("less than", "below")
            return "nvda", p if below else 1 - p
        return None

    def _ornn_poll(self, now):
        """The Ornn index, each GPU's published days, every ORNN_EVERY (when a day was first seen is kept: when it is
        published). A read that fails waits for the next time."""
        h = (now % 86400) / 3600
        every = ORNN_FAST if ORNN_FAST_H[0] <= h <= ORNN_FAST_H[1] else ORNN_EVERY
        if now - self._rs.get("ornn_at", 0.0) < every:
            return
        self._rs["ornn_at"] = now
        for g, path in ORNN_GPUS.items():
            try:
                d = self.get(ORNN_URL.format(path), timeout=20) or {}
                rows = [(str(x["timestamp"])[:10], float(x["index_value"])) for x in d.get("data") or [] if x.get("index_value") is not None]
            except Exception as e:
                self._note("mm", False, f"ornn {g}: {e}")
                continue
            with self.lock:
                last = self.db.execute("SELECT MAX(day) FROM ornn_index WHERE gpu=?", (g,)).fetchone()[0]
                new = bool(last) and any(day > last for day, v in rows)
                mk = [x for x in self.mm.values() if (lambda r: r and r.group(1).upper() == g)(ORNN_RE.search(x["m"].get("q") or ""))] if new else []
                pre = {x["m"]["cid"]: (self._fair(x, now) or (None, None))[1] for x in mk}
                for day, v in rows:
                    self.db.execute("INSERT INTO ornn_index VALUES (?,?,?,?) ON CONFLICT(gpu, day) DO UPDATE SET value=excluded.value",
                                    (g, day, v, now))
                self.db.commit()
                if new:
                    self._ornn_jumps(g, mk, pre, now)

    def _ornn_jumps(self, gpu, mk, pre, now):
        """A new index day: each market whose fair value moved ORNN_JUMP or more. ornn_stale's window opens on it, and
        ornn_drift buys in the shadow on the move's side at the ask (sold at the bid ORNN_HOLD later, at its verdict)."""
        stale = self._rs.setdefault("ostale", {})
        for x in mk:
            cid = x["m"]["cid"]
            a, b = pre.get(cid), (self._fair(x, now) or (None, None))[1]
            if a is None or b is None or abs(b - a) < ORNN_JUMP:
                continue
            up = b > a
            stale[cid] = (now + ORNN_HOLD, up)
            if now < RS2_START:
                continue
            st = x.get("st") or {}
            self._rs_event(now, "ornn_stale", cid, "jump", round(b - a, 4), {"gpu": gpu, "up": up, "until": now + ORNN_HOLD})
            px = st.get("ba") if up else st.get("bb")
            if px:
                self._rs_event(now, "ornn_drift", cid, "trade", round(b - a, 4), {"gpu": gpu, "side": "yes" if up else "no", "px": px,
                                                                                  "pre": round(a, 4), "post": round(b, 4)})

    def _ornn_drift_view(self, now):
        """ornn_drift's trades, each sold at the bid ORNN_HOLD after it (from fv_log), in Yes cents a share."""
        by_day, gpus, rows = {}, set(), []
        for ts, cid, d in self.db.execute("SELECT ts, cid, detail FROM rs_events WHERE guard='ornn_drift' AND kind='trade' AND ts>=? ORDER BY ts",
                                          (RS2_START,)).fetchall():
            if now - ts < ORNN_HOLD:
                continue
            x = json.loads(d or "{}")
            r = self.db.execute("SELECT bb, ba FROM fv_log WHERE cid=? AND ts>=? AND ts<=? ORDER BY ts LIMIT 1",
                                (cid, ts + ORNN_HOLD, ts + ORNN_HOLD + FV_LOG_EVERY * 1.5)).fetchone()
            if not r or r[0] is None or r[1] is None:
                continue
            pnl = (r[0] - x["px"]) if x.get("side") == "yes" else (x["px"] - r[1])  # (Yes sold at its bid; No at one minus Yes's ask)
            rows.append((ts, pnl))
            by_day.setdefault(_day(ts), []).append(pnl)
            gpus.add(x.get("gpu"))
        n = len(rows)
        mean = sum(p for t, p in rows) / n if n else None
        dm = [sum(v) / len(v) for v in by_day.values()]
        t = None
        if len(dm) >= 2:
            mu = sum(dm) / len(dm)
            sd = math.sqrt(sum((x - mu) ** 2 for x in dm) / (len(dm) - 1))
            t = mu / (sd / math.sqrt(len(dm))) if sd > 0 else None
        half = n // 2
        halves = (sum(p for t_, p in rows[:half]) > 0 and sum(p for t_, p in rows[half:]) > 0) if n >= 2 else False
        verdict = "testing"
        if n >= 40:
            verdict = "PUSH" if (len(by_day) >= 15 and len(gpus) >= 3 and (mean or 0) >= 0.01 and (t or 0) >= 2 and halves) else "HOLD"
        return verdict, {"trades": n, "days_seen": len(by_day), "gpus": len(gpus), "mean": mean and round(mean * 100, 2),
                         "t": t and round(t, 2), "halves": halves}

    def _ornn_brier_view(self, now):
        """ornn_brier: December 2026's average markets, settled: the model's Brier and the market's, by GPU."""
        out = {}
        for cid, q, outcome in self.db.execute("SELECT cid, q, outcome FROM mm_markets WHERE outcome IS NOT NULL").fetchall():
            r = ORNN_RE.search(q or "")
            if not r or r.group(2).lower() != "december" or r.group(3) != "2026":
                continue
            g = r.group(1).upper()
            for day in ORNN_BRIER_DAYS:
                t = _day_ts(day) + 12 * 3600
                row = self.db.execute("SELECT fair, mid FROM fv_log WHERE cid=? AND ts>=? AND ts<=? ORDER BY ABS(ts-?) LIMIT 1",
                                      (cid, t - 900, t + 900, t)).fetchone()
                if not row or row[1] is None:
                    continue
                o = out.setdefault(g, [0.0, 0.0, 0])
                o[0] += (row[0] - outcome) ** 2
                o[1] += (row[1] - outcome) ** 2
                o[2] += 1
        per = {g: {"model": round(a / n, 4), "market": round(b / n, 4), "n": n} for g, (a, b, n) in out.items() if n}
        wins = sum(1 for v in per.values() if v["model"] < v["market"])
        tot_m, tot_k = sum(v["model"] * v["n"] for v in per.values()), sum(v["market"] * v["n"] for v in per.values())
        verdict = "testing"
        if now >= ORNN_BRIER_END and per:
            verdict = "PUSH" if wins >= min(3, len(per)) and len(per) >= 3 and tot_m < tot_k else "HOLD"
        return verdict, {"gpus": per, "wins": wins}

    def _ornn_sims(self, gpu, year, month):
        """The month's average, ORNN_SIMS times: its published days as they are, the days left as block-bootstrapped paths
        (blocks of ORNN_BLOCK of the last ORNN_WINDOW days' log changes) from the last value. Kept until a new day comes."""
        import calendar
        rows = self.db.execute("SELECT day, value FROM ornn_index WHERE gpu=? ORDER BY day", (gpu,)).fetchall()
        if len(rows) < 30:
            return None
        key = (gpu, year, month, rows[-1][0], len(rows))
        cache = self.__dict__.setdefault("_ornn_cache", {})
        if key in cache:
            return cache[key]
        nd = calendar.monthrange(year, month)[1]
        first, last = dt.date(year, month, 1), dt.date(year, month, nd)
        known = [v for d, v in rows if d[:7] == f"{year:04d}-{month:02d}"]
        last_day = dt.date.fromisoformat(rows[-1][0])
        if last_day >= last:
            out = [sum(known) / nd] if len(known) == nd else None
            cache[key] = out
            return out
        steps = (last - last_day).days
        if steps > ORNN_HORIZON:
            return None  # (too far out for daily changes to say anything)
        skip = max(0, (first - last_day).days - 1)  # (the days before the month: walked, not counted)
        vals = [v for d, v in rows[-(ORNN_WINDOW + 1):]]
        rets = [math.log(b / a) for a, b in zip(vals, vals[1:]) if a > 0 and b > 0]
        if rets:  # (no drift: the window's trend taken out, the panel's design; with it, a rising quarter was carried on)
            mu = sum(rets) / len(rets)
            rets = [r - mu for r in rets]
        if len(rets) < ORNN_BLOCK:
            return None
        rng = random.Random(f"{gpu}{year}{month}{rows[-1][0]}")
        base, s0 = sum(known), rows[-1][1]
        out = []
        for _ in range(ORNN_SIMS):
            x, tot, i = math.log(s0), 0.0, 0
            path = []
            while len(path) < steps:
                j = rng.randrange(0, len(rets) - ORNN_BLOCK + 1)
                path.extend(rets[j:j + ORNN_BLOCK])
            for k, r in enumerate(path[:steps]):
                x += r
                if k >= skip:
                    tot += math.exp(x)
            out.append((base + tot) / nd)
        for k in [k for k in cache if k[:3] == key[:3]]:
            cache.pop(k)  # (the same month at an older day)
        cache[key] = out
        return out

    def _nvda_vol(self, now):
        """NVIDIA's daily closes, once a day: its last close and the volatility of its last 120 days (a year's)."""
        if now - self._rs.get("nvol_at", 0.0) < 86400:
            return
        self._rs["nvol_at"] = now
        try:
            d = self.get("https://query1.finance.yahoo.com/v8/finance/chart/NVDA?range=1y&interval=1d", timeout=20) or {}
            r = ((d.get("chart") or {}).get("result") or [{}])[0]
            px = [p for p in (((r.get("indicators") or {}).get("quote") or [{}])[0].get("close") or []) if p]
            rets = [math.log(b / a) for a, b in zip(px, px[1:])][-120:]
            if len(rets) >= 60 and px:
                mu = sum(rets) / len(rets)
                self._rs["nvol"] = math.sqrt(sum((x - mu) ** 2 for x in rets) / (len(rets) - 1) * 252)
                self._rs.setdefault("nvda_px", px[-1])
        except Exception as e:
            self._note("mm", False, f"nvda vol: {e}")

    def _nvda_fair(self, cap, year, now):
        """P(NVIDIA's price at the year's last close < cap / NVDA_SHARES): lognormal, no drift; its last price (frozen
        while it doesn't trade)."""
        S, vol = self._rs.get("nvda_px"), self._rs.get("nvol")
        if not S or not vol:
            return None
        T = max(1.0 / 252, (dt.datetime(year, 12, 31, 21, tzinfo=dt.timezone.utc).timestamp() - now) / (365.25 * 86400))
        K = cap / NVDA_SHARES
        z = (math.log(K / S) + 0.5 * vol * vol * T) / (vol * math.sqrt(T))
        return 0.5 * (1 + math.erf(z / math.sqrt(2)))

    def _fv_at(self, cid, ts):
        """The fair value logged for a market last at or before ts (within FV_LOG_EVERY and a half)."""
        r = self.db.execute("SELECT fair, mid FROM fv_log WHERE cid=? AND ts<=? AND ts>=? ORDER BY ts DESC LIMIT 1",
                            (cid, ts, ts - FV_LOG_EVERY * 1.5)).fetchone()
        return r

    def _rs2_fills(self, start, guard):
        """The lab's "near" fills since start, marked at 60 minutes, at $100: (losses inside the guard's flag, all losses,
        flagged fills, all fills); for ornn_fv / nvda_fv only their markets."""
        f, shares = self._at_stake()
        tj = {}
        if guard == "theme_jump":
            for ts, c, d in self.db.execute("SELECT ts, cid, detail FROM rs_events WHERE guard='theme_jump' AND kind='on' AND ts>=?",
                                            (start - RS_TJ_COOL,)).fetchall():
                tj.setdefault(json.loads(d or "{}").get("theme"), []).append((ts, c, ts))
        ostale = {}
        if guard == "ornn_stale":
            for ts, c, d in self.db.execute("SELECT ts, cid, detail FROM rs_events WHERE guard='ornn_stale' AND kind='jump' AND ts>=?",
                                            (start - ORNN_HOLD,)).fetchall():
                x = json.loads(d or "{}")
                ostale.setdefault(c, []).append((ts, x.get("until", ts + ORNN_HOLD), bool(x.get("up"))))
        mk = {r[0]: {"q": r[1], "cat": r[2], "end_ts": r[3]} for r in self.db.execute("SELECT cid, q, cat, end_ts FROM mm_markets").fetchall()}
        inside = total = 0.0
        n_in = n_all = 0
        for cid, ts, side, px, sh, m60 in self.db.execute("SELECT cid, ts, side, px, sh, m60 FROM mm_fills WHERE var='near' AND ts>=? AND m60 IS NOT NULL",
                                                          (start,)).fetchall():
            m = mk.get(cid) or {}
            if guard in ("ornn_fv", "nvda_fv"):
                if not (ORNN_RE if guard == "ornn_fv" else NVDA_CAP_RE).search(m.get("q") or ""):
                    continue
                fv = self._fv_at(cid, ts)
                if not fv:
                    continue
                gap = ORNN_GAP if guard == "ornn_fv" else NVDA_GAP
                hit = px >= fv[0] + gap if side == "buy" else px <= fv[0] - gap
            elif guard == "theme_jump":
                hit = self._tj_hit(cid, ts, tj)
            elif guard == "ornn_stale":
                if cid not in ostale:
                    continue
                hit = any(a <= ts <= b and (side == ("sell" if up else "buy")) for a, b, up in ostale[cid])
            else:
                hit = self._pol_hit(m, ts)
            loss = -m60 * (shares(cid, sh) / sh if sh else 0.0)
            total += loss
            n_all += 1
            if hit:
                inside += loss
                n_in += 1
        return inside, total, n_in, n_all

    def _rs2_cards(self, now, n):
        """The second card's guards, each its facts and its verdict by its rule."""
        cards = []
        d2 = max(0.0, (now - RS2_START) / 86400)
        for g, flag_k, tot_k, need, minf in (("theme_jump", "tj_flag", "rs2_mins", RS_LONG_DAYS, RS_MIN_FLAGGED),
                                             ("pol_deadline", "pol_flag", "rs2_mins", RS_LONG_DAYS, RS_MIN_FLAGGED),
                                             ("nvda_fv", "nvdafv_flag", "nvdafv_tot", RS_LONG_DAYS, RS_MIN_FLAGGED),
                                             ("ornn_fv", "ornnfv_flag", "ornnfv_tot", ORNN_DAYS, ORNN_MIN_FILLS),
                                             ("ornn_stale", "ostale_flag", "ostale_tot", RS_LONG_DAYS, RS_MIN_FLAGGED)):
            T = n.get(flag_k, 0) / n[tot_k] if n.get(tot_k) else 0.0
            inside, total, n_in, n_all = self._rs2_fills(RS2_START, g)
            C = inside / total if total > 0 else 0.0
            ratio = C / T if T > 0 else None
            keep_share = 0.15 if g == "ornn_fv" else RS_KEEP_SHARE
            verdict = "testing"
            if d2 >= need:
                enough = (n_all if g == "ornn_fv" else n_in) >= minf
                if not enough or T <= 0:
                    verdict = "DEFAULT-HOLD"
                elif ratio is not None and ratio >= RS_KEEP_RATIO and T <= keep_share:
                    verdict = "PUSH"
                elif (ratio is not None and ratio < RS_KILL_RATIO) or T > RS_KILL_SHARE:
                    verdict = "HOLD"
                else:
                    verdict = "DEFAULT-HOLD"
            F = {"flagged": round(T, 4), "loss_share": round(C, 4), "ratio": ratio and round(ratio, 2), "fill_loss": round(total, 2),
                 "fills_in": n_in, "fills": n_all, "min_fills": minf}
            if g == "ornn_fv":
                F.update(self._ornn_takes(now))
                F["index"] = {r[0]: {"day": r[1], "value": r[2]} for r in self.db.execute(
                    "SELECT gpu, MAX(day), value FROM ornn_index GROUP BY gpu").fetchall()}
            cards.append({"key": g, "verdict": verdict, "days": round(d2, 2), "need": need, "start": RS2_START, "facts": F})
        v, F = self._ornn_drift_view(now)
        cards.append({"key": "ornn_drift", "verdict": v, "days": round(d2, 2), "need": 30, "start": RS2_START, "facts": F})
        v, F = self._flat_view(now)
        cards.append({"key": "flat_exit", "verdict": v, "days": round(max(0.0, (now - FLAT_START) / 86400), 2), "need": FLAT_DAYS,
                      "start": FLAT_START, "facts": F})
        v, F = self._ornn_brier_view(now)
        cards.append({"key": "ornn_brier", "verdict": v, "days": round(d2, 2), "need": round((ORNN_BRIER_END - RS2_START) / 86400),
                      "start": RS2_START, "facts": F})
        # unload_pass
        du = max(0.0, (now - UNLOAD_START) / 86400)
        key = self._improve_key()
        nf = self.db.execute("SELECT COUNT(*) FROM live_trades WHERE test=? AND status='filled' AND ts>=? AND json_extract(detail, '$.unload')",
                             (key, UNLOAD_START)).fetchone()[0] if key else 0
        held = (self.__dict__.get("_brain_full") or (None, False))[0]
        low = self.meta("unload_low")
        if held is not None and (low is None or held < low):
            self.set_meta("unload_low", held)
            low = held
        verdict = "testing"
        if du >= RS_DAYS:
            verdict = "KEEP" if nf >= 3 and low is not None and low < BRAIN_HOLD_OFF else "ESCALATE"
        cards.append({"key": "unload_pass", "verdict": verdict, "days": round(du, 2), "need": RS_DAYS, "start": UNLOAD_START,
                      "facts": {"fills": nf, "held": held, "low": low, "off": BRAIN_HOLD_OFF}})
        return cards

    def _ornn_takes(self, now):
        """The shadow takes so far, each marked a day after it (at the market's middle then): their number, days, GPUs,
        mean and t, in cents a share after the price paid."""
        marks, days, gpus = [], set(), set()
        for ts, cid, d in self.db.execute("SELECT ts, cid, detail FROM rs_events WHERE guard='ornn_fv' AND kind='take' AND ts>=?",
                                          (RS2_START,)).fetchall():
            if now - ts < 86400:
                continue
            x = json.loads(d or "{}")
            later = self._fv_at(cid, ts + 86400)
            if not later or later[1] is None:
                continue
            mid = later[1]
            marks.append((mid - x["px"]) if x.get("side") == "yes" else (x["px"] - mid))
            days.add(_day(ts))
            gpus.add(x.get("gpu"))
        mean = sum(marks) / len(marks) if marks else None
        t = None
        if len(marks) >= 2:
            sd = math.sqrt(sum((m - mean) ** 2 for m in marks) / (len(marks) - 1))
            t = mean / (sd / math.sqrt(len(marks))) if sd > 0 else None
        return {"takes": len(marks), "take_days": len(days), "take_gpus": len(gpus), "take_mean": mean and round(mean * 100, 2),
                "take_t": t and round(t, 2), "take_ready": len(marks) >= 40 and len(days) >= 10 and len(gpus) >= 2
                and (mean or 0) >= 0.02 and (t or 0) >= 2}

    # --- flat_exit (1.489, see RS_SHADOW_ONLY) ---
    def _flat_minute(self, now):
        """Every 5 minutes: each "near" fill FLAT_ARMS hours old gets its shadow sale at the best price on the other side;
        an unfilled one is re-joined to the best price every FLAT_REPEG (its queue then the size standing there)."""
        if now - self._rs.get("flat_at", 0.0) < 300:
            return
        self._rs["flat_at"] = now
        f, shares = self._at_stake()
        for arm, hours in FLAT_ARMS:
            due = self.db.execute("SELECT f.id, f.cid, f.side, f.px, f.sh, f.ts FROM mm_fills f LEFT JOIN flat_exit x ON x.fill_id=f.id AND x.arm=? "
                                  "WHERE f.var='near' AND f.ts>=? AND f.ts<=? AND x.fill_id IS NULL", (arm, FLAT_START, now - hours * 3600)).fetchall()
            for fid, cid, side, px, sh, t0 in due:
                st = (self.mm.get(cid) or {}).get("st") or {}
                price, queue = self._flat_join(st, side)
                k = shares(cid, sh)
                self.db.execute("INSERT OR IGNORE INTO flat_exit VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                                (fid, arm, cid, side, k, px, t0, now, price, queue, k, k, 0.0, 0.0, None, None))
        for row in self.db.execute("SELECT fill_id, arm, cid, side, t_place FROM flat_exit WHERE left>1e-9 AND t_place<=?", (now - FLAT_REPEG,)).fetchall():
            fid, arm, cid, side, tp = row
            st = (self.mm.get(cid) or {}).get("st") or {}
            price, queue = self._flat_join(st, side)
            if price is not None:
                self.db.execute("UPDATE flat_exit SET price=?, queue=?, t_place=? WHERE fill_id=? AND arm=?", (price, queue, now, fid, arm))

    @staticmethod
    def _flat_join(st, side):
        """The shadow sale's Yes price and the queue ahead of it: Yes held (a "buy" fill) sold at the best ask; No held
        (a "sell" fill) sold at No's best ask, Yes's best bid."""
        if side == "buy":
            return st.get("ba"), float(st.get("bas") or 0.0)
        return st.get("bb"), float(st.get("bbs") or 0.0)

    def _flat_print(self, cid, price, size, side, ts):
        """A print against the shadow sales resting in its market: past their queue (through: all that is left), and the
        optimistic count beside."""
        if ts < FLAT_START:
            return
        rows = self.db.execute("SELECT fill_id, arm, side, price, queue, left, left_opt FROM flat_exit WHERE cid=? AND (left>1e-9 OR left_opt>1e-9) "
                               "AND price IS NOT NULL", (cid,)).fetchall()
        for fid, arm, held, px, queue, left, left_opt in rows:
            ask = held == "buy"  # (our Yes sale rests on the ask: a buyer takes it; our No sale is Yes's bid: a seller)
            if (side == "BUY") != ask or (price < px - 1e-9 if ask else price > px + 1e-9):
                continue
            through = (price > px + 1e-9) if ask else (price < px - 1e-9)
            n = left if through else max(0.0, min(left, size - queue))
            q2 = queue if through else max(0.0, queue - size)
            n_opt = left_opt
            unit = px if ask else 1 - px  # (what a share sold brings: Yes at its price; No at one minus Yes's bid)
            self.db.execute("UPDATE flat_exit SET left=left-?, got=got+?, queue=?, left_opt=0, got_opt=got_opt+?, "
                            "t_flat=CASE WHEN left-?<=1e-9 AND t_flat IS NULL THEN ? ELSE t_flat END, "
                            "t_flat_opt=CASE WHEN t_flat_opt IS NULL THEN ? ELSE t_flat_opt END WHERE fill_id=? AND arm=?",
                            (n, n * unit, q2, n_opt * unit, n, ts, ts, fid, arm))

    def _flat_view(self, now):
        """flat_exit's card: each arm against HOLD on the fills a day old or more (P&L in $ at a real order's size, marked
        at the middle now), the time to flat, and the verdict by its rule."""
        mids = {r[0]: (r[1] if r[2] is None else r[2]) for r in self.db.execute("SELECT cid, mid, outcome FROM mm_markets").fetchall()}
        rows = self.db.execute("SELECT fill_id, arm, cid, side, sh, px, t0, left, got, t_flat, left_opt, got_opt FROM flat_exit WHERE t0<=?",
                               (now - 86400,)).fetchall()
        by = {}
        for fid, arm, cid, side, k, px, t0, left, got, t_flat, left_opt, got_opt in rows:
            mark = mids.get(cid)
            if mark is None:
                continue
            cost = px if side == "buy" else 1 - px  # (a share's price: Yes bought at px, or No at one minus it)
            held = mark if side == "buy" else 1 - mark
            hold = (held - cost) * k
            sold = k - left
            pnl = got - cost * sold + (held - cost) * left
            pnl_opt = got_opt - cost * (k - left_opt) + (held - cost) * left_opt
            by.setdefault(arm, []).append({"t0": t0, "cid": cid, "hold": hold, "pnl": pnl, "pnl_opt": pnl_opt, "money": cost * k,
                                           "flat_h": (t_flat - t0) / 3600 if t_flat else None})
        d = max(0.0, (now - FLAT_START) / 86400)
        out, verdicts = {}, {}
        for arm, xs in by.items():
            n = len(xs)
            money = sum(x["money"] for x in xs) or 1.0
            hold, pnl = sum(x["hold"] for x in xs), sum(x["pnl"] for x in xs)
            fl = sorted(x["flat_h"] if x["flat_h"] is not None else 1e9 for x in xs)
            med = fl[n // 2] if n else None
            in72 = sum(1 for h in fl if h <= 72) / n if n else 0.0
            xs.sort(key=lambda x: x["t0"])
            halves = [xs[:n // 2], xs[n // 2:]]
            half_ok = all(h and sum(x["pnl"] for x in h) >= sum(x["hold"] for x in h) - 0.01 * sum(x["money"] for x in h) for h in halves)
            days = len({_day(x["t0"]) for x in xs})
            themes = len({self._brain_theme(x["cid"]) for x in xs})
            ok = pnl >= hold - 0.01 * money and med is not None and med <= 24 and in72 >= 0.9 and half_ok
            v = "testing"
            if d >= FLAT_DAYS and n >= FLAT_MIN_FILLS and days >= 5 and themes >= 2:
                v = "PUSH" if ok else "HOLD" if pnl < hold - 0.025 * money else ("DEFAULT-HOLD" if d >= FLAT_MAX else "testing")
            elif d >= FLAT_MAX:
                v = "DEFAULT-HOLD"
            verdicts[arm] = v
            out[arm] = {"fills": n, "hold": round(hold, 2), "pnl": round(pnl, 2), "pnl_opt": round(sum(x["pnl_opt"] for x in xs), 2),
                        "diff_pct": round((pnl - hold) / money * 100, 2), "median_h": None if med is None or med >= 1e9 else round(med, 1),
                        "flat72": round(in72, 3), "days": days, "themes": themes, "verdict": v}
        pushed = [a for a, _ in FLAT_ARMS if verdicts.get(a) == "PUSH"]
        verdict = "PUSH" if pushed else ("HOLD" if verdicts and all(v == "HOLD" for v in verdicts.values()) else
                                         "DEFAULT-HOLD" if verdicts and all(v in ("HOLD", "DEFAULT-HOLD") for v in verdicts.values()) else "testing")
        return verdict, {"arms": out, "push_arm": pushed[0] if pushed else None,
                         "open": self.db.execute("SELECT COUNT(*) FROM flat_exit WHERE left>1e-9").fetchone()[0]}

    # --- Polybot 2's shadow cards (1.491, see POLY2_START) ---
    def _wins(self, now):
        """The catalysts' windows (_rs_windows), worked out once a minute: guard asks for them at every print."""
        k = int(now // 60)
        c = self._rs.get("wins")
        if not c or c[0] != k:
            c = self._rs["wins"] = (k, self._rs_windows(now))
        return c[1]

    def _shadow(self, fn, *a):
        """A shadow card's step inside the market loop: a failure of it is noted, and the loop (and real money's
        quoting, which reads the same minute) goes on (1.491)."""
        try:
            return fn(*a)
        except Exception as e:
            self._note("mm", False, f"shadow {getattr(fn, '__name__', fn)}: {type(e).__name__}: {e}")
            return None

    def _guard_flag(self, s, side, ts, why):
        """guard's new rule: a sweep through GUARD_LEVELS price levels, or a move of the middle of GUARD_MOVE, flags that
        market's side ("bid": the sellers' side, "ask": the buyers') and its theme's other markets for GUARD_COOL."""
        cid = s["m"]["cid"]
        self._rs.setdefault("gsw", {}).setdefault(cid, {})[side] = ts + GUARD_COOL
        self._rs.setdefault("gth", {})[self._brain_theme(cid)] = (ts + GUARD_COOL, cid)
        if ts >= POLY2_START:
            self._rs["n"][why] += 1

    def _guard_sides(self, s, ts):
        """guard's one toxic flag on a market at ts, by side ({"bid", "ask"}): theme_jump, pol_deadline, nvda and catalyst
        flag both, ornn_stale the side left behind, the sweep / move rule its side, and its theme's other markets both."""
        cid = s["m"]["cid"]
        if self._tj_hit(cid, ts) or self._pol_hit(s["m"], ts) or self._rs_hit(s, ts, self._wins(ts)):
            return {"bid", "ask"}
        th = (self._rs.get("gth") or {}).get(self._brain_theme(cid))
        if th and ts <= th[0] and th[1] != cid:
            return {"bid", "ask"}
        out = {k for k, until in ((self._rs.get("gsw") or {}).get(cid) or {}).items() if ts <= until}
        w = (self._rs.get("ostale") or {}).get(cid)
        if w and ts <= w[0]:
            out.add("ask" if w[1] else "bid")
        return out

    def _p2_tag(self, s, row, ts):
        """A lab "near" fill as it came (p2_tags): in select's shadow pick ("sel"), in the live pick ("live"), on a side
        guard flags ("gflag", as the flag stood before this print's own sweep)."""
        cid = s["m"]["cid"]
        for arm, hit in (("sel", cid in (self._rs.get("sel") or ())), ("live", cid in self.live_pick),
                         ("gflag", ("bid" if row["side"] == "buy" else "ask") in self._guard_sides(s, ts))):
            if hit:
                self.db.execute("INSERT OR IGNORE INTO p2_tags VALUES (?,?)", (row["id"], arm))

    def _p2_minute(self, s, mins, day, t):
        """The minute that passed, for the three cards (p2_min, by day, market and arm): the lab's "near" reward in select's
        shadow pick ("sel") and in the live pick ("live"); its side-minutes and reward ("gtot"), and those guard flags with
        the reward the flag would have cost ("gflag": both sides flagged, all of it; one, what the other alone wouldn't
        earn); "near"'s and "skew"'s holdings from POLY2_START, real dollars times the minutes' share of a day ("inv:")."""
        cid, rate = s["m"]["cid"], s["m"]["rate"]
        rows = []
        q = s["v"]["near"]["quote"]
        if q:
            rew = q["share"] * rate * mins / 1440
            if cid in (self._rs.get("sel") or ()):
                rows.append(("sel", mins, rew, 0.0))
            if cid in self.live_pick:
                rows.append(("live", mins, rew, 0.0))
            sides = {x for x, k in (("bid", "nb"), ("ask", "na")) if q.get(k, 0) > 0}
            rows.append(("gtot", mins * len(sides), rew, 0.0))
            fl = self._guard_sides(s, t) & sides
            if fl:
                rest = one_side_out(q, "buy" if "bid" in fl else "sell") if len(fl) < len(sides) else None
                rows.append(("gflag", mins * len(fl), max(0.0, rew - (rest["share"] * rate * mins / 1440 if rest else 0.0)), 0.0))
        mid = s.get("mid")
        if mid is not None:
            for var in ("near", "skew"):
                n2 = (s["v"].get(var) or {}).get("net2") or 0.0
                if abs(n2) > 1e-9:
                    held = abs(n2) * (mid if n2 > 0 else 1 - mid) * PILOT_STAKE / MM_CAPITAL
                    rows.append(("inv:" + var, mins, 0.0, held * mins / 1440))
        for arm, mi, rw, inv in rows:
            self.db.execute("INSERT INTO p2_min VALUES (?,?,?,?,?,?) ON CONFLICT(day, cid, arm) DO UPDATE SET minutes=minutes+excluded.minutes, "
                            "reward=reward+excluded.reward, inv=inv+excluded.inv", (day, cid, arm, mi, rw, inv))

    def _p2_size(self, s, q):
        """Our real order's shares at the quote q: the stake over the pair's price, the reward's least size under 1.490's rule."""
        k = PILOT_STAKE / max(0.5, q["bid"] + 1 - q["ask"])
        return min(k, float(s["m"].get("min_size") or k)) if BRAIN_MIN_ORDERS else k

    def _p2_rexp(self, s, q):
        """R: the reward a day our real order would get at the lab's "near" quote q's prices: the pool times our share of
        the band's score against the others' in it (as _brain_scores scores it)."""
        k, v, mid = self._p2_size(s, q), q["v"], q["mid"]
        mine = qmin(((v - (mid - q["bid"])) / v) ** 2 * k, ((v - (q["ask"] - mid)) / v) ** 2 * k, mid)
        return (mine / (mine + q["others"]) if mine + q["others"] > 0 else 0.0) * (s["m"].get("rate") or 0.0)

    @staticmethod
    def _p2_bucket(cat, mid, trades):
        """A market's bucket for a fill's cost: its category, its price in SEL_BANDS or not, its trades a day by SEL_TRADE_BUCKETS."""
        band = "in" if any(a <= mid <= b for a, b in SEL_BANDS) else "out"
        tr = "lo" if trades < SEL_TRADE_BUCKETS[0] else "mid" if trades <= SEL_TRADE_BUCKETS[1] else "hi"
        return f"{str(cat or 'none').lower()}|{band}|{tr}"

    def _p2_buckets(self, now):
        """Each bucket's multiplier: the lab's "near" fills' loss a share a day on (-m1d over the shares) over p(1-p) at the
        fill, their mean by bucket over the last SEL_BUCKET_DAYS, shrunk toward all of them by SEL_SHRINK fills' weight. An
        hour kept."""
        c = self.__dict__.get("_p2_bk")
        if c and 0 <= now - c[0] < 3600:
            return c[1]
        cat = dict(self.db.execute("SELECT cid, cat FROM mm_markets").fetchall())
        prints = {(c_, d): n for c_, d, n in self.db.execute("SELECT cid, day, n FROM mm_prints WHERE day>=?",
                                                              (_day(now - SEL_BUCKET_DAYS * 86400),)).fetchall()}
        by, allk = collections.defaultdict(list), []
        for cid, ts, px, sh, mid0, m1d in self.db.execute("SELECT cid, ts, px, sh, mid0, m1d FROM mm_fills WHERE var='near' AND m1d IS NOT NULL "
                                                          "AND ts>=? AND sh>0", (now - SEL_BUCKET_DAYS * 86400,)).fetchall():
            p = mid0 if mid0 is not None else px
            k = (-m1d / sh) / max(0.01, p * (1 - p))
            by[self._p2_bucket(cat.get(cid), p, prints.get((cid, _day(ts)), 0))].append(k)
            allk.append(k)
        g = sum(allk) / len(allk) if allk else 0.0
        T = {"all": g, "n": len(allk), "b": {b: ((sum(x) + SEL_SHRINK * g) / (len(x) + SEL_SHRINK), len(x)) for b, x in by.items()}}
        self._p2_bk = (now, T)
        return T

    def _p2_cost(self, s, q, now):
        """A fill's expected cost at our real order's size, $: p(1-p) times its bucket's multiplier (never below 0: no fill
        is counted a gain) times the shares."""
        B = self._p2_buckets(now)
        mid = q["mid"]
        mult = (B["b"].get(self._p2_bucket(s["m"].get("cat"), mid, self._prints_day(s, now))) or (B["all"], 0))[0]
        return max(0.0, mult) * mid * (1 - mid) * self._p2_size(s, q)

    def _p2_fills_day(self, now, days):
        """The lab's "near" fills a day by market and side ({(cid, "buy" | "sell"): n}) over the last `days`; a minute kept."""
        c = self.__dict__.setdefault("_p2_fd", {})
        hit = c.get(days)
        if not hit or hit[0] != int(now // 60):
            d = collections.Counter()
            for cid, side, n in self.db.execute("SELECT cid, side, COUNT(*) FROM mm_fills WHERE var='near' AND ts>=? GROUP BY cid, side",
                                                (now - days * 86400,)).fetchall():
                d[(cid, side)] = n / days
            hit = c[days] = (int(now // 60), d)
        return hit[1]

    def _skew_quote(self, s, V, st, tick, bids, asks, now):
        """skew's quote: "near"'s on both sides whatever it holds, skewed on its own holding (skew_quote); the side that
        reduces alone past SKEW_CAP, or when the adding side's fills a day (the last day's "near" fills there) times a
        fill's cost (_p2_cost) pass SKEW_AS_X of the reward a day (_p2_rexp)."""
        q = quote_near(st, s["m"]["v"], tick, 0.0, bids, asks)
        net = V["net"]
        if q is None or abs(net) < 1e-9:
            return q
        mid = q["mid"]
        held = abs(net) * (mid if net > 0 else 1 - mid) * PILOT_STAKE / MM_CAPITAL
        add = "buy" if net > 0 else "sell"
        lam = self._p2_fills_day(now, 1).get((s["m"]["cid"], add), 0.0)
        reduce = held > SKEW_CAP or lam * self._p2_cost(s, q, now) > SKEW_AS_X * self._p2_rexp(s, q)
        return skew_quote(q, add, held, tick, bids, asks, reduce)

    def _sel_why(self, s, now):
        """Why select's hard filters keep a market out of its pick, or None."""
        m, mid = s["m"], s.get("mid")
        cat = str(m.get("cat") or "none").lower()
        q = m.get("q") or ""
        return ("no pool" if (m.get("rate") or 0) <= 0
                else "ends" if now >= (m.get("end_ts") or 0) - BRAIN_DAYS_LEFT * 86400
                else "mentions" if cat == "mentions" or MENTIONS.search(q)
                else "category" if "politic" in cat or cat in ("none", "")
                else "price" if mid is None or not any(a <= mid <= b for a, b in SEL_BANDS)
                else "min_size" if (m.get("min_size") or 0) > SEL_MAX_SIZE
                else "band" if (m.get("v") or 0) < SEL_MIN_BAND - 1e-9
                else "busy" if self._prints_day(s, now) > SEL_MAX_TRADES
                else "sport/weather/crypto" if any(k in cat for k in ("sport", "weather", "crypto")) or SEL_OUT_RE.search(q)
                else None)

    def _sel_pick(self, now):
        """select's shadow pick, every SEL_EVERY: as many markets as the live maker's, by score R - C (_p2_rexp; C the last
        SEL_FILL_DAYS' "near" fills a day there times _p2_cost), past the hard filters (_sel_why) and C <= SEL_COST_X R;
        SEL_PER_THEME of a theme, and while a theme holds over SEL_THEME_SHARE of the pick's R its weakest makes way (as long
        as another takes its place). Kept across a restart; each change an event."""
        if now - self._rs.get("sel_at", 0.0) < SEL_EVERY:
            return
        self._rs["sel_at"] = now
        self._wallet_mark(now)
        n = int((self.winners().get(self._improve_key() or "") or {}).get("markets") or LIVE_MM_MARKETS)
        fd = self._p2_fills_day(now, SEL_FILL_DAYS)
        cand, why = {}, collections.Counter()
        for cid, s in self.mm.items():
            q = s["v"]["near"].get("last") if "near" in s["v"] else None
            r = "no quote" if not q or not s.get("t") or now - s["t"] > MM_GAP else self._sel_why(s, now)
            if r is None:
                R = self._p2_rexp(s, q)
                C = (fd.get((cid, "buy"), 0.0) + fd.get((cid, "sell"), 0.0)) * self._p2_cost(s, q, now)
                r = "cost" if C > SEL_COST_X * R else "score" if R - C <= 0 else None
            if r:
                why[r] += 1
                continue
            cand[cid] = {"score": R - C, "R": R, "C": C, "theme": self._brain_theme(cid)}
        rank = sorted(cand, key=lambda c: -cand[c]["score"])
        banned, pick = set(), []
        while True:
            new = []
            for c in rank:
                if len(new) >= n:
                    break
                if c not in banned and sum(1 for k in new if cand[k]["theme"] == cand[c]["theme"]) < SEL_PER_THEME:
                    new.append(c)
            if pick and len(new) < len(pick):
                break  # (a theme's share can't come down without fewer markets: the pick before stands)
            pick = new
            tot = sum(cand[c]["R"] for c in pick)
            th = collections.Counter()
            for c in pick:
                th[cand[c]["theme"]] += cand[c]["R"]
            over = [t for t, r in th.items() if tot > 0 and r > SEL_THEME_SHARE * tot]
            if not over:
                break
            t = max(over, key=lambda t: th[t])
            banned.add(min((c for c in pick if cand[c]["theme"] == t), key=lambda c: cand[c]["score"]))
        old = list(self._rs.get("sel") or [])
        if set(pick) != set(old):
            if now >= POLY2_START - 86400:
                self._rs_event(now, "select", None, "pick", float(len(pick)), {"in": [c for c in pick if c not in old],
                                                                                "out": [c for c in old if c not in pick]})
            self.set_meta("p2_sel", pick)
        self._rs["sel"] = pick
        self._rs["sel_info"] = {"at": now, "n": n, "why": dict(why), "cand": len(cand),
                                "pick": [dict(cand[c], cid=c, score=round(cand[c]["score"], 4), R=round(cand[c]["R"], 4),
                                              C=round(cand[c]["C"], 4)) for c in pick]}

    @staticmethod
    def _p2_val(mids, shares, cid, side, px, sh, m1d):
        """A lab fill's worth at a real order's size a day on (m1d; younger, at the middle now), times BRAIN_FILL_X."""
        k = shares(cid, sh)
        if m1d is not None and sh:
            return m1d * k / sh * BRAIN_FILL_X
        return fill_pnl(side, px, k, mids[cid]) * BRAIN_FILL_X if mids.get(cid) is not None else 0.0

    @staticmethod
    def _p2_verdict(n_days, sample, rule):
        """By the window's rule: "testing" before POLY2_DAYS whole days; then rule() with the sample (its verdict, or None
        when it decides nothing); short of the sample, or undecided, on to POLY2_MAX, then DEFAULT-HOLD."""
        if n_days < POLY2_DAYS:
            return "testing"
        v = rule() if sample else None
        return v or ("DEFAULT-HOLD" if n_days >= POLY2_MAX else "testing")

    def _p2_cards(self, now, n):
        """Polybot 2's three shadow cards (select, skew, guard), each its facts and its verdict by its rule."""
        d = max(0.0, (now - POLY2_START) / 86400)
        days = [_day(POLY2_START + i * 86400) for i in range(min(int(d), POLY2_MAX))]
        f, shares = self._at_stake()
        mids = {r[0]: (r[1] if r[2] is None else r[2]) for r in self.db.execute("SELECT cid, mid, outcome FROM mm_markets").fetchall()}
        for c, s in self.mm.items():
            if s.get("mid") is not None:
                mids[c] = s["mid"]
        out = []
        for key, fn in (("select", self._sel_view), ("skew", self._skew_view), ("guard", self._guard_view)):
            v, F = fn(now, days, f, shares, mids, n)
            out.append({"key": key, "verdict": v, "days": round(d, 2), "need": POLY2_DAYS, "start": POLY2_START, "facts": F})
        return out

    def _sel_view(self, now, days, f, shares, mids, n):
        """select: the shadow pick's markets against the live pick's, while in each, by the whole day, per $1k-day quoted."""
        dset, d0 = set(days), _day(POLY2_START)
        net = {a: collections.Counter() for a in ("sel", "live")}  # (arm) -> {(cid, day): $}
        qd = {a: collections.Counter() for a in ("sel", "live")}  # (arm) -> {(cid, day): $1k-days quoted}
        rew_th = collections.Counter()
        for day, cid, arm, mins, rew in self.db.execute("SELECT day, cid, arm, minutes, reward FROM p2_min WHERE arm IN ('sel', 'live') AND day>=?",
                                                        (d0,)).fetchall():
            if day in dset:
                net[arm][(cid, day)] += (rew or 0.0) * f * BRAIN_REWARD_X
                qd[arm][(cid, day)] += (mins or 0.0) / 1440 * PILOT_STAKE / 1000
                if arm == "sel":
                    rew_th[self._brain_theme(cid)] += rew or 0.0
        old, young, themes = set(), set(), set()
        for fid, arm, cid, ts, side, px, sh, m1d in self.db.execute(
                "SELECT f.id, t.arm, f.cid, f.ts, f.side, f.px, f.sh, f.m1d FROM p2_tags t JOIN mm_fills f ON f.id=t.fill_id "
                "WHERE t.arm IN ('sel', 'live') AND f.ts>=?", (POLY2_START,)).fetchall():
            day = _day(ts)
            if day not in dset:
                continue
            net[arm][(cid, day)] += self._p2_val(mids, shares, cid, side, px, sh, m1d)
            (old if m1d is not None else young).add(fid)
            if m1d is not None:
                themes.add(self._brain_theme(cid))
        per = lambda arm, d: (sum(v for (c, x), v in net[arm].items() if x == d), sum(v for (c, x), v in qd[arm].items() if x == d))
        rows, diff = [], []
        for d in days:
            (a, qa), (b, qb) = per("sel", d), per("live", d)
            x, y = (a / qa if qa else 0.0), (b / qb if qb else 0.0)
            diff.append(x - y)
            rows.append({"day": d, "shadow": round(x, 2), "live": round(y, 2)})
        cl = {}  # (the bootstrap's clusters: each market's totals, both arms)
        for i, arm in ((0, "sel"), (2, "live")):
            for (c, x), v in net[arm].items():
                cl.setdefault(c, [0.0] * 4)[i] += v
            for (c, x), v in qd[arm].items():
                cl.setdefault(c, [0.0] * 4)[i + 1] += v

        def stat(xs):
            t = [sum(x[i] for x in xs) for i in range(4)]
            return (t[0] / t[1] if t[1] else 0.0) - (t[2] / t[3] if t[3] else 0.0)
        C = list(cl.values())
        rng = random.Random(1491)
        boots = sorted(stat([rng.choice(C) for _ in C]) for _ in range(SEL_BOOT)) if C else []
        lb = boots[int(0.05 * len(boots))] if boots else None  # (the 90% interval's lower end)
        nd = len(days)
        mean = sum(diff) / nd if nd else None
        ahead = sum(1 for x in diff if x > 0)
        half = nd // 2
        halves = [sum(diff[:half]), sum(diff[half:])] if nd else []
        tot_th = sum(rew_th.values())
        theme_max = max(rew_th.values()) / tot_th if tot_th > 0 else 0.0
        sample = len(old) >= POLY2_MIN_FILLS and len(themes) >= SEL_MIN_THEMES
        rule = lambda: ("PUSH" if mean is not None and mean > 0 and ahead >= math.ceil(SEL_WIN_SHARE * nd - 1e-9) and lb is not None and lb > 0
                        and all(h > 0 for h in halves) and theme_max <= SEL_THEME_SHARE else "HOLD")
        info = self._rs.get("sel_info") or {}
        pick = [{"cid": x["cid"], "q": ((self.mm.get(x["cid"]) or {}).get("m") or {}).get("q") or x["cid"], "score": x["score"], "R": x["R"],
                 "C": x["C"], "in_live": x["cid"] in self.live_pick} for x in info.get("pick") or []]
        tot = lambda arm: (sum(net[arm].values()), sum(qd[arm].values()))
        (ns, qs), (nl, ql) = tot("sel"), tot("live")
        return self._p2_verdict(nd, sample, rule), {
            "days": nd, "mean": mean and round(mean, 2), "ahead": ahead, "lb": lb and round(lb, 2), "halves": [round(h, 2) for h in halves],
            "theme_max": round(theme_max, 3), "fills": len(old), "young": len(young), "themes": len(themes), "min_fills": POLY2_MIN_FILLS,
            "shadow": {"net": round(ns, 2), "k_days": round(qs, 2), "per_k": round(ns / qs, 2) if qs else None},
            "live": {"net": round(nl, 2), "k_days": round(ql, 2), "per_k": round(nl / ql, 2) if ql else None},
            "rows": rows[-7:], "pick": pick, "n": info.get("n"), "same": sum(1 for x in pick if x["in_live"]), "out_why": info.get("why") or {}}

    def _skew_view(self, now, days, f, shares, mids, n):
        """skew against "near" on the same whole days: the net (reward less the fills a day on), and the inventory-days per
        reward dollar."""
        dset, d0 = set(days), _day(POLY2_START)
        rew = {w: collections.Counter() for w in ("near", "skew")}
        fl = {w: collections.Counter() for w in ("near", "skew")}
        inv = {w: collections.Counter() for w in ("near", "skew")}
        mins = collections.Counter()
        for w, day, mi, r in self.db.execute("SELECT var, day, SUM(minutes), SUM(reward) FROM mm_rew WHERE var IN ('near', 'skew') AND day>=? "
                                             "GROUP BY var, day", (d0,)).fetchall():
            if day in dset:
                rew[w][day] += (r or 0.0) * f * BRAIN_REWARD_X
                mins[w] += mi or 0.0
        cnt, old = collections.Counter(), collections.Counter()
        for w, cid, ts, side, px, sh, m1d in self.db.execute("SELECT var, cid, ts, side, px, sh, m1d FROM mm_fills WHERE var IN ('near', 'skew') AND ts>=?",
                                                             (POLY2_START,)).fetchall():
            if _day(ts) in dset:
                fl[w][_day(ts)] += self._p2_val(mids, shares, cid, side, px, sh, m1d)
                cnt[w] += 1
                old[w] += m1d is not None
        for arm, day, x in self.db.execute("SELECT arm, day, SUM(inv) FROM p2_min WHERE arm IN ('inv:near', 'inv:skew') AND day>=? GROUP BY arm, day",
                                           (d0,)).fetchall():
            if day in dset:
                inv[arm[4:]][day] += x or 0.0

        def tot(w, ds):
            r = sum(rew[w][d] for d in ds)
            return {"reward": r, "net": r + sum(fl[w][d] for d in ds), "inv": sum(inv[w][d] for d in ds)}

        def ok(ds):
            a, b = tot("skew", ds), tot("near", ds)
            ia = a["inv"] / a["reward"] if a["reward"] > 0 else None
            ib = b["inv"] / b["reward"] if b["reward"] > 0 else None
            return bool(ds) and a["net"] >= b["net"] and ia is not None and ib is not None and ia <= (1 - SKEW_INV_CUT) * ib
        half = len(days) // 2
        S, N = tot("skew", days), tot("near", days)

        def rule():
            if ok(days) and ok(days[:half]) and ok(days[half:]):
                return "PUSH"
            if S["reward"] < (1 - SKEW_KILL_REW) * N["reward"] and S["net"] <= N["net"]:
                return "HOLD"
            return None
        sample = old["near"] + old["skew"] >= POLY2_MIN_FILLS
        F = {"days": len(days), "fills_old": old["near"] + old["skew"], "min_fills": POLY2_MIN_FILLS}
        for w, X in (("skew", S), ("near", N)):
            kd = mins[w] / 1440 * PILOT_STAKE / 1000
            F[w] = {"reward": round(X["reward"], 2), "fills_usd": round(X["net"] - X["reward"], 2), "net": round(X["net"], 2),
                    "per_k": round(X["net"] / kd, 2) if kd else None, "inv_days": round(X["inv"], 2),
                    "inv_per_rew": round(X["inv"] / X["reward"], 2) if X["reward"] > 0 else None, "fills": cnt[w]}
        F["reward_kept"] = round(S["reward"] / N["reward"], 3) if N["reward"] > 0 else None
        F["halves"] = [ok(days[:half]), ok(days[half:])] if days else []
        return self._p2_verdict(len(days), sample, rule), F

    def _guard_view(self, now, days, f, shares, mids, n):
        """guard on the lab's "near": the side-minutes flagged, the share of the fills' loss (a day on) inside them, and the
        reward lost there against the loss avoided."""
        dset, d0 = set(days), _day(POLY2_START)
        m = {"gtot": [0.0, 0.0], "gflag": [0.0, 0.0]}
        for arm, day, mi, r in self.db.execute("SELECT arm, day, SUM(minutes), SUM(reward) FROM p2_min WHERE arm IN ('gtot', 'gflag') AND day>=? "
                                               "GROUP BY arm, day", (d0,)).fetchall():
            if day in dset:
                m[arm][0] += mi or 0.0
                m[arm][1] += r or 0.0
        T = m["gflag"][0] / m["gtot"][0] if m["gtot"][0] else 0.0
        inside = total = 0.0
        n_in = n_all = 0
        for cid, ts, side, px, sh, m1d, tag in self.db.execute(
                "SELECT f.cid, f.ts, f.side, f.px, f.sh, f.m1d, t.arm FROM mm_fills f LEFT JOIN p2_tags t ON t.fill_id=f.id AND t.arm='gflag' "
                "WHERE f.var='near' AND f.ts>=?", (POLY2_START,)).fetchall():
            if _day(ts) not in dset:
                continue
            loss = -self._p2_val(mids, shares, cid, side, px, sh, m1d)
            total += loss
            n_all += 1
            if tag:
                inside += loss
                n_in += m1d is not None
        C = inside / total if total > 0 else 0.0
        ratio = C / T if T > 0 else None
        lost = m["gflag"][1] * f * BRAIN_REWARD_X

        def rule():
            if ratio is not None and ratio >= RS_KEEP_RATIO and T <= RS_KEEP_SHARE and lost < 0.5 * inside:
                return "PUSH"
            if (ratio is not None and ratio < RS_KILL_RATIO) or T > RS_KILL_SHARE:
                return "HOLD"
            return "DEFAULT-HOLD"
        return self._p2_verdict(len(days), n_in >= GUARD_MIN_FLAGGED and T > 0, rule), {
            "flagged": round(T, 4), "loss_share": round(C, 4), "ratio": ratio and round(ratio, 2), "fill_loss": round(total, 2),
            "avoided": round(inside, 2), "reward_lost": round(lost, 2), "fills_in": n_in, "fills": n_all, "min_fills": GUARD_MIN_FLAGGED,
            "sweeps": n.get("gsweep", 0), "moves": n.get("gmove", 0)}

    # --- the owner's metric (1.491, display only) ---
    def _wallet_mark(self, now):
        """The portfolio (cash and positions) as the trader last read it, and its change since its first reading from 1.12
        (BRAIN_FILL_T0), kept; {} when not read."""
        w = getattr(self.trader, "wallet", None)
        tot = w.get("total") if isinstance(w, dict) else None
        if tot is None:
            return {}
        ts = w.get("ts") or now
        mk = self.meta("p2_wallet_mark")
        if mk is None and ts >= BRAIN_FILL_T0:
            mk = {"ts": ts, "total": float(tot)}
            self.set_meta("p2_wallet_mark", mk)
        out = {"wallet": round(float(tot), 2)}
        if mk:
            out.update(wallet_change=round(float(tot) - mk["total"], 2), wallet_since=mk["ts"])
        return out

    def _flat_days(self, key):
        """Real money's fills, first in first out by market: of the shares bought or sold from FLAT_START, the median days
        to flat (by shares; one still open counts as not flat yet, a settled market's left out) and the share flat."""
        settled = {r[0] for r in self.db.execute("SELECT cid FROM mm_markets WHERE outcome IS NOT NULL").fetchall()}
        lots, done = {}, []
        for ts, cid, d in self.db.execute("SELECT ts, key, detail FROM live_trades WHERE test=? AND status='filled' ORDER BY ts, id", (key,)).fetchall():
            x = json.loads(d or "{}")
            sh = float(x.get("shares") or 0)
            if sh <= 0:
                continue
            sign = 1 if x.get("side") == "buy" else -1
            L = lots.setdefault(cid, collections.deque())
            while sh > 1e-9 and L and L[0][1] * sign < 0:
                take = min(sh, abs(L[0][1]))
                if L[0][0] >= FLAT_START:
                    done.append(((ts - L[0][0]) / 86400, take))
                sh -= take
                L[0][1] -= take * (1 if L[0][1] > 0 else -1)
                if abs(L[0][1]) <= 1e-9:
                    L.popleft()
            if sh > 1e-9:
                L.append([ts, sign * sh])
        xs = sorted(done + [(math.inf, abs(n)) for c, L in lots.items() if c not in settled for t0, n in L if t0 >= FLAT_START])
        tot = sum(w for _, w in xs)
        med, acc = None, 0.0
        for dd, w in xs:
            acc += w
            if acc >= tot / 2:
                med = dd
                break
        return {"flat_days": None if med is None or med == math.inf else round(med, 2),
                "flat_share": round(sum(w for _, w in done) / tot, 3) if tot else None}

    def _net1d(self, key, now):
        """The owner's metric, NET1D: the last 7 days' rewards Polymarket paid less real money's fills marked a day on
        (live_marks; before it was kept, the market's price at the turn of the day after; a fill younger than a day, at the
        middle now: counted apart), beside the holdings, the median days to flat and the portfolio since 1.12."""
        if not key:
            return None
        paid = self.db.execute("SELECT COALESCE(SUM(paid), 0) FROM live_rew WHERE test=? AND day>=? AND paid IS NOT NULL",
                               (key, _day(now - 6 * 86400))).fetchone()[0]
        mids = {r[0]: (r[1] if r[2] is None else r[2]) for r in self.db.execute("SELECT cid, mid, outcome FROM mm_markets").fetchall()}
        turns = {(d, c): v for d, c, v in self.db.execute("SELECT day, cid, mid FROM day_marks WHERE day>=?", (_day(now - 8 * 86400),)).fetchall()}
        cost, nf, at_now, at_turn = 0.0, 0, 0, 0
        for ts, cid, d, mk in self.db.execute("SELECT t.ts, t.key, t.detail, k.mid FROM live_trades t LEFT JOIN live_marks k ON k.id=t.id "
                                              "WHERE t.test=? AND t.status='filled' AND t.ts>=?", (key, now - 7 * 86400)).fetchall():
            x = json.loads(d or "{}")
            sh, px = float(x.get("shares") or 0), x.get("price")
            if px is None or sh <= 0:
                continue
            if mk is None and now - ts >= 86400:
                mk = turns.get((_day(ts + 86400), cid))
                at_turn += mk is not None
            if mk is None:
                mk = (self.mm.get(cid) or {}).get("mid")
                mk = mids.get(cid) if mk is None else mk
                at_now += mk is not None
            if mk is None:
                continue
            cost += fill_pnl(x.get("side"), float(px), sh, mk)
            nf += 1
        return {"net": round(paid + cost, 2), "paid": round(paid, 2), "fills_usd": round(cost, 2), "fills": nf, "at_now": at_now,
                "at_turn": at_turn, "held": round(sum(self._brain_held(key).values()), 2), **self._flat_days(key), **self._wallet_mark(now),
                # (1.494; the owner, 01.12.2026: how much of the money is free, backing the orders that earn, and how much is
                #  in positions: the cash as the maker last read it)
                "cash": None if self.__dict__.get("_brain_cash") is None else round(float(self._brain_cash), 2)}

    def _rs_pull(self, picked, use, now, want=None):
        """The nvda and catalyst guards, live (by the card's button): their markets out while flagged."""
        if not (use.get("nvda") or use.get("catalyst")):
            return
        wins = self._rs_windows(now)
        for s in picked:
            hit = self._rs_hit(s, now, wins)
            if (use.get("nvda") and "nvda" in hit) or (use.get("catalyst") and "catalyst" in hit):
                self._live_pull(s["m"]["cid"], "nvda" if "nvda" in hit else "catalyst", MM_EVERY * 2, now)
                for k in [k for k in (want or {}) if k[0] == s["m"]["cid"]]:
                    want.pop(k)

    def _rs_nvda(self, now):
        """NVIDIA's share every RS_NVDA_EVERY: flagged when it moved RS_NVDA_MOVE in RS_NVDA_WINDOW, or in its session's first
        quarter hour (09:25-09:40 New York). Each change of the flag is kept (its fills are told apart by it)."""
        if now - self._rs.get("nvda_at", 0.0) < RS_NVDA_EVERY:
            return
        self._rs["nvda_at"] = now
        flag = False
        try:
            from zoneinfo import ZoneInfo
            ny = dt.datetime.fromtimestamp(now, ZoneInfo("America/New_York"))
            from . import marketdays
            if marketdays.is_trading_day(ny.date()) and dt.time(9, 25) <= ny.time() <= dt.time(9, 40):
                flag = True
            d = self.get("https://query1.finance.yahoo.com/v8/finance/chart/NVDA?range=1d&interval=1m&includePrePost=true", timeout=15) or {}
            r = ((d.get("chart") or {}).get("result") or [{}])[0]
            ts, px = r.get("timestamp") or [], ((r.get("indicators") or {}).get("quote") or [{}])[0].get("close") or []
            pts = [(t, p) for t, p in zip(ts, px) if p]
            if pts and now - pts[-1][0] < 900:
                last_t, last = pts[-1]
                old = next((p for t, p in reversed(pts) if t <= last_t - RS_NVDA_WINDOW), None)
                if old and abs(last / old - 1) >= RS_NVDA_MOVE:
                    flag = True
        except Exception as e:
            self._note("mm", False, f"nvda: {e}")
        if flag != self._rs.get("nvda"):
            self._rs["nvda"] = flag
            if now >= self.rs_start():
                self._rs_event(now, "nvda", None, "on" if flag else "off")

    def _rs_flagged_fills(self, start, now, which):
        """The lab's "near" fills since the window began: (losses inside the flagged minutes, all losses), at $100."""
        f, shares = self._at_stake()
        on = []
        if which == "nvda":
            t0 = None
            for ts, kind in self.db.execute("SELECT ts, kind FROM rs_events WHERE guard='nvda' AND ts>=? ORDER BY ts", (start,)).fetchall():
                if kind == "on":
                    t0 = ts
                elif t0 is not None:
                    on.append((t0, ts))
                    t0 = None
            if t0 is not None:
                on.append((t0, now))
        inside = total = 0.0
        q = {c: (s["m"].get("q") or "") for c, s in self.mm.items()}
        cats = self.meta("rs_catalysts") or [dict(x) for x in RS_CATALYSTS]
        for cid, ts, side, px, sh, m60 in self.db.execute("SELECT cid, ts, side, px, sh, m60 FROM mm_fills WHERE var='near' AND ts>=? AND m60 IS NOT NULL",
                                                          (start,)).fetchall():
            if which == "nvda" and self._brain_theme(cid) != "nvidia":
                continue
            loss = -m60 * (shares(cid, sh) / sh if sh else 0.0)
            total += loss
            hit = (any(a <= ts <= b for a, b in on) if which == "nvda"
                   else any(r.search(q.get(cid, "")) for r, a, b, w in self._rs_windows(ts, cats)))
            inside += loss if hit else 0.0
        return inside, total

    def _rs_rank(self, start, now):
        """The fill-risk ranking's daily walk-forward on the lab's "near" way: each whole day from the window's start, the
        best N markets by yesterday's reward, against by yesterday's reward less yesterday's fills times their pooled cost
        (the 7 days before); each scored by that day's lab net at $100 (reward x BRAIN_REWARD_X, fills x BRAIN_FILL_X)."""
        f, shares = self._at_stake()
        n = int((self.winners().get(self._improve_key() or "") or {}).get("markets") or 6)
        out = []
        # (1.553: a day done and marked, its fills' hour-on marks in two hours after its end, is the same on every look:
        #  kept, by its day, N and stake. It was each day of the window worked out again, ~5 full scans a day, under the lock)
        keep = self.__dict__.setdefault("_rs_rank_keep", {})
        d = _day_ts(_day(start)) + (0 if start == _day_ts(_day(start)) else 86400)
        while d + 86400 <= now:
            k_ = (d, n, round(f, 6))
            if k_ in keep:
                out.append(dict(keep[k_]))
                d += 86400
                continue
            y, t = _day(d - 86400), _day(d)
            rew = lambda day: dict(self.db.execute("SELECT cid, SUM(reward) FROM mm_rew WHERE var='near' AND day=? GROUP BY cid", (day,)).fetchall())
            fills = lambda a, b: self.db.execute("SELECT cid, sh, m60 FROM mm_fills WHERE var='near' AND ts>=? AND ts<?", (a, b)).fetchall()
            ry, rt = rew(y), rew(t)
            fy = collections.Counter(c for c, sh, m in fills(d - 86400, d))
            past = [(-m * (shares(c, sh) / sh if sh else 0)) for c, sh, m in fills(d - 7 * 86400, d) if m is not None]
            cbar = max(0.0, sum(past) / len(past)) * BRAIN_FILL_X if past else 0.0
            net_t = collections.Counter()
            for c, r in rt.items():
                net_t[c] += (r or 0) * f * BRAIN_REWARD_X
            for c, sh, m in fills(d, d + 86400):
                if m is not None:
                    net_t[c] += m * (shares(c, sh) / sh if sh else 0) * BRAIN_FILL_X
            cand = [c for c in ry if (ry[c] or 0) > 0]
            a = sorted(cand, key=lambda c: -(ry[c] or 0))[:n]
            b = sorted(cand, key=lambda c: -((ry[c] or 0) * f * BRAIN_REWARD_X - cbar * fy.get(c, 0)))[:n]
            out.append({"day": t, "current": round(sum(net_t[c] for c in a), 2), "shadow": round(sum(net_t[c] for c in b), 2),
                        "same": set(a) == set(b)})
            if now >= d + 86400 + 7200:
                keep[k_] = dict(out[-1])
            d += 86400
        return out

    def rs_view(self, now=None):
        """The research card's five guards: each its progress, what it found so far, and its verdict by the rule set
        beforehand (PUSH / HOLD / DEFAULT-PUSH / DEFAULT-HOLD, or "testing")."""
        now = now or time.time()
        with self.lock:
            start = self.rs_start()
            days = max(0.0, (now - start) / 86400)
            key = self._improve_key()
            W = self.winners().get(key) or {}
            use = ((W.get("brain") or {}).get("use") or {})
            done = days >= RS_DAYS
            n = collections.Counter(self._rs["n"])
            for d, in self.db.execute("SELECT detail FROM rs_events WHERE kind='minutes' AND ts>=?", (start,)).fetchall():
                n.update(json.loads(d))
            paid = self.db.execute("SELECT COALESCE(SUM(paid), 0), COALESCE(SUM(predicted), 0), COALESCE(SUM(minutes), 0) FROM live_rew "
                                   "WHERE test=? AND day>=?", (key, _day(start))).fetchone() if key else (0, 0, 0)
        cards = []
        with self.lock:
            # theme
            eps = [json.loads(d) | {"rew": v, "cid": c} for c, v, d in self.db.execute(
                "SELECT cid, value, detail FROM rs_events WHERE guard='theme' AND kind='episode' AND ts>=?", (start,)).fetchall()]
            eps += [dict(e, end=now, cid=c) for c, e in self._rs["open"].items()]
            hours = sum((e["end"] - e["t"]) / 3600 for e in eps)
            edays = len({_day(e["t"]) for e in eps})
            cost = {x: sum(e["rew"] for e in eps if x in e.get("caps", [])) for x in RS_THEME_CAPS}
            sample = len(eps) >= 4 and hours >= 24 and edays >= 2
            verdict, value = "testing", None
            if done:
                if sample:
                    ok = [x for x in RS_THEME_CAPS if cost[x] <= RS_THEME_COST * (paid[0] or 0)]
                    verdict, value = ("PUSH", ok[0]) if ok else ("HOLD", None)
                else:
                    verdict, value = "DEFAULT-PUSH", RS_THEME_CAPS[-1]
            cards.append({"key": "theme", "verdict": verdict, "value": value, "days": round(days, 2), "need": RS_DAYS,
                          "facts": {"episodes": len(eps), "hours": round(hours, 1), "days_seen": edays, "cost": {str(k): round(v, 2) for k, v in cost.items()},
                                    "paid": round(paid[0] or 0, 2), "sample": sample}})
        with self.lock:
            # unload
            uh = n.get("unload_min", 0) / 60
            uf = self.db.execute("SELECT COUNT(*), COALESCE(SUM(value), 0) FROM rs_events WHERE guard='unload' AND kind='fill' AND ts>=?", (start,)).fetchone()
            per_min = (paid[1] or 0) / paid[2] if paid[2] else 0.0
            c3 = uh * 60 * per_min * 2 / 3
            verdict = "testing"
            if done:
                verdict = ("PUSH" if uf[1] >= 50 and c3 <= 1.5 else "HOLD") if (uh >= 24 and uf[0] >= 2) else "DEFAULT-HOLD"
            cards.append({"key": "unload", "verdict": verdict, "days": round(days, 2), "need": RS_DAYS,
                          "facts": {"hours": round(uh, 1), "fills": uf[0], "avoided": round(uf[1], 2), "cost": round(c3, 2)}})
        # nvda, catalyst
        for g, tot_k in (("nvda", "nvda_tot"), ("catalyst", "mins")):
            T = n.get(g + "_flag", 0) / n[tot_k] if n.get(tot_k) else 0.0
            with self.lock:
                inside, total = self._rs_flagged_fills(start, now, g)
            C = inside / total if total > 0 else 0.0
            ratio = C / T if T > 0 else None
            verdict = "testing"
            if done:
                if T <= 0:
                    verdict = "DEFAULT-HOLD"  # (nothing flagged in the window: it goes on in the shadow)
                elif ratio is not None and ratio >= RS_KEEP_RATIO and T <= RS_KEEP_SHARE:
                    verdict = "PUSH"
                elif (ratio is not None and ratio < RS_KILL_RATIO) or T > RS_KILL_SHARE:
                    verdict = "HOLD"
                else:
                    verdict = "DEFAULT-HOLD"
            cards.append({"key": g, "verdict": verdict, "days": round(days, 2), "need": RS_DAYS,
                          "facts": {"flagged": round(T, 4), "loss_share": round(C, 4), "ratio": ratio and round(ratio, 2),
                                    "fill_loss": round(total, 2)}})
        # fill_rank
        with self.lock:
            R = self._rs_rank(start, now)
        diff = [x["shadow"] - x["current"] for x in R]
        won = sum(1 for x in diff if x > 0)
        verdict = "testing"
        if len(R) >= RS_RANK_DAYS:
            verdict = "PUSH" if won >= RS_RANK_WIN and sum(diff) > 0 else "HOLD"
        cards.append({"key": "fill_rank", "verdict": verdict, "days": len(R), "need": RS_RANK_DAYS,
                      "facts": {"won": won, "days": len(R), "mean": round(sum(diff) / len(diff), 2) if diff else None, "rows": R[-7:]}})
        with self.lock:
            # cap_rest (its own window)
            st2 = self.rs_caprest_start()
            d2 = max(0.0, (now - st2) / 86400)
            eps2 = [{"rew": v, "cid": c, "t": json.loads(d or "{}").get("t", ts)} for ts, c, v, d in self.db.execute(
                "SELECT ts, cid, value, detail FROM rs_events WHERE guard='cap_rest' AND kind='episode' AND ts>=?", (st2,)).fetchall()]
            eps2 += [{"rew": e["rew"], "cid": c, "t": e["t"]} for c, e in (self._rs.get("cr_open") or {}).items()]
            # (our count of the reward, at what Polymarket really paid of it: the panel's review of 1.477)
            pp = self.db.execute("SELECT COALESCE(SUM(paid), 0), COALESCE(SUM(predicted), 0) FROM live_rew WHERE test=? AND paid IS NOT NULL",
                                 (key,)).fetchone() if key else (0, 0)
            ratio = min(1.0, pp[0] / pp[1]) if pp[1] else 1.0
            rew2 = sum(e["rew"] for e in eps2) * ratio
            marked, nf = 0.0, 0
            for c, d in self.db.execute("SELECT cid, detail FROM rs_events WHERE guard='cap_rest' AND kind='fill' AND ts>=?", (st2,)).fetchall():
                x = json.loads(d or "{}")
                s_ = self.mm.get(c)
                mark = s_.get("mid") if s_ else None
                if mark is None:
                    r = self.db.execute("SELECT mid, outcome FROM mm_markets WHERE cid=?", (c,)).fetchone()
                    mark = r and (r[1] if r[1] is not None else r[0])
                if mark is not None and x.get("px") is not None:
                    marked += fill_pnl("buy" if x.get("side") == "yes" else "sell", x["px"], x.get("sh") or 0.0, mark)
                    nf += 1
            gap_h, all_h = n.get("caprest_min", 0) / 60, n.get("caprest_all", 0) / 60
            sample2 = len(eps2) >= 4 and gap_h >= 24 and len({_day(e["t"]) for e in eps2}) >= 2 and nf >= 2
            verdict = "testing"
            if d2 >= RS_DAYS:
                if all_h and gap_h > 0.5 * all_h:
                    verdict = "HOLD"  # (on more than half the time: it would only stop new markets, not the overshoot)
                else:
                    verdict = ("PUSH" if rew2 + marked < 0 else "HOLD") if sample2 else "DEFAULT-HOLD"
            cards.append({"key": "cap_rest", "verdict": verdict, "days": round(d2, 2), "need": RS_DAYS, "start": st2,
                          "facts": {"hours": round(gap_h, 1), "of_hours": round(all_h, 1), "episodes": len(eps2), "fills": nf,
                                    "reward": round(rew2, 2), "ratio": round(ratio, 3), "marked": round(marked, 2),
                                    "net": round(rew2 + marked, 2), "sample": sample2}})
        with self.lock:
            cards += self._rs2_cards(now, n)
        with self.lock:
            cards += self._p2_cards(now, n)
        with self.lock:
            cards.append(self._pilot_card(now, key))
        names = {k: (nm, what) for k, nm, what in RS_GUARDS}
        for c in cards:
            c["name"], c["what"] = names[c["key"]]
            c["live"] = use.get("theme_cap") if c["key"] == "theme" else bool(use.get(c["key"]))
            c["progress"] = round(min(1.0, (c["days"] or 0) / c["need"]), 3)
            c["ends"] = c.get("start", start) + c["need"] * 86400
        with self.lock:
            nvda_now, cats = bool(self._rs.get("nvda")), self.meta("rs_catalysts") or [dict(x) for x in RS_CATALYSTS]
        return {"start": start, "now": now, "cards": cards, "nvda_now": nvda_now, "catalysts": cats}

    def _pilot_q(self, key, t0, t1, now):
        """pilot14's Q over [t0, t1): the paid rewards of those days and the fills, each at its middle a day on."""
        days = [_day(t0 + i * 86400) for i in range(int(round((t1 - t0) / 86400)))]
        paid, pred = 0.0, 0.0
        if key and days:
            for p, q in self.db.execute(f"SELECT paid, predicted FROM live_rew WHERE test=? AND paid IS NOT NULL AND day IN "
                                        f"({','.join('?' * len(days))})", (key, *days)).fetchall():
                paid, pred = paid + (p or 0.0), pred + (q or 0.0)
        mids = {r[0]: (r[1] if r[2] is None else r[2]) for r in self.db.execute("SELECT cid, mid, outcome FROM mm_markets").fetchall()}
        fills, worst, nf, young = 0.0, None, 0, 0
        for ts, cid, d, mk in (self.db.execute("SELECT t.ts, t.key, t.detail, k.mid FROM live_trades t LEFT JOIN live_marks k ON k.id=t.id "
                                               "WHERE t.test=? AND t.status='filled' AND t.ts>=? AND t.ts<?", (key, t0, t1)).fetchall()
                               if key else ()):
            x = json.loads(d or "{}")
            sh, px = float(x.get("shares") or 0), x.get("price")
            if px is None or sh <= 0:
                continue
            if mk is None:  # (younger than a day, or not marked yet: the middle now, counted apart)
                mk = (self.mm.get(cid) or {}).get("mid")
                mk = mids.get(cid) if mk is None else mk
                young += 1
            if mk is None:
                continue
            v = fill_pnl(x.get("side"), float(px), sh, mk)
            fills, nf = fills + v, nf + 1
            worst = v if worst is None else min(worst, v)
        return {"q": round(paid + fills, 2), "paid": round(paid, 2), "ratio": round(paid / pred, 3) if pred else None,
                "fills_usd": round(fills, 2), "fills": nf, "young": young, "worst": None if worst is None else round(worst, 2)}

    def _pilot_card(self, now, key):
        """pilot14: keep, scale or stop the real pilot, by the rule set on 07.12.2026 (see PILOT_START)."""
        days = max(0.0, (now - PILOT_START) / 86400)
        trip = self.db.execute("SELECT MIN(ts) FROM brain_events WHERE kind='step_trip2' AND ts>=?", (PILOT_START,)).fetchone()[0]

        def judge(phase, Q):
            if Q["q"] >= PILOT_SCALE * phase and (Q["worst"] is None or Q["worst"] > PILOT_WORST) \
                    and Q["ratio"] is not None and Q["ratio"] >= PILOT_PAID:
                return "SCALE"
            if Q["q"] <= PILOT_STOP_14 if phase == PILOT_DAYS else Q["q"] < PILOT_STOP_28:
                return "STOP"
            return "KEEP" if phase == PILOT_DAYS_2 else "testing"

        phase, first = PILOT_DAYS, None
        Q = self._pilot_q(key, PILOT_START, min(PILOT_START + PILOT_DAYS * 86400, now), now)
        verdict = "testing"
        if days >= PILOT_DAYS + 1:  # (a day on: the last fills marked a day after, the last day's reward paid)
            verdict = judge(PILOT_DAYS, Q)
            if verdict == "testing":  # (neither: on to PILOT_DAYS_2)
                phase, first = PILOT_DAYS_2, Q
                Q = self._pilot_q(key, PILOT_START, min(PILOT_START + PILOT_DAYS_2 * 86400, now), now)
                if days >= PILOT_DAYS_2 + 1:
                    verdict = judge(PILOT_DAYS_2, Q)
        if trip:
            verdict = "STOP"
        return {"key": "pilot14", "verdict": verdict, "days": round(days, 2), "need": phase + 1, "start": PILOT_START,
                "facts": dict(Q, phase=phase, per_day=round(Q["q"] / max(1.0, min(days, phase)), 2), trip=trip,
                              first=first, scale=PILOT_SCALE * phase, stop=PILOT_STOP_14 if phase == PILOT_DAYS else PILOT_STOP_28,
                              worst_rule=PILOT_WORST, paid_rule=PILOT_PAID)}

    def rs_catalyst_add(self, q, when, what="", pre=6, post=2):
        """The owner's dated event for the catalyst guard: an expression of the markets' question, a UTC time."""
        try:
            re.compile(q)
            dt.datetime.fromisoformat(str(when).replace("Z", "+00:00"))
        except (re.error, ValueError) as e:
            return {"error": f"לא תקין: {e}"}
        cur = self.meta("rs_catalysts") or [dict(x) for x in RS_CATALYSTS]
        cur.append({"q": q, "when": when, "pre": float(pre), "post": float(post), "what": what})
        self.set_meta("rs_catalysts", cur)
        return {"ok": True, "catalysts": cur}

    def _late_marks(self, now):
        """The lab's fills marked again a day and a week after (m1d, m7d): the tail comes days later (the Anthropic markets'
        fills were worth +$6 an hour on and -$160 when their news came)."""
        mids = {r[0]: (r[1] if r[2] is None else r[2]) for r in self.db.execute("SELECT cid, mid, outcome FROM mm_markets").fetchall()}
        with self.lock:
            for col, age in (("m1d", 86400), ("m7d", 7 * 86400)):
                for i, cid, side, px, sh in self.db.execute(f"SELECT id, cid, side, px, sh FROM mm_fills WHERE {col} IS NULL AND ts <= ? AND ts > ?",
                                                            (now - age, now - age - 3 * 86400)).fetchall():
                    if mids.get(cid) is not None:
                        self.db.execute(f"UPDATE mm_fills SET {col}=? WHERE id=?", (fill_pnl(side, px, sh, mids[cid]), i))
            # (1.491: real money's fills, their market's middle a day on, for the owner's NET1D: _net1d)
            for i, cid in self.db.execute("SELECT t.id, t.key FROM live_trades t LEFT JOIN live_marks k ON k.id=t.id WHERE t.status='filled' "
                                          "AND k.id IS NULL AND t.ts<=? AND t.ts>?", (now - 86400, now - 4 * 86400)).fetchall():
                mid = (self.mm.get(cid) or {}).get("mid")
                mid = mids.get(cid) if mid is None else mid
                if mid is not None:
                    self.db.execute("INSERT OR IGNORE INTO live_marks VALUES (?,?,?)", (i, now, mid))
            self.db.commit()

    def brain_compare(self, now=None):
        """The research: each of BRAIN_TESTS against the way it is set against, in the lab, on the same whole days (from the
        first midnight after the brain's ways began) and markets, at a real quote's money: the reward times BRAIN_REWARD_X,
        the fills (their worth an hour on, else at the middle now) times BRAIN_FILL_X. By the day, so each half can be told
        apart; and a verdict once BRAIN_TEST_DAYS whole days are in (see BRAIN_TEST_DAYS)."""
        now = now or time.time()
        frm = max([self.started("mm:" + w) for w in NEAR_WAYS] + [BRAIN_FILL_T0])
        t0 = _day_ts(_day(frm)) + (0 if frm == _day_ts(_day(frm)) else 86400)
        days = max(0.0, (now - t0) / 86400)
        whole = int(days)
        f, shares = self._at_stake()
        mids = {r[0]: (r[1] if r[2] is None else r[2]) for r in self.db.execute("SELECT cid, mid, outcome FROM mm_markets").fetchall()}
        ways = sorted({t[1] for t in BRAIN_TESTS} | {t[2] for t in BRAIN_TESTS})
        net = {w: {} for w in ways}
        info = {w: {"reward": 0.0, "fills": 0, "fills_usd": 0.0, "minutes": 0.0} for w in ways}
        q = ",".join("?" * len(ways))
        for w, day, mins, rew in self.db.execute(f"SELECT var, day, SUM(minutes), SUM(reward) FROM mm_rew WHERE var IN ({q}) AND day>=? GROUP BY var, day",
                                                 (*ways, _day(t0))).fetchall():
            r = (rew or 0.0) * f * BRAIN_REWARD_X
            net[w][day] = net[w].get(day, 0.0) + r
            info[w]["reward"] += r
            info[w]["minutes"] += mins or 0.0
        for w, ts, cid, side, px, sh, m60 in self.db.execute(f"SELECT var, ts, cid, side, px, sh, m60 FROM mm_fills WHERE var IN ({q}) AND ts>=?",
                                                             (*ways, t0)).fetchall():
            k = shares(cid, sh)
            mark = m60 * (k / sh) if (m60 is not None and sh) else (fill_pnl(side, px, k, mids[cid]) if mids.get(cid) is not None else 0.0)
            x = mark * BRAIN_FILL_X
            day = _day(ts)
            net[w][day] = net[w].get(day, 0.0) + x
            info[w]["fills"] += 1
            info[w]["fills_usd"] += x
        all_days = [_day(t0 + i * 86400) for i in range(whole)]
        half = whole // 2
        tests = []
        for h, way, base, name, what, _ in BRAIN_TESTS:
            diff = {d: net[way].get(d, 0.0) - net[base].get(d, 0.0) for d in set(net[way]) | set(net[base])}
            done = [diff.get(d, 0.0) for d in all_days]
            total = sum(diff.values())
            a, b = sum(done[:half]), sum(done[half:])
            verdict = "testing"
            if whole >= BRAIN_TEST_DAYS:
                if sum(done) > 0 and a > 0 and b > 0:
                    verdict = "proven"
                elif sum(done) < 0 and a < 0 and b < 0:
                    verdict = "failed"
                elif whole >= BRAIN_TEST_MAX:
                    verdict = "unclear"
            ahead = sum(1 for x in done if x > 0)
            tests.append({"key": h, "way": way, "base": base, "name": name, "what": what, "verdict": verdict,
                          "diff": round(total, 2), "per_day": round(total / days, 2) if days >= 0.25 else None,
                          "first_half": round(a, 2), "second_half": round(b, 2), "days_ahead": ahead, "days_done": whole,
                          "mine": {k: round(v, 2) if isinstance(v, float) else v for k, v in info[way].items()},
                          "theirs": {k: round(v, 2) if isinstance(v, float) else v for k, v in info[base].items()}})
        return {"from": t0, "days": round(days, 2), "whole": whole, "need": BRAIN_TEST_DAYS, "max": BRAIN_TEST_MAX,
                "ends": t0 + BRAIN_TEST_DAYS * 86400, "progress": round(min(1.0, days / BRAIN_TEST_DAYS), 3), "tests": tests,
                "fill_x": BRAIN_FILL_X, "reward_x": BRAIN_REWARD_X}

    BRAIN_KINDS = ("canary", "family", "jump", "stale", "unscored", "demote", "swap", "pick", "merge", "merge_failed", "no_reward",
                   "cancel_stuck", "cancel_cleared", "cancel_orphan", "ghost_dropped", "unload")

    def brain_view(self, now=None):
        """The card "the living brain": what of it is on in real money, what its senses did today, the research's
        progress and each idea's verdict, and what the button would change."""
        now = now or time.time()
        # (1.553: a piece at a time behind the researches' lock, each on its own, as _view's: it was one hold of 3.5-6.7 s
        #  under winner_view, the maker's loops waiting all of it; the live lock timings of 11.12.2026)
        with self.lock:
            key = self._improve_key()
            W = self.winners().get(key) or {}
            B = W.get("brain")
        with self.lock:
            C = self.brain_compare(now)
        use = (B or {}).get("use") or {}
        todo = [{"key": t["key"], "name": t["name"], "to": t["verdict"] == "proven"} for t in C["tests"]
                if t["verdict"] in ("proven", "failed") and bool(use.get(t["key"])) != (t["verdict"] == "proven")]
        RS = self.rs_view(now)
        for c in RS["cards"]:
            if c["key"] in RS_SHADOW_ONLY:
                continue  # (its live part is built only with the owner's yes, once it is proven)
            if c["verdict"] in ("PUSH", "DEFAULT-PUSH"):
                want_ = c["value"] if c["key"] == "theme" else True
                have = use.get("theme_cap") if c["key"] == "theme" else bool(use.get(c["key"]))
                if have != want_:
                    todo.append({"key": "theme_cap" if c["key"] == "theme" else c["key"], "name": c["name"], "to": want_})
        day0 = _day_ts(_day(now))
        counts = {k: 0 for k in self.BRAIN_KINDS}
        recent = []
        with self.lock:
            for ts, cid, kind, detail in self.db.execute("SELECT ts, cid, kind, detail FROM brain_events WHERE ts>=? ORDER BY ts DESC",
                                                         (now - 86400,)).fetchall():
                if ts >= day0 and kind in counts:
                    counts[kind] += 1
                if len(recent) < 25:
                    q = ((self.mm.get(cid) or {}).get("m") or {}).get("q") if cid else None
                    if cid and not q:
                        r = self.db.execute("SELECT q FROM mm_markets WHERE cid=?", (cid,)).fetchone()
                        q = r and r[0]
                    recent.append({"ts": ts, "cid": cid, "q": q, "kind": kind, "detail": json.loads(detail or "{}")})
        pairs = 0.0
        with self.lock:
            if key:
                for cid, in self.db.execute("SELECT DISTINCT key FROM live_trades WHERE test=? AND status='filled'", (key,)).fetchall():
                    pairs += max(0.0, min(self._brain_sides(key, cid)))
            merged = self.db.execute("SELECT COALESCE(SUM(json_extract(detail, '$.shares')), 0) FROM live_trades WHERE test=? AND status='merged'",
                                     (key,)).fetchone()[0] if key else 0.0
        with self.lock:  # (self.mm and the pick read together: a market gone between its "in" and its read)
            names = lambda d: [{"cid": c, "q": ((self.mm.get(c) or {}).get("m") or {}).get("q") or c, "until": t} for c, t in d.items() if t > now]
            demoted = names((B or {}).get("demoted") or {})
            scored = dict(self.__dict__.get("_brain_scored") or {})
            why = dict(self.__dict__.get("_brain_why") or {})
            top = sorted(scored, key=lambda c: -scored[c])[:12]
            ranked = [{"cid": c, "q": self.mm[c]["m"]["q"], "score": scored[c], "in": c in self.live_pick} for c in top if c in self.mm]
            full_ = self.__dict__.get("_brain_full") or (None, False)
        with self.lock:
            unload = self._unload_view(key, now)
        with self.lock:
            net1d = self._net1d(key, now)
        return {"rs": RS, "key": key, "name": W.get("name"), "live": bool(W.get("live")), "on": bool(B), "since": (B or {}).get("since"),
                "use": {t[0]: bool(use.get(t[0])) for t in BRAIN_TESTS}, "senses": list(BRAIN_SENSES), "compare": C, "todo": todo,
                "pushes": ((B or {}).get("pushes") or [])[-5:], "today": counts, "recent": recent,
                "demoted": demoted, "pairs": round(pairs, 2), "merged": round(merged or 0.0, 2),
                "ranked": ranked,
                "left_out": sum(1 for c in why), "left_why": _count(why.values()),
                "rules": {"uncontested": BRAIN_UNCONTESTED, "days_left": BRAIN_DAYS_LEFT, "switch_x": BRAIN_SWITCH_X,
                          "switch_h": BRAIN_SWITCH_EVERY / 3600, "demote": BRAIN_DEMOTE_RATIO, "demote_h": BRAIN_DEMOTE_HOURS,
                          "fam_min": BRAIN_FAM_COOL / 60, "canary_min": BRAIN_CANARY_COOL / 60, "wait_min": BRAIN_WAIT / 60,
                          "stale_s": BRAIN_WS_STALE, "per_family": BRAIN_PER_FAMILY},
                "last_swap": (B or {}).get("last_swap"), "now": now,
                "held": full_[0], "full": full_[1],
                "hold_cap": BRAIN_HOLD_CAP, "per_theme": BRAIN_PER_THEME, "min_stay_h": BRAIN_MIN_STAY / 3600,
                "unload": unload, "net1d": net1d}

    def _unload_view(self, key, now):
        """The unload pass on the card: its markets now (held, resting), and its fills today and since it began, with what
        they made against what the shares cost."""
        mk = []
        for c in list(self.__dict__.get("_unload") or []):
            s = self.mm.get(c)
            if s:
                mk.append({"cid": c, "q": s["m"]["q"], "net": round(self._live_net(c), 1),
                           "resting": sum(1 for k in list(self.live_orders) if k[0] == c)})
        day0 = _day_ts(_day(now))
        fills = {"today": [0, 0.0, 0.0], "all": [0, 0.0, 0.0]}
        if key:
            for ts, d, cost in self.db.execute("SELECT ts, detail, cost FROM live_trades WHERE test=? AND status='filled' "
                                               "AND json_extract(detail, '$.unload')", (key,)).fetchall():
                x = json.loads(d)
                sh, px, avg = float(x.get("shares") or 0), float(x.get("price") or 0), x.get("avg")
                pnl = 0.0 if avg is None else (px - avg) * sh if x.get("side") == "sell" else (avg - px) * sh
                for w in (("today", "all") if ts >= day0 else ("all",)):
                    fills[w][0] += 1
                    fills[w][1] += -(cost or 0.0)
                    fills[w][2] += pnl
        return {"markets": mk, "max": UNLOAD_MAX, "min_value": UNLOAD_MIN_VALUE,
                "fills": {k: {"n": v[0], "cash": round(v[1], 2), "pnl": round(v[2], 2)} for k, v in fills.items()}}

    def brain_set(self, action, now=None):
        """The owner's buttons: "push" (each idea the research proved goes on in real money, each it failed goes off),
        "on" (the brain back on, as it was set) or "off" (the maker quotes as it did before it)."""
        now = now or time.time()
        key = self._improve_key()
        if not key:
            return {"error": "אין עושה שוק קיים: קודם פותחים ניסוי אמת"}
        # (1.553: what to push is worked out first, its pieces behind the lock each on its own; then the winners read, changed
        #  and saved in one hold, so the brain's own pass saving in between is never written over with the copy read before)
        todo = self.brain_view(now)["todo"] if action == "push" else None
        with self.lock:
            Ws = self.winners()
            W = Ws[key]
            if action == "push":
                B = W.get("brain")
                if not B:
                    return {"error": "המוח כבוי: קודם מדליקים אותו"}
                if not todo:
                    return {"error": "אין כרגע מה לדחוף: אף רעיון לא הוכרע מאז הדחיפה האחרונה"}
                for t in todo:
                    B["use"][t["key"]] = t["to"]
                B.setdefault("pushes", []).append({"ts": now, "changes": todo})
            elif action == "on":
                W["brain"] = W.get("brain_off") or self._brain_fresh(now)
                W.pop("brain_off", None)
                W["brain"].setdefault("since", now)
            elif action == "off":
                if W.get("brain"):
                    W["brain_off"] = W.pop("brain")
                self.live_pick = []
            else:
                return {"error": "פעולה לא מוכרת"}
            self._save_winners(Ws)
        self.__dict__.pop("_view_hit", None)
        log.warning("THE BRAIN %s: %s", action, W.get("brain"))
        return dict(self.brain_view(now), ok=True)

    # --- the card ---
    def research_status(self, key, now=None):
        """A research's place: its day of DAYS, and "investigating" / "not_found" / "found"."""
        now = now or time.time()
        since = self.started(key)
        v = self._view_of(key, since, now)
        status = {"go": "found", "nogo": "not_found", "unclear": "not_found"}.get(v.get("verdict"), "investigating")
        n = LENGTH.get(key, DAYS)
        return {"key": key, "title": TITLES[key], "since": since, "day": (now - since) / 86400, "days": n,
                "progress": min(1.0, max(0.0, (now - since) / (n * 86400))), "status": status}

    def _view_of(self, key, since, now):
        if key.startswith("mm:"):
            return self.mm_view(key[3:], since, now)
        return self.ladder_view(since, now) if key == "ladder" else self.arb_view(since, now)

    VIEW_KEEP = 120  # seconds the card's numbers are kept (1.552: was 20; its rebuild holds the lock the maker waits on, ~4-6 s for
    #                  the brain's part; the owner's own changes still drop it at once, and a push works out its own fresh view)

    def view(self, now=None):
        """The card, never waited for once it was worked out a first time (the owner, 18.11.2026: "it takes ages to load"):
        it was worked out on every look, behind the researches' own lock, so a look during a scan waited for the scan. The
        one kept goes out at once; older than VIEW_KEEP, a fresh one is worked out behind it. A change of the owner's (a
        winner made, moved, removed) drops it: his click shows at once. now given (the tests): worked out as asked."""
        if now is not None:
            return self._view(now)
        hit = self.__dict__.get("_view_hit")
        if hit is None:
            out = self._view(time.time())
            self._view_hit = (time.time(), out)
            return out
        if time.time() - hit[0] >= self.VIEW_KEEP and not self.__dict__.get("_view_busy"):
            self._view_busy = True

            def go():
                try:
                    self._view_hit = (time.time(), self._view(time.time()))
                except Exception:
                    log.exception("paper tests' card")
                finally:
                    self._view_busy = False
            threading.Thread(target=go, daemon=True, name="paper-view").start()
        return hit[1]

    def _view(self, now):
        """The card's numbers. Worked out a piece at a time, each behind the researches' lock on its own (1.548): it was
        one hold of 8-12 seconds (the live lock timings of 10.12.2026), and the maker's own loops (its fills, its real
        orders) waited all of it. Each piece still reads under the lock; between pieces they go on."""
        out = {"days": DAYS, "research": [], "mm": {}, "winners": {}}
        for key in KEYS:
            with self.lock:
                since = self.started(key)
                v = self._view_of(key, since, now)
            status = {"go": "found", "nogo": "not_found", "unclear": "not_found"}.get(v.get("verdict"), "investigating")
            n = LENGTH.get(key, DAYS)
            out["research"].append({"key": key, "title": TITLES[key], "since": since, "day": (now - since) / 86400, "days": n,
                                    "progress": min(1.0, max(0.0, (now - since) / (n * 86400))), "status": status})
            if key.startswith("mm:"):
                out["mm"][key[3:]] = dict(v, name=MM_NAMES[key[3:]])
            else:
                out[key] = v
        with self.lock:
            st = self.status["mm"]
            out["mm_info"] = {"markets": len(self.mm), "pools": round(sum(s["m"]["rate"] for s in self.mm.values()), 0),
                              "quoting": {var: sum(1 for s in self.mm.values() if s["v"][var]["quote"]) for var in MM_NAMES},
                              "last": st.get("last"), "ws": st.get("ws"),
                              "error": st.get("error") if (st.get("error_at") or 0) > (st.get("last") or 0) else None,
                              "variants": [{"var": v[0], "name": v[3], "frac": v[1], "cool": v[2]} for v in MM_VARIANTS],
                              "rules": {"capital": MM_CAPITAL, "min_rate": MM_MIN_RATE, "min_days": MM_MIN_DAYS, "max": MM_MAX,
                                        "exposure": MM_EXPOSURE}}
            winners = list(self.winners().items())
        for key, w in winners:
            out["winners"][key] = self.winner_view(key, w, now)  # (1.550: its own pieces behind the lock, each on its own)
        return out

    def winner_view(self, key, w, now):
        """A winner in the simulation: the research's numbers from its creation on; with real money, its own trades. Each
        piece behind the researches' lock on its own (1.550: the improve key's views were one hold of ~4 s, the maker waiting)."""
        with self.lock:
            sim = self._view_of(key, w["created"], now)
        stake = float(w.get("stake") or 0)
        if key == "ladder":  # (the research's $100 a signal: the winner's own money instead)
            sim = dict(sim, dollars=round(sim["dollars"] * stake / LADDER_STAKE, 2), rules=dict(sim["rules"], stake=stake))
        elif key == "arb":  # (each set as deep as the winner's money a set allows)
            with self.lock:
                rows = self.db.execute("SELECT cost, profit FROM ar_opps WHERE first >= ? AND ok=1", (w["created"],)).fetchall()
            got = sum(p * min(1.0, stake / c) for c, p in rows if c > 0)
            sim = dict(sim, profit=round(got, 2), month=round(got / max(1.0, (now - w["created"]) / 86400) * 30, 2))
        else:  # (the research's $1,000 in each market: the winner's own)
            f = stake / MM_CAPITAL
            sim = dict(sim, **{k: round((sim.get(k) or 0) * f, 2) for k in ("rewards", "marks", "rebates", "net")})
        with self.lock:
            rows = self.db.execute("SELECT ts, key, detail, cost, status, error FROM live_trades WHERE test=? AND status != 'merged' ORDER BY ts DESC LIMIT 30",
                                   (key,)).fetchall()
            spent = self.db.execute("SELECT COALESCE(SUM(cost), 0), COUNT(*) FROM live_trades WHERE test=? AND status='filled'", (key,)).fetchone()
        live = [{"ts": r[0], "key": r[1], "detail": json.loads(r[2]), "cost": r[3], "status": r[4], "error": r[5]} for r in rows]
        out = dict(w, key=key, sim=sim, live_trades=live, live_spent=round(spent[0], 2), live_fills=spent[1],
                   connected=bool(self.trader and self.trader.configured()))
        if key.startswith("mm:"):
            n = int(w.get("markets") or LIVE_MM_MARKETS)
            with self.lock:
                held = self._live_held(w) if w.get("live") else None
            with self.lock:
                book = self.live_ledger(key, now)
            with self.lock:
                mkts = self.live_markets(key, now, book)
            cool = {v[0]: v[2] for v in MM_VARIANTS}.get(key[3:]) or 0
            with self.lock:
                imp_key = self._improve_key()
            if key == imp_key:
                out["imp"] = self.improve_view(now)  # (1.551: its own parts behind the lock)
                with self.lock:
                    out["safe_card"] = self.safe_view(now)
                out["brain"] = self.brain_view(now)  # (1.553: its own pieces behind the lock)
                if getattr(self, "deribit", None) is not None:  # (1.548: the early sale's shadow card, in the research zone too)
                    out["drb_exit"] = self.deribit._exit_card[1]  # (1.549: only the one kept: never worked out behind this lock)
                    out["drb_salv"] = self.deribit._salv_card[1]  # (1.585: the two new ones, the same way)
                    out["drb_resig"] = self.deribit._resig_card[1]
            with self.lock:
                real = self.live_real(key, now)
            with self.lock:
                self._winner_live_part(out, key, w, n, stake, real, book, mkts, cool, held, now)
            # (the share of today its orders were in the book, the owner's markets each: the reviews of 26.11.2026 found
            #  "step" out of the book much of the day, stepping aside after anyone's trade)
            since = max(book["wallet"]["day_from"], w.get("live_since") or 0)
            if w.get("live") and now - since >= 600:
                out["uptime"] = round(min(1.0, book["wallet"]["day_minutes"] / (n * (now - since) / 60)), 3)
            if w.get("pilot"):
                out.update(stop=round(PILOT_STOP * stake * n, 2), days=PILOT_DAYS, pass_ratio=PILOT_RATIO,
                           day=(now - w["first_live"]) / 86400 if w.get("first_live") else None)
        return out

    def _winner_live_part(self, out, key, w, n, stake, real, book, mkts, cool, held, now):
        out.update(markets=n, need=round(stake * n, 2), real=real, book=book, mkts=mkts,
                   per_day=round(sum(m["per_day"] or 0.0 for m in mkts), 2), cool=cool, now=now,
                   held=held and {"reason": held.get("reason"), "ts": held.get("ts")},
                   resting=len(self.live_orders) if w.get("live") else 0,
                   quoting=[{"q": self.mm[c]["m"]["q"], "rate": self.mm[c]["m"]["rate"], "net": round(self._live_net(c), 1),
                             "resting": sum(1 for k in list(self.live_orders) if k[0] == c),
                             **({"unload": True} if c not in self.live_pick else {})}
                            for c in list(dict.fromkeys(list(self.live_pick) + list(self.__dict__.get("_unload") or []))) if c in self.mm]
                   if w.get("live") else [])

    def mm_view(self, var, since, now):
        fills = self.db.execute("SELECT f.ts, f.cid, f.side, f.px, f.sh, f.mid0, f.m1, f.m10, f.m60, f.rebate, m.mid, m.outcome, m.q, m.cat, "
                                "f.x1, f.x10, f.x60, m.fee "
                                "FROM mm_fills f JOIN mm_markets m ON m.cid=f.cid WHERE COALESCE(f.var, 'mid')=? AND f.ts >= ? ORDER BY f.ts",
                                (var, since)).fetchall()
        rew = [r for r in self.db.execute("SELECT cid, day, minutes, reward, contested FROM mm_rew WHERE var=?", (var,)).fetchall()
               if _day_ts(r[1]) + 86400 > since]
        mins = sum(r[2] for r in rew)
        mdays = mins / 1440
        rewards = sum(r[3] for r in rew)
        contested = sum(r[4] for r in rew)
        rebates = sum(f[9] or 0 for f in fills)
        per_fill = []
        by_mkt = {}
        for f in fills:
            mark = f[11] if f[11] is not None else f[10]
            v = fill_pnl(f[2], f[3], f[4], mark) if mark is not None else 0.0
            per_fill.append(v)
            by_mkt.setdefault(f[1], [0.0, 0.0])[0] += v + (f[9] or 0)
        for r in rew:
            x = by_mkt.setdefault(r[0], [0.0, 0.0])
            x[0] += r[3]
            x[1] += r[2] / 1440
        marks = sum(per_fill)
        net = rewards + marks + rebates
        per_mday = net / mdays if mdays else None
        month = per_mday * 30 / MM_CAPITAL * 100 if per_mday is not None else None
        low = None
        mk = [v for v in by_mkt.values() if v[1] > 0]
        if len(mk) >= 5:
            rng = random.Random(7)
            res = []
            for _ in range(400):
                pick = [mk[rng.randrange(len(mk))] for _ in mk]
                d = sum(p[1] for p in pick)
                res.append(sum(p[0] for p in pick) / d * 30 / MM_CAPITAL * 100 if d else 0)
            res.sort()
            low = res[len(res) // 10]
        weeks = []
        for w in range(4):
            a, b = since + w * WEEK, since + (w + 1) * WEEK
            if a > now:
                break
            wm = sum(r[2] for r in rew if a <= _day_ts(r[1]) + 43200 < b)
            wn = (sum(r[3] for r in rew if a <= _day_ts(r[1]) + 43200 < b)
                  + sum(per_fill[i] + (f[9] or 0) for i, f in enumerate(fills) if a <= f[0] < b))
            cap = wm / (7 * 1440) * MM_CAPITAL
            weeks.append({"n": w + 1, "net": round(wn, 2), "pct": round(wn / cap * 100, 2) if cap else None, "done": now >= b})
        # What if every fill had been sold instead of held to the market's end (the owner, 25.11.2026, the real trial
        # running: "check it: maybe that's an excellent way to make the money without the risk: the moment we get a few
        # cents, get out and go in somewhere else"). The same fills, sold 1, 10 or 60 minutes after: at the middle
        # (what the research always marked, and nobody can sell there) and at the price one really sells at (kept from
        # 1.427 on; for the fills before it, the middle's mark less half the market's spread now and the fee, an
        # estimate, and said so). The rewards are the same either way; "month" is the whole of it, a month, on the money.
        half = {c: (x["st"]["ba"] - x["st"]["bb"]) / 2 for c, x in list(self.mm.items()) if x.get("st")}
        ways = []
        for i, mins in ((6, 1), (7, 10), (8, 60)):
            at_mid = touch = 0.0
            n = exact = 0
            worst_x = None
            for k, f in enumerate(fills):
                if f[i] is None:  # (not that old yet, or its market ended before: as it stands)
                    at_mid, touch = at_mid + per_fill[k], touch + per_fill[k]
                    continue
                n += 1
                x = f[i + 8]
                if x is None:
                    mid_then = f[3] + (1 if f[2] == "buy" else -1) * f[i] / f[4] if f[4] else f[5] or 0.5
                    x = f[i] - half.get(f[1], 0.01) * f[4] - (f[17] or 0.0) * mid_then * (1 - mid_then) * f[4]
                else:
                    exact += 1
                at_mid, touch = at_mid + f[i], touch + x
                worst_x = x if worst_x is None else min(worst_x, x)
            pm = lambda v: round((rewards + rebates + v) / mdays * 30 / MM_CAPITAL * 100, 2) if mdays else None
            ways.append({"min": mins, "n": n, "exact": exact, "mid": round(at_mid, 2), "touch": round(touch, 2),
                         "worst": None if worst_x is None else round(worst_x, 2), "month_mid": pm(at_mid), "month": pm(touch)})
        exits = {"hold": {"pnl": round(marks, 2), "worst": None if not per_fill else round(min(per_fill), 2),
                          "month": None if month is None else round(month, 2)}, "ways": ways, "fills": len(fills)}
        m10 = [f[7] / f[4] for f in fills if f[7] is not None and f[4]]
        edge = [(1 if f[2] == "buy" else -1) * (f[5] - f[3]) for f in fills if f[5] is not None]
        days_reward = rewards / max(1.0, (now - since) / 86400)  # (all the markets' rewards in a day)
        worst = min(per_fill) if per_fill else None
        resolved = len({f[1] for f in fills if f[11] is not None})
        avg = lambda xs: sum(xs) / len(xs) if xs else None
        done = now - since >= DAYS * 86400
        checks = [
            {"k": "fills", "ok": len(fills) >= GO_FILLS and resolved >= GO_RESOLVED, "v": f"{len(fills)} / {resolved}"},
            {"k": "month", "ok": month is not None and month >= GO_MONTH and low is not None and low > 0,
             "v": (f"{month:+.2f}% · {low:+.2f}%" if low is not None else f"{month:+.2f}%") if month is not None else "–"},
            {"k": "weeks", "ok": sum(1 for w in weeks if w["done"] and (w["pct"] or 0) > 0) >= GO_WEEKS
             and all((w["pct"] or 0) >= GO_WORST_WEEK for w in weeks if w["done"]),
             "v": f"{sum(1 for w in weeks if w['done'] and (w['pct'] or 0) > 0)}/{sum(1 for w in weeks if w['done'])}"},
            {"k": "adverse", "ok": bool(m10) and avg(m10) >= 0, "v": m10 and f"{avg(m10) * 100:+.2f}¢ · {avg(edge) * 100:+.2f}¢"},
            {"k": "worst", "ok": worst is None or worst >= -GO_FILL_DAYS * days_reward,
             "v": worst is not None and f"{'-' if worst < 0 else ''}${abs(worst):,.0f} · ${days_reward:,.0f}"},
            {"k": "contested", "ok": rewards > 0 and contested / rewards >= GO_CONTESTED,
             "v": f"{contested / rewards * 100:.0f}%" if rewards else "–"},
        ]
        verdict = ("go" if all(c["ok"] for c in checks) else "nogo") if done else None
        recent = [{"ts": f[0], "q": f[12], "side": f[2], "px": f[3], "sh": round(f[4], 1), "pnl": round(per_fill[i], 2),
                   "m10": None if f[7] is None else round(f[7], 2), "resolved": f[11] is not None} for i, f in enumerate(fills)][-8:][::-1]
        return {"fills": len(fills), "resolved": resolved, "market_days": round(mdays, 1), "rewards": round(rewards, 2), "marks": round(marks, 2),
                "rebates": round(rebates, 2), "net": round(net, 2), "per_mday": None if per_mday is None else round(per_mday, 2),
                "month": None if month is None else round(month, 2), "month_low": None if low is None else round(low, 2),
                "weeks": weeks, "checks": checks, "verdict": verdict, "recent": recent, "exits": exits}

    def ladder_view(self, since, now):
        rows = self.db.execute("SELECT ts, cur, strike, side, price, size, model, gap, hours, fee, outcome, expiry FROM ld_signals "
                               "WHERE ts >= ? ORDER BY ts", (since,)).fetchall()
        days = self.db.execute("SELECT day, scans, strikes, max_gap, max_exec FROM ld_days ORDER BY day").fetchall()
        settled = [r for r in rows if r[10] is not None]
        pnl = [ladder_pnl(r[3], r[4], r[9], r[10]) for r in settled]
        mean = sum(pnl) / len(pnl) * 100 if pnl else None
        t = t_stat(pnl)
        span = max(1e-9, (now - since) / 86400)
        per_day = len(rows) / max(1.0, span)
        weeks = []
        for w in range(4):
            a, b = since + w * WEEK, since + (w + 1) * WEEK
            if a > now:
                break
            xs = [ladder_pnl(r[3], r[4], r[9], r[10]) for r in settled if a <= r[0] < b]
            weeks.append({"n": w + 1, "n_sig": len(xs), "cents": round(sum(xs) / len(xs) * 100, 2) if xs else None, "done": now >= b})
        split = {}
        for name, test in (("near", lambda h: h < 12), ("far", lambda h: h >= 12)):
            xs = [ladder_pnl(r[3], r[4], r[9], r[10]) for r in settled if test(r[8])]
            split[name] = {"n": len(xs), "cents": round(sum(xs) / len(xs) * 100, 2) if xs else None}
        done = now - since >= DAYS * 86400
        wk_pos = sum(1 for w in weeks if w["done"] and (w["cents"] or 0) > 0)
        checks = [
            {"k": "mean", "ok": mean is not None and mean >= LADDER_GO_CENTS, "v": mean is not None and f"{mean:+.2f}¢"},
            {"k": "t", "ok": t is not None and t >= LADDER_GO_T, "v": t is not None and f"{t:.2f}"},
            {"k": "weeks", "ok": wk_pos >= GO_WEEKS, "v": f"{wk_pos}/{sum(1 for w in weeks if w['done'])}"},
            {"k": "often", "ok": per_day >= LADDER_NOGO_PER_DAY, "v": f"{per_day:.1f}"},
        ]
        verdict = None
        if done:
            if mean is None or mean < LADDER_NOGO_CENTS or per_day < LADDER_NOGO_PER_DAY:
                verdict = "nogo"
            elif all(c["ok"] for c in checks):
                verdict = "go"
            else:
                verdict = "unclear"
        recent = [{"ts": r[0], "cur": r[1], "strike": r[2], "side": r[3], "price": r[4], "size": r[5] and round(r[5], 0),
                   "model": round(r[6], 3), "gap": round(r[7] * 100, 1), "hours": round(r[8], 1),
                   "pnl": None if r[10] is None else round(ladder_pnl(r[3], r[4], r[9], r[10]) * 100, 1)} for r in rows][-10:][::-1]
        st = self.status["ladder"]
        return {"signals": len(rows), "settled": len(settled), "open": len(rows) - len(settled), "mean_cents": None if mean is None else round(mean, 2),
                "t": None if t is None else round(t, 2), "per_day": round(per_day, 2),
                "dollars": round(sum(x * LADDER_STAKE / r[4] for x, r in zip(pnl, settled)), 2) if pnl else 0.0,
                "weeks": weeks, "split": split, "checks": checks, "verdict": verdict, "recent": recent,
                "today": days and {"day": days[-1][0], "scans": days[-1][1], "max_gap": round(days[-1][3] * 100, 1),
                                   "max_exec": None if days[-1][4] is None or days[-1][4] < -0.5 else round(days[-1][4] * 100, 1)},
                "last": st.get("last"), "error": st.get("error") if (st.get("error_at") or 0) > (st.get("last") or 0) else None,
                "rules": {"gap": LADDER_GAP, "stake": LADDER_STAKE, "go_cents": LADDER_GO_CENTS, "go_t": LADDER_GO_T,
                          "nogo_cents": LADDER_NOGO_CENTS, "nogo_per_day": LADDER_NOGO_PER_DAY}}

    def arb_view(self, since, now):
        rows = self.db.execute("SELECT first, last, slug, title, kind, legs, edge, sets, cost, profit, end_ts, days, apr, ok, least, seen "
                               "FROM ar_opps WHERE first >= ? ORDER BY first", (since,)).fetchall()
        ok = [r for r in rows if r[13]]
        span = max(1.0, (now - since) / 86400)
        profit = sum(r[9] for r in ok)
        cost = sum(r[8] for r in ok)
        month = profit / span * 30
        apr = sum(r[12] * r[8] for r in ok) / cost if cost else None  # (weighted by the money each needed)
        weeks = []
        for w in range(4):
            a, b = since + w * WEEK, since + (w + 1) * WEEK
            if a > now:
                break
            xs = [r for r in ok if a <= r[0] < b]
            weeks.append({"n": w + 1, "n_opp": len(xs), "dollars": round(sum(r[9] for r in xs), 2), "done": now >= b})
        done = now - since >= DAYS * 86400
        checks = [
            {"k": "count", "ok": len(ok) >= ARB_GO_COUNT, "v": f"{len(ok)}"},
            {"k": "month", "ok": month >= ARB_GO_MONTH, "v": f"${month:,.0f}"},
            {"k": "apr", "ok": apr is not None and apr >= ARB_GO_APR, "v": "–" if apr is None else f"{apr:.0f}%"},
            {"k": "weeks", "ok": sum(1 for w in weeks if w["done"] and w["n_opp"] > 0) >= GO_WEEKS,
             "v": f"{sum(1 for w in weeks if w['done'] and w['n_opp'] > 0)}/{sum(1 for w in weeks if w['done'])}"},
        ]
        verdict = ("go" if all(c["ok"] for c in checks) else "nogo") if done else None
        recent = [{"ts": r[0], "last": r[1], "slug": r[2], "title": r[3], "kind": r[4], "legs": r[5], "edge": round((r[6] or 0) * 100, 2),
                   "sets": round(r[7], 1), "cost": round(r[8], 2), "profit": round(r[9], 2), "days": round(r[11], 0), "apr": round(r[12], 1),
                   "ok": bool(r[13]), "least": round(r[14] or 0, 1), "seen": r[15]} for r in rows][-12:][::-1]
        st = self.status["arb"]
        return {"opps": len(rows), "executable": len(ok), "profit": round(profit, 2), "cost": round(cost, 2), "month": round(month, 2),
                "apr": None if apr is None else round(apr, 1), "weeks": weeks, "checks": checks, "verdict": verdict, "recent": recent,
                "last": st.get("last"), "pages": st.get("pages"), "candidates": st.get("candidates"),
                "error": st.get("error") if (st.get("error_at") or 0) > (st.get("last") or 0) else None,
                "rules": {"min_edge": ARB_MIN_EDGE, "every": ARB_EVERY, "go_count": ARB_GO_COUNT, "go_month": ARB_GO_MONTH, "go_apr": ARB_GO_APR}}


def arb_candidate(e, now):
    """A negative-risk event whose every outcome still trades, priced (by Gamma's best prices) as a sure profit: the
    set to buy, every Yes or every No, its legs' tokens and fees. None otherwise."""
    if not e.get("negRisk") or e.get("negRiskAugmented"):  # (augmented: outcomes can still be added; a set isn't sure)
        return None
    ms = e.get("markets") or []
    if len(ms) < 2 or any(m.get("closed") or not m.get("acceptingOrders") for m in ms):
        return None
    try:
        end = dt.datetime.fromisoformat((e.get("endDate") or "").replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None
    if end < now:
        return None
    legs = []
    for m in ms:
        try:
            yes, no = json.loads(m["clobTokenIds"])
            a, b = float(m.get("bestAsk")), float(m.get("bestBid"))
        except (TypeError, ValueError, KeyError):
            return None
        legs.append({"yes": yes, "no": no, "ask": a, "bid": b, "fee": float((m.get("feeSchedule") or {}).get("rate") or 0),
                     "name": m.get("groupItemTitle") or m.get("question") or ""})
    fee = lambda r, p: r * p * (1 - p)
    out = {"slug": e.get("slug"), "title": e.get("title"), "end": end}
    if all(x["ask"] > 0 for x in legs) and sum(x["ask"] + fee(x["fee"], x["ask"]) for x in legs) < 1 - ARB_MIN_EDGE:
        return dict(out, kind="yes", legs=[{"token": x["yes"], "fee": x["fee"], "name": x["name"]} for x in legs])
    if all(0 < x["bid"] < 1 for x in legs) and sum((1 - x["bid"]) + fee(x["fee"], 1 - x["bid"]) for x in legs) < len(legs) - 1 - ARB_MIN_EDGE:
        return dict(out, kind="no", legs=[{"token": x["no"], "fee": x["fee"], "name": x["name"]} for x in legs])
    return None


def _day_ts(day):
    return dt.datetime.strptime(day, "%Y-%m-%d").replace(tzinfo=dt.timezone.utc).timestamp()


def _count(xs):
    out = {}
    for x in xs:
        out[x] = out.get(x, 0) + 1
    return out


def resolved_outcome(g):
    """A closed Gamma market's Yes result (1 or 0), or None while it isn't settled."""
    if not g or not g.get("closed"):
        return None
    try:
        p = [float(x) for x in json.loads(g.get("outcomePrices") or "[]")]
    except (ValueError, TypeError):
        return None
    if len(p) >= 1 and p[0] in (0.0, 1.0):
        return p[0]
    return None


def open_at(data_dir):
    os.makedirs(data_dir or ".", exist_ok=True)
    return PaperTests(os.path.join(data_dir or ".", "paper_tests.sqlite"))
