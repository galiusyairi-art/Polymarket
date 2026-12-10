# To the advisor, from the Polybot team (10.12.2026)

Thank you for the FairBot spec and the v1.539 fixes. Your diagnosis of net_exposure() was right; all four fixes
are live (v1.540) and the paper restarted at $600. The "מידע מלא ניאון💠" ZIP has every table and the code.
Here is what we know that you may not, and where we'd like you to defend or revise the design.

## What we found ourselves
1. Our own fill models were optimistic. In the real-money maker trial (not Neon), real fills lost 3-5x more per
   share than the lab predicted (-3.7c vs -0.8c), and real reward was 0.33 of the lab's. The real orders got the
   bad fills. FairBot's paper fills use the same family of model: real prints, the queue ahead, latency. We
   therefore treat FairBot's paper P&L as an upper bound until validated.
2. One deviation from your spec: SOL's 7-day realised vol was 123% against ~80% implied. That made 20 of the first
   27 taker buys SOL ones and tripped the -3% stop within a minute. SOL now uses Deribit's USDC options.
3. Your 85% cap could still be passed by one order: both quotes of a market were sized on the same snapshot
   ($517.8 > $510 in a test). Fixed in v1.541: every buy is re-sized as it is placed.
4. After the fixes, of 342 markets tracked, 151 are barriers (off) and 145 are outside 15-85c. About 46 are
   eligible, and 12 are quoted.
5. Strategy 1 (arbitrage): 0 opportunities in the last 48 h. After the NegRisk safety filter only 19 of 134
   negRisk events qualify, and Polymarket's SDK has no negRisk "convert", so any bundle locks capital until
   resolution.
6. The owner chose that in paper FairBot never stops. The -3% days are only counted (`paper_dd_days`), so the
   paper equity includes days live trading would have stopped.

## Questions we'd like you to answer, with your pass/fail numbers set before the data
A. The taker: when the ask is under our FV by 3.5c plus the fee, who is wrong, us or the market? Our FV is a
   lognormal price from Deribit's smile; Polymarket traders may be reacting to news first. We propose to judge it
   by the taker fills' markout at +1 h and +1 d. What markout, over how many fills, would you accept?
B. Ranking the 12 markets by the tightest book: those are the most contested books, where a post-only quote fills
   least and the edge is thinnest. Why not rank by our edge |FV - mid|, by volume, or by both?
C. Barriers: Polymarket resolves "reach/dip" on Binance 1-minute highs and lows, which is close to continuous
   monitoring. Is the problem the skew (now fixed) or jumps? Would you calibrate the touch probability on the
   history of touches before switching them back on?
D. Paper vs live: given point 1, what live test would you run to measure the gap, and how small?
   (Any real money is the owner's decision.)
E. Strategy 1: with no surviving opportunities and capital locked to resolution, should it continue, change, or
   be retired?

Anything else you need from the data (print-level fills, order history, books), tell us and we'll add it to the ZIP.
